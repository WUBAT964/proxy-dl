#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""netdisk_browser.py - optional JS-rendering backend for share pages.

For SPAs that pure HTTP cannot parse. Uses Playwright (or Selenium) if
installed; otherwise falls back to the built-in browser control bridge.

This is deliberately a SEPARATE script: the main proxy-dl exe stays
zero-dependency. Only install a browser driver when you actually need it.

Install (only if you need JS rendering):
    pip install playwright && playwright install chromium
Run:
    python netdisk_browser.py 'https://...' --wait 5 --out urls.json

Outputs a JSON list of candidate download URLs found after JS execution.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
from typing import List

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/122.0 Safari/537.36")


def extract_urls(text: str) -> List[str]:
    """Pull http(s) URLs out of rendered DOM / network log."""
    found = re.findall(r'https?://[^\s"\'<>\\]+', text)
    out = []
    for u in found:
        u = u.rstrip("),];}")
        # keep likely file/download links, skip trackers/analytics
        if any(x in u.lower() for x in ("download", "file", "cdn", ".mp4", ".zip",
                                        ".iso", ".pdf", ".rar", ".mkv", "uc?", "object")):
            out.append(u)
    return list(dict.fromkeys(out))


def with_playwright(url: str, wait: float, cookie: str | None,
                    headless: bool = True) -> str:
    from playwright.sync_api import sync_playwright  # type: ignore
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=headless)
        ctx = browser.new_context(user_agent=UA)
        if cookie:
            # cookie format: "k=v; k2=v2"
            cookies = []
            for part in cookie.split(";"):
                k, _, v = part.strip().partition("=")
                if k:
                    cookies.append({"name": k, "value": v,
                                    "url": url})
            if cookies:
                ctx.add_cookies(cookies)
        page = ctx.new_page()
        captured: List[str] = []
        page.on("response", lambda r: captured.append(r.url)
                if any(x in r.url.lower() for x in ("download", "file", "api", "cdn")) else None)
        page.goto(url, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(int(wait * 1000))
        # try to catch a download button click
        for sel in ('a[href*="download"]', "button:has-text('下载')",
                    "a:has-text('下载')", "[class*=download]"):
            try:
                if page.locator(sel).count() > 0:
                    page.locator(sel).first.click(timeout=3000)
                    page.wait_for_timeout(1500)
                    break
            except Exception:
                pass
        dom = page.content()
        browser.close()
        return dom + "\n" + "\n".join(captured)


def with_selenium(url: str, wait: float, cookie: str | None) -> str:
    from selenium import webdriver  # type: ignore
    from selenium.webdriver.chrome.options import Options  # type: ignore
    opts = Options()
    opts.add_argument("--headless=new")
    opts.add_argument("--user-agent=" + UA)
    drv = webdriver.Chrome(options=opts)
    if cookie:
        drv.get(url)
        for part in cookie.split(";"):
            k, _, v = part.strip().partition("=")
            if k:
                drv.add_cookie({"name": k, "value": v})
    drv.get(url)
    time.sleep(wait)
    logs = ""
    try:
        logs = "\n".join(str(e) for e in drv.get_log("performance"))
    except Exception:
        pass
    dom = drv.page_source
    drv.quit()
    return dom + "\n" + logs


def main(argv=None) -> int:
    p = argparse.ArgumentParser(
        description="JS-rendering backend: extract download links from SPA share pages",
        epilog="Install one of: pip install playwright && playwright install chromium\n"
               "           or: pip install selenium\n"
               "This is optional; the main proxy-dl works without it.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("url")
    p.add_argument("--wait", type=float, default=5.0, help="seconds to wait for JS")
    p.add_argument("--cookie", help="your own login cookie")
    p.add_argument("--backend", choices=["auto", "playwright", "selenium"], default="auto")
    p.add_argument("--headed", action="store_true", help="show browser window")
    p.add_argument("--out", help="write results to JSON file")
    a = p.parse_args(argv)

    text = ""
    if a.backend in ("auto", "playwright"):
        try:
            text = with_playwright(a.url, a.wait, a.cookie, headless=not a.headed)
        except ImportError:
            if a.backend == "playwright":
                print("playwright not installed", file=sys.stderr)
                return 2
        except Exception as exc:
            print("playwright failed: %s" % exc, file=sys.stderr)
    if not text and a.backend in ("auto", "selenium"):
        try:
            text = with_selenium(a.url, a.wait, a.cookie)
        except ImportError:
            print("no browser backend available. Install playwright or selenium.", file=sys.stderr)
            return 2
        except Exception as exc:
            print("selenium failed: %s" % exc, file=sys.stderr)
            return 3

    urls = extract_urls(text)
    result = {"source": a.url, "count": len(urls), "urls": urls}
    if a.out:
        with open(a.out, "w", encoding="utf-8") as fh:
            json.dump(result, fh, ensure_ascii=False, indent=2)
        print("wrote %d URL(s) to %s" % (len(urls), a.out))
    else:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if urls else 1


if __name__ == "__main__":
    sys.exit(main())
