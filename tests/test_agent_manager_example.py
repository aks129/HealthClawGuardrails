"""examples/agent-manager-healthclaw: the parts of it that can drift from this repository.

The example is a reference example and is not run in CI (it needs Agent Manager). What can go quietly wrong
without a running platform is checked here: the platform Dockerfile falling behind the upstream one, the MCP
allow-list naming a tool that no longer exists, the manifest and README disagreeing with the files they point
at, a secret-looking value committed, and a script that no longer parses.

What this does NOT show: that Agent Manager accepts the manifest or the scripts' API calls, or that any proxy,
policy or evaluator works. Those were run live against Agent Manager; the evidence is in the pull request.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
EX = REPO / "examples" / "agent-manager-healthclaw"
UPSTREAM_DOCKERFILE = REPO / "deploy" / "careagents" / "Dockerfile"
PLATFORM_DOCKERFILE = EX / "careagents" / "Dockerfile.platform"


def _scan_nonempty(paths, label):
    paths = list(paths)
    assert paths, f"{label}: scanned nothing, so a pass would mean nothing"
    return paths


# --- the platform Dockerfile is the upstream one plus a non-root user --------

def _strip_platform(text: str) -> str:
    """The platform Dockerfile with its header and its NON-ROOT block removed."""
    lines = text.splitlines(keepends=True)
    start = next(i for i, ln in enumerate(lines) if ln.startswith("FROM "))
    body = "".join(lines[start:])
    block = re.search(r"\n# NON-ROOT:.*?\nUSER 10001\n", body, re.S)
    assert block, "the NON-ROOT block is missing"
    return body[:block.start()] + "\n" + body[block.end():].lstrip("\n")


def _from_onwards(text: str) -> str:
    lines = text.splitlines(keepends=True)
    return "".join(lines[next(i for i, ln in enumerate(lines) if ln.startswith("FROM ")):])


def test_the_platform_dockerfile_is_the_upstream_one_plus_a_non_root_user():
    """The upstream CMD carries pinned tuning (thread count, role dispatch, the access-log format); a copy that
    drifts would run a different server from the one Railway runs. MUTATION: change `--threads 8` in
    Dockerfile.platform -> red; delete a line of the upstream Dockerfile's CMD -> red."""
    stripped = _strip_platform(PLATFORM_DOCKERFILE.read_text())
    assert stripped.split() == _from_onwards(UPSTREAM_DOCKERFILE.read_text()).split(), (
        "Dockerfile.platform differs from deploy/careagents/Dockerfile beyond the NON-ROOT block; "
        "update it with the upstream change")


def test_the_platform_dockerfile_ends_as_a_non_root_user_before_it_starts():
    lines = [ln.strip() for ln in PLATFORM_DOCKERFILE.read_text().splitlines()
             if ln.strip() and not ln.lstrip().startswith("#")]
    users = [(i, ln) for i, ln in enumerate(lines) if ln.startswith("USER ")]
    assert users, "no USER instruction: Agent Manager refuses an image that runs as root"
    last_i, last = users[-1]
    assert last.split()[1] not in ("root", "0"), last
    assert last_i < max(i for i, ln in enumerate(lines) if ln.startswith("CMD ")), "USER must come before CMD"
    assert not any(ln.startswith("USER ") for ln in
                   [ln.strip() for ln in UPSTREAM_DOCKERFILE.read_text().splitlines()]), (
        "upstream now sets a USER; Dockerfile.platform may no longer be needed")


# --- the manifest -----------------------------------------------------------

def _manifest() -> dict:
    yaml = pytest.importorskip("yaml")
    # Placeholders are substituted by 06-careagents-internal.sh; read them as plain strings here.
    return yaml.safe_load((EX / "careagents" / "careagents.agent.yaml").read_text())


def test_the_manifest_points_at_files_that_exist_and_runs_one_container():
    spec = _manifest()["spec"]
    build = spec["build"]
    assert build["type"] == "docker"
    assert (REPO / build["docker"]["dockerfilePath"].lstrip("/")).is_file()
    assert (REPO / spec["inputInterface"]["schema"]["path"].lstrip("/")).is_file()
    env = {e["key"]: e for e in spec["configurations"]["env"]}
    assert env["CARE_ROLE"]["value"] == "all", "the platform gives an agent one container; the worker needs CARE_ROLE=all"
    for secret in ("HEALTHCLAW_MINT_SECRET", "SECRET_KEY"):
        assert env[secret].get("isSensitive") is True, f"{secret} must be stored as a secret"
    assert spec["configurations"]["enableAutoInstrumentation"] is True
    mapped = {v["name"] for m in spec["modelConfig"] for v in m["environmentVariables"]}
    assert mapped == {"ANTHROPIC_BASE_URL", "ANTHROPIC_API_KEY"}


def test_the_role_the_manifest_asks_for_is_one_the_image_dispatches_on():
    script = UPSTREAM_DOCKERFILE.read_text().replace("\\\n", "")
    assert re.search(r"\ball\) exec python -m careagents\.supervisor", script)


# --- the MCP allow-list ---------------------------------------------------------

def _shell_assignment(script: Path, name: str) -> str:
    match = re.search(rf"^{name}='(\[.*?\])'", script.read_text(), re.M)
    assert match, f"{name} not found in {script.name}"
    return match.group(1)


def test_every_allowed_mcp_tool_exists_and_no_write_tool_is_allowed():
    """MUTATION: add "fhir_commit_write" to ALLOW in 04-mcp-proxy.sh -> red; add "no_such_tool" -> red."""
    allow = json.loads(_shell_assignment(EX / "04-mcp-proxy.sh", "ALLOW"))
    manifest = json.loads((REPO / "adapters" / "tools.manifest.json").read_text())
    tools = {t["name"] for t in _scan_nonempty(manifest["tools"], "tool manifest")}
    assert allow and set(allow) <= tools, sorted(set(allow) - tools)
    must_not = {"fhir_propose_write", "fhir_commit_write", "action_commit", "rx_transfer_request", "curatr_apply_fix",
                "questionnaire_extract", "fhir_get_token", "fhir_seed", "shl_generate"}
    assert not (set(allow) & must_not), sorted(set(allow) & must_not)


def test_the_scopes_in_the_script_cover_every_manifest_tool_exactly_once():
    """An unbound tool is open to any authenticated caller. MUTATION: drop a tool from one scope list -> red."""
    text = (EX / "04-mcp-proxy.sh").read_text()
    lists = re.findall(r"ensure_scope \w+\s+\"[^\"]*\"\s+'(\[.*?\])'", text)
    assert len(lists) == 5, lists
    bound = [t for lst in lists for t in json.loads(lst)]
    manifest = json.loads((REPO / "adapters" / "tools.manifest.json").read_text())
    tools = {t["name"] for t in manifest["tools"]}
    assert sorted(bound) == sorted(tools), (sorted(tools - set(bound)), sorted(set(bound) - tools))
    assert len(bound) == len(set(bound)), "a tool is in two scopes"


# --- the README section, and the evaluators ------------------------------------------

def test_the_top_readme_has_works_with_directly_before_the_conformance_section():
    readme = (REPO / "README.md").read_text()
    heads = [ln for ln in readme.splitlines() if ln.startswith("## ")]
    i = heads.index("## Works with")
    assert heads[i + 1] == "## Prove it: guardrail conformance"
    section = readme.split("## Works with\n", 1)[1].split("\n## ", 1)[0]
    assert "| Platform | What it adds | Example |" in section.splitlines()
    assert "WSO2 Agent Manager" in section
    assert "(examples/agent-manager-healthclaw/)" in section


def test_each_registered_evaluator_has_its_file_and_a_matching_identifier():
    registry = json.loads((EX / "evaluators" / "registry.json").read_text())
    for entry in _scan_nonempty(registry, "evaluator registry"):
        source = (EX / "evaluators" / entry["file"]).read_text()
        assert f'@evaluator("{entry["identifier"]}"' in source, entry["identifier"]
        assert entry["identifier"].startswith("careagents-"), "custom evaluators are organisation-wide: keep the prefix"


# --- hygiene --------------------------------------------------------------------------

def _example_files():
    return _scan_nonempty(
        [p for p in EX.rglob("*") if p.is_file() and ".state" not in p.parts and p.suffix != ".pyc"], "example files")


def test_no_secret_looking_value_is_committed_in_the_example():
    """MUTATION: put `sk-ant-api03-abcdefghijklmnopqrstuvwxyz` in a script -> red."""
    pattern = re.compile(
        r"sk-ant-[A-Za-z0-9_-]{16,}|sk-[A-Za-z0-9]{32,}|AKIA[0-9A-Z]{16}|eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}"
        r"|(?:SECRET|TOKEN|PASSWORD|API_KEY)=[A-Za-z0-9+/_-]{20,}")
    hits = [f"{p.relative_to(REPO)}: {m.group(0)[:20]}" for p in _example_files()
            for m in [pattern.search(p.read_text(errors="ignore"))] if m]
    assert not hits, hits


def test_the_env_example_has_no_filled_in_secret():
    for line in (EX / ".env.example").read_text().splitlines():
        key, _, value = line.partition("=")
        if key in ("HEALTHCLAW_MINT_SECRET", "HEALTHCLAW_MCP_TOKEN", "ANTHROPIC_API_KEY", "AMP_CLIENT_SECRET"):
            assert value.strip() == "", f"{key} must be empty in .env.example"


def test_every_published_port_is_bound_to_loopback_or_the_k3d_bridge():
    """The k3d override publishes the mock model on the k3d bridge address so the gateway pod can reach it; that
    address is on the container VM's private bridge, not on the host's network. Everything else is 127.0.0.1.
    MUTATION: change "127.0.0.1:${CARE_HOST_PORT..." to "0.0.0.0:..." -> red."""
    yaml = pytest.importorskip("yaml")
    published = []
    for name in ("careagents/docker-compose.yml", "careagents/docker-compose.k3d.yml",
                 "careagents/docker-compose.healthclaw.yml", "healthclaw/docker-compose.yml",
                 "healthclaw/docker-compose.k3d.yml", "edge/docker-compose.yml", "edge/docker-compose.healthclaw.yml"):
        compose = yaml.safe_load((EX / name).read_text())
        for service in compose["services"].values():
            published += service.get("ports", [])
    published = _scan_nonempty(published, "published ports")
    assert all(p.startswith(("127.0.0.1:", "${K3D_GATEWAY_IP")) for p in published), published
    assert not any(p.startswith(("0.0.0.0", ":")) or p.count(":") == 1 for p in published), published


@pytest.mark.skipif(shutil.which("bash") is None, reason="needs bash")
def test_every_script_parses():
    scripts = _scan_nonempty(sorted(EX.glob("*.sh")) + sorted((EX / "edge").glob("*.sh")), "scripts")
    for script in scripts:
        result = subprocess.run(["bash", "-n", str(script)], capture_output=True, text=True)
        assert result.returncode == 0, f"{script.name}: {result.stderr}"


def test_the_trace_sampler_keeps_agent_runs_and_drops_the_queue_poll():
    pytest.importorskip("opentelemetry.sdk.trace")
    import importlib.util

    from opentelemetry import trace
    from opentelemetry.sdk.trace.sampling import Decision
    from opentelemetry.trace import SpanKind

    spec = importlib.util.spec_from_file_location(
        "careagents_amp_sampler", EX / "careagents" / "amp_bootstrap" / "careagents_amp_sampler.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    sampler = mod.agent_runs()

    def decide(name, kind, attributes=None, parent=None):
        return sampler.should_sample(parent, 1, name, kind, attributes or {}).decision

    # A poll outside any run starts no trace: an HTTP call or a query.
    assert decide("POST", SpanKind.CLIENT, {"http.url": "http://healthclaw:5000/command-center/api/runs/claim"}) \
        == Decision.DROP
    assert decide("connect", SpanKind.CLIENT, {"db.system": "sqlite"}) == Decision.DROP
    # An agent run starts one, and so does a model call on its own.
    assert decide("careagents.queue_run", SpanKind.INTERNAL) == Decision.RECORD_AND_SAMPLE
    assert decide("anthropic.chat", SpanKind.CLIENT, {"gen_ai.system": "Anthropic"}) == Decision.RECORD_AND_SAMPLE
    # Inside a run, a HealthClaw call follows its parent and stays in the trace.
    parent = trace.set_span_in_context(trace.NonRecordingSpan(trace.SpanContext(
        trace_id=1, span_id=2, is_remote=False, trace_flags=trace.TraceFlags(trace.TraceFlags.SAMPLED))))
    assert decide("GET", SpanKind.CLIENT, {"http.url": "http://healthclaw:5000/r6/fhir/Patient"}, parent) \
        == Decision.RECORD_AND_SAMPLE


def test_the_overlay_bootstrap_sets_the_sampler_then_runs_amp_instrumentation():
    boot = (EX / "careagents" / "amp_bootstrap" / "sitecustomize.py").read_text()
    assert boot.index("set_tracer_provider") < boot.index("import amp_instrumentation._bootstrap.sitecustomize")
    dockerfile = (EX / "careagents" / "Dockerfile.amp").read_text()
    assert "COPY amp_bootstrap/ /app/amp_bootstrap/" in dockerfile
    assert "ENV PYTHONPATH=/app/amp_bootstrap" in dockerfile
