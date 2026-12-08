/**
 * The transport rate limit is keyed on who the caller is.
 *
 * Behind a hosting proxy every request arrives from the proxy's address, so a
 * limiter keyed on the peer address puts every caller in one bucket, and one
 * busy client (or one client platform's shared egress range) spends everyone's
 * allowance. /health shared that bucket too, so a flood failed the platform's
 * health probe. Now:
 *
 *   - TRUST_PROXY_HOPS (default 0) is how many proxies sit in front of this
 *     server. Only that many X-Forwarded-For entries, counted from the right,
 *     are believed; anything a caller prepends is not.
 *   - In front of the credential check: a count per client address
 *     (RATE_LIMIT_PREAUTH_MAX), so bad tokens cannot drive introspection.
 *   - Behind it: a count per tenant for an OAuth grant (RATE_LIMIT_MAX); a new
 *     token from a refresh keeps counting against the same tenant. Static-token,
 *     demo and open callers are counted per address at the same ceiling.
 *   - Only the transport paths are limited; /health and /.well-known/* are not.
 *   - Every 429 says when to retry.
 *
 * The ceilings and the hop count are read at module load, so they are set
 * before the require below; the default and malformed hop counts load a second
 * copy in isolation. Synthetic data only.
 */
import http from "http";
import request from "supertest";

jest.mock("node-fetch", () => jest.fn());
import fetch from "node-fetch";

const POST_AUTH_MAX = 4;
const PREAUTH_MAX = 10;
process.env.RATE_LIMIT_MAX = String(POST_AUTH_MAX);
process.env.RATE_LIMIT_PREAUTH_MAX = String(PREAUTH_MAX);
process.env.TRUST_PROXY_HOPS = "1";
// Above one address's ceiling, so only a test that spreads across addresses
// reaches it.
const INTROSPECTION_MAX = PREAUTH_MAX + 2;
process.env.MCP_INTROSPECTION_MAX = String(INTROSPECTION_MAX);
const index = require("./index") as typeof import("./index");
const {
  app,
  addressKey,
  assertRateLimitConfigured,
  assertTrustProxyHopsConfigured,
  closeMCPServerForTests,
  cleanupExpiredRuntimeStateForTests,
  getRuntimeStateForTests,
  resetOAuthStateForTests,
  resetRateLimitForTests,
  setRateLimitMaxKeysForTests,
} = index;
delete process.env.TRUST_PROXY_HOPS;

const mockFetch = fetch as unknown as jest.Mock;
const RATE_LIMIT_WINDOW_FOR_TESTS = 60_000;

const CANONICAL = "https://mcp-ratelimit.example.test/mcp";
const CANONICAL_HOST = "mcp-ratelimit.example.test";
const STATIC_TOKEN = "static-ratelimit-syn";
const TOKEN_A1 = "oauth-ratelimit-a1-syn";
const TOKEN_A2 = "oauth-ratelimit-a2-syn";
const TOKEN_B = "oauth-ratelimit-b-syn";
const TOKEN_C = "oauth-ratelimit-c-syn";
const TENANT_FOR: Record<string, string> = {
  [TOKEN_A1]: "tenant-a-ratelimit",
  [TOKEN_A2]: "tenant-a-ratelimit",
  [TOKEN_B]: "tenant-b-ratelimit",
  [TOKEN_C]: "tenant-c-ratelimit",
};
const ENV_KEYS = [
  "MCP_AUTHORIZATION_SERVER",
  "MCP_CANONICAL_RESOURCE",
  "MCP_AUTH_TOKEN",
  "MCP_PUBLIC_DEMO",
  "MCP_OAUTH_ENABLED",
  "MCP_INTROSPECTION_CLIENT_ID",
  "MCP_INTROSPECTION_CLIENT_SECRET",
  "INTERNAL_TOKEN_MINT_SECRET",
];

function respond(status: number, body: unknown) {
  return {
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
    text: async () => JSON.stringify(body),
    headers: { get: () => "application/json" },
  };
}

function formToken(init?: { body?: unknown }): string {
  const raw = typeof init?.body === "string" ? init.body : String(init?.body ?? "");
  return new URLSearchParams(raw).get("token") || "";
}

const savedEnv: Record<string, string | undefined> = {};
let now = 1_700_000_000_000;
let nowSpy: jest.SpyInstance<number, []>;
let errorSpy: jest.SpyInstance;

beforeEach(() => {
  for (const key of ENV_KEYS) {
    savedEnv[key] = process.env[key];
    delete process.env[key];
  }
  mockFetch.mockReset();
  mockFetch.mockImplementation(async (url: string, init?: { body?: unknown }) => {
    if (url.endsWith("/oauth/introspect")) {
      const tenant = TENANT_FOR[formToken(init)];
      if (!tenant) return respond(200, { active: false });
      return respond(200, {
        active: true,
        aud: CANONICAL,
        scope: "fhir.read context.read",
        tenant_id: tenant,
        client_id: "cid-ratelimit",
        exp: Math.floor(now / 1000) + 3600,
      });
    }
    return respond(404, {});
  });
  resetOAuthStateForTests();
  resetRateLimitForTests();
  // Nothing here depends on elapsed time, and a slow machine must not cross
  // the 60 s window mid-loop and reset a count.
  now = 1_700_000_000_000;
  nowSpy = jest.spyOn(Date, "now").mockImplementation(() => now);
  errorSpy = jest.spyOn(console, "error").mockImplementation(() => {});
});

afterEach(() => {
  nowSpy.mockRestore();
  errorSpy.mockRestore();
  for (const [key, value] of Object.entries(savedEnv)) {
    if (value === undefined) delete process.env[key];
    else process.env[key] = value;
  }
});

// Bound to 127.0.0.1 itself: on macOS another process can bind that address
// on the port supertest's ephemeral server picks and take the request.
async function listen(target: http.RequestListener): Promise<http.Server> {
  const server = http.createServer(target);
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  return server;
}

function close(server: http.Server): Promise<void> {
  return new Promise<void>((resolve) => server.close(() => resolve()));
}

let loopback: http.Server;
beforeAll(async () => {
  loopback = await listen(app);
});
afterAll(async () => {
  await close(loopback);
  closeMCPServerForTests();
});

function staticOnly() {
  process.env.MCP_AUTH_TOKEN = STATIC_TOKEN;
}

function enableOAuth() {
  process.env.MCP_AUTH_TOKEN = STATIC_TOKEN;
  process.env.MCP_CANONICAL_RESOURCE = CANONICAL;
  process.env.MCP_OAUTH_ENABLED = "true";
  process.env.MCP_AUTHORIZATION_SERVER = "https://auth-ratelimit.example.test";
  process.env.MCP_INTROSPECTION_CLIENT_ID = "mcp-ratelimit";
  process.env.MCP_INTROSPECTION_CLIENT_SECRET = "introspection-secret-syn";
  process.env.INTERNAL_TOKEN_MINT_SECRET = "mint-secret-syn";
}

const PING = { jsonrpc: "2.0", id: 7, method: "ping" };

type Opts = { auth?: string; xff?: string };

function ping(opts: Opts = {}, server: http.Server = loopback) {
  const req = request(server).post("/mcp").set("Host", CANONICAL_HOST);
  if (opts.auth) req.set("Authorization", opts.auth);
  if (opts.xff) req.set("X-Forwarded-For", opts.xff);
  return req.send(PING);
}

async function statuses(count: number, opts: Opts, server: http.Server = loopback) {
  const out: number[] = [];
  for (let i = 0; i < count; i++) out.push((await ping(opts, server)).status);
  return out;
}

describe("pre-auth bucket: per client address", () => {
  beforeEach(() => staticOnly());

  it("two callers behind one proxy hop with different X-Forwarded-For are separate", async () => {
    // No credential: each request stops at the 401 and counts only here.
    const first = await statuses(PREAUTH_MAX + 1, { xff: "203.0.113.10" });
    expect(first.slice(0, PREAUTH_MAX).every((s) => s === 401)).toBe(true);
    expect(first[PREAUTH_MAX]).toBe(429);

    const second = await ping({ xff: "203.0.113.20" });
    expect(second.status).toBe(401);
  });

  it("a forged extra X-Forwarded-For entry does not change the key", async () => {
    // The proxy appends the address it saw; the caller controls everything to
    // its left. With one hop trusted, only the rightmost entry is the caller.
    const sent: number[] = [];
    for (let i = 0; i < PREAUTH_MAX + 2; i++) {
      sent.push((await ping({ xff: `198.51.100.${i + 1}, 203.0.113.30` })).status);
    }
    expect(sent.slice(0, PREAUTH_MAX).every((s) => s === 401)).toBe(true);
    expect(sent.slice(PREAUTH_MAX)).toEqual([429, 429]);
  });

  it("a caller past the ceiling is refused without an introspection call", async () => {
    // The pre-auth bucket sits before the credential check, which makes a
    // network call of its own. Past the ceiling this server answers alone.
    enableOAuth();
    for (let i = 0; i < PREAUTH_MAX; i++) {
      const res = await ping({ auth: `Bearer not-a-token-${i}`, xff: "203.0.113.40" });
      expect(res.status).toBe(401);
    }
    const spent = mockFetch.mock.calls.length;
    expect(spent).toBe(PREAUTH_MAX);

    const refused = await ping({ auth: "Bearer not-a-token-again", xff: "203.0.113.40" });
    expect(refused.status).toBe(429);
    expect(mockFetch.mock.calls.length).toBe(spent);
  });
});

describe("post-auth bucket", () => {
  it("two tenants from one address are limited independently", async () => {
    enableOAuth();
    const xff = "203.0.113.50";
    const a = await statuses(POST_AUTH_MAX + 1, { auth: `Bearer ${TOKEN_A1}`, xff });
    expect(a.slice(0, POST_AUTH_MAX).every((s) => s === 200)).toBe(true);
    expect(a[POST_AUTH_MAX]).toBe(429);

    const b = await ping({ auth: `Bearer ${TOKEN_B}`, xff });
    expect(b.status).toBe(200);
  });

  it("is per tenant, not per token: a refreshed token does not reset it", async () => {
    enableOAuth();
    const xff = "203.0.113.60";
    const a1 = await statuses(POST_AUTH_MAX, { auth: `Bearer ${TOKEN_A1}`, xff });
    expect(a1.every((s) => s === 200)).toBe(true);

    const a2 = await ping({ auth: `Bearer ${TOKEN_A2}`, xff });
    expect(a2.status).toBe(429);
  });

  it("a static-token caller keeps a per-address bucket", async () => {
    staticOnly();
    const auth = `Bearer ${STATIC_TOKEN}`;
    const first = await statuses(POST_AUTH_MAX + 1, { auth, xff: "203.0.113.70" });
    expect(first.slice(0, POST_AUTH_MAX).every((s) => s === 200)).toBe(true);
    expect(first[POST_AUTH_MAX]).toBe(429);

    const other = await ping({ auth, xff: "203.0.113.71" });
    expect(other.status).toBe(200);
  });
});

describe("only the transport is limited", () => {
  it("/health answers 200 while the transport bucket is exhausted", async () => {
    staticOnly();
    await statuses(PREAUTH_MAX + 1, {});
    expect((await ping({})).status).toBe(429);

    for (let i = 0; i < PREAUTH_MAX + 1; i++) {
      const res = await request(loopback).get("/health");
      expect(res.status).toBe(200);
    }
  });

  it("the protected-resource metadata answers while the transport bucket is exhausted", async () => {
    enableOAuth();
    await statuses(PREAUTH_MAX + 1, {});
    expect((await ping({})).status).toBe(429);

    for (let i = 0; i < PREAUTH_MAX + 1; i++) {
      const res = await request(loopback)
        .get("/.well-known/oauth-protected-resource/mcp")
        .set("Host", CANONICAL_HOST);
      expect(res.status).toBe(200);
    }
  });
});

describe("every 429 says when to retry", () => {
  it("the pre-auth refusal carries Retry-After, in seconds to the window's reset", async () => {
    staticOnly();
    await statuses(PREAUTH_MAX, { xff: "203.0.113.80" });
    const refused = await ping({ xff: "203.0.113.80" });
    expect(refused.status).toBe(429);
    expect(refused.headers["retry-after"]).toBe("60");

    now += 30_500;
    const later = await ping({ xff: "203.0.113.80" });
    expect(later.status).toBe(429);
    expect(later.headers["retry-after"]).toBe("30");
  });

  it("the post-auth refusal carries Retry-After", async () => {
    enableOAuth();
    await statuses(POST_AUTH_MAX, { auth: `Bearer ${TOKEN_B}`, xff: "203.0.113.90" });
    // The window's last millisecond: the reset is 0 ms away, and the bucket
    // has not reset yet (that needs now > resetAt). At 10 ms before it, the
    // ceiling alone gives 1, so this is the only point where the clamp acts.
    // MUTATION: Math.max(1, ...) -> Math.max(0, ...) in secondsUntil -> red.
    now += 60_000;
    const refused = await ping({ auth: `Bearer ${TOKEN_B}`, xff: "203.0.113.90" });
    expect(refused.status).toBe(429);
    // Never 0: a client told to retry in 0 s retries at once.
    expect(refused.headers["retry-after"]).toBe("1");
  });
});

describe("TRUST_PROXY_HOPS", () => {
  function loadWithHops(value: string | undefined): typeof import("./index") {
    let copy: typeof import("./index") | undefined;
    const saved = process.env.TRUST_PROXY_HOPS;
    if (value === undefined) delete process.env.TRUST_PROXY_HOPS;
    else process.env.TRUST_PROXY_HOPS = value;
    try {
      jest.isolateModules(() => {
        copy = require("./index") as typeof import("./index");
      });
    } finally {
      if (saved === undefined) delete process.env.TRUST_PROXY_HOPS;
      else process.env.TRUST_PROXY_HOPS = saved;
    }
    return copy!;
  }

  it.each([
    ["unset", undefined],
    ["malformed", "1; trust everything"],
  ])("%s trusts no proxy: X-Forwarded-For does not split the bucket", async (_l, value) => {
    staticOnly();
    const copy = loadWithHops(value);
    const server = await listen(copy.app);
    try {
      const first = await statuses(PREAUTH_MAX, { xff: "203.0.113.100" }, server);
      expect(first.every((s) => s === 401)).toBe(true);
      const other = await ping({ xff: "203.0.113.101" }, server);
      expect(other.status).toBe(429);
    } finally {
      await close(server);
      copy.closeMCPServerForTests();
    }
  });

  it.each(["", "0", "1", "2", "3", " 1 "])("boot accepts %j", (value) => {
    expect(() => assertTrustProxyHopsConfigured({ TRUST_PROXY_HOPS: value })).not.toThrow();
  });

  it("boot accepts it unset", () => {
    expect(() => assertTrustProxyHopsConfigured({})).not.toThrow();
  });

  it.each(["-1", "1.5", "1e2", "0x1", "one", "1abc", "true", "4", "10", "99999999999999999999"])(
    "boot refuses %j without echoing it",
    (value) => {
      let message = "";
      try {
        assertTrustProxyHopsConfigured({ TRUST_PROXY_HOPS: value });
      } catch (error) {
        message = (error as Error).message;
      }
      expect(message).toMatch(/^TRUST_PROXY_HOPS must be an integer from 0 to 3/);
      expect(message).not.toContain(value);
    }
  );
});

describe("RATE_LIMIT_MAX and RATE_LIMIT_PREAUTH_MAX", () => {
  const NAMES = ["RATE_LIMIT_MAX", "RATE_LIMIT_PREAUTH_MAX", "MCP_INTROSPECTION_MAX"] as const;

  it("boot accepts both unset", () => {
    expect(() => assertRateLimitConfigured({})).not.toThrow();
  });

  it.each(NAMES)("boot accepts %s as a positive integer, blank or padded", (name) => {
    for (const value of ["", "1", "120", " 1200 "]) {
      expect(() => assertRateLimitConfigured({ [name]: value })).not.toThrow();
    }
  });

  it.each(
    NAMES.flatMap((name) =>
      ["0", "-5", "12o", "1.5", "1e3", "0x10", "many", "99999999999999999999"].map(
        (value) => [name, value] as const
      )
    )
  )("boot refuses %s=%j, names it, and does not echo the value", (name, value) => {
    let message = "";
    try {
      assertRateLimitConfigured({ [name]: value });
    } catch (error) {
      message = (error as Error).message;
    }
    expect(message).toMatch(new RegExp(`^${name} must be a positive integer`));
    expect(message).not.toContain(value);
  });

  it("names both when both are malformed", () => {
    expect(() =>
      assertRateLimitConfigured({ RATE_LIMIT_MAX: "x", RATE_LIMIT_PREAUTH_MAX: "y" })
    ).toThrow(/^RATE_LIMIT_MAX and RATE_LIMIT_PREAUTH_MAX must be/);
  });

  it("a malformed ceiling loaded outside boot says so once, naming the variable, not the value", () => {
    // MUTATION: remove the load-time warning loop -> red.
    const saved = process.env.RATE_LIMIT_MAX;
    process.env.RATE_LIMIT_MAX = "12o-secret-syn";
    let copy: typeof import("./index") | undefined;
    try {
      jest.isolateModules(() => {
        copy = require("./index") as typeof import("./index");
      });
    } finally {
      process.env.RATE_LIMIT_MAX = saved;
    }
    copy!.closeMCPServerForTests();
    const lines = rateLimitLines();
    expect(lines).toEqual([
      `[rate-limit] RATE_LIMIT_MAX is not a positive integer; using the default, ${index.RATE_LIMIT_DEFAULTS.RATE_LIMIT_MAX}`,
    ]);
    expect(lines.join("\n")).not.toContain("12o-secret-syn");
  });

  it("each ceiling reached writes one line per window, naming the map and never the caller", async () => {
    // MUTATION: drop the logSharedRefusal call on a ceiling reached -> red.
    staticOnly();
    const sent = await statuses(PREAUTH_MAX + 3, { xff: "203.0.113.77" });
    expect(sent.filter((st) => st === 429).length).toBe(3);
    const lines = rateLimitLines();
    expect(lines).toEqual([`[rate-limit] pre-auth ceiling reached: ${PREAUTH_MAX} a minute, refused for 60 s`]);
    expect(lines.join("\n")).not.toContain("203.0.113.77");
  });

  it("a malformed ceiling keeps the default instead of refusing every request", async () => {
    // Boot refuses this; a module loaded anyway must not turn it into NaN,
    // which refused every request after each window's first.
    staticOnly();
    const saved = process.env.RATE_LIMIT_PREAUTH_MAX;
    process.env.RATE_LIMIT_PREAUTH_MAX = "12o";
    let copy: typeof import("./index") | undefined;
    try {
      jest.isolateModules(() => {
        copy = require("./index") as typeof import("./index");
      });
    } finally {
      process.env.RATE_LIMIT_PREAUTH_MAX = saved;
    }
    const server = await listen(copy!.app);
    try {
      const sent = await statuses(PREAUTH_MAX + 2, {}, server);
      expect(sent.every((s) => s === 401)).toBe(true);
    } finally {
      await close(server);
      copy!.closeMCPServerForTests();
    }
  });
});

describe("the address key", () => {
  it.each([
    ["203.0.113.5", "203.0.113.5"],
    [" 203.0.113.5 ", "203.0.113.5"],
    ["::ffff:203.0.113.5", "203.0.113.5"],
    ["::FFFF:203.0.113.5", "203.0.113.5"],
    // The same mapped address in hex, and written out: one key, not ::/64.
    // MUTATION: drop the ::ffff:0:0/96 fold in addressKey -> red.
    ["::ffff:cb00:7105", "203.0.113.5"],
    ["::ffff:102:304", "1.2.3.4"],
    ["0:0:0:0:0:ffff:cb00:7105", "203.0.113.5"],
    ["0:0:0:0:0:ffff:203.0.113.5", "203.0.113.5"],
    // Not mapped: ::cb00:7105 (deprecated IPv4-compatible) stays IPv6.
    ["::cb00:7105", "0:0:0:0::/64"],
    ["2001:db8:1:1::1", "2001:db8:1:1::/64"],
    ["2001:DB8:1:1:ffff:ffff:ffff:ffff", "2001:db8:1:1::/64"],
    ["2001:0db8:0001:0001:0000:0000:0000:0002", "2001:db8:1:1::/64"],
    ["2001:db8::1", "2001:db8:0:0::/64"],
    ["2001:db8:0:0:1::", "2001:db8:0:0::/64"],
    ["::1", "0:0:0:0::/64"],
    ["fe80::1%eth0", "fe80:0:0:0::/64"],
    ["64:ff9b::203.0.113.5", "64:ff9b:0:0::/64"],
    ["", "unparseable"],
    [undefined, "unparseable"],
    ["not-an-ip", "unparseable"],
    ["203.0.113.5:443", "unparseable"],
    ["x".repeat(4096), "unparseable"],
  ])("%j keys as %j", (raw, key) => {
    expect(addressKey(raw)).toBe(key);
  });

  it("siblings in one /64 share the pre-auth bucket; another /64 does not", async () => {
    staticOnly();
    const sent: number[] = [];
    for (let i = 0; i < PREAUTH_MAX + 1; i++) {
      sent.push((await ping({ xff: `2001:db8:5:5::${(i + 1).toString(16)}` })).status);
    }
    expect(sent.slice(0, PREAUTH_MAX).every((s) => s === 401)).toBe(true);
    expect(sent[PREAUTH_MAX]).toBe(429);
    expect((await ping({ xff: "2001:db8:5:6::1" })).status).toBe(401);
  });
});

describe("the introspection budget is process-wide", () => {
  function introspections(): number {
    return mockFetch.mock.calls.filter(([url]) => String(url).endsWith("/oauth/introspect")).length;
  }

  it("past the budget a fresh token is refused with Retry-After and no introspection call", async () => {
    enableOAuth();
    // A grant cached before the budget runs out.
    expect((await ping({ auth: `Bearer ${TOKEN_B}`, xff: "203.0.113.110" })).status).toBe(200);
    // Fresh tokens spread over addresses, so no address bucket is the limit.
    for (let i = 1; i < INTROSPECTION_MAX; i++) {
      const res = await ping({ auth: `Bearer junk-${i}`, xff: `203.0.113.${111 + (i % 4)}` });
      expect(res.status).toBe(401);
    }
    expect(introspections()).toBe(INTROSPECTION_MAX);

    const refused = await ping({ auth: "Bearer junk-fresh", xff: "203.0.113.120" });
    expect(refused.status).toBe(429);
    expect(refused.headers["retry-after"]).toBe("60");
    expect(introspections()).toBe(INTROSPECTION_MAX);

    // Answers the caches already hold cost nothing and are still given.
    expect((await ping({ auth: `Bearer ${TOKEN_B}`, xff: "203.0.113.121" })).status).toBe(200);
    expect((await ping({ auth: "Bearer junk-1", xff: "203.0.113.122" })).status).toBe(401);
    expect(introspections()).toBe(INTROSPECTION_MAX);

    now += RATE_LIMIT_WINDOW_FOR_TESTS + 1;
    expect((await ping({ auth: `Bearer ${TOKEN_A1}`, xff: "203.0.113.123" })).status).toBe(200);
  });

  it("a spent budget writes one line per window, with counts and no token", async () => {
    // MUTATION: drop the once-per-window gate in logSharedRefusal -> red
    // (one line per refused request).
    enableOAuth();
    for (let i = 0; i < INTROSPECTION_MAX; i++) {
      await ping({ auth: `Bearer spend-${i}`, xff: `203.0.113.${180 + (i % 4)}` });
    }
    for (let i = 0; i < 3; i++) {
      const refused = await ping({ auth: `Bearer spent-${i}`, xff: `203.0.113.${190 + i}` });
      expect(refused.status).toBe(429);
    }
    const lines = rateLimitLines();
    expect(lines).toEqual([
      `[rate-limit] introspection budget ceiling reached: ${INTROSPECTION_MAX} a minute, refused for 60 s`,
    ]);
    expect(lines.join("\n")).not.toMatch(/spen[dt]-|203\.0\.113/);
  });

  it("the runtime sweep removes the budget's window once it has ended", async () => {
    // MUTATION: leave introspectionBudget out of cleanupExpiredRuntimeState -> red.
    enableOAuth();
    expect((await ping({ auth: "Bearer sweep-me", xff: "203.0.113.200" })).status).toBe(401);
    expect(getRuntimeStateForTests().introspectionBudgetKeys).toBe(1);
    cleanupExpiredRuntimeStateForTests(now + RATE_LIMIT_WINDOW_FOR_TESTS + 1);
    expect(getRuntimeStateForTests().introspectionBudgetKeys).toBe(0);
  });
});

function rateLimitLines(): string[] {
  return errorSpy.mock.calls
    .map((args) => String(args[0]))
    .filter((line) => line.startsWith("[rate-limit]"));
}

describe("the bucket maps are bounded", () => {
  const MAX_KEYS = 3;
  beforeEach(() => setRateLimitMaxKeysForTests(MAX_KEYS));

  it("the shipped cap is 10,000 keys a map", () => {
    // Every other test lowers the cap; this pins the value that ships.
    // MUTATION: change RATE_LIMIT_MAX_KEYS_DEFAULT -> red.
    resetRateLimitForTests();
    expect(getRuntimeStateForTests().rateLimitMaxKeys).toBe(10_000);
  });

  it("admits exactly the cap, then refuses", async () => {
    // MUTATION: `size >= rateLimitMaxKeys` -> `size > rateLimitMaxKeys` -> red.
    staticOnly();
    for (let i = 0; i < MAX_KEYS; i++) {
      expect((await ping({ xff: `203.0.113.${210 + i}` })).status).toBe(401);
      expect(getRuntimeStateForTests().rateLimitBuckets).toBe(i + 1);
    }
    expect((await ping({ xff: "203.0.113.220" })).status).toBe(429);
    expect(getRuntimeStateForTests().rateLimitBuckets).toBe(MAX_KEYS);
  });

  it("a full map of live keys refuses new keys without walking it each time", async () => {
    // MUTATION: drop the fullMapLiveUntil shortcut (sweep on every refusal) -> red.
    staticOnly();
    for (let i = 0; i < MAX_KEYS; i++) await ping({ xff: `203.0.113.${230 + i}` });
    const before = getRuntimeStateForTests().rateLimitSweeps;
    for (let i = 0; i < 20; i++) {
      expect((await ping({ xff: `198.51.100.${i + 1}` })).status).toBe(429);
    }
    expect(getRuntimeStateForTests().rateLimitSweeps - before).toBe(1);
    // Control: once the held windows end, the next new key sweeps and is let in.
    now += RATE_LIMIT_WINDOW_FOR_TESTS + 1;
    expect((await ping({ xff: "198.51.100.99" })).status).toBe(401);
  });

  it("a map a sweep emptied sweeps afresh the next time it fills", async () => {
    // A sweep that frees every key leaves no live window to remember; were
    // "no earliest end" kept, the map would refuse without sweeping forever.
    // MUTATION: remember the sweep's result even when the map is no longer
    // full -> red (the last request gets 429).
    staticOnly();
    for (let i = 0; i < MAX_KEYS; i++) await ping({ xff: `203.0.113.${250 + i}` });
    now += RATE_LIMIT_WINDOW_FOR_TESTS + 1;
    // The sweep frees all three; this key and two more fill the map again.
    for (let i = 0; i < MAX_KEYS; i++) {
      expect((await ping({ xff: `198.51.100.${200 + i}` })).status).toBe(401);
    }
    now += RATE_LIMIT_WINDOW_FOR_TESTS + 1;
    expect((await ping({ xff: "198.51.100.250" })).status).toBe(401);
  });

  it("a full map writes one line per window, with counts and no address", async () => {
    // MUTATION: drop the once-per-window gate in logSharedRefusal -> red.
    staticOnly();
    for (let i = 0; i < MAX_KEYS; i++) await ping({ xff: `203.0.113.${240 + i}` });
    for (let i = 0; i < 5; i++) await ping({ xff: `198.51.100.${120 + i}` });
    const lines = rateLimitLines();
    expect(lines).toEqual([`[rate-limit] pre-auth map full: ${MAX_KEYS} live keys, new callers refused for 60 s`]);
    expect(lines.join("\n")).not.toMatch(/203\.0\.113|198\.51\.100/);
  });

  it("a full pre-auth map refuses a new address and keeps serving the ones it holds", async () => {
    staticOnly();
    for (let i = 0; i < MAX_KEYS; i++) {
      expect((await ping({ xff: `203.0.113.${130 + i}` })).status).toBe(401);
    }
    const refused = await ping({ xff: "203.0.113.140" });
    expect(refused.status).toBe(429);
    expect(refused.headers["retry-after"]).toBe("60");
    expect((await ping({ xff: "203.0.113.130" })).status).toBe(401);
    expect(getRuntimeStateForTests().rateLimitBuckets).toBe(MAX_KEYS);
  });

  it("keys whose window has ended are swept to make room", async () => {
    staticOnly();
    for (let i = 0; i < MAX_KEYS; i++) await ping({ xff: `203.0.113.${150 + i}` });
    now += RATE_LIMIT_WINDOW_FOR_TESTS + 1;
    expect((await ping({ xff: "203.0.113.160" })).status).toBe(401);
  });

  it("a full post-auth map refuses a new tenant and keeps serving the ones it holds", async () => {
    enableOAuth();
    const xff = "203.0.113.170";
    expect((await ping({ auth: `Bearer ${TOKEN_A1}`, xff })).status).toBe(200);
    expect((await ping({ auth: `Bearer ${TOKEN_B}`, xff })).status).toBe(200);
    expect((await ping({ auth: `Bearer ${STATIC_TOKEN}`, xff })).status).toBe(200);
    const refused = await ping({ auth: `Bearer ${TOKEN_C}`, xff });
    expect(refused.status).toBe(429);
    expect(refused.headers["retry-after"]).toBe("60");
    expect((await ping({ auth: `Bearer ${TOKEN_B}`, xff })).status).toBe(200);
  });
});
