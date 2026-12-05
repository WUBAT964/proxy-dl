"""Integrity verification: SHA-256 and byte-range compare/repair."""
from __future__ import annotations

import argparse
import hashlib
import os
import sys
import threading
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor, as_completed
from typing import List, Optional, Tuple

from pdl_core import (
    DEFAULT_SEGMENT, ProxyDLError, _Cancelled, human, build_opener,
    thread_fetcher, thread_opener, probe, split_ranges, adaptive_chunk,
    request, http_open,
)
from pdl_progress import Progress, _reporter

# iter_range lives in transfer; import it there (single source of truth)
from pdl_transfer import iter_range, _check_proxy_support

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


