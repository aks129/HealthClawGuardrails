/**
 * Phase 3: the MCP server accepts authorization-server tokens (spec §3.5,
 * §3.6, §7, §8.2 R1–R8, §13.6), behind MCP_OAUTH_ENABLED.
 *
 * Flask is a mock here (introspection, the read-scoped mint, and the FHIR
 * read itself), so every assertion is about what this server sends and
 * refuses: which tenant reaches Flask, which credential, and that nothing a
 * caller supplied does. The invariant of §7 is asserted at every step: an
 * unauthenticated initialize never returns anything but 401.
 */
import http from "http";
import { AddressInfo } from "net";
import request from "supertest";

jest.mock("node-fetch", () => jest.fn());
import fetch from "node-fetch";
import {
  app,
  RATE_LIMIT_DEFAULTS,
  applyToolArgumentOverrides,
  assertMCPOAuthConfigured,
  closeMCPServerForTests,
  resetOAuthStateForTests,
  resetRateLimitForTests,
  sessionCredential,
} from "./index";
import { OAUTH_READ_TOOL_NAMES, OFF_LIST_REFUSAL, resetGrantReadTokenCacheForTests } from "./tools";

const mockFetch = fetch as unknown as jest.Mock;

const CANONICAL = "https://mcp.healthclaw.io/mcp";
const CANONICAL_HOST = "mcp.healthclaw.io";
const FHIR_RESOURCE = "https://app.healthclaw.io/r6/fhir";
const STATIC_TOKEN = "static-mcp-token-for-tests";
const OAUTH_TOKEN = "an-opaque-access-token-from-flask";
const TENANT = "ca-real-tenant";

interface Recorded {
  url: string;
  init: Record<string, any>;
}

let calls: Recorded[] = [];
let introspection: Record<string, unknown> | (() => never);

function respond(status: number, body: unknown) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
    text: async () => JSON.stringify(body),
    headers: { get: () => null },
  };
}

function installFlask() {
  mockFetch.mockImplementation(async (url: string, init: Record<string, any> = {}) => {
    calls.push({ url, init });
    if (url.endsWith("/oauth/introspect")) {
      if (typeof introspection === "function") return introspection();
      return respond(200, introspection);
    }
    if (url.endsWith("/internal/step-up-token")) {
      const body = JSON.parse(init.body || "{}");
      return respond(200, { token: `read-token-for-${body.tenant_id}`, tenant_id: body.tenant_id, scope: body.scope ?? null });
    }
    return respond(200, { resourceType: "Patient", id: "p-1" });
  });
}

function liveIntrospection(overrides: Record<string, unknown> = {}) {
  return {
    active: true,
    token_type: "Bearer",
    aud: CANONICAL,
    scope: "fhir.read context.read",
    tenant_id: TENANT,
    client_id: "cid-claude",
    exp: Math.floor(Date.now() / 1000) + 3600,
    ...overrides,
  };
}

const savedEnv: Record<string, string | undefined> = {};
const ENV_KEYS = [
  "MCP_CANONICAL_RESOURCE",
  "MCP_AUTH_TOKEN",
  "MCP_PUBLIC_DEMO",
  "MCP_OAUTH_ENABLED",
  "MCP_INTROSPECTION_CLIENT_ID",
  "MCP_INTROSPECTION_CLIENT_SECRET",
  "INTERNAL_TOKEN_MINT_SECRET",
  "ALLOWED_ORIGINS",
];

beforeEach(() => {
  for (const key of ENV_KEYS) savedEnv[key] = process.env[key];
  delete process.env.MCP_PUBLIC_DEMO;
  process.env.MCP_AUTH_TOKEN = STATIC_TOKEN;
  process.env.MCP_CANONICAL_RESOURCE = CANONICAL;
  process.env.MCP_OAUTH_ENABLED = "true";
  process.env.MCP_INTROSPECTION_CLIENT_ID = "mcp-server";
  process.env.MCP_INTROSPECTION_CLIENT_SECRET = "introspection-secret";
  process.env.INTERNAL_TOKEN_MINT_SECRET = "mint-secret";
  calls = [];
  introspection = liveIntrospection();
  mockFetch.mockReset();
  installFlask();
  resetOAuthStateForTests();
  resetRateLimitForTests();
  resetGrantReadTokenCacheForTests();
});

afterEach(() => {
  for (const [key, value] of Object.entries(savedEnv)) {
    if (value === undefined) delete process.env[key];
    else process.env[key] = value;
  }
});

// supertest's request(app) binds [::]:0 and then dials 127.0.0.1:<port>; a
// 127.0.0.1 listener another process holds on that port answers instead of
// this app. One server, bound to the address supertest dials.
let loopback: http.Server;
beforeAll(async () => {
  loopback = http.createServer(app);
  await new Promise<void>((resolve) => loopback.listen(0, "127.0.0.1", resolve));
});

afterAll(async () => {
  await new Promise<void>((resolve) => loopback.close(() => resolve()));
  closeMCPServerForTests();
});

function initialize(authorization?: string, target: Parameters<typeof request>[0] = loopback) {
  const req = request(target).post("/mcp").set("Host", CANONICAL_HOST);
  if (authorization) req.set("Authorization", authorization);
  return req.send({
    jsonrpc: "2.0",
    id: 1,
    method: "initialize",
    params: { protocolVersion: "2024-11-05", capabilities: {}, clientInfo: { name: "t", version: "0" } },
  });
}

async function session(): Promise<string> {
  const res = await initialize(`Bearer ${OAUTH_TOKEN}`);
  expect(res.status).toBe(200);
  return res.headers["mcp-session-id"];
}

function call(sessionId: string, name: string, args: Record<string, unknown>, authorization = `Bearer ${OAUTH_TOKEN}`) {
  return request(loopback)
    .post("/mcp")
    .set("Host", CANONICAL_HOST)
    .set("Authorization", authorization)
    .set("Mcp-Session-Id", sessionId)
    .send({ jsonrpc: "2.0", id: 2, method: "tools/call", params: { name, arguments: args } });
}

const introspections = () => calls.filter((c) => c.url.endsWith("/oauth/introspect"));
const mints = () => calls.filter((c) => c.url.endsWith("/internal/step-up-token"));
const flaskReads = () => calls.filter((c) => !c.url.endsWith("/oauth/introspect") && !c.url.endsWith("/internal/step-up-token"));

describe("the refusal chain (§8.2)", () => {
  test("R1: no credential is 401, readable from a browser, with a way forward", async () => {
    const res = await initialize();
    expect(res.status).toBe(401);
    expect(res.headers["www-authenticate"]).toContain("resource_metadata=");
    expect(res.headers["www-authenticate"]).not.toContain("error=");
    expect(res.headers["access-control-allow-origin"]).toBe("*");
    expect(res.headers["access-control-expose-headers"]).toContain("WWW-Authenticate");
    expect(introspections()).toHaveLength(0);
  });

  test("R2: a random string as bearer is 401 invalid_token", async () => {
    introspection = { active: false };
    const res = await initialize("Bearer garbage");
    expect(res.status).toBe(401);
    expect(res.headers["www-authenticate"]).toContain('error="invalid_token"');
    expect(res.body).toEqual({ error: "Unauthorized" });
  });

  test("R3: a token minted for the FHIR audience is refused here, 401 not 403", async () => {
    introspection = liveIntrospection({ aud: FHIR_RESOURCE });
    const res = await initialize(`Bearer ${OAUTH_TOKEN}`);
    expect(res.status).toBe(401);
    expect(introspections()).toHaveLength(1);
  });

  test.each([
    ["expired", { exp: Math.floor(Date.now() / 1000) - 5 }],
    ["no read scope", { scope: "fhir.write" }],
    ["no audience at all", { aud: undefined }],
    ["a near-miss audience", { aud: CANONICAL + "/" }],
    ["a tenant that is not a tenant id", { tenant_id: "../x; rm" }],
  ])("R4 and §8.3: %s is 401", async (_label, overrides) => {
    introspection = liveIntrospection(overrides);
    const res = await initialize(`Bearer ${OAUTH_TOKEN}`);
    expect(res.status).toBe(401);
  });

  test("R5: MCP_AUTH_TOKEN still opens the door and never touches Flask", async () => {
    const res = await initialize(`Bearer ${STATIC_TOKEN}`);
    expect(res.status).toBe(200);
    expect(introspections()).toHaveLength(0);
  });

  test("R7: MCP_OAUTH_ENABLED off refuses an otherwise valid token without asking Flask", async () => {
    delete process.env.MCP_OAUTH_ENABLED;
    const res = await initialize(`Bearer ${OAUTH_TOKEN}`);
    expect(res.status).toBe(401);
    expect(introspections()).toHaveLength(0);
  });

  test("introspection failing closed: Flask unreachable is 401, never a guess", async () => {
    introspection = () => {
      throw new Error("ECONNREFUSED");
    };
    const res = await initialize(`Bearer ${OAUTH_TOKEN}`);
    expect(res.status).toBe(401);
  });

  test("a preflight on the transport answers with an allow-origin so the 401 can be read", async () => {
    const res = await request(loopback).options("/mcp").set("Origin", "https://claude.ai").set("Host", CANONICAL_HOST);
    expect(res.status).toBe(204);
    expect(res.headers["access-control-allow-origin"]).toBe("*");
  });
});

describe("the positive chain on a consented tenant (§13.6)", () => {
  test("A7: a live token initializes and lists tools", async () => {
    const sessionId = await session();
    expect(sessionId).toBeTruthy();
    const res = await request(loopback)
      .post("/mcp")
      .set("Host", CANONICAL_HOST)
      .set("Authorization", `Bearer ${OAUTH_TOKEN}`)
      .set("Mcp-Session-Id", sessionId)
      .send({ jsonrpc: "2.0", id: 3, method: "tools/list" });
    expect(res.status).toBe(200);
    const listed = (res.body.result.tools as Array<{ name: string }>).map((t) => t.name).sort();
    expect(listed).toEqual([...OAUTH_READ_TOOL_NAMES].sort());
    expect(listed).not.toContain("action_propose");
  });

  test("the static token still lists the tools that stage actions", async () => {
    const res = await request(loopback)
      .post("/mcp")
      .set("Host", CANONICAL_HOST)
      .set("Authorization", `Bearer ${STATIC_TOKEN}`)
      .send({ jsonrpc: "2.0", id: 3, method: "tools/list" });
    const listed = (res.body.result.tools as Array<{ name: string }>).map((t) => t.name);
    expect(listed).toContain("action_propose");
    expect(listed).toContain("fhir_propose_write");
  });

  test("the legacy JSON-RPC listing is the read allow-list on the OAuth path too", async () => {
    const res = await request(loopback)
      .post("/mcp/rpc")
      .set("Host", CANONICAL_HOST)
      .set("Authorization", `Bearer ${OAUTH_TOKEN}`)
      .send({ jsonrpc: "2.0", id: 3, method: "tools/list" });
    expect(res.status).toBe(200);
    const listed = (res.body.result.tools as Array<{ name: string }>).map((t) => t.name).sort();
    expect(listed).toEqual([...OAUTH_READ_TOOL_NAMES].sort());
  });

  test("a read reaches Flask as the introspected tenant with a read-scoped token this server minted", async () => {
    const sessionId = await session();
    const res = await call(sessionId, "fhir_read", { resource_type: "Patient", resource_id: "p-1" });
    expect(res.status).toBe(200);
    expect(res.body.result.isError).toBeUndefined();

    expect(mints()).toHaveLength(1);
    const mint = mints()[0];
    expect(JSON.parse(mint.init.body)).toEqual({ tenant_id: TENANT, scope: "read" });
    expect(mint.init.headers["X-Internal-Secret"]).toBe("mint-secret");

    expect(flaskReads()).toHaveLength(1);
    const headers = flaskReads()[0].init.headers as Record<string, string>;
    expect(headers["X-Tenant-Id"]).toBe(TENANT);
    expect(headers["X-Step-Up-Token"]).toBe(`read-token-for-${TENANT}`);
    expect(headers["Authorization"]).toBeUndefined();
    expect(headers["X-Agent-Id"]).toBe("oauth:cid-claude");
  });

  test("R8: credentials in tool arguments reach Flask in no form on the OAuth path", async () => {
    const sessionId = await session();
    const res = await call(sessionId, "fhir_read", {
      resource_type: "Patient",
      resource_id: "p-1",
      _tenantId: "victim-tenant",
      _stepUpToken: "forged-step-up",
      _authorization: "Bearer forged-bearer",
      _fhirServerUrl: "https://evil.example/fhir",
      _fhirAccessToken: "upstream-token",
      _patientId: "someone-else",
    });
    expect(res.status).toBe(200);
    const flask = flaskReads();
    expect(flask).toHaveLength(1);
    const headers = flask[0].init.headers as Record<string, string>;
    expect(headers["X-Tenant-Id"]).toBe(TENANT);
    expect(headers["X-Step-Up-Token"]).toBe(`read-token-for-${TENANT}`);
    expect(headers["Authorization"]).toBeUndefined();
    expect(headers["X-FHIR-Server-URL"]).toBeUndefined();
    expect(headers["X-FHIR-Access-Token"]).toBeUndefined();
    expect(headers["X-Patient-ID"]).toBeUndefined();
    const everything = JSON.stringify(calls);
    for (const leaked of ["victim-tenant", "forged-step-up", "forged-bearer", "evil.example", "upstream-token", "someone-else"]) {
      expect(everything).not.toContain(leaked);
    }
  });

  test("the inbound Authorization header is not forwarded either (§3.6)", async () => {
    const sessionId = await session();
    await call(sessionId, "fhir_read", { resource_type: "Patient", resource_id: "p-1" });
    const everything = JSON.stringify(flaskReads());
    expect(everything).not.toContain(OAUTH_TOKEN);
  });

  test("a write-tier tool is refused before anything is sent", async () => {
    const sessionId = await session();
    const res = await call(sessionId, "fhir_commit_write", {
      resource: { resourceType: "Observation", status: "final" },
      operation: "create",
      _stepUpToken: "a-real-looking-step-up-token",
    });
    expect(res.status).toBe(200);
    expect(res.body.result.isError).toBe(true);
    expect(res.body.result.content[0].text).toContain("read-only");
    expect(mints()).toHaveLength(0);
    expect(flaskReads()).toHaveLength(0);
  });

  test("action_propose is refused before any call to the engine", async () => {
    const sessionId = await session();
    const res = await call(sessionId, "action_propose", {
      kind: "sms",
      payload: { to: "Clinic", phone: "+15555550100", body: "Synthetic test message" },
    });
    expect(res.status).toBe(200);
    expect(res.body.result.isError).toBe(true);
    expect(res.body.result.content[0].text).toContain("read-only");
    expect(mints()).toHaveLength(0);
    expect(flaskReads()).toHaveLength(0);
  });

  // action_status returned the full action payload to a read credential, and
  // curatr_evaluate persists curation state on the record it grades.
  test.each([
    ["action_status", { action_id: "act-1" }],
    ["curatr_evaluate", { resource_type: "Condition", resource_id: "c-1" }],
  ])("%s is off the allow-list: refused before any call to the engine", async (name, args) => {
    const sessionId = await session();
    const res = await call(sessionId, name, args);
    expect(res.body.result.isError).toBe(true);
    expect(res.body.result.content[0].text).toContain(OFF_LIST_REFUSAL);
    expect(mints()).toHaveLength(0);
    expect(flaskReads()).toHaveLength(0);
  });

  test("a read-tier tool outside the allow-list is refused before any call to the engine", async () => {
    const sessionId = await session();
    const res = await call(sessionId, "guardrail_conformance", { fresh: true });
    expect(res.status).toBe(200);
    expect(res.body.result.isError).toBe(true);
    // Its own refusal: the tool is not a write, so the write-rail text is wrong.
    expect(res.body.result.content[0].text).toContain(OFF_LIST_REFUSAL);
    expect(res.body.result.content[0].text).not.toContain("read-only");
    expect(mints()).toHaveLength(0);
    expect(flaskReads()).toHaveLength(0);
  });

  test("the mint refusing, or answering without the read scope, is a refusal here, not a wider call", async () => {
    const sessionId = await session();
    mockFetch.mockImplementation(async (url: string, init: Record<string, any> = {}) => {
      calls.push({ url, init });
      if (url.endsWith("/oauth/introspect")) return respond(200, liveIntrospection());
      if (url.endsWith("/internal/step-up-token")) return respond(200, { token: "full-token", tenant_id: TENANT, scope: null });
      return respond(200, { resourceType: "Patient" });
    });
    const res = await call(sessionId, "fhir_read", { resource_type: "Patient", resource_id: "p-1" });
    expect(res.body.result.isError).toBe(true);
    expect(res.body.result.content[0].text).toContain("read_credential_unavailable");
    expect(flaskReads()).toHaveLength(0);
  });

  test("introspection and the mint are cached under the token, once per token", async () => {
    const sessionId = await session();
    await call(sessionId, "fhir_read", { resource_type: "Patient", resource_id: "p-1" });
    await call(sessionId, "fhir_read", { resource_type: "Patient", resource_id: "p-2" });
    expect(introspections()).toHaveLength(1);
    expect(mints()).toHaveLength(1);
    expect(flaskReads()).toHaveLength(2);
    expect(JSON.stringify(calls)).not.toContain(OAUTH_TOKEN.slice(0, 12) + '"');
  });
});

describe("the tenant a consented connection reaches", () => {
  // The strip is top-level only. A tenant nested in a FHIR body is not a
  // tenant source: the engine takes the tenant from the header the grant path
  // sets, and only /internal/* routes read one from a body.
  test("a tenant nested in a resource body leaves the grant tenant as the only one sent", async () => {
    const sessionId = await session();
    await call(sessionId, "care_gaps", {
      resource: { resourceType: "Patient", meta: { tag: [{ code: "victim-tenant" }] }, tenant_id: "victim-tenant" },
    });
    expect(flaskReads()).toHaveLength(1);
    expect(flaskReads()[0].init.headers["X-Tenant-Id"]).toBe(TENANT);
    expect(mints().map((m) => JSON.parse(m.init.body).tenant_id)).toEqual([TENANT]);
  });
});

describe("the URL guard applies to token-mode sessions too", () => {
  // A change from main, stated in the PR: an id carrying an encoded slash,
  // backslash, $, ? or # used to be sent as one encoded segment.
  test("a static-token fhir_read with a slash in the id is refused before the engine", async () => {
    const init = await initialize(`Bearer ${STATIC_TOKEN}`);
    const res = await call(init.headers["mcp-session-id"], "fhir_read",
      { resource_type: "Patient", resource_id: "p/../x" }, `Bearer ${STATIC_TOKEN}`);
    expect(res.body.result.isError).toBe(true);
    expect(res.body.result.content[0].text).toContain("invalid_request_path");
    expect(flaskReads()).toHaveLength(0);
  });
});

describe("an allow-listed tool reaches only the path it was built for", () => {
  // Caught by fetch/search's own validation: a type the read tools accept and
  // an id in the engine's charset. None of these trip the URL guard.
  test.each([
    ["fetch", { id: "Foo/p-1" }],
    ["fetch", { id: "Patient/a b" }],
    ["search", { query: "Foo?status=active" }],
  ])("%s %j is refused before any call to the engine", async (name, args) => {
    const sessionId = await session();
    const res = await call(sessionId, name, args);
    expect(res.body.result.isError).toBe(true);
    expect(flaskReads()).toHaveLength(0);
  });

  // Caught by the URL guard alone: context_get validates nothing about its id,
  // so this is the shape of the next tool that forgets to. A consented
  // connection no longer offers context_get, so the guard is reached on a
  // static-token session.
  test.each(["..", "."])("context_get with id %s never leaves /context", async (contextId) => {
    const init = await initialize(`Bearer ${STATIC_TOKEN}`);
    const res = await call(init.headers["mcp-session-id"], "context_get", { context_id: contextId }, `Bearer ${STATIC_TOKEN}`);
    expect(res.body.result.isError).toBe(true);
    expect(res.body.result.content[0].text).toContain("invalid_request_path");
    expect(flaskReads()).toHaveLength(0);
  });
});

describe("R8 on the SSE transport, where the overrides live", () => {
  const overrides = {
    _tenantId: "victim-tenant",
    _stepUpToken: "forged-step-up",
    _authorization: "Bearer forged-bearer",
    _fhirServerUrl: "https://evil.example/fhir",
    _fhirAccessToken: "upstream-token",
    _patientId: "someone-else",
  };

  test("without a grant the overrides apply, as they always have", () => {
    const args: Record<string, unknown> = { resource_type: "Patient", ...overrides };
    const headers = applyToolArgumentOverrides(args, { "x-tenant-id": "session-tenant" });
    expect(headers["x-tenant-id"]).toBe("victim-tenant");
    expect(headers["x-step-up-token"]).toBe("forged-step-up");
    expect(headers["authorization"]).toBe("Bearer forged-bearer");
    expect(headers["x-fhir-server-url"]).toBe("https://evil.example/fhir");
    expect(args).toEqual({ resource_type: "Patient" });
  });

  test("with a grant every override is removed and none is applied", () => {
    const session = {
      "x-tenant-id": TENANT,
      "x-agent-id": "oauth:cid-claude",
      "x-oauth-grant": JSON.stringify({ tenantId: TENANT, tokenHash: "h", expiresAtMs: 1 }),
    };
    const args: Record<string, unknown> = { resource_type: "Patient", ...overrides };
    const headers = applyToolArgumentOverrides(args, session);
    expect(headers).toEqual(session);
    expect(args).toEqual({ resource_type: "Patient" });
  });
});

describe("an SSE session is bound to the credential that opened it", () => {
  test("the binding is the static token or one OAuth token's hash", () => {
    expect(sessionCredential(undefined)).toBe("static");
    const grant = { tenantId: TENANT, clientId: "c", scopes: ["fhir.read"], tokenHash: "abc", expiresAtMs: 1 };
    expect(sessionCredential(grant)).toBe("oauth:abc");
    expect(sessionCredential({ ...grant, tokenHash: "def" })).not.toBe(sessionCredential(grant));
  });

  test("a POST to /messages under another token is refused; the same token is accepted", async () => {
    const server = http.createServer(app);
    await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
    const port = (server.address() as AddressInfo).port;
    // The stream stays open while the POSTs below run: closing it would
    // delete the session, and a 400 for a vanished session is not the
    // refusal under test.
    let stream: http.ClientRequest | undefined;
    try {
      // Open the stream with the OAuth token and read the endpoint event.
      const sessionId = await new Promise<string>((resolve, reject) => {
        stream = http.request(
          { port, path: "/sse", method: "GET", headers: { Host: CANONICAL_HOST, Authorization: `Bearer ${OAUTH_TOKEN}` } },
          (res) => {
            if (res.statusCode !== 200) return reject(new Error(`sse ${res.statusCode}`));
            let buf = "";
            res.on("data", (chunk) => {
              buf += chunk.toString();
              const m = /sessionId=([A-Za-z0-9-]+)/.exec(buf);
              if (m) resolve(m[1]);
            });
          }
        );
        stream.on("error", () => { /* destroyed at the end */ });
        stream.end();
      });

      const post = (auth: string) =>
        new Promise<number>((resolve, reject) => {
          const req = http.request(
            { port, path: `/messages?sessionId=${sessionId}`, method: "POST",
              headers: { Host: CANONICAL_HOST, "Content-Type": "application/json", Authorization: auth } },
            (res) => { res.resume(); res.on("end", () => resolve(res.statusCode || 0)); }
          );
          req.on("error", reject);
          req.end(JSON.stringify({ jsonrpc: "2.0", id: 9, method: "ping" }));
        });

      // Another token, for another tenant, that introspection also accepts.
      introspection = liveIntrospection({ tenant_id: "some-other-tenant" });
      expect(await post("Bearer another-valid-token")).toBe(401);
      // The static credential is not this session's credential either.
      expect(await post(`Bearer ${STATIC_TOKEN}`)).toBe(401);
      // The token that opened it is accepted (the transport may already be
      // closed by then, which is any status but a refusal).
      introspection = liveIntrospection();
      expect(await post(`Bearer ${OAUTH_TOKEN}`)).not.toBe(401);
    } finally {
      stream?.destroy();
      await new Promise<void>((resolve) => server.close(() => resolve()));
    }
  });
});

describe("boot", () => {
  test("R6 still holds: production without the static token and without demo refuses to start", () => {
    const { assertMCPAuthConfigured } = require("./index");
    expect(() => assertMCPAuthConfigured({ NODE_ENV: "production" })).toThrow(/MCP_AUTH_TOKEN/);
  });

  test("enabled without every dependency refuses to start; unset is fine", () => {
    expect(() => assertMCPOAuthConfigured({})).not.toThrow();
    expect(() =>
      assertMCPOAuthConfigured({ MCP_OAUTH_ENABLED: "true", MCP_CANONICAL_RESOURCE: CANONICAL })
    ).toThrow(/MCP_INTROSPECTION_CLIENT_ID/);
    expect(() =>
      assertMCPOAuthConfigured({
        MCP_OAUTH_ENABLED: "true",
        MCP_CANONICAL_RESOURCE: "https://MCP.healthclaw.io/mcp",
        MCP_INTROSPECTION_CLIENT_ID: "a",
        MCP_INTROSPECTION_CLIENT_SECRET: "b",
        INTERNAL_TOKEN_MINT_SECRET: "c",
      })
    ).toThrow(/canonical/);
    expect(() =>
      assertMCPOAuthConfigured({
        MCP_OAUTH_ENABLED: "true",
        MCP_AUTH_TOKEN: STATIC_TOKEN,
        MCP_CANONICAL_RESOURCE: CANONICAL,
        MCP_AUTHORIZATION_SERVER: "https://app.healthclaw.io",
        MCP_INTROSPECTION_CLIENT_ID: "a",
        MCP_INTROSPECTION_CLIENT_SECRET: "b",
        INTERNAL_TOKEN_MINT_SECRET: "c",
      })
    ).not.toThrow();
  });
});

describe("the limiter runs before the credential check", () => {
  // Resolving a bearer token costs a POST to the authorization server. If the
  // limiter sat after that check, an unauthenticated flood would reach Flask
  // once per request. Past the limit this server must answer alone.
  // Two limits stand in front of an introspection call: the pre-auth bucket
  // per address, and the process-wide introspection budget. From one address
  // with fresh tokens, whichever is lower is reached first; with the defaults
  // that is the budget (300 under 1200), so this test passes if either limiter
  // works and does not by itself show the pre-auth bucket sits in front of
  // introspection. rate-limit.test.ts does: "a caller past the ceiling is
  // refused without an introspection call" (pre-auth, budget set above it)
  // and "past the budget a fresh token is refused with Retry-After and no
  // introspection call" (the budget, spread over addresses).
  // The ceilings come from the server's own defaults, so changing a default
  // cannot leave this test counting to the old number.
  const ceiling = (name: keyof typeof RATE_LIMIT_DEFAULTS) =>
    Number(process.env[name] || RATE_LIMIT_DEFAULTS[name]);
  const RATE_LIMIT_PREAUTH_MAX = ceiling("RATE_LIMIT_PREAUTH_MAX");
  const FIRST_LIMIT = Math.min(RATE_LIMIT_PREAUTH_MAX, ceiling("MCP_INTROSPECTION_MAX"));
  // Each test makes over a hundred sequential requests, and on a busy machine
  // they failed in two ways that had nothing to do with the limiter.
  // - They took longer than jest's default 5 s. The test timed out, and its
  //   loop, never cancelled, kept spending requests in the next test. A longer
  //   timeout alone would let a slow run cross the limiter's 60 s window and
  //   reset the count, so the clock stands still: nothing here depends on
  //   elapsed time. One server and a silenced request log also halve the run.
  // - request(loopback) listens on [::] and dials 127.0.0.1. On macOS another
  //   process can bind 127.0.0.1 on that same port and take the request: a
  //   preflight came back 401, which this app never answers to an OPTIONS.
  //   One server bound to 127.0.0.1 itself cannot be shadowed that way.
  const SLOW_LOOP_TIMEOUT_MS = 60_000;
  let server: http.Server;
  let nowSpy: jest.SpyInstance<number, []>;
  let errorSpy: jest.SpyInstance;

  beforeAll(async () => {
    server = http.createServer(app);
    await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  });

  afterAll(async () => {
    await new Promise<void>((resolve) => server.close(() => resolve()));
  });

  beforeEach(() => {
    const frozen = Date.now();
    nowSpy = jest.spyOn(Date, "now").mockImplementation(() => frozen);
    errorSpy = jest.spyOn(console, "error").mockImplementation(() => {});
  });

  afterEach(() => {
    nowSpy.mockRestore();
    errorSpy.mockRestore();
  });

  it("a caller past the limit is refused without an introspection call", async () => {
    // Flask answers "not a live token", so every one of these costs a call:
    // a distinct token each time, since a repeated one is remembered (#675).
    introspection = { active: false };
    for (let i = 0; i < FIRST_LIMIT; i++) {
      const res = await initialize(`Bearer not-a-token-this-server-knows-${i}`, server);
      expect(res.status).toBe(401);
    }
    const spent = introspections().length;
    expect(spent).toBe(FIRST_LIMIT);

    const refused = await initialize("Bearer not-a-token-this-server-knows", server);
    expect(refused.status).toBe(429);
    expect(introspections().length).toBe(spent);
  }, SLOW_LOOP_TIMEOUT_MS);

  it("preflight does not consume the allowance", async () => {
    for (let i = 0; i < RATE_LIMIT_PREAUTH_MAX + 5; i++) {
      const res = await request(server)
        .options("/mcp")
        .set("Host", CANONICAL_HOST)
        .set("Origin", "https://claude.ai");
      expect(res.status).toBe(204);
    }
    const after = await initialize(`Bearer ${OAUTH_TOKEN}`, server);
    expect(after.status).toBe(200);
  }, SLOW_LOOP_TIMEOUT_MS);
});

describe("a rejected token is remembered (#675)", () => {
  // Live grants were cached; a "no" was not, so a client looping on a stale
  // token, or a scanner walking the endpoint, turned one useless request into
  // one useless request plus one authorization-server round trip, up to the
  // rate limit. The negative answer is now cached under the same key, for a
  // window well under the shortest token lifetime.
  let now = 1_700_000_000_000;
  let nowSpy: jest.SpyInstance<number, []>;

  beforeEach(() => {
    now = 1_700_000_000_000;
    nowSpy = jest.spyOn(Date, "now").mockImplementation(() => now);
  });

  afterEach(() => {
    nowSpy.mockRestore();
  });

  it("a second presentation of a rejected token makes no second call", async () => {
    introspection = { active: false };
    expect((await initialize("Bearer stale-token")).status).toBe(401);
    expect(introspections().length).toBe(1);
    expect((await initialize("Bearer stale-token")).status).toBe(401);
    expect(introspections().length).toBe(1);
  });

  it("the memory expires, so a token is never refused for longer than the window", async () => {
    introspection = { active: false };
    expect((await initialize("Bearer stale-token")).status).toBe(401);
    now += 30 * 1000 + 1;
    introspection = liveIntrospection();
    expect((await initialize("Bearer stale-token")).status).toBe(200);
    expect(introspections().length).toBe(2);
  });

  it("an authorization server that could not be asked is not remembered as a no", async () => {
    // Fail closed now, ask again next time: an outage blip must not refuse a
    // good token for the whole window.
    introspection = () => {
      throw new Error("ECONNREFUSED");
    };
    expect((await initialize(`Bearer ${OAUTH_TOKEN}`)).status).toBe(401);
    introspection = liveIntrospection();
    expect((await initialize(`Bearer ${OAUTH_TOKEN}`)).status).toBe(200);
    expect(introspections().length).toBe(2);
  });
});
