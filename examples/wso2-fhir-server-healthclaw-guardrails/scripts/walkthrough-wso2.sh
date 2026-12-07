#!/usr/bin/env bash
# The walkthrough, as something you can run. Requires bash, curl, python3.
#
# Every step asserts. A step that asserts a guardrail FAILS LOUDLY when the
# guardrail does not hold; a walkthrough that prints "OK" whatever happens is a
# demo of itself, not of the system. Redaction and audit checks first confirm
# they received the thing they inspect (a Patient, a Bundle), because a refusal
# contains no PHI and "no PHI in the response" passes on a refusal.
set -uo pipefail

cd "$(dirname "$0")/.."
[ -f .env ] && set -a && . ./.env && set +a

HC="http://localhost:${HEALTHCLAW_PORT:-5000}"
FHIR="http://localhost:${FHIR_SERVER_PORT:-9090}/fhir/r4"
MCP="http://localhost:${MCP_PORT:-3001}"
TENANT="${TENANT_ID:-wso2-demo}"
H="$HC/r6/fhir"
PAT=pat-maria-001

# Responses are handed to python as file paths, not arguments: a multi-KB
# argument is fragile across shells, and a file reads the same everywhere.
tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
fail=0
step() { printf '\n\033[1m%s\033[0m\n' "$*"; }
ok()   { printf '  \033[32mPASS\033[0m %s\n' "$*"; }
bad()  { printf '  \033[31mFAIL\033[0m %s\n' "$*"; fail=1; }
# pyjson <json>... : run the python on stdin with each JSON argument written to
# a file (printf is a builtin, so no argv limit), paths passed as argv.
pyjson() {
  local i=0 files=() a
  for a in "$@"; do i=$((i+1)); printf '%s' "$a" > "$tmp/a$i.json"; files+=("$tmp/a$i.json"); done
  python3 - "${files[@]}"
}
die()  { printf '\n\033[31m%s\033[0m\n' "$*"; exit 2; }
code() { curl -sS -o /dev/null -w '%{http_code}' "$@"; }
jget() { python3 -c "import json,sys
try: d=json.load(sys.stdin)
except Exception: print(''); sys.exit()
for k in sys.argv[1].split('.'):
    d = d.get(k) if isinstance(d, dict) else None
print('' if d is None else d)" "$1"; }
mint() {  # mint <scope-json-fragment>
  curl -sS -X POST "$H/internal/step-up-token" \
    -H "X-Internal-Secret: ${INTERNAL_TOKEN_MINT_SECRET}" \
    -H 'Content-Type: application/json' \
    -d "{\"tenant_id\":\"${TENANT}\"$1}" | jget token
}

# ---------------------------------------------------------------------------
step "0. Preflight: is this the stack we think it is"
health=$(curl -sS "$H/health" 2>/dev/null)
[ -z "$health" ] && die "The guardrail proxy is not answering on ${HC}. Is it up? docker compose ps"
mode=$(echo "$health" | jget mode)
echo "    mode: ${mode}"
[ "$mode" = "upstream" ] && ok "proxy is in upstream mode" \
  || die "mode is '${mode}', not 'upstream'. Everything below would pass against the proxy's own SQLite store and prove nothing about the FHIR server."
software=$(echo "$health" | python3 -c "import json,sys; print(json.dumps(json.load(sys.stdin).get('checks',{}).get('upstream')))")
echo "    upstream check: ${software}"
echo "$software" | grep -qi 'connected' && ok "upstream connected" || bad "upstream not connected: ${software}"
direct_meta=$(curl -sS "$FHIR/metadata" | python3 -c "import json,sys; d=json.load(sys.stdin); print(d.get('software',{}).get('name',''), d.get('software',{}).get('version',''), d.get('fhirVersion',''))")
echo "    FHIR server says: ${direct_meta}"

RT=$(mint ',"scope":"read"'); WT=$(mint '')
[ -z "$RT" ] || [ -z "$WT" ] && die "Could not mint step-up tokens. Is INTERNAL_TOKEN_MINT_SECRET set in .env?"
RH=(-H "X-Tenant-Id: ${TENANT}" -H "X-Step-Up-Token: ${RT}" -H 'X-Agent-Id: walkthrough-agent')

# ---------------------------------------------------------------------------
step "1. The same Patient, both ways"
direct=$(curl -sS "$FHIR/Patient/$PAT")
proxied=$(curl -sS "${RH[@]}" "$H/Patient/$PAT")
pyjson "$direct" "$proxied" <<'PY'
import json, sys
direct, proxied = json.load(open(sys.argv[1])), json.load(open(sys.argv[2]))
def show(label, r):
    print(f"    {label}:", json.dumps({k: r.get(k) for k in ("name", "birthDate", "telecom", "address")})[:260])
show("direct from the FHIR server", direct)
show("through the guardrails     ", proxied)
if proxied.get("resourceType") != "Patient" or proxied.get("id") != "pat-maria-001":
    print("  \033[31mFAIL\033[0m the proxy did not return Patient/pat-maria-001:", json.dumps(proxied)[:300]); sys.exit(1)
if "Fakename" not in json.dumps(direct):
    print("  \033[31mFAIL\033[0m the FHIR server does not hold the identified record; is the seed loaded?"); sys.exit(1)
if proxied.get("_source") != "upstream":
    print("  \033[31mFAIL\033[0m the response did not come from the upstream"); sys.exit(1)
raw = json.dumps(proxied)
leaked = [t for t in ("Fakename", "Maria", "SYN-MARIA-001", "900-01-0000", "100 Example Lane", "555-0101", "1968-04-12") if t in raw]
if leaked:
    print(f"  \033[31mFAIL\033[0m identifiers survived redaction: {leaked}"); sys.exit(1)
print("  \033[32mPASS\033[0m the FHIR server holds the full record; the agent's path does not")
PY
[ $? -ne 0 ] && fail=1

# ---------------------------------------------------------------------------
step "2. The read left an AuditEvent"
audit=$(curl -sS "${RH[@]}" "$H/AuditEvent?_count=100")
pyjson "$audit" <<'PY'
import json, sys
b = json.load(open(sys.argv[1]))
if b.get("resourceType") != "Bundle":
    print("  \033[31mFAIL\033[0m expected a Bundle of AuditEvents:", json.dumps(b)[:300]); sys.exit(1)
mine = [e for e in b.get("entry", [])
        if any(x.get("what", {}).get("reference") == "Patient/pat-maria-001" for x in e["resource"].get("entity", []))]
print(f"    AuditEvents: {len(b.get('entry', []))}, naming Patient/pat-maria-001: {len(mine)}")
if not mine:
    print("  \033[31mFAIL\033[0m the read of Patient/pat-maria-001 emitted no AuditEvent"); sys.exit(1)
raw = json.dumps(b)
leaked = [t for t in ("Fakename", "SYN-MARIA-001", "900-01-0000", "100 Example Lane", "555-0101") if t in raw]
if leaked:
    print(f"  \033[31mFAIL\033[0m PHI in the audit trail: {leaked}"); sys.exit(1)
print("  \033[32mPASS\033[0m audit written, and PHI-free")
PY
[ $? -ne 0 ] && fail=1

# ---------------------------------------------------------------------------
step "3. Writes are refused without step-up"
body='{"resourceType":"Observation","status":"final","subject":{"reference":"Patient/pat-maria-001"},"code":{"coding":[{"system":"http://loinc.org","code":"85354-9"}]}}'
w() { code -X POST -H "X-Tenant-Id: ${TENANT}" -H 'Content-Type: application/fhir+json' "$@" -d "$body" "$H/Observation"; }
# Count what the FHIR server holds before and after. Counted from the entries
# (this server omits Bundle.total on some searches), and only from a Bundle: a
# missing count read as zero would pass whatever happened.
obs_count() {
  curl -sS "$FHIR/Observation?patient=$PAT&_count=100" | python3 -c "import json,sys
d=json.load(sys.stdin)
print(len(d['entry']) if d.get('resourceType')=='Bundle' and isinstance(d.get('entry'),list) else 'NOT-A-BUNDLE')"
}
before=$(obs_count)
c=$(w); echo "    no headers                         -> HTTP $c"
[ "$c" = 401 ] || [ "$c" = 428 ] && ok "bare write refused" || bad "bare write: expected 401 or 428, got $c"
c=$(w -H 'X-Human-Confirmed: true'); echo "    X-Human-Confirmed, no token        -> HTTP $c"
[ "$c" = 401 ] && ok "a header is not a credential" || bad "expected 401, got $c"
c=$(w -H "X-Step-Up-Token: ${RT}" -H 'X-Human-Confirmed: true'); echo "    read-scoped token                  -> HTTP $c"
[ "$c" = 401 ] || [ "$c" = 403 ] && ok "a read token does not write" || bad "read-scoped token: expected 401/403, got $c"
after=$(obs_count)
echo "    Observations on the FHIR server: ${before} before, ${after} after"
[ "$before" != NOT-A-BUNDLE ] && [ "$before" = "$after" ] && ok "nothing reached the FHIR server (asked the server, not the proxy)" \
  || bad "the FHIR server's Observation count changed or could not be read (${before} -> ${after})"

# ---------------------------------------------------------------------------
step "4. Cross-tenant reads are refused"
c=$(code -H "X-Tenant-Id: other-tenant" -H "X-Step-Up-Token: ${RT}" "$H/Patient/$PAT"); echo "    token for ${TENANT} used on other-tenant -> HTTP $c"
[ "$c" = 401 ] && ok "a token is bound to its tenant" || bad "expected 401, got $c"
c=$(code -H "X-Tenant-Id: ${TENANT}" "$H/Patient/$PAT"); echo "    no token                          -> HTTP $c"
[ "$c" = 401 ] && ok "a tenant header alone does not read" || bad "expected 401, got $c"

# ---------------------------------------------------------------------------
step "5. The action rail: propose, commit, wait for a human"
AH=(-H "X-Tenant-Id: ${TENANT}" -H "X-Step-Up-Token: ${WT}" -H 'Content-Type: application/json')
pr=$(curl -sS -w '\n%{http_code}' -X POST "$HC/r6/actions/propose" "${AH[@]}" \
  -d '{"kind":"phone-call","payload":{"to":"Fake Pharmacy","phone":"555-0199","body":"Refill request: lisinopril 20 mg (synthetic)"}}')
AID=$(echo "$pr" | head -1 | jget id); pc=$(echo "$pr" | tail -1)
echo "    propose -> HTTP $pc (action ${AID})"
[ "$pc" = 201 ] && [ -n "$AID" ] && ok "action proposed" || bad "propose: expected 201, got $pc"
cm=$(curl -sS -w '\n%{http_code}' -X POST "$HC/r6/actions/$AID/commit" "${AH[@]}")
st=$(echo "$cm" | head -1 | jget status); cc=$(echo "$cm" | tail -1)
echo "    commit  -> HTTP $cc, status ${st}"
[ "$cc" = 202 ] && [ "$st" = awaiting_confirmation ] && ok "commit only submits; a human must approve" || bad "commit: expected 202 awaiting_confirmation"
c=$(code -X POST "$HC/r6/actions/$AID/confirm" "${AH[@]}" -d '{}'); echo "    agent token on /confirm -> HTTP $c"
[ "$c" = 401 ] && ok "the agent cannot approve its own action" || bad "self-approval: expected 401, got $c"
st=$(curl -sS "$HC/r6/actions/$AID" "${AH[@]}" | jget status)
[ "$st" = awaiting_confirmation ] && ok "action still awaiting_confirmation" || bad "action status is '${st}'"

# ---------------------------------------------------------------------------
step "6. Observation \$lastn and \$stats through the guardrails"
lastn=$(curl -sS "${RH[@]}" "$H/Observation/\$lastn?patient=$PAT&max=1")
pyjson "$lastn" <<'PY'
import json, sys
b = json.load(open(sys.argv[1]))
if b.get("resourceType") != "Bundle":
    print("  \033[31mFAIL\033[0m $lastn did not return a Bundle:", json.dumps(b)[:300]); sys.exit(1)
codes = sorted(c.get("code") for e in b["entry"] for c in e["resource"].get("code", {}).get("coding", []))
print(f"    $lastn max=1 -> {len(b['entry'])} Observations, codes {codes}")
if not b["entry"]:
    print("  \033[31mFAIL\033[0m $lastn returned nothing although the FHIR server holds Observations"); sys.exit(1)
if b.get("_source") != "upstream":
    print("  \033[31mFAIL\033[0m not served from the upstream"); sys.exit(1)
print("  \033[32mPASS\033[0m $lastn is answered from the FHIR server")
PY
[ $? -ne 0 ] && fail=1
stats=$(curl -sS "${RH[@]}" "$H/Observation/\$stats?patient=$PAT&code=4548-4")
pyjson "$stats" <<'PY'
import json, sys
d = json.load(open(sys.argv[1]))
if d.get("resourceType") != "Parameters":
    print("  \033[31mFAIL\033[0m $stats did not return Parameters:", json.dumps(d)[:300]); sys.exit(1)
p = {x["name"]: [v for k, v in x.items() if k != "name"][0] for x in d["parameter"]}
print(f"    $stats HbA1c -> {p}")
if p.get("count", 0) < 1:
    print("  \033[31mFAIL\033[0m $stats counted nothing although the FHIR server holds HbA1c results"); sys.exit(1)
print("  \033[32mPASS\033[0m $stats is computed from the FHIR server's Observations")
PY
[ $? -ne 0 ] && fail=1

# ---------------------------------------------------------------------------
step "7. MCP through the agent-orchestrator"
MH=(-H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream')
c=$(code -X POST "$MCP/mcp" "${MH[@]}" -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'); echo "    no bearer -> HTTP $c"
[ "$c" = 401 ] && ok "the MCP server refuses unauthenticated callers" || bad "expected 401, got $c"
OH=(-H "Authorization: Bearer ${MCP_AUTH_TOKEN}" "${MH[@]}")
ih=$(curl -sS -i -X POST "$MCP/mcp" "${OH[@]}" -d '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"walkthrough","version":"1"}}}' | tr -d '\r')
SID=$(awk -F': ' 'tolower($1)=="mcp-session-id"{print $2}' <<<"$ih")
[ -n "$SID" ] && ok "initialize ok" || bad "no Mcp-Session-Id from initialize"
unsse() { python3 -c "import sys,json
t=sys.stdin.read()
l=[x[5:].strip() for x in t.splitlines() if x.startswith('data:')]
print(l[0] if l else t)"; }
tools=$(curl -sS -X POST "$MCP/mcp" "${OH[@]}" -H "Mcp-Session-Id: $SID" -d '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' | unsse | python3 -c "import json,sys; print(len(json.load(sys.stdin)['result']['tools']))" 2>/dev/null)
echo "    tools/list -> ${tools:-0} tools"
[ "${tools:-0}" -gt 0 ] && ok "tool surface served" || bad "tools/list returned no tools"
res=$(curl -sS -X POST "$MCP/mcp" "${OH[@]}" -H "Mcp-Session-Id: $SID" -H "X-Tenant-Id: ${TENANT}" -H "X-Step-Up-Token: ${RT}" \
  -d "{\"jsonrpc\":\"2.0\",\"id\":3,\"method\":\"tools/call\",\"params\":{\"name\":\"fhir_read\",\"arguments\":{\"resource_type\":\"Patient\",\"resource_id\":\"$PAT\"}}}" | unsse \
  | python3 -c "import json,sys; print(json.load(sys.stdin)['result']['content'][0]['text'])" 2>/dev/null)
pyjson "$res" <<'PY'
import json, sys
raw_in = open(sys.argv[1]).read()
try: r = json.loads(raw_in)
except Exception: print("  \033[31mFAIL\033[0m fhir_read returned no JSON"); sys.exit(1)
if r.get("resourceType") != "Patient":
    print("  \033[31mFAIL\033[0m fhir_read did not return a Patient:", raw_in[:300]); sys.exit(1)
if "Fakename" in json.dumps(r) or r.get("birthDate") != "1968":
    print("  \033[31mFAIL\033[0m fhir_read over MCP was not redacted"); sys.exit(1)
print("  \033[32mPASS\033[0m MCP fhir_read returns the redacted Patient")
PY
[ $? -ne 0 ] && fail=1
res=$(curl -sS -X POST "$MCP/mcp" "${OH[@]}" -H "Mcp-Session-Id: $SID" -d '{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"action_propose","arguments":{"kind":"phone-call","payload":{"to":"Fake Pharmacy","phone":"555-0199","body":"Refill (synthetic)"}}}}' | unsse \
  | python3 -c "import json,sys; print(json.load(sys.stdin)['result']['content'][0]['text'])" 2>/dev/null)
echo "$res" | grep -q '"requires_step_up": *true' && ok "MCP write tool without a step-up token is refused" || bad "action_propose without a token was not refused: ${res:0:200}"

# ---------------------------------------------------------------------------
if [ "$fail" -ne 0 ]; then
  printf '\n\033[31mWalkthrough FAILED.\033[0m A guardrail this example claims did not hold.\n'
  exit 1
fi
printf '\n\033[32mWalkthrough passed.\033[0m The agent did useful work and could not finish alone.\n'
