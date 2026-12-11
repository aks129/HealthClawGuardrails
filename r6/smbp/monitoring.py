"""SMBP monitoring math — pure. BP Observation builder + averages + adherence.

Readings are FHIR BP-panel Observations (LOINC 85354-9 or 55284-4) with
systolic (8480-6) and diastolic (8462-4) components in mm[Hg]. AM/PM is derived from the
effectiveDateTime hour (< 12:00 local-naive => AM, else PM).

A HOME reading carries either BP panel code, both BP components and no
`encounter`: the convention r6/smbp/trend.py and demo_history.py draw on,
where an office reading points at its visit. The panel code does not tell
home from clinic; the `encounter` does. Labs and clinic readings are not home
readings. The report counts only home readings (#893) and says how many
Observations it left out, and why (#1235). A day window applies only when
the caller passes `window_start`; the report route does not yet.
"""

from datetime import date, datetime, timedelta

from r6.safe_read import as_dict, as_list, codes, is_number, string_field

#: Both LOINC codes feeds use for a systolic + diastolic reading (#1235).
BP_PANEL_CODES = frozenset({"85354-9", "55284-4"})

#: Why an Observation is not a home reading, checked in this order, so each
#: Observation lands in exactly one. Counts only: no value leaves this module.
EXCLUSION_REASONS = ("not_bp_panel", "clinic", "missing_component",
                     "out_of_window")

UCUM_MMHG = {"unit": "mm[Hg]", "system": "http://unitsofmeasure.org", "code": "mm[Hg]"}


def build_bp_observation(patient_ref, systolic, diastolic, effective):
    """Return a FHIR BP-panel Observation dict (no id; the store assigns one)."""
    return {
        "resourceType": "Observation",
        "status": "final",
        "category": [{"coding": [{
            "system": "http://terminology.hl7.org/CodeSystem/observation-category",
            "code": "vital-signs"}]}],
        "code": {"coding": [{"system": "http://loinc.org", "code": "85354-9",
                             "display": "Blood pressure panel"}]},
        "subject": {"reference": patient_ref},
        "effectiveDateTime": effective,
        "component": [
            {"code": {"coding": [{"system": "http://loinc.org", "code": "8480-6",
                                  "display": "Systolic blood pressure"}]},
             "valueQuantity": {"value": systolic, **UCUM_MMHG}},
            {"code": {"coding": [{"system": "http://loinc.org", "code": "8462-4",
                                  "display": "Diastolic blood pressure"}]},
             "valueQuantity": {"value": diastolic, **UCUM_MMHG}},
        ],
    }


def _components(obs):
    """Return (systolic, diastolic) from a BP-panel Observation, or (None, None).

    A component of the wrong shape, or a value that is not a finite number
    (a string, NaN, Infinity), reads as missing, so the reading is skipped
    rather than raising in the averages or the triage band (#879).
    """
    sys_v = dia_v = None
    for c in as_list(obs.get("component")):
        c = as_dict(c)
        code = next(iter(codes(c.get("code"))), None)
        val = as_dict(c.get("valueQuantity")).get("value")
        if not is_number(val):
            continue
        if code == "8480-6":
            sys_v = val
        elif code == "8462-4":
            dia_v = val
    return sys_v, dia_v


def slot_of(effective):
    """AM/PM from an ISO effectiveDateTime (hour < 12 => AM).

    Reads the literal hour field of the timestamp; any timezone offset is
    intentionally ignored — the patient's wall-clock hour defines the slot
    (a "morning reading" is morning where the patient is, not in UTC).
    """
    try:
        hour = int(effective[11:13])
    except (ValueError, IndexError):
        return "AM"
    return "AM" if hour < 12 else "PM"


def _avg(pairs):
    if not pairs:
        return None
    sys_vals = [s for s, _ in pairs]
    dia_vals = [d for _, d in pairs]
    return {"systolic": round(sum(sys_vals) / len(sys_vals)),
            "diastolic": round(sum(dia_vals) / len(dia_vals))}


def averages(observations):
    """Compute AM, PM, and overall systolic/diastolic averages + valid_days."""
    am, pm, allp = [], [], []
    days = set()
    for obs in observations:
        s, d = _components(obs)
        if s is None or d is None:
            continue
        eff = string_field(obs, "effectiveDateTime")
        allp.append((s, d))
        days.add(eff[:10])
        (am if slot_of(eff) == "AM" else pm).append((s, d))
    return {"am": _avg(am), "pm": _avg(pm), "overall": _avg(allp),
            "valid_days": len(days)}


def _as_date(value):
    """A date from a date, a datetime or an ISO string; None if unreadable."""
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def _window(window_start, days):
    """(start, end) dates of the window; (None, None) with no window_start.

    A window that cannot be built is refused with ValueError, not dropped: an
    unreadable `window_start`, or a `days` that is not a positive integer,
    would otherwise keep every reading and look like a windowed answer.
    """
    if window_start is None:
        return None, None
    start = _as_date(window_start)
    if start is None:
        raise ValueError("window_start is not a date")
    if not isinstance(days, int) or isinstance(days, bool) or days <= 0:
        raise ValueError("a window needs days to be a positive integer")
    return start, start + timedelta(days=days)


def _exclusion(obs, start, end):
    """The EXCLUSION_REASONS entry that keeps `obs` out, or None to keep it."""
    if not BP_PANEL_CODES.intersection(codes(obs.get("code"))):
        return "not_bp_panel"
    if obs.get("encounter"):
        return "clinic"
    s, d = _components(obs)
    if s is None or d is None:
        return "missing_component"
    if start is not None:
        when = _as_date(string_field(obs, "effectiveDateTime"))
        if when is None or when < start or when >= end:
            return "out_of_window"
    return None


def sort_readings(observations, window_start=None, days=None):
    """(home readings, excluded counts) from one pass over `observations`.

    The counts map each EXCLUSION_REASONS entry to how many Observations it
    kept out, so kept + sum(counts) == len(observations). home_readings
    gives the rule and the window.
    """
    start, end = _window(window_start, days)
    kept = []
    excluded = dict.fromkeys(EXCLUSION_REASONS, 0)
    for obs in observations:
        obs = as_dict(obs)
        reason = _exclusion(obs, start, end)
        if reason is None:
            kept.append(obs)
        else:
            excluded[reason] += 1
    return kept, excluded


def home_readings(observations, window_start=None, days=None):
    """The home BP readings among `observations`, in the window if one is set.

    A home reading is coded 85354-9 or 55284-4, has both components and has
    no `encounter`. Tests pin each of the three checks (#1235).

    The window is `days` calendar days from `window_start`'s date, by the
    reading's own date. A reading whose date cannot be read is outside any
    window. With no `window_start`, every home reading is kept. A window that
    cannot be built raises ValueError: an unreadable `window_start`, or a
    `days` that is not a positive integer.
    """
    return sort_readings(observations, window_start, days)[0]


def adherence(days, observations, window_start=None):
    """Completed home readings vs prescribed (2/day over the window)."""
    prescribed = days * 2
    completed = len(home_readings(observations, window_start, days))
    rate = round(completed / prescribed, 2) if prescribed else 0.0
    return {"completed": completed, "prescribed": prescribed, "rate": rate}
