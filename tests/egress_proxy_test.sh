#!/bin/bash
# tests/egress_proxy_test.sh
# The egress proxy's own tests (egress/boxen-mitmproxy/test_*.py): the TLS
# name check, the upload watch, reading a generation's policy, and the proxy
# end to end on loopback (decisions, refusals, the inherited socket and its
# ack, draining).
#
# They need mitmproxy, at the version egress/mitmproxy-requirements.txt pins.
# The Python used is the first of: $BOXEN_MITMPROXY_PYTHON; python3, when it
# has that mitmproxy; a virtual environment this script builds from the
# requirements under ${XDG_CACHE_HOME:-~/.cache}/boxen (Python 3.12 or 3.13,
# and the network, the first time). Without any of them it skips.
# Run: bash tests/egress_proxy_test.sh

set -euo pipefail
exec </dev/null

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
REQ="$REPO_ROOT/egress/mitmproxy-requirements.txt"
want="$(sed -n 's/^mitmproxy==\([0-9.]*\) .*/\1/p' "$REQ")"

has_mitmproxy() {
  [[ "$("$1" -I -c 'import mitmproxy.version as v; print(v.VERSION)' 2>/dev/null)" == "$want" ]]
}

PY="${BOXEN_MITMPROXY_PYTHON:-}"
if [[ -n "$PY" ]]; then
  has_mitmproxy "$PY" || { echo "FAIL: $PY has no mitmproxy $want"; exit 1; }
elif has_mitmproxy python3; then
  PY=python3
else
  venv="${XDG_CACHE_HOME:-$HOME/.cache}/boxen/test-mitmproxy-$(sha256sum "$REQ" 2>/dev/null | cut -c1-12 || shasum -a 256 "$REQ" | cut -c1-12)"
  if ! has_mitmproxy "$venv/bin/python"; then
    rm -rf "$venv"
    if ! { python3 -m venv "$venv" &&
           "$venv/bin/pip" install -q --disable-pip-version-check --no-input --require-hashes \
             --only-binary=:all: --no-deps -r "$REQ"; } >/dev/null 2>&1; then
      rm -rf "$venv"
      echo "skip: needs mitmproxy $want (set BOXEN_MITMPROXY_PYTHON, or Python 3.12 or 3.13 with venv and the network)"
      exit 0
    fi
  fi
  PY="$venv/bin/python"
fi

# The proxy under test talks to loopback only; a proxy in this shell's
# environment would only get in the way.
unset HTTP_PROXY HTTPS_PROXY http_proxy https_proxy ALL_PROXY all_proxy NO_PROXY no_proxy
cd "$REPO_ROOT/egress/boxen-mitmproxy"
"$PY" -B -m unittest discover -s . -p 'test_*.py'
