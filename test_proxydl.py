#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for proxy-dl. Run: python -m unittest -v test_proxydl"""
import hashlib
import http.server
import io
import os
import shutil
import tempfile
import threading
import unittest

import proxydl


class FlakyHandler(http.server.BaseHTTPRequestHandler):
    """Sends a partial response on first byte-range request, then full data."""
    PAYLOAD = b""
    first_request = True
    lock = threading.Lock()

    def log_message(self, *args):
        pass

    def do_HEAD(self):
        self.send_response(200)
        self.send_header("Content-Length", str(len(self.PAYLOAD)))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("ETag", '"flaky"')
        self.end_headers()

    def do_GET(self):
        rng = self.headers.get("Range", "")
        spec = rng.split("=", 1)[1] if "=" in rng else "0-"
        a, _, b = spec.partition("-")
        start = int(a) if a else 0
        end = int(b) if b else len(self.PAYLOAD) - 1
        end = min(end, len(self.PAYLOAD) - 1)
        with FlakyHandler.lock:
            first = FlakyHandler.first_request
            if first:
                FlakyHandler.first_request = False
        data = self.PAYLOAD[start:end + 1]
        if first and len(data) > 20:
            data = data[:20]  # simulate a truncated response
        self.send_response(206)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Range", "bytes %d-%d/%d" % (start, start + len(data) - 1, len(self.PAYLOAD)))
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


class RangeHandler(http.server.BaseHTTPRequestHandler):
    """Minimal static handler with Range support, backed by PAYLOAD."""
    PAYLOAD = b""

    def log_message(self, *args):
        pass

    def _head(self, send_body):
        size = len(self.PAYLOAD)
        self.send_response(200)
        self.send_header("Content-Length", str(size))
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("ETag", '"test-etag"')
        self.end_headers()
        if send_body:
            self.wfile.write(self.PAYLOAD)

    def do_HEAD(self):
        self._head(False)

    def do_GET(self):
        rng = self.headers.get("Range")
        if not rng:
            return self._head(True)
        # bytes=start-end or bytes=start-
        spec = rng.split("=", 1)[1]
        if "-" in spec:
            a, b = spec.split("-", 1)
        else:
            a, b = spec, ""
        start = int(a) if a else 0
        end = int(b) if b else len(self.PAYLOAD) - 1
        end = min(end, len(self.PAYLOAD) - 1)
        chunk = self.PAYLOAD[start:end + 1]
        self.send_response(206)
        self.send_header("Content-Type", "application/octet-stream")
        self.send_header("Content-Range", "bytes %d-%d/%d" % (start, end, len(self.PAYLOAD)))
        self.send_header("Content-Length", str(len(chunk)))
        self.end_headers()
        self.wfile.write(chunk)


class ProxyDLTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="proxydl-test-")
        RangeHandler.PAYLOAD = bytes((i * 37 + 11) % 256 for i in range(300000))
        cls.expected_sha = hashlib.sha256(RangeHandler.PAYLOAD).hexdigest()
        cls.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), RangeHandler)
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = "http://127.0.0.1:%d/file.bin" % cls.port

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.out = os.path.join(self.tmp, "out_%s.bin" % id(self))

    def tearDown(self):
        for p in (self.out, self.out + proxydl.STATE_SUFFIX):
            if os.path.exists(p):
                os.remove(p)

    def _args(self, **kw):
        import argparse
        base = dict(
            url=self.url, output=self.out, proxy=None, insecure=False,
            timeout=10.0, retries=2, chunk=64000, workers=4,
            no_resume=False, no_parallel=False, sha256=None,
        )
        base.update(kw)
        return argparse.Namespace(**base)

    def test_probe(self):
        opener = proxydl.build_opener(None)
        info = proxydl.probe(self.url, opener, 10, 2)
        self.assertEqual(info.size, len(RangeHandler.PAYLOAD))
        self.assertTrue(info.accept_ranges)
        self.assertEqual(info.etag, '"test-etag"')

    def test_download_parallel(self):
        rc = proxydl.cmd_download(self._args())
        self.assertEqual(rc, 0)
        self.assertEqual(open(self.out, "rb").read(), RangeHandler.PAYLOAD)
        self.assertFalse(os.path.exists(self.out + proxydl.STATE_SUFFIX))

    def test_download_with_sha256(self):
        rc = proxydl.cmd_download(self._args(sha256=self.expected_sha))
        self.assertEqual(rc, 0)

    def test_download_bad_sha256(self):
        with self.assertRaises(proxydl.ProxyDLError):
            proxydl.cmd_download(self._args(sha256="0" * 64))

    def test_resume(self):
        # Pretend first two segments are already downloaded: write their bytes
        # and mark them done in the state file.
        chunk = 64000
        done_bytes = RangeHandler.PAYLOAD[:2 * chunk]
        with open(self.out, "wb") as fh:
            fh.write(done_bytes)
            fh.truncate(len(RangeHandler.PAYLOAD))
        state = {
            "version": 1, "url": self.url, "size": len(RangeHandler.PAYLOAD),
            "etag": '"test-etag"', "chunk": chunk, "done": [0, 1],
        }
        with open(self.out + proxydl.STATE_SUFFIX, "w", encoding="utf-8") as fh:
            import json
            json.dump(state, fh)
        rc = proxydl.cmd_download(self._args())
        self.assertEqual(rc, 0)
        self.assertEqual(open(self.out, "rb").read(), RangeHandler.PAYLOAD)

    def test_verify_ok(self):
        with open(self.out, "wb") as fh:
            fh.write(RangeHandler.PAYLOAD)
        import argparse
        args = argparse.Namespace(
            url=self.url, file=self.out, proxy=None, insecure=False,
            timeout=10.0, retries=2, segment=50000, repair=False, sha256=None,
        )
        self.assertEqual(proxydl.cmd_verify(args), 0)

    def test_verify_and_repair(self):
        corrupted = bytearray(RangeHandler.PAYLOAD)
        for i in range(1000, 1100):
            corrupted[i] ^= 0xFF
        for i in range(200000, 200100):
            corrupted[i] ^= 0xFF
        with open(self.out, "wb") as fh:
            fh.write(corrupted)
        import argparse
        args = argparse.Namespace(
            url=self.url, file=self.out, proxy=None, insecure=False,
            timeout=10.0, retries=2, segment=50000, repair=True, sha256=None,
        )
        self.assertEqual(proxydl.cmd_verify(args), 0)
        self.assertEqual(open(self.out, "rb").read(), RangeHandler.PAYLOAD)

    def test_verify_detects_without_repair(self):
        corrupted = bytearray(RangeHandler.PAYLOAD)
        corrupted[5000] ^= 0xFF
        with open(self.out, "wb") as fh:
            fh.write(corrupted)
        import argparse
        args = argparse.Namespace(
            url=self.url, file=self.out, proxy=None, insecure=False,
            timeout=10.0, retries=2, segment=50000, repair=False, sha256=None,
        )
        self.assertEqual(proxydl.cmd_verify(args), 1)

    def test_split_ranges(self):
        self.assertEqual(proxydl.split_ranges(10, 4), [(0, 3), (4, 7), (8, 9)])
        self.assertEqual(proxydl.split_ranges(0, 4), [])

    def test_verify_parallel_explicit(self):
        """Explicit workers argument (v1.1.0 parallel verify)."""
        with open(self.out, "wb") as fh:
            fh.write(RangeHandler.PAYLOAD)
        import argparse
        args = argparse.Namespace(
            url=self.url, file=self.out, proxy=None, insecure=False,
            timeout=10.0, retries=2, segment=30000, workers=8,
            repair=False, sha256=None,
        )
        self.assertEqual(proxydl.cmd_verify(args), 0)

    def test_stream_block_transfer(self):
        """Streaming iter_range yields bounded blocks with correct offsets."""
        op = proxydl.build_opener(None)
        blocks = list(proxydl.iter_range(self.url, 0, 99999, op, 10, 2))
        self.assertTrue(blocks)
        self.assertLessEqual(max(len(d) for _, d in blocks), proxydl.READ_BLOCK)
        self.assertEqual(blocks[0][0], 0)
        rebuilt = b"".join(d for _, d in blocks)
        self.assertEqual(rebuilt, RangeHandler.PAYLOAD[:100000])

    def test_stream_resumes_after_truncated_response(self):
        """Mid-stream EOF must resume from the exact byte, not restart."""
        FlakyHandler.PAYLOAD = RangeHandler.PAYLOAD
        FlakyHandler.first_request = True
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FlakyHandler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            url = "http://127.0.0.1:%d/flaky.bin" % srv.server_address[1]
            op = proxydl.build_opener(None)
            blocks = list(proxydl.iter_range(url, 0, 99999, op, 10, 3))
            rebuilt = b"".join(d for _, d in blocks)
            self.assertEqual(rebuilt, RangeHandler.PAYLOAD[:100000])
            # first chunk exactly 20 bytes proves the short response was detected
            self.assertEqual(len(blocks[0][1]), 20)
        finally:
            srv.shutdown()
            srv.server_close()


if __name__ == "__main__":
    unittest.main(verbosity=2)
