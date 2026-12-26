<div align="center">

<img src=".github/assets/healthclaw-logo.png" alt="HealthClaw — AI-Powered Healthcare Intelligence" width="440">

# HealthClaw Guardrails

### The open-source security layer between AI agents and clinical data.

*FHIR standardized how health data is structured. MCP standardized how AI connects to tools.*
***Nobody standardized the guardrails in between. This project does.***

<a href="https://healthclaw.io/#demo"><img src=".github/assets/healthclaw-2.0-demo-preview.jpg" alt="HealthClaw 2.0 demo video preview" width="640"></a>

**[▶ Watch the 90-second demo](https://healthclaw.io/#demo)**<br/>
<sub>All records are synthetic. The chat ran on a third-party model, best of four takes. No clinician has signed off yet. [How it was made](docs/video/2.0-demo/disclosures.md).</sub>

<a href="https://careagents.cloud/beta#overview"><img src=".github/assets/careagents-demo-preview.jpg" alt="CareAgents overview video preview" width="640"></a>

**[▶ Watch CareAgents, the consumer app built on HealthClaw (96 seconds)](https://careagents.cloud/beta#overview)**<br/>
<sub>All records are synthetic. Narration and music are AI-generated. Recorded on a pre-release build. Calls and booking, shown as "coming next", are not built.</sub>

<br/>

<!-- Project -->
[![Release](https://img.shields.io/badge/release-v2.1.0-f97316?style=flat-square)](https://github.com/aks129/HealthClawGuardrails/releases)
[![License](https://img.shields.io/badge/license-MIT-2dd4bf?style=flat-square)](LICENSE)
[![CI](https://img.shields.io/github/actions/workflow/status/aks129/HealthClawGuardrails/ci.yml?branch=main&style=flat-square&label=CI&logo=github)](https://github.com/aks129/HealthClawGuardrails/actions/workflows/ci.yml)
[![Code size](https://img.shields.io/github/languages/code-size/aks129/HealthClawGuardrails?style=flat-square&color=0ea5e9)](https://github.com/aks129/HealthClawGuardrails)

<!-- Community metrics -->
[![Stars](https://img.shields.io/github/stars/aks129/HealthClawGuardrails?style=flat-square&logo=github&color=eab308)](https://github.com/aks129/HealthClawGuardrails/stargazers)
[![Forks](https://img.shields.io/github/forks/aks129/HealthClawGuardrails?style=flat-square&logo=github&color=8b5cf6)](https://github.com/aks129/HealthClawGuardrails/network/members)
[![Issues](https://img.shields.io/github/issues/aks129/HealthClawGuardrails?style=flat-square&logo=github&color=ef4444)](https://github.com/aks129/HealthClawGuardrails/issues)
[![Contributors](https://img.shields.io/github/contributors/aks129/HealthClawGuardrails?style=flat-square&color=14b8a6)](https://github.com/aks129/HealthClawGuardrails/graphs/contributors)
[![Last commit](https://img.shields.io/github/last-commit/aks129/HealthClawGuardrails?style=flat-square&color=64748b)](https://github.com/aks129/HealthClawGuardrails/commits/main)

<!-- Stack & scope -->
[![Tests](https://img.shields.io/badge/tests-7%2C000%2B%20Python%20%2B%20170%2B%20Node-22c55e?style=flat-square)](#testing)
[![MCP tools](https://img.shields.io/badge/MCP%20tools-29-6366f1?style=flat-square&logo=anthropic)](#mcp-tools-29)
[![FHIR](https://img.shields.io/badge/FHIR-R4%20US%20Core%20v9-0ea5e9?style=flat-square)](#fhir-version-support)
[![Guardrail conformance](https://img.shields.io/endpoint?url=https%3A%2F%2Fapp.healthclaw.io%2Fr6%2Ffhir%2F%24conformance%3Fformat%3Dshields&style=flat-square)](#what-this-grade-means-and-what-it-doesnt)
[![Glama score](https://glama.ai/mcp/servers/aks129/HealthClawGuardrails/badges/score.svg)](https://glama.ai/mcp/servers/aks129/HealthClawGuardrails)
[![Python](https://img.shields.io/badge/python-3.11%2B-3776AB?style=flat-square&logo=python&logoColor=white)](pyproject.toml)
[![Docker](https://img.shields.io/badge/docker-compose-2496ED?style=flat-square&logo=docker&logoColor=white)](#docker)

<br/>

**[Quick Start](#quick-start)** · **[MCP Tools](#mcp-tools-29)** · **[Recipes](docs/recipes/)** · **[Roadmap](ROADMAP.md)** · **[Claude Plugin](#install-as-a-claude-plugin)** · **[Architecture](#what-it-does)** · **[healthclaw.io](https://healthclaw.io)** · **[Contributing](CONTRIBUTING.md)** · **[Dev Guide](docs/development.md)**

</div>

---

> **What it is:** an open reference implementation of the FHIR × MCP guardrail layer — PHI redaction,
> immutable audit, step-up auth, and tenant isolation — that sits between *any* AI agent and *any* FHIR
> server. Built in the open as a community project, MIT-licensed. Not a product, not a pitch: if the
> pattern is useful, take it; if it's wrong, tell us or fix it.

**This is a community effort.** It's most useful when implementers, clinicians, and standards folks poke holes in it. Issues, PRs, and "you got the SDC extraction wrong" critiques are all welcome — start with **[CONTRIBUTING.md](CONTRIBUTING.md)** and the **[Code of Conduct](CODE_OF_CONDUCT.md)**.

**At a glance:** v2.1.0, with 29 MCP tools.
**[CareAgents](https://careagents.cloud)** is the hosted consumer app: passkey sign-in, advisors, and chat on the web. iMessage works where it's offered; Telegram is not open in the beta.
Two rails run end to end — real-world actions behind a provably out-of-band gate, and forms (`$populate` → human review → provenance PDF).
Standards: FHIR R4 US Core v9 and R6 v6.0.0-ballot3, HL7 SDC forms, NQF 0018.
Operations: lab interpreter (`$interpret`), care-gaps reminders (`$care-gaps`) with an embedded MCP-App view, and ChatGPT-connector `search`/`fetch`.
Connectors: Fasten TEFCA, HealthEx, HBO, Flexpa, Epic, MEDENT, Open Wearables, SMART Health Links.
Also a Claude Code plugin and OpenAI/Gemini adapters.

## How it stops unauthorized or irreversible agent actions

A short map for a reviewer. Each line links to the detail and to something you can run.

**The problem.** An AI agent connected to a health record can read more than it needs and write what nobody approved. It can also start things that cannot be undone, such as a text message or a submitted form. Most FHIR MCP servers hand the agent the record and the write path as they are.

**The approach.** The agent gets a narrower path than the person it works for:

- **It reads less.** Names, identifiers, addresses and birth dates are redacted before the model sees a record. Reads and writes leave an audit record. Pinned by [`tests/test_claimed_properties_are_pinned.py`](tests/test_claimed_properties_are_pinned.py) (search and read redaction, a read's own audit event), and per write route by the audit column in [`tests/test_write_guard_matrix.py`](tests/test_write_guard_matrix.py).
- **It cannot write on its session alone.** Each write needs a separate, tenant-bound step-up token that expires in five minutes. Expiry is pinned in `tests/test_claimed_properties_are_pinned.py`; a write without a token is refused in the conformance test.
- **It cannot approve its own action.** For a real-world action the agent can only *propose*. `commit` submits the action and returns HTTP 202. Nothing runs until a person approves on a separate page, with a single-use credential bound to a digest of the exact payload they were shown. If the payload changes after they saw it, the approval does not match. Pinned by [`tests/test_human_gate_payload_digest.py`](tests/test_human_gate_payload_digest.py) (a changed payload is refused) and [`tests/actions/test_confirmations.py`](tests/actions/test_confirmations.py) (the credential is consumed once).
- **It fails loudly.** An action kind with no working executor ends as `failed`, not as a simulated success. A decline is recorded as a decline. Pinned by [`tests/actions/test_free_text_calls_cannot_dial.py`](tests/actions/test_free_text_calls_cannot_dial.py) and [`tests/actions/test_decline_is_a_state.py`](tests/actions/test_decline_is_a_state.py).
- **It stays in its tenant.** A record is not readable from another tenant. Pinned by the tenant-isolation property in [`tests/test_guardrail_conformance.py`](tests/test_guardrail_conformance.py).

**What can run today.** Form filling runs end to end. Text messages run only on a server with a provider configured. Phone calls can be proposed, but no call executor is registered. The approval page offers no Approve for a call, an approval sent another way ends as `failed`, and nothing dials.

**Evidence you can check.**

- Live self-test, no key needed: `curl "https://app.healthclaw.io/r6/fhir/\$conformance?format=text"` ([what the grade covers](#what-this-grade-means-and-what-it-doesnt)).
- The same seven properties as a CI test: [`tests/test_guardrail_conformance.py`](tests/test_guardrail_conformance.py).
- Which control guards which write route, as one table: [`tests/test_write_guard_matrix.py`](tests/test_write_guard_matrix.py).
- The propose, commit, approve, execute sequence: [`tests/test_actions_routes.py`](tests/test_actions_routes.py).
- The guardrails in front of a real FHIR server, each property asserted: [Aidbox example](examples/aidbox-healthclaw-guardrails/).
- Mistakes this codebase has already made, with what each cost: [defect catalogue](docs/defect-catalogue.md).
- The `python-tests` job runs `pytest tests/` on every pull request ([`ci.yml`](.github/workflows/ci.yml)); the badge above carries the count.

**Where it falls short.** The full list is under [Known Limitations](#known-limitations). The three that matter most here:

- Direct clinical FHIR writes do not have a real human gate. They wait for an `X-Human-Confirmed` header, and the caller sets that header itself ([#214](../../issues/214)). Only the action rail has the out-of-band approval.
- A step-up token works for several writes inside its five minutes. It is not single-use. No test pins this; validation does not consume the token's nonce unless a caller asks it to (`r6/stepup.py`).
- The conformance grade is a self-test on synthetic data. No third party has audited this, and no clinician has signed off.

## Try it in 60 seconds — no clone, no keys

The hosted demo runs synthetic data behind the full guardrail stack:

```bash
# Watch the deployment grade its own guardrails (PHI redaction, audit, step-up, ...):
curl "https://app.healthclaw.io/r6/fhir/\$conformance?format=text"
```

Point any MCP client at the **public demo server** — URL `https://mcp-demo-production-ee2c.up.railway.app/mcp`,
no key required — then ask: *"Search my health records for lab results and explain them in plain
language."* The demo server is unauthenticated but hard-pinned to a synthetic demo tenant, so it can
only ever serve fake data. A separate **production endpoint** (`mcp-server-production-5112`) requires a
deployment-scoped `Authorization: Bearer <token>` — real records stay behind auth, always. Hosted
connectors cannot attach that header, so the demo URL above is the one to paste.
One-command installs:
`gemini extensions install https://github.com/aks129/HealthClawGuardrails` ·
`claude plugin marketplace add aks129/HealthClawGuardrails` ·
skills on [ClawHub](https://clawhub.ai/aks129/skills/fhir-r6-guardrails)

**Non-developer?** Step-by-step guides for Claude (web/desktop/phone), Perplexity,
ChatGPT, Grok, Meta Muse and Telegram — plus a 10-minute demo script — in [docs/quickstarts/](docs/quickstarts/README.md).

**Listed in:** [Official MCP Registry](https://registry.modelcontextprotocol.io) (`io.github.aks129/healthclaw-guardrails`) ·
[Glama](https://glama.ai/mcp/servers/aks129/HealthClawGuardrails) ([hosted connector](https://glama.ai/mcp/connectors/io.github.aks129/healthclaw-guardrails)) ·
[ClawHub](https://clawhub.ai/aks129/skills/fhir-r6-guardrails) (14 skills) ·
Gemini CLI Extensions · agent-skills discovery at [`/.well-known/agent-skills/`](https://healthclaw.io/.well-known/agent-skills/index.json)

## Release highlights

Full notes live in **[Releases](https://github.com/aks129/HealthClawGuardrails/releases)**.

| Version | Highlights |
| --- | --- |
| **v2.1.0** | **The check-in release** ([notes](docs/releases/2.1.0.md)): a `checkin` export answers a SMART Health Check-in request with US Core records, reached only by a one-use step-up token bound to its audience and the agreed items · insurance member, group and plan IDs in that export only, after consent · only allow-listed US Core and C4DIC profile claims leave the engine · step-up tokens refused outside their scope and audience · each record carries a code-only source tag · "no known allergy" is quoted as a recorded entry, never inferred · **CareAgents**: invite-only beta, patient connect journey, one assistant per person, iMessage by text, and a check-in web wallet behind a flag |
| **v2.0.0** | **The synthetic-beta release** ([notes](docs/releases/2.0.0.md)): guardrails on by default, Grade A held, and the docs claim only what is true on `main`. What is *not* in 2.0 is listed there: the #214 header gate, the MCP OAuth connector (off), the Curatr fix rail (dark), invite-only real records · **action rail**: the approval binds a digest of the payload the person saw, every kind has an approve page, and a decline is recorded as one · **redaction sweep**: identifier values removed, write responses redacted, surviving free text stripped · **Runs in front of a real FHIR server.** The proxy now authenticates to an upstream FHIR server with its own client credential, so an agent never holds one — with a runnable [Aidbox example](examples/aidbox-healthclaw-guardrails/) that stands the guardrails in front of Aidbox and asserts each property rather than narrating it · **access kernel** — `r6.access` becomes the one tenant reader, step-up gate, audit call and FHIR exit, adopted blueprint by blueprint · **security**: a caller-supplied seed bundle takes the ingest gate, not the mint gate (an unauthenticated write path, found and closed) · **MCP**: an expired session returns 404, so a client re-initializes instead of failing · **demo data**: multi-year synthetic blood-pressure history and a server-rendered trend chart, with home and clinic readings modelled distinctly · a [defect catalogue](docs/) wired into the PR gate, and drift guards that replay the published example's own claims against the running app |
| **v1.9.0** | **[CareAgents](https://careagents.cloud) — the hosted consumer experience**: sign up with a passkey, connect records through a pluggable connector marketplace (Fasten, Apple Health via Open Wearables, sample data), and spin up a guardrailed health agent reachable on web, Telegram, and iMessage · **advisor registry** — specialties ported from SmartHealthConnect (healthy-habits, care-completion, medication-refills, diet-exercise) as prompt-blocks over the guarded tool set, deferred ones honestly labeled · **versioned informed consent** enforced server-side (HTTP 428) before any real-record connection · **forms rail ships end-to-end** — `$populate` → per-item human review (NKA never inferred) → provenance-stamped PDF → signed expiring link · **error fidelity is conformance property seven (Grade A = 7/7)**, hardened across both MCP transports with a Python↔TypeScript drift guard · **MCP Apps** — care-gaps results embed an engine-served UI (`text/html; profile=mcp-app`) whose only fetch target is the guarded operation · security pass: fail-closed prod config, authenticated tenant reads, MCP transport auth, Alembic · SmartHealthConnect archived (skills frozen at v1.2.0; advisors are the live successors) |
| **v1.8.0** | **Real-actions foundation** — an agent can *propose* a real-world action (call, SMS, form) but `commit` only *submits* it (HTTP 202); execution happens through a separate approval that requires a single-use step-up credential and an expiry-guarded atomic claim, so the agent's own toolchain can never approve its own action (the action rail no longer accepts the spoofable `X-Human-Confirmed` header; direct FHIR writes still do, a known gap tracked in [#214](../../issues/214)) · **`ActionExecutor` plugin registry** — add a real-world capability behind the full guardrail rail in ~50 lines, no core changes ([extend it](ROADMAP.md#extending-the-action-rail)) · mandatory red-flag emergency screen; fail-loud rails (no silent simulation) · **durable execution** — attempt ledger, provider reconciliation, external-tick reaper, append-only action-event log · **reliability floor** — config preflight (`GET /r6/ops/preflight`), Postgres CI lane, MCP fetch timeouts, poller 409-storm detection, source-aware resource identity `(tenant, type, id)`, Fasten hardening + zombie-job reaper · public [ROADMAP](ROADMAP.md) + contributor on-ramp · fixes: upstream FHIR error fidelity, quality measures default to current year |
| **v1.7.0** | Preventive care-gaps engine (`Patient/$care-gaps`, USPSTF/ACIP/ADA + eCQM crosswalk) · patient connect flow: identity-verified Fasten onboarding mints a webhook-gated, read-scoped 30-day agent token · prescription transfer requests (`rx_transfer_request`, Schedule II refused; since retired, the route answers 410) — 29 MCP tools · [per-agent quickstarts](docs/quickstarts/) (Claude/Perplexity/ChatGPT/Telegram) · HBO export→FHIR converter + embedded-XML PHI scrubber · hardening: fail-closed webhook verify, scoped tokens, serverless write guard, live-path contract tests · clinical fixes: SNOMED diabetes detection, inclusive panic thresholds, one-sided-range honesty |
| **v1.6.0** | Lab reference-range interpreter (`Observation/$interpret`) · NQF 0018 quality measure (`Measure/$evaluate-measure`) · [any-agent-framework adapters](docs/recipes/any-agent-framework.md) (OpenAI/Gemini) · [Medplum-in-front recipe](docs/recipes/healthclaw-in-front-of-medplum.md) · SMBP triage on 2025 AHA/ACC · ruff lint gate · all dependency advisories remediated |
| v1.5.0 | Read-auth hardening (tenant reads authenticated, not just scoped) · HL7 SDC forms — `$populate` / `$extract` |
| v1.4.0 | Six health-data connectors (Fasten TEFCA, HealthEx, Health Bank One, Flexpa, Epic, MEDENT) behind one guardrail stack |
| v1.3.0 | Wearables → FHIR Observations (8 providers, LOINC/UCUM mapping, device Provenance) |
| v1.2.0 | Compiled Truth — current state + append-only Provenance trail per resource |

## What It Does

This is a **vendor-neutral guardrail proxy** that sits between any AI agent and any FHIR server. Every request passes through:

- **PHI redaction** — Names truncated to initials, identifier values removed (system and type kept), addresses stripped, birth dates truncated to year
- **Immutable audit trail** — Every read/write logged with tenant, agent, timestamp
- **Step-up authorization** — HMAC-SHA256 tokens required for writes
- **Human-in-the-loop** — real-world actions (calls, SMS, forms): `commit` only *submits*. Execution requires a **provably out-of-band** single-use approval bound to the action, which the agent's own toolchain cannot satisfy. Direct clinical FHIR writes answer HTTP 428 until an `X-Human-Confirmed` header is present. The caller sets that header, so it is not a human gate: a known gap tracked in [#214](../../issues/214)
- **Tenant isolation** — Every query scoped to tenant, cross-tenant access blocked
- **Medical disclaimers** — Injected on all clinical resource reads
- **Compiled Truth** — Current state + append-only evidence trail for every resource

```text
AI Agent ──▶ MCP Server ──▶ Guardrail Proxy ──▶ Any FHIR Server
                              ↓                    (HAPI, Epic,
                         PHI redaction              Medplum, etc.)
                         Audit trail
                         Step-up auth
                         Approval (action rail)
```

### How it differs from a plain FHIR MCP server

| | Typical FHIR MCP server | HealthClaw |
| --- | --- | --- |
| Redaction before the model | Returns the record as the server stores it | Before the agent sees the record: names cut to initials, identifier values removed, addresses stripped, birth dates cut to the year |
| Audit of every access | Left to the FHIR server behind it | Every read and write records an AuditEvent, with a PHI-free detail |
| Step-up for writes | The session credential covers writes | Each write needs a tenant-bound HMAC step-up token |
| Out-of-band approval for calls, texts and forms | Not in scope | The agent only proposes. A person approves on a separate page, bound to the payload they were shown |
| Tenant isolation | One credential, one view of the server | Every query is scoped to a tenant; cross-tenant access is refused |

Direct clinical FHIR writes are the exception to the approval row: they still gate on a header the caller sets ([#214](../../issues/214)).

## Prove it: guardrail conformance

The guardrails are **verifiable, not marketing.** A runnable harness probes any
deployment with synthetic data and emits a scorecard across all seven properties —
run it against your own instance (or ours):

```bash
python scripts/guardrail_conformance.py \
  --base-url https://app.healthclaw.io --tenant desktop-demo \
  --step-up-token "$(mint a token via POST /r6/fhir/internal/step-up-token)"
```

```text
HealthClaw Guardrail Conformance — https://app.healthclaw.io [tenant=desktop-demo]
  Grade: A   (7/7 properties)
  [PASS] PHI Redaction            [PASS] Human-in-the-Loop
  [PASS] Immutable Audit Trail    [PASS] Tenant Isolation
  [PASS] Step-Up Authorization    [PASS] Medical Disclaimers
  [PASS] Error Fidelity — A (local-fhir-only)
```

"Human-in-the-Loop" is the grader's name for the property. It checks the HTTP 428 on a clinical write without the confirmation header, not that a person approved ([#214](../../issues/214)).

Or hit the **one-URL self-test** on any running deployment — no token needed, it
self-tenants internally and returns 200 at Grade A (503 otherwise):

```bash
curl "https://app.healthclaw.io/r6/fhir/\$conformance?format=text"
```

The local FHIR profile is Grade A: unsupported local-search inputs are rejected
or reported according to `Prefer: handling`, and every failure path is audited.
The same harness runs against the Flask test client as a **CI baseline**
(`tests/test_guardrail_conformance.py`). `--json` emits a machine-readable
report; `--mcp-url` additionally grades MCP `tools/call` error signaling as a
separate profile. For an authenticated MCP deployment, set `MCP_AUTH_TOKEN` or
pass `--mcp-auth-token`. Library API:
`from r6.conformance import LiveProbeClient, ProbeContext, run_conformance`.

### What this grade means (and what it doesn't)

The grade covers the **HealthClaw guardrail layer only** — a self-test of the
seven properties against synthetic data it just created. It is **not** a HIPAA
Security Rule assessment, a third-party audit, or a penetration test of your
deployment: infrastructure, BAAs, encryption at rest/in transit, and access
controls remain the deployer's responsibility (see
[Known Limitations](#known-limitations)). Because the harness is
deployment-agnostic, a third party *can* run it against any instance as one
input to a real assessment — it does not substitute for one. The report states
this scope itself in every output format.

## Install as a Claude Plugin

HealthClaw ships as a Claude Code plugin marketplace. Two plugins are available:

```bash
# Add the marketplace
claude plugin marketplace add aks129/HealthClawGuardrails

# Install the FHIR guardrail plugin (this repo)
claude plugin install healthclaw-guardrails@healthclaw-marketplace

# Install the personal-health companion plugin (frozen — upstream archived)
claude plugin install smarthealthconnect@healthclaw-marketplace
```

| Plugin | Skills | Source |
| --- | --- | --- |
| `healthclaw-guardrails` | curatr, fasten-connect, fhir-r6-guardrails, fhir-upstream-proxy, healthex-export, phi-redaction | [aks129/HealthClawGuardrails](https://github.com/aks129/HealthClawGuardrails) |
| `smarthealthconnect` | care-completion, diet-exercise, healthy-habits, kids-health, medication-refills, research-monitor | [aks129/SmartHealthConnect](https://github.com/aks129/SmartHealthConnect) *(archived — skills frozen at v1.2.0; live successors are CareAgents advisors)* |

Each skill is auto-discoverable — Claude loads it when your prompt matches the skill's trigger phrases (e.g. "check my care gaps", "redact this bundle", "run Curatr on my conditions").

**Not on Claude/MCP?** The same 28 guardrailed tools run on OpenAI, Gemini, LangChain, or plain HTTP via the framework-neutral bridge in [`adapters/`](adapters/) — see [Recipe: run HealthClaw tools on any agent framework](docs/recipes/any-agent-framework.md). Guardrails stay server-side, so no framework can bypass them.

## Quick Start

```bash
# Install dependencies
uv sync

# Apply deterministic database migrations
STEP_UP_SECRET=your-secret uv run flask --app main init-db
STEP_UP_SECRET=your-secret uv run flask --app main seed-demo --tenant-id desktop-demo

# Run (local mode with SQLite)
STEP_UP_SECRET=your-secret python main.py

# Run with upstream FHIR server
FHIR_UPSTREAM_URL=https://hapi.fhir.org/baseR4 STEP_UP_SECRET=your-secret python main.py

# Open browser
open http://localhost:5000            # Landing page with live demo
open http://localhost:5000/r6-dashboard  # Interactive dashboard
```

### Docker

```bash
docker-compose up -d --build

# macOS note: port 5000 conflicts with AirPlay Receiver — remap with:
# HOST_PORT=5050 docker-compose up -d --build

# Services:
# - fhir-mcp-guardrails (Flask, port 5000)
# - agent-orchestrator (MCP server, port 3001)
# - redis (port 6379)
```

## MCP Tools (29)

Tool names use underscores (not dots) for Claude Desktop / MCP client compatibility.

**Read tools** (no step-up for public tenants):

| Tool | Description |
| --- | --- |
| `context_get` | Retrieve pre-built context envelopes |
| `fhir_read` | Read a FHIR resource (redacted) |
| `fhir_search` | Search with patient, code, status, date filters |
| `fhir_validate` | Structural validation |
| `fhir_stats` | Observation statistics (count/min/max/mean) |
| `fhir_lastn` | Most recent N observations per code |
| `fhir_interpret_labs` | Lab reference-range interpretation (`$interpret`) — decision support, not diagnosis |
| `care_gaps` | Preventive-care gaps (`$care-gaps`) — what the guideline recommends for each screening or vaccine, with its citation where one is on file, and whether the connected records hold a matching entry in time. Decision support, not a diagnosis or directive |
| `guardrail_conformance` | Run the guardrail conformance self-test — graded A–F scorecard across all seven properties |
| `fhir_permission_evaluate` | R6 Permission access control evaluation |
| `fhir_subscription_topics` | List available SubscriptionTopics |
| `questionnaire_populate` | SDC `$populate` — pre-fill a Questionnaire for a subject |
| `curatr_evaluate` | Evaluate a FHIR resource for data quality issues |
| `action_status` | Poll a real-world action (call/SMS) |
| `search` | Search by FHIR search string over the same endpoint as `fhir_search`; returns `{id, title}` per match plus `url` on the token path (the signed-in path omits `url`). Redacted and audited by the engine |
| `fetch` | Fetch one record by `ResourceType/id` over the same endpoint as `fhir_read`; returns `{id, title, text, metadata}` plus `url` on the token path (the signed-in path omits `url`). Redacted and audited by the engine |

**Write tools** (require step-up token):

| Tool | Description |
| --- | --- |
| `fhir_propose_write` | Validate + preview without committing |
| `fhir_commit_write` | Commit with step-up auth. Clinical writes also wait for the `X-Human-Confirmed` header, which the caller sets ([#214](../../issues/214)) |
| `questionnaire_extract` | SDC `$extract` — extract resources from a completed QuestionnaireResponse |
| `curatr_apply_fix` | Apply patient-approved fixes with Provenance tracking |
| `action_propose` / `action_commit` | Propose / commit a real-world SMS. A phone call can still be proposed but is not placed: an approved one ends failed |
| `rx_transfer_request` | Retired: the server answers 410 and proposes nothing |
| `shl_generate` | Generate an encrypted SMART Health Link (QR). Off by default: withheld from `tools/list` and refused unless `MCP_ENABLE_SHL_GENERATE=true` |

**Utility tools:**

| Tool | Description |
| --- | --- |
| `fhir_get_token` | Issue a 5-minute step-up token (call before any write) |
| `fhir_seed` | Seed a tenant with demo Patient + Observations + Condition |
| `fhir_compiled_truth` | Current state + Provenance evidence timeline |

All tools add `_mcp_summary` with reasoning, clinical context, and limitations.

## Guardrail Demo

The 6-step demo at `/r6/fhir/demo/agent-loop` shows the full guardrail sequence:

1. **PHI Redaction** — Agent reads a patient, receives redacted data
2. **$validate Gate** — Agent proposes an Observation, validated before write
3. **Permission Deny** — No Permission rule exists, access denied with reasoning
4. **Permission Permit** — Permit rule created, re-evaluation succeeds
5. **Step-up + confirmation header** — Write requires a token and the `X-Human-Confirmed` header. The caller sets that header, so it is not a human gate ([#214](../../issues/214))
6. **Commit + Audit** — Write succeeds, full audit trail generated

## Comparison

| Feature | This Project | AWS HealthLake MCP | Medplum MCP | Raw FHIR API |
| --- | --- | --- | --- | --- |
| Works with any FHIR server | Yes | HealthLake only | Medplum only | N/A |
| PHI redaction on reads | Yes | No | No | No |
| Immutable audit trail | Yes | CloudTrail (separate) | Partial | No |
| Step-up auth for writes | Yes | IAM (separate) | Medplum auth | No |
| Out-of-band human approval | Action rail only ([#214](../../issues/214)) | No | No | No |
| Permission $evaluate (R6) | Yes | No | No | No |
| Setup time | 10 seconds | 30+ minutes | 15+ minutes | Varies |

## FHIR Version Support

| Version | Profile | Status | Resources |
| --- | --- | --- | --- |
| R4 | US Core v9 | **Stable** | Patient, Condition, AllergyIntolerance, Immunization, MedicationRequest, Procedure, DiagnosticReport, CarePlan, CareTeam, Goal, DocumentReference, Coverage, ServiceRequest, Location, Organization, Practitioner, PractitionerRole, RelatedPerson, Specimen, FamilyMemberHistory |
| R6 | v6.0.0-ballot3 | Experimental | Permission, SubscriptionTopic, DeviceAlert, NutritionIntake, DeviceAssociation, NutritionProduct, Requirements, ActorDefinition |

Both R4 and R6 resources flow through the same guardrail stack (PHI redaction, audit, step-up auth, tenant isolation). R6 ballot resources may change before final release.

## Testing

```bash
# Python tests; the badge counts test functions, not parametrized cases (action-rail, SDC, quality, labs, ops and CareAgents suites among them)
uv run python -m pytest tests/ -v
uv run python -m pytest tests/test_r6_routes.py::test_name -v   # single test

# MCP server tests
cd services/agent-orchestrator && npm ci && npm test

# Playwright end-to-end tests (UI + API, requires Flask on :5000)
cd e2e && npm ci && npx playwright install --with-deps chromium && npm test
cd e2e && npm run test:headed    # headed browser
cd e2e && npm run test:ui        # interactive UI mode
```

## API Endpoints

| Endpoint | Method | Description |
| --- | --- | --- |
| `/r6/fhir/metadata` | GET | CapabilityStatement |
| `/r6/fhir/health` | GET | Liveness probe (reports upstream status) |
| `/r6/fhir/{type}` | POST | Create resource (requires step-up) |
| `/r6/fhir/{type}` | GET | Search resources |
| `/r6/fhir/{type}/{id}` | GET | Read resource (redacted) |
| `/r6/fhir/{type}/{id}` | PUT | Update resource (requires step-up + ETag) |
| `/r6/fhir/{type}/$validate` | POST | Validate resource |
| `/r6/fhir/Questionnaire[/{id}]/$populate` | POST | SDC — pre-fill a QuestionnaireResponse from a subject |
| `/r6/fhir/QuestionnaireResponse/$extract` | POST | SDC — extract a transaction Bundle (`?dryRun=true` to preview) |
| `/r6/fhir/{type}/{id}/$deidentify` | GET | Conservative de-identification preview (expert review required) |
| `/r6/fhir/Observation/$stats` | GET | Observation statistics |
| `/r6/fhir/Observation/$lastn` | GET | Most recent observations |
| `/r6/fhir/Permission/$evaluate` | POST | R6 access control evaluation |
| `/r6/fhir/SubscriptionTopic/$list` | GET | Subscription topic discovery |
| `/r6/fhir/Bundle/$ingest-context` | POST | Bundle ingestion + context envelope |
| `/r6/fhir/context/{id}` | GET | Retrieve context envelope |
| `/r6/fhir/AuditEvent` | GET | Search audit events |
| `/r6/fhir/AuditEvent/$export` | GET | Export audit trail (NDJSON/Bundle) |
| `/r6/fhir/demo/agent-loop` | POST | 6-step guardrail demo |
| `/r6/fhir/oauth/*` | * | OAuth 2.1 + PKCE + SMART discovery |
| `/r6/fhir/{type}/{id}/$curatr-evaluate` | GET | Evaluate resource data quality (Curatr) |
| `/r6/fhir/{type}/{id}/$curatr-apply-fix` | POST | Apply patient-approved fixes with Provenance |

Local search accepts the parameters advertised by `/r6/fhir/metadata`.
Unknown parameters default to lenient handling (a bounded
`search.mode="outcome"` warning); `Prefer: handling=strict` returns a 400
`OperationOutcome`. Unsupported modifiers and malformed supported values always
return 400. `_count=0` and `_summary=count` are count-only searches. Self links
contain exactly the applied, URL-encoded parameters, and audit output never
echoes submitted filter values or arbitrary parameter names.

## Upstream Proxy

Connect to real FHIR servers while keeping all guardrails active:

```bash
FHIR_UPSTREAM_URL=https://hapi.fhir.org/baseR4 python main.py
```

- **Reads**: Fetched from upstream, then redacted + audited + disclaimers added
- **Searches**: Forwarded with all query params, results redacted per entry
- **Writes**: Validated locally first, then forwarded with step-up auth check
- **URL rewriting**: Upstream URLs never leak to clients

Tested with: HAPI FHIR R4/R5, SMART Health IT, Epic Sandbox.

**Put the guardrails in front of your FHIR server** — recipe for running the
redaction + audit + step-up stack in front of **Medplum**
(the same pattern works for Aidbox, Google Cloud Healthcare, or any FHIR R4
server): [docs/recipes/healthclaw-in-front-of-medplum.md](docs/recipes/healthclaw-in-front-of-medplum.md).
A repeatable integration test (`tests/test_medplum_in_front.py`) proves a
Medplum-returned Patient comes back redacted + audited and writes are step-up
gated before reaching Medplum.

## Curatr — Patient-Owned Data Quality

Curatr is a patient-facing data quality skill that evaluates FHIR health records for
coding issues and lets the patient decide how to resolve them.

```text
1. Patient connects data → HealthClaw Guardrails deidentifies and loads it
2. OpenClaw calls curatr.evaluate → checks codes against live terminology APIs
3. Issues presented in plain language with impact and fix suggestions
4. Patient approves fixes → curatr.apply_fix updates resource + creates Provenance
5. Optional: generate a structured correction request for the source provider
```

**What Curatr checks on a Condition:**

| Check | Service | Example |
| --- | --- | --- |
| Deprecated code system | Local lookup (no network) | ICD-9-CM → critical |
| ICD-10-CM code validity | NLM Clinical Tables API | Invalid code → warning |
| SNOMED CT / LOINC validity | tx.fhir.org (HL7 public) | Unknown code → warning |
| RxNorm drug code | RXNAV API (NLM) | Missing RXCUI → warning |
| Display name accuracy | Cross-checked with canonical term | Mismatch → suggestion |
| Missing required fields | Structural | No clinicalStatus → warning |

Every fix creates a linked **Provenance** resource recording patient intent, field
changes, and agent attribution. All changes are audited in the immutable trail.

**OpenClaw skill:** `skills/curatr/SKILL.md`

## SMART Health Links (Kill the Clipboard)

Patient-controlled encrypted record sharing via QR code, implemented on top of
**[jmandel/kill-the-clipboard-skill](https://github.com/jmandel/kill-the-clipboard-skill)**
(MIT, pinned `fa0020d`) — credit Josh Mandel. HealthClaw governs what enters the
bundle (step-up auth, profiles, guardrails, audit trail); KTC governs sharing
(zero-knowledge server-side storage, SHL STU 1 protocol, revocation, in-browser
viewer).

**Off by default.** `shl_generate` is withheld from `tools/list` and a call is
refused unless the operator sets `MCP_ENABLE_SHL_GENERATE=true`. Patient-initiated
sharing is being rebuilt behind a consent page.

**What it does:** The `shl_generate` MCP tool (Write group, step-up required)
fetches the patient's guardrailed FHIR bundle, encrypts it client-side in the MCP
server (the SHL server never sees plaintext), uploads ciphertext, and returns:

- `shlink` — the `shlink:/` URI to encode in a QR (an encrypted pointer, not data)
- `viewer_link` — browser URL for clinic staff
- `manage_link` — patient-only revocation + access-log URL

**Security:** The QR encodes only the encrypted pointer. PHI never appears in the
QR image. The SHL server stores only ciphertext + `sha256(auth_token)`. Persona
hard rule: see `skills/share-health-qr/SKILL.md` — never direct-encode PHI into
QR images (incident 2026-06-12).

### Quick Start (local)

```bash
# Start the SHL storage server (profile `shl`)
docker-compose --profile shl up -d

# Tell the MCP server where the SHL server lives
# Add to services/agent-orchestrator/.env or export:
export SHL_SERVER_URL=http://localhost:8000
```

Without `SHL_SERVER_URL`, `shl_generate` returns an explicit simulation stub
(`simulated: true`) — never a fake link.

### Railway Deploy

```bash
# 1. Add the SHL service
railway add --service shl-server

# 2. Attach a persistent volume (SQLite lives here)
railway service shl-server && railway volume add --mount-path /data

# 3. Configure the SHL server
railway variables --service shl-server \
  --set BASE_URL=<public-url-of-shl-server> \
  --set DB_PATH=/data/db.sqlite

# 4. Expose a public domain
railway domain --service shl-server

# 5. Deploy — MUST run from the shl-server directory
cd services/shl-server && railway up --service shl-server

# 6. Wire the MCP server to the SHL server
railway variables --service mcp-server \
  --set SHL_SERVER_URL=<public-url-of-shl-server>
```

> **Caveat 1 — deploy from the right directory:** The repo-root `railway.toml`
> targets the Flask Dockerfile. If you run `railway up --service shl-server`
> from the repo root, Railway uses the wrong Dockerfile and the deploy fails.
> Always `cd services/shl-server` first — that directory has its own
> `railway.toml` that points to the correct image.
>
> **Caveat 2 — watchPatterns skip:** A service that inherited `watchPatterns`
> from the root config may silently skip Dockerfile-only deploys (no source
> file changes detected). The per-service `railway.toml` in `services/shl-server/`
> overrides this after the first successful build. If deploys are skipped, force
> one with `railway up --service shl-server` from the shl-server directory.
>
> **Caveat 3 — simulation mode:** Without `SHL_SERVER_URL` on the MCP server,
> `shl_generate` returns `{ simulated: true, note: "SHL_SERVER_URL not
> configured — returned stub." }`. Personas surface this note verbatim and
> never improvise an alternative.

**OpenClaw skill:** `skills/share-health-qr/SKILL.md`

## R6-Specific Resources (Experimental)

These resources are part of the FHIR R6 ballot3 specification and may change before final release.

| Resource | What's New in R6 |
| --- | --- |
| Permission | Access control (separate from Consent), `$evaluate` operation |
| SubscriptionTopic | Restructured pub/sub (introduced R5, maturing R6) |
| DeviceAlert | ISO/IEEE 11073 device alarms |
| NutritionIntake | Dietary consumption tracking |
| DeviceAssociation | Device-patient relationships |
| NutritionProduct | Nutritional product definitions |
| Requirements | Functional requirements tracking |
| ActorDefinition | Actor role definitions |

## US Core v9 R4 Resources (Stable)

Standard FHIR R4 resources conforming to US Core Implementation Guide v9.
These are widely deployed in US healthcare and stable for production use.

AllergyIntolerance, Immunization, MedicationRequest, Medication, MedicationDispense,
Procedure, DiagnosticReport, CarePlan, CareTeam, Goal, DocumentReference,
Location, Organization, Practitioner, PractitionerRole, RelatedPerson,
Coverage, ServiceRequest, Specimen, FamilyMemberHistory

## Environment Variables

| Variable | Required | Default | Description |
| --- | --- | --- | --- |
| `STEP_UP_SECRET` | Production | — | HMAC-SHA256 signing secret |
| `FHIR_UPSTREAM_URL` | No | — | Upstream FHIR server (enables proxy mode) |
| `SQLALCHEMY_DATABASE_URI` | Production | `sqlite:///mcp_server.db` | Database connection |
| `SESSION_SECRET` | No | (dev key) | Flask session secret |
| `READ_AUTH_ENABLED` | Production | `false` | Require tenant-bound credentials on protected reads |
| `DELEGATED_CALLS_TENANTS` | No | — | Comma-separated tenants allowed to stage a delegated call (`POST /r6/actions/calls/propose`). Unset means none: the route answers 503 `calls_not_enabled`. A call sends the tenant id to the voice provider. A tenant id may be readable and may identify a person, so list only tenants with generated ids; nothing checks this |
| `DELEGATED_CALLS_NUMBERS` | No | — | Comma-separated E.164 numbers a delegated call may go to. When set, a saved contact must also be on it (422 `contact_not_allowlisted`). Unset adds no number check beyond the saved-contact rules |
| `DELEGATED_CALLS_HOURS` | No | `09:00-17:00` | Calling window, Monday to Saturday in the office's time zone, checked at propose and again at confirm (422 `outside_calling_hours`). A window outside 08:00-21:00 or unreadable falls back to the default |
| `DELEGATED_CALLS_ANYTIME_NUMBERS` | No | — | Comma-separated E.164 numbers a delegated call may go to at any hour and on any day, such as a practice line or an office whose phone menu always answers. Each must also be on `DELEGATED_CALLS_NUMBERS`, or the window applies |
| `DELEGATED_CALLS_DAILY_CAP` | No | `3` | Delegated calls per tenant per UTC day, checked at confirm (429 `daily_cap_reached`). Only calls that reached the provider count: an approval refused before dialling spends nothing. 0 refuses every call |
| `DELEGATED_CALLS_CONTACT_DAILY_CAP` | No | `2` | Delegated calls to one saved contact per UTC day, checked at confirm (429 `daily_cap_reached`). Counted the same way: only calls that reached the provider |
| `DELEGATED_CALLS_SERVICE_NAME` | For simple-question calls | — | The service a call names when its playbook has `"identifies": "service"` (office-info does): "I'm calling from {service} with a quick question." Such a call names no one and gives none of the person's details. Held to the saved-contact label rule and the red-flag screen. Unset, invalid or flagged, propose answers 503 `calls_not_enabled` (audited as `service_identity_unset` in each case) |
| `DELEGATED_CALLS_SERVICE_CALLBACK` | For simple-question calls | — | E.164 number the same calls give as the number to call back, usually the provider's calling line. It must answer: give the line an inbound message (see `docs/runbooks/retell-voice-agent.md`). Unset or invalid, propose answers 503 |
| `VOICE_PROVIDER` | No | — | Voice provider for delegated calls: `retell`. Unset means no call can be placed. Setup, and the checks to pass first: [docs/runbooks/retell-voice-agent.md](docs/runbooks/retell-voice-agent.md) |
| `RETELL_API_KEY` | With `retell` | — | Retell API key that carries the webhook badge. It also verifies Retell's webhooks, so a leak allows forged call reports as well as full use of the Retell API |
| `RETELL_AGENT_ID` | With `retell` | — | The Retell agent set up in the runbook |
| `RETELL_FROM_NUMBER` | With `retell` | — | The number calls come from, E.164 |
| `DIRECTORY_SEARCH_ENABLED` | No | `false` | Answer `GET /r6/directory/search` (public provider-directory lookups). Off, the route is a 404. Leave off until lookups are limited per tenant |
| `PUBLIC_TENANTS` | Production | — | Explicit comma-separated synthetic/demo tenant allowlist |
| `REDIS_URL` | Production | — | Shared nonce, OAuth, rate-limit, and worker state |
| `MCP_AUTH_TOKEN` | HTTP MCP | — | Bearer credential required by MCP HTTP transports |
| `MCP_PUBLIC_DEMO` | No | `false` | Run an **unauthenticated** MCP server hard-pinned to a synthetic demo tenant (the public keyless demo). Never set on a server that reaches real tenants |
| `MCP_DEMO_TENANT` | No | `desktop-demo` | Synthetic tenant the demo server is pinned to when `MCP_PUBLIC_DEMO` is set |
| `FHIR_UPSTREAM_TIMEOUT` | No | 15 | Upstream request timeout (seconds) |
| `FHIR_LOCAL_BASE_URL` | No | — | Local URL for response URL rewriting |

Database DDL is never run during WSGI import. Run `flask --app main init-db`
before each release; it applies the locked Alembic revisions. Operators adopting
Alembic on an existing v1.8.0 Postgres deployment must follow the
[database migration runbook](docs/runbooks/database-migrations.md) to verify and
stamp the compatibility baseline before upgrading.

## Project Structure

```text
main.py                         Flask app entry point
app.py                          Web UI routes (landing, dashboard)
r6/
  routes.py                     R6 FHIR REST Blueprint (1,732 lines)
  models.py                     R6Resource, ContextEnvelope, AuditEventRecord
  validator.py                  FHIR R6 structural validation
  redaction.py                  PHI redaction (names, identifiers, addresses, DOB, telecom)
  audit.py                      Immutable AuditEvent recording
  stepup.py                     HMAC-SHA256 step-up token management
  oauth.py                      OAuth 2.1 + PKCE + SMART-on-FHIR discovery
  health_compliance.py          Disclaimers, HITL, de-identification preview, audit export
  context_builder.py            Bundle ingestion + context envelopes
  rate_limit.py                 Per-tenant rate limiting
  fhir_proxy.py                 Upstream FHIR server proxy with URL rewriting
  curatr.py                     Curatr data quality engine (terminology lookups + fix application)
services/agent-orchestrator/
  src/index.ts                  MCP server (Streamable HTTP + SSE)
  src/tools.ts                  12 tool definitions + executor (incl. curatr.evaluate, curatr.apply_fix)
e2e/                            Playwright end-to-end tests
templates/                      Jinja2 (landing page, dashboard)
static/                         CSS + JS for interactive dashboard
skills/curatr/                  Curatr OpenClaw skill definition
tests/                          pytest suite (incl. test_us_core_r4.py)
```

## Personal FHIR data store — patient import flow

This walkthrough shows how to go from a raw HealthEx export to querying your
own records through Claude Code's MCP tools.

### 1. Start the stack

```bash
uv sync
uv run python main.py                         # Flask on :5000
cd services/agent-orchestrator && npm ci && npm start  # MCP on :3001
```

### 2. Import your HealthEx / Flexpa / generic FHIR bundle

```bash
# Dry-run first to preview without writing
python scripts/import_healthex.py \
  --bundle-file ~/Downloads/my-records.json \
  --dry-run

# Real import — prints context_id on success
python scripts/import_healthex.py \
  --bundle-file ~/Downloads/my-records.json \
  --tenant-id my-patient \
  --step-up-secret "$STEP_UP_SECRET"
```

### 3. Connect Claude Code via MCP

Add this block to your own MCP config; this repository's `.mcp.json` does not include it.
Update `X-Tenant-ID` to match your `--tenant-id`:

```json
{
  "mcpServers": {
    "healthclaw-local": {
      "type": "http",
      "url": "http://localhost:3001/mcp",
      "headers": { "X-Tenant-ID": "my-patient" }
    }
  }
}
```

Then in Claude Code:

```text
Use fhir_search to find all my Conditions
Use context_get with context_id <ctx-id> to get my full context envelope
Use curatr_evaluate on Condition/<id> to check data quality
```

### 4. Set up Fasten Connect (optional)

```bash
# .env additions
FASTEN_PUBLIC_KEY=<key>
FASTEN_PRIVATE_KEY=<key>
FASTEN_WEBHOOK_SECRET=<secret>
FASTEN_CURATR_SCAN=true    # auto-run Curatr after each import
```

Records arrive via webhook at `/r6/fasten/webhook` and are stored under the
patient's canonical tenant ID.

### 5. Deidentify for sharing

```bash
# De-identification preview (not a legal Safe Harbor determination)
curl -H "X-Tenant-ID: my-patient" \
  http://localhost:5000/r6/fhir/Patient/pt-1/\$deidentify

# Patient-controlled (preserves birthDate, strips institutional identifiers)
curl -H "X-Tenant-ID: my-patient" \
  "http://localhost:5000/r6/fhir/Patient/pt-1/\$deidentify?mode=patient-controlled&patient_id=my-patient"
```

### 6. Telegram bot (optional)

```bash
TELEGRAM_BOT_TOKEN=<token> TENANT_ID=my-patient \
FHIR_BASE_URL=http://localhost:5000/r6/fhir \
python openclaw/bot.py
```

Commands: `/health`, `/conditions`, `/labs`, `/curatr`, `/curatr fix`, `/approve`.

Or via Docker Compose:

```bash
docker-compose --profile openclaw up -d
```

### 7. Use Medplum as the backing FHIR store (optional)

Set in `.env` (leave `FHIR_UPSTREAM_URL` empty):

```bash
MEDPLUM_BASE_URL=https://api.medplum.com/fhir/R4
MEDPLUM_CLIENT_ID=<id>
MEDPLUM_CLIENT_SECRET=<secret>
```

All guardrails apply to Medplum responses identically to local SQLite mode.
Access tokens are cached in Redis (key `medplum:access_token`; falls back to
in-process cache when Redis is unavailable).

---

## Known Limitations

- **The conformance grade is a self-test of the guardrail layer, not a HIPAA
  assessment or third-party audit** — see
  [What this grade means](#what-this-grade-means-and-what-it-doesnt)
- Local mode: JSON blob storage with table-scan search (no indexed fields)
- **Redaction is HIPAA Safe-Harbor-*style* field redaction** (demographics), **not Expert Determination**. It's a compensating control that removes identifier-class fields (identifier values are removed outright, not truncated); it is not a legal de-identification determination. Production de-id rigor (profile-specific recursive allowlists, an Expert-Determination path) is on the [roadmap](ROADMAP.md) ([#112](../../issues/112)).
- **Validation is structural**, not full StructureDefinition/profile conformance or terminology binding. What's demonstrated is the guardrail *contract* (redact + audit + step-up + human-confirm + tenant isolation + error fidelity), not production validation depth — that's tracked in [#112](../../issues/112).
- SubscriptionTopic stored but notifications not dispatched
- Direct clinical FHIR writes have no real human gate. They answer HTTP 428 until the caller sends `X-Human-Confirmed`, and the caller sets that header about itself, so it proves nothing about a human. This is a known gap ([#214](../../issues/214)); do not build on it. The real human gate is the action rail, used by real-world actions (phone/SMS/forms), and it does not accept that header. `commit` only submits the action for out-of-band approval (202 `awaiting_confirmation`). The patient's Approve tap consumes a single-use `ActionConfirmation` credential server-side before anything executes.
- OAuth endpoints are for discovery/SMART advertisement; route enforcement is via step-up + read-auth tokens, and the auto-approve authorize flow is limited to public/demo tenants (no per-user consent screen)
- No historical versioning (version_id increments but old versions not retrievable)
- Upstream proxy: no response caching, no cross-version translation
- **Security is config-dependent — production requires** `READ_AUTH_ENABLED=true` (authenticate non-public reads), `INTERNAL_TOKEN_MINT_SECRET` (gate token mint/seed for non-public tenants; fail-closed in prod when unset), `PUBLIC_TENANTS` limited to synthetic demo tenants, a real `SESSION_SECRET`/`STEP_UP_SECRET`, and https-only upstreams
- Step-up tokens are valid for multiple writes within their 5-min TTL (not single-use); irreversible actions rely on state-machine idempotency (guarded `WHERE status='proposed'` claim) rather than nonce consumption

## Contributing — this is a community effort

HealthClaw Guardrails is developed in the open as a shared reference, not a commercial product.
The guardrail layer between AI agents and clinical data only gets trustworthy if a lot of people
with different vantage points pressure-test it. We especially want:

- **Implementers** building FHIR × MCP integrations — tell us where the patterns break in the real world.
- **Clinicians & compliance folks** — challenge the redaction profiles, audit model, and the documented HIPAA postures.
- **Standards people** (HL7 / SDC / SMART) — tell us where we've diverged from the spec, especially on `$populate`/`$extract`.
- **Anyone** — open an issue, file a "you got this wrong," or send a PR.

Start here: **[CONTRIBUTING.md](CONTRIBUTING.md)** · **[Roadmap](ROADMAP.md)** · **[Dev Guide](docs/development.md)** · **[Code of Conduct](CODE_OF_CONDUCT.md)** · **[CHANGELOG.md](CHANGELOG.md)** · **[Security policy](SECURITY.md)**

Good first contributions are labeled in the issue tracker. Contributions are DCO-signed (`git commit -s`) under the [MIT license](LICENSE) — see [LICENSING.md](LICENSING.md) for the project's licensing posture going forward.

### Community

- **[GitHub Discussions](https://github.com/aks129/HealthClawGuardrails/discussions)** — questions, ideas, show-and-tell.
- **[good first issues](https://github.com/aks129/HealthClawGuardrails/issues?q=is%3Aissue+is%3Aopen+label%3A%22good+first+issue%22)** — scoped, ~15-minute-to-start contributions.
- Building on OpenClaw or Hermes? The skills are on [ClawHub](https://clawhub.ai/aks129/skills/fhir-r6-guardrails); the MCP server is in the [Hermes catalog](https://github.com/NousResearch/hermes-agent/pull/59221).

## License

MIT — free to use, fork, and build on. See [LICENSE](LICENSE).
