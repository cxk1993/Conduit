"""N3 · 引用与大件的本机测试（127.0.0.1 本地 HTTP 服务 + 合成数据）。"""

import hashlib
import http.server
import tempfile
import threading
import unittest
from pathlib import Path

from reference import Refused, fetch, make_reference, origin, redact

PAYLOAD = b"conduit reference payload\n" * 100
SHA = hashlib.sha256(PAYLOAD).hexdigest()

ROUTES = {}


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        fn = ROUTES.get(self.path.split("?")[0])
        if fn is None:
            self.send_error(404)
            return
        fn(self)


def _range_start(h):
    rng = h.headers.get("Range")
    if not rng or not rng.startswith("bytes="):
        return None
    return int(rng[6:].split("-")[0])


def serve(data):
    def fn(h):
        start = _range_start(h) or 0
        if start:
            h.send_response(206)
            h.send_header("Content-Range", "bytes %d-%d/%d" % (start, len(data) - 1, len(data)))
            body = data[start:]
        else:
            h.send_response(200)
            body = data
        h.send_header("Content-Length", str(len(body)))
        h.end_headers()
        h.wfile.write(body)

    return fn


def truncate_once(data):
    """第一次只发一半就断；后来的请（带 Range）走 serve(data)。"""
    state = {"cut": False}

    def fn(h):
        if state["cut"]:
            serve(data)(h)
            return
        state["cut"] = True
        h.send_response(200)
        h.send_header("Content-Length", str(len(data)))
        h.end_headers()
        h.wfile.write(data[: len(data) // 2])
        h.wfile.flush()
        h.close_connection = True

    return fn


class ReferenceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.httpd.daemon_threads = True
        cls.port = cls.httpd.server_address[1]
        cls.base = "http://127.0.0.1:%d" % cls.port
        cls.allowed = [origin(cls.base)]
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def setUp(self):
        ROUTES.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.work = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def ref(self, path="/ok", **kw):
        return make_reference(self.base + path, sha256=SHA, size=len(PAYLOAD), **kw)

    def test_fetch_and_pinned_version(self):
        ROUTES["/ok"] = serve(PAYLOAD)
        r = fetch(self.ref(), self.work, self.allowed)
        self.assertEqual(r["state"], "stored")
        self.assertEqual((self.work / "objects" / SHA).read_bytes(), PAYLOAD)
        self.assertTrue((self.work / "tmp").exists())          # 临时区与对象区分开
        r2 = fetch(self.ref(), self.work, self.allowed)
        self.assertEqual(r2["state"], "present")                 # 已核验 → 不再取

    def test_same_url_changed_rejected(self):
        changed = b"X" * len(PAYLOAD)   # 同址换版：大小一样，内容不同
        ROUTES["/ok"] = serve(changed)
        with self.assertRaises(Refused):
            fetch(self.ref(), self.work, self.allowed)
        self.assertFalse((self.work / "objects" / SHA).exists())
        self.assertFalse((self.work / "tmp" / (SHA + ".part")).exists())

    def test_denied_and_missing(self):
        def deny(h):
            h.send_error(403)

        ROUTES["/deny"] = deny
        with self.assertRaisesRegex(Refused, "denied"):
            fetch(self.ref("/deny"), self.work, self.allowed)
        with self.assertRaisesRegex(Refused, "missing"):
            fetch(self.ref("/nope"), self.work, self.allowed)

    def test_too_big(self):
        ROUTES["/ok"] = serve(PAYLOAD)
        small = make_reference(self.base + "/ok", sha256=SHA, size=len(PAYLOAD) - 1)
        with self.assertRaisesRegex(Refused, "too_big"):
            fetch(small, self.work, self.allowed)
        self.assertFalse((self.work / "tmp" / (SHA + ".part")).exists())

    def test_redirect_off_allowlist_refused(self):
        def red(h):
            h.send_response(302)
            h.send_header("Location", "http://other.invalid/x")
            h.end_headers()

        ROUTES["/redir"] = red
        with self.assertRaises(Refused):
            fetch(self.ref("/redir"), self.work, self.allowed)

    def test_partial_then_resume(self):
        ROUTES["/trunc"] = truncate_once(PAYLOAD)
        r = fetch(self.ref("/trunc"), self.work, self.allowed)
        self.assertEqual(r["state"], "partial")
        self.assertGreater(r["bytes"], 0)
        self.assertFalse((self.work / "objects" / SHA).exists())
        r2 = fetch(self.ref("/trunc"), self.work, self.allowed)   # 带 Range 续传
        self.assertEqual(r2["state"], "stored")
        self.assertEqual((self.work / "objects" / SHA).read_bytes(), PAYLOAD)

    def test_origin_allowlist(self):
        ROUTES["/ok"] = serve(PAYLOAD)
        with self.assertRaisesRegex(Refused, "origin not allowed"):
            fetch(self.ref(), self.work, [("http", "example.invalid", 80)])

    def test_redact_strips_query(self):
        url = self.base + "/ok?token=SECRET"
        self.assertNotIn("SECRET", redact(url))
        self.assertEqual(redact(url), self.base + "/ok")

    def test_redact_drops_userinfo(self):
        url = "http://user:pass@127.0.0.1:%d/ok?token=SECRET" % self.port
        out = redact(url)
        self.assertNotIn("user", out)
        self.assertNotIn("pass", out)
        self.assertNotIn("SECRET", out)
        self.assertEqual(out, self.base + "/ok")

    def test_bad_port_is_refused(self):
        with self.assertRaises(Refused):
            origin("http://127.0.0.1:bad/ok")

    def test_corrupt_object_quarantined_and_refetched(self):
        ROUTES["/ok"] = serve(PAYLOAD)
        self.assertEqual(fetch(self.ref(), self.work, self.allowed)["state"], "stored")
        (self.work / "objects" / SHA).write_bytes(b"junk")     # 损坏
        r = fetch(self.ref(), self.work, self.allowed)          # 隔离后自动重取
        self.assertEqual(r["state"], "stored")
        self.assertEqual((self.work / "objects" / SHA).read_bytes(), PAYLOAD)
        self.assertTrue((self.work / "quarantine" / (SHA + ".corrupt")).exists())


if __name__ == "__main__":
    unittest.main(verbosity=2)
