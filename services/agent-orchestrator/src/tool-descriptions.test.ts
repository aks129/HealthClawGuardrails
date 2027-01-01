/**
 * What the tools listed on the signed-in path say about themselves.
 *
 * A directory listing reads each description as a statement of what the tool
 * does. So a description names no other product, does not instruct the model
 * that reads it, promotes nothing, and promises nothing the result does not
 * carry: the signed-in path removes `_meta` from every result, so a sentence
 * offering `_meta.ui.resourceUri` there is untrue.
 *
 * The listed names are literals: a test that iterates whatever the filter
 * returns passes on an empty listing.
 *
 * MUTATION: put "ChatGPT-connector-compatible" back at the start of the
 * `search` description and the banned-phrase test goes red, naming it.
 */
jest.mock("node-fetch", () => jest.fn());
import fetch from "node-fetch";
import { FHIRTools } from "./tools";

const mockFetch = fetch as unknown as jest.Mock;

const LISTED = ["care_gaps", "fetch", "fhir_read", "fhir_search", "search"];

// Another product's name, an instruction to the model, a promise the
// signed-in result does not keep, and a credential the read path does not
// hand out. Matched case-insensitively as substrings, so "use this" in plain
// prose is refused too: a listed description describes, it does not instruct.
const BANNED_PHRASES = ["ChatGPT", "Use this", "resourceUri", "mints"];

// Partner and source names other tool descriptions in this server carry.
// Publishers a guideline is quoted from (USPSTF, ACIP, ADA) are not partners.
const PARTNER_NAMES = [
  "Fasten",
  "HealthEx",
  "Health Bank One",
  "MEDENT",
  "Flexpa",
  "Epic",
  "Health Skillz",
  "Garmin",
  "Oura",
  "Polar",
  "Suunto",
  "Whoop",
  "Fitbit",
  "Strava",
  "Ultrahuman",
];

function escapeRegExp(text: string): string {
  return text.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

function listedDescriptions(): Map<string, string> {
  const tools = new FHIRTools("http://engine.descriptions.test/r6/fhir");
  return new Map(
    tools.getMCPToolSchemas({ oauth: true }).map((tool) => [tool.name, tool.description])
  );
}

describe("descriptions of the tools listed on the signed-in path", () => {
  it("covers exactly the listed set", () => {
    expect([...listedDescriptions().keys()].sort()).toEqual(LISTED);
  });

  it("carry no banned phrase", () => {
    const found: string[] = [];
    for (const [name, description] of listedDescriptions()) {
      for (const phrase of BANNED_PHRASES) {
        if (description.toLowerCase().includes(phrase.toLowerCase())) {
          found.push(`${name}: "${phrase}"`);
        }
      }
    }
    expect(found).toEqual([]);
  });

  it("name no partner", () => {
    const found: string[] = [];
    for (const [name, description] of listedDescriptions()) {
      for (const partner of PARTNER_NAMES) {
        if (new RegExp(`\\b${escapeRegExp(partner)}\\b`, "i").test(description)) {
          found.push(`${name}: "${partner}"`);
        }
      }
    }
    expect(found).toEqual([]);
  });

  // Standard 8: a wording change does not drop the decision-support posture.
  // MUTATION: delete the last sentence of the care_gaps description and this
  // goes red.
  it("care_gaps says it is decision support, not a diagnosis or directive", () => {
    expect(listedDescriptions().get("care_gaps")).toContain(
      "Decision support, not a diagnosis or directive."
    );
  });
});

describe("the result cap a search description states", () => {
  // The description holds the number as a literal and the request carries
  // MAX_RESULT_ENTRIES: two copies, tied here by reading both and comparing
  // them, so neither can move alone. The engine may add a warning entry about the
  // search itself, so the descriptions speak of records requested.
  // MUTATION: raise MAX_RESULT_ENTRIES to 60, or write "at most 40" in either
  // description, and the row for that tool goes red.
  const bundle = { resourceType: "Bundle", type: "searchset", total: 0, entry: [] };
  const CALLS: Array<[string, Record<string, unknown>]> = [
    ["fhir_search", { resource_type: "Observation", _count: 999 }],
    ["search", { query: "Observation?_count=999" }],
  ];

  test.each(CALLS)("%s requests the number its description names", async (name, input) => {
    mockFetch.mockReset();
    mockFetch.mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => bundle,
      text: async () => JSON.stringify(bundle),
    });
    const stated = /at most (\d+)/.exec(listedDescriptions().get(name) ?? "");
    expect(stated).not.toBeNull();

    const tools = new FHIRTools("http://engine.descriptions.test/r6/fhir");
    await tools.executeTool(name, input, { "x-tenant-id": "t", "x-step-up-token": "s" });

    expect(mockFetch).toHaveBeenCalledTimes(1);
    const sent = new URL(mockFetch.mock.calls[0][0] as string).searchParams.get("_count");
    expect(sent).toBe(stated![1]);
  });
});
