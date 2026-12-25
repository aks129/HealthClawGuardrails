"""#893: the SMBP report counts home blood-pressure readings only, inside the
monitoring window.

Before the fix, adherence() counted every Observation the patient had, a lab
result included, and the report averaged clinic readings in with home ones.
Dates here are built from a fixed base date, never from today (#1084).
"""

import json
from datetime import date, timedelta

from r6.models import AuditEventRecord, R6Resource, db
from r6.smbp.monitoring import adherence, build_bp_observation, home_readings
from r6.smbp.report import build_report, render_html, render_pdf
import pytest

pytestmark = pytest.mark.extension

BASE = date(2026, 6, 1)


def _when(day, hour=8):
    return f"{(BASE + timedelta(days=day)).isoformat()}T{hour:02d}:00:00Z"


def _home(s, d, day, hour=8):
    return build_bp_observation("Patient/p1", s, d, _when(day, hour))


def _clinic(s, d, day):
    obs = _home(s, d, day, hour=10)
    obs["encounter"] = {"reference": "Encounter/visit-1"}
    return obs


def _lab(day):
    return {"resourceType": "Observation", "status": "final",
            "category": [{"coding": [{
                "system": "http://terminology.hl7.org/CodeSystem/observation-category",
                "code": "laboratory"}]}],
            "code": {"coding": [{"system": "http://loinc.org", "code": "4548-4"}]},
            "subject": {"reference": "Patient/p1"},
            "effectiveDateTime": _when(day),
            "valueQuantity": {"value": 6.1, "unit": "%"}}


def test_adherence_does_not_count_a_lab_result():
    obs = [_home(128, 78, 0), _home(126, 76, 0, hour=20), _lab(0)]
    assert adherence(days=14, observations=obs)["completed"] == 2


def test_adherence_does_not_count_a_clinic_reading():
    obs = [_home(128, 78, 0), _clinic(150, 95, 1)]
    assert adherence(days=14, observations=obs)["completed"] == 1


def test_report_leaves_clinic_readings_out_of_rows_and_averages():
    obs = [_home(118, 76, 0), _home(132, 84, 0, hour=20), _clinic(170, 100, 1)]
    rep = build_report("Patient/p1", "p1", 14, obs)
    assert rep["overall"] == {"systolic": 125, "diastolic": 80}
    assert [r["systolic"] for r in rep["rows"]] == [118, 132]
    assert rep["adherence"]["completed"] == 2
    assert rep["flagged_count"] == 1  # 132/84 is above goal; 170/100 is gone


def test_a_bp_panel_without_both_components_is_not_a_reading():
    half = _home(128, 78, 0)
    half["component"] = half["component"][:1]
    assert home_readings([half]) == []


def test_window_excludes_readings_before_and_after_it():
    start = BASE + timedelta(days=10)
    obs = [_home(140, 90, 9),          # the day before the window
           _home(128, 78, 10),         # first day
           _home(126, 76, 23, 20),     # last day of a 14-day window
           _home(150, 95, 24)]         # the day after
    a = adherence(days=14, observations=obs, window_start=start)
    assert a["completed"] == 2
    rep = build_report("Patient/p1", "p1", 14, obs, window_start=start)
    assert [r["systolic"] for r in rep["rows"]] == [128, 126]
    assert rep["overall"] == {"systolic": 127, "diastolic": 77}
    assert rep["valid_days"] == 2


def test_window_start_accepts_an_iso_timestamp():
    start = f"{(BASE + timedelta(days=10)).isoformat()}T15:30:00"
    obs = [_home(140, 90, 9), _home(128, 78, 10)]
    assert adherence(days=14, observations=obs,
                     window_start=start)["completed"] == 1


def test_window_drops_a_reading_with_no_readable_date():
    obs = [_home(128, 78, 10)]
    obs[0]["effectiveDateTime"] = "not-a-date"
    assert home_readings(obs, window_start=BASE, days=14) == []


@pytest.mark.parametrize("start", ["not-a-date", "", "2026-13-40"])
def test_an_unreadable_window_start_is_refused_not_ignored(start):
    with pytest.raises(ValueError):
        home_readings([_home(128, 78, 10)], window_start=start, days=14)
    with pytest.raises(ValueError):
        adherence(days=14, observations=[], window_start=start)


@pytest.mark.parametrize("days", [0, -1, None])
def test_a_window_with_no_positive_length_is_refused(days):
    with pytest.raises(ValueError):
        home_readings([_home(128, 78, 10)], window_start=BASE, days=days)


# --- The BP panel code, and what the report says it left out (#1235) -------

def _coded(obs, code):
    obs["code"] = {"coding": [{"system": "http://loinc.org", "code": code}]}
    return obs


def test_a_55284_4_home_reading_counts():
    """Feeds code a BP reading 85354-9 or 55284-4. The code does not tell home
    from clinic, so both count.

    MUTATION: accept 85354-9 only -> red."""
    obs = [_coded(_home(128, 78, 0), "55284-4"), _home(132, 84, 0, hour=20)]
    assert len(home_readings(obs)) == 2
    rep = build_report("Patient/p1", "p1", 14, obs)
    assert rep["adherence"]["completed"] == 2
    assert rep["overall"] == {"systolic": 130, "diastolic": 81}
    assert rep["excluded"]["total"] == 0


def test_a_reading_with_both_components_but_no_bp_panel_code_is_left_out():
    """Both components and no encounter is not enough: an Observation that is
    not coded as a BP panel is not a BP reading.

    MUTATION: drop the panel-code check -> red."""
    other = _coded(_home(150, 95, 0), "8867-4")   # a heart-rate code
    assert home_readings([other]) == []
    rep = build_report("Patient/p1", "p1", 14, [other, _home(128, 78, 1)])
    assert rep["adherence"]["completed"] == 1
    assert rep["excluded"]["by_reason"]["not_bp_panel"] == 1


def test_each_left_out_observation_is_counted_once_under_its_reason():
    """kept + excluded == input, and each bucket holds what it names. The
    window is set, so every reason has a case.

    MUTATION: a bucket dropped, merged or reordered -> red."""
    half = _home(128, 78, 11)
    half["component"] = half["component"][:1]
    lab_at_visit = _lab(11)
    lab_at_visit["encounter"] = {"reference": "Encounter/visit-1"}
    obs = [_home(128, 78, 10),           # kept
           _home(126, 76, 11, 20),       # kept
           _lab(10), lab_at_visit,       # not a BP panel, visit or not
           _clinic(150, 95, 12),         # clinic
           half,                         # missing a component
           _home(140, 90, 9)]            # out of window
    rep = build_report("Patient/p1", "p1", 14, obs,
                       window_start=BASE + timedelta(days=10))
    assert rep["adherence"]["completed"] == 2
    assert rep["excluded"] == {"total": 5, "by_reason": {
        "not_bp_panel": 2, "clinic": 1, "missing_component": 1,
        "out_of_window": 1}}
    assert len(rep["rows"]) + rep["excluded"]["total"] == len(obs)


def test_the_rendered_report_says_how_many_records_it_left_out(monkeypatch):
    """An empty report from a feed the rule does not fit must not read like a
    patient who took no readings. Counts and our own labels only.

    MUTATION: drop the line from the HTML, or from the PDF, or print the same
    sentence for an empty feed and a fully counted one -> red."""
    import reportlab.rl_config
    # Uncompressed page streams, so the PDF's text can be searched.
    monkeypatch.setattr(reportlab.rl_config, "pageCompression", 0)
    rep = build_report("Patient/p1", "p1", 14,
                       [_lab(0), _clinic(150, 95, 1), _clinic(152, 96, 2)])
    assert rep["rows"] == []
    line = ("3 other record(s) not counted: 1 not a blood pressure reading; "
            "2 taken at a clinic visit.")
    assert line in render_html(rep)
    pdf = render_pdf(rep)
    assert pdf[:4] == b"%PDF"
    # A PDF string escapes its parentheses.
    assert b"3 other record\\(s\\) not counted: 1 not a blood" in pdf
    none_left = render_html(build_report("Patient/p1", "p1", 14,
                                         [_home(128, 78, 0)]))
    assert "All 1 record(s) checked were counted." in none_left
    # An empty feed must not read like a full one with nothing left out.
    nothing = render_html(build_report("Patient/p1", "p1", 14, []))
    assert "No records were found to check." in nothing
    assert "were counted" not in nothing


# --- Through the route (#893 review item 2) ---------------------------------

def test_report_route_averages_and_adherence_use_only_the_home_reading(
        client, app, tenant_id, auth_headers, tenant_headers):
    """GET /r6/smbp/report/<id> with one clinic reading and one home reading:
    the averages and the adherence card describe the home reading only, the
    page says one record was left out, and the audit count is 1.

    MUTATION: the route skips build_report's filter, or audits every
    Observation -> red."""
    enroll = client.post("/r6/smbp/enroll", headers=auth_headers,
                         json={"patient_ref": "Patient/p1", "language": "en"})
    assert enroll.status_code == 201
    session_id = enroll.get_json()["id"]
    with app.app_context():
        for obs in (_home(124, 76, 0), _clinic(170, 104, 1)):
            db.session.add(R6Resource(resource_type="Observation",
                                      resource_json=json.dumps(obs),
                                      tenant_id=tenant_id))
        db.session.commit()

    resp = client.get(f"/r6/smbp/report/{session_id}", headers=tenant_headers)
    assert resp.status_code == 200
    page = resp.get_data(as_text=True)
    assert '<div class="n">124/76</div><div class="l">Overall avg' in page
    assert '<div class="n">124/76</div><div class="l">AM avg' in page
    assert ('<div class="n">1/28</div><div class="l">Adherence'
            in page), "adherence counted more than the home reading"
    assert "170/104" not in page
    assert "1 other record(s) not counted: 1 taken at a clinic visit." in page

    with app.app_context():
        details = [e.detail for e in AuditEventRecord.query.filter_by(
            tenant_id=tenant_id, resource_type="SMBPSession").all()]
    assert "smbp report readings=1" in details, details
