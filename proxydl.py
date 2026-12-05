#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""proxy-dl - reliable downloader for unreliable networks.

Pure standard library. Python 3.8+.
Features: explicit proxy, segmented parallel download, resume, HTTP Range
verification and repair, SHA-256 checking, retry with backoff.

v1.2.1 performance update:
  * streaming block transfer (constant memory, no whole-segment buffering)
  * mid-stream resume from the exact byte offset after a dropped connection
  * parallel verify/repair with per-thread file handles
  * throttled state writes (1s instead of once per segment)
  * EMA-smoothed speed display, per-thread HTTP openers
"""

from __future__ import annotations

import argparse
import hashlib
import http.client
import json
import os
import socket
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Dict, Iterator, List, Optional, Tuple

__version__ = "1.9.0"

USER_AGENT = "proxy-dl/%s (+https://github.com/WUBAT964/proxy-dl)" % __version__
STATE_SUFFIX = ".proxydl.json"
DEFAULT_CHUNK = 8 * 1024 * 1024      # 8 MiB - safe default across networks
MIN_CHUNK = 1 * 1024 * 1024          # never segment smaller than this
MAX_CHUNK = 64 * 1024 * 1024         # cap re-request size / resume granularity
TARGET_SEGMENTS = 1.5                # segments per worker: benchmark sweet spot


def default_workers() -> int:
    """Workers = logical CPU threads minus a safety reserve of 2-8.

    Leave headroom for the OS, the Web UI server and other apps:
      2/4 threads -> reserve 2,  8-32 -> reserve 4,  32+ -> reserve 8.
    Examples: 4->2, 8->4, 16->12, 32->28, 64->56, 256->248.

    No fixed ceiling — on a big machine the limit scales with actual threads.
    The effective count is clamped to the segment count at download time, so
    a small file never spawns idle threads even if this number is large.
    """
    try:
        cpu = os.cpu_count() or 2
    except Exception:
        cpu = 2
    if cpu <= 8:
        reserve = 2
    elif cpu <= 32:
        reserve = 4
    else:
        reserve = 8
    # Floor of 4: on a 4-core box cpu-2=2 would be slower than the measured
    # optimum (4 workers). The reserve is an upper bound, not a mandate to
    # starve small machines.
    return max(4, cpu - reserve)
DEFAULT_SEGMENT = 4 * 1024 * 1024    # 4 MiB
READ_BLOCK = 256 * 1024              # streaming block size; memory = O(READ_BLOCK * workers)
STATE_INTERVAL = 1.0                 # max state-file writes per second


class ProxyDLError(Exception):
    """User-facing error, printed without a traceback."""


class _StreamEOF(Exception):
    """Internal: response ended before the requested range was complete."""


class _Cancelled(Exception):
    """Internal: user requested cancellation from the GUI."""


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
    _speed: float = 0.0
    _last_t: float = field(default_factory=time.time, repr=False)
    _last_done: int = 0
    listener: object = field(default=None, repr=False)  # optional on_update(done,total,speed)
    quiet: bool = False  # True = no stderr progress rendering (UI owns progress)

    def add(self, n: int) -> None:
        with self._lock:
            self.done += n

    def reset(self, done: int) -> None:
        """Reset clock/counters after initialising resumed bytes."""
        with self._lock:
            self.done = done
            self._last_done = done
            self._last_t = time.time()
            self.start = self._last_t
            self._speed = 0.0

    def render(self, force: bool = False) -> None:
        now = time.time()
        with self._lock:
            if not force and now - self._last_render < 0.15:
                return
            self._last_render = now
            done = self.done
            dt = now - self._last_t
            if dt >= 0.1:
                instant = (done - self._last_done) / dt
                alpha = min(1.0, dt / (dt + 2.0))  # ~2s EMA time constant
                self._speed = (
                    self._speed + alpha * (instant - self._speed)
                    if self._speed else instant
                )
                self._last_done = done
                self._last_t = now
            speed = self._speed
            elapsed = now - self.start
        if self.listener is not None:
            try:
                self.listener(done, self.total, speed)
            except Exception:
                pass  # a broken UI listener must never kill the download
        if self.quiet:
            return  # UI has the progress bar; avoid flooding stderr / job logs
        pct = (done / self.total * 100) if self.total else 0.0
        filled = max(0, min(40, int(pct * 0.4)))
        bar = "[" + "#" * filled + "-" * (40 - filled) + "]"
        eta = ""
        if speed > 0 and self.total > done:
            secs = int((self.total - done) / speed)
            eta = " eta %02d:%02d" % (secs // 60, secs % 60)
        sys.stderr.write(
            "\r  %5.1f%% %s %s/%s  %s/s%s   "
            % (pct, bar, human(done), human(self.total), human(speed), eta)
        )
        sys.stderr.flush()

    def finish(self) -> None:
        if self.quiet:
            return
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


_TLS = threading.local()


def thread_opener(proxy: Optional[str], insecure: bool) -> urllib.request.OpenerDirector:
    """One opener per thread: avoids sharing handler state across workers."""
    op = getattr(_TLS, "opener", None)
    if op is None:
        op = build_opener(proxy, insecure)
        _TLS.opener = op
    return op


class PersistentFetcher:
    """Keep-alive HTTP(S) Range client with proxy CONNECT support.

    One instance per worker thread. Reuses the TCP/TLS connection across
    segments, which removes a handshake per segment -- the dominant cost on
    proxied downloads. Falls back to a fresh connection if the server closes
    it, and always resumes from the exact byte position.
    """

    def __init__(self, proxy: Optional[str], insecure: bool, timeout: float,
                 headers: Optional[Dict[str, str]] = None, retries: int = 5):
        self.proxy = proxy or os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") \
            or os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy")
        self.insecure = insecure
        self.timeout = timeout
        self.retries = retries
        self.headers = dict(headers or {})
        self._conn = None
        self._cache_key = None
        self._ctx = None
        if insecure:
            self._ctx = ssl.create_default_context()
            self._ctx.check_hostname = False
            self._ctx.verify_mode = ssl.CERT_NONE

    def _new_connection(self, url: str):
        p = urllib.parse.urlparse(url)
        host = p.hostname or ""
        port = p.port or (443 if p.scheme == "https" else 80)
        path_prefix = p.path or "/"
        if self.proxy:
            pp = urllib.parse.urlparse(self.proxy)
            ph = pp.hostname or ""
            pr = pp.port or (443 if pp.scheme == "https" else 80)
            if p.scheme == "https":
                conn = http.client.HTTPSConnection(
                    ph, pr, timeout=self.timeout,
                    context=self._ctx or ssl.create_default_context())
                conn.set_tunnel(host, port)
            else:
                conn = http.client.HTTPConnection(ph, pr, timeout=self.timeout)
            path_prefix = url  # absolute-form request target through proxy
        else:
            if p.scheme == "https":
                conn = http.client.HTTPSConnection(
                    host, port, timeout=self.timeout,
                    context=self._ctx or ssl.create_default_context())
            else:
                conn = http.client.HTTPConnection(host, port, timeout=self.timeout)
        return conn, path_prefix

    def _ensure(self, url: str):
        key = urllib.parse.urlparse(url).netloc
        if self._conn is None or self._cache_key != key:
            if self._conn is not None:
                try:
                    self._conn.close()
                except Exception:
                    pass
            conn, path = self._new_connection(url)
            # Connect eagerly so we can enlarge the socket buffers. On
            # high-bandwidth/high-latency links the default 64KB receive
            # window caps throughput at ~window/RTT; 1MB keeps the pipe full.
            try:
                conn.connect()
                sk = conn.sock
                if sk is not None:
                    sk.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024 * 1024)
                    sk.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 256 * 1024)
            except OSError:
                pass  # request() will reconnect with defaults if this failed
            self._conn, self._path = conn, path
            self._cache_key = key
        return self._conn, self._path

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None

    def stream(self, url: str, start: int, end: int) -> Iterator[Tuple[int, bytes]]:
        """Yield (offset, block); reconnect from current byte on drops."""
        pos = start
        attempt = 0
        while pos <= end:
            try:
                conn, base = self._ensure(url)
                hdr = dict(self.headers)
                hdr["Range"] = "bytes=%d-%d" % (pos, end)
                hdr.setdefault("User-Agent", USER_AGENT)
                hdr["Connection"] = "keep-alive"
                conn.request("GET", base, headers=hdr)
                resp = conn.getresponse()
                if resp.status != 206:
                    body = resp.read(512)
                    raise ProxyDLError(
                        "Range not honoured (HTTP %d): %s" % (resp.status, body[:80])
                    )
                while pos <= end:
                    data = resp.read(min(READ_BLOCK, end - pos + 1))
                    if not data:
                        raise _StreamEOF("connection closed at byte %d" % pos)
                    yield pos, data
                    pos += len(data)
                resp.read()  # drain so the connection can be reused
                return
            except (ProxyDLError,):
                self.close()
                raise
            except Exception as exc:
                attempt += 1
                self.close()  # connection state unknown after a failure
                if attempt > self.retries:
                    raise ProxyDLError(
                        "stream failed after %d retries at byte %d: %s"
                        % (self.retries, pos, exc)
                    )
                delay = min(2 ** (attempt - 1), 8)
                sys.stderr.write(
                    "\n  reconnect %d/%d at %s after %ds (%s)\n"
                    % (attempt, self.retries, human(pos), delay, exc)
                )
                sys.stderr.flush()
                time.sleep(delay)


def thread_fetcher(proxy: Optional[str], insecure: bool, timeout: float,
                   headers: Optional[Dict[str, str]] = None,
                   retries: int = 5) -> PersistentFetcher:
    """One persistent fetcher per worker thread."""
    f = getattr(_TLS, "fetcher", None)
    if f is None:
        f = PersistentFetcher(proxy, insecure, timeout, headers, retries)
        _TLS.fetcher = f
    return f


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
    extra_headers: Optional[Dict[str, str]] = None,
) -> RemoteInfo:
    """Detect size and Range support via HEAD, falling back to a 1-byte GET."""
    size: Optional[int] = None
    ranges = False
    etag = None
    lastmod = None
    final_url = url
    eh = dict(extra_headers or {})

    try:
        resp = http_open(opener, request(url, eh, method="HEAD"), timeout, retries, "HEAD")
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
            ph = dict(eh)
            ph["Range"] = "bytes=0-0"
            resp = http_open(
                opener,
                request(url, ph),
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


def adaptive_chunk(total: int, workers: int, requested: Optional[int] = None) -> int:
    """Pick a segment size that keeps all workers busy without excessive segments.

    Controlled benchmark (48MB, per-connection cap ~16MB/s, median of 5):
      workers=6:  6 segments 61 MB/s  vs 4 segments 44 MB/s
      workers=12: 8 segments 77 MB/s  vs 4 segments 44 MB/s
      workers=16: 8-24 segments 75-76 MB/s
    Too few segments leave workers idle; too many add state/scheduling cost.
    Target ~1.5 segments per worker. An explicit --chunk always wins.
    """
    if requested is not None:
        return requested
    if not total or not workers:
        return DEFAULT_CHUNK
    ideal = total // max(1, int(workers * TARGET_SEGMENTS))
    return max(MIN_CHUNK, min(MAX_CHUNK, ideal))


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


class StateWriter:
    """Throttled, thread-safe progress journal. At most 1 write/sec."""

    def __init__(self, path: str, meta: dict, interval: float = STATE_INTERVAL):
        self.path = path
        self.meta = dict(meta)
        self.interval = interval
        self.done: set = set(meta.get("done", []))
        self._lock = threading.Lock()
        self._last = 0.0

    def mark(self, index: int) -> None:
        with self._lock:
            self.done.add(index)
            now = time.time()
            if now - self._last >= self.interval:
                self._flush()

    def _flush(self) -> None:
        payload = dict(self.meta)
        payload["done"] = sorted(self.done)
        try:
            save_state(self.path, payload)
            self._last = time.time()
        except OSError as exc:
            sys.stderr.write("\n  warning: could not save progress state: %s\n" % exc)

    def flush(self) -> None:
        with self._lock:
            self._flush()


def iter_range(
    url: str,
    start: int,
    end: int,
    opener: urllib.request.OpenerDirector,
    timeout: float,
    retries: int,
    extra_headers: Optional[Dict[str, str]] = None,
) -> Iterator[Tuple[int, bytes]]:
    """Yield (absolute_offset, block) for [start, end] in bounded memory.

    If the connection dies mid-range, reconnect from the exact byte reached
    instead of re-downloading the whole segment.
    """
    pos = start
    attempt = 0
    while pos <= end:
        try:
            hdr = dict(extra_headers or {})
            hdr["Range"] = "bytes=%d-%d" % (pos, end)
            resp = opener.open(request(url, hdr), timeout=timeout)
            with resp:
                if resp.status != 206:
                    raise ProxyDLError(
                        "server did not honour Range (HTTP %d)" % resp.status
                    )
                while pos <= end:
                    data = resp.read(min(READ_BLOCK, end - pos + 1))
                    if not data:
                        raise _StreamEOF("connection closed at byte %d" % pos)
                    yield pos, data
                    pos += len(data)
            return
        except (ProxyDLError, urllib.error.HTTPError):
            raise
        except Exception as exc:
            attempt += 1
            if attempt > retries:
                raise ProxyDLError(
                    "stream failed after %d retries at byte %d: %s" % (retries, pos, exc)
                )
            delay = min(2 ** (attempt - 1), 8)
            sys.stderr.write(
                "\n  stream retry %d/%d at %s after %ds (%s)\n"
                % (attempt, retries, human(pos), delay, exc)
            )
            sys.stderr.flush()
            time.sleep(delay)


def _fetch_range(
    url: str,
    start: int,
    end: int,
    opener: urllib.request.OpenerDirector,
    timeout: float,
    retries: int,
) -> bytes:
    """Collect a small range into bytes (kept for callers that need it)."""
    buf = bytearray()
    for _pos, data in iter_range(url, start, end, opener, timeout, retries):
        buf.extend(data)
    return bytes(buf)


def _reporter(progress: Progress, stop: threading.Event) -> None:
    while not stop.is_set():
        progress.render()
        stop.wait(0.2)


def _check_proxy_support(proxy: Optional[str]) -> None:
    """Fail early with a clear message for unsupported proxy schemes."""
    p = proxy or os.environ.get("HTTPS_PROXY") or os.environ.get("https_proxy") \
        or os.environ.get("HTTP_PROXY") or os.environ.get("http_proxy")
    if p and urllib.parse.urlparse(p).scheme.lower().startswith("socks"):
        raise ProxyDLError(
            "SOCKS 代理不受支持（标准库无 SOCKS 客户端）。请改用 HTTP 代理，"
            "或安装 requests[socks] 后通过其他工具下载。"
        )


def _maybe_extract(path: str, args: argparse.Namespace) -> None:
    """Auto-extract a downloaded archive when --extract was requested."""
    if not getattr(args, "extract", False):
        return
    try:
        import extract
        if not extract.is_archive(path):
            print("  --extract given but file is not a recognised archive; skipped")
            return
        dest = getattr(args, "extract_dir", None) or None
        written = extract.extract(path, dest, keep=True)
        print("  extracted %d file(s) to %s" % (
            len(written), dest or (os.path.dirname(os.path.abspath(path)) or ".")
        ))
    except Exception as exc:
        print("  extraction failed: %s" % exc, file=sys.stderr)


def cmd_download(
    args: argparse.Namespace,
    on_update=None,
    cancel_event: Optional[threading.Event] = None,
) -> int:
    url = args.url
    _check_proxy_support(getattr(args, "proxy", None))
    # Default output goes into ./downloads next to the program. An explicit
    # -o (relative or absolute) is honoured as given.
    if args.output:
        out = args.output
    else:
        dldir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "downloads")
        os.makedirs(dldir, exist_ok=True)
        out = os.path.join(dldir, os.path.basename(urllib.parse.urlparse(url).path) or "download.bin")
    opener = build_opener(args.proxy, args.insecure)
    extra_headers = getattr(args, "headers", None) or None
    print("probing %s" % url)
    info = probe(url, opener, args.timeout, args.retries, extra_headers)
    if info.size is None:
        raise ProxyDLError("could not determine file size; use --no-parallel and try again")
    print("  size: %s | ranges: %s%s" % (
        human(info.size),
        "yes" if info.accept_ranges else "no",
        " | resume available" if info.accept_ranges else "",
    ))

    # Fixed default. Repeating the segment-count sweep with 7-run medians
    # showed adaptive sizing (target ~1.5 seg/worker) is actually SLOWER
    # (0.79x at 6 workers, 0.86x at 16) than plain 8MB on this machine:
    # smaller segments add state/scheduling overhead faster than they add
    # parallelism. Keep 8MB; --chunk lets users tune for their own network.
    chunk = getattr(args, "chunk", None) or DEFAULT_CHUNK
    ranges = split_ranges(info.size, chunk)
    parallel = info.accept_ranges and not args.no_parallel and len(ranges) > 1

    state = None
    if not args.no_resume:
        state = load_state(out)
        if state and (
            state.get("size") != info.size
            or state.get("url") != url
            or state.get("etag") != info.etag
            or state.get("chunk") != chunk          # different chunk => different segment map
            or state.get("version") != 1
        ):
            print("  existing state does not match remote; starting fresh")
            state = None

    raw_done = state.get("done", []) if state else []
    completed = {
        i for i in raw_done
        if isinstance(i, int) and 0 <= i < len(ranges)
    }
    parent = os.path.dirname(os.path.abspath(out))
    if parent and not os.path.isdir(parent):
        os.makedirs(parent, exist_ok=True)

    if not parallel:
        print("  mode: single stream")
        return _download_stream(url, out, info, opener, args, completed,
                                on_update=on_update, cancel_event=cancel_event)

    print("  mode: %d segments x %s | block %s" % (
        len(ranges), human(chunk), human(READ_BLOCK)
    ))
    if completed:
        print("  resuming: %d/%d segments already done" % (len(completed), len(ranges)))

    # Pre-allocate once; workers then use independent file handles (no seek lock).
    with open(out, "wb" if not os.path.exists(out) else "r+b") as fh:
        fh.truncate(info.size)

    resumed = sum(
        ranges[i][1] - ranges[i][0] + 1
        for i in completed if i < len(ranges)
    )
    progress = Progress(info.size, listener=on_update,
                        quiet=bool(getattr(args, "quiet", False)))
    progress.reset(resumed)
    progress.render(force=True)

    writer = StateWriter(out, {
        "version": 1,
        "url": url,
        "size": info.size,
        "etag": info.etag,
        "chunk": chunk,
        "done": sorted(completed),
    })

    failures: List[str] = []
    fail_lock = threading.Lock()
    stop = threading.Event()
    reporter_thread = threading.Thread(target=_reporter, args=(progress, stop), daemon=True)
    reporter_thread.start()

    use_ka = not bool(getattr(args, "no_keepalive", False))
    extra_headers = getattr(args, "headers", None) or None

    # --- streamed SHA-256: hash each segment as it arrives, in segment order,
    # so we never read the whole file back from disk (saves ~40s on 8GB).
    want_hash = bool(getattr(args, "sha256", None)) and not completed
    hasher = hashlib.sha256() if want_hash else None
    hash_buf: Dict[int, bytes] = {}
    hash_cond = threading.Condition()
    hash_next = [0]

    def feed_hash(index: int, blob: bytes) -> None:
        with hash_cond:
            hash_buf[index] = blob
            while hash_next[0] in hash_buf:
                hasher.update(hash_buf.pop(hash_next[0]))
                hash_next[0] += 1
            hash_cond.notify_all()

    def worker(index: int, start: int, end: int) -> None:
        try:
            seg_buf = bytearray() if hasher is not None else None
            pending = 0  # batch progress updates: 1 lock per ~1MB, not per block
            with open(out, "r+b") as fh:
                if use_ka:
                    fetcher = thread_fetcher(args.proxy, args.insecure,
                                             args.timeout, extra_headers, args.retries)
                    source = fetcher.stream(info.final_url, start, end)
                else:
                    op = thread_opener(args.proxy, args.insecure)
                    source = iter_range(info.final_url, start, end, op,
                                        args.timeout, args.retries, extra_headers)
                for pos, data in source:
                    if cancel_event is not None and cancel_event.is_set():
                        raise _Cancelled()
                    fh.seek(pos)
                    fh.write(data)
                    if seg_buf is not None:
                        seg_buf.extend(data)
                    pending += len(data)
                    if pending >= 1024 * 1024:
                        progress.add(pending)
                        pending = 0
            if pending:
                progress.add(pending)
            if seg_buf is not None:
                feed_hash(index, bytes(seg_buf))
            writer.mark(index)
        except _Cancelled:
            pass
        except Exception as exc:
            with fail_lock:
                failures.append("segment %d: %s" % (index, exc))

    try:
        todo = [(i, s, e) for i, (s, e) in enumerate(ranges) if i not in completed]
        # Never spawn more threads than there are segments to fetch. A small
        # file with 4 segments only needs 4 workers, even if the machine has
        # 128 cores — extra threads would just idle ("1 core working, 127
        # watching").
        effective_workers = max(1, min(int(args.workers), len(todo) or 1))
        with ThreadPoolExecutor(max_workers=effective_workers) as pool:
            futures = [pool.submit(worker, i, s, e) for i, s, e in todo]
            for fut in as_completed(futures):
                fut.result()
    finally:
        stop.set()
        reporter_thread.join(timeout=1)
        progress.finish()
        writer.flush()

    if cancel_event is not None and cancel_event.is_set():
        writer.flush()
        print("\ncancelled - progress saved, re-run to resume")
        return 130
    if failures:
        print("\n  %d segment(s) failed; state saved. Re-run to resume:" % len(failures))
        for msg in failures[:8]:
            print("    - " + msg)
        return 1

    if args.sha256:
        if hasher is not None and hash_next[0] == len(ranges):
            digest = hasher.hexdigest()  # computed during transfer, no disk re-read
        else:
            digest = sha256_file(out)    # resumed or partial -> read from disk
        if digest.lower() != args.sha256.lower():
            raise ProxyDLError("SHA-256 mismatch: got %s, expected %s" % (digest, args.sha256))
        print("  SHA-256 OK (streamed)" if hasher is not None and hash_next[0] == len(ranges)
              else "  SHA-256 OK")

    _maybe_extract(out, args)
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
    on_update=None,
    cancel_event: Optional[threading.Event] = None,
) -> int:
    """Fallback for servers without Range support."""
    existing = os.path.getsize(out) if os.path.exists(out) else 0
    mode = "ab" if (existing and not args.no_resume) else "wb"
    headers = {"Range": "bytes=%d-" % existing} if mode == "ab" else {}
    if args.sha256 and existing:
        headers["User-Agent"] = USER_AGENT
    # Ask the server for compressed transfer on a fresh single-stream download.
    # Range requests cannot use this: decompression changes byte offsets.
    if mode == "wb" and not getattr(args, "no_content_encoding", False):
        headers["Accept-Encoding"] = "gzip, deflate"
    resp = http_open(opener, request(url, headers), args.timeout, args.retries, "download")
    quiet = bool(getattr(args, "quiet", False))
    # Stream-decompress if the server actually used a content encoding.
    enc = resp.headers.get("Content-Encoding", "") if mode == "wb" else ""
    expected_total = 0 if enc else existing + int(resp.headers.get("Content-Length", 0))
    if enc:
        try:
            import extract
            stream = extract.stream_decompress(resp, enc)
        except Exception as exc:
            print("  content-decompress unavailable: %s" % exc, file=sys.stderr)
            stream = resp
    else:
        stream = resp
    with stream, open(out, mode) as fh:
        if mode == "ab" and resp.status != 206:
            raise ProxyDLError("server cannot resume; use --no-resume")
        # With Content-Encoding, Content-Length is the COMPRESSED size, not
        # the bytes we'll write. Show a byte counter instead of a bogus %.
        total = 0 if enc else existing + int(resp.headers.get("Content-Length", 0))
        if enc:
            print("  stream-decompress: %s" % enc)
        progress = Progress(total, listener=on_update, quiet=quiet)
        progress.reset(existing)
        progress.render(force=True)
        # streamed hash only when starting fresh; on resume we must re-read disk
        hasher = hashlib.sha256() if (args.sha256 and not existing) else None
        if hasher is not None and mode == "wb":
            pass  # hasher starts at byte 0, matching a fresh file
        pending = 0
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise _Cancelled()
            block = stream.read(READ_BLOCK)
            if not block:
                break
            fh.write(block)
            if hasher is not None:
                hasher.update(block)
            pending += len(block)
            if pending >= 1024 * 1024:
                progress.add(pending)
                pending = 0
            progress.render()
        if pending:
            progress.add(pending)
        progress.finish()
    if cancel_event is not None and cancel_event.is_set():
        print("\ncancelled - progress saved, re-run to resume")
        return 130
    # Integrity check: a server that closes early must NOT produce a silent
    # truncated "success". Uncompressed streams have an exact expected size.
    if expected_total:
        actual = os.path.getsize(out)
        if actual != expected_total:
            raise ProxyDLError(
                "incomplete download: got %s of %s bytes. "
                "Re-run to resume (the partial file was kept)."
                % (human(actual), human(expected_total))
            )
    if args.sha256:
        digest = hasher.hexdigest() if hasher is not None else sha256_file(out)
        if digest.lower() != args.sha256.lower():
            raise ProxyDLError("SHA-256 mismatch: got %s, expected %s" % (digest, args.sha256))
        print("  SHA-256 OK")
    _maybe_extract(out, args)
    clear_state(out)
    print("done: %s (%s)" % (out, human(total if total else os.path.getsize(out))))
    return 0


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for block in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def cmd_verify(
    args: argparse.Namespace,
    on_update=None,
    cancel_event: Optional[threading.Event] = None,
) -> int:
    """Compare a local file against the remote byte-by-byte via Range requests."""
    _check_proxy_support(getattr(args, "proxy", None))
    opener = build_opener(args.proxy, args.insecure)
    print("probing %s" % args.url)
    info = probe(args.url, opener, args.timeout, args.retries,
                 getattr(args, "headers", None) or None)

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
    workers = getattr(args, "workers", 6)
    seg = getattr(args, "segment", None) or DEFAULT_SEGMENT
    ranges = split_ranges(total, seg)
    print("  checking %d segments of %s with %d workers" % (len(ranges), human(seg), workers))

    # NOTE: do NOT truncate up front. If verification is cancelled or fails,
    # an early truncate would destroy data. We only trim at the very end, on
    # a fully successful repair.

    bad: List[Tuple[int, int, int]] = []
    repaired: List[str] = []
    errors: List[str] = []
    result_lock = threading.Lock()
    progress = Progress(total, listener=on_update,
                        quiet=bool(getattr(args, "quiet", False)))
    stop = threading.Event()
    reporter_thread = threading.Thread(target=_reporter, args=(progress, stop), daemon=True)
    reporter_thread.start()
    mode = "r+b" if args.repair else "rb"

    verify_ka = not bool(getattr(args, "no_keepalive", False))
    verify_headers = getattr(args, "headers", None) or None

    def check(index: int, start: int, end: int) -> None:
        try:
            with open(args.file, mode) as fh:
                if verify_ka:
                    fetcher = thread_fetcher(args.proxy, args.insecure,
                                             args.timeout, verify_headers, args.retries)
                    source = fetcher.stream(info.final_url, start, end)
                else:
                    op = thread_opener(args.proxy, args.insecure)
                    source = iter_range(info.final_url, start, end, op,
                                        args.timeout, args.retries, verify_headers)
                pending = 0
                for pos, data in source:
                    if cancel_event is not None and cancel_event.is_set():
                        raise _Cancelled()
                    fh.seek(pos)
                    local = fh.read(len(data))
                    if local != data:
                        if args.repair:
                            fh.seek(pos)
                            fh.write(data)
                            with result_lock:
                                repaired.append(
                                    "segment %d (%s @ %s)" % (index, human(len(data)), human(pos))
                                )
                        else:
                            with result_lock:
                                bad.append((start, end, pos))
                    pending += len(data)
                    if pending >= 1024 * 1024:
                        progress.add(pending)
                        pending = 0
                if pending:
                    progress.add(pending)
        except _Cancelled:
            pass
        except Exception as exc:
            with result_lock:
                errors.append("segment %d: %s" % (index, exc))
            progress.add(max(0, end - start + 1))

    try:
        # Clamp to segment count - no idle threads on small files.
        effective_workers = max(1, min(workers, len(ranges) or 1))
        with ThreadPoolExecutor(max_workers=effective_workers) as pool:
            futures = [pool.submit(check, i, s, e) for i, (s, e) in enumerate(ranges)]
            for fut in as_completed(futures):
                fut.result()
    finally:
        stop.set()
        reporter_thread.join(timeout=1)
        progress.finish()

    if cancel_event is not None and cancel_event.is_set():
        print("\ncancelled")
        return 130
    if errors:
        print("\n  %d segment(s) could not be checked:" % len(errors))
        for msg in errors[:8]:
            print("    - " + msg)
    if repaired:
        print("\nREPAIRED: %d segment(s) overwritten with remote bytes" % len(repaired))
        for msg in sorted(repaired)[:20]:
            print("    - " + msg)
    if bad:
        print("FAILED: %d/%d blocks differ (use --repair to fix)" % (len(bad), len(ranges)))
        return 1
    if errors:
        return 2
    # All segments verified successfully - now safe to trim any trailing bytes
    # from a previously longer local file (never do this before verification).
    if args.repair and info.size is not None and os.path.getsize(args.file) > info.size:
        try:
            with open(args.file, "r+b") as fh:
                fh.truncate(info.size)
        except OSError as exc:
            print("  warning: could not trim trailing bytes: %s" % exc, file=sys.stderr)
    if repaired:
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
               "  proxydl verify https://example.com/big.iso big.iso --repair -w 12\n"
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
    d.add_argument("-w", "--workers", type=positive_int, default=default_workers(), help="parallel segments (default: auto)")
    d.add_argument("--chunk", type=size_int, default=None,
                   help="segment size (default: 8m)")
    d.add_argument("--no-resume", action="store_true", help="ignore saved progress")
    d.add_argument("--no-parallel", action="store_true", help="single-stream download")
    d.add_argument("--no-keepalive", action="store_true",
                   help="disable HTTP connection reuse (for servers that break on keep-alive)")
    d.add_argument("--sha256", help="expected SHA-256 checksum")
    d.add_argument("--extract", action="store_true",
                   help="auto-extract the downloaded archive (zip/tar/gz/bz2/xz)")
    d.add_argument("--extract-dir", help="directory to extract into (default: alongside the file)")
    d.set_defaults(func=cmd_download)

    v = sub.add_parser("verify", aliases=["check"], parents=[common],
                       help="verify (and optionally repair) a file against the remote")
    v.add_argument("url")
    v.add_argument("file")
    v.add_argument("-w", "--workers", type=positive_int, default=default_workers(),
                   help="parallel verification workers (default: 6)")
    v.add_argument("--segment", type=size_int, default=None,
                   help="check segment size (default: 4m)")
    v.add_argument("--repair", action="store_true", help="overwrite bad segments with remote bytes")
    v.add_argument("--no-keepalive", action="store_true", help="disable HTTP connection reuse")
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
