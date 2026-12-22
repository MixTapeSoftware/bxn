#!/bin/bash
# tests/egress_secret_test.sh
# `bxn egress secret` (bxn.egress, boxen.egress): placeholder secrets. A
# value goes only to the egress container, on stdin; the container gets a
# placeholder and the proxy's certificate authority; a new value widens, a
# removed secret or host tightens. Runs against the fake `incus` and a
# stand-in for the ctl inside the egress container
# (tests/lib/fake_egress_ctl). The proxy's side is in
# egress/boxen-mitmproxy/test_proxy.py.
# Run: bash tests/egress_secret_test.sh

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
assert_not_contains() {
  if [[ "$3" != *"$2"* ]]; then PASS=$((PASS+1)); echo "  ok  $1"
  else FAIL=$((FAIL+1)); echo "  FAIL $1"; echo "    expected not to contain: $2"; echo "    actual: $3"; fi
}

SANDBOX="$(mktemp -d)"
trap 'rm -rf "$SANDBOX"' EXIT
mkdir -p "$SANDBOX/bin" "$SANDBOX/repo"
cp "$SCRIPT_DIR/lib/fake_incus" "$SANDBOX/bin/incus"
chmod +x "$SANDBOX/bin/incus"
cp "$REPO_ROOT"/bxn "$REPO_ROOT"/bxn.* "$REPO_ROOT"/boxen.* "$SANDBOX/repo/"
cp -R "$REPO_ROOT/egress" "$SANDBOX/repo/egress"
export PATH="$SANDBOX/bin:$PATH"
export HOME="$SANDBOX/home"
export BOXEN_NET_SUBNET=10.201.0.1/16
export BOXEN_UFW_CONF="$SANDBOX/no-ufw.conf"
export FAKE_EGRESS_CTL="$SCRIPT_DIR/lib/fake_egress_ctl"
export FAKE_INCUS_STATE="$SANDBOX/state"
export BOXEN_LOCK_DIR="$FAKE_INCUS_STATE/lock"
export BOXEN_CONFIG_DIR="$FAKE_INCUS_STATE/config"
export FAKE_INCUS_VERSION=7.5.1
mkdir -p "$FAKE_INCUS_STATE"

eg() { bash "$SANDBOX/repo/bxn" egress "$@"; }
run() { OUT="$(eg "$@" 2>&1)" && RC=0 || RC=$?; }
# A value on stdin, as a pipe gives it.
run_in() { local v="$1"; shift; OUT="$(printf '%s\n' "$v" | eg "$@" 2>&1)" && RC=0 || RC=$?; }
cfg() { cat "$FAKE_INCUS_STATE/instances/$1/config/$2" 2>/dev/null; }
E=bxn-egress
CTL="$FAKE_INCUS_STATE/ctl/$E"
gen_of() { cat "$CTL/$1/current"; }
ctl_calls() { cat "$CTL/calls.log"; }
# The value stored for a secret under the revision its record names, and
# whether any value of it is stored at all.
value_of() { local r; r="$(cfg box user.boxen.egress.secrets | tr ',' '\n' | awk -F: -v n="$1" '$1 == n { print $3 }')"; cat "$CTL/box/secret.$1.$r" 2>/dev/null; }
any_value() { compgen -G "$CTL/box/secret.$1.*" >/dev/null && echo yes || echo no; }
# The last widen or tighten, as bxn asked the ctl.
last_change() { grep -E '^(widen|tighten) ' "$CTL/calls.log" | tail -1; }
make_box() {
  incus launch img "$1" -p default -p boxen-net -d "eth0,ipv4.address=$2" >/dev/null
  incus config set "$1" user.managed-by=boxen user.boxen.net=isolated
}
bash -c 'log(){ :; }; warn(){ :; }; error(){ exit 1; }; source "$1/boxen.net"; ensure_net' _ "$SANDBOX/repo"
make_box box 10.201.0.50
eg mode box enforce >/dev/null 2>&1
eg allow box api.github.com github.com >/dev/null 2>&1

VALUE="ghp_realtokenvalue0123456789abcdefghijkl"

echo "setting a secret"
gen0="$(gen_of box)"
run_in "$VALUE" secret set box GH_TOKEN github.com api.github.com
assert_eq "it succeeds" "0" "$RC"
assert_contains "it says what the container holds and where the value goes" "\$GH_TOKEN holds a placeholder; its proxy sends the value to github.com, api.github.com only" "$OUT"
assert_eq "the egress container has the value, from stdin" "$VALUE" "$(value_of GH_TOKEN)"
ph="$(cfg box environment.GH_TOKEN)"
assert_eq "the container holds a placeholder" "yes" "$([[ "$ph" =~ ^bxn-secret-[0-9a-f]{40}$ ]] && echo yes || echo no)"
assert_contains "the record has the name, placeholder and hosts" "GH_TOKEN:$ph:" "$(cfg box user.boxen.egress.secrets)"
assert_contains "and both hosts" ":github.com+api.github.com" "$(cfg box user.boxen.egress.secrets)"
assert_eq "a new generation" "$((gen0 + 1))" "$(gen_of box)"
assert_contains "whose spec binds it to its hosts" "secret GH_TOKEN $ph " "$(cat "$CTL/box/gens/$(gen_of box)/secrets")"
assert_contains "a new secret widens: open connections keep running" "widen box $(gen_of box)" "$(last_change)"
assert_eq "the container trusts the proxy's authority" "/usr/local/share/ca-certificates/bxn-egress.crt" "$(cfg box environment.NODE_EXTRA_CA_CERTS)"
assert_contains "it's written into the container" "fake ca for box" "$(cat "$FAKE_INCUS_STATE"/exec-stdin/* 2>/dev/null)"
assert_contains "and /etc/environment gets the placeholder" "GH_TOKEN=$ph" "$(cat "$FAKE_INCUS_STATE/exec.log")"
everything="$(cat "$FAKE_INCUS_STATE/exec.log" "$FAKE_INCUS_STATE/calls.log" "$CTL/calls.log" "$FAKE_INCUS_STATE"/instances/*/config/* 2>/dev/null)"
assert_not_contains "the value is in no command line, config key or log" "$VALUE" "$everything"

echo "a new value"
gen1="$(gen_of box)"
run_in "ghp_rotated" secret set box GH_TOKEN github.com api.github.com
assert_eq "it succeeds" "0" "$RC"
assert_eq "the placeholder stays, so running tools keep working" "$ph" "$(cfg box environment.GH_TOKEN)"
assert_eq "the new value is stored" "ghp_rotated" "$(value_of GH_TOKEN)"
assert_eq "a new generation" "$((gen1 + 1))" "$(gen_of box)"
assert_contains "that widens" "widen box" "$(last_change)"

echo "narrowing and removing tighten"
run_in "ghp_rotated" secret set box GH_TOKEN api.github.com
assert_contains "a host taken off a secret tightens: open connections end" "tighten box" "$(last_change)"
run_in "x" secret set box NPM_TOKEN registry.npmjs.org
assert_not_contains "a host on the baseline gets no warning" "isn't on box's allowlist" "$OUT"
run_in "x" secret set box API_KEY tokens.example.com
assert_contains "a host off the allowlist gets one" "tokens.example.com isn't on box's allowlist" "$OUT"
run secret rm box API_KEY
run secret ls box
assert_contains "ls names both, with their hosts" "GH_TOKEN                 api.github.com" "$OUT"
assert_contains "and the other" "NPM_TOKEN                registry.npmjs.org" "$OUT"
assert_not_contains "and never a value" "ghp_rotated" "$OUT"
run secret rm box NPM_TOKEN
assert_eq "rm succeeds" "0" "$RC"
assert_contains "it tightens" "tighten box" "$(last_change)"
assert_eq "its value is gone from the egress container" "no" "$(any_value NPM_TOKEN)"
assert_eq "and its placeholder from the container" "" "$(cfg box environment.NPM_TOKEN)"
assert_eq "the other stays" "$ph" "$(cfg box environment.GH_TOKEN)"
run secret rm box NPM_TOKEN
assert_eq "removing it again is fine" "0" "$RC"
run secret rm box GH_TOKEN
assert_eq "with none left, the trust setting goes too" "" "$(cfg box environment.NODE_EXTRA_CA_CERTS)"
assert_eq "and the record is empty" "" "$(cfg box user.boxen.egress.secrets)"

echo "two changes at once"
( printf 'a\n' | eg secret set box ONE_TOKEN github.com >/dev/null 2>&1 ) &
( printf 'b\n' | eg secret set box TWO_TOKEN github.com >/dev/null 2>&1 ) &
wait
assert_contains "neither loses the other's binding" "ONE_TOKEN:" "$(cfg box user.boxen.egress.secrets)"
assert_contains "both are recorded" "TWO_TOKEN:" "$(cfg box user.boxen.egress.secrets)"
eg secret rm box ONE_TOKEN >/dev/null 2>&1; eg secret rm box TWO_TOKEN >/dev/null 2>&1

echo "the container's own trust settings"
incus config set box environment.NODE_EXTRA_CA_CERTS=/home/dev/corp-ca.pem
run_in "v" secret set box TRUST_TOKEN github.com
assert_eq "a value the container set itself stays" "/home/dev/corp-ca.pem" "$(cfg box environment.NODE_EXTRA_CA_CERTS)"
assert_contains "and bxn says what that means" "sets NODE_EXTRA_CA_CERTS itself, so bxn leaves it" "$OUT"
assert_eq "the other is set" "/etc/ssl/certs/ca-certificates.crt" "$(cfg box environment.REQUESTS_CA_BUNDLE)"
run secret rm box TRUST_TOKEN
assert_eq "removing the last secret leaves the container's own" "/home/dev/corp-ca.pem" "$(cfg box environment.NODE_EXTRA_CA_CERTS)"
assert_eq "and takes out what bxn set" "" "$(cfg box environment.REQUESTS_CA_BUNDLE)"
incus config unset box environment.NODE_EXTRA_CA_CERTS

echo "a record that can't be read"
run_in "v" secret set box KEEP_TOKEN github.com
gen_before="$(gen_of box)"
ph_keep="$(cfg box environment.KEEP_TOKEN)"
FAKE_INCUS_FAIL_CALL='user\.boxen\.egress\.secrets$' run refresh box
assert_eq "a refresh fails rather than dropping the secrets" "1" "$RC"
assert_eq "no generation without them" "$gen_before" "$(gen_of box)"
assert_eq "the placeholder stays in the container" "$ph_keep" "$(cfg box environment.KEEP_TOKEN)"
FAKE_INCUS_FAIL_CALL='user\.boxen\.egress\.secrets$' run_in "v" secret set box OTHER_TOKEN github.com
assert_contains "set says it couldn't read them" "Could not read box's secrets; nothing changed" "$OUT"
eg secret rm box KEEP_TOKEN >/dev/null 2>&1

echo "a failure partway through writing the container's side"
# The placeholder goes into the Incus environment first; if writing
# /etc/environment then fails, the name must still be recorded as bxn's, or
# a later rm never unsets it.
FAKE_INCUS_FAIL_EXEC='bxn secrets: begin' run_in "v" secret set box HALF_TOKEN github.com
assert_eq "the write fails" "1" "$RC"
assert_eq "the placeholder went into the Incus environment before it failed" "yes" "$([[ "$(cfg box environment.HALF_TOKEN)" =~ ^bxn-secret- ]] && echo yes || echo no)"
assert_contains "and is recorded as bxn's" "HALF_TOKEN" "$(cfg box user.boxen.egress.secret-env)"
run secret rm box HALF_TOKEN
assert_eq "a later rm still takes its placeholder out" "" "$(cfg box environment.HALF_TOKEN)"

echo "a set cut short after its record"
# The value is stored and the record written, but the converge never ran:
# the next refresh applies it, placeholder and all.
printf 'late\n' | bash "$FAKE_EGRESS_CTL" "$CTL" secret-set box LATE_TOKEN 0123456789abcdef >/dev/null
late_ph="bxn-secret-$(printf 'c%.0s' $(seq 1 40))"
incus config set box "user.boxen.egress.secrets=$(cfg box user.boxen.egress.secrets)${late_ph:+,}LATE_TOKEN:$late_ph:0123456789abcdef:github.com"
incus config set box "user.boxen.egress.secrets=$(cfg box user.boxen.egress.secrets | sed 's/^,//')"
run refresh box
assert_eq "refresh finishes it" "0" "$RC"
assert_contains "its generation binds it" "secret LATE_TOKEN $late_ph " "$(cat "$CTL/box/gens/$(gen_of box)/secrets")"
assert_eq "and the container gets its placeholder" "$late_ph" "$(cfg box environment.LATE_TOKEN)"
eg secret rm box LATE_TOKEN >/dev/null 2>&1

echo "refusals"
run_in "v" secret set box lower_case github.com
assert_contains "a name that isn't an environment variable's" "Not a secret name bxn accepts" "$OUT"
run_in "v" secret set box TOKEN '*.github.com'
assert_contains "a wildcard host" "not a wildcard" "$OUT"
run_in "" secret set box TOKEN github.com
assert_contains "an empty value" "No value given" "$OUT"
run secret set box TOKEN
assert_eq "no host" "1" "$RC"
make_box open 10.201.0.51
run_in "v" secret set open TOKEN github.com
assert_contains "a container with no allowlist" "has no allowlist" "$OUT"
incus config unset "$E" user.boxen.egress.secrets-supported
run_in "v" secret set box TOKEN github.com
assert_contains "an egress container whose build has no secrets" "runs an older proxy build, without secrets" "$OUT"
incus config set "$E" user.boxen.egress.secrets-supported=1
incus stop box >/dev/null
run_in "v" secret set box TOKEN github.com
assert_contains "a stopped container" "isn't running" "$OUT"
assert_contains "saying how to start it" "incus start box" "$OUT"
incus start box >/dev/null

echo "a container stopped by a lockdown that didn't finish"
# It can be stopped with its card still open, so only the lockdown may start
# it: never a hint to.
run mode box off
FAKE_INCUS_FAIL_CALL='^config device (set|override) box eth0 security' run mode box enforce
assert_eq "the lockdown stops partway" "STOPPED allow" "$(incus list "^box$" --format csv --columns s) $(cfg box devices.eth0.security.acls.default.egress.action)"
run_in "v" secret set box TOKEN github.com
assert_eq "a set is refused" "1" "$RC"
assert_not_contains "without saying to start it" "incus start" "$OUT"
assert_contains "but to finish the lockdown" "Finish it: bxn egress refresh box" "$OUT"
FAKE_INCUS_FAIL_CALL='^config get box user[.]boxen[.]egress[.]transition$' run_in "v" secret set box TOKEN github.com
assert_not_contains "nor when that can't be read" "incus start" "$OUT"
run refresh box
assert_eq "which locks it and starts it" "RUNNING reject" "$(incus list "^box$" --format csv --columns s) $(cfg box devices.eth0.security.acls.default.egress.action)"
# The same with a value the egress container lost: the lockdown can't finish
# with it, and a set needs a running container, so the way out is an rm.
run mode box off
run_in "v" secret set box LOST_TOKEN github.com
rm -f "$CTL"/box/secret.LOST_TOKEN.*
run mode box enforce
assert_eq "a lockdown without a secret's value stops" "1 STOPPED" "$RC $(incus list "^box$" --format csv --columns s)"
run_in "v" secret set box LOST_TOKEN github.com
assert_contains "a set names the way out" "bxn egress secret rm box <NAME>" "$OUT"
run secret rm box LOST_TOKEN
assert_eq "which finishes the lockdown" "0 RUNNING reject" "$RC $(incus list "^box$" --format csv --columns s) $(cfg box devices.eth0.security.acls.default.egress.action)"

echo "a container whose build was abandoned"
# It may still have build-time sudo, so nothing in bxn starts it
# (boxen.build): a change is applied to its proxy and card, and it stays
# stopped.
state_of() { echo "$(incus list "^$1$" --format csv --columns s) $(cfg "$1" devices.eth0.security.acls.default.egress.action)"; }
abandon() { incus config set "$1" user.boxen.build=running user.boxen.builder=99999999@gone; }
make_box left 10.201.0.61
eg mode left off >/dev/null 2>&1
run_in "v" secret set left TOKEN github.com
abandon left
incus stop left >/dev/null
incus config set left user.boxen.egress=enforce
run_in "v" secret set left OTHER_TOKEN github.com
assert_eq "a set is refused" "1" "$RC"
assert_not_contains "without saying to start it, its card open" "incus start" "$OUT"
assert_contains "but that its build didn't finish" "left's build didn't finish" "$OUT"
run secret rm left TOKEN
assert_eq "a secret can still be removed" "0" "$RC"
assert_eq "its value is gone" "no" "$(compgen -G "$CTL/left/secret.TOKEN.*" >/dev/null && echo yes || echo no)"
assert_eq "and its binding" "" "$(cat "$CTL/left/gens/$(gen_of left)/secrets" 2>/dev/null | grep ' TOKEN ' || true)"
assert_eq "with left locked, and still stopped" "STOPPED reject" "$(state_of left)"
assert_contains "saying so" "left: locked, and it stays stopped: its build didn't finish" "$OUT"
assert_eq "it won't start with the host either" "false" "$(cfg left boot.autostart)"
run secret rm left NEVER_SET
assert_eq "nor does removing a name it never had start it" "0 STOPPED reject" "$RC $(state_of left)"
run allow left h.example
assert_eq "nor any other change" "0 STOPPED reject" "$RC $(state_of left)"
assert_contains "which its proxy gets" "h.example" "$(cat "$CTL/left/gens/$(gen_of left)/hosts")"
incus config set left user.boxen.build=done
run refresh left
assert_eq "once the build is recorded as done, a refresh finishes the lockdown" "0 RUNNING reject none" "$RC $(state_of left) $(cfg left user.boxen.egress.transition)"

echo "a name ~/.zshenv already exports"
zshenv="$FAKE_INCUS_STATE/instances/box/root/home/$(id -un)/.zshenv"
mkdir -p "$(dirname "$zshenv")"
printf 'export PATH="$HOME/bin:$PATH"\nexport ZS_TOKEN=ghp_literal_in_zshenv\n' > "$zshenv"
run_in "v" secret set box ZS_TOKEN github.com
assert_eq "it's refused" "1" "$RC"
assert_contains "saying why and what to do" "box's ~/.zshenv exports ZS_TOKEN itself" "$OUT"
assert_not_contains "without printing the value" "ghp_literal_in_zshenv" "$OUT"
assert_eq "nothing is recorded" "" "$(cfg box user.boxen.egress.secrets | tr ',' '\n' | grep '^ZS_TOKEN:' || true)"
assert_eq "or stored" "no" "$(any_value ZS_TOKEN)"
sed -i '/^export ZS_TOKEN=/d' "$zshenv"
run_in "v" secret set box ZS_TOKEN github.com
assert_eq "once the line is gone, it goes through" "0" "$RC"
eg secret rm box ZS_TOKEN >/dev/null 2>&1
# A check that can't run is no answer: su and incus exec exit 1 on a
# failure of their own, as grep does when it finds nothing.
FAKE_INCUS_FAIL_EXEC='zshenv' run_in "v" secret set box ZS_TOKEN github.com
assert_eq "a check that never ran stops it" "1" "$RC"
assert_contains "saying so" "Could not check box's ~/.zshenv for an export of ZS_TOKEN" "$OUT"
assert_eq "nothing recorded then either" "" "$(cfg box user.boxen.egress.secrets | tr ',' '\n' | grep '^ZS_TOKEN:' || true)"
rm "$zshenv"
run_in "v" secret set box ZS_TOKEN github.com
assert_eq "no ~/.zshenv at all is clear" "0" "$RC"
eg secret rm box ZS_TOKEN >/dev/null 2>&1

echo "a mode change whose secret settings can't be written"
# The settings inside the container come after the card and the proxy, and
# a failure there undoes nothing: the command says which part didn't go
# through, never that the old mode stays while the card is open.
run_in "v" secret set box MODE_TOKEN github.com
FAKE_INCUS_FAIL_EXEC='bxn secrets: begin' run mode box off
assert_eq "it fails" "1" "$RC"
assert_contains "saying only the settings inside box are behind" "box: its proxy and card are as asked, but settings inside it weren't updated" "$OUT"
assert_not_contains "and not that the old mode stays" "stays enforce" "$OUT"
assert_eq "the mode is what it says: off" "off" "$(cfg box user.boxen.egress)"
assert_eq "its card open" "allow" "$(cfg box devices.eth0.security.acls.default.egress.action)"
assert_eq "its proxy off" "off" "$(cat "$CTL/box/gens/$(gen_of box)/mode")"
run mode box enforce
assert_eq "and back" "0" "$RC"
eg secret rm box MODE_TOKEN >/dev/null 2>&1

echo "a revocation whose settings inside the container can't be written"
# A container that can't be written must not hold back a narrower policy.
run_in "v" secret set box REV_TOKEN github.com api.github.com
FAKE_INCUS_FAIL_EXEC='bxn secrets: begin' run secret rm box REV_TOKEN
assert_eq "it fails" "1" "$RC"
assert_contains "saying which part" "REV_TOKEN is out of box's proxy and its value is deleted, but" "$OUT"
assert_eq "box's proxy no longer binds it" "" "$(grep ' REV_TOKEN ' "$CTL/box/gens/$(gen_of box)/secrets" || true)"
assert_eq "its value is gone" "no" "$(any_value REV_TOKEN)"
assert_contains "what bxn set stays recorded, for the next converge" "REV_TOKEN" "$(cfg box user.boxen.egress.secret-env)"
run refresh box
assert_eq "which finishes it" "0" "$RC"
assert_not_contains "taking the placeholder out" "REV_TOKEN" "$(cfg box user.boxen.egress.secret-env)"
assert_eq "for good" "" "$(cfg box environment.REV_TOKEN)"
run_in "v" secret set box KEEP_TOKEN github.com
run allow box narrow.example
FAKE_INCUS_FAIL_EXEC='bxn secrets: begin' run rm box narrow.example
assert_eq "a host's removal under the same failure fails" "1" "$RC"
assert_eq "but box's proxy no longer allows it" "" "$(grep -x 'narrow.example' "$CTL/box/gens/$(gen_of box)/hosts" || true)"
run refresh box
eg secret rm box KEEP_TOKEN >/dev/null 2>&1

echo "a revocation that can't tell what the proxy binds now"
# Without that list it can't know whether to widen or tighten, and a widen
# would leave the old generation draining with the secret.
run_in "v" secret set box SEEN_TOKEN github.com
g="$(gen_of box)"
FAKE_INCUS_FAIL_EXEC='boxen-egress-ctl secrets ' run secret rm box SEEN_TOKEN
assert_eq "it fails" "1" "$RC"
assert_contains "saying the proxy may still use it" "SEEN_TOKEN is out of box's record, but its proxy may still use it" "$OUT"
assert_eq "the proxy keeps its generation" "$g" "$(gen_of box)"
run secret rm box SEEN_TOKEN
assert_eq "the retry goes through" "0" "$RC"
assert_contains "by tightening" "tighten box " "$(last_change)"

echo "lockdown of a stopped container whose last secret went while it was stopped"
run mode box off
run_in "v" secret set box OFF_TOKEN github.com
incus stop box >/dev/null
run secret rm box OFF_TOKEN
assert_eq "the secret goes while box is stopped" "0" "$RC"
run mode box enforce
assert_eq "lockdown goes through" "0" "$RC"
assert_eq "and box runs" "RUNNING" "$(incus list "^box$" --format csv --columns s 2>/dev/null)"
assert_eq "without the placeholder" "" "$(cfg box environment.OFF_TOKEN)"
assert_eq "or the trust setting" "" "$(cfg box environment.NODE_EXTRA_CA_CERTS)"
assert_eq "or the record of them" "" "$(cfg box user.boxen.egress.secret-env)"

echo "a failed read of whether the proxy takes secrets"
run_in "v" secret set box READ_TOKEN github.com
g="$(gen_of box)"
FAKE_INCUS_FAIL_CALL="^config get $E user[.]boxen[.]egress[.]secrets-supported\$" run refresh box
assert_eq "a converge stops, rather than read it as no" "1" "$RC"
assert_contains "saying why" "Could not read whether $E's proxy takes secrets" "$OUT"
assert_eq "the proxy keeps its generation" "$g" "$(gen_of box)"
assert_contains "which still binds the secret" "secret READ_TOKEN " "$(cat "$CTL/box/gens/$(gen_of box)/secrets")"
eg secret rm box READ_TOKEN >/dev/null 2>&1

echo "a new value whose record can't be saved"
run_in "ghp_before" secret set box ROT_TOKEN github.com api.github.com
FAKE_INCUS_FAIL_CALL='^config set box user[.]boxen[.]egress[.]secrets=' run_in "ghp_after" secret set box ROT_TOKEN github.com
assert_eq "it fails" "1" "$RC"
assert_eq "the new value isn't kept" "" "$(grep -l ghp_after "$CTL"/box/secret.ROT_TOKEN.* 2>/dev/null || true)"
assert_eq "the record's own value stays, for the hosts it names" "ghp_before" "$(value_of ROT_TOKEN)"
assert_contains "it says to set it again" "Set it again: bxn egress secret set box ROT_TOKEN github.com" "$OUT"
run secret rm box ROT_TOKEN
assert_eq "it can be removed" "0" "$RC"

echo "a value the egress container lost"
run_in "v" secret set box TOKEN github.com
rm -f "$CTL"/box/secret.TOKEN.*
incus config set box "user.boxen.egress.secrets=$(cfg box user.boxen.egress.secrets | sed 's/:[0-9a-f]\{16\}:/:0123456789abcdef:/')"
run refresh box
assert_eq "a generation can't be made without it" "1" "$RC"
assert_contains "and the ctl says why" "no value stored for box's secret TOKEN" "$OUT"

echo ""
echo "passed: $PASS  failed: $FAIL"
[[ "$FAIL" == 0 ]]
