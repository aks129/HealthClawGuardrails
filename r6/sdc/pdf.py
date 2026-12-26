"""Render a completed FHIR QuestionnaireResponse to PDF — pure compute.

render_questionnaire_response_pdf() walks the QuestionnaireResponse item
tree (groups -> repeating groups -> leaf items with answer[]) and lays it
out with reportlab, mirroring the SimpleDocTemplate/Paragraph/Spacer
pattern used by r6/smbp/report.py::render_pdf. No DB, no Flask.

Unanswered leaf items are rendered as a blank field (not omitted) — an
intake form shows the field even when nothing was entered, which matters
most for `allergies.no-known-allergies` (see r6/sdc/intake.py module
docstring): a blank there must never be mistaken for an affirmative "Yes".

Every rendered form carries a provenance footer stating the form was
populated automatically, when the patient reviewed it, and that it is a
draft — not a medical record. A form made from sample records also carries
SAMPLE_LABEL at the top of every page.
"""

import html as _html
import io
import re
from datetime import datetime, timedelta

from r6.sdc.populate import MEDICINES_LEFT_OFF_URL

#: Under the medicine list, for the clinic, when some orders are not in it.
#: Fixed words and no names: the person saw the names on the review page.
MEDICINES_LEFT_OFF = (
    "Some medicines on record are not in this list. Each is one of these: an "
    "order not to use the medicine, a suggestion, a plan or report we cannot "
    "confirm, or an order we could not read. Please ask the patient which "
    "medicines they take and which they were told not to take.")

#: The form's name for the clinic that reads it. The Questionnaire's own
#: title is our internal name, and its other readers keep it.
FORM_TITLE = "New patient intake form"

#: On every page of a form made from sample records.
SAMPLE_LABEL = ("Made-up sample. Not a real person. "
                "Do not give this to a clinic.")

_BLANK = "—"  # em dash — unanswered marker


def render_questionnaire_response_pdf(questionnaire_response, questionnaire=None, *,
                                       reviewed_on=None, subject_label=None,
                                       made_up=False):
    """Render `questionnaire_response` (a QuestionnaireResponse dict) to PDF bytes.

    questionnaire: optional Questionnaire dict, used to fill in item labels
        when the QuestionnaireResponse item itself has no `text`.
    reviewed_on: optional FHIR date/dateTime string, shown as a date in words
        in the provenance footer.
    subject_label: optional patient display name for the title.
    made_up: True when the records are a sample (r6/sample_records.py), which
        prints SAMPLE_LABEL on every page.
    """
    from reportlab.lib.pagesizes import letter
    from reportlab.lib.units import inch
    from reportlab.platypus import SimpleDocTemplate, Paragraph, Spacer
    from reportlab.lib.styles import getSampleStyleSheet

    buf = io.BytesIO()
    doc = SimpleDocTemplate(buf, pagesize=letter, title=FORM_TITLE)
    styles = getSampleStyleSheet()

    q_index = _index_questionnaire_items(questionnaire) if questionnaire else {}

    elems = [
        Paragraph(_html.escape(_title(subject_label)), styles["Title"]),
        Spacer(1, 0.2 * inch),
    ]
    elems.extend(_render_items(questionnaire_response.get("item") or [],
                                q_index, styles, level=0))
    elems.append(Spacer(1, 0.3 * inch))
    elems.append(Paragraph(_html.escape(_footer_text(reviewed_on)), styles["Italic"]))

    if made_up:
        doc.build(elems, onFirstPage=_draw_sample_label,
                  onLaterPages=_draw_sample_label)
    else:
        doc.build(elems)
    return buf.getvalue()


def _draw_sample_label(canvas, doc):
    """SAMPLE_LABEL in a red box in the top margin, outside the text flow, so
    no length of form can push it off a page."""
    width, height = doc.pagesize
    canvas.saveState()
    canvas.setStrokeColorRGB(0.7, 0, 0)
    canvas.setFillColorRGB(0.7, 0, 0)
    canvas.setLineWidth(1.5)
    canvas.rect(doc.leftMargin, height - 58, doc.width, 26)
    canvas.setFont("Helvetica-Bold", 13)
    canvas.drawCentredString(width / 2, height - 49.5, SAMPLE_LABEL)
    canvas.restoreState()


def _title(subject_label):
    if subject_label:
        return f"{FORM_TITLE} — {subject_label}"
    return FORM_TITLE


def _footer_text(reviewed_on):
    day = _date_in_words(reviewed_on)
    reviewed = (f"Reviewed by patient on {day}. " if day else
                "The date of the patient's review is not available. ")
    return (
        "Populated from the patient's health records by an automated system. "
        f"{reviewed}"
        "This is a draft intake form, not a medical record."
    )


#: A FHIR date, or a dateTime with its time zone. Checked before the parse,
#: which also takes forms that are not FHIR ("20261226", "2026-W52-6").
_FHIR_DAY = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}"
    r"(T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]+)?(Z|[+-][0-9]{2}:[0-9]{2}))?")


def _date_in_words(value):
    """"December 26, 2026" for a FHIR date or dateTime, or None when the
    value does not name a day.

    The review is stamped in UTC, and we do not know the person's time zone:
    an evening review in the United States is already the next day in UTC. So
    a UTC time gives the UTC date and says "(UTC)", which is true everywhere.
    A time with another offset gives the day it states."""
    if not isinstance(value, str) or not _FHIR_DAY.fullmatch(value):
        return None
    try:
        when = datetime.fromisoformat(value)
    except ValueError:
        return None
    words = f"{when:%B} {when.day}, {when.year}"
    return f"{words} (UTC)" if when.utcoffset() == timedelta(0) else words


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


def _render_items(items, q_index, styles, level):
    """Render a sibling list of QR items, numbering repeated-linkId groups."""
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
        elems.extend(_render_items(item.get("item") or [], q_index, styles, level + 1))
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
    marker — they must never be silently dropped or mistaken for a default
    value (see r6/sdc/intake.py on `allergies.no-known-allergies`).
    """
    answers = item.get("answer") or []
    if not answers:
        return _BLANK
    parts = [p for p in (_format_value(a) for a in answers) if p is not None]
    if not parts:
        return _BLANK
    return ", ".join(parts)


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
