/**
 * Configurable connector identity.
 *
 * Four values this server used to hard-code are read from the environment,
 * with the old values as defaults: the authorization server it sends clients
 * to, the name and documentation link in its protected-resource metadata, and
 * the name it reports as serverInfo. A second deployment of the same image can
 * then carry its own identity without a code change.
 *
 * Three properties are pinned here, each silent when broken:
 *
 *   1. With none of the variables set, nothing a client reads changes.
 *   2. A value that fails validation is never served: boot refuses it, and a
 *      request that somehow meets one gets no metadata at all, not a default
 *      that points at somebody else's authorization server.
 *   3. An OAuth token is honoured only on the canonical resource's own host,
 *      and the unauthenticated /health does not publish the engine's address.
 */
import http from "http";
import { AddressInfo } from "net";
import request from "supertest";

jest.mock("node-fetch", () => jest.fn());
import fetch from "node-fetch";

// FHIR_BASE_URL is read once, when index loads. Set before the require, or the
// /health scan below would look for an address the server never held.
const ENGINE_HOST = "engine.internal.test";
process.env.FHIR_BASE_URL = `http://${ENGINE_HOST}:5000/r6/fhir`;
const index = require("./index") as typeof import("./index");
const {
  app,
  assertMCPConnectorIdentityConfigured,
  assertMCPOAuthConfigured,
  closeMCPServerForTests,
  resetOAuthStateForTests,
  resetRateLimitForTests,
} = index;

const mockFetch = fetch as unknown as jest.Mock;

const CANONICAL = "https://mcp.example.test/mcp";
const CANONICAL_HOST = "mcp.example.test";
const OTHER_HOST = "other.example.test";
const PRM_PATH = "/.well-known/oauth-protected-resource/mcp";
const STATIC_TOKEN = "static-mcp-token-for-tests";
const OAUTH_TOKEN = "an-opaque-access-token";

const IDENTITY_KEYS = [
  "MCP_AUTHORIZATION_SERVER",
  "MCP_RESOURCE_NAME",
  "MCP_RESOURCE_DOCUMENTATION",
  "MCP_SERVER_NAME",
] as const;
const ENV_KEYS = [
  ...IDENTITY_KEYS,
  "MCP_CANONICAL_RESOURCE",
  "MCP_AUTH_TOKEN",
  "MCP_PUBLIC_DEMO",
  "MCP_OAUTH_ENABLED",
  "MCP_INTROSPECTION_CLIENT_ID",
  "MCP_INTROSPECTION_CLIENT_SECRET",
  "INTERNAL_TOKEN_MINT_SECRET",
];
const CONFIGURED = {
  MCP_AUTHORIZATION_SERVER: "https://auth.example.test",
  MCP_RESOURCE_NAME: "Example Connector",
  MCP_RESOURCE_DOCUMENTATION: "https://docs.example.test/privacy",
  MCP_SERVER_NAME: "example-connector",
};

let introspections = 0;

function respond(status: number, body: unknown) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
    text: async () => JSON.stringify(body),
    headers: { get: () => null },
  };
}

const savedEnv: Record<string, string | undefined> = {};

beforeEach(() => {
  for (const key of ENV_KEYS) {
    savedEnv[key] = process.env[key];
    delete process.env[key];
  }
  process.env.MCP_AUTH_TOKEN = STATIC_TOKEN;
  process.env.MCP_CANONICAL_RESOURCE = CANONICAL;
  introspections = 0;
  mockFetch.mockReset();
  mockFetch.mockImplementation(async (url: string) => {
    if (url.endsWith("/oauth/introspect")) {
      introspections += 1;
      return respond(200, {
        active: true,
        aud: CANONICAL,
        scope: "fhir.read context.read",
        tenant_id: "tenant-under-test",
        client_id: "cid",
        exp: Math.floor(Date.now() / 1000) + 3600,
      });
    }
    return respond(200, {});
  });
  resetOAuthStateForTests();
  resetRateLimitForTests();
});

afterEach(() => {
  for (const [key, value] of Object.entries(savedEnv)) {
    if (value === undefined) delete process.env[key];
    else process.env[key] = value;
  }
});

// One server bound to the address supertest dials (see oauth-path.test.ts).
let loopback: http.Server;
beforeAll(async () => {
  loopback = http.createServer(app);
  await new Promise<void>((resolve) => loopback.listen(0, "127.0.0.1", resolve));
});
afterAll(async () => {
  await new Promise<void>((resolve) => loopback.close(() => resolve()));
  closeMCPServerForTests();
});

function enableOAuth() {
  process.env.MCP_OAUTH_ENABLED = "true";
  process.env.MCP_INTROSPECTION_CLIENT_ID = "mcp-server";
  process.env.MCP_INTROSPECTION_CLIENT_SECRET = "introspection-secret";
  process.env.INTERNAL_TOKEN_MINT_SECRET = "mint-secret";
}

const INITIALIZE = {
  jsonrpc: "2.0",
  id: 1,
  method: "initialize",
  params: { protocolVersion: "2024-11-05", capabilities: {}, clientInfo: { name: "t", version: "0" } },
};

function initialize(host: string, token?: string) {
  const req = request(loopback).post("/mcp").set("Host", host);
  if (token) req.set("Authorization", `Bearer ${token}`);
  return req.send(INITIALIZE);
}

const metadata = () => request(loopback).get(PRM_PATH).set("Host", CANONICAL_HOST);

// The SSE transport builds its own Server, so its serverInfo is a second place
// the name is written. Open a stream, initialize over /messages, and read the
// answer off the stream.
async function sseServerName(): Promise<string> {
  const port = (loopback.address() as AddressInfo).port;
  const headers = { Host: CANONICAL_HOST, Authorization: `Bearer ${STATIC_TOKEN}` };
  let stream: http.ClientRequest | undefined;
  let timer: NodeJS.Timeout | undefined;
  try {
    return await new Promise<string>((resolve, reject) => {
      // An answer that never comes must fail this test, not hang the file.
      timer = setTimeout(() => reject(new Error("no serverInfo on the stream")), 3000);
      let posted = false;
      stream = http.request({ port, path: "/sse", method: "GET", headers }, (res) => {
        if (res.statusCode !== 200) return reject(new Error(`sse ${res.statusCode}`));
        let buf = "";
        res.on("data", (chunk) => {
          buf += chunk.toString();
          const sid = /sessionId=([A-Za-z0-9-]+)/.exec(buf);
          if (sid && !posted) {
            posted = true;
            const post = http.request({
              port, path: `/messages?sessionId=${sid[1]}`, method: "POST",
              headers: { ...headers, "Content-Type": "application/json" },
            }, (r) => r.resume());
            post.on("error", reject);
            post.end(JSON.stringify(INITIALIZE));
          }
          const name = /"serverInfo":\{"name":"([^"]*)"/.exec(buf);
          if (name) resolve(name[1]);
        });
      });
      stream.on("error", () => { /* destroyed below */ });
      stream.end();
    });
  } finally {
    clearTimeout(timer);
    stream?.destroy();
  }
}

// Status and challenge only, then hang up: /sse answers an admitted caller
// with a stream that never ends, and a test that waits for the body would
// hang exactly when the refusal under test is missing.
function probe(method: string, path: string, host: string, token: string) {
  const port = (loopback.address() as AddressInfo).port;
  return new Promise<{ status: number; challenge: string | undefined }>((resolve, reject) => {
    const req = http.request({
      port, path, method,
      headers: { Host: host, Authorization: `Bearer ${token}`, "Content-Type": "application/json" },
    }, (res) => {
      resolve({ status: res.statusCode || 0, challenge: res.headers["www-authenticate"] });
      req.destroy();
    });
    req.on("error", reject);
    req.end(method === "GET" ? undefined : JSON.stringify({ ...INITIALIZE, method: "tools/list" }));
  });
}

describe("with none of the variables set, the identity is what it was", () => {
  test("the metadata document is unchanged", async () => {
    const res = await metadata();
    expect(res.status).toBe(200);
    expect(res.body).toEqual({
      resource: CANONICAL,
      authorization_servers: ["https://app.healthclaw.io"],
      scopes_supported: ["fhir.read", "context.read"],
      bearer_methods_supported: ["header"],
      resource_name: "HealthClaw Guardrails",
      resource_documentation: "https://app.healthclaw.io/r6/fhir/docs/privacy-policy",
    });
  });

  test("serverInfo and /health carry the same name on every transport", async () => {
    const init = await initialize(CANONICAL_HOST, STATIC_TOKEN);
    expect(init.body.result.serverInfo.name).toBe("healthclaw-guardrails");
    expect(await sseServerName()).toBe("healthclaw-guardrails");
    const health = await request(loopback).get("/health");
    expect(health.body.service).toBe("healthclaw-guardrails");
  });

  test("a blank value is unset, not an empty identity", async () => {
    for (const key of IDENTITY_KEYS) process.env[key] = "   ";
    expect(() => assertMCPConnectorIdentityConfigured()).not.toThrow();
    const res = await metadata();
    expect(res.body.authorization_servers).toEqual(["https://app.healthclaw.io"]);
    expect(res.body.resource_name).toBe("HealthClaw Guardrails");
  });
});

describe("with the variables set, each published value is the variable", () => {
  beforeEach(() => Object.assign(process.env, CONFIGURED));

  // MUTATION: put the literal issuer back in `authorization_servers`, or a
  // literal back in `resource_name` or `resource_documentation`, and this
  // fails on that field.
  test("the metadata document names the configured server, name and link", async () => {
    const res = await metadata();
    expect(res.status).toBe(200);
    expect(res.body).toEqual({
      resource: CANONICAL,
      authorization_servers: [CONFIGURED.MCP_AUTHORIZATION_SERVER],
      scopes_supported: ["fhir.read", "context.read"],
      bearer_methods_supported: ["header"],
      resource_name: CONFIGURED.MCP_RESOURCE_NAME,
      resource_documentation: CONFIGURED.MCP_RESOURCE_DOCUMENTATION,
    });
  });

  // MUTATION: one test per place the name is written, so a literal put back
  // in any one of the three fails alone.
  test("serverInfo on /mcp is the configured name", async () => {
    const init = await initialize(CANONICAL_HOST, STATIC_TOKEN);
    expect(init.body.result.serverInfo.name).toBe(CONFIGURED.MCP_SERVER_NAME);
  });

  test("serverInfo on the SSE transport is the configured name", async () => {
    expect(await sseServerName()).toBe(CONFIGURED.MCP_SERVER_NAME);
  });

  test("/health reports the configured name", async () => {
    const health = await request(loopback).get("/health");
    expect(health.body.service).toBe(CONFIGURED.MCP_SERVER_NAME);
  });
});

describe("/health does not publish the engine's address", () => {
  // MUTATION: put `fhirBaseUrl` back in the /health body and this fails.
  test("no field carries the engine base, and the fields a probe reads remain", async () => {
    enableOAuth();
    const res = await request(loopback).get("/health").set("Host", OTHER_HOST);
    expect(res.status).toBe(200);
    expect(res.body).not.toHaveProperty("fhirBaseUrl");
    expect(JSON.stringify(res.body)).not.toContain(ENGINE_HOST);
    expect(res.body.status).toBe("healthy");
    expect(res.body.version).toBe(require("../package.json").version);
    expect(res.body.oauth).toEqual({ enabled: true });
  });
});

describe("an OAuth token is honoured only on the canonical host", () => {
  beforeEach(enableOAuth);

  test("on the canonical host a live token is accepted", async () => {
    const res = await initialize(CANONICAL_HOST, OAUTH_TOKEN);
    expect(res.status).toBe(200);
    expect(introspections).toBe(1);
  });

  // MUTATION: drop the host condition from the bearer check and every case
  // here answers 200 after asking the authorization server.
  test.each([
    ["POST", "/mcp"],
    ["POST", "/mcp/rpc"],
    ["GET", "/sse"],
  ])("on another host %s %s is 401 with a bare challenge and no introspection", async (method, path) => {
    const res = await probe(method, path, OTHER_HOST, OAUTH_TOKEN);
    expect(res.status).toBe(401);
    expect(res.challenge).toBe("Bearer");
    expect(introspections).toBe(0);
  });

  // The gate sits before the cache, not only before the question: a token
  // already accepted on the canonical host is still refused elsewhere.
  test("a token accepted on the canonical host is refused when replayed on another", async () => {
    expect((await initialize(CANONICAL_HOST, OAUTH_TOKEN)).status).toBe(200);
    const replay = await initialize(OTHER_HOST, OAUTH_TOKEN);
    expect(replay.status).toBe(401);
    expect(introspections).toBe(1);
  });

  test("with no canonical resource there is no canonical host, so no token is accepted", async () => {
    delete process.env.MCP_CANONICAL_RESOURCE;
    expect((await initialize(CANONICAL_HOST, OAUTH_TOKEN)).status).toBe(401);
    expect(introspections).toBe(0);
  });

  // The Host shape check must not refuse what a real client sends.
  test.each([`${CANONICAL_HOST}:443`, `${CANONICAL_HOST}:8443`, "MCP.Example.Test"])(
    "Host %s is still the canonical host",
    async (host) => {
      expect((await probe("POST", "/mcp", host, OAUTH_TOKEN)).status).toBe(200);
    }
  );

  // OAuth on with no static token is refused at boot. If it runs anyway, the
  // transports are not open: a valid OAuth bearer passes and nothing else.
  test("with no static token, only a valid OAuth bearer passes", async () => {
    delete process.env.MCP_AUTH_TOKEN;
    const none = await initialize(CANONICAL_HOST);
    expect(none.status).toBe(401);
    expect(none.headers["www-authenticate"]).toContain("resource_metadata=");
    expect((await initialize(OTHER_HOST)).status).toBe(401);
    expect((await probe("GET", "/sse", CANONICAL_HOST, "")).status).toBe(401);
    expect((await initialize(CANONICAL_HOST, OAUTH_TOKEN)).status).toBe(200);
    expect((await request(loopback).get("/health")).status).toBe(200);
  });

  test("with OAuth off and no static token, the local default stays open", async () => {
    delete process.env.MCP_AUTH_TOKEN;
    delete process.env.MCP_OAUTH_ENABLED;
    expect((await initialize(CANONICAL_HOST)).status).toBe(200);
  });

  test("the static token is admitted on any host, as before", async () => {
    expect((await initialize(OTHER_HOST, STATIC_TOKEN)).status).toBe(200);
    expect((await initialize(CANONICAL_HOST, STATIC_TOKEN)).status).toBe(200);
    expect(introspections).toBe(0);
  });
});

// The case the variables exist for: the same image deployed a second time at
// its own hostname, with OAuth on there, walked the way a client walks it.
describe("a second deployment with its own resource and identity, OAuth on", () => {
  beforeEach(() => {
    enableOAuth();
    Object.assign(process.env, CONFIGURED);
  });

  test("it starts, and refusal, metadata and admission all name this deployment", async () => {
    expect(() => assertMCPConnectorIdentityConfigured()).not.toThrow();
    expect(() => assertMCPOAuthConfigured()).not.toThrow();

    // 1. No credential: the refusal points at this deployment's own document.
    const refusal = await initialize(CANONICAL_HOST);
    expect(refusal.status).toBe(401);
    const pointer = /resource_metadata="([^"]+)"/.exec(refusal.headers["www-authenticate"]);
    expect(pointer?.[1]).toBe(`https://${CANONICAL_HOST}${PRM_PATH}`);

    // 2. That document names this resource and this authorization server.
    const advertised = new URL(pointer![1]);
    const doc = await request(loopback).get(advertised.pathname).set("Host", advertised.host);
    expect(doc.status).toBe(200);
    expect(doc.body.resource).toBe(CANONICAL);
    expect(doc.body.authorization_servers).toEqual([CONFIGURED.MCP_AUTHORIZATION_SERVER]);
    expect(JSON.stringify(doc.body)).not.toContain("healthclaw");

    // 3. A token for this resource is admitted here, under this name.
    const init = await initialize(CANONICAL_HOST, OAUTH_TOKEN);
    expect(init.status).toBe(200);
    expect(init.body.result.serverInfo.name).toBe(CONFIGURED.MCP_SERVER_NAME);
    const list = await request(loopback).post("/mcp").set("Host", CANONICAL_HOST)
      .set("Authorization", `Bearer ${OAUTH_TOKEN}`)
      .send({ jsonrpc: "2.0", id: 2, method: "tools/list" });
    expect(list.status).toBe(200);
    expect(list.body.result.tools.length).toBeGreaterThan(0);
  });

  test("its token is refused under the first deployment's hostname", async () => {
    const res = await initialize("mcp.healthclaw.io", OAUTH_TOKEN);
    expect(res.status).toBe(401);
    expect(res.headers["www-authenticate"]).toBe("Bearer");
    expect(introspections).toBe(0);
  });

  test("a token minted for the first deployment's resource is refused here", async () => {
    mockFetch.mockImplementation(async () =>
      respond(200, {
        active: true,
        aud: "https://mcp.healthclaw.io/mcp",
        scope: "fhir.read context.read",
        tenant_id: "tenant-under-test",
        client_id: "cid",
        exp: Math.floor(Date.now() / 1000) + 3600,
      })
    );
    expect((await initialize(CANONICAL_HOST, OAUTH_TOKEN)).status).toBe(401);
  });
});

describe("boot refuses an identity it would not serve", () => {
  test("nothing set, and a full valid set, both start", () => {
    expect(() => assertMCPConnectorIdentityConfigured({})).not.toThrow();
    expect(() => assertMCPConnectorIdentityConfigured({ ...CONFIGURED })).not.toThrow();
  });

  // MUTATION: each row is one guard. Weaken the https check, the canonical
  // form check, a length bound or the name pattern and its rows start.
  test.each([
    ["MCP_AUTHORIZATION_SERVER", "http://auth.example.test"],
    ["MCP_AUTHORIZATION_SERVER", "auth.example.test"],
    ["MCP_AUTHORIZATION_SERVER", "https://auth.example.test/"],
    ["MCP_AUTHORIZATION_SERVER", "https://AUTH.example.test"],
    ["MCP_AUTHORIZATION_SERVER", "https://user:hunter2@auth.example.test"],
    ["MCP_AUTHORIZATION_SERVER", "https://auth.example.test?x=1"],
    ["MCP_AUTHORIZATION_SERVER", `https://auth.example.test/${"a".repeat(2048)}`],
    ["MCP_RESOURCE_DOCUMENTATION", "http://docs.example.test/privacy"],
    ["MCP_RESOURCE_DOCUMENTATION", "/privacy"],
    ["MCP_RESOURCE_DOCUMENTATION", "javascript:alert(1)"],
    ["MCP_RESOURCE_DOCUMENTATION", "https://user:hunter2@docs.example.test/privacy"],
    ["MCP_RESOURCE_DOCUMENTATION", "https://docs.example.test/a b"],
    ["MCP_RESOURCE_DOCUMENTATION", `https://docs.example.test/${"a".repeat(2048)}`],
    ["MCP_RESOURCE_NAME", "a".repeat(81)],
    ["MCP_RESOURCE_NAME", "Example\nConnector"],
    ["MCP_SERVER_NAME", "Example Connector"],
    ["MCP_SERVER_NAME", "example_connector!"],
    ["MCP_SERVER_NAME", "-example"],
    ["MCP_SERVER_NAME", "a".repeat(65)],
  ])("%s refuses a bad value and never prints it", (name, value) => {
    let message = "";
    try {
      assertMCPConnectorIdentityConfigured({ [name]: value });
    } catch (error) {
      message = (error as Error).message;
    }
    expect(message).toContain(name);
    // The rejected value may be why it was rejected (userinfo credentials).
    expect(message).not.toContain(value);
    expect(message).not.toContain("hunter2");
  });

  test("the edges of each bound are accepted", () => {
    expect(() =>
      assertMCPConnectorIdentityConfigured({
        MCP_RESOURCE_NAME: "a".repeat(80),
        MCP_SERVER_NAME: "a".repeat(64),
        MCP_RESOURCE_DOCUMENTATION: "https://docs.example.test/privacy#data",
        MCP_AUTHORIZATION_SERVER: "https://auth.example.test/tenant-a",
      })
    ).not.toThrow();
  });

  // Enabled without naming the authorization server would send every client
  // of a second deployment to the default one. The default is for a server
  // whose OAuth path is off.
  // MUTATION: take MCP_AUTHORIZATION_SERVER out of the required list and the
  // first assertion stops throwing.
  test("OAuth enabled requires the authorization server to be named", () => {
    const enabled = {
      MCP_AUTH_TOKEN: STATIC_TOKEN,
      MCP_OAUTH_ENABLED: "true",
      MCP_CANONICAL_RESOURCE: CANONICAL,
      MCP_INTROSPECTION_CLIENT_ID: "a",
      MCP_INTROSPECTION_CLIENT_SECRET: "b",
      INTERNAL_TOKEN_MINT_SECRET: "c",
    };
    expect(() => assertMCPOAuthConfigured(enabled)).toThrow(/missing: MCP_AUTHORIZATION_SERVER\)/);
    expect(() =>
      assertMCPOAuthConfigured({ ...enabled, MCP_AUTHORIZATION_SERVER: "https://auth.example.test" })
    ).not.toThrow();
  });
});

describe("a value that fails validation is never served", () => {
  // Boot refuses these, so a request meets one only if boot was skipped. The
  // answer then is the off state, never the bad value and never a default
  // standing in for an authorization server nobody configured.
  // MUTATION: fall back to the default instead of withholding the document
  // and these answer 200.
  test.each([
    ["MCP_AUTHORIZATION_SERVER", "http://auth.example.test"],
    ["MCP_RESOURCE_NAME", "a".repeat(81)],
    ["MCP_RESOURCE_DOCUMENTATION", "http://docs.example.test/privacy"],
  ])("an invalid %s withholds the metadata and the pointer to it", async (name, value) => {
    process.env[name] = value;
    expect((await metadata()).status).toBe(404);
    const refusal = await initialize(CANONICAL_HOST);
    expect(refusal.status).toBe(401);
    expect(refusal.headers["www-authenticate"]).toBe("Bearer");
  });

  test("an invalid server name is not echoed; the default is", async () => {
    process.env.MCP_SERVER_NAME = "Not A Valid <name>";
    const init = await initialize(CANONICAL_HOST, STATIC_TOKEN);
    expect(init.body.result.serverInfo.name).toBe("healthclaw-guardrails");
    const health = await request(loopback).get("/health");
    expect(health.body.service).toBe("healthclaw-guardrails");
  });
});
