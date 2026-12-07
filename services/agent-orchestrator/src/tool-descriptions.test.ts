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
import { FHIRTools } from "./tools";

const LISTED = ["care_gaps", "fetch", "fhir_read", "fhir_search", "search"];

// Another product's name, an instruction to the model, a promise the
// signed-in result does not keep, and a credential the read path does not
// hand out.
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
});
