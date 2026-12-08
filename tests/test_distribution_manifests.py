"""Guard: the manifests an installer reads must agree with each other.

Five files describe this server to a directory or a client: `server.json`
(MCP registry), `gemini-extension.json`, `.claude-plugin/plugin.json`,
`.claude-plugin/marketplace.json` and `adapters/tools.manifest.json`. They
drifted apart: three different versions, a plugin whose only server was
`localhost:3001`, and "29 MCP tools" on manifests that point at a hosted
server listing 26. A directory scan fails on the first, an installer gets a
dead connector from the second, and the third promises tools no hosted client
can see.

The version's source of truth is the MCP server's own `package.json`, because
that is the value the running server reports on `/health`.
"""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

from tests.manifest_helpers import manifest_names, withheld_names

ROOT = Path(__file__).resolve().parent.parent
PLUGIN_NAME = "healthclaw-guardrails"
REGISTRY_SCHEMA = (
    "https://static.modelcontextprotocol.io/schemas/2025-12-11/"
    "server.schema.json")
REGISTRY_DESCRIPTION_MAX = 100
# The keyless demo: the plugin and gemini extension default to it, and it is
# the one server.json remote that must not require a credential.
DEMO_URL = "https://mcp-demo-production-ee2c.up.railway.app/mcp"

_LOOPBACK = re.compile(r"localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\]", re.I)
# A text match, not a parser: "29 tools", "29 MCP tools", "29-tool",
# "29 MCP-tools". It misses a word between the number and "tools" ("29 hosted
# tools"), a spelled-out number ("twenty-nine tools") and a number after the
# word ("tools: 29"). Those still drift silently.
_STATED_COUNT = re.compile(r"\b(\d+)[\s-]+(?:MCP[\s-]+)?tools?\b", re.I)


def _load(rel: str) -> dict:
    return json.loads((ROOT / rel).read_text(encoding="utf-8"))


def _marketplace_entry() -> dict:
    # Selected by name: the marketplace also lists a plugin from another
    # repository, which versions on its own schedule.
    entries = [p for p in _load(".claude-plugin/marketplace.json")["plugins"]
               if p["name"] == PLUGIN_NAME]
    assert len(entries) == 1, f"expected one {PLUGIN_NAME} marketplace entry"
    return entries[0]


def _plugin_server_urls() -> dict[str, str]:
    """Every MCP server URL the plugin declares, labelled by file.

    The plugin root is the repository root, so the root `.mcp.json` ships
    with the plugin alongside `plugin.json`'s inline servers. Each file is
    read on its own, not as the merged view: a same-named `plugin.json` entry
    replaces a `.mcp.json` one at run time, but a directory scan reads the
    declarations and still reports the host that was replaced.
    """
    return {f"{rel} server {name!r}": cfg.get("url", "")
            for rel in (".mcp.json", ".claude-plugin/plugin.json")
            for name, cfg in _load(rel).get("mcpServers", {}).items()}


def _descriptions() -> dict[str, str]:
    return {
        "server.json": _load("server.json")["description"],
        "gemini-extension.json": _load("gemini-extension.json")["description"],
        ".claude-plugin/plugin.json":
            _load(".claude-plugin/plugin.json")["description"],
        ".claude-plugin/marketplace.json": _marketplace_entry()["description"],
    }


def test_every_manifest_carries_the_mcp_server_version():
    """MUTATION: set each source's version to "9.9.9", one at a time ->
    red naming that source: pyproject.toml, server.json,
    gemini-extension.json, plugin.json, marketplace metadata, marketplace
    plugin entry.
    """
    source = _load("services/agent-orchestrator/package.json")["version"]
    marketplace = _load(".claude-plugin/marketplace.json")
    stated = {
        "pyproject.toml": tomllib.loads(
            (ROOT / "pyproject.toml").read_text())["project"]["version"],
        "server.json": _load("server.json")["version"],
        "gemini-extension.json": _load("gemini-extension.json")["version"],
        ".claude-plugin/plugin.json":
            _load(".claude-plugin/plugin.json")["version"],
        ".claude-plugin/marketplace.json metadata":
            marketplace["metadata"]["version"],
        ".claude-plugin/marketplace.json plugin entry":
            _marketplace_entry()["version"],
    }
    stale = {name: v for name, v in stated.items() if v != source}
    assert not stale, (
        f"the MCP server's package.json says {source}; these disagree: {stale}")


def test_no_manifest_points_an_installer_at_a_loopback_url():
    """MUTATION: put `http://localhost:3001/mcp` back in plugin.json -> red.
    MUTATION: re-add a `http://localhost:3001/mcp` server to .mcp.json -> red.
    MUTATION: gemini-extension.json `httpUrl` to a localhost URL -> red.
    MUTATION: server.json demo remote to `http://localhost:3001/mcp` -> red.
    MUTATION: `_plugin_server_urls()` returns {} -> red (nothing examined).

    `.mcp.json` may legitimately declare no server, so only the three files
    that must point an installer somewhere are required to contribute a URL.
    """
    urls = _plugin_server_urls()
    urls.update((f"gemini server {name!r}", cfg.get("httpUrl", ""))
                for name, cfg in _load("gemini-extension.json")["mcpServers"].items())
    urls.update((f"server.json remote {i}", remote["url"])
                for i, remote in enumerate(_load("server.json")["remotes"]))
    for source in (".claude-plugin/plugin.json", "gemini", "server.json"):
        assert any(where.startswith(source) for where in urls), (
            f"examined {len(urls)} URLs and none came from {source}: {urls}")
    assert all(urls.values()), f"a manifest server has no URL: {urls}"
    loopback = {where: url for where, url in urls.items()
                if _LOOPBACK.search(url)}
    assert not loopback, (
        f"an installer cannot reach a loopback address: {loopback}. A local "
        "stack is a documented alternative "
        "(docs/plugin-desktop-verification.md), not a shipped default.")


def test_a_stated_tool_count_is_the_count_a_hosted_client_lists():
    """MUTATION: put "with 29 MCP tools" back in plugin.json -> red.
    MUTATION: "29-tool" in the marketplace entry's description -> red.
    MUTATION: "29 MCP-tools" in gemini-extension.json's description -> red.
    MUTATION: "29 tools" in server.json's description -> red.
    MUTATION: `manifest_names()` returns an empty set -> red (hosted > 0).
    MUTATION: gemini-extension.json description set to "" -> red.

    These manifests all point at hosted servers, which withhold the privileged
    and flag-gated tools, so the catalogue total is the wrong number for them.
    Stating no number at all passes, and is what cannot drift. The match is
    textual; see `_STATED_COUNT` for the phrasings it does not catch.
    """
    hosted = len(manifest_names() - withheld_names())
    assert hosted > 0, "the catalogue parse found no hosted tools"
    descriptions = _descriptions()
    assert all(descriptions.values()), (
        f"a manifest description is empty, so nothing was read: {descriptions}")
    wrong = {where: claimed
             for where, text in descriptions.items()
             for claimed in _STATED_COUNT.findall(text)
             if int(claimed) != hosted}
    assert not wrong, (
        f"a hosted session lists {hosted} tools; these descriptions state "
        f"another number: {wrong}")


def test_the_catalogue_count_is_the_number_of_registered_tools():
    """MUTATION: set `tool_count` to 28 in adapters/tools.manifest.json -> red."""
    manifest = _load("adapters/tools.manifest.json")
    assert manifest["tool_count"] == len(manifest["tools"]) == len(
        manifest_names())


def test_server_json_fits_the_registry_and_marks_locked_remotes():
    """MUTATION: drop `isRequired` from the last remote's Authorization
    header -> red. MUTATION: pad the description past 100 characters -> red.
    MUTATION: give the demo remote a required header -> red.
    MUTATION: move the demo remote last, then give it a required header -> red.

    The registry rejects a description over 100 characters. The remote at
    `DEMO_URL` (selected by URL, not position) is the keyless demo; every other remote is declared as requiring a
    bearer, and a remote listed without that header reads as one anybody can
    add. Whether a deployment actually refuses a request without one is not
    observable from this repository.
    """
    server = _load("server.json")
    assert server["$schema"] == REGISTRY_SCHEMA
    assert 1 <= len(server["description"]) <= REGISTRY_DESCRIPTION_MAX

    demo = [r for r in server["remotes"] if r["url"] == DEMO_URL]
    assert len(demo) == 1, f"expected one remote at the demo URL {DEMO_URL}"
    locked = [r for r in server["remotes"] if r["url"] != DEMO_URL]
    assert not [h for h in demo[0].get("headers", []) if h.get("isRequired")], (
        f"{DEMO_URL} is the keyless demo and must not require a header")
    assert locked, "expected at least one credentialed remote"
    for remote in server["remotes"]:
        assert remote["type"] == "streamable-http"
        assert remote["url"].startswith("https://")
    for remote in locked:
        auth = [h for h in remote.get("headers", [])
                if h["name"] == "Authorization"]
        assert len(auth) == 1 and auth[0].get("isRequired") is True \
            and auth[0].get("isSecret") is True, (
                f"{remote['url']} needs a bearer but does not say so")
