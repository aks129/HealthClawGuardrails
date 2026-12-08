/**
 * What the signed-in (OAuth) read path offers: the tools it lists, the tools
 * it refuses, and what its results may carry.
 *
 * The names are literals on purpose. A test that compares the listing with
 * the constant it is filtered by passes whatever the constant holds.
 *
 * The engine is a mock on a base no other suite uses, so a result that still
 * names that base is the engine's address leaving through a tool result.
 */
import http from "http";
import { AddressInfo } from "net";
import request from "supertest";

jest.mock("node-fetch", () => jest.fn());
import fetch from "node-fetch";
import { FHIRTools, OFF_LIST_REFUSAL, resetGrantReadTokenCacheForTests } from "./tools";

// index.ts reads FHIR_BASE_URL once, at load: set it first, then load.
const ENGINE_HOST = "engine.internal.test";
const BASE = `http://${ENGINE_HOST}/r6/fhir`;
const savedBase = process.env.FHIR_BASE_URL;
process.env.FHIR_BASE_URL = BASE;
// eslint-disable-next-line @typescript-eslint/no-var-requires
const { app, closeMCPServerForTests, resetOAuthStateForTests, resetRateLimitForTests } = require("./index");

const mockFetch = fetch as unknown as jest.Mock;

const CANONICAL = "https://mcp.healthclaw.io/mcp";
const HOST = "mcp.healthclaw.io";
const STATIC_TOKEN = "static-mcp-token-listed-set";
const OAUTH_TOKEN = "opaque-access-token-listed-set";
const TENANT = "listed-set-tenant";

// MUTATION: add "fhir_interpret_labs" back to OAUTH_READ_TOOL_NAMES and the
// three listing tests below go red.
const LISTED = ["care_gaps", "fetch", "fhir_read", "fhir_search", "search"];

// Read-tier tools the signed-in path does not offer, each with arguments its
// schema accepts, so the off-list check is the only thing that can refuse.
const UNLISTED: Array<[string, Record<string, unknown>]> = [
  ["context_get", { context_id: "ctx-1" }],
  ["fhir_compiled_truth", { resource_type: "Condition", resource_id: "c-1" }],
  ["fhir_interpret_labs", { subject: "Patient/p-1" }],
  ["fhir_lastn", { code: "4548-4", patient: "Patient/p-1", max: 1 }],
  ["fhir_permission_evaluate", { subject: "Practitioner/dr-1", action: "read", resource: "Patient/p-1" }],
  ["fhir_stats", { code: "4548-4", patient: "Patient/p-1" }],
  ["fhir_subscription_topics", {}],
  ["fhir_validate", { resource: { resourceType: "Patient" } }],
  ["questionnaire_populate", { questionnaire_id: "q-1", subject_reference: "Patient/p-1" }],
  ["sources_check", {}],
  ["wearables_sync_status", {}],
];

const LISTED_ARGS: Record<string, Record<string, unknown>> = {
  care_gaps: {},
  fetch: { id: "Patient/p-1" },
  fhir_read: { resource_type: "Patient", resource_id: "p-1" },
  fhir_search: { resource_type: "Observation" },
  search: { query: "Observation?code=4548-4" },
};

interface Recorded {
  url: string;
  init: Record<string, any>;
}
let calls: Recorded[] = [];
let careGapsAnswer: { status: number; body: unknown };

// Handlers add to the object they are handed, so each answer is its own copy.
function respond(status: number, answer: unknown) {
  const body = JSON.parse(JSON.stringify(answer));
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
    text: async () => JSON.stringify(body),
    headers: { get: () => null },
  };
}

// Engine answers shaped like the real ones: a search Bundle whose fullUrl and
// link are built on the address the engine was called at, and resources that
// carry a FHIR `url` and `link` of their own, which are data and must stay.
const EXTENSION = { url: "http://hl7.org/fhir/StructureDefinition/data-absent-reason", valueCode: "masked" };
const PATIENT = {
  resourceType: "Patient",
  id: "p-1",
  extension: [EXTENSION],
  link: [{ other: { reference: "Patient/p-2" }, type: "seealso" }],
};
const SEARCH_BUNDLE = {
  resourceType: "Bundle",
  type: "searchset",
  total: 1,
  link: [{ relation: "self", url: `${BASE}/Observation?_count=20` }],
  entry: [
    {
      fullUrl: `${BASE}/Observation/o-1`,
      resource: { resourceType: "Observation", id: "o-1", extension: [EXTENSION] },
    },
  ],
};

function engineAnswer(url: string) {
  const path = new URL(url).pathname;
  if (path.endsWith("/$care-gaps")) return respond(careGapsAnswer.status, careGapsAnswer.body);
  if (path.endsWith("/Observation")) return respond(200, SEARCH_BUNDLE);
  return respond(200, PATIENT);
}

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
const saved: Record<string, string | undefined> = {};

beforeEach(() => {
  for (const key of ENV_KEYS) saved[key] = process.env[key];
  delete process.env.MCP_PUBLIC_DEMO;
  delete process.env.ALLOWED_ORIGINS;
  process.env.MCP_AUTH_TOKEN = STATIC_TOKEN;
  process.env.MCP_CANONICAL_RESOURCE = CANONICAL;
  process.env.MCP_OAUTH_ENABLED = "true";
  process.env.MCP_INTROSPECTION_CLIENT_ID = "mcp-server";
  process.env.MCP_INTROSPECTION_CLIENT_SECRET = "introspection-secret";
  process.env.INTERNAL_TOKEN_MINT_SECRET = "mint-secret";
  calls = [];
  careGapsAnswer = { status: 200, body: { resourceType: "Parameters", parameter: [{ name: "gap", valueString: "g" }] } };
  mockFetch.mockReset();
  mockFetch.mockImplementation(async (url: string, init: Record<string, any> = {}) => {
    calls.push({ url, init });
    if (url.endsWith("/oauth/introspect")) {
      return respond(200, {
        active: true,
        token_type: "Bearer",
        aud: CANONICAL,
        scope: "fhir.read context.read",
        tenant_id: TENANT,
        client_id: "cid-listed-set",
        exp: Math.floor(Date.now() / 1000) + 3600,
      });
    }
    if (url.endsWith("/internal/step-up-token")) {
      const body = JSON.parse(init.body || "{}");
      return respond(200, { token: `read-token-for-${body.tenant_id}`, tenant_id: body.tenant_id, scope: body.scope ?? null });
    }
    return engineAnswer(url);
  });
  resetOAuthStateForTests();
  resetRateLimitForTests();
  resetGrantReadTokenCacheForTests();
});

afterEach(() => {
  for (const [key, value] of Object.entries(saved)) {
    if (value === undefined) delete process.env[key];
    else process.env[key] = value;
  }
});

// One server, bound to the address supertest dials (see oauth-path.test.ts).
let loopback: http.Server;
beforeAll(async () => {
  loopback = http.createServer(app);
  await new Promise<void>((resolve) => loopback.listen(0, "127.0.0.1", resolve));
});

afterAll(async () => {
  await new Promise<void>((resolve) => loopback.close(() => resolve()));
  closeMCPServerForTests();
  if (savedBase === undefined) delete process.env.FHIR_BASE_URL;
  else process.env.FHIR_BASE_URL = savedBase;
});

const OAUTH = `Bearer ${OAUTH_TOKEN}`;
const STATIC = `Bearer ${STATIC_TOKEN}`;
const mints = () => calls.filter((c) => c.url.endsWith("/internal/step-up-token"));
const engineCalls = () =>
  calls.filter((c) => !c.url.endsWith("/oauth/introspect") && !c.url.endsWith("/internal/step-up-token"));

function post(path: string, authorization: string, body: object, sessionId?: string) {
  const req = request(loopback).post(path).set("Host", HOST).set("Authorization", authorization);
  if (sessionId) req.set("Mcp-Session-Id", sessionId);
  if (authorization === STATIC) req.set("X-Tenant-Id", TENANT);
  return req.send(body);
}

async function session(authorization = OAUTH): Promise<string> {
  const res = await post("/mcp", authorization, {
    jsonrpc: "2.0",
    id: 1,
    method: "initialize",
    params: { protocolVersion: "2024-11-05", capabilities: {}, clientInfo: { name: "t", version: "0" } },
  });
  expect(res.status).toBe(200);
  return res.headers["mcp-session-id"];
}

const toolsCall = (name: string, args: Record<string, unknown>) => ({
  jsonrpc: "2.0",
  id: 2,
  method: "tools/call",
  params: { name, arguments: args },
});

async function listed(path: string, authorization: string): Promise<string[]> {
  const sessionId = path === "/mcp" ? await session(authorization) : undefined;
  const res = await post(path, authorization, { jsonrpc: "2.0", id: 3, method: "tools/list" }, sessionId);
  expect(res.status).toBe(200);
  return (res.body.result.tools as Array<{ name: string }>).map((t) => t.name).sort();
}

/** One /sse stream: send JSON-RPC requests on it and read each reply off it. */
async function overSse<T>(run: (send: (message: Record<string, unknown>) => Promise<any>) => Promise<T>): Promise<T> {
  const port = (loopback.address() as AddressInfo).port;
  const headers = { Host: HOST, Authorization: OAUTH };
  let buffer = "";
  let stream: http.ClientRequest | undefined;
  const waiters = new Map<number, (message: any) => void>();
  try {
    const sessionId = await new Promise<string>((resolve, reject) => {
      stream = http.request({ port, path: "/sse", method: "GET", headers }, (res) => {
        if (res.statusCode !== 200) return reject(new Error(`sse ${res.statusCode}`));
        res.on("data", (chunk) => {
          buffer += chunk.toString();
          const opened = /sessionId=([A-Za-z0-9-]+)/.exec(buffer);
          if (opened) resolve(opened[1]);
          const events = buffer.split("\n\n");
          buffer = events.pop() ?? "";
          for (const event of events) {
            const data = /^data: (\{.*\})$/m.exec(event);
            if (!data) continue;
            const message = JSON.parse(data[1]);
            waiters.get(message.id)?.(message);
          }
        });
      });
      stream.on("error", () => { /* destroyed at the end */ });
      stream.end();
    });
    const send = (message: Record<string, unknown>) =>
      new Promise<any>((resolve, reject) => {
        if (typeof message.id === "number") waiters.set(message.id, resolve);
        const req = http.request(
          { port, path: `/messages?sessionId=${sessionId}`, method: "POST", headers: { ...headers, "Content-Type": "application/json" } },
          (res) => {
            res.resume();
            if (typeof message.id !== "number") res.on("end", () => resolve(undefined));
          }
        );
        req.on("error", reject);
        req.end(JSON.stringify(message));
      });
    await send({ jsonrpc: "2.0", id: 1, method: "initialize",
      params: { protocolVersion: "2024-11-05", capabilities: {}, clientInfo: { name: "t", version: "0" } } });
    await send({ jsonrpc: "2.0", method: "notifications/initialized" });
    return await run(send);
  } finally {
    stream?.destroy();
  }
}

describe("the signed-in path lists five read tools", () => {
  test.each(["/mcp", "/mcp/rpc"])("tools/list on %s names exactly the five", async (path) => {
    expect(await listed(path, OAUTH)).toEqual(LISTED);
  });

  test("tools/list on /sse names exactly the five", async () => {
    const reply = await overSse((send) => send({ jsonrpc: "2.0", id: 5, method: "tools/list" }));
    expect((reply.result.tools as Array<{ name: string }>).map((t) => t.name).sort()).toEqual(LISTED);
  });

  test.each(["/mcp", "/mcp/rpc"])("the static-token listing on %s still offers the rest", async (path) => {
    const names = await listed(path, STATIC);
    expect(names).toEqual(expect.arrayContaining([...LISTED, ...UNLISTED.map(([name]) => name), "action_propose"]));
  });
});

// MUTATION: delete the OAUTH_READ_TOOL_NAMES.has check in executeAsGrant and
// every test in this block goes red (the call reaches the mint and the engine).
describe("every other read tool is refused on the signed-in path, before anything is sent", () => {
  function expectNothingSent() {
    expect(mints()).toHaveLength(0);
    expect(engineCalls()).toHaveLength(0);
  }

  test.each(UNLISTED)("/mcp tools/call %s", async (name, args) => {
    const res = await post("/mcp", OAUTH, toolsCall(name, args), await session());
    expect(res.status).toBe(200);
    expect(res.body.result.isError).toBe(true);
    expect(res.body.result.content[0].text).toContain(OFF_LIST_REFUSAL);
    expectNothingSent();
  });

  test.each(UNLISTED)("/mcp/rpc tools/call %s", async (name, args) => {
    const res = await post("/mcp/rpc", OAUTH, toolsCall(name, args));
    expect(res.status).toBe(200);
    expect(res.body.result.error).toBe(OFF_LIST_REFUSAL);
    expectNothingSent();
  });

  test("/sse tools/call, each of them on one stream", async () => {
    const replies = await overSse(async (send) => {
      const out: Array<[string, any]> = [];
      let id = 10;
      for (const [name, args] of UNLISTED) out.push([name, await send({ ...toolsCall(name, args), id: id++ })]);
      return out;
    });
    expect(replies.map(([name]) => name)).toEqual(UNLISTED.map(([name]) => name));
    for (const [name, reply] of replies) {
      expect([name, reply.result.isError]).toEqual([name, true]);
      expect([name, reply.result.content[0].text]).toEqual([name, expect.stringContaining(OFF_LIST_REFUSAL)]);
    }
    expectNothingSent();
  });

  test("/mcp/rpc context/get", async () => {
    const res = await post("/mcp/rpc", OAUTH, { jsonrpc: "2.0", id: 7, method: "context/get", params: { contextId: "ctx-1" } });
    expect(res.status).toBe(200);
    expect(res.body.result.error).toBe(OFF_LIST_REFUSAL);
    expectNothingSent();
  });
});

describe("a signed-in result does not carry the engine's address", () => {
  async function result(name: string, authorization = OAUTH): Promise<{ text: string; value: Record<string, any> }> {
    const res = await post("/mcp", authorization, toolsCall(name, LISTED_ARGS[name]), await session(authorization));
    expect(res.status).toBe(200);
    expect([name, res.body.result.isError]).toEqual([name, undefined]);
    const text = res.body.result.content[0].text as string;
    return { text, value: JSON.parse(text) };
  }

  // MUTATION: drop any one strip in withoutEngineAddress (`_meta`, the
  // `fetch` url, the `search` urls, the Bundle `link`, the entry `fullUrl`)
  // and the row for the tool that carries it goes red.
  test.each(LISTED)("%s names neither the engine nor the tenant in a URL", async (name) => {
    const { text } = await result(name);
    // The engine was really called at the distinctive base, as this tenant.
    expect(engineCalls().length).toBeGreaterThan(0);
    for (const c of engineCalls()) {
      expect(c.url.startsWith(BASE)).toBe(true);
      expect(c.init.headers["X-Tenant-Id"]).toBe(TENANT);
    }
    expect(text).not.toContain(ENGINE_HOST);
    expect(text).not.toMatch(new RegExp(`[a-z]+://[^\\s"]*${TENANT}`));
    expect(text).not.toContain("tenant_id=");
  });

  test("the records themselves come through whole", async () => {
    const search = (await result("fhir_search")).value;
    expect(search.link).toBeUndefined();
    expect(search.entry).toEqual([{ resource: SEARCH_BUNDLE.entry[0].resource }]);
    expect(search._mcp_summary.total).toBe(1);

    // A FHIR `url` (an extension's) and `link` (a Patient's) are data.
    expect((await result("fhir_read")).value).toMatchObject(PATIENT);

    const fetched = (await result("fetch")).value;
    expect(fetched.url).toBeUndefined();
    expect(JSON.parse(fetched.text)).toEqual(PATIENT);
    expect(fetched.id).toBe("Patient/p-1");

    const found = (await result("search")).value;
    expect(found.results).toEqual([{ id: "Observation/o-1", title: expect.any(String) }]);

    const gaps = (await result("care_gaps")).value;
    expect(gaps._meta).toBeUndefined();
    expect(gaps.parameter).toHaveLength(1);
  });

  test("the static-token path returns what it did before", async () => {
    expect((await result("fhir_search", STATIC)).value.link).toEqual(SEARCH_BUNDLE.link);
    expect((await result("fhir_search", STATIC)).value.entry[0].fullUrl).toBe(`${BASE}/Observation/o-1`);
    expect((await result("fetch", STATIC)).value.url).toBe(`${BASE}/Patient/p-1`);
    expect((await result("search", STATIC)).value.results[0].url).toBe(`${BASE}/Observation/o-1`);
    expect((await result("care_gaps", STATIC)).value._meta.ui.resourceUri).toBe(
      `${BASE}/mcp-apps/care-gaps/?tenant_id=${TENANT}`
    );
  });

  // The listed descriptions name what a signed-in result holds; the strip
  // above must leave those parts in. MUTATION: delete `metadata` from the
  // connectorFetch result, or drop every Parameters `parameter` in
  // withoutEngineAddress, and this goes red.
  test("a signed-in result carries what its description names", async () => {
    const LAST_UPDATED = "2026-01-02T03:04:05Z";
    const engine = mockFetch.getMockImplementation()!;
    mockFetch.mockImplementation(async (url: string, init: Record<string, any> = {}) => {
      if (url !== `${BASE}/Patient/p-1`) return engine(url, init);
      calls.push({ url, init });
      return respond(200, { ...PATIENT, meta: { lastUpdated: LAST_UPDATED } });
    });
    const fetched = (await result("fetch")).value;
    expect(fetched.id).toBe("Patient/p-1");
    expect(fetched.title).toBe("Patient: p-1");
    expect(fetched.metadata).toEqual({ resourceType: "Patient", lastUpdated: LAST_UPDATED });
    expect(JSON.parse(fetched.text).meta.lastUpdated).toBe(LAST_UPDATED);

    // The engine's citation and disclaimer reach the model unchanged.
    const parameter = [
      {
        name: "detail",
        valueString: JSON.stringify([
          { rule_id: "bp-screening", citation: { url: "https://www.uspreventiveservicestaskforce.org/x" }, last_done: "2026-03-01" },
        ]),
      },
      { name: "disclaimer", valueString: "Not a diagnosis or a directive." },
    ];
    careGapsAnswer = { status: 200, body: { resourceType: "Parameters", parameter } };
    expect((await result("care_gaps")).value.parameter).toEqual(parameter);
  });
});

describe("search lists records, not the engine's notes about the search", () => {
  // The engine reports an ignored parameter as an OperationOutcome entry
  // (search.mode "outcome") with no id. It is not a record to fetch.
  // MUTATION: drop the id check in connectorSearch and this goes red
  // (a second result, "Observation/undefined").
  test("a warning entry in the Bundle is not listed as a result", async () => {
    const warning = {
      search: { mode: "outcome" },
      resource: { resourceType: "OperationOutcome", issue: [{ severity: "warning", code: "not-supported" }] },
    };
    const withWarning = { ...SEARCH_BUNDLE, entry: [...SEARCH_BUNDLE.entry, warning] };
    const tools = new FHIRTools(BASE);
    mockFetch.mockImplementation(async () => respond(200, withWarning));
    const out = await tools.executeTool("search", { query: "Observation?bogus=1" }, { "x-tenant-id": TENANT, "x-step-up-token": "t" });
    expect((out.results as Array<{ id: string }>).map((r) => r.id)).toEqual(["Observation/o-1"]);
    expect(JSON.stringify(out)).not.toContain("undefined");
  });
});

describe("care_gaps says what failed", () => {
  // MUTATION: put the bare `$care-gaps failed with status N` string back in
  // careGaps and this goes red.
  test("an engine refusal comes back as a sanitized OperationOutcome with its status", async () => {
    careGapsAnswer = {
      status: 404,
      body: { resourceType: "OperationOutcome", issue: [{ severity: "error", code: "not-found", diagnostics: `no patient at ${BASE}` }] },
    };
    const res = await post("/mcp", OAUTH, toolsCall("care_gaps", {}), await session());
    expect(res.body.result.isError).toBe(true);
    const text = res.body.result.content[0].text as string;
    const value = JSON.parse(text);
    expect(value.status).toBe(404);
    expect(value.error.resourceType).toBe("OperationOutcome");
    expect(value.error.issue[0].code).toBe("not-found");
    expect(value.error.issue[0].details.text).toEqual(expect.any(String));
    expect(text).not.toContain("failed with status");
    expect(text).not.toContain(ENGINE_HOST);
  });
});
