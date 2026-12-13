#!/usr/bin/env bash
# Seed the WSO2 FHIR Server with two synthetic patients. Written straight to
# the FHIR server, NOT through the guardrail proxy, because the walkthrough
# compares the two paths over the same stored data.
#
# Idempotent: every entry is a PUT by id, so a second run replaces the same
# resources and adds none.
#
# Dates are computed from today, not stored. A prescription whose
# validityPeriod ends on a fixed date stops being refillable on that date and
# the example breaks without any code changing. init-bundle/*.json holds
# @@D<offset>@@ markers (days from today); this script fills them in, and
# every prescription's validity window is 365 days from its authoredOn.
#
# Everything here is synthetic. Maria Fakename does not exist.
set -euo pipefail

cd "$(dirname "$0")/.."
[ -f .env ] && set -a && . ./.env && set +a

FHIR="${WSO2_FHIR_URL:-http://localhost:${FHIR_SERVER_PORT:-9090}/fhir/r4}"

# today + N days, as YYYY-MM-DD, on GNU and BSD date.
shift_date() {
  local n="$1"
  if date -d "today ${n} days" +%F 2>/dev/null; then return; fi
  if [ "$n" -ge 0 ]; then date -v+"${n}"d +%F; else date -v"${n}"d +%F; fi
}

fill_dates() {
  local file="$1" out sed_args=() off
  out=$(cat "$file")
  for off in $(grep -o '@@D[+-][0-9]*@@' "$file" | sort -u); do
    n="${off#@@D}"; n="${n%@@}"
    sed_args+=(-e "s/${off}/$(shift_date "${n#+}")/g")
  done
  printf '%s' "$out" | sed "${sed_args[@]}"
}

echo "Waiting for ${FHIR}/metadata ..."
for i in $(seq 1 60); do
  curl -sf "${FHIR}/metadata" >/dev/null 2>&1 && break
  [ "$i" = 60 ] && { echo "SEED FAILED: ${FHIR} did not answer" >&2; exit 1; }
  sleep 3
done

resp=$(mktemp)
trap 'rm -f "$resp"' EXIT
total=0
for f in init-bundle/[0-9]*.json; do
  fill_dates "$f" | curl -sS -X POST "$FHIR" \
    -H 'Content-Type: application/fhir+json' --data-binary @- > "$resp"
  # A transaction Bundle can fail as a whole or entry by entry; check both
  # rather than reporting a seed that did not happen as one that did.
  n=$(python3 - "$resp" "$f" <<'PY'
import json, sys
body = json.load(open(sys.argv[1]))
entries = body.get("entry", [])
if body.get("resourceType") != "Bundle" or not entries:
    print(f"SEED FAILED ({sys.argv[2]}): {json.dumps(body)[:600]}", file=sys.stderr)
    sys.exit(1)
bad = [e for e in entries
       if not str((e.get("response") or {}).get("status", "")).startswith(("200", "201"))]
if bad:
    print(f"SEED FAILED ({sys.argv[2]}): {len(bad)} of {len(entries)} entries rejected", file=sys.stderr)
    print(json.dumps(bad)[:600], file=sys.stderr)
    sys.exit(1)
print(len(entries))
PY
  ) || exit 1
  echo "  ${f}: ${n} resources"
  total=$((total + n))
done
echo "Seeded ${total} resources (2 patients: pat-maria-001, pat-robert-002)."
