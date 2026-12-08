# Runbook: enabling the MCP connector on real records

The order of operations that takes the locked MCP server from "token-locked,
unreachable from hosted connectors" to "an ordinary claude.ai connector on a
consented tenant", without ever leaving the endpoint open. Design:
`docs/specs/2026-08-16-mcp-authorization.md` §7 and §13. Every step here is
the owner's; nothing in it is run by an agent.

The invariant that holds at every step: an unauthenticated `initialize`
against the production origin returns 401, and nothing else.

## 0. What has to be on `main` first

| Piece | Where | Live on merge? |
|---|---|---|
| Authorization-server conformance (302, `aud`, client auth, root discovery) | #669, merged | **Yes.** The Flask app auto-deploys from `main`. |
| Introspection and the read-only mint | #695, merged | Yes, inert: introspection refuses everybody until its client credential is set |
| Consent handoff, audit, revoke | #697, merged | Yes, inert: without `CAREAGENTS_CONSENT_URL` the MCP audience keeps the demo policy |
| Rotating refresh tokens | #698, merged | Yes, live: every code grant returns a refresh token from then on |
| CareAgents consent page | #670, merged | No: CareAgents is a manual deploy (`docs/runbooks/careagents-durable-worker.md`) |
| MCP server OAuth path | #671, merged | No: the MCP server is a manual deploy, and off until `MCP_OAUTH_ENABLED=true` |
| Walkthrough | #672, merged | n/a |

Everything in this table is on `main` as of 12 September 2026. What is
**not** done is every step below: DNS, variables, the two manual deploys,
and the enable. The connector cannot work in production until they are.

## 1. DNS and domain (#522), before anything on the MCP server deploys

The canonical resource is `https://mcp.healthclaw.io/mcp` (council ruling
D4). Today that hostname points at Vercel and answers `DEPLOYMENT_NOT_FOUND`,
which is also a subdomain-takeover surface.

1. In Railway, on the `mcp-server` service, add the custom domain
   `mcp.healthclaw.io` and note the target it gives you.
2. Repoint the DNS record for `mcp.healthclaw.io` from Vercel to that target.
   Remove the Vercel side.
3. Verify over DoH, not `dig`, because the office network forges port 53:
   `curl 'https://dns.google/resolve?name=mcp.healthclaw.io&type=CNAME'`.
4. Check that `healthclaw.io` is verified in the Vercel account so nobody else
   can claim a subdomain there.
5. Confirm `https://mcp.healthclaw.io/health` answers from Railway (the JSON
   names `healthclaw-guardrails`).

## 2. Variables, per service

Set these before the deploys in §3. The same secret appears in three places
on purpose; they must be byte-identical.

**Flask (`HealthClawGuardrails` service)**

| Variable | Value | Why |
|---|---|---|
| `OAUTH_ISSUER` | `https://app.healthclaw.io` | pins every published OAuth URL and the FHIR audience string |
| `MCP_CANONICAL_RESOURCE` | `https://mcp.healthclaw.io/mcp` | the MCP audience the authorization server will mint for |
| `MCP_OAUTH_DEMO_TENANT` | the synthetic demo tenant, which must be in `PUBLIC_TENANTS` | what the MCP audience binds when no consent surface is configured |
| `MCP_INTROSPECTION_CLIENT_ID`, `MCP_INTROSPECTION_CLIENT_SECRET` | new, random | the MCP server's credential for `POST /r6/fhir/oauth/introspect` |
| `CAREAGENTS_CONSENT_URL` | `https://careagents.cloud/authorize` | **set last**, after #670 is deployed; switches the MCP audience from the demo policy to the consent surface |
| `INTERNAL_TOKEN_MINT_SECRET` | already set | also keys the consent handoff |
| `READ_AUTH_ENABLED` | already `true`; confirm by observation, not by reading the config | spec §10.2 |

**MCP server (`mcp-server` service)**

| Variable | Value |
|---|---|
| `MCP_CANONICAL_RESOURCE` | the same string as Flask's, character for character |
| `MCP_AUTHORIZATION_SERVER` | the same string as Flask's `OAUTH_ISSUER`, no trailing slash |
| `MCP_INTROSPECTION_CLIENT_ID`, `MCP_INTROSPECTION_CLIENT_SECRET` | the same pair as Flask's |
| `INTERNAL_TOKEN_MINT_SECRET` | the same value as Flask's (it may already be set for the automint) |
| `FHIR_BASE_URL` | Flask's internal base ending in `/r6/fhir` (already set) |
| `MCP_AUTH_TOKEN` | already set; stays |
| `MCP_OAUTH_ENABLED` | **unset until §4** |
| `TRUST_PROXY_HOPS` | the platform's exact proxy hop count, read off the `X-Forwarded-For` chain the server sees on staging; unset trusts none. Too high, or any way in that skips the proxy, and one client rotating well-formed addresses can fill the pre-auth map (10,000 keys): every new address is then refused for up to a minute, signed-in callers included |
| `RATE_LIMIT_PREAUTH_MAX`, `RATE_LIMIT_MAX`, `MCP_INTROSPECTION_MAX` | optional; default 1200 and 120 requests a minute, and 300 introspection calls a minute for the whole process; anything but a positive integer refuses to start |

The server refuses to start with `MCP_OAUTH_ENABLED=true` and any of the
first four or `MCP_AUTH_TOKEN` missing, or with a non-canonical resource string. Optional, each
defaulting to today's value and refused at start if malformed:
`MCP_RESOURCE_NAME`, `MCP_RESOURCE_DOCUMENTATION` (an https URL) and
`MCP_SERVER_NAME` (a lowercase identifier). An OAuth token is accepted only
on the canonical resource's host, and `/health` no longer shows `FHIR_BASE_URL`.

The transport paths are rate limited twice: per client address before the
credential check (`RATE_LIMIT_PREAUTH_MAX`), then per tenant for an OAuth
grant, or per address for the static token (`RATE_LIMIT_MAX`). `/health` and
the well-known metadata are not limited, and every 429 carries `Retry-After`.
The client address comes from `X-Forwarded-For` only when `TRUST_PROXY_HOPS`
is set, so until it is, every caller behind the proxy shares one address
bucket. Set it on every MCP service and redeploy. The value must be the
exact hop count. Too high a value lets a caller choose its own address, and so
does any way in that skips the proxy (a platform hostname, the private
network): a request that arrives with fewer hops than the count has its
caller-written `X-Forwarded-For` entries believed. Anything but 0 to 3 refuses
to start. IPv6 callers are counted per /64, so a caller holding a larger
prefix (a /56 or /48) gets one bucket per /64 in it. An entry that is not an
address shares one bucket.

**CareAgents (web and worker, from the same stage)**

| Variable | Value |
|---|---|
| `HEALTHCLAW_MINT_SECRET` | the same value as Flask's `INTERNAL_TOKEN_MINT_SECRET` (already set) |
| `HEALTHCLAW_PUBLIC_BASE` | `https://app.healthclaw.io` |
| `CARE_REAL_RECORDS` | `allowlist` with the first clinician's account email, or `on` |

## 3. Deploys, in order

1. Flask: lands with each merge. After the last held branch merges, run the
   four curls from spec §3: the root discovery document, the PRM once
   `MCP_CANONICAL_RESOURCE` is set on the MCP server, and the two endpoints.
2. MCP server: stage and `railway up` per `reference` notes in the deploy
   runbook, with `MCP_OAUTH_ENABLED` still unset. Confirm `/health` reports
   `oauth.enabled: false` and that the unauthenticated `initialize` is 401
   with `resource_metadata` in the challenge (phase 1 is now live because the
   resource is set and DNS answers from Railway).
3. CareAgents web and worker from one stage (#644 is the stale build this
   also clears). Confirm `/authorize?req=x` answers the "not valid" page and
   not a 500.

## 4. Enable, staging first

1. Set `MCP_OAUTH_ENABLED=true` on the MCP server. `/health` shows
   `oauth.enabled: true`.
2. Run the walkthrough against production with the demo policy
   (`CAREAGENTS_CONSENT_URL` still unset on Flask):
   `MCP_URL=https://mcp.healthclaw.io/mcp MCP_AUTH_TOKEN=<static> bash services/agent-orchestrator/qa/oauth-walkthrough.sh`.
   Exit 0 is the gate. Exit 1 names the guarantee that broke; stop there.
3. Set `CAREAGENTS_CONSENT_URL` on Flask. From now on the MCP audience sends
   a browser to careagents.cloud to decide.
4. The end-user run (spec §8.4): from claude.ai, Settings, Connectors, Add
   custom connector, URL `https://mcp.healthclaw.io/mcp`, no client id or
   secret. Sign in on the consent page, choose the synthetic connection
   first, approve with the passkey, and ask Claude for the demo patient's
   records. Then the same with a real connection, on the owner's own account
   only. Record what Claude did at each step; that transcript closes #568.

## 5. Rollback

`MCP_OAUTH_ENABLED=false` on the MCP server, then redeploy or restart. Every
connector token is refused again within the five-minute cache window; the
static token path never changed. Unsetting `CAREAGENTS_CONSENT_URL` on Flask
returns the MCP audience to the demo tenant. Neither step opens anything.

## 6. Things that will look like bugs and are not

- The PRM and the enriched challenge are served only when the request `Host`
  is `mcp.healthclaw.io`. On the platform hostname the server answers exactly
  as before. That is RFC 9728 conformance, not a missing feature.
- A token minted for the FHIR surface is refused at the MCP server with 401,
  never 403. That is the audience check working.
- The first hour after enabling, an old connector session that cached a
  refusal keeps refusing until its cache expires.
- CareAgents' consent page shows only connection labels, provider names and
  the client's name. It never shows records.

## 7. Third-party agent harnesses are clients, not surfaces

Reviewed 13 September 2026, Muse row updated 26 September: the OpenAI Agents API (public beta, 10 Sep),
xAI's Grok Bot (early beta, 11 Aug) and Meta's Muse (8 Sep). None needs a
new server. Each consumes the same Streamable HTTP endpoint with the same
bearer or OAuth token, and every call still passes redaction, audit,
step-up and the human gate on our side. What differs between them is how
they hold the credential, how they surface approvals, and where the
returned data goes afterwards. Those three things decide which tenant
class each may see.

| Harness | Reaches us how | Holds the credential | Approval model | Data after it leaves us |
|---|---|---|---|---|
| OpenAI Agents API | `type: mcp`, HTTP transport, `connection_origin: service` | Inline `transport.authorization` (encrypted, not echoed) or a reusable vault | Developer-defined; the harness sees our "pending approval" and waits | Session state retained by OpenAI; US residency only; **no ZDR**, and a self-hosted sandbox does not change that |
| Grok Bot | Remote MCP over the public internet only | On a cloud computer that **all of one user's bots share** | Prompt rules plus "Auto Review" | Not stated in the public material |
| Meta Muse | A custom integration the agent builds itself from an MCP URL, over Streamable HTTP, from Meta's cloud | A daemon outside the agent's runtime; the agent sees a placeholder | Sensitive actions pause for the user; Meta does not review user-built integrations | Stated not shared with ads systems; a reviewed connector directory opened 18 Sep |

The Agents API tool block, for the walkthrough in §4 run from there instead
of claude.ai:

```json
{
  "type": "mcp",
  "server_label": "healthclaw",
  "transport": {
    "type": "http",
    "server_url": "https://mcp.healthclaw.io/mcp",
    "authorization": "Bearer <token from the consent flow>"
  },
  "connection_origin": "service",
  "required": true
}
```

Rules that follow from the table:

- **Real-records tenants stay off every harness that retains session state
  without ZDR** until a BAA covers it. Synthetic tenants and the supervised
  beta (#718) are fine today. This is the same ruling the claude.ai
  connector needs; it is tracked on #701, not here.
- **No static deployment token goes into a harness vault or onto a shared
  cloud computer.** The OAuth path is the credential for these surfaces:
  per-agent, short-lived, revocable from the consent page. Long sessions
  ("days") outlive a step-up token by design; the refresh token (#698) is
  what keeps them alive, and revoking it is what ends them.
- **A harness's own approval controls are not our human gate.** They are
  welcome, but the action rail's approval endpoint is the mechanism; a
  harness that skips its own prompt still cannot commit a clinical write.
- **The browser path is the one to watch.** An agent driving the consumer
  app through a signed-in browser reads what that account can read. The
  consumer app's own consent and beta flags govern that, not this runbook.
