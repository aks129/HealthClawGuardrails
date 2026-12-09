#!/usr/bin/env bash
# lib.sh - helpers shared by the numbered scripts. Source it; do not run it.
#
# Configuration order: shell environment, then .env, then the defaults below.
# Secrets are read from the environment or .env, piped to amctl on stdin and
# never printed. JSON bodies that hold a secret are built in shell variables
# and piped into `amctl api --input -`; they are not written to disk.

EX_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "$EX_DIR/../.." && pwd)"
STATE_DIR="$EX_DIR/.state"
mkdir -p "$STATE_DIR"; chmod 700 "$STATE_DIR"
EVIDENCE_DIR="${EVIDENCE_DIR:-$STATE_DIR/evidence}"; mkdir -p "$EVIDENCE_DIR"

if [ -t 1 ]; then _B=$'\033[1;34m'; _G=$'\033[1;32m'; _Y=$'\033[1;33m'; _R=$'\033[1;31m'; _N=$'\033[0m'; else _B=; _G=; _Y=; _R=; _N=; fi
step() { printf '\n%s==> %s%s\n' "$_B" "$*" "$_N"; }
info() { printf '    %s\n' "$*"; }
ok()   { printf '    %sOK%s   %s\n' "$_G" "$_N" "$*"; }
warn() { printf '    %sWARN%s %s\n' "$_Y" "$_N" "$*" >&2; }
die()  { printf '    %sFAIL%s %s\n' "$_R" "$_N" "$*" >&2; exit 1; }
need() { for c in "$@"; do command -v "$c" >/dev/null 2>&1 || die "missing required command: $c"; done; }

# .env is parsed, not sourced: KEY=value lines only, and the shell's own value wins.
if [ -f "$EX_DIR/.env" ]; then
  while IFS= read -r line || [ -n "$line" ]; do
    case "$line" in ''|'#'*) continue;; esac
    k="${line%%=*}"; v="${line#*=}"
    v="${v%%[[:space:]]#*}"; v="${v%"${v##*[![:space:]]}"}"; v="${v#\"}"; v="${v%\"}"
    case "$k" in *[!A-Za-z0-9_]*|'') continue;; esac
    [ -z "${!k+x}" ] && export "$k=$v"
  done <"$EX_DIR/.env"
fi
: "${AMP_API_URL:=http://localhost:9000}" "${AMP_ORG:=default}" "${AMP_PROJECT:=healthclaw-governed}" "${AMP_ENV_NAME:=default}"
: "${AMP_LOGIN_MODE:=browser}" "${AMP_INSTANCE:=healthclaw-example}"
: "${CARE_AGENT:=careagents}" "${CARE_HOST_PORT:=8600}" "${CARE_MODEL:=claude-haiku-5-5}"
: "${LLM_PROVIDER_ID:=careagents-llm}" "${LLM_PROVIDER_CONTEXT:=/careagents-anthropic}"
: "${HEALTHCLAW_PORT:=5050}" "${MCP_PORT:=3001}"
: "${HEALTHCLAW_BASE:=http://host.docker.internal:${HEALTHCLAW_PORT}}" "${HEALTHCLAW_TENANT:=desktop-demo}"
# HealthClaw from 00-healthclaw.sh: its generated secrets fill what .env and the shell leave empty.
HEALTHCLAW_LOCAL=false; [ ! -f "$STATE_DIR/healthclaw-local" ] || HEALTHCLAW_LOCAL=true
_state_val() { [ -f "$STATE_DIR/$1" ] || return 0; sed -n "s/^$2=//p" "$STATE_DIR/$1" | head -1; }
[ -n "${HEALTHCLAW_MINT_SECRET:-}" ] || HEALTHCLAW_MINT_SECRET="$(_state_val healthclaw.env INTERNAL_TOKEN_MINT_SECRET)"
[ -n "${HEALTHCLAW_MCP_TOKEN:-}" ] || HEALTHCLAW_MCP_TOKEN="$(_state_val healthclaw.env MCP_AUTH_TOKEN)"
# The MCP upstream that edge/tunnel-up.sh opened, unless one is set.
if [ -z "${HEALTHCLAW_MCP_PUBLIC_URL:-}" ] && [ -s "$STATE_DIR/mcp-upstream.env" ]; then
  HEALTHCLAW_MCP_PUBLIC_URL="$(_state_val mcp-upstream.env HEALTHCLAW_MCP_PUBLIC_URL)"
  MCP_UPSTREAM_AUTH_HEADER="$(_state_val mcp-upstream.env MCP_UPSTREAM_AUTH_HEADER)"
  MCP_UPSTREAM_AUTH_VALUE="$(_state_val mcp-upstream.env MCP_UPSTREAM_AUTH_VALUE)"
  export MCP_UPSTREAM_AUTH_HEADER MCP_UPSTREAM_AUTH_VALUE
fi
export HEALTHCLAW_MINT_SECRET HEALTHCLAW_MCP_TOKEN HEALTHCLAW_MCP_PUBLIC_URL HEALTHCLAW_LOCAL
: "${MCP_PROXY_ID:=healthclaw-mcp}" "${MCP_RATE_LIMIT_PER_MIN:=60}" "${MCP_SPEC_VERSION:=2025-06-18}"
: "${COMPOSE_PROJECT_NAME:=careagents-amp}" "${AMP_LOCAL_K3D:=false}" "${K3D_NETWORK:=k3d-openchoreo-local-setup}"
: "${MAX_REQUEST_BYTES:=400000}" "${MAX_RESPONSE_BYTES:=8000}"
[ "$AMP_LOCAL_K3D" != true ] || : "${MOCK_UPSTREAM_HOST:=host.k3d.internal}"
export MOCK_UPSTREAM_HOST
export AMP_API_URL AMP_ORG AMP_PROJECT AMP_ENV_NAME COMPOSE_PROJECT_NAME

AMCTL_BIN="${AMCTL_BIN:-$(command -v amctl || true)}"

# secret NAME -> the value of $NAME. Never logs it.
secret() { printf '%s' "${!1:-}"; }

# ----------------------------------------------------------------------- amctl and REST
amc()  { [ -n "$AMCTL_BIN" ] || die "amctl not found: put it on PATH or set AMCTL_BIN"; "$AMCTL_BIN" --org "$AMP_ORG" "$@"; }
amcj() { amc --json "$@"; }

# amp_api METHOD PATH [-]   PATH is relative to /orgs/$AMP_ORG; "-" as the third
# argument sends stdin as the JSON body. A non-2xx prints the server's error.
amp_api() {
  local method="$1" path="$2" body="${3:-}" out rc=0 errf="$STATE_DIR/.amp_api.err" payload=""
  [ "$body" != "-" ] || payload="$(cat)"
  if [ "$body" = "-" ]; then
    out="$(printf '%s' "$payload" | amc api -X "$method" "/orgs/${AMP_ORG}${path}" --input - 2>"$errf")" || rc=$?
  else
    out="$(amc api -X "$method" "/orgs/${AMP_ORG}${path}" 2>"$errf")" || rc=$?
  fi
  if [ "$rc" != 0 ]; then
    printf '    amp_api %s %s -> %s %s\n' "$method" "$path" "$(tr '\n' ' ' <"$errf" | head -c 200)" "$(printf '%s' "$out" | tr '\n' ' ' | head -c 600)" >&2
    return "$rc"
  fi
  printf '%s\n' "$out"
}
amp_ok()  { amp_api GET "$1" >/dev/null 2>&1; }
proj()    { printf '/projects/%s' "$AMP_PROJECT"; }
agent_p() { printf '/projects/%s/agents/%s' "$AMP_PROJECT" "$1"; }

# amp_upsert LABEL GET_PATH POST_PATH PUT_PATH BODY   create when absent, else replace.
amp_upsert() {
  local label="$1" getp="$2" postp="$3" putp="$4" body="$5"
  if amp_ok "$getp"; then printf '%s' "$body" | amp_api PUT "$putp" - >/dev/null && ok "updated $label"
  else printf '%s' "$body" | amp_api POST "$postp" - >/dev/null && ok "created $label"; fi
}

# render FILE -> stdout. Substitutes only the ${VARS} the file names, so JSONPaths
# ($.system) and regexes pass through. An unset variable is an error.
render() {
  local file="$1" vars v fmt=""
  vars="$(grep -oE '\$\{[A-Za-z_][A-Za-z0-9_]*\}' "$file" | sort -u | tr -d '${}' || true)"
  for v in $vars; do [ -n "${!v+x}" ] || die "template $(basename "$file"): \${$v} is not set"; fmt="$fmt\${$v} "; done
  if [ -z "$fmt" ]; then cat "$file"; else envsubst "$fmt" <"$file"; fi
}

wait_until() { # "what" TIMEOUT_S INTERVAL_S cmd...
  local what="$1" timeout="$2" every="$3"; shift 3; local t0; t0=$(date +%s)
  info "waiting for: $what (up to ${timeout}s)"
  while ! "$@"; do [ $(( $(date +%s) - t0 )) -lt "$timeout" ] || die "timed out waiting for: $what"; sleep "$every"; done
  ok "$what"
}

# ----------------------------------------------------------------------- lookups
env_uuid() { amp_api GET /environments | jq -r --arg n "${1:-$AMP_ENV_NAME}" '(if type=="array" then . else (.environments // .items // []) end)[] | select(.name==$n) | (.uuid // .id)' | head -1; }
provider_uuid() { amp_api GET "/llm-providers/$1" | jq -r '.uuid'; }
# egress_gateway -> "uuid name" of the first gateway that can host LLM and MCP proxies
egress_gateway() { amp_api GET /gateways | jq -r --arg want "${AMP_EGRESS_GATEWAY:-}" '[.gateways[] | select(.gatewayType=="EGRESS" or .gatewayType=="BOTH") | select($want=="" or .name==$want)] | .[0] | "\(.uuid) \(.name)"'; }
gateway_base() { [ -z "${GATEWAY_URL:-}" ] || { printf '%s' "$GATEWAY_URL"; return; }; amp_api GET /gateways | jq -r '[.gateways[]|select(.gatewayType=="EGRESS" or .gatewayType=="BOTH")][0].vhost'; }
# the policy catalogue is what the live gateway reports; versions are read from it, not guessed
_policy_version() { # llm|mcp NAME
  local path; case "$1" in llm) path=/llm-providers/policies;; mcp) path=/mcp-proxies/policies;; esac
  local v; v="$(amp_api GET "$path" | jq -r --arg n "$2" '[.list[]? | select(.name==$n) | .version] | sort | last // empty')"
  [ -n "$v" ] || die "policy '$2' is not reported by an active gateway; is it up?"
  printf '%s' "$v"
}
llm_policy_version() { _policy_version llm "$1"; }
mcp_policy_version() { _policy_version mcp "$1"; }

# llm_key PROVIDER NAME -> a gateway API key for the provider, cached 0600 in .state
llm_key() {
  local p="$1" n="$2" f="$STATE_DIR/key-llm-$2.txt" u r
  [ ! -s "$f" ] || { cat "$f"; return; }
  u="$(provider_uuid "$p")"
  amp_api DELETE "/llm-providers/$u/api-keys/$n" >/dev/null 2>&1 || true
  r="$(jq -nc --arg n "$n" '{name:$n,displayName:$n}' | amp_api POST "/llm-providers/$u/api-keys" - | jq -r '.apiKey // empty')"
  [ -n "$r" ] || return 1
  (umask 077; printf '%s' "$r" >"$f"); printf '%s' "$r"
}

# redact: strip anything key-like from text that goes into evidence files
redact() { sed -E 's/(X-API-Key: |x-api-key: |Bearer |apiKey":")[A-Za-z0-9._~+\/=-]{12,}/\1***REDACTED***/g; s/(ANTHROPIC_API_KEY=|apikey=)[^ ]+/\1***REDACTED***/g'; }
