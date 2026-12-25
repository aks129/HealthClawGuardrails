"""Which stored results the labs check keeps when a chart holds more than it
interprets: chosen per test by the date of the test, not by import time.

A portal import writes vitals and labs in any order. Kept newest-imported
first, 200 of them, 1,000 vitals imported after four older cholesterol
results left no cholesterol to answer with, and the chart said there was none.

Synthetic data only.
"""

import json
import pathlib
import re
from datetime import datetime, timedelta, timezone

import pytest

pytestmark = pytest.mark.extension

LOINC = "http://loinc.org"
VITALS = ("8867-4", "9279-1", "8310-5", "59408-5", "29463-7")


def _obs(rid, code, date="2026-06-01T08:00:00Z", value=100, unit="mg/dL",
         **fields):
    obs = {"resourceType": "Observation", "id": rid, "status": "final",
           "code": {"coding": [{"system": LOINC, "code": code}]},
           "subject": {"reference": "Patient/p1"},
           "valueQuantity": {"value": value, "unit": unit}}
    if date:
        obs["effectiveDateTime"] = date
    return {**obs, **fields}


def _store(app, tenant_id, resources, start=datetime(2026, 1, 1)):
    """Stored in the order given, each imported a second after the last."""
    from r6.models import R6Resource, db
    with app.app_context():
        for i, res in enumerate(resources):
            row = R6Resource(resource_type=res["resourceType"],
                             resource_json=json.dumps(res),
                             resource_id=res["id"], tenant_id=tenant_id)
            row.last_updated = start + timedelta(seconds=i)
            db.session.add(row)
        db.session.commit()


def _interpret(client, headers, subject="Patient/p1"):
    r = client.post("/r6/fhir/Observation/$interpret"
                    + (f"?subject={subject}" if subject else ""),
                    headers=headers)
    assert r.status_code == 200, r.get_data(as_text=True)
    params = {p["name"]: p for p in r.get_json()["parameter"]}
    return (json.loads(params["summary"]["valueString"]),
            [e["resource"] for e in params["return"]["resource"]["entry"]])


def _vitals(n):
    base = datetime(2026, 1, 1)
    return [_obs(f"v{i:04d}", VITALS[i % len(VITALS)],
                 (base + timedelta(hours=i)).isoformat() + "Z", unit="/min")
            for i in range(n)]


PATIENT = {"resourceType": "Patient", "id": "p1"}


@pytest.mark.parametrize("subject", ["Patient/p1", None])
def test_newer_vitals_do_not_push_out_older_cholesterol(
        app, client, tenant_id, tenant_headers, subject):
    """MUTATION: return `ordered[:limit]` from newest_by_test -> red."""
    lipids = [_obs(f"chol{y}", "2093-3", f"{y}-03-01T08:00:00Z")
              for y in (2016, 2018, 2020, 2022)]
    _store(app, tenant_id, [PATIENT, *lipids, *_vitals(1000)])
    summary, kept = _interpret(client, tenant_headers, subject)
    assert {o["id"] for o in kept if o["id"].startswith("chol")} == {
        "chol2016", "chol2018", "chol2020", "chol2022"}
    assert summary["total"] == 200


def test_the_test_date_decides_not_the_import_time(
        app, client, tenant_id, tenant_headers):
    """The newest tests arrive first and the oldest last, as a second import
    of an old chart does. The newest tests are the ones kept.

    MUTATION: drop the sort by date in newest_by_test -> red."""
    base = datetime(2026, 6, 1)
    a1cs = [_obs(f"a{i:03d}", "4548-4",
                 (base - timedelta(days=i)).isoformat() + "Z", unit="%")
            for i in range(250)]
    _store(app, tenant_id, [PATIENT, *a1cs])
    _, kept = _interpret(client, tenant_headers)
    assert [o["id"] for o in kept] == [f"a{i:03d}" for i in range(200)]


def test_a_test_nobody_tracks_is_not_shut_out_by_one_that_is():
    """500 home blood pressures and two thyroid results: the thyroid ones
    stay. MUTATION: fill with tracked tests before any other -> red."""
    from r6.labs.select import newest_by_test
    base = datetime(2026, 1, 1)
    bp = [_obs(f"bp{i}", "85354-9",
               (base + timedelta(hours=i)).isoformat() + "Z")
          for i in range(500)]
    tsh = [_obs(f"tsh{y}", "3016-3", f"{y}-01-01") for y in (2019, 2021)]
    kept = {o["id"] for o in newest_by_test(tsh + bp)}
    assert len(kept) == 200 and {"tsh2019", "tsh2021"} <= kept


def test_many_one_off_tests_do_not_push_out_a_tracked_history():
    """300 different one-off codes, all newer. MUTATION: drop the PER_TEST
    guarantee -> red."""
    from r6.labs.select import PER_TEST, newest_by_test
    a1cs = [_obs(f"a{i}", "4548-4", f"{2015 + i}-01-01")
            for i in range(PER_TEST)]
    noise = [_obs(f"n{i}", f"local-{i}", "2026-05-01") for i in range(300)]
    kept = {o["id"] for o in newest_by_test(a1cs + noise)}
    assert {o["id"] for o in a1cs} <= kept and len(kept) == 200


@pytest.mark.parametrize("newer, older", [
    ("2026-06-01T01:00:00+02:00", "2026-05-31T22:30:00Z"),  # 23:00Z
    ("2026-02", "2026-01-31"),                               # partial date
    ("2020", None),                                          # undated is last
    ("2020-01-01", "not a date"),
    ("2020-01-01", {"start": "2026"}),
])
def test_mixed_date_forms_sort_by_when_the_test_was_done(newer, older):
    from r6.labs.select import newest_by_test
    got = newest_by_test([_obs("old", "4548-4", older),
                          _obs("new", "4548-4", newer)])
    assert [o["id"] for o in got] == ["new", "old"]


@pytest.mark.parametrize("fields", [
    {"effectiveInstant": "2026-05-01T00:00:00Z"},
    {"effectivePeriod": {"start": "2026-05-01"}},
    {"issued": "2026-05-01T00:00:00Z"},
])
def test_the_other_date_fields_are_read(fields):
    from r6.labs.select import newest_by_test
    got = newest_by_test([_obs("dated", "4548-4", "2026-04-01"),
                          _obs("other", "4548-4", None, **fields)])
    assert [o["id"] for o in got] == ["other", "dated"]


def test_a_read_that_stops_at_the_cap_says_so(
        app, client, tenant_id, tenant_headers, monkeypatch):
    """MUTATION: drop `read_capped` from the summary -> red."""
    from r6.labs import routes
    _store(app, tenant_id, [PATIENT, *_vitals(5)])
    summary, _ = _interpret(client, tenant_headers)
    assert "read_capped" not in summary
    monkeypatch.setattr(routes, "OBSERVATION_READ_CAP", 4)
    for subject in ("Patient/p1", None):
        summary, kept = _interpret(client, tenant_headers, subject)
        assert summary["read_capped"] is True and len(kept) == 4


def test_every_code_the_chart_draws_is_a_tracked_test():
    """A code added to the chart and not here could be crowded out again."""
    from r6.labs.select import PER_TEST, TRACKED
    src = (pathlib.Path(__file__).resolve().parent.parent / "templates"
           / "mcp_apps" / "lab_trends.html").read_text(encoding="utf-8")
    block = re.search(r"var PANELS = \[(.*?)\];", src, re.S).group(1)
    drawn = set(re.findall(r'"(\d+-\d)"', block))
    assert len(drawn) >= 8 and drawn <= set(TRACKED)
    assert PER_TEST >= 4


def test_ldl_2089_1_counts_as_a_cholesterol_screening():
    from r6.caregaps.evaluate import evaluate_care_gaps
    results = {r["rule_id"]: r for r in evaluate_care_gaps(
        {"gender": "male", "birthDate": "1970-01-01"},
        observations=[_obs("ldl", "2089-1", "2024-06-01")],
        as_of="2026-01-01")}
    assert results["lipid-screening"]["status"] == "up_to_date"


def test_ldl_2089_1_is_scored(client, tenant_headers):
    """Direct LDL is the same analyte in the same unit as the calculated one
    (LOINC 2089-1, "Cholesterol in LDL [Mass/volume] in Serum or Plasma")."""
    r = client.post("/r6/fhir/Observation/$interpret", headers=tenant_headers,
                    json=_obs("ldl", "2089-1", value=160))
    params = {p["name"]: p for p in r.get_json()["parameter"]}
    [flagged] = json.loads(params["summary"]["valueString"])["flagged"]
    assert flagged["analyte"] == "LDL cholesterol" and flagged["flag"] == "H"


def test_the_brief_still_finds_a_creatinine_rise_imported_before_the_vitals(
        app, client, tenant_id, tenant_headers):
    """The brief chooses results as the labs check does.
    MUTATION: read the 200 newest imports in r6/brief/routes.py -> red."""
    now = datetime.now(timezone.utc)
    rise = [_obs(f"cr{d}", "2160-0", (now - timedelta(days=d)).isoformat(),
                 value) for d, value in ((6, 0.8), (0, 1.3))]
    _store(app, tenant_id, [PATIENT, *rise, *_vitals(250)])
    r = client.get("/r6/fhir/AppointmentBrief", headers=tenant_headers)
    assert "Contact your doctor promptly." in r.get_data(as_text=True)
