# Changelog

All notable changes to HealthClaw Guardrails are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project aims to follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

- Visit brief: these malformed fields no longer cause a 500: a medicine's
  `medicationReference`; the `coding` of a medicine, a condition, a lab, a
  coded lab result or a visit type; a condition's clinical status,
  verification status and onset; and a blood pressure's `component`.
- Visit brief: any other record that fails while it is read, such as a lab
  with a malformed date or a visit with a malformed period, keeps a row that
  says we couldn't read all of it. When a list is full, its last row says
  there are more. It no longer causes a 500. A failed database read or audit
  write still does.
- Visit brief: a condition whose clinical status is malformed, `unknown` or a
  code FHIR does not define is listed and says so, unless another record of
  the same condition says it is current;
  before, it caused a 500 or was left out. One with no clinical status at all
  is still left out (#1306). A malformed onset falls back to the recorded
  date.
- Visit brief: a lab or a blood pressure whose number is malformed says we
  couldn't read the result. Before, it was left off without a word.
- Visit brief: a coded lab result sent only as words reads "Result on file";
  one sent as plain text is still left off. One odd part of a blood pressure
  no longer hides its numbers. A result that can be shown now takes one of the
  ten places before one that cannot, and a last row says how many more labs
  are on file.
- Searches on an upstream FHIR server that sends no total: the total we fill in
  now counts only records of the type searched for, not warnings or included
  records. A warning could make the Telegram bot refuse to save a blood
  pressure because it took one patient record for two.
- Fasten imports: a connection that Fasten reported revoked can bring records
  again after the person signs in at the portal again. It takes a signed
  `patient.connection_success` for the same account, and Fasten must confirm
  that the connection is authorized now, so an event from before the
  revocation cannot reopen it on its own. A browser request never reopens it,
  and an account that was disconnected stays closed. Reopening and refusing are
  both recorded in the audit trail.
- Intake form: the PDF no longer prints a dash for the name of an allergy we
  cannot name, or for its reaction, which read as "none on record". It says in
  words that there is an allergy, that we could not show the reaction, and to
  ask the patient. The form cannot tell a reaction we could not show from none
  on record, so it says this for both. A recorded "no known allergy" entry
  keeps the dash for its reaction (#1403, #1408).
- Fasten imports: a failure event that arrives after an import has finished no
  longer marks it failed. The late event is recorded in the audit trail, and a
  failure that names no connection is now recorded under the account the
  import belongs to (#1349).
- Fasten imports: `GET /fasten/connections` returns `organization_name`, the
  health system's public name from Fasten's catalog, so two portals can be
  told apart. It is looked up in the background and kept in memory, so it is
  null on the first read after a restart, and whenever the catalog gave no
  usable name. Only connections that a signed Fasten webhook confirmed are
  looked up. Reads only `data.name` from Fasten's catalog.
- Names for ICD-10-CM, RxNorm and CVX codes now ship with the app, in
  `r6/data/code_names.sqlite3`. They are used after our own wording and before
  the live lookup, which still answers for other codes when it is switched on.
  Before, a page could need several reloads after a deploy until every
  medicine and condition had its name. Sources, versions and notices are in
  `THIRD_PARTY_NOTICES.md` and on the About page. The visit brief now names
  medicines before conditions when it has to ask the live service (#1364).
- Intake form: a medicine the person answers "Not anymore" about is no longer
  printed under "Current medications". The form lists it under "Medications
  the patient says they no longer take", and the page says so. The PDF's note
  about orders left off the list now says the patient was not asked about
  them, so it is not read as covering those medicines (#1382).
- Care gaps: a flexible sigmoidoscopy (`45330`) now counts as colorectal
  screening for 5 years, as USPSTF recommends, not for the 10 years of a
  colonoscopy. After that, with nothing newer, the answer is that we can't
  tell, and it states no interval. With both on file, the one that covers the
  person for longer decides (#1395).
- Intake form: the PDF no longer prints a dash for a medicine's dose or for a
  medicine we cannot name, which read as "none on record". It says in words
  that we could not show it and to ask the patient, and so does an empty list
  of current medicines (#1393).
- Care gaps: a diabetes entry marked as ruled out, or as entered in error, no
  longer makes the A1c check apply, there or in the visit brief (#1308).
- When the live service for code names fails or times out, the code is asked
  for again later. Before, the failure was kept as "no name" until the next
  restart. After a failure that service is paused for 60 seconds, and the code
  that failed for 10 minutes. A failed lookup no longer writes the code to the
  debug log (#1364, #1373).
- The visit brief and the intake review show one row for a condition sent
  twice, once coded in ICD-10-CM and once in SNOMED CT, when the name and the
  statuses are the same. Rows with different words stay apart. A row that
  stands for several records cites all of them, so confirming or removing it
  on the form covers each one (#1364).
- Intake form: an order not to use a medicine, a proposal, and a plan that is
  not marked as reported are no longer listed as current medicines. The review
  page names them apart, and the PDF tells the clinic that some orders are not
  in the list. An order with no status is listed for the person to answer. The
  page also says when past orders are not shown. A medicine that is listed and
  also has an order not to use it shows in both places (#1300, #1379).
- One record with a malformed field no longer stops the intake form. The
  field reads as absent and the record is still listed. A medicine whose
  status cannot be read is listed too, so the person is asked about it, unless
  the order may be one not to use it, and `$populate` says on its row that it
  may not be current. It says the same when the intent is missing or not
  recognised. `$populate` reads stored patient references and
  readings the same way, and a reading whose value is not of the type it
  claims gives no answer (#1373, #1300, #1307).
- Visit brief: an order not to use a medicine reads "Order not to use: ...", a
  proposal "Only planned: ...", and a plan that is not marked as reported
  "Planned or reported: ...". None reads as a current medicine. Each says
  when the order is on hold or may no longer apply. A medicine with one order
  to use it and one not to has a row for each. An order whose status is missing or malformed keeps its row and
  says so, and no malformed field of an order stops the brief (#1293, #1379).
- A code goes to a public code service only when it has the format of its code
  system. Before, the Curatr quality scan sent whatever stood in the code
  slot, and the name lookup did so for ICD-10 and LOINC. The scan reports such
  an entry as "Unreadable code", without repeating the text (#1380).
- `$share-bundle` (`checkin`, `ktc`): a medicine order that names its medicine
  through `medicationReference` now goes, with the stored Medication's codes
  in `medicationCodeableConcept` and our label. Before, every such order was
  kept home. An order is still kept home, and counted in `X-Records-Held`,
  when its Medication is not on file, is not coded, was marked entered in
  error, has a status we cannot read or carries a modifier, or is coded only
  outside RxNorm (unless the order arrived with its own profile claim).
- Intake form: once a form is being made or is finished, its PDF and the
  answers the person approved cannot be rewritten. A PUT on either answers 403,
  `Bundle/$ingest-context` answers 400, a file upload reports the entry as
  `locked_record`, and other imports count it as refused. The name in the PDF title comes from the approved answers, so a
  later rename does not change it (#1171).
- Imports: a Patient that would replace a stored one under the same id is
  refused when it came from a different recorded source, or when its details
  do not show the same person (#1321). None of that import is stored, except
  that a portal import which meets the clash only while storing, for example
  because another import stored that Patient in the meantime, keeps what it had
  already committed and says so in its message and audit entry (`kept=N`). A
  bundle to `/internal/seed` is checked only before it is stored, so a clash
  that arises after that is not caught: its records are stored under the other
  person's Patient, and the answer is 201 (#1330).
  A file upload, a connected app's bundle, a caller's own bundle to
  `/internal/seed` and `Bundle/$ingest-context` answer 409
  (`patient_id_in_use` on the first three); a connected app that has
  already had its 200 is not told, but the person is. A portal import ends as
  `failed` with that reason. A portal export is now downloaded whole, into a temporary
  file, before any of it is stored, so a download that breaks off keeps
  nothing. An export over 10 GB is refused with a plain message and the job
  ends as `failed` (`export_too_large`). With less than that free in the
  temporary folder, an import with files is refused before it downloads
  (`no_room_for_export`), and the person is told to try again later.
- Portal imports: one that fails partway keeps only the batches it had already
  committed, and ends as `failed` also after a database error. Before, the open
  batch was saved with the failure, or the job stayed unfinished.
- Portal imports: records lost because another entry in their batch failed
  are no longer counted as ingested in the job, its audit entry and the
  message to the person.
- Intake form: only the built-in intake form is used, for the questions and
  for the printed labels. Proposing any other Questionnaire answers 422
  `payload_invalid`. An approved form holding anything the intake form does
  not have ends in `needs_review`, and no form is made (#1169, #1170).
- Intake form: a record goes on the form only when it names that patient and
  nobody else, the rule `$share-bundle` uses. Records that name the patient
  by an absolute or versioned reference are now listed. When an allergy,
  medicine or condition cannot be tied to a live patient, the review page
  says it could not read the records; before, it could say no allergies were
  found.
- `$share-bundle` shares one live patient's own records, or nothing (#1312).
  `intake` and `deidentified` answer 400 when `patient_id` is missing and the
  account holds several patient records, when there is no such live patient,
  and when `patient_id` is not text. Before, one bundle could hold several
  people's records. A record that names no patient, or a second one, is now
  left out of every profile.
- `$share-bundle` (`intake`, `deidentified`) says when it left records out
  because they could not be shown to be this patient's: a `may-be-incomplete`
  tag on the Bundle, and a count in the audit entry, beside how many other
  patient records the account holds. `checkin` answers 422 for a patient
  with no live record, and the token is not spent.
- A patient id may be as long as the store holds (255 characters) wherever a
  record is matched to its patient. Labs, care gaps and quality skipped the
  records of a patient whose id was over 128, without saying so.
- Intake form: when an account holds more than one patient record and the
  request does not name one, no form is drafted. The review page and the
  submit both say why and what to do next. Before, the form was filled from
  whichever record the database returned first, which could be another
  person's. A form approved before the second record arrived is not shown
  again, and can still be declined (#1309).
- Delegated calls: a playbook may set `"identifies": "service"`. Such a call
  names the operator's service and gives its calling line
  (`DELEGATED_CALLS_SERVICE_NAME`, `DELEGATED_CALLS_SERVICE_CALLBACK`)
  instead of the person's name and callback number, and reads none of the
  person's saved details. office-info (version 2) ships this way; until both
  settings are set and valid, its calls are refused with 503. Privacy policy section 5
  says what such a call sends (December 21, 2026). Runbook:
  docs/runbooks/retell-voice-agent.md, for the calling line's inbound
  message.
- Delegated calls: a Retell AI voice adapter (`VOICE_PROVIDER=retell`), off
  while `VOICE_PROVIDER` is unset. Runbook:
  docs/runbooks/retell-voice-agent.md. Each call's script, held at Retell in
  a per-call LLM, is deleted once a bound report or reconcile shows the
  call is over (#1259); the runbook lists what can leave one behind, and
  the sweep that finds it. Privacy policy
  section 5 lists what a call sends to Retell and what it keeps; section 4
  says how long we keep call transcripts. scripts/retell_preflight_check.py
  checks preflight against the real API without placing a call.
- Privacy policy: section 5 lists the two public provider directories a
  search can be sent to, the NPPES NPI Registry and AINPI, and what is sent.
- Engine: the run queue's routes (`/command-center/api/runs`) and tables,
  and the conversation tables, are registered by the core, not by
  `bundled_extensions.py`. An out-of-tree extension that still registers
  the `agent_runs` blueprint fails at startup, and a deployment that pins
  `HEALTHCLAW_EXTENSIONS` (the empty string included) now serves these
  routes.
- Share with a pharmacy by text: PHARMACY, then YES, hands a one-use SMART
  Health Link to a pharmacy's intake URL (RX Genie by default). Behind
  `CARE_PHARMACY_SHARE` on CareAgents and `KTC_LINK_ENABLED` on the engine,
  test (HTEST) records only. Runbook: docs/runbooks/pharmacy-shl-handoff.md.
- Engine: the ktc export's `deliver: link` answer and the `shl_links` store
  (migration `0012_shl_links`), served at `/shl/<link_id>`.
- OAuth: an app approved earlier can no longer read a tenant whose imported
  records have no Patient, since nothing there says whose they are (#1335).
  Its reads answer 401 with one audit row, and introspection answers
  inactive. An app connected through the MCP server can go on reading for up
  to five minutes, because that server remembers a "yes" (#1183). The
  approval is kept: reads and introspection work again once a Patient is
  stored. A first import that has not stored its Patient yet waits too. Public
  tenants, tenants no import wrote to, and the account holder's own
  credentials are unchanged. Records from `Bundle/$ingest-context`, such as
  the wearables sync, are not counted as an import yet (#1340).

## [2.1.0] — 2026-10 — The check-in release

2.1 readies the engine for SMART Health Check-in and moves CareAgents into an
invite-only beta. The summary and what is *not* in 2.1 are in
[docs/releases/2.1.0.md](docs/releases/2.1.0.md). The full list is the
[compare view](https://github.com/aks129/HealthClawGuardrails/compare/v2.0.0...v2.1.0).

### Engine

- A `checkin` export profile, reached only with a one-use step-up token issued
  for its audience and the agreed item set (FHI-53).
- Coverage member, group and plan IDs, plus the payor name, in that export
  only. SSN-labelled or SSN-formatted values are dropped.
- Allow-listed US Core and C4DIC profile claims only (FHI-52).
- A step-up token is refused outside its scope, and audiences are checked
  both ways (FHI-57).
- A code-only record-source `meta.tag` and migration `0011_record_source`
  (FHI-42).
- Absence concepts are written as a recorded entry, never as a name (FHI-43).
- Upstream paging links are dropped. A bare id is accepted for `patient`.
- A US Core test patient covering all six check-in items (FHI-51).

### CareAgents

- Invite-only beta controls, the patient connect journey, one assistant per
  person, iMessage by text, and model routing with approved hosts only.
- A SMART Health Check-in web wallet behind `CARE_CHECKIN_WALLET`, synthetic
  only (FHI-54).

## [2.0.0] — 2026-09-24 — The synthetic-beta release

2.0 is the synthetic-beta release. The guardrails are on by default and
Grade A holds. The docs claim only what is true on `main`. The refactor
ratchets continue as 2.x; the definition and today's numbers are in
[the playbook's §5](docs/2026-08-05-healthclaw-2.0-playbook.md#5-definition-of-done-for-20).
The user-facing summary and what is *not* in 2.0 are in
[docs/releases/2.0.0.md](docs/releases/2.0.0.md). The full list is the
[compare view](https://github.com/aks129/HealthClawGuardrails/compare/v1.9.0...v2.0.0).
Version 1.10.0 was a release candidate and was never tagged, so its work is
part of 2.0.0.

### Guardrails

- **An access kernel.** `r6/access.py` is now the one tenant reader, step-up
  gate, audit call and FHIR exit. The blueprints adopt it one slice at a time.
  `require_grant` raises rather than returning a tuple a caller can mis-read.
  `has_grant` answers the same question as a predicate, and `decide_grant`
  keeps the reason (#788). A refusal states its reason. `$ingest-context`,
  the last direct step-up check in `routes.py`, now goes through
  `require_grant` with its refusal body unchanged (#800).
- **Tenant isolation, closed where it leaked.** `/r6/ops/*` authenticates as
  infrastructure (#304). `/demo/agent-loop` was an anonymous cross-tenant
  write and is now gated (#210). Wearables sync is scoped to the
  authenticated tenant (#311). The rate limit is no longer opt-out through a
  caller-chosen header (#339).
- **Step-up.** Production refuses a per-process nonce store (#212). A
  non-ASCII credential is a refusal, not a 500 (#557). A caller-supplied seed
  bundle takes the ingest gate, not the mint gate (#491).
- **Audit.** `command_center` and `agent_runs` writes are audited (B1, B2).
  A timer that moves a run into the human gate is audited (#596). Un-deleting
  a record on re-ingest leaves a trace (#558). An audit failure no longer
  discards the caller's work. The kernel writes one PHI-free audit row for
  every step-up refusal it renders, capped per client (#797). During a
  Redis outage the rows are still written, under the same cap kept in
  process (#799).
- **Conformance.** The grade had measured resemblance to this codebase, not
  conformance; it now measures conformance (#525). The dashboard publishes
  what the harness does *not* grade (#401).

### Action rail

- The approval credential binds the action and a digest of the payload the
  person was shown (#559, #659). A confirmed payload cannot change (#528).
- Every action kind has an approve page, rendered from the sealed payload
  (#215). A person who declines is recorded as a decline, not a timeout
  (#520).
- The daily call and text cap is enforced (#216).
- A Curatr data-quality fix can ride the rail, behind
  `CURATR_FIX_RAIL_ENABLED`. It is dark in 2.0 (#413).

### Redaction

- Identifier values are removed, not truncated to the last four (#112).
- A create or update response is redacted like a read (#380).
- A full sweep stripped the free text that survived: single addresses,
  attachments, `DiagnosticReport.conclusion` and more (#282).
- Readable labels come from `r6/terminology.py` after redaction, never from
  the feed's own `display` (#207). SNOMED CT labels cover the codes the
  product carries (#577).
- A canary scan ingests one synthetic bundle with a marked value in every
  field real feeds leak through, then searches the body of every agent read
  tool (#792). It found one leak: the `$compiled-truth` timeline read
  Provenance raw. That timeline is now redacted like the read path (#794).
- The `$share-bundle` intake strips upstream `display`, `text` and other
  free text, then relabels coded fields from `r6/terminology.py`. Only the
  Patient's name, birthDate, address and telecom are kept, since the share
  is identified for a clinician (#801). `$populate` now answers through the
  counted unredacted exit and redacts record content before population.

### Clinical tools

- Appointment brief with a source for each field (#228, #250). It now
  evaluates care gaps for the tenant's own Patient instead of none (#795).
- Lab trends over time, as an MCP App and as a chart in chat.
- Care gaps: a screening that cannot be fully checked is no longer reported
  as due or as clear (#389, #417, #425).
- SDC forms: `$populate` reads a bounded, redacted `%patient` projection.
  `$extract` commit mode is an allowlist, and nothing is on it (#572, #679).
  The `%patient` bound is pinned on the review page and delivery link (#785).
- Prescription transfer: the Schedule II code set is verified against RxNav,
  and the refusal does not key on the feed's free text (#727).
- `MedicationStatement` is stored and read instead of skipped (#377).
- Three years of synthetic home blood pressure for the demo patients.

### MCP and connectors

- The MCP authorization server, consent handoff and rotating refresh tokens
  are built. They sit behind `MCP_OAUTH_ENABLED`, off in production (#568).
- A connector registry: adding an upstream FHIR server is a row. The proxy
  authenticates to that server with its own credential, and a runnable
  Aidbox example asserts each property.
- The public demo server is open but pinned to a synthetic tenant.
- An expired MCP session returns 404, so the client re-initializes.
- Error paths no longer leak the backend URL or a verbatim body (#192, #153).

### CareAgents

- Durable chat history and durable agent runs in shared workers.
- Postgres readiness, with CI running every CareAgents test on Postgres.
- Self-serve account deletion, records first (#554).
- Direct FHIR bundle upload, and refresh of an existing connection.
- A beta switch keeps real-record connections invite-only
  (`CARE_REAL_RECORDS`).
- An outage reads as an outage, never as "you have no records".
- A signed-in person can find what is waiting for their answer (#215).
  A Curatr fix proposed from OpenClaw reaches that list (#787).
- The brief shows due screenings when one screening cannot be checked, with
  the reason that one was left out (#798).

### CI and operations

- The Postgres lane runs the whole suite, not a hand-kept list.
- `scripts/prod_watch.py` runs on a schedule. It pins the Flask build and
  flags an MCP server older than `main` (#703, #155).
- `/health` reports which commit it runs (#703).
- `scripts/beta_acceptance.py` walks the synthetic-beta journey and says
  what it could not run (#677). Rows 7-12 cover SMBP, care gaps, the intake
  form, the signed PDF, restart and deletion (#793).
- Table-stakes checks and a defect catalogue gate every PR.
- The VPS deploy path is retired.

### Documentation

- The docs claim only what is true on `main` (#786). Hosts that do not
  answer are no longer named (#784).
- The action rail is named as the human gate and `X-Human-Confirmed` as the
  gap (#789). Agent-facing text no longer tells an agent to set that header
  on a 428; a test fails on any line that does (#791).
- `FASTEN_TEFCA_MODE` is documented as opt-in, and its unset default is
  pinned by a render test (#790).

### Removed

- `action_policy.yaml`, which nothing read (#95).
- The unenforced allowlist code for calls and texts (#216).
- A fabricated import animation and its route (#305).

### Security

- Direct clinical FHIR writes still gate on a client-supplied
  `X-Human-Confirmed` header, which remains a
  [known gap](https://github.com/aks129/HealthClawGuardrails/issues/214). The
  action rail — propose, commit, approve out of band — is the mechanism that
  actually keeps an agent from approving its own action, and new write paths
  are expected to use it.


## [1.9.0] — 2026-07-19 — CareAgents Consumer App + Forms Rail End-to-End + Grade A (7/7)

### Added
- **CareAgents — the hosted consumer experience** (`careagents/`, live at
  [careagents.cloud](https://careagents.cloud)): a non-developer signs up (email code +
  WebAuthn passkey), connects records, and spins up a guardrailed health agent in about a
  minute. Its *only* data path is HealthClaw's HTTP API — it stores no PHI, only accounts,
  tenant pointers, and connection metadata. Shipped across the release:
  - **Connector marketplace** — pluggable registry over the sources HealthClaw already
    brokers (Fasten, wearables via Open Wearables, Apple Health, sample records), with
    honest "coming soon" tiles for everything not yet wired.
  - **iMessage surface** — bind an agent from the hub and text it over a relay; same
    guardrailed turn loop as web and Telegram.
  - **Advisor registry** — specialties ported from SmartHealthConnect as prompt-blocks over
    the guarded tool set: healthy-habits 📊, care-completion ✅, medication-refills 💊
    (read-side only, and says so), diet-exercise 🏃. Kids-health and research-monitor are
    listed but honestly deferred (missing caregiver identity / missing tools).
  - **Informed consent at the connect-real-records moment** — versioned consent
    (`CONSENT_VERSION`) enforced server-side (HTTP 428 without an explicit `consent: true`),
    CARIN-style plain-language copy, recorded per connection. Sample records skip it by
    design (synthetic data).
  - **Anthropic OAuth token support** — run the agent loop on a Claude subscription
    (`ANTHROPIC_OAUTH_TOKEN`) instead of a metered API key.
- **Forms rail end-to-end — the first real action ships whole.** `$populate` fills the
  canonical intake questionnaire from the patient's record → structured per-item review
  (every med/allergy confirmed individually; "no known allergies" rejected unless explicitly
  attested; the item list is re-derived server-side so a crafted request can't skip a row) →
  reviewed `QuestionnaireResponse` → provenance-stamped PDF persisted as a FHIR
  `DocumentReference` → signed, expiring download link. Fails loud (`needs_review` /
  `provider_not_configured` / `stale_source_data`).
- **Error fidelity is guardrail property seven — Grade A is now 7/7.** `$conformance`
  grades whether unknown parameters and unsupported modifiers are rejected or flagged,
  never silently swallowed. Hardened across the stack: local search emits value-free
  corrections with truthful totals, backend `OperationOutcome`s survive both MCP transports
  through a PHI-safe sanitizer (thanks @ashish-b-work), and a drift guard pins
  `SAFE_MODIFIER_TOKENS` to byte-identical values across the Python and TypeScript copies.
- **MCP Apps — embedded UIs served by the engine.** `care_gaps` results now carry a
  `_meta.ui.resourceUri` rendering an engine-served care-gaps view
  (`/r6/fhir/mcp-apps/care-gaps/`, `text/html; profile=mcp-app`), joining the wearables
  view. The page's only fetch target is the guarded `$care-gaps` operation — the UI
  inherits the guardrails by construction.
- **Open Wearables, for real:** client reconciled to the actual 0.6.3 API (the old one
  targeted endpoints that don't exist), and sleep sessions + naps now map to FHIR.
- **Security hardening pass:** fail-closed production config, authenticated tenant reads,
  MCP transport auth, Alembic migrations, PHI minimization; Fasten download hosts validated
  by parsed URL (not substring); CI workflow permissions tightened and email-error echo
  removed (CodeQL).
- Docs: public advisors-system roadmap + agent task guide, beta program + tester guide,
  ActionExecutor cookbook example, Aidbox (Health Samurai) recipe, per-surface quickstart
  CTA + site SEO.

### Changed
- **Licensing posture documented (staying MIT).** After evaluating Fair Source (FSL-1.1-MIT)
  and open-core models, the project remains MIT while adoption grows. `LICENSING.md` records the
  posture: future releases may adopt FSL-1.1-MIT and/or open core based on adoption, any
  MIT-released version stays MIT forever, and the guardrail core stays freely available.
  Contributions now use DCO sign-off (`git commit -s`) to keep future licensing options clean.
- **SmartHealthConnect archived** (2026-07-19). Its value was ported first: skills →
  CareAgents advisors, MCP-App views → engine-served pages. The Claude plugin skills stay
  installable, frozen at v1.2.0. CareAgents is now the declared consumer surface in
  `.health-context.yaml`.
- CI lints the whole repo (`ruff check .`), not an allowlist of directories.
- Playwright e2e un-broken on `main`: stale CTA locator fixed, an HTML report actually
  uploads on failure, and the port is overridable (`E2E_PORT`) for macOS AirPlay collisions.

### Fixed
- Stopped advertising an unimplemented "summary-only mode" privacy control (site copy +
  OpenClaw bot); a metadata-security test now guards against re-introducing it. Rule of the
  house: ship the mechanism, then the copy.
- Railway production deploys unblocked (single-element `preDeployCommand`; legacy
  `create_all` databases adopted by init-db).

## [1.8.0] — 2026-07-12 — Real-Actions Foundation + Reliability

*(Backfilled — this release shipped with GitHub release notes only.)*

### Added
- **Provably out-of-band human gate:** `commit` only *submits* an action (HTTP 202);
  execution happens exclusively through a separate approval endpoint requiring a single-use
  step-up credential and an expiry-guarded atomic claim. The spoofable `X-Human-Confirmed`
  header is gone at both the Flask and MCP layers.
- **`ActionExecutor` plugin registry** — add a real-world capability behind the full
  guardrail rail (validation → human gate → audit → reconciliation) in ~50 lines, no core
  changes. Mandatory red-flag emergency screen; fail-loud rails (no silent simulation).
- **Durable execution:** attempt ledger, provider `reconcile()`, external-tick reaper,
  append-only action-event log.
- **Reliability floor:** config preflight (`GET /r6/ops/preflight`), Postgres CI lane,
  MCP fetch timeouts, poller 409-storm detection, source-aware resource identity
  `(tenant, resource_type, id)`, Fasten hardening + zombie-job boot reaper.
- Public [ROADMAP.md](ROADMAP.md) (Now/Next/Later) + contributor on-ramp.

### Fixed
- Upstream FHIR errors surfaced through a PHI-safe sanitizer instead of collapsing into
  empty bundles / fake 404s (thanks @aanishs). Quality measures default to the current
  calendar year (thanks @leemeo3).

## [1.7.0] — 2026-07-08 — Own-Data Onboarding + Care Gaps + Rx Transfer

### Added
- **Preventive care-gaps engine** — `POST /r6/fhir/Patient/$care-gaps` + `care_gaps` MCP tool:
  seven USPSTF/ACIP/ADA-sourced rules (BP, lipids, diabetes A1c, colorectal/cervical/breast
  screening, flu) with per-rule `related_ecqm` crosswalk (CMS130/124/125/147/22/122), honest
  `indeterminate` for unknown age/sex, FHIR partial-birthDate support, SNOMED + ICD diabetes
  detection, future-dated records rejected. Deliberately a lightweight consumer variant — NOT the
  Da Vinci DEQM `$care-gaps` operation (the disclaimer says so).
- **Patient connect flow (own data, no portal account):** the identity-verified Fasten Stitch
  onboarding (`/connect/<tenant>`, CLEAR/ID.me via TEFCA) now ends with a one-time
  "Connect your AI assistant" card — a **read-scoped, 30-day patient connect token** minted only
  after Fasten's HMAC-signed `connection_success` webhook verifies the `org_connection_id`
  (`GET /fasten/connections/<id>/agent-access`; first-connection-only, mint-once, tenant-bound).
  Token scope claim: read-scoped tokens are rejected by every write path (H4 intact).
- **EHI export trigger** (`r6/fasten/api.py`): Fasten does not export records automatically —
  the server now requests `POST /v1/bridge/fhir/ehi-export` (idempotent) the moment a connection
  verifies. Requires `FASTEN_PRIVATE_KEY`.
- **Prescription transfer requests** — `rx_transfer_request` MCP tool (**29 tools**) +
  `POST /r6/actions/rx-transfer/propose`: assembles active medications and stages one
  human-confirmed phone call to the receiving pharmacy (how US transfers actually work).
  Schedule II is refused with an explanation (never transferable).
- **Per-agent quickstarts** (`docs/quickstarts/`): Claude (web/desktop/mobile), Perplexity,
  ChatGPT Developer Mode, Telegram (OpenClaw), generic MCP — plus a 10-minute demo script and
  the own-data onboarding walkthrough.
- **Health Bank One converter** (`scripts/convert_hbo_export.py`): HBO's columns/rows tables →
  FHIR R4, Patient redacted-by-construction; in-process redactor now scrubs PHI-bearing
  embedded XML tags in string payloads (`embedded_tags_masked`).
- **CMS-0057-F / Da Vinci DTR design doc** (`docs/design/cms-0057-prior-auth-dtr.md`).
- **Contract tests for live integration paths:** Fasten Standard-Webhooks signatures
  (valid/tampered/expired/fail-closed), `/shc/ingest` auth+shape, MEDENT/HBO OAuth broker
  round-trips, EHI export trigger, OpenClaw bot fixes.

### Changed
- **Fasten webhook envelope:** events nest fields under `data` — handlers now unwrap it
  (previously every live event was silently dropped with a 200).
- **Webhook verification is fail-closed:** unsigned events rejected unless
  `FASTEN_ALLOW_UNSIGNED_WEBHOOKS=true` (dev only).
- **Vercel serverless copy refuses stateful writes** (405 → app.healthclaw.io) — its SQLite is
  ephemeral, so accepted writes were silently lost.
- **Lab interpreter honesty:** panic thresholds are inclusive (K of exactly 6.5 → `HH`), and a
  one-sided lab reference range can no longer yield a false "normal" when the value crosses the
  population bound on the uncovered side (→ indeterminate).
- CSP now allows the Fasten Stitch widget + CLEAR/ID.me identity frames (`frame-src`);
  `frame-ancestors 'none'` unchanged.
- OpenClaw bot: server-mint bind fallback (no shared secret needed for public tenants);
  `/curatr` targets a real resource per the current tool schema.

## [1.6.0] — 2026-07-02 — Clinical Intelligence

_Retroactive entry (release shipped without a changelog update)._

### Added
- Lab reference-range interpreter (`Observation/$interpret`, `fhir_interpret_labs`) — LOINC/UCUM,
  resource-range-wins, indeterminate-over-false-normal.
- NQF 0018 / CMS165 quality-measure calculator (`Measure/$evaluate-measure`) — honestly scoped
  as a calculator, not a certified eCQM.
- Guardrail conformance harness (`GET /r6/fhir/$conformance`) grading deployments A–F; CI gate.
- Any-agent-framework adapters (OpenAI/Gemini), Medplum-in-front recipe, SMBP triage aligned to
  the 2025 AHA/ACC guideline, ruff lint gate, dependency advisories remediated.

## [1.5.0] — 2026-06-18 — Security Hardening + SDC Forms

### Added
- **HL7 SDC form round-trip.** `POST /r6/fhir/Questionnaire[/<id>]/$populate` pre-fills a
  `QuestionnaireResponse` from a subject; `POST /r6/fhir/QuestionnaireResponse/$extract` turns a
  completed response into a transaction `Bundle`.
  - `$populate` mechanisms: expression-based (`initialExpression` FHIRPath via `fhirpathpy`) and
    observation-based (`item.code` LOINC matched against the subject's Observations).
  - `$extract` mechanisms: observation-based (`observationExtract`) and definition-based
    (`definitionExtract` + item `definition` element paths). `?dryRun=true` previews the Bundle
    without committing.
  - Pure, Flask-free transform engines in `r6/sdc/` (`expressions.py`, `populate.py`, `extract.py`);
    the route layer owns auth, audit, step-up, and store I/O.
- **MCP tools** `questionnaire_populate` (read) and `questionnaire_extract` (write) — 23 tools total.
- **Seeded `healthclaw-intake` demo Questionnaire** showing the populate → complete → extract loop.
- **CI compliance gate `H-SDC`** asserting `$extract` requires a step-up token.
- Community scaffolding: `CONTRIBUTING.md`, `CODE_OF_CONDUCT.md`, `CHANGELOG.md`, `LICENSE` (MIT).

### Changed
- **Reads of non-public tenants are now authenticated**, not just tenant-scoped: a bare
  `X-Tenant-Id` only works for `PUBLIC_TENANTS` or SHARP-on-MCP requests; every other tenant must
  present a tenant-bound `X-Step-Up-Token` or a matching SMART bearer, else `401`. The read-auth
  check was refactored into a reusable `authenticate_tenant_read` helper.
- `/metadata` CapabilityStatement now advertises the SMART OAuth service in its `rest.security` block.
- Dependency security bumps: PyJWT (CVE-2026-48526), npm advisories (form-data, minimatch).

### Security / compliance postures (deliberate, documented)
- `$populate` returns **unredacted** PHI by design — a form must hold real data, and the read-auth
  gate is the compensating control. An optional `?redaction=` opt-in is a tracked follow-up.
- `$extract` commit is treated as an ingest-class operation (like `Bundle/$ingest-context`):
  step-up + `$validate` gate the write; it is exempt from the per-resource `X-Human-Confirmed` gate.

## [1.4.0] — 2026-06-11 — Multi-Connector Health Data Pipeline

### Added
- Five distinct health-data pipelines wired in behind the guardrail stack, surfaced as Telegram
  slash commands: **Fasten TEFCA** (`/connect`), **HealthEx** (`/export`), **Health Bank One**
  (`/hbo-connect`, `/hbo-pull`), **Flexpa** (`/flexpa-connect`), **Health Skillz / Epic**
  (`/epic-connect`), and **MEDENT** (`/medent-connect`, `/medent-pull`).
- `/shc/ingest` SmartHealthConnect bridge endpoint; `/shc/medent/callback` OAuth broker.
- `scripts/medent_oauth.py` (SMART on FHIR DCR + PKCE) and `scripts/export_medent_fhir.py`.

## [1.3.0] — 2026-04-15 — Wearables

### Added
- Wearable device sync (Garmin, Oura, Polar, Suunto, Whoop, Fitbit, Strava, Ultrahuman) into FHIR
  Observations with LOINC/UCUM codes and device Provenance, via the Open Wearables sidecar.
- `r6/wearables/mapper.py`, a daemon poller through `/Bundle/$ingest-context`, the
  `wearables_sync_status` MCP tool, and a Connection Manager MCP App.

## [1.2.0] — 2026-04-15 — Compiled Truth

### Added
- `GET /<type>/<id>/$compiled-truth` and the `fhir_compiled_truth` MCP tool — current redacted
  resource + curation state + quality score + full Provenance timeline.
- Activated `curation_state` and `quality_score` on every resource; `.health-context.yaml`.

## [1.0.0] — 2026-03-28 — Curatr Data Quality Skills

### Added
- Curatr patient-owned data-quality engine: terminology checks against live APIs, patient-approved
  fixes with Provenance tracking, and the `curatr_evaluate` / `curatr_apply_fix` MCP tools.

[1.5.0]: https://github.com/aks129/HealthClawGuardrails/releases/tag/v1.5.0
[1.4.0]: https://github.com/aks129/HealthClawGuardrails/releases/tag/v1.4.0
[1.3.0]: https://github.com/aks129/HealthClawGuardrails/releases/tag/v1.3.0
[1.2.0]: https://github.com/aks129/HealthClawGuardrails/releases/tag/v1.2.0
[1.0.0]: https://github.com/aks129/HealthClawGuardrails/releases/tag/v1.0.0
