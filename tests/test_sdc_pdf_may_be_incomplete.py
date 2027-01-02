"""The intake PDF tells the clinic that it may not be the whole record."""

import pytest

from r6.sdc.pdf import MAY_BE_INCOMPLETE, render_questionnaire_response_pdf
from tests.test_redaction_probes_multistep import pdf_text


@pytest.mark.parametrize("items", [
    [],
    [{"linkId": "conditions", "text": "Conditions", "item": [
        {"linkId": "conditions.name", "text": "Condition",
         "answer": [{"valueString": "Type 2 diabetes mellitus"}]}]}]])
def test_every_form_says_so_once_above_the_answers(items):
    """The same words whatever the form holds, so they point at nothing.
    MUTATION: drop the paragraph, or move it below the answers -> red."""
    # The extractor puts a space wherever the PDF splits a line.
    text = "".join(pdf_text(render_questionnaire_response_pdf({
        "resourceType": "QuestionnaireResponse", "item": items},
        reviewed_on="2026-07-10")).split())
    said = "".join(MAY_BE_INCOMPLETE.split())
    assert text.count(said) == 1
    after = text.split(said)[1]
    assert "Reviewedbypatienton2026-07-10" in after
    assert ("Type2diabetes" in after) == bool(items)
