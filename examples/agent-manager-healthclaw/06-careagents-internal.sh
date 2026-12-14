#!/usr/bin/env bash
# 06-careagents-internal.sh - let Agent Manager BUILD and RUN CareAgents from GitHub (an internal agent).
#
#   ./06-careagents-internal.sh --check    render the manifest and check it locally; sends nothing
#   ./06-careagents-internal.sh            create the agent, wait for the build, raise resources, deploy
#
# The platform builds only from github.com (a private or local git URL is refused), so the repository and branch
# must be pushed: set AGENT_REPO_URL and AGENT_REPO_BRANCH (default: https://github.com/aks129/HealthClawGuardrails,
# main). The branch must contain careagents/supervisor.py (CARE_ROLE=all) and, under
# examples/agent-manager-healthclaw/careagents/, Dockerfile.platform and openapi.yaml.
# HEALTHCLAW_BASE_FOR_PLATFORM is HealthClaw as the cluster pod reaches it: a URL the pod can resolve, not localhost.
# 02 and 03 must have run (the provider and its guardrails).
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
need jq envsubst uv
: "${CARE_INTERNAL_AGENT:=careagents-internal}" "${AGENT_REPO_URL:=https://github.com/aks129/HealthClawGuardrails}" "${AGENT_REPO_BRANCH:=main}"
: "${CARE_PUBLIC_ORIGIN:=http://localhost:8600}" "${CARE_RP_ID:=localhost}"
CHECK=false; [ "${1:-}" != --check ] || CHECK=true
HEALTHCLAW_BASE_FOR_PLATFORM="${HEALTHCLAW_BASE_FOR_PLATFORM:-}"
# HealthClaw from 00-healthclaw.sh on the k3d dev stack is published on the k3d bridge for the pod.
if [ -z "$HEALTHCLAW_BASE_FOR_PLATFORM" ] && [ "$HEALTHCLAW_LOCAL" = true ] && [ "$AMP_LOCAL_K3D" = true ]; then
  HEALTHCLAW_BASE_FOR_PLATFORM="http://host.k3d.internal:${HEALTHCLAW_PORT}"
fi
[ -n "$HEALTHCLAW_BASE_FOR_PLATFORM" ] || die "set HEALTHCLAW_BASE_FOR_PLATFORM to a HealthClaw URL the cluster can reach"
case "$AGENT_REPO_URL" in https://github.com/*) ;; *) die "AGENT_REPO_URL must be an https://github.com/ URL: the platform builds internal agents only from GitHub";; esac
[ -n "$(secret HEALTHCLAW_MINT_SECRET)" ] || die "set HEALTHCLAW_MINT_SECRET"
amp_ok "/llm-providers/$LLM_PROVIDER_ID" || die "provider $LLM_PROVIDER_ID is missing: run 02-llm-provider.sh and 03-guardrails.sh"
export CARE_INTERNAL_AGENT AGENT_REPO_URL AGENT_REPO_BRANCH HEALTHCLAW_BASE_FOR_PLATFORM CARE_MODEL LLM_PROVIDER_ID CARE_PUBLIC_ORIGIN CARE_RP_ID
export HEALTHCLAW_MINT_SECRET CARE_SECRET_KEY; CARE_SECRET_KEY="$(openssl rand -hex 24)"

MANIFEST="$STATE_DIR/careagents.agent.rendered.yaml"
trap 'rm -f "$MANIFEST"' EXIT
(umask 077; render "$EX_DIR/careagents/careagents.agent.yaml" >"$MANIFEST")

step "Manifest for '$CARE_INTERNAL_AGENT' from $AGENT_REPO_URL @ $AGENT_REPO_BRANCH (build type docker)"
# Local checks of what the API would refuse, plus that the files the manifest points at exist in this checkout.
uv run --quiet --no-project --with pyyaml python "$EX_DIR/careagents/check_manifest.py" "$MANIFEST" "$REPO_ROOT" || die "manifest check failed (above)"
ok "manifest passes the local checks"
if [ "$CHECK" = true ]; then
  info "--check stops here: nothing was sent to Agent Manager"
  exit 0
fi

step "Create the agent from the manifest"
if amp_ok "$(agent_p "$CARE_INTERNAL_AGENT")"; then ok "agent exists"; else
  amc agent create -f "$MANIFEST" --project "$AMP_PROJECT"
  ok "created; the platform is cloning the repository and building"
fi
rm -f "$MANIFEST"

step "Platform build (careagents/Dockerfile.platform: the upstream Dockerfile plus a non-root USER)"
latest_build() { amp_api GET "$(agent_p "$CARE_INTERNAL_AGENT")/builds" 2>/dev/null | jq -c '(.builds // []) | sort_by(.startedAt) | last // {}'; }
build_done() {
  case "$(latest_build | jq -r '.status // "none"')" in
    Succeeded|Completed) return 0;;
    Failed) amc agent build logs "$CARE_INTERNAL_AGENT" --project "$AMP_PROJECT" 2>/dev/null | tail -40 || true; die "build failed";;
    *) return 1;;
  esac
}
wait_until "build of $CARE_INTERNAL_AGENT" "${BUILD_TIMEOUT_S:-1800}" 15 build_done

step "Resources: the platform default (100m CPU, 256Mi) is too small for a Python agent running two processes"
# Set per environment through the REST API; the manifest and amctl have no field for it. 500m is the CPU ceiling.
# Sized for two processes in one pod; watch `amctl agent metrics` and adjust.
jq -nc '{replicas:1, resources:{requests:{cpu:"250m",memory:"768Mi"}, limits:{cpu:"500m",memory:"1Gi"}}, autoScaling:{enabled:false}}' \
  | amp_api PUT "$(agent_p "$CARE_INTERNAL_AGENT")/resource-configs?environment=$AMP_ENV_NAME" - | jq -c '.resources'

step "Deploy"
amc agent deploy "$CARE_INTERNAL_AGENT" --project "$AMP_PROJECT" --yes
active() { [ "$(amcj agent status "$CARE_INTERNAL_AGENT" --project "$AMP_PROJECT" --env "$AMP_ENV_NAME" 2>/dev/null | jq -r '.data.environments[0].status // "unknown"')" = active ]; }
wait_until "$CARE_INTERNAL_AGENT active" "${DEPLOY_TIMEOUT_S:-900}" 10 active
amc agent llm list "$CARE_INTERNAL_AGENT" --project "$AMP_PROJECT" || true
info "Sign-in codes are logged in development mode: amctl agent logs $CARE_INTERNAL_AGENT --project $AMP_PROJECT"
info "The agent endpoint serves API calls with the agent's API key; for the web UI use external mode (05)."
