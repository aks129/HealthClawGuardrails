#!/usr/bin/env bash
# 01-login-project.sh - log amctl in and create the project that owns the agents.
# Idempotent: an existing project is left alone.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
need curl jq

step "Agent Manager at $AMP_API_URL"
curl -fsS --max-time 10 "$AMP_API_URL/.well-known/oauth-protected-resource" >/dev/null \
  || die "no OAuth discovery document at $AMP_API_URL; is Agent Manager running?"
ok "reachable"

step "amctl login ($AMP_LOGIN_MODE)"
[ -n "$AMCTL_BIN" ] || die "amctl not found: put it on PATH or set AMCTL_BIN"
case "$AMP_LOGIN_MODE" in
  headless)
    : "${AMP_CLIENT_ID:=amp-api-client}"
    if [ -z "${AMP_CLIENT_SECRET:-}" ] && command -v kubectl >/dev/null 2>&1; then
      # The dev stack generates the API client's secret per install and keeps it in the cluster.
      AMP_CLIENT_SECRET="$(kubectl get secret amp-platform-oauth -n "${THUNDER_NS:-amp-thunder}" \
        -o 'jsonpath={.data.AMP_API_CLIENT_SECRET}' 2>/dev/null | openssl base64 -d -A 2>/dev/null || true)"
      [ -z "$AMP_CLIENT_SECRET" ] || ok "client secret read from the cluster (secret amp-platform-oauth)"
    fi
    [ -n "${AMP_CLIENT_SECRET:-}" ] || die "headless login needs AMP_CLIENT_SECRET (on the dev stack it is read from the cluster with kubectl)"
    "$AMCTL_BIN" login --url "$AMP_API_URL" --name "$AMP_INSTANCE" --client-id "$AMP_CLIENT_ID" --client-secret "$AMP_CLIENT_SECRET" ;;
  browser) "$AMCTL_BIN" login --url "$AMP_API_URL" --name "$AMP_INSTANCE" ;;
  *) die "AMP_LOGIN_MODE must be headless or browser" ;;
esac
"$AMCTL_BIN" context org use "$AMP_ORG" >/dev/null || warn "could not select org $AMP_ORG; every command passes --org anyway"

step "Project '$AMP_PROJECT'"
if amp_ok "$(proj)"; then ok "exists"; else
  amc project create "$AMP_PROJECT" --display-name "HealthClaw governed agents" \
      --description "CareAgents and HealthClaw MCP under Agent Manager"
  ok "created"
fi

step "Environment and gateway"
[ -n "$(env_uuid)" ] || die "environment '$AMP_ENV_NAME' not found"
ok "environment $AMP_ENV_NAME"
read -r GW_UUID GW_NAME < <(egress_gateway)
{ [ -n "${GW_NAME:-}" ] && [ "$GW_NAME" != null ]; } || die "no gateway of type EGRESS or BOTH; LLM and MCP proxies need one"
ok "gateway $GW_NAME"
