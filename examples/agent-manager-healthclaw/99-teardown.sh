#!/usr/bin/env bash
# 99-teardown.sh - remove what 00-08 created: the containers, the tunnel, the agents, the MCP proxy, the LLM provider,
# the custom evaluators, HealthClaw from 00 (keep it with KEEP_HEALTHCLAW=true) and, with REMOVE_PROJECT=true, the
# project. Deletes in Agent Manager are asynchronous.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
: "${CARE_INTERNAL_AGENT:=careagents-internal}" "${REMOVE_PROJECT:=false}" "${KEEP_HEALTHCLAW:=false}"
step "Tunnel"
if [ -s "$STATE_DIR/tunnel_url" ] || [ -s "$STATE_DIR/mcp-upstream.env" ]; then "$EX_DIR/edge/tunnel-down.sh" >/dev/null && ok "tunnel down"; else ok "no tunnel"; fi
step "Containers"
docker compose -f "$EX_DIR/careagents/docker-compose.yml" --profile mock down -v 2>&1 | grep -vE '^ *(Container|Network|Volume) ' || true
step "Agents"
for a in "$CARE_AGENT" "$CARE_INTERNAL_AGENT"; do
  if amp_ok "$(agent_p "$a")"; then amp_api DELETE "$(agent_p "$a")" >/dev/null; ok "$a delete requested"; else ok "no $a"; fi
  rm -f "$STATE_DIR/key-llm-$a.txt" "$STATE_DIR/otel-$a.token"
done
gone() { for a in "$CARE_AGENT" "$CARE_INTERNAL_AGENT"; do ! amp_ok "$(agent_p "$a")" || return 1; done; }
wait_until "agents removed" 600 5 gone
step "MCP proxy (its scopes go with it)"
if amp_ok "/mcp-proxies/$MCP_PROXY_ID"; then amp_api DELETE "/mcp-proxies/$MCP_PROXY_ID" >/dev/null; ok "$MCP_PROXY_ID deleted"; else ok "no $MCP_PROXY_ID"; fi
step "Roles and scopes"
for r in "$MCP_PROXY_ID-reader" "$MCP_PROXY_ID-operator"; do
  rid="$(amp_api GET "/environments/$AMP_ENV_NAME/agent-identities/roles" 2>/dev/null | jq -r --arg n "$r" '[.. | objects | select(.name? == $n and .id?)] | .[0].id // empty')"
  if [ -n "$rid" ]; then amp_api DELETE "/environments/$AMP_ENV_NAME/agent-identities/roles/$rid" >/dev/null && ok "role $r deleted"; else ok "no role $r"; fi
done
step "LLM provider"
if amp_ok "/llm-providers/$LLM_PROVIDER_ID"; then amp_api DELETE "/llm-providers/$(provider_uuid "$LLM_PROVIDER_ID")" >/dev/null; ok "$LLM_PROVIDER_ID deleted"; else ok "no $LLM_PROVIDER_ID"; fi
step "Custom evaluators"
jq -r '.[].identifier' "$EX_DIR/evaluators/registry.json" | while read -r id; do
  if amp_ok "/evaluators/custom/$id"; then amp_api DELETE "/evaluators/custom/$id" >/dev/null && ok "$id deleted"; else ok "no $id"; fi
done
if [ "$REMOVE_PROJECT" = true ] && amp_ok "$(proj)"; then
  step "Project"; amp_api DELETE "$(proj)" >/dev/null; project_gone() { ! amp_ok "$(proj)"; }; wait_until "project removed" 600 5 project_gone
fi
rm -rf "$STATE_DIR/careagents.env" "$STATE_DIR/llm-mode" "$STATE_DIR/cookies.txt"
if [ "$HEALTHCLAW_LOCAL" = true ] && [ "$KEEP_HEALTHCLAW" != true ]; then "$EX_DIR/00-healthclaw.sh" down; fi
