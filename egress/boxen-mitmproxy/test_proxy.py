# egress/boxen-mitmproxy/test_proxy.py
# The proxy end to end: main.py run as boxen-proxy-run runs it, against a TLS
# echo server on loopback. Covers what boxen-egress-ctl relies on: the
# decision records its check matches, the TLS name check, the upload watch,
# plain HTTP, the inherited socket with its ack, and draining on SIGTERM.
# Run: python -m unittest discover -s egress/boxen-mitmproxy (with mitmproxy).

import base64
import json
import os
import signal
import socket
import ssl
import subprocess
import sys
import tempfile
import threading
import time
import unittest

from cryptography.hazmat.primitives import serialization

HERE = os.path.dirname(os.path.abspath(__file__))
MAIN = os.path.join(HERE, "main.py")
# The agent's certificate authority, made as boxen-egress-ctl makes it.
AGENT_CA = ""
AGENT_CA_CERT = ""
# The echo server's authority, for the proxy to trust upstream when it decrypts.
UPSTREAM_CA = ""
PH = "bxn-secret-" + "a" * 40
PH2 = "bxn-secret-" + "b" * 40

ACL = 'version: v1\nservices: []\ndefault:\n  project: bxn\n  action: {action}\n  allowed_domains:\n    - "localhost"\n'
CONFIG = ('allow_missing_role: true\nexit_timeout: {exit}\nmax_concurrent_connect_tunnels: 1024\n'
          '{allow}deny_message_extra: "Blocked by the bxn allowlist for box. On the host: bxn egress log box"\n'
          'upstream_ca_file: "{upstream}"\n')


def text(path):
    with open(path) as f:
        return f.read()


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Echo:
    """A TLS server for localhost that answers each request with what it got."""

    def __init__(self, d):
        from mitmproxy import certs
        store = certs.CertStore.from_store(d, "echo-ca", 2048)
        entry = store.get_cert("localhost", ["localhost"])
        self.ca = os.path.join(d, "echo-ca-ca-cert.pem")
        crt, key = os.path.join(d, "echo.crt"), os.path.join(d, "echo.key")
        with open(crt, "wb") as f:
            f.write(entry.cert.to_pem())
        with open(key, "wb") as f:
            f.write(entry.privatekey.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                                   serialization.NoEncryption()))
        self.ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self.ctx.load_cert_chain(crt, key)
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(64)
        self.port = self.sock.getsockname()[1]
        threading.Thread(target=self.serve, daemon=True).start()

    def serve(self):
        while True:
            try:
                c, _ = self.sock.accept()
            except OSError:
                return
            threading.Thread(target=self.handle, args=(c,), daemon=True).start()

    def handle(self, c):
        t = None
        try:
            t = c = self.ctx.wrap_socket(c, server_side=True)
            while True:
                head = b""
                while b"\r\n\r\n" not in head:
                    chunk = t.recv(65536)
                    if not chunk:
                        return
                    head += chunk
                head, body = head.split(b"\r\n\r\n", 1)
                n, seen = 0, {}
                for line in head.split(b"\r\n")[1:]:
                    k, _, v = line.partition(b":")
                    seen[k.strip().lower().decode()] = v.strip().decode()
                    if k.strip().lower() == b"content-length":
                        n = int(v)
                while len(body) < n:
                    chunk = t.recv(65536)
                    if not chunk:
                        return
                    body += chunk
                if "upgrade" in seen:
                    self.upgraded(t, seen["upgrade"], body)
                    return
                out = {"body_bytes": len(body)}
                for k in ("authorization", "x-api-key"):
                    if k in seen:
                        out[k] = seen[k]
                out = json.dumps(out).encode()
                t.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n%s" % (len(out), out))
        except (OSError, ssl.SSLError):
            pass
        finally:
            c.close()


    def upgraded(self, t, protocol, early):
        """Switches protocols, then answers each read with how many bytes
        have come since, in one WebSocket frame."""
        t.sendall(b"HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\nUpgrade: %s\r\n\r\n" % protocol.encode())
        total = len(early)
        while chunk := t.recv(65536):
            total += len(chunk)
            t.sendall(b"\x82\x08" + total.to_bytes(8, "big"))


class Proxy:
    """One generation, started as boxen-proxy-run starts it."""

    def __init__(self, d, action="enforce", name_check="enforce", limits=None, cap="off",
                 allow_loopback=True, exit_timeout="3h", inherit=None, secrets=None, ca=True):
        self.d = d
        acl = os.path.join(d, f"acl-{action}.yaml")
        cfg = os.path.join(d, f"config-{action}.yaml")
        with open(acl, "w") as f:
            f.write(ACL.format(action=action))
        with open(cfg, "w") as f:
            f.write(CONFIG.format(exit=exit_timeout, upstream=UPSTREAM_CA,
                                  allow='allow_ranges:\n  - "127.0.0.0/8"\n' if allow_loopback else ""))
        env = {k: v for k, v in os.environ.items() if "proxy" not in k.lower() and not k.startswith(("EINHORN", "BOXEN"))}
        env["BOXEN_TLS_NAME_CHECK"] = name_check
        env["BOXEN_UPLOAD_CAP"] = cap
        if secrets:
            # As boxen-proxy-run and systemd's ImportCredential pass them: the
            # generation's secrets file, and the values and authority in a
            # credentials directory.
            creds = tempfile.mkdtemp(dir=d)
            bindings = os.path.join(d, f"secrets-{time.monotonic_ns()}")
            with open(bindings, "w") as f:
                for name, ph, value, hosts in secrets:
                    f.write(f"{name} {ph} 0123456789abcdef {' '.join(hosts)}\n")
                    if value is not None:
                        with open(os.path.join(creds, f"boxen.box.secret.{name}.0123456789abcdef"), "w") as v:
                            v.write(value)
            if ca:
                with open(os.path.join(creds, "boxen.box.ca"), "wb") as f, open(AGENT_CA, "rb") as src:
                    f.write(src.read())
            env.update(BOXEN_SECRETS=bindings, BOXEN_AGENT="box", CREDENTIALS_DIRECTORY=creds)
        if limits:
            p = os.path.join(d, "upload-limits")
            with open(p, "w") as f:
                f.write(limits)
            env["BOXEN_UPLOAD_LIMITS"] = p
        args = [sys.executable, "-I", "-B", MAIN, "--config-file", cfg, "--egress-acl-file", acl]
        fds = ()
        if inherit:
            # systemd passes the socket as fd 3; here it keeps its own number,
            # so nothing in this process is closed to make room.
            sock, ack = inherit
            env.update(EINHORN_MASTER_PID="1", EINHORN_FD_COUNT="1", EINHORN_FD_0=str(sock.fileno()),
                       EINHORN_SOCK_PATH=ack)
            fds = (sock.fileno(),)
            self.port = sock.getsockname()[1]
        else:
            self.port = free_port()
            args += ["--listen-ip", "127.0.0.1", "--listen-port", str(self.port)]
        self.log_path = os.path.join(d, f"proxy-{time.monotonic_ns()}.log")
        self.log = open(self.log_path, "w")
        self.p = subprocess.Popen(args, env=env, stdout=self.log, stderr=self.log, pass_fds=fds)
        if not inherit:
            deadline = time.time() + 30
            while time.time() < deadline:
                try:
                    socket.create_connection(("127.0.0.1", self.port), timeout=1).close()
                    break
                except OSError:
                    if self.p.poll() is not None:
                        raise AssertionError("the proxy exited: " + text(self.log_path))
                    time.sleep(0.05)

    def stop(self):
        if self.p.poll() is None:
            self.p.send_signal(signal.SIGTERM)
            try:
                self.p.wait(10)
            except subprocess.TimeoutExpired:
                self.p.kill()
                self.p.wait()
        self.log.close()

    def records(self, msg=None):
        time.sleep(0.2)
        out = []
        with open(self.log_path) as f:
            for line in f:
                r = json.loads(line)  # every line is a JSON record
                if msg is None or r.get("msg") == msg:
                    out.append(r)
        return out

    def connect(self, host, port, timeout=10):
        """A CONNECT tunnel, or the proxy's refusal as (status, body)."""
        s = socket.create_connection(("127.0.0.1", self.port), timeout=timeout)
        s.sendall(f"CONNECT {host}:{port} HTTP/1.1\r\nHost: {host}:{port}\r\n\r\n".encode())
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = s.recv(4096)
            if not chunk:
                break
            head += chunk
        status = int(head.split(b" ", 2)[1]) if head else 0
        if status != 200:
            head, _, body = head.partition(b"\r\n\r\n")
            n = 0
            for line in head.split(b"\r\n")[1:]:
                k, _, v = line.partition(b":")
                if k.strip().lower() == b"content-length":
                    n = int(v)
            while len(body) < n:
                chunk = s.recv(4096)
                if not chunk:
                    break
                body += chunk
            s.close()
            return status, body.decode(errors="replace")
        return 200, s


def read_ack(ack):
    """Takes a generation's ready ack whole before closing, so the proxy's
    send can't fail on a closed socket and make it exit."""
    c, _ = ack.accept()
    with c:
        data = b""
        while not data.endswith(b"\n"):
            chunk = c.recv(200)
            if not chunk:
                break
            data += chunk
    return data.decode()


def tls(sock, name, ca=None):
    ctx = ssl.create_default_context(cafile=ca) if ca else ssl._create_unverified_context()
    return ctx.wrap_socket(sock, server_hostname=name)


def request(t, body=b""):
    t.sendall(b"POST / HTTP/1.1\r\nHost: localhost\r\nContent-Length: %d\r\n\r\n" % len(body) + body)
    data = b""
    while b"}" not in data:
        chunk = t.recv(65536)
        if not chunk:
            raise ConnectionError("closed")
        data += chunk
    return json.loads(data.split(b"\r\n\r\n", 1)[1])


class ProxyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        global AGENT_CA, AGENT_CA_CERT, UPSTREAM_CA
        cls.tmp = tempfile.TemporaryDirectory()
        cls.echo = Echo(cls.tmp.name)
        UPSTREAM_CA = cls.echo.ca
        from pathlib import Path
        from mitmproxy.certs import CertStore
        ca_dir = os.path.join(cls.tmp.name, "agent-ca")
        CertStore.create_store(Path(ca_dir), "mitmproxy", 2048, organization="bxn", cn="bxn egress box")
        AGENT_CA = os.path.join(ca_dir, "mitmproxy-ca.pem")
        AGENT_CA_CERT = os.path.join(ca_dir, "mitmproxy-ca-cert.pem")

    @classmethod
    def tearDownClass(cls):
        cls.echo.sock.close()
        cls.tmp.cleanup()

    def proxy(self, **kw):
        p = Proxy(self.tmp.name, **kw)
        self.addCleanup(p.stop)
        return p

    def test_allowed_tunnel_passes_untouched(self):
        p = self.proxy()
        status, s = p.connect("localhost", self.echo.port)
        self.assertEqual(status, 200)
        t = tls(s, "localhost", self.echo.ca)  # the echo server's own certificate: nothing decrypted
        self.assertEqual(request(t, b"hello"), {"body_bytes": 5})
        t.close()
        d = p.records("CANONICAL-PROXY-DECISION")[-1]
        self.assertEqual((d["allow"], d["decision_reason"], d["enforce_would_deny"], d["requested_host"]),
                         (True, "host matched allowed domain in rule", False, f"localhost:{self.echo.port}"))
        close = p.records("CANONICAL-PROXY-CN-CLOSE")
        self.assertEqual(len(close), 1)
        self.assertGreater(close[0]["bytes_out"], 5)

    def test_probe_decisions(self):
        # boxen-egress-ctl's check: the probe's record for each mode.
        for action, allow, would_deny in (("enforce", False, True), ("report", True, True), ("open", True, False)):
            p = self.proxy(action=action)
            status, _ = p.connect("boxen-probe.invalid", 443)
            self.assertNotEqual(status, 200)
            d = [r for r in p.records("CANONICAL-PROXY-DECISION") if "boxen-probe.invalid" in r["requested_host"]]
            self.assertEqual(len(d), 1, action)
            self.assertEqual((d[0]["allow"], d[0]["enforce_would_deny"], d[0]["decision_reason"]),
                             (allow, would_deny, "default rule policy used"), action)
            self.assertIn('"allow":%s' % str(allow).lower(), text(p.log_path))
            p.stop()

    def test_host_off_the_list(self):
        p = self.proxy()
        status, body = p.connect("127.0.0.1", self.echo.port)
        self.assertEqual(status, 407)
        self.assertIn("default rule policy used", body)
        self.assertIn("bxn egress log box", body)

    def test_private_address_denied(self):
        p = self.proxy(action="open", allow_loopback=False)
        status, body = p.connect("localhost", self.echo.port)
        self.assertEqual(status, 407)
        d = p.records("CANONICAL-PROXY-DECISION")[-1]
        self.assertFalse(d["allow"])
        self.assertIn("Deny: Private Range", d["decision_reason"])

    def test_name_check(self):
        for mode, passes in (("enforce", False), ("report", True), ("off", True)):
            p = self.proxy(name_check=mode)
            status, s = p.connect("localhost", self.echo.port)
            self.assertEqual(status, 200)
            try:
                t = tls(s, "other.example")
                self.assertEqual(request(t), {"body_bytes": 0})
                t.close()
                ok = True
            except (OSError, ssl.SSLError, ConnectionError):
                s.close()
                ok = False
            self.assertEqual(ok, passes, mode)
            recs = p.records("BOXEN-TLS-NAME-CHECK")
            if mode == "off":
                self.assertEqual(recs, [])
            else:
                self.assertEqual(len(recs), 1, mode)
                r = recs[0]
                self.assertEqual((r["connect_host"], r["tls_name"], r["reason"], r["enforced"]),
                                 ("localhost", "other.example", "mismatch", mode == "enforce"))
            p.stop()

    def test_not_tls_in_a_tunnel(self):
        p = self.proxy()
        status, s = p.connect("localhost", self.echo.port)
        s.sendall(b"GET / HTTP/1.1\r\nHost: localhost\r\n\r\n")
        s.settimeout(5)
        self.assertEqual(s.recv(100), b"")
        s.close()
        self.assertEqual(p.records("BOXEN-TLS-NAME-CHECK")[0]["reason"], "not_tls")

    def test_hello_a_byte_at_a_time(self):
        # A client that sends its ClientHello in more pieces than any client
        # does is refused before mitmproxy holds them all.
        import names
        p = self.proxy()
        ctx = ssl._create_unverified_context()
        bio_in, bio_out = ssl.MemoryBIO(), ssl.MemoryBIO()
        obj = ctx.wrap_bio(bio_in, bio_out, server_hostname="localhost")
        try:
            obj.do_handshake()
        except ssl.SSLWantReadError:
            pass
        data = bio_out.read()
        status, s = p.connect("localhost", self.echo.port)
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        s.settimeout(10)
        closed = False
        try:
            for i in range(names.MAX_WRITES + 50):
                s.sendall(data[i:i + 1] if i < len(data) - 1 else b"")
                time.sleep(0.002)
        except OSError:
            closed = True
        try:
            closed = closed or s.recv(10) == b""
        except OSError:
            closed = True
        s.close()
        self.assertTrue(closed)
        r = p.records("BOXEN-TLS-NAME-CHECK")
        self.assertEqual([x["reason"] for x in r], ["malformed"])
        # The same ClientHello in a few writes goes through.
        status, s = p.connect("localhost", self.echo.port)
        t = tls(s, "localhost", self.echo.ca)
        self.assertEqual(request(t), {"body_bytes": 0})
        t.close()

    def test_upload_cap(self):
        p = self.proxy(limits="default 200000\n", cap="on")
        status, s = p.connect("localhost", self.echo.port)
        t = tls(s, "localhost", self.echo.ca)
        with self.assertRaises((OSError, ssl.SSLError, ConnectionError)):
            request(t, b"x" * 1_000_000)
        t.close()
        r = p.records("BOXEN-UPLOAD-LIMIT")
        self.assertEqual(len(r), 1)
        self.assertEqual((r[0]["connect_host"], r[0]["limit_bytes"], r[0]["cut"]), ("localhost", 200000, True))
        self.assertLessEqual(p.records("CANONICAL-PROXY-CN-CLOSE")[-1]["bytes_out"], 200000)

    def test_upload_warning_only_in_report(self):
        p = self.proxy(action="report", name_check="report", limits="default 200000\n", cap="on")
        status, s = p.connect("localhost", self.echo.port)
        t = tls(s, "localhost", self.echo.ca)
        self.assertEqual(request(t, b"x" * 300_000), {"body_bytes": 300_000})
        t.close()
        self.assertEqual(p.records("BOXEN-UPLOAD-LIMIT")[0]["cut"], False)

    def test_plain_http(self):
        p = self.proxy()
        s = socket.create_connection(("127.0.0.1", p.port), timeout=10)
        s.sendall(b"GET http://127.0.0.1:9/ HTTP/1.1\r\nHost: 127.0.0.1:9\r\n\r\n")
        self.assertIn(b" 407 ", s.recv(4096))
        s.close()
        d = p.records("CANONICAL-PROXY-DECISION")[-1]
        self.assertEqual((d["allow"], d["proxy_type"]), (False, "http"))

    def test_records_never_hold_traffic(self):
        p = self.proxy(name_check="report")
        status, s = p.connect("localhost", self.echo.port)
        t = tls(s, "localhost", self.echo.ca)
        request(t, b"secret-body-bytes")
        t.close()
        s2 = socket.create_connection(("127.0.0.1", p.port), timeout=10)
        s2.sendall(b"GET http://127.0.0.1:9/secret-path?q=secret-query HTTP/1.1\r\nHost: 127.0.0.1:9\r\nX-Token: secret-header\r\n\r\n")
        s2.recv(4096)
        s2.close()
        log = text(p.log_path)
        for word in ("secret-body", "secret-path", "secret-query", "secret-header"):
            self.assertNotIn(word, log)

    def test_bad_policy_fails_to_start(self):
        with open(os.path.join(self.tmp.name, "bad-acl.yaml"), "w") as f:
            f.write("version: v2\n")
        with open(os.path.join(self.tmp.name, "cfg.yaml"), "w") as f:
            f.write("allow_missing_role: true\n")
        r = subprocess.run([sys.executable, "-I", "-B", MAIN, "--config-file", os.path.join(self.tmp.name, "cfg.yaml"),
                            "--egress-acl-file", os.path.join(self.tmp.name, "bad-acl.yaml"),
                            "--listen-ip", "127.0.0.1", "--listen-port", str(free_port())],
                           capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 1)
        rec = json.loads(r.stderr.strip().splitlines()[-1])
        self.assertEqual(rec["level"], "fatal")
        self.assertIn("version must be v1", rec["msg"])

    def secret_proxy(self, **kw):
        kw.setdefault("secrets", [("GH_TOKEN", PH, "ghp_real-value", ["localhost"]),
                                  ("OTHER", PH2, "other-value", ["other.example"])])
        return self.proxy(**kw)

    def decrypted(self, p):
        """A tunnel to localhost, as a client that trusts the agent's
        authority, as the container does, sees it."""
        status, s = p.connect("localhost", self.echo.port)
        self.assertEqual(status, 200)
        return tls(s, "localhost", AGENT_CA_CERT)

    def ask(self, t, headers=b"", path=b"/", body=b""):
        t.sendall(b"POST " + path + b" HTTP/1.1\r\nHost: localhost\r\nContent-Length: %d\r\n" % len(body) +
                  headers + b"\r\n" + body)
        data = b""
        while b"\r\n\r\n" not in data:
            data += t.recv(65536)
        head, _, rest = data.partition(b"\r\n\r\n")
        n = int(next(line.split(b":")[1] for line in head.split(b"\r\n") if line.lower().startswith(b"content-length")))
        while len(rest) < n:
            rest += t.recv(65536)
        return int(head.split(b" ")[1]), rest.decode()

    def test_secret_swapped_on_its_host(self):
        p = self.secret_proxy()
        t = self.decrypted(p)
        status, body = self.ask(t, b"Authorization: Bearer " + PH.encode() + b"\r\n")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["authorization"], "Bearer ghp_real-value")
        basic = base64.b64encode(b"x-access-token:" + PH.encode())
        status, body = self.ask(t, b"Authorization: Basic " + basic + b"\r\n")
        self.assertEqual(json.loads(body)["authorization"],
                         "Basic " + base64.b64encode(b"x-access-token:ghp_real-value").decode())
        status, body = self.ask(t, b"X-Api-Key: " + PH.encode() + b"\r\n")
        self.assertEqual(json.loads(body)["x-api-key"], "ghp_real-value", "any header, not only Authorization")
        status, body = self.ask(t)
        self.assertNotIn("authorization", json.loads(body), "nothing is added to a request that has no placeholder")
        t.close()
        self.assertNotIn("ghp_real-value", text(p.log_path))

    def test_secrets_work_with_the_name_check_off(self):
        # egress mode off turns the name check off; a secret's host is still
        # decrypted and its placeholder swapped, and a tunnel to it whose
        # ClientHello names another host is relayed unread, unlogged.
        p = self.secret_proxy(action="open", name_check="off")
        t = self.decrypted(p)
        status, body = self.ask(t, b"Authorization: Bearer " + PH.encode() + b"\r\n")
        self.assertEqual(json.loads(body)["authorization"], "Bearer ghp_real-value")
        t.close()
        status, s = p.connect("localhost", self.echo.port)
        t = tls(s, "other.example")
        self.assertEqual(request(t), {"body_bytes": 0})
        t.close()
        self.assertEqual(p.records("BOXEN-TLS-NAME-CHECK"), [])

    def test_other_hosts_stay_opaque(self):
        p = self.secret_proxy(secrets=[("GH_TOKEN", PH, "v", ["other.example"])])
        status, s = p.connect("localhost", self.echo.port)
        t = tls(s, "localhost", self.echo.ca)  # the echo server's own certificate: not decrypted
        self.assertEqual(request(t), {"body_bytes": 0})
        t.close()

    def test_placeholder_refused_where_it_mustnt_go(self):
        p = self.secret_proxy()
        t = self.decrypted(p)
        status, body = self.ask(t, b"Authorization: Bearer " + PH2.encode() + b"\r\n")
        self.assertEqual(status, 403, "a secret bound to another host")
        self.assertIn("OTHER", body)
        status, body = self.ask(t, path=b"/?token=" + PH.encode())
        self.assertEqual(status, 403, "a placeholder in a URL")
        status, body = self.ask(t, b"Authorization: Bearer bxn-secret-" + b"c" * 40 + b"\r\n")
        self.assertEqual(status, 200, "a placeholder this generation doesn't know passes, worth nothing")
        t.close()
        refused = p.records("BOXEN-SECRET-REFUSED")
        self.assertEqual([(r["secret"], r["reason"]) for r in refused],
                         [("OTHER", "sent to a host it isn't bound to"), ("GH_TOKEN", "in a URL")])

    def test_request_must_name_the_tunnels_host(self):
        # In every mode: report and off let a mismatched handshake through
        # unread, but a decrypted request naming another host never gets the
        # secret.
        for action, mode in (("enforce", "enforce"), ("report", "report"), ("open", "off")):
            p = self.secret_proxy(action=action, name_check=mode)
            t = self.decrypted(p)
            t.sendall(b"GET / HTTP/1.1\r\nHost: other.example\r\nAuthorization: Bearer " + PH.encode() + b"\r\n\r\n")
            self.assertIn(b" 403 ", t.recv(4096), mode)
            t.close()
            r = p.records("BOXEN-TLS-NAME-CHECK")[0]
            self.assertEqual((r["reason"], r["tls_name"], r["enforced"]), ("host_mismatch", "other.example", True), mode)
            p.stop()

    def test_request_line_must_name_the_tunnels_host(self):
        # HTTP/1.1's absolute form names a host in the request line too, and
        # a server takes that one over Host (RFC 9112, section 3.2.2). So a
        # request line naming another host is refused like a Host header that
        # does, in every mode, before any placeholder is swapped.
        for action, mode in (("enforce", "enforce"), ("open", "off")):
            p = self.secret_proxy(action=action, name_check=mode)
            t = self.decrypted(p)
            t.sendall(b"GET https://other.example/ HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer " +
                      PH.encode() + b"\r\n\r\n")
            got = t.recv(4096)
            self.assertIn(b" 403 ", got, mode)
            self.assertNotIn(b"ghp_real-value", got, mode)
            t.close()
            r = p.records("BOXEN-TLS-NAME-CHECK")[0]
            self.assertEqual((r["reason"], r["tls_name"], r["enforced"]), ("host_mismatch", "other.example", True), mode)
            p.stop()
        # A port of digits int() doesn't take (², say) is another host, not
        # an exception mitmproxy would log before sending the request on.
        p = self.secret_proxy()
        t = self.decrypted(p)
        t.sendall(b"GET / HTTP/1.1\r\nHost: localhost:\xc2\xb2\r\nAuthorization: Bearer " + PH.encode() + b"\r\n\r\n")
        got = t.recv(4096)
        self.assertIn(b" 403 ", got)
        self.assertNotIn(b"ghp_real-value", got)
        t.close()
        p.stop()
        self.assertNotIn("Traceback", text(p.log_path))
        # The absolute form naming the tunnel's own host is fine.
        p = self.secret_proxy()
        t = self.decrypted(p)
        t.sendall(b"GET https://localhost:%d/ HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer " % self.echo.port +
                  PH.encode() + b"\r\n\r\n")
        self.assertIn(b" 200 ", t.recv(4096))
        t.close()

    def test_secret_without_value(self):
        p = self.secret_proxy(secrets=[("GH_TOKEN", PH, None, ["localhost"])])
        t = self.decrypted(p)
        status, body = self.ask(t, b"Authorization: Bearer " + PH.encode() + b"\r\n")
        self.assertEqual(status, 403)
        self.assertIn("has no value", body)
        t.close()

    def test_upload_cap_on_a_decrypted_host(self):
        p = self.secret_proxy(limits="default 100000\n", cap="on")
        t = self.decrypted(p)
        self.assertEqual(self.ask(t, body=b"x" * 50000)[0], 200)
        status, body = self.ask(t, body=b"x" * 80000)
        self.assertEqual(status, 413, "refused before it's sent")
        t.close()
        self.assertEqual(p.records("BOXEN-UPLOAD-LIMIT")[0]["cut"], True)

    def upgrade(self, t, protocol=b"websocket", target=b"/"):
        t.sendall(b"GET " + target + b" HTTP/1.1\r\nHost: localhost\r\nConnection: Upgrade\r\nUpgrade: " + protocol +
                  b"\r\nSec-WebSocket-Version: 13\r\nSec-WebSocket-Key: AAAAAAAAAAAAAAAAAAAAAA==\r\n\r\n")
        head = b""
        while b"\r\n\r\n" not in head:
            chunk = t.recv(1)
            self.assertTrue(chunk, "closed before it switched protocols")
            head += chunk
        self.assertIn(b" 101 ", head)

    def send_frames(self, t, count, size):
        """Sends binary WebSocket messages one at a time, each once the server
        has the one before. Returns the bytes the server says it got; fewer
        than were sent when the connection closed."""
        # The shortest length field that holds size, as RFC 6455 asks.
        length = b"\xfe" + size.to_bytes(2, "big") if size < 65536 else b"\xff" + size.to_bytes(8, "big")
        frame = b"\x82" + length + b"\0\0\0\0" + b"x" * size
        got, buf = 0, b""
        t.settimeout(10)
        try:
            for i in range(1, count + 1):
                t.sendall(frame)
                while got < i * len(frame):
                    chunk = t.recv(4096)
                    if not chunk:
                        return got
                    buf += chunk
                    while len(buf) >= 10:
                        got, buf = int.from_bytes(buf[2:10], "big"), buf[10:]
        except (ConnectionError, ssl.SSLError):
            pass
        except socket.timeout:
            self.fail("the client was left waiting")
        return got

    def test_upgraded_connections_are_counted(self):
        # After a 101 there are no more requests to count, on a WebSocket or
        # any other protocol: what the client sends then counts as it does in
        # a tunnel that isn't decrypted.
        for protocol in (b"websocket", b"other"):
            p = self.secret_proxy()
            t = self.decrypted(p)
            self.upgrade(t, protocol)
            sent = self.send_frames(t, 20, 32768)
            self.assertGreaterEqual(sent, 20 * 32768, protocol)
            t.close()
            out = p.records("CANONICAL-PROXY-CN-CLOSE")[0]["bytes_out"]
            self.assertGreaterEqual(out, sent, protocol)
            self.assertLess(out, sent + 1000, protocol)
            p.stop()
            self.assertNotIn("exception", text(p.log_path))

    def test_plain_http_upgrade_is_relayed(self):
        # No tunnel to count it for, so it only has to work.
        with socket.create_server(("127.0.0.1", 0)) as srv:
            def serve():
                c, _ = srv.accept()
                with c:
                    head = b""
                    while b"\r\n\r\n" not in head:
                        head += c.recv(4096)
                    self.echo.upgraded(c, "websocket", b"")
            threading.Thread(target=serve, daemon=True).start()
            p = self.proxy()
            with socket.create_connection(("127.0.0.1", p.port), timeout=10) as t:
                self.upgrade(t, target=b"http://localhost:%d/" % srv.getsockname()[1])
                self.assertGreaterEqual(self.send_frames(t, 3, 32768), 3 * 32768)
        self.assertNotIn("exception", text(p.log_path))

    def test_upload_cap_on_an_upgraded_connection(self):
        for protocol in (b"websocket", b"other"):
            p = self.secret_proxy(limits="default 100000\n", cap="on")
            t = self.decrypted(p)
            self.upgrade(t, protocol)
            got = self.send_frames(t, 20, 32768)
            self.assertGreater(got, 32768, protocol)
            self.assertLess(got, 100000, protocol)
            t.close()
            self.assertEqual([r["cut"] for r in p.records("BOXEN-UPLOAD-LIMIT")], [True], protocol)
            p.stop()
            self.assertNotIn("exception", text(p.log_path))

    @unittest.skipUnless(os.path.exists("/proc/self/statm"), "reads the proxy's memory from /proc")
    def test_upgraded_connections_keep_no_history(self):
        # An agent's generations share one memory limit, and a WebSocket can
        # stay open for days: what it carried must not stay in memory.
        def resident(p):
            return int(text(f"/proc/{p.p.pid}/statm").split()[1]) * os.sysconf("SC_PAGE_SIZE")
        for protocol in (b"websocket", b"other"):
            p = self.secret_proxy()
            t = self.decrypted(p)
            self.upgrade(t, protocol)
            self.send_frames(t, 4, 1 << 20)
            before = resident(p)
            self.assertGreaterEqual(self.send_frames(t, 48, 1 << 20), 48 << 20, protocol)
            self.assertLess(resident(p) - before, 16 << 20, protocol)
            t.close()
            p.stop()

    def test_refusals_above_the_streaming_threshold(self):
        # mitmproxy streams a body over 256k, and can't then answer with a
        # response of bxn's own: such a refusal closes the connection instead,
        # promptly, and nothing reaches the server.
        big = 300000
        p = self.secret_proxy(limits="default 100000\n", cap="on")
        cases = (
            ("the upload cap", b"Host: localhost\r\n"),
            ("a request naming another host", b"Host: other.example\r\nAuthorization: Bearer " + PH.encode() + b"\r\n"),
            ("a placeholder bound to another host", b"Host: localhost\r\nAuthorization: Bearer " + PH2.encode() + b"\r\n"),
        )
        for what, headers in cases:
            t = self.decrypted(p)
            t.settimeout(10)
            t.sendall(b"POST / HTTP/1.1\r\n" + headers + b"Content-Length: %d\r\n\r\n" % big)
            try:
                got = t.recv(4096)
            except (ConnectionError, ssl.SSLError):
                got = b""
            except socket.timeout:
                self.fail(what + ": the client was left waiting")
            self.assertNotIn(b" 200 ", got, what)
            t.close()
        self.assertNotIn("Traceback", text(p.log_path))
        self.assertNotIn("NotImplementedError", text(p.log_path))

    def test_secrets_without_an_authority_fail_to_start(self):
        with self.assertRaises(AssertionError) as e:
            Proxy(self.tmp.name, secrets=[("GH_TOKEN", PH, "v", ["localhost"])], ca=False)
        self.assertIn("no certificate authority", str(e.exception))

    def test_handoff_and_drain(self):
        # Two generations on one inherited socket, as widen runs them.
        lst = socket.socket()
        lst.bind(("127.0.0.1", 0))
        lst.listen(64)
        self.addCleanup(lst.close)
        ack_path = os.path.join(self.tmp.name, "ack.sock")
        if os.path.exists(ack_path):
            os.unlink(ack_path)
        ack = socket.socket(socket.AF_UNIX)
        ack.bind(ack_path)
        ack.listen(8)
        ack.settimeout(30)
        self.addCleanup(ack.close)

        def acked(p):
            c, _ = ack.accept()
            data = c.recv(200).decode()
            c.close()
            self.assertEqual(data, f"command: worker:ack%0Apid: {p.p.pid}%0A\n")

        g1 = self.proxy(inherit=(lst, ack_path))
        acked(g1)
        status, s = g1.connect("localhost", self.echo.port)
        held = tls(s, "localhost", self.echo.ca)
        self.assertEqual(request(held, b"1"), {"body_bytes": 1})
        g2 = self.proxy(inherit=(lst, ack_path))
        acked(g2)
        g1.p.send_signal(signal.SIGTERM)
        time.sleep(1)
        self.assertIsNone(g1.p.poll(), "a draining generation ends before its last connection")
        self.assertEqual(request(held, b"22"), {"body_bytes": 2}, "an open tunnel keeps working while it drains")
        before = len(g1.records("CANONICAL-PROXY-DECISION"))
        for _ in range(3):
            status, s = g2.connect("localhost", self.echo.port)
            t = tls(s, "localhost", self.echo.ca)
            self.assertEqual(request(t), {"body_bytes": 0})
            t.close()
        self.assertEqual(len(g1.records("CANONICAL-PROXY-DECISION")), before, "a draining generation accepted")
        held.close()
        g1.p.wait(10)
        self.assertEqual(g1.p.returncode, 0)

    def test_second_sigterm_while_draining(self):
        # The ctl's stop sends SIGTERM to a generation that may be draining
        # already: it keeps draining, and only SIGKILL after TimeoutStopSec
        # ends it early.
        lst = socket.socket()
        lst.bind(("127.0.0.1", 0))
        lst.listen(8)
        self.addCleanup(lst.close)
        ack_path = os.path.join(self.tmp.name, "ack3.sock")
        if os.path.exists(ack_path):
            os.unlink(ack_path)
        ack = socket.socket(socket.AF_UNIX)
        ack.bind(ack_path)
        ack.listen(8)
        ack.settimeout(30)
        self.addCleanup(ack.close)
        g = self.proxy(inherit=(lst, ack_path))
        read_ack(ack)
        status, s = g.connect("localhost", self.echo.port)
        held = tls(s, "localhost", self.echo.ca)
        g.p.send_signal(signal.SIGTERM)
        time.sleep(0.5)
        g.p.send_signal(signal.SIGTERM)
        time.sleep(0.5)
        self.assertIsNone(g.p.poll(), "a second SIGTERM ended the drain")
        self.assertEqual(request(held, b"x"), {"body_bytes": 1})
        held.close()
        g.p.wait(10)
        self.assertEqual(g.p.returncode, 0)

    def test_drain_ends_at_exit_timeout(self):
        lst = socket.socket()
        lst.bind(("127.0.0.1", 0))
        lst.listen(8)
        self.addCleanup(lst.close)
        ack_path = os.path.join(self.tmp.name, "ack2.sock")
        if os.path.exists(ack_path):
            os.unlink(ack_path)
        ack = socket.socket(socket.AF_UNIX)
        ack.bind(ack_path)
        ack.listen(8)
        ack.settimeout(30)
        self.addCleanup(ack.close)
        g = self.proxy(inherit=(lst, ack_path), exit_timeout="2s")
        read_ack(ack)
        status, s = g.connect("localhost", self.echo.port)
        self.addCleanup(s.close)
        g.p.send_signal(signal.SIGTERM)
        t0 = time.time()
        g.p.wait(15)
        self.assertLess(time.time() - t0, 10)


if __name__ == "__main__":
    unittest.main()
