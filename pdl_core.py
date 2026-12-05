"""Core protocol layer: constants, exceptions, HTTP connection reuse, probing."""
from __future__ import annotations

import os
import socket
import ssl
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import http.client
from dataclasses import dataclass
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

