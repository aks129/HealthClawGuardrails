#!/usr/bin/env bash
# 00-healthclaw.sh - run HealthClaw and its MCP server from this checkout, with the demo tenant seeded.
#
#   ./00-healthclaw.sh          build, start and wait until both answer
#   ./00-healthclaw.sh down     stop them and remove their data
#
# Secrets are generated once into .state/healthclaw.env (0600) and never printed. The later scripts read
# HEALTHCLAW_MINT_SECRET and HEALTHCLAW_MCP_TOKEN from there, so nothing has to be copied by hand.
# HealthClaw answers on 127.0.0.1:${HEALTHCLAW_PORT} (default 5050), the MCP server on 127.0.0.1:${MCP_PORT} (3001).
# With AMP_LOCAL_K3D=true HealthClaw is also published on the k3d bridge, for the internal agent (06).
# To use a HealthClaw you already run instead, skip this script and set HEALTHCLAW_BASE, HEALTHCLAW_MINT_SECRET
# and HEALTHCLAW_MCP_TOKEN in .env.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
need docker openssl curl
export HEALTHCLAW_PORT MCP_PORT
ENVF="$STATE_DIR/healthclaw.env"
# -p: lib.sh exports COMPOSE_PROJECT_NAME for CareAgents, which would override this stack's own name.
COMPOSE=(docker compose -p healthclaw-amp -f "$EX_DIR/healthclaw/docker-compose.yml")
if [ "$AMP_LOCAL_K3D" = true ]; then
  K3D_GATEWAY_IP="$(docker network inspect "$K3D_NETWORK" -f '{{(index .IPAM.Config 0).Gateway}}' 2>/dev/null)" \
    || die "k3d network $K3D_NETWORK not found: is Agent Manager's dev stack running?"
  export K3D_GATEWAY_IP
  COMPOSE+=(-f "$EX_DIR/healthclaw/docker-compose.k3d.yml")
fi

if [ "${1:-}" = down ]; then
  step "Stop HealthClaw and remove its data"
  [ -f "$ENVF" ] || : >"$ENVF"
  "${COMPOSE[@]}" down -v 2>&1 | grep -vE '^ *(Container|Network|Volume) ' || true
  rm -f "$STATE_DIR/healthclaw-local"
  ok "stopped"
  exit 0
fi

step "Secrets (.state/healthclaw.env, 0600)"
if [ -s "$ENVF" ]; then ok "kept"; else
  (umask 077; for k in STEP_UP_SECRET INTERNAL_TOKEN_MINT_SECRET AGENT_RUN_RECONCILE_SECRET OAUTH_SECRET MCP_AUTH_TOKEN; do
     printf '%s=%s\n' "$k" "$(openssl rand -hex 32)"; done >"$ENVF")
  ok "generated"
fi

step "Build and start HealthClaw, its MCP server, redis, and the migrate and seed one-shots"
"${COMPOSE[@]}" up -d --build 2>&1 | grep -vE '^ *(Container|Network|Volume|Image|#[0-9]+) |^ *$' || true
hc_up()  { curl -fs --max-time 3 "http://127.0.0.1:${HEALTHCLAW_PORT}/r6/fhir/health" -o /dev/null; }
mcp_up() { curl -fs --max-time 3 "http://127.0.0.1:${MCP_PORT}/health" -o /dev/null; }
wait_until "HealthClaw /r6/fhir/health is 200" 240 3 hc_up
wait_until "MCP server /health is 200" 120 3 mcp_up
code="$(curl -s -o /dev/null -w '%{http_code}' -X POST "http://127.0.0.1:${MCP_PORT}/mcp" -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}')"
[ "$code" = 401 ] && ok "the MCP server refuses a caller without its bearer (401)" || die "MCP without a bearer answered $code, expected 401"
touch "$STATE_DIR/healthclaw-local"

info "HealthClaw: http://127.0.0.1:${HEALTHCLAW_PORT}  MCP: http://127.0.0.1:${MCP_PORT}/mcp  (loopback only)"
info "Next: edge/tunnel-up.sh, then ./01-login-project.sh"
