# Releasing

**Cadence:** a minor release roughly **every 3–4 weeks** when `main` has accumulated
user-visible features, or immediately for security fixes (patch release). Don't sit
on shipped work — if `main` is meaningfully ahead of the last tag for more than a
month, cut a release.

## Release checklist

Copy this into the release PR/issue and check items off.

### 1. Verify

- [ ] Full Python suite green: `uv run python -m pytest tests/ -q`
- [ ] Node suite green: `cd services/agent-orchestrator && npx tsc --noEmit && npm test`
- [ ] Lint clean: `uv run ruff check .` (what CI runs — an unpinned `pipx`/`uvx`
      ruff reports hundreds of findings CI does not)
- [ ] Demo gates pass: `./scripts/demo_e2e.sh` runs the full demo end to end
      and prints its own pass/fail total
- [ ] Dependabot alerts triaged (no open high/critical): repo → Security → Dependabot

### 2. Version bumps (keep in sync)

- [ ] `pyproject.toml` → `version` (then `uv lock`)
- [ ] `services/agent-orchestrator/package.json` → `version` (then `npm install --package-lock-only`)
- [ ] `server.json`, `gemini-extension.json`, `.claude-plugin/plugin.json` and
      `.claude-plugin/marketplace.json` → `version` — `tests/test_distribution_manifests.py`
      fails the suite if any differs from the MCP server's `package.json`
- [ ] README: release badge, "At a glance" line, Release-highlights table (new row on top)
- [ ] MCP tool count still accurate everywhere (badge, at-a-glance, `## MCP Tools (N)`, adapters manifest `tool_count`)
- [ ] **healthclaw.io templates** (`templates/index.html` stats + copy, `base.html` nav badge,
      `wiki.html`) — `tests/test_site_version_sync.py` fails the suite if these drift, so a
      green suite means the site content is in sync; Vercel redeploys it on push

### 3. Tag + GitHub release

- [ ] Commit the bumps, push `main`, wait for CI green
- [ ] `git tag -a vX.Y.0 -m "vX.Y.0 — <headline>"` and `git push origin vX.Y.0`
- [ ] `gh release create vX.Y.0 --title "vX.Y.0 — <headline>" --notes-file <notes>` —
      notes follow the house style: what shipped, why it matters, honest scope limits,
      breaking changes (if any), upgrade notes

### 4. Deploy

- [ ] Flask + marketing auto-deploy on push (Railway `HealthClawGuardrails`, Vercel) — verify
      `https://app.healthclaw.io/r6/fhir/metadata` returns 200 post-deploy **and**
      `GET /r6/fhir/health` reports `build` = the released commit (a 200 alone says
      nothing about which `main` is running): `scripts/prod_watch.py
      --expect-flask-sha <sha>` asserts it
- [ ] **mcp-server does NOT auto-deploy** — staging-dir `railway up` (see
      [docs/development.md](docs/development.md) deploy notes), then verify `POST /mcp/rpc tools/list` returns the expected tool count
- [ ] **CareAgents does NOT auto-deploy** — staging-dir `railway up` for the web *and*
      worker service (see
      [docs/runbooks/careagents-durable-worker.md](docs/runbooks/careagents-durable-worker.md)),
      then verify `GET /healthz` reports `build` = the released commit. Skipping
      this is how the deployments ended up months behind `main` while every production
      check was green (#258). The old VPS script is retired and refuses to run
- [ ] Re-seed `desktop-demo` if the release changed seed data: `POST /r6/fhir/internal/seed`
- [ ] Re-probe the keyless demo remote that `.claude-plugin/plugin.json`,
      `gemini-extension.json` and `server.json` (first remote) all point at: an
      unauthenticated `initialize` to its `/mcp` must still answer 200. No test
      notices if that deployment moves or goes away; if it did, update all three
      manifests in the same PR

### 5. Announce (within 48h of the release)

- [ ] **GitHub**: release published; pin a Discussion if the release is major
- [ ] **LinkedIn**: short post (hook → 2-3 concrete capabilities → honest limits → repo link);
      tag partners only when the release touches their integration
- [ ] **Substack**: longer-form piece for releases with a story (a build narrative, a
      lesson, a standards deep-dive) — not every release needs one
- [ ] **HTN Slack / communities**: only where the release is genuinely relevant to the channel
- [ ] Update `healthclaw.io` if the release changes the headline capability list

### 6. After

- [ ] Open issues for anything intentionally deferred from the release
- [ ] Check `good first issue` supply — keep at least 3-5 open for newcomers
