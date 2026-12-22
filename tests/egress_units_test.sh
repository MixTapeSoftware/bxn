#!/bin/bash
# Generate the real ctl's units in a sandbox, without a running systemd.
# Run on a systemd host: bash tests/egress_units_test.sh
set -euo pipefail
REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)"
SANDBOX="$(mktemp -d)"
trap 'rm -rf "$SANDBOX"' EXIT
mkdir -p "$SANDBOX/bin" "$SANDBOX/units" "$SANDBOX/run"
printf '#!/bin/sh\nexit 0\n' > "$SANDBOX/bin/systemctl"
chmod +x "$SANDBOX/bin/systemctl"
export PATH="$SANDBOX/bin:$PATH"
# Redirect only the ctl's filesystem locations; execute its real commands.
sed -e "s|^ETC=.*|ETC=$SANDBOX/etc|" \
    -e "s|^UNITS=.*|UNITS=$SANDBOX/units|" \
    -e "s|^CREDSTORE=.*|CREDSTORE=$SANDBOX/credstore|" \
    -e "s|/run/|$SANDBOX/run/|g" \
    "$REPO_ROOT/egress/boxen-egress-ctl" > "$SANDBOX/ctl"
bash "$SANDBOX/ctl" add api 4750
bash "$SANDBOX/ctl" add api-v2 4751
slice='boxen-agent_api\x2dv2.slice'
[[ -f "$SANDBOX/units/$slice" ]]
[[ ! -f "$SANDBOX/units/boxen-agent_api-v2.slice" ]]
for unit in boxen-gen_api-v2@.service boxen-check_api-v2@.service; do
  grep -qxF "Slice=$slice" "$SANDBOX/units/$unit"
done
[[ -f "$SANDBOX/units/boxen-agent_api.slice" ]]
echo 'ok: dashed agent has its own escaped slice in both unit templates'
bash "$SANDBOX/ctl" remove api-v2
[[ ! -f "$SANDBOX/units/$slice" ]]
[[ -f "$SANDBOX/units/boxen-agent_api.slice" ]]
echo 'ok: removal deletes the escaped slice and keeps the other agent'

# setup writes an existing agent's units again, so an update reaches them,
# and leaves anything add didn't make alone.
sed -i 's/^MemoryMax=.*/MemoryMax=512M/' "$SANDBOX/units/boxen-agent_api.slice"
mkdir -p "$SANDBOX/etc/agents/half-added" "$SANDBOX/etc/agents/not an agent"
bash "$SANDBOX/ctl" setup 1.1.1.1 10.0.0.0/8
grep -qxF 'MemoryMax=1G' "$SANDBOX/units/boxen-agent_api.slice"
[[ ! -e "$SANDBOX/units/boxen-agent_half\\x2dadded.slice" && ! -e "$SANDBOX/units/boxen-agent_half-added.slice" ]]
rmdir "$SANDBOX/etc/agents/half-added" "$SANDBOX/etc/agents/not an agent"
echo 'ok: setup rewrites existing agents units, and skips a half-added agent and a stray directory'

# A generation's upload limits and cap, from the lines gen reads after the hosts.
bash "$SANDBOX/ctl" setup 1.1.1.1 10.0.0.0/8 >/dev/null
gen="$(printf '%s\n' a.example 'upload-cap on' 'upload-limit default 262144000' 'upload-limit *.example.com off' |
  bash "$SANDBOX/ctl" gen api enforce 0123456789abcdef)"
d="$SANDBOX/etc/agents/api/gens/$gen"
[[ "$(cat "$d/upload-cap")" == on ]]
[[ "$(cat "$d/upload-limits")" == $'default 262144000\n*.example.com off' ]]
grep -qxF '    - "a.example"' "$d/acl.yaml"
if grep -q upload "$d/acl.yaml"; then echo "FAIL: upload lines in the allowlist"; exit 1; fi
echo 'ok: gen writes the upload limits and cap beside the allowlist'
for bad in 'upload-cap maybe' 'upload-limit default 0' 'upload-limit 10.0.0.1 5' 'upload-limit default 1G' 'upload-limit a.example 5 6'; do
  if printf '%s\n' "$bad" | bash "$SANDBOX/ctl" gen api enforce 0123456789abcdef >/dev/null 2>&1; then
    echo "FAIL: gen took: $bad"; exit 1
  fi
done
echo 'ok: gen refuses upload lines it does not read'
gen="$(echo a.example | bash "$SANDBOX/ctl" gen api enforce 0123456789abcdef)"
[[ ! -e "$SANDBOX/etc/agents/api/gens/$gen/upload-limits" ]]
echo 'ok: no upload lines, no limits file'

# The log rows and the totals, from journal records as journalctl prints them.
printf '#!/bin/sh\ncat "%s"\n' "$SANDBOX/journal.json" > "$SANDBOX/bin/journalctl"
chmod +x "$SANDBOX/bin/journalctl"
# Stamped now, after the agent was added; a third argument stamps it earlier.
rec() { jq -c -n --arg m "$1" --arg u "boxen-gen_api@$2.service" --arg t "${3:-}" \
  '{MESSAGE: $m, _SYSTEMD_UNIT: $u, __REALTIME_TIMESTAMP: (if $t == "" then (now * 1000000 | floor | tostring) else $t end)}'; }
{
  rec '{"msg":"BOXEN-UPLOAD-LIMIT","time":"2026-11-06T10:00:00Z","connect_host":"up.example","connect_port":443,"window_bytes":327576371,"limit_bytes":262144000,"cut":false}' 4
  rec '{"msg":"BOXEN-UPLOAD-LIMIT","time":"2026-11-06T10:05:00Z","connect_host":"bad\u001b[31m.example","connect_port":443,"window_bytes":262000000,"limit_bytes":262144000,"cut":true}' 4
  rec '{"msg":"BOXEN-UPLOAD-LIMIT","time":"2026-11-06T10:10:00Z","connect_host":"n7.cdn.example","connect_port":443,"limit_key":"default","counted_for":"*.cdn.example","window_bytes":262144001,"limit_bytes":262144000,"cut":false}' 4
  rec '{"msg":"BOXEN-UPLOAD-LIMIT","time":"2026-11-06T10:11:00Z","connect_host":"x.github.com","connect_port":443,"limit_key":"*.github.com","counted_for":"*.github.com","window_bytes":2147483649,"limit_bytes":2147483648,"cut":true}' 4
  rec '{"msg":"BOXEN-UPLOAD-LIMIT","time":"2026-11-06T10:12:00Z","connect_host":"h9.example","connect_port":443,"limit_key":"default","counted_for":"overflow","window_bytes":262144001,"limit_bytes":262144000,"cut":false}' 4
  rec '{"msg":"BOXEN-UPLOAD-LIMIT","time":"2026-11-06T10:13:00Z","connect_host":"one.example","connect_port":443,"limit_key":"default","counted_for":"one.example","window_bytes":262144001,"limit_bytes":262144000,"cut":false}' 4
  rec '{"msg":"BOXEN-UPLOAD-LIMIT","time":"2026-11-06T10:14:00Z","connect_host":"own.example","connect_port":443,"limit_key":"own.example","counted_for":"own.example","window_bytes":2147483649,"limit_bytes":2147483648,"cut":false}' 4
  rec '{"msg":"CANONICAL-PROXY-CN-CLOSE","requested_host":"up.example:443","bytes_out":1000,"bytes_in":5}' 4
  rec '{"msg":"CANONICAL-PROXY-CN-CLOSE","requested_host":"up.example:443","bytes_out":2500,"bytes_in":5}' 4
  rec '{"msg":"CANONICAL-PROXY-CN-CLOSE","requested_host":"big.example:443","bytes_out":9000,"bytes_in":5}' 4
  rec '{"msg":"CANONICAL-PROXY-CN-CLOSE","requested_host":"boxen-probe.invalid:443","bytes_out":1,"bytes_in":1}' 4
  rec '{"msg":"a CANONICAL-PROXY-CN-CLOSE look-alike","requested_host":"fake.example:443","bytes_out":99999}' 4
  rec '{"msg":"CANONICAL-PROXY-CN-CLOSE","requested_host":"BOXEN-UPLOAD-LIMIT.example:443","bytes_out":7}' 4
  rec '{"msg":"CANONICAL-PROXY-DECISION","requested_host":"ok.example:443","allow":true,"decision_reason":"host matched"}' 4
  rec '{"msg":"CANONICAL-PROXY-CN-CLOSE","requested_host":"old.example:443","bytes_out":77777,"bytes_in":5}' 4 1000000
  rec '{"msg":"BOXEN-UPLOAD-LIMIT","time":"2026-11-01T10:00:00Z","connect_host":"old.example","connect_port":443,"window_bytes":327576371,"limit_bytes":262144000,"cut":true}' 4 1000000
} > "$SANDBOX/journal.json"
log="$(bash "$SANDBOX/ctl" log api)"
[[ "$log" == *$'2026-11-06T10:00:00Z\tup.example\t443\tlarge-upload\t312.4M sent in an hour; limit 250M; let through\t4'* ]]
[[ "$log" == *$'bad?[31m.example\t443\tupload-cut\t249.8M sent in an hour; limit 250M; cut\t4'* ]]
[[ "$log" == *$'ok.example\t443\tallowed\thost matched\t4'* ]]
[[ "$log" == *$'n7.cdn.example\t443\tlarge-upload\t250M sent in an hour across *.cdn.example; limit 250M (default); let through\t4'* ]]
[[ "$log" == *$'x.github.com\t443\tupload-cut\t2G sent in an hour across *.github.com; limit 2G (*.github.com); cut\t4'* ]]
[[ "$log" == *$'h9.example\t443\tlarge-upload\t250M sent in an hour across hosts too many to count one by one; limit 250M (default); let through\t4'* ]]
[[ "$log" == *$'one.example\t443\tlarge-upload\t250M sent in an hour; limit 250M (default); let through\t4'* ]]
[[ "$log" == *$'own.example\t443\tlarge-upload\t2G sent in an hour; limit 2G; let through\t4'* ]]
[[ "$(wc -l <<< "$log" | tr -d ' ')" == 8 ]]
[[ "$log" != *old.example* ]]
echo 'ok: log shows the upload watch lines as large-upload and upload-cut, sanitised, with the count and the limit entry; nothing else that names a marker, none before the agent'
[[ "$(bash "$SANDBOX/ctl" uploads api)" == $'big.example\t9000\t1\nup.example\t3500\t2\nBOXEN-UPLOAD-LIMIT.example\t7\t1' ]]
echo 'ok: uploads adds bytes_out per host, largest first, without the probe, look-alikes or records before the agent'

# boxen-proxy-run passes the generation's limits and cap to the proxy.
# A stand-in build, at the link the real one is found through.
sed -e "s|/etc/boxen-egress|$SANDBOX/etc|" -e "s|/usr/local/libexec/boxen/mitmproxy|$SANDBOX/lib/mitmproxy|" \
  "$REPO_ROOT/egress/boxen-proxy-run" > "$SANDBOX/proxy-run"
mkdir -p "$SANDBOX/lib/mitmproxy-test/venv/bin" "$SANDBOX/lib/mitmproxy-test/app"
printf '#!/bin/sh\necho "args: $*"\nenv | grep "^BOXEN_" | sort\n' > "$SANDBOX/lib/mitmproxy-test/venv/bin/python"
chmod +x "$SANDBOX/lib/mitmproxy-test/venv/bin/python"
touch "$SANDBOX/lib/mitmproxy-test/app/main.py"
ln -s mitmproxy-test "$SANDBOX/lib/mitmproxy"
gen="$(printf '%s\n' a.example 'upload-cap on' 'upload-limit default 5' | bash "$SANDBOX/ctl" gen api enforce 0123456789abcdef)"
env="$(BOXEN_UPLOAD_LIMITS=/stale bash "$SANDBOX/proxy-run" api "$gen")"
[[ "$env" == *"BOXEN_UPLOAD_CAP=on"* && "$env" == *"BOXEN_UPLOAD_LIMITS=$SANDBOX/etc/agents/api/gens/$gen/upload-limits"* ]]
gen="$(echo a.example | bash "$SANDBOX/ctl" gen api report 0123456789abcdef)"
env="$(BOXEN_UPLOAD_LIMITS=/stale bash "$SANDBOX/proxy-run" api "$gen")"
[[ "$env" == *"BOXEN_UPLOAD_CAP=off"* && "$env" != *"BOXEN_UPLOAD_LIMITS"* ]]
echo 'ok: proxy-run passes the limits file and the cap, and none when the generation has none'
[[ "$env" == *"args: -I -B $SANDBOX/lib/mitmproxy-test/app/main.py --config-file "* ]]
echo 'ok: proxy-run starts the build the link resolves to, isolated from PYTHON* variables'
rm "$SANDBOX/lib/mitmproxy"
if out="$(bash "$SANDBOX/proxy-run" api "$gen" 2>&1)"; then echo "FAIL: started with no build"; exit 1; fi
[[ "$out" == *"no proxy build installed"* ]]
echo 'ok: proxy-run refuses to start when no build is installed'

# Secrets: values stored only by secret-set, from stdin; a generation binds
# them by name and placeholder; the units import them; remove forgets them.
grep -qxF 'ImportCredential=boxen.api.*' "$SANDBOX/units/boxen-gen_api@.service"
grep -qxF 'ImportCredential=boxen.api.*' "$SANDBOX/units/boxen-check_api@.service"
echo 'ok: both unit templates import only this agent credentials'
sed -i -e "s|^LIB=.*|LIB=$SANDBOX/lib|" "$SANDBOX/ctl"
# A stand-in for the build's Python, making an authority as mitmproxy's helper
# writes one: key and certificate in one file.
mkdir -p "$SANDBOX/lib/mitmproxy/venv/bin"
printf '#!/bin/sh\nprintf -- "-----BEGIN PRIVATE KEY-----\\nkey\\n-----END PRIVATE KEY-----\\n-----BEGIN CERTIFICATE-----\\ncert for %%s\\n-----END CERTIFICATE-----\\n" "$5" > "$4/mitmproxy-ca.pem"\n' \
  > "$SANDBOX/lib/mitmproxy/venv/bin/python"
chmod +x "$SANDBOX/lib/mitmproxy/venv/bin/python"
PH="bxn-secret-$(printf 'a%.0s' $(seq 1 40))"
line="secret GH_TOKEN $PH 0123456789abcdef github.com api.github.com"
if out="$(printf '%s\n' a.example "$line" | bash "$SANDBOX/ctl" gen api enforce 0123456789abcdef 2>&1)"; then
  echo "FAIL: gen took a secret with no stored value"; exit 1
fi
[[ "$out" == *"no value stored for api's secret GH_TOKEN"* ]]
[[ "$out" == *"bxn egress secret set api GH_TOKEN "* && "$out" == *"bxn egress secret rm api GH_TOKEN"* ]]
echo 'ok: gen refuses a secret whose value was never stored'
printf 'ghp_value\n' | bash "$SANDBOX/ctl" secret-set api GH_TOKEN 0123456789abcdef
[[ "$(cat "$SANDBOX/credstore/boxen.api.secret.GH_TOKEN.0123456789abcdef")" == ghp_value ]]
[[ "$(stat -c %a "$SANDBOX/credstore/boxen.api.secret.GH_TOKEN.0123456789abcdef")" == 600 && "$(stat -c %a "$SANDBOX/credstore")" == 700 ]]
echo 'ok: secret-set stores the value from stdin, one trailing newline dropped, readable by root only'
for bad in '' $'two\nlines' $'tab\there'; do
  if printf '%s' "$bad" | bash "$SANDBOX/ctl" secret-set api OTHER 0123456789abcdef >/dev/null 2>&1; then echo "FAIL: secret-set took: $bad"; exit 1; fi
done
for bad in lower 1ST 'BAD-NAME'; do
  if printf 'v' | bash "$SANDBOX/ctl" secret-set api "$bad" 0123456789abcdef >/dev/null 2>&1; then echo "FAIL: secret-set took the name $bad"; exit 1; fi
done
if printf 'v' | bash "$SANDBOX/ctl" secret-set api OTHER not-hex >/dev/null 2>&1; then echo "FAIL: secret-set took a bad revision"; exit 1; fi
echo 'ok: secret-set refuses an empty or multi-line value, a name that is not an environment variable, and a bad revision'
for bad in "secret GH_TOKEN bxn-secret-short 0123456789abcdef github.com" "secret GH_TOKEN $PH 0123456789abcdef" \
           "secret GH_TOKEN $PH 0123456789abcdef *.github.com" "secret gh $PH 0123456789abcdef github.com"; do
  if printf '%s\n' "$bad" | bash "$SANDBOX/ctl" gen api enforce 0123456789abcdef >/dev/null 2>&1; then echo "FAIL: gen took: $bad"; exit 1; fi
done
echo 'ok: gen refuses a malformed secret line, a wildcard host or a bad name'
gen="$(printf '%s\n' a.example "$line" | bash "$SANDBOX/ctl" gen api enforce 0123456789abcdef)"
[[ "$(cat "$SANDBOX/etc/agents/api/gens/$gen/secrets")" == "GH_TOKEN $PH 0123456789abcdef github.com api.github.com" ]]
[[ "$(cat "$SANDBOX/etc/agents/api/gens/$gen/secrets")" != *ghp_value* ]]
grep -q "BEGIN PRIVATE KEY" "$SANDBOX/credstore/boxen.api.ca"
echo 'ok: gen binds the secret by name and placeholder, never its value, and makes the authority'
echo "$gen" > "$SANDBOX/etc/agents/api/current"
[[ "$(bash "$SANDBOX/ctl" secrets api)" == "GH_TOKEN github.com api.github.com" ]]
echo 'ok: secrets lists the current generation names and hosts'
ca="$(bash "$SANDBOX/ctl" ca api)"
[[ "$ca" == *"BEGIN CERTIFICATE"* && "$ca" != *PRIVATE* ]]
echo 'ok: ca prints the certificate without its key'
bash "$SANDBOX/ctl" add api-v2 4751 >/dev/null
printf 'v2\n' | bash "$SANDBOX/ctl" secret-set api-v2 GH_TOKEN 0123456789abcdef
bash "$SANDBOX/ctl" secret-rm api GH_TOKEN
[[ ! -e "$SANDBOX/credstore/boxen.api.secret.GH_TOKEN.0123456789abcdef" && -e "$SANDBOX/credstore/boxen.api-v2.secret.GH_TOKEN.0123456789abcdef" ]]
bash "$SANDBOX/ctl" remove api
[[ ! -e "$SANDBOX/credstore/boxen.api.ca" && -e "$SANDBOX/credstore/boxen.api-v2.secret.GH_TOKEN.0123456789abcdef" ]]
echo 'ok: secret-rm and remove forget this agent secrets and authority, and leave a similarly named agent alone'

# log shows refused placeholders, and a request that named another host.
{
  rec '{"msg":"BOXEN-SECRET-REFUSED","time":"2026-11-06T11:00:00Z","connect_host":"github.com","connect_port":443,"secret":"NPM_TOKEN","reason":"sent to a host it isn'"'"'t bound to"}' 7
  rec '{"msg":"BOXEN-TLS-NAME-CHECK","time":"2026-11-06T11:01:00Z","connect_host":"github.com","connect_port":443,"tls_name":"other.example","reason":"host_mismatch","enforced":true}' 7
} > "$SANDBOX/journal.json"
bash "$SANDBOX/ctl" add api 4750 >/dev/null
log="$(bash "$SANDBOX/ctl" log api)"
[[ "$log" == *$'github.com\t443\tsecret-refused\tplaceholder for NPM_TOKEN sent to a host it isn\'t bound to; refused\t7'* ]]
[[ "$log" == *$'github.com\t443\tname-mismatch\trequest named other.example; closed\t7'* ]]
echo 'ok: log shows a refused placeholder as secret-refused, and a request naming another host as name-mismatch'
