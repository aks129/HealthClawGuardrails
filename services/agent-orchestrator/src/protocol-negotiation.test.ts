/**
 * Protocol version negotiation, MCP-Protocol-Version, ping and notifications
 * on the Streamable HTTP endpoint (/mcp).
 *
 * The rest of the suite initializes at 2024-11-05 and stays the floor
 * regression. This file covers the newer revisions: each supported version
 * is echoed, an unknown one gets the newest, the version header is checked
 * on every request after initialize, ping answers with or without a
 * session, any notification is accepted without a body, and the official
 * SDK client (which offers 2025-11-25) completes a list and a call.
 */

// Mock node-fetch before importing anything that uses it (tools.ts reaches
// the FHIR backend through it). The SDK client uses the global fetch, so it
// still talks to the real loopback listener below.
jest.mock("node-fetch", () => jest.fn());
import fetch from "node-fetch";
const mockFetch = fetch as unknown as jest.Mock;

import http from "http";
import request from "supertest";
import { Client } from "@modelcontextprotocol/sdk/client/index.js";
import { StreamableHTTPClientTransport } from "@modelcontextprotocol/sdk/client/streamableHttp.js";
import { SSEClientTransport } from "@modelcontextprotocol/sdk/client/sse.js";
import { EmptyResultSchema } from "@modelcontextprotocol/sdk/types.js";
import { app, closeMCPServerForTests } from "./index";

const SUPPORTED = ["2025-11-25", "2025-06-18", "2024-11-05"];
const NEWEST = "2025-11-25";

// supertest's request(app) binds [::]:0 and then dials 127.0.0.1:<port>; a
// 127.0.0.1 listener another process holds on that port answers instead of
// this app. One server, bound to the address supertest dials.
let loopback: http.Server;
let port: number;
beforeAll(async () => {
  loopback = http.createServer(app);
  await new Promise<void>((resolve) => loopback.listen(0, "127.0.0.1", resolve));
  port = (loopback.address() as { port: number }).port;
});
afterAll(async () => {
  closeMCPServerForTests();
  await new Promise<void>((resolve) => loopback.close(() => resolve()));
});

beforeEach(() => {
  mockFetch.mockReset();
  mockFetch.mockResolvedValue({
    ok: true,
    status: 200,
    json: jest.fn().mockResolvedValue({ resourceType: "Bundle", type: "searchset", total: 0, entry: [] }),
    text: jest.fn().mockResolvedValue(
      JSON.stringify({ resourceType: "Bundle", type: "searchset", total: 0, entry: [] })
    ),
    headers: { get: () => "application/fhir+json" },
  });
});

function initialize(protocolVersion: string) {
  return request(loopback)
    .post("/mcp")
    .send({
      jsonrpc: "2.0",
      id: 1,
      method: "initialize",
      params: { protocolVersion, capabilities: {}, clientInfo: { name: "t", version: "1" } },
    });
}

function post(body: Record<string, unknown>, headers: Record<string, string> = {}) {
  const req = request(loopback).post("/mcp");
  for (const [k, v] of Object.entries(headers)) req.set(k, v);
  return req.send(body);
}

describe("version negotiation", () => {
  it.each(SUPPORTED)("echoes the supported version %s", async (version) => {
    // MUTATION: shrink the list back to ["2024-11-05"] -> the newer rows go red.
    const res = await initialize(version);
    expect(res.status).toBe(200);
    expect(res.body.result.protocolVersion).toBe(version);
  });

  it("answers an unknown offered version with the newest it supports", async () => {
    const res = await initialize("2099-01-01");
    expect(res.status).toBe(200);
    expect(res.body.result.protocolVersion).toBe(NEWEST);
  });

  it("does not claim 2025-03-26, which requires batches /mcp refuses", async () => {
    const res = await initialize("2025-03-26");
    expect(res.body.result.protocolVersion).not.toBe("2025-03-26");
  });

  it("advertises no logging capability (nothing answers logging/setLevel)", async () => {
    const res = await initialize(NEWEST);
    expect(res.body.result.capabilities).not.toHaveProperty("logging");
    expect(res.body.result.capabilities).toHaveProperty("tools");
  });
});

describe("/health", () => {
  it("reports the newest supported version and the whole list", async () => {
    // MUTATION: shrink the list back to ["2024-11-05"] -> red.
    const res = await request(loopback).get("/health");
    expect(res.status).toBe(200);
    expect(res.body.protocolVersion).toBe(NEWEST);
    expect(res.body.supportedProtocolVersions).toEqual(SUPPORTED);
  });
});

describe("logging/setLevel on the SSE transport", () => {
  // The SDK Server answers logging/setLevel only when the logging capability
  // is declared. It was, though nothing read the level; it no longer is.
  // MUTATION: put `logging: {}` back in SHARP_CAPABILITIES -> red (the SDK
  // then accepts the call).
  it("is method-not-found, and the same session still answers ping", async () => {
    const client = new Client({ name: "sse-logging-test", version: "1.0.0" });
    const transport = new SSEClientTransport(new URL(`http://127.0.0.1:${port}/sse`));
    try {
      await client.connect(transport);
      expect(client.getServerCapabilities()).not.toHaveProperty("logging");
      await expect(
        client.request({ method: "logging/setLevel", params: { level: "debug" } }, EmptyResultSchema)
      ).rejects.toMatchObject({ code: -32601 });
      // Control: the session is live, so the refusal is the method's, not a
      // dead connection's.
      await expect(client.ping()).resolves.toEqual({});
    } finally {
      await client.close();
    }
  });
});

describe("MCP-Protocol-Version on requests after initialize", () => {
  it("a full 2024-11-05 session without the header lists and calls", async () => {
    const init = await initialize("2024-11-05");
    const sessionId = init.headers["mcp-session-id"] as string;

    const list = await post({ jsonrpc: "2.0", id: 2, method: "tools/list" }, { "Mcp-Session-Id": sessionId });
    expect(list.status).toBe(200);
    expect(Array.isArray(list.body.result.tools)).toBe(true);
    expect(list.body.result.tools.length).toBeGreaterThan(0);

    const call = await post(
      {
        jsonrpc: "2.0",
        id: 3,
        method: "tools/call",
        params: { name: "fhir_search", arguments: { resource_type: "Observation" } },
      },
      { "Mcp-Session-Id": sessionId }
    );
    expect(call.status).toBe(200);
    expect(call.body.error).toBeUndefined();
    expect(call.body.result.isError).not.toBe(true);
    expect(mockFetch).toHaveBeenCalled();
  });

  it("a 2025-11-25 session sending the header lists and calls", async () => {
    const init = await initialize(NEWEST);
    const sessionId = init.headers["mcp-session-id"] as string;
    const headers = { "Mcp-Session-Id": sessionId, "MCP-Protocol-Version": NEWEST };

    const list = await post({ jsonrpc: "2.0", id: 2, method: "tools/list" }, headers);
    expect(list.status).toBe(200);
    expect(list.body.result.tools.length).toBeGreaterThan(0);

    const call = await post(
      {
        jsonrpc: "2.0",
        id: 3,
        method: "tools/call",
        params: { name: "fhir_search", arguments: { resource_type: "Observation" } },
      },
      headers
    );
    expect(call.status).toBe(200);
    expect(call.body.error).toBeUndefined();
    expect(call.body.result.isError).not.toBe(true);
    expect(mockFetch).toHaveBeenCalled();
  });

  it("refuses a bogus header with 400 before any method runs", async () => {
    // MUTATION: remove the header check -> red (200 with a tool list).
    const res = await post(
      { jsonrpc: "2.0", id: 2, method: "tools/list" },
      { "MCP-Protocol-Version": "1999-01-01" }
    );
    expect(res.status).toBe(400);
    expect(res.body.result).toBeUndefined();
  });

  it("refuses 2025-03-26 in the header, a revision it does not claim", async () => {
    const res = await post(
      { jsonrpc: "2.0", id: 2, method: "tools/list" },
      { "MCP-Protocol-Version": "2025-03-26" }
    );
    expect(res.status).toBe(400);
  });

  it("does not check the header on initialize, where negotiation decides", async () => {
    const res = await request(loopback)
      .post("/mcp")
      .set("MCP-Protocol-Version", "1999-01-01")
      .send({
        jsonrpc: "2.0",
        id: 1,
        method: "initialize",
        params: { protocolVersion: NEWEST, capabilities: {}, clientInfo: { name: "t", version: "1" } },
      });
    expect(res.status).toBe(200);
    expect(res.body.result.protocolVersion).toBe(NEWEST);
  });

  it("lets a browser preflight send the header", async () => {
    const res = await request(loopback).options("/mcp");
    expect(res.headers["access-control-allow-headers"]).toMatch(/(^|, )MCP-Protocol-Version(,|$)/);
  });
});

describe("ping", () => {
  it("answers {} before initialize, with no session", async () => {
    // MUTATION: remove the ping case -> red (Method not found).
    const res = await post({ jsonrpc: "2.0", id: 7, method: "ping" });
    expect(res.status).toBe(200);
    expect(res.body).toEqual({ jsonrpc: "2.0", id: 7, result: {} });
  });

  it("answers {} inside a session", async () => {
    const init = await initialize(NEWEST);
    const res = await post(
      { jsonrpc: "2.0", id: 8, method: "ping" },
      { "Mcp-Session-Id": init.headers["mcp-session-id"] as string, "MCP-Protocol-Version": NEWEST }
    );
    expect(res.status).toBe(200);
    expect(res.body).toEqual({ jsonrpc: "2.0", id: 8, result: {} });
  });
});

describe("notifications", () => {
  it.each(["notifications/cancelled", "notifications/progress", "notifications/roots/list_changed"])(
    "accepts %s with 202 and no body",
    async (method) => {
      // MUTATION: remove the 202 notification branch -> red (the method
      // switch answers Method not found).
      const res = await post({ jsonrpc: "2.0", method, params: { requestId: 1 } });
      expect(res.status).toBe(202);
      expect(res.text).toBe("");
    }
  );
});

describe("the official SDK client", () => {
  it("negotiates, lists and calls over /mcp", async () => {
    const client = new Client({ name: "protocol-negotiation-test", version: "1.0.0" });
    const transport = new StreamableHTTPClientTransport(new URL(`http://127.0.0.1:${port}/mcp`));
    try {
      await client.connect(transport);
      // The client offers its newest revision and keeps what the server echoes.
      expect(transport.protocolVersion).toBe(NEWEST);

      const { tools } = await client.listTools();
      expect(tools.map((t) => t.name)).toContain("fhir_search");

      const result = await client.callTool({
        name: "fhir_search",
        arguments: { resource_type: "Observation" },
      });
      expect(result.isError).not.toBe(true);
      expect(Array.isArray(result.content)).toBe(true);
      expect(mockFetch).toHaveBeenCalled();

      await client.ping();
    } finally {
      await client.close();
    }
  });
});
