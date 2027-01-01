"""The MCP tool catalogue as tests read it: every registered tool, and the
ones a hosted session withholds.

Shared by `test_docs_tool_catalogue_drift.py` and
`test_distribution_manifests.py`, so a change to how either set is parsed
shows up in both files' imports rather than turning one of them red from a
private helper it borrowed.

Source of truth is `adapters/tools.manifest.json`, which is generated from the
same catalogue the server serves, and `tools.ts` for the withheld names.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
MANIFEST = REPO_ROOT / "adapters" / "tools.manifest.json"
TOOLS_TS = (REPO_ROOT / "services" / "agent-orchestrator" / "src" / "tools.ts")


def manifest_names() -> set[str]:
    data = json.loads(MANIFEST.read_text())
    tools = data if isinstance(data, list) else data.get("tools", [])
    return {t["name"] for t in tools}


def privileged_names() -> set[str]:
    src = TOOLS_TS.read_text(encoding="utf-8")
    m = re.search(r"PRIVILEGED_TOOL_NAMES\s*=\s*new Set\(\[(.*?)\]\)", src,
                  re.S)
    assert m, "PRIVILEGED_TOOL_NAMES not found — did tools.ts move?"
    return set(re.findall(r'"([^"]+)"', m.group(1)))


def flag_gated_names() -> set[str]:
    """Tools withheld unless an env flag turns them on (off by default)."""
    src = TOOLS_TS.read_text(encoding="utf-8")
    m = re.search(r'SHL_GENERATE_TOOL_NAME\s*=\s*"([^"]+)"', src)
    assert m, "SHL_GENERATE_TOOL_NAME not found — did tools.ts move?"
    return {m.group(1)}


def withheld_names() -> set[str]:
    return privileged_names() | flag_gated_names()
