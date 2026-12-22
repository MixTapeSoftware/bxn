# egress/boxen-mitmproxy/main.py
# One generation of an agent's proxy: mitmproxy with bxn's addon (addon.py).
# boxen-proxy-run starts it with smokescreen's flags, so the ctl's units and
# its check copy didn't change:
#
#   main.py --config-file <config.yaml> --egress-acl-file <acl.yaml>
#           [--listen-ip <ip> --listen-port <port>]
#
# A generation accepts on the agent's socket, which systemd holds and every
# generation inherits (EINHORN_FD_0, as smokescreen's einhorn support read
# it), so while one hands over to the next, new connections wait in the
# socket's queue instead of being refused. Once it accepts, it sends the
# einhorn ack the ctl's widen and tighten wait for. On SIGTERM it stops
# accepting and keeps its open connections until they close or exit_timeout
# passes; the ctl's stop follows with SIGKILL after TimeoutStopSec. The check
# copy listens on --listen-ip and --listen-port instead.
#
# BOXEN_TLS_NAME_CHECK (enforce, report or off), BOXEN_UPLOAD_LIMITS and
# BOXEN_UPLOAD_CAP come from boxen-proxy-run, as before. So do BOXEN_SECRETS,
# the generation's secrets file, and BOXEN_AGENT; the secrets' values and the
# agent's certificate authority come from systemd, in CREDENTIALS_DIRECTORY.

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import argparse  # noqa: E402
import asyncio  # noqa: E402
import logging  # noqa: E402
import signal  # noqa: E402
import socket  # noqa: E402
import tempfile  # noqa: E402

import mitmproxy_rs  # noqa: E402
from mitmproxy import options  # noqa: E402
from mitmproxy.proxy import mode_servers  # noqa: E402
from mitmproxy.tools.dump import DumpMaster  # noqa: E402

import addon  # noqa: E402
import names  # noqa: E402
import placeholders  # noqa: E402
import policy  # noqa: E402
import uploads  # noqa: E402


class JsonLogs(logging.Handler):
    """mitmproxy's own warnings, as records with no text: its messages can
    quote a request, and the journal must never hold URLs, headers or
    bodies. The logger's name and the exception's type say where to look."""

    def emit(self, record: logging.LogRecord) -> None:
        fields = {"logger": record.name}
        if record.exc_info and record.exc_info[0] is not None:
            fields["exception"] = record.exc_info[0].__name__
        addon.log("mitmproxy " + record.levelname.lower(), level=record.levelname.lower(), **fields)


def parse_args(argv):
    p = argparse.ArgumentParser(description="One generation of a bxn egress proxy.")
    p.add_argument("--config-file", required=True)
    p.add_argument("--egress-acl-file", required=True)
    p.add_argument("--listen-ip", default="")
    p.add_argument("--listen-port", type=int, default=0)
    return p.parse_args(argv)


def inherited_fd():
    """The agent's socket, when systemd passed it, or None."""
    if os.environ.get("EINHORN_FD_COUNT") != "1":
        return None
    try:
        return int(os.environ["EINHORN_FD_0"])
    except (KeyError, ValueError):
        return None


class Listener:
    """Makes mitmproxy accept on the inherited socket instead of binding a
    port, and keeps the server so a drain can stop accepting."""

    def __init__(self, fd):
        self.fd = fd
        self.servers = []
        self.ready = asyncio.Event()

    def install(self) -> None:
        original = mode_servers.AsyncioServerInstance.listen
        me = self

        async def listen(instance, host, port):
            if me.fd is None:
                servers = await original(instance, host, port)
            else:
                sock = socket.socket(fileno=me.fd)
                sock.setblocking(False)
                servers = [await asyncio.start_server(instance.handle_stream, sock=sock)]
            me.servers.extend(servers)
            me.ready.set()
            return servers

        mode_servers.RegularInstance.listen = listen

    def stop_accepting(self) -> None:
        for s in self.servers:
            s.close()

    async def drained(self) -> None:
        """Every connection a server accepted has closed. asyncio counts a
        connection when it accepts it, before any of mitmproxy's or bxn's
        code sees it (Python 3.12.1 and later), so none is missed; one still
        in the socket's queue is left there for the next generation."""
        await asyncio.gather(*(s.wait_closed() for s in self.servers))


def send_ack() -> None:
    """The einhorn ack, as smokescreen sent it: URL-escaped YAML on one line.
    The ctl matches the pid in it to the unit's main process."""
    path = os.environ.get("EINHORN_SOCK_PATH")
    if not path:
        return
    line = f"command: worker:ack\npid: {os.getpid()}\n"
    line = line.replace("%", "%25").replace("\n", "%0A") + "\n"
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.connect(path)
        s.sendall(line.encode())


async def run(args) -> int:
    # The drain relies on Server.wait_closed waiting for accepted connections.
    if sys.version_info < (3, 12, 1):
        raise ValueError("needs Python 3.12.1 or later")
    pol = policy.load(args.egress_acl_file, args.config_file)
    name_check = os.environ.get("BOXEN_TLS_NAME_CHECK") or "enforce"
    if name_check not in ("enforce", "report", "off"):
        addon.log("BOXEN_TLS_NAME_CHECK must be enforce, report or off", level="fatal")
        return 1
    watch = uploads.from_env(name_check == "enforce", addon.log)
    if watch is not None:
        watch.allow_wildcards(pol.globs)

    fd = None if args.listen_port else inherited_fd()
    listener = Listener(fd)
    listener.install()

    swapper = None
    agent = os.environ.get("BOXEN_AGENT", "")
    creds = os.environ.get("CREDENTIALS_DIRECTORY")
    confdir = tempfile.mkdtemp(prefix="boxen-mitmproxy-")
    if os.environ.get("BOXEN_SECRETS"):
        swapper = placeholders.Swapper(placeholders.load(os.environ["BOXEN_SECRETS"], creds, agent))
        # It decrypts for these secrets' hosts with the agent's own
        # authority, the one its container trusts.
        ca = os.path.join(creds or "", f"boxen.{agent}.ca")
        if not creds or not os.path.isfile(ca):
            raise policy.PolicyError(f"this generation has secrets, but no certificate authority for {agent} was passed in")
        with open(ca, "rb") as src, open(os.path.join(confdir, "mitmproxy-ca.pem"), "wb") as dst:
            dst.write(src.read())
        os.chmod(os.path.join(confdir, "mitmproxy-ca.pem"), 0o600)
    # Otherwise mitmproxy makes a throwaway authority in its confdir, in the
    # unit's private /tmp, that nothing uses: this proxy decrypts nothing.
    opts = options.Options(confdir=confdir)
    master = DumpMaster(opts, with_termlog=False, with_dumper=False)
    # Most options belong to addons, so they exist only once the master has
    # loaded them.
    opts.update(
        mode=["regular"],
        listen_host=args.listen_ip or "127.0.0.1",
        listen_port=args.listen_port or 0,
        # Connect when the tunnel opens, as smokescreen did, so a destination
        # that can't be reached fails the CONNECT.
        connection_strategy="eager",
        # mitmproxy serves its own pages at http://mitm.it; nothing here may
        # answer for a host the allowlist didn't decide on.
        onboarding=False,
        # Plain HTTP bodies stream through instead of being held in memory.
        stream_large_bodies="256k",
        # A WebSocket is relayed and counted like any other protocol a
        # request switches to (addon.py, relay_upgrades), never read.
        websocket=False,
    )
    if pol.upstream_ca:
        opts.update(ssl_verify_upstream_trusted_ca=pol.upstream_ca)
    resolver = mitmproxy_rs.dns.DnsResolver(name_servers=pol.resolvers or None, use_hosts_file=True)
    boxen = addon.Boxen(pol, name_check, watch, resolver, swapper)
    boxen.relay_upgrades()
    master.addons.add(boxen)

    loop = asyncio.get_running_loop()
    draining = asyncio.Event()

    async def drain():
        if draining.is_set():
            return
        draining.set()
        listener.stop_accepting()
        if pol.exit_timeout > 0:
            try:
                await asyncio.wait_for(listener.drained(), pol.exit_timeout)
            except asyncio.TimeoutError:
                pass
        master.shutdown()

    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, lambda: asyncio.ensure_future(drain()))

    async def ack_when_ready():
        await listener.ready.wait()
        if fd is not None:
            try:
                send_ack()
            except OSError:
                addon.log("could not send the ready ack", level="error")
                master.shutdown()

    asyncio.ensure_future(ack_when_ready())
    await master.run()
    return 0


def main(argv=None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    root = logging.getLogger()
    root.handlers[:] = [JsonLogs(level=logging.WARNING)]
    root.setLevel(logging.WARNING)
    try:
        return asyncio.run(run(args))
    except (policy.PolicyError, placeholders.SecretsError, ValueError, OSError) as e:
        # In msg: boxen-proxy-run's log filter drops a record's error field.
        # These name a file, a key or a socket, never traffic.
        addon.log("could not start: " + names.printable_text(str(e)), level="fatal")
        return 1
    except Exception as e:  # a bug: say where, as a record, not a traceback
        addon.log("could not start: " + type(e).__name__, level="fatal")
        return 1


if __name__ == "__main__":
    sys.exit(main())
