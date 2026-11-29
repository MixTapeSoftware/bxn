# egress/boxen-mitmproxy/policy.py
# A generation's policy: the files boxen-egress-ctl's gen writes, read the way
# smokescreen read them, and the decisions they make. The files keep
# smokescreen's format, so the ctl, its tests and a generation written before
# the switch read the same:
#
#   acl.yaml     version: v1; services: []; default: {project, action,
#                allowed_domains}. action is enforce, report or open.
#   config.yaml  resolver_addresses, deny_ranges, allow_ranges, exit_timeout,
#                max_concurrent_connect_tunnels, deny_message_extra, and
#                allow_missing_role (always true; bxn uses no client roles).
#                upstream_ca_file is for tests: a CA to trust, besides certifi's,
#                for servers a secret's host is decrypted for. bxn writes none.
#
# Decisions carry smokescreen's reasons word for word, since the ctl's check
# matches on them.

import ipaddress
import re
from dataclasses import dataclass, field

from ruamel.yaml import YAML

ALLOWED = "host matched allowed domain in rule"
DEFAULT = "default rule policy used"
NO_HOST = "Destination host cannot be determined"

# Addresses no agent may reach whatever the configuration says, as
# smokescreen refused them: anything not globally routable (private,
# loopback, link-local, shared, documentation, reserved) and multicast.
# allow_ranges can open one of them, as smokescreen's could; bxn writes none.
_ACL_KEYS = {"version", "services", "default"}
_RULE_KEYS = {"project", "action", "allowed_domains", "name"}
_CONFIG_KEYS = {"allow_missing_role", "exit_timeout", "max_concurrent_connect_tunnels",
                "resolver_addresses", "deny_ranges", "allow_ranges", "deny_message_extra",
                "upstream_ca_file"}

_DURATION = re.compile(r"^(?:(\d+)h)?(?:(\d+)m)?(?:(\d+)s)?$")


class PolicyError(ValueError):
    pass


@dataclass(frozen=True)
class Decision:
    allow: bool
    would_deny: bool
    reason: str


@dataclass
class Policy:
    action: str  # enforce, report or open
    globs: list[str]
    resolvers: list[str] = field(default_factory=list)
    deny: list = field(default_factory=list)
    allow_ranges: list = field(default_factory=list)
    exit_timeout: float = 0.0
    max_tunnels: int = 0
    deny_extra: str = ""
    upstream_ca: str = ""

    def decide(self, host: str) -> Decision:
        """The allowlist's decision for a destination host, before its
        address is known."""
        h = normalize(host)
        if h is None or ":" in h:
            # smokescreen refuses an IPv6 literal, and a host it can't parse.
            return Decision(False, True, NO_HOST)
        if any(matches(h, g) for g in self.globs):
            return Decision(True, False, ALLOWED)
        if self.action == "enforce":
            return Decision(False, True, DEFAULT)
        if self.action == "report":
            return Decision(True, True, DEFAULT)
        return Decision(True, False, DEFAULT)

    def address_denied(self, ip: str) -> str:
        """Why an address may not be reached, or "" when it may."""
        a = ipaddress.ip_address(ip)
        if any(a in r for r in self.allow_ranges):
            return ""
        if any(a in r for r in self.deny):
            return "Deny: User Configured"
        if a.is_multicast or not a.is_global:
            return "Deny: Private Range"
        return ""


def normalize(host: str) -> str | None:
    """A destination host as the allowlist compares it: lowercase, without
    trailing dots, in punycode. None when it isn't a hostname or address."""
    if not host:
        return None
    try:
        return str(ipaddress.ip_address(host.strip("[]")))
    except ValueError:
        pass
    h = host.rstrip(".").lower()
    if not h:
        return None
    if not h.isascii():
        try:
            h = h.encode("idna").decode("ascii")
        except UnicodeError:
            return None
    if any(c <= " " or c == "\x7f" for c in h):
        return None
    return h


def matches(host: str, glob: str) -> bool:
    """smokescreen's HostMatchesGlob: "*.d" covers every subdomain of d, at
    any depth, but not d itself; anything else must equal the host."""
    g = glob.rstrip(".").lower()
    if g.startswith("*."):
        return host.endswith("." + g[2:])
    return host == g


def _load(path: str):
    with open(path, encoding="utf-8") as f:
        data = YAML(typ="safe", pure=True).load(f)
    if not isinstance(data, dict):
        raise PolicyError(f"{path}: not a mapping")
    return data


def _ranges(path: str, key: str, values) -> list:
    if values is None:
        return []
    if not isinstance(values, list):
        raise PolicyError(f"{path}: {key} must be a list")
    out = []
    for v in values:
        try:
            out.append(ipaddress.ip_network(str(v), strict=False))
        except ValueError as e:
            raise PolicyError(f"{path}: bad range in {key}: {v}") from e
    return out


def duration(s: str) -> float:
    """A Go-style duration such as 3h, 90m or 5s."""
    m = _DURATION.match(str(s))
    if not m or not any(m.groups()):
        raise PolicyError(f"bad duration: {s}")
    h, mi, se = (int(x) if x else 0 for x in m.groups())
    return h * 3600 + mi * 60 + se


def load(acl_path: str, config_path: str) -> Policy:
    acl = _load(acl_path)
    if set(acl) - _ACL_KEYS:
        raise PolicyError(f"{acl_path}: unknown keys: {', '.join(sorted(set(acl) - _ACL_KEYS))}")
    if acl.get("version") != "v1":
        raise PolicyError(f"{acl_path}: version must be v1")
    if acl.get("services") not in (None, []):
        raise PolicyError(f"{acl_path}: bxn writes no services")
    rule = acl.get("default")
    if not isinstance(rule, dict) or set(rule) - _RULE_KEYS:
        raise PolicyError(f"{acl_path}: default must be a rule with {', '.join(sorted(_RULE_KEYS))}")
    action = rule.get("action")
    if action not in ("enforce", "report", "open"):
        raise PolicyError(f"{acl_path}: action must be enforce, report or open, not {action!r}")
    globs = rule.get("allowed_domains") or []
    if not isinstance(globs, list) or not all(isinstance(g, str) and g for g in globs):
        raise PolicyError(f"{acl_path}: allowed_domains must be a list of hostnames")

    cfg = _load(config_path)
    if set(cfg) - _CONFIG_KEYS:
        raise PolicyError(f"{config_path}: unknown keys: {', '.join(sorted(set(cfg) - _CONFIG_KEYS))}")
    resolvers = []
    for r in cfg.get("resolver_addresses") or []:
        host, sep, port = str(r).rpartition(":")
        if not sep or port != "53":
            raise PolicyError(f"{config_path}: a resolver is <address>:53, not {r}")
        try:
            resolvers.append(str(ipaddress.ip_address(host.strip("[]"))))
        except ValueError as e:
            raise PolicyError(f"{config_path}: bad resolver address: {r}") from e
    max_tunnels = cfg.get("max_concurrent_connect_tunnels", 0)
    if not isinstance(max_tunnels, int) or max_tunnels < 0:
        raise PolicyError(f"{config_path}: max_concurrent_connect_tunnels must be a whole number")
    return Policy(
        action=action,
        globs=[g.lower().rstrip(".") for g in globs],
        resolvers=resolvers,
        deny=_ranges(config_path, "deny_ranges", cfg.get("deny_ranges")),
        allow_ranges=_ranges(config_path, "allow_ranges", cfg.get("allow_ranges")),
        exit_timeout=duration(cfg["exit_timeout"]) if cfg.get("exit_timeout") else 0.0,
        max_tunnels=max_tunnels,
        deny_extra=str(cfg.get("deny_message_extra") or ""),
        upstream_ca=str(cfg.get("upstream_ca_file") or ""),
    )
