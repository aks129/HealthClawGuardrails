"""Render a completed FHIR QuestionnaireResponse to PDF — pure compute.

render_questionnaire_response_pdf() walks the QuestionnaireResponse item
tree (groups -> repeating groups -> leaf items with answer[]) and lays it
out with reportlab, mirroring the SimpleDocTemplate/Paragraph/Spacer
pattern used by r6/smbp/report.py::render_pdf. No DB, no Flask.

Unanswered leaf items are never omitted: an intake form shows the field even
when nothing was entered. Most show a dash. A medicine's name or dose shows
words that send the clinic to the patient, and an empty list of current
medicines says that it does not mean the patient takes none (#1393). An
allergy we cannot name says that there is one (#1403), and a blank reaction
sends the clinic to the patient (#1408), except on a recorded "no known
allergy" entry, which is not an allergy. The dash matters most for
`allergies.no-known-allergies` (see r6/sdc/intake.py module docstring): a
blank there must never be mistaken for an affirmative "Yes".

Every rendered form carries a provenance footer stating the form was
populated automatically, whether/when the patient reviewed it, and that it
is a draft — not a medical record.
"""

import html as _html
import io

from r6.sdc.populate import MEDICINES_LEFT_OFF_URL
from r6.terminology import ABSENCE_CONCEPTS, absence_text

#: Under the medicine list, for the clinic, when some orders are not in it.
#: Fixed words and no names: the person saw the names on the review page.
#: "Not asked about them" keeps these apart from a medicine the person says
#: they stopped, which is printed right after (test_intake_no_longer_taken.py::
#: test_one_the_person_stopped_is_not_called_an_order_not_to_use).
MEDICINES_LEFT_OFF = (
    "Some medicine entries on record were left off this list, and the patient "
    "was not asked about them. Each is one of these: an order not to use the "
    "medicine, a suggestion, a plan or report we cannot confirm, or an order "
    "we could not read. Please ask the patient which "
    "medicines they take and which they were told not to take.")

_BLANK = "—"  # em dash — unanswered marker

#: Words where a dash would read as "none on record" (#1393). The stored
#: answers leave the same items without an answer.
#: The form does not know whether the record holds a dose or a reaction, so
#: it prints these also when there is none. Redaction takes the directions
#: out. "We could not show this" read as an error to our clinician reviewer.
DOSE_LEFT_OUT = (
    "This form leaves out the directions for privacy. Please confirm the "
    "dose and how often with the patient.")
ANSWER_NOT_SHOWN = "We could not show this. Please ask the patient."
#: Under the section of the same name.
PAUSED_NOT_ASKED = (
    "The record says these are on hold. The patient was not asked about "
    "them. Please ask if they still take any.")
STOPPED_NO_DATE = (
    "This form does not have the date or the reason. Please ask the patient.")
NAME_NOT_SHOWN = ("There is a medication here, but we could not show its "
                  "name. Please ask the patient.")
ALLERGY_NAME_NOT_SHOWN = (
    "There is an allergy here, but we could not show its name. Please ask "
    "the patient.")
NONE_MARKED_CURRENT = (
    "No medication is marked as current on this form. This does not mean "
    "that the patient takes none. Please ask the patient.")

#: After the rows of a section.
_SECTION_NOTES = {"medications-paused": PAUSED_NOT_ASKED,
                  "medications-no-longer-taken": STOPPED_NO_DATE}

#: The allergen of a row coded only with an absence concept ("Recorded entry:
#: 'no known allergy'. ..."), as r6/terminology.py writes it.
_ABSENCE_ENTRIES = frozenset(
    absence_text(system, code) for system, code in ABSENCE_CONCEPTS)


def render_questionnaire_response_pdf(questionnaire_response, questionnaire=None, *,
                                       reviewed_on=None, subject_label=None):
    """Render `questionnaire_response` (a QuestionnaireResponse dict) to PDF bytes.

    questionnaire: optional Questionnaire dict, used to fill in item labels
        (and the document title) when the QuestionnaireResponse item itself
        has no `text`.
    reviewed_on: optional date/datetime string shown in the provenance footer.
    subject_label: optional patient display name for the title.
    """
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.units import inch
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=letter, title="Intake Form")
    styles = getSampleStyleSheet()

    q_index = _index_questionnaire_items(questionnaire) if questionnaire else {}

    elems = [
        Paragraph(_html.escape(_title(questionnaire, subject_label)), styles["Title"]),
        Spacer(1, 0.2 * inch),
    ]
    elems.extend(_render_items(questionnaire_response.get("item") or [],
                                q_index, styles, level=0))
    elems.append(Spacer(1, 0.3 * inch))
    elems.append(Paragraph(_html.escape(_footer_text(reviewed_on)), styles["Italic"]))

    doc.build(elems)
    return buf.getvalue()


def _title(questionnaire, subject_label):
    base = (questionnaire or {}).get("title") or "Intake Form"
    if subject_label:
        return f"{base} — {subject_label}"
    return base


def _footer_text(reviewed_on):
    reviewed = reviewed_on or "(not yet reviewed)"
    return (
        "Populated from the patient's health records by an automated system. "
        f"Reviewed by patient on {reviewed}. "
        "This is a draft intake form, not a medical record."
    )


def _index_questionnaire_items(questionnaire):
    """Flatten a Questionnaire's item tree into {linkId: item} for label lookup."""
    index = {}

    def walk(items):
        for it in items or []:
            link_id = it.get("linkId")
            if link_id:
                index[link_id] = it
            walk(it.get("item"))

    walk(questionnaire.get("item") if questionnaire else None)
    return index


def _label_for(item, q_index):
    link_id = item.get("linkId")
    text = item.get("text")
    if text:
        return text
    q_item = q_index.get(link_id)
    if q_item and q_item.get("text"):
        return q_item["text"]
    return link_id or "(unlabeled)"


def _is_group(item):
    # QR groups (including repeating-group instances) carry a nested `item[]`;
    # leaves carry only `answer[]` (or nothing, if unanswered). This mirrors
    # the shape r6/sdc/populate.py produces. A medicine group with no row left
    # in it carries only the mark that orders were left off.
    return item.get("item") is not None or _left_medicines_off(item)


def _left_medicines_off(item):
    return any(ext.get("url") == MEDICINES_LEFT_OFF_URL
               for ext in item.get("extension") or [])


def _without_an_entrys_reaction(items):
    """A recorded "no known allergy" is not an allergy, so its blank reaction
    is a dash, not words that say we could not show one."""
    if not any(it.get("linkId") == "allergies.item.allergen"
               and _format_answer(it) in _ABSENCE_ENTRIES for it in items):
        return items
    return [
        {**it, "answer": [{"valueString": _BLANK}]}
        if it.get("linkId") == "allergies.item.reaction"
        and _format_answer(it) == ANSWER_NOT_SHOWN else it for it in items]


def _render_items(items, q_index, styles, level):
    """Render a sibling list of QR items, numbering repeated-linkId groups."""
    items = _without_an_entrys_reaction(items)
    totals = {}
    for it in items:
        link_id = it.get("linkId")
        totals[link_id] = totals.get(link_id, 0) + 1

    elems = []
    seen = {}
    for it in items:
        link_id = it.get("linkId")
        seen[link_id] = seen.get(link_id, 0) + 1
        occurrence = seen[link_id] if totals[link_id] > 1 else None
        elems.extend(_render_item(it, q_index, styles, level, occurrence))
    return elems


def _render_item(item, q_index, styles, level, occurrence):
    from reportlab.platypus import Paragraph, Spacer
    from reportlab.lib.units import inch

    label = _label_for(item, q_index)
    if occurrence is not None:
        label = f"{label} {occurrence}"

    if _is_group(item):
        heading_style = _heading_style(styles, level)
        elems = [Spacer(1, 0.12 * inch), Paragraph(_html.escape(label), heading_style)]
        if item.get("linkId") == "medications" and not item.get("item"):
            elems.append(Paragraph(_html.escape(NONE_MARKED_CURRENT),
                                   styles["Normal"]))
        elems.extend(_render_items(item.get("item") or [], q_index, styles, level + 1))
        note = _SECTION_NOTES.get(item.get("linkId"))
        if note:
            elems.append(Paragraph(_html.escape(note), styles["Normal"]))
        if _left_medicines_off(item):
            elems.append(Paragraph(_html.escape(MEDICINES_LEFT_OFF),
                                   styles["Normal"]))
        return elems

    answer_text = _format_answer(item)
    row = f"<b>{_html.escape(label)}:</b> {_html.escape(answer_text)}"
    return [Paragraph(row, styles["Normal"])]


def _heading_style(styles, level):
    name = f"Heading{min(level + 2, 4)}"
    return styles.get(name, styles["Heading2"])


def _format_answer(item):
    """Format a leaf QR item's answer[] into display text.

    Unanswered leaves (no `answer` key, or an empty one) render as the blank
    marker, or as words for some (see _blank) — they must never be
    silently dropped or mistaken for a default value (see r6/sdc/intake.py on
    `allergies.no-known-allergies`).
    """
    answers = item.get("answer") or []
    if not answers:
        return _blank(item)
    parts = [p for p in (_format_value(a) for a in answers) if p is not None]
    if not parts:
        return _blank(item)
    return ", ".join(parts)


def _blank(item):
    """Any medicine section, so that a new one does not print a dash, and
    the name or reaction of an allergy. Not the no-known-allergies answer
    beside them."""
    link_id = str(item.get("linkId"))
    if link_id == "allergies.item.allergen":
        return ALLERGY_NAME_NOT_SHOWN
    if link_id == "allergies.item.reaction":
        return ANSWER_NOT_SHOWN
    if link_id.startswith("medications"):
        if link_id.endswith(".item.name"):
            return NAME_NOT_SHOWN
        if link_id.endswith(".item.dose"):
            return DOSE_LEFT_OUT
    return _BLANK


def _format_value(answer):
    if "valueBoolean" in answer:
        return "Yes" if answer["valueBoolean"] else "No"
    if "valueString" in answer:
        return str(answer["valueString"])
    if "valueDate" in answer:
        return str(answer["valueDate"])
    if "valueDateTime" in answer:
        return str(answer["valueDateTime"])
    if "valueTime" in answer:
        return str(answer["valueTime"])
    if "valueInteger" in answer:
        return str(answer["valueInteger"])
    if "valueDecimal" in answer:
        return str(answer["valueDecimal"])
    if "valueUri" in answer:
        return str(answer["valueUri"])
    if "valueQuantity" in answer:
        quantity = answer["valueQuantity"]
        value = quantity.get("value")
        if value is None:
            return None
        unit = quantity.get("unit") or quantity.get("code") or ""
        return f"{value} {unit}".strip()
    if "valueCoding" in answer:
        coding = answer["valueCoding"]
        return coding.get("display") or coding.get("code") or _BLANK
    return None
