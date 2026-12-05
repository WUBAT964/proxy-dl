#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""extract.py - auto-extraction for downloaded archives.

Pure standard library. Supports: zip, tar, tar.gz, tgz, tar.bz2, tar.xz,
.gz, .bz2, .xz, .zst (only if the zstandard module is installed).

Security: guards against path traversal (zip-slip / tar-slip) and absolute
paths inside archives.
"""

from __future__ import annotations

import bz2
import gzip
import lzma
import os
import sys
import tarfile
import zipfile
from typing import List, Optional


class ExtractError(Exception):
    """User-facing extraction error."""


ARCHIVE_EXTS = (
    ".zip", ".tar", ".tar.gz", ".tgz", ".tar.bz2", ".tbz2",
    ".tar.xz", ".txz", ".gz", ".bz2", ".xz", ".zst", ".rar",
)


def is_archive(path: str) -> bool:
    low = path.lower()
    return any(low.endswith(ext) for ext in ARCHIVE_EXTS)


def _safe_target(base: str, name: str) -> str:
    """Resolve an archive member to a path strictly inside base."""
    # normalise separators and strip drive/UNC prefixes
    name = name.replace("\\", "/")
    if name.startswith("/") or (len(name) > 1 and name[1] == ":"):
        raise ExtractError("压缩包含绝对路径，拒绝解压: %s" % name)
    target = os.path.abspath(os.path.join(base, name))
    base_abs = os.path.abspath(base)
    if not (target == base_abs or target.startswith(base_abs + os.sep)):
        raise ExtractError("压缩包含路径穿越，拒绝解压: %s" % name)
    return target


def archive_kind(path: str) -> str:
    low = path.lower()
    if low.endswith(".zip"):
        return "zip"
    if low.endswith((".tar.gz", ".tgz", ".tar.bz2", ".tbz2",
                     ".tar.xz", ".txz", ".tar")):
        return "tar"
    if low.endswith(".gz"):
        return "gzip"
    if low.endswith(".bz2"):
        return "bz2"
    if low.endswith(".xz"):
        return "xz"
    if low.endswith(".zst"):
        return "zst"
    if low.endswith(".rar"):
        return "rar"
    return ""


def _find_rar_backend() -> Optional[tuple]:
    """Find an available RAR extractor: rarfile+unrar, 7z, or unrar binary."""
    import shutil
    # 7-Zip first: it handles RAR3/RAR5 natively and is the most common on
    # Windows. rarfile alone needs an unrar binary backend, so it's a fallback.
    p = shutil.which("7z") or shutil.which("7za") or shutil.which("7zr")
    if p:
        return ("7z", p)
    for candidate in (
        r"C:\Program Files\7-Zip\7z.exe",
        r"C:\Program Files (x86)\7-Zip\7z.exe",
    ):
        if os.path.exists(candidate):
            return ("7z", candidate)
    for name in ("unrar", "unrar-free", "bsdtar"):
        p = shutil.which(name)
        if p:
            return (name, p)
    for candidate in (
        r"C:\Program Files\WinRAR\UnRAR.exe",
        r"C:\Program Files\WinRAR\WinRAR.exe",
    ):
        if os.path.exists(candidate):
            return ("unrar", candidate)
    # rarfile module still needs an unrar/bsdtar backend, but list it so the
    # error message can hint at installing one.
    try:
        import rarfile  # type: ignore
        return ("rarfile", rarfile)
    except Exception:
        pass
    return None


def _extract_rar(path: str, dest: str) -> List[str]:
    """Extract a RAR archive with whatever backend is available."""
    import shutil
    import subprocess
    backend = _find_rar_backend()
    if backend is None:
        raise ExtractError(
            "解压 RAR 需要外部工具。请安装 7-Zip（https://www.7-zip.org/）"
            "或 pip install rarfile + unrar，然后重试。"
        )
    kind, tool = backend
    written: List[str] = []
    if kind == "rarfile":
        with tool.RarFile(path) as rf:  # type: ignore[union-attr]
            for info in rf.infolist():
                if info.isdir():
                    continue
                target = _safe_target(dest, info.filename)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with rf.open(info) as src, open(target, "wb") as dst:
                    while True:
                        chunk = src.read(1024 * 1024)
                        if not chunk:
                            break
                        dst.write(chunk)
                written.append(target)
        return written
    if kind == "7z":
        # extract to a temp dir first, then validate paths and move
        import tempfile
        # unique temp dir; must be on the same filesystem as dest for os.replace
        tmp = tempfile.mkdtemp(prefix=".rar_tmp_", dir=os.path.dirname(os.path.abspath(dest)) or ".")
        try:
            cmd = [tool, "x", "-y", "-o" + tmp, path]  # type: ignore[list-item]
            res = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
            if res.returncode != 0:
                raise ExtractError("7z 解压失败: %s" % (res.stderr or res.stdout)[:200])
            for root, dirs, files in os.walk(tmp):
                for f in files:
                    src = os.path.join(root, f)
                    rel = os.path.relpath(src, tmp)
                    target = _safe_target(dest, rel)
                    os.makedirs(os.path.dirname(target), exist_ok=True)
                    os.replace(src, target)
                    written.append(target)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        return written
    # unrar / unrar-free / bsdtar
    cmd = [tool, "x", "-y", path, dest + os.sep]  # type: ignore[list-item]
    res = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
    if res.returncode != 0:
        raise ExtractError("unrar 解压失败: %s" % (res.stderr or res.stdout)[:200])
    for root, dirs, files in os.walk(dest):
        for f in files:
            written.append(os.path.join(root, f))
    return written


def extract(path: str, dest: Optional[str] = None, keep: bool = False) -> List[str]:
    """Extract an archive. Returns list of output paths.

    dest defaults to the archive's directory. `keep=False` deletes the
    archive after a successful extraction.
    """
    if not os.path.exists(path):
        raise ExtractError("文件不存在: %s" % path)
    kind = archive_kind(path)
    if not kind:
        raise ExtractError("不支持的压缩格式: %s" % path)
    dest = dest or os.path.dirname(os.path.abspath(path)) or "."
    os.makedirs(dest, exist_ok=True)
    written: List[str] = []

    if kind == "rar":
        import shutil
        import subprocess
        written.extend(_extract_rar(path, dest))
    elif kind == "zip":
        with zipfile.ZipFile(path) as zf:
            for info in zf.infolist():
                if info.is_dir():
                    continue
                target = _safe_target(dest, info.filename)
                os.makedirs(os.path.dirname(target), exist_ok=True)
                with zf.open(info) as src, open(target, "wb") as dst:
                    while True:
                        chunk = src.read(1024 * 1024)
                        if not chunk:
                            break
                        dst.write(chunk)
                written.append(target)
    elif kind == "tar":
        with tarfile.open(path, "r:*") as tf:
            for member in tf.getmembers():
                if not (member.isfile() or member.isdir()):
                    continue  # skip symlinks / devices - security
                target = _safe_target(dest, member.name)
                if member.isdir():
                    os.makedirs(target, exist_ok=True)
                    continue
                os.makedirs(os.path.dirname(target), exist_ok=True)
                src = tf.extractfile(member)
                if src is None:
                    continue
                with src, open(target, "wb") as dst:
                    while True:
                        chunk = src.read(1024 * 1024)
                        if not chunk:
                            break
                        dst.write(chunk)
                written.append(target)
    else:
        # single-file streams: gzip / bz2 / xz / zst
        opener = {
            "gzip": gzip.open,
            "bz2": bz2.open,
            "xz": lzma.open,
        }.get(kind)
        base = os.path.basename(path)
        for ext in ARCHIVE_EXTS:
            if base.lower().endswith(ext):
                base = base[:-len(ext)]
                break
        out = base or "extracted"
        target = os.path.join(dest, out)
        if kind == "zst":
            try:
                import zstandard  # type: ignore
            except ImportError:
                raise ExtractError("解压 .zst 需要：pip install zstandard")
            with open(path, "rb") as src, zstandard.ZstdDecompressor().stream_reader(src) as r, \
                    open(target, "wb") as dst:
                while True:
                    chunk = r.read(1024 * 1024)
                    if not chunk:
                        break
                    dst.write(chunk)
        else:
            with opener(path, "rb") as src, open(target, "wb") as dst:  # type: ignore[operator]
                while True:
                    chunk = src.read(1024 * 1024)
                    if not chunk:
                        break
                    dst.write(chunk)
        written.append(target)

    if keep is False:
        try:
            os.remove(path)
        except OSError:
            pass
    return written


def stream_decompress(resp, encoding: str):
    """Wrap a response stream for HTTP Content-Encoding decompression.

    Returns an object with .read(n) and context-manager support.
    """
    enc = (encoding or "").lower().strip()
    if enc == "gzip":
        return gzip.GzipFile(fileobj=resp, mode="rb")
    if enc == "deflate":
        # deflate may be raw or zlib-wrapped
        import zlib
        class DeflateReader:
            def __init__(self, r):
                self.r = r
                self.buf = b""
                self.d = zlib.decompressobj()
                self.raw = None
            def read(self, n=-1):
                while len(self.buf) < n and n > 0:
                    data = self.r.read(65536)
                    if not data:
                        break
                    try:
                        self.buf += self.d.decompress(data)
                    except zlib.error:
                        if self.raw is None:
                            self.raw = zlib.decompressobj(-zlib.MAX_WBITS)
                        self.buf += self.raw.decompress(data)
                if n < 0:
                    out, self.buf = self.buf, b""
                    return out
                out, self.buf = self.buf[:n], self.buf[n:]
                return out
            def __enter__(self): return self
            def __exit__(self, *a): return False
        return DeflateReader(resp)
    if enc == "br":
        try:
            import brotli  # type: ignore
        except ImportError:
            raise ExtractError("服务器返回 br 压缩，需要：pip install brotli")
        class BrotliReader:
            def __init__(self, r):
                self.r = r
                self.d = brotli.Decompressor()
                self.buf = b""
            def read(self, n=-1):
                while not self.buf:
                    data = self.r.read(65536)
                    if not data:
                        break
                    self.buf += self.d.process(data)
                if n < 0:
                    out, self.buf = self.buf, b""
                    return out
                out, self.buf = self.buf[:n], self.buf[n:]
                return out
            def __enter__(self): return self
            def __exit__(self, *a): return False
        return BrotliReader(resp)
    return resp  # identity


def cli(argv=None) -> int:
    import argparse
    p = argparse.ArgumentParser(description="Extract an archive safely")
    p.add_argument("file")
    p.add_argument("-d", "--dest", help="destination directory")
    p.add_argument("--keep", action="store_true", help="keep the archive")
    a = p.parse_args(argv)
    try:
        out = extract(a.file, a.dest, keep=a.keep)
    except ExtractError as exc:
        print("error: %s" % exc, file=sys.stderr)
        return 1
    print("extracted %d file(s):" % len(out))
    for f in out[:20]:
        print("  " + f)
    return 0


if __name__ == "__main__":
    sys.exit(cli())
