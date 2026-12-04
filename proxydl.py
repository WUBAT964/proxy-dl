#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""proxy-dl - reliable downloader for unreliable networks.

Pure standard library. Python 3.8+.
Features: explicit proxy, segmented parallel download, resume, HTTP Range
verification and repair, SHA-256 checking, retry with backoff.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

__version__ = "1.0.0"

USER_AGENT = "proxy-dl/%s (+https://github.com/WUBAT964/proxy-dl)" % __version__
STATE_SUFFIX = ".proxydl.json"
DEFAULT_CHUNK = 8 * 1024 * 1024      # 8 MiB
DEFAULT_SEGMENT = 4 * 1024 * 1024    # 4 MiB
MIN_RANGE_SIZE = 1024 * 1024         # don't segment files smaller than 1 MiB


class ProxyDLError(Exception):
    """User-facing error, printed without a traceback."""


@dataclass
class RemoteInfo:
    url: str
    size: Optional[int]
    accept_ranges: bool
    etag: Optional[str]
    last_modified: Optional[str]
    final_url: str


@dataclass
class Progress:
    total: int
    done: int = 0
    start: float = field(default_factory=time.time)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _last_render: float = 0.0

    def add(self, n: int) -> None:
        with self._lock:
            self.done += n

    def snapshot(self) -> Tuple[int, float]:
        with self._lock:
            return self.done, time.time() - self.start

    def render(self, force: bool = False) -> None:
        now = time.time()
        if not force and now - self._last_render < 0.15:
            return
        self._last_render = now
        done, elapsed = self.snapshot()
        pct = (done / self.total * 100) if self.total else 0.0
        speed = done / elapsed if elapsed > 0 else 0.0
        filled = int(pct * 0.4)
        bar = "[" + "#" * filled + "-" * (40 - filled) + "]"
        eta = ""
        if speed > 0 and self.total > done:
            secs = int((self.total - done) / speed)
            eta = " eta %02d:%02d" % (secs // 60, secs % 60)
        sys.stderr.write(
            "\r  %5.1f%% %s %s/%s  %s/s%s   "
            % (
                pct,
                bar,
                human(done),
                human(self.total),
                human(speed),
                eta,
            )
        )
        sys.stderr.flush()

    def finish(self) -> None:
        self.render(force=True)
        sys.stderr.write("\n")
        sys.stderr.flush()


def human(n: float) -> str:
    n = float(n)
    for unit in ("B", "K", "M", "G", "T"):
        if abs(n) < 1024:
            return "%d%s" % (n, unit) if unit == "B" else "%.1f%s" % (n, unit)
        n /= 1024
    return "%.1fP" % n


def build_opener(proxy: Optional[str], insecure: bool = False) -> urllib.request.OpenerDirector:
    """Build an opener. If proxy is None, honour environment proxy variables."""
    handlers: list = []
    if proxy:
        handlers.append(urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    else:
        handlers.append(urllib.request.ProxyHandler())  # reads HTTP(S)_PROXY env
    if insecure:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        handlers.append(urllib.request.HTTPSHandler(context=ctx))
    handlers.append(urllib.request.HTTPHandler())
    return urllib.request.build_opener(*handlers)


def http_open(
    opener: urllib.request.OpenerDirector,
    req: urllib.request.Request,
    timeout: float,
    retries: int,
    what: str,
):
    """Open a request with retry + exponential backoff on transient failures."""
    last: Optional[Exception] = None
    for attempt in range(retries + 1):
        try:
            return opener.open(req, timeout=timeout)
        except urllib.error.HTTPError:
            raise  # HTTP status errors are deterministic, don't retry here
        except Exception as exc:  # socket timeout, reset, proxy errors...
            last = exc
            if attempt < retries:
                delay = min(2 ** attempt, 8)
                sys.stderr.write(
                    "\n  retry %d/%d for %s after %ds (%s)\n"
                    % (attempt + 1, retries, what, delay, exc)
                )
                sys.stderr.flush()
                time.sleep(delay)
    raise ProxyDLError("failed to %s after %d retries: %s" % (what, retries, last))


def request(url: str, headers: Optional[Dict[str, str]] = None, method: Optional[str] = None):
    h = {"User-Agent": USER_AGENT}
    if headers:
        h.update(headers)
    return urllib.request.Request(url, headers=h, method=method)


def probe(
    url: str,
    opener: urllib.request.OpenerDirector,
    timeout: float,
    retries: int,
) -> RemoteInfo:
    """Detect size and Range support via HEAD, falling back to a 1-byte GET."""
    size: Optional[int] = None
    ranges = False
    etag = None
    lastmod = None
    final_url = url

    try:
        resp = http_open(opener, request(url, method="HEAD"), timeout, retries, "HEAD")
        with resp:
            final_url = resp.geturl()
            etag = resp.headers.get("ETag")
            lastmod = resp.headers.get("Last-Modified")
            ranges = resp.headers.get("Accept-Ranges", "").lower() == "bytes"
            cl = resp.headers.get("Content-Length")
            if cl:
                size = int(cl)
    except urllib.error.HTTPError as exc:
        if exc.code not in (403, 405, 501):
            raise ProxyDLError("HEAD failed with HTTP %d" % exc.code)

    if size is None or not ranges:
        # Some servers lie about HEAD or omit Accept-Ranges. Probe with GET.
        try:
            resp = http_open(
                opener,
                request(url, {"Range": "bytes=0-0"}),
                timeout,
                retries,
                "range probe",
            )
            with resp:
                final_url = resp.geturl()
                etag = etag or resp.headers.get("ETag")
                lastmod = lastmod or resp.headers.get("Last-Modified")
                cr = resp.headers.get("Content-Range", "")
                if resp.status == 206 and "/" in cr and size is None:
                    try:
                        size = int(cr.rsplit("/", 1)[1])
                    except ValueError:
                        pass
                if resp.status == 206:
                    ranges = True
                elif size is None:
                    cl = resp.headers.get("Content-Length")
                    size = int(cl) if cl else None
        except urllib.error.HTTPError as exc:
            if exc.code != 416:  # 416 = empty file, size 0
                raise ProxyDLError("range probe failed with HTTP %d" % exc.code)

    return RemoteInfo(url, size, ranges, etag, lastmod, final_url)


def split_ranges(total: int, chunk: int) -> List[Tuple[int, int]]:
    """Return inclusive (start, end) byte ranges."""
    result = []
    start = 0
    while start < total:
        end = min(start + chunk - 1, total - 1)
        result.append((start, end))
        start = end + 1
    return result


def state_path(path: str) -> str:
    return path + STATE_SUFFIX


def load_state(path: str) -> Optional[dict]:
    try:
        with open(state_path(path), "r", encoding="utf-8") as fh:
            return json.load(fh)
    except (OSError, ValueError):
        return None


def save_state(path: str, state: dict) -> None:
    tmp = state_path(path) + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(state, fh, separators=(",", ":"))
    os.replace(tmp, state_path(path))


def clear_state(path: str) -> None:
    try:
        os.remove(state_path(path))
    except OSError:
        pass


def _fetch_range(
    url: str,
    start: int,
    end: int,
    opener: urllib.request.OpenerDirector,
    timeout: float,
    retries: int,
) -> bytes:
    resp = http_open(
        opener,
        request(url, {"Range": "bytes=%d-%d" % (start, end)}),
        timeout,
        retries,
        "bytes %d-%d" % (start, end),
    )
    with resp:
        if resp.status != 206:
            raise ProxyDLError("server did not honour Range (HTTP %d)" % resp.status)
        return resp.read()


def cmd_download(args: argparse.Namespace) -> int:
    url = args.url
    out = args.output or os.path.basename(urllib.parse.urlparse(url).path) or "download.bin"
    opener = build_opener(args.proxy, args.insecure)
    print("probing %s" % url)
    info = probe(url, opener, args.timeout, args.retries)
    if info.size is None:
        raise ProxyDLError("could not determine file size; use --no-parallel and try again")
    print("  size: %s | ranges: %s%s" % (
        human(info.size),
        "yes" if info.accept_ranges else "no",
        " | resume available" if info.accept_ranges else "",
    ))

    chunk = args.chunk
    ranges = split_ranges(info.size, chunk)
    parallel = info.accept_ranges and not args.no_parallel and len(ranges) > 1

    state = None
    if not args.no_resume:
        state = load_state(out)
        if state and (
            state.get("size") != info.size
            or state.get("url") != url
            or state.get("etag") != info.etag
        ):
            print("  existing state does not match remote; starting fresh")
            state = None

    completed = set(state.get("done", [])) if state else set()
    parent = os.path.dirname(os.path.abspath(out))
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)

    if not parallel:
        print("  mode: single stream")
        return _download_stream(url, out, info, opener, args, completed)

    print("  mode: %d segments x %s" % (len(ranges), human(chunk)))
    if completed:
        print("  resuming: %d/%d segments already done" % (len(completed), len(ranges)))

    mode = "r+b" if os.path.exists(out) else "wb"
    with open(out, mode) as fh:
        fh.truncate(info.size)
        progress = Progress(info.size)
        # Count resumed bytes.
        for i in completed:
            if i < len(ranges):
                s, e = ranges[i]
                progress.add(e - s + 1)
        progress.render(force=True)

        lock = threading.Lock()
        state_lock = threading.Lock()
        failures: List[str] = []

        def worker(index: int, start: int, end: int) -> None:
            try:
                data = _fetch_range(info.final_url, start, end, opener, args.timeout, args.retries)
                expected = end - start + 1
                if len(data) != expected:
                    raise ProxyDLError("segment %d: got %d bytes, expected %d" % (index, len(data), expected))
                with lock:
                    fh.seek(start)
                    fh.write(data)
                progress.add(len(data))
                with state_lock:
                    completed.add(index)
                    save_state(out, {
                        "version": 1,
                        "url": url,
                        "size": info.size,
                        "etag": info.etag,
                        "chunk": chunk,
                        "done": sorted(completed),
                    })
            except Exception as exc:
                failures.append("segment %d: %s" % (index, exc))

        todo = [(i, s, e) for i, (s, e) in enumerate(ranges) if i not in completed]
        stop = threading.Event()

        def reporter():
            while not stop.is_set():
                progress.render()
                stop.wait(0.2)

        reporter_thread = threading.Thread(target=reporter, daemon=True)
        reporter_thread.start()
        try:
            with ThreadPoolExecutor(max_workers=args.workers) as pool:
                futures = [pool.submit(worker, i, s, e) for i, s, e in todo]
                for fut in as_completed(futures):
                    fut.result()
        finally:
            stop.set()
            reporter_thread.join(timeout=1)
            progress.finish()

        if failures:
            print("\n  %d segment(s) failed; state saved. Re-run to resume:" % len(failures))
            for msg in failures[:8]:
                print("    - " + msg)
            return 1

        fh.flush()
        os.fsync(fh.fileno())

    if args.sha256:
        digest = sha256_file(out)
        if digest.lower() != args.sha256.lower():
            raise ProxyDLError("SHA-256 mismatch: got %s, expected %s" % (digest, args.sha256))
        print("  SHA-256 OK")

    clear_state(out)
    print("done: %s (%s)" % (out, human(info.size)))
    return 0


def _download_stream(
    url: str,
    out: str,
    info: RemoteInfo,
    opener: urllib.request.OpenerDirector,
    args: argparse.Namespace,
    completed: set,
) -> int:
    """Fallback for servers without Range support."""
    existing = os.path.getsize(out) if os.path.exists(out) else 0
    mode = "ab" if (existing and not args.no_resume) else "wb"
    headers = {"Range": "bytes=%d-" % existing} if mode == "ab" else {}
    resp = http_open(opener, request(url, headers), args.timeout, args.retries, "download")
    with resp, open(out, mode) as fh:
        if mode == "ab" and resp.status != 206:
            raise ProxyDLError("server cannot resume; use --no-resume")
        total = existing + int(resp.headers.get("Content-Length", 0))
        progress = Progress(total)
        progress.add(existing)
        progress.render(force=True)
        while True:
            block = resp.read(64 * 1024)
            if not block:
                break
            fh.write(block)
            progress.add(len(block))
            progress.render()
        progress.finish()
    if args.sha256:
        digest = sha256_file(out)
        if digest.lower() != args.sha256.lower():
            raise ProxyDLError("SHA-256 mismatch: got %s, expected %s" % (digest, args.sha256))
        print("  SHA-256 OK")
    clear_state(out)
    print("done: %s (%s)" % (out, human(total)))
    return 0


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def cmd_verify(args: argparse.Namespace) -> int:
    """Compare a local file against the remote byte-by-byte via Range requests."""
    opener = build_opener(args.proxy, args.insecure)
    print("probing %s" % args.url)
    info = probe(args.url, opener, args.timeout, args.retries)

    if not os.path.exists(args.file):
        raise ProxyDLError("local file not found: %s" % args.file)
    local_size = os.path.getsize(args.file)

    if args.sha256:
        digest = sha256_file(args.file)
        print("  local SHA-256: %s" % digest)
        if digest.lower() == args.sha256.lower():
            print("OK: checksum matches")
            return 0
        print("  checksum mismatch - falling back to range comparison")

    if not info.accept_ranges:
        raise ProxyDLError("server does not support Range; cannot verify remotely")

    if info.size is not None and local_size != info.size and not args.repair:
        raise ProxyDLError(
            "size mismatch: local %s, remote %s (use --repair to fix)"
            % (human(local_size), human(info.size or 0))
        )

    total = info.size if info.size is not None else local_size
    seg = args.segment
    ranges = split_ranges(total, seg)
    print("  checking %d segments of %s" % (len(ranges), human(seg)))

    bad: List[Tuple[int, int, int]] = []
    repaired_count = 0
    errors: List[str] = []
    progress = Progress(total)

    for i, (start, end) in enumerate(ranges):
        try:
            remote = _fetch_range(info.final_url, start, end, opener, args.timeout, args.retries)
        except Exception as exc:
            errors.append("segment %d: %s" % (i, exc))
            progress.add(end - start + 1)
            continue
        with open(args.file, "r+b") as fh:
            fh.seek(start)
            local = fh.read(len(remote))
        if local != remote:
            if args.repair:
                with open(args.file, "r+b") as fh:
                    fh.seek(start)
                    fh.write(remote)
                    fh.flush()
                repaired_count += 1
                print("  repaired segment %d (%s @ %d)" % (i, human(len(remote)), start))
            else:
                bad.append((start, end, len(remote)))
        progress.add(end - start + 1)
        progress.render()
    progress.finish()

    if errors:
        print("\n  %d segment(s) could not be checked:" % len(errors))
        for msg in errors[:8]:
            print("    - " + msg)
    if repaired_count:
        print("\nREPAIRED: %d segment(s) overwritten with remote bytes" % repaired_count)
    if bad:
        print("FAILED: %d/%d segments differ (use --repair to fix)" % (len(bad), len(ranges)))
        return 1
    if errors:
        return 2
    if repaired_count:
        return 0
    print("OK: all %d segments match" % len(ranges))
    return 0


def cmd_info(args: argparse.Namespace) -> int:
    opener = build_opener(args.proxy, args.insecure)
    info = probe(args.url, opener, args.timeout, args.retries)
    print("URL:           %s" % info.final_url)
    print("Size:          %s" % (human(info.size) if info.size is not None else "unknown"))
    print("Range support: %s" % ("yes" if info.accept_ranges else "no"))
    print("ETag:          %s" % (info.etag or "-"))
    print("Last-Modified: %s" % (info.last_modified or "-"))
    return 0


def positive_int(value: str) -> int:
    try:
        n = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be an integer")
    if n <= 0:
        raise argparse.ArgumentTypeError("must be > 0")
    return n


def size_int(value: str) -> int:
    value = value.strip().lower()
    units = {"b": 1, "k": 1024, "m": 1024 ** 2, "g": 1024 ** 3}
    try:
        if value[-1] in units:
            return int(float(value[:-1]) * units[value[-1]])
        return int(value)
    except (ValueError, IndexError):
        raise argparse.ArgumentTypeError("use e.g. 8388608, 8m, 512k")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="proxydl",
        description="Reliable downloads through unreliable networks.",
        epilog="Examples:\n"
               "  proxydl download https://example.com/big.iso -o big.iso --proxy http://127.0.0.1:8080\n"
               "  proxydl verify https://example.com/big.iso big.iso --repair\n"
               "  proxydl info https://example.com/big.iso",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version="proxydl " + __version__)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--proxy", help="proxy URL, e.g. http://127.0.0.1:8080 (default: env vars)")
    common.add_argument("--insecure", action="store_true", help="skip TLS certificate verification")
    common.add_argument("--timeout", type=float, default=60.0, help="per-request timeout in seconds (default: 60)")
    common.add_argument("--retries", type=positive_int, default=5, help="retries per segment (default: 5)")

    sub = parser.add_subparsers(dest="command", required=True)

    d = sub.add_parser("download", aliases=["get"], parents=[common], help="download a file")
    d.add_argument("url")
    d.add_argument("-o", "--output", help="output path (default: basename of URL)")
    d.add_argument("-w", "--workers", type=positive_int, default=6, help="parallel segments (default: 6)")
    d.add_argument("--chunk", type=size_int, default=DEFAULT_CHUNK, help="segment size (default: 8m)")
    d.add_argument("--no-resume", action="store_true", help="ignore saved progress")
    d.add_argument("--no-parallel", action="store_true", help="single-stream download")
    d.add_argument("--sha256", help="expected SHA-256 checksum")
    d.set_defaults(func=cmd_download)

    v = sub.add_parser("verify", aliases=["check"], parents=[common],
                       help="verify (and optionally repair) a file against the remote")
    v.add_argument("url")
    v.add_argument("file")
    v.add_argument("--segment", type=size_int, default=DEFAULT_SEGMENT, help="check segment size (default: 4m)")
    v.add_argument("--repair", action="store_true", help="overwrite bad segments with remote bytes")
    v.add_argument("--sha256", help="check local checksum first")
    v.set_defaults(func=cmd_verify)

    i = sub.add_parser("info", parents=[common], help="show remote file metadata")
    i.add_argument("url")
    i.set_defaults(func=cmd_info)
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.func(args)
    except ProxyDLError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\ninterrupted - progress saved, re-run to resume", file=sys.stderr)
        return 130
    except urllib.error.HTTPError as exc:
        print("error: HTTP %d %s" % (exc.code, exc.reason), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
