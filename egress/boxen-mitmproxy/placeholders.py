# egress/boxen-mitmproxy/placeholders.py
# Placeholder secrets. A container holds a placeholder, bxn-secret- and 40
# hex digits, in place of a credential. Its proxy decrypts only the hosts a
# secret is bound to, and on requests to them swaps the placeholder for the
# real value in the request's headers, including inside Basic authentication
# as git sends it. The value never reaches the container.
#
# A placeholder anywhere else is refused, not swapped: in a request to a host
# its secret isn't bound to, or in a URL, where servers and logs keep it. A
# placeholder this generation doesn't know (one for a secret removed since)
# passes unchanged, worth nothing.
#
# The generation's secrets file (boxen-egress-ctl gen) has a line per secret:
# "<NAME> <placeholder> <host>...". The values come from systemd's
# ImportCredential, as boxen.<agent>.secret.<NAME> in $CREDENTIALS_DIRECTORY.

import base64
import binascii
import os
import re
from dataclasses import dataclass

PATTERN = re.compile(rb"bxn-secret-[0-9a-f]{40}")
_NAME = re.compile(r"^[A-Z_][A-Z0-9_]{0,63}$")
_REV = re.compile(r"^[0-9a-f]{8,64}$")


class SecretsError(ValueError):
    pass


@dataclass(frozen=True)
class Secret:
    name: str
    placeholder: bytes
    hosts: frozenset
    value: bytes | None  # None when its value wasn't passed in


class Refused(Exception):
    """A request that carries a placeholder where it mustn't go."""

    def __init__(self, name: str, why: str) -> None:
        super().__init__(f"{name}: {why}")
        self.name = name
        self.why = why


def load(path: str, cred_dir: str | None, agent: str) -> list[Secret]:
    out = []
    with open(path, encoding="ascii") as f:
        for line_no, line in enumerate(f, 1):
            w = line.split()
            if not w:
                continue
            if len(w) < 4 or not _NAME.match(w[0]) or not PATTERN.fullmatch(w[1].encode()) or not _REV.match(w[2]):
                raise SecretsError(f"{path} line {line_no}: want <NAME> <placeholder> <rev> <host>...")
            value = None
            if cred_dir:
                # The value stored under this generation's revision: one
                # stored later is never sent to these, older, hosts.
                p = os.path.join(cred_dir, f"boxen.{agent}.secret.{w[0]}.{w[2]}")
                try:
                    with open(p, "rb") as v:
                        value = v.read()
                except FileNotFoundError:
                    value = None
            out.append(Secret(w[0], w[1].encode(), frozenset(h.lower() for h in w[3:]), value))
    return out


class Swapper:
    def __init__(self, secrets: list[Secret]) -> None:
        self.by_placeholder = {s.placeholder: s for s in secrets}
        self.hosts = frozenset(h for s in secrets for h in s.hosts)

    def _swap(self, data: bytes, host: str) -> tuple[bytes, list[str]]:
        used: list[str] = []

        def one(m: re.Match) -> bytes:
            s = self.by_placeholder.get(m.group(0))
            if s is None:
                return m.group(0)
            if host not in s.hosts:
                raise Refused(s.name, "sent to a host it isn't bound to")
            if s.value is None:
                raise Refused(s.name, "has no value in this proxy")
            used.append(s.name)
            return s.value

        return PATTERN.sub(one, data), used

    def apply(self, host: str, target: bytes, headers: list[tuple[bytes, bytes]]
              ) -> tuple[list[tuple[bytes, bytes]], list[str]]:
        """The request's headers with each placeholder bound to host swapped
        for its value, and the names swapped. Raises Refused for a known
        placeholder in the URL, or in a header to a host it isn't bound to."""
        host = host.lower()
        m = PATTERN.search(target)
        if m and m.group(0) in self.by_placeholder:
            raise Refused(self.by_placeholder[m.group(0)].name, "in a URL")
        out, used = [], []
        for k, v in headers:
            v2, u = self._swap(v, host)
            if not u:
                v2, u = self._basic(v, host)
            out.append((k, v2))
            used += u
        return out, used

    def _basic(self, v: bytes, host: str) -> tuple[bytes, list[str]]:
        """Basic authentication: the placeholder is inside base64, where git
        and gh put a token. Decoded, swapped and encoded again."""
        scheme, _, rest = v.partition(b" ")
        if scheme.lower() != b"basic" or not rest:
            return v, []
        try:
            raw = base64.b64decode(rest.strip(), validate=True)
        except (binascii.Error, ValueError):
            return v, []
        raw2, used = self._swap(raw, host)
        if not used:
            return v, []
        return scheme + b" " + base64.b64encode(raw2), used
