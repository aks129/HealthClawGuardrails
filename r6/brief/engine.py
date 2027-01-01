"""Appointment Brief engine — pure function, no I/O.

Converts FHIR R4 resource lists into a structured BriefResult. Each field
carries a source citation (resourceType + id) so the UI can link back to the
exact record that produced the claim. One row stands for several records and
cites none: the count of conditions we cannot name (`count_unnamed`).

Design rules (enforced by tests):
1. Unknown is never absent. Empty input lists produce empty section lists,
   not "none" strings. The template decides how to render an empty section.
   Care gaps go further and carry their own state (see CareGapsSection): for
   that section an empty list is itself a clinical claim, so it is only made
   when the screening review actually produced one.
2. No inference. Every output field projects a literal value from the record.
   The engine never derives a clinical conclusion the record doesn't state.
   Two rows state a plain fact about the records instead: that count, and
   that a planned visit's date is before the `today` the caller passes.
3. Read-only. The engine has no write path. It never modifies the input dicts.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field

from r6 import terminology
from r6.condition_names import join_same_name
from r6.labs.interpret import LOINC_RANGES
from r6.medication_standing import (LISTED, PAST, PAUSED, WORDS, standing,
                                    status_note)
from r6.safe_read import as_dict, as_list, codes, codings, is_number
from r6.voice import PATIENT, SAMPLE

logger = logging.getLogger(__name__)


@dataclass
class BriefField:
    label: str        # patient-facing label ("Hypertension")
    value: str        # patient-facing value ("Active since 2021-03")
    source_type: str  # FHIR resourceType ("Condition")
    source_id: str    # FHIR resource.id for the "View source" link; "" when
                      # the row stands for records with nothing in common
    #: Every record behind the row, when one condition was sent several times.
    source_ids: list[str] = field(default_factory=list)


# The care-gaps section has three states, not two: gaps found, no gaps found,
# and could-not-evaluate. The third one exists because the first two are both
# answers and the empty list that used to stand in for a failure reads to a
# patient as "you are up to date on your cancer screenings" (#381). Modelled
# on r6/labs/interpret.py's _indeterminate(): a result we could not judge
# carries a reason and is never dressed up as a clean one.
CARE_GAPS_OK = "ok"
CARE_GAPS_UNAVAILABLE = "unavailable"

CARE_GAPS_REASON_NO_RESULT = "the screening review did not run"
CARE_GAPS_REASON_ENGINE_ERROR = "the screening review could not be completed"
CARE_GAPS_REASON_UNREADABLE = "the screening review returned an unreadable result"


@dataclass
class CareGapsSection:
    """The care-gaps fields plus whether the screening review ran.

    Deliberately not a bare list. A list carries two states and the third one
    is the whole point, so callers have to reach through `.fields` — which
    makes "could not evaluate" impossible to mistake for "nothing is due".
    `status` defaults to unavailable: the ok state is earned, never assumed.
    """
    fields: list[BriefField] = field(default_factory=list)
    status: str = CARE_GAPS_UNAVAILABLE
    reason: str = CARE_GAPS_REASON_NO_RESULT
    #: The review's own code for what it could not decide (the consumer
    #: summary's `unevaluated`, e.g. "birth-date-unavailable"), or "". Lets
    #: a page tell "the record lacks a date of birth" from "we could not
    #: run" without matching prose (#1038 QA F5).
    cause: str = ""


@dataclass
class BriefResult:
    problems: list[BriefField] = field(default_factory=list)
    medications: list[BriefField] = field(default_factory=list)
    labs: list[BriefField] = field(default_factory=list)
    # How a result moved over time (the KDIGO creatinine check, #867), kept
    # apart from `labs`, which lists single readings.
    lab_trends: list[BriefField] = field(default_factory=list)
    care_gaps: list[BriefField] = field(default_factory=list)
    visits: list[BriefField] = field(default_factory=list)
    # care_gaps alone cannot say whether it is empty because nothing is due or
    # because nothing ran. These two say which.
    care_gaps_status: str = CARE_GAPS_UNAVAILABLE
    care_gaps_reason: str = CARE_GAPS_REASON_NO_RESULT
    care_gaps_cause: str = ""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

#: We hold a code but our terminology table cannot name it. Distinct from
#: UNKNOWN on purpose: after #382 the brief reads REDACTED resources, so an
#: unrecognised code arrives with its upstream text and display stripped and
#: would otherwise be indistinguishable from a record that never had a code
#: at all. Collapsing the two hands a clinician a document full of "Unknown"
#: with no way to tell an absent entry from a stripped one — the #376 hole
#: that #382 warns the naive fix creates.
UNLABELLED = "Recorded, name unavailable"

#: No code element at all. There is nothing to name.
UNKNOWN = "Unknown"

#: A medicine on the list whose name we cannot show (#884 G7). Shared with
#: the action rail, so it lives in the core (r6/actions/vocabulary.py).
from r6.actions.vocabulary import MEDICINE_UNNAMED  # noqa: E402

#: What the brief says where the record holds no value it can show.
#: Not "Dose not listed": an RxNorm name carries the strength ("Metformin
#: 500 mg"), so that sat beside the dose it said was missing. What is left
#: out is the directions, Dosage.text, which is free text from the source
#: system (#884 QA F3). No "your", so it reads the same on sample records.
DOSE_NOT_LISTED = "How to take it isn't shown here."
#: An order whose status is missing, malformed, or not one FHIR defines.
#: Shown, never dropped: a list with a hole in it looks complete (#1297).
MEDICINE_UNCLEAR = ("We couldn't read all of this record, so we can't tell if "
                    "this is a current medicine.")
#: An order whose status is "unknown": the record was read, and it says the
#: source does not know.
MEDICINE_NOT_STATED = ("This record doesn't say if this is a current "
                       "medicine.")
#: Added to either of those two for the person whose records they are.
CHECK_WITH = " Check with a pharmacist or doctor."
#: A condition whose clinical status is there and is malformed, or is not a
#: code FHIR defines.
CONDITION_UNCLEAR = ("We couldn't read all of this record, so we can't tell "
                     "if this is a current condition. Check with a doctor.")
#: One whose clinical status is "unknown": read, and the source does not know.
CONDITION_NOT_STATED = ("This record doesn't say if this is a current "
                        "condition. Check with a doctor.")
#: A result with a number in a unit the brief does not recognise. The
#: number is not shown (R884-1: only an allowlisted unit is ever paired with
#: one), but the row stays, so a clinician knows the test was done (#1038
#: ruling F4). Also a coded result the source sent only as words, which are
#: never shown (#877), or sent empty. A lab with no value element, or a null
#: one, is left off, and so is one sent as plain text (`valueString`).
RESULT_ON_FILE = "Result on file \u2014 see your record"
#: A malformed number, coded result or `component`. The row stays, named by its own
#: code: a lab that vanished would look not done.
RESULT_UNREADABLE = "We couldn't read this result"
#: A lab or a visit that failed while we read it. It keeps a row that says
#: so; a condition says CONDITION_UNCLEAR and a medicine MEDICINE_UNCLEAR.
RECORD_UNREADABLE = ("We couldn't read all of this record. Check with a "
                     "doctor.")
#: The last visit row, when some we could not read got no place. A visit still
#: to come could be one of them.
MORE_VISITS_NAME = "More visits"
MORE_VISITS_UNREAD = ("More on file that we couldn't read. Check with a "
                      "doctor.")
#: RESULT_ON_FILE about a made-up sample person (r6/voice.py).
SAMPLE_RESULT_ON_FILE = "Result on file \u2014 see these made-up records"
#: The last lab row, when there are more results than the list shows.
MORE_RESULTS_NAME = "More results"
MORE_RESULTS = "{} more on file \u2014 see your record"
SAMPLE_MORE_RESULTS = "{} more on file \u2014 see these made-up records"


#: SNOMED "no known allergy" (716186003 and its descendants) and "patient
#: not asked" (1631000175102): terminology.ABSENCE_CONCEPTS, the one source
#: (#950). Their labels are statements about allergies, not names: an active
#: Condition coded 716186003 read "No known allergy: Active" on the brief, a
#: fact about the person no one attested (#949 F3).
_is_absence = terminology.is_absence_coding


def _names_an_absence(concept: dict) -> bool:
    return any(_is_absence(c) for c in codings(concept))


def _only_absences(resource: dict) -> bool:
    """Coded as an absence and nothing else: no clinical finding, so not a
    condition or a result. Shown as "Recorded, name unavailable · Active"
    it read as a mystery illness (#949 patient tester). Any other coding,
    odd or not, keeps the row, unlabeled."""
    coded = as_dict(resource.get("code")).get("coding")
    return (isinstance(coded, list) and bool(coded)
            and all(_is_absence(c) for c in coded))


def _concept_label(concept, lookup=None) -> str | None:
    """The server's name for a CodeableConcept, looked up by code in
    r6/terminology.py, or None.

    Never `text` or `coding[].display`. Those are the two fields a real feed
    puts patient names in, and CLAUDE.md forbids carrying them. The route
    redacts first, which strips both and writes back table labels; the
    engine does not lean on that (#884 QA F3), so it reads only the codes.
    `lookup` is which of terminology's code-keyed readers names it, by
    default `terminology.lookup` (read at call time, so a test can stub it).
    """
    lookup = lookup or terminology.lookup
    if not isinstance(concept, dict):
        return None
    if _names_an_absence(concept):
        return None
    for coding in codings(concept):
        label = lookup(coding.get("system"), coding.get("code"))
        if label:
            return label
    return None


def _has_code(concept) -> bool:
    """A coding was recorded: a code, or the system redaction leaves when
    it drops a malformed code (#957). That entry reads "Recorded, name
    unavailable", never "Unknown", which read like a mystery illness."""
    return any(c.get("code") or c.get("system") for c in codings(concept))


def _code_text(resource: dict, lookup=None) -> str:
    """Best human-readable label from a FHIR code element.

    Three outcomes, never two: a label we can stand behind, a code we hold
    but cannot name, or nothing recorded.
    """
    code = resource.get("code") or resource.get("medicationCodeableConcept") or {}
    label = _concept_label(code, lookup)
    if label:
        return label
    if _has_code(code):
        return UNLABELLED
    return UNKNOWN


_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun",
           "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _date_display(value: str) -> str:
    """One date style on the brief (#884 G7): "Oct 6, 2026", or "Oct 2026"
    / "2026" when the record holds only that much. Anything unreadable is
    left out rather than shown raw."""
    if not isinstance(value, str):
        return ""
    parts = value[:10].split("-")
    try:
        year = int(parts[0])
        if len(parts) == 1:
            return str(year)
        month_n = int(parts[1])
        # Month 00 indexed _MONTHS[-1] and read as December (#884 QA).
        if not 1 <= month_n <= 12:
            return ""
        month = _MONTHS[month_n - 1]
        if len(parts) == 2:
            return f"{month} {year}"
        day = int(parts[2])
        if not 1 <= day <= 31:
            return ""
        return f"{month} {day}, {year}"
    except (ValueError, IndexError):
        return ""


def _onset_display(resource: dict) -> str:
    """Best onset date string from a Condition resource."""
    onset = _onset_key(resource)
    if len(onset) >= 7:
        return _date_display(onset[:7])  # month precision: "Mar 2021"
    return ""


def _effective_display(resource: dict) -> str:
    """Best effective date string from an Observation resource."""
    dt = (
        resource.get("effectiveDateTime")
        or resource.get("effectivePeriod", {}).get("start")
        or resource.get("issued")
        or ""
    )
    if dt and len(dt) >= 10:
        return _date_display(dt)
    return ""


#: The units the brief recognises, each mapped to how it reads. A closed
#: list of exact, case-sensitive tokens, as careagents/agent.py keeps for
#: the model (R875-3): any other string, however unit-shaped, could be a
#: word, so it is never shown (R884-1). Every value here is a fixed string
#: from this table, so nothing the record wrote ever reaches the page.
#: UCUM's bracket forms read as their plain spelling; both spellings are
#: accepted.
_UNIT_DISPLAY = {
    # US conventional
    "mg/dL": "mg/dL", "g/dL": "g/dL", "ng/mL": "ng/mL", "pg/mL": "pg/mL",
    "ng/dL": "ng/dL", "ug/dL": "ug/dL", "mEq/L": "mEq/L",
    # SI
    "mmol/L": "mmol/L", "umol/L": "umol/L", "µmol/L": "µmol/L",
    "nmol/L": "nmol/L", "pmol/L": "pmol/L", "mmol/mol": "mmol/mol",
    "g/L": "g/L", "mg/L": "mg/L", "ug/L": "ug/L",
    "10*9/L": "10^9/L", "10^9/L": "10^9/L", "10*12/L": "10^12/L",
    "10^12/L": "10^12/L",
    # either
    "%": "%", "U/L": "U/L", "[IU]/L": "IU/L", "IU/L": "IU/L",
    "mm[Hg]": "mmHg", "mmHg": "mmHg",
    "mL/min/{1.73_m2}": "mL/min/1.73m2", "mL/min/1.73m2": "mL/min/1.73m2",
    "10*3/uL": "K/µL", "K/uL": "K/µL", "x10E3/uL": "K/µL",
    "10^3/uL": "K/µL",
    "10*6/uL": "10^6/uL", "10^6/uL": "10^6/uL",
    "fL": "fL", "pg": "pg", "mg/mmol": "mg/mmol", "mg/g": "mg/g",
    "[pH]": "pH", "pH": "pH",
    # Body measurements. Without them a height or weight had no unit the
    # brief recognised, so its row read "Result not listed", and once empty
    # rows were dropped it vanished from the brief (#1038 review).
    "cm": "cm", "m": "m", "[in_i]": "in", "in": "in",
    "kg": "kg", "g": "g", "[lb_av]": "lb", "lb": "lb",
    # Thyroid and anticoagulation results (#1038 ruling F4). INR has no
    # unit; UCUM writes it as the annotation {INR}.
    "uIU/mL": "uIU/mL", "m[IU]/L": "mIU/L", "mIU/L": "mIU/L",
    "{INR}": "INR",
}


def _number(value) -> str | None:
    """A finite number as text ("128", "6.1"), else None: a string, a bool,
    NaN or an infinity in `value` is not a measurement (R884-1)."""
    if not is_number(value):
        return None
    return str(int(value)) if float(value).is_integer() else f"{value:g}"


def _odd_number(vq) -> bool:
    """True when a `valueQuantity` is there and we cannot read its number.
    One with no number at all says nothing, so it is not odd."""
    if vq is None:
        return False
    return not isinstance(vq, dict) or (
        vq.get("value") is not None and _number(vq["value"]) is None)


def _unit(vq: dict, analyte_codes) -> str | None:
    """The unit the reading stated, as the brief shows it, or None when it
    stated one the brief does not recognise (#884 QA F1).

    Never a unit the reading did not state: a creatinine reported in
    umol/L is not "mg/dL" because that is creatinine's usual unit. So:
    - its code (any system, or none) or its unit string is an exact
      allowlist token: that unit;
    - neither is present at all: the analyte's usual unit, or none;
    - anything else: None, and the caller shows no number.
    """
    vq = as_dict(vq)
    stated = [v for v in (vq.get("code"), vq.get("unit"))
              if v is not None and v != ""]
    for value in stated:
        if isinstance(value, str) and value in _UNIT_DISPLAY:
            return _UNIT_DISPLAY[value]
    if stated:
        return None
    for analyte in analyte_codes:
        known = _KNOWN_UNITS.get(analyte) or (
            LOINC_RANGES.get(analyte) or {}).get("unit")
        if known in _UNIT_DISPLAY:
            return _UNIT_DISPLAY[known]
    return ""


def _obs_value(obs: dict) -> str:
    """Human-readable value + unit from an Observation: a finite number and
    the unit it stated; RESULT_ON_FILE for a number in a unit the brief does
    not recognise or a coded value with no code; RESULT_UNREADABLE for a
    malformed number, coded value or `component`; or "" when there is no value (the
    caller drops the row).
    """
    if "valueQuantity" in obs:
        vq = as_dict(obs["valueQuantity"])
        value = _number(vq.get("value"))
        if value is None:
            return (RESULT_UNREADABLE if _odd_number(obs["valueQuantity"])
                    else "")
        unit = _unit(vq, codes(obs.get("code")))
        if unit is None:
            return RESULT_ON_FILE
        return f"{value} {unit}".strip()
    # No valueString branch. It is free text from the source system with no
    # code to label it by, so nothing here can stand behind it (#877). The
    # route strips it already (apply_redaction); the engine does not lean
    # on that, because the brief reaches chat and text messages.
    if "valueCodeableConcept" in obs:
        # A coded value we cannot name is still a value: "Result not
        # listed" said there was none (#949 review).
        vcc = obs["valueCodeableConcept"]
        if _has_code(vcc):
            return _concept_label(vcc) or UNLABELLED
        if vcc is None:
            return ""
        coding = vcc.get("coding", []) if isinstance(vcc, dict) else None
        if isinstance(coding, list) and all(
                isinstance(c, dict) for c in coding):
            return RESULT_ON_FILE
        return RESULT_UNREADABLE
    return _blood_pressure(obs)


#: LOINC systolic and diastolic, the two components of a blood pressure
#: panel. The panel itself has no value; the numbers live here.
_SYSTOLIC, _DIASTOLIC = "8480-6", "8462-4"

#: Known units for codes LOINC_RANGES does not carry.
_KNOWN_UNITS = {_SYSTOLIC: "mm[Hg]", _DIASTOLIC: "mm[Hg]"}


def _blood_pressure(obs: dict) -> str:
    """"120/80 mmHg" from a panel's components (#884 G7: the row showed a
    date and no numbers), RESULT_ON_FILE when a reading is in a unit the
    brief does not recognise, RESULT_UNREADABLE when `component` is not a
    list or something malformed in it leaves no whole reading, or ""."""
    values = {}
    unit = ""
    odd = False
    components = obs.get("component")
    if components is not None and not isinstance(components, list):
        return RESULT_UNREADABLE
    for comp in components or []:
        if not isinstance(comp, dict):
            odd = True
            continue
        comp_codes = codes(comp.get("code"))
        vq = as_dict(comp.get("valueQuantity"))
        value = _number(vq.get("value"))
        if value is None:
            odd = odd or _odd_number(comp.get("valueQuantity"))
            continue
        for key in (_SYSTOLIC, _DIASTOLIC):
            if key in comp_codes:
                comp_unit = _unit(vq, [key])
                if comp_unit is None:
                    # A unit we do not recognise: no number is shown.
                    return RESULT_ON_FILE
                values[key] = value
                unit = unit or comp_unit
    if _SYSTOLIC not in values or _DIASTOLIC not in values:
        return RESULT_UNREADABLE if odd else ""
    return f"{values[_SYSTOLIC]}/{values[_DIASTOLIC]} {unit}".strip()


def _medication_display(resource: dict) -> str:
    """Human-readable medication name from a MedicationRequest, by code.

    medicationReference.display is upstream text with no code behind it, so
    it is never shown (#884 QA F3). A reference or a code we cannot name is
    the plain sentence MEDICINE_UNNAMED, as is a request with nothing to
    name it by (#884 G7).
    """
    return (_concept_label(resource.get("medicationCodeableConcept"))
            or MEDICINE_UNNAMED)


def _visit_kind(enc: dict) -> str:
    """What kind of visit, by code: its type, then its class. Every visit
    read "Visit" (visit brief, 2026-10-26, item 5): real feeds type a visit with a local or CPT
    code the label table does not name, but nearly all carry a class.
    `class` is a Coding in R4 and a list of CodeableConcepts in R5/R6."""
    concepts = [t for t in enc.get("type") or [] if isinstance(t, dict)]
    cls = enc.get("class")
    if isinstance(cls, dict):
        concepts.append({"coding": [cls]} if "code" in cls else cls)
    elif isinstance(cls, list):
        concepts.extend(c for c in cls if isinstance(c, dict))
    for concept in concepts:
        label = (_concept_label(concept, terminology.visit_label)
                 or _concept_label(concept))
        if label:
            return label
    return ""


def _encounter_display(enc: dict) -> str:
    """Human-readable label for an Encounter: the visit type by code, never
    its upstream text."""
    type_text = _visit_kind(enc)
    period = enc.get("period", {})
    date = _date_display(
        period.get("start") or enc.get("meta", {}).get("lastUpdated", ""))
    return (type_text or "Visit") + (f" ({date})" if date else "")


# ---------------------------------------------------------------------------
# Section builders (pure, exported for unit testing)
# ---------------------------------------------------------------------------

#: What reading a field of the wrong shape raises. A failed database read or
#: audit write is none of these, so it still fails the brief.
_ODD_DATA = (AttributeError, LookupError, OverflowError, RecursionError,
             TypeError, ValueError)


def _readable(kind: str, records: list[dict],
              read) -> tuple[list[dict], list[dict]]:
    """`records` in two lists: those `read` gets through, and those it fails
    on. One odd record costs its own row, never the brief. `read` must read
    whatever the section goes on to use."""
    good, odd = [], []
    for record in records:
        try:
            read(record)
        except _ODD_DATA as exc:
            logger.warning("appointment brief: a %s could not be read (%s)",
                           kind, type(exc).__name__)
            odd.append(record)
        else:
            good.append(record)
    return good, odd


def _name_or(name, record: dict, otherwise: str) -> str:
    """`name(record)`, or `otherwise` when that is what failed."""
    try:
        return name(record) or otherwise
    except _ODD_DATA:
        return otherwise


def _day(value) -> str:
    """A date to sort by. One that is not text cannot be sorted or shown."""
    if not isinstance(value, str):
        raise TypeError("date is not text")
    return value


_ACTIVE_CONDITION_STATUSES = {"active", "recurrence", "relapse"}
#: The clinical statuses that say a condition is not current. Only these take
#: one off the list; any other status there keeps it (CONDITION_UNCLEAR).
_PAST_CONDITION_STATUSES = {"inactive", "remission", "resolved"}


def _codings(resource: dict) -> list[tuple[str, str]]:
    """(canonical system, code) for each coding of `resource.code`."""
    out = []
    for coding in codings(resource.get("code")):
        code = coding.get("code")
        if isinstance(code, (str, int)) and not isinstance(code, bool) \
                and str(code).strip():
            out.append((terminology.canonical_system(coding.get("system")),
                        str(code).strip()))
    return out


#: Code systems that say a code is missing, not what the condition is.
_NOT_A_CODE_SYSTEMS = frozenset({
    terminology._HL7 + "v3-NullFlavor",
    terminology._HL7 + "data-absent-reason",
})


def _identity(resource: dict) -> frozenset | None:
    """Every real coding of the entry, as one set, or None when it has none.

    The WHOLE set, not one preferred coding: a feed can map a problem to a
    broad SNOMED parent such as 363346000 "Malignant neoplastic disease" and
    put the site in ICD-10-CM, so lung and breast cancer share a SNOMED code
    and differ only in the ICD (#1038 QA R2-1). Repeats are one problem only
    when every code matches. The one exception is a pair with the same name
    and statuses, one coded only in ICD-10-CM and one only in SNOMED CT
    (r6/condition_names.py). When in doubt the brief shows a duplicate; it
    never hides a condition. A coding with no system, or a null flavour
    or data-absent reason, names nothing and is left out of the set.
    """
    real = frozenset((s, c) for s, c in _codings(resource)
                     if s and s not in _NOT_A_CODE_SYSTEMS)
    return real or None


def _onset_key(resource: dict) -> str:
    """The raw onset, for ordering repeats of one condition: the first of
    the three that is a date. ISO dates sort as strings; an entry with no
    onset sorts before any that has one."""
    for onset in (resource.get("onsetDateTime"),
                  as_dict(resource.get("onsetPeriod")).get("start"),
                  resource.get("recordedDate")):
        if _date_display(onset):
            return onset
    return ""


def _names_a_visit(resource: dict) -> bool:
    """Coded as an encounter, examination or screening (ICD-10-CM Z00-Z13,
    the SNOMED concepts in r6/terminology.py), and as nothing else. Shown as
    a condition, "Adult health examination: Active since ..." told a
    clinician the person has a check-up (visit brief, 2026-10-26, item 2)."""
    pairs = _codings(resource)
    return bool(pairs) and all(
        terminology.is_encounter_concept(s, c) for s, c in pairs)


def _earlier_onset(mine: str, theirs: str) -> bool:
    """True when `mine` should stand for the group over `theirs`: the earlier
    date, compared at the precision both share; on a tie there ("2019" and
    "2019-05-01"), the more precise one, so the row keeps a date it can show
    (#1038 QA R2-2). An onset beats none."""
    if not mine:
        return False
    if not theirs:
        return True
    a, b = mine[:10], theirs[:10]
    common = min(len(a), len(b))
    if a[:common] != b[:common]:
        return a[:common] < b[:common]
    return len(a) > len(b)


def _first_of_each(conditions: list[tuple[dict, str]]
                   ) -> list[tuple[dict, str]]:
    """One entry per condition: entries with the same full set of real
    codings (`_identity`) are one problem written down more than once when
    they give the same current status, or when none of them says if it is
    current (visit brief, 2026-10-26, item 1: one condition listed three
    times).

    The EARLIEST onset stands for them: "Active since" the first time it was
    recorded is the date a clinician wants (#1038 ruling). Only an exact key
    match merges, so nothing chains from one entry to another, and an entry
    with no real coding is never merged.

    An entry that does not say whether the condition is current gives way to
    one that says it is, and lends it no date: the condition is listed once,
    as current. When none says so and we could not read one of them, the
    entry kept says we could not read it all, whichever came first.
    """
    kept: list[tuple[dict, str]] = []
    slot: dict[tuple, int] = {}
    for c, status in conditions:
        ident = _identity(c)
        if ident is None:
            kept.append((c, status))
            continue
        key = (status if status in _ACTIVE_CONDITION_STATUSES else "", ident)
        if key not in slot:
            slot[key] = len(kept)
            kept.append((c, status))
            continue
        first, first_status = kept[slot[key]]
        if _earlier_onset(_onset_key(c), _onset_key(first)):
            first = c
        # "" is a status we could not read; only it and "unknown" can differ
        # here.
        kept[slot[key]] = (first, status if status == first_status else "")
    current = {ident for status, ident in slot if status}
    return [(c, status) for c, status in kept
            if status in _ACTIVE_CONDITION_STATUSES
            or _identity(c) not in current]


#: verificationStatus codes that say the entry is not a condition the
#: person has. Dropped before the repeats are merged, so a refuted entry
#: can never date a real one (#1038 QA R2-3).
_NOT_THE_PERSONS = frozenset({"refuted", "entered-in-error"})

#: How a row names its clinical status. A recurrence beside an active row
#: of the same condition reads as what it is, not as a duplicate (R2-4).
_STATUS_WORD = {"active": "Active", "recurrence": "Recurrence",
                "relapse": "Relapse"}


def _verification(resource: dict) -> set[str]:
    return set(codes(resource.get("verificationStatus")))


def build_problems(conditions: list[dict]) -> list[BriefField]:
    """Active problem list from Condition resources. One whose clinical
    status is there but does not say if it is current keeps its row and says
    so. One with no clinical status is left off (#1306)."""
    def read(c: dict) -> None:
        codes(c.get("clinicalStatus"))
        for part in (_only_absences, _names_a_visit, _verification, _identity,
                     _onset_display, _code_text):
            part(c)

    active = []
    conditions, odd = _readable("condition", conditions, read)
    for c in conditions:
        clinical = c.get("clinicalStatus")
        # The first current or past status, so an unrecognised code listed
        # before it hides nothing. When there is none, "unknown" if it says
        # so.
        said = codes(clinical)
        status = next((s for s in said if s in _ACTIVE_CONDITION_STATUSES
                       or s in _PAST_CONDITION_STATUSES),
                      "unknown" if "unknown" in said else "")
        if clinical is None or status in _PAST_CONDITION_STATUSES \
                or _only_absences(c):
            continue
        if _names_a_visit(c) or _verification(c) & _NOT_THE_PERSONS:
            continue
        active.append((c, status))
    rows = []
    firsts = _first_of_each(active)
    status_of = {id(c): status for c, status in firsts}
    for c, status in firsts:
        ident, label = _identity(c), _code_text(c)
        rows.append((None if label == UNLABELLED else label, [c] + [
            other for other, theirs in active if other is not c
            and ident and (theirs, _identity(other)) == (status, ident)]))
    out = []
    for _name, records in join_same_name(rows):
        c = records[0]
        status = status_of[id(c)]
        for other in records[1:]:
            if _earlier_onset(_onset_key(other), _onset_key(c)):
                c = other
        label = _code_text(c)
        onset = _onset_display(c)
        if status in _STATUS_WORD:
            value = _STATUS_WORD[status] + (f" since {onset}" if onset else "")
        else:
            value = (CONDITION_NOT_STATED if status == "unknown"
                     else CONDITION_UNCLEAR)
        out.append(BriefField(
            label=label,
            value=value,
            source_type="Condition",
            source_id=c.get("id", ""),
            source_ids=[r.get("id", "") for r in records
                        ] if len(records) > 1 else [],
        ))
    for c in odd:
        out.append(BriefField(
            label=_name_or(_code_text, c, UNLABELLED),
            value=CONDITION_UNCLEAR,
            source_type="Condition",
            source_id=c.get("id", ""),
        ))
    return out


def build_medications(medication_requests: list[dict],
                      voice: str = PATIENT) -> list[BriefField]:
    """Medicines from MedicationRequest resources: those that may be current,
    then the orders that are not a claim that the person takes the medicine
    (r6/medication_standing.py). What sets one of those apart is in its name,
    because a page may list names alone under "Current medicines" (#1293).

    Left off: an order the record calls past, and one on hold that is
    otherwise an ordinary order. An order whose status we cannot read keeps
    its row, and says so. A listed medicine that another order says not to
    use has a row for each.
    """
    # The name is all that can fail here; `standing` reads any shape.
    _, odd = _readable("medicine order", medication_requests,
                       _medication_display)
    current = []
    apart = {why: [] for why in WORDS}
    for m in medication_requests:
        why = standing(m)
        status = m.get("status")
        if why in (PAST, PAUSED):
            continue
        name = _name_or(_medication_display, m, MEDICINE_UNNAMED)
        if why == LISTED:
            # Dosage.text is free text from the source system, with no code
            # to label it by, so it is not shown (#884 QA F3).
            value = DOSE_NOT_LISTED
            unread = any(m is o for o in odd)
            if status != "active" or unread:
                value = (MEDICINE_NOT_STATED if status == "unknown"
                         and not unread else MEDICINE_UNCLEAR)
                value += "" if voice == SAMPLE else CHECK_WITH
            rows = current
        else:
            heading, value, tell = WORDS[why]
            note = status_note(m)
            value += " " + note if note else ""
            value += "" if voice == SAMPLE else tell
            if name == MEDICINE_UNNAMED:
                name = "a medicine we can't name"
            name = f"{heading}: {name}"
            rows = apart[why]
        rows.append(BriefField(
            label=name,
            value=value,
            source_type="MedicationRequest",
            source_id=m.get("id", ""),
        ))
    return current + [row for rows in apart.values() for row in rows]


_MAX_LABS = 10
#: What a row says when its result, or the name of its test, cannot be shown.
_RESULT_NOT_SHOWN = {RESULT_ON_FILE, RESULT_UNREADABLE, UNLABELLED}
_TEST_NOT_NAMED = {UNLABELLED, UNKNOWN}
#: FHIR's observation categories other than "laboratory".
_NOT_LAB_CATEGORIES = {"activity", "exam", "imaging", "procedure",
                       "social-history", "survey", "therapy", "vital-signs"}
#: LOINC codes of FHIR's vital-signs profiles, with the older blood pressure
#: panel and pulse oximetry: home readings often carry no category.
_VITAL_CODES = {"85353-1", "9279-1", "8867-4", "2708-6", "59408-5", "8310-5",
                "8302-2", "9843-4", "29463-7", "39156-5", "85354-9",
                "55284-4", _SYSTOLIC, _DIASTOLIC}


def _is_lab(obs: dict) -> bool:
    """False when the record's category says otherwise, or it gives none we
    know and its code is a vital sign's. Anything else may be a lab, so it is
    counted as one."""
    said = {code for concept in as_list(obs.get("category"))
            for code in codes(concept)}
    if "laboratory" in said:
        return True
    return not (said & _NOT_LAB_CATEGORIES
                or _VITAL_CODES.intersection(codes(obs.get("code"))))


def build_labs(observations: list[dict],
               voice: str = PATIENT) -> list[BriefField]:
    """Ten recent results from Observation resources, and a last row that
    counts any more labs.

    A result we can name and show takes a place before one we cannot, however
    much older it is; the ten then read newest first. Vitals can take a place
    but are not counted in the last row, which is about labs, unless we could
    not read them. A lab with no value element, or a null one, is left off, and
    so is one sent as plain text (`valueString`); an empty coded value, or a
    result we cannot read, keeps its row. `voice`
    words the rows about the sample person on made-up records."""

    def _sort_key(obs: dict) -> str:
        return _day(
            obs.get("effectiveDateTime")
            or obs.get("effectivePeriod", {}).get("start")
            or obs.get("issued")
            or ""
        )

    def no_result(obs: dict) -> bool:
        # A row with no result tells a clinician nothing and pushed real
        # results out of the ten slots (visit brief, 2026-10-26, item 4).
        return _only_absences(obs) or not _obs_value(obs)

    def read(obs: dict) -> None:
        # Asked first: with no result, a date we cannot read is no matter.
        if no_result(obs):
            return
        for part in (_sort_key, _is_lab, _effective_display):
            part(obs)
        _code_text(obs, terminology.lab_label)

    observations, odd = _readable("lab", observations, read)
    sorted_obs = sorted((o for o in observations if not no_result(o)),
                        key=_sort_key, reverse=True)
    shown, not_shown = [], []
    for place, obs in enumerate(sorted_obs):
        value = _obs_value(obs)
        # LOINC's long name made plain ("Anion gap", not "Anion gap in
        # Serum or Plasma by calculation"), still keyed by code.
        label = _code_text(obs, terminology.lab_label)
        (not_shown if value in _RESULT_NOT_SHOWN or label in _TEST_NOT_NAMED
         else shown).append((place, obs, label, value))
    # Last: one we could not read has no date we can trust.
    unread = [(len(sorted_obs) + n, obs, _name_or(
        lambda o: _code_text(o, terminology.lab_label), obs, UNLABELLED),
        RECORD_UNREADABLE) for n, obs in enumerate(odd)]
    found = shown + not_shown + unread
    out = []
    for _, obs, label, value in sorted(found[:_MAX_LABS],
                                       key=lambda row: row[0]):
        if value == RESULT_ON_FILE and voice == SAMPLE:
            value = SAMPLE_RESULT_ON_FILE
        date = "" if value == RECORD_UNREADABLE else _effective_display(obs)
        display_value = value + (f" ({date})" if date else "")
        out.append(BriefField(
            label=label,
            value=display_value,
            source_type="Observation",
            source_id=obs.get("id", ""),
        ))
    # One we could not read is counted whatever it is: it must not vanish.
    more = sum(value in (RECORD_UNREADABLE, RESULT_UNREADABLE) or _is_lab(obs)
               for _, obs, _, value in found[_MAX_LABS:])
    if more:
        out.append(BriefField(
            label=MORE_RESULTS_NAME,
            value=(SAMPLE_MORE_RESULTS if voice == SAMPLE
                   else MORE_RESULTS).format(more),
            source_type="Observation",
            source_id="",
        ))
    return out


#: The same measurement under more than one LOINC code, by one name each: a
#: portal sends a height in inches and again in centimetres (#1364). FHIR's
#: vital-signs profiles, with the measured and stated height and weight. This
#: only groups; the names are in r6/terminology.py.
_VITAL_KIND = {
    "85354-9": "blood pressure", "55284-4": "blood pressure",
    _SYSTOLIC: "systolic", _DIASTOLIC: "diastolic",
    "8867-4": "heart rate", "9279-1": "breathing", "8310-5": "temperature",
    "2708-6": "oxygen", "59408-5": "oxygen",
    "8302-2": "height", "3137-7": "height", "8301-4": "height",
    "29463-7": "weight", "3141-9": "weight", "3142-7": "weight",
    "39156-5": "bmi", "9843-4": "head",
}
#: FHIR's observation categories that are neither a lab nor a vital sign.
_OTHER_CATEGORIES = {"activity", "exam", "imaging", "procedure",
                     "social-history", "survey", "therapy"}


def _result_group(obs: dict) -> str:
    """"lab", "vital" or "other", by category, then by code. One that says
    nothing we know may be a lab, so it is listed as one."""
    said = {code for concept in as_list(obs.get("category"))
            for code in codes(concept)}
    if "laboratory" in said:
        return "lab"
    if "vital-signs" in said or _VITAL_KIND.keys() & set(
            codes(obs.get("code"))):
        return "vital"
    return "other" if said & _OTHER_CATEGORIES else "lab"


def _vital_kind(obs: dict):
    """What a vital sign measures. A code we do not know is its own kind;
    readings with no code at all share one, so they cannot fill the list."""
    said = codes(obs.get("code"))
    return next((_VITAL_KIND[c] for c in said if c in _VITAL_KIND),
                frozenset(said))


def _latest_vitals(vitals: list[dict]) -> list[dict]:
    """One reading of each vital sign: the last day's, and on that day one
    whose number and name we can show, then the latest."""
    def rank(obs: dict) -> tuple:
        when = (obs.get("effectiveDateTime")
                or as_dict(obs.get("effectivePeriod")).get("start")
                or obs.get("issued"))
        when = when if isinstance(when, str) else ""
        return (when[:10], _obs_value(obs) != RESULT_ON_FILE,
                _code_text(obs, terminology.lab_label) != UNLABELLED, when)

    latest: dict = {}
    for obs in vitals:
        if not _obs_value(obs):
            continue
        kind = _vital_kind(obs)
        if kind not in latest or rank(obs) > rank(latest[kind]):
            latest[kind] = obs
    return list(latest.values())


def build_results(observations: list[dict],
                  voice: str = PATIENT) -> list[BriefField]:
    """The labs section: laboratory results, then the latest of each vital
    sign, then anything else (a survey, smoking status) in the places the
    labs left free. Listed together by date, a visit's vitals took every
    place and no laboratory result was shown (#1364)."""
    groups: dict[str, list[dict]] = {"lab": [], "vital": [], "other": []}
    for obs in observations:
        groups[_result_group(obs)].append(obs)
    labs = build_labs(groups["lab"], voice)
    free = max(0, _MAX_LABS - len(labs))
    return (labs + build_labs(_latest_vitals(groups["vital"]), voice)
            + build_labs(groups["other"], voice)[:free])


def count_unnamed(problems: list[BriefField]) -> list[BriefField]:
    """The problem list with the conditions we cannot name as one last row
    that says how many. Row after row of the same sentence hid the ones with
    a name (#1364). A row for several conditions cites no record."""
    unnamed = [f for f in problems if f.label == UNLABELLED]
    if not unnamed:
        return problems
    one = len(unnamed) == 1
    return [f for f in problems if f.label != UNLABELLED] + [BriefField(
        label=f"{len(unnamed)} condition{'' if one else 's'} we can't name",
        value=("On record, but the name isn't shown here." if one else
               "On record, but the names aren't shown here."),
        source_type="Condition",
        source_id=unnamed[0].source_id if one else "",
        source_ids=unnamed[0].source_ids if one else [])]


#: A visit the record still calls planned, for a day that has passed. It may
#: have taken place or been missed: the record says neither (#1364).
PLANNED_DAY_PASSED = ("Planned. That date has passed, and this record doesn't "
                      "say if the visit took place.")


def _planned_day_passed(enc: dict, today: str) -> bool:
    """Every day the record gives for a planned visit is before `today`, each
    compared at its own precision: "2026" has not passed during 2026. The
    planned dates are R5 names; a feed that sends them is read all the same."""
    if enc.get("status") != "planned":
        return False
    period = as_dict(enc.get("period"))
    days = [d[:10] for d in (
        period.get("start"), period.get("end"),
        enc.get("plannedStartDate"), enc.get("plannedEndDate"))
        if _date_display(d)]
    return bool(days) and all(d < today[:len(d)] for d in days)


def build_lab_trends(trend_lines: list[dict]) -> list[BriefField]:
    """Trend sentences from r6/labs/trend.py, one field each.

    Each item is {"analyte", "message", "source_id"}: the label is the
    engine's name for the code and the value its own sentence, both already
    written by r6/labs/trend.py and repeated here unchanged. No trend is an
    empty list, never a sentence: "no rise found" would be a statement about
    the person's kidneys that nothing here made.
    """
    out = []
    for item in trend_lines or []:
        if not isinstance(item, dict) or not item.get("message"):
            continue
        out.append(BriefField(
            label=item.get("analyte") or "Lab trend",
            value=item["message"],
            source_type="Observation",
            source_id=item.get("source_id") or "",
        ))
    return out


#: The consumer lines the care-gaps section lists: what is due, and what the
#: check could not decide for an eligible person. Never `up_to_date`.
_GAP_LINE_STATUSES = ("due", "indeterminate")


def build_care_gaps(care_gap_result: dict) -> CareGapsSection:
    """Open preventive-care gaps from the $care-gaps output.

    `care_gap_result` is one of two things: a successful evaluation, which is
    a "consumer" payload carrying a "due" list, or a caller's explicit
    {"status": "unavailable", "reason": ...} marker. Anything else — {}, a
    payload with no due list, a non-dict — is unavailable. "Nothing is due"
    is a clinical claim about cancer screening, and it is only ever repeated
    from a result that made it.
    """
    if not isinstance(care_gap_result, dict) or not care_gap_result:
        return CareGapsSection(reason=CARE_GAPS_REASON_NO_RESULT)
    if care_gap_result.get("status") == CARE_GAPS_UNAVAILABLE:
        return CareGapsSection(
            reason=care_gap_result.get("reason") or CARE_GAPS_REASON_NO_RESULT)

    consumer = care_gap_result.get("consumer")
    # `lines`, not `due`. r6/caregaps/report.py::build_consumer_summary owns
    # this shape and has never emitted a "due" key at any point in its
    # history, so every brief rendered CARE_GAPS_REASON_UNREADABLE for a key
    # mismatch rather than an error (#387, #435) — reproduced against
    # production on 2026-08-06. Two copies of one fact drifting; the fix is
    # to keep one (Law 2, docs/2026-08-06-two-generators-three-laws.md).
    if not isinstance(consumer, dict) or "lines" not in consumer:
        return CareGapsSection(reason=CARE_GAPS_REASON_UNREADABLE)

    # `lines` carries due AND up-to-date; this section is gaps only. Listing
    # an up-to-date screening under "care gaps" tells a patient to chase one
    # they have already had.
    #
    # An `indeterminate` line is kept too. The producer writes one only for a
    # screening the person is eligible for and the check could not decide
    # (colorectal: stool tests are not read), and its message says so and
    # says to ask. Dropping it left a review that ran with no items and an
    # unavailable status, which the page read as "We couldn't check your
    # screenings just now" while the chat answered from the same lines
    # (visit brief, 2026-10-26, item 3). Due first, then the undecided.
    lines = consumer.get("lines") or []
    lines = sorted((ln for ln in lines if isinstance(ln, dict)),
                   key=lambda ln: ln.get("status") != "due")
    out = []
    for item in lines:
        if item.get("status") not in _GAP_LINE_STATUSES:
            continue
        out.append(BriefField(
            label=item.get("title") or "Screening",
            value=item.get("message") or "Due",
            source_type="MeasureReport",
            source_id=item.get("rule_id", ""),
        ))

    # An answer with a hole in it is not a whole answer. The producer already
    # says which rules never decided and why (`unevaluated*`); discarding that
    # would render an empty or partial gap list as a completed review, and
    # "nothing is due" is a clinical claim only ever repeated from a result
    # that made it (#428). It is also how a tenant with no Patient, or more
    # than one, reaches this section: the route declares the caller reason
    # and the note says which.
    if consumer.get("unevaluated"):
        cause = consumer.get("unevaluated")
        return CareGapsSection(
            fields=out, status=CARE_GAPS_UNAVAILABLE,
            reason=consumer.get("unevaluated_note")
            or CARE_GAPS_REASON_NO_RESULT,
            cause=cause if isinstance(cause, str) else "")

    return CareGapsSection(fields=out, status=CARE_GAPS_OK, reason="")


def build_visits(encounters: list[dict], today: str = "") -> list[BriefField]:
    """Recent and upcoming encounters from Encounter resources. `today` is
    an ISO day; without it no planned visit is said to be past. One we cannot
    read takes a place left of five; when some get none, a last row says so."""

    def _sort_key(enc: dict) -> str:
        period = enc.get("period", {})
        return _day(period.get("start")
                    or enc.get("meta", {}).get("lastUpdated", ""))

    def read(enc: dict) -> None:
        _sort_key(enc)
        _encounter_display(enc)
        (enc.get("status") or "").capitalize()

    encounters, odd = _readable("visit", encounters, read)
    sorted_encs = sorted(encounters, key=_sort_key, reverse=True)
    out = []
    for enc in sorted_encs[:5]:
        label = _encounter_display(enc)
        status = enc.get("status", "")
        out.append(BriefField(
            label=label,
            value=(PLANNED_DAY_PASSED if _planned_day_passed(enc, today)
                   else status.capitalize() if status else "Scheduled"),
            source_type="Encounter",
            source_id=enc.get("id", ""),
        ))
    places = 5 - len(out)
    for enc in odd[:places]:
        out.append(BriefField(
            label=_name_or(_visit_kind, enc, "Visit"),
            value=RECORD_UNREADABLE,
            source_type="Encounter",
            source_id=enc.get("id", ""),
        ))
    if len(odd) > places:
        out.append(BriefField(
            label=MORE_VISITS_NAME,
            value=MORE_VISITS_UNREAD,
            source_type="Encounter",
            source_id="",
        ))
    return out


# ---------------------------------------------------------------------------
# Main entry point
# ---------------------------------------------------------------------------

def generate_brief(
    conditions: list[dict],
    medication_requests: list[dict],
    observations: list[dict],
    encounters: list[dict],
    care_gap_result: dict,
    lab_trends: list[dict] | None = None,
    voice: str = PATIENT,
    today: str = "",
) -> BriefResult:
    """Generate a structured appointment brief from FHIR resource lists.

    All inputs may be empty lists / empty dicts. Empty inputs produce empty
    section lists — never error strings. The unknown-never-absent rule holds
    for the wording *and* for the shape: no section says 'none' or 'no
    records', and the care-gaps section reports whether it ran at all, so an
    empty list there is never read back as reassurance (#381).
    """
    gaps = build_care_gaps(care_gap_result)
    return BriefResult(
        problems=count_unnamed(build_problems(conditions)),
        medications=build_medications(medication_requests, voice),
        labs=build_results(observations, voice),
        lab_trends=build_lab_trends(lab_trends or []),
        care_gaps=gaps.fields,
        visits=build_visits(encounters, today),
        care_gaps_status=gaps.status,
        care_gaps_reason=gaps.reason,
        care_gaps_cause=gaps.cause,
    )
