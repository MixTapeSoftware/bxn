# egress/boxen-mitmproxy/test_main.py
# The launcher's start and stop (main.py), run in this process so a test can
# hold a step and send a signal there: a SIGTERM that arrives while a
# generation is still starting must not be followed by its ready ack, or the
# ctl would make current a generation that is already leaving.
# Run: python -m unittest discover -s egress/boxen-mitmproxy (with mitmproxy).

import asyncio
import os
import signal
import socket
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import main  # noqa: E402

ACL = 'version: v1\nservices: []\ndefault:\n  project: bxn\n  action: enforce\n  allowed_domains:\n    - "localhost"\n'
CONFIG = 'allow_missing_role: true\nexit_timeout: 3h\nmax_concurrent_connect_tunnels: 1024\n'


class Start(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.addCleanup(self.d.cleanup)
        self.acl = os.path.join(self.d.name, "acl.yaml")
        self.cfg = os.path.join(self.d.name, "config.yaml")
        with open(self.acl, "w") as f:
            f.write(ACL)
        with open(self.cfg, "w") as f:
            f.write(CONFIG)
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.addCleanup(self.sock.close)

    def run_held(self, signal_while_held):
        """Runs a generation on the inherited socket with its listener held
        until the test lets go; returns the acks it sent."""
        acks = []
        entered, release = asyncio.Event(), asyncio.Event()
        original = main.Listener.install

        def install(listener):
            original(listener)
            inner = main.mode_servers.RegularInstance.listen

            async def held(instance, host, port):
                entered.set()
                await release.wait()
                return await inner(instance, host, port)
            main.mode_servers.RegularInstance.listen = held

        env = {"EINHORN_FD_COUNT": "1", "EINHORN_FD_0": str(os.dup(self.sock.fileno())),
               "EINHORN_SOCK_PATH": "unused", "BOXEN_TLS_NAME_CHECK": "enforce"}

        async def go():
            args = main.parse_args(["--config-file", self.cfg, "--egress-acl-file", self.acl])
            task = asyncio.ensure_future(main.run(args))
            await asyncio.wait_for(entered.wait(), 30)
            if signal_while_held:
                os.kill(os.getpid(), signal.SIGTERM)
            await asyncio.sleep(0.2)
            release.set()
            if not signal_while_held:
                for _ in range(100):
                    if acks:
                        break
                    await asyncio.sleep(0.05)
                os.kill(os.getpid(), signal.SIGTERM)
            await asyncio.wait_for(task, 30)

        with mock.patch.dict(os.environ, env), mock.patch.object(main, "send_ack", lambda: acks.append(1)), \
                mock.patch.object(main.Listener, "install", install):
            try:
                asyncio.run(go())
            finally:
                main.mode_servers.RegularInstance.listen = main.mode_servers.AsyncioServerInstance.listen
        return acks

    def test_ack_once_accepting(self):
        self.assertEqual(self.run_held(signal_while_held=False), [1])

    def test_no_ack_after_sigterm_during_start(self):
        self.assertEqual(self.run_held(signal_while_held=True), [])


if __name__ == "__main__":
    unittest.main()
