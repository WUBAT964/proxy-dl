#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""proxy-dl - reliable downloader for unreliable networks.

Pure stdlib, Python 3.8+. Architecture since 2.0.0:
  pdl_core      - constants, HTTP connection reuse, probing, ranges
  pdl_state     - atomic resume-state persistence
  pdl_progress  - progress reporting (EMA speed, UI callback)
  pdl_transfer  - segmented parallel download engine
  pdl_verify    - SHA-256 + range verify/repair
  proxydl       - public API compatibility layer + CLI
"""
from __future__ import annotations

import argparse
import os
import sys
from typing import List, Optional

from pdl_core import (
    USER_AGENT, STATE_SUFFIX, DEFAULT_CHUNK, MIN_CHUNK, MAX_CHUNK,
    TARGET_SEGMENTS, DEFAULT_SEGMENT, READ_BLOCK, STATE_INTERVAL,
    default_workers, ProxyDLError, _StreamEOF, _Cancelled, RemoteInfo,
    human, build_opener, thread_opener, PersistentFetcher, thread_fetcher,
    http_open, request, probe, adaptive_chunk, split_ranges,
)
from pdl_state import state_path, load_state, save_state, clear_state, StateWriter
from pdl_progress import Progress, _reporter
from pdl_transfer import (
    iter_range, _fetch_range, _check_proxy_support, _maybe_extract,
    cmd_download, _download_stream,
)
from pdl_verify import sha256_file, cmd_verify, cmd_info

__version__ = "2.0.0"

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
