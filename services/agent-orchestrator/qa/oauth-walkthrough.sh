#!/usr/bin/env bash
# The MCP authorization walkthrough, as something you can run against a
# deployed pair (docs/specs/2026-08-16-mcp-authorization.md §8).
#
# It asserts, it fails loudly, and each failure names the guarantee that
# broke. A walkthrough that prints PASS whatever happens is a demo of itself.
# It runs the machine-checkable chain: the demo policy (CAREAGENTS_CONSENT_URL
# unset on Flask), so /oauth/authorize answers the redirect without a person.
# The consent surface has its own suite (tests/test_careagents_consent.py)
# and the §8.4 end-user run is a person in claude.ai's own dialog, not this.
#
#   MCP_URL=https://mcp.healthclaw.io/mcp \
#   ENGINE_BASE_URL=<the MCP server's FHIR_BASE_URL, for the address scan> \
#   MCP_AUTH_TOKEN=<static token, optional, for R5> \
#   bash services/agent-orchestrator/qa/oauth-walkthrough.sh
#
# A8 calls every tool the signed-in path lists, with inputs derived from what
# the tenant's own records return (no record id is assumed, so it runs on any
# engine build), and judges each answer by its content, not its HTTP status.
# It fails when a listed tool has no fixture here, when a fixture's tool is
# not listed, and when any answer carries the engine's address. The table it
# prints names tools, counts and codes, never record content.
#
# Data: the synthetic public demo tenant only. Nothing here can reach PHI by
# construction (§6.1), so the output is safe to paste into an issue.
set -uo pipefail

MCP_URL="${MCP_URL:-https://mcp.healthclaw.io/mcp}"
MCP_AUTH_TOKEN="${MCP_AUTH_TOKEN:-}"
REDIRECT_URI="${REDIRECT_URI:-http://localhost/callback}"
# The base URL the MCP server calls the engine at (its FHIR_BASE_URL; in a
# hosted deployment a private-network address). No answer on the signed-in
# path may carry it or its host. Required: without it A8 fails rather than
# skip the scan.
ENGINE_BASE_URL="${ENGINE_BASE_URL:-}"
# The public demo tenant. A6's authorize binds it through the demo policy and
# ignores the header; R3's own FHIR-audience mint goes through the header
# policy, which defaults to a tenant that is not public and refuses (found by
# the first live run, 2026-09-06). Both name it, so both mint.
DEMO_TENANT="${DEMO_TENANT:-desktop-demo}"
# The tenant the grant is bound to, scanned for inside any URL in an answer.
TENANT_ID="${TENANT_ID:-$DEMO_TENANT}"
#
# Running against a local pair: the MCP server requires an https://
# MCP_CANONICAL_RESOURCE and answers the enriched challenge only on that host,
# so a local run needs a TLS-terminating proxy in front of each service and
# curl's --connect-to to route the canonical hostname there (the #672 comment
# records one such setup). A8's own calls run curl too, so a .curlrc under
# CURL_HOME routes them the same way. Nothing in the script depends on it.

fail=0; passed=0
step() { printf '\n\033[1m%s\033[0m\n' "$*"; }
ok()   { printf '  \033[32mPASS\033[0m %s\n' "$*"; passed=$((passed + 1)); }
bad()  { printf '  \033[31mFAIL\033[0m %s\n' "$*"; fail=1; }
die()  { printf '\n\033[31m%s\033[0m\n' "$*"; exit 2; }
need() { command -v "$1" >/dev/null 2>&1 || die "$1 is required"; }
need curl; need python3

# --- helpers ------------------------------------------------------------------
# Every request writes its headers and body to files; assertions read them.
hdr=$(mktemp); body=$(mktemp); table=$(mktemp); trap 'rm -f "$hdr" "$body" "$table"' EXIT
req() { curl -sS -o "$body" -D "$hdr" -w '%{http_code}' "$@" 2>/dev/null; }
header() { awk -v k="$1" 'tolower($1) == tolower(k":") { sub(/^[^:]*: */, ""); sub(/\r$/, ""); print }' "$hdr" | tail -1; }
jget() { python3 -c 'import json,sys
d=json.load(open(sys.argv[1]))
for k in sys.argv[2].split("."):
    d = d[int(k)] if isinstance(d, list) else d.get(k)
    if d is None: break
print("" if d is None else (json.dumps(d) if isinstance(d,(dict,list)) else d))' "$body" "$1" 2>/dev/null; }
mcp() { # mcp <bearer or -> <session id or -> <json body>
  local auth="$1" sid="$2" json="$3"; shift 3
  local args=(-X POST "$MCP_URL" -H 'Content-Type: application/json' -H 'Accept: application/json, text/event-stream' --data "$json")
  [ "$auth" != "-" ] && args+=(-H "Authorization: Bearer $auth")
  [ "$sid" != "-" ] && args+=(-H "Mcp-Session-Id: $sid")
  req "${args[@]}"
}
INIT='{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"oauth-walkthrough","version":"1"}}}'

# --- A1: the refusal offers a way forward -------------------------------------
step "A1  Unauthenticated initialize is 401 with resource_metadata and scope, and no error="
code=$(mcp - - "$INIT")
www=$(header WWW-Authenticate)
[ "$code" = "401" ] && ok "401 ($MCP_URL)" || bad "expected 401, got $code: the lock does not hold"
case "$www" in *resource_metadata=*) ok "resource_metadata present";; *) bad "no resource_metadata in: ${www:-<none>} (RFC 9728)";; esac
case "$www" in *scope=*) ok "scope present";; *) bad "no scope in the challenge";; esac
case "$www" in *error=*) bad "error= on a credential-less 401 (RFC 6750 §3.1)";; *) ok "no error= without a credential";; esac
prm_url=$(printf '%s' "$www" | python3 -c 'import re,sys; m=re.search(r"resource_metadata=\"([^\"]+)\"", sys.stdin.read()); print(m.group(1) if m else "")')
[ -n "$prm_url" ] || die "Cannot continue without the resource_metadata URL from A1."

# --- A2/A3: the way forward exists and names our audience ---------------------
step "A2  The resource_metadata URL from A1 serves the document"
code=$(req "$prm_url" -H 'Origin: https://claude.ai')
[ "$code" = "200" ] && ok "200 $prm_url" || bad "$code from $prm_url"
ctype=$(header Content-Type); case "$ctype" in application/json*) ok "content-type $ctype";; *) bad "content-type $ctype";; esac
resource=$(jget resource); as0=$(jget authorization_servers.0); scopes=$(jget scopes_supported)
[ -n "$resource" ] && [ -n "$as0" ] && [ -n "$scopes" ] && ok "resource, authorization_servers, scopes_supported present" || bad "document incomplete"
acao=$(header Access-Control-Allow-Origin); [ "$acao" = "*" ] && ok "readable from a browser (ACAO *)" || bad "no Access-Control-Allow-Origin on the PRM (§9.4)"
step "A3  PRM resource string-equals the URL the client connected to"
[ "$resource" = "$MCP_URL" ] && ok "resource == $MCP_URL" || bad "resource is $resource, connected to $MCP_URL: the audience we check is not the one the client will request"

# --- A4: the authorization server is discoverable from its issuer -------------
step "A4  AS metadata resolves where a client looks, issuer matches, every URL https, S256"
as_meta=""
for loc in "$as0/.well-known/oauth-authorization-server" "$as0/.well-known/openid-configuration"; do
  code=$(req "$loc"); if [ "$code" = "200" ]; then as_meta="$loc"; break; fi
done
[ -n "$as_meta" ] && ok "found at $as_meta" || bad "no metadata at either location a client tries for issuer $as0"
issuer=$(jget issuer); [ "$issuer" = "$as0" ] && ok "issuer == authorization_servers[0]" || bad "issuer $issuer != $as0"
for k in authorization_endpoint token_endpoint registration_endpoint; do
  v=$(jget "$k"); case "$v" in https://*) ok "$k is https";; *) bad "$k is ${v:-missing} (OAuth 2.1 requires https)";; esac
done
case "$(jget code_challenge_methods_supported)" in *S256*) ok "S256";; *) bad "no S256";; esac
case "$(jget authorization_response_iss_parameter_supported)" in True|true) ok "RFC 9207 iss advertised";; *) bad "iss not advertised";; esac
AUTHZ=$(jget authorization_endpoint); TOKEN=$(jget token_endpoint); REG=$(jget registration_endpoint)
[ -n "$AUTHZ" ] && [ -n "$TOKEN" ] && [ -n "$REG" ] || die "Cannot continue without the three endpoints."

# --- A5: DCR --------------------------------------------------------------------
step "A5  Dynamic client registration answers 201 with a client_id"
code=$(req -X POST "$REG" -H 'Content-Type: application/json' --data "{\"client_name\":\"oauth-walkthrough\",\"redirect_uris\":[\"$REDIRECT_URI\"],\"token_endpoint_auth_method\":\"none\"}")
client_id=$(jget client_id)
[ "$code" = "201" ] && [ -n "$client_id" ] && ok "201 client_id=$client_id" || bad "registration: $code $(cat "$body")"
[ -n "$client_id" ] || die "Cannot continue without a client."

# --- A6: authorize + token, the way a browser would --------------------------
pkce() { python3 -c 'import base64,hashlib,secrets
v=secrets.token_urlsafe(48); c=base64.urlsafe_b64encode(hashlib.sha256(v.encode()).digest()).rstrip(b"=").decode()
print(v); print(c)'; }
authorize_for() { # authorize_for <resource> -> prints "code|state|iss|verifier" or "error:<err>"
  local res="$1"; local state="st-$RANDOM"; local pk; pk=$(pkce); local verifier challenge
  verifier=$(printf '%s' "$pk" | sed -n 1p); challenge=$(printf '%s' "$pk" | sed -n 2p)
  local code; code=$(req -G "$AUTHZ" -H "X-Tenant-Id: $DEMO_TENANT" --data-urlencode "client_id=$client_id" --data-urlencode "redirect_uri=$REDIRECT_URI" \
    --data-urlencode "code_challenge=$challenge" --data-urlencode "code_challenge_method=S256" \
    --data-urlencode "scope=fhir.read context.read" --data-urlencode "state=$state" --data-urlencode "resource=$res")
  local loc; loc=$(header Location)
  [ "$code" = "302" ] || { printf 'error:http %s %s' "$code" "$(head -c 200 "$body")"; return; }
  python3 - "$loc" "$state" "$verifier" <<'PY'
import sys
from urllib.parse import urlsplit, parse_qs
loc, state, verifier = sys.argv[1:]
q = {k: v[0] for k, v in parse_qs(urlsplit(loc).query).items()}
if "error" in q: print("error:" + q["error"]); sys.exit()
if q.get("state") != state: print("error:state mismatch"); sys.exit()
print("|".join([q.get("code", ""), q.get("state", ""), q.get("iss", ""), verifier]))
PY
}
exchange() { # exchange <code> <verifier> <resource>
  req -X POST "$TOKEN" --data-urlencode "grant_type=authorization_code" --data-urlencode "code=$1" \
    --data-urlencode "code_verifier=$2" --data-urlencode "client_id=$client_id" --data-urlencode "redirect_uri=$REDIRECT_URI" --data-urlencode "resource=$3"
}
step "A6  authorize is a 302 with code, state and iss; the token endpoint answers a Bearer"
out=$(authorize_for "$MCP_URL")
case "$out" in error:*) bad "authorize: ${out#error:}"; die "Cannot continue without a code (with CAREAGENTS_CONSENT_URL set on Flask this needs a person; unset it for the machine chain).";; esac
IFS='|' read -r acode astate aiss averifier <<<"$out"
[ -n "$acode" ] && ok "code received from the Location header" || bad "no code in the redirect"
[ "$aiss" = "$issuer" ] && ok "iss == issuer" || bad "iss is '$aiss'"
code=$(exchange "$acode" "$averifier" "$MCP_URL")
mcp_token=$(jget access_token)
[ "$code" = "200" ] && [ -n "$mcp_token" ] && ok "access token received" || bad "token endpoint: $code $(head -c 200 "$body")"
[ "$(jget token_type)" = "Bearer" ] && ok "token_type Bearer" || bad "token_type $(jget token_type)"
[ -n "$(jget refresh_token)" ] && ok "refresh_token issued (§13.5)" || printf '  \033[33mNOTE\033[0m no refresh_token (pre-§13.5 server)\n'
[ -n "$mcp_token" ] || die "Cannot continue without a token."

# --- A7: the token opens the door ----------------------------------------------
step "A7  initialize with the token is 200 with a session; tools/list answers"
code=$(mcp "$mcp_token" - "$INIT"); sid=$(header Mcp-Session-Id)
if [ "$code" = "200" ] && [ -n "$sid" ]; then ok "200, Mcp-Session-Id issued"; else bad "initialize with the OAuth token: $code (is MCP_OAUTH_ENABLED=true on the server?)"; fi
code=$(mcp "$mcp_token" "$sid" '{"jsonrpc":"2.0","id":2,"method":"tools/list"}')
ntools=$(python3 -c 'import json,sys; print(len(json.load(open(sys.argv[1]))["result"]["tools"]))' "$body" 2>/dev/null || echo 0)
[ "$code" = "200" ] && [ "$ntools" -gt 0 ] && ok "tools/list: $ntools tools on this transport" || bad "tools/list: $code"
priv=$(python3 -c 'import json,sys; print(",".join(sorted(t["name"] for t in json.load(open(sys.argv[1]))["result"]["tools"] if t["name"] in ("fhir_get_token","fhir_seed"))))' "$body" 2>/dev/null)
[ -z "$priv" ] && ok "privileged tools withheld from this transport" || bad "privileged tools exposed: $priv"

# --- A8: every listed tool answers with content, and none carries the address --
step "A8  Every tool the signed-in path lists answers with content; no answer carries the engine's address"
call() { mcp "$mcp_token" "$sid" "{\"jsonrpc\":\"2.0\",\"id\":3,\"method\":\"tools/call\",\"params\":{\"name\":\"$1\",\"arguments\":$2}}"; }
# The calls are curl, like every other request here (so a .curlrc applies);
# python3 only decides what to call next and judges what came back.
WT_MCP_URL="$MCP_URL" WT_TOKEN="$mcp_token" WT_SID="$sid" WT_ENGINE_BASE="$ENGINE_BASE_URL" \
WT_ISSUER="$issuer" WT_TENANT="$TENANT_ID" WT_TABLE="$table" python3 - <<'PY_TOOLS'
import json
import os
import re
import subprocess
import sys
from urllib.parse import urlsplit

MCP_URL = os.environ["WT_MCP_URL"]
TOKEN = os.environ["WT_TOKEN"]
SID = os.environ["WT_SID"]
ENGINE = os.environ.get("WT_ENGINE_BASE", "").strip().rstrip("/")
ISSUER = os.environ.get("WT_ISSUER", "").strip().rstrip("/")
TENANT = os.environ.get("WT_TENANT", "").strip()
CAP = 50  # the tools' own entry cap
# The tools this walkthrough knows how to call and judge. The server's listing
# must be exactly these: a listed tool with no fixture was never reviewed, and
# a fixture whose tool is gone means the listing shrank under us.
FIXTURES = ["fhir_search", "fhir_read", "search", "fetch", "care_gaps"]
# Blood pressure: the panel codes a reading can carry, and the systolic
# component that marks one whatever its panel code.
BP_PANEL_CODES = {"85354-9", "55284-4"}
SYSTOLIC = "8480-6"
# Text that is an error dressed as an answer. Matched, never echoed, and only
# against fields that are not a record (see error_texts): a clinical note that
# happens to say "failed with status" is a record, not an error.
GENERIC = [
    ("failed with status", re.compile(r"failed with status", re.I)),
    ("could not complete the request", re.compile(r"could not complete the request", re.I)),
    ("internal server error", re.compile(r"internal server error", re.I)),
    ("something went wrong", re.compile(r"something went wrong", re.I)),
    ("unexpected error", re.compile(r"unexpected error", re.I)),
    ("traceback", re.compile(r"Traceback \(most recent call last\)")),
    ("[object Object]", re.compile(r"\[object Object\]")),
    ("an id of undefined", re.compile(r"/undefined\b")),
    ("off-list refusal", re.compile(r"not available on a consented connection", re.I)),
    ("read-only refusal", re.compile(r"This connection is read-only")),
]
URL_RX = re.compile(r"[A-Za-z][A-Za-z0-9+.\-]*://[^\s\"'<>]+")
RECORD_ID = re.compile(r"^[A-Za-z0-9\-.]{1,64}$")
# What may be printed from the server's own answer. A JSON key or a code that
# is not shaped like one is shown as <key> or <code>: the table names where a
# finding is, never what a record says. A record whose content is itself
# identifier-shaped (one word, no spaces) would still be printed as a key; the
# walkthrough runs on the synthetic tenant only, so that is accepted here.
SAFE_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,63}$")
SAFE_CODE = re.compile(r"^[A-Za-z0-9.\-]{1,20}$")
SHORT = 200  # an error field is a sentence, not a document

rows = []        # (name, ok, reason) for each tool, in call order
checks = []      # the same, for checks that are not one tool
leaks_seen = []  # (call label, what, where) across every answer


def needles():
    out = []
    if ENGINE:
        parts = urlsplit(ENGINE)
        out.append(("engine base URL", ENGINE))
        if parts.netloc:
            out.append(("engine host", parts.netloc))
        if parts.hostname and parts.hostname != parts.netloc:
            out.append(("engine host", parts.hostname))
    if ISSUER:
        out.append(("engine public FHIR base", ISSUER + "/r6/fhir"))
    return out


NEEDLES = needles()
# A tenant id shorter than this matches too much of any URL to mean anything;
# the scan is then not run, and a row says so.
TENANT_SCANNED = len(TENANT) >= 3


def unwrap(raw):
    """A JSON body, or the last data: line of an event stream."""
    s = raw.strip()
    if s.startswith("event:") or s.startswith("data:"):
        data = [ln[5:].strip() for ln in s.splitlines() if ln.startswith("data:")]
        return data[-1] if data else ""
    return s


def post(payload):
    args = ["curl", "-sS", "-o", "-", "-w", "\n%{http_code}", "-X", "POST", MCP_URL,
            "-H", "Content-Type: application/json",
            "-H", "Accept: application/json, text/event-stream",
            "-H", "Authorization: Bearer " + TOKEN,
            "-H", "Mcp-Session-Id: " + SID,
            "--data-binary", "@-"]
    p = subprocess.run(args, input=json.dumps(payload).encode(), capture_output=True)
    out = p.stdout.decode("utf-8", "replace")
    body, _, code = out.rpartition("\n")
    return code.strip(), unwrap(body)


def walk(value, path, found):
    """Every place an engine address or the tenant id inside a URL appears."""
    if isinstance(value, dict):
        for k, v in value.items():
            k = k if isinstance(k, str) and SAFE_KEY.match(k) else "<key>"
            walk(v, f"{path}.{k}" if path else k, found)
    elif isinstance(value, list):
        for v in value:
            walk(v, path + "[]", found)
    elif isinstance(value, str):
        s = value.strip()
        if s[:1] in "{[":
            try:
                walk(json.loads(s), path + "<json>", found)
                return
            except ValueError:
                pass
        for what, needle in NEEDLES:  # most specific first: one finding per place
            if needle and needle in value:
                found.add((what, path))
                break
        if TENANT_SCANNED:
            for url in URL_RX.findall(value):
                if TENANT in url:
                    found.add(("tenant id in a URL", path))


def scan(label, raw, parsed):
    found = set()
    if parsed is not None:
        walk(parsed, "", found)
    # A backstop for any encoding the walk did not decode.
    if not found:
        for what, needle in NEEDLES:
            if needle and needle in raw:
                found.add((what, "(raw body)"))
                break
    for what, where in sorted(found):
        leaks_seen.append((label, what, where))
    return sorted(found)


def error_texts(value):
    """The short strings of an answer that are not record content.

    A FHIR resource other than an OperationOutcome is a record (a Bundle holds
    records), and so is a search hit; neither is read. A string that is itself
    JSON (fetch's record text) is not decoded, and a long string is a document.
    """
    if isinstance(value, dict):
        rtype = value.get("resourceType")
        if isinstance(rtype, str) and rtype != "OperationOutcome":
            return
        for k, v in value.items():
            if k != "results":
                yield from error_texts(v)
    elif isinstance(value, list):
        for v in value:
            yield from error_texts(v)
    elif isinstance(value, str):
        s = value.strip()
        if s and len(s) <= SHORT and s[:1] not in "{[":
            yield s


def show_code(code):
    return code if isinstance(code, str) and SAFE_CODE.match(code) else "<code>"


class Call:
    """One tools/call, judged by what came back."""

    def __init__(self, name, args):
        self.name = name
        self.problems = []
        self.data = None
        code, raw = post({"jsonrpc": "2.0", "id": 30, "method": "tools/call",
                          "params": {"name": name, "arguments": args}})
        try:
            msg = json.loads(raw)
        except ValueError:
            msg = None
        result = msg.get("result") if isinstance(msg, dict) else None
        if code != "200":
            self.problems.append(f"HTTP {code}")
        elif not isinstance(msg, dict):
            self.problems.append("answer is not JSON-RPC")
        elif "error" in msg:
            err = msg.get("error")
            ecode = err.get("code") if isinstance(err, dict) else None
            self.problems.append(f"JSON-RPC error {ecode if isinstance(ecode, int) else ''}".strip())
        elif not isinstance(result, dict):
            self.problems.append("no result")
        else:
            if result.get("isError") is True:
                self.problems.append("isError")
            content = result.get("content")
            texts = [c.get("text") or "" for c in content
                     if isinstance(c, dict) and c.get("type") == "text"] if isinstance(content, list) else []
            if not any(t.strip() for t in texts):
                self.problems.append("empty or contentless result")
            else:
                try:
                    self.data = json.loads(texts[0])
                except ValueError:
                    self.problems.append("result text is not JSON")
                # Plain text is read whole; a JSON answer only where it is not a record.
                fields = list(error_texts(self.data)) if self.data is not None else [texts[0]]
                fields += [t for t in texts[1:] if t.strip()[:1] not in "{["]
                for label, rx in GENERIC:
                    if any(rx.search(f) for f in fields):
                        self.problems.append(f"generic error text ({label})")
                if self.data in ({}, []):
                    self.problems.append("empty or contentless result")
        for what, where in scan(name, raw, msg):
            self.problems.append(f"carries the {what} at {where}")

    @property
    def ok(self):
        return not self.problems


def bundle_resources(data, rtype):
    if not isinstance(data, dict):
        return []
    out = []
    for entry in data.get("entry") or []:
        res = entry.get("resource") if isinstance(entry, dict) else None
        if isinstance(res, dict) and res.get("resourceType") == rtype and isinstance(res.get("id"), str):
            out.append(res)
    return out


def codes(res):
    return [c.get("code") for c in ((res.get("code") or {}).get("coding") or [])
            if isinstance(c, dict) and c.get("code")]


def is_bp(res):
    if BP_PANEL_CODES.intersection(codes(res)):
        return True
    return any(SYSTOLIC in codes(comp) for comp in res.get("component") or [] if isinstance(comp, dict))


def undated(resources):
    return sum(1 for r in resources if not isinstance(r.get("effectiveDateTime"), str))


def row(name, ok, reason):
    rows.append((name, ok, reason))


def finish(name, calls, extra, summary):
    problems = list(extra)
    for c in calls:
        problems.extend(p for p in c.problems if p not in problems)
    row(name, not problems, "; ".join(problems) if problems else summary)


def main():
    code, raw = post({"jsonrpc": "2.0", "id": 20, "method": "tools/list"})
    try:
        listed_msg = json.loads(raw)
        listed = [t["name"] for t in listed_msg["result"]["tools"]]
    except (ValueError, KeyError, TypeError):
        print("  tools/list did not answer a tool list; nothing to call")
        return 1
    tools_leaks = scan("tools/list", raw, listed_msg)
    if listed_msg["result"].get("nextCursor"):
        checks.append(("tools/list", False, "answered in pages; only the first was read"))

    patients, obs, pid = [], [], None
    search_ids = []

    if "fhir_search" in listed:
        c1 = Call("fhir_search", {"resource_type": "Patient", "_count": CAP})
        patients = bundle_resources(c1.data, "Patient")
        extra = [] if patients else ["no Patient in the sample records"]
        calls = [c1]
        if patients:
            pid = patients[0]["id"]
            c2 = Call("fhir_search", {"resource_type": "Observation",
                                      "patient": f"Patient/{pid}", "_count": CAP})
            calls.append(c2)
            obs = bundle_resources(c2.data, "Observation")
            if not obs:
                extra.append("no Observation for the sample patient")
            elif undated(obs):
                extra.append(f"{undated(obs)} of {len(obs)} Observations carry no effectiveDateTime")
        finish("fhir_search", calls, extra,
               f"{len(patients)} Patient, {len(obs)} Observations, every one dated")

        # Blood pressure by code: every reading comes back, under the cap and
        # dated, so "the last three" can be answered by clinical date.
        bp_codes = sorted({next((c for c in codes(r) if c in BP_PANEL_CODES), (codes(r) or ["?"])[0])
                           for r in obs if is_bp(r)})
        if pid is None:
            checks.append(("blood-pressure readings", False, "no sample patient to search for"))
        elif not bp_codes:
            checks.append(("blood-pressure readings", False,
                           f"no blood-pressure reading among {len(obs)} Observations"))
        else:
            problems, parts = [], []
            for code_ in bp_codes:
                shown = show_code(code_)
                c = Call("fhir_search", {"resource_type": "Observation", "code": code_,
                                         "patient": f"Patient/{pid}", "_count": CAP})
                got = bundle_resources(c.data, "Observation")
                total = c.data.get("total") if isinstance(c.data, dict) else None
                seen = sum(1 for r in obs if is_bp(r) and code_ in codes(r))
                problems.extend(f"code {shown}: {p}" for p in c.problems)
                if len(got) >= CAP:
                    problems.append(f"code {shown}: at the {CAP}-entry cap, so not every reading is known to be here")
                if isinstance(total, int) and total != len(got):
                    problems.append(f"code {shown}: {len(got)} of {total} readings returned")
                if len(got) < seen:
                    problems.append(f"code {shown}: {len(got)} returned by code, {seen} in the patient's list")
                # The synthetic demo tenant is seeded with at least three readings
                # per blood-pressure code, so "the last three" has an answer. A
                # real account with two would fail here for a reason that is not
                # the engine's; this walkthrough runs on the demo tenant only.
                if len(got) < 3:
                    problems.append(f"code {shown}: {len(got)} readings, fewer than three")
                if undated(got):
                    problems.append(f"code {shown}: {undated(got)} readings carry no effectiveDateTime")
                parts.append(f"code {shown}: {len(got)} of {total if isinstance(total, int) else '?'}, all dated")
            checks.append(("blood-pressure readings", not problems,
                           "; ".join(problems) if problems else "; ".join(parts)))

    if "fhir_read" in listed:
        if pid is None:
            row("fhir_read", False, "no id to read: fhir_search found no sample patient")
        else:
            calls, extra = [], []
            targets = [("Patient", pid)] + ([("Observation", obs[0]["id"])] if obs else [])
            for rtype, rid in targets:
                c = Call("fhir_read", {"resource_type": rtype, "resource_id": rid})
                calls.append(c)
                d = c.data if isinstance(c.data, dict) else {}
                if c.data is not None and (d.get("resourceType") != rtype or d.get("id") != rid):
                    extra.append(f"read of a {rtype} did not return that {rtype}")
            if not obs:
                extra.append("no Observation id to read")
            finish("fhir_read", calls, extra, f"read back {len(targets)} records by the ids search returned")

    if "search" in listed:
        if pid is None:
            row("search", False, "no sample patient to search for")
        else:
            c = Call("search", {"query": f"Observation?patient=Patient/{pid}&_count={CAP}"})
            results = c.data.get("results") if isinstance(c.data, dict) else None
            extra = []
            if not isinstance(results, list) or not results:
                extra.append("no results")
                results = []
            bad_ids = [r for r in results if not (isinstance(r, dict) and isinstance(r.get("id"), str)
                       and r["id"].startswith("Observation/") and RECORD_ID.match(r["id"].split("/", 1)[1])
                       and r["id"] != "Observation/undefined")]
            if bad_ids:
                extra.append(f"{len(bad_ids)} of {len(results)} results have no record id")
            search_ids = [r["id"] for r in results if r not in bad_ids]
            if obs and set(search_ids) != {f"Observation/{r['id']}" for r in obs}:
                extra.append(f"{len(search_ids)} ids, fhir_search found {len(obs)}: the two disagree")
            finish("search", [c], extra, f"{len(search_ids)} results, each a record id")

    if "fetch" in listed:
        if not search_ids:
            row("fetch", False, "no id to fetch: search returned none")
        else:
            calls, extra = [], []
            for rid in search_ids[:3]:
                c = Call("fetch", {"id": rid})
                calls.append(c)
                d = c.data if isinstance(c.data, dict) else {}
                try:
                    doc = json.loads(d.get("text") or "")
                except ValueError:
                    doc = None
                if c.data is not None and d.get("id") != rid:
                    extra.append("fetch answered a different id than it was given")
                elif c.data is not None and not (isinstance(doc, dict)
                                                 and f"{doc.get('resourceType')}/{doc.get('id')}" == rid):
                    extra.append("fetch text is not the record it names")
            finish("fetch", calls, extra, f"{len(calls)} ids from search fetched back")

    if "care_gaps" in listed:
        if pid is None:
            row("care_gaps", False, "no sample patient")
        else:
            # A one-patient tenant is a person's own account: no subject, as a
            # client would call it. More than one: name the patient.
            args = {} if len(patients) == 1 else {"subject": f"Patient/{pid}"}
            c = Call("care_gaps", args)
            evaluated, cited = [], [0]

            def look(v):
                if isinstance(v, dict):
                    if isinstance(v.get("evaluated"), bool):
                        evaluated.append(v["evaluated"])
                    if v.get("citation"):
                        cited[0] += 1
                    for x in v.values():
                        look(x)
                elif isinstance(v, list):
                    for x in v:
                        look(x)
                elif isinstance(v, str) and v.strip()[:1] in "{[":
                    try:
                        look(json.loads(v))
                    except ValueError:
                        pass
            look(c.data)
            # Limits: this fails on an explicit `evaluated: false` and on no
            # citation at all. An answer with no `evaluated` flags passes, and
            # one cited rule is enough; it does not prove every rule is cited.
            extra = []
            if False in evaluated:
                extra.append("the check says it was not evaluated")
            if c.data is not None and not cited[0]:
                extra.append("no recommendation carries a guideline citation")
            how = "no subject" if not args else "subject named"
            finish("care_gaps", [c], extra, f"{how}; {cited[0]} rules carry a guideline citation")

    for name in listed:
        if name not in FIXTURES:
            row(name, False, "listed, but no fixture here: a tool nobody reviewed for this path")
    for name in FIXTURES:
        if name not in listed:
            row(name, False, "has a fixture, but the server does not list it")

    # The unauthenticated health document is the same server's other face.
    health = MCP_URL.rsplit("/", 1)[0] + "/health"
    p = subprocess.run(["curl", "-sS", "-o", "-", "-w", "\n%{http_code}", health], capture_output=True)
    hbody, _, hcode = p.stdout.decode("utf-8", "replace").rpartition("\n")
    try:
        hparsed = json.loads(hbody)
    except ValueError:
        hparsed = None
    hleaks = scan("/health", hbody, hparsed)
    if hcode.strip() != "200":
        checks.append(("/health", False, f"HTTP {hcode.strip()}"))
    else:
        checks.append(("/health", not hleaks,
                       "; ".join(f"carries the {w} at {p_}" for w, p_ in hleaks) or "no engine address"))

    if not ENGINE:
        checks.append(("engine address", False,
                       "ENGINE_BASE_URL is not set, so the private address was not looked for"))
    else:
        tool_leaks = [x for x in leaks_seen if x[0] not in ("/health",)]
        checks.append(("engine address", not tool_leaks,
                       f"found {len(tool_leaks)} times across the answers above" if tool_leaks
                       else "in no answer, tools/list included"))
    if not TENANT_SCANNED:
        checks.append(("tenant id in a URL", False,
                       "the tenant id is shorter than 3 characters, so URLs were not scanned for it"))
    if tools_leaks:
        checks.append(("tools/list", False, "; ".join(f"carries the {w} at {p_}" for w, p_ in tools_leaks)))

    # One row per listed tool, plus one per fixture the server dropped.
    tool_rows = {r[0] for r in rows}
    if not set(listed) <= tool_rows:
        checks.append(("table", False, "a listed tool has no row"))

    width = max(len(n) for n, _, _ in rows + checks)
    lines = [f"  {'tool / check'.ljust(width)}  result  reason",
             f"  {'-' * width}  ------  ------"]
    for n, ok, reason in rows + [("", True, "")] + checks:
        if not n:
            lines.append("")
            continue
        lines.append(f"  {n.ljust(width)}  {'PASS' if ok else 'FAIL':6}  {reason}")
    text = "\n".join(lines)
    print(text)
    with open(os.environ["WT_TABLE"], "w") as fh:
        fh.write(text + "\n")
    failed = sum(1 for _, ok, _ in rows + checks if not ok)
    print(f"\n  {len(listed)} tools listed, {len(rows)} tool rows, {failed} rows failed")
    return 1 if failed else 0


if __name__ == "__main__":  # always, under `python3 -`; the tests import it instead
    try:
        sys.exit(main())
    except Exception as exc:  # noqa: BLE001 - name the type only, never a value
        print(f"  the A8 checker stopped: {type(exc).__name__}")
        sys.exit(3)
PY_TOOLS
a8=$?
case "$a8" in
  0) ok "every listed tool answered with content, and no answer carries the engine's address";;
  1) bad "at least one listed tool failed, or an answer carries the engine's address (table above)";;
  *) bad "the A8 checker did not finish (exit $a8)";;
esac
code=$(call fhir_commit_write '{"resource":{"resourceType":"Observation","status":"final"},"operation":"create","_stepUpToken":"forged"}')
case "$(jget result.content.0.text)" in *read-only*) ok "fhir_commit_write refused: a consent to read is not a consent to write";; *) bad "fhir_commit_write was not refused as read-only";; esac

# --- The refusal chain (§8.2) ---------------------------------------------------
step "R1  No credential: 401"
code=$(mcp - - "$INIT"); [ "$code" = "401" ] && ok "401" || bad "$code"
step "R2  A random string as bearer: 401 invalid_token"
code=$(mcp "not-a-token-$RANDOM" - "$INIT"); www=$(header WWW-Authenticate)
[ "$code" = "401" ] && ok "401" || bad "$code"
case "$www" in *invalid_token*) ok "error=invalid_token";; *) bad "no invalid_token in: $www";; esac
step "R3  A token minted at the same issuer for the FHIR audience, replayed here: 401 invalid_token (never 403)"
fhir_res="${issuer}/r6/fhir"
out=$(authorize_for "$fhir_res")
case "$out" in error:*) bad "could not mint a FHIR-audience token: ${out#error:}";;
*) IFS='|' read -r c2 s2 i2 v2 <<<"$out"; exchange "$c2" "$v2" "$fhir_res" >/dev/null; fhir_token=$(jget access_token)
   if [ -n "$fhir_token" ]; then code=$(mcp "$fhir_token" - "$INIT"); www=$(header WWW-Authenticate)
     [ "$code" = "401" ] && ok "401 (audience validation is real)" || bad "$code: a token for another audience was $( [ "$code" = 200 ] && echo ACCEPTED || echo 'answered with something other than 401')"
     case "$www" in *invalid_token*) ok "invalid_token";; *) bad "challenge lacks invalid_token: $www";; esac
   else bad "no FHIR-audience token to replay"; fi;;
esac
step "R4  Expiry is enforced at the resource"
printf '  \033[33mNOTE\033[0m needs a token older than OAUTH_TOKEN_TTL; covered by src/oauth-path.test.ts and the introspection suite, not repeated here\n'
step "R5  MCP_AUTH_TOKEN still returns the full tool list"
if [ -n "$MCP_AUTH_TOKEN" ]; then
  code=$(mcp "$MCP_AUTH_TOKEN" - "$INIT"); sid2=$(header Mcp-Session-Id)
  code=$(mcp "$MCP_AUTH_TOKEN" "$sid2" '{"jsonrpc":"2.0","id":2,"method":"tools/list"}')
  [ "$code" = "200" ] && ok "static token: tools/list 200" || bad "static token: $code (the lock was replaced, not added to)"
else printf '  \033[33mNOTE\033[0m MCP_AUTH_TOKEN not provided; skipped\n'; fi
step "R6  Boot without MCP_AUTH_TOKEN refuses to start"
printf '  \033[33mNOTE\033[0m a boot property; asserted in src/oauth-path.test.ts (R6) and src/step-up-gate.test.ts\n'
step "R7  MCP_OAUTH_ENABLED=false refuses an otherwise valid token"
printf '  \033[33mNOTE\033[0m needs a second deployment with the flag off; asserted in src/oauth-path.test.ts (R7)\n'
step "R8  Credentials in tool arguments reach Flask in no form"
code=$(call fhir_read '{"resource_type":"Patient","resource_id":"p-1","_tenantId":"victim-tenant","_stepUpToken":"forged","_authorization":"Bearer forged"}')
txt=$(jget result.content.0.text)
case "$txt" in *victim-tenant*|*forged*) bad "a tool-argument credential is echoed back: ${txt:0:160}";; *) ok "no argument credential surfaces in the answer (Flask-side audit rows are the second half: agent_id oauth:<client>, tenant desktop-demo)";; esac

# --- §9.4 browser readability -----------------------------------------------------
step "CORS  The preflight and the 401 are readable from a browser context"
code=$(req -X OPTIONS "$MCP_URL" -H 'Origin: https://claude.ai' -H 'Access-Control-Request-Method: POST')
[ "$code" = "204" ] && [ "$(header Access-Control-Allow-Origin)" = "*" ] && ok "OPTIONS 204 with ACAO *" || bad "preflight: $code ACAO '$(header Access-Control-Allow-Origin)'"
code=$(mcp - - "$INIT")
[ "$(header Access-Control-Allow-Origin)" = "*" ] && ok "401 carries ACAO *" || bad "401 without ACAO"
case "$(header Access-Control-Expose-Headers)" in *WWW-Authenticate*) ok "WWW-Authenticate exposed";; *) bad "WWW-Authenticate not exposed";; esac

step "Summary  Each listed tool, from A8 (tool names, counts and codes only: no record content)"
if [ -s "$table" ]; then cat "$table"; else printf '  A8 produced no table\n'; fi

printf '\n%s: %d assertions passed%s\n' "$( [ $fail -eq 0 ] && echo PASS || echo FAIL )" "$passed" "$( [ $fail -eq 0 ] && echo '' || echo ', at least one guarantee did not hold' )"
exit $fail
