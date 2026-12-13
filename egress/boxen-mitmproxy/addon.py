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

from mitmproxy import http
from mitmproxy.proxy import commands, events, layer
from mitmproxy.proxy.layers.tcp import TCPLayer, TcpMessageInjected
from mitmproxy.proxy.utils import expect

import names
import policy as policy_mod
import uploads

DECISION = "CANONICAL-PROXY-DECISION"
CLOSE = "CANONICAL-PROXY-CN-CLOSE"
NAME_CHECK = "BOXEN-TLS-NAME-CHECK"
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

    __slots__ = ("host", "port", "requested", "bytes_out", "decided", "closed", "hello", "held", "seen", "writes")

    def __init__(self, host: str, port: int, requested: str) -> None:
        self.host = host  # normalized, as the allowlist and the watch see it
        self.port = port
        self.requested = requested  # as the client wrote it, for the log
        self.bytes_out = 0
        self.decided = False  # its first layer has been chosen
        self.closed = False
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
                 watch: "uploads.UploadWatch | None", resolver) -> None:
        self.policy = pol
        self.name_check = name_check  # enforce, report or off
        self.watch = watch
        self.resolver = resolver
        self.tunnels: dict[str, Tunnel] = {}  # by server connection id
        self.client_tunnel: dict[str, str] = {}  # client id -> server id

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
        # Plain HTTP through the proxy. A tunnel is never decrypted, so every
        # request seen here is one.
        if flow.request.method == "CONNECT" or flow.response is not None:
            return
        await self._decide(flow, flow.request.host, flow.request.port, "http")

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
        if self.name_check == "off":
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
        if reason:
            log(NAME_CHECK, level="warning", connect_host=names.printable(t.host),
                connect_port=t.port, tls_name=names.printable(name), reason=reason,
                enforced=self.name_check == "enforce")
            if self.name_check == "enforce":
                nl.layer = Refuse(nl.context)
                return
        nl.layer = CountedTunnel(nl.context, t, self.watch)
