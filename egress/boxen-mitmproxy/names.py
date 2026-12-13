# egress/boxen-mitmproxy/names.py
# The TLS name check: a tunnel the allowlist let through for one host must be
# used for that host. The proxy allows a tunnel by the host in the CONNECT
# line, and a client could then use it for a different name served from the
# same front end. So the first bytes the client sends must be a TLS
# ClientHello whose server name is the host it asked for. The ClientHello is
# plain text, so nothing is decrypted to read it.
#
# check() reads what the client has sent so far and says whether it has the
# whole ClientHello yet, and if so whether the tunnel may be used. The limits
# are the ones boxen-smokescreen used, so a ClientHello is judged the same way.

from mitmproxy.tls import ClientHello

# TLS allows a record body of at most 16 KB (RFC 8446, 5.1).
MAX_RECORD = 16384
# The largest ClientHello read, as crypto/tls's maxHandshake.
MAX_HELLO = 65536
# A client may split its ClientHello across several handshake records. They
# are held back until it is whole, but never more than the largest ClientHello
# plus the headers of the records it fills, far more than any client sends.
MAX_HELD = 4 + MAX_HELLO + 5 * ((4 + MAX_HELLO + MAX_RECORD - 1) // MAX_RECORD)

# The reasons a tunnel is refused, as the log calls them.
NOT_TLS, MALFORMED, NO_NAME, MISMATCH = "not_tls", "malformed", "no_name", "mismatch"


def _msg_len(m: bytes) -> int:
    # A handshake message is a type byte and a 3-byte length, then the body.
    return m[1] << 16 | m[2] << 8 | m[3]


def _whole(m: bytes) -> bool:
    return len(m) >= 4 and len(m) >= 4 + _msg_len(m)


# A client writes its ClientHello in one go, which arrives in at most a few
# dozen pieces even at its largest. Until a verdict, the proxy keeps every
# piece, and mitmproxy joins them each time one arrives, so a client that
# sends a byte at a time is refused past this many, as malformed.
MAX_WRITES = 256


class Hello:
    """What a tunnel's client has sent so far, read as it arrives: each record
    is read once, so a ClientHello split into many tiny records costs no more
    than one in a single record."""

    __slots__ = ("end", "msg")

    def __init__(self) -> None:
        self.end = 0  # held[:end] is whole records, read into msg
        self.msg = bytearray()  # the handshake bytes of those records

    def check(self, held, host: str) -> tuple[bool, str, str]:
        """Judge the bytes a client has sent at the start of a tunnel to host.
        held is everything it has sent so far; each call's held starts with
        the last call's.

        Returns (done, name, reason). done is False while more bytes are
        needed. Once done, reason is "" when the ClientHello names host, and
        otherwise says why the tunnel is refused; name is the server name it
        gave, if any. The verdict depends only on the records, never on how
        the client split its writes.
        """
        b = held
        # Every TLS connection starts with a handshake record (type 22).
        # Anything else is another protocol, where the proxy can't see a name.
        if b and b[0] != 22:
            return True, "", NOT_TLS
        msg = self.msg
        while not _whole(msg):
            # The records so far and the next must fit in what may be held back.
            if (len(msg) >= 4 and _msg_len(msg) > MAX_HELLO) or self.end + 5 > MAX_HELD:
                return True, "", MALFORMED
            end = self.end
            if len(b) - end < 5:
                return False, "", ""
            # Until the ClientHello is whole, a client sends only handshake
            # records, none empty (RFC 8446, 5.1). A record longer than TLS
            # allows isn't TLS.
            n = b[end + 3] << 8 | b[end + 4]
            if b[end] != 22 or n == 0 or n > MAX_RECORD or end + 5 + n > MAX_HELD:
                return True, "", MALFORMED
            if len(b) - end < 5 + n:
                return False, "", ""
            msg += b[end + 5 : end + 5 + n]
            self.end = end + 5 + n
        name = hello_name(bytes(msg))
        if name is None:
            # Not a ClientHello that parses, so a server might read a name out
            # of it that this check didn't.
            return True, "", MALFORMED
        if name == "":
            # No name: a shared front end would pick a site some other way.
            return True, "", NO_NAME
        if not same_host(name, host):
            # The tunnel was allowed for host and is being used for name.
            return True, name, MISMATCH
        return True, name, ""


def check(held: bytes, host: str) -> tuple[bool, str, str]:
    """Hello.check on all of held at once, for a caller with no state to keep."""
    return Hello().check(held, host)


def hello_name(msg: bytes) -> str | None:
    """The server name in a whole handshake message, "" for none, or None
    when it isn't a ClientHello that parses."""
    if len(msg) < 4 or msg[0] != 1:
        return None
    body = msg[4 : 4 + _msg_len(msg)]
    try:
        sni = ClientHello(body).sni
    except Exception:
        return None
    if sni is None:
        return ""
    if not isinstance(sni, str) or not sni.isascii():
        return None
    return sni


def same_host(a: str, b: str) -> bool:
    """Compare hostnames as DNS does: ASCII letters in either case, and one
    trailing dot ignored. str.casefold isn't used because it also folds
    non-ASCII letters, such as the Kelvin sign into k."""
    a = a[:-1] if a.endswith(".") else a
    b = b[:-1] if b.endswith(".") else b
    if a == "" or len(a) != len(b):
        return False
    for x, y in zip(a, b):
        if "A" <= x <= "Z":
            x = chr(ord(x) + 32)
        if "A" <= y <= "Z":
            y = chr(ord(y) + 32)
        if x != y:
            return False
    return True


def printable(s: str) -> str:
    """A name from the client, safe to log: cut short, and anything but
    printable ASCII replaced, so it can't reach a terminal as an escape."""
    s = s[:253]
    return "".join(c if "\x21" <= c <= "\x7e" else "?" for c in s)


def printable_text(s: str) -> str:
    """A message of bxn's own, safe to log: as printable, but spaces kept."""
    s = s[:300]
    return "".join(c if "\x20" <= c <= "\x7e" else "?" for c in s)
