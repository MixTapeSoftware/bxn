#!/bin/bash
# tests/hermes_plugin_test.sh
# The Hermes Agent plugin is a coding agent: it installs libatomic1 as root
# from the host, then runs Hermes's installer as the instance user with no
# setup wizard, browser or computer-use driver, and checks that the command
# starts. Runs the plugin's commands with stand-ins for curl (which hands
# over a small installer) and for the hermes that installer links.
# Run: bash tests/hermes_plugin_test.sh

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
exec </dev/null

PASS=0
FAIL=0
assert_eq() {
  if [[ "$2" == "$3" ]]; then PASS=$((PASS+1)); echo "  ok  $1"
  else FAIL=$((FAIL+1)); echo "  FAIL $1"; echo "    expected: $2"; echo "    actual:   $3"; fi
}
assert_contains() {
  if [[ "$3" == *"$2"* ]]; then PASS=$((PASS+1)); echo "  ok  $1"
  else FAIL=$((FAIL+1)); echo "  FAIL $1"; echo "    expected to contain: $2"; echo "    actual: $3"; fi
}

SANDBOX="$(mktemp -d)"
trap 'rm -rf "$SANDBOX"' EXIT
H="$SANDBOX/home"
BIN="$SANDBOX/bin"
mkdir -p "$H" "$BIN" "$SANDBOX/tmp"
# curl logs its arguments and writes the installer to its -o path, or fails
# when $HOME/.curl-fail exists. The installer logs its own arguments and links a
# hermes, unless $HOME/.fail exists; that hermes starts unless $HOME/.broken
# does.
cat > "$BIN/curl" <<'EOF'
#!/bin/bash
echo "curl $*" >> "$HOME/calls.log"
[[ -f "$HOME/.curl-fail" ]] && { echo "curl: (22) The requested URL returned error: 404" >&2; exit 22; }
out=""
while [[ $# -gt 0 ]]; do
  if [[ "$1" == -o ]]; then out="$2"; shift 2; else shift; fi
done
cat > "$out" <<'INSTALLER'
echo "installer $*" >> "$HOME/calls.log"
[[ -f "$HOME/.fail" ]] && { echo "pm install failed" >&2; exit 1; }
mkdir -p "$HOME/.local/bin"
cat > "$HOME/.local/bin/hermes" <<'HERMES'
#!/bin/bash
echo "hermes $*" >> "$HOME/calls.log"
[[ -f "$HOME/.broken" ]] && exit 1
echo "Hermes Agent 1.0"
HERMES
chmod +x "$HOME/.local/bin/hermes"
INSTALLER
EOF
chmod +x "$BIN/curl"

log() { :; }
# The plugin's commands: the root one is recorded, the instance user's run as
# that user would run them.
incus() {
  if [[ "$*" == "exec box -- bash -s" ]]; then
    [[ -f "$SANDBOX/apt-fail" ]] && return 1
    cat > "$SANDBOX/root-script"
    return 0
  fi
  [[ "$1 $2 $3 $4 $5 $6 $7" == "exec box -- su - dev -c" ]] || return 1
  env -i HOME="$H" TMPDIR="$SANDBOX/tmp" PATH="$BIN:/usr/bin:/bin" bash -c "$8"
}
calls() { cat "$H/calls.log" 2>/dev/null || true; }
CONTAINER_NAME=box HOST_USER=dev
source "$REPO_ROOT/plugins/50-hermes.sh"

echo "the plugin"
assert_eq "it's off unless asked for" "0" "$PLUGIN_DEFAULT"
assert_eq "--hermes asks for it" "--hermes" "$PLUGIN_CLI_FLAGS"
assert_eq "it's a coding agent" "hermes" "$PLUGIN_AGENT_COMMAND"
assert_eq "it takes no credentials at build" "0" "${PLUGIN_NEEDS_PROMPT:-0}"
assert_eq "the user runs its setup" "hermes setup" "$PLUGIN_LOGIN_COMMAND"
assert_eq "it asks for Nous Research's hosts under an allowlist" \
  "hermes-agent.nousresearch.com hermes-assets.nousresearch.com portal.nousresearch.com inference-api.nousresearch.com" \
  "$PLUGIN_EGRESS_ALLOW"
assert_eq "and for no wildcard" "no" "$([[ "$PLUGIN_EGRESS_ALLOW" == *'*'* ]] && echo yes || echo no)"
# The installer is fetched from GitHub's raw host, which the baseline allows.
assert_eq "the baseline has the installer's host" "yes" \
  "$(grep -qxF '*.githubusercontent.com' "$REPO_ROOT/egress/baseline.txt" && echo yes || echo no)"
# The menu splits each plugin's entry on colons.
assert_eq "its description has no colon" "no" "$([[ "$PLUGIN_DESC" == *:* ]] && echo yes || echo no)"

echo "install"
plugin_is_installed && before=yes || before=no
assert_eq "not installed at first" "no" "$before"
plugin_install > "$SANDBOX/out" 2>&1 && rc=0 || rc=$?
assert_eq "it installs" "0" "$rc"
assert_contains "root installs libatomic1 from the host" "apt-get install -y libatomic1" "$(cat "$SANDBOX/root-script")"
assert_eq "the installer comes from Hermes's repository" \
  "https://raw.githubusercontent.com/NousResearch/hermes-agent/main/scripts/install.sh" \
  "$(calls | grep '^curl ' | awk '{print $NF}')"
assert_eq "and runs with no wizard, browser or computer-use driver" \
  "installer --non-interactive --skip-browser --skip-computer-use" "$(calls | grep '^installer ')"
assert_eq "hermes was run once to check it starts" "hermes --version" "$(calls | grep '^hermes ')"
assert_eq "the download is cleaned up" "" "$(ls "$SANDBOX/tmp")"
assert_eq "nothing asked for sudo" "" "$(grep -i sudo "$SANDBOX/root-script" "$H/calls.log" || true)"
plugin_is_installed && after=yes || after=no
assert_eq "installed afterwards" "yes" "$after"

echo "a failed install"
rm -rf "$H/.local" "$H/calls.log"
touch "$SANDBOX/apt-fail"
plugin_install > "$SANDBOX/out" 2>&1 && rc=0 || rc=$?
assert_eq "apt failing fails the install" "1" "$([[ $rc -ne 0 ]] && echo 1 || echo 0)"
assert_eq "before the installer is fetched" "" "$(calls)"
rm -f "$SANDBOX/apt-fail"
touch "$H/.curl-fail"
plugin_install > "$SANDBOX/out" 2>&1 && rc=0 || rc=$?
assert_eq "a download that fails fails the install" "1" "$([[ $rc -ne 0 ]] && echo 1 || echo 0)"
assert_eq "and no installer runs" "" "$(calls | grep '^installer ' || true)"
rm -f "$H/.curl-fail"
touch "$H/.fail"
plugin_install > "$SANDBOX/out" 2>&1 && rc=0 || rc=$?
assert_eq "the installer failing fails the install" "1" "$([[ $rc -ne 0 ]] && echo 1 || echo 0)"
plugin_is_installed && after=yes || after=no
assert_eq "and it isn't taken for installed" "no" "$after"
rm -f "$H/.fail"
touch "$H/.broken"
plugin_install > "$SANDBOX/out" 2>&1 && rc=0 || rc=$?
assert_eq "a hermes that doesn't start fails the install" "1" "$([[ $rc -ne 0 ]] && echo 1 || echo 0)"
assert_eq "its command is left behind" "yes" "$([[ -x "$H/.local/bin/hermes" ]] && echo yes || echo no)"
plugin_is_installed && after=yes || after=no
assert_eq "but it isn't taken for installed" "no" "$after"
rm -f "$H/.broken"
plugin_install > "$SANDBOX/out" 2>&1 && rc=0 || rc=$?
assert_eq "a later run installs it" "0" "$rc"
plugin_is_installed && after=yes || after=no
assert_eq "and it's found" "yes" "$after"

echo
echo "Passed: $PASS  Failed: $FAIL"
[[ $FAIL -eq 0 ]]
