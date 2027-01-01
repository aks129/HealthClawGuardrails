"""A sigmoidoscopy covers a person for 5 years and a colonoscopy for 10 (#1395).

One look-back of 120 months covered both, so a person 6 to 10 years after a
sigmoidoscopy was told they were up to date. The intervals are USPSTF's: "Flexible
sigmoidoscopy every 5 years", "Colonoscopy screening every 10 years".
"""

import pytest

from r6.caregaps.evaluate import CARE_GAP_RULES, evaluate_care_gaps
from r6.caregaps.report import build_consumer_summary
from r6.voice import PATIENT, SAMPLE

pytestmark = pytest.mark.extension

AS_OF = "2026-07-01"
SIGMOIDOSCOPY = "45330"
COLONOSCOPIES = ("45378", "45380", "45385", "44388")


def _back(months):
    """The first of the month, that many months before AS_OF."""
    total = 2026 * 12 + 6 - months
    return f"{total // 12}-{total % 12 + 1:02d}-01"


def _done(months, *codes):
    return {"resourceType": "Procedure", "status": "completed",
            "code": {"coding": [{"system": "http://www.ama-assn.org/go/cpt",
                                 "code": c} for c in codes]},
            "performedDateTime": _back(months)}


def _row(*procedures):
    rows = evaluate_care_gaps(
        {"resourceType": "Patient", "gender": "female",
         "birthDate": "1966-01-01"}, procedures=list(procedures), as_of=AS_OF)
    return next(r for r in rows if r["rule_id"] == "colorectal-screening")


def _message(row, voice=PATIENT):
    [line] = build_consumer_summary([row], voice=voice)["lines"]
    return line["message"]


def test_the_date_helper_lands_where_it_says():
    assert (_back(0), _back(60), _back(61)) == (
        "2026-07-01", "2021-07-01", "2021-06-01")


def test_the_rule_reads_the_codes_these_tests_name():
    [rule] = [r for r in CARE_GAP_RULES if r["id"] == "colorectal-screening"]
    assert rule["satisfied_by"]["codes"] == {SIGMOIDOSCOPY, *COLONOSCOPIES}


def test_an_interval_of_its_own_is_only_for_a_code_the_rule_reads():
    """A code listed there alone would close the gap, and neither
    `satisfied_by` nor the register would say so.

    MUTATION: add "45331" to the 60-month list alone -> red.
    """
    for rule in CARE_GAP_RULES:
        for test in rule.get("code_cadences") or ():
            assert test["codes"] <= rule["satisfied_by"]["codes"], rule["id"]


@pytest.mark.parametrize("months", [0, 59, 60])
def test_a_sigmoidoscopy_counts_for_five_years_and_says_five(months):
    """MUTATION: state the rule's own interval on the row -> red."""
    row = _row(_done(months, SIGMOIDOSCOPY))
    assert row["status"] == "up_to_date"
    assert row["last_done"] == _back(months)
    assert row["cadence"] == "every 5 years"
    assert row["note"] == "recommended every 5 years"


@pytest.mark.parametrize("months", [61, 72, 96, 120, 121])
def test_an_older_sigmoidoscopy_gets_the_answer_that_we_cannot_tell(months):
    """MUTATION: give 45330 the colonoscopy look-back -> red."""
    row, nothing = _row(_done(months, SIGMOIDOSCOPY)), _row()
    assert row["status"] == "indeterminate"
    assert row["last_done"] is None
    for key in ("applicable", "indeterminate_reason", "note"):
        assert row[key] == nothing[key]


@pytest.mark.parametrize("voice", [PATIENT, SAMPLE])
def test_ten_years_is_not_stated_to_a_person_whose_sigmoidoscopy_is_older(
        voice):
    """"We could not check whether you are due (every 10 years)", said to a
    person 7 years after a sigmoidoscopy, reads as three years to go. Which
    test comes next is not known, so the row states no interval.

    MUTATION: keep the rule's interval on that row -> red.
    """
    row = _row(_done(84, SIGMOIDOSCOPY))
    assert row["cadence"] is None
    message = _message(row, voice)
    assert "colorectal cancer screening" in message
    assert "year" not in message and "None" not in message


@pytest.mark.parametrize("procedures", [
    [], [_done(121, "45378")], [_done(-12, SIGMOIDOSCOPY)]],
    ids=["none", "old-colonoscopy", "future-sigmoidoscopy"])
def test_without_a_past_sigmoidoscopy_the_row_keeps_its_interval(procedures):
    """MUTATION: drop the interval from every undecided row -> red."""
    row = _row(*procedures)
    assert row["status"] == "indeterminate"
    assert row["cadence"] == "every 10 years"


@pytest.mark.parametrize("code", COLONOSCOPIES)
def test_each_colonoscopy_code_keeps_ten_years(code):
    """MUTATION: move any of the four to the 60-month list -> red."""
    row = _row(_done(120, code))
    assert (row["status"], row["cadence"], row["note"]) == (
        "up_to_date", "every 10 years", "recommended every 10 years")
    assert _row(_done(121, code))["status"] == "indeterminate"


@pytest.mark.parametrize("colonoscopy, sigmoidoscopy, last_done, cadence", [
    # Only one still counts, whichever is newer.
    (100, 72, 100, "every 10 years"),
    (130, 24, 24, "every 5 years"),
    # Both count: the one that covers the person for longer.
    (24, 12, 24, "every 10 years"),
    (110, 12, 12, "every 5 years"),
    # Both run out in the same month: the newer.
    (72, 12, 12, "every 5 years"),
])
@pytest.mark.parametrize("newest_first", [True, False])
def test_with_both_on_file_the_one_that_still_counts_wins(
        colonoscopy, sigmoidoscopy, last_done, cadence, newest_first):
    """The date and the interval always describe the same test.

    MUTATION: take the newest record, then look at its interval -> red.
    """
    rows = [_done(colonoscopy, "45378"), _done(sigmoidoscopy, SIGMOIDOSCOPY)]
    row = _row(*(reversed(rows) if newest_first else rows))
    assert row["status"] == "up_to_date"
    assert (row["last_done"], row["cadence"]) == (_back(last_done), cadence)


def test_one_record_coded_as_both_counts_as_the_colonoscopy():
    row = _row(_done(84, SIGMOIDOSCOPY, "45378"))
    assert (row["status"], row["cadence"]) == ("up_to_date", "every 10 years")


def test_both_too_old_is_an_answer_that_we_cannot_tell():
    row = _row(_done(130, "45378"), _done(72, SIGMOIDOSCOPY))
    assert (row["status"], row["cadence"]) == ("indeterminate", None)
