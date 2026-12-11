"""Guard: the tool list a reader is handed must match the tools that exist.

`docs/quickstarts/mcp-generic.md` named `fhir_get_token` and `fhir_seed` as
things you can call. Both are in `PRIVILEGED_TOOL_NAMES` and are withheld from
network transports, so no hosted client has ever been able to see them. The
page also advertised "28 tools" while the deployed server serves 27 and the
catalogue defines 29 — three numbers, no two agreeing.

That is not pedantry about a count. A reader who believes `fhir_get_token`
exists will write an agent that calls it, and the failure arrives at runtime
in someone else's client.

Source of truth is `adapters/tools.manifest.json`, which is generated from the
same catalogue the server serves.
"""

from __future__ import annotations

import re

from tests.manifest_helpers import REPO_ROOT, manifest_names, withheld_names

DOC = REPO_ROOT / "docs" / "quickstarts" / "mcp-generic.md"

# Prose that legitimately names the withheld tools in order to explain that
# they are withheld. Only the catalogue section is under inventory rules.
_TOOLS_SECTION = re.compile(r"^## The tools$(.*?)^## ", re.M | re.S)


def _doc_section() -> str:
    body = DOC.read_text(encoding="utf-8")
    m = _TOOLS_SECTION.search(body + "\n## ")
    assert m, "the '## The tools' section is gone from mcp-generic.md"
    return m.group(1)


def test_every_tool_the_docs_name_actually_exists():
    named = set(re.findall(r"`([a-z][a-z0-9_]+)`", _doc_section()))
    # Header names appear in the same section; they are not tool names.
    named -= {"x_step_up_token", "tools_list"}
    unknown = sorted(n for n in named if n not in manifest_names())
    assert not unknown, (
        "mcp-generic.md names tools that are not in the catalogue: "
        + ", ".join(unknown))


def test_docs_do_not_offer_tools_the_server_withholds():
    """The specific error this file exists for.

    A privileged tool may be *mentioned* — explaining the withholding is
    useful — but it must not appear in the Read/Write/shim inventory lines,
    which read as "here is what you can call".
    """
    privileged = withheld_names()
    assert privileged, "expected at least one withheld tool"

    # Exempt by MEANING, not by line shape. An earlier version of this guard
    # whitelisted the prefixes "Read"/"Write"/"ChatGPT-connector", so adding a
    # "Utility: `fhir_get_token`" line sailed straight through it — the guard
    # was pinned to the formatting of the day it was written. Any paragraph
    # that does not explain the withholding is an inventory paragraph.
    explains = re.compile(r"withheld|privileged|PRIVILEGED|not appear|"
                          r"withholding|off by default", re.I)

    leaked = set()
    for para in re.split(r"\n\s*\n", _doc_section()):
        if explains.search(para):
            continue
        leaked |= set(re.findall(r"`([a-z][a-z0-9_]+)`", para)) & privileged

    leaked = sorted(leaked)
    assert not leaked, (
        "mcp-generic.md offers withheld tools as callable: "
        + ", ".join(leaked)
        + " — these are withheld (PRIVILEGED_TOOL_NAMES or off by default) "
          "and never appear in a hosted client's tools/list.")


def test_the_documented_count_matches_what_a_hosted_client_sees():
    served = len(manifest_names() - withheld_names())
    m = re.search(r"serves \*\*(\d+)\*\*", _doc_section())
    assert m, "mcp-generic.md no longer states how many tools are served"
    assert int(m.group(1)) == served, (
        f"docs say a hosted deployment serves {m.group(1)}; catalogue minus "
        f"withheld is {served}")


# --- docs/plugin-desktop-verification.md ------------------------------------
#
# §1c hands the reader a `"type": "http"` block for a local stack, and §1d
# tells them which tools to look for. The HTTP server builds its registry
# without `allowPrivileged`, so `tools.ts` filters the privileged tools out;
# only `stdio.ts` (and the manifest generator) sets it. A §1d that lists them
# sends the reader hunting for tools that will never appear.
#
# Scope is §1c-§1d only. §1e's prompts also name `fhir_get_token`; that is a
# separate follow-up, not covered here.

DESKTOP_DOC = REPO_ROOT / "docs" / "plugin-desktop-verification.md"
INDEX_TS = REPO_ROOT / "services" / "agent-orchestrator" / "src" / "index.ts"

_DESKTOP_SECTION = re.compile(r"^### 1c\.(.*?)^### 1e\.", re.M | re.S)
# A unit that says a withheld tool is NOT available here. Blind spot: a unit
# that negates one thing and affirms another ("withholds X but lists Y")
# passes.
_SAYS_NOT_HERE = re.compile(r"withh|not appear|do not|does not|only the "
                            r"stdio", re.I)
# Words that offer the withheld tools without naming them, as the sentence
# "it also exposes the two local-only utility tools" did.
_WITHHELD_WORDS = re.compile(r"local-only|utility tools?|privileged tools?",
                             re.I)
_TOOL_NAME = re.compile(r"`([a-z][a-z0-9_]+)`")


def _desktop_section() -> str:
    m = _DESKTOP_SECTION.search(DESKTOP_DOC.read_text(encoding="utf-8"))
    assert m, "plugin-desktop-verification.md: §1c-§1e headings are gone"
    return m.group(1)


def _desktop_units() -> list[str]:
    """§1c-§1d prose as units: each bullet line, and each sentence otherwise.

    Bullets are split one per line so that an explanation added inside the
    list cannot exempt the lines around it. Code fences are dropped; the JSON
    block is checked by the premise test.
    """
    prose = re.sub(r"^```.*?^```", "", _desktop_section(), flags=re.M | re.S)
    units = []
    for para in re.split(r"\n\s*\n", prose):
        lines = [ln.lstrip("> ").strip() for ln in para.splitlines()]
        if any(ln.startswith("- ") for ln in lines):
            units += [ln for ln in lines if ln]
        else:
            units += re.split(r"(?<=[.;])\s+", " ".join(lines))
    return [u for u in units if u]


def test_the_desktop_doc_premise_still_holds():
    """MUTATION: add `allowPrivileged: true` to index.ts's FHIRTools -> red.
    MUTATION: change the §1c block's "type" to "stdio" -> red.

    The next test is only right while §1c's block is HTTP and the HTTP
    server withholds the privileged tools. If either changes, §1d's tool list
    needs rereading, not this test loosening.
    """
    assert '"type": "http"' in _desktop_section(), (
        "plugin-desktop-verification.md §1c no longer shows an HTTP block")
    ctor = re.findall(r"new FHIRTools\([^)]*?\{(.*?)\}\s*\)",
                      INDEX_TS.read_text(encoding="utf-8"), re.S)
    assert len(ctor) == 1, f"expected one FHIRTools in index.ts, found {ctor}"
    assert "allowPrivileged" not in ctor[0], (
        "index.ts now passes allowPrivileged; reread "
        "plugin-desktop-verification.md §1d's tool list")


def test_the_desktop_doc_does_not_offer_withheld_tools_over_http():
    """MUTATION: restore §1d's "Utility tools (local stack only):
    `fhir_get_token`, `fhir_seed`" bullet -> red. MUTATION: restore §1c's
    "it also exposes the two local-only utility tools" -> red. MUTATION: add
    `fhir_read` (listed in §1d) to PRIVILEGED_TOOL_NAMES in tools.ts -> red.
    MUTATION: `_desktop_units()` returns [] -> red (nothing examined).
    """
    withheld = withheld_names()
    units = _desktop_units()
    named = {n for u in units for n in _TOOL_NAME.findall(u)}
    assert named & manifest_names(), (
        "plugin-desktop-verification.md §1c-§1d: no tool names found to check")
    offered = [u for u in units
               if (set(_TOOL_NAME.findall(u)) & withheld
                   or _WITHHELD_WORDS.search(u))
               and not _SAYS_NOT_HERE.search(u)]
    assert not offered, (
        "plugin-desktop-verification.md §1c-§1d offers tools the local HTTP "
        f"server withholds ({sorted(withheld)}); only stdio lists them. "
        f"Examined {len(units)} units: {offered}")
