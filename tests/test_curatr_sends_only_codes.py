"""Only a string that fits its code system leaves for a public service (#1380).

A code slot can hold a name or a note. Public codes and made-up text only.
"""

import pytest
import requests

from r6 import rxnav, terminology, terminology_resolver
from r6.curatr import CODE_SHAPES, CuratrEngine

ICD10CM, ICD10 = ("http://hl7.org/fhir/sid/icd-10-cm",
                  "http://hl7.org/fhir/sid/icd-10")
SNOMED, LOINC = "http://snomed.info/sct", "http://loinc.org"
RXNORM = "http://www.nlm.nih.gov/research/umls/rxnorm"
#: Real public codes of each system, and text that is near one.
REAL = {ICD10CM: ("E11.9", "E119", "e11.9", "S25.00XA", "S2500XA", "C4A.0",
                  "I10", "QA0.0151", "QA171"),
        ICD10: ("L40.9",), RXNORM: ("860975",),
        SNOMED: ("73211009", "900000000000207008"),
        LOINC: ("4548-4", "LP7839-6", "LA6576-8")}
NEAR = {ICD10CM: ("E11.9 Pat Example", "XYZ1234"), ICD10: ("L40.9\n",),
        RXNORM: ("860975/../../Pat", "860975?name=Pat"),
        SNOMED: ("73211009|Pat Example|",), LOINC: ("4548-4 for Pat",)}
JUNK = ("Pat Example", "see note", "1970-01-01", "pat@example.org", " ",
        7, True, ["E11.9"], {"a": 1})


@pytest.fixture
def sent(monkeypatch):
    """What reaches the network, whichever client asks."""
    urls = []

    def _send(_self, request, **_kw):
        urls.append(request.url)
        raise requests.ConnectionError
    monkeypatch.setattr(requests.Session, "send", _send)
    return urls


def _condition(system, code):
    return {"resourceType": "Condition", "id": "c1",
            "subject": {"reference": "Patient/p1"},
            "clinicalStatus": {"coding": [{"code": "active"}]},
            "verificationStatus": {"coding": [{"code": "confirmed"}]},
            "code": {"text": "x", "coding": [
                {"system": system, "code": code}]}}


@pytest.mark.parametrize("system,code", [
    (s, c) for s in REAL for c in (*NEAR[s], *JUNK)])
def test_what_is_not_a_code_is_not_sent_and_is_reported(sent, system, code):
    """MUTATION: say nothing about it in the scan -> red."""
    [issue] = CuratrEngine().evaluate(_condition(system, code)).issues
    assert sent == []
    assert issue.title == "Unreadable code" and issue.severity == "warning"
    assert issue.field_path == "Condition.code.coding[0]"
    # The finding goes to an agent, so it does not repeat the text.
    # MUTATION: put the code in it -> red.
    assert issue.code_value is None
    said = (issue.title, issue.plain_language, issue.impact, issue.suggestion)
    if isinstance(code, str) and code.strip():
        assert not any(code.strip() in text for text in said)


@pytest.mark.parametrize("system,code", [
    (s, c) for s in REAL for c in REAL[s]])
def test_a_real_code_is_still_checked(sent, system, code):
    """Shows that `sent` sees a request. MUTATION: refuse all -> red."""
    issues = CuratrEngine().evaluate(_condition(system, code)).issues
    assert "Unreadable code" not in [i.title for i in issues]
    assert len(sent) == 1 and code in sent[0]


@pytest.mark.parametrize("system,code", [
    (s, c) for s in REAL for c in (*NEAR[s], *JUNK)])
def test_lookup_code_itself_sends_no_free_text(sent, system, code):
    """Whoever asks: a caller may not check first.
    MUTATION: drop the check in `_lookup_code` -> red."""
    assert CuratrEngine()._lookup_code(system, code) is None
    assert sent == []


@pytest.mark.parametrize("system", [
    ICD10CM, "urn:oid:2.16.840.1.113883.6.90", ICD10, RXNORM, SNOMED, LOINC])
def test_the_name_lookup_sends_no_free_text_either(
        sent, monkeypatch, system):
    """`resolve` checks first, and the client it asks checks again.
    MUTATION: drop the check in `resolve` -> red for ICD-10: text that
    `_lookup_code` refuses then pauses the service for the code after it.
    MUTATION: drop it in `_lookup_code` too -> red for LOINC as well."""
    monkeypatch.setenv(terminology_resolver.ENABLED_ENV, "true")
    terminology_resolver.reset_cache()
    try:
        for code in ("Pat Example", "XYZ1234", "E11.9 Pat", "4548-4 Pat"):
            assert terminology.lookup(system, code) is None
        assert sent == []
        # A well-formed code nobody names still goes out.
        terminology.lookup(ICD10CM, "Q99.7")
        assert len(sent) == 1
    finally:
        terminology_resolver.reset_cache()


def test_a_system_we_do_not_look_up_is_reported_as_before(sent):
    [issue] = CuratrEngine().evaluate(
        _condition("http://hl7.org/fhir/sid/cvx", "Pat Example")).issues
    assert issue.title == "Unrecognized code system" and sent == []


def test_the_formats_are_the_ones_the_name_lookup_uses():
    """MUTATION: give `terminology` a SNOMED CT format of its own that
    differs, or change the one in `rxnav` -> red."""
    assert terminology._SNOMED_CODE is CODE_SHAPES[SNOMED]
    assert CODE_SHAPES[RXNORM].pattern == rxnav._RXCUI.pattern
