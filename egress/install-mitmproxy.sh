#!/bin/sh
# egress/install-mitmproxy.sh
# Runs as root inside an egress container. Installs bxn's egress proxy:
# mitmproxy, pinned with every dependency by hash, in a virtual environment,
# with bxn's addon (egress/boxen-mitmproxy) beside it.
#
# Usage: sh install-mitmproxy.sh <requirements.txt> <file.py>...
#
# Each build gets a directory of its own, named by a hash of what it was built
# from, and /usr/local/libexec/boxen/mitmproxy is a link to the current one,
# moved with a rename. A running generation resolved the link when it
# started (boxen-proxy-run), and Python imports some modules only when first
# used, so the directory it runs from is never changed or removed under it:
# older builds are removed only once no process runs from them, and the one
# just replaced stays until the next install. A build that
# fails leaves the link, and what the next generation starts from, as it was.
#
# Wheels only, so nothing compiles here; the hashes cover each platform's.
set -eu

[ $# -ge 2 ] || { echo "usage: install-mitmproxy.sh <requirements.txt> <file.py>..." >&2; exit 1; }
for f in "$@"; do
  [ -s "$f" ] || { echo "install-mitmproxy: no $f" >&2; exit 1; }
done
req="$1"
shift

# BOXEN_EGRESS_LIB is for tests; bxn installs at the default.
LIB="${BOXEN_EGRESS_LIB:-/usr/local/libexec/boxen}"
LINK="$LIB/mitmproxy"
install -d -m 755 "$LIB"
# What a build cut short by a signal left. bxn installs under its lock, so
# no other build is running.
rm -rf "$LIB"/.mitmproxy-build.*

id="$(cat "$req" "$@" | sha256sum | cut -c1-16)"
dir="$LIB/mitmproxy-$id"

if [ ! -f "$dir/BUILD" ]; then
  work="$(mktemp -d "$LIB/.mitmproxy-build.XXXXXX")"
  trap 'rm -rf "$work"' EXIT
  chmod 755 "$work"
  python3 -m venv "$work/venv"
  "$work/venv/bin/pip" install --quiet --disable-pip-version-check --no-cache-dir --no-input \
    --require-hashes --only-binary=:all: --no-deps -r "$req"
  install -d -m 755 "$work/app"
  for f in "$@"; do install -m 644 "$f" "$work/app/$(basename "$f")"; done
  # The proxy runs as a dynamic user on a read-only system, so it can't
  # write bytecode: compile it all now, or every start compiles it again.
  "$work/venv/bin/python" -m compileall -q "$work/venv/lib" "$work/app" >/dev/null
  # It must at least import, with the flags boxen-proxy-run uses.
  "$work/venv/bin/python" -I -B -c 'import sys; sys.path.insert(0, sys.argv[1]); import addon, main' "$work/app"
  "$work/venv/bin/python" -I -c 'import mitmproxy.version as v; print("mitmproxy " + v.VERSION)' > "$work/BUILD"
  echo "boxen-mitmproxy $id" >> "$work/BUILD"
  rm -rf "$dir"
  mv "$work" "$dir"
  trap - EXIT
fi

# Moved into place with a rename, so the link is always one build or the other.
prev="$(readlink "$LINK" 2>/dev/null || true)"
ln -sfn "$(basename "$dir")" "$LINK.new"
mv -T "$LINK.new" "$LINK"

# Builds older than the current one, removed once nothing runs from them. The
# one the link named until now stays too: boxen-proxy-run may have resolved
# the link to it a moment ago and not yet started Python, so no process names
# it yet. The next install removes it, when nothing runs from it.
for old in "$LIB"/mitmproxy-*; do
  [ -d "$old" ] && [ "$old" != "$dir" ] && [ "$(basename "$old")" != "$prev" ] || continue
  busy=0
  for c in /proc/[0-9]*/cmdline; do
    tr '\0' '\n' < "$c" 2>/dev/null | grep -q "^$old/" && { busy=1; break; }
  done
  [ "$busy" = 1 ] || rm -rf "$old"
done
cat "$dir/BUILD"
