"""A service that did not answer is not a service that said "no name"
(#1364). Public codes and made-up text only; no patient data.
"""

import pytest

from r6 import curatr, rxnav, terminology_resolver as resolver

ICD10, SNOMED = "http://hl7.org/fhir/sid/icd-10-cm", "http://snomed.info/sct"
RXNORM = "http://www.nlm.nih.gov/research/umls/rxnorm"
LOINC = "http://loinc.org"
FREE_TEXT = "seen by Pat Example"


@pytest.fixture
def ask(monkeypatch):
    """Set what the service does; returns the codes it was asked for."""
    calls = []
    monkeypatch.setenv(resolver.ENABLED_ENV, "true")

    def _set(answer):
        def _lookup(_system, code, **_kw):
            calls.append(code)
            if isinstance(answer, Exception):
                raise answer
            return answer
        monkeypatch.setattr(resolver, "_engine", lambda: type(
            "E", (), {"_lookup_code": staticmethod(_lookup)}))
        monkeypatch.setattr(rxnav, "fetch",
                            lambda code, **kw: _lookup(RXNORM, code, **kw))
        return calls
    resolver.reset_cache()
    yield _set
    resolver.reset_cache()


@pytest.mark.parametrize("failure", [
    None, {}, "not a dict", TimeoutError(), rxnav.Unavailable()])
def test_a_code_is_asked_for_again_once_the_service_is_back(
        ask, monkeypatch, failure):
    """curatr returns None for a timeout. It was kept as "no name" until the
    worker restarted. MUTATION: remember a None from _lookup_code -> red."""
    clock = [1000.0]
    monkeypatch.setattr(resolver.time, "monotonic", lambda: clock[0])
    calls = ask(failure)
    assert resolver.resolve(ICD10, "L40.9") is None
    ask({"valid": True, "display": "Psoriasis"})
    # An outage must not cost every read its timeout.
    # MUTATION: do not set the pause -> red.
    assert resolver.resolve(ICD10, "L40.9") is None
    assert resolver.resolve(ICD10, "L41.9") is None
    assert calls == ["L40.9"]
    # Only this service: another one is still asked.
    assert resolver.resolve(SNOMED, "123456789") == "Psoriasis"
    clock[0] += resolver.PAUSE_SECONDS
    # The service is asked again, but not yet for the code that failed: one
    # code it never answers for must not keep it paused.
    # MUTATION: do not pause the failed code -> red.
    assert resolver.resolve(ICD10, "L40.9") is None
    assert resolver.resolve(ICD10, "L41.9") == "Psoriasis"
    clock[0] += resolver.CODE_PAUSE_SECONDS - resolver.PAUSE_SECONDS
    assert resolver.resolve(ICD10, "L40.9") == "Psoriasis"


@pytest.mark.parametrize("failed,code,other,other_code", [
    (SNOMED, "123456789", LOINC, "4548-4"),
    (LOINC, "4548-4", SNOMED, "123456789"),
    (ICD10, "L40.9", "http://hl7.org/fhir/sid/icd-10", "L41.9")])
def test_the_pause_is_for_every_system_the_service_answers(
        ask, failed, code, other, other_code):
    """MUTATION: pause by system -> red."""
    calls = ask(None)
    resolver.resolve(failed, code)
    ask({"valid": True, "display": "A name"})
    assert resolver.resolve(other, other_code) is None
    assert calls == [code]


def test_every_system_has_a_shape_and_a_service():
    """MUTATION: add a system to RESOLVABLE_SYSTEMS alone -> red."""
    assert resolver.RESOLVABLE_SYSTEMS == set(resolver._SERVICES)
    assert resolver.RESOLVABLE_SYSTEMS == set(curatr.CODE_SHAPES)


def test_the_services_are_the_ones_curatr_asks(monkeypatch):
    """For RxNorm the resolver itself asks r6/rxnav.py, not curatr; both
    ask RxNav. MUTATION: send LOINC to the ICD-10 service in curatr -> red."""
    methods = {"NLM Clinical Tables": "_validate_icd10_nlm",
               "tx.fhir.org": "_validate_tx_fhir", "RxNav": "_validate_rxnorm"}
    for name in methods.values():
        monkeypatch.setattr(curatr.CuratrEngine, name,
                            lambda *a, _name=name: _name)
    engine = curatr.CuratrEngine()
    codes = {SNOMED: "444814009", LOINC: "4548-4", RXNORM: "860975"}
    for system, service in resolver._SERVICES.items():
        assert engine._lookup_code(
            system, codes.get(system, "I10")) == methods[service], system


def test_a_pause_that_ended_is_forgotten(ask, monkeypatch):
    """MUTATION: keep ended pauses -> red."""
    clock = [1000.0]
    monkeypatch.setattr(resolver.time, "monotonic", lambda: clock[0])
    ask(None)
    resolver.resolve(ICD10, "L40.9")
    clock[0] += resolver.CODE_PAUSE_SECONDS
    resolver.resolve(SNOMED, "123456789")
    assert set(resolver._PAUSED_UNTIL) == {
        "tx.fhir.org", (SNOMED, "123456789")}


def test_no_name_is_an_answer_and_is_kept(ask):
    calls = ask({"valid": False, "display": None})
    assert [resolver.resolve(ICD10, "L40.9") for _ in range(3)] == [None] * 3
    assert calls == ["L40.9"]


def test_our_own_limit_does_not_pause_the_service(app, monkeypatch):
    """A remapped code needs a second request. No room for it says nothing
    about RxNav. MUTATION: raise Unavailable in rxnav.fetch -> red."""
    monkeypatch.setenv(resolver.ENABLED_ENV, "true")
    resolver.reset_cache()
    monkeypatch.setattr(resolver, "PER_REQUEST_MAX_LOOKUPS", 1)
    asked = []

    def _history(code, _session):
        asked.append(code)
        return {"status": "Remapped", "remapped": ["2"], "tty": "", "name": ""}
    monkeypatch.setattr(rxnav, "history", _history)
    with app.test_request_context("/"):
        assert resolver.resolve(RXNORM, "1") is None
    assert asked == ["1"]
    assert resolver._PAUSED_UNTIL == {} and resolver.cache_size() == 0


@pytest.mark.parametrize("system,code", [
    (ICD10, FREE_TEXT), (ICD10, "L40.9 psoriasis"), (ICD10, "L40.9\n"),
    (SNOMED, FREE_TEXT), (SNOMED, "0716186003"), (LOINC, FREE_TEXT),
    (LOINC, "4548"), (LOINC, "LG41762-2"), (RXNORM, FREE_TEXT),
    (RXNORM, "123456789")])
def test_what_is_not_shaped_like_a_code_is_never_sent(ask, system, code):
    """MUTATION: drop the shape check in resolve -> red."""
    calls = ask({"valid": True, "display": "A name"})
    assert resolver.resolve(system, code) is None
    assert calls == [] and resolver.cache_size() == 0


@pytest.mark.parametrize("system,code", [
    (ICD10, "I10"), (ICD10, "C4A.0"), (ICD10, "S25.00XA"), (ICD10, "E1165"),
    (ICD10, "l40.9"), (ICD10, "QA0.0151"), (SNOMED, "444814009"),
    (LOINC, "4548-4"), (LOINC, "LA6576-8"), (LOINC, "LP7839-6")])
def test_real_codes_are_still_sent(ask, system, code):
    """MUTATION: match ICD-10 in capitals only -> red."""
    ask({"valid": True, "display": "A name"})
    assert resolver.resolve(system, code) == "A name"


@pytest.mark.parametrize("system,code", [
    (ICD10, "L40.9"), (SNOMED, "444814009"), (RXNORM, "860975")])
def test_a_failed_lookup_logs_no_code(monkeypatch, caplog, system, code):
    """The error text can hold the URL. MUTATION: log the code or the error
    in r6/curatr.py -> red."""
    engine = curatr.CuratrEngine()

    def _get(url, **_kw):
        raise ConnectionError(f"{url} {code}")
    monkeypatch.setattr(engine, "_session", type(
        "S", (), {"get": staticmethod(_get)}))
    with caplog.at_level("DEBUG"):
        assert engine._lookup_code(system, code) is None
    assert "ConnectionError" in caplog.text and code not in caplog.text


def test_the_resolver_logs_no_code_and_no_traceback(ask, caplog):
    """MUTATION: log with exc_info -> red."""
    ask(RuntimeError(FREE_TEXT))
    with caplog.at_level("DEBUG"):
        assert resolver.resolve(ICD10, "L40.9") is None
    assert "terminology lookup failed" in caplog.text
    assert "Example" not in caplog.text and "L40.9" not in caplog.text
