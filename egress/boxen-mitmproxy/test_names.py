# egress/boxen-mitmproxy/test_names.py
# The TLS name check (names.py), with real ClientHellos from Python's ssl
# module. The cases are boxen-smokescreen's main_test.go and fuzz_test.go.
# Run: python -m unittest discover -s egress/boxen-mitmproxy (with mitmproxy).

import os
import random
import ssl
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import names  # noqa: E402


def hello(name):
    """The records a TLS client sends first, naming name (None: no name)."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    incoming, outgoing = ssl.MemoryBIO(), ssl.MemoryBIO()
    obj = ctx.wrap_bio(incoming, outgoing, server_hostname=name)
    try:
        obj.do_handshake()
    except ssl.SSLWantReadError:
        pass
    return outgoing.read()


def message(records):
    """The handshake message inside a run of records."""
    out, i = b"", 0
    while i < len(records):
        n = records[i + 3] << 8 | records[i + 4]
        out += records[i + 5 : i + 5 + n]
        i += 5 + n
    return out


def records(msg, size):
    """msg re-split into handshake records of at most size bytes."""
    return b"".join(bytes([22, 3, 1, len(msg[i : i + size]) >> 8, len(msg[i : i + size]) & 0xFF]) + msg[i : i + size]
                    for i in range(0, len(msg), size))


class NameCheck(unittest.TestCase):
    def test_matching_name_passes(self):
        self.assertEqual(names.check(hello("allowed.example"), "allowed.example"), (True, "allowed.example", ""))

    def test_needs_the_whole_hello(self):
        h = hello("allowed.example")
        for i in range(len(h)):
            done, _, reason = names.check(h[:i], "allowed.example")
            self.assertFalse(done, f"decided after {i} of {len(h)} bytes")
        self.assertEqual(names.check(h, "allowed.example")[2], "")

    def test_split_across_records(self):
        msg = message(hello("allowed.example"))
        for size in (1, 7, 100, 16384):
            self.assertEqual(names.check(records(msg, size), "allowed.example"), (True, "allowed.example", ""), size)

    def test_case_and_trailing_dot(self):
        self.assertEqual(names.check(hello("Allowed.Example"), "allowed.example.")[2], "")

    def test_refused(self):
        big = bytes([22, 3, 1, 0x40, 0x01]) + b"\0" * 0x4001
        not_hello = bytes([22, 3, 1, 0, 4, 2, 0, 0, 0])
        cases = [
            ("another name", hello("other.example"), "mismatch", "other.example"),
            ("a longer name", hello("allowed.example.evil"), "mismatch", "allowed.example.evil"),
            ("no name", hello(None), "no_name", ""),
            ("plain HTTP", b"GET / HTTP/1.1\r\nHost: other.example\r\n\r\n", "not_tls", ""),
            ("a record too long for TLS", big, "malformed", ""),
            ("a handshake record that isn't a ClientHello", not_hello, "malformed", ""),
        ]
        for what, data, reason, name in cases:
            with self.subTest(what):
                self.assertEqual(names.check(data, "allowed.example"), (True, name, reason))

    def test_fragmented_hello_refused(self):
        msg = message(hello("allowed.example"))
        not_handshake = records(msg[:10], 10) + bytes([23, 3, 1, 0, 1, 0])
        # A message that declares 60000 bytes, sent a byte a record: the
        # records' headers run past what may be held back first.
        tiny = records(bytes([1, 0, 0xEA, 0x60]) + b"\0" * 60000, 1)
        cases = [
            ("another record type before the ClientHello is whole", not_handshake),
            ("an empty handshake record", bytes([22, 3, 1, 0, 0])),
            ("a ClientHello longer than may be held back", bytes([22, 3, 1, 0, 4, 1, 0x02, 0, 0])),
            ("more records than may be held back", tiny),
        ]
        for what, data in cases:
            with self.subTest(what):
                self.assertEqual(names.check(data, "allowed.example"), (True, "", "malformed"))

    def test_verdict_ignores_how_writes_are_split(self):
        rng = random.Random(1)
        for data, host in ((hello("allowed.example"), "allowed.example"), (hello("other.example"), "allowed.example"),
                           (records(message(hello("allowed.example")), 3), "allowed.example")):
            want = names.check(data, host)
            for _ in range(20):
                held, i, got = b"", 0, None
                while i < len(data):
                    j = i + rng.randint(1, 64)
                    held += data[i:j]
                    i = j
                    r = names.check(held, host)
                    if r[0]:
                        got = r
                        break
                self.assertEqual(got, want)

    def test_incremental_matches_all_at_once(self):
        # One Hello fed what has arrived so far, as the proxy feeds it, gives
        # the verdict check() gives on everything at once, however it's split.
        rng = random.Random(3)
        datas = [(hello("allowed.example"), "allowed.example"), (hello("other.example"), "allowed.example"),
                 (records(message(hello("allowed.example")), 1), "allowed.example"),
                 (b"GET / HTTP/1.1\r\n\r\n", "allowed.example")]
        for data, host in datas:
            want = names.check(data, host)
            for _ in range(10):
                h, held, i, got = names.Hello(), b"", 0, None
                while i < len(data):
                    j = i + rng.randint(1, 300)
                    held += data[i:j]
                    i = j
                    r = h.check(held, host)
                    if r[0]:
                        got = r
                        break
                self.assertEqual(got, want)

    def test_tiny_records_are_cheap(self):
        # A ClientHello sent a byte a record, checked after every byte: each
        # record is read once, so this stays far under a second.
        data = records(message(hello("allowed.example")), 1)
        import time
        h, t = names.Hello(), time.monotonic()
        for i in range(1, len(data) + 1):
            r = h.check(data[:i], "allowed.example")
        self.assertEqual(r, (True, "allowed.example", ""))
        self.assertLess(time.monotonic() - t, 2.0)

    def test_random_bytes_never_pass(self):
        rng = random.Random(2)
        for _ in range(2000):
            data = bytes([22, 3, 1]) + bytes(rng.randrange(256) for _ in range(rng.randrange(60)))
            done, _, reason = names.check(data, "allowed.example")
            self.assertTrue(not done or reason != "", data.hex())


class SameHost(unittest.TestCase):
    def test_pairs(self):
        yes = [("Ab.example", "ab.example."), ("allowed.example.", "allowed.example")]
        no = [("", "."), ("a..", "a."), ("allowed.example", "allowed.example.evil"),
              ("K.example", "k.example"), ("é", "É"), ("x", "")]
        for a, b in yes:
            self.assertTrue(names.same_host(a, b), (a, b))
            self.assertTrue(names.same_host(b, a), (b, a))
        for a, b in no:
            self.assertFalse(names.same_host(a, b), (a, b))

    def test_printable(self):
        self.assertEqual(names.printable("a\x1b]0;x\x07bé"), "a?]0;x?b?")
        self.assertEqual(len(names.printable("a" * 300)), 253)
        self.assertEqual(names.printable("allowed.example"), "allowed.example")
        self.assertEqual(names.printable_text("bad hostname: x\ny"), "bad hostname: x?y")


if __name__ == "__main__":
    unittest.main()
