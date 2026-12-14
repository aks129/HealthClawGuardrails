#!/usr/bin/env bash
# 02-llm-provider.sh - the LLM provider CareAgents' model traffic goes through.
#
# The provider holds the real Anthropic key (or points at the bundled mock model when there is none) and is
# deployed on the gateway. CareAgents gets only the gateway URL and a gateway key: the Anthropic SDK sends the
# key as `x-api-key`, which is the header this provider is gated on, so CareAgents needs no code change.
#
#   ANTHROPIC_API_KEY set   -> upstream https://api.anthropic.com
#   not set                 -> upstream is the canned model (mock-llm/): through edge/'s tunnel on the k3d dev stack,
#                              whose managed gateway reaches model upstreams on public addresses
# Changing mode later deletes and recreates the provider (amctl has no provider update), which invalidates
# its gateway keys; 05 mints a new one.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
need jq
MOCK_PORT="${MOCK_PORT:-18098}"
read -r GW_UUID GW_NAME < <(egress_gateway)
KEY="$(secret ANTHROPIC_API_KEY)"
if [ -n "$KEY" ]; then WANT_UP="https://api.anthropic.com"; MODE=real
elif [ -s "$STATE_DIR/tunnel_url" ] && [ -s "$STATE_DIR/edge.key" ]; then
  WANT_UP="$(cat "$STATE_DIR/tunnel_url")/mock-llm"; MODE=mock; MOCK_KEY="$(cat "$STATE_DIR/edge.key")"
elif [ "$AMP_LOCAL_K3D" = true ]; then
  die "no ANTHROPIC_API_KEY: run edge/tunnel-up.sh first, so the gateway reaches the canned model on a public address"
else WANT_UP="http://${MOCK_UPSTREAM_HOST:-host.docker.internal}:${MOCK_PORT}"; MODE=mock; MOCK_KEY=mock-not-a-secret; fi

step "Provider '$LLM_PROVIDER_ID' -> $WANT_UP ($MODE)"
if amp_ok "/llm-providers/$LLM_PROVIDER_ID"; then
  have="$(amp_api GET "/llm-providers/$LLM_PROVIDER_ID" | jq -r '.upstream.main.url // ""')"
  if [ "${have%/}" != "$WANT_UP" ]; then
    info "provider points at $have; recreating for $WANT_UP"
    amc agent llm unset "$CARE_AGENT" --project "$AMP_PROJECT" --name llm --yes >/dev/null 2>&1 || true
    amc llm-provider delete "$LLM_PROVIDER_ID" --yes >/dev/null
    rm -f "$STATE_DIR/key-llm-$CARE_AGENT.txt"
  fi
fi
if amp_ok "/llm-providers/$LLM_PROVIDER_ID"; then ok "exists"; else
  if [ "$MODE" = real ]; then
    # no --upstream-url: the anthropic template defaults to https://api.anthropic.com
    printf '%s' "$KEY" | amc llm-provider create "$LLM_PROVIDER_ID" --display-name "CareAgents LLM (Claude)" \
      --template anthropic --api-key-stdin --context "$LLM_PROVIDER_CONTEXT" --gateways "$GW_NAME" --access-mode allow_all >/dev/null
  else
    printf '%s' "$MOCK_KEY" | amc llm-provider create "$LLM_PROVIDER_ID" --display-name "CareAgents LLM (mock model)" \
      --template anthropic --api-key-stdin --upstream-url "$WANT_UP" --context "$LLM_PROVIDER_CONTEXT" \
      --gateways "$GW_NAME" --access-mode allow_all >/dev/null
  fi
  ok "created"
fi
unset KEY MOCK_KEY

step "Gate the provider on x-api-key (what the Anthropic SDK sends)"
# PUT replaces the whole provider, so the policies already on it are sent back (re-running this after 03 keeps them).
CUR="$(amp_api GET "/llm-providers/$LLM_PROVIDER_ID")"
jq -nc --arg g "$GW_UUID" --argjson p "$(jq -c '.policies // []' <<<"$CUR")" \
  '{policies:$p, security:{enabled:true,apiKey:{enabled:true,key:"x-api-key",in:"header"}}, gateways:[$g]}' \
  | amp_api PUT "/llm-providers/$(provider_uuid "$LLM_PROVIDER_ID")" - | jq -c '{id, status, security, policies:[.policies[]?.name]}'
echo "$MODE" >"$STATE_DIR/llm-mode"
