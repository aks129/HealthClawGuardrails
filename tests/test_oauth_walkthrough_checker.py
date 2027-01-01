"""The walkthrough's A8 checker judges answers by content, and says why it fails.

The checker is the Python heredoc inside
`services/agent-orchestrator/qa/oauth-walkthrough.sh`. These tests run that
exact source with its two network exits replaced: `post` (every MCP call)
answers from a canned synthetic tenant, and `subprocess` answers the one
`/health` request. Nothing reaches a host.

Each red case is one change to an otherwise green tenant, and asserts which
rows fail and why, so a check that stops working turns its own test red rather
than being masked by another row failing for a different reason.
"""
import copy
import json
import re
import types

import pytest

from tests.test_oauth_walkthrough_script_parses import SCRIPT, _embedded_checker

ENGINE = "http://engine.internal.example:8080/fhir"
ISSUER = "https://app.example.test"
TENANT = "synthetic-demo-tenant"
PID = "pt-synth-1"
BP = "85354-9"
TOOLS = ["fhir_search", "fhir_read", "search", "fetch", "care_gaps"]
ROW = re.compile(r"^  (\S.*?)\s{2,}(PASS|FAIL)\s{2,}(.*)$")


def _bp(n, day):
    return {"resourceType": "Observation", "id": f"bp-{n}", "status": "final",
            "subject": {"reference": f"Patient/{PID}"},
            "code": {"coding": [{"system": "http://loinc.org", "code": BP}]},
            "component": [{"code": {"coding": [{"code": "8480-6"}]}, "valueQuantity": {"value": 120}}],
            "effectiveDateTime": f"2026-01-{day:02d}T08:00:00Z"}


class FakeServer:
    """A synthetic one-patient tenant answering the walkthrough's calls."""

    def __init__(self):
        self.patients = [{"resourceType": "Patient", "id": PID, "gender": "unknown"}]
        self.obs = [_bp(1, 3), _bp(2, 4), _bp(3, 5),
                    {"resourceType": "Observation", "id": "glu-1", "status": "final",
                     "subject": {"reference": f"Patient/{PID}"},
                     "code": {"coding": [{"system": "http://loinc.org", "code": "2339-0"}]},
                     "effectiveDateTime": "2026-01-06T08:00:00Z"}]
        self.tools = list(TOOLS)
        self.list_extra, self.tool_extra, self.list_message = {}, {}, None
        self.calls = []  # (tool, arguments) for every tools/call, in order
        # Per-test changes: data[tool](args, data) -> data, and
        # result[tool](args, result) -> result, and message[tool](args) -> msg.
        self.data_hooks, self.result_hooks, self.message_hooks = {}, {}, {}
        self.health = '{"status": "ok"}'

    def bundle(self, resources, total=None):
        return {"resourceType": "Bundle", "type": "searchset",
                "total": len(resources) if total is None else total,
                "entry": [{"resource": copy.deepcopy(r)} for r in resources]}

    def answer(self, name, args):
        if name == "fhir_search":
            if args["resource_type"] == "Patient":
                return self.bundle(self.patients)
            got = [o for o in self.obs if o["subject"]["reference"] == args["patient"]]
            if "code" in args:
                got = [o for o in got if args["code"] in [c["code"] for c in o["code"]["coding"]]]
            return self.bundle(got)
        if name == "fhir_read":
            pool = self.patients if args["resource_type"] == "Patient" else self.obs
            return copy.deepcopy(next(r for r in pool if r["id"] == args["resource_id"]))
        if name == "search":
            return {"results": [{"id": f"Observation/{o['id']}", "title": "Observation"}
                                for o in self.obs]}
        if name == "fetch":
            rtype, rid = args["id"].split("/", 1)
            rec = next(o for o in self.obs if o["id"] == rid)
            return {"id": args["id"], "title": rtype, "text": json.dumps(rec)}
        if name == "care_gaps":
            return {"gaps": [{"rule": "bp-screening", "evaluated": True,
                              "citation": "Synthetic guideline 2026, section 1"}]}
        raise AssertionError(f"the checker called a tool the fake does not serve: {name}")

    def post(self, payload):
        if payload["method"] == "tools/list":
            if self.list_message is not None:
                return "200", json.dumps(self.list_message)
            result = {"tools": [{"name": n, **self.tool_extra} for n in self.tools], **self.list_extra}
            return "200", json.dumps({"jsonrpc": "2.0", "id": payload["id"], "result": result})
        name, args = payload["params"]["name"], payload["params"]["arguments"]
        self.calls.append((name, args))
        if name in self.message_hooks:
            return "200", json.dumps(self.message_hooks[name](args))
        data = self.answer(name, args)
        if name in self.data_hooks:
            data = self.data_hooks[name](args, data)
        result = {"content": [{"type": "text", "text": json.dumps(data, indent=2)}]}
        if name in self.result_hooks:
            result = self.result_hooks[name](args, result)
        return "200", json.dumps({"jsonrpc": "2.0", "id": payload["id"], "result": result})

    def run(self, cmd, **_kw):
        assert cmd[0] == "curl" and cmd[-1].endswith("/health"), "only /health may leave the checker"
        return types.SimpleNamespace(stdout=(self.health + "\n200").encode(), returncode=0)


@pytest.fixture
def server():
    return FakeServer()


@pytest.fixture
def run_checker(monkeypatch, tmp_path, capsys):
    """Exec the embedded checker against a fake server; (exit, rows, stdout, table)."""
    def go(server, engine=ENGINE, tenant=TENANT):
        for k, v in {"WT_MCP_URL": "https://mcp.example.test/mcp", "WT_TOKEN": "synthetic-token",
                     "WT_SID": "synthetic-session", "WT_ENGINE_BASE": engine, "WT_ISSUER": ISSUER,
                     "WT_TENANT": tenant, "WT_TABLE": str(tmp_path / "table.txt")}.items():
            monkeypatch.setenv(k, v)
        ns = {"__name__": "walkthrough_checker"}
        exec(compile(_embedded_checker(SCRIPT.read_text()), "PY_TOOLS", "exec"), ns)
        ns["post"] = server.post
        ns["subprocess"] = types.SimpleNamespace(run=server.run)
        code = ns["main"]()
        out = capsys.readouterr().out
        rows = {m.group(1).rstrip(): (m.group(2), m.group(3))
                for m in map(ROW.match, out.splitlines()) if m}
        table = tmp_path / "table.txt"
        return code, rows, out, table.read_text() if table.exists() else ""
    return go


def failed(rows):
    return {name for name, (verdict, _) in rows.items() if verdict == "FAIL"}


def test_the_extracted_checker_is_the_real_one(monkeypatch):
    source = _embedded_checker(SCRIPT.read_text())
    assert source.strip(), "the PY_TOOLS heredoc is empty"
    for k in ("WT_MCP_URL", "WT_TOKEN", "WT_SID"):
        monkeypatch.setenv(k, "synthetic")
    ns = {"__name__": "walkthrough_checker"}
    exec(compile(source, "PY_TOOLS", "exec"), ns)
    assert callable(ns.get("main")), "the heredoc no longer defines main()"


def test_a_healthy_tenant_passes_every_row(server, run_checker):
    code, rows, out, table = run_checker(server)
    assert code == 0, out
    assert failed(rows) == set(), out
    assert set(TOOLS) <= set(rows)
    assert {"blood-pressure readings", "/health", "engine address"} <= set(rows)
    assert all(verdict == "PASS" for verdict, _ in rows.values())
    assert "5 tools listed, 5 tool rows, 0 rows failed" in out
    assert table.strip() and "PASS" in table


def test_an_engine_address_in_an_answer_fails(server, run_checker):
    def leak(args, data):
        data["url"] = ENGINE + "/Observation/bp-1"
        return data
    server.data_hooks["fetch"] = leak
    code, rows, out, _ = run_checker(server)
    assert code == 1
    assert failed(rows) == {"fetch", "engine address"}, out
    assert "carries the engine base URL at result.content[].text<json>.url" in rows["fetch"][1]


def test_is_error_fails_the_tool(server, run_checker):
    server.result_hooks["care_gaps"] = lambda args, r: {**r, "isError": True}
    code, rows, out, _ = run_checker(server)
    assert code == 1
    assert failed(rows) == {"care_gaps"}, out
    assert "isError" in rows["care_gaps"][1]


def test_a_json_rpc_error_fails_the_tool(server, run_checker):
    server.message_hooks["fhir_read"] = lambda args: {
        "jsonrpc": "2.0", "id": 30, "error": {"code": -32603, "message": "Internal error"}}
    code, rows, out, _ = run_checker(server)
    assert code == 1
    assert failed(rows) == {"fhir_read"}, out
    assert "JSON-RPC error -32603" in rows["fhir_read"][1]


def test_generic_error_text_fails_the_tool(server, run_checker):
    # The MCP server's own catch-all shape (src/mcp-tool-result.ts).
    server.data_hooks["care_gaps"] = lambda args, data: {"error": {
        "resourceType": "OperationOutcome",
        "issue": [{"severity": "error", "code": "exception",
                   "details": {"text": "The tool could not complete the request."}}]}}
    code, rows, out, _ = run_checker(server)
    assert code == 1
    assert failed(rows) == {"care_gaps"}, out
    assert "generic error text (could not complete the request)" in rows["care_gaps"][1]


def test_a_plain_error_string_fails_the_tool(server, run_checker):
    server.data_hooks["care_gaps"] = lambda args, data: {"error": "$care-gaps failed with status 502"}
    code, rows, out, _ = run_checker(server)
    assert failed(rows) == {"care_gaps"}, out
    assert "generic error text (failed with status)" in rows["care_gaps"][1]


def test_a_record_that_mentions_an_error_is_not_an_error(server, run_checker):
    # Clinical free text is a record, not an error: it must not fail the tool.
    for o in server.obs:
        o["note"] = [{"text": "Cuff inflation failed with status light; repeated, something went wrong"}]
    code, rows, out, _ = run_checker(server)
    assert code == 0, out
    assert failed(rows) == set(), out


def test_fetch_answering_another_id_fails(server, run_checker):
    server.data_hooks["fetch"] = lambda args, data: {**data, "id": "Observation/another-id"}
    code, rows, out, _ = run_checker(server)
    assert code == 1
    assert failed(rows) == {"fetch"}, out
    assert "fetch answered a different id than it was given" in rows["fetch"][1]


def test_search_and_fhir_search_disagreeing_fails(server, run_checker):
    server.data_hooks["search"] = lambda args, data: {"results": data["results"][:-1]}
    code, rows, out, _ = run_checker(server)
    assert code == 1
    assert failed(rows) == {"search"}, out
    assert "3 ids, fhir_search found 4: the two disagree" in rows["search"][1]


def _by_code(hook):
    def wrapped(args, data):
        return hook(data) if "code" in args else data
    return wrapped


def test_readings_at_the_cap_fail(server, run_checker):
    def at_cap(data):
        first = data["entry"][0]["resource"]
        data["entry"] = [{"resource": {**first, "id": f"bp-cap-{i}"}} for i in range(50)]
        data["total"] = 50
        return data
    server.data_hooks["fhir_search"] = _by_code(at_cap)
    code, rows, out, _ = run_checker(server)
    assert code == 1
    assert failed(rows) == {"blood-pressure readings"}, out
    assert f"code {BP}: at the 50-entry cap" in rows["blood-pressure readings"][1]


def test_total_differing_from_entries_fails(server, run_checker):
    server.data_hooks["fhir_search"] = _by_code(lambda data: {**data, "total": 10})
    code, rows, out, _ = run_checker(server)
    assert code == 1
    assert failed(rows) == {"blood-pressure readings"}, out
    assert f"code {BP}: 3 of 10 readings returned" in rows["blood-pressure readings"][1]


def test_a_missing_citation_fails(server, run_checker):
    server.data_hooks["care_gaps"] = lambda args, data: {"gaps": [{"rule": "bp-screening", "evaluated": True}]}
    code, rows, out, _ = run_checker(server)
    assert code == 1
    assert failed(rows) == {"care_gaps"}, out
    assert "no recommendation carries a guideline citation" in rows["care_gaps"][1]


def test_undated_readings_by_code_fail(server, run_checker):
    def undate(data):
        del data["entry"][0]["resource"]["effectiveDateTime"]
        return data
    server.data_hooks["fhir_search"] = _by_code(undate)
    code, rows, out, _ = run_checker(server)
    assert code == 1
    assert failed(rows) == {"blood-pressure readings"}, out
    assert f"code {BP}: 1 readings carry no effectiveDateTime" in rows["blood-pressure readings"][1]


def test_an_undated_observation_in_the_patient_list_fails(server, run_checker):
    del server.obs[3]["effectiveDateTime"]
    code, rows, out, _ = run_checker(server)
    assert code == 1
    assert failed(rows) == {"fhir_search"}, out
    assert "1 of 4 Observations carry no effectiveDateTime" in rows["fhir_search"][1]


def test_a_paged_tool_list_fails(server, run_checker):
    server.list_extra = {"nextCursor": "page-2"}
    code, rows, out, _ = run_checker(server)
    assert code == 1
    assert failed(rows) == {"tools/list"}, out
    assert "answered in pages" in rows["tools/list"][1]


def test_a_short_tenant_id_says_the_scan_did_not_run(server, run_checker):
    code, rows, out, _ = run_checker(server, tenant="ab")
    assert code == 1
    assert failed(rows) == {"tenant id in a URL"}, out
    assert "not scanned" in rows["tenant id in a URL"][1]


def test_a_listed_tool_with_no_fixture_fails(server, run_checker):
    server.tools.append("extra_tool")
    code, rows, out, _ = run_checker(server)
    assert code == 1
    assert failed(rows) == {"extra_tool"}, out
    assert "listed, but no fixture here" in rows["extra_tool"][1]
    assert "extra_tool" not in [name for name, _ in server.calls], "an unreviewed tool was called"


def test_a_fixture_whose_tool_is_not_listed_fails(server, run_checker):
    server.tools.remove("care_gaps")
    code, rows, out, _ = run_checker(server)
    assert code == 1
    assert failed(rows) == {"care_gaps"}, out
    assert "has a fixture, but the server does not list it" in rows["care_gaps"][1]


def test_an_unset_engine_address_fails_rather_than_skips(server, run_checker):
    code, rows, out, _ = run_checker(server, engine="")
    assert code == 1
    assert failed(rows) == {"engine address"}, out
    assert "ENGINE_BASE_URL is not set" in rows["engine address"][1]


def test_an_engine_address_in_health_fails(server, run_checker):
    server.health = json.dumps({"status": "ok", "fhirBaseUrl": ENGINE})
    code, rows, out, _ = run_checker(server)
    assert code == 1
    assert failed(rows) == {"/health"}, out
    assert "carries the engine base URL at fhirBaseUrl" in rows["/health"][1]


def test_an_engine_address_in_the_tool_list_fails(server, run_checker):
    server.tool_extra = {"description": f"Reads records from {ENGINE}"}
    code, rows, out, _ = run_checker(server)
    assert code == 1
    assert failed(rows) == {"tools/list", "engine address"}, out
    assert "carries the engine base URL at result.tools[].description" in rows["tools/list"][1]


def test_a_tool_list_that_is_not_a_list_fails(server, run_checker):
    server.list_message = {"jsonrpc": "2.0", "id": 20, "error": {"code": -32601}}
    code, rows, out, _ = run_checker(server)
    assert code == 1
    assert "tools/list did not answer a tool list" in out
    assert server.calls == []


def test_the_tenant_id_inside_a_url_fails(server, run_checker):
    def tenant_url(args, data):
        data["url"] = f"https://app.example.test/t/{TENANT}/Observation/bp-1"
        return data
    server.data_hooks["fetch"] = tenant_url
    code, rows, out, _ = run_checker(server)
    assert code == 1
    assert failed(rows) == {"fetch", "engine address"}, out
    assert "carries the tenant id in a URL at result.content[].text<json>.url" in rows["fetch"][1]


def test_no_patient_fails_every_row_that_needs_one(server, run_checker):
    server.patients = []
    code, rows, out, _ = run_checker(server)
    assert code == 1
    assert failed(rows) == {"fhir_search", "fhir_read", "search", "fetch", "care_gaps",
                            "blood-pressure readings"}, out
    assert "no Patient in the sample records" in rows["fhir_search"][1]


def test_no_observation_fails_every_row_that_needs_one(server, run_checker):
    server.obs = []
    code, rows, out, _ = run_checker(server)
    assert code == 1
    assert failed(rows) == {"fhir_search", "fhir_read", "search", "fetch",
                            "blood-pressure readings"}, out
    assert "no Observation for the sample patient" in rows["fhir_search"][1]


def test_care_gaps_names_no_subject_on_a_one_patient_tenant(server, run_checker):
    run_checker(server)
    assert [a for n, a in server.calls if n == "care_gaps"] == [{}]


def test_care_gaps_names_the_subject_on_a_multi_patient_tenant(server, run_checker):
    server.patients.append({"resourceType": "Patient", "id": "pt-synth-2", "gender": "unknown"})
    code, rows, out, _ = run_checker(server)
    assert [a for n, a in server.calls if n == "care_gaps"] == [{"subject": f"Patient/{PID}"}]
    assert code == 0, out
    assert rows["care_gaps"][1].startswith("subject named")


def test_a_care_gap_rule_not_evaluated_fails(server, run_checker):
    server.data_hooks["care_gaps"] = lambda args, data: {"gaps": [
        {"rule": "bp-screening", "evaluated": False, "citation": "Synthetic guideline 2026"}]}
    code, rows, out, _ = run_checker(server)
    assert code == 1
    assert failed(rows) == {"care_gaps"}, out
    assert "the check says it was not evaluated" in rows["care_gaps"][1]


MARKERS = ["QZX-Marker Name 7731", "QZX-marker note 8842", "QZX-marker display 9953",
           "QZX marker key 1064", "QZX-marker-code-with-content 2175", "QZX-err-code 3286"]


def test_record_content_never_reaches_stdout_or_the_table(server, run_checker):
    name, note, display, key, code_text, err_code = MARKERS
    server.patients[0]["name"] = [{"text": name, "family": name}]
    for o in server.obs:
        o["note"] = [{"text": note}]
        o["code"]["coding"][0]["display"] = display
        # A server-supplied key that is record content, on a path that leaks,
        # so the checker has to print where the leak is.
        o[key] = {"link": ENGINE + "/Observation/" + o["id"]}
    # A reading marked by its systolic component under a code that is content.
    server.obs.append({**_bp(4, 7), "id": "bp-4",
                       "code": {"coding": [{"code": code_text, "display": display}]}})
    real_read = server.answer
    server.message_hooks["fhir_read"] = lambda args: (
        {"jsonrpc": "2.0", "id": 30, "error": {"code": err_code, "message": note}}
        if args["resource_type"] == "Observation"
        else {"jsonrpc": "2.0", "id": 30, "result": {"content": [
            {"type": "text", "text": json.dumps(real_read("fhir_read", args))}]}})

    code, rows, out, table = run_checker(server)
    assert code == 1
    # The run reached the places that print paths, codes and error codes.
    assert "engine address" in failed(rows), out
    assert "<key>" in rows["fhir_search"][1], out
    assert "<code>" in rows["blood-pressure readings"][1], out
    assert "JSON-RPC error" in rows["fhir_read"][1], out
    for marker in MARKERS:
        for fragment in (marker, marker.rsplit(" ", 1)[-1]):  # whole, and its unique number
            assert fragment not in out, f"record content {fragment!r} reached stdout"
            assert fragment not in table, f"record content {fragment!r} reached the table"
