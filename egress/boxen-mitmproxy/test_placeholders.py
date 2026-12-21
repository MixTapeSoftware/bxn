# egress/boxen-mitmproxy/test_placeholders.py
# Swapping placeholders for secrets' values (placeholders.py), and what is
# refused instead. The proxy end to end is in test_proxy.py.
# Run: python -m unittest discover -s egress/boxen-mitmproxy (with mitmproxy).

import base64
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import placeholders as P  # noqa: E402

GH = b"bxn-secret-" + b"1" * 40
NPM = b"bxn-secret-" + b"2" * 40
UNKNOWN = b"bxn-secret-" + b"3" * 40


def swapper(gh_value=b"ghp_real"):
    return P.Swapper([P.Secret("GH_TOKEN", GH, frozenset({"github.com", "api.github.com"}), gh_value),
                      P.Secret("NPM_TOKEN", NPM, frozenset({"registry.npmjs.org"}), b"npm_real")])


class Swap(unittest.TestCase):
    def test_hosts(self):
        self.assertEqual(swapper().hosts, {"github.com", "api.github.com", "registry.npmjs.org"})

    def test_header_values(self):
        out, used = swapper().apply("api.github.com", b"/user", [(b"Authorization", b"Bearer " + GH),
                                                                (b"Accept", b"application/json")])
        self.assertEqual(out, [(b"Authorization", b"Bearer ghp_real"), (b"Accept", b"application/json")])
        self.assertEqual(used, ["GH_TOKEN"])

    def test_host_case(self):
        out, _ = swapper().apply("API.GitHub.com", b"/", [(b"Authorization", b"token " + GH)])
        self.assertEqual(out[0][1], b"token ghp_real")

    def test_basic_as_git_sends_it(self):
        basic = b"Basic " + base64.b64encode(b"x-access-token:" + GH)
        out, used = swapper().apply("github.com", b"/org/repo.git/info/refs", [(b"Authorization", basic)])
        self.assertEqual(out[0][1], b"Basic " + base64.b64encode(b"x-access-token:ghp_real"))
        self.assertEqual(used, ["GH_TOKEN"])

    def test_basic_without_a_placeholder_is_untouched(self):
        basic = b"Basic " + base64.b64encode(b"user:password")
        out, used = swapper().apply("github.com", b"/", [(b"Authorization", basic), (b"Authorization", b"Basic !!")])
        self.assertEqual(out, [(b"Authorization", basic), (b"Authorization", b"Basic !!")])
        self.assertEqual(used, [])

    def test_unknown_placeholder_passes(self):
        out, used = swapper().apply("github.com", b"/", [(b"Authorization", b"Bearer " + UNKNOWN)])
        self.assertEqual((out[0][1], used), (b"Bearer " + UNKNOWN, []))

    def test_refused(self):
        s = swapper()
        cases = [
            ("registry.npmjs.org", b"/", [(b"Authorization", b"Bearer " + GH)], "GH_TOKEN", "sent to a host it isn't bound to"),
            ("github.com", b"/", [(b"Authorization", b"Basic " + base64.b64encode(b"u:" + NPM))], "NPM_TOKEN",
             "sent to a host it isn't bound to"),
            ("github.com", b"/x?token=" + GH, [], "GH_TOKEN", "in a URL"),
            ("github.com", b"/" + GH + b"/x", [], "GH_TOKEN", "in a URL"),
        ]
        for host, target, headers, name, why in cases:
            with self.subTest(host=host, target=target):
                with self.assertRaises(P.Refused) as e:
                    s.apply(host, target, headers)
                self.assertEqual((e.exception.name, e.exception.why), (name, why))

    def test_no_value(self):
        with self.assertRaises(P.Refused) as e:
            swapper(gh_value=None).apply("github.com", b"/", [(b"Authorization", b"Bearer " + GH)])
        self.assertEqual(e.exception.why, "has no value in this proxy")


class Load(unittest.TestCase):
    def test_load(self):
        with tempfile.TemporaryDirectory() as d:
            creds = os.path.join(d, "creds")
            os.mkdir(creds)
            with open(os.path.join(creds, "boxen.box.secret.GH_TOKEN.0123456789abcdef"), "wb") as f:
                f.write(b"ghp_real")
            # A newer value, which a generation bound to the older revision
            # must not load.
            with open(os.path.join(creds, "boxen.box.secret.GH_TOKEN.fedcba9876543210"), "wb") as f:
                f.write(b"ghp_newer")
            # Another agent's credential, which this one must never read.
            with open(os.path.join(creds, "boxen.box-2.secret.NPM_TOKEN.0123456789abcdef"), "wb") as f:
                f.write(b"not-ours")
            path = os.path.join(d, "secrets")
            with open(path, "w") as f:
                f.write(f"GH_TOKEN {GH.decode()} 0123456789abcdef github.com API.github.com\n"
                        f"NPM_TOKEN {NPM.decode()} 0123456789abcdef registry.npmjs.org\n")
            got = P.load(path, creds, "box")
            self.assertEqual([(s.name, s.value, sorted(s.hosts)) for s in got],
                             [("GH_TOKEN", b"ghp_real", ["api.github.com", "github.com"]),
                              ("NPM_TOKEN", None, ["registry.npmjs.org"])])
            for bad in ("GH_TOKEN bxn-secret-short 0123456789abcdef github.com\n",
                        "lower " + GH.decode() + " 0123456789abcdef github.com\n",
                        "GH_TOKEN " + GH.decode() + " 0123456789abcdef\n",
                        "GH_TOKEN " + GH.decode() + " github.com\n", "GH_TOKEN " + GH.decode() + " not-hex github.com\n"):
                with open(path, "w") as f:
                    f.write(bad)
                with self.assertRaises(P.SecretsError, msg=bad):
                    P.load(path, creds, "box")


if __name__ == "__main__":
    unittest.main()
