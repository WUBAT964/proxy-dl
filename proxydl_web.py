#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""proxy-dl Web UI - zero-dependency browser front-end.

Works on any machine with Python 3.8+ (no tkinter required).
Run:  python proxydl_web.py [--port 8765] [--no-browser]
Then open http://127.0.0.1:8765
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, Optional
from urllib.parse import parse_qs, urlparse

import proxydl
import netdisk
import cookie_helper


HERE = os.path.dirname(os.path.abspath(__file__))


def safe_basename(name: str, fallback: str = "download.bin") -> str:
    """Strip path components from a remote-supplied filename (zip-slip style)."""
    if not name:
        return fallback
    name = str(name).replace("\\", "/").split("/")[-1].split(":")[-1]
    name = "".join(c for c in name if ord(c) >= 32 and c not in '<>|"?*').strip()
    return name[:200] or fallback


JOBS: Dict[str, dict] = {}
JOB_LOCK = threading.Lock()
JOB_SEQ = [0]
HISTORY_LOCK = threading.Lock()
MAX_JOBS = 200

# --- queue scheduling ----------------------------------------------------
# Cap concurrent downloads so a burst from the browser extension doesn't
# spawn dozens of threads. Waiting jobs sit in "queued" state.
QUEUE_LOCK = threading.Semaphore(4)   # max simultaneous jobs; set via /api/config
QUEUE_SLOTS = [4]
QUEUE_STATE: Dict[str, str] = {}       # jid -> queued|running

# Global bandwidth cap (bytes/sec, 0 = unlimited). Enforced by a token
# bucket shared by all jobs so the extension's "speed limit" applies globally.
class _RateLimiter:
    def __init__(self):
        self.rate = 0            # bytes/s, 0 = unlimited
        self._tokens = 0.0
        self._lock = threading.Lock()
        self._last = time.time()

    def set(self, rate: int) -> None:
        with self._lock:
            self.rate = max(0, int(rate))
            self._last = time.time()

    def consume(self, n: int) -> None:
        if not self.rate:
            return
        while True:
            with self._lock:
                now = time.time()
                self._tokens = min(self.rate, self._tokens + (now - self._last) * self.rate)
                self._last = now
                if self._tokens >= n:
                    self._tokens -= n
                    return
                wait = (n - self._tokens) / self.rate
            time.sleep(min(wait, 0.5))


RATE = _RateLimiter()


def _history_path() -> str:
    return os.path.join(os.path.dirname(os.path.abspath(__file__)), ".history.json")


def append_history(entry: dict) -> None:
    """Keep the last 100 completed jobs in a local JSON file."""
    with HISTORY_LOCK:
        try:
            path = _history_path()
            items = []
            if os.path.exists(path):
                with open(path, "r", encoding="utf-8") as fh:
                    items = json.load(fh)
            items.insert(0, entry)
            del items[100:]
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as fh:
                json.dump(items, fh, ensure_ascii=False, indent=1)
            os.replace(tmp, path)
        except Exception:
            pass


def read_history() -> list:
    try:
        with open(_history_path(), "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:
        return []


def new_job() -> str:
    with JOB_LOCK:
        # bound memory: keep only the most recent jobs; polling an evicted job
        # returns 404 which the UI already handles.
        while len(JOBS) >= MAX_JOBS:
            JOBS.pop(next(iter(JOBS)))  # dict preserves insertion order
        JOB_SEQ[0] += 1
        jid = "job%d" % JOB_SEQ[0]
        JOBS[jid] = {
            "status": "running", "done": 0, "total": 0, "speed": 0.0,
            "logs": [], "rc": None, "cancel": threading.Event(), "mode": "",
        }
        return jid


def get_job(jid: str) -> Optional[dict]:
    with JOB_LOCK:
        return JOBS.get(jid)


def append_log(jid: str, text: str) -> None:
    job = get_job(jid)
    if job is None:
        return
    with JOB_LOCK:
        job["logs"].append(text.rstrip("\n"))
        if len(job["logs"]) > 500:
            del job["logs"][:-400]


class JobIO:
    """Redirect stdout/stderr into a job's log buffer."""

    def __init__(self, jid: str):
        self.jid = jid

    def write(self, s: str) -> None:
        if s and s.strip():
            append_log(self.jid, s)

    def flush(self) -> None:
        pass


DOWNLOAD_DIR = os.path.join(HERE, "downloads")


def resolve_output(raw: str) -> str:
    """Relative paths (including bare filenames) go into ./downloads.

    Absolute paths are left alone so "Save as" with a full path still works.
    """
    raw = (raw or "").strip()
    if not raw:
        os.makedirs(DOWNLOAD_DIR, exist_ok=True)
        return DOWNLOAD_DIR  # cmd_download derives the filename from URL
    if os.path.isabs(raw):
        return raw
    os.makedirs(DOWNLOAD_DIR, exist_ok=True)
    return os.path.join(DOWNLOAD_DIR, os.path.basename(raw.replace("\\", "/")))


def run_job(jid: str, data: dict) -> None:
    job = get_job(jid)
    if job is None:
        return
    mode = data.get("mode", "download")
    # Queue gate: wait for a free slot before actually starting the transfer.
    QUEUE_STATE[jid] = "queued"
    QUEUE_LOCK.acquire()
    try:
        if job.get("cancel") is not None and job["cancel"].is_set():
            return  # cancelled while waiting in the queue
        QUEUE_STATE[jid] = "running"
        common = dict(
            url=data.get("url", "").strip(),
            proxy=data.get("proxy") or None,
            insecure=bool(data.get("insecure")),
            timeout=float(data.get("timeout") or 60),
            retries=int(data.get("retries") or 5),
        )

        _last_done = [0]

        def on_update(done, total, speed):
            # Global rate limit: consume tokens for newly completed bytes.
            if RATE.rate:
                delta = max(0, done - _last_done[0])
                _last_done[0] = done
                if delta:
                    RATE.consume(delta)
            with JOB_LOCK:
                job["done"] = done
                job["total"] = total
                job["speed"] = speed

        if mode == "download":
            args = argparse.Namespace(
                **common,
                output=resolve_output(data.get("output", "")),
                workers=int(data.get("workers") or proxydl.default_workers()),
                chunk=(proxydl.size_int(str(data["chunk"]))
                       if data.get("chunk") else None),
                no_resume=not bool(data.get("resume", True)),
                no_parallel=False,
                sha256=data.get("sha256") or None,
                headers=data.get("headers") or None,
                extract=bool(data.get("extract")),
                extract_dir=data.get("extractDir") or None,
                quiet=True,  # progress goes to the UI, not the log buffer
            )
            func = proxydl.cmd_download
        elif mode == "verify":
            args = argparse.Namespace(
                **common,
                file=resolve_output(data.get("output", "")),
                workers=int(data.get("workers") or proxydl.default_workers()),
                segment=(proxydl.size_int(str(data["segment"]))
                         if data.get("segment") else None),
                repair=bool(data.get("repair")),
                sha256=data.get("sha256") or None,
                headers=data.get("headers") or None,
                quiet=True,
            )
            func = proxydl.cmd_verify
        else:
            args = argparse.Namespace(**common)
            func = proxydl.cmd_info

        old_out, old_err = sys.stdout, sys.stderr
        io = JobIO(jid)
        sys.stdout = sys.stderr = io  # type: ignore[assignment]
        try:
            rc = func(args, on_update=on_update, cancel_event=job["cancel"]) \
                if mode != "info" else func(args)
        finally:
            sys.stdout, sys.stderr = old_out, old_err
        with JOB_LOCK:
            job["rc"] = rc
            job["status"] = "cancelled" if rc == 130 else ("done" if rc == 0 else "failed")
            job["total"] = max(job["total"], 1)
            if rc == 0:
                job["done"] = job["total"]
        append_history({
            "time": time.strftime("%Y-%m-%d %H:%M:%S"),
            "mode": mode,
            "url": data.get("url", ""),
            "output": (resolve_output(data.get("output", ""))
                       if mode == "download" else data.get("output", "")),
            "status": job["status"],
            "bytes": job["done"],
        })
    except Exception as exc:
        append_log(jid, "error: %s" % exc)
        with JOB_LOCK:
            job["rc"] = 1
            job["status"] = "failed"
    finally:
        QUEUE_STATE.pop(jid, None)
        QUEUE_LOCK.release()


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _send(self, code: int, body: bytes, ctype: str) -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _json(self, obj, code: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self._send(code, body, "application/json; charset=utf-8")

    def do_GET(self) -> None:
        path = urlparse(self.path).path
        # Block cross-origin reads of local data (history, health, status).
        origin = self.headers.get("Origin")
        if origin:
            allowed = (
                origin.startswith("http://127.0.0.1:") or
                origin.startswith("http://localhost:") or
                origin.startswith("chrome-extension://") or
                origin.startswith("moz-extension://")
            )
            if not allowed:
                self._json({"error": "cross-origin request denied"}, 403)
                return
        if path in ("/", "/index.html"):
            try:
                with open(os.path.join(HERE, "webui.html"), "rb") as fh:
                    self._send(200, fh.read(), "text/html; charset=utf-8")
            except OSError as exc:
                self._json({"error": "webui.html missing: %s" % exc}, 500)
            return
        if path == "/api/status":
            q = parse_qs(urlparse(self.path).query)
            jid = q.get("job", [""])[0]
            job = get_job(jid)
            if job is None:
                self._json({"error": "unknown job"}, 404)
                return
            with JOB_LOCK:
                self._json({
                    "status": QUEUE_STATE.get(jid, job["status"]),
                    "done": job["done"],
                    "total": job["total"], "speed": job["speed"],
                    "rc": job["rc"], "logs": job["logs"][-200:],
                })
            return
        if path == "/api/health":
            self._json({"ok": True, "version": proxydl.__version__,
                        "rate": RATE.rate, "slots": QUEUE_SLOTS[0]})
            return
        if path == "/api/config":
            self._json({"rate": RATE.rate, "slots": QUEUE_SLOTS[0]})
            return
        if path == "/api/history":
            self._json(read_history())
            return
        self._json({"error": "not found"}, 404)

    def do_POST(self) -> None:
        path = urlparse(self.path).path

        # --- CSRF hardening -------------------------------------------------
        # A browser page on any site could otherwise POST here silently
        # (fetch with mode:'no-cors' + text/plain) and start downloads on the
        # user's machine. Two defences:
        #   1. require application/json -> forces a CORS preflight for cross-
        #      origin browser requests, which we don't answer (so blocked).
        #   2. reject cross-origin Origin headers that aren't our own UI or
        #      the browser extension (defence in depth, also covers no-cors).
        ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if ctype != "application/json":
            self._json({"error": "Content-Type must be application/json"}, 415)
            return
        origin = self.headers.get("Origin")
        if origin:
            allowed = (
                origin.startswith("http://127.0.0.1:") or
                origin.startswith("http://localhost:") or
                origin.startswith("chrome-extension://") or
                origin.startswith("moz-extension://")
            )
            if not allowed:
                self._json({"error": "cross-origin request denied"}, 403)
                return

        length = int(self.headers.get("Content-Length", 0))
        try:
            data = json.loads(self.rfile.read(length).decode("utf-8")) if length else {}
        except ValueError:
            self._json({"error": "invalid JSON"}, 400)
            return
        if path == "/api/start":
            if not data.get("url", "").startswith(("http://", "https://")):
                self._json({"error": "URL must start with http:// or https://"}, 400)
                return
            jid = new_job()
            threading.Thread(target=run_job, args=(jid, data), daemon=True).start()
            self._json({"job": jid})
            return
        if path == "/api/queue/batch":
            # Browser extension can submit many links at once; each becomes a
            # queued job and the semaphore paces them.
            items = data.get("items") if isinstance(data.get("items"), list) else []
            jobs = []
            for item in items[:100]:
                if not isinstance(item, dict):
                    continue
                u = str(item.get("url", ""))
                if not u.startswith(("http://", "https://")):
                    continue
                payload = dict(data)
                payload.pop("items", None)
                payload.update(item)
                jid = new_job()
                threading.Thread(target=run_job, args=(jid, payload), daemon=True).start()
                jobs.append(jid)
            self._json({"jobs": jobs, "count": len(jobs)})
            return
        if path == "/api/config":
            # rate in bytes/sec (0 = unlimited); slots 1-16.
            if "rate" in data:
                RATE.set(int(data.get("rate") or 0))
            if "slots" in data:
                slots = max(1, min(16, int(data.get("slots") or 4)))
                # Adjust the shared semaphore capacity in place.
                delta = slots - QUEUE_SLOTS[0]
                if delta > 0:
                    for _ in range(delta): QUEUE_LOCK.release()
                elif delta < 0:
                    for _ in range(-delta): QUEUE_LOCK.acquire(blocking=False)
                QUEUE_SLOTS[0] = slots
            self._json({"ok": True, "rate": RATE.rate, "slots": QUEUE_SLOTS[0]})
            return
        if path == "/api/cookie/auto":
            domain = (data.get("domain") or "").strip()
            drive = data.get("drive") or ""
            if not domain and not drive:
                self._json({"error": "specify domain or drive"}, 400)
                return
            try:
                if drive and not domain:
                    domain = cookie_helper.DRIVE_DOMAINS.get(drive, "")
                browser, header = cookie_helper.read_cookies(domain)
                self._json({"ok": True, "browser": browser, "cookie": header, "domain": domain})
            except cookie_helper.CookieError as exc:
                self._json({"error": str(exc)}, 400)
            return
        if path == "/api/cancel":
            job = get_job(data.get("job", ""))
            if job is None:
                self._json({"error": "unknown job"}, 404)
                return
            job["cancel"].set()
            self._json({"ok": True})
            return
        if path == "/api/netdisk/resolve":
            url = data.get("url", "").strip()
            if not url.startswith(("http://", "https://")):
                self._json({"error": "URL must start with http:// or https://"}, 400)
                return
            try:
                provider, files = netdisk.resolve(
                    url,
                    code=data.get("code") or None,
                    cookie=data.get("cookie") or None,
                    timeout=float(data.get("timeout") or 20),
                )
                self._json({
                    "provider": provider,
                    "files": [
                        {"name": safe_basename(f.name), "url": f.url, "size": f.size,
                         "headers": f.headers}
                        for f in files
                    ],
                })
            except netdisk.NetdiskError as exc:
                self._json({"error": str(exc)}, 400)
            return
        self._json({"error": "not found"}, 404)


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="proxy-dl browser UI")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--no-browser", action="store_true")
    args = p.parse_args(argv)
    srv = ThreadingHTTPServer((args.host, args.port), Handler)
    url = "http://%s:%d/" % (args.host, args.port)
    print("proxy-dl web UI: %s" % url)
    print("press Ctrl+C to stop")
    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
