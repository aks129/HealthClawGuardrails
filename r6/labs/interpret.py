"""Lab reference-range interpreter — pure engine.

Interprets a FHIR Observation's numeric value against a reference range and
returns an HL7 v3 ObservationInterpretation flag. The performing lab's own
Observation.referenceRange always wins; LOINC_RANGES is the fallback. Unknown
LOINC or unit mismatch yields an indeterminate result — never a false 'normal'.

Standards: LOINC (analytes), UCUM (units), HL7 v3 ObservationInterpretation
(flags). Every LOINC_RANGES entry carries a `source` key present in REFERENCES;
a test enforces it. Values are adult defaults and should be clinician-reviewed
(a licensed clinician) before a live demo.

A censored result (">30.5", "<0.2": r6/labs/censored.py) is flagged only when
every value its bound allows would get the same flag; otherwise it is not
scored, never scored as the point. A creatinine also meets the level rules in
r6/labs/creatinine.py whatever range it is read against (#899).

Decision support, not diagnosis.
"""
import math

from r6.labs import creatinine as cr
from r6.labs.censored import CENSORED, censored_value
from r6.safe_read import as_dict, as_list, is_number

# Citable provenance for the ranges below. Keys are referenced by each entry.
REFERENCES = {
    "adult-cc": "Standard adult clinical-chemistry reference ranges "
                "(consensus values; MedlinePlus / common laboratory references).",
    "panic": "Common critical (panic) value conventions "
             "(consensus laboratory critical-value tables).",
    "ata-lipid": "Adult lipid/HbA1c targets (ATP III / ADA-style thresholds).",
    "kdigo-2012": "Kidney Disease: Improving Global Outcomes (KDIGO) Acute "
                  "Kidney Injury Work Group. KDIGO Clinical Practice Guideline "
                  "for Acute Kidney Injury. Kidney Int Suppl. 2012;2(1):1-138 "
                  "(creatinine criteria and staging, sections 2.1.1-2.1.2). "
                  "Used by r6/labs/trend.py.",
    "si-creatinine": "Creatinine SI conversion: 1 mg/dL = 88.4 umol/L "
                     "(molar mass 113.12 g/mol; AMA Manual of Style SI "
                     "conversion table). Creatinine-specific; not a general "
                     "mass-to-molar factor. Used by r6/labs/creatinine.py.",
    "advisor-899": "Our physician advisor's ruling on single creatinine "
                   "results (#899, 2026-10-08): not interpretable below "
                   "0.1 mg/dL, contact the clinician today above 10 mg/dL, "
                   "implausible above 25 mg/dL. Used by r6/labs/creatinine.py.",
}

# unit = expected UCUM unit; low/high optional (one-sided ranges allowed);
# crit_low/crit_high optional panic thresholds; sex overrides optional.
LOINC_RANGES = {
    # --- BMP / CMP ---
    "2951-2":  {"name": "Sodium", "unit": "mmol/L", "low": 135, "high": 145,
                "crit_low": 120, "crit_high": 160, "source": "adult-cc"},
    "2823-3":  {"name": "Potassium", "unit": "mmol/L", "low": 3.5, "high": 5.1,
                "crit_low": 2.5, "crit_high": 6.5, "source": "adult-cc"},
    "2075-0":  {"name": "Chloride", "unit": "mmol/L", "low": 98, "high": 107,
                "source": "adult-cc"},
    "2028-9":  {"name": "Carbon dioxide", "unit": "mmol/L", "low": 22, "high": 29,
                "source": "adult-cc"},
    "3094-0":  {"name": "Urea nitrogen (BUN)", "unit": "mg/dL", "low": 7, "high": 20,
                "source": "adult-cc"},
    "2160-0":  {"name": "Creatinine", "unit": "mg/dL", "low": 0.6, "high": 1.3,
                "sex": {"male": {"low": 0.74, "high": 1.35},
                        "female": {"low": 0.59, "high": 1.04}},
                "source": "adult-cc"},
    "2345-7":  {"name": "Glucose", "unit": "mg/dL", "low": 70, "high": 99,
                "crit_low": 50, "crit_high": 500, "source": "adult-cc"},
    "17861-6": {"name": "Calcium", "unit": "mg/dL", "low": 8.6, "high": 10.3,
                "crit_low": 6.0, "crit_high": 13.0, "source": "adult-cc"},
    "33914-3": {"name": "eGFR", "unit": "mL/min/{1.73_m2}", "low": 60,
                "crit_low": 15, "source": "adult-cc"},
    # --- CBC ---
    "718-7":   {"name": "Hemoglobin", "unit": "g/dL", "low": 12.0, "high": 17.5,
                "crit_low": 7.0, "crit_high": 20.0,
                "sex": {"male": {"low": 13.5, "high": 17.5},
                        "female": {"low": 12.0, "high": 15.5}},
                "source": "adult-cc"},
    "6690-2":  {"name": "White blood cell count", "unit": "10*3/uL",
                "low": 4.5, "high": 11.0, "crit_low": 2.0, "crit_high": 30.0,
                "source": "adult-cc"},
    "777-3":   {"name": "Platelets", "unit": "10*3/uL", "low": 150, "high": 400,
                "crit_low": 20, "crit_high": 1000, "source": "panic"},
    # --- Lipids (target-based: high-side except HDL which is low-side) ---
    "2093-3":  {"name": "Total cholesterol", "unit": "mg/dL", "high": 200,
                "source": "ata-lipid"},
    "13457-7": {"name": "LDL cholesterol", "unit": "mg/dL", "high": 130,
                "source": "ata-lipid"},
    "2085-9":  {"name": "HDL cholesterol", "unit": "mg/dL", "low": 40,
                "sex": {"female": {"low": 50}},
                "source": "ata-lipid"},
    "2571-8":  {"name": "Triglycerides", "unit": "mg/dL", "high": 150,
                "source": "ata-lipid"},
    # --- Diabetes ---
    "4548-4":  {"name": "Hemoglobin A1c", "unit": "%", "high": 5.7,
                "source": "ata-lipid"},
}


LOINC_SYSTEM = "http://loinc.org"
UCUM_SYSTEM = "http://unitsofmeasure.org"


#: Why a result could not be decided. Grouped by the report layer into what
#: it tells a reader, so each one is a fact about the input rather than a
#: sentence about it (#689).
UNKNOWN_ANALYTE = "unknown-analyte"        #: no reference range for this code
NO_NUMERIC_VALUE = "no-numeric-value"      #: nothing to compare
UNIT_MISMATCH = "unit-mismatch"            #: units differ from the range's
RANGE_NOT_ASSERTED = "range-not-asserted"  #: one-sided lab range, wrong side
NOT_INTERPRETABLE = "not-interpretable"    #: creatinine below 0.1 mg/dL (#899)
#: And CENSORED ("censored-value", imported from r6/labs/censored.py): a
#: limit whose values would not all get one flag, or cannot be placed.


#: Spellings of one blood-count unit, thousands per microlitre, that real
#: feeds send for the same quantity. 10*9/L belongs here because it is the
#: same number: a microlitre is 10^-6 L, so 10^3/uL = 10^9/L exactly. Only
#: exact equivalents, keyed after `_count_key` folds case, spaces and the
#: two micro signs (safe within this closed family: none of its spellings
#: has a prefix whose case changes it); anything else is compared through
#: `_unit_key`, so a true mismatch (10*6/uL, /uL, 10*3/mL) still refuses
#: to score.
_COUNT_PER_UL = "10*3/uL"
_EQUIVALENT_UNITS = {k: _COUNT_PER_UL for k in (
    "10*3/ul", "10^3/ul", "10e3/ul", "x10*3/ul", "x10^3/ul", "x10e3/ul",
    "k/ul", "thou/ul",
    "10*9/l", "10^9/l", "10e9/l", "x10*9/l", "x10^9/l", "x10e9/l")}

_MICRO = (("\u00b5", "u"), ("\u03bc", "u"))

#: Case folds that are safe in a mixed-case unit, because the capital and
#: the small letter name one thing: L and l are both the litre, mEq is
#: written meq, and Hg appears only as mercury.
_SAFE_FOLDS = (("L", "l"), ("Eq", "eq"), ("Hg", "hg"))
#: Spellings of one unit written two ways, compared after folding.
_UNIT_ALIASES = (("{1.73_m2}", "1.73m2"), ("mm[hg]", "mmhg"))


def _count_key(unit):
    key = "".join(unit.split())
    for micro, u in _MICRO:
        key = key.replace(micro, u)
    return key.lower()


def _unit_key(unit):
    """A unit folded for comparison, case-sensitive by default: in UCUM m
    is milli and M mega, p pico and P peta, so "mmol/L" and "Mmol/L" stay
    apart. Case is folded whole only when the unit is all capitals, which
    is UCUM's case-insensitive form ("MG/DL", "MMOL/L"). Otherwise only
    the safe folds above, either micro sign as u, no spaces, and the
    aliases: "mEq/L" and "meq/L", "mg/dl" and "mg/dL" are one unit."""
    key = "".join(unit.split())
    for micro, u in _MICRO:
        key = key.replace(micro, u)
    if key.upper() == key:
        key = key.lower()
    else:
        for capital, small in _SAFE_FOLDS:
            key = key.replace(capital, small)
    for alias, plain in _UNIT_ALIASES:
        key = key.replace(alias, plain)
    return key


def _canonical_unit(unit):
    """The one spelling an equivalent count unit compares as; any other
    unit, or a non-string, unchanged."""
    if not isinstance(unit, str):
        return unit
    return _EQUIVALENT_UNITS.get(_count_key(unit), unit)


def _same_unit(a, b):
    """One unit in two spellings: the same after `_unit_key`, or two
    spellings of thousands per microlitre. Anything else, including a
    non-string, only when equal."""
    if not isinstance(a, str) or not isinstance(b, str):
        return a == b
    return _unit_key(a) == _unit_key(b) \
        or _canonical_unit(a) == _canonical_unit(b)


# The write API stores what it is given, so any field may hold a string, a
# list or null where FHIR says object. One such row used to raise here and
# turn the whole $interpret call into a 500 for every patient in the tenant
# (#869). The readers are shared with every other engine route (#879).
_dict, _list = as_dict, as_list


def _loinc(obs):
    for c in _list(_dict(obs.get("code")).get("coding")):
        if isinstance(c, dict) and c.get("system") == LOINC_SYSTEM \
                and isinstance(c.get("code"), str) and c["code"]:
            return c["code"]
    return None


# Finite only: a stored NaN or Infinity is not a measurement, and an
# infinite value read as "high" put a bare Infinity token in the response.
_is_number = is_number


def _apply_sex(entry, patient):
    low, high = entry.get("low"), entry.get("high")
    gender = _dict(patient).get("gender")
    gender = gender if isinstance(gender, str) else None
    override = entry.get("sex", {}).get(gender) if gender else None
    if override:
        low = override.get("low", low)
        high = override.get("high", high)
    return low, high


def _resource_range(obs, value_unit):
    """The performing lab's range — trusted only when its unit is consistent
    with the value's unit (a range quoted in a different unit would invert the
    interpretation, so we skip it and fall back to the table)."""
    for rr in _list(obs.get("referenceRange")):
        if not isinstance(rr, dict):
            continue
        low_q, high_q = _dict(rr.get("low")), _dict(rr.get("high"))
        low, high = low_q.get("value"), high_q.get("value")
        if low is None and high is None:
            continue
        if not all(b is None or _is_number(b) for b in (low, high)):
            continue  # a bound that is not a number cannot be compared
        units = [q.get("unit") for q in (low_q, high_q) if q.get("unit")]
        if any(value_unit and not _same_unit(u, value_unit) for u in units):
            continue  # unit-inconsistent lab range — don't trust it
        return low, high
    return None


def _creatinine_unit(unit):
    """"mg/dL" or "umol/L" for a unit that is one of them in any spelling
    `_same_unit` accepts, else None. Never assumed: a creatinine with no unit
    has none."""
    if not isinstance(unit, str):
        return None
    for canonical in ("mg/dL", "umol/L"):
        if _same_unit(unit, canonical):
            return canonical
    return None


def _string_unit(token, entry, loinc):
    """The canonical unit a censored string wrote after its number, or None
    when it wrote none or one the engine cannot compare. The token itself is
    record text and never leaves: only the table's spelling does."""
    if not isinstance(token, str):
        return None
    if _same_unit(token, entry["unit"]):
        return entry["unit"]
    if loinc == cr.CREATININE_LOINC:
        return _creatinine_unit(token)
    return None


def _table_range(entry, patient, measured, cr_unit):
    """The table's (low, high) in the result's own unit, or None when the
    table cannot be read in it. A creatinine in umol/L gets the mg/dL range
    converted and rounded to one place, as labs quote it, and is compared
    with the bounds it is shown beside."""
    low, high = _apply_sex(entry, patient)
    if _same_unit(measured, entry["unit"]):
        return low, high
    if cr_unit == "umol/L":
        return tuple(None if b is None else round(cr.from_mg_dl(b, cr_unit), 1)
                     for b in (low, high))
    return None


def _allowed_points(comparator, bound, breaks):
    """Points that meet every verdict the values `comparator bound` allows
    can get: the two ends of what it allows, and each side of every
    breakpoint inside it. A verdict changes only at a breakpoint, so every
    stretch between two of them holds one of these points.

    A concentration is never below zero, so "<0.2" allows 0 up to 0.2, and
    ">30.5" allows everything above 30.5.
    """
    if comparator in ("<", "<="):
        lo, lo_in, hi, hi_in = 0.0, True, bound, comparator == "<="
    else:
        lo, lo_in, hi, hi_in = bound, comparator == ">=", math.inf, True

    def inside(v):
        return (lo < v or (lo_in and v == lo)) and (v < hi or (hi_in and v == hi))

    points = [lo if lo_in else math.nextafter(lo, math.inf),
              hi if hi_in else math.nextafter(hi, -math.inf)]
    for b in breaks:
        if b is None:
            continue
        points.extend(v for v in (math.nextafter(b, -math.inf), b,
                                  math.nextafter(b, math.inf)) if inside(v))
    return points


def _flag(value, low, high, crit_low, crit_high):
    # Panic thresholds are INCLUSIVE — a value exactly at the panic line is
    # critical (a K of 6.5 with crit_high 6.5 must be HH, not H).
    if crit_low is not None and value <= crit_low:
        return "LL"
    if low is not None and value < low:
        return "L"
    if crit_high is not None and value >= crit_high:
        return "HH"
    if high is not None and value > high:
        return "H"
    return "N"


def _indeterminate(analyte, loinc, value, unit, reason, cause):
    """`cause` is the machine-readable half of `reason`.

    The prose is for a reader; a caller deciding how to describe an
    undecided result must not have to parse it. r6/caregaps/report.py carries
    `indeterminate_reason` for the same purpose, and the report layer here
    groups on it (#689).
    """
    return {"analyte": analyte, "loinc": loinc, "value": value, "unit": unit,
            "range_source": "none", "low": None, "high": None,
            "flag": None, "critical": False, "indeterminate_reason": cause,
            "note": f"indeterminate: {reason}"}


def interpret_observation(obs, patient=None):
    """Interpret one Observation. Resource range wins; table is fallback.

    A censored result carries its `comparator` and its bound as `value`. A
    creatinine above 10 mg/dL is HH with `contact_today`, and above 25 also
    `implausible`; below 0.1 it is not interpretable (#899).
    """
    loinc = _loinc(obs)
    entry = LOINC_RANGES.get(loinc)
    analyte = entry["name"] if entry else None
    vq = _dict(obs.get("valueQuantity"))
    value, unit = vq.get("value"), vq.get("unit")
    censored = censored_value(obs)
    comparator = censored["comparator"] if censored is not None else None
    from_string = censored is not None and censored["form"] == "string"
    if from_string:
        # Not the string's unit token: that is record text. Set below to the
        # engine's own spelling when it is a unit the engine can compare.
        value, unit, vq = censored["bound"], None, {}

    def undecided(reason, cause):
        out = _indeterminate(analyte, loinc, value, unit, reason, cause)
        if comparator is not None:
            out["comparator"] = comparator
        return out

    # value must be a real number (bool is an int subclass — exclude it).
    if not _is_number(value):
        return _indeterminate(analyte, loinc, value, unit, "no numeric value",
                              NO_NUMERIC_VALUE)
    if loinc is None or entry is None:
        return _indeterminate(analyte, loinc, value, unit, "unknown analyte",
                              UNKNOWN_ANALYTE)
    if censored is not None and (comparator is None or value <= 0):
        # "ad", a comparator FHIR does not define, or a bound at or below
        # zero: a limit, and nowhere to put it. Never the point.
        return undecided("censored, with a bound that cannot be placed",
                         CENSORED)

    if from_string:
        unit = _string_unit(censored["unit"], entry, loinc)
        if unit is None:
            return undecided("censored string with no unit the engine can "
                             "compare", UNIT_MISMATCH)
        coded = None
    else:
        # The coded UCUM unit is the computable one; `unit` is display
        # text. A feed that writes "K/uL" beside a code of "/uL" sent a
        # number 1000x the display's, so a disagreement is never scored.
        # With no coded unit the display is all there is (as
        # r6/labs/trend.py `_unit` reads it).
        coded = vq.get("code") if vq.get("system") == UCUM_SYSTEM else None
        coded = coded if isinstance(coded, str) and coded.strip() else None
        if coded is not None and unit not in (None, "") \
                and not _same_unit(unit, coded):
            return undecided(f"unit {unit!r} disagrees with its coded "
                             f"unit {coded!r}", UNIT_MISMATCH)
        if unit in (None, ""):
            unit = coded
    measured = coded if coded is not None else unit

    crit_low, crit_high = entry.get("crit_low"), entry.get("crit_high")
    cr_unit = _creatinine_unit(measured) if loinc == cr.CREATININE_LOINC \
        else None
    if loinc == cr.CREATININE_LOINC and cr_unit is None:
        # The level rules are in mg/dL and umol/L. In any other unit, or
        # none, they cannot be applied, and a lab's range alone would fold a
        # very high result into a generic line (#899). Never a guessed unit.
        return undecided(f"creatinine unit {unit!r} is neither mg/dL nor "
                         f"umol/L", UNIT_MISMATCH)
    table = _table_range(entry, patient, measured, cr_unit)

    resource_rng = _resource_range(obs, measured)
    if resource_rng is not None:
        low, high = resource_rng
        source, note = "resource", "used the performing lab's reference range"
    else:
        # Table fallback requires a confirmed matching unit — an absent or
        # mismatched unit is indeterminate, never a guessed normal.
        if table is None:
            return undecided(f"unit {unit!r} != expected {entry['unit']!r}",
                             UNIT_MISMATCH)
        low, high = table
        source = "table"
        note = "adult default range" + (
            "" if isinstance(_dict(patient).get("gender"), str)
            or not entry.get("sex")
            else "; sex unknown — used non-specific range") + (
            "" if _same_unit(measured, entry["unit"])
            else f"; converted from {entry['unit']}")

    # The level rules in the result's own unit (r6/labs/creatinine.py).
    floor, contact, rail = cr.limits(cr_unit) if cr_unit is not None \
        else (None, None, None)

    def verdict(v):
        """The flag the point value `v` would get, or why it cannot get one."""
        if floor is not None and v < floor:
            return NOT_INTERPRETABLE
        if contact is not None and v > contact:
            return "HH"
        flag = _flag(v, low, high, crit_low, crit_high)
        # One-sided resource range: the lab asserted only one bound. If the
        # value is "normal" only because the other bound is missing, and it
        # crosses the TABLE's bound on that side, we cannot honestly call it
        # normal — and we won't invent an H/L from a range the lab didn't
        # assert. Indeterminate.
        if flag == "N" and source == "resource" \
                and (low is None) != (high is None) and table is not None:
            t_low, t_high = table
            if (high is None and t_high is not None and v > t_high) \
                    or (low is None and t_low is not None and v < t_low):
                return RANGE_NOT_ASSERTED
        return flag

    if comparator is None:
        points = [value]
    else:
        # Every value the bound allows, met through its breakpoints: the
        # ranges' bounds and, for a creatinine, the level rules' own.
        breaks = [low, high, crit_low, crit_high, *(table or ()),
                  floor, contact, rail]
        points = _allowed_points(comparator, float(value), breaks)
    verdicts = {verdict(v) for v in points}
    if len(verdicts) > 1:
        # ">8" creatinine could be above the range or "contact today";
        # "<3.5" potassium low or critically low. A flag for one of them
        # would be a guess, so none (#899).
        return undecided("censored, and the values its bound allows would "
                         "not all get the same flag", CENSORED)
    [flag] = verdicts
    if flag == NOT_INTERPRETABLE:
        return undecided("below 0.1 mg/dL, where a creatinine is not "
                         "interpretable", NOT_INTERPRETABLE)
    if flag == RANGE_NOT_ASSERTED:
        return undecided(
            "value is outside the population range on the side the "
            "performing lab's one-sided reference range does not cover",
            RANGE_NOT_ASSERTED)

    out = {"analyte": analyte, "loinc": loinc, "value": value, "unit": unit,
           "range_source": source, "low": low, "high": high,
           "flag": flag, "critical": flag in ("LL", "HH"), "note": note}
    if comparator is not None:
        out["comparator"] = comparator
    if contact is not None and all(v > contact for v in points):
        out["contact_today"] = True
    if rail is not None and all(v > rail for v in points):
        out["implausible"] = True
    return out
