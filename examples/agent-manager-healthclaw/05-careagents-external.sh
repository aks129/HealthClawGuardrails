#!/usr/bin/env bash
# 05-careagents-external.sh - run CareAgents as an EXTERNAL agent of Agent Manager, with no change to its code.
#
# External means you run the process and Agent Manager governs and observes it:
#   * model traffic: ANTHROPIC_BASE_URL is the gateway provider's URL and ANTHROPIC_API_KEY is a gateway key
#     (02, 03 must have run). The Anthropic SDK sends the key as `x-api-key`, which the provider is gated on.
#   * traces: the image overlay (careagents/Dockerfile.amp) adds the amp-instrumentation package and its PYTHONPATH
#     entry, which is what `amp-instrument` sets. One container runs web and worker (CARE_ROLE=all), so one trace
#     follows a turn.
#   * identity: the agent is registered in the project; it has an OTel token and a gateway key of its own.
# Idempotent. Secrets go only to .state/careagents.env (0600).
#
# HealthClaw: the one 00-healthclaw.sh started (joined by network), or yours at HEALTHCLAW_BASE with
# HEALTHCLAW_MINT_SECRET (its INTERNAL_TOKEN_MINT_SECRET).
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
need docker jq curl
[ -n "$(secret HEALTHCLAW_MINT_SECRET)" ] || die "run ./00-healthclaw.sh, or set HEALTHCLAW_MINT_SECRET (HealthClaw's INTERNAL_TOKEN_MINT_SECRET)"
amp_ok "/llm-providers/$LLM_PROVIDER_ID" || die "provider $LLM_PROVIDER_ID is missing: run 02-llm-provider.sh and 03-guardrails.sh"
MODE="$(cat "$STATE_DIR/llm-mode" 2>/dev/null || echo real)"
export MOCK_PORT="${MOCK_PORT:-18098}"
COMPOSE=(docker compose -f "$EX_DIR/careagents/docker-compose.yml")

step "Image: deploy/careagents/Dockerfile unchanged, then the amp-instrumentation overlay"
SHA="$(git -C "$REPO_ROOT" rev-parse --short=7 HEAD 2>/dev/null || echo local)"
docker build -q -f "$REPO_ROOT/deploy/careagents/Dockerfile" -t "careagents-upstream:$SHA" "$REPO_ROOT" >/dev/null
docker build -q -f "$EX_DIR/careagents/Dockerfile.amp" --build-arg "UPSTREAM=careagents-upstream:$SHA" -t "careagents-amp:$SHA" "$EX_DIR/careagents" >/dev/null
export CARE_IMAGE="careagents-amp:$SHA"
ok "$CARE_IMAGE"

step "Register external agent '$CARE_AGENT' in project $AMP_PROJECT"
tf="$STATE_DIR/otel-$CARE_AGENT.token"
if amp_ok "$(agent_p "$CARE_AGENT")"; then ok "already registered"; else
  out="$(amcj agent create "$CARE_AGENT" --project "$AMP_PROJECT" --display-name "CareAgents" \
      --description "CareAgents from this repository, external, model traffic through the AI gateway" --provisioning external)" \
    || die "agent create failed: $out"
  (umask 077; jq -r '.data.token' <<<"$out" >"$tf"); ok "registered"
fi
[ -s "$tf" ] || (umask 077; echo '{"expiresIn":"8760h"}' | amp_api POST "$(agent_p "$CARE_AGENT")/token?environment=${AMP_ENV_NAME}" - | jq -r '.token' >"$tf")
amc agent llm set "$CARE_AGENT" --project "$AMP_PROJECT" --name llm --env "$AMP_ENV_NAME" --provider "$LLM_PROVIDER_ID" \
    --url-env ANTHROPIC_BASE_URL --apikey-env ANTHROPIC_API_KEY >/dev/null && ok "provider $LLM_PROVIDER_ID bound to the agent"
GWKEY="$(llm_key "$LLM_PROVIDER_ID" "$CARE_AGENT")" || die "could not create a gateway key"

step "Gateway address as the container sees it"
GATEWAY_URL="$(gateway_base)"
GATEWAY_HOST="$(printf '%s' "$GATEWAY_URL" | sed -E 's#^[a-z]+://##; s#[:/].*$##')"
COMPOSE_FILES=(-f "$EX_DIR/careagents/docker-compose.yml")
[ "$HEALTHCLAW_LOCAL" != true ] || COMPOSE_FILES+=(-f "$EX_DIR/careagents/docker-compose.healthclaw.yml")
if [ "$AMP_LOCAL_K3D" = true ]; then
  K3D_GATEWAY_IP="$(docker network inspect "$K3D_NETWORK" -f '{{(index .IPAM.Config 0).Gateway}}')"
  K3D_LB_IP="$(docker inspect "${K3D_NETWORK}-serverlb" -f '{{(index .NetworkSettings.Networks "'"$K3D_NETWORK"'").IPAddress}}')"
  export K3D_GATEWAY_IP K3D_LB_IP GATEWAY_HOST K3D_NETWORK
  COMPOSE_FILES+=(-f "$EX_DIR/careagents/docker-compose.k3d.yml")
  ok "k3d: $GATEWAY_HOST -> $K3D_LB_IP on network $K3D_NETWORK"
else ok "$GATEWAY_URL"; fi
export AMP_OTEL_ENDPOINT="${AMP_OTEL_ENDPOINT:-${GATEWAY_URL}/otel}"

step "Environment for the container (.state/careagents.env, 0600)"
prev_key=""; [ ! -f "$STATE_DIR/careagents.env" ] || prev_key="$(grep -E '^SECRET_KEY=' "$STATE_DIR/careagents.env" | cut -d= -f2- || true)"
(umask 077; {
  echo "ANTHROPIC_API_KEY=$GWKEY"
  echo "ANTHROPIC_BASE_URL=${GATEWAY_URL}${LLM_PROVIDER_CONTEXT}"
  echo "HEALTHCLAW_MINT_SECRET=$(secret HEALTHCLAW_MINT_SECRET)"
  echo "AMP_AGENT_API_KEY=$(cat "$tf")"
  echo "SECRET_KEY=${prev_key:-$(openssl rand -hex 24)}"
} >"$STATE_DIR/careagents.env.new"; mv "$STATE_DIR/careagents.env.new" "$STATE_DIR/careagents.env")
unset GWKEY
ok "ANTHROPIC_BASE_URL=${GATEWAY_URL}${LLM_PROVIDER_CONTEXT}; keys stored, not shown"

step "Start CareAgents (web + worker in one container, instrumented)"
# The canned model runs in the 00-healthclaw.sh stack when that is used; otherwise here.
profile=(); [ "$MODE" != mock ] || [ "$HEALTHCLAW_LOCAL" = true ] || profile=(--profile mock)
docker compose "${COMPOSE_FILES[@]}" ${profile[@]+"${profile[@]}"} up -d 2>&1 | grep -vE '^ *(Container|Network|Volume) ' || true
healthy() { curl -fs --max-time 3 "http://127.0.0.1:${CARE_HOST_PORT}/healthz" -o /dev/null; }
wait_until "CareAgents /healthz is 200 (web up and HealthClaw sees the worker)" 150 3 healthy
info "web: http://127.0.0.1:${CARE_HOST_PORT} (loopback only). Next: ./04-mcp-proxy.sh"
