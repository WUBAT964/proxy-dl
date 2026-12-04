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
    if "drive.google.com" in u or "docs.google.com" in u:
        return "gdrive"
    if "1drv.ms" in u or "onedrive.live.com" in u or "sharepoint.com" in u:
        return "onedrive"
    if "dropbox.com" in u or "db.tt" in u:
        return "dropbox"
    if "mega.nz" in u or "mega.co.nz" in u:
        return "mega"
    if "pcloud.com" in u:
        return "pcloud"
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


# ---------------------------------------------------------------- Aliyun
def resolve_aliyun(url: str, code: Optional[str], cookie: Optional[str],
                   timeout: float) -> List[NetdiskFile]:
    """Aliyun Drive share page.

    The share page is a SPA; its data comes from:
      POST https://api.aliyundrive.com/v2/share/get_share_token  {share_id}
      POST https://api.aliyundrive.com/adrive/v3/share_link/get_share_by_anonymous
           {share_id, share_token}  (with X-Share-Token header)
    Access code (提取码) is the share password.
    """
    m = re.search(r'/s/([A-Za-z0-9]+)', url)
    if not m:
        raise NetdiskError("无法从阿里云盘链接提取 share_id")
    share_id = m.group(1)
    hdr = {"User-Agent": USER_AGENT, "Content-Type": "application/json",
           "Referer": "https://www.aliyundrive.com/"}
    if cookie:
        hdr["Cookie"] = cookie

    def post(api_url, payload, extra=None):
        h = dict(hdr)
        if extra:
            h.update(extra)
        req = urllib.request.Request(api_url, data=json.dumps(payload).encode(),
                                     headers=h, method="POST")
        resp = urllib.request.urlopen(req, timeout=timeout)
        return json.loads(resp.read().decode("utf-8", "replace"))

    # Consumer aliyundrive.com has rotated its private API endpoints several
    # times; the historic ones (v2/share/get_share_token,
    # adrive/v3/share_link/get_share_by_anonymous) now return 404. Rather than
    # guess, try the known endpoints and fall back to an honest, actionable
    # message pointing at the browser backend.
    endpoints = [
        ("https://api.aliyundrive.com/adrive/v3/share_link/get_share_token",
         {"share_id": share_id, "share_pwd": code or ""}),
        ("https://api.aliyundrive.com/v2/share_link/get_share_token",
         {"share_id": share_id, "share_pwd": code or ""}),
    ]
    share_token = None
    last_err = ""
    for api_url, payload in endpoints:
        try:
            res = post(api_url, payload)
            if res.get("share_token"):
                share_token = res["share_token"]
                break
            last_err = res.get("message", "")
            if "密码" in last_err or "password" in last_err.lower():
                raise NetdiskError("阿里云盘提取码错误或缺失，请用 --code 提供")
        except NetdiskError:
            raise
        except urllib.error.HTTPError as exc:
            last_err = "HTTP %d" % exc.code
        except Exception as exc:
            last_err = str(exc)
    if not share_token:
        raise NetdiskError(
            "阿里云盘公开 API 端点已变更（%s）。请用 netdisk_browser.py 浏览器后端"
            "渲染页面拿直链，或在浏览器登录后把真实直链贴给 proxy-dl。"
            % (last_err[:80] or "404")
        )
    try:
        info = post(
            "https://api.aliyundrive.com/adrive/v3/share_link/get_share_by_anonymous",
            {"share_id": share_id},
            {"X-Share-Token": share_token},
        )
    except urllib.error.HTTPError:
        info = {}
    except Exception:
        info = {}
    if not info.get("file_infos"):
        raise NetdiskError(
            "拿到 share_token 但无法列文件（API 可能再次变更）。"
            "请用 netdisk_browser.py 或提供真实直链。"
        )

    files = []
    for item in (info.get("file_infos") or []):
        if item.get("type") == "file":
            files.append(NetdiskFile(item.get("name", "download"), item.get("url", ""),
                                     item.get("size"),
                                     {"User-Agent": USER_AGENT,
                                      "X-Share-Token": share_token,
                                      "Referer": "https://www.aliyundrive.com/"}))
    if not files:
        raise NetdiskError("阿里云盘分享里没有可下载文件（或需要登录 Cookie）")
    return files


# ---------------------------------------------------------------- Google Drive
def resolve_gdrive(url: str, code: Optional[str], cookie: Optional[str],
                   timeout: float) -> List[NetdiskFile]:
    """Google Drive public share → uc?export=download direct link."""
    m = re.search(r'/d/([A-Za-z0-9_-]+)', url)
    if not m:
        m = re.search(r'[?&]id=([A-Za-z0-9_-]+)', url)
    if not m:
        raise NetdiskError("无法从 Google Drive 链接提取文件 ID")
    fid = m.group(1)
    hdr = {"User-Agent": USER_AGENT}
    if cookie:
        hdr["Cookie"] = cookie
    try:
        meta_url = "https://www.googleapis.com/drive/v3/files/%s?alt=json&fields=name,size" % fid
        resp = urllib.request.urlopen(
            urllib.request.Request(meta_url, headers=hdr), timeout=timeout)
        meta = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        if exc.code in (401, 403):
            raise NetdiskError("Google Drive 文件不是公开的，请提供 --cookie 或改用直链")
        raise NetdiskError("Google Drive API HTTP %d" % exc.code)
    except Exception as exc:
        raise NetdiskError("Google Drive 解析失败：%s" % exc)
    name = meta.get("name", "download")
    size = int(meta["size"]) if meta.get("size") else None
    dl = "https://drive.usercontent.google.com/download?id=%s&export=download&confirm=t" % fid
    return [NetdiskFile(name, dl, size, hdr)]


# ---------------------------------------------------------------- OneDrive
def resolve_onedrive(url: str, code: Optional[str], cookie: Optional[str],
                     timeout: float) -> List[NetdiskFile]:
    """OneDrive / SharePoint public share link.

    Both 1drv.ms short links and onedrive.live.com full links ultimately carry
    a `resid` in the redirect chain. Appending `?download=1` to the resolved
    URL forces a file download instead of the web viewer.
    """
    hdr = {"User-Agent": USER_AGENT}
    if cookie:
        hdr["Cookie"] = cookie
    req = urllib.request.Request(url, headers=hdr)
    resp = urllib.request.urlopen(req, timeout=timeout)
    final = resp.geturl()
    resp.close()
    # short link final URL often already is the download endpoint
    if "download.aspx" in final.lower() or "download=1" in final.lower():
        return [NetdiskFile(os.path.basename(urllib.parse.urlparse(final).path) or "download",
                            final, None, hdr)]
    sep = "&" if "?" in final else "?"
    dl = final + sep + "download=1"
    name = "onedrive-download"
    m = re.search(r'[?&]resid=([^&]+)', final)
    if m:
        name = urllib.parse.unquote(m.group(1))
    return [NetdiskFile(name, dl, None, hdr)]


# ---------------------------------------------------------------- Dropbox
def resolve_dropbox(url: str, code: Optional[str], cookie: Optional[str],
                    timeout: float) -> List[NetdiskFile]:
    """Dropbox share link: swap dl=0 for dl=1 to get a direct download."""
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    # db.tt short links redirect to www.dropbox.com
    hdr = {"User-Agent": USER_AGENT}
    if cookie:
        hdr["Cookie"] = cookie
    try:
        resp = urllib.request.urlopen(urllib.request.Request(url, headers=hdr), timeout=timeout)
        final = resp.geturl()
        resp.close()
    except Exception:
        final = url
    # normalise host to dl.dropboxusercontent.com when possible
    dl = re.sub(r'([?&])dl=0', r'\1dl=1', final)
    if "dl=1" not in dl:
        dl += "&dl=1" if "?" in dl else "?dl=1"
    name = os.path.basename(urllib.parse.urlparse(final).path) or "dropbox-download"
    return [NetdiskFile(urllib.parse.unquote(name), dl, None, hdr)]


# ---------------------------------------------------------------- MEGA
def resolve_mega(url: str, code: Optional[str], cookie: Optional[str],
                 timeout: float) -> List[NetdiskFile]:
    """MEGA uses client-side encryption; the key lives in the URL fragment.

    No anonymous server-side API can decrypt it. Point users to the browser
    backend or the official MEGA app rather than pretending to resolve it.
    """
    raise NetdiskError(
        "MEGA 链接采用客户端加密（密钥在 URL 的 # 片段里），服务端无法直接解析。"
        "请用 netdisk_browser.py 浏览器后端在已登录的 MEGA 页面里拿直链，"
        "或用 MEGA 官方客户端。"
    )


# ---------------------------------------------------------------- pCloud
def resolve_pcloud(url: str, code: Optional[str], cookie: Optional[str],
                   timeout: float) -> List[NetdiskFile]:
    """pCloud public link → getdownloadlink API."""
    m = re.search(r'(?:link\.pcloud\.com|pcloud\.com/p/)([^/?#]+)', url)
    if not m:
        raise NetdiskError("无法从 pCloud 链接提取文件 ID")
    fid = m.group(1)
    api = "https://api.pcloud.com/getdownloadlink?code=%s" % urllib.parse.quote(fid)
    hdr = {"User-Agent": USER_AGENT}
    if cookie:
        hdr["Cookie"] = cookie
    try:
        resp = urllib.request.urlopen(urllib.request.Request(api, headers=hdr), timeout=timeout)
        data = json.loads(resp.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as exc:
        raise NetdiskError("pCloud API HTTP %d" % exc.code)
    except Exception as exc:
        raise NetdiskError("pCloud 解析失败：%s" % exc)
    if data.get("result") != 0:
        raise NetdiskError("pCloud 解析失败：%s" % data.get("error", "unknown"))
    return [NetdiskFile(data.get("filename", "pcloud-download"), data.get("host", "") + data.get("path", ""),
                        data.get("size"), hdr)]


def looks_like_spa(html: str) -> bool:
    """Heuristic: does this page look like a JS-rendered shell?"""
    low = html.lower()
    if "<script" not in low:
        return False
    # very little visible text but big JS bundles => SPA shell
    text = re.sub(r"<script[\s\S]*?</script>|<style[\s\S]*?</style>|<[^>]+>", " ", html)
    text = re.sub(r"\s+", " ", text).strip()
    has_bundle = bool(re.search(r'<script[^>]+src\s*=\s*["\'][^"\']+\.js', low))
    # an empty shell with scripts is SPA; also treat any page with almost no
    # visible text but a script tag as a JS shell
    return len(text) < 200 and has_bundle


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
        raise NetdiskError(
            "直链访问失败：%s。如果是需要 JS 渲染的页面，"
            "试试 netdisk_browser.py 后端。" % last_err
        )
    return [NetdiskFile(name or "download.bin", url, size, hdr)]


RESOLVERS = {
    "baidu": resolve_baidu,
    "quark": resolve_quark,
    "lanzou": resolve_lanzou,
    "aliyun": resolve_aliyun,
    "gdrive": resolve_gdrive,
    "onedrive": resolve_onedrive,
    "dropbox": resolve_dropbox,
    "mega": resolve_mega,
    "pcloud": resolve_pcloud,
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
