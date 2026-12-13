---
features: [AI agents, MCP, PHI redaction, Audit trail, Step-up authorization, Human-in-the-loop, Multi-tenancy]
languages: [Python, TypeScript, Shell]
runtimes: [Docker]
---
# HealthClaw Guardrails in front of the WSO2 FHIR Server

The WSO2 FHIR Server holds the record. An AI agent talks to HealthClaw in
upstream-proxy mode in front of it. HealthClaw redacts on read, audits every
access, refuses writes without step-up, and holds anything irreversible for a
person.

```text
AI agent ──▶ agent-orchestrator ──▶ HealthClaw guardrails ──▶ WSO2 FHIR Server ──▶ Postgres
 (MCP)          :3001                    :5000                    :9090 (/fhir/r4)
                                           │
                                    PHI redaction
                                    Audit trail
                                    Step-up auth
                                    Action rail (human approval)
                                    Tenant-bound tokens
```

The WSO2 server is unmodified and still holds the complete, identified record.
Redaction is a property of the path the agent takes, not an edit to the data.

All data is synthetic. Every resource carries a `meta.tag` with code
`SYNTHETIC`, and the names are like "Maria Fakename".

## Prerequisites

1. Docker with Compose v2
2. `bash`, `curl`, `python3`, `openssl` on the host (for the scripts)
3. A checkout of this repository. The guardrails and the MCP server are built
   from it, not pulled (see *What this example does not show*). The WSO2 FHIR
   Server is built from its GitHub repository at `main`; set `WSO2_FHIR_REF` in
   `.env` to build a tag or branch instead. The first build takes a few minutes.

```bash
git clone https://github.com/aks129/HealthClawGuardrails.git
cd HealthClawGuardrails/examples/wso2-fhir-server-healthclaw-guardrails
```

## Run it

```bash
./scripts/init-env.sh        # writes .env with generated secrets (gitignored)
docker compose up -d --build   # add --pull to fetch the latest WSO2 main
./scripts/seed-wso2-fhir.sh  # 2 patients, 20 resources; safe to re-run
./scripts/walkthrough-wso2.sh     # the steps below, asserted
```

Host ports bind to `127.0.0.1`: the guardrails on 5000, the WSO2 FHIR Server on
9090, the MCP server on 3001. Override with `HEALTHCLAW_PORT`,
`FHIR_SERVER_PORT` and `MCP_PORT` in `.env`. macOS holds port 5000 for AirPlay
Receiver, so set `HEALTHCLAW_PORT=5099` there. The WSO2 port is published only
so the walkthrough can read around the guardrails and show what the record
holds. In a real deployment it is not reachable by the agent.

`seed-wso2-fhir.sh` writes PUT-by-id transaction bundles from
[`init-bundle/`](init-bundle/) straight to the WSO2 server, so a second run
replaces the same resources and adds none. Patients are `pat-maria-001`
(type 2 diabetes and hypertension, three prescriptions, a refill due) and
`pat-robert-002`.

**Dates are computed, not stored.** An earlier version of this data
hard-coded prescription `validityPeriod` dates. One ended, the refill flow
stopped working, and nothing in the code had changed. The files in
`init-bundle/` hold `@@D<offset>@@` markers (days from today) and the seed
script fills them in. Every prescription's validity window is 365 days from its
`authoredOn`.

There is a second harness in [`qa/`](qa/) that asserts the same properties as
Playwright tests:

```bash
cd qa && npm install
npx playwright test
```

It makes HTTP requests only. It opens no page, so it needs no browser download
and records no video, unlike the Aidbox example's suite. It reads secrets from
`../.env`.

## What each step shows

### 0. Is this the stack we think it is

```bash
curl http://localhost:5000/r6/fhir/health
```

`mode` must read `upstream`, and `checks.upstream.software` must read
`WSO2 FHIR Server`. If the upstream URL did not reach the container, the proxy
runs against its own SQLite store and every step below passes while proving
nothing about the WSO2 server. `walkthrough-wso2.sh` stops here if the mode is wrong.

### 1. The same read, with and without governance

Direct to the WSO2 server the record is fully identified:

```bash
curl http://localhost:9090/fhir/r4/Patient/pat-maria-001
```

Through HealthClaw, same resource. Reads are authenticated: `READ_AUTH_ENABLED`
is on, so a tenant header alone gets a 401. A trusted service mints a
tenant-bound token with the internal secret and hands it to the agent's
toolchain; the agent never holds the secret.

```bash
set -a; . ./.env; set +a
RT=$(curl -s -X POST http://localhost:5000/r6/fhir/internal/step-up-token \
  -H "X-Internal-Secret: $INTERNAL_TOKEN_MINT_SECRET" \
  -H 'Content-Type: application/json' \
  -d '{"tenant_id":"wso2-demo","scope":"read"}' | jq -r .token)

curl -H "X-Tenant-Id: wso2-demo" -H "X-Step-Up-Token: $RT" \
  http://localhost:5000/r6/fhir/Patient/pat-maria-001
```

The name is cut to initials, the birth date to a year, the identifier values
are removed, the phone becomes `[Redacted]`, and the street address is gone.
`walkthrough-wso2.sh` asserts on the distinctive values themselves, and first
asserts it received a Patient, because a refusal contains no PHI and "no PHI in
the response" passes on a refusal.

### 2. The read left a record

```bash
curl -H "X-Tenant-Id: wso2-demo" -H "X-Step-Up-Token: $RT" \
  "http://localhost:5000/r6/fhir/AuditEvent?_count=100"
```

An AuditEvent naming the tenant, the agent, the resource and the time, with no
PHI in it.

### 3. A write is refused without step-up

A bare write, a write with only `X-Human-Confirmed`, and a write with a
read-scoped token are all refused (428 / 401 / 401). The walkthrough then counts
the Observations on the WSO2 server, around the proxy, before and after, and
requires the count to be unchanged. A proxy reporting its own refusal says
nothing about what was stored.

`X-Human-Confirmed` is set by the caller. It is not a human gate and this
example does not rely on it (see [#214](https://github.com/aks129/HealthClawGuardrails/issues/214)).

### 4. Cross-tenant reads are refused

A token minted for `wso2-demo` and presented for `other-tenant` gets a 401, as
does a read with no token. The protection is the binding of the token to its
tenant. It is not a partition of the data; see below.

### 5. The action rail

The human gate is the action rail. The agent proposes (201). `commit` only
submits (202 `awaiting_confirmation`). Approval needs a separate single-use
credential bound to that action, minted with the internal secret. The agent's
own write token on `/confirm` gets 401, and the action stays
`awaiting_confirmation`. The example does not approve it: `phone-call` has no
executor here, so a person's approval would end in "No executor for kind".

### 6. `Observation/$lastn` and `$stats`

HealthClaw answers both from the WSO2 server. `$lastn` is forwarded; the WSO2
server implements it. For `$stats`, HealthClaw searches the server's
Observations and aggregates them itself, so the answer is redacted, filtered and
audited the same way whatever the server supports. Only the aggregate is
returned. A result over 999 Observations is refused with 422 instead of being
summarised from a partial page.

Before this change both read only HealthClaw's local store and returned an empty
result over any upstream.

### 7. What the agent actually connects to

```bash
curl -X POST http://localhost:3001/mcp -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list"}'
# 401
```

With `Authorization: Bearer $MCP_AUTH_TOKEN` the same call succeeds (26 tools).
Over HTTP the caller supplies `X-Tenant-Id` and `X-Step-Up-Token` on each
request: a read-scoped token for read tools, a write token for write tools. The
walkthrough calls `fhir_read` and checks the Patient comes back redacted, and
calls `action_propose` without a token and checks it is refused. Initialize
first and send the `Mcp-Session-Id` response header on later calls.

## How the services are wired

```yaml
guardrails:
  environment:
    FHIR_UPSTREAM_URL: http://fhir-server:9090/fhir/r4
    FHIR_LOCAL_BASE_URL: http://localhost:5000/r6/fhir
    READ_AUTH_ENABLED: "true"
agent-orchestrator:
  environment:
    FHIR_BASE_URL: http://guardrails:5000/r6/fhir   # the guardrails, never the WSO2 server
```

`FHIR_LOCAL_BASE_URL` makes HealthClaw rewrite the WSO2 base URL out of every
response. `migrate` and `seed-demo` are one-shots that run before the web
process, as in the repository's own `docker-compose.yml`.

## What this example does not show

- **Upstream data is not partitioned by tenant or patient.** `pat-robert-002`
  is not hidden from a caller holding a valid token for another tenant. The
  only cross-tenant protection is the token-to-tenant binding. Per-patient
  scoping is not enforced in upstream mode.
- **The WSO2 server runs without auth here, and the proxy sends it no
  credential.** Anything that can reach port 9090 bypasses every guardrail.
  Keep it on the compose network in a real deployment.
- **Patient search by name does not work through HealthClaw.** `name`, `given`
  and `family` are not in the supported-parameter list, so they are ignored
  (with a warning entry) or refused under `Prefer: handling=strict`. Read by id.
- **`Patient/$everything` is not exposed by HealthClaw.**
- **Images are built from the checkout, not pulled.** The published
  `healthclaw-guardrails` images predate the `$lastn` / `$stats` change.
- **Redaction is a compensating control, not a de-identification
  determination.** A rare diagnosis with an unusual date sequence is not made
  unlinkable by masking a name.
- **No conformance grade for this stack.** `/r6/fhir/$conformance` on this
  deployment reports `local(test-client)`, Grade A 7/7: it grades the in-process
  local profile, not the WSO2 upstream, so the number says nothing about this
  setup and the example does not quote it. Calling it here also wrote
  synthetic probe Patients and Observations to the WSO2 server (the Patient
  count went from 2 to 8 in our run), so do not point it at a server whose
  contents you want to keep.

## Links

- HealthClaw Guardrails: <https://github.com/aks129/HealthClawGuardrails> (MIT)
- WSO2 FHIR Server: <https://github.com/wso2/fhir-server>
