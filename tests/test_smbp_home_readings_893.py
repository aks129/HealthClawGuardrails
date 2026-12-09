"""#893: the SMBP report counts home blood-pressure readings only, inside the
monitoring window.

Before the fix, adherence() counted every Observation the patient had, a lab
result included, and the report averaged clinic readings in with home ones.
Dates here are built from a fixed base date, never from today (#1084).
"""

from datetime import date, timedelta

from r6.smbp.monitoring import adherence, build_bp_observation, home_readings
from r6.smbp.report import build_report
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
