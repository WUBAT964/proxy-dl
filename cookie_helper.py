#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""cookie_helper.py - one-click Cookie reader from the local browser.

Reads cookies for a given drive domain from the machine's own Chrome / Edge
profile, so the user doesn't have to press F12 and copy header lines manually.

Security: only reads the current user's own browser profile on this machine.
Never transmits cookies anywhere - they go straight into the local web UI.

Windows needs pycryptodome for AES-GCM (pip install pycryptodome).
On macOS/Linux this degrades gracefully with an actionable message.
"""

from __future__ import annotations

import base64
import json
import os
import sqlite3
import sys
import tempfile
from typing import Dict, List, Optional, Tuple

# domain -> which cookie names matter (we still return all, filtered by domain)
DRIVE_DOMAINS = {
    "baidu": "pan.baidu.com",
    "quark": "pan.quark.cn",
    "aliyun": "aliyundrive.com",
    "google": "drive.google.com",
    "onedrive": "onedrive.live.com",
    "dropbox": "dropbox.com",
    "mega": "mega.nz",
    "pcloud": "pcloud.com",
    "lanzou": "lanzou.com",
}


class CookieError(Exception):
    """User-facing error."""


def _browser_paths() -> List[Tuple[str, str, str]]:
    """Return (browser_name, user_data_dir, local_state_path)."""
    home = os.path.expanduser("~")
    out = []
    if sys.platform == "win32":
        local = os.environ.get("LOCALAPPDATA", os.path.join(home, "AppData", "Local"))
        for name, base in (
            ("Chrome", os.path.join(local, "Google", "Chrome", "User Data")),
            ("Edge", os.path.join(local, "Microsoft", "Edge", "User Data")),
        ):
            ls = os.path.join(base, "Local State")
            if os.path.exists(base):
                out.append((name, base, ls))
    elif sys.platform == "darwin":
        for name, rel in (
            ("Chrome", "Library/Application Support/Google/Chrome"),
            ("Edge", "Library/Application Support/Microsoft Edge"),
            ("Brave", "Library/Application Support/BraveSoftware/Brave-Browser"),
        ):
            base = os.path.join(home, rel)
            if os.path.exists(base):
                out.append((name, base, os.path.join(base, "Local State")))
    else:
        for name, rel in (
            ("Chrome", ".config/google-chrome"),
            ("Chromium", ".config/chromium"),
            ("Edge", ".config/microsoft-edge"),
            ("Brave", ".config/BraveSoftware/Brave-Browser"),
        ):
            base = os.path.join(home, rel)
            if os.path.exists(base):
                out.append((name, base, os.path.join(base, "Local State")))
    return out


def _firefox_paths() -> List[str]:
    """Firefox profile directories (cookies.sqlite, plaintext)."""
    home = os.path.expanduser("~")
    if sys.platform == "win32":
        base = os.path.join(os.environ.get("APPDATA", ""), "Mozilla", "Firefox", "Profiles")
    elif sys.platform == "darwin":
        base = os.path.join(home, "Library", "Application Support", "Firefox", "Profiles")
    else:
        base = os.path.join(home, ".mozilla", "firefox")
    out = []
    if os.path.isdir(base):
        for root, dirs, files in os.walk(base):
            if "cookies.sqlite" in files:
                out.append(os.path.join(root, "cookies.sqlite"))
            dirs[:] = []
    return out


def _profile_dirs(user_data: str) -> List[str]:
    """Find profile directories that contain a Cookies database."""
    found = []
    for root, dirs, files in os.walk(user_data):
        # avoid deep vendor dirs
        if root.count(os.sep) - user_data.count(os.sep) > 3:
            dirs[:] = []
            continue
        for f in files:
            if f == "Cookies":
                found.append(root)
                break
    return found


def _domain_variants(domain: str) -> tuple:
    """Host keys valid for this domain: exact, dot form, and parent domains.

    Never use LIKE '%domain' - that also matches evil-domain.example.com.
    """
    d = domain.strip(".").lower()
    parts = d.split(".")
    out = [d, "." + d]
    for i in range(1, len(parts) - 1):  # skip the TLD itself (e.g. "com")
        parent = ".".join(parts[i:])
        out.extend([parent, "." + parent])
    return tuple(dict.fromkeys(out))


def _dpapi_unprotect(data: bytes) -> bytes:
    import ctypes
    from ctypes import wintypes

    class DATA_BLOB(ctypes.Structure):
        _fields_ = [("cbData", wintypes.DWORD), ("pbData", ctypes.POINTER(ctypes.c_byte))]

    blob_in = DATA_BLOB(len(data), ctypes.cast(ctypes.create_string_buffer(data), ctypes.POINTER(ctypes.c_byte)))
    blob_out = DATA_BLOB()
    dll = ctypes.windll.crypt32
    ok = dll.CryptUnprotectData(ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out))
    if not ok:
        raise CookieError("DPAPI 解密失败（当前用户无法读取浏览器密钥）")
    size = blob_out.cbData
    result = ctypes.string_at(blob_out.pbData, size)
    dll.LocalFree(blob_out.pbData)
    return result


def _aes_key(local_state_path: str) -> Optional[bytes]:
    """Get the AES key Chrome/Edge use to encrypt cookies (Windows)."""
    if not os.path.exists(local_state_path):
        return None
    try:
        with open(local_state_path, "r", encoding="utf-8") as fh:
            state = json.load(fh)
        enc = state.get("os_crypt", {}).get("encrypted_key")
        if not enc:
            return None
        raw = base64.b64decode(enc)
        if raw[:5] == b"DPAPI":
            return _dpapi_unprotect(raw[5:])
        return raw
    except Exception:
        return None


def _mac_keychain_key(browser: str) -> Optional[bytes]:
    """macOS: derive the Chromium cookie AES key from the Keychain password.

    Chrome/Edge/Brave on macOS store a password in the login Keychain under
    "<Browser> Safe Storage". Chromium derives the AES-128 key with
    PBKDF2-HMAC-SHA1(password, salt=b"saltysalt", 1000, 16). The `security`
    CLI is built into macOS, so no third-party package is needed.
    """
    services = {
        "Chrome": "Chrome Safe Storage",
        "Edge": "Microsoft Edge Safe Storage",
        "Brave": "Brave Safe Storage",
    }
    service = services.get(browser)
    if not service:
        return None
    try:
        import subprocess
        import hashlib
        r = subprocess.run(
            ["security", "find-generic-password", "-wa", service],
            capture_output=True, timeout=10,
        )
        if r.returncode != 0:
            return None
        password = r.stdout.strip()
        if not password:
            return None
        return hashlib.pbkdf2_hmac("sha1", password, b"saltysalt", 1000, 16)
    except Exception:
        return None


def _decrypt(value: bytes, key: Optional[bytes]) -> str:
    if not value:
        return ""
    prefix = value[:3]
    # Chrome 127+ App-Bound Encryption: deliberately not readable by external
    # processes (anti cookie-theft). Must tell the user instead of emitting
    # garbage bytes.
    if prefix in (b"v20", b"v21"):
        raise CookieError(
            "APP_BOUND"
        )
    # Chromium 80-126: v10/v11 + 12-byte nonce + ciphertext + tag
    if prefix in (b"v10", b"v11"):
        if key is None:
            raise CookieError("浏览器 Cookie 已加密，但读不到密钥")
        try:
            from Crypto.Cipher import AES
        except ImportError:
            raise CookieError("读取加密 Cookie 需要 pycryptodome：pip install pycryptodome")
        nonce = value[3:15]
        ciphertext = value[15:]
        try:
            cipher = AES.new(key, AES.MODE_GCM, nonce=nonce)
            return cipher.decrypt(ciphertext[:-16]).decode("utf-8", "replace")
        except Exception:
            raise CookieError("APP_BOUND")
    # old Chromium / Linux: DPAPI (win) or plain
    if sys.platform == "win32" and prefix not in (b"v10", b"v11"):
        try:
            return _dpapi_unprotect(value).decode("utf-8", "replace")
        except Exception:
            pass
    try:
        text = value.decode("utf-8")
        if all(c.isprintable() for c in text):
            return text
    except Exception:
        pass
    raise CookieError("APP_BOUND")


def read_cookies(domain: str) -> Tuple[str, str]:
    """Return (browser_name, cookie_header) for the given domain.

    cookie_header is ready to paste: 'name1=v1; name2=v2'.
    """
    domain = domain.strip().lower().lstrip(".")
    if not domain:
        raise CookieError("域名不能为空")

    key_cache: Dict[str, Optional[bytes]] = {}
    best: Optional[Tuple[str, str]] = None
    saw_app_bound = False
    saw_locked = False

    # Firefox first: plaintext SQLite, no key needed.
    for db in _firefox_paths():
        try:
            tmp = os.path.join(tempfile.gettempdir(), "pd_ff_%d.db" % os.getpid())
            with open(db, "rb") as src, open(tmp, "wb") as dst:
                dst.write(src.read())
            con = sqlite3.connect(tmp)
            # exact domain or its parent form - LIKE '%domain' would also
            # match unrelated hosts like evil-domain
            variants = _domain_variants(domain)
            marks = ",".join("?" for _ in variants)
            rows = con.execute(
                "SELECT name, value FROM moz_cookies WHERE host IN (%s)" % marks,
                variants,
            ).fetchall()
            con.close()
            os.remove(tmp)
            if rows:
                header = "; ".join("%s=%s" % (n, v) for n, v in rows if v)
                if header and (best is None or len(header) > len(best[1])):
                    best = ("Firefox", header)
        except Exception:
            continue

    for browser, user_data, local_state in _browser_paths():
        key = key_cache.get(browser)
        if key is None and browser not in key_cache:
            if sys.platform == "win32":
                key = _aes_key(local_state)
            elif sys.platform == "darwin":
                key = _mac_keychain_key(browser)
            # Linux Chromium usually uses a plaintext/"peanuts" key; _decrypt
            # handles unencrypted values without a key.
            key_cache[browser] = key
        for profile in _profile_dirs(user_data):
            db = os.path.join(profile, "Cookies")
            try:
                # copy DB because the browser may hold a lock on it
                tmp = os.path.join(tempfile.gettempdir(),
                                   "pd_cookies_%d.db" % os.getpid())
                with open(db, "rb") as src, open(tmp, "wb") as dst:
                    dst.write(src.read())
            except PermissionError:
                saw_locked = True
                continue
            except Exception:
                continue
            try:
                con = sqlite3.connect(tmp)
                variants = _domain_variants(domain)
                marks = ",".join("?" for _ in variants)
                rows = con.execute(
                    "SELECT name, encrypted_value, value FROM cookies "
                    "WHERE host_key IN (%s)" % marks,
                    variants,
                ).fetchall()
                con.close()
                try:
                    os.remove(tmp)
                except OSError:
                    pass
            except Exception:
                continue
            pairs = []
            for name, enc_val, plain_val in rows:
                raw = enc_val or plain_val or b""
                if raw[:3] in (b"v20", b"v21"):
                    saw_app_bound = True
                try:
                    v = _decrypt(raw, key)
                except CookieError:
                    continue
                except Exception:
                    continue
                if v:
                    pairs.append("%s=%s" % (name, v))
            if pairs:
                header = "; ".join(pairs)
                if best is None or len(header) > len(best[1]):
                    best = (browser, header)

    if best is None:
        if saw_app_bound:
            raise CookieError(
                "APP_BOUND:本机 Chrome/Edge 使用该版本的应用绑定加密（v20/v21），"
                "出于防窃取设计，外部程序无法读取其 Cookie。请：① 换 Firefox（明文存储，可自动读取）；"
                "② 或手动 F12 → Network → 复制该站点请求的 Cookie 整行。"
            )
        if saw_locked:
            raise CookieError(
                "LOCKED:Cookie 数据库被浏览器占用。请完全关闭 Edge/Chrome 后重试，"
                "或改用 Firefox，或手动 F12 复制 Cookie。"
            )
        raise CookieError(
            "本机 Chrome/Edge/Firefox 里没找到 %s 的 Cookie。请先在该浏览器登录对应网盘，"
            "再点一次「自动读取」。" % domain
        )
    return best


def cli(argv=None) -> int:
    import argparse
    p = argparse.ArgumentParser(description="Read a drive's Cookie from the local browser")
    p.add_argument("domain", nargs="?", help="domain, e.g. pan.baidu.com")
    p.add_argument("--drive", choices=sorted(DRIVE_DOMAINS), help="or pick a known drive")
    p.add_argument("--json", action="store_true")
    p.add_argument("--list-browsers", action="store_true", help="show detected local browsers")
    a = p.parse_args(argv)
    if a.list_browsers:
        found = [b for b, _, _ in _browser_paths()]
        ff = _firefox_paths()
        if ff:
            found.append("Firefox")
        print("detected: %s" % (", ".join(found) if found else "none"))
        return 0
    domain = DRIVE_DOMAINS.get(a.drive) if a.drive else a.domain
    if not domain:
        print("specify a domain or --drive", file=sys.stderr)
        return 2
    try:
        browser, header = read_cookies(domain)
    except CookieError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    if a.json:
        print(json.dumps({"domain": domain, "browser": browser, "cookie": header}, ensure_ascii=False))
    else:
        print("browser: %s" % browser)
        print(header)
    return 0


if __name__ == "__main__":
    sys.exit(cli())
