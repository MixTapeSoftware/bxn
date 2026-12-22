# egress/boxen-mitmproxy/addon.py
# What one agent's proxy does with each connection, as a mitmproxy addon.
#
#   CONNECT host:port   The allowlist decides on the host, then the host is
#                       resolved and its address checked: smokescreen's
#                       decision, logged as its CANONICAL-PROXY-DECISION
#                       record. The connection goes to the address that was
#                       checked, so a second lookup can't move it.
#   the tunnel          Its first bytes must be a ClientHello naming the host
#                       (names.py). Then its bytes are relayed untouched and
#                       counted for the upload watch (uploads.py); nothing is
#                       decrypted. When the client leaves, the tunnel's
#                       CANONICAL-PROXY-CN-CLOSE record says what it sent.
#   plain HTTP          The same decision on the request's host, per request.
#   a secret's host     The one case that is decrypted (placeholders.py): a
#                       tunnel to a host a secret is bound to, once its
#                       ClientHello names that host. Each request must name
#                       the same host, gets its placeholders swapped for their
#                       values, and is counted for the upload watch. Once one
#                       switches protocols (a WebSocket, say), what follows is
#                       relayed untouched and counted, as in any other tunnel.
#
# Log records are JSON lines on stderr, with the fields smokescreen's had, so
# boxen-egress-ctl's check, log and uploads read them unchanged. They hold
# hosts, ports and counts, never URLs, headers or bodies.

import asyncio
import ipaddress
import json
import socket
import sys
import time
import types

from mitmproxy import http
from mitmproxy.proxy import commands, events, layer
from mitmproxy.proxy.layers import ClientTLSLayer, ServerTLSLayer
from mitmproxy.proxy.layers import http as http_layers
from mitmproxy.proxy.layers.tcp import TCPLayer, TcpMessageInjected
from mitmproxy.proxy.utils import expect

import names
import placeholders
import policy as policy_mod
import uploads

DECISION = "CANONICAL-PROXY-DECISION"
CLOSE = "CANONICAL-PROXY-CN-CLOSE"
NAME_CHECK = "BOXEN-TLS-NAME-CHECK"
SECRET_REFUSED = "BOXEN-SECRET-REFUSED"
# How long a lookup may take before the connection fails.
RESOLVE_TIMEOUT = 10.0


def log(msg: str, level: str = "info", **fields) -> None:
    """One record, in the shape logrus wrote for smokescreen."""
    rec = {"level": level, "msg": msg, "time": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
    rec.update(fields)
    sys.stderr.write(json.dumps(rec, separators=(",", ":")) + "\n")
    sys.stderr.flush()


class Tunnel:
    """One CONNECT tunnel: where it was allowed to go and what it sent."""

    __slots__ = ("host", "port", "requested", "bytes_out", "decided", "closed", "decrypted",
                 "hello", "held", "seen", "writes")

    def __init__(self, host: str, port: int, requested: str) -> None:
        self.host = host  # normalized, as the allowlist and the watch see it
        self.port = port
        self.requested = requested  # as the client wrote it, for the log
        self.bytes_out = 0
        self.decided = False  # its first layer has been chosen
        self.closed = False
        self.decrypted = False  # a secret's host, so its requests are seen
        # Until then, what the client has sent, read as it arrives.
        self.hello = names.Hello()
        self.held = bytearray()
        self.seen = 0  # events of mitmproxy's NextLayer already read
        self.writes = 0


class Refuse(layer.Layer):
    """Closes a tunnel the name check refused. Nothing the client sent
    reaches the destination."""

    def _handle_event(self, event: events.Event) -> layer.CommandGenerator[None]:
        if isinstance(event, events.Start):
            if self.context.server.connected:
                yield commands.CloseConnection(self.context.server)
            yield commands.CloseConnection(self.context.client)


class CountedTunnel(TCPLayer):
    """Relays a tunnel's bytes untouched, passing what the client sends
    through the upload watch. A write the cap refuses closes the tunnel."""

    def __init__(self, context, tunnel: Tunnel, watch: "uploads.UploadWatch | None") -> None:
        super().__init__(context, ignore=True)
        self.tunnel = tunnel
        self.watch = watch

    @expect(events.DataReceived, events.ConnectionClosed, TcpMessageInjected)
    def relay_messages(self, event: events.Event) -> layer.CommandGenerator[None]:
        if isinstance(event, events.DataReceived) and event.connection == self.context.client:
            if self.watch is not None:
                try:
                    self.watch.add(self.tunnel.host, self.tunnel.port, len(event.data))
                except uploads.UploadCut:
                    self._handle_event = self.done
                    yield commands.CloseConnection(self.context.server)
                    yield commands.CloseConnection(self.context.client)
                    return
            self.tunnel.bytes_out += len(event.data)
        yield from super().relay_messages(event)


class Boxen:
    def __init__(self, pol: policy_mod.Policy, name_check: str,
                 watch: "uploads.UploadWatch | None", resolver,
                 swapper: "placeholders.Swapper | None" = None) -> None:
        self.policy = pol
        self.swapper = swapper
        self.name_check = name_check  # enforce, report or off
        self.watch = watch
        self.resolver = resolver
        self.tunnels: dict[str, Tunnel] = {}  # by server connection id
        self.client_tunnel: dict[str, str] = {}  # client id -> server id

    def relay_upgrades(self) -> None:
        """Counts what a client sends after a 101 switched protocols, when
        no request is left to count. mitmproxy makes that connection's layer
        itself, so its HTTP layer is given this one to make instead. It needs
        mitmproxy's websocket option off (main.py), or a WebSocket gets
        mitmproxy's own layer, which reads each message and keeps them all in
        memory until the connection closes. Plain HTTP has no tunnel and
        isn't counted, before a 101 or after."""
        def upgraded(context) -> TCPLayer:
            t = self.tunnels.get(self.client_tunnel.get(context.client.id, ""))
            if t is None:
                return TCPLayer(context, ignore=True)
            return CountedTunnel(context, t, self.watch)
        http_layers.tcp = types.SimpleNamespace(TCPLayer=upgraded)

    # --- connections ---------------------------------------------------------

    def client_disconnected(self, client) -> None:
        sid = self.client_tunnel.pop(client.id, None)
        t = self.tunnels.pop(sid, None) if sid else None
        if t is not None and not t.closed:
            t.closed = True
            log(CLOSE, requested_host=t.requested, proxy_type="connect", project="bxn",
                bytes_out=t.bytes_out)

    # --- decisions -----------------------------------------------------------

    def _denied(self, flow: http.HTTPFlow, host: str, reason: str) -> None:
        body = f"Egress proxying is denied to host '{names.printable(host)}': {reason}.\n\n"
        if self.policy.deny_extra:
            body += self.policy.deny_extra + "\n"
        flow.response = http.Response.make(407, body.encode(), {"Content-Type": "text/plain"})

    async def _decide(self, flow: http.HTTPFlow, host: str, port: int, kind: str):
        """The decision for one destination, logged once. Returns the address
        to connect to, or None when the flow got a refusal."""
        requested = names.printable(f"{host}:{port}")
        d = self.policy.decide(host)
        if not d.allow:
            log(DECISION, allow=False, decision_reason=d.reason, enforce_would_deny=True,
                requested_host=requested, proxy_type=kind, project="bxn")
            self._denied(flow, f"{host}:{port}", d.reason)
            return None
        h = policy_mod.normalize(host)
        try:
            ip = await self._resolve(h)
        except (OSError, asyncio.TimeoutError, ValueError):
            # A name that doesn't resolve is no decision of the allowlist's:
            # smokescreen logged the allowlist's and failed the dial.
            log(DECISION, allow=True, decision_reason=d.reason, enforce_would_deny=d.would_deny,
                requested_host=requested, proxy_type=kind, project="bxn")
            flow.response = http.Response.make(502, b"Could not resolve the host.\n",
                                               {"Content-Type": "text/plain"})
            return None
        why = self.policy.address_denied(ip)
        if why:
            reason = f"The destination address ({ip}) was denied by rule '{why}'. {d.reason}"
            log(DECISION, allow=False, decision_reason=reason, enforce_would_deny=True,
                requested_host=requested, proxy_type=kind, project="bxn")
            self._denied(flow, f"{host}:{port}", reason)
            return None
        log(DECISION, allow=True, decision_reason=d.reason, enforce_would_deny=d.would_deny,
            requested_host=requested, proxy_type=kind, project="bxn")
        return ip

    async def _resolve(self, host: str) -> str:
        """The address to use for host: itself when it's an address, else the
        first IPv4 address it resolves to, else the first IPv6 one."""
        try:
            return str(ipaddress.ip_address(host))
        except ValueError:
            pass
        # .invalid never resolves (RFC 6761), so it isn't asked for. The ctl's
        # check probe is such a name, and its record must not wait on DNS.
        if host == "invalid" or host.endswith(".invalid"):
            raise socket.gaierror("an .invalid name")
        addrs = await asyncio.wait_for(self.resolver.lookup_ip(host), RESOLVE_TIMEOUT)
        if not addrs:
            raise socket.gaierror("no addresses")
        v4 = [a for a in addrs if ":" not in a]
        return (v4 or addrs)[0]

    async def http_connect(self, flow: http.HTTPFlow) -> None:
        host, port = flow.request.host, flow.request.port
        if self.policy.max_tunnels and len(self.tunnels) >= self.policy.max_tunnels:
            flow.response = http.Response.make(503, b"Too many open tunnels.\n",
                                               {"Content-Type": "text/plain"})
            return
        ip = await self._decide(flow, host, port, "connect")
        if ip is None:
            return
        flow.server_conn.address = (ip, port)
        t = Tunnel(policy_mod.normalize(host) or host, port, names.printable(f"{host}:{port}"))
        self.tunnels[flow.server_conn.id] = t
        self.client_tunnel[flow.client_conn.id] = flow.server_conn.id

    async def requestheaders(self, flow: http.HTTPFlow) -> None:
        if flow.request.method == "CONNECT" or flow.response is not None:
            return
        if flow.client_conn.tls_established:
            self._in_tunnel(flow)
            return
        # Plain HTTP through the proxy.
        await self._decide(flow, flow.request.host, flow.request.port, "http")

    def _refuse(self, flow: http.HTTPFlow, status: int, text: str) -> None:
        # mitmproxy streams a body over its threshold (256k), and a streamed
        # request can't be answered with a response of bxn's own: the
        # connection is closed instead, before anything goes on. The log line
        # is written before this, so `bxn egress log` still says why.
        if flow.request.stream:
            flow.kill()
            return
        flow.response = http.Response.make(status, (text + "\n").encode(), {"Content-Type": "text/plain"})

    def _in_tunnel(self, flow: http.HTTPFlow) -> None:
        """A request inside a tunnel decrypted for a secret's host."""
        sid = self.client_tunnel.get(flow.client_conn.id)
        t = self.tunnels.get(sid) if sid else None
        if t is None or not t.decrypted or self.swapper is None:
            self._refuse(flow, 403, "This tunnel isn't one bxn decrypts.")
            return
        # The request must name the tunnel's host: decrypted, the proxy can
        # check what a name check on the handshake alone couldn't. Refused in
        # every mode, report and off included: a tunnel is decrypted only to
        # carry a secret, and a shared front end could route a request naming
        # another host to someone else's site, with the secret in it.
        # HTTP/1.1's absolute form names a host in the request line too, and a
        # server takes that one over Host (RFC 9112, section 3.2.2), so both
        # must name it.
        req = flow.request
        for named in (req.host_header or "", *([req.authority] if req.authority else [])):
            h, sep, p = named.rpartition(":")
            # ASCII digits only: str.isdigit takes ² as well, which int()
            # refuses, and an exception here is only logged by mitmproxy,
            # which then sends the request on unchecked and uncounted.
            if not sep or not (p.isascii() and p.isdigit()) or "]" in p:
                h, p = named, ""
            if not names.same_host(h, t.host) or (p and int(p) != t.port):
                log(NAME_CHECK, level="warning", connect_host=names.printable(t.host), connect_port=t.port,
                    tls_name=names.printable(h), reason="host_mismatch", enforced=True)
                self._refuse(flow, 403, f"This tunnel is for {t.host}; the request named another host.")
                return
        try:
            fields, used = self.swapper.apply(t.host, req.path.encode("utf-8", "surrogateescape"),
                                              list(req.headers.fields))
        except placeholders.Refused as e:
            log(SECRET_REFUSED, level="warning", connect_host=names.printable(t.host), connect_port=t.port,
                secret=names.printable(e.name), reason=e.why)
            self._refuse(flow, 403, f"bxn refused a placeholder for {e.name}: {e.why}.")
            return
        if used:
            req.headers.fields = tuple(fields)
        self._count(flow, t)

    def _count(self, flow: http.HTTPFlow, t: Tunnel) -> None:
        """The upload watch for a decrypted request: its headers and its
        declared body before it goes, so the cap can refuse it; a body of no
        declared length as it streams, which can't be cut partway, so the
        cap refuses the next request instead."""
        req = flow.request
        n = len(req.method) + len(req.path) + 12 + sum(len(k) + len(v) + 4 for k, v in req.headers.fields)
        length = req.headers.get("content-length", "")
        if length.isdigit():
            n += int(length)
        if self.watch is not None:
            try:
                self.watch.add(t.host, t.port, n)
            except uploads.UploadCut:
                self._refuse(flow, 413, "Cut by the bxn upload cap: this host has been sent its limit for the hour.")
                return
        t.bytes_out += n
        # Chunked, or an HTTP/2 stream, which declares neither: counted as it
        # streams. A request with no body streams nothing.
        if not length.isdigit():
            watch = self.watch

            def counted(chunk: bytes) -> bytes:
                t.bytes_out += len(chunk)
                if watch is not None:
                    watch.add(t.host, t.port, len(chunk), may_cut=False)
                return chunk
            req.stream = counted

    async def server_connect(self, data) -> None:
        """Every connection out, whatever led to it, goes to an address the
        policy allows: a name is resolved and checked here, and an address
        that was checked already passes again."""
        server = data.server
        if server.address is None:
            return
        host, port = server.address[0], server.address[1]
        try:
            ip = await self._resolve(host)
        except (OSError, asyncio.TimeoutError, ValueError):
            server.error = "could not resolve the host"
            return
        why = self.policy.address_denied(ip)
        if why:
            server.error = f"address denied ({why})"
            return
        server.address = (ip, port)

    # --- tunnels -------------------------------------------------------------

    def next_layer(self, nl) -> None:
        """Chooses the layer inside each CONNECT tunnel, once its first bytes
        have been judged. Until then no layer is set, so mitmproxy waits for
        more of the ClientHello instead of starting TLS."""
        t = self.tunnels.get(nl.context.server.id)
        if t is None or t.decided:
            return
        bound = self.swapper is not None and t.host in self.swapper.hosts
        if self.name_check == "off" and not bound:
            t.decided = True
            nl.layer = CountedTunnel(nl.context, t, self.watch)
            return
        # Only the pieces that arrived since the last call, so each byte is
        # read once (mitmproxy keeps them all in nl.events until a layer is set).
        for ev in nl.events[t.seen:]:
            if isinstance(ev, events.DataReceived) and ev.connection == nl.context.client:
                t.held += ev.data
                t.writes += 1
        t.seen = len(nl.events)
        done, name, reason = t.hello.check(t.held, t.host)
        if not done and t.writes > names.MAX_WRITES:
            done, name, reason = True, "", names.MALFORMED
        if not done:
            nl.layer = None
            return
        t.held = bytearray()
        t.decided = True
        if not reason and bound:
            # A secret's host: mitmproxy's own TLS layers, as it would choose
            # them, so its requests can be checked and their placeholders
            # swapped. Every other host stays a tunnel it can't read.
            t.decrypted = True
            server_tls = ServerTLSLayer(nl.context)
            server_tls.child_layer = ClientTLSLayer(nl.context)
            nl.layer = server_tls
            return
        # A secret's host is decrypted only when the ClientHello names it, in
        # every mode. With the check off, any other tunnel to it is relayed
        # unread, as every tunnel is under off, and nothing is logged.
        if reason and self.name_check != "off":
            log(NAME_CHECK, level="warning", connect_host=names.printable(t.host),
                connect_port=t.port, tls_name=names.printable(name), reason=reason,
                enforced=self.name_check == "enforce")
            if self.name_check == "enforce":
                nl.layer = Refuse(nl.context)
                return
        nl.layer = CountedTunnel(nl.context, t, self.watch)
