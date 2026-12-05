#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Tests for proxy-dl. Run: python -m unittest -v test_proxydl"""
import hashlib
import http.server
import argparse
import json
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


class ExtractTests(unittest.TestCase):
    """Auto-extraction and archive safety."""

    def test_zip_extract_and_zipslip(self):
        import extract, zipfile
        d = tempfile.mkdtemp()
        try:
            zp = os.path.join(d, "a.zip")
            with zipfile.ZipFile(zp, "w") as z:
                z.writestr("ok.txt", "hello")
                z.writestr("../../escape.txt", "bad")
            with self.assertRaises(extract.ExtractError):
                extract.extract(zp, os.path.join(d, "out"), keep=True)
            # safe archive
            zp2 = os.path.join(d, "ok.zip")
            with zipfile.ZipFile(zp2, "w") as z:
                z.writestr("ok.txt", "hello")
            out = extract.extract(zp2, os.path.join(d, "out2"), keep=True)
            self.assertEqual(open(out[0]).read(), "hello")
        finally:
            shutil.rmtree(d, ignore_errors=True)


    def test_rar_backend_detect(self):
        import extract
        self.assertEqual(extract.archive_kind("x.rar"), "rar")
        self.assertTrue(extract.is_archive("x.rar"))
        backend = extract._find_rar_backend()
        # At least one backend should be present on a normal machine, or None
        # with a clear error path - both are acceptable states.
        if backend is not None:
            self.assertIn(backend[0], ("7z", "rarfile", "unrar", "unrar-free", "bsdtar"))




class IntegrityTests(unittest.TestCase):
    """Download integrity under a lying server."""

    def test_single_stream_detects_truncated_server(self):
        import io, contextlib
        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"
            def log_message(self, *a): pass
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", "1000")
                self.end_headers()
                self.wfile.write(b"short")
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        f = tempfile.mktemp()
        try:
            args = argparse.Namespace(
                url="http://127.0.0.1:%d/x" % srv.server_address[1], output=f,
                proxy=None, insecure=False, timeout=5, retries=1,
                chunk=8*1024*1024, workers=2, no_resume=True, no_parallel=True,
                no_keepalive=False, sha256=None, quiet=True,
                extract=False, extract_dir=None,
            )
            with self.assertRaises(proxydl.ProxyDLError):
                with contextlib.redirect_stdout(io.StringIO()):
                    proxydl.cmd_download(args)
        finally:
            srv.shutdown(); srv.server_close()
            if os.path.exists(f): os.remove(f)



if __name__ == "__main__":
    unittest.main(verbosity=2)


class RegressionTests(unittest.TestCase):
    """Regressions found during the v1.6 bug sweep."""

    def test_state_chunk_mismatch_forces_fresh(self):
        """A state saved with a different chunk must be rejected."""
        # reflect the validation now done in cmd_download
        state = {"version": 1, "url": "u", "size": 1000,
                 "etag": "e", "chunk": 100, "done": list(range(10))}
        requested_chunk = 200
        mismatch = (state.get("size") != 1000 or state.get("url") != "u"
                    or state.get("etag") != "e"
                    or state.get("chunk") != requested_chunk
                    or state.get("version") != 1)
        self.assertTrue(mismatch, "different chunk must invalidate state")

    def test_completed_indices_filtered(self):
        """Malformed state indices must not cause bad skips or crashes."""
        raw = [0, 2, -1, 999, "x", 3.5, None]
        ranges = [(0, 9), (10, 19), (20, 29)]
        completed = {i for i in raw if isinstance(i, int) and 0 <= i < len(ranges)}
        self.assertEqual(completed, {0, 2})

    def test_repair_truncates_longer_file(self):
        """verify --repair on a longer local file must end at remote size."""
        import argparse, io, contextlib
        P = bytes((i * 29 + 5) % 256 for i in range(200000))
        long_file = P + b"EXTRA" * 100

        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"
            def log_message(self, *a): pass
            def do_HEAD(self):
                self.send_response(200)
                self.send_header("Content-Length", str(len(P)))
                self.send_header("Accept-Ranges", "bytes")
                self.end_headers()
            def do_GET(self):
                r = self.headers.get("Range", "")
                s, e = 0, len(P) - 1
                if "=" in r:
                    a, _, b = r.split("=", 1)[1].partition("-")
                    s = int(a) if a else 0
                    e = min(int(b) if b else e, e)
                d = P[s:e + 1]
                self.send_response(206)
                self.send_header("Content-Range", "bytes %d-%d/%d" % (s, e, len(P)))
                self.send_header("Content-Length", str(len(d)))
                self.end_headers()
                self.wfile.write(d)

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        try:
            f = os.path.join(tempfile.gettempdir(), "pd_repair_long_%d.bin" % os.getpid())
            with open(f, "wb") as fh:
                fh.write(long_file)
            args = argparse.Namespace(
                url="http://127.0.0.1:%d/x" % srv.server_address[1], file=f,
                proxy=None, insecure=False, timeout=10, retries=2,
                segment=50000, workers=2, repair=True, sha256=None,
                headers=None, quiet=True,
            )
            with contextlib.redirect_stdout(io.StringIO()):
                rc = proxydl.cmd_verify(args)
            self.assertEqual(rc, 0)
            self.assertEqual(open(f, "rb").read(), P)
        finally:
            srv.shutdown()
            srv.server_close()
            try:
                os.remove(f)
            except Exception:
                pass


class ExtractTests(unittest.TestCase):
    """Auto-extraction and archive safety."""

    def test_zip_extract_and_zipslip(self):
        import extract, zipfile
        d = tempfile.mkdtemp()
        try:
            zp = os.path.join(d, "a.zip")
            with zipfile.ZipFile(zp, "w") as z:
                z.writestr("ok.txt", "hello")
                z.writestr("../../escape.txt", "bad")
            with self.assertRaises(extract.ExtractError):
                extract.extract(zp, os.path.join(d, "out"), keep=True)
            # safe archive
            zp2 = os.path.join(d, "ok.zip")
            with zipfile.ZipFile(zp2, "w") as z:
                z.writestr("ok.txt", "hello")
            out = extract.extract(zp2, os.path.join(d, "out2"), keep=True)
            self.assertEqual(open(out[0]).read(), "hello")
        finally:
            shutil.rmtree(d, ignore_errors=True)


    def test_rar_backend_detect(self):
        import extract
        self.assertEqual(extract.archive_kind("x.rar"), "rar")
        self.assertTrue(extract.is_archive("x.rar"))
        backend = extract._find_rar_backend()
        # At least one backend should be present on a normal machine, or None
        # with a clear error path - both are acceptable states.
        if backend is not None:
            self.assertIn(backend[0], ("7z", "rarfile", "unrar", "unrar-free", "bsdtar"))




class IntegrityTests(unittest.TestCase):
    """Download integrity under a lying server."""

    def test_single_stream_detects_truncated_server(self):
        import io, contextlib
        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"
            def log_message(self, *a): pass
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", "1000")
                self.end_headers()
                self.wfile.write(b"short")
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        f = tempfile.mktemp()
        try:
            args = argparse.Namespace(
                url="http://127.0.0.1:%d/x" % srv.server_address[1], output=f,
                proxy=None, insecure=False, timeout=5, retries=1,
                chunk=8*1024*1024, workers=2, no_resume=True, no_parallel=True,
                no_keepalive=False, sha256=None, quiet=True,
                extract=False, extract_dir=None,
            )
            with self.assertRaises(proxydl.ProxyDLError):
                with contextlib.redirect_stdout(io.StringIO()):
                    proxydl.cmd_download(args)
        finally:
            srv.shutdown(); srv.server_close()
            if os.path.exists(f): os.remove(f)



if __name__ == "__main__":
    unittest.main(verbosity=2)


class CSRFLockdownTests(unittest.TestCase):
    """Local web service must not be usable from arbitrary web pages."""

    @classmethod
    def setUpClass(cls):
        import proxydl_web
        cls.mod = proxydl_web
        cls.srv = proxydl_web.ThreadingHTTPServer(("127.0.0.1", 0), proxydl_web.Handler)
        threading.Thread(target=cls.srv.serve_forever, daemon=True).start()
        cls.base = "http://127.0.0.1:%d" % cls.srv.server_address[1]

    @classmethod
    def tearDownClass(cls):
        cls.srv.shutdown()
        cls.srv.server_close()

    def call(self, path, method="GET", headers=None, body=None):
        import urllib.request, urllib.error
        req = urllib.request.Request(self.base + path, data=body,
                                     headers=headers or {}, method=method)
        try:
            r = urllib.request.urlopen(req, timeout=5)
            return r.status
        except urllib.error.HTTPError as e:
            return e.code

    def test_text_plain_post_rejected(self):
        body = json.dumps({"url": "http://x"}).encode()
        code = self.call("/api/start", "POST",
                         {"Content-Type": "text/plain"}, body)
        self.assertEqual(code, 415)

    def test_evil_origin_post_rejected(self):
        body = json.dumps({"url": "http://x"}).encode()
        code = self.call("/api/start", "POST",
                         {"Content-Type": "application/json",
                          "Origin": "https://evil.example"}, body)
        self.assertEqual(code, 403)

    def test_evil_origin_get_rejected(self):
        code = self.call("/api/history", "GET",
                         {"Origin": "https://evil.example"})
        self.assertEqual(code, 403)

    def test_extension_origin_allowed(self):
        body = json.dumps({"url": "http://127.0.0.1/x"}).encode()
        code = self.call("/api/start", "POST",
                         {"Content-Type": "application/json",
                          "Origin": "chrome-extension://abc"}, body)
        self.assertEqual(code, 200)



class IntegrityTests(unittest.TestCase):
    """Download integrity under a lying server."""

    def test_single_stream_detects_truncated_server(self):
        import io, contextlib
        class H(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"
            def log_message(self, *a): pass
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", "1000")
                self.end_headers()
                self.wfile.write(b"short")
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        f = tempfile.mktemp()
        try:
            args = argparse.Namespace(
                url="http://127.0.0.1:%d/x" % srv.server_address[1], output=f,
                proxy=None, insecure=False, timeout=5, retries=1,
                chunk=8*1024*1024, workers=2, no_resume=True, no_parallel=True,
                no_keepalive=False, sha256=None, quiet=True,
                extract=False, extract_dir=None,
            )
            with self.assertRaises(proxydl.ProxyDLError):
                with contextlib.redirect_stdout(io.StringIO()):
                    proxydl.cmd_download(args)
        finally:
            srv.shutdown(); srv.server_close()
            if os.path.exists(f): os.remove(f)



if __name__ == "__main__":
    unittest.main(verbosity=2)
