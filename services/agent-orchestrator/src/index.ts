/**
 * FHIR R6 Agent Orchestrator - MCP Server
 *
 * Uses the official @modelcontextprotocol/sdk to expose FHIR tools
 * via the Model Context Protocol.
 *
 * Transports (priority order):
 * 1. Streamable HTTP: POST /mcp (preferred — OpenAI & Anthropic compatible)
 * 2. SSE: GET /sse + POST /messages (legacy MCP transport)
 * 3. HTTP bridge: POST /mcp/rpc (convenience for non-MCP Python clients)
 *
 * Security:
 * - CORS with deny-by-default (requires explicit ALLOWED_ORIGINS)
 * - Origin header validation (DNS rebinding protection)
 * - Rate limiting per-client
 * - OAuth bearer token forwarding
 * - Tenant + step-up header forwarding
 */

import express from "express";
import { Server } from "@modelcontextprotocol/sdk/server/index.js";
import { SSEServerTransport } from "@modelcontextprotocol/sdk/server/sse.js";
import {
  CallToolRequestSchema,
  McpError,
  ListToolsRequestSchema,
} from "@modelcontextprotocol/sdk/types.js";
import crypto from "crypto";
import net from "net";
import { FHIRTools, hasGrantMarker, shlGenerateEnabled } from "./tools";
import { executeMCPTool } from "./mcp-tool-result";
import { fetchWithTimeout } from "./fetch-timeout";

const { version: SERVER_VERSION } = require("../package.json") as {
  version: string;
};

const app = express();
app.use(express.json());

// Public demo mode: an explicit, opt-in exception to the production auth
// requirement. When MCP_PUBLIC_DEMO is set, the server runs UNAUTHENTICATED but
// is hard-pinned to a single synthetic demo tenant — an open caller can never
// reach a real tenant or bring-your-own PHI. This is how the keyless
// "60-second" demo endpoint runs; the real product server keeps its
// MCP_AUTH_TOKEN and never sets this flag. Read per-request (like
// MCP_AUTH_TOKEN) rather than cached, so config is authoritative at call time.
function isPublicDemo(): boolean {
  return (
    process.env.MCP_PUBLIC_DEMO === "true" || process.env.MCP_PUBLIC_DEMO === "1"
  );
}
function demoTenant(): string {
  return process.env.MCP_DEMO_TENANT || "desktop-demo";
}

// Minimal request access log so we can see which probes from marketplace
// platforms (PromptOpinion, Devpost reviewers, Claude Desktop) actually reach
// us. Logs to stderr only; bodies are NOT logged.
app.use((req, _res, next) => {
  const origin = req.headers.origin || "-";
  const ua = (req.headers["user-agent"] || "-").toString().slice(0, 80);
  const ct = req.headers["content-type"] || "-";
  console.error(`[req] ${req.method} ${req.url} origin=${origin} ct=${ct} ua=${ua}`);
  next();
});

function isMCPTransportPath(path: string): boolean {
  const normalizedPath = path.toLowerCase();
  return (
    normalizedPath === "/mcp" ||
    normalizedPath.startsWith("/mcp/") ||
    normalizedPath === "/sse" ||
    normalizedPath.startsWith("/sse/") ||
    normalizedPath === "/messages" ||
    normalizedPath.startsWith("/messages/")
  );
}

function tokenMatches(actual: string, expected: string): boolean {
  const actualBytes = Buffer.from(actual);
  const expectedBytes = Buffer.from(expected);
  return (
    actualBytes.length === expectedBytes.length &&
    crypto.timingSafeEqual(actualBytes, expectedBytes)
  );
}

function isMCPBearerCredential(authorization: string | undefined): boolean {
  const expectedToken = process.env.MCP_AUTH_TOKEN;
  const match = /^Bearer (.+)$/i.exec(authorization || "");
  return Boolean(
    expectedToken && match && tokenMatches(match[1], expectedToken)
  );
}

// --- Phase 3: authorization-server tokens, behind MCP_OAUTH_ENABLED ---
//
// docs/specs/2026-08-16-mcp-authorization.md §3.5, §3.6 and §13.6. A bearer
// that is not MCP_AUTH_TOKEN is a candidate OAuth access token. It is accepted
// only when Flask's introspection says it is live, its audience is exactly
// MCP_CANONICAL_RESOURCE, it carries a read scope and it has not expired.
// Anything else is the same 401 as today. Off (the default), no introspection
// happens and every non-static bearer is refused, which is R7's rollback.
//
// On this path the caller's own credentials never reach Flask: the tenant
// comes from introspection and nowhere else, the Authorization header is
// dropped, the tool-argument overrides are discarded, and the downstream
// credential is a read-scoped step-up token this server mints for the
// consented tenant (tools.ts). Introspection is a hard dependency and fails
// closed: Flask unreachable means 401, never a guess.
export interface OAuthGrant {
  tenantId: string;
  clientId: string;
  scopes: string[];
  tokenHash: string;
  expiresAtMs: number;
}

const INTROSPECTION_CACHE = new Map<string, { grant: OAuthGrant; expiresAtMs: number }>();
// A deliberate limit, not an oversight: a "yes" is served from here without
// asking again, so a grant the engine has stopped honouring (consent revoked,
// the tenant closed, or its imported records have no Patient, #1335) keeps
// reading through this server for up to this long. Nothing invalidates the
// entry early; that is tracked as #1183.
// revoked-consent-window.test.ts pins the bound and its five-minute ceiling.
export const INTROSPECTION_CACHE_TTL_MS = 5 * 60 * 1000;
// A "no" is remembered too (#675), under the same key, so a client looping on
// a stale token or a scanner walking the endpoint costs one authorization-
// server round trip per window, not one per request. Thirty seconds: well
// under the shortest token lifetime (the access token's OAUTH_TOKEN_TTL,
// 3600s by default), so a token that becomes valid is refused for at most
// this long. One does: a tenant whose imported records had no Patient gets
// one, and its tokens go from inactive back to active (#1335). Only an answer
// counts: a server that could not be asked is a 401 now and a fresh question
// next time.
const INTROSPECTION_NEGATIVE_CACHE = new Map<string, number>();
const INTROSPECTION_NEGATIVE_TTL_MS = 30 * 1000;
const TENANT_ID_PATTERN = /^[a-zA-Z0-9_-]{1,64}$/;
//: The internal marker extractHeaders sets on the OAuth path. Never copied
//: from a request, so a client cannot supply it.
export const OAUTH_GRANT_HEADER = "x-oauth-grant";

function oauthEnabled(): boolean {
  const raw = process.env.MCP_OAUTH_ENABLED;
  return raw === "true" || raw === "1";
}

function sha256Hex(value: string): string {
  return crypto.createHash("sha256").update(value).digest("hex");
}

function introspectionURL(): string {
  return `${FHIR_BASE_URL.replace(/\/$/, "")}/oauth/introspect`;
}

// Ask Flask. The answer is trusted only when every one of the conditions
// holds; a missing or odd field is a refusal, not a default. 401 for every
// failure, never 403: a wrong audience is a token that was never for us, and
// 403 would tell the caller their token is recognised here (§3.5).
//
// "rejected" is the server's answer, or a token whose answer fails a condition;
// "unavailable" is no answer at all (not configured, unreachable, not 2xx,
// unparseable). Both are 401 to the caller; only the first is remembered.
async function introspect(token: string): Promise<OAuthGrant | "rejected" | "unavailable"> {
  const clientId = (process.env.MCP_INTROSPECTION_CLIENT_ID || "").trim();
  const clientSecret = (process.env.MCP_INTROSPECTION_CLIENT_SECRET || "").trim();
  const resource = (process.env.MCP_CANONICAL_RESOURCE || "").trim();
  if (!clientId || !clientSecret || !resource) return "unavailable";
  let body: Record<string, unknown>;
  try {
    const form = new URLSearchParams({ token, client_id: clientId, client_secret: clientSecret });
    const resp = await fetchWithTimeout(introspectionURL(), {
      method: "POST",
      headers: { "Content-Type": "application/x-www-form-urlencoded" },
      body: form.toString(),
    });
    if (!resp.ok) return "unavailable";
    body = (await resp.json()) as Record<string, unknown>;
  } catch {
    return "unavailable";
  }
  if (!body || body.active !== true) return "rejected";
  if (typeof body.aud !== "string" || body.aud !== resource) return "rejected";
  const scopes = typeof body.scope === "string" ? body.scope.split(/\s+/).filter(Boolean) : [];
  if (!scopes.some((s) => RESOURCE_SCOPES.includes(s))) return "rejected";
  if (typeof body.exp !== "number" || body.exp * 1000 <= Date.now()) return "rejected";
  if (typeof body.tenant_id !== "string" || !TENANT_ID_PATTERN.test(body.tenant_id)) return "rejected";
  return {
    tenantId: body.tenant_id,
    clientId: typeof body.client_id === "string" ? body.client_id : "unknown",
    scopes,
    tokenHash: sha256Hex(token),
    expiresAtMs: body.exp * 1000,
  };
}

// The process-wide introspection budget is spent: answer 429, do not ask.
// A class, so the caller tells it from a grant with instanceof rather than by
// a field name a future grant field could share.
class IntrospectionThrottled {
  constructor(readonly retryAfter: number) {}
}

// Cached under the token's SHA-256 only, for at most five minutes and never
// past the token's own expiry, so a revoked consent, a closed tenant or one
// whose imported records have no Patient (#1335) stops being served within
// the window (and is still served until it ends, #1183),
// and the token value itself is never held (§9.7).
async function resolveOAuthGrant(
  token: string
): Promise<OAuthGrant | IntrospectionThrottled | null> {
  const key = sha256Hex(token);
  const now = Date.now();
  const cached = INTROSPECTION_CACHE.get(key);
  if (cached && cached.expiresAtMs > now) return cached.grant;
  INTROSPECTION_CACHE.delete(key);
  const refusedUntil = INTROSPECTION_NEGATIVE_CACHE.get(key);
  if (refusedUntil !== undefined && refusedUntil > now) return null;
  INTROSPECTION_NEGATIVE_CACHE.delete(key);
  // Only a question the caches could not answer spends the budget.
  const retryAfter = spendIntrospectionBudget();
  if (retryAfter !== null) return new IntrospectionThrottled(retryAfter);
  const answer = await introspect(token);
  if (answer === "unavailable") return null;
  if (answer === "rejected") {
    INTROSPECTION_NEGATIVE_CACHE.set(key, now + INTROSPECTION_NEGATIVE_TTL_MS);
    return null;
  }
  const expiresAtMs = Math.min(now + INTROSPECTION_CACHE_TTL_MS, answer.expiresAtMs);
  INTROSPECTION_CACHE.set(key, { grant: answer, expiresAtMs });
  return answer;
}

function resetOAuthStateForTests(): void {
  INTROSPECTION_CACHE.clear();
  INTROSPECTION_NEGATIVE_CACHE.clear();
}

// --- RFC 9728 protected-resource metadata (phase 1, behind the constant) ---
//
// docs/specs/2026-08-16-mcp-authorization.md §3.2/§3.4, as amended 2026-09-02.
// The canonical resource identifier is one pinned string, and everything below
// is derived from it. Unset, none of this runs: the well-known paths 404 and
// the challenge stays a bare `Bearer`, which is today's behaviour. Read
// per-request like MCP_AUTH_TOKEN so config is authoritative at call time;
// assertMCPCanonicalResourceConfigured re-reads it at boot so a malformed value
// refuses to start rather than disabling the feature in silence.
//
// This admits nobody. It adds two unauthenticated documents that hold no
// secret, name no tenant and grant nothing, and two parameters on a refusal
// that is still a refusal.
const RESOURCE_SCOPES = ["fhir.read", "context.read"];
const PRM_BASE_PATH = "/.well-known/oauth-protected-resource";

// The check that matters is not "is this a URL" but "will the document we serve
// survive RFC 9728 §3.3". A client derives the resource identifier by removing
// the well-known segment from the URL it fetched, and rejects the document if
// `resource` is not that string. So the configured value must already BE the
// identifier a client derives, character for character — the constant is
// advertised verbatim as `resource`, while the URL that carries it is built
// from the parsed origin and path.
//
// Nine shapes parse as https URLs and fail that: a host or scheme in mixed case
// (the URL parser lowercases both), an explicit `:443` (dropped), a `?query` or
// `#fragment` (not in the path), `user:pass@` userinfo (also a credential we
// would then publish in an unauthenticated, CORS-open document), a bare
// trailing slash, and dot segments (resolved). Each one boots a server whose
// own challenge points at a document the challenge's reader will refuse — the
// §9.3 "confidently wrong" mode, which is the failure this check exists to
// catch. Verified by starting the server on each value and fetching the
// document at the URL its own challenge advertises.
function parseCanonicalResource(raw: string | undefined): URL | null {
  if (!raw || !raw.trim()) return null;
  const trimmed = raw.trim();
  let parsed: URL;
  try {
    parsed = new URL(trimmed);
  } catch {
    return null;
  }
  if (parsed.protocol !== "https:" || !parsed.hostname) return null;
  // `origin` re-serializes: lowercased scheme and host, no userinfo, no default
  // port. `pathname` is normalized and excludes query and fragment. A root path
  // contributes nothing, because protectedResourceMetadataURL appends nothing
  // for it and the identifier a client derives therefore has no trailing slash.
  const canonicalForm =
    parsed.pathname === "/" ? parsed.origin : `${parsed.origin}${parsed.pathname}`;
  if (trimmed !== canonicalForm) return null;
  return parsed;
}

function canonicalResource(): URL | null {
  return parseCanonicalResource(process.env.MCP_CANONICAL_RESOURCE);
}

// --- Connector identity ---
//
// Who this deployment says it is: the authorization server it sends clients
// to, the name and documentation link in its metadata, and the name it reports
// as serverInfo. Each has a variable, and the fallback is the value that used
// to be written here, so a deployment that sets none publishes what it always
// did. A second deployment of the same image sets its own.
//
// One table serves boot and requests, so the two cannot disagree about what is
// valid. A value that fails its check is never published: boot refuses it
// (assertMCPConnectorIdentityConfigured), and a request that meets one anyway
// gets null from identityValue and treats it as the off state.
//
// The authorization server is advertised verbatim and a client compares it,
// character for character, with the issuer that server publishes (RFC 8414
// §3.3). So it takes the same canonical-form check as the resource: https, no
// userinfo, no query, no trailing slash on a bare origin.
const MAX_IDENTITY_URL_LENGTH = 2048;

function isPlainHttpsURL(value: string): boolean {
  if (/[\s"<>\\]/.test(value)) return false;
  try {
    const parsed = new URL(value);
    return (
      parsed.protocol === "https:" &&
      Boolean(parsed.hostname) &&
      !parsed.username &&
      !parsed.password
    );
  } catch {
    return false;
  }
}

const CONNECTOR_IDENTITY = {
  MCP_AUTHORIZATION_SERVER: {
    fallback: "https://app.healthclaw.io",
    shape: "an https:// issuer in canonical form (no userinfo, query, fragment or trailing slash)",
    valid: (v: string) =>
      v.length <= MAX_IDENTITY_URL_LENGTH && parseCanonicalResource(v) !== null,
  },
  MCP_RESOURCE_NAME: {
    fallback: "HealthClaw Guardrails",
    shape: "1 to 80 characters with no control characters",
    valid: (v: string) => v.length <= 80 && !/[\u0000-\u001f\u007f]/.test(v),
  },
  MCP_RESOURCE_DOCUMENTATION: {
    fallback: "https://app.healthclaw.io/r6/fhir/docs/privacy-policy",
    shape: "an absolute https:// URL with no userinfo or whitespace",
    valid: (v: string) => v.length <= MAX_IDENTITY_URL_LENGTH && isPlainHttpsURL(v),
  },
  MCP_SERVER_NAME: {
    fallback: "healthclaw-guardrails",
    shape: "a lowercase identifier of 1 to 64 characters (a-z, 0-9, dot, dash, underscore)",
    valid: (v: string) => /^[a-z0-9][a-z0-9._-]{0,63}$/.test(v),
  },
};
type IdentityVariable = keyof typeof CONNECTOR_IDENTITY;

// Blank is unset, which is the fallback. Read per-request like the resource.
function identityValue(
  name: IdentityVariable,
  env: NodeJS.ProcessEnv = process.env
): string | null {
  const raw = (env[name] || "").trim();
  if (!raw) return CONNECTOR_IDENTITY[name].fallback;
  return CONNECTOR_IDENTITY[name].valid(raw) ? raw : null;
}

// A name is only a label, so a bad one falls back to the default label. The
// metadata values get no such fallback: see protectedResourceMetadata.
function serverName(): string {
  return identityValue("MCP_SERVER_NAME") ?? CONNECTOR_IDENTITY.MCP_SERVER_NAME.fallback;
}

// RFC 9728 §3.1 inserts the resource's path after the well-known segment, so
// `https://host/mcp` is described at `<host>/.well-known/oauth-protected-resource/mcp`.
// Built from the constant and never from req.hostname. RFC 9728 §3.3 has a
// client reject a document whose `resource` is not the identifier it inserted
// into the well-known path, so what we advertise cannot follow the request —
// whatever any proxy in front of us does or does not rewrite.
function protectedResourceMetadataURL(resource: URL): string {
  const path = resource.pathname === "/" ? "" : resource.pathname;
  return `${resource.origin}${PRM_BASE_PATH}${path}`;
}

// `resourceIdentifier` is the configured string as configured, not a
// re-serialized URL, so it string-equals the audience the client will request
// and the authorization server will record. Nothing here comes from the
// request.
//
// Null when an identity value fails its check. There is no document then, and
// no pointer to one: falling back to the default would send this deployment's
// clients to an authorization server nobody configured for it.
function protectedResourceMetadata(
  resourceIdentifier: string
): Record<string, unknown> | null {
  const authorizationServer = identityValue("MCP_AUTHORIZATION_SERVER");
  const resourceName = identityValue("MCP_RESOURCE_NAME");
  const resourceDocumentation = identityValue("MCP_RESOURCE_DOCUMENTATION");
  if (!authorizationServer || !resourceName || !resourceDocumentation) return null;
  return {
    resource: resourceIdentifier,
    authorization_servers: [authorizationServer],
    scopes_supported: RESOURCE_SCOPES,
    bearer_methods_supported: ["header"],
    resource_name: resourceName,
    resource_documentation: resourceDocumentation,
  };
}

// A document whose `resource` disagrees with the host it was fetched from is
// rejected by a conformant client (RFC 9728 §3.3), and that reads to a partner
// as our bug. Until DNS points the canonical name here, the platform hostname
// keeps answering exactly as it does today.
const HOST_HEADER_PATTERN = /^(?:[A-Za-z0-9.-]+|\[[0-9A-Fa-f:.]+\])(?::\d+)?$/;

function hostIsCanonical(req: express.Request, resource: URL): boolean {
  const host = req.headers.host;
  if (typeof host !== "string" || !host) return false;
  // Host is parsed as a URL below, and a URL parser reads more than a host:
  // `other@canonical`, `canonical/x`, `canonical?x`, `canonical#x` and
  // percent-encoded dots would all come back with the canonical hostname. Only
  // a plain host name or bracketed IPv6 literal, with an optional port, is one.
  if (!HOST_HEADER_PATTERN.test(host)) return false;
  try {
    return new URL(`https://${host}`).hostname === resource.hostname.toLowerCase();
  } catch {
    return false;
  }
}

function challengeHeader(req: express.Request): string {
  const resource = canonicalResource();
  if (!resource || !hostIsCanonical(req, resource)) return "Bearer";
  // The pointer below is only as good as the document it points at.
  if (!protectedResourceMetadata(resource.href)) return "Bearer";

  const authorization = req.headers.authorization;
  const credentialPresented =
    typeof authorization === "string" && authorization.trim().length > 0;
  // RFC 6750 §3.1: SHOULD NOT send `error` when no credential was presented —
  // there is no token to call invalid. The description below distinguishes
  // nothing on purpose: expired, wrong audience and not-a-token recover
  // identically, and telling them apart is an oracle for a caller with no
  // business getting one. It never carries the credential or a tenant.
  const params = credentialPresented
    ? [
        'error="invalid_token"',
        'error_description="The access token is invalid, expired, or was not issued for this resource."',
      ]
    : [];
  params.push(`resource_metadata="${protectedResourceMetadataURL(resource)}"`);
  params.push(`scope="${RESOURCE_SCOPES.join(" ")}"`);
  return `Bearer ${params.join(", ")}`;
}

// --- Rate Limiting (in-memory) ---
//
// Two buckets, keyed on who the caller is rather than on the socket's peer.
// Behind a hosting proxy every request arrives from the proxy, so a peer-keyed
// limiter is one bucket for everybody.
//
// - In front of the credential check, one per client address with a high
//   ceiling. A bearer is not checked yet, so the address is the only key
//   available, and this is what keeps a flood of bad tokens from turning
//   into a flood of introspection requests. A caller cannot pick its address
//   only when TRUST_PROXY_HOPS is the exact hop count and every request comes
//   through the proxy: a request that skips the proxy, or a count set too
//   high, lets the caller's own X-Forwarded-For entries become the key.
//   Clients that reach us from a shared range of addresses count together
//   here.
// - Behind it, one per tenant when the caller holds an OAuth grant. The
//   tenant rather than the token, because each refresh issues a new token
//   and a token-keyed count would start over. A static token, the demo and
//   an open server have no tenant and are counted per address, as before.
//
// Only the transport paths are limited. /health and the well-known metadata
// are cheap, unauthenticated, and must answer while a flood is being refused:
// a platform health probe that shares the bucket restarts the server.

// How many proxies sit in front of this server. Express then believes exactly
// that many X-Forwarded-For entries, counted from the right; whatever a caller
// prepends is ignored. Unset or 0 believes none, which is right for a server
// reached directly. A value larger than the real hop count lets a caller
// choose its own key, so it must be the platform's exact count. The cap of
// MAX_TRUST_PROXY_HOPS is a guess, not a measurement: the production count is
// unknown until the staging run reads the X-Forwarded-For chain (runbook
// §8.4). If that reading is above the cap, the server refuses to start, and
// the cap must be raised in the same change that sets the count. Malformed or
// too large is refused at boot (assertTrustProxyHopsConfigured); here it
// trusts nothing.
const MAX_TRUST_PROXY_HOPS = 3;

function parseTrustProxyHops(raw: string | undefined): number | null {
  if (raw === undefined || !raw.trim()) return 0;
  const trimmed = raw.trim();
  if (!/^\d+$/.test(trimmed)) return null;
  const hops = Number(trimmed);
  return hops <= MAX_TRUST_PROXY_HOPS ? hops : null;
}

app.set("trust proxy", parseTrustProxyHops(process.env.TRUST_PROXY_HOPS) ?? 0);

type RateBucket = { count: number; resetAt: number };
const preAuthRateLimitMap = new Map<string, RateBucket>();
const rateLimitMap = new Map<string, RateBucket>();
const RATE_LIMIT_WINDOW_MS = 60_000;
// Requests a minute. Unset keeps the default. A typo must not become NaN,
// which refused every request after each window's first: anything but a
// positive integer is refused at boot (assertRateLimitConfigured), and here
// keeps the default.
const RATE_LIMIT_DEFAULTS = {
  RATE_LIMIT_MAX: 120,
  RATE_LIMIT_PREAUTH_MAX: 1200,
  MCP_INTROSPECTION_MAX: 300,
};
type RateLimitVariable = keyof typeof RATE_LIMIT_DEFAULTS;

function parseRateLimitCeiling(
  name: RateLimitVariable,
  env: NodeJS.ProcessEnv
): number | null {
  const raw = env[name];
  if (raw === undefined || !raw.trim()) return RATE_LIMIT_DEFAULTS[name];
  const trimmed = raw.trim();
  if (!/^\d+$/.test(trimmed)) return null;
  const ceiling = Number(trimmed);
  return Number.isSafeInteger(ceiling) && ceiling > 0 ? ceiling : null;
}

// Boot refuses a malformed ceiling (assertRateLimitConfigured). A module
// loaded another way keeps the default, and says so once, naming the
// variable and never the value.
for (const name of Object.keys(RATE_LIMIT_DEFAULTS) as RateLimitVariable[]) {
  if (parseRateLimitCeiling(name, process.env) === null) {
    console.error(
      `[rate-limit] ${name} is not a positive integer; using the default, ${RATE_LIMIT_DEFAULTS[name]}`
    );
  }
}

const RATE_LIMIT_MAX =
  parseRateLimitCeiling("RATE_LIMIT_MAX", process.env) ??
  RATE_LIMIT_DEFAULTS.RATE_LIMIT_MAX;
const RATE_LIMIT_PREAUTH_MAX =
  parseRateLimitCeiling("RATE_LIMIT_PREAUTH_MAX", process.env) ??
  RATE_LIMIT_DEFAULTS.RATE_LIMIT_PREAUTH_MAX;
// Introspection requests a minute, for the whole process. The address bucket
// bounds one source; this bounds what every source together can ask of the
// authorization server, whatever the address ceiling or the hop count. A
// grant already cached costs nothing and is still served when it is spent.
const MCP_INTROSPECTION_MAX =
  parseRateLimitCeiling("MCP_INTROSPECTION_MAX", process.env) ??
  RATE_LIMIT_DEFAULTS.MCP_INTROSPECTION_MAX;
const introspectionBudget = new Map<string, RateBucket>();

// No more than this many keys per bucket map. A key lives a window or two,
// so the bound is on distinct callers a minute. When a map is full, keys
// whose window has ended are swept; if it is still full, a new key is
// refused rather than evicting a live one, which would hand its caller a
// fresh allowance.
const RATE_LIMIT_MAX_KEYS_DEFAULT = 10_000;
let rateLimitMaxKeys = RATE_LIMIT_MAX_KEYS_DEFAULT;
// Per full map, the earliest window end seen at its last sweep. A bucket's
// window end only moves later, and a new key's ends after every key already
// held, so until that time no key can have expired and a new key is refused
// without walking the map. Past it, one sweep frees at least one key.
const fullMapLiveUntil = new Map<Map<string, RateBucket>, number>();
let rateLimitSweeps = 0;

// Every kind of refusal writes one line per window: a ceiling reached in
// each map (pre-auth, post-auth, the introspection budget) and a full map.
// An operator seeing only 429s can then tell a flood from a quiet day or a
// misconfiguration. The map's name and counts only, never an address, a
// tenant or a token; one line per kind per window however many refusals.
const sharedRefusalLoggedUntil = new Map<string, number>();

function logSharedRefusal(condition: string, detail: string, now: number): void {
  if ((sharedRefusalLoggedUntil.get(condition) ?? 0) > now) return;
  sharedRefusalLoggedUntil.set(condition, now + RATE_LIMIT_WINDOW_MS);
  console.error(`[rate-limit] ${condition}: ${detail}`);
}
const SESSION_TTL_MS = 30 * 60 * 1000;

// Never 0: a client told to retry in 0 s retries at once.
function secondsUntil(resetAt: number, now: number): number {
  return Math.max(1, Math.ceil((resetAt - now) / 1000));
}

// Seconds until the caller may try again when refused, else null.
function checkRateLimit(
  buckets: Map<string, RateBucket>,
  key: string,
  max: number,
  mapName: string
): number | null {
  const now = Date.now();
  const entry = buckets.get(key);
  if (!entry && buckets.size >= rateLimitMaxKeys) {
    let soonest = fullMapLiveUntil.get(buckets) ?? -Infinity;
    if (now > soonest) {
      rateLimitSweeps++;
      soonest = Infinity;
      for (const [other, bucket] of buckets) {
        if (now > bucket.resetAt) buckets.delete(other);
        else soonest = Math.min(soonest, bucket.resetAt);
      }
      // Remembered only while the map is still full; otherwise the next
      // time it fills, it sweeps afresh.
      if (buckets.size >= rateLimitMaxKeys) fullMapLiveUntil.set(buckets, soonest);
      else fullMapLiveUntil.delete(buckets);
    }
    if (buckets.size >= rateLimitMaxKeys) {
      const retryAfter = secondsUntil(soonest, now);
      logSharedRefusal(
        `${mapName} map full`,
        `${buckets.size} live keys, new callers refused for ${retryAfter} s`,
        now
      );
      return retryAfter;
    }
  }
  if (!entry || now > entry.resetAt) {
    buckets.set(key, { count: 1, resetAt: now + RATE_LIMIT_WINDOW_MS });
    return null;
  }
  entry.count++;
  if (entry.count <= max) return null;
  const retryAfter = secondsUntil(entry.resetAt, now);
  logSharedRefusal(`${mapName} ceiling reached`, `${max} a minute, refused for ${retryAfter} s`, now);
  return retryAfter;
}

function spendIntrospectionBudget(): number | null {
  return checkRateLimit(introspectionBudget, "all", MCP_INTROSPECTION_MAX, "introspection budget");
}

function isRateLimited(req: express.Request): boolean {
  // Preflight answers below without reaching a handler, and it did not consume
  // budget when the limiter sat further down the chain. Keep it that way: a
  // browser client spends its allowance on requests, not on asking permission.
  return req.method !== "OPTIONS" && isMCPTransportPath(req.path);
}

// The bucket key for a client address. Spellings of one address are one key:
// an IPv4-mapped IPv6 address is its IPv4 address. An IPv6 address is keyed
// by its /64, the usual allocation to one subscriber, so the addresses inside
// one /64 share a bucket. A caller allocated a larger prefix (a /56 or /48)
// still gets one bucket per /64 in it. Anything that is not an
// address (a planted X-Forwarded-For entry when the hop count is too high)
// shares one bucket rather than minting a bucket per string.
const UNPARSEABLE_ADDRESS_KEY = "unparseable";

// The eight 16-bit groups of a valid IPv6 address (net.isIPv6 first). A
// dotted IPv4 tail is two groups.
function ipv6Groups(address: string): number[] {
  const [head, tail] = address.split("::");
  const groups = (part: string | undefined): number[] =>
    part
      ? part.split(":").flatMap((g) => {
          if (!g.includes(".")) return [parseInt(g, 16)];
          const [a, b, c, d] = g.split(".").map(Number);
          return [(a << 8) | b, (c << 8) | d];
        })
      : [];
  const left = groups(head);
  const right = tail === undefined ? [] : groups(tail);
  return [...left, ...Array(8 - left.length - right.length).fill(0), ...right];
}

function addressKey(raw: string | undefined): string {
  const address = (raw || "").trim().toLowerCase();
  if (net.isIPv4(address)) return address;
  if (!net.isIPv6(address)) return UNPARSEABLE_ADDRESS_KEY;
  const groups = ipv6Groups(address.split("%")[0]);
  // An IPv4-mapped address (::ffff:0:0/96) is its IPv4 address, in any
  // spelling: dotted, hex (::ffff:102:304) or written out in full.
  if (groups.slice(0, 5).every((g) => g === 0) && groups[5] === 0xffff) {
    return [groups[6] >> 8, groups[6] & 0xff, groups[7] >> 8, groups[7] & 0xff].join(".");
  }
  return `${groups.slice(0, 4).map((g) => g.toString(16)).join(":")}::/64`;
}

function clientAddress(req: express.Request): string {
  return addressKey(req.ip || req.socket.remoteAddress);
}

function refuseRateLimited(res: express.Response, retryAfterSeconds: number) {
  res.setHeader("Retry-After", String(retryAfterSeconds));
  return res.status(429).json({
    jsonrpc: "2.0",
    error: { code: -32000, message: "Rate limit exceeded" },
  });
}

app.use((req, res, next) => {
  if (!isRateLimited(req)) return next();
  const retryAfter = checkRateLimit(
    preAuthRateLimitMap,
    clientAddress(req),
    RATE_LIMIT_PREAUTH_MAX,
    "pre-auth"
  );
  if (retryAfter !== null) return refuseRateLimited(res, retryAfter);
  next();
});

// Rate limiting comes before the credential check on purpose. The check now
// makes a network call of its own (introspection), so a limiter placed after
// it lets an unauthenticated flood drive unbounded requests at the
// authorization server. A caller over the limit is refused here, having cost
// this server one map lookup and Flask nothing.
// Health probes and CORS preflight remain public. When configured, every MCP
// network transport requires the deployment-scoped bearer credential.
//
// With no static token the transports are open, which is the local
// development default. That stops the moment OAuth is on: a deployment that
// accepts tokens has real tenants behind it, so a missing static token must
// not mean "no check". Then only a valid OAuth bearer passes. Boot refuses
// this configuration too (assertMCPOAuthConfigured); this holds without it.
app.use(async (req, res, next) => {
  const expectedToken = process.env.MCP_AUTH_TOKEN;
  if (
    req.method === "OPTIONS" ||
    (!expectedToken && !oauthEnabled()) ||
    isPublicDemo() ||
    !isMCPTransportPath(req.path)
  ) {
    return next();
  }

  const authorization = req.headers.authorization;
  if (isMCPBearerCredential(authorization)) return next();

  // An OAuth token is honoured only on the canonical resource's own host. The
  // audience check in introspect() already refuses a token minted for another
  // resource; this refuses our own token arriving under another name, where
  // the challenge and the metadata already answer as if OAuth were off. It
  // sits before the cache, so a token accepted on the canonical host is not
  // then served elsewhere. The static credential above is not host-bound.
  const bearer = /^Bearer (.+)$/i.exec(authorization || "");
  const resource = canonicalResource();
  const onCanonicalHost = resource !== null && hostIsCanonical(req, resource);
  if (bearer && oauthEnabled() && onCanonicalHost) {
    const grant = await resolveOAuthGrant(bearer[1].trim());
    if (grant instanceof IntrospectionThrottled) return refuseRateLimited(res, grant.retryAfter);
    if (grant) {
      res.locals.oauthGrant = grant;
      return next();
    }
  }

  // The refusal is readable from a browser context (§9.4): it carries no
  // secret, names no tenant and grants nothing, and a 401 a browser can read
  // is still a 401. The transport's own origin allowlist is untouched.
  res.setHeader("WWW-Authenticate", challengeHeader(req));
  res.setHeader("Access-Control-Allow-Origin", "*");
  res.setHeader("Access-Control-Expose-Headers", "WWW-Authenticate");
  return res.status(401).json({ error: "Unauthorized" });
});

// The caller is known now. A grant's tenant is its key; everyone else is the
// address the pre-auth bucket already used.
app.use((req, res, next) => {
  if (!isRateLimited(req)) return next();
  const grant = res.locals.oauthGrant as OAuthGrant | undefined;
  const key = grant ? `tenant:${grant.tenantId}` : `addr:${clientAddress(req)}`;
  const retryAfter = checkRateLimit(rateLimitMap, key, RATE_LIMIT_MAX, "post-auth");
  if (retryAfter !== null) return refuseRateLimited(res, retryAfter);
  next();
});

// Railway / Heroku / Fly inject PORT; honor that first so the platform's
// public proxy can reach us, then fall back to the explicit MCP_PORT, then
// the default development port.
const PORT = process.env.PORT || process.env.MCP_PORT || 3001;
const FHIR_BASE_URL =
  process.env.FHIR_BASE_URL || "http://localhost:5000/r6/fhir";
const ALLOWED_ORIGINS = (process.env.ALLOWED_ORIGINS || "").split(",").filter(Boolean);

// Initialize FHIR tools
const fhirTools = new FHIRTools(FHIR_BASE_URL, {
  enableShlGenerate: shlGenerateEnabled(),
});

// Supported MCP protocol versions (newest first). /mcp is a hand-rolled
// JSON-RPC switch, so it claims only revisions whose transport rules it
// implements. 2025-03-26 is left out on purpose: that revision requires a
// server to accept JSON-RPC batches, and /mcp refuses them.
const SUPPORTED_PROTOCOL_VERSIONS = ["2025-11-25", "2025-06-18", "2024-11-05"];

// --- CORS Middleware (deny-by-default) ---

app.use((req, res, next) => {
  const origin = req.headers.origin;
  if (origin && ALLOWED_ORIGINS.length > 0 && ALLOWED_ORIGINS.includes(origin)) {
    res.setHeader("Access-Control-Allow-Origin", origin);
  }
  // If ALLOWED_ORIGINS is empty, no Access-Control-Allow-Origin is set (deny-by-default)
  res.setHeader("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS");
  res.setHeader(
    "Access-Control-Allow-Headers",
    "Content-Type, Authorization, X-Tenant-Id, X-Step-Up-Token, X-Agent-Id, X-Human-Confirmed, Mcp-Session-Id, MCP-Protocol-Version, X-FHIR-Server-URL, X-FHIR-Access-Token, X-Patient-ID, X-FHIR-Refresh-Token, X-FHIR-Refresh-Url"
  );
  res.setHeader("Access-Control-Expose-Headers", "Mcp-Session-Id, WWW-Authenticate");
  if (req.method === "OPTIONS") {
    // A browser preflights POST /mcp; without an allow-origin here it never
    // sends the request and never reads the 401 that says where to go
    // (§9.4, part 2 of #523). Answering `*` on the preflight lets the request
    // through to a refusal it can read; the actual response still carries an
    // allow-origin only for an allowlisted origin, so nothing the transport
    // returns becomes readable by any other page.
    if (isMCPTransportPath(req.path) && !res.getHeader("Access-Control-Allow-Origin")) {
      res.setHeader("Access-Control-Allow-Origin", "*");
    }
    return res.sendStatus(204);
  }
  next();
});

// --- Helper: extract forwarded headers from HTTP request ---

function extractHeaders(
  req: express.Request,
  grant?: OAuthGrant
): Record<string, string> {
  const h: Record<string, string> = {};
  if (grant) {
    // §3.6: on the OAuth path the tenant comes from introspection and from
    // nowhere else. The inbound Authorization header, any step-up token and
    // the bring-your-own-FHIR (SHARP) headers are all dropped: a consented
    // connection reaches one tenant through the guardrails and nothing else.
    h["x-tenant-id"] = grant.tenantId;
    h["x-agent-id"] = `oauth:${grant.clientId}`;
    h[OAUTH_GRANT_HEADER] = JSON.stringify({
      tenantId: grant.tenantId,
      tokenHash: grant.tokenHash,
      expiresAtMs: grant.expiresAtMs,
    });
    return h;
  }
  if (isPublicDemo()) {
    // Open demo endpoint: pin to the synthetic demo tenant and ignore every
    // client-supplied tenant, step-up, or bring-your-own-FHIR header, so an
    // unauthenticated caller can only ever reach synthetic demo data.
    h["x-tenant-id"] = demoTenant();
    return h;
  }
  const tenantId = req.headers["x-tenant-id"];
  if (typeof tenantId === "string") h["x-tenant-id"] = tenantId;
  const stepUp = req.headers["x-step-up-token"];
  if (typeof stepUp === "string") h["x-step-up-token"] = stepUp;
  const agentId = req.headers["x-agent-id"];
  if (typeof agentId === "string") h["x-agent-id"] = agentId;
  const auth = req.headers["authorization"];
  if (typeof auth === "string" && !isMCPBearerCredential(auth)) {
    h["authorization"] = auth;
  }
  const humanConfirmed = req.headers["x-human-confirmed"];
  if (typeof humanConfirmed === "string") h["x-human-confirmed"] = humanConfirmed;
  // SHARP-on-MCP context headers (Standardised Healthcare Agent Remote Protocol).
  // The agent host forwards the FHIR base URL + SMART access token on every call;
  // this server propagates them to Flask which builds a per-request upstream proxy.
  const fhirServerUrl = req.headers["x-fhir-server-url"];
  if (typeof fhirServerUrl === "string") h["x-fhir-server-url"] = fhirServerUrl;
  const fhirAccessToken = req.headers["x-fhir-access-token"];
  if (typeof fhirAccessToken === "string") h["x-fhir-access-token"] = fhirAccessToken;
  const patientId = req.headers["x-patient-id"];
  if (typeof patientId === "string") h["x-patient-id"] = patientId;
  // Optional refresh-token headers (PromptOpinion sends these when the agent
  // host authorized offline_access). Forwarded but not yet acted on.
  const refreshToken = req.headers["x-fhir-refresh-token"];
  if (typeof refreshToken === "string") h["x-fhir-refresh-token"] = refreshToken;
  const refreshUrl = req.headers["x-fhir-refresh-url"];
  if (typeof refreshUrl === "string") h["x-fhir-refresh-url"] = refreshUrl;
  return h;
}

// --- MCP Server Factory (creates per-session server instances) ---
//
// sessionHeaders: HTTP request headers captured when the session was initiated.
// For SSE these come from the GET /sse connection; for Streamable HTTP the
// tools/call handler re-extracts headers per-request and bypasses this factory,
// so sessionHeaders is only meaningfully used on the SSE path.

// FHIR context advertisement.
//
// Two parallel declarations so both ecosystems auto-detect compliance:
//
//   1. SHARP-on-MCP — vendor-neutral. Lives under
//      capabilities.experimental.{fhir_context_required, sharp}. No `spec`
//      URL: the domain the spec was published at lapsed and is unregistered,
//      so anyone could serve content under it (#626).
//
//   2. PromptOpinion FHIR extension
//      (https://docs.promptopinion.ai/fhir-context/mcp-fhir-context) — lives
//      under capabilities.extensions["ai.promptopinion/fhir-context"]. The
//      "scopes" array declares the SMART-on-FHIR scopes Po should request
//      from the agent host when launching us.
//
// Both specs converge on the same headers (X-FHIR-Server-URL,
// X-FHIR-Access-Token, X-Patient-ID, optionally X-FHIR-Refresh-Token /
// X-FHIR-Refresh-Url) so the underlying request flow is identical.
const SHARP_CAPABILITIES = {
  tools: {},
  extensions: {
    "ai.promptopinion/fhir-context": {
      scopes: [
        { name: "patient/*.read", required: true },
        { name: "patient/*.write", required: false },
        { name: "offline_access", required: false },
      ],
    },
  },
  experimental: {
    fhir_context_required: { required: true },
    sharp: {
      version: "1.0",
      headers: ["X-FHIR-Server-URL", "X-FHIR-Access-Token", "X-Patient-ID"],
    },
  },
};

const CREDENTIAL_ARGUMENTS = [
  "_tenantId",
  "_stepUpToken",
  "_authorization",
  "_fhirServerUrl",
  "_fhirAccessToken",
  "_patientId",
];

function stripCredentialArguments(toolArgs: Record<string, unknown>): void {
  for (const key of CREDENTIAL_ARGUMENTS) delete toolArgs[key];
}

// The SSE transport lets a client that cannot set HTTP headers pass tenant,
// step-up, bearer and SHARP context as underscored tool arguments. On the
// OAuth path (a session whose headers carry the grant marker) none of them is
// honoured — they are removed, not applied — exactly as the public demo pins
// them. Pure, so the property is asserted directly (R8 for this transport).
function applyToolArgumentOverrides(
  toolArgs: Record<string, unknown>,
  sessionHeaders: Record<string, string>
): Record<string, string> {
  const toolHeaders: Record<string, string> = { ...sessionHeaders };
  if (hasGrantMarker(sessionHeaders)) {
    stripCredentialArguments(toolArgs);
    return toolHeaders;
  }
  if (typeof toolArgs._tenantId === "string") {
    toolHeaders["x-tenant-id"] = toolArgs._tenantId as string;
    delete toolArgs._tenantId;
  }
  if (typeof toolArgs._stepUpToken === "string") {
    toolHeaders["x-step-up-token"] = toolArgs._stepUpToken as string;
    delete toolArgs._stepUpToken;
  }
  if (typeof toolArgs._authorization === "string") {
    toolHeaders["authorization"] = toolArgs._authorization as string;
    delete toolArgs._authorization;
  }
  if (typeof toolArgs._fhirServerUrl === "string") {
    toolHeaders["x-fhir-server-url"] = toolArgs._fhirServerUrl as string;
    delete toolArgs._fhirServerUrl;
  }
  if (typeof toolArgs._fhirAccessToken === "string") {
    toolHeaders["x-fhir-access-token"] = toolArgs._fhirAccessToken as string;
    delete toolArgs._fhirAccessToken;
  }
  if (typeof toolArgs._patientId === "string") {
    toolHeaders["x-patient-id"] = toolArgs._patientId as string;
    delete toolArgs._patientId;
  }
  return toolHeaders;
}

function createMCPServer(sessionHeaders: Record<string, string> = {}): Server {
  const server = new Server(
    { name: serverName(), version: SERVER_VERSION },
    { capabilities: SHARP_CAPABILITIES }
  );

  // A consented connection lists only the read allow-list (§13.6); the call
  // path enforces the same list, so a hidden tool is never merely unlisted.
  const oauth = hasGrantMarker(sessionHeaders);
  server.setRequestHandler(ListToolsRequestSchema, async () => {
    return { tools: fhirTools.getMCPToolSchemas({ oauth }) };
  });

  server.setRequestHandler(CallToolRequestSchema, async (request) => {
    const { name, arguments: args } = request.params;
    const toolArgs = (args ?? {}) as Record<string, unknown>;

    // Start with session-level headers (captured at connection time for SSE).
    // Tool-arg headers (_tenantId, _stepUpToken, _authorization, and the
    // SHARP trio) override session headers, allowing per-call overrides
    // without changing the connection — except on the OAuth path, where
    // they are discarded (P3-a, R8).
    const toolHeaders = applyToolArgumentOverrides(toolArgs, sessionHeaders);

    // Demo mode overrides every client-supplied header (incl. _tenantId tool
    // args) with the pinned synthetic tenant — an open caller stays boxed in.
    const finalHeaders = isPublicDemo()
      ? { "x-tenant-id": demoTenant() }
      : toolHeaders;
    return executeMCPTool(fhirTools, name, toolArgs, finalHeaders);
  });

  return server;
}

// --- Streamable HTTP Transport (preferred — /mcp endpoint) ---

interface StreamableSession {
  server: Server;
  lastActivity: number;
}

const streamableSessions = new Map<string, StreamableSession>();

// Negotiate protocol version: pick the best match between client and server
function negotiateProtocolVersion(clientVersion?: string): string {
  if (clientVersion && SUPPORTED_PROTOCOL_VERSIONS.includes(clientVersion)) {
    return clientVersion;
  }
  return SUPPORTED_PROTOCOL_VERSIONS[0]; // Default to latest supported
}

// Origin validation (DNS rebinding protection) on the Streamable HTTP
// endpoint. A present Origin that is not on ALLOWED_ORIGINS is 403, whether
// the list is set or not: 2025-11-25 makes that a MUST, and with the list
// unset no origin is allowed anyway (the CORS middleware gives none an
// allow-origin, so no page could read the answer). A request with no Origin,
// which is what a server-side client sends, is unaffected. It runs after the
// credential check, so a caller without a credential still gets the 401 that
// says where to authorize. /mcp/rpc, /sse and /messages are not covered yet
// (#1211).
function refuseForeignOrigin(req: express.Request, res: express.Response): boolean {
  const origin = req.headers.origin;
  if (origin === undefined || ALLOWED_ORIGINS.includes(origin)) return false;
  res.status(403).json({
    jsonrpc: "2.0",
    error: { code: -32600, message: "Origin not allowed" },
  });
  return true;
}

app.post("/mcp", async (req, res) => {
  if (refuseForeignOrigin(req, res)) return;

  const body = req.body;
  if (!body || !body.jsonrpc) {
    return res.status(400).json({
      jsonrpc: "2.0",
      error: { code: -32600, message: "Invalid JSON-RPC request" },
    });
  }

  const { id, method, params } = body;

  // Every request after initialize carries MCP-Protocol-Version (2025-06-18
  // and later). Absent is accepted: the 2024-11-05 floor never sends it.
  // Present and not one we speak is a 400, as the transport spec requires.
  const protocolVersionHeader = req.headers["mcp-protocol-version"];
  if (
    method !== "initialize" &&
    protocolVersionHeader !== undefined &&
    // Untested on purpose: Node joins a repeated header into one string, so
    // an array never arrives over HTTP. Kept as a type guard.
    (typeof protocolVersionHeader !== "string" ||
      !SUPPORTED_PROTOCOL_VERSIONS.includes(protocolVersionHeader))
  ) {
    return res.status(400).json({
      jsonrpc: "2.0",
      error: {
        code: -32600,
        message: `Unsupported MCP-Protocol-Version. Supported: ${SUPPORTED_PROTOCOL_VERSIONS.join(", ")}`,
      },
    });
  }

  const reqHeaders = extractHeaders(req, res.locals.oauthGrant as OAuthGrant | undefined);
  const requestSessionId = req.headers["mcp-session-id"] as string | undefined;
  const existingSession = requestSessionId
    ? streamableSessions.get(requestSessionId)
    : undefined;
  if (existingSession) existingSession.lastActivity = Date.now();

  // A session id the server does not know (expired, restarted, never issued)
  // is 404 for every method but initialize, so a keep-alive ping or a
  // notification learns its session is gone the same way tools/call does.
  // The transport makes this a MUST; 404 is what tells the client to
  // re-initialize.
  if (requestSessionId && !existingSession && method !== "initialize") {
    return res.status(404).json({
      jsonrpc: "2.0",
      ...(id !== undefined ? { id } : {}),
      error: {
        code: -32600,
        message:
          "Unknown or expired session. Re-initialize to obtain a new " +
          "Mcp-Session-Id, then retry.",
      },
    });
  }

  // Any other notification is accepted with 202 and no body (Streamable
  // HTTP). Nothing here acts on them: cancelled, progress and
  // roots/list_changed have no state to change on a server that answers
  // every request inline.
  if (
    typeof method === "string" &&
    method.startsWith("notifications/") &&
    method !== "notifications/initialized" &&
    id === undefined
  ) {
    return res.status(202).end();
  }

  try {
    switch (method) {
      case "initialize": {
        // Server ALWAYS generates session ID (prevent session fixation)
        const sessionId = crypto.randomUUID();
        const server = createMCPServer();
        streamableSessions.set(sessionId, { server, lastActivity: Date.now() });

        // Protocol version negotiation
        const clientVersion = params?.protocolVersion as string | undefined;
        const negotiatedVersion = negotiateProtocolVersion(clientVersion);

        res.setHeader("Mcp-Session-Id", sessionId);
        return res.json({
          jsonrpc: "2.0",
          id,
          result: {
            protocolVersion: negotiatedVersion,
            capabilities: SHARP_CAPABILITIES,
            serverInfo: { name: serverName(), version: SERVER_VERSION },
          },
        });
      }

      case "notifications/initialized": {
        // Notifications have no id and no response per JSON-RPC spec. The
        // transport asks for 202; this one stays 204 for now because an
        // existing regression test pins it. Clients treat both as accepted.
        // Flip to 202 with that test once #1198's hold on it is gone (#1210).
        return res.sendStatus(204);
      }

      case "ping": {
        // Liveness check: answered with an empty result, session or not.
        return res.json({ jsonrpc: "2.0", id, result: {} });
      }

      case "tools/list": {
        const tools = fhirTools.getMCPToolSchemas({ oauth: hasGrantMarker(reqHeaders) });
        return res.json({ jsonrpc: "2.0", id, result: { tools } });
      }

      case "tools/call": {
        // Require valid session for tool calls.
        //
        // The two failures below are NOT the same failure, and answering both
        // with 400 is what turned a routine session expiry into a dead
        // conversation for the first clinician to use this.
        //
        // Sessions live in an in-memory Map with a 30-minute idle TTL, so they
        // end constantly: every redeploy, every restart, every user who leaves
        // a chat open over lunch. Per the Streamable HTTP spec a server that
        // does not recognise an Mcp-Session-Id MUST answer 404, and a client
        // that receives 404 MUST re-initialise. That handshake is the entire
        // recovery mechanism, and 400 does not trigger it — the client reports
        // an execution error and stops.
        //
        // What made it hard to see: tools/list requires no session, so the
        // tool list kept rendering while every call failed. It looks like a
        // broken deployment and is a expired cookie.
        if (requestSessionId && !existingSession) {
          return res.status(404).json({
            jsonrpc: "2.0",
            id,
            error: {
              code: -32600,
              message:
                "Unknown or expired session. Re-initialize to obtain a new " +
                "Mcp-Session-Id, then retry.",
            },
          });
        }
        // No session id at all: the client never initialised. The spec calls
        // for 400 here, and there is nothing to recover — re-initialising is
        // what it should have done first.
        if (!existingSession) {
          return res.status(400).json({
            jsonrpc: "2.0",
            id,
            error: { code: -32600, message: "Invalid or missing session. Call initialize first." },
          });
        }

        if (!params || typeof params !== "object" || Array.isArray(params)) {
          return res.json({
            jsonrpc: "2.0",
            id,
            error: { code: -32602, message: "Invalid tool call parameters" },
          });
        }

        const toolName = params.name as string;
        const rawToolInput = params.arguments;

        if (typeof toolName !== "string" || !toolName) {
          return res.json({
            jsonrpc: "2.0",
            id,
            error: { code: -32602, message: "Missing tool name" },
          });
        }

        if (
          rawToolInput !== undefined &&
          (!rawToolInput || typeof rawToolInput !== "object" || Array.isArray(rawToolInput))
        ) {
          return res.json({
            jsonrpc: "2.0",
            id,
            error: { code: -32602, message: "Tool arguments must be an object" },
          });
        }
        const toolInput = (rawToolInput ?? {}) as Record<string, unknown>;
        if (hasGrantMarker(reqHeaders)) stripCredentialArguments(toolInput);

        const result = await executeMCPTool(
          fhirTools,
          toolName,
          toolInput,
          reqHeaders
        );
        return res.json({
          jsonrpc: "2.0",
          id,
          result,
        });
      }

      default:
        return res.json({
          jsonrpc: "2.0",
          id,
          error: { code: -32601, message: `Method not found: ${method}` },
        });
    }
  } catch (error: unknown) {
    if (error instanceof McpError) {
      return res.json({
        jsonrpc: "2.0",
        id,
        error: { code: error.code, message: error.message },
      });
    }
    const detail = error instanceof Error ? error.message : "Unknown error";
    console.error("Streamable HTTP error for method:", method, "-", detail);
    return res.json({
      jsonrpc: "2.0",
      id,
      error: { code: -32603, message: "Internal error" },
    });
  }
});

// GET /mcp — MCP Streamable HTTP spec says servers that don't expose a
// server-to-client SSE stream on this endpoint MUST return 405 (not 404)
// so spec-strict clients (PromptOpinion, MCP Inspector, etc.) can tell the
// channel is intentionally unsupported and continue with POST-only.
app.get("/mcp", (req, res) => {
  if (refuseForeignOrigin(req, res)) return;
  res.setHeader("Allow", "POST, DELETE, OPTIONS");
  res.status(405).json({
    jsonrpc: "2.0",
    error: {
      code: -32000,
      message: "GET not supported on this MCP endpoint. Use POST for client-to-server JSON-RPC; DELETE for session cleanup.",
    },
  });
});

// DELETE /mcp — session cleanup
app.delete("/mcp", (req, res) => {
  if (refuseForeignOrigin(req, res)) return;
  const sessionId = req.headers["mcp-session-id"] as string;
  if (sessionId) {
    streamableSessions.delete(sessionId);
  }
  res.sendStatus(204);
});

// --- Session cleanup: expire sessions after 30 minutes of inactivity ---
function cleanupExpiredRuntimeState(now: number = Date.now()): void {
  for (const [sessionId, session] of streamableSessions) {
    if (now - session.lastActivity > SESSION_TTL_MS) {
      streamableSessions.delete(sessionId);
    }
  }

  for (const [sessionId, session] of activeSessions) {
    if (now - session.lastActivity > SESSION_TTL_MS) {
      activeSessions.delete(sessionId);
      void session.transport.close().catch((error: unknown) => {
        console.error("Failed to close expired SSE session:", error);
      });
    }
  }

  for (const buckets of [preAuthRateLimitMap, rateLimitMap, introspectionBudget]) {
    for (const [key, bucket] of buckets) {
      if (now > bucket.resetAt) buckets.delete(key);
    }
  }

  const MAX_SESSIONS = 1000;
  if (streamableSessions.size > MAX_SESSIONS) {
    const iterator = streamableSessions.keys();
    const toDelete = streamableSessions.size - MAX_SESSIONS;
    for (let i = 0; i < toDelete; i++) {
      const key = iterator.next().value;
      if (key) streamableSessions.delete(key);
    }
  }
}

const sessionCleanupInterval = setInterval(cleanupExpiredRuntimeState, 60_000);
sessionCleanupInterval.unref?.();

// --- SSE Transport (legacy MCP, still supported) ---

const activeSessions = new Map<string, {
  transport: SSEServerTransport;
  headers: Record<string, string>;
  lastActivity: number;
  credential: string;
}>();

// An SSE session captures its headers at connect and every later POST to
// /messages rides on them, so the session is bound to the credential that
// opened it: the static token, or one OAuth token's hash. A request that
// authenticates as anything else is refused, or it would execute as the
// tenant the session was opened for. Streamable HTTP needs no such binding:
// its headers are resolved per request.
function sessionCredential(grant: OAuthGrant | undefined): string {
  return grant ? `oauth:${grant.tokenHash}` : "static";
}

app.get("/sse", async (req, res) => {
  // Capture headers from the SSE connection request and pass them into the
  // server instance so CallToolRequestSchema forwwards X-Tenant-ID on every tool call.
  const reqHeaders = extractHeaders(req, res.locals.oauthGrant as OAuthGrant | undefined);
  const server = createMCPServer(reqHeaders);
  const transport = new SSEServerTransport("/messages", res);
  activeSessions.set(transport.sessionId, {
    transport,
    headers: reqHeaders,
    lastActivity: Date.now(),
    credential: sessionCredential(res.locals.oauthGrant as OAuthGrant | undefined),
  });

  res.on("close", () => {
    activeSessions.delete(transport.sessionId);
  });

  await server.connect(transport);
});

app.post("/messages", async (req, res) => {
  const sessionId = req.query.sessionId as string;
  const session = activeSessions.get(sessionId);
  if (!session) {
    return res.status(400).json({ error: "Invalid or expired session" });
  }
  if (session.credential !== sessionCredential(res.locals.oauthGrant as OAuthGrant | undefined)) {
    return res.status(401).json({ error: "Unauthorized" });
  }
  session.lastActivity = Date.now();
  await session.transport.handlePostMessage(req, res, req.body);
});

// --- Legacy HTTP Bridge (for Python agent_client) ---

interface JSONRPCRequest {
  jsonrpc: string;
  id: string | number;
  method: string;
  params?: Record<string, unknown>;
}

app.post("/mcp/rpc", async (req, res) => {
  const rpcRequest: JSONRPCRequest = req.body;

  if (!rpcRequest || rpcRequest.jsonrpc !== "2.0" || !rpcRequest.method) {
    return res.status(400).json({
      jsonrpc: "2.0",
      error: { code: -32600, message: "Invalid JSON-RPC request" },
      id: rpcRequest?.id ?? null,
    });
  }

  const { id, method, params } = rpcRequest;
  const reqHeaders = extractHeaders(req, res.locals.oauthGrant as OAuthGrant | undefined);

  try {
    switch (method) {
      case "tools/list": {
        const tools = fhirTools.getMCPToolSchemas({ oauth: hasGrantMarker(reqHeaders) });
        return res.json({ jsonrpc: "2.0", id, result: { tools } });
      }

      case "tools/call": {
        const toolName = params?.name as string;
        const toolInput = (params?.arguments ?? {}) as Record<string, unknown>;

        if (!toolName) {
          return res.json({
            jsonrpc: "2.0",
            id,
            error: { code: -32602, message: "Missing tool name" },
          });
        }

        const result = await fhirTools.executeTool(toolName, toolInput, reqHeaders);
        return res.json({ jsonrpc: "2.0", id, result });
      }

      case "context/get": {
        const contextId = params?.contextId as string;
        if (!contextId) {
          return res.json({
            jsonrpc: "2.0",
            id,
            error: { code: -32602, message: "Missing contextId" },
          });
        }
        // A consented connection goes through the same gate and read-token
        // mint as tools/call; the raw request headers, grant marker included,
        // are never forwarded for it.
        const context = hasGrantMarker(reqHeaders)
          ? await fhirTools.executeTool("context_get", { context_id: contextId }, reqHeaders)
          : await fhirTools.getContext(contextId, reqHeaders);
        return res.json({ jsonrpc: "2.0", id, result: context });
      }

      default:
        return res.json({
          jsonrpc: "2.0",
          id,
          error: { code: -32601, message: `Method not found: ${method}` },
        });
    }
  } catch (error: unknown) {
    const detail = error instanceof Error ? error.message : "Unknown error";
    console.error("RPC error for method:", method, "-", detail);
    return res.json({
      jsonrpc: "2.0",
      id,
      error: { code: -32603, message: "Internal error" },
    });
  }
});

// --- Protected-resource metadata (RFC 9728) ---
//
// Mounted rather than declared per-path so the sub-path form always matches the
// path inside the constant, which is the same path the challenge advertises. A
// header pointing at a URL this server does not serve is the failure mode the
// spec's §9.3 calls the worst one: confidently wrong beats absent, for the
// partner reading the error.
//
// Both forms are served because clients try the sub-path first and the root
// second. `next()` on every other case leaves the response byte-identical to
// today's 404.
app.use(PRM_BASE_PATH, (req, res, next) => {
  if (req.method !== "GET" && req.method !== "HEAD") return next();

  const resource = canonicalResource();
  if (!resource || !hostIsCanonical(req, resource)) return next();

  const isPathInsertionForm = req.path === resource.pathname;
  const isRootForm = req.path === "/";
  if (!isPathInsertionForm && !isRootForm) return next();

  // Unauthenticated and readable cross-origin. A document a client must read
  // before it can authenticate cannot itself require authentication, and a
  // browser-context client that cannot read it is back at the dead end this
  // phase removes (spec §9.4). The transport endpoint's origin allowlist is
  // untouched.
  const document = protectedResourceMetadata(
    (process.env.MCP_CANONICAL_RESOURCE || "").trim()
  );
  if (!document) return next();
  res.setHeader("Access-Control-Allow-Origin", "*");
  return res.json(document);
});

// --- Health Check ---
//
// Unauthenticated, so it says nothing a stranger should not read. The engine's
// address is not here: in a deployment it is the private-network base, and the
// boot log already records it for the operator.

app.get("/health", (_req, res) => {
  res.json({
    status: "healthy",
    service: serverName(),
    version: SERVER_VERSION,
    transports: ["streamable-http", "sse", "http-bridge"],
    protocol: "MCP",
    protocolVersion: SUPPORTED_PROTOCOL_VERSIONS[0],
    supportedProtocolVersions: SUPPORTED_PROTOCOL_VERSIONS,
    activeSessions: {
      streamableHttp: streamableSessions.size,
      sse: activeSessions.size,
    },
    oauth: { enabled: oauthEnabled() },
    cors: {
      mode: ALLOWED_ORIGINS.length > 0 ? "allowlist" : "deny-all",
      allowedOrigins: ALLOWED_ORIGINS.length,
    },
    sharp: {
      compliant: true,
      version: "1.0",
      headers: ["X-FHIR-Server-URL", "X-FHIR-Access-Token", "X-Patient-ID"],
    },
    timestamp: new Date().toISOString(),
  });
});

// --- Start Server ---

function assertMCPAuthConfigured(env: NodeJS.ProcessEnv = process.env): void {
  const demo =
    env.MCP_PUBLIC_DEMO === "true" || env.MCP_PUBLIC_DEMO === "1";
  if (env.NODE_ENV === "production" && !env.MCP_AUTH_TOKEN?.trim() && !demo) {
    throw new Error(
      "MCP_AUTH_TOKEN is required when NODE_ENV=production " +
        "(or set MCP_PUBLIC_DEMO=true to run an unauthenticated, demo-tenant-only server)"
    );
  }
}

// A value that cannot be an audience is a configuration error, and the failure
// it would otherwise produce is silence: the routes 404 and the challenge stays
// bare, so phase 1 looks deployed and is not.
function assertMCPCanonicalResourceConfigured(
  env: NodeJS.ProcessEnv = process.env
): void {
  const raw = env.MCP_CANONICAL_RESOURCE;
  if (!raw || !raw.trim()) return; // Unset is the supported off state.
  if (!parseCanonicalResource(raw)) {
    // Names the variable and the shape, never the value: the rejected value may
    // be the reason it was rejected (userinfo credentials), and a boot crash is
    // the loudest place in the system to print one.
    throw new Error(
      "MCP_CANONICAL_RESOURCE must be an absolute https:// URL in canonical " +
        "form — lowercase scheme and host, no userinfo, no default port, no " +
        "query, no fragment, no trailing slash on a root path " +
        "(e.g. https://mcp.healthclaw.io/mcp)"
    );
  }
}

// Enabled means every piece it depends on is present, or the server does not
// start: a half-configured OAuth path would refuse every connector token in
// production and look, from outside, like a deploy that worked (§7).
function assertMCPOAuthConfigured(env: NodeJS.ProcessEnv = process.env): void {
  const raw = env.MCP_OAUTH_ENABLED;
  if (raw !== "true" && raw !== "1") return;
  // The authorization server has a fallback while this path is off and none
  // once it is on: a deployment that accepts tokens names who issues them, or
  // its metadata sends clients to the fallback's issuer instead of its own.
  const missing = [
    "MCP_AUTH_TOKEN",
    "MCP_CANONICAL_RESOURCE",
    "MCP_AUTHORIZATION_SERVER",
    "MCP_INTROSPECTION_CLIENT_ID",
    "MCP_INTROSPECTION_CLIENT_SECRET",
    "INTERNAL_TOKEN_MINT_SECRET",
  ].filter((name) => !env[name]?.trim());
  if (missing.length > 0 || !parseCanonicalResource(env.MCP_CANONICAL_RESOURCE)) {
    throw new Error(
      "MCP_OAUTH_ENABLED=true requires MCP_AUTH_TOKEN, a canonical MCP_CANONICAL_RESOURCE, " +
        "MCP_AUTHORIZATION_SERVER, " +
        "MCP_INTROSPECTION_CLIENT_ID, MCP_INTROSPECTION_CLIENT_SECRET and " +
        `INTERNAL_TOKEN_MINT_SECRET (missing: ${missing.join(", ") || "none, but the resource is not canonical"})`
    );
  }
}

// Reads the same table the requests read. Names the variable and the shape it
// must have, never the value, for the reason given above.
function assertMCPConnectorIdentityConfigured(
  env: NodeJS.ProcessEnv = process.env
): void {
  const invalid = (Object.keys(CONNECTOR_IDENTITY) as IdentityVariable[]).filter(
    (name) => identityValue(name, env) === null
  );
  if (invalid.length > 0) {
    throw new Error(
      invalid.map((name) => `${name} must be ${CONNECTOR_IDENTITY[name].shape}`).join("; ")
    );
  }
}

// Names the variable and the shape, never the value, for the reason above.
function assertTrustProxyHopsConfigured(
  env: NodeJS.ProcessEnv = process.env
): void {
  if (parseTrustProxyHops(env.TRUST_PROXY_HOPS) === null) {
    throw new Error(
      `TRUST_PROXY_HOPS must be an integer from 0 to ${MAX_TRUST_PROXY_HOPS}: the ` +
        "number of proxies in front of this server (unset or zero trusts no " +
        "X-Forwarded-For)"
    );
  }
}

// Same rule: names the variables and the shape, never the values.
function assertRateLimitConfigured(env: NodeJS.ProcessEnv = process.env): void {
  const invalid = (Object.keys(RATE_LIMIT_DEFAULTS) as RateLimitVariable[]).filter(
    (name) => parseRateLimitCeiling(name, env) === null
  );
  if (invalid.length > 0) {
    throw new Error(
      `${invalid.join(" and ")} must be a positive integer: requests a minute ` +
        "(unset keeps the default)"
    );
  }
}

if (require.main === module) {
  assertMCPAuthConfigured();
  assertTrustProxyHopsConfigured();
  assertRateLimitConfigured();
  assertMCPCanonicalResourceConfigured();
  assertMCPConnectorIdentityConfigured();
  assertMCPOAuthConfigured();
  app.listen(PORT, () => {
    console.error(`FHIR R6 MCP Server v${SERVER_VERSION} running on port ${PORT}`);
    console.error(`FHIR Base URL: ${FHIR_BASE_URL}`);
    console.error(`Streamable HTTP: http://localhost:${PORT}/mcp`);
    console.error(`SSE endpoint:    http://localhost:${PORT}/sse`);
    console.error(`HTTP bridge:     http://localhost:${PORT}/mcp/rpc`);
    console.error(`CORS: ${ALLOWED_ORIGINS.length > 0 ? `allowlist (${ALLOWED_ORIGINS.join(", ")})` : "deny-all (set ALLOWED_ORIGINS to enable)"}`);
    if (isPublicDemo()) {
      console.error(`PUBLIC DEMO MODE: unauthenticated, hard-pinned to synthetic tenant '${demoTenant()}'`);
    }
  });
}

function resetRateLimitForTests(): void {
  preAuthRateLimitMap.clear();
  rateLimitMap.clear();
  introspectionBudget.clear();
  rateLimitMaxKeys = RATE_LIMIT_MAX_KEYS_DEFAULT;
  fullMapLiveUntil.clear();
  sharedRefusalLoggedUntil.clear();
  rateLimitSweeps = 0;
}

function setRateLimitMaxKeysForTests(maxKeys: number): void {
  rateLimitMaxKeys = maxKeys;
}

function closeMCPServerForTests(): void {
  clearInterval(sessionCleanupInterval);
  resetRateLimitForTests();
  streamableSessions.clear();
  activeSessions.clear();
}

function cleanupExpiredRuntimeStateForTests(now: number): void {
  cleanupExpiredRuntimeState(now);
}

function getRuntimeStateForTests(): {
  streamableSessions: number;
  rateLimitBuckets: number;
  introspectionBudgetKeys: number;
  rateLimitMaxKeys: number;
  rateLimitSweeps: number;
} {
  return {
    streamableSessions: streamableSessions.size,
    rateLimitBuckets: preAuthRateLimitMap.size + rateLimitMap.size,
    introspectionBudgetKeys: introspectionBudget.size,
    rateLimitMaxKeys,
    rateLimitSweeps,
  };
}

export {
  app,
  RATE_LIMIT_DEFAULTS,
  resetRateLimitForTests,
  setRateLimitMaxKeysForTests,
  assertMCPAuthConfigured,
  assertMCPCanonicalResourceConfigured,
  assertMCPConnectorIdentityConfigured,
  assertMCPOAuthConfigured,
  assertTrustProxyHopsConfigured,
  assertRateLimitConfigured,
  addressKey,
  applyToolArgumentOverrides,
  resetOAuthStateForTests,
  sessionCredential,
  cleanupExpiredRuntimeStateForTests,
  closeMCPServerForTests,
  getRuntimeStateForTests,
  SERVER_VERSION,
};
