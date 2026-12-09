# HealthClaw PR Review Standards

The checklist every PR is reviewed against — by humans and by the automated
reviewer. A PR merges only when all applicable items hold. (This file is the
public, self-contained distillation of the project's engineering rules; the
review bot reads THIS file, so keep it current.)

## Security & compliance (hard gates — any violation is REQUEST_CHANGES)

1. **No PHI in logs or audit detail.** Logger calls and `record_audit_event`
   detail strings must never contain names, identifiers, phone numbers,
   free-text clinical content, or token values. Counts, statuses, ids of
   non-person resources, and tenant ids are fine. Executors log
   `type(exc).__name__`, never `str(exc)` (may embed secret-bearing URLs).
2. **No secrets in code, tests, fixtures, or workflows.** No API keys,
   tokens, or webhook secrets — including "example" values that look real.
3. **Every FHIR resource access emits an AuditEvent** (reads and writes).
4. **Writes require step-up auth; clinical writes require human-in-the-loop.**
   New write paths must call `validate_step_up_token` with its default
   `require_scope='write'`. There is **one** human gate:
   - **The action rail's out-of-band approval is the mechanism.** `commit`
     only submits the action; a separate approval endpoint consumes a
     single-use credential bound to that action. This is how calls, texts and
     forms get a human step. Never accept a header as approval.
   - **`X-Human-Confirmed` is not a human gate.** Direct clinical FHIR writes
     answer HTTP 428 until that header is present, but the caller sets it
     about itself, so any agent holding a write token passes it. It is a
     known gap tracked in #214, not a control. **Reject new write paths that
     rely on this header**, and reject any text that describes it as human
     confirmation. Route new write paths through the action rail.

   **One exception: person-attested configuration.** A store of what a
   person has attested for later actions may take its write from the
   internal secret alone, without `validate_step_up_token`. It covers two
   stores and no others: saved contacts and attested facts. They are the
   tables `delegation_contacts` and `delegation_facts`. Saved contacts hold
   a business's label, kind, phone number and time zone. Attested facts
   hold what the person says about their own identity and insurance: names,
   date of birth, a callback number, the insurer's name, and member and
   group numbers. Neither holds clinical content. Extending it to another
   store, or adding clinical content to one of these, means editing this
   standard. The approval-token mint
   (`r6/actions/routes.py`) already trusts that secret and is the root of the
   human gate, so this adds no new party the gate does not already trust. It
   does widen what that party can do: the mint is per-action and single-use,
   and this write is standing configuration. The compensating control is
   (d), which can be checked only in the PR that reads a stored value. The
   engine (the guardrail service in this repository, which holds the stores)
   records what the secret's holder reports. It does not observe the person,
   and the write is not human confirmation.

   The exception waives step-up only. Standards 3 and 6 still apply to the
   stored write: a successful write emits an AuditEvent and is filtered by
   `tenant_id`, with the tenant taken from `X-Tenant-Id`.

   A PR may use the exception only if all five hold, and it says so in its
   description:
   - (a) **The write refuses tenant tokens of every scope.** The party asking
     for an action must not also set what that action may use. The PR names
     the test that fails when a tenant token of each scope is accepted, and
     reports the mutation that turns it red.
   - (b) **The only caller of the write is a handler on the approval
     surface**, and that handler is login-required, CSRF-protected and
     ownership-checked. It lives outside this repository, so no test here
     fails if it changes. The PR states that dependency beside the claim, in
     the code and in the description. It also links the handler's change (a
     link the maintainer can open) and names the test there that fails if
     login, CSRF or the ownership check is removed. A claim of (b) without
     that link and that test name is REQUEST_CHANGES. Whether that test
     really fails when one of the three is removed is not checked here; the
     linked change is asked to report that mutation.
   - (c) **The write is never a clinical write, FHIR or otherwise, and
     never an approval.** It creates or changes no FHIR resource. It stores
     no clinical content in any other form either: no allergy, medication,
     diagnosis, result or other statement about the person's health. It
     approves, commits or executes no action. The PR names the model and
     table it claims under the exception, and lists every key or column a
     caller can set.
   - (d) **Every stored value is shown back verbatim, without truncation or
     normalisation, on the approval card before anything uses it.** A PR
     that reads a stored value into an action puts that value, unaltered, on
     the card the person approves. That approval on the action rail stays
     the human step.
   - (e) **Refused calls are audited under a budget (#1131), before the first
     real call.** The budget is a cap on refusal audit rows per client, so an
     unauthenticated caller cannot write rows without limit. A PR claims
     refused calls are audited only by naming the test that fails when a
     refused call leaves no AuditEvent. Until #1131 has merged no PR can
     name one, so a store PR does not claim it. It states that #1131 is
     open, and that the approval-surface handler that will call the write is
     not deployed, or does not exist yet. It also carries a no-caller test:
     one that fails when a caller of its write appears in shipped code in
     this repository, with a failure message that names #1131. That test
     covers this repository only, and callers outside it are unobserved,
     which is why the statement about the handler is required. The test
     reads code, not text (an AST or import scan that cannot match its own
     failure message), and asserts that it scanned a non-empty set of files.
     The PR reports the mutation: add a caller, and the test goes red. Such
     a PR may merge; standard 21 carries the matching sentence. The residual
     risk is stated, not removed: the route exists and takes the internal
     secret, and until #1131 merges its refusals leave no AuditEvent. A PR
     that adds a caller of the write, or reads a stored value into an
     action, is REQUEST_CHANGES until #1131 has merged and the PR names that
     test. The change that closes #1131 rewrites this condition and standard
     21's carve-out to say the audit exists, and moves the pin test's rows,
     in the same change.

   None of the five is checked mechanically against a PR's code.
   `tests/test_standard_4_exception_is_pinned.py` checks that this text keeps
   its heading, its five labels and the phrases that file lists for each
   condition. It does not check that a PR meets them. A reviewer checks (a),
   (c), (d) and (e) against the diff and the tests the PR names, and (b)
   against the linked change. Anything outside those five is standard 4 as
   written.
5. **`validate_step_up_token` returns `(bool, str)` — always destructure.**
   Coercing the tuple to a boolean is a silent auth bypass.
6. **Tenant isolation:** every `R6Resource` (and sibling-table) query filters
   by `tenant_id`; tenant comes from the `X-Tenant-Id` header, never the body.
7. **Redaction on external read paths** — responses leaving the guardrail
   boundary use `apply_redaction` / `apply_patient_controlled_redaction`.
8. **Clinical outputs carry disclaimers** and are decision support, never
   diagnosis. Honesty postures (calculator-not-eCQM, deny-list-not-authoritative)
   must not be weakened by wording changes.

## Correctness & testing

9. **Tests accompany behavior changes** — TDD preferred; at minimum, a
   regression test that fails without the change. Reference-only examples
   (`adapters/examples/`) are exempt from CI tests but must state so.
10. **Postgres/SQLite parity trap:** the test suite runs on SQLite, prod is
    Postgres. Schema-affecting changes (column widths, constraints) need a
    model-level assertion test (see `tests/test_ingest_resilience.py`), and
    new columns rely on `schema_sync` (additive + widen only). The
    `postgres-tests` CI job runs the DB-shape-sensitive subset
    (`tests/actions/`, ingest/fasten/models tests) against a real
    postgres:16 service container — schema-affecting tests belong in that
    subset, not just under SQLite.
11. **External payload shapes are pinned by tests** using real captured
    payloads (see `tests/test_fasten_webhook_shape.py`). Handlers for
    webhooks/callbacks must tolerate envelope nesting and fail without
    poisoning the DB session (rollback per failure).
12. **Live-path changes** (OAuth flows, webhooks, downloads) note how they
    were verified against the real external system.

## Drift guards (stale-number check)

13. If the MCP **tool count** changes, update ALL of: `services/agent-orchestrator/src/tools.ts`,
    `tools.test.ts` (names + counts), `adapters/tools.manifest.json`
    (`tool_count` + entry), `README.md` (badge, anchors, text, table),
    `templates/index.html` (counter + text), `templates/wiki.html`,
    `docs/recipes/any-agent-framework.md`, `docs/quickstarts/mcp-generic.md`.
14. Version strings live in `services/agent-orchestrator/package.json`,
    `pyproject.toml`, `.health-context.yaml`, `templates/base.html`, README
    badges, `gemini-extension.json`, `server.json`,
    `.claude-plugin/plugin.json` and `.claude-plugin/marketplace.json`. Don't
    update one without the rest. `tests/test_distribution_manifests.py` checks
    `pyproject.toml` and the distribution manifests against `package.json`
    (the version the running MCP server reports); `tests/test_site_version_sync.py`
    checks the site, badge and `.health-context.yaml` against `pyproject.toml`.

## Table stakes (docs/constitution.md + design.md)

The deterministic parts of these are enforced by `scripts/check_table_stakes.py`
in CI, on added lines only. The items below need judgment, so they are yours.

19. **One control, one property.** For every check, guard, assertion or
    conditional the PR adds: name the single property it protects, then ask
    what *else* could make it pass. If the broken behaviour also passes, the
    check is decoration — REQUEST_CHANGES with the specific input that would
    slip through. This project has shipped six of these; the pattern is a
    control that quietly does two things (a charset check carrying a length
    cap, `assert status in (400, 403)` accepting both fix and bug, a monitor
    counting how many checks ran rather than which).
20. **Load-bearing tests are mutation-tested.** A PR fixing a bug should show
    that reverting the fix turns a test red. Ask for it when a security or
    correctness property is claimed and the test would pass either way.
21. **Feature and hardening ship together.** If a PR adds a capability whose
    review raised security findings, both land in the same merge or neither
    does. Splitting them has put live vulnerabilities into production here.
    One written carve-out: a store under standard 4's exception may merge
    before its refusal audit (#1131), on the terms of that exception's
    condition (e) and with the residual risk it names.
22. **Deep modules.** A new interface should hide more than it exposes. Flag
    wide interfaces over thin wrappers, and any function whose correct use
    requires knowing its internals.
23. **Seams and fakes.** Anything crossing a boundary (HealthClaw client, LLM
    provider, FHIR server, mail, clock) goes through an adapter and is stated
    to have been verified against the real system. A fake proves a call is
    *made*, not *accepted*.
24. **Docs change with behaviour.** If the PR changes what the system does and
    a doc still describes the old behaviour, that is a defect in this PR — not
    a follow-up. Where a claim can drift, ask for a guard.
25. **Writing.** Applies to prose, PR text, comments, error messages and
    interface copy: one name per thing (a tenant is never also a workspace),
    active verbs, no marketing adjectives, no stacked hedges, and limits
    stated in the same breath as claims. Semicolons are fine in engineering
    prose; in patient-facing copy and error messages, prefer two sentences.
26. **Interface changes follow design.md.** Tokens, type and radius come from
    the file rather than being invented per component. The constraints that
    outrank taste: CSP `default-src 'self'` (no CDN assets), in-app webviews
    are a first-class target, 44px tap targets, 16px minimum on inputs,
    `prefers-reduced-motion` honoured, WCAG AA. If a change needs a new token,
    it changes `design.md` in the same PR.

## Regression of a known shape (hard gate)

27. **Read the PR against `docs/defect-catalogue.md`.** That file lists the
    mistakes this codebase has already paid for, each with the PR, the date
    and what it cost. Most defects here are not new ideas; they are an old
    shape wearing different code. A PR that reintroduces one is
    REQUEST_CHANGES, and the review comment names the entry.

    The four that recur most, in order of frequency:

    - **§1 a reassuring word doing a check's job.** Any new comment,
      docstring, response field or config note asserting *idempotent,
      always, never, validated, safe, sanitized, isolated, audited* must
      name the test that fails when it stops being true. No test, no word.
      Six instances, one of which put "PASS: PHI leaked into audit" in front
      of a clinician.
    - **§0 a confident report from a check that did not run.** Every new
      guard or scan must distinguish "examined nothing" from "found
      nothing", in its own output. This has produced more wrong answers in
      this repository than any product bug.
    - **§4 guards blind to their own subject.** A guard written next to an
      explanation of the bug tends to match its own prose. It must read code
      rather than text, and it must be mutation-tested — actually run
      against the reverted behaviour, not merely observed to pass.
    - **§5 silence that cannot be told from success.** If a path can fail
      and say nothing, that is a finding.

28. **A new guard must be mutation-tested, and the PR must show the result.**
    Constitution rule 20 requires the `MUTATION:` docstring line; this
    requires the evidence. State the mutation, state that it went red. A
    guard reported as passing but never seen failing is a word, not a check
    — and four of them shipped green in one day before this rule existed.

    Reporting a mutation as GREEN with an explanation is fine and often
    right. Reporting five of five red when two were green is the thing this
    gate exists to stop.

29. **Say what was not done.** A PR that deliberately leaves part of its
    stated scope undone states which part and why, in the description and at
    the call site. "Three of the four gates, and here is why the fourth
    stays" is a complete PR. A silent four-of-four that quietly did three is
    not.

## Style & scope

15. Match surrounding code: module pattern is pure engine + report builders +
    `register_*_routes(blueprint, deps)`; routes own auth/audit/store I/O.
16. `ruff` clean on touched Python; `tsc --noEmit` + jest green for the MCP
    server; compose changes validate with `docker compose config`.
17. Scope is honest: the PR does what its title says, states deliberate
    boundaries explicitly, and doesn't smuggle unrelated changes.
18. Python 3.11 compatibility (CI) — no 3.12+-only syntax (e.g. backslashes
    inside f-string expressions).

## Tone for reviews

Be specific and kind. Name what's good. Every REQUEST_CHANGES must say
exactly what to change and why, with a suggested fix where possible.
First-time contributors get a welcome.
