"""Creatinine level rules and censored lab values (#899). Synthetic data only.

Our physician advisor's ruling, for a single creatinine result:

- below 0.1 mg/dL (8.84 umol/L): not interpretable, usually a problem with
  the sample, never scored as low;
- above 10 mg/dL: "This result is very abnormal. Please contact your
  clinician today.", never skipped, dropped or folded into a generic line;
- above 25 mg/dL: the same message, marked implausible, never set aside;
- normal: "Your kidney function is normal."

And for any analyte: a result reported as a limit (">30.5", "<3.5", as a
Quantity comparator or as a string) is never scored as that number. It gets a
flag only when every value the limit allows would get the same flag, and both
engines read it the same way.
"""
from __future__ import annotations

import json
import pathlib
from datetime import datetime, timedelta, timezone

import pytest

from r6.brief.engine import build_labs, lab_levels
from r6.labs import creatinine, trend
from r6.labs.censored import CENSORED
from r6.labs.interpret import (NOT_INTERPRETABLE, UNIT_MISMATCH,
                               interpret_observation)
from r6.labs.report import (CONTACT_TODAY, KIDNEY_NORMAL, SAMPLE_CONTACT_TODAY,
                            build_consumer_summary,
                            build_interpretation_summary)
from r6.redaction import apply_redaction
from r6.voice import SAMPLE
from tests.test_careagents import cfg, svc  # noqa: F401  (pytest fixtures)

pytestmark = pytest.mark.extension

LOINC = "http://loinc.org"
CR, K, GLU = "2160-0", "2823-3", "2345-7"
T0 = datetime(2026, 9, 1, 8, 0, tzinfo=timezone.utc)


def _obs(code, value=None, unit="mg/dL", comparator=None, text=None,
         rid="o1", when=None, ref=None):
    o = {"resourceType": "Observation", "id": rid, "status": "final",
         "code": {"coding": [{"system": LOINC, "code": code}]}}
    if text is not None:
        o["valueString"] = text
    else:
        vq = {"value": value}
        if unit is not None:
            vq["unit"] = unit
        if comparator is not None:
            vq["comparator"] = comparator
        o["valueQuantity"] = vq
    if when is not None:
        o["effectiveDateTime"] = when
    if ref is not None:
        o["referenceRange"] = ref
    return o


def _line(obs):
    [line] = build_consumer_summary([interpret_observation(obs)])["lines"]
    return line


def test_the_advisors_words_are_pinned():
    assert CONTACT_TODAY == ("This result is very abnormal. Please contact "
                             "your clinician today.")
    assert KIDNEY_NORMAL == "Your kidney function is normal."


# --- the level rules, at every boundary, in both units ----------------------

BOUNDARIES = [
    # value, unit, flag (or the cause it is not scored for), contact today,
    # implausible
    (0.0999, "mg/dL", NOT_INTERPRETABLE, False, False),
    (0.1, "mg/dL", "L", False, False),
    (10, "mg/dL", "H", False, False),
    (10.01, "mg/dL", "HH", True, False),
    (25, "mg/dL", "HH", True, False),
    (25.01, "mg/dL", "HH", True, True),
    # The same six in umol/L (x 88.4), then the nearest a lab would print.
    (8.83116, "umol/L", NOT_INTERPRETABLE, False, False),
    (8.84, "umol/L", "L", False, False),
    (884, "umol/L", "H", False, False),
    (884.884, "umol/L", "HH", True, False),
    (2210, "umol/L", "HH", True, False),
    (2210.884, "umol/L", "HH", True, True),
    (8.83, "umol/L", NOT_INTERPRETABLE, False, False),
    (884.9, "umol/L", "HH", True, False),
    (2210.9, "umol/L", "HH", True, True),
]


@pytest.mark.parametrize("value,unit,want,today,rail", BOUNDARIES,
                         ids=[f"{v}-{u}" for v, u, *_ in BOUNDARIES])
def test_each_boundary_in_both_units(value, unit, want, today, rail):
    """MUTATION: `>=` for "above 10" -> the 10 and 884 rows go red.
    MUTATION: `<=` for "below 0.1" -> the 0.1 and 8.84 rows go red.
    MUTATION: drop the umol/L table conversion -> every umol/L row goes red.
    MUTATION: drop the implausible mark -> the 25.01 and 2210.9 rows go red."""
    r = interpret_observation(_obs(CR, value, unit))
    if want == NOT_INTERPRETABLE:
        assert r["flag"] is None, r
        assert r["indeterminate_reason"] == NOT_INTERPRETABLE, r
    else:
        assert r["flag"] == want, r
        assert r["critical"] is (want == "HH")
    assert r.get("contact_today", False) is today, r
    assert r.get("implausible", False) is rail, r


@pytest.mark.parametrize("obs", [_obs(CR, 10.01), _obs(CR, 1000, "umol/L"),
                                 _obs(CR, 25.01), _obs(CR, 45)],
                         ids=["10.01", "1000-umol", "25.01", "45"])
def test_above_10_gets_the_advisors_words_not_a_generic_line(obs):
    """MUTATION: drop the contact_today branch in report._consumer_line ->
    red (it said "well above the typical range — contact your clinician
    promptly")."""
    line = _line(obs)
    assert line["message"] == ("Your creatinine is well above the typical "
                               "range. " + CONTACT_TODAY)
    assert line["flag"] == "HH" and line["contact_today"] is True
    assert "worth discussing" not in line["message"]
    assert "promptly" not in line["message"]


def test_a_creatinine_the_trend_sets_aside_as_implausible_still_says_so():
    """The trend engine's 40 mg/dL bound keeps 45 out of its arithmetic; it
    must not turn the result into silence. MUTATION: skip implausible
    results in the range engine too -> red."""
    obs = [_obs(CR, 0.8, rid="a", when=T0.isoformat()),
           _obs(CR, 45, rid="b", when=(T0 + timedelta(days=1)).isoformat())]
    aki = trend.evaluate_creatinine_aki(obs)
    assert {"id": "b", "reason": trend.IMPLAUSIBLE} in aki["skipped"]
    out = build_consumer_summary([interpret_observation(o) for o in obs],
                                 trends=[aki])
    assert [line["message"] for line in out["lines"]
            if line.get("contact_today")] == [
        "Your creatinine is well above the typical range. " + CONTACT_TODAY]


def test_a_normal_creatinine_says_kidney_function_is_normal():
    """MUTATION: drop the creatinine branch for N -> red."""
    assert _line(_obs(CR, 0.9))["message"] == KIDNEY_NORMAL
    assert _line(_obs(CR, 80, "umol/L"))["message"] == KIDNEY_NORMAL
    # Every other analyte keeps its own sentence.
    assert _line(_obs(K, 4.2, "mmol/L"))["message"] == (
        "Your potassium is within the typical range.")


def test_below_the_floor_is_never_scored_as_low():
    """MUTATION: drop the floor -> 0.05 is flagged L ("below the typical
    range") and this goes red."""
    out = build_consumer_summary([interpret_observation(_obs(CR, 0.05))])
    assert out["lines"] == []
    assert out["unevaluated_analytes"] == ["Creatinine"]
    assert ("the result is too low to interpret, which usually means a "
            "problem with the sample") in out["unevaluated_note"]
    assert out["unevaluated_messages"] == [
        "Your creatinine result is too low to interpret. This usually means "
        "a problem with the sample. Please ask your clinician about it."]
    assert "below the typical range" not in json.dumps(out)


@pytest.mark.parametrize("vq", [{"value": 12}, {"value": 12, "unit": "mg/L"},
                                {"value": 12, "unit": "mmol/L"}],
                         ids=["no-unit", "mg/L", "mmol/L"])
def test_a_creatinine_unit_is_never_assumed(vq):
    """With no unit, or one the level rules are not written in, a lab's own
    range alone would fold a very high result into a generic line. Not
    scored; the marker says so. MUTATION: fall back to mg/dL -> red."""
    obs = _obs(CR, rid="u")
    obs["valueQuantity"] = vq
    obs["referenceRange"] = [{"low": {"value": 6}, "high": {"value": 13}}]
    r = interpret_observation(obs)
    assert r["flag"] is None and r["indeterminate_reason"] == UNIT_MISMATCH


# --- censored values --------------------------------------------------------

@pytest.mark.parametrize("obs", [
    _obs(CR, 30.5, comparator=">"),
    _obs(CR, text=">30.5 mg/dL"),
    _obs(CR, text=" > 30.5mg/dL "),
], ids=["quantity", "string", "string-spacing"])
def test_above_30_5_is_reported_as_the_limit_and_treated_as_very_abnormal(obs):
    """The ruling's own example. MUTATION: score the bound as the point ->
    the message loses "reported as" and this goes red."""
    r = interpret_observation(obs)
    assert r["flag"] == "HH" and r["comparator"] == ">"
    assert r["contact_today"] is True and r["implausible"] is True
    assert _line(obs)["message"] == (
        "Your creatinine was reported as above 30.5 mg/dL, the lab's upper "
        "limit. " + CONTACT_TODAY)


def test_a_limit_in_umol_per_litre_is_read_in_its_own_unit():
    r = interpret_observation(_obs(CR, 2696.2, "umol/L", comparator=">"))
    assert r["flag"] == "HH" and r["contact_today"] is True


def test_above_10_as_a_limit_takes_the_contact_today_path():
    """">10" allows only values above 10: every one is "contact today".
    ">=10" allows 10 itself, which is not, so it is not scored. MUTATION:
    compare with a tolerance (10 + 1e-9) -> ">10" goes red."""
    r = interpret_observation(_obs(CR, 10, comparator=">"))
    assert r["flag"] == "HH" and r["contact_today"] is True
    r = interpret_observation(_obs(CR, 10, comparator=">="))
    assert r["flag"] is None and r["indeterminate_reason"] == CENSORED


def test_a_limit_wholly_below_the_floor_is_not_interpretable():
    r = interpret_observation(_obs(CR, 0.05, comparator="<"))
    assert r["flag"] is None and r["indeterminate_reason"] == NOT_INTERPRETABLE


UNSETTLED = [
    (_obs(CR, 8, comparator=">"), "above 8 mg/dL", "upper"),
    (_obs(CR, text=">8 mg/dL"), "above 8 mg/dL", "upper"),
    (_obs(CR, 0.2, comparator="<"), "below 0.2 mg/dL", "lower"),
    (_obs(CR, text="<0.2 mg/dL"), "below 0.2 mg/dL", "lower"),
    (_obs(CR, text="<=17.7 umol/L"), "17.7 umol/L or below", "lower"),
]


@pytest.mark.parametrize("obs,said,limit", UNSETTLED,
                         ids=[s for _, s, _ in UNSETTLED])
def test_a_limit_the_ruling_does_not_settle_is_not_scored_and_not_silent(
        obs, said, limit):
    """">8" could be above the range or "contact today"; "<0.2" not
    interpretable or low. No clinical rule is invented for them: no flag,
    and the person is told what the lab reported (a question on the PR).
    MUTATION: flag by the bound alone -> red."""
    r = interpret_observation(obs)
    assert r["flag"] is None and r["indeterminate_reason"] == CENSORED
    out = build_consumer_summary([r])
    assert out["lines"] == []
    assert out["unevaluated_messages"] == [
        f"Your creatinine was reported as {said}, the lab's {limit} limit. "
        f"We can't tell the exact number, so this check did not score it. "
        f"Please ask your clinician about it."]
    assert f"Creatinine (reported as {said}), because the lab gave only a " \
           f"limit, not an exact number" in out["unevaluated_note"]


NO_UNIT = ("Your creatinine was reported as above 30.5, the lab's upper "
           "limit. Its unit was missing or one we can't use. We can't tell "
           "the exact number, so this check did not score it. Please ask "
           "your clinician about it.")


def test_a_limit_written_with_no_unit_is_never_given_one():
    """MUTATION: read a unitless string as the table's mg/dL -> red."""
    r = interpret_observation(_obs(CR, text=">30.5"))
    assert r["flag"] is None and r["indeterminate_reason"] == UNIT_MISMATCH
    assert r["unit"] is None
    assert build_consumer_summary([r])["unevaluated_messages"] == [NO_UNIT]


@pytest.mark.parametrize("obs", [_obs(CR, text=">30.5 Smith/dL"),
                                 _obs(CR, 30.5, "Smith/dL", comparator=">")],
                         ids=["string", "quantity"])
def test_a_unit_the_check_turned_down_never_leaves_it(obs):
    """A string's unit is record text, and so is a Quantity's the check
    could not use: neither is said back. MUTATION: show the unit whatever
    the cause in report._shown_unit -> the quantity row goes red."""
    r = interpret_observation(obs)
    assert r["flag"] is None and r["indeterminate_reason"] == UNIT_MISMATCH
    out = build_consumer_summary([r])
    assert "Smith" not in json.dumps(out)
    assert out["unevaluated_messages"] == [NO_UNIT]


@pytest.mark.parametrize("comparator,value", [("<", 3.5), (">", 5.1)])
def test_potassium_given_as_a_limit_is_no_longer_normal(comparator, value):
    """The defect: "<3.5" and ">5.1" were scored as 3.5 and 5.1, inside the
    range, and read "within the typical range". "<3.5" allows low and
    critically low, ">5.1" high and critically high: not scored.
    MUTATION: read the Quantity without its comparator -> red."""
    r = interpret_observation(_obs(K, value, "mmol/L", comparator=comparator))
    assert r["flag"] is None and r["indeterminate_reason"] == CENSORED
    assert "within the typical range" not in json.dumps(
        build_consumer_summary([r]))


def test_a_limit_gets_a_flag_when_every_value_it_allows_gets_it():
    """MUTATION: never flag a censored value -> red."""
    # Every glucose above 600 is at or past the 500 panic line.
    r = interpret_observation(_obs(GLU, 600, comparator=">"))
    assert r["flag"] == "HH" and r["critical"] is True
    assert _line(_obs(GLU, 600, comparator=">"))["message"] == (
        "Your glucose was reported as above 600 mg/dL, the lab's upper "
        "limit. That is well above the typical range — contact your "
        "clinician promptly to review it.")
    # Every potassium below 2 is at or under the 2.5 panic line.
    r = interpret_observation(_obs(K, 2, "mmol/L", comparator="<"))
    assert r["flag"] == "LL" and r["comparator"] == "<"


def test_a_comparator_that_is_not_a_bound_is_never_the_point():
    r = interpret_observation(_obs(K, 4.2, "mmol/L", comparator="ad"))
    assert r["flag"] is None and r["indeterminate_reason"] == CENSORED


def test_the_clinician_summary_keeps_the_limit_and_the_level():
    s = build_interpretation_summary(
        [interpret_observation(_obs(CR, 30.5, comparator=">"))])
    [item] = s["flagged"]
    assert item["comparator"] == ">" and item["contact_today"] is True
    assert item["implausible"] is True and s["critical"] == 1


# --- one rule in both engines ------------------------------------------------

def test_both_engines_take_the_floor_and_factor_from_one_place():
    assert trend.MIN_PLAUSIBLE_MG_DL == creatinine.MIN_INTERPRETABLE_MG_DL
    assert trend.UMOL_PER_MG_DL == creatinine.UMOL_PER_MG_DL
    assert trend.CENSORED == CENSORED


@pytest.mark.parametrize("value,unit,readable", [
    (0.0999, "mg/dL", False), (0.1, "mg/dL", True),
    (8.83, "umol/L", False), (8.84, "umol/L", True)])
def test_both_engines_agree_on_the_floor(value, unit, readable):
    r = trend.evaluate_creatinine_aki([
        _obs(CR, value, unit, rid="x", when=T0.isoformat()),
        _obs(CR, 0.8, rid="y", when=(T0 + timedelta(days=1)).isoformat())])
    set_aside = {"id": "x", "reason": trend.IMPLAUSIBLE} in r["skipped"]
    unread = interpret_observation(_obs(CR, value, unit)).get(
        "indeterminate_reason") == NOT_INTERPRETABLE
    assert set_aside is unread is (not readable)


@pytest.mark.parametrize("kw", [
    {"value": 30.5, "comparator": ">"}, {"text": ">30.5 mg/dL"},
    {"value": 0.2, "comparator": "<"}, {"text": "<0.2"},
    {"text": "<=0.2 umol/L"}], ids=["q>", "s>", "q<", "s<-no-unit", "s<="])
def test_both_engines_read_a_censored_result_as_censored(kw):
    """The string forms were no-numeric-value to the trend engine and the
    Quantity forms the point to the range engine. MUTATION: drop the
    valueString branch in trend._gate -> the string rows go red."""
    latest = _obs(CR, rid="c", when=(T0 + timedelta(days=2)).isoformat(),
                  **kw)
    r = trend.evaluate_creatinine_aki(
        [_obs(CR, 0.8, rid="a", when=T0.isoformat()), latest])
    assert {"id": "c", "reason": CENSORED} in r["skipped"]
    assert r["abstained_reason"] == trend.LATEST_NOT_COMPARABLE
    assert interpret_observation(latest)["comparator"] in ("<", "<=", ">")


def test_a_string_that_is_not_the_strict_form_is_not_read():
    """#877: any other valueString is free text and stays unread."""
    for text in ("above 30.5", ">30.5 mg/dL see note", "<<3", ">", "30.5"):
        r = interpret_observation(_obs(CR, text=text))
        assert r["indeterminate_reason"] == "no-numeric-value", text


# --- every surface that shows lab results -----------------------------------

def test_interpret_carries_the_level_and_the_limit(client, tenant_headers):
    """Observation/$interpret, which the MCP tool fhir_interpret_labs
    returns as it is (services/agent-orchestrator/src/tools.ts)."""
    bundle = {"resourceType": "Bundle", "type": "collection", "entry": [
        {"resource": _obs(CR, 12, rid="a")},
        {"resource": _obs(CR, text=">30.5 mg/dL", rid="b")},
        {"resource": _obs(K, 3.5, "mmol/L", comparator="<", rid="c")}]}
    resp = client.post("/r6/fhir/Observation/$interpret",
                       headers=tenant_headers, json=bundle)
    assert resp.status_code == 200
    params = {p["name"]: p for p in resp.get_json()["parameter"]}
    consumer = json.loads(params["consumerSummary"]["valueString"])
    assert [line["message"] for line in consumer["lines"]] == [
        "Your creatinine is well above the typical range. " + CONTACT_TODAY,
        "Your creatinine was reported as above 30.5 mg/dL, the lab's upper "
        "limit. " + CONTACT_TODAY]
    assert consumer["unevaluated_analytes"] == ["Potassium"]
    assert consumer["unevaluated_messages"][0].startswith(
        "Your potassium was reported as below 3.5 mmol/L, the lab's lower "
        "limit.")
    entries = params["return"]["resource"]["entry"]
    flags = [(e["resource"].get("interpretation") or [{}])[0]
             .get("coding", [{}])[0].get("code") for e in entries]
    assert flags == ["HH", "HH", None]
    assert entries[2]["resource"]["valueQuantity"]["comparator"] == "<"
    assert json.loads(params["summary"]["valueString"])["critical"] == 2


def test_the_brief_never_drops_a_contact_today_creatinine():
    """Twelve newer glucose results used to push it out of the ten rows.
    MUTATION: drop the pinning in build_labs -> red. MUTATION: drop the
    sentence -> red."""
    glucose = [_obs(GLU, 90 + i, rid=f"g{i}", when=f"2026-10-{10 + i:02d}")
               for i in range(12)]
    cr = _obs(CR, 12, rid="cr", when="2026-09-01")
    rows = build_labs(glucose + [cr], levels=lab_levels(glucose + [cr]))
    assert len(rows) == 10
    assert (rows[0].source_id, rows[0].value) == (
        "cr", "12 mg/dL (Sep 1, 2026) " + CONTACT_TODAY)
    [sample] = build_labs([cr], voice=SAMPLE, levels=lab_levels([cr]))
    assert sample.value == "12 mg/dL (Sep 1, 2026) " + SAMPLE_CONTACT_TODAY


def test_the_brief_shows_a_limit_as_a_limit():
    """MUTATION: drop the comparator in brief._obs_value -> "600 mg/dL"."""
    [row] = build_labs([_obs(GLU, 600, comparator=">", when="2026-09-01")])
    assert row.value == ">600 mg/dL (Sep 1, 2026)"
    [row] = build_labs([_obs(GLU, 600, comparator="ad", when="2026-09-01")])
    assert row.value.startswith("Result on file")


def test_the_brief_shows_a_censored_string_only_as_the_engine_read_it():
    """The route redacts before the brief sees a record, and redaction
    strips valueString (#877); `lab_levels` reads the stored record first,
    and only its parse leaves."""
    raw = _obs(CR, text=">30.5 mg/dL", rid="s", when="2026-09-01")
    [row] = build_labs([apply_redaction(raw)], levels=lab_levels([raw]))
    assert row.value == ">30.5 mg/dL (Sep 1, 2026) " + CONTACT_TODAY
    bare = _obs(CR, text="<0.2", rid="n", when="2026-09-01")
    [row] = build_labs([apply_redaction(bare)], levels=lab_levels([bare]))
    assert row.value == "<0.2 (Sep 1, 2026)"   # no unit stated, none given


def test_the_mcp_lab_chart_lists_a_limit_and_never_plots_it():
    """The view is drawn in the browser; CI has none, so the source is
    checked. MUTATION: drop `!p.comparator` -> red."""
    src = (pathlib.Path(__file__).resolve().parent.parent / "templates"
           / "mcp_apps" / "lab_trends.html").read_text(encoding="utf-8")
    assert 'var BOUNDS = ["<", "<=", ">=", ">"];' in src
    assert "return p.date && !p.comparator;" in src
    assert "td2.textContent = r.comparator + r.value" in src


def test_chat_reads_a_limit_as_a_limit():
    """careagents/agent.py, the reader behind get_labs and the health
    summary. MUTATION: return the bare value in _limited -> red."""
    from careagents.agent import _limited, _plain_value
    assert _limited({"comparator": "<"}, 3.5) == "<3.5"
    assert _limited({}, 3.5) == 3.5
    assert _limited({"comparator": "ad"}, 3.5) is None
    reading = _obs(K, 3.5, "mmol/L", comparator="<")
    assert _plain_value(reading) == ("<3.5", "mmol/L")


def test_the_chat_timeline_does_not_plot_a_limit():
    """MUTATION: drop the comparator skip in labs_timeline.build_series ->
    red."""
    from careagents import labs_timeline
    entries = [{"resource": _obs(GLU, v, comparator=c, rid=f"g{i}",
                                 when=f"2026-0{i + 1}-01")}
               for i, (v, c) in enumerate(((90, None), (95, None),
                                           (600, ">")))]
    [series] = labs_timeline.build_series({"entry": entries}, ["glucose"],
                                          keep_withheld=True)
    assert [r["value"] for r in series["readings"]] == [90, 95]
    assert series["limits"] == 1


def test_get_labs_and_the_brief_through_the_real_engine(cfg, svc, monkeypatch):  # noqa: F811
    """The sample records plus a creatinine of 12 mg/dL, an earlier one
    written as ">30.5 mg/dL", and a potassium of "<3.5", through the real
    ingest, $interpret and brief, as the chat reads them.

    MUTATION: hand the redacted records to `lab_levels` in
    r6/brief/routes.py -> the text creatinine has no value left and its row
    is gone, red."""
    from careagents.agent import _execute_tool
    from tests.test_beta_acceptance_rows import TENANT, Chain
    from tests.test_sec1021_bp_component_exploits import _ingest

    chain = Chain(cfg, svc, monkeypatch)
    now = datetime.now(timezone.utc)
    when = (now + timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    earlier = (now - timedelta(days=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
    _ingest(chain, _obs(CR, 12, rid="q899-cr", when=when),
            _obs(CR, text=">30.5 mg/dL", rid="q899-s", when=earlier),
            _obs(K, 3.5, "mmol/L", comparator="<", rid="q899-k", when=when))

    out = json.loads(_execute_tool(chain.hc, TENANT, "get_labs", {}, [],
                                   surface="web"))
    latest = {x["analyte"]: x for x in out["consumer_summary"]["latest"]}
    creat = latest["Creatinine"]
    assert creat["flag"] == "HH" and creat["contact_today"] is True
    assert creat["message"] == ("Your creatinine is well above the typical "
                                "range. " + CONTACT_TODAY)
    assert (creat["value"], creat["unit"]) == (12, "mg/dL")
    assert "A reading marked contact_today is very abnormal" in out["note"]
    [k] = [r for r in out["not_evaluated"] if r["analyte"] == "Potassium"]
    assert (k["value"], k["unit"]) == ("<3.5", "mmol/L")
    assert k["message"].startswith("Your potassium was reported as below "
                                   "3.5 mmol/L, the lab's lower limit.")
    assert "give that message as written" in out["note"]
    assert "starts with < or >" in out["note"]
    assert "unevaluated_messages" not in out["consumer_summary"]

    # Every row by the record it points at: a trend sentence can point at
    # the same creatinine as its lab row.
    brief = chain.hc.fetch_appointment_brief(TENANT)
    rows: dict[str, list[str]] = {}
    for ext in brief.get("extension") or []:
        for sub in ext.get("extension") or []:
            if sub.get("url") == "field":
                field = json.loads(sub["valueString"])
                rows.setdefault(field.get("sourceId"), []).append(
                    field.get("value") or "")
    assert any(v.startswith("12 mg/dL (") and v.endswith(CONTACT_TODAY)
               for v in rows["q899-cr"]), rows.get("q899-cr")
    assert any(v.startswith(">30.5 mg/dL (") and v.endswith(CONTACT_TODAY)
               for v in rows["q899-s"]), rows.get("q899-s")
    assert any(v.startswith("<3.5 mmol/L (") for v in rows["q899-k"]), \
        rows.get("q899-k")
