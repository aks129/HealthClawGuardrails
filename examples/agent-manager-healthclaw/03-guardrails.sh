#!/usr/bin/env bash
# 03-guardrails.sh - guardrails on the CareAgents LLM provider (the gateway applies them to every model call).
#
# Policy set: a baseline (mask email/phone/SSN/MRN/DOB, block prompt-injection and "sell/market to patients"
# requests, block record identifiers in replies, cap sizes) plus CARE-1..3 from rules.sh. All of it is set with
# one PUT of the provider's full policy list, so re-running replaces the list rather than adding to it.
#
# Anthropic-shaped traffic needs three adjustments, each found live against Agent Manager's gateway:
#  * The regex and length guardrails read a JSONPath and fail closed (HTTP 422) on a value that is a list. In the
#    Messages API a tool result and a block-list user turn are lists, so every path is "" (whole body).
#  * The whole body also holds CareAgents' own system prompt and the stored history. The injection regex is
#    therefore anchored to the person's typed text when it is the last message: "role":"user","content":"...".
#  * prompt-decorator takes the policy text into the top-level `system` string ($.system).
# A block answers 422 GUARDRAIL_INTERVENED; CareAgents turns it into its "a safety rule stopped this answer" turn
# (careagents/llm.py).
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
need jq envsubst
amp_ok "/llm-providers/$LLM_PROVIDER_ID" || die "provider $LLM_PROVIDER_ID is missing: run 02-llm-provider.sh"
source "$EX_DIR/rules.sh"
read -r GW_UUID _ < <(egress_gateway)
export PII_VER REGEX_VER LENGTH_VER MAX_REQUEST_BYTES MAX_RESPONSE_BYTES
PII_VER="$(llm_policy_version pii-masking-regex)"; REGEX_VER="$(llm_policy_version regex-guardrail)"
LENGTH_VER="$(llm_policy_version content-length-guardrail)"; DEC_VER="$(llm_policy_version prompt-decorator)"

step "Policy set for $LLM_PROVIDER_ID: baseline + CARE-1 (no medication change) + CARE-2 (disclaimer) + CARE-3 (policy text)"
base="$(render "$EX_DIR/payloads/llm-baseline.json" | jq -c .policies)"
base="$(jq -c '(.[] | select(.name=="regex-guardrail" and .paths[0].params.request != null) | .paths[0].params.request.regex) |=
  ("(?i)\"role\":\\s*\"user\",\\s*\"content\":\\s*\"[^\"]*" + ltrimstr("(?i)") + "[^\"]*\"\\s*\\}\\s*\\]")' <<<"$base")"
care="$(jq -nc --arg rv "$REGEX_VER" --arg dv "$DEC_VER" --arg m "$CARE_MEDCHANGE" --arg x "$CARE_DISCLAIMER" --arg d "$CARE_DECORATOR" '[
  {name:"prompt-decorator", version:$dv, paths:[{path:"/*", methods:["*"], params:{jsonPath:"$.system", append:false, promptDecoratorConfig:{text:($d + "\n\n")}}}]},
  {name:"regex-guardrail", version:$rv, paths:[{path:"/*", methods:["*"], params:{response:{enabled:true, jsonPath:"", invert:true, showAssessment:false, regex:$m}}}]},
  {name:"regex-guardrail", version:$rv, paths:[{path:"/v1/messages", methods:["POST"], params:{response:{enabled:true, jsonPath:"", invert:false, showAssessment:false, regex:$x}}}]}]')"
jq -nc --argjson b "$base" --argjson c "$care" --arg g "$GW_UUID" \
  '{policies:($b+$c), gateways:[$g], security:{enabled:true,apiKey:{enabled:true,key:"x-api-key",in:"header"}}}' \
  | amp_api PUT "/llm-providers/$(provider_uuid "$LLM_PROVIDER_ID")" - | jq -c '{id, status, policies:[.policies[]|{name,paths:[.paths[].path]}]}'
ok "applied; the gateway takes a few seconds to pick it up (08-prove.sh waits for it)"
