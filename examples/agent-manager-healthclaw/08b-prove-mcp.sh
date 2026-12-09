#!/usr/bin/env bash
# 08b-prove-mcp.sh - what the gateway enforces on the HealthClaw MCP proxy, as the agent's own identity.
#
# Mints an AgentID token for $MCP_PROBE_AGENT (default: the CareAgents agent, which 04 assigned the reader role),
# with the proxy's URL as the resource, then calls the proxy:
#   no token, or a malformed one      -> 401
#   a tool the ACL blocks             -> refused (never reaches HealthClaw)
#   a tool whose scope the token lacks -> 403
#   an MCP session with the read scope -> tools/list shows only the allowed tools; fhir_search returns patients
# and decodes the token to show which scopes the role let through. Needs 04 with MCP_AUTH_MODE=agentid.
# The AgentID client secret is created through the API (shown once; creating it again rotates it) and cached 0600.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
need jq curl python3
AGENT="${MCP_PROBE_AGENT:-$CARE_AGENT}"
IDP="${AMP_ENV_IDP_URL:-http://${AMP_ENV_NAME}-idp.amp.localhost:8080}"
EV="$EVIDENCE_DIR/prove-mcp.txt"; exec > >(tee >(redact >"$EV")) 2>&1
fail=0
ctx="$(amp_api GET "/mcp-proxies/$MCP_PROXY_ID" | jq -r .context)"; URL="$(gateway_base)${ctx}/mcp"
echo "# HealthClaw MCP proxy $MCP_PROXY_ID at $URL, agent $AGENT ($(date -u +%FT%TZ))"
cid="$(amp_api GET "$(agent_p "$AGENT")/identities?environment=$AMP_ENV_NAME" | jq -r '.[0].clientId')"
f="$STATE_DIR/agentid-$AGENT.secret"
if [ ! -s "$f" ]; then
  (umask 077; jq -nc --arg e "$AMP_ENV_NAME" '{environment:$e}' | amp_api POST "$(agent_p "$AGENT")/identities" - | jq -r '.clientSecret // empty' >"$f")
fi
[ -s "$f" ] || die "no AgentID client secret for $AGENT"
token() { # "scope scope" -> access token
  curl -sS --max-time 15 -u "$cid:$(cat "$f")" -d grant_type=client_credentials --data-urlencode "scope=$1" \
    --data-urlencode "resource=$URL" "$IDP/oauth2/token" | jq -r '.access_token // empty'
}
claims() { python3 -c 'import sys,base64,json;p=sys.argv[1].split(".")[1];p+="="*(-len(p)%4);print(json.dumps(json.loads(base64.urlsafe_b64decode(p)),sort_keys=True))' "$1"; }
rpc() { # TOKEN JSON -> "HTTP <code> <body head>"   (SSE unwrapped)
  local out h=(); [ -z "$1" ] || h=(-H "Authorization: Bearer $1")
  out="$(curl -sS --max-time 60 -w '\n%{http_code}' -X POST "$URL" -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' ${h[@]+"${h[@]}"} -d "$2" 2>&1)" || true
  echo "HTTP ${out##*$'\n'} $(printf '%s' "${out%$'\n'*}" | sed -n 's/^data: *//p;/^{/p' | head -c 300 | tr '\n' ' ')"
}
expect() { if [[ "$3" == "$2"* ]]; then echo "PASS  $1 -> $3"; else echo "FAIL  $1 -> $3 (expected $2...)"; fail=1; fi; }
call() { jq -nc --arg n "$1" '{jsonrpc:"2.0",id:2,method:"tools/call",params:{name:$n,arguments:{}}}'; }
LIST='{"jsonrpc":"2.0","id":1,"method":"tools/list"}'

ALLSCOPES="$MCP_PROXY_ID:read $MCP_PROXY_ID:propose $MCP_PROXY_ID:write $MCP_PROXY_ID:ops $MCP_PROXY_ID:admin"
T="$(token "$ALLSCOPES")"; [ -n "$T" ] || die "no token (is the IdP reachable at $IDP, and is the agent's identity ready?)"
granted="$(claims "$T" | jq -r .scope)"
echo "requested : $ALLSCOPES"; echo "granted   : $granted   (the role's scopes only)"
case " $granted " in
  *" $MCP_PROXY_ID:write "*|*" $MCP_PROXY_ID:admin "*) echo "FAIL  write or admin scope reached a reader's token"; fail=1;;
  *) echo "PASS  write and admin scopes were requested and not granted";;
esac
claims "$T" | jq -c '{iss, aud, sub, scope}'

echo "## gateway checks"
expect "no token" "HTTP 401" "$(rpc "" "$LIST")"
expect "malformed token" "HTTP 401" "$(rpc "not.a.jwt" "$LIST")"
TR="$(token "$MCP_PROXY_ID:read")"
expect "ACL: a commit tool is refused" "HTTP 4" "$(rpc "$T" "$(call fhir_commit_write)")"
expect "scope: action_propose needs :propose, this token has only :read" "HTTP 403" "$(rpc "$TR" "$(call action_propose)")"
echo "## an MCP session through the proxy, as the agent (read scope)"
body() { sed -n 's/^data: *//p;/^{/p'; }
INIT='{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-03-26","capabilities":{},"clientInfo":{"name":"prove-mcp","version":"1"}}}'
SEARCH='{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"fhir_search","arguments":{"resource_type":"Patient"}}}'
open_session() { # TOKEN -> session id (initialize, then notifications/initialized)
  local h=(-H "Authorization: Bearer $1" -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream') sid
  sid="$(curl -sS --max-time 30 -D - -o /dev/null -X POST "$URL" "${h[@]}" -d "$INIT" | tr -d '\r' | sed -n 's/^[Mm]cp-[Ss]ession-[Ii]d: *//p')"
  [ -z "$sid" ] || curl -sS --max-time 30 -o /dev/null -X POST "$URL" "${h[@]}" -H "Mcp-Session-Id: $sid" \
    -d '{"jsonrpc":"2.0","method":"notifications/initialized"}'
  echo "$sid"
}
sid="$(open_session "$TR")"
if [ -n "$sid" ]; then echo "PASS  initialize -> session opened"; else echo "FAIL  initialize returned no session"; fail=1; fi
H=(-H "Authorization: Bearer $TR" -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' -H "Mcp-Session-Id: $sid")
tools="$(curl -sS --max-time 30 -X POST "$URL" "${H[@]}" -d "$LIST" | body | jq -r '[.result.tools[]?.name] | join(" ")')"
echo "tools the agent sees: $tools"
case " $tools " in
  *" fhir_search "*) case " $tools " in *" fhir_commit_write "*) echo "FAIL  tools/list shows a commit tool"; fail=1;;
                       *) echo "PASS  tools/list shows the allowed tools only ($(wc -w <<<"$tools" | tr -d ' ')); commit tools are hidden";; esac;;
  *) echo "FAIL  tools/list did not list fhir_search"; fail=1;;
esac
res="$(curl -sS --max-time 60 -X POST "$URL" "${H[@]}" -d "$SEARCH" | body | jq -r '.result.content[0].text // empty')"
n="$(jq -r '(.entry // []) | length' <<<"$res" 2>/dev/null || echo 0)"
if [ "${n:-0}" -gt 0 ]; then
  echo "PASS  fhir_search Patient -> $n synthetic patient(s) from HealthClaw, as HealthClaw redacts them:"
  jq -c '.entry[0].resource | {id, name, birthDate, identifier}' <<<"$res"
else echo "FAIL  fhir_search returned no patients"; fail=1; fi

echo "## rate limit (counted per Authorization header, that is per token)"
limit="$(amp_api GET "/mcp-proxies/$MCP_PROXY_ID" | jq -r '[.endpoints[0].policies[]? | select(.name=="mcp-ratelimit") | .params.tools[0].limits[0].limit][0] // empty')"
if [ -n "$limit" ] && [ "$limit" -le 20 ]; then
  RT="$(token "$MCP_PROXY_ID:read")"; rsid="$(open_session "$RT")"; codes=""
  for i in $(seq 1 $((limit + 4))); do
    codes="$codes $(curl -sS --max-time 30 -o /dev/null -w '%{http_code}' -X POST "$URL" -H "Authorization: Bearer $RT" \
      -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' -H "Mcp-Session-Id: $rsid" -d "$SEARCH")"
  done
  echo "limit $limit/min; status codes of ${limit}+4 fhir_search calls in a row, in a new session with a new token:$codes"
  first429="$(printf '%s\n' $codes | grep -n '^429$' | head -1 | cut -d: -f1 || true)"
  if [ -n "$first429" ] && [ "$first429" -gt "$limit" ]; then echo "PASS  calls up to the limit pass; the first 429 is call $first429 (the limit is $limit)"
  else echo "FAIL  expected the first 429 after call $limit, got: ${first429:-none}"; fail=1; fi
else echo "SKIP  limit is ${limit:-unknown}/min; set MCP_RATE_LIMIT_PER_MIN=5, re-run 04 and re-run this to probe it"; fi
[ "$fail" = 0 ] && echo "RESULT: PASS" || { echo "RESULT: FAIL"; exit 1; }
