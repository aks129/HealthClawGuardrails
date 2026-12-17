"""Standard 4's exceptions must keep their headings, labels and key phrases.

The exception lets a write of person-attested configuration take the
internal secret without step-up. It is safe only as a closed list: a reviewer
checks a diff against conditions (a) to (e). A condition can leave that list
two ways, by being deleted or by being reworded under a surviving label, and
either one widens the exception without anybody deciding to.

What this file checks, and all it checks:

  - the heading sits inside standard 4
  - the labels are (a) to (e), in order, and no others
  - each condition's own bullet still holds the phrases in `PHRASES`
  - the sentences around the list that limit it are still there
  - condition (e) names a refusal-audit test that exists
  - standard 21 says the exception carries no carve-out from it
  - the development guide and CONTRIBUTING.md still point at it

It does not check any other wording in a condition, and it does not check
that any PR meets a condition. The standard says the second itself, and that
sentence is one of the ones checked here.

The second exception, signed provider webhooks, is pinned the same way at
the end of this file: its heading, conditions 1 to 5 and no others, each
condition's phrases, the test condition 2 names, standard 6's note, and the
pointers in the development guide and CONTRIBUTING.md.

The third exception, operator caller settings, is pinned word for word:
its heading and opening sentence, conditions (a) to (e) and no others, the
full text of each, and standard 6's note.
"""

from __future__ import annotations

import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
STANDARDS = ROOT / ".github/REVIEW_STANDARDS.md"
DEVELOPMENT = ROOT / "docs/development.md"
CONTRIBUTING = ROOT / "CONTRIBUTING.md"

HEADING = "**One exception: person-attested configuration.**"
LABELS = ["a", "b", "c", "d", "e"]

# The words in each condition that carry it. Read from the condition's own
# bullet, with line breaks folded, so a phrase elsewhere in the file cannot
# stand in for one that was reworded here (catalogue §4).
PHRASES = [
    ("a", "every scope"),
    ("a", "names the test that fails when a tenant token of each scope is "
          "accepted"),
    ("b", "handler on the approval surface"),
    ("b", "login-required, CSRF-protected and ownership-checked"),
    ("b", "is not checked here"),
    ("c", "never a clinical write, FHIR or otherwise"),
    ("c", "stores no clinical content in any other form"),
    ("c", "names the model and table it claims under the exception"),
    ("c", "never an approval"),
    ("d", "without truncation or normalisation"),
    ("e", "leaves one AuditEvent"),
    ("e", "a fixed detail with nothing from the request in it"),
    ("e", "rows per client"),
    ("e", "whatever tenant ids it names"),
    ("e", "A malformed tenant id gets no row"),
    ("e", "naming the test that fails when a refused call leaves no "
          "AuditEvent"),
    ("e", "refuses without writing that row is REQUEST_CHANGES"),
]

# The test condition (e) names, which must exist where (e) says it is.
REFUSAL_TEST = ("tests/actions/test_internal_secret_refusals_are_audited.py",
                "test_a_refused_call_leaves_one_audit_event")


def _fold(text: str) -> str:
    """Line breaks and indentation folded to single spaces."""
    return re.sub(r"\s+", " ", text)


def _item(number: int) -> str:
    """One numbered standard, from its number to the next numbered item.

    Bind to the item, not to the file: the labels and the issue number are
    short strings, and a match anywhere else would keep this green after the
    exception lost them (catalogue §4).
    """
    text = STANDARDS.read_text(encoding="utf-8")
    head = "\n%d. **" % number
    start = text.index(head)
    end = re.compile(r"^(\d+\. \*\*|## )", re.MULTILINE).search(
        text, start + len(head))
    assert end, "standard %d has no end" % number
    return text[start:end.start()]


def _standard_4() -> str:
    block = _item(4)
    assert block.startswith("\n4. **Writes require step-up auth")
    return block


def _condition(label: str) -> str:
    """One condition's bullet, from its label to the next bullet or blank."""
    found = re.search(
        r"^   - \(%s\) \*\*.*?(?=^   - \(|^\s*$)" % label,
        _standard_4(), re.MULTILINE | re.DOTALL)
    assert found, "standard 4's exception has no condition (%s)" % label
    return found.group(0)


def test_the_exception_is_inside_standard_4():
    """MUTATION: delete the exception's bold heading -> red.

    The heading opens a paragraph; it is not a line of its own.
    """
    assert HEADING in _standard_4()


def test_there_are_exactly_five_conditions():
    """MUTATION: add a condition (f), or delete condition (c) -> red.

    The standard says "all five" and "those five", so the count is part of
    the text.
    """
    found = re.findall(r"^   - \(([a-z])\) \*\*", _standard_4(), re.MULTILINE)
    assert found == LABELS


@pytest.mark.parametrize("label, phrase", PHRASES)
def test_each_condition_keeps_its_phrase(label, phrase):
    """A label that survives a rewrite is not the condition surviving.

    MUTATION, one per row, each keeping the label:
      (a) "every scope" -> "read scope" -> red
      (a) "names the test" -> "may name a test" -> red
      (b) "is a handler" -> "is a service" -> red
      (b) drop "CSRF-protected" -> red
      (b) "is not checked here" -> "is checked here" -> red
      (c) "never a clinical" -> "not usually a clinical" -> red
      (c) drop ", FHIR or otherwise" -> red
      (c) "stores no clinical content" -> "stores little clinical content"
          -> red
      (c) "names the model and table" -> "may name the model and table"
          -> red
      (c) "never an approval" -> "rarely an approval" -> red
      (d) drop "without truncation or normalisation" -> red
      (e) "leaves one AuditEvent" -> "may leave an AuditEvent" -> red
      (e) drop "with nothing from the request in it" -> red
      (e) "rows per client" -> "rows per tenant" -> red
      (e) drop ", whatever tenant ids it names" -> red
      (e) "gets no row" -> "gets a row" -> red
      (e) "naming the test" -> "describing a test" -> red
      (e) "is REQUEST_CHANGES" -> "is worth a comment" -> red
    """
    assert phrase in _fold(_condition(label)), (
        "condition (%s) of standard 4's exception no longer says %r"
        % (label, phrase))


def test_the_refusal_audit_condition_names_its_issue():
    """MUTATION: drop "(#1131)" from condition (e)'s bold title -> red.

    The title, not the bullet: the bullet names the issue several times, and
    the first version of this test stayed green with the title's mention
    gone.
    """
    title = re.match(r"   - \(e\) \*\*(.*?)\*\*", _condition("e"), re.DOTALL)
    assert title, "condition (e) has no bold title"
    assert "(#1131)" in title.group(1)


def test_the_refusal_audit_condition_names_a_test_that_exists():
    """MUTATION: rename the named test function, or name a file that does
    not exist -> red.

    A PR claims (e) by naming this test, so the standard must not name one
    that has been renamed or deleted (catalogue §3).
    """
    path, name = REFUSAL_TEST
    condition = _fold(_condition("e"))
    assert "`%s` in `%s`" % (name, path) in condition
    source = (ROOT / path).read_text(encoding="utf-8")
    assert re.search(r"^def %s\(" % name, source, re.MULTILINE)


def test_the_exception_names_the_stores_it_covers():
    """MUTATION: delete "and no others", rename a table, or delete
    "Neither holds clinical content" -> red.

    Two named stores, so a third needs an edit to the standard. Named by
    table, because "attested facts" alone is a label that clinical content
    could be filed under.
    """
    block = _fold(_standard_4())
    assert ("It covers two stores and no others: saved contacts and "
            "attested facts.") in block
    assert ("They are the tables `delegation_contacts` and "
            "`delegation_facts`.") in block
    assert "Neither holds clinical content." in block


def test_the_exception_waives_step_up_only():
    """MUTATION: delete the "Standards 3 and 6 still apply" sentence -> red."""
    block = _fold(_standard_4())
    assert "waives step-up only" in block
    assert "Standards 3 and 6 still apply" in block


def test_the_standard_says_no_condition_is_checked_mechanically():
    """MUTATION: delete the "None of the five is checked" sentence -> red.

    Without it this file reads as proof that the conditions are enforced.
    """
    assert "None of the five is checked mechanically" in _fold(_standard_4())


def test_standard_21_says_the_exception_has_no_carve_out():
    """MUTATION: delete the sentence from standard 21, or restore "may merge
    before its refusal audit" -> red.

    Condition (e) once let a store merge before its refusal audit, and
    standard 21 carried that carve-out. The audit exists now (#1131), so 21
    has to say the carve-out is gone or the two standards disagree.
    """
    block = _fold(_item(21))
    assert "standard 4's exception" in block
    assert "exists now (#1131)" in block
    assert "may merge before its refusal audit" not in block


def test_the_development_guide_points_at_the_exception():
    """MUTATION: delete the exception bullet from docs/development.md -> red.

    The guide repeats standard 4, so it has to carry the exception or the two
    disagree.
    """
    guide = DEVELOPMENT.read_text(encoding="utf-8")
    start = guide.index("## Security invariants")
    end = guide.index("\n## ", start + 1)
    invariants = guide[start:end]
    assert "person-attested configuration" in invariants
    assert "REVIEW_STANDARDS.md" in invariants


def test_contributing_points_at_the_exception():
    """MUTATION: delete the exception sentence from CONTRIBUTING.md -> red.

    Bound to the step-up bullet, which is the text the exception qualifies.
    """
    text = CONTRIBUTING.read_text(encoding="utf-8")
    start = text.index("- **Writes require a step-up token.**")
    end = text.index("\n- **", start + 1)
    bullet = _fold(text[start:end])
    assert "person-attested configuration" in bullet
    assert "REVIEW_STANDARDS.md" in bullet


# ---------------------------------------------------------------------------
# The second exception: signed provider webhooks
# ---------------------------------------------------------------------------

WEBHOOK_HEADING = "**Second exception: signed provider webhooks.**"
WEBHOOK_PHRASES = [
    (1, "Verified before parsed"),
    (1, "over the raw request bytes"),
    (1, "never one from the query string"),
    (1, "before any part of the body is parsed"),
    (2, "action id inside the signed body together with its kind"),
    (2, "must be non-empty and equal to the `external_ref`"),
    (2, "names the test that fails when that comparison is removed"),
    (3, "The tenant comes from the stored action"),
    (3, "only a cross-check"),
    (3, "refused before anything is written on the row"),
    (4, "`needs_review` or `failed` only"),
    (4, "never approves, commits or completes an action"),
    (5, "bounded refusal audit"),
    (5, "a fixed detail and nothing from the body in it"),
]
# The test condition 2 names, which must exist where condition 2 says it is.
REF_TEST = ("tests/actions/test_voice_webhook.py",
            "test_a_ref_that_is_not_the_stored_one_changes_nothing")


def _webhook_exception() -> str:
    block = _standard_4()
    start = block.index(WEBHOOK_HEADING)
    return block[start:]


def _numbered(number: int) -> str:
    """One numbered condition, from its number to the next one or a blank."""
    found = re.search(
        r"^   %d\. \*\*.*?(?=^   \d\. |^\s*$)" % number,
        _webhook_exception(), re.MULTILINE | re.DOTALL)
    assert found, "the webhook exception has no condition %d" % number
    return found.group(0)


def test_the_webhook_exception_is_inside_standard_4():
    """MUTATION: delete or reword the bold heading -> red."""
    assert WEBHOOK_HEADING in _standard_4()


def test_the_webhook_exception_has_exactly_five_conditions():
    """MUTATION: add a condition 6, or delete condition 3 -> red."""
    found = re.findall(r"^   (\d)\. \*\*", _webhook_exception(),
                       re.MULTILINE)
    assert found == ["1", "2", "3", "4", "5"]
    assert "all five of these hold" in _fold(_webhook_exception())


@pytest.mark.parametrize("number, phrase", WEBHOOK_PHRASES)
def test_each_webhook_condition_keeps_its_phrase(number, phrase):
    """A number that survives a rewrite is not the condition surviving.

    MUTATION, for example, each keeping the number:
      (1) "raw request bytes" -> "parsed request" -> red
      (2) "must be non-empty and equal to" -> "should match" -> red
      (3) "only a cross-check" -> "the source" -> red
      (4) "never approves, commits or completes" -> "rarely completes" -> red
      (5) drop "nothing from the body in it" -> red
    """
    assert phrase in _fold(_numbered(number)), (
        "condition %d of the webhook exception no longer says %r"
        % (number, phrase))


def test_the_ref_condition_names_a_test_that_exists():
    """MUTATION: rename the named test function, or name a file that does
    not exist -> red."""
    path, name = REF_TEST
    assert "`%s` in `%s`" % (name, path) in _fold(_numbered(2))
    source = (ROOT / path).read_text(encoding="utf-8")
    assert re.search(r"^def %s\(" % name, source, re.MULTILINE)


def test_the_webhook_exception_is_not_a_human_gate_and_is_reviewed():
    """MUTATION: delete either sentence -> red."""
    block = _fold(_webhook_exception())
    assert "It is not a human gate" in block
    assert "none is checked mechanically" in block
    assert "what a leaked signing secret would allow" in block


def test_standard_6_carries_the_webhook_note():
    """MUTATION: delete standard 6's exception note, or restore "Every query
    still filters by that tenant", which the lookup does not do -> red."""
    block = _fold(_item(6))
    assert "**Exception: signed provider webhooks**" in block
    assert "take the tenant from the stored action row" in block
    assert "only as a cross-check" in block
    assert "The lookup is by signed id and kind." in block
    assert ("the row's tenant is used for every record and audit row "
            "written") in block


def test_the_development_guide_points_at_the_webhook_exception():
    """MUTATION: delete the second exception's bullet from
    docs/development.md, or drop its limit on end states -> red."""
    guide = DEVELOPMENT.read_text(encoding="utf-8")
    start = guide.index("- A second written exception")
    bullet = _fold(guide[start:guide.index("\n- **", start)])
    assert "for signed provider webhooks" in bullet
    assert "may move it to `needs_review` or `failed`" in bullet
    assert "five conditions in standard 4 (and standard 6's note)" in bullet


def test_contributing_points_at_the_webhook_exception():
    """MUTATION: restore CONTRIBUTING.md's "One written exception", or
    "Two written exceptions" -> red."""
    text = CONTRIBUTING.read_text(encoding="utf-8")
    start = text.index("- **Writes require a step-up token.**")
    bullet = _fold(text[start:text.index("\n- **", start + 1)])
    assert "Three written exceptions to step-up" in bullet
    assert "for signed provider webhooks" in bullet


# ---------------------------------------------------------------------------
# The third exception: operator caller settings
# ---------------------------------------------------------------------------

SETTINGS_HEADING = "**Third exception: operator caller settings.**"
# The owner's text, each condition in full: none of it may be reworded.
SETTINGS_CONDITIONS = [
    ("a", "it is reached only with the internal secret, and every tenant "
          "token is refused;"),
    ("b", "the page that calls it is owner-only, needs a sign-in and is "
          "protected against forged requests, and the PR names the test "
          "that proves it;"),
    ("c", "the settings hold no health information and approve nothing; a "
          "change applies only to calls set up afterwards, and the approval "
          "card shows the exact words before anyone approves;"),
    ("d", "the AI-and-recording disclosure always comes first and cannot be "
          "edited;"),
    ("e", "every save and every refusal is logged without the submitted "
          "text."),
]


def _settings_exception() -> str:
    block = _standard_4()
    start = block.index(SETTINGS_HEADING)
    return _fold(block[start:])


def test_the_settings_exception_is_inside_standard_4():
    """MUTATION: delete or reword the bold heading -> red."""
    assert SETTINGS_HEADING in _standard_4()
    assert ("Saving the caller settings may change the deployment-wide "
            "greeting and voicemail without a step-up token and without a "
            "tenant, only if all of these hold:") in _settings_exception()


def test_the_settings_exception_has_exactly_five_conditions():
    """MUTATION: add a condition (f), or delete condition (c) -> red."""
    found = re.findall(r"\(([a-z])\) ", _settings_exception())
    assert found == LABELS


@pytest.mark.parametrize("label, text", SETTINGS_CONDITIONS)
def test_each_settings_condition_is_word_for_word(label, text):
    """MUTATION, for example: (a) drop "and every tenant token is refused";
    (c) "approve nothing" -> "approve little"; (d) drop "cannot be edited"
    -> red."""
    assert "(%s) %s" % (label, text) in _settings_exception()


def test_standard_6_carries_the_settings_note():
    """MUTATION: delete standard 6's caller-settings note -> red."""
    block = _fold(_item(6))
    assert "**Exception: operator caller settings.**" in block
    assert ("The `caller_settings` row is deployment-wide and has no tenant "
            "column, under standard 4's third exception.") in block


def test_the_development_guide_points_at_the_settings_exception():
    """MUTATION: delete the third exception's bullet from
    docs/development.md, or drop its pointer to standard 4 -> red."""
    guide = DEVELOPMENT.read_text(encoding="utf-8")
    start = guide.index("- A third written exception")
    bullet = _fold(guide[start:guide.index("\n- **", start)])
    assert "for the operator's caller settings" in bullet
    assert "`.github/REVIEW_STANDARDS.md` standard 4" in bullet


def test_contributing_points_at_the_settings_exception():
    """MUTATION: drop "for the operator's caller settings" from
    CONTRIBUTING.md's step-up bullet -> red."""
    text = CONTRIBUTING.read_text(encoding="utf-8")
    start = text.index("- **Writes require a step-up token.**")
    bullet = _fold(text[start:text.index("\n- **", start + 1)])
    assert "for the operator's caller settings" in bullet
    assert "REVIEW_STANDARDS.md" in bullet
