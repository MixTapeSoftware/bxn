# egress/boxen-mitmproxy/test_policy.py
# Reading a generation's acl.yaml and config.yaml (policy.py), as
# boxen-egress-ctl's gen writes them, and the decisions they make.
# Run: python -m unittest discover -s egress/boxen-mitmproxy (with mitmproxy).

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import policy  # noqa: E402

ACL = 'version: v1\nservices: []\ndefault:\n  project: bxn\n  action: {action}\n{domains}'
CONFIG = ('allow_missing_role: true\nexit_timeout: 3h\nmax_concurrent_connect_tunnels: 1024\n'
          'resolver_addresses:\n  - "1.1.1.1:53"\ndeny_ranges:\n  - "203.0.113.0/24"\n'
          'deny_message_extra: "Blocked by the bxn allowlist for box. On the host: bxn egress log box"\n')


class Files(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.addCleanup(self.d.cleanup)

    def write(self, name, text):
        p = os.path.join(self.d.name, name)
        with open(p, "w") as f:
            f.write(text)
        return p

    def load(self, action="enforce", hosts=("github.com", "*.github.com"), config=CONFIG):
        domains = "  allowed_domains:\n" + "".join(f'    - "{h}"\n' for h in hosts) if hosts is not None else ""
        return policy.load(self.write("acl.yaml", ACL.format(action=action, domains=domains)),
                           self.write("config.yaml", config))

    def test_reads_what_gen_writes(self):
        p = self.load()
        self.assertEqual((p.action, p.globs, p.resolvers, p.exit_timeout, p.max_tunnels),
                         ("enforce", ["github.com", "*.github.com"], ["1.1.1.1"], 10800, 1024))
        self.assertIn("bxn egress log box", p.deny_extra)

    def test_off_writes_no_hosts(self):
        self.assertEqual(self.load(action="open", hosts=None).globs, [])

    def test_decisions_carry_smokescreens_reasons(self):
        # boxen-egress-ctl's check matches on these words.
        for action, allow, would_deny in (("enforce", False, True), ("report", True, True), ("open", True, False)):
            p = self.load(action=action)
            self.assertEqual(p.decide("boxen-probe.invalid"), policy.Decision(allow, would_deny, "default rule policy used"))
            self.assertEqual(p.decide("api.github.com"), policy.Decision(True, False, "host matched allowed domain in rule"))

    def test_matching(self):
        p = self.load(hosts=("github.com", "*.example.com"))
        for host, ok in (("github.com", True), ("GitHub.com.", True), ("api.github.com", False),
                         ("example.com", False), ("a.example.com", True), ("a.b.example.com", True),
                         ("evilexample.com", False), ("example.com.evil", False), ("", False),
                         ("1.2.3.4", False), ("::1", False), ("[::1]", False)):
            self.assertEqual(p.decide(host).allow, ok, host)
        self.assertEqual(p.decide("::1").reason, policy.NO_HOST)

    def test_addresses(self):
        p = self.load()
        for ip, why in (("140.82.112.3", ""), ("10.0.0.1", "Deny: Private Range"), ("127.0.0.1", "Deny: Private Range"),
                        ("100.64.1.1", "Deny: Private Range"), ("169.254.169.254", "Deny: Private Range"),
                        ("224.0.0.1", "Deny: Private Range"), ("203.0.113.9", "Deny: User Configured"),
                        ("::1", "Deny: Private Range"), ("fd00::1", "Deny: Private Range"),
                        ("2606:4700::1111", "")):
            self.assertEqual(p.address_denied(ip), why, ip)
        p = self.load(config=CONFIG + 'allow_ranges:\n  - "127.0.0.0/8"\n')
        self.assertEqual(p.address_denied("127.0.0.1"), "", "allow_ranges opens a range, as smokescreen's did")

    def test_refuses_what_it_doesnt_understand(self):
        bad_acls = [
            "version: v2\nservices: []\ndefault:\n  action: enforce\n",
            "version: v1\nservices: [x]\ndefault:\n  action: enforce\n",
            "version: v1\nservices: []\ndefault:\n  action: maybe\n",
            "version: v1\nservices: []\ndefault:\n  action: enforce\n  mitm_domains: []\n",
            "version: v1\nservices: []\ndefault:\n  action: enforce\n  allowed_domains: github.com\n",
            "version: v1\nservices: []\nglobal_allow_list: []\ndefault:\n  action: enforce\n",
            "- just a list\n",
        ]
        cfg = self.write("config.yaml", CONFIG)
        for text in bad_acls:
            with self.assertRaises(policy.PolicyError, msg=text):
                policy.load(self.write("acl.yaml", text), cfg)
        acl = self.write("acl.yaml", ACL.format(action="enforce", domains=""))
        for text in (CONFIG + "unknown_key: 1\n", 'resolver_addresses:\n  - "1.1.1.1"\n',
                     'resolver_addresses:\n  - "one:53"\n', 'deny_ranges:\n  - "10.0.0.0/33"\n',
                     "exit_timeout: soon\n", "max_concurrent_connect_tunnels: -1\n"):
            with self.assertRaises(policy.PolicyError, msg=text):
                policy.load(acl, self.write("config.yaml", text))

    def test_durations(self):
        for s, want in (("3h", 10800), ("90m", 5400), ("5s", 5), ("1h30m", 5400)):
            self.assertEqual(policy.duration(s), want)
        for s in ("", "3", "h", "3d", "-1h"):
            with self.assertRaises(policy.PolicyError):
                policy.duration(s)


if __name__ == "__main__":
    unittest.main()
