"""Transfer engine: segmented parallel downloads with streaming writes."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import Dict, Iterator, List, Optional, Tuple

from pdl_core import (
    USER_AGENT, DEFAULT_CHUNK, READ_BLOCK, ProxyDLError, _StreamEOF, _Cancelled,
    RemoteInfo, human, build_opener, thread_opener, thread_fetcher,
    http_open, request, probe, split_ranges, adaptive_chunk,
)
from pdl_state import StateWriter, load_state, clear_state
from pdl_progress import Progress, _reporter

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
                # Seek to the segment start once: each worker opens its own
                # file handle with the cursor at 0. After that the stream is
                # strictly sequential, so a per-block fh.seek(pos) is pure
                # overhead (disk-write benchmark: 1859 -> 2482 MB/s). Only
                # seek again if the stream jumps (reconnect after a drop).
                fh.seek(start)
                expected = start
                for pos, data in source:
                    if cancel_event is not None and cancel_event.is_set():
                        raise _Cancelled()
                    if pos != expected:
                        fh.seek(pos)
                    fh.write(data)
                    expected = pos + len(data)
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


