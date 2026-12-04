#!/bin/bash
# tests/egress_install_test.sh
# egress/install-mitmproxy.sh's builds: each in its own directory behind a
# link moved by rename; the same payload twice builds once; an old build is
# removed only when nothing runs from it, and the one just replaced stays
# until the next install, since a proxy may have resolved the link to it and
# not started yet. A stand-in python3 makes the virtual environment, so this
# needs neither the network nor root.
# Run: bash tests/egress_install_test.sh

set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
exec </dev/null

PASS=0; FAIL=0
check() { if [[ "$2" == "$3" ]]; then PASS=$((PASS+1)); echo "  ok  $1"; else FAIL=$((FAIL+1)); echo "  FAIL $1"; echo "    expected: $2"; echo "    actual:   $3"; fi; }

SANDBOX="$(mktemp -d)"
cleanup() { [[ -z "${HOLDER:-}" ]] || kill "$HOLDER" 2>/dev/null || true; rm -rf "$SANDBOX"; }
trap cleanup EXIT
mkdir -p "$SANDBOX/bin" "$SANDBOX/lib" "$SANDBOX/payload"
# python3 -m venv <dir> makes a stand-in environment whose pip installs
# nothing and whose python answers what the script asks it.
cat > "$SANDBOX/bin/python3" <<'EOF'
#!/bin/sh
[ "$1 $2" = "-m venv" ] || exit 1
mkdir -p "$3/bin" "$3/lib"
printf '#!/bin/sh\nexit 0\n' > "$3/bin/pip"
printf '#!/bin/sh\ncase "$*" in *mitmproxy.version*) echo "mitmproxy 12.3.1" ;; esac\nexit 0\n' > "$3/bin/python"
chmod +x "$3/bin/pip" "$3/bin/python"
EOF
chmod +x "$SANDBOX/bin/python3"
export PATH="$SANDBOX/bin:$PATH" BOXEN_EGRESS_LIB="$SANDBOX/lib"
echo "mitmproxy==12.3.1" > "$SANDBOX/payload/req.txt"
install_build() { echo "# build $1" > "$SANDBOX/payload/main.py"; sh "$REPO_ROOT/egress/install-mitmproxy.sh" "$SANDBOX/payload/req.txt" "$SANDBOX/payload/main.py" >/dev/null; }
current() { readlink "$SANDBOX/lib/mitmproxy"; }
builds() { ls -d "$SANDBOX"/lib/mitmproxy-* 2>/dev/null | wc -l | tr -d ' '; }

echo "builds"
install_build A; a="$(current)"
check "the link names the build" "yes" "$([[ -f "$SANDBOX/lib/$a/BUILD" && -f "$SANDBOX/lib/$a/app/main.py" ]] && echo yes || echo no)"
install_build A
check "the same payload again builds nothing new" "$a" "$(current)"
check "and leaves one build" "1" "$(builds)"
install_build B; b="$(current)"
check "a new payload moves the link" "yes" "$([[ "$b" != "$a" ]] && echo yes || echo no)"
check "and keeps the build it replaced" "yes" "$([[ -d "$SANDBOX/lib/$a" ]] && echo yes || echo no)"
install_build C; c="$(current)"
check "the next install removes it" "no" "$([[ -d "$SANDBOX/lib/$a" ]] && echo yes || echo no)"
check "and keeps the one it replaced" "yes" "$([[ -d "$SANDBOX/lib/$b" ]] && echo yes || echo no)"

echo "a build something runs from"
# A process whose command line starts with the build's path, as a running
# generation's does.
bash -c 'exec -a "$1/venv/bin/python" sleep 60' _ "$SANDBOX/lib/$b" &
HOLDER=$!
sleep 0.2
install_build D
install_build E
check "is kept while it runs" "yes" "$([[ -d "$SANDBOX/lib/$b" ]] && echo yes || echo no)"
kill "$HOLDER"; wait "$HOLDER" 2>/dev/null || true; HOLDER=""
install_build F
check "and removed once nothing runs from it" "no" "$([[ -d "$SANDBOX/lib/$b" ]] && echo yes || echo no)"
check "the current build is whole" "yes" "$([[ -f "$SANDBOX/lib/$(current)/BUILD" ]] && echo yes || echo no)"

echo "a build cut short"
mkdir "$SANDBOX/lib/.mitmproxy-build.leftover"
install_build F
check "leaves nothing the next install keeps" "0" "$(ls -d "$SANDBOX"/lib/.mitmproxy-build.* 2>/dev/null | wc -l | tr -d ' ')"
before="$(current)"
# A venv whose pip fails, as a download or a hash mismatch would.
cat > "$SANDBOX/bin/python3" <<'EOF'
#!/bin/sh
mkdir -p "$3/bin"
printf '#!/bin/sh\nexit 1\n' > "$3/bin/pip"
chmod +x "$3/bin/pip"
EOF
echo "# build G" > "$SANDBOX/payload/main.py"
if sh "$REPO_ROOT/egress/install-mitmproxy.sh" "$SANDBOX/payload/req.txt" "$SANDBOX/payload/main.py" >/dev/null 2>&1; then
  check "a failed install fails" "1" "0"
else
  check "a failed install fails" "1" "1"
fi
check "and leaves the link where it was" "$before" "$(current)"

echo ""
echo "passed: $PASS  failed: $FAIL"
[[ "$FAIL" == 0 ]]
