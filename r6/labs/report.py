# r6/labs/report.py
"""Report builders for lab interpretation — pure (no Flask/DB).

annotate_observation() returns a COPY of the Observation with an HL7 v3
ObservationInterpretation code (and, for table-sourced ranges, a stamped
referenceRange). build_interpretation_summary() is the clinician view;
build_consumer_summary() is the plain-language, outcomes-oriented consumer view.
Neither summary may be placed in audit detail (PHI).
"""
import copy
import re

from r6.labs.censored import BOUNDS, limit_word, said
from r6.labs.creatinine import CREATININE_LOINC
from r6.labs.interpret import (CENSORED, NO_NUMERIC_VALUE, NOT_INTERPRETABLE,
                               RANGE_NOT_ASSERTED, UNIT_MISMATCH,
                               UNKNOWN_ANALYTE)
from r6.labs.trend import kdigo_consumer_line
from r6.redaction import UNIT_REDACTED, unit_is_shaped
from r6.safe_read import is_number
from r6.terminology import LOINC, lookup

#: Our physician advisor's words for a creatinine above 10 mg/dL (#899). Never
#: softened into "above the typical range", on any surface.
CONTACT_TODAY = ("This result is very abnormal. Please contact your clinician "
                 "today.")
#: The same, about "the sample person", for made-up records (r6/voice.py).
SAMPLE_CONTACT_TODAY = ("This result is very abnormal. The sample person "
                        "should contact their clinician today.")
#: And for one in the typical range (#899).
KIDNEY_NORMAL = "Your kidney function is normal."

#: A LOINC code: up to five ASCII digits, a dash, and its mod-10 check
#: digit. `\d` matched other scripts' digits, and eight digits left room
#: for a phone number (#922 re-test N1).
_LOINC_SHAPE = re.compile(r"([0-9]{1,5})-([0-9])")


def _loinc_ok(code):
    m = isinstance(code, str) and _LOINC_SHAPE.fullmatch(code)
    if not m:
        return False
    total = 0
    for i, ch in enumerate(reversed(m.group(1))):
        d = int(ch) * (2 if i % 2 == 0 else 1)
        total += d - 9 if d > 9 else d
    return (10 - total % 10) % 10 == int(m.group(2))

V3_INTERPRETATION = "http://terminology.hl7.org/CodeSystem/v3-ObservationInterpretation"

_DISPLAY = {"N": "Normal", "L": "Low", "H": "High",
            "LL": "Critically low", "HH": "Critically high"}


def annotate_observation(obs, result):
    out = copy.deepcopy(obs)
    flag = result.get("flag")
    if flag:
        out["interpretation"] = [{"coding": [{
            "system": V3_INTERPRETATION, "code": flag,
            "display": _DISPLAY.get(flag, flag)}]}]
    if result.get("range_source") == "table":
        rng = {"text": "HealthClaw population default (adult); "
                       "not the performing lab's range"}
        # The result's unit is the stored record's, unredacted, and this
        # range is added after redaction ran on `obs` (#922 B4).
        unit = result.get("unit")
        if unit and not unit_is_shaped(unit):
            unit = UNIT_REDACTED
        if result.get("low") is not None:
            rng["low"] = {"value": result["low"], "unit": unit}
        if result.get("high") is not None:
            rng["high"] = {"value": result["high"], "unit": unit}
        # A stored referenceRange that is not a list is upstream junk the
        # interpreter already ignored (r6/labs/interpret.py `_list`). It is
        # replaced by the range actually used; inserting into it raised and
        # made $interpret 500 for the whole tenant (#878 QA, #869).
        existing = out.get("referenceRange")
        out["referenceRange"] = [rng] + (
            existing if isinstance(existing, list) else [])
    return out


def build_interpretation_summary(results):
    buckets = {"normal": 0, "low": 0, "high": 0, "critical": 0, "indeterminate": 0}
    flagged = []
    for r in results:
        flag = r.get("flag")
        if flag is None:
            buckets["indeterminate"] += 1
            continue
        if r.get("critical"):
            buckets["critical"] += 1
        elif flag == "N":
            buckets["normal"] += 1
        elif flag == "L":
            buckets["low"] += 1
        elif flag == "H":
            buckets["high"] += 1
        if flag != "N":
            # The result's unit is the stored record's, unredacted; on the
            # performing lab's range it is whatever upstream wrote.
            unit = r.get("unit")
            item = {"analyte": r.get("analyte"), "value": r.get("value"),
                    "unit": unit if unit_is_shaped(unit)
                    else (UNIT_REDACTED if unit else unit),
                    "flag": flag}
            # A censored value is its bound, not the point (#899), and a
            # creatinine past the level rules says so.
            for key in ("comparator", "contact_today", "implausible"):
                if r.get(key):
                    item[key] = r[key]
            flagged.append(item)
    return {**buckets, "flagged": flagged, "total": len(results),
            "indeterminate_analytes": _undecided_names(results)}


def _undecided_name(r):
    """What to call an analyte that was not scored.

    `interpret_observation` sets `analyte` from the reference-range table, so
    a result that is undecided *because* the code is not in that table has no
    name from it. The label comes from r6/terminology.py keyed by the code —
    never from the Observation's own `display` or `code.text`, which is where
    real feeds put a patient's name. Failing that, the code itself: a LOINC is
    not PHI and is more use to a reader than "an analyte".
    """
    if r.get("analyte"):
        return r["analyte"]
    code = r.get("loinc")
    # Only a code shaped like a LOINC is named: the interpreter takes any
    # string under the LOINC system, and upstream can write a name there.
    return lookup(LOINC, code) or (
        f"LOINC {code}" if _loinc_ok(code) else "an unidentified analyte")


def _undecided_names(results):
    return [_undecided_name(r) for r in results if r.get("flag") is None]


#: One sentence per cause, each saying what was not decided and why, and
#: none of them saying anything about the person. Wording follows
#: r6/caregaps/report.py: a limit on the check, never a finding.
_CAUSE_NOTES = {
    UNKNOWN_ANALYTE: "there is no reference range on file for it",
    NO_NUMERIC_VALUE: "the result carried no number to compare",
    UNIT_MISMATCH: "the units did not match the reference range",
    RANGE_NOT_ASSERTED: "the performing lab asserted only one bound, and the "
                        "value falls on the side it does not cover",
    NOT_INTERPRETABLE: "the result is too low to interpret, which usually "
                       "means a problem with the sample",
    CENSORED: "the lab gave only a limit, not an exact number",
}


def _shown_unit(r):
    """The result's unit when the engine could compare in it and it is
    shaped like one, else None: a censored sentence never carries a unit
    the check turned down, which is upstream text."""
    unit = r.get("unit")
    if r.get("indeterminate_reason") == UNIT_MISMATCH:
        return None
    return unit if isinstance(unit, str) and unit and unit_is_shaped(unit) \
        else None


def _reported(r):
    """"Your creatinine was reported as above 30.5 mg/dL, the lab's upper
    limit." for a censored result, else None. What the lab reported, in the
    ruling's words (#899), before anything is said about it."""
    comparator, value = r.get("comparator"), r.get("value")
    if comparator not in BOUNDS or not is_number(value) or not r.get("analyte"):
        return None
    return (f"Your {r['analyte'].lower()} was reported as "
            f"{said(comparator, value, _shown_unit(r))}, the lab's "
            f"{limit_word(comparator)} limit.")


def _undecided_label(r, name):
    """`name`, with what the lab reported when the result is censored, for
    the note: "Potassium (reported as below 3.5 mmol/L)"."""
    comparator, value = r.get("comparator"), r.get("value")
    if comparator not in BOUNDS or not is_number(value):
        return name
    return f"{name} (reported as {said(comparator, value, _shown_unit(r))})"


def _unevaluated_message(r):
    """The person's own sentence for a result the check did not score, when
    the cause has one: a creatinine too low to read, or a limit in place of
    a number. None for the rest, which the note covers."""
    if r.get("indeterminate_reason") == NOT_INTERPRETABLE:
        return (f"Your {(r.get('analyte') or 'test').lower()} result is too "
                f"low to interpret. This usually means a problem with the "
                f"sample. Please ask your clinician about it.")
    reported = _reported(r)
    if reported is None:
        return None
    no_unit = "" if _shown_unit(r) else (
        " Its unit was missing or one we can't use.")
    return (f"{reported}{no_unit} We can't tell the exact number, so this "
            f"check did not score it. Please ask your clinician about it.")


def _unevaluated_marker(results):
    """What was not evaluated and why, or None when every result was decided.

    An unscored analyte used to leave no trace here: it never entered
    `flagged`, and `build_consumer_summary` skipped it for having no flag. A
    panel where nothing could be scored therefore rendered exactly like a
    panel where everything came back normal, which is how a patient whose
    only readings were stage 2 blood pressures got a summary reading "0 high,
    0 critical" (#689).

    The marker rides on ANY undecided result, not only on a wholly undecided
    panel. Care gaps paid for that granularity already (#417): sex-gated
    screenings dropped in silence beside screenings that reported.
    """
    undecided = [r for r in results if r.get("flag") is None]
    if not undecided:
        return None
    names = [_undecided_name(r) for r in undecided]
    # In the note a censored result says what the lab reported; the names
    # list stays bare, since readers pair it with the codes.
    labels = [_undecided_label(r, name) for r, name in zip(undecided, names)]
    causes = {r.get("indeterminate_reason") for r in undecided}
    causes.discard(None)
    plural = len(undecided) > 1
    if len(causes) == 1:
        reason = causes.pop()
        why = _CAUSE_NOTES.get(reason, "it could not be interpreted")
        if plural:
            why = _plural_cause(why)
        told = f"{', '.join(labels)}, because {why}"
    else:
        # Each cause in its own words. "They could not be interpreted, for
        # more than one reason" was read out as a blood pressure and a
        # glucose that "could not be interpreted" (#937): true of the check,
        # and no use to the person.
        reason = "partly-unevaluated"
        by_cause = {}
        for r, label in zip(undecided, labels):
            by_cause.setdefault(r.get("indeterminate_reason"), []).append(label)
        told = "; ".join(
            f"{', '.join(group)}, because "
            + (_plural_cause(why) if len(group) > 1 else why)
            for group, why in (
                (group, _CAUSE_NOTES.get(cause, "it could not be interpreted"))
                for cause, group in by_cause.items()))
    marker = {
        "unevaluated": reason,
        "unevaluated_count": len(undecided),
        "unevaluated_analytes": names,
        # The LOINC code each name stands for, in the same order: a code is
        # not PHI, and a reader pairing a name with its reading needs more
        # than a position to go on.
        "unevaluated_codes": [r.get("loinc") if _loinc_ok(r.get("loinc"))
                              else None for r in undecided],
        "unevaluated_note": (
            f"This check did not evaluate {told}. That is "
            f"a limit on the check and not a statement about your health — "
            f"ask your clinician to read {'them' if plural else 'it'}"
            f" directly.")}
    messages = [_unevaluated_message(r) for r in undecided]
    if any(messages):
        # The person's own sentence for a result too low to read or given as
        # a limit (#899), in the same order as the names; None where the
        # note says it all.
        marker["unevaluated_messages"] = messages
    return marker


def _plural_cause(why):
    return why.replace(" for it", " for them").replace(
        "the result carried", "the results carried").replace(
        "the value falls", "the values fall").replace(
        "the result is too low", "the results are too low").replace(
        "only a limit, not an exact number", "only limits, not exact numbers")


def _consumer_line(r):
    """One sentence per scored result. A censored one says first what the lab
    reported, then how it was read; a creatinine above 10 mg/dL gets our
    physician advisor's words and nothing softer (#899)."""
    analyte, flag = r.get("analyte"), r.get("flag")
    reported = _reported(r)
    subject = "That" if reported else f"Your {analyte.lower()}"
    line = {"analyte": analyte, "flag": flag}
    if r.get("contact_today"):
        line["contact_today"] = True
        said_ = CONTACT_TODAY if reported else (
            f"{subject} is well above the typical range. {CONTACT_TODAY}")
    elif flag == "N":
        said_ = KIDNEY_NORMAL if r.get("loinc") == CREATININE_LOINC \
            else f"{subject} is within the typical range."
    elif r.get("critical"):
        direction = "well above" if flag == "HH" else "well below"
        said_ = (f"{subject} is {direction} the typical range — contact your "
                 f"clinician promptly to review it.")
    else:
        direction = "above" if flag == "H" else "below"
        said_ = (f"{subject} is {direction} the typical range — worth "
                 f"discussing with your clinician.")
    line["message"] = f"{reported} {said_}" if reported else said_
    return line


def build_consumer_summary(results, trends=None):
    """`trends` are r6/labs/trend.py results for ONE patient. A fired check
    lands under its own `trends` key, not in `lines`: `lines` is shaped per
    result with a range flag, and CareAgents and the brief read it that way.
    """
    lines = [_consumer_line(r) for r in results if r.get("flag")]
    out = {"lines": lines,
           "note": "This is general information to help you understand your "
                   "results — not a diagnosis. Your clinician interprets what "
                   "these numbers mean for you."}
    marker = _unevaluated_marker(results)
    if marker:
        out.update(marker)
    trend_lines = [line for line in map(kdigo_consumer_line, trends or ())
                   if line]
    if trend_lines:
        out["trends"] = trend_lines
        # The range check and the trend check can read the same result
        # differently: a creatinine beside a one-sided lab range it falls
        # outside is not scored, while the trend still compares it. Left
        # alone, the note would say creatinine was not evaluated beside a
        # line saying it rose. Both are true; say which check each one is
        # about.
        for line in trend_lines:
            if line["analyte"] in (marker or {}).get("unevaluated_analytes", ()):
                out["unevaluated_note"] += (
                    f" {line['analyte']} was still compared with its own "
                    f"earlier results; that comparison is described "
                    f"separately.")
    return out
