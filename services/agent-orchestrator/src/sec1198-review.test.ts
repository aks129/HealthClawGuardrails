/**
 * Security review of #1198: pins for the two guards the PR left untested.
 *
 * 1. The tenant-argument strip in executeAsGrant. None of the five listed
 *    handlers reads a tenant argument, so removing the strip changes no
 *    engine call and every existing test stays green. This pins the strip
 *    itself: no tenant-named key reaches a listed tool's handler.
 *    MUTATION: drop the `.filter(([key]) => !TENANT_ARGUMENT.test(key))` in
 *    executeAsGrant and the first test goes red.
 *
 * 2. The path-guard rows that now stop at the list on the grant path. The
 *    same tools are still reachable with the static token, so the rows are
 *    kept there. MUTATION: make assertEngineUrl a no-op and they go red.
 */
jest.mock("node-fetch", () => jest.fn());
import fetch from "node-fetch";
import { FHIRTools, OAUTH_READ_TOOL_NAMES, resetGrantReadTokenCacheForTests } from "./tools";

const mockFetch = fetch as unknown as jest.Mock;
const BASE = "http://engine.sec1198.test/r6/fhir";
const TENANT = "grant-tenant";

function respond(status: number, body: unknown) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
    text: async () => JSON.stringify(body),
    headers: { get: () => null },
  };
}

function grantHeaders(): Record<string, string> {
  return {
    "x-tenant-id": TENANT,
    "x-oauth-grant": JSON.stringify({ tenantId: TENANT, tokenHash: "h-sec1198", expiresAtMs: Date.now() + 600_000 }),
  };
}

const VALID: Record<string, Record<string, unknown>> = {
  care_gaps: { subject: "Patient/p-1" },
  fetch: { id: "Patient/p-1" },
  fhir_read: { resource_type: "Patient", resource_id: "p-1" },
  fhir_search: { resource_type: "Observation" },
  search: { query: "Observation" },
};

const TENANT_KEYS = {
  tenant_id: "victim",
  tenantId: "victim",
  TENANT: "victim",
  _tenantId: "victim",
  x_tenant_id: "victim",
  tenant_ids: ["victim"],
};

const saved = process.env.INTERNAL_TOKEN_MINT_SECRET;
beforeEach(() => {
  process.env.INTERNAL_TOKEN_MINT_SECRET = "mint-secret";
  resetGrantReadTokenCacheForTests();
  mockFetch.mockReset();
  mockFetch.mockImplementation(async (url: string) => {
    if (url.endsWith("/internal/step-up-token")) return respond(200, { token: "read-tok", scope: "read" });
    return respond(200, { resourceType: "Bundle", type: "searchset", entry: [] });
  });
});
afterAll(() => {
  if (saved === undefined) delete process.env.INTERNAL_TOKEN_MINT_SECRET;
  else process.env.INTERNAL_TOKEN_MINT_SECRET = saved;
});

describe("grant path: the tenant-argument strip", () => {
  test("the listed set is the five this review covered", () => {
    expect([...OAUTH_READ_TOOL_NAMES].sort()).toEqual(Object.keys(VALID).sort());
  });

  test.each(Object.keys(VALID))("%s handler never receives a tenant-named argument", async (name) => {
    const tools = new FHIRTools(BASE);
    const registry = (tools as unknown as { registry: Map<string, { handler: unknown }> }).registry;
    const seen: Array<Record<string, unknown>> = [];
    registry.get(name)!.handler = async (ctx: { input: Record<string, unknown>; tenantId: string }) => {
      seen.push({ ...ctx.input });
      expect(ctx.tenantId).toBe(TENANT);
      return { ok: true };
    };
    const result = await tools.executeTool(name, { ...VALID[name], ...TENANT_KEYS }, grantHeaders());
    expect(result).toEqual({ ok: true });
    expect(seen).toHaveLength(1);
    expect(Object.keys(seen[0]).filter((k) => /tenant/i.test(k))).toEqual([]);
    expect(JSON.stringify(seen[0])).not.toContain("victim");
  });
});

describe("static path: path-guard rows the grant path no longer reaches", () => {
  test.each([
    ["fhir_compiled_truth", { resource_type: "..", resource_id: "actions" }],
    ["fhir_compiled_truth", { resource_type: "$conformance", resource_id: "x" }],
    ["questionnaire_populate", { questionnaire_id: "..", subject_reference: "Patient/p" }],
    ["questionnaire_populate", { questionnaire_id: "$x", subject_reference: "Patient/p" }],
    ["fhir_validate", { resource: { resourceType: ".." } }],
    ["fhir_validate", { resource: { resourceType: "Patient/../.." } }],
    ["context_get", { context_id: "../../actions" }],
  ])("%s %j is refused before any engine call", async (name, args) => {
    const tools = new FHIRTools(BASE);
    const result = await tools.executeTool(name, args, { "x-tenant-id": "static-tenant" });
    expect(result.error).toBe("invalid_request_path");
    expect(mockFetch).not.toHaveBeenCalled();
  });
});
