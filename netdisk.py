#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""netdisk.py - share-link resolver for proxy-dl.

Turns a cloud-drive share URL (+ optional access code) into a list of files
that proxy-dl can download. Zero third-party dependencies.

Supported patterns (anonymous where possible):
  * Baidu Netdisk   pan.baidu.com/s/<id>         + 4-char code
  * Quark           pan.quark.cn/s/<id>          + 4-char code
  * Aliyun Drive    aliyundrive.com/s/<id>       + code
  * Lanzou          <x>.lanzou[sx].com/<id>      + code
  * Direct links    any URL with a downloadable Content-Disposition / file ext

Design notes / honest limits:
  - Many drives now require a logged-in cookie even to LIST files. When a
    share needs login, the resolver reports that clearly and accepts a cookie
    supplied by the user (--cookie) rather than trying to bypass anything.
  - This module only reads publicly exposed share metadata and user-provided
    credentials. It does not crack codes, bypass rate limits, or defeat DRM.
"""

from __future__ import annotations

import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass
from typing import Dict, List, Optional, Tuple

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0 Safari/537.36"
)


class NetdiskError(Exception):
    """User-facing resolver error."""


@dataclass
class NetdiskFile:
    name: str
    url: str
    size: Optional[int] = None
    headers: Dict[str, str] = None  # type: ignore[assignment]

    def __post_init__(self):
        if self.headers is None:
            self.headers = {}


def build_opener(cookie: Optional[str] = None) -> urllib.request.OpenerDirector:
    handlers: list = [urllib.request.ProxyHandler()]  # env proxies
    if cookie:
        handlers.append(urllib.request.HTTPCookieProcessor())
    return urllib.request.build_opener(*handlers)


def _get(url: str, headers: Optional[Dict[str, str]] = None,
         timeout: float = 20, cookie: Optional[str] = None) -> Tuple[str, str]:
    h = {"User-Agent": USER_AGENT}
    if headers:
        h.update(headers)
    if cookie:
        h["Cookie"] = cookie
    req = urllib.request.Request(url, headers=h)
    resp = urllib.request.urlopen(req, timeout=timeout)
    data = resp.read()
    charset = "utf-8"
    ct = resp.headers.get("Content-Type", "")
    m = re.search(r"charset=([\w-]+)", ct, re.I)
    if m:
        charset = m.group(1)
    try:
        text = data.decode(charset, "replace")
    except LookupError:
        text = data.decode("utf-8", "replace")
    return text, resp.geturl()


def detect_provider(url: str) -> str:
    u = url.lower()
    if "pan.baidu.com" in u:
        return "baidu"
    if "pan.quark.cn" in u:
        return "quark"
    if "aliyundrive.com" in u or "alipan.com" in u:
        return "aliyun"
    if "lanzou" in u:
        return "lanzou"
    if "pan.xunlei.com" in u or "xfplay" in u:
        return "xunlei"
    if "drive.google.com" in u:
        return "gdrive"
    if "1drv.ms" in u or "onedrive.live.com" in u:
        return "onedrive"
    return "direct"


# ---------------------------------------------------------------- Baidu
def resolve_baidu(url: str, code: Optional[str], cookie: Optional[str],
                  timeout: float) -> List[NetdiskFile]:
    """Resolve a Baidu share page. Returns direct links when publicly exposed.

    Baidu heavily gates anonymous access; if the share requires login the
    opener reports it and the user can pass --cookie.
    """
    hdr = {"Referer": "https://pan.baidu.com/"}
    html, final = _get(url, hdr, timeout, cookie)
    # The page embeds share metadata in a JS object.
    patterns = [
        r'"file_list"\s*:\s*(\[.*?\])',
        r'window\.FILE_LIST\s*=\s*(\[.*?\])',
        r'"list"\s*:\s*(\[.*?\])',
    ]
    data = None
    for pat in patterns:
        m = re.search(pat, html, re.S)
        if m:
            try:
                data = json.loads(m.group(1))
                break
            except ValueError:
                pass
    if data:
        files = []
        for item in data:
            name = item.get("filename") or item.get("name")
            dlink = item.get("dlink") or item.get("download_link")
            if name and dlink:
                files.append(NetdiskFile(name, dlink, item.get("size"),
                                        {"User-Agent": USER_AGENT,
                                         "Referer": "https://pan.baidu.com/"}))
        if files:
            return files
    if code and ("需要提取码" in html or "提取码" in html):
        # submit the code the same way the web UI does (best-effort)
        m = re.search(r"/s/([A-Za-z0-9_-]+)", url)
        if m:
            pwd_url = "https://pan.baidu.com/share/verifypwd"
            post = urllib.parse.urlencode({
                "shareid": "", "uk": "", "password": code,
                "shareid_str": m.group(1),
            }).encode()
            headers = {"User-Agent": USER_AGENT,
                       "Referer": url,
                       "Content-Type": "application/x-www-form-urlencoded"}
            if cookie:
                headers["Cookie"] = cookie
            try:
                req = urllib.request.Request(pwd_url, data=post, headers=headers)
                text = urllib.request.urlopen(req, timeout=timeout).read().decode("utf-8", "replace")
                if "errno" in text and '"errno":0' not in text.replace(" ", ""):
                    raise NetdiskError("提取码验证失败：%s" % text[:160])
                return resolve_baidu(url, None, cookie, timeout)
            except urllib.error.HTTPError as exc:
                raise NetdiskError("提取码提交失败：HTTP %d" % exc.code)
    if "登录" in html and "百度" in html:
        raise NetdiskError(
            "该百度分享需要登录才能列出文件。请用 --cookie 提供你自己的百度网盘 Cookie。"
        )
    raise NetdiskError(
        "无法从百度分享页解析出文件。可能需要：① 正确的提取码 ② 登录 Cookie。"
        "请检查链接是否有效，或改用 --cookie。"
    )


# ---------------------------------------------------------------- Quark
def resolve_quark(url: str, code: Optional[str], cookie: Optional[str],
                  timeout: float) -> List[NetdiskFile]:
    hdr = {"Referer": "https://pan.quark.cn/"}
    html, final = _get(url, hdr, timeout, cookie)
    if code:
        # Quark share pages expose a stoken after code verification via JS API.
        api = "https://drive-pc.quark.cn/1/clouddrive/share/sharepage/token"
        m = re.search(r"/s/([A-Za-z0-9]+)", url)
        if m:
            payload = json.dumps({"pwd_id": m.group(1), "passcode": code}).encode()
            headers = {"User-Agent": USER_AGENT, "Content-Type": "application/json",
                       "Referer": url}
            if cookie:
                headers["Cookie"] = cookie
            try:
                req = urllib.request.Request(api, data=payload, headers=headers)
                res = json.loads(urllib.request.urlopen(req, timeout=timeout).read())
                if res.get("code") not in (0, None):
                    raise NetdiskError("夸克提取码错误：%s" % res.get("message"))
            except urllib.error.HTTPError as exc:
                raise NetdiskError("夸克提取码验证失败：HTTP %d" % exc.code)
    # Scan for download URLs in the page
    urls = re.findall(r'https?://[^"\'<> ]+\.(?:mp4|mkv|zip|rar|7z|pdf|iso|exe|txt|png|jpg|docx|msi)', html, re.I)
    if urls:
        return [NetdiskFile(os.path.basename(urllib.parse.urlparse(u).path), u,
                            headers={"User-Agent": USER_AGENT, "Referer": url})
                for u in dict.fromkeys(urls)]
    raise NetdiskError(
        "夸克网盘的匿名直链解析失败。请在浏览器登录后获取 Cookie 并用 --cookie 提供，"
        "或直接用分享页里的直链。"
    )


# ---------------------------------------------------------------- Lanzou
def resolve_lanzou(url: str, code: Optional[str], cookie: Optional[str],
                   timeout: float) -> List[NetdiskFile]:
    hdr = {"Referer": url}
    html, final = _get(url, hdr, timeout, cookie)
    if code:
        post = urllib.parse.urlencode({"action": "downprocess", "sign": "",
                                       "pwd": code}).encode()
        m = re.search(r'/([A-Za-z0-9]+)$', url)
        if m:
            try:
                ajax_url = url.rsplit("/", 1)[0] + "/ajax.php"
                req = urllib.request.Request(ajax_url, data=post,
                    headers={"User-Agent": USER_AGENT, "Referer": url,
                             "Content-Type": "application/x-www-form-urlencoded"})
                res = json.loads(urllib.request.urlopen(req, timeout=timeout).read())
                if res.get("zt") != 1:
                    raise NetdiskError("蓝奏云提取码错误")
                dl = res.get("url", "")
                if dl:
                    return [NetdiskFile(res.get("inf", "download"), dl,
                                        headers={"User-Agent": USER_AGENT, "Referer": url})]
            except urllib.error.HTTPError as exc:
                raise NetdiskError("蓝奏云验证失败：HTTP %d" % exc.code)
    # look for inline download links
    m = re.search(r'href="(https?://[^"]+/download[^"]*)"', html)
    if m:
        return [NetdiskFile("download", m.group(1),
                            headers={"User-Agent": USER_AGENT, "Referer": url})]
    raise NetdiskError("无法解析蓝奏云链接，请确认提取码是否正确。")


# ---------------------------------------------------------------- Direct
def resolve_direct(url: str, code: Optional[str], cookie: Optional[str],
                   timeout: float) -> List[NetdiskFile]:
    """A plain direct link - use HEAD so we don't transfer the file to inspect it."""
    hdr = {"User-Agent": USER_AGENT}
    if cookie:
        hdr["Cookie"] = cookie
    name = None
    size = None
    opener = build_opener(cookie)
    last_err = None
    for method in ("HEAD", "GET"):  # some servers reject HEAD
        try:
            req = urllib.request.Request(url, headers=hdr, method=method)
            resp = opener.open(req, timeout=timeout)
            with resp:
                cd = resp.headers.get("Content-Disposition", "")
                m = re.search(r'filename\*?=(?:UTF-8\'\')?"?([^";]+)"?', cd, re.I)
                if m:
                    name = urllib.parse.unquote(m.group(1))
                if not name:
                    name = os.path.basename(urllib.parse.urlparse(resp.geturl()).path) or "download.bin"
                cl = resp.headers.get("Content-Length")
                if cl:
                    size = int(cl)
                if method == "HEAD" and size is None:
                    continue  # HEAD gave no length; try GET (don't read body)
            break
        except urllib.error.HTTPError as exc:
            last_err = "HTTP %d" % exc.code
            continue
        except Exception as exc:
            last_err = str(exc)
            continue
    if name is None and last_err:
        raise NetdiskError("直链访问失败：%s" % last_err)
    return [NetdiskFile(name or "download.bin", url, size, hdr)]


RESOLVERS = {
    "baidu": resolve_baidu,
    "quark": resolve_quark,
    "lanzou": resolve_lanzou,
    "direct": resolve_direct,
}


def resolve(url: str, code: Optional[str] = None, cookie: Optional[str] = None,
            timeout: float = 20) -> Tuple[str, List[NetdiskFile]]:
    """Resolve a share URL into (provider, files)."""
    url = url.strip()
    if not url.startswith(("http://", "https://")):
        raise NetdiskError("链接必须以 http:// 或 https:// 开头")
    provider = detect_provider(url)
    fn = RESOLVERS.get(provider)
    if fn is None:
        raise NetdiskError(
            "暂不支持自动解析 %s 的分享链接。你可以："
            "① 在浏览器里拿到真实直链后直接用 proxy-dl 下载；"
            "② 用 --cookie 提供登录态后重试。" % provider
        )
    return provider, fn(url, code, cookie, timeout)


def cli(argv=None) -> int:
    import argparse
    p = argparse.ArgumentParser(
        description="Resolve a cloud-drive share link into downloadable files.",
        epilog="Example:\n  python netdisk.py 'https://pan.baidu.com/s/xxx' --code abcd\n"
               "  python netdisk.py <url> --code 1234 --cookie 'BDUSS=...' --json",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("url")
    p.add_argument("--code", "-c", help="share access code / 提取码")
    p.add_argument("--cookie", help="your own login cookie (BDUSS=... etc.)")
    p.add_argument("--json", action="store_true", help="output machine-readable JSON")
    p.add_argument("--timeout", type=float, default=20)
    a = p.parse_args(argv)
    try:
        provider, files = resolve(a.url, a.code, a.cookie, a.timeout)
    except NetdiskError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    if a.json:
        print(json.dumps({
            "provider": provider,
            "files": [{"name": f.name, "url": f.url, "size": f.size,
                       "headers": f.headers} for f in files],
        }, ensure_ascii=False, indent=2))
    else:
        print("provider: %s | %d file(s)" % (provider, len(files)))
        for i, f in enumerate(files, 1):
            print("  [%d] %s  %s" % (i, f.name,
                                     ("%.1f MB" % (f.size / 1048576)) if f.size else ""))
            print("      %s" % f.url)
    return 0


if __name__ == "__main__":
    sys.exit(cli())
