/**
 * Tests for FHIR R6 MCP Server -- tool schemas, tool execution, and Express endpoints.
 *
 * Three describe blocks:
 * 1. Tool Schema Tests -- pure unit tests, no network.
 * 2. Tool Execution Tests -- FHIRTools.executeTool with mocked node-fetch.
 * 3. Express App Tests -- supertest against the exported Express app.
 */

import { FHIRTools, MCPToolSchema, OAUTH_READ_TOOL_NAMES, shlGenerateEnabled } from "./tools";
import http from "http";

// Mock node-fetch before importing anything that uses it.
// jest.mock is hoisted, so the factory must not reference outer variables.
jest.mock("node-fetch", () => jest.fn());
import fetch from "node-fetch";
const mockFetch = fetch as unknown as jest.Mock;

// Import as a namespace so jest.spyOn can intercept tools.ts's calls to the
// helper (CommonJS property access happens at call time).
import * as fetchTimeoutModule from "./fetch-timeout";

import request from "supertest";
import * as indexModule from "./index";

const { app, closeMCPServerForTests } = indexModule;

type FHIRToolsConstructor = new (
  baseUrl: string,
  options?: { allowPrivileged?: boolean; enableShlGenerate?: boolean }
) => FHIRTools;

// The full catalogue, as the manifest generator builds it: operator tools
// plus the flag-gated shl_generate.
const createPrivilegedTools = (baseUrl: string): FHIRTools =>
  new (FHIRTools as unknown as FHIRToolsConstructor)(baseUrl, {
    allowPrivileged: true,
    enableShlGenerate: true,
  });

afterAll(() => {
  closeMCPServerForTests();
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
});

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------

/** Build a minimal node-fetch Response-like object. */
function fakeResponse(body: Record<string, unknown>, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: jest.fn().mockResolvedValue(body),
    text: jest.fn().mockResolvedValue(JSON.stringify(body)),
  };
}

function fakeTextResponse(body: string, status: number) {
  return {
    ok: false,
    status,
    json: jest.fn().mockRejectedValue(new SyntaxError("Unexpected token")),
    text: jest.fn().mockResolvedValue(body),
  };
}

async function getStreamingStatus(
  path: string,
  headers: Record<string, string> = {}
): Promise<number | undefined> {
  return new Promise((resolve, reject) => {
    const server = http.createServer(app);
    let clientRequest: http.ClientRequest | undefined;
    let finished = false;

    const finish = (status?: number, error?: Error) => {
      if (finished) return;
      finished = true;
      clientRequest?.destroy();
      server.close(() => {
        if (error) reject(error);
        else resolve(status);
      });
    };

    server.listen(0, "127.0.0.1", () => {
      const address = server.address();
      if (!address || typeof address === "string") {
        finish(undefined, new Error("Expected test server to listen on a TCP port"));
        return;
      }

      clientRequest = http.get(
        { hostname: "127.0.0.1", port: address.port, path, headers },
        (response) => {
          const status = response.statusCode;
          response.destroy();
          finish(status);
        }
      );
      clientRequest.on("error", (error) => finish(undefined, error));
    });
    server.on("error", (error) => finish(undefined, error));
  });
}

const EXPECTED_TOOL_NAMES = [
  "action_commit",
  "action_propose",
  "action_status",
  "care_gaps",
  "context_get",
  "curatr_apply_fix",
  "curatr_evaluate",
  "fetch",
  "fhir_commit_write",
  "fhir_compiled_truth",
  "fhir_get_token",
  "fhir_interpret_labs",
  "fhir_lastn",
  "fhir_permission_evaluate",
  "fhir_propose_write",
  "fhir_read",
  "fhir_search",
  "fhir_seed",
  "fhir_stats",
  "fhir_subscription_topics",
  "fhir_validate",
  "guardrail_conformance",
  "questionnaire_extract",
  "questionnaire_populate",
  "rx_transfer_request",
  "search",
  "shl_generate",
  "sources_check",
  "wearables_sync_status",
];

const EXPECTED_TOOL_NAME_SET = new Set(EXPECTED_TOOL_NAMES);
const EXPECTED_NETWORK_TOOL_NAMES = EXPECTED_TOOL_NAMES.filter(
  (name) =>
    name !== "fhir_get_token" && name !== "fhir_seed" && name !== "shl_generate"
);
const EXPECTED_NETWORK_TOOL_NAME_SET = new Set(EXPECTED_NETWORK_TOOL_NAMES);

const READ_ONLY_TOOL_NAMES = [
  "care_gaps",
  "context_get",
  "fetch",
  "fhir_read",
  "fhir_search",
  "fhir_validate",
  "fhir_stats",
  "fhir_interpret_labs",
  "fhir_lastn",
  "fhir_permission_evaluate",
  "fhir_subscription_topics",
  "fhir_compiled_truth",
  "questionnaire_populate",
  "search",
  "sources_check",
  "wearables_sync_status",
];

// ---------------------------------------------------------------------------
// 1. Tool Schema Tests (no network needed)
// ---------------------------------------------------------------------------

describe("Tool Schema Tests", () => {
  const tools = createPrivilegedTools("http://localhost:5000/r6/fhir");
  let schemas: MCPToolSchema[];

  beforeAll(() => {
    schemas = tools.getMCPToolSchemas();
  });

  it("getMCPToolSchemas() returns exactly 29 tools", () => {
    expect(schemas).toHaveLength(29);
  });

  it("describes error fidelity as the seventh conformance property", () => {
    const schema = schemas.find((tool) => tool.name === "guardrail_conformance");

    expect(schema?.description).toContain("seven guardrail properties");
    expect(schema?.description).toContain("error fidelity");
  });

  it("defaults to a registry without token-mint and seed tools", () => {
    const restrictedTools = new FHIRTools("http://localhost:5000/r6/fhir");
    const names = restrictedTools.getMCPToolSchemas().map((tool) => tool.name);

    expect(names).toHaveLength(26);
    expect(names).not.toContain("fhir_get_token");
    expect(names).not.toContain("fhir_seed");
  });

  // shl_generate is withheld unless MCP_ENABLE_SHL_GENERATE turns it on: its
  // only consent check was a sentence in its description, and it handed the
  // model the owner link. Patient-initiated sharing is rebuilt engine-side.
  describe("shl_generate is withheld by default", () => {
    it("is not listed without the flag, even on a privileged transport", () => {
      for (const options of [{}, { allowPrivileged: true }]) {
        const names = new FHIRTools("http://localhost:5000/r6/fhir", options)
          .getMCPToolSchemas()
          .map((tool) => tool.name);
        expect(names).not.toContain("shl_generate");
      }
    });

    it("refuses a call without the flag, before any backend fetch", async () => {
      const fetchMock = fetch as unknown as jest.Mock;
      fetchMock.mockClear();
      const restricted = new FHIRTools("http://localhost:5000/r6/fhir");
      const result = await restricted.executeTool(
        "shl_generate",
        { label: "Records for the clinic" },
        { "x-step-up-token": "valid-token-abc", "x-tenant-id": "tenant-xyz" }
      );
      expect(result).toEqual({ error: "Tool shl_generate is not available on this server" });
      expect(fetchMock).not.toHaveBeenCalled();
    });

    it("is listed only with the flag", () => {
      const names = new FHIRTools("http://localhost:5000/r6/fhir", {
        enableShlGenerate: true,
      })
        .getMCPToolSchemas()
        .map((tool) => tool.name);
      expect(names).toContain("shl_generate");
      expect(names).toHaveLength(27);
    });

    it("reads the flag as true or 1 only", () => {
      expect(shlGenerateEnabled({})).toBe(false);
      expect(shlGenerateEnabled({ MCP_ENABLE_SHL_GENERATE: "false" })).toBe(false);
      expect(shlGenerateEnabled({ MCP_ENABLE_SHL_GENERATE: "yes" })).toBe(false);
      expect(shlGenerateEnabled({ MCP_ENABLE_SHL_GENERATE: "true" })).toBe(true);
      expect(shlGenerateEnabled({ MCP_ENABLE_SHL_GENERATE: "1" })).toBe(true);
    });
  });

  // #296: four tool DESCRIPTIONS instructed a mechanism that does not exist on
  // a hosted deployment — "call fhir_get_token first; pass as _stepUpToken".
  // fhir_get_token is withheld from network transports, and no write schema
  // accepts _stepUpToken; the gate reads the X-Step-Up-Token header. An agent
  // following that text calls a tool that is not there, then passes an argument
  // that is dropped. On the write and action rail, a model that "helpfully"
  // works around a missing tool is improvising on the one surface whose whole
  // purpose is that it cannot be improvised on.
  //
  // These two guards are general, not a string check on the four known lines:
  // they would have failed on the commit that introduced the defect, and they
  // fail on the next one written the same way.
  it("no tool description tells the model to call a withheld tool", () => {
    const withheld = ["fhir_get_token", "fhir_seed"];
    const offenders = schemas
      .filter((tool) => !withheld.includes(tool.name))
      .flatMap((tool) =>
        withheld
          .filter((name) => (tool.description ?? "").includes(name))
          .map((name) => `${tool.name} names ${name}`),
      );

    // A withheld tool may still describe ITSELF — an operator reading the
    // stdio registry needs to know what it is for.
    expect(offenders).toEqual([]);
  });

  it("no tool description names an argument its own schema does not accept", () => {
    // Underscore-prefixed identifiers are the shape a model reads as a
    // parameter name. Two kinds appear in these descriptions and only one is
    // a defect, so the allowlist is explicit rather than a looser regex:
    // `_meta` is a RESPONSE envelope (the MCP Apps `_meta.ui.resourceUri`
    // pattern), documented on four read tools and correct there. `_stepUpToken`
    // was an INPUT the model was told to pass, and no schema accepted it.
    //
    // Allowlisting by name rather than by phrasing keeps this failing closed:
    // a newly invented `_whatever` in a description fails here until someone
    // either declares it in the schema or justifies it on this list.
    const RESPONSE_ONLY = new Set(["_meta"]);
    const CANDIDATE = /\b_[A-Za-z][A-Za-z0-9_]*\b/g;

    const offenders = schemas.flatMap((tool) => {
      const declared = new Set(
        Object.keys(
          (tool.inputSchema as { properties?: Record<string, unknown> })
            ?.properties ?? {},
        ),
      );
      const named = (tool.description ?? "").match(CANDIDATE) ?? [];
      return named
        .filter((token) => !declared.has(token) && !RESPONSE_ONLY.has(token))
        .map((token) => `${tool.name} names ${token}, not in its inputSchema`);
    });

    expect(offenders).toEqual([]);
  });

  it("exposes questionnaire_populate (read) and questionnaire_extract (write)", () => {
    const defs = tools.getToolSchemas();
    const pop = defs.find((t) => t.name === "questionnaire_populate");
    const ext = defs.find((t) => t.name === "questionnaire_extract");
    expect(pop).toBeDefined();
    expect(pop!.tier).toBe("read");
    expect(ext).toBeDefined();
    expect(ext!.tier).toBe("write");
  });

  it("every tool has required MCP fields: name, description, inputSchema, annotations", () => {
    for (const tool of schemas) {
      expect(tool).toHaveProperty("name");
      expect(tool).toHaveProperty("description");
      expect(tool).toHaveProperty("inputSchema");
      expect(tool).toHaveProperty("annotations");

      expect(typeof tool.name).toBe("string");
      expect(tool.name.length).toBeGreaterThan(0);
      expect(typeof tool.description).toBe("string");
      expect(tool.description.length).toBeGreaterThan(0);
      expect(typeof tool.inputSchema).toBe("object");
      expect(typeof tool.annotations).toBe("object");
    }
  });

  it("every tool has a human-readable title (connector-directory requirement)", () => {
    for (const tool of schemas) {
      expect(typeof tool.title).toBe("string");
      expect((tool.title as string).length).toBeGreaterThan(0);
    }
  });

  it("all 29 tool names match the expected set", () => {
    const actualNames = schemas.map((t) => t.name).sort();
    expect(actualNames).toEqual(EXPECTED_TOOL_NAMES);
  });

  it("annotations include readOnlyHint, destructiveHint, and openWorldHint booleans", () => {
    for (const tool of schemas) {
      expect(typeof tool.annotations.readOnlyHint).toBe("boolean");
      expect(typeof tool.annotations.destructiveHint).toBe("boolean");
      expect(typeof tool.annotations.openWorldHint).toBe("boolean");
    }
  });

  it("read tools have readOnlyHint: true and destructiveHint: false", () => {
    for (const name of READ_ONLY_TOOL_NAMES) {
      const tool = schemas.find((t) => t.name === name)!;
      expect(tool).toBeDefined();
      expect(tool.annotations.readOnlyHint).toBe(true);
      expect(tool.annotations.destructiveHint).toBe(false);
    }
  });

  it("fhir_propose_write has readOnlyHint: false (it stages a write)", () => {
    const propose = schemas.find((t) => t.name === "fhir_propose_write")!;
    expect(propose.annotations.readOnlyHint).toBe(false);
    expect(propose.annotations.destructiveHint).toBe(false);
  });

  // Hosts auto-run tools that claim to be read-only. Only the reads named
  // above may claim it; anything that proposes, stages, writes, sends, or
  // issues a credential must say so. The signed-in path offers fewer tools
  // than claim it, so the list is the literal one, not that path's set.
  it("no tool outside the read-only list claims readOnlyHint: true", () => {
    const claimsReadOnly = schemas
      .filter((t) => t.annotations.readOnlyHint)
      .map((t) => t.name)
      .filter((name) => !READ_ONLY_TOOL_NAMES.includes(name));
    expect(claimsReadOnly).toEqual([]);
  });

  it("every allow-listed tool exists, is read tier, and claims read-only", () => {
    const definitions = tools.getToolSchemas();
    expect(OAUTH_READ_TOOL_NAMES.size).toBeGreaterThan(0);
    for (const name of OAUTH_READ_TOOL_NAMES) {
      const definition = definitions.find((t) => t.name === name);
      expect(definition?.tier).toBe("read");
      expect(definition?.annotations.readOnlyHint).toBe(true);
    }
  });

  it("an OAuth listing is exactly the read allow-list", () => {
    const listed = tools.getMCPToolSchemas({ oauth: true }).map((t) => t.name).sort();
    expect(listed).toEqual([...OAUTH_READ_TOOL_NAMES].sort());
  });

  it("fhir_commit_write has destructiveHint: true and readOnlyHint: false", () => {
    const commit = schemas.find((t) => t.name === "fhir_commit_write")!;
    expect(commit.annotations.readOnlyHint).toBe(false);
    expect(commit.annotations.destructiveHint).toBe(true);
  });

  it("every inputSchema has type: object", () => {
    for (const tool of schemas) {
      expect(tool.inputSchema.type).toBe("object");
    }
  });

  it("schemas do not expose the internal tier field", () => {
    for (const tool of schemas) {
      expect((tool as unknown as Record<string, unknown>).tier).toBeUndefined();
    }
  });

  it("uses the listed registry as the single dispatch source", async () => {
    for (const schema of schemas) {
      const result = await tools.executeTool(
        schema.name,
        null as unknown as Record<string, unknown>
      );

      expect(result).toMatchObject({
        error: "Invalid tool input",
        tool: schema.name,
      });
    }
  });
});

// ---------------------------------------------------------------------------
// 2. Tool Execution Tests (mocked node-fetch)
// ---------------------------------------------------------------------------

describe("Tool Execution Tests", () => {
  const BASE = "http://localhost:5000/r6/fhir";
  const tools = createPrivilegedTools(BASE);

  afterEach(() => {
    mockFetch.mockReset();
  });

  // -- fhir.read --

  it("fhir.read proxies to correct URL with resource type and ID", async () => {
    const fhirPatient = { resourceType: "Patient", id: "pt-1", name: [{ family: "Test" }] };
    mockFetch.mockResolvedValueOnce(fakeResponse(fhirPatient));

    const result = await tools.executeTool("fhir_read", {
      resource_type: "Patient",
      resource_id: "pt-1",
    });

    expect(mockFetch).toHaveBeenCalledTimes(1);
    const [url, opts] = mockFetch.mock.calls[0];
    expect(url).toBe(`${BASE}/Patient/pt-1`);
    expect(opts.headers["Content-Type"]).toBe("application/fhir+json");
    expect(result).toEqual(fhirPatient);
  });

  it("fhir.read returns error object when upstream returns non-OK status", async () => {
    mockFetch.mockResolvedValueOnce(fakeResponse({}, 404));

    const result = await tools.executeTool("fhir_read", {
      resource_type: "Patient",
      resource_id: "nonexistent",
    });

    expect(result).toMatchObject({
      status: 404,
      error: { resourceType: "OperationOutcome" },
    });
  });

  // -- fhir.search --

  // -- fhir_get_token tenant binding (regression: tokens were always minted
  //    for desktop-demo, ignoring X-Tenant-Id → "Token tenant mismatch" on
  //    writes for any other tenant, e.g. the personas' ev-personal) --

  it("fhir_get_token binds the token to the X-Tenant-Id header when no arg given", async () => {
    mockFetch.mockResolvedValueOnce(fakeResponse({ token: "tok-abc" }));

    const result = await tools.executeTool(
      "fhir_get_token",
      {},
      { "x-tenant-id": "ev-personal" }
    );

    const [url, opts] = mockFetch.mock.calls[0];
    expect(url).toContain("/internal/step-up-token");
    expect(JSON.parse(opts.body).tenant_id).toBe("ev-personal");
    expect((result as Record<string, unknown>).tenant_id).toBe("ev-personal");
  });

  it("fhir_get_token honors an explicit tenant_id argument over the header", async () => {
    mockFetch.mockResolvedValueOnce(fakeResponse({ token: "tok-xyz" }));

    await tools.executeTool(
      "fhir_get_token",
      { tenant_id: "explicit-tenant" },
      { "x-tenant-id": "ev-personal" }
    );

    expect(JSON.parse(mockFetch.mock.calls[0][1].body).tenant_id).toBe("explicit-tenant");
  });

  // -- ensureReadToken / READ_TOKEN_AUTOMINT (read-path consumer hardening) --

  it("read tool makes NO mint call when READ_TOKEN_AUTOMINT is unset (current behavior)", async () => {
    const prev = process.env.READ_TOKEN_AUTOMINT;
    delete process.env.READ_TOKEN_AUTOMINT;

    const fhirPatient = { resourceType: "Patient", id: "pt-1" };
    mockFetch.mockResolvedValueOnce(fakeResponse(fhirPatient));

    try {
      await tools.executeTool(
        "fhir_read",
        { resource_type: "Patient", resource_id: "pt-1" },
        { "x-tenant-id": "no-automint-tenant" }
      );

      // Exactly one fetch — the read itself, no mint.
      expect(mockFetch).toHaveBeenCalledTimes(1);
      const [url, opts] = mockFetch.mock.calls[0];
      expect(url).toBe(`${BASE}/Patient/pt-1`);
      expect(opts.headers["X-Step-Up-Token"]).toBeUndefined();
    } finally {
      if (prev === undefined) delete process.env.READ_TOKEN_AUTOMINT;
      else process.env.READ_TOKEN_AUTOMINT = prev;
    }
  });

  it("read tool mints a token first then forwards it when READ_TOKEN_AUTOMINT=true and no incoming token", async () => {
    const prevAutomint = process.env.READ_TOKEN_AUTOMINT;
    const prevSecret = process.env.INTERNAL_TOKEN_MINT_SECRET;
    process.env.READ_TOKEN_AUTOMINT = "true";
    process.env.INTERNAL_TOKEN_MINT_SECRET = "mint-secret-xyz";
    // Unique tenant so the module-level token cache starts cold for this test.
    const tenant = `automint-${Date.now()}`;

    const fhirPatient = { resourceType: "Patient", id: "pt-1" };
    mockFetch
      .mockResolvedValueOnce(fakeResponse({ token: "minted-read-tok" })) // mint
      .mockResolvedValueOnce(fakeResponse(fhirPatient)); // read

    try {
      const result = await tools.executeTool(
        "fhir_read",
        { resource_type: "Patient", resource_id: "pt-1" },
        { "x-tenant-id": tenant }
      );

      expect(mockFetch).toHaveBeenCalledTimes(2);

      // Call 1: mint endpoint with internal secret + tenant.
      const [mintUrl, mintOpts] = mockFetch.mock.calls[0];
      expect(mintUrl).toBe(`${BASE}/internal/step-up-token`);
      expect(mintOpts.method).toBe("POST");
      expect(mintOpts.headers["X-Internal-Secret"]).toBe("mint-secret-xyz");
      expect(JSON.parse(mintOpts.body).tenant_id).toBe(tenant);

      // Call 2: the actual read, now carrying the minted token.
      const [readUrl, readOpts] = mockFetch.mock.calls[1];
      expect(readUrl).toBe(`${BASE}/Patient/pt-1`);
      expect(readOpts.headers["X-Step-Up-Token"]).toBe("minted-read-tok");

      expect(result).toEqual(fhirPatient);
    } finally {
      if (prevAutomint === undefined) delete process.env.READ_TOKEN_AUTOMINT;
      else process.env.READ_TOKEN_AUTOMINT = prevAutomint;
      if (prevSecret === undefined) delete process.env.INTERNAL_TOKEN_MINT_SECRET;
      else process.env.INTERNAL_TOKEN_MINT_SECRET = prevSecret;
    }
  });

  it("mint sends the trimmed INTERNAL_TOKEN_MINT_SECRET and warns by name only", async () => {
    const prevAutomint = process.env.READ_TOKEN_AUTOMINT;
    const prevSecret = process.env.INTERNAL_TOKEN_MINT_SECRET;
    process.env.READ_TOKEN_AUTOMINT = "true";
    process.env.INTERNAL_TOKEN_MINT_SECRET = "  padded-mint-secret\n";
    const tenant = `automint-padded-${Date.now()}`;
    const warn = jest.spyOn(console, "warn").mockImplementation(() => {});

    mockFetch
      .mockResolvedValueOnce(fakeResponse({ token: "minted-read-tok" }))
      .mockResolvedValueOnce(fakeResponse({ resourceType: "Patient", id: "pt-1" }));

    try {
      await tools.executeTool(
        "fhir_read",
        { resource_type: "Patient", resource_id: "pt-1" },
        { "x-tenant-id": tenant }
      );
      const [, mintOpts] = mockFetch.mock.calls[0];
      expect(mintOpts.headers["X-Internal-Secret"]).toBe("padded-mint-secret");
      const warned = warn.mock.calls.map((c) => c.join(" ")).join("\n");
      expect(warned).toContain("INTERNAL_TOKEN_MINT_SECRET");
      expect(warned).not.toContain("padded-mint-secret");
    } finally {
      warn.mockRestore();
      if (prevAutomint === undefined) delete process.env.READ_TOKEN_AUTOMINT;
      else process.env.READ_TOKEN_AUTOMINT = prevAutomint;
      if (prevSecret === undefined) delete process.env.INTERNAL_TOKEN_MINT_SECRET;
      else process.env.INTERNAL_TOKEN_MINT_SECRET = prevSecret;
    }
  });

  it("read tool with caller-provided step-up token does NOT mint (token left untouched)", async () => {
    const prevAutomint = process.env.READ_TOKEN_AUTOMINT;
    process.env.READ_TOKEN_AUTOMINT = "true";

    const fhirPatient = { resourceType: "Patient", id: "pt-1" };
    mockFetch.mockResolvedValueOnce(fakeResponse(fhirPatient));

    try {
      await tools.executeTool(
        "fhir_read",
        { resource_type: "Patient", resource_id: "pt-1" },
        { "x-tenant-id": "byo-token-tenant", "x-step-up-token": "caller-token" }
      );

      // No mint call — caller already supplied a token.
      expect(mockFetch).toHaveBeenCalledTimes(1);
      const [url, opts] = mockFetch.mock.calls[0];
      expect(url).toBe(`${BASE}/Patient/pt-1`);
      expect(opts.headers["X-Step-Up-Token"]).toBe("caller-token");
    } finally {
      if (prevAutomint === undefined) delete process.env.READ_TOKEN_AUTOMINT;
      else process.env.READ_TOKEN_AUTOMINT = prevAutomint;
    }
  });

  it("fhir.search builds correct query params and adds _mcp_summary", async () => {
    const bundle = {
      resourceType: "Bundle",
      type: "searchset",
      total: 3,
      entry: [{ resource: { resourceType: "Observation" } }],
    };
    mockFetch.mockResolvedValueOnce(fakeResponse(bundle));

    const result = await tools.executeTool("fhir_search", {
      resource_type: "Observation",
      patient: "Patient/pt-1",
      code: "2339-0",
      status: "final",
      _count: 10,
      _sort: "-_lastUpdated",
    });

    expect(mockFetch).toHaveBeenCalledTimes(1);
    const [url] = mockFetch.mock.calls[0];
    expect(url).toContain(`${BASE}/Observation?`);
    expect(url).toContain("patient=Patient%2Fpt-1");
    expect(url).toContain("code=2339-0");
    expect(url).toContain("status=final");
    expect(url).toContain("_count=10");
    expect(url).toContain("_sort=-_lastUpdated");

    // Verify _mcp_summary is appended
    expect(result).toHaveProperty("_mcp_summary");
    const summary = (result as Record<string, unknown>)._mcp_summary as Record<string, unknown>;
    expect(summary.total).toBe(3);
    expect(summary.filters_applied).toEqual(
      expect.arrayContaining([
        expect.stringContaining("patient="),
        expect.stringContaining("code="),
        expect.stringContaining("status="),
      ])
    );
  });

  it("fhir.search caps _count at 50 (MAX_RESULT_ENTRIES)", async () => {
    const bundle = { resourceType: "Bundle", type: "searchset", total: 0, entry: [] };
    mockFetch.mockResolvedValueOnce(fakeResponse(bundle));

    await tools.executeTool("fhir_search", {
      resource_type: "Patient",
      _count: 999,
    });

    const [url] = mockFetch.mock.calls[0];
    expect(url).toContain("_count=50");
  });

  it("fhir.search adds note about zero results in _mcp_summary", async () => {
    const bundle = { resourceType: "Bundle", type: "searchset", total: 0, entry: [] };
    mockFetch.mockResolvedValueOnce(fakeResponse(bundle));

    const result = await tools.executeTool("fhir_search", {
      resource_type: "Observation",
      code: "nonexistent",
    });

    const summary = (result as Record<string, unknown>)._mcp_summary as Record<string, unknown>;
    expect(summary.total).toBe(0);
    expect(summary.note).toContain("No Observation resources found");
  });

  // -- curatr.evaluate: the rollup must not out-claim the evaluation (#458) --
  //
  // `curatr_evaluate` grades ONE resource. Duplication is a property of a set,
  // so no single-resource pass can see it. This rollup is what a direct MCP
  // consumer reads instead of the engine's `summary`, and it carried its own
  // copy of the record-level verdict — the demo path is Claude talking to the
  // MCP server, so this is the string a clinician actually sees.

  it("curatr.evaluate says it checked one resource, not the record", async () => {
    // MUTATION: restore `No data quality issues found in this X record.` -> red.
    mockFetch.mockResolvedValueOnce(
      fakeResponse({
        resource_type: "Observation",
        resource_id: "obs-1",
        issue_count: 0,
        overall_quality: "good",
        summary: "engine summary",
      })
    );

    const result = await tools.executeTool("curatr_evaluate", {
      resource_type: "Observation",
      resource_id: "obs-1",
    });

    const summary = (result as Record<string, unknown>)._mcp_summary as Record<
      string,
      unknown
    >;
    const note = summary.note as string;
    expect(note).toContain("this one Observation record");
    expect(note).toContain("checked one resource");
    expect(note).toContain("not examined");
    expect(note).not.toContain("No data quality issues found");

    // "No action needed" is a claim about the record too — a clean single
    // resource is not evidence that nothing needs attention.
    const steps = summary.next_steps as string[];
    expect(steps.join(" ")).not.toMatch(/no action needed/i);
    expect(steps.join(" ")).toMatch(/one resource|duplicate/i);
  });

  it("curatr.evaluate still tells the agent what to do when issues exist", async () => {
    // The scope caveat must not displace the issue workflow.
    mockFetch.mockResolvedValueOnce(
      fakeResponse({ issue_count: 2, overall_quality: "needs-review" })
    );

    const result = await tools.executeTool("curatr_evaluate", {
      resource_type: "Condition",
      resource_id: "c-1",
    });

    const summary = (result as Record<string, unknown>)._mcp_summary as Record<
      string,
      unknown
    >;
    expect(summary.note as string).toContain("2 issue(s)");
    expect((summary.next_steps as string[]).join(" ")).toContain(
      "curatr.apply_fix"
    );
    // QA addition (review of PR #555). The issues branch also gained the
    // scope ("in this one Condition record"), and nothing pinned it: the
    // assertion above passes against the pre-change string
    // `Found 2 issue(s). Present each issue...` too, so reverting just the
    // scope on this branch left the suite green. A count without a scope is
    // the same defect as a verdict without one — "found 2 issues" reads as
    // 2 issues in the record when 2 is all one resource could yield.
    // MUTATION: drop `in this one ${resourceType} record` from the
    // issue_count > 0 note in tools.ts -> red.
    expect(summary.note as string).toContain("in this one Condition record");
  });

  it("fhir.search preserves a bounded backend OperationOutcome and HTTP status", async () => {
    const hostileText = "Patient Jane Doe https://internal.example?token=secret";
    const issue = {
      severity: "error",
      code: "not-supported",
      details: {
        text: hostileText,
      },
      diagnostics: "must not survive",
      extension: [{ url: "https://internal.example/secret" }],
    };
    mockFetch.mockResolvedValueOnce(
      fakeResponse(
        {
          resourceType: "OperationOutcome",
          issue: Array.from({ length: 8 }, () => ({ ...issue })),
          text: { div: "must not survive" },
        },
        400
      )
    );

    const result = await tools.executeTool("fhir_search", {
      resource_type: "Observation",
    });

    expect(result).toEqual({
      status: 400,
      error: {
        resourceType: "OperationOutcome",
        issue: Array.from({ length: 5 }, () => ({
          severity: "error",
          code: "not-supported",
          details: {
            text: "The FHIR backend does not support this request.",
          },
        })),
      },
    });
    expect(JSON.stringify(result)).not.toContain(hostileText);
    expect(JSON.stringify(result)).not.toContain("internal.example");
    expect(JSON.stringify(result)).not.toContain("secret");
  });

  it("fhir.search synthesizes a bounded failure without exposing a non-JSON body", async () => {
    const hostileBody =
      "<html>stack trace for Patient Jane Doe at https://internal.example?token=secret</html>";
    mockFetch.mockResolvedValueOnce(fakeTextResponse(hostileBody, 502));

    const result = await tools.executeTool("fhir_search", {
      resource_type: "Observation",
    });

    expect(result).toEqual({
      status: 502,
      error: {
        resourceType: "OperationOutcome",
        issue: [
          {
            severity: "error",
            code: "transient",
            details: { text: "The FHIR backend could not complete the request." },
          },
        ],
      },
    });
    expect(JSON.stringify(result)).not.toContain(hostileBody);
    expect(JSON.stringify(result)).not.toContain("Jane Doe");
    expect(JSON.stringify(result)).not.toContain("internal.example");
    expect(JSON.stringify(result)).not.toContain("secret");
  });

  it("fhir.search preserves only allowlisted local corrective guidance", async () => {
    const localGuidance =
      "Unknown parameter: datetime. Supported parameters: patient, code, status, _lastUpdated, _count, _sort, _summary, context-id.";
    mockFetch.mockResolvedValueOnce(
      fakeResponse(
        {
          resourceType: "OperationOutcome",
          issue: [
            {
              severity: "error",
              code: "not-supported",
              details: { text: localGuidance },
            },
          ],
        },
        400
      )
    );

    const result = await tools.executeTool("fhir_search", {
      resource_type: "Observation",
    });

    expect(result).toMatchObject({
      status: 400,
      error: {
        issue: [{ details: { text: localGuidance } }],
      },
    });
  });

  it("fhir.search preserves the allowlisted AuditEvent corrective vocabulary", async () => {
    const localGuidance =
      "Unknown parameter: datetime. Supported parameters: context-id, entity-type, _count.";
    mockFetch.mockResolvedValueOnce(
      fakeResponse(
        {
          resourceType: "OperationOutcome",
          issue: [
            {
              severity: "error",
              code: "not-supported",
              details: { text: localGuidance },
            },
          ],
        },
        400
      )
    );

    const result = await tools.executeTool("fhir_search", {
      resource_type: "AuditEvent",
    });

    expect(result).toMatchObject({
      status: 400,
      error: {
        issue: [{ details: { text: localGuidance } }],
      },
    });
  });

  it.each([
    ["context_get", { context_id: "ctx-1" }],
    ["fhir_read", { resource_type: "Patient", resource_id: "pt-1" }],
    ["fhir_search", { resource_type: "Observation" }],
    ["fhir_validate", { resource: { resourceType: "Patient" } }],
    ["search", { query: "Observation?status=final" }],
    ["fetch", { id: "Patient/pt-1" }],
  ])("%s preserves the shared backend failure envelope", async (toolName, input) => {
    mockFetch.mockResolvedValueOnce(
      fakeResponse(
        {
          resourceType: "OperationOutcome",
          issue: [
            {
              severity: "error",
              code: "invalid",
              details: { text: "The locally sanitized corrective message." },
            },
          ],
        },
        400
      )
    );

    const result = await tools.executeTool(toolName, input);

    expect(result).toMatchObject({
      status: 400,
      error: {
        resourceType: "OperationOutcome",
        issue: [
          {
            severity: "error",
            code: "invalid",
            details: { text: "The FHIR backend rejected the request as invalid." },
          },
        ],
      },
    });
  });

  it("does not preserve details text when OperationOutcome tokens are malformed", async () => {
    const hostileText = "Patient Jane Doe https://internal.example?token=secret";
    mockFetch.mockResolvedValueOnce(
      fakeResponse(
        {
          resourceType: "OperationOutcome",
          issue: [
            {
              severity: { hostile: true },
              code: ["invalid"],
              details: { text: hostileText },
            },
          ],
        },
        400
      )
    );

    const result = await tools.executeTool("fhir_search", {
      resource_type: "Observation",
    });

    expect(result).toMatchObject({
      status: 400,
      error: {
        issue: [
          {
            severity: "error",
            code: "invalid",
            details: { text: "The FHIR backend rejected the request as invalid." },
          },
        ],
      },
    });
    expect(JSON.stringify(result)).not.toContain(hostileText);
  });

  it("does not parse or expose an oversized backend failure body", async () => {
    const oversizedSecret = `Patient Jane Doe ${"x".repeat(70_000)}`;
    mockFetch.mockResolvedValueOnce(
      fakeResponse(
        {
          resourceType: "OperationOutcome",
          issue: [
            {
              severity: "error",
              code: "invalid",
              details: { text: oversizedSecret },
            },
          ],
        },
        400
      )
    );

    const result = await tools.executeTool("fhir_search", {
      resource_type: "Observation",
    });

    expect(result).toMatchObject({
      status: 400,
      error: {
        issue: [
          {
            severity: "error",
            code: "invalid",
            details: { text: "The FHIR backend rejected the request as invalid." },
          },
        ],
      },
    });
    expect(JSON.stringify(result)).not.toContain("Jane Doe");
  });

  // -- fhir.commit_write (step-up enforcement) --

  it("fhir.commit_write requires step-up token (returns error without it)", async () => {
    const resource = { resourceType: "Observation", status: "final" };
    const result = await tools.executeTool(
      "fhir_commit_write",
      { resource, operation: "create" },
      {} // no step-up token
    );

    expect(result).toHaveProperty("error", "Step-up authorization required");
    expect(result).toHaveProperty("requires_step_up", true);
    expect(mockFetch).not.toHaveBeenCalled();
  });

  it("fhir.commit_write returns step-up error when headers are undefined", async () => {
    const result = await tools.executeTool("fhir_commit_write", {
      resource: { resourceType: "Observation", status: "final" },
      operation: "create",
    });

    expect(result).toHaveProperty("error", "Step-up authorization required");
    expect(result).toHaveProperty("requires_step_up", true);
    expect(mockFetch).not.toHaveBeenCalled();
  });

  it("fhir.commit_write proceeds with step-up token (create uses POST)", async () => {
    const resource = { resourceType: "Observation", status: "final" };
    const created = { ...resource, id: "obs-new" };
    mockFetch.mockResolvedValueOnce(fakeResponse(created));

    const result = await tools.executeTool(
      "fhir_commit_write",
      { resource, operation: "create" },
      { "x-step-up-token": "valid-token-123" }
    );

    expect(mockFetch).toHaveBeenCalledTimes(1);
    const [url, opts] = mockFetch.mock.calls[0];
    expect(url).toBe(`${BASE}/Observation`);
    expect(opts.method).toBe("POST");
    expect(opts.headers["X-Step-Up-Token"]).toBe("valid-token-123");
    expect(result).toEqual(created);
  });

  it("fhir.commit_write with update uses PUT and includes resource ID in URL", async () => {
    const resource = { resourceType: "Patient", id: "pt-1", name: [{ family: "Updated" }] };
    mockFetch.mockResolvedValueOnce(fakeResponse(resource));

    await tools.executeTool(
      "fhir_commit_write",
      { resource, operation: "update" },
      { "x-step-up-token": "token-456" }
    );

    const [url, opts] = mockFetch.mock.calls[0];
    expect(url).toBe(`${BASE}/Patient/pt-1`);
    expect(opts.method).toBe("PUT");
  });

  it("fhir.commit_write with update returns error if resource has no ID", async () => {
    const resource = { resourceType: "Patient", name: [{ family: "NoId" }] };

    const result = await tools.executeTool(
      "fhir_commit_write",
      { resource, operation: "update" },
      { "x-step-up-token": "token-789" }
    );

    expect(result).toHaveProperty("error", "Resource ID required for update");
    expect(mockFetch).not.toHaveBeenCalled();
  });

  // Issue #153: the write path forwarded a rejected write's body verbatim.
  it("fhir.commit_write failure does not forward backend URL, stack or record text", async () => {
    mockFetch.mockResolvedValueOnce(
      fakeResponse(
        {
          resourceType: "OperationOutcome",
          issue: [
            {
              severity: "error",
              code: "invalid",
              diagnostics:
                'Traceback (most recent call last):\n  File "/app/r6/routes.py", line 412, in create_resource',
              details: {
                text: "Patient Jane Doe rejected at https://internal-fhir.example.com/r6/fhir/Observation?tenant_id=ev-personal",
              },
            },
          ],
        },
        422
      )
    );

    const result = await tools.executeTool(
      "fhir_commit_write",
      { resource: { resourceType: "Observation", status: "final" }, operation: "create" },
      { "x-step-up-token": "valid-token-123" }
    );

    expect(result).toEqual({
      status: 422,
      error: {
        resourceType: "OperationOutcome",
        issue: [
          {
            severity: "error",
            code: "invalid",
            details: { text: "The FHIR backend rejected the request as invalid." },
          },
        ],
      },
    });
    const serialized = JSON.stringify(result);
    expect(serialized).not.toContain("Jane Doe");
    expect(serialized).not.toContain("internal-fhir.example.com");
    expect(serialized).not.toContain("Traceback");
    expect(serialized).not.toContain("routes.py");
  });

  // -- fhir.validate --

  it("fhir.validate posts to $validate endpoint", async () => {
    const operationOutcome = {
      resourceType: "OperationOutcome",
      issue: [{ severity: "information", code: "informational", diagnostics: "OK" }],
    };
    mockFetch.mockResolvedValueOnce(fakeResponse(operationOutcome));

    const resource = { resourceType: "Patient", name: [{ family: "Test" }] };
    const result = await tools.executeTool("fhir_validate", { resource });

    expect(mockFetch).toHaveBeenCalledTimes(1);
    const [url, opts] = mockFetch.mock.calls[0];
    expect(url).toBe(`${BASE}/Patient/$validate`);
    expect(opts.method).toBe("POST");
    expect(JSON.parse(opts.body)).toEqual(resource);
    expect(result).toEqual(operationOutcome);
  });

  // -- Unknown tool --

  it("rejects schema-invalid input before calling the backend", async () => {
    const result = await tools.executeTool("fhir_read", {
      resource_type: "Patient",
    });

    expect(result).toMatchObject({
      error: "Invalid tool input",
      tool: "fhir_read",
    });
    expect(result.details).toEqual(
      expect.arrayContaining([expect.stringContaining("resource_id")])
    );
    expect(mockFetch).not.toHaveBeenCalled();
  });

  it("rejects invalid primitive and enum values", async () => {
    const result = await tools.executeTool("fhir_search", {
      resource_type: "NotAFhirResource",
      _count: "many",
    });

    expect(result).toMatchObject({
      error: "Invalid tool input",
      tool: "fhir_search",
    });
    expect(mockFetch).not.toHaveBeenCalled();
  });

  it("unknown tool returns error", async () => {
    const result = await tools.executeTool("fhir_nonexistent", {});
    expect(result).toHaveProperty("error", "Unknown tool: fhir_nonexistent");
    expect(mockFetch).not.toHaveBeenCalled();
  });

  it("empty tool name returns error", async () => {
    const result = await tools.executeTool("", {});
    expect(result).toHaveProperty("error", "Unknown tool: ");
    expect(mockFetch).not.toHaveBeenCalled();
  });

  // -- fhir.stats --

  it("fhir.stats proxies to Observation/$stats with code and patient params", async () => {
    const statsResult = {
      resourceType: "Parameters",
      parameter: [
        { name: "count", valueInteger: 5 },
        { name: "mean", valueDecimal: 120.5 },
        { name: "unit", valueString: "mg/dL" },
      ],
    };
    mockFetch.mockResolvedValueOnce(fakeResponse(statsResult));

    const result = await tools.executeTool("fhir_stats", {
      code: "2339-0",
      patient: "Patient/pt-1",
    });

    const [url] = mockFetch.mock.calls[0];
    expect(url).toContain(`${BASE}/Observation/$stats`);
    expect(url).toContain("code=2339-0");
    expect(url).toContain("patient=Patient%2Fpt-1");
    expect(result).toHaveProperty("_mcp_summary");
    const summary = (result as Record<string, unknown>)._mcp_summary as Record<string, unknown>;
    expect(summary.observation_count).toBe(5);
  });

  // -- fhir.lastn --

  it("fhir.lastn proxies to Observation/$lastn with max param", async () => {
    const lastnResult = {
      resourceType: "Bundle",
      type: "searchset",
      total: 2,
      entry: [],
    };
    mockFetch.mockResolvedValueOnce(fakeResponse(lastnResult));

    const result = await tools.executeTool("fhir_lastn", {
      code: "8867-4",
      patient: "Patient/pt-1",
      max: 3,
    });

    const [url] = mockFetch.mock.calls[0];
    expect(url).toContain(`${BASE}/Observation/$lastn`);
    expect(url).toContain("max=3");
    expect(result).toHaveProperty("_mcp_summary");
    const summary = (result as Record<string, unknown>)._mcp_summary as Record<string, unknown>;
    expect(summary.max_requested).toBe(3);
  });

  // -- rx_transfer_request --

  it("rx_transfer_request posts pharmacy + med filter to the rx-transfer propose endpoint", async () => {
    mockFetch.mockResolvedValueOnce(
      fakeResponse({ action: { id: "a1", kind: "phone-call", status: "proposed" },
        allowed: [{ name: "Metformin 500 mg" }], refused: [] })
    );

    const result = await tools.executeTool("rx_transfer_request", {
      to_pharmacy_name: "Walgreens Main St",
      to_pharmacy_phone: "+15551230000",
      from_pharmacy_name: "CVS Oak Ave",
      medication_names: ["Metformin 500 mg"],
    }, { "x-tenant-id": "t1", "x-step-up-token": "tok-1" });

    const [url, opts] = mockFetch.mock.calls[0];
    expect(url).toContain("/r6/actions/rx-transfer/propose");
    const sent = JSON.parse((opts as { body: string }).body);
    expect(sent.to_pharmacy.name).toBe("Walgreens Main St");
    expect(sent.to_pharmacy.phone).toBe("+15551230000");
    expect(sent.medication_names).toEqual(["Metformin 500 mg"]);
    expect((result as Record<string, unknown>).action).toBeDefined();
  });

  it("rx_transfer_request surfaces the 422 no-transferable-meds refusal", async () => {
    mockFetch.mockResolvedValueOnce(
      fakeResponse({ error: "no transferable medications",
        refused: [{ name: "Oxycodone 5 mg", reason: "Schedule II" }] }, 422)
    );

    const result = await tools.executeTool("rx_transfer_request", {
      to_pharmacy_name: "Walgreens", to_pharmacy_phone: "+15551230000",
    }, { "x-step-up-token": "tok-1" }) as Record<string, unknown>;

    expect(String(result.error)).toContain("422");
  });

  // -- fhir_interpret_labs --

  it("guardrail_conformance fetches /$conformance and returns the scorecard", async () => {
    mockFetch.mockResolvedValueOnce(
      fakeResponse({ passed: true, grade: "A",
        score: { passed: 6, total: 6 }, properties: [], cached: false })
    );

    const result = await tools.executeTool("guardrail_conformance", {}, {
      "x-tenant-id": "t1",
    });

    const [url] = mockFetch.mock.calls[0];
    expect(url).toContain(`${BASE}/$conformance`);
    expect((result as Record<string, unknown>).grade).toBe("A");
    expect((result as Record<string, unknown>).passed).toBe(true);
  });

  it("guardrail_conformance passes fresh=1 when requested", async () => {
    mockFetch.mockResolvedValueOnce(
      fakeResponse({ passed: true, grade: "A",
        score: { passed: 6, total: 6 }, properties: [], cached: false })
    );

    await tools.executeTool("guardrail_conformance", { fresh: true }, {});

    const [url] = mockFetch.mock.calls[0];
    expect(url).toContain("fresh=1");
  });

  it("fhir_interpret_labs posts to /Observation/$interpret and returns Parameters", async () => {
    mockFetch.mockResolvedValueOnce(
      fakeResponse({ resourceType: "Parameters", parameter: [] })
    );

    const result = await tools.executeTool(
      "fhir_interpret_labs",
      { observation: { resourceType: "Observation" } },
      { "x-tenant-id": "t1" }
    );

    const [url, opts] = mockFetch.mock.calls[0];
    expect(url).toContain(`${BASE}/Observation/$interpret`);
    expect(opts.method).toBe("POST");
    expect((result as Record<string, unknown>).resourceType).toBe("Parameters");
  });

  it("fhir_interpret_labs appends ?subject= when a subject reference is given", async () => {
    mockFetch.mockResolvedValueOnce(
      fakeResponse({ resourceType: "Parameters", parameter: [] })
    );

    await tools.executeTool(
      "fhir_interpret_labs",
      { subject: "Patient/pt-1" },
      { "x-tenant-id": "t1" }
    );

    const [url] = mockFetch.mock.calls[0];
    expect(url).toContain("subject=Patient%2Fpt-1");
  });

  // -- care_gaps --

  it("care_gaps posts to /Patient/$care-gaps and returns Parameters", async () => {
    mockFetch.mockResolvedValueOnce(
      fakeResponse({ resourceType: "Parameters", parameter: [] })
    );

    const result = await tools.executeTool(
      "care_gaps",
      { subject: "Patient/pt-1" },
      { "x-tenant-id": "t1" }
    );

    const [url, opts] = mockFetch.mock.calls[0];
    expect(url).toContain(`${BASE}/Patient/$care-gaps`);
    expect(url).toContain("subject=Patient%2Fpt-1");
    expect(opts.method).toBe("POST");
    expect((result as Record<string, unknown>).resourceType).toBe("Parameters");
  });

  it("care_gaps omits the query string when no subject is given", async () => {
    mockFetch.mockResolvedValueOnce(
      fakeResponse({ resourceType: "Parameters", parameter: [] })
    );

    await tools.executeTool("care_gaps", {}, { "x-tenant-id": "t1" });

    const [url] = mockFetch.mock.calls[0];
    expect(url).toBe(`${BASE}/Patient/$care-gaps`);
  });

  it("care_gaps attaches the MCP App resourceUri (same pattern as wearables)", async () => {
    mockFetch.mockResolvedValueOnce(
      fakeResponse({ resourceType: "Parameters", parameter: [] })
    );

    const result = (await tools.executeTool(
      "care_gaps",
      {},
      { "x-tenant-id": "t-app" }
    )) as Record<string, unknown>;

    const meta = result._meta as { ui?: { resourceUri?: string; profile?: string } };
    expect(meta?.ui?.profile).toBe("mcp-app");
    expect(meta?.ui?.resourceUri).toBe(
      `${BASE}/mcp-apps/care-gaps/?tenant_id=t-app`
    );
  });

  it("care_gaps failure carries no resourceUri (no UI over an error)", async () => {
    mockFetch.mockResolvedValueOnce(fakeResponse({}, 500));

    const result = (await tools.executeTool(
      "care_gaps",
      {},
      { "x-tenant-id": "t1" }
    )) as Record<string, unknown>;

    expect(result.error).toBeDefined();
    expect(result._meta).toBeUndefined();
  });

  it("fhir_interpret_labs attaches the lab-trends resourceUri", async () => {
    mockFetch.mockResolvedValueOnce(
      fakeResponse({ resourceType: "Parameters", parameter: [] })
    );

    const result = (await tools.executeTool(
      "fhir_interpret_labs",
      {},
      { "x-tenant-id": "t-app" }
    )) as Record<string, unknown>;

    const meta = result._meta as { ui?: { resourceUri?: string; profile?: string } };
    expect(meta?.ui?.profile).toBe("mcp-app");
    expect(meta?.ui?.resourceUri).toBe(
      `${BASE}/mcp-apps/lab-trends/?tenant_id=t-app`
    );
  });

  it("fhir_interpret_labs failure carries no resourceUri (no UI over an error)", async () => {
    mockFetch.mockResolvedValueOnce(fakeResponse({}, 503));

    const result = (await tools.executeTool(
      "fhir_interpret_labs",
      {},
      { "x-tenant-id": "t1" }
    )) as Record<string, unknown>;

    expect(result._meta).toBeUndefined();
    expect(String(result.error)).toContain("503");
  });

  // -- fhir.permission_evaluate --

  it("fhir.permission_evaluate posts to Permission/$evaluate", async () => {
    const evaluateResult = { decision: "permit", reasoning: "Practitioner has access" };
    mockFetch.mockResolvedValueOnce(fakeResponse(evaluateResult));

    const result = await tools.executeTool("fhir_permission_evaluate", {
      subject: "Practitioner/dr-1",
      action: "read",
      resource: "Patient/pt-1",
    });

    const [url, opts] = mockFetch.mock.calls[0];
    expect(url).toBe(`${BASE}/Permission/$evaluate`);
    expect(opts.method).toBe("POST");
    const sentBody = JSON.parse(opts.body);
    expect(sentBody.subject).toBe("Practitioner/dr-1");
    expect(sentBody.action).toBe("read");
    expect(result).toEqual(evaluateResult);
  });

  // -- fhir.subscription_topics --

  it("fhir.subscription_topics fetches SubscriptionTopic/$list", async () => {
    const topicList = {
      resourceType: "Bundle",
      type: "searchset",
      total: 1,
      entry: [{ resource: { resourceType: "SubscriptionTopic", id: "topic-1" } }],
    };
    mockFetch.mockResolvedValueOnce(fakeResponse(topicList));

    const result = await tools.executeTool("fhir_subscription_topics", {});

    const [url] = mockFetch.mock.calls[0];
    expect(url).toBe(`${BASE}/SubscriptionTopic/$list`);
    expect(result).toHaveProperty("_mcp_summary");
    const summary = (result as Record<string, unknown>)._mcp_summary as Record<string, unknown>;
    expect(summary.topic_count).toBe(1);
  });

  // -- context.get --

  it("context.get fetches the context envelope by ID", async () => {
    const envelope = { context_id: "ctx-123", patient: "Patient/pt-1", resources: [] };
    mockFetch.mockResolvedValueOnce(fakeResponse(envelope));

    const result = await tools.executeTool("context_get", { context_id: "ctx-123" });

    const [url] = mockFetch.mock.calls[0];
    expect(url).toBe(`${BASE}/context/ctx-123`);
    expect(result).toEqual(envelope);
  });

  // -- Header forwarding --

  it("forwards tenant, agent, and auth headers to upstream", async () => {
    mockFetch.mockResolvedValueOnce(fakeResponse({ resourceType: "Patient", id: "pt-1" }));

    await tools.executeTool(
      "fhir_read",
      { resource_type: "Patient", resource_id: "pt-1" },
      {
        "x-tenant-id": "tenant-abc",
        "x-agent-id": "agent-42",
        authorization: "Bearer tok123",
      }
    );

    const [, opts] = mockFetch.mock.calls[0];
    expect(opts.headers["X-Tenant-Id"]).toBe("tenant-abc");
    expect(opts.headers["X-Agent-Id"]).toBe("agent-42");
    expect(opts.headers["Authorization"]).toBe("Bearer tok123");
  });

  // -- X-Tenant-Id forwarding and fallback --

  it("X-Tenant-ID header is forwarded to Flask when present in the MCP request", async () => {
    mockFetch.mockResolvedValueOnce(
      fakeResponse({ resourceType: "Patient", id: "pt-1" })
    );

    await tools.executeTool(
      "fhir_read",
      { resource_type: "Patient", resource_id: "pt-1" },
      { "x-tenant-id": "test-tenant" }
    );

    const [, opts] = mockFetch.mock.calls[0];
    expect(opts.headers["X-Tenant-Id"]).toBe("test-tenant");
  });

  it("falls back to TENANT_ID env var when no X-Tenant-ID header is in the MCP request", async () => {
    const prev = process.env.TENANT_ID;
    process.env.TENANT_ID = "env-fallback-tenant";

    mockFetch.mockResolvedValueOnce(
      fakeResponse({ resourceType: "Patient", id: "pt-1" })
    );

    try {
      await tools.executeTool(
        "fhir_read",
        { resource_type: "Patient", resource_id: "pt-1" },
        {} // no x-tenant-id header
      );

      const [, opts] = mockFetch.mock.calls[0];
      expect(opts.headers["X-Tenant-Id"]).toBe("env-fallback-tenant");
    } finally {
      if (prev === undefined) delete process.env.TENANT_ID;
      else process.env.TENANT_ID = prev;
    }
  });

  it("falls back to desktop-demo when no X-Tenant-ID header and no TENANT_ID env var", async () => {
    const prev = process.env.TENANT_ID;
    delete process.env.TENANT_ID;

    mockFetch.mockResolvedValueOnce(
      fakeResponse({ resourceType: "Patient", id: "pt-1" })
    );

    try {
      await tools.executeTool(
        "fhir_read",
        { resource_type: "Patient", resource_id: "pt-1" }
        // headers argument omitted entirely
      );

      const [, opts] = mockFetch.mock.calls[0];
      expect(opts.headers["X-Tenant-Id"]).toBe("desktop-demo");
    } finally {
      if (prev !== undefined) process.env.TENANT_ID = prev;
    }
  });

  // -- propose_write is write tier, so it IS gated --
  //
  // It used to be exempt: the central gate named three tools, and
  // propose_write was not one of them, even though it declares tier: "write".
  // Now the declared tier is the gate (see step-up-gate.test.ts), so this
  // preview call needs a token like every other write-tier tool.

  it("fhir.propose_write requires a step-up token like every write-tier tool", async () => {
    const result = await tools.executeTool(
      "fhir_propose_write",
      {
        resource: { resourceType: "Observation", status: "final" },
        operation: "create",
      },
      {} // no step-up token
    );

    expect(result).toHaveProperty("error", "Step-up authorization required");
    expect(result).toHaveProperty("requires_step_up", true);
    expect(mockFetch).not.toHaveBeenCalled();
  });

  it("fhir.propose_write returns the preview once a step-up token is supplied", async () => {
    const validationResponse = {
      resourceType: "OperationOutcome",
      issue: [],
    };
    mockFetch.mockResolvedValueOnce(fakeResponse(validationResponse));

    const result = await tools.executeTool(
      "fhir_propose_write",
      {
        resource: { resourceType: "Observation", status: "final" },
        operation: "create",
      },
      { "x-step-up-token": "tok-1" }
    );

    expect(result.error).toBeUndefined();
    expect(result.proposal_status).toBe("ready");
  });

  // -- propose_write reads a failed $validate as a failure --
  //
  // The engine answers 422 for an invalid resource. A non-ok answer goes
  // through backendFailureResult, so its issues sit under `error.issue`, not
  // `issue`. Reading only `issue` saw no errors and told the agent a resource
  // that failed validation was ready to commit.

  const proposeObservation = () =>
    tools.executeTool(
      "fhir_propose_write",
      {
        resource: { resourceType: "Observation", status: "final" },
        operation: "create",
      },
      { "x-step-up-token": "tok-1" }
    );

  it("fhir.propose_write is not ready when $validate answers 422", async () => {
    mockFetch.mockResolvedValueOnce(
      fakeResponse(
        {
          resourceType: "OperationOutcome",
          issue: [
            {
              severity: "error",
              code: "required",
              diagnostics: "Observation.code missing for Jane Synthetic-Patient",
            },
          ],
        },
        422
      )
    );

    const result = await proposeObservation();
    const validation = result.validation_result as Record<string, unknown>;

    expect(result.proposal_status).toBe("invalid");
    expect(validation.passed).toBe(false);
    expect(validation.error_count).toBe(1);
    expect(result.next_steps).not.toHaveProperty("requires_step_up");
    expect(JSON.stringify(result.next_steps)).toContain("Validation failed");
    // The error path's sanitisation still applies: the raw backend
    // diagnostics never reach the agent.
    expect(JSON.stringify(result)).not.toContain("Jane Synthetic-Patient");
  });

  it("fhir.propose_write is not ready when $validate fails with an unreadable body", async () => {
    mockFetch.mockResolvedValueOnce(fakeTextResponse("<html>bad gateway</html>", 502));

    const result = await proposeObservation();

    expect(result.proposal_status).toBe("invalid");
    expect((result.validation_result as Record<string, unknown>).passed).toBe(false);
    expect(JSON.stringify(result)).not.toContain("bad gateway");
  });

  it("fhir.propose_write is not ready when $validate answers something other than an OperationOutcome", async () => {
    mockFetch.mockResolvedValueOnce(fakeResponse({ resourceType: "Bundle" }));

    const result = await proposeObservation();

    expect(result.proposal_status).toBe("invalid");
    expect((result.validation_result as Record<string, unknown>).passed).toBe(false);
    expect(JSON.stringify(result.next_steps)).toContain("could not be completed");
  });

  it("fhir.propose_write never resolves as ready when $validate cannot be reached", async () => {
    mockFetch.mockRejectedValueOnce(new Error("ECONNREFUSED"));

    await expect(proposeObservation()).rejects.toThrow("ECONNREFUSED");
  });

  it("fhir.propose_write is not ready when the resource has no resourceType", async () => {
    const result = await tools.executeTool(
      "fhir_propose_write",
      { resource: { status: "final" }, operation: "create" },
      { "x-step-up-token": "tok-1" }
    );

    expect(mockFetch).not.toHaveBeenCalled();
    expect(result.proposal_status).toBe("invalid");
    expect((result.validation_result as Record<string, unknown>).passed).toBe(false);
  });

  it("fhir.propose_write is not ready when a 200 $validate carries an error issue", async () => {
    mockFetch.mockResolvedValueOnce(
      fakeResponse({
        resourceType: "OperationOutcome",
        issue: [{ severity: "fatal", code: "structure" }],
      })
    );

    const result = await proposeObservation();

    expect(result.proposal_status).toBe("invalid");
    expect((result.validation_result as Record<string, unknown>).error_count).toBe(1);
  });

  it("fhir.propose_write is ready with warnings when $validate only warns", async () => {
    mockFetch.mockResolvedValueOnce(
      fakeResponse({
        resourceType: "OperationOutcome",
        issue: [{ severity: "warning", code: "business-rule" }],
      })
    );

    const result = await proposeObservation();
    const validation = result.validation_result as Record<string, unknown>;

    expect(result.proposal_status).toBe("ready");
    expect(validation.passed).toBe(true);
    expect(validation.warning_count).toBe(1);
    expect(result.next_steps).toHaveProperty("requires_step_up", true);
  });

  // -- action_propose --

  it("action_propose forwards tenant header and posts to /r6/actions/propose", async () => {
    const draft = { id: "act-001", kind: "phone-call", status: "proposed", script: "Hi, this is a call." };
    mockFetch.mockResolvedValueOnce(fakeResponse(draft));

    const result = await tools.executeTool(
      "action_propose",
      { kind: "phone-call", payload: { to: "Dr. Smith", phone: "+15551234567", body: "Requesting referral." } },
      { "x-tenant-id": "tenant-xyz", "x-step-up-token": "tok-1" }
    );

    expect(mockFetch).toHaveBeenCalledTimes(1);
    const [url, opts] = mockFetch.mock.calls[0];
    expect(url).toContain("/r6/actions/propose");
    expect(opts.method).toBe("POST");
    expect(opts.headers["X-Tenant-Id"]).toBe("tenant-xyz");
    const body = JSON.parse(opts.body);
    expect(body.kind).toBe("phone-call");
    expect(result).toEqual(draft);
  });

  // -- action_commit without step-up --

  it("action_commit requires step-up token (returns error without it, no fetch made)", async () => {
    const result = await tools.executeTool(
      "action_commit",
      { action_id: "act-001" },
      {} // no step-up token
    );

    expect(result).toHaveProperty("error", "Step-up authorization required");
    expect(result).toHaveProperty("requires_step_up", true);
    expect(mockFetch).not.toHaveBeenCalled();
  });

  it("action_commit returns step-up error when headers are undefined", async () => {
    const result = await tools.executeTool(
      "action_commit",
      { action_id: "act-001" }
      // headers argument omitted
    );

    expect(result).toHaveProperty("error", "Step-up authorization required");
    expect(result).toHaveProperty("requires_step_up", true);
    expect(mockFetch).not.toHaveBeenCalled();
  });

  // -- action_commit with step-up --
  //
  // Approve-is-the-commit (PR #1 Task 10/11): commit only SUBMITS the action
  // for the patient's out-of-band approval. The Node MCP server must never
  // mint the spoofable X-Human-Confirmed header itself, and must surface the
  // Flask 202 {status: 'awaiting_confirmation'} response as terminal-for-turn
  // guidance the model can't mistake for an error or a retry invitation.

  it("action_commit sends X-Step-Up-Token but NEVER X-Human-Confirmed", async () => {
    const submitted = {
      id: "act-001",
      status: "awaiting_confirmation",
      next_step: "Terminal for this turn: the patient must approve out of band.",
    };
    mockFetch.mockResolvedValueOnce(fakeResponse(submitted, 202));

    await tools.executeTool(
      "action_commit",
      { action_id: "act-001" },
      { "x-step-up-token": "valid-token-abc", "x-tenant-id": "tenant-xyz" }
    );

    expect(mockFetch).toHaveBeenCalledTimes(1);
    const [url, opts] = mockFetch.mock.calls[0];
    expect(url).toContain("/r6/actions/act-001/commit");
    expect(opts.method).toBe("POST");
    expect(opts.headers["X-Step-Up-Token"]).toBe("valid-token-abc");
    expect(opts.headers).not.toHaveProperty("X-Human-Confirmed");
    expect(JSON.stringify(opts.body || "")).not.toContain("X-Human-Confirmed");
  });

  it("action_commit on 202 awaiting_confirmation returns terminal-for-turn guidance, not a retry invitation", async () => {
    const submitted = {
      id: "act-001",
      status: "awaiting_confirmation",
      next_step: "Terminal for this turn: the patient must approve out of band (dashboard/Telegram). Poll GET /r6/actions/act-001 or end your turn. Do not retry commit.",
    };
    mockFetch.mockResolvedValueOnce(fakeResponse(submitted, 202));

    const result = await tools.executeTool(
      "action_commit",
      { action_id: "act-001" },
      { "x-step-up-token": "valid-token-abc", "x-tenant-id": "tenant-xyz" }
    );

    expect(result.id).toBe("act-001");
    expect(result.status).toBe("awaiting_confirmation");
    expect(result).toHaveProperty("_mcp_summary");
    const summary = result._mcp_summary as string;
    expect(summary).toMatch(/awaiting_confirmation/);
    expect(summary).toMatch(/end your turn|do not call action_commit again/i);
    expect(result.error).toBeUndefined();
  });

  it("action_commit on 401 (replayed/rejected step-up token) surfaces the error without a retry invitation", async () => {
    const body = { error: "Step-up token rejected: Token already used (replay)" };
    mockFetch.mockResolvedValueOnce(fakeResponse(body, 401));

    const result = await tools.executeTool(
      "action_commit",
      { action_id: "act-001" },
      { "x-step-up-token": "replayed-token", "x-tenant-id": "tenant-xyz" }
    );

    expect(result).toHaveProperty("error");
    expect((result.error as string)).toContain("401");
    expect(result).toHaveProperty("requires_step_up", true);
    const detail = result.detail as Record<string, unknown>;
    expect((detail.error as string).toLowerCase()).toContain("replay");
    const summary = (result._mcp_summary as string) || "";
    expect(summary.toLowerCase()).toContain("replay");
    expect(summary.toLowerCase()).not.toMatch(/retry|try again|resend|call action_commit again/);
  });

  it("action_commit on 409 (action not in 'proposed' state) surfaces the server's message with no retry hint", async () => {
    const body = { error: "Action is executing, not proposed" };
    mockFetch.mockResolvedValueOnce(fakeResponse(body, 409));

    const result = await tools.executeTool(
      "action_commit",
      { action_id: "act-001" },
      { "x-step-up-token": "valid-token-abc", "x-tenant-id": "tenant-xyz" }
    );

    expect(result).toHaveProperty("error");
    expect((result.error as string)).toContain("409");
    const detail = result.detail as Record<string, unknown>;
    expect(detail.error).toBe("Action is executing, not proposed");
    const summary = (result._mcp_summary as string) || "";
    expect(summary).toContain("Action is executing, not proposed");
    expect(summary.toLowerCase()).not.toMatch(/retry|try again|resend|call action_commit again/);
    expect(result).not.toHaveProperty("requires_step_up");
  });

  it("action_commit on 410 returns error + detail containing 'expired', with no retry hint", async () => {
    const body = { error: "Proposal expired — propose the action again" };
    mockFetch.mockResolvedValueOnce(fakeResponse(body, 410));

    const result = await tools.executeTool(
      "action_commit",
      { action_id: "act-expired" },
      { "x-step-up-token": "valid-token-abc", "x-tenant-id": "tenant-xyz" }
    );

    expect(result).toHaveProperty("error");
    expect((result.error as string)).toContain("410");
    expect(result).toHaveProperty("detail");
    const detail = result.detail as Record<string, unknown>;
    expect((detail.error as string).toLowerCase()).toContain("expired");
    expect(result).not.toHaveProperty("requires_step_up");
    const summary = (result._mcp_summary as string) || "";
    expect(summary.toLowerCase()).not.toMatch(/retry commit|call action_commit again/);
  });

  it("action_commit on 401 includes requires_step_up: true", async () => {
    const body = { error: "Step-up token rejected: token expired" };
    mockFetch.mockResolvedValueOnce(fakeResponse(body, 401));

    const result = await tools.executeTool(
      "action_commit",
      { action_id: "act-001" },
      { "x-step-up-token": "expired-token", "x-tenant-id": "tenant-xyz" }
    );

    expect(result).toHaveProperty("error");
    expect((result.error as string)).toContain("401");
    expect(result).toHaveProperty("requires_step_up", true);
    expect(result).toHaveProperty("detail");
  });

  // -- action_status --

  it("action_status fetches /r6/actions/<id> and returns parsed status", async () => {
    const statusBody = { id: "act-001", status: "completed", outcome: "sent" };
    mockFetch.mockResolvedValueOnce(fakeResponse(statusBody));

    const result = await tools.executeTool(
      "action_status",
      { action_id: "act-001" },
      { "x-tenant-id": "tenant-xyz" }
    );

    expect(mockFetch).toHaveBeenCalledTimes(1);
    const [url] = mockFetch.mock.calls[0];
    expect(url).toContain("/r6/actions/act-001");
    expect(url).not.toContain("/commit");
    expect(result).toEqual(statusBody);
  });

  // -- sources_check --

  it("sources_check calls the sources-summary URL with the tenant and returns the parsed summary", async () => {
    const summary = {
      tenant: "ev-personal",
      total_records: 177,
      connected_count: 3,
      source_count: 7,
      sources: [
        { id: "fasten", name: "Fasten", connected: true, detail: "", last_activity: null },
        { id: "medent", name: "MEDENT", connected: true, detail: "", last_activity: null },
      ],
      records_by_type: [
        { type: "Condition", count: 57 },
        { type: "Observation", count: 120 },
      ],
    };
    mockFetch.mockResolvedValueOnce(fakeResponse(summary));

    const result = await tools.executeTool(
      "sources_check",
      {},
      { "x-tenant-id": "ev-personal" }
    );

    expect(mockFetch).toHaveBeenCalledTimes(1);
    const [url] = mockFetch.mock.calls[0];
    expect(url).toContain("/command-center/api/sources-summary");
    expect(url).toContain("tenant=ev-personal");
    expect(result).toHaveProperty("sources");
    expect(result).toHaveProperty("_mcp_summary");
    expect(result._mcp_summary as string).toContain("3 of 7 sources connected");
  });

  it("sources_check forwards X-Step-Up-Token when provided", async () => {
    const summary = { tenant: "ev-personal", total_records: 0, connected_count: 0, source_count: 7, sources: [], records_by_type: [] };
    mockFetch.mockResolvedValueOnce(fakeResponse(summary));

    await tools.executeTool(
      "sources_check",
      {},
      { "x-tenant-id": "ev-personal", "x-step-up-token": "tok-stepup-1" }
    );

    const [, opts] = mockFetch.mock.calls[0];
    expect(opts.headers["X-Step-Up-Token"]).toBe("tok-stepup-1");
    expect(opts.headers["X-Tenant-Id"]).toBe("ev-personal");
  });

  it("sources_check on 401 returns requires_step_up", async () => {
    mockFetch.mockResolvedValueOnce(fakeResponse({ error: "unauthorized" }, 401));

    const result = await tools.executeTool(
      "sources_check",
      {},
      { "x-tenant-id": "ev-personal" }
    );

    expect(result).toHaveProperty("error");
    expect((result.error as string)).toContain("401");
    expect(result).toHaveProperty("requires_step_up", true);
  });

  // -- information leakage (issue #192) --

  it("sources_check connection error does not leak the backend URL (String(e))", async () => {
    // node-fetch v2 formats connection failures as
    // `request to https://host/path?tenant=... failed, reason: ...`.
    const netErr = new Error(
      "request to https://internal-fhir.example.com/command-center/api/sources-summary?tenant=ev-personal failed, reason: getaddrinfo ENOTFOUND"
    );
    mockFetch.mockRejectedValueOnce(netErr);

    const result = await tools.executeTool(
      "sources_check",
      {},
      { "x-tenant-id": "ev-personal" }
    );

    const serialized = JSON.stringify(result);
    expect(serialized).not.toContain("internal-fhir.example.com");
    expect(serialized).not.toContain("tenant=ev-personal");
    expect(serialized).not.toContain("ENOTFOUND");
    expect(result.detail).toBe("The upstream request could not be completed.");
  });

  it("wearables_sync_status connection error does not leak the backend URL", async () => {
    mockFetch.mockRejectedValueOnce(
      new Error(
        "request to https://internal-fhir.example.com/wearables/sync-status?tenant_id=ev-personal failed, reason: ECONNREFUSED"
      )
    );

    const result = await tools.executeTool(
      "wearables_sync_status",
      {},
      { "x-tenant-id": "ev-personal" }
    );

    const serialized = JSON.stringify(result);
    expect(serialized).not.toContain("internal-fhir.example.com");
    expect(serialized).not.toContain("ECONNREFUSED");
    expect(result.detail).toBe("The upstream request could not be completed.");
  });

  it("action_propose error detail drops non-error fields from the backend body", async () => {
    // A backend error body could carry PHI-adjacent or infra fields alongside
    // the controlled `error` string; only the string may be forwarded.
    mockFetch.mockResolvedValueOnce(
      fakeResponse(
        {
          error: "Proposal validation failed",
          patient_ssn: "000-00-9999",
          upstream_url: "https://internal-fhir.example.com",
        },
        400
      )
    );

    const result = await tools.executeTool(
      "action_propose",
      { kind: "phone-call", payload: { to: "Dr. Smith", phone: "+15551234567" } },
      { "x-step-up-token": "t", "x-tenant-id": "ev-personal" }
    );

    const detail = result.detail as Record<string, unknown>;
    expect(detail).toEqual({ error: "Proposal validation failed" });
    const serialized = JSON.stringify(result);
    expect(serialized).not.toContain("000-00-9999");
    expect(serialized).not.toContain("internal-fhir.example.com");
  });

  // -- shl_generate --

  it("shl_generate without step-up token returns requires_step_up (no fetch made)", async () => {
    const result = await tools.executeTool(
      "shl_generate",
      { label: "Test Clinic" },
      {} // no step-up token
    );

    expect(result).toHaveProperty("error", "Step-up authorization required");
    expect(result).toHaveProperty("requires_step_up", true);
    expect(mockFetch).not.toHaveBeenCalled();
  });

  it("shl_generate simulation mode: SHL_SERVER_URL unset → simulated: true, no second fetch", async () => {
    const prevShl = process.env.SHL_SERVER_URL;
    delete process.env.SHL_SERVER_URL;

    const bundle = {
      resourceType: "Bundle",
      type: "collection",
      entry: [{ resource: { resourceType: "Patient" } }, { resource: { resourceType: "Observation" } }],
    };
    mockFetch.mockResolvedValueOnce(fakeResponse(bundle));

    try {
      const result = await tools.executeTool(
        "shl_generate",
        { label: "Clinic Visit", profile: "intake" },
        { "x-step-up-token": "valid-token-abc", "x-tenant-id": "tenant-xyz" }
      );

      // Only the share-bundle fetch should have been made (not SHL server)
      expect(mockFetch).toHaveBeenCalledTimes(1);
      const [url] = mockFetch.mock.calls[0];
      expect(url).toContain("$share-bundle");

      expect(result).toHaveProperty("simulated", true);
      expect(result).toHaveProperty("shlink", "shlink:/SIMULATED");
      expect(result).toHaveProperty("resource_count", 2);
      expect((result.note as string)).toContain("2 resources");
    } finally {
      if (prevShl !== undefined) process.env.SHL_SERVER_URL = prevShl;
    }
  });

  // #1312. MUTATION: go on after a refused bundle -> red.
  it("shl_generate makes no link when the engine refuses a share with no patient named", async () => {
    const prevShl = process.env.SHL_SERVER_URL;
    process.env.SHL_SERVER_URL = "http://shl.test";
    mockFetch.mockResolvedValueOnce(
      fakeResponse(
        {
          resourceType: "OperationOutcome",
          issue: [{ severity: "error", code: "multiple-matches", diagnostics: "more than one patient record" }],
        },
        400
      )
    );
    try {
      const result = await tools.executeTool(
        "shl_generate",
        { label: "Clinic Visit" },
        { "x-step-up-token": "valid-token-abc", "x-tenant-id": "tenant-xyz" }
      );
      expect(mockFetch).toHaveBeenCalledTimes(1);
      expect(result).toHaveProperty("error", "share-bundle fetch failed with status 400");
      expect(result).not.toHaveProperty("shlink");
    } finally {
      if (prevShl !== undefined) process.env.SHL_SERVER_URL = prevShl;
      else delete process.env.SHL_SERVER_URL;
    }
  });

  it("shl_generate real mode: creates shlink with correct structure, manage_link, and JWE upload", async () => {
    const prevShl = process.env.SHL_SERVER_URL;
    process.env.SHL_SERVER_URL = "http://shl.test";

    const bundle = {
      resourceType: "Bundle",
      type: "collection",
      entry: [{ resource: { resourceType: "Patient" } }],
    };
    const linkData = { id: "abc", url: "http://shl.test/shl/abc" };
    const fileData = { fileId: "f1" };

    mockFetch
      .mockResolvedValueOnce(fakeResponse(bundle))          // share-bundle
      .mockResolvedValueOnce(fakeResponse(linkData))        // POST /api/links
      .mockResolvedValueOnce(fakeResponse(fileData));       // POST /api/manage/files

    try {
      const result = await tools.executeTool(
        "shl_generate",
        { label: "Records for Winters Healthcare", expires_in_days: 14 },
        { "x-step-up-token": "valid-token-abc", "x-tenant-id": "tenant-xyz" }
      );

      expect(mockFetch).toHaveBeenCalledTimes(3);

      // Verify /api/links call had Bearer auth
      const [linksUrl, linksOpts] = mockFetch.mock.calls[1];
      expect(linksUrl).toContain("/api/links");
      expect((linksOpts.headers as Record<string, string>)["Authorization"]).toMatch(/^Bearer /);

      // Verify /api/manage/files POST body is a 5-segment JWE
      const [filesUrl, filesOpts] = mockFetch.mock.calls[2];
      expect(filesUrl).toContain("/api/manage/files");
      const jweBody = filesOpts.body as string;
      expect(jweBody.split(".").length).toBe(5);
      expect((filesOpts.headers as Record<string, string>)["Content-Type"]).toBe("application/jose");

      // Verify returned shlink parses with correct url and flag
      expect(result).not.toHaveProperty("error");
      const shlink = result.shlink as string;
      expect(typeof shlink).toBe("string");
      expect(shlink).toMatch(/^shlink:\//);

      // Parse the shlink and verify fields
      const { parseShlink } = await import("./ktc/shlink");
      const parsed = parseShlink(shlink);
      expect(parsed.url).toBe("http://shl.test/shl/abc");
      expect(parsed.flag).toBe("U");
      expect(typeof parsed.key).toBe("string");
      expect(parsed.key.length).toBeGreaterThan(0);

      // manage_link starts with base URL + /m#
      const manageLink = result.manage_link as string;
      expect(manageLink).toMatch(/^http:\/\/shl\.test\/m#/);

      // viewer_link contains the shlink
      expect(result.viewer_link as string).toContain(shlink);

      expect(result.resource_count).toBe(1);
    } finally {
      if (prevShl !== undefined) process.env.SHL_SERVER_URL = prevShl;
      else delete process.env.SHL_SERVER_URL;
    }
  });

  // -- search / fetch (ChatGPT connector compatibility) --

  it("search returns compact results shape from a mocked Bundle", async () => {
    const bundle = {
      resourceType: "Bundle",
      type: "searchset",
      total: 1,
      entry: [
        {
          resource: {
            resourceType: "Observation",
            id: "obs-1",
            code: { coding: [{ display: "Glucose" }] },
          },
        },
      ],
    };
    mockFetch.mockResolvedValueOnce(fakeResponse(bundle));

    const result = await tools.executeTool("search", { query: "Observation?code=4548-4" });

    expect(mockFetch).toHaveBeenCalledTimes(1);
    const [url] = mockFetch.mock.calls[0];
    expect(url).toContain(`${BASE}/Observation?`);
    expect(url).toContain("code=4548-4");
    expect(url).toContain("_count=20");

    expect(result).toEqual({
      results: [
        {
          id: "Observation/obs-1",
          title: "Observation: Glucose",
          url: `${BASE}/Observation/obs-1`,
        },
      ],
    });
  });

  it("search with a bare resource type (no '?') works", async () => {
    const bundle = { resourceType: "Bundle", type: "searchset", total: 0, entry: [] };
    mockFetch.mockResolvedValueOnce(fakeResponse(bundle));

    const result = await tools.executeTool("search", { query: "Patient" });

    const [url] = mockFetch.mock.calls[0];
    expect(url).toBe(`${BASE}/Patient?_count=20`);
    expect(result).toEqual({ results: [] });
  });

  it("search summarizes a Patient result using the name text", async () => {
    const bundle = {
      resourceType: "Bundle",
      type: "searchset",
      total: 1,
      entry: [
        { resource: { resourceType: "Patient", id: "pt-1", name: [{ text: "Jane Doe" }] } },
      ],
    };
    mockFetch.mockResolvedValueOnce(fakeResponse(bundle));

    const result = await tools.executeTool("search", { query: "Patient?name=jane" });

    expect(result).toEqual({
      results: [
        { id: "Patient/pt-1", title: "Patient: Jane Doe", url: `${BASE}/Patient/pt-1` },
      ],
    });
  });

  it("search clamps a caller-provided _count above MAX_RESULT_ENTRIES (50)", async () => {
    const bundle = { resourceType: "Bundle", type: "searchset", total: 0, entry: [] };
    mockFetch.mockResolvedValueOnce(fakeResponse(bundle));

    await tools.executeTool("search", { query: "Patient?_count=999" });

    const [url] = mockFetch.mock.calls[0];
    expect(url).toContain("_count=50");
  });

  it("search returns an error object when the upstream search fails", async () => {
    mockFetch.mockResolvedValueOnce(fakeResponse({}, 500));

    const result = await tools.executeTool("search", { query: "Patient" });

    expect(result).toMatchObject({
      status: 500,
      error: { resourceType: "OperationOutcome" },
    });
  });

  it("fetch returns document shape for a valid ResourceType/id", async () => {
    const patient = {
      resourceType: "Patient",
      id: "pt-1",
      name: [{ text: "Jane Doe" }],
      meta: { lastUpdated: "2026-01-01T00:00:00Z" },
    };
    mockFetch.mockResolvedValueOnce(fakeResponse(patient));

    const result = await tools.executeTool("fetch", { id: "Patient/pt-1" });

    expect(mockFetch).toHaveBeenCalledTimes(1);
    const [url] = mockFetch.mock.calls[0];
    expect(url).toBe(`${BASE}/Patient/pt-1`);

    expect(result).toEqual({
      id: "Patient/pt-1",
      title: "Patient: Jane Doe",
      text: JSON.stringify(patient),
      url: `${BASE}/Patient/pt-1`,
      metadata: { resourceType: "Patient", lastUpdated: "2026-01-01T00:00:00Z" },
    });
  });

  it("fetch falls back to code.coding[0].display, then resource id, for the title", async () => {
    const obs = { resourceType: "Observation", id: "obs-2", code: { coding: [{ display: "Hemoglobin A1c" }] } };
    mockFetch.mockResolvedValueOnce(fakeResponse(obs));

    const result = await tools.executeTool("fetch", { id: "Observation/obs-2" });
    expect((result as Record<string, unknown>).title).toBe("Observation: Hemoglobin A1c");

    mockFetch.mockResolvedValueOnce(fakeResponse({ resourceType: "Condition", id: "cond-1" }));
    const result2 = await tools.executeTool("fetch", { id: "Condition/cond-1" });
    expect((result2 as Record<string, unknown>).title).toBe("Condition: cond-1");
  });

  it("fetch with malformed id (no 'ResourceType/id' format) returns an error and makes no request", async () => {
    const result = await tools.executeTool("fetch", { id: "not-a-valid-id" });

    expect(result).toHaveProperty("error");
    expect(mockFetch).not.toHaveBeenCalled();
  });

  it("fetch propagates a 404 from the upstream read as an error object", async () => {
    mockFetch.mockResolvedValueOnce(fakeResponse({}, 404));

    const result = await tools.executeTool("fetch", { id: "Patient/nonexistent" });

    expect(result).toMatchObject({
      status: 404,
      error: { resourceType: "OperationOutcome" },
    });
  });
});

// ---------------------------------------------------------------------------
// 2b. Backend Timeout Guardrails (W0 item 5)
// ---------------------------------------------------------------------------
// Every backend fetch goes through fetchWithTimeout (15s default budget,
// 60s for the synchronous conformance probe suite, 30s for seed + curatr's
// external-terminology round trips). A timeout must surface to the model as
// a STRUCTURED result -- never as a raw AbortError or an unhandled rejection.

describe("Backend Timeout Guardrails", () => {
  const BASE = "http://localhost:5000/r6/fhir";
  const tools = createPrivilegedTools(BASE);
  let helperSpy: jest.SpyInstance;

  beforeEach(() => {
    // Spy calls through to the real helper (which uses the mocked node-fetch).
    helperSpy = jest.spyOn(fetchTimeoutModule, "fetchWithTimeout");
  });

  afterEach(() => {
    helperSpy.mockRestore();
    mockFetch.mockReset();
  });

  /** node-fetch's abort rejection, as AbortSignal.timeout() produces it. */
  function abortError(): Error {
    const e = new Error("The user aborted a request.");
    e.name = "AbortError";
    return e;
  }

  it("fhir_read: hanging backend returns the structured timeout result (no unhandled rejection)", async () => {
    mockFetch.mockRejectedValueOnce(abortError());

    const result = await tools.executeTool("fhir_read", {
      resource_type: "Patient",
      resource_id: "pt-1",
    });

    expect(result.error).toBe("backend_timeout");
    expect(result.retryable).toBe(true);
    expect(result.timeout_ms).toBe(15_000);
    expect(result.message).toContain("timed out after 15s");
    expect(result.message).toContain("cold-starting");
    expect(result.message).toContain("try once more in ~30 seconds");
  });

  it("timeout result never leaks raw AbortError text or a stack trace to the model", async () => {
    mockFetch.mockRejectedValueOnce(abortError());

    const result = await tools.executeTool("fhir_read", {
      resource_type: "Patient",
      resource_id: "pt-1",
    });

    const rendered = JSON.stringify(result);
    expect(rendered).not.toContain("AbortError");
    expect(rendered).not.toContain("aborted");
    expect(rendered).not.toContain("at ");
  });

  it("fhir_search: timeout also converts (central catch covers every tool)", async () => {
    mockFetch.mockRejectedValueOnce(abortError());

    const result = await tools.executeTool("fhir_search", { resource_type: "Observation" });

    expect(result.error).toBe("backend_timeout");
    expect(result.retryable).toBe(true);
  });

  it("non-timeout fetch failures still propagate (not misreported as timeouts)", async () => {
    const netErr = new Error("connect ECONNREFUSED 127.0.0.1:5000");
    netErr.name = "FetchError";
    mockFetch.mockRejectedValueOnce(netErr);

    await expect(
      tools.executeTool("fhir_read", { resource_type: "Patient", resource_id: "pt-1" })
    ).rejects.toThrow("ECONNREFUSED");
  });

  it("every backend fetch carries an AbortSignal (timeout actually wired)", async () => {
    mockFetch.mockResolvedValueOnce(fakeResponse({ resourceType: "Patient", id: "pt-1" }));

    await tools.executeTool("fhir_read", { resource_type: "Patient", resource_id: "pt-1" });

    const [, opts] = mockFetch.mock.calls[0];
    expect(opts.signal).toBeInstanceOf(AbortSignal);
  });

  it("fhir_read uses the default 15s budget (no per-call override)", async () => {
    mockFetch.mockResolvedValueOnce(fakeResponse({ resourceType: "Patient", id: "pt-1" }));

    await tools.executeTool("fhir_read", { resource_type: "Patient", resource_id: "pt-1" });

    expect(helperSpy).toHaveBeenCalledTimes(1);
    expect(helperSpy.mock.calls[0][2]).toBeUndefined(); // defaults to DEFAULT_TIMEOUT_MS
  });

  it("guardrail_conformance uses the 60s budget (synchronous probe suite)", async () => {
    mockFetch.mockResolvedValueOnce(fakeResponse({ grade: "A" }));

    await tools.executeTool("guardrail_conformance", {});

    expect(helperSpy).toHaveBeenCalledWith(
      expect.stringContaining("$conformance"),
      expect.anything(),
      60_000
    );
  });

  it("fhir_seed uses a 30s budget (bulk insert + per-resource audit commits)", async () => {
    mockFetch.mockResolvedValueOnce(fakeResponse({ created: [] }));

    await tools.executeTool("fhir_seed", {});

    expect(helperSpy).toHaveBeenCalledWith(
      expect.stringContaining("/internal/seed"),
      expect.anything(),
      30_000
    );
  });

  it("curatr_evaluate uses a 30s budget (stacked external terminology calls)", async () => {
    mockFetch.mockResolvedValueOnce(fakeResponse({ issue_count: 0, overall_quality: "good" }));

    await tools.executeTool("curatr_evaluate", {
      resource_type: "Condition",
      resource_id: "c-1",
    });

    expect(helperSpy).toHaveBeenCalledWith(
      expect.stringContaining("$curatr-evaluate"),
      expect.anything(),
      30_000
    );
  });

  it("curatr_apply_fix proposes a curatr-fix action pinned to the version it was given, and changes nothing", async () => {
    mockFetch.mockResolvedValueOnce(fakeResponse({ id: "act-9", status: "proposed" }, 201));

    const result = await tools.executeTool(
      "curatr_apply_fix",
      {
        resource_type: "Condition",
        resource_id: "c-1",
        fixes: [{ field_path: "Condition.clinicalStatus.coding[0].code", new_value: "resolved" }],
        patient_intent: "it cleared up",
        record_version: 3,
        reason: "Mark this condition as resolved.",
      },
      { "x-step-up-token": "tok-1" }
    );

    expect(mockFetch).toHaveBeenCalledTimes(1);
    const [url, opts] = mockFetch.mock.calls[0];
    expect(url).toContain("/r6/actions/propose");
    expect(url).not.toContain("$curatr-apply-fix");
    const sent = JSON.parse(opts.body);
    expect(sent.kind).toBe("curatr-fix");
    expect(sent.payload.to).toBe("Condition/c-1");
    expect(sent.payload.body).toBe("Mark this condition as resolved.");
    expect(sent.payload.curatr_fix).toEqual({
      resource_type: "Condition",
      resource_id: "c-1",
      record_version: 3,
      fixes: [{ field_path: "Condition.clinicalStatus.coding[0].code", new_value: "resolved" }],
      patient_intent: "it cleared up",
    });
    const summary = result._mcp_summary as Record<string, unknown>;
    expect(summary.changed).toBe(false);
    expect(summary.proposed).toBe(true);
    expect(summary.action_id).toBe("act-9");
    expect(summary.record_version_source).toBe("caller");
    expect(JSON.stringify(result)).not.toMatch(/applied|provenance_created|patient_rights/);
  });

  it("curatr_apply_fix reads meta.versionId itself when the caller did not pin one", async () => {
    mockFetch
      .mockResolvedValueOnce(fakeResponse({ resourceType: "Condition", id: "c-1", meta: { versionId: "7" } }))
      .mockResolvedValueOnce(fakeResponse({ id: "act-10", status: "proposed" }, 201));

    const result = await tools.executeTool(
      "curatr_apply_fix",
      {
        resource_type: "Condition",
        resource_id: "c-1",
        fixes: [{ field_path: "Condition.clinicalStatus.coding[0].code", new_value: "resolved" }],
        patient_intent: "it cleared up",
      },
      { "x-step-up-token": "tok-1" }
    );

    expect(mockFetch).toHaveBeenCalledTimes(2);
    expect(mockFetch.mock.calls[0][0]).toContain("/Condition/c-1");
    expect(mockFetch.mock.calls[0][1].method).toBe("GET");
    const sent = JSON.parse(mockFetch.mock.calls[1][1].body);
    expect(sent.payload.curatr_fix.record_version).toBe(7);
    expect((result._mcp_summary as Record<string, unknown>).record_version_source).toBe("read now");
  });

  it("curatr_apply_fix refuses to propose against a record it cannot version", async () => {
    mockFetch.mockResolvedValueOnce(fakeResponse({ resourceType: "Condition", id: "c-1" }));

    const result = await tools.executeTool(
      "curatr_apply_fix",
      {
        resource_type: "Condition",
        resource_id: "c-1",
        fixes: [{ field_path: "Condition.clinicalStatus.coding[0].code", new_value: "resolved" }],
        patient_intent: "it cleared up",
      },
      { "x-step-up-token": "tok-1" }
    );

    expect(mockFetch).toHaveBeenCalledTimes(1);
    expect(result.error).toMatch(/meta.versionId/);
  });
});

// ---------------------------------------------------------------------------
// 3. Express App Tests (supertest)
// ---------------------------------------------------------------------------

describe("Express App Tests", () => {
  afterEach(() => {
    mockFetch.mockReset();
    jest.restoreAllMocks();
  });

  // -- Health endpoint --

  describe("GET /health", () => {
    it("returns healthy status with the package version", async () => {
      const res = await request(loopback).get("/health");
      expect(res.status).toBe(200);
      expect(res.body.status).toBe("healthy");
      expect(res.body.version).toBe(require("../package.json").version);
      expect(res.body.service).toBe("healthclaw-guardrails");
      expect(res.body.transports).toEqual(
        expect.arrayContaining(["streamable-http", "sse", "http-bridge"])
      );
      expect(res.body.timestamp).toBeDefined();
    });

    it("reports active session counts", async () => {
      const res = await request(loopback).get("/health").expect(200);
      expect(res.body.activeSessions).toBeDefined();
      expect(typeof res.body.activeSessions.streamableHttp).toBe("number");
      expect(typeof res.body.activeSessions.sse).toBe("number");
    });

    it("reports CORS mode", async () => {
      const res = await request(loopback).get("/health").expect(200);
      expect(res.body.cors).toBeDefined();
      expect(res.body.cors.mode).toBeDefined();
    });
  });

  // -- Streamable HTTP /mcp --

  describe("POST /mcp", () => {
    it("initialize returns session ID in Mcp-Session-Id header", async () => {
      const res = await request(loopback)
        .post("/mcp")
        .send({
          jsonrpc: "2.0",
          id: 1,
          method: "initialize",
          params: { protocolVersion: "2024-11-05" },
        });

      expect(res.status).toBe(200);
      expect(res.body.jsonrpc).toBe("2.0");
      expect(res.body.id).toBe(1);
      expect(res.body.result).toBeDefined();
      expect(res.body.result.serverInfo.name).toBe("healthclaw-guardrails");
      expect(res.body.result.serverInfo.version).toBe(require("../package.json").version);
      expect(res.body.result.protocolVersion).toBe("2024-11-05");
      expect(res.body.result.capabilities).toHaveProperty("tools");

      const sessionId = res.headers["mcp-session-id"];
      expect(sessionId).toBeDefined();
      expect(typeof sessionId).toBe("string");
      expect(sessionId.length).toBeGreaterThan(0);
    });

    it("tools/list omits network-ineligible token-mint and seed tools", async () => {
      const res = await request(loopback)
        .post("/mcp")
        .send({ jsonrpc: "2.0", id: 2, method: "tools/list" });

      expect(res.status).toBe(200);
      expect(res.body.result).toBeDefined();
      expect(res.body.result.tools).toHaveLength(26);

      const names = new Set<string>(
        res.body.result.tools.map((t: { name: string }) => t.name)
      );
      expect(names).toEqual(EXPECTED_NETWORK_TOOL_NAME_SET);
    });

    it.each(["fhir_get_token", "fhir_seed", "shl_generate"])(
      "does not execute %s over Streamable HTTP",
      async (toolName) => {
        const initRes = await request(loopback)
          .post("/mcp")
          .send({ jsonrpc: "2.0", id: 1, method: "initialize", params: {} });

        const res = await request(loopback)
          .post("/mcp")
          .set("Mcp-Session-Id", initRes.headers["mcp-session-id"])
          .send({
            jsonrpc: "2.0",
            id: 2,
            method: "tools/call",
            params: { name: toolName, arguments: { tenant_id: "private-tenant" } },
          });

        expect(res.status).toBe(200);
        const result = JSON.parse(res.body.result.content[0].text);
        expect(result.error).toContain("not available");
        expect(mockFetch).not.toHaveBeenCalled();
      }
    );

    it("tools/call without session returns 400", async () => {
      const res = await request(loopback)
        .post("/mcp")
        .send({
          jsonrpc: "2.0",
          id: 3,
          method: "tools/call",
          params: {
            name: "fhir_read",
            arguments: { resource_type: "Patient", resource_id: "pt-1" },
          },
        });

      expect(res.status).toBe(400);
      expect(res.body.error).toBeDefined();
      expect(res.body.error.message).toContain("session");
    });

    it("tools/call with valid session executes the tool", async () => {
      // Step 1: initialize to get session ID
      const initRes = await request(loopback)
        .post("/mcp")
        .send({
          jsonrpc: "2.0",
          id: 1,
          method: "initialize",
          params: { protocolVersion: "2024-11-05" },
        });
      const sessionId = initRes.headers["mcp-session-id"];

      // Step 2: call a tool with the session
      const fhirPatient = { resourceType: "Patient", id: "pt-1" };
      mockFetch.mockResolvedValueOnce(fakeResponse(fhirPatient));

      const res = await request(loopback)
        .post("/mcp")
        .set("Mcp-Session-Id", sessionId)
        .send({
          jsonrpc: "2.0",
          id: 4,
          method: "tools/call",
          params: {
            name: "fhir_read",
            arguments: { resource_type: "Patient", resource_id: "pt-1" },
          },
        });

      expect(res.status).toBe(200);
      expect(res.body.result).toBeDefined();
      expect(res.body.result.content).toHaveLength(1);
      expect(res.body.result.content[0].type).toBe("text");
      const parsed = JSON.parse(res.body.result.content[0].text);
      expect(parsed.resourceType).toBe("Patient");
    });

    it("invalid JSON-RPC (no jsonrpc field) returns 400", async () => {
      const res = await request(loopback)
        .post("/mcp")
        .send({ not: "jsonrpc" });

      expect(res.status).toBe(400);
      expect(res.body.error).toBeDefined();
      expect(res.body.error.message).toContain("Invalid JSON-RPC");
    });

    it("unknown method returns JSON-RPC method-not-found error", async () => {
      const res = await request(loopback)
        .post("/mcp")
        .send({ jsonrpc: "2.0", id: 10, method: "unknown/method" });

      // JSON-RPC errors use HTTP 200 with error in body
      expect(res.status).toBe(200);
      expect(res.body.error).toBeDefined();
      expect(res.body.error.code).toBe(-32601);
      expect(res.body.error.message).toContain("Method not found");
    });

    it("notifications/initialized returns 204", async () => {
      const res = await request(loopback)
        .post("/mcp")
        .send({ jsonrpc: "2.0", method: "notifications/initialized" });

      expect(res.status).toBe(204);
    });
  });

  // -- DELETE /mcp (session cleanup) --

  describe("DELETE /mcp", () => {
    it("cleans up session and returns 204", async () => {
      // Create a session first
      const initRes = await request(loopback)
        .post("/mcp")
        .send({
          jsonrpc: "2.0",
          id: 1,
          method: "initialize",
          params: { protocolVersion: "2024-11-05" },
        });
      const sessionId = initRes.headers["mcp-session-id"];
      expect(sessionId).toBeDefined();

      // Delete the session
      const deleteRes = await request(loopback)
        .delete("/mcp")
        .set("Mcp-Session-Id", sessionId);
      expect(deleteRes.status).toBe(204);

      // Verify the session is gone: tools/call should fail with 400
      const callRes = await request(loopback)
        .post("/mcp")
        .set("Mcp-Session-Id", sessionId)
        .send({
          jsonrpc: "2.0",
          id: 5,
          method: "tools/call",
          params: {
            name: "fhir_read",
            arguments: { resource_type: "Patient", resource_id: "pt-1" },
          },
        });
      // 400 -> 404: an ended session is recoverable, and 404 is the status
      // that makes the client re-initialise instead of giving up.
      expect(callRes.status).toBe(404);
      expect(callRes.body.error.message).toContain("session");
    });
  });

  // -- SSE transport --

  describe("GET /sse", () => {
    it("starts SSE connection with text/event-stream content type", async () => {
      await new Promise<void>((resolve, reject) => {
        const server = http.createServer(app);
        let req: http.ClientRequest | undefined;
        let finished = false;

        const finish = (error?: Error) => {
          if (finished) return;
          finished = true;
          req?.destroy();
          server.close((closeError) => {
            if (error) {
              reject(error);
            } else if (closeError) {
              reject(closeError);
            } else {
              resolve();
            }
          });
        };

        server.listen(0, "127.0.0.1", () => {
          const address = server.address();
          if (!address || typeof address === "string") {
            finish(new Error("Expected test server to listen on a TCP port"));
            return;
          }

          req = http.get(
            { hostname: "127.0.0.1", port: address.port, path: "/sse" },
            (res) => {
              try {
                expect(res.statusCode).toBe(200);
                expect(res.headers["content-type"]).toContain("text/event-stream");
                res.destroy();
                finish();
              } catch (error) {
                res.destroy();
                finish(error as Error);
              }
            }
          );
          req.on("error", (error) => finish(error));
        });
        server.on("error", (error) => finish(error));
      });
    });
  });

  // -- CORS preflight --

  describe("CORS", () => {
    it("OPTIONS /mcp returns 204 for preflight", async () => {
      const res = await request(loopback).options("/mcp");
      expect(res.status).toBe(204);
    });
  });

  // -- Legacy HTTP Bridge /mcp/rpc --

  describe("POST /mcp/rpc", () => {
    it("tools/list omits network-ineligible token-mint and seed tools", async () => {
      const res = await request(loopback)
        .post("/mcp/rpc")
        .send({ jsonrpc: "2.0", id: 1, method: "tools/list" });

      expect(res.status).toBe(200);
      expect(res.body.result.tools).toHaveLength(26);
    });

    it.each(["fhir_get_token", "fhir_seed", "shl_generate"])(
      "does not execute %s over the HTTP bridge",
      async (toolName) => {
        const res = await request(loopback)
          .post("/mcp/rpc")
          .send({
            jsonrpc: "2.0",
            id: 1,
            method: "tools/call",
            params: { name: toolName, arguments: { tenant_id: "private-tenant" } },
          });

        expect(res.status).toBe(200);
        expect(res.body.result.error).toContain("not available");
        expect(mockFetch).not.toHaveBeenCalled();
      }
    );

    it("tools/call executes the tool and returns result directly (not wrapped)", async () => {
      const fhirPatient = { resourceType: "Patient", id: "pt-1" };
      mockFetch.mockResolvedValueOnce(fakeResponse(fhirPatient));

      const res = await request(loopback)
        .post("/mcp/rpc")
        .send({
          jsonrpc: "2.0",
          id: 1,
          method: "tools/call",
          params: {
            name: "fhir_read",
            arguments: { resource_type: "Patient", resource_id: "pt-1" },
          },
        });

      expect(res.status).toBe(200);
      expect(res.body.result.resourceType).toBe("Patient");
    });

    it("invalid JSON-RPC returns 400", async () => {
      const res = await request(loopback)
        .post("/mcp/rpc")
        .send({ jsonrpc: "1.0", method: "" });

      expect(res.status).toBe(400);
      expect(res.body.error.code).toBe(-32600);
    });

    it("unknown RPC method returns method-not-found error", async () => {
      const res = await request(loopback)
        .post("/mcp/rpc")
        .send({ jsonrpc: "2.0", id: 99, method: "nonexistent" });

      expect(res.body.error.code).toBe(-32601);
      expect(res.body.error.message).toContain("Method not found");
    });
  });

  describe("in-memory lifecycle cleanup", () => {
    const SESSION_TTL_MS = 30 * 60 * 1000;
    const runtime = indexModule as unknown as {
      cleanupExpiredRuntimeStateForTests: (now: number) => void;
      resetRateLimitForTests: () => void;
      getRuntimeStateForTests: () => {
        streamableSessions: number;
        rateLimitBuckets: number;
      };
    };

    it("evicts a Streamable HTTP session after its inactivity TTL", async () => {
      const now = Date.now();
      const initRes = await request(loopback)
        .post("/mcp")
        .send({ jsonrpc: "2.0", id: 1, method: "initialize", params: {} });

      runtime.cleanupExpiredRuntimeStateForTests(now + SESSION_TTL_MS + 10_000);

      const callRes = await request(loopback)
        .post("/mcp")
        .set("Mcp-Session-Id", initRes.headers["mcp-session-id"])
        .send({
          jsonrpc: "2.0",
          id: 2,
          method: "tools/call",
          params: {
            name: "fhir_read",
            arguments: { resource_type: "Patient", resource_id: "pt-1" },
          },
        });

      // Was toBe(400). Changed by the fix for the expired-session report:
      // an evicted session is the case the client CAN recover from, and 404
      // is the status that tells it to. 400 was what left a clinician's
      // conversation dead mid-question. See src/session-recovery.test.ts.
      expect(callRes.status).toBe(404);
      expect(callRes.body.error.message).toContain("session");
    });

    it("refreshes lastActivity when an existing session is used", async () => {
      const createdAt = 10_000;
      const clock = jest.spyOn(Date, "now").mockReturnValue(createdAt);
      const initRes = await request(loopback)
        .post("/mcp")
        .send({ jsonrpc: "2.0", id: 1, method: "initialize", params: {} });
      const sessionId = initRes.headers["mcp-session-id"];
      const arguments_ = { resource_type: "Patient", resource_id: "pt-1" };
      mockFetch.mockResolvedValue(fakeResponse({ resourceType: "Patient", id: "pt-1" }));

      clock.mockReturnValue(createdAt + SESSION_TTL_MS - 1_000);
      await request(loopback)
        .post("/mcp")
        .set("Mcp-Session-Id", sessionId)
        .send({
          jsonrpc: "2.0",
          id: 2,
          method: "tools/call",
          params: { name: "fhir_read", arguments: arguments_ },
        })
        .expect(200);

      const afterOriginalExpiry = createdAt + SESSION_TTL_MS + 1;
      clock.mockReturnValue(afterOriginalExpiry);
      runtime.cleanupExpiredRuntimeStateForTests(afterOriginalExpiry);
      await request(loopback)
        .post("/mcp")
        .set("Mcp-Session-Id", sessionId)
        .send({
          jsonrpc: "2.0",
          id: 3,
          method: "tools/call",
          params: { name: "fhir_read", arguments: arguments_ },
        })
        .expect(200);

      const afterRefreshedExpiry = afterOriginalExpiry + SESSION_TTL_MS + 1;
      clock.mockReturnValue(afterRefreshedExpiry);
      runtime.cleanupExpiredRuntimeStateForTests(afterRefreshedExpiry);
      const expiredRes = await request(loopback)
        .post("/mcp")
        .set("Mcp-Session-Id", sessionId)
        .send({
          jsonrpc: "2.0",
          id: 4,
          method: "tools/call",
          params: { name: "fhir_read", arguments: arguments_ },
        });

      // 400 -> 404: an ended session is recoverable, and 404 is the status
      // that makes the client re-initialise instead of giving up.
      expect(expiredRes.status).toBe(404);
      clock.mockRestore();
    });

    it("removes expired rate-limit buckets", async () => {
      // /health is outside the limiter, so a transport request makes the bucket.
      runtime.resetRateLimitForTests();
      await request(loopback).get("/mcp");
      expect(runtime.getRuntimeStateForTests().rateLimitBuckets).toBeGreaterThan(0);

      runtime.cleanupExpiredRuntimeStateForTests(Date.now() + 60_001);

      expect(runtime.getRuntimeStateForTests().rateLimitBuckets).toBe(0);
    });
  });

  describe("MCP transport authentication", () => {
    const originalToken = process.env.MCP_AUTH_TOKEN;

    afterEach(() => {
      if (originalToken === undefined) delete process.env.MCP_AUTH_TOKEN;
      else process.env.MCP_AUTH_TOKEN = originalToken;
      delete process.env.MCP_PUBLIC_DEMO;
      delete process.env.MCP_DEMO_TENANT;
    });

    it.each([
      ["post", "/mcp"],
      ["post", "/mcp/rpc"],
      ["get", "/mcp"],
      ["delete", "/mcp"],
      ["get", "/sse"],
      ["post", "/messages?sessionId=missing"],
    ] as const)("requires the configured Bearer token for %s %s", async (method, path) => {
      process.env.MCP_AUTH_TOKEN = "mcp-test-secret";

      const unauthenticated = await request(loopback)[method](path).send({
        jsonrpc: "2.0",
        id: 1,
        method: "tools/list",
      });
      expect(unauthenticated.status).toBe(401);
      expect(unauthenticated.headers["www-authenticate"]).toBe("Bearer");

      const wrongToken = await request(loopback)[method](path)
        .set("Authorization", "Bearer wrong-secret")
        .send({ jsonrpc: "2.0", id: 1, method: "tools/list" });
      expect(wrongToken.status).toBe(401);
    });

    it.each([
      ["post", "/MCP"],
      ["post", "/MCP/RPC"],
      ["post", "/MESSAGES?sessionId=missing"],
    ] as const)("cannot bypass authentication with uppercase %s %s", async (method, path) => {
      process.env.MCP_AUTH_TOKEN = "mcp-test-secret";

      const res = await request(loopback)[method](path).send({
        jsonrpc: "2.0",
        id: 1,
        method: "tools/list",
      });

      expect(res.status).toBe(401);
      expect(res.headers["www-authenticate"]).toBe("Bearer");
    });

    it("cannot bypass SSE authentication with uppercase GET /SSE", async () => {
      process.env.MCP_AUTH_TOKEN = "mcp-test-secret";

      await expect(getStreamingStatus("/SSE")).resolves.toBe(401);
    });

    it("accepts the configured Bearer token and leaves health public", async () => {
      process.env.MCP_AUTH_TOKEN = "mcp-test-secret";

      await request(loopback).get("/health").expect(200);
      const res = await request(loopback)
        .post("/mcp")
        .set("Authorization", "Bearer mcp-test-secret")
        .send({ jsonrpc: "2.0", id: 1, method: "tools/list" });

      expect(res.status).toBe(200);
      expect(res.body.result.tools).toHaveLength(26);
    });

    it("does not forward the MCP transport credential to the FHIR backend", async () => {
      process.env.MCP_AUTH_TOKEN = "mcp-test-secret";
      const initRes = await request(loopback)
        .post("/mcp")
        .set("Authorization", "Bearer mcp-test-secret")
        .send({ jsonrpc: "2.0", id: 1, method: "initialize", params: {} });
      mockFetch.mockResolvedValueOnce(
        fakeResponse({ resourceType: "Patient", id: "pt-1" })
      );

      await request(loopback)
        .post("/mcp")
        .set("Authorization", "Bearer mcp-test-secret")
        .set("Mcp-Session-Id", initRes.headers["mcp-session-id"])
        .send({
          jsonrpc: "2.0",
          id: 2,
          method: "tools/call",
          params: {
            name: "fhir_read",
            arguments: { resource_type: "Patient", resource_id: "pt-1" },
          },
        })
        .expect(200);

      expect(mockFetch.mock.calls[0][1].headers.Authorization).toBeUndefined();
    });

    it("rejects production startup without MCP_AUTH_TOKEN", () => {
      const assertMCPAuthConfigured = (
        indexModule as unknown as {
          assertMCPAuthConfigured: (env: NodeJS.ProcessEnv) => void;
        }
      ).assertMCPAuthConfigured;

      expect(() => assertMCPAuthConfigured({ NODE_ENV: "production" })).toThrow(
        "MCP_AUTH_TOKEN"
      );
      expect(() => assertMCPAuthConfigured({ NODE_ENV: "development" })).not.toThrow();
      expect(() =>
        assertMCPAuthConfigured({ NODE_ENV: "production", MCP_AUTH_TOKEN: "configured" })
      ).not.toThrow();
    });

    // --- Public demo mode (MCP_PUBLIC_DEMO): open, but demo-tenant-only ---

    it("allows production startup without a token when MCP_PUBLIC_DEMO is set", () => {
      const assertMCPAuthConfigured = (
        indexModule as unknown as {
          assertMCPAuthConfigured: (env: NodeJS.ProcessEnv) => void;
        }
      ).assertMCPAuthConfigured;

      expect(() =>
        assertMCPAuthConfigured({ NODE_ENV: "production", MCP_PUBLIC_DEMO: "true" })
      ).not.toThrow();
      // Guard still fires when neither a token nor demo mode is configured.
      expect(() => assertMCPAuthConfigured({ NODE_ENV: "production" })).toThrow(
        "MCP_AUTH_TOKEN"
      );
    });

    it("serves MCP unauthenticated in public demo mode", async () => {
      delete process.env.MCP_AUTH_TOKEN;
      process.env.MCP_PUBLIC_DEMO = "true";

      const res = await request(loopback)
        .post("/mcp/rpc")
        .send({ jsonrpc: "2.0", id: 1, method: "tools/list" });

      expect(res.status).toBe(200);
      expect(res.body.result.tools.length).toBeGreaterThan(0);
      const names = res.body.result.tools.map((t: { name: string }) => t.name);
      expect(names).not.toContain("shl_generate");
    });

    it("pins the synthetic demo tenant and drops a client-supplied tenant in demo mode", async () => {
      delete process.env.MCP_AUTH_TOKEN;
      process.env.MCP_PUBLIC_DEMO = "true";
      mockFetch.mockResolvedValueOnce(
        fakeResponse({ resourceType: "Patient", id: "pt-1" })
      );

      await request(loopback)
        .post("/mcp/rpc")
        .set("X-Tenant-Id", "attacker-real-tenant")
        .send({
          jsonrpc: "2.0",
          id: 1,
          method: "tools/call",
          params: {
            name: "fhir_read",
            arguments: { resource_type: "Patient", resource_id: "pt-1" },
          },
        })
        .expect(200);

      // An open caller can never steer the backend at a real tenant: the
      // request is forwarded as the pinned demo tenant, the attacker's is gone.
      const serialized = JSON.stringify(mockFetch.mock.calls);
      expect(serialized).toContain("desktop-demo");
      expect(serialized).not.toContain("attacker-real-tenant");
    });
  });
});

describe("internalMintSecret: a whitespace-only secret (SEC941-F2)", () => {
  it("sends no credential and says so, by name only", () => {
    const prev = process.env.INTERNAL_TOKEN_MINT_SECRET;
    process.env.INTERNAL_TOKEN_MINT_SECRET = " \t\n";
    const warn = jest.spyOn(console, "warn").mockImplementation(() => {});
    try {
      jest.isolateModules(() => {
        // eslint-disable-next-line @typescript-eslint/no-var-requires
        const fresh = require("./tools") as typeof import("./tools");
        expect(fresh.internalMintSecret()).toBe("");
      });
      const warned = warn.mock.calls.map((c) => c.join(" ")).join("\n");
      expect(warned).toContain("INTERNAL_TOKEN_MINT_SECRET contains only whitespace");
      expect(warned).not.toContain("trimmed before use");
    } finally {
      warn.mockRestore();
      if (prev === undefined) delete process.env.INTERNAL_TOKEN_MINT_SECRET;
      else process.env.INTERNAL_TOKEN_MINT_SECRET = prev;
    }
  });
});
