# egress/boxen-mitmproxy/uploads.py
# The upload watch: an early warning for bulk uploads to an allowed host. The
# proxy can't see what a tunnel carries, but it sees how much. It counts the
# bytes the client sends through CONNECT tunnels, across every tunnel of this
# proxy process, over the trailing hour (in one-minute slots), against the
# limit that applies to the tunnel's host. The first time a count goes over
# its limit, it writes one log line; it writes no other for that count until
# an hour has passed.
#
# What shares a count, so that spreading an upload over many names doesn't
# multiply the limit:
#   - a host with its own entry in the limits has a count of its own;
#   - hosts a wildcard entry ("*.example.com") covers share that wildcard's
#     count, so the wildcard's limit is for all of them together;
#   - any other host gets the default limit, with a count of its own, except
#     that hosts under one wildcard of the allowlist share a count, since
#     the allowlist lets a container make up any number of such names.
#
# The counts are kept for at most MAX_COUNTS hosts with the default. Past
# that, once hosts with nothing in the hour have been dropped, any other such
# host is counted in one shared overflow count with the default limit:
# counting them together is stricter, never looser.
#
# With the cap on (and the mode enforce), a write that would take a count over
# its limit is refused instead, which closes its tunnel, and so is every write
# counted there until enough of the hour's bytes have aged out.
#
# The counts live in memory: a new generation starts from zero, and a
# draining one keeps its own.
#
# boxen-proxy-run sets BOXEN_UPLOAD_LIMITS to the generation's limits file,
# one "<host>|*.<domain>|default <bytes>|off" per line, and BOXEN_UPLOAD_CAP
# to on or off. This is the same watch, file format and log line that
# boxen-smokescreen had.

import os
import time
from typing import Callable

from names import printable

# The one log line for a count over its limit; boxen-egress-ctl looks for it.
MESSAGE = "BOXEN-UPLOAD-LIMIT"
SLOTS = 60  # one per minute of the hour
# How many hosts with the default limit get a count of their own. Counts with
# nothing in the hour are dropped to make room, at most once a minute.
MAX_COUNTS = 10000
# The name the log gives the shared count for hosts past MAX_COUNTS.
OVERFLOW = "overflow"


class UploadCut(Exception):
    """A write the cap refused; its tunnel is closed."""


class _Count:
    """One count's bytes per minute, in a ring indexed by Unix minute."""

    __slots__ = ("minute", "bytes", "quiet")

    def __init__(self) -> None:
        self.minute = [0] * SLOTS
        self.bytes = [0] * SLOTS
        self.quiet = 0.0  # no other log line before this

    def sent(self, m: int) -> int:
        """The count's total for the hour up to minute m."""
        return sum(b for mm, b in zip(self.minute, self.bytes) if mm > m - SLOTS)

    def count(self, m: int, n: int) -> None:
        i = m % SLOTS
        if self.minute[i] != m:
            self.minute[i], self.bytes[i] = m, 0
        self.bytes[i] += n


def read_limits(path: str) -> dict[str, int]:
    """The limits file: "<key> <bytes>|off" per line, 0 meaning off."""
    limits: dict[str, int] = {}
    with open(path, encoding="utf-8") as f:
        for line_no, line in enumerate(f, 1):
            w = line.split()
            if not w:
                continue
            size = w[-1]
            # A size is decimal digits, which int() would take with a sign or
            # underscores too.
            ok = len(w) == 2 and (size == "off" or (size.isascii() and size.isdigit()))
            if not ok:
                raise ValueError(f"{path} line {line_no}: want <host> <bytes>|off")
            n = 0 if size == "off" else int(size)
            if n >= 1 << 63:
                raise ValueError(f"{path} line {line_no}: want <host> <bytes>|off")
            limits[w[0]] = n
    return limits


def wildcard_for(has: Callable[[str], bool], host: str) -> str:
    """The longest wildcard that has covers host ("*.d" covers subdomains of
    d, not d itself, as in the allowlist), or ""."""
    d = host
    while "." in d:
        d = d[d.index(".") + 1 :]
        if has("*." + d):
            return "*." + d
    return ""


class UploadWatch:
    def __init__(self, limits: dict[str, int], cut: bool, log: Callable[..., None],
                 now: Callable[[], float] = time.time) -> None:
        self.limits = limits
        self.allow: set[str] = set()  # the allowlist's wildcards, as "*.domain"
        self.cut = cut
        self.now = now
        self.log = log
        self.counts: dict[str, _Count] = {}
        self.overflow = _Count()
        self.pruned = -1  # the minute counts were last pruned

    def allow_wildcards(self, globs) -> None:
        """Takes the wildcards from the allowlist, so that the hosts under
        each share a count. Call it before the proxy starts."""
        for g in globs:
            g = g.lower().rstrip(".")
            if g.startswith("*.") and len(g) > 2:
                self.allow.add(g)

    def limit_for(self, host: str) -> tuple[str, int]:
        """host's limit and the entry it comes from: its own entry, else the
        longest wildcard that covers it, else "default". 0 means no limit."""
        if host in self.limits:
            return host, self.limits[host]
        k = wildcard_for(lambda k: k in self.limits, host)
        if k:
            return k, self.limits[k]
        return "default", self.limits.get("default", 0)

    def count_for(self, host: str, key: str) -> str:
        """The count host's bytes go to, given the entry its limit comes
        from: the entry itself, unless that is the default, which is counted
        per host or per wildcard of the allowlist."""
        if key != "default":
            return key
        return wildcard_for(lambda k: k in self.allow, host) or host

    def add(self, host: str, port: int, n: int, may_cut: bool = True) -> None:
        """Decides on n more bytes for host: counts them, or, when the cap is
        on and they would take host's count over its limit, counts nothing
        and raises UploadCut. may_cut=False counts and logs them whatever the
        cap, for bytes already on their way that nothing can stop."""
        key, limit = self.limit_for(host)
        if limit == 0:
            return
        name = self.count_for(host, key)
        now = self.now()
        m = int(now // 60)
        h = self.counts.get(name)
        if h is None:
            # Only hosts with the default and no allowlist wildcard can be any
            # number; entries and wildcards are as many as their files.
            bounded = key != "default" or name != host
            if not bounded and len(self.counts) >= MAX_COUNTS and self.pruned != m:
                self._prune(now, m)
                self.pruned = m
            if bounded or len(self.counts) < MAX_COUNTS:
                h = self.counts[name] = _Count()
            else:
                h, name = self.overflow, OVERFLOW
        sent = h.sent(m)
        if sent + n <= limit:
            h.count(m, n)
            return
        if self.cut and may_cut:
            self._report(h, now, host, port, key, name, sent, limit)
            raise UploadCut(host)
        h.count(m, n)
        self._report(h, now, host, port, key, name, sent + n, limit, cut=False)

    def _report(self, h: _Count, now: float, host: str, port: int, key: str, name: str,
                sent: int, limit: int, cut: bool | None = None) -> None:
        """The count's log line, at most once an hour: the host whose write
        crossed the limit, the entry the limit comes from, the count it went
        to, what that count was sent in the hour, the limit and whether the
        tunnel was cut. Never bytes of the stream."""
        if now < h.quiet:
            return
        h.quiet = now + SLOTS * 60
        self.log(MESSAGE, level="warning", connect_host=printable(host), connect_port=port,
                 limit_key=printable(key), counted_for=printable(name),
                 window_bytes=sent, limit_bytes=limit, cut=self.cut if cut is None else cut)

    def _prune(self, now: float, m: int) -> None:
        """Drops counts with nothing in the hour and no log line to hold back."""
        for name in [k for k, h in self.counts.items() if h.sent(m) == 0 and now >= h.quiet]:
            del self.counts[name]


def from_env(enforce: bool, log: Callable[..., None]) -> "UploadWatch | None":
    """The watch boxen-proxy-run asks for, or None when there are no limits,
    so nothing is counted. The caller sets the allowlist's wildcards."""
    capped = os.environ.get("BOXEN_UPLOAD_CAP", "")
    if capped not in ("", "on", "off"):
        raise ValueError(f"BOXEN_UPLOAD_CAP must be on or off, not {capped!r}")
    path = os.environ.get("BOXEN_UPLOAD_LIMITS", "")
    if not path:
        return None
    return UploadWatch(read_limits(path), enforce and capped == "on", log)
