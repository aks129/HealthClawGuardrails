#!/usr/bin/env bash
# 04-mcp-proxy.sh - register HealthClaw's MCP server (services/agent-orchestrator) as an MCP proxy on the gateway.
#
# What the gateway adds, in front of HealthClaw:
#   * an upstream credential that agents never hold (HEALTHCLAW_MCP_TOKEN, sent as the upstream auth header);
#   * a tool allow-list (mcp-acl-list): everything not named in ALLOW is hidden and blocked for every caller;
#   * a rate limit (mcp-ratelimit), keyed on the caller's Authorization header (per token, not per agent);
#   * agent identity (default): callers present an AgentID JWT bound to this proxy; each tool belongs to a scope,
#     and a role grants scopes. A tool no scope covers would be open to any authenticated caller, so every tool
#     of the manifest is bound.
# What stays HealthClaw's: the caller still sends X-Tenant-Id and a step-up token per request, redaction, audit,
# and the action rail's human approval.
#
# The upstream is an https address the managed gateway reaches (README, "Connect the MCP server"): the one
# edge/tunnel-up.sh saved, or HEALTHCLAW_MCP_PUBLIC_URL for a deployed HealthClaw.
#
# CareAgents itself talks to HealthClaw over REST, not MCP, so this proxy governs other agents that use the MCP
# server. The scope and role names below are the ones to grant them.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
need jq envsubst curl
: "${MCP_AUTH_MODE:=agentid}"                 # agentid | apikey
UPSTREAM="${HEALTHCLAW_MCP_PUBLIC_URL:?set HEALTHCLAW_MCP_PUBLIC_URL to the public https URL of the MCP endpoint}"
case "$UPSTREAM" in https://*) ;; *) die "HEALTHCLAW_MCP_PUBLIC_URL must be https://... (got a non-https or private address)";; esac
AUTH_HEADER="${MCP_UPSTREAM_AUTH_HEADER:-Authorization}"
if [ -n "${MCP_UPSTREAM_AUTH_VALUE:-}" ]; then AUTH_VALUE="$MCP_UPSTREAM_AUTH_VALUE"
else AUTH_VALUE="Bearer $(secret HEALTHCLAW_MCP_TOKEN)"; [ "$AUTH_VALUE" != "Bearer " ] || die "set HEALTHCLAW_MCP_TOKEN (the MCP server's MCP_AUTH_TOKEN)"; fi

# Allowed tools: read, search, interpret, and propose (never commit). Everything else in the manifest is blocked.
ALLOW='["context_get","fhir_read","fhir_search","care_gaps","fhir_interpret_labs","fhir_permission_evaluate","fhir_stats","fhir_lastn","fhir_compiled_truth","action_propose","action_status","search","fetch"]'
MANIFEST="$REPO_ROOT/adapters/tools.manifest.json"
ALL_TOOLS="$(jq -c '[.tools[].name]' "$MANIFEST")"
jq -e --argjson a "$ALLOW" --argjson t "$ALL_TOOLS" '$a - $t == []' <<<null >/dev/null || die "ALLOW names a tool that is not in $MANIFEST"

step "Environment, gateway, policy versions"
export ENV_UUID GATEWAY_ID ACL_VER RL_VER RATE_LIMIT_PER_MIN="$MCP_RATE_LIMIT_PER_MIN"
ENV_UUID="$(env_uuid)"; [ -n "$ENV_UUID" ] || die "environment $AMP_ENV_NAME not found"
read -r GATEWAY_ID GW_NAME < <(egress_gateway)
ACL_VER="$(mcp_policy_version mcp-acl-list)"; RL_VER="$(mcp_policy_version mcp-ratelimit)"
ok "gateway $GW_NAME; mcp-acl-list $ACL_VER; mcp-ratelimit $RL_VER"

step "Proxy '$MCP_PROXY_ID' -> $UPSTREAM (security: $MCP_AUTH_MODE)"
export PROXY_ID="$MCP_PROXY_ID" PROXY_NAME="${MCP_PROXY_NAME:-HealthClaw MCP}" PROXY_CONTEXT="${MCP_PROXY_CONTEXT:-/healthclaw}" ACL_ALLOW_JSON="$ALLOW" SPEC_VERSION="$MCP_SPEC_VERSION"
export PROXY_DESCRIPTION="HealthClaw guardrailed FHIR tools: read, search, propose; no commits or writes"
export UPSTREAM_URL="$UPSTREAM" DISCOVERY_URL="$UPSTREAM"
export UPSTREAM_AUTH_JSON; UPSTREAM_AUTH_JSON="$(jq -cn --arg h "$AUTH_HEADER" --arg v "$AUTH_VALUE" '{type:"api-key", header:$h, value:$v}')"
case "$MCP_AUTH_MODE" in
  agentid) export SECURITY_JSON='{"enabled":true,"identity":{"enabled":true}}';;
  apikey)  export SECURITY_JSON='{"enabled":true,"apiKey":{"enabled":true,"key":"X-API-Key","in":"header"}}';;
  *) die "MCP_AUTH_MODE must be agentid or apikey";;
esac
# Tool discovery through Agent Manager proves it can reach the upstream with this credential. When it cannot, the
# tool list comes from the manifest (the same names, without schemas).
if ij="$(render "$EX_DIR/payloads/mcp-fetch-server-info.json" | amp_api POST /mcp-proxies/fetch-server-info - 2>"$STATE_DIR/.disc.err")" \
   && [ "$(jq '.tools|length' <<<"$ij")" -gt 0 ]; then
  export TOOLS_JSON; TOOLS_JSON="$(jq -c '[.tools[] | {name, description, inputSchema} | with_entries(select(.value != null))]' <<<"$ij")"
  v="$(jq -r '[.supportedVersions // [] | .[] | select(test("^[0-9]{4}-[0-9]{2}-[0-9]{2}$"))] | .[0] // empty' <<<"$ij")"; [ -z "$v" ] || SPEC_VERSION="$v"
  ok "discovered $(jq length <<<"$TOOLS_JSON") tools"
else
  warn "discovery failed ($(head -c 300 "$STATE_DIR/.disc.err")); using the tool names from the manifest"
  export TOOLS_JSON; TOOLS_JSON="$(jq -c 'map({name:.})' <<<"$ALL_TOOLS")"
fi
export SPEC_VERSIONS_JSON="[\"$SPEC_VERSION\"]"
unknown="$(jq -nr --argjson a "$ALLOW" --argjson t "$TOOLS_JSON" '($a - ($t|map(.name))) | join(",")')"
[ -z "$unknown" ] || warn "the server does not list these allowed tools: $unknown"
body="$(render "$EX_DIR/payloads/mcp-proxy.json")"; jq -e . <<<"$body" >/dev/null || die "rendered proxy JSON is invalid"
amp_upsert "MCP proxy $MCP_PROXY_ID" "/mcp-proxies/$MCP_PROXY_ID" "/mcp-proxies" "/mcp-proxies/$MCP_PROXY_ID" "$body" \
  || die "proxy not created; 'non-public IP address' means the upstream is private (README: The MCP upstream must be public)"
unset UPSTREAM_AUTH_JSON AUTH_VALUE body
deployed() { local st; st="$(amp_api GET "/mcp-proxies/$MCP_PROXY_ID" 2>/dev/null | jq -r '[.endpoints[].environments[].deploymentStatus] | unique | join(",")')"; case "$st" in Deployed) return 0;; Failed) die "proxy deployment failed";; *) return 1;; esac; }
wait_until "proxy deployed" 240 5 deployed
amp_api GET "/mcp-proxies/$MCP_PROXY_ID" | jq -c '{id, context, security: .endpoints[0].security, policies: [.endpoints[0].policies[]?.name]}'

if [ "$MCP_AUTH_MODE" = agentid ]; then
  ENVP="/environments/$AMP_ENV_NAME/agent-identities"
  step "Scopes: every tool is bound to one"
  # Only tools the server lists can be bound (the API refuses unknown names), so a server older than this checkout's
  # manifest gets the scopes for the tools it has.
  SERVED="$(jq -c 'map(.name)' <<<"$TOOLS_JSON")"
  ensure_scope() { # action description tools_json
    local tools body; tools="$(jq -c --argjson s "$SERVED" '[.[] | select(. as $n | $s | index($n))]' <<<"$3")"
    [ "$tools" != "[]" ] || { info "scope $1: the server lists none of its tools; skipped"; return 0; }
    body="$(jq -nc --arg a "$1" --arg d "$2" --argjson t "$tools" '{action:$a, description:$d, tools:$t}')"
    if amp_api GET "/mcp-proxies/$MCP_PROXY_ID/scopes" | jq -e --arg a "$1" '.scopes[]? | select(.action==$a)' >/dev/null; then
      jq -c '{description, tools}' <<<"$body" | amp_api PUT "/mcp-proxies/$MCP_PROXY_ID/scopes/$1" - >/dev/null && ok "scope $MCP_PROXY_ID:$1 updated"
    else printf '%s' "$body" | amp_api POST "/mcp-proxies/$MCP_PROXY_ID/scopes" - >/dev/null && ok "scope $MCP_PROXY_ID:$1 created"; fi
  }
  ensure_scope read    "Redacted FHIR reads, interpretation, status"      '["context_get","fhir_read","fhir_search","fhir_stats","fhir_interpret_labs","care_gaps","fhir_lastn","fhir_permission_evaluate","fhir_compiled_truth","action_status","search","fetch"]'
  ensure_scope propose "Propose a human-gated action (never commit)"      '["action_propose"]'
  ensure_scope write   "Direct writes, commits, transfers, share links"   '["fhir_propose_write","fhir_commit_write","questionnaire_extract","curatr_apply_fix","rx_transfer_request","action_commit","shl_generate"]'
  ensure_scope ops     "Validation, population, source surveys, self-test" '["fhir_validate","questionnaire_populate","fhir_subscription_topics","wearables_sync_status","sources_check","curatr_evaluate","guardrail_conformance"]'
  ensure_scope admin   "Token mint and seeding"                            '["fhir_get_token","fhir_seed"]'
  # every tool the server lists belongs to exactly one scope: an unbound tool is open to any authenticated caller
  bound="$(amp_api GET "/mcp-proxies/$MCP_PROXY_ID/scopes" | jq -c '[.scopes[].tools[]]')"
  jq -ne --argjson b "$bound" --argjson t "$SERVED" '($t - $b) == [] and ($b|length) == ($b|unique|length)' >/dev/null \
    || die "scopes do not cover every served tool exactly once: unbound=$(jq -nc --argjson b "$bound" --argjson t "$SERVED" '$t - $b')"
  ok "all $(jq length <<<"$SERVED") served tools are bound to a scope"

  step "Roles (assign one to each agent identity that may use this proxy)"
  role_id() { amp_api GET "$ENVP/roles" | jq -r --arg n "$1" '[.. | objects | select(.name? == $n and .id?)] | .[0].id // empty'; }
  ensure_role() { # name description scopes_json
    local id body; id="$(role_id "$1")"; body="$(jq -nc --arg n "$1" --arg d "$2" --argjson s "$3" '{name:$n, description:$d, scopes:$s}')"
    if [ -n "$id" ]; then jq -c '{description, scopes}' <<<"$body" | amp_api PUT "$ENVP/roles/$id" - >/dev/null && ok "role $1 updated"
    else printf '%s' "$body" | amp_api POST "$ENVP/roles" - >/dev/null && ok "role $1 created"; fi
  }
  # Roles are environment-wide, so their names carry the proxy id: two proxies must not overwrite each other's roles.
  READER="$MCP_PROXY_ID-reader"; OPERATOR="$MCP_PROXY_ID-operator"
  # A role names only scopes the proxy defines (a scope whose tools the server does not list was skipped above).
  DEFINED="$(amp_api GET "/mcp-proxies/$MCP_PROXY_ID/scopes" | jq -c '[.scopes[].action]')"
  role_scopes() { jq -nc --arg p "$MCP_PROXY_ID" --argjson d "$DEFINED" '$ARGS.positional | map(select(. as $a | $d | index($a))) | map("\($p):\(.)")' --args "$@"; }
  ensure_role "$READER"   "Read and propose through $MCP_PROXY_ID; no writes or commits" "$(role_scopes read propose)"
  ensure_role "$OPERATOR" "Write, ops and admin scopes. The ACL still blocks those tools until ALLOW is widened." "$(role_scopes write ops admin)"
  # The CareAgents agent of 05 gets the reader role unless another agent is named.
  if [ -z "${ASSIGN_READER_TO:-}" ] && amp_ok "$(agent_p "$CARE_AGENT")"; then ASSIGN_READER_TO="$CARE_AGENT"; fi
  if [ -n "${ASSIGN_READER_TO:-}" ]; then
    aid="$(amp_api GET "$(agent_p "$ASSIGN_READER_TO")/identities?environment=$AMP_ENV_NAME" | jq -r '.[0].agentId')"
    [ -n "$aid" ] && [ "$aid" != null ] || die "no identity for agent $ASSIGN_READER_TO in $AMP_ENV_NAME"
    jq -nc --arg i "$aid" '{assignments:[{id:$i,type:"agent"}]}' | amp_api POST "$ENVP/roles/$(role_id "$READER")/assignments/add" - >/dev/null
    ok "role $READER assigned to $ASSIGN_READER_TO"
  else info "no ASSIGN_READER_TO set: no agent holds a role yet (a token for this proxy will carry no scopes)"; fi
fi
