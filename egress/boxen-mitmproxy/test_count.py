# egress/boxen-mitmproxy/test_count.py
# The upload watch on a decrypted request (addon.Boxen._count), with
# mitmproxy's own test flows: what it counts before the request goes, and a
# body of no declared length, as HTTP/2 sends one, counted as it streams.
# Run: python -m unittest discover -s egress/boxen-mitmproxy (with mitmproxy).

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from mitmproxy.test import tflow  # noqa: E402

import addon  # noqa: E402
import uploads  # noqa: E402


class Count(unittest.TestCase):
    def setUp(self):
        self.lines = []
        self.watch = uploads.UploadWatch({"default": 1000}, True, lambda m, **f: self.lines.append(f))
        self.boxen = addon.Boxen(None, "enforce", self.watch, None)
        self.t = addon.Tunnel("api.example.com", 443, "api.example.com:443")

    def flow(self, headers):
        f = tflow.tflow()
        f.request.headers.clear()
        for k, v in headers:
            f.request.headers.add(k, v)
        return f

    def test_declared_length_counted_up_front(self):
        f = self.flow([("Host", "api.example.com"), ("Content-Length", "500")])
        self.boxen._count(f, self.t)
        self.assertIsNone(f.response)
        self.assertGreater(self.t.bytes_out, 500)
        f = self.flow([("Host", "api.example.com"), ("Content-Length", "900")])
        self.boxen._count(f, self.t)
        self.assertEqual(f.response.status_code, 413, "past the limit with the cap on: refused before it goes")

    def test_no_declared_length_streams_through_the_watch(self):
        # Neither Content-Length nor Transfer-Encoding: an HTTP/2 request.
        for headers in ([("Host", "api.example.com")], [("Host", "api.example.com"), ("Transfer-Encoding", "chunked")]):
            with self.subTest(headers=headers):
                self.setUp()
                f = self.flow(headers)
                self.boxen._count(f, self.t)
                self.assertTrue(callable(f.request.stream), "the body is counted as it streams")
                for _ in range(3):
                    self.assertEqual(f.request.stream(b"x" * 600), b"x" * 600, "a streamed body can't be cut partway")
                self.assertEqual(len(self.lines), 1, "the count went over and was logged")
                self.assertGreater(self.t.bytes_out, 1800)
                f = self.flow([("Host", "api.example.com"), ("Content-Length", "1")])
                self.boxen._count(f, self.t)
                self.assertEqual(f.response.status_code, 413, "the next request is refused")


if __name__ == "__main__":
    unittest.main()
