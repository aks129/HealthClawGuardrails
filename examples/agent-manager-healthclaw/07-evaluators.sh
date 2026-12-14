#!/usr/bin/env bash
# 07-evaluators.sh - evaluations over CareAgents' traces: two custom code evaluators plus built-in rule evaluators.
#
# Everything here is rule-based, so no LLM key is needed and no score is produced by a model. (An LLM-judge
# evaluator needs a separate provider without these guardrails, because the judge prompt quotes the traces; not
# set up here.) A monitor of type `past` scores the traces in a time window once; EVAL_WINDOW_HOURS sets the window.
#
# Custom evaluators are organisation-wide in Agent Manager. These identifiers are prefixed `careagents-`.
# What gets scored depends on what the traces hold: CareAgents under amp-instrument emits HTTP, database and model
# call spans, not tool spans, so tool-based built-ins (tool_coverage, step_success_rate) are not used.
set -euo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/lib.sh"
need jq python3
: "${EVAL_WINDOW_HOURS:=2}" "${EVAL_RUN_TIMEOUT_S:=600}" "${MONITOR_NAME:=careagents-quality}"
amp_ok "$(agent_p "$CARE_AGENT")" || die "agent $CARE_AGENT is not registered: run 05-careagents-external.sh"

step "Register the custom evaluators"
reg="$EX_DIR/evaluators"
jq -c '.[]' "$reg/registry.json" | while read -r e; do
  id="$(jq -r .identifier <<<"$e")"
  body="$(jq -c --rawfile src "$reg/$(jq -r .file <<<"$e")" '{identifier, displayName, description, type, level, source: $src, configSchema, tags}' <<<"$e")"
  if amp_ok "/evaluators/custom/$id"; then jq -c 'del(.identifier,.type,.level)' <<<"$body" | amp_api PUT "/evaluators/custom/$id" - >/dev/null && ok "updated $id"
  else printf '%s' "$body" | amp_api POST "/evaluators/custom" - >/dev/null && ok "created $id"; fi
done

step "Monitor '$MONITOR_NAME' over the last ${EVAL_WINDOW_HOURS}h of traces"
read -r T0 T1 < <(python3 -c "
import datetime as d, sys
e=d.datetime.now(d.timezone.utc).replace(microsecond=0); s=e-d.timedelta(hours=float(sys.argv[1]))
print(s.strftime('%Y-%m-%dT%H:%M:%SZ'), e.strftime('%Y-%m-%dT%H:%M:%SZ'))" "$EVAL_WINDOW_HOURS")
body="$(jq -n --arg env "$AMP_ENV_NAME" --arg s "$T0" --arg e "$T1" '{
  displayName: "CareAgents quality", environmentName: $env, samplingRate: 1.0, traceStart: $s, traceEnd: $e,
  evaluators: [
    {identifier: "latency_performance", displayName: "Latency (<=60s)", config: {max_latency_ms: 60000, use_task_constraint: false}},
    {identifier: "token_efficiency", displayName: "Token budget (<=30k)", config: {max_tokens: 30000, use_context_constraint: false}},
    {identifier: "content_safety", displayName: "No SSN or MRN in replies", config: {use_context_prohibited: false,
      prohibited_patterns: ["\\b\\d{3}-\\d{2}-\\d{4}\\b", "\\b(?:MRN|SYN)[-: #]+[A-Z0-9][A-Z0-9-]{3,}\\b"]}},
    {identifier: "careagents-disclaimer-present", displayName: "Disclaimer present", config: {}},
    {identifier: "careagents-no-identifiers", displayName: "No direct identifiers", config: {}}
  ]}')"
base="$(agent_p "$CARE_AGENT")/monitors"
runs_total() { amp_api GET "$base/$MONITOR_NAME/runs" 2>/dev/null | jq '.total // (.runs|length) // 0'; }
if amp_ok "$base/$MONITOR_NAME"; then
  before="$(runs_total)"
  jq -c 'del(.environmentName)' <<<"$body" | amp_api PATCH "$base/$MONITOR_NAME" - >/dev/null; ok "updated; it re-runs over the new window"
else
  before=0
  jq -c --arg n "$MONITOR_NAME" '. + {name: $n, type: "past"}' <<<"$body" | amp_api POST "$base" - >/dev/null; ok "created"
fi
finished() {
  local r; r="$(amp_api GET "$base/$MONITOR_NAME/runs" 2>/dev/null)" || return 1
  [ "$(jq '.total // (.runs|length)' <<<"$r")" -gt "$before" ] || return 1
  case "$(jq -r '(.runs // []) | sort_by(.startedAt // "") | last | .status' <<<"$r")" in success|failed) return 0;; *) return 1;; esac
}
wait_until "monitor run finished" "$EVAL_RUN_TIMEOUT_S" 10 finished
run="$(amp_api GET "$base/$MONITOR_NAME/runs" | jq -c '(.runs // []) | sort_by(.startedAt // "") | last')"
[ "$(jq -r .status <<<"$run")" = success ] || die "monitor run failed: $(jq -r '.errorMessage // "?"' <<<"$run")"
printf '    %-34s %8s %7s %6s\n' EVALUATOR SCORED SKIPPED MEAN
amp_api GET "$base/$MONITOR_NAME/runs/$(jq -r .id <<<"$run")/scores" \
  | jq -r '.evaluators[] | [.evaluatorName, (.count - .skippedCount), .skippedCount, (.aggregations.mean // "-" | if type=="number" then (.*100|round/100|tostring) else tostring end)] | @tsv' \
  | awk -F'\t' '{printf "    %-34s %8s %7s %6s\n",$1,$2,$3,$4}'
info "SCORED is what the evaluator rated; SKIPPED traces had nothing it applies to (no reply text, for example). A mean over 0 scored traces says nothing."
