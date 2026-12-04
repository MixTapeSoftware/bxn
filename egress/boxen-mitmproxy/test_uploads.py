# egress/boxen-mitmproxy/test_uploads.py
# The upload watch (uploads.py), with a clock the test moves. The cases are
# boxen-smokescreen's uploads_test.go.
# Run: python -m unittest discover -s egress/boxen-mitmproxy (with mitmproxy).

import os
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import uploads  # noqa: E402


class Clock:
    def __init__(self):
        self.t = 1_800_000_000.0

    def __call__(self):
        return self.t


def watch(limits, cut):
    clock, lines = Clock(), []

    def log(msg, **fields):
        lines.append(dict(fields, msg=msg))

    return uploads.UploadWatch(limits, cut, log, now=clock), clock, lines


class Watch(unittest.TestCase):
    def test_limit_for(self):
        w, _, _ = watch({"default": 100, "github.com": 2000, "*.github.com": 3000,
                         "*.api.github.com": 4000, "uploads.github.com": 0}, False)
        want = {
            "github.com": ("github.com", 2000),  # its own entry
            "api.github.com": ("*.github.com", 3000),  # *.github.com covers it
            "x.api.github.com": ("*.api.github.com", 4000),  # the longer wildcard wins
            "uploads.github.com": ("uploads.github.com", 0),  # off
            "evilgithub.com": ("default", 100),  # no wildcard covers it
            "example.com": ("default", 100),
            "github.com.evil.test": ("default", 100),
        }
        for host, w_ in want.items():
            self.assertEqual(w.limit_for(host), w_, host)
        w, _, _ = watch({"*.example.com": 10}, False)
        self.assertEqual(w.limit_for("example.com")[1], 0, "a wildcard covers subdomains only")
        self.assertEqual(w.limit_for("a.example.com")[1], 10)

    def test_counts_across_tunnels_and_logs_once(self):
        w, _, lines = watch({"default": 1000}, False)
        for _ in range(4):
            w.add("up.example", 443, 400)
        self.assertEqual(len(lines), 1)
        m = lines[0]
        self.assertEqual((m["msg"], m["connect_host"], m["connect_port"], m["limit_key"], m["counted_for"],
                          m["window_bytes"], m["limit_bytes"], m["cut"]),
                         (uploads.MESSAGE, "up.example", 443, "default", "up.example", 1200, 1000, False))

    def test_window(self):
        w, clock, lines = watch({"default": 1000}, False)
        w.add("up.example", 443, 900)
        clock.t += 30 * 60
        w.add("up.example", 443, 200)  # 1100 in the hour: logged
        clock.t += 20 * 60
        w.add("up.example", 443, 500)  # still over, within the hour of the line
        self.assertEqual(len(lines), 1)
        clock.t += 11 * 60
        self.assertEqual(w.counts["up.example"].sent(int(clock.t // 60)), 700, "the first 900 aged out")
        w.add("up.example", 443, 200)  # 900: under
        clock.t += 30 * 60
        w.add("up.example", 443, 400)  # 1100: over again, the line's hour over
        self.assertEqual(len(lines), 2)
        self.assertEqual(lines[1]["window_bytes"], 1100)
        self.assertNotIn("other.example", w.counts)

    def test_no_limit_counts_nothing(self):
        w, _, lines = watch({"default": 0, "small.example": 10}, True)
        w.add("big.example", 443, 1 << 30)
        self.assertEqual((w.counts, lines), ({}, []))

    def test_wildcard_shares_count(self):
        w, _, lines = watch({"default": 1 << 30, "*.example.com": 1000, "own.example.com": 1000}, True)
        for i in range(9):
            w.add(f"n{i}.example.com", 443, 100)
        with self.assertRaises(uploads.UploadCut):
            w.add("n99.example.com", 443, 200)
        w.add("own.example.com", 443, 1000)  # its own entry, its own count
        self.assertEqual(set(w.counts), {"*.example.com", "own.example.com"})
        self.assertEqual(len(lines), 1)
        m = lines[0]
        self.assertEqual((m["connect_host"], m["limit_key"], m["counted_for"], m["window_bytes"], m["cut"]),
                         ("n99.example.com", "*.example.com", "*.example.com", 900, True))

    def test_allowlist_wildcard_shares_default(self):
        w, _, lines = watch({"default": 1000, "*.limited.example": 5000}, True)
        w.allow_wildcards(["*.cdn.example", "*.sub.cdn.example", "one.example", "two.example", "*.limited.example"])
        for i in range(10):
            w.add(f"x{i}.cdn.example", 443, 100)
        with self.assertRaises(uploads.UploadCut):
            w.add("x10.cdn.example", 443, 1)
        w.add("a.sub.cdn.example", 443, 1000)  # the longest wildcard has its own count
        w.add("a.limited.example", 443, 4000)  # the limits' wildcard wins
        for h in ("one.example", "two.example"):
            w.add(h, 443, 1000)
        self.assertEqual(set(w.counts), {"*.cdn.example", "*.sub.cdn.example", "*.limited.example",
                                         "one.example", "two.example"})
        self.assertEqual(len(lines), 1)
        m = lines[0]
        self.assertEqual((m["connect_host"], m["limit_key"], m["counted_for"], m["window_bytes"]),
                         ("x10.cdn.example", "default", "*.cdn.example", 1000))

    def test_counts_bounded(self):
        w, clock, lines = watch({"default": 1000, "big.example": 5000, "*.wild.example": 5000}, False)
        for i in range(uploads.MAX_COUNTS):
            w.add(f"h{i}.example", 443, 1)
        for i in range(20):
            w.add(f"more{i}.example", 443, 60)
        self.assertEqual(len(w.counts), uploads.MAX_COUNTS)
        self.assertEqual(w.overflow.sent(int(clock.t // 60)), 1200)
        self.assertEqual(len(lines), 1)
        m = lines[0]
        self.assertEqual((m["counted_for"], m["limit_key"], m["window_bytes"], m["connect_host"]),
                         (uploads.OVERFLOW, "default", 1020, "more16.example"))
        w.add("big.example", 443, 4000)
        w.add("a.wild.example", 443, 4000)
        self.assertIn("big.example", w.counts)
        self.assertIn("*.wild.example", w.counts)
        clock.t += 61 * 60
        w.add("new.example", 443, 1)
        self.assertEqual(set(w.counts), {"new.example"})

    def test_cap_cuts(self):
        w, clock, lines = watch({"default": 1000}, True)
        w.add("up.example", 443, 800)
        with self.assertRaises(uploads.UploadCut):
            w.add("up.example", 443, 300)
        with self.assertRaises(uploads.UploadCut):
            w.add("up.example", 443, 300)  # another tunnel to the host, too
        w.add("other.example", 443, 900)  # another host isn't affected
        self.assertEqual(len(lines), 1)
        self.assertEqual((lines[0]["cut"], lines[0]["window_bytes"]), (True, 800))
        clock.t += 61 * 60
        w.add("up.example", 443, 900)  # room again an hour on

    def test_from_env(self):
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "upload-limits")
            with open(path, "w") as f:
                f.write("default 1000\n*.example.com off\ngithub.com 2000\n")
            for capped, enforce, cut in (("on", True, True), ("on", False, False), ("off", True, False), ("", True, False)):
                with mock.patch.dict(os.environ, {"BOXEN_UPLOAD_LIMITS": path, "BOXEN_UPLOAD_CAP": capped}):
                    w = uploads.from_env(enforce, print)
                    self.assertEqual(w.cut, cut, (capped, enforce))
                    self.assertEqual(w.limits, {"default": 1000, "*.example.com": 0, "github.com": 2000})
            with mock.patch.dict(os.environ, {"BOXEN_UPLOAD_LIMITS": path, "BOXEN_UPLOAD_CAP": "yes"}):
                with self.assertRaises(ValueError):
                    uploads.from_env(True, print)
            for bad in ("default\n", "default 1G\n", "a b 1\n", "x -1\n", "x +1\n", "x -0\n", "x 1_0\n", "x ١\n"):
                with open(path, "w") as f:
                    f.write(bad)
                with mock.patch.dict(os.environ, {"BOXEN_UPLOAD_LIMITS": path, "BOXEN_UPLOAD_CAP": ""}):
                    with self.assertRaises(ValueError, msg=bad):
                        uploads.from_env(True, print)
            with mock.patch.dict(os.environ, {"BOXEN_UPLOAD_LIMITS": "", "BOXEN_UPLOAD_CAP": ""}):
                self.assertIsNone(uploads.from_env(True, print))


if __name__ == "__main__":
    unittest.main()
