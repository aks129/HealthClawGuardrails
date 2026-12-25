"""The review submit records what the review page showed, or nothing (#1174).

The POST re-populates the draft from live records, so the client does not
supply the rows its gate checks, but it also meant a write-token change between the page
being shown and the submit (a Patient rename, an allergy row swapped) was
what the person signed and what the PDF printed. The page now carries a
keyed digest of the draft it rendered; the submit recomputes it from the
re-populated draft and refuses when the two differ.

Demographic answers are also bounded in length and characters, on the page,
in the stored response and at execution. The bound refuses colons, and colon
look-alikes that are punctuation, modifier letters or the listed signs. It
does not check letters for shape, and a sentence with no colon that fits the
length is accepted. Accepted does not mean the PDF font has the letters
(#1358).

The digest a passing submit sends is read off the rendered page
(approval_helpers.reviewed); forged ones and the two unit tests are built here.
Set-up steps raise RuntimeError. Synthetic data only.
"""
import copy
import json

import pytest

from models import db
from r6.actions.confirmations import ActionConfirmation
from r6.actions.models import ProposedAction
from r6.models import AuditEventRecord, R6Resource
from tests.actions.test_form_fill_builtin_questionnaire import (
    _confirm, _require, _spy_rows, _status)
from tests.actions.test_review_flow import (ALLERGY_A, CONDITION_A, MED_A,
                                            MED_B, PATIENT, _seed,
                                            _staged_form_fill)
from tests.approval_helpers import approval_headers, page_digest, reviewed

SENTENCE = 'No known allergies (patient confirmed)'
STALE = 'no longer matches your records'
MISMATCH = 'review submit refused; page digest does not match the current draft'
OUT_OF_DATE = 'This page is out of date'


@pytest.mark.parametrize('value', [
    'Zoë', 'Zoë', "O'Brien-Núñez",
    'Иван',                    # Cyrillic
    'देवी',                    # Devanagari, vowel signs
    'दुःख',                    # Devanagari, visarga
    'محمد',                    # Arabic
    '김민준', 'Đặng',        # Hangul, Vietnamese
    '+1 (555) 010-0199', '12 Main St, Apt 4/B',
    # R3-2: names written with an allowed modifier letter or U+2019.
    'Kaʻahumanu', 'ジョー', '佐々木',
    'O’Brien', 'เด็กๆ',
    # Burmese and Khmer names that end in a two-dot sign.
    '\u1021\u1031\u1038', '\u179f\u17d2\u179a\u17b8\u1796\u17c5\u17c7',
    # A limit of the bound: a sentence with no colon is accepted.
    SENTENCE,
])
def test_real_names_and_numbers_are_accepted(value):
    """MUTATION: refuse every modifier letter in printable_answer -> red."""
    from r6.actions.rails.form_fill import printable_answer
    assert printable_answer(value), value


@pytest.mark.parametrize('value', [
    'Johnː Yes',     # MODIFIER LETTER TRIANGULAR COLON (Lm)
    'John ः Yes',    # DEVANAGARI SIGN VISARGA, on no letter
    'Johnः Yes',     # the same, on a Latin letter
    'Joःhn',         # inside a Latin word, where only the script tells
    'Jo\u0940hn',     # DEVANAGARI VOWEL SIGN II on a Latin letter
    'John: Yes', 'John： Yes', 'John∶ Yes', 'John‎',
    'John‮', 'John\nYes', '́John', 'x' * 65, '',
    # R3-2: other look-alike colons, and a same-script visarga where it
    # would act as a colon (end of value, before a space).
    'Johnˑ Yes', 'John꞉ Yes',
    'दुः Yes', 'दुः',
    'சஃ Yes',
])
def test_listed_colon_lookalikes_and_controls_are_not_accepted(value):
    """R2-2. MUTATION: accept any alnum or mark again -> red on the first
    three."""
    from r6.actions.rails.form_fill import printable_answer
    assert not printable_answer(value), value


def test_a_letter_drawn_like_a_colon_is_accepted():
    """A known limit, pinned: letters are not checked for shape. We
    understand U+11A2, a Korean vowel letter, to be drawn as two dots.

    MUTATION: refuse that letter in printable_answer -> red."""
    from r6.actions.rails.form_fill import printable_answer
    assert printable_answer(SENTENCE + '\u11a2 Yes')


def _colon_like_signs():
    import unicodedata
    named = [chr(c) for c in range(0x110000)
             if 'VISARGA' in unicodedata.name(chr(c), '')]
    _require(len(named) > 30, 'the Unicode names were not read')
    # And a list by hand, so the test does not only repeat the code's rule.
    return named + ['\u0903', '\u0983', '\u0c03', '\u0d83', '\u0f7f', '\u1038',
                    '\u17c7', '\u17c8', '\u1b04', '\u1b82', '\ua983', '\uaa4d']


def test_a_listed_sign_before_another_script_is_not_accepted():
    """Each sign named VISARGA or listed by hand, after a letter of its own
    script, where the next thing is a value in another. MUTATION: list the signs by hand -> red."""
    import unicodedata
    from r6.actions.rails.form_fill import printable_answer
    letters = {}
    for c in range(0x110000):
        if unicodedata.category(chr(c)) == 'Lo':
            letters.setdefault(unicodedata.name(chr(c), '').split(' ')[0],
                               chr(c))
    accepted, plain = [], 0
    for sign in _colon_like_signs():
        letter = letters.get(unicodedata.name(sign).split(' ')[0], '')
        plain += bool(letter) and printable_answer(letter)
        accepted += ['U+%04X %r' % (ord(sign), after)
                     for after in (' Yes', '(Yes)', ',Yes', 'Yes', ' 1',
                                   '\u0301 Yes')
                     if printable_answer(letter + sign + after)]
    # The letters alone pass, so it is the sign that is refused.
    assert plain > 25, plain
    assert accepted == []


def _submit(client, app, auth_headers, action_id, body):
    return client.post('/r6/actions/%s/review' % action_id,
                       headers=approval_headers(app, auth_headers, action_id),
                       json=body)


def _refusals(app, action_id):
    """The audit details of refused submits for this action, in order."""
    with app.app_context():
        return [row.detail for row in AuditEventRecord.query.filter_by(
                    resource_id=action_id).order_by(AuditEventRecord.recorded)
                if 'refused' in (row.detail or '')]


def _nothing_recorded(app, tenant_id, action_id):
    with app.app_context():
        return (ActionConfirmation.query.filter_by(
                    action_id=action_id).count() == 0
                and R6Resource.query.filter_by(
                    tenant_id=tenant_id,
                    resource_type='QuestionnaireResponse').count() == 0)


def _rename(client, auth_headers, given, family):
    renamed = copy.deepcopy(PATIENT)
    renamed['name'] = [{'given': [given], 'family': family}]
    put = client.put('/r6/fhir/Patient/%s' % PATIENT['id'],
                     headers=auth_headers, json=renamed)
    _require(put.status_code == 200, 'Patient PUT %s' % put.status_code)


def _staged(client, app, tenant_headers, auth_headers, tenant_id,
            monkeypatch, resources=(PATIENT, ALLERGY_A)):
    monkeypatch.setenv('PUBLIC_BASE_URL', 'https://example.test')
    _seed(app, tenant_id, list(resources))
    return _staged_form_fill(client, tenant_headers, auth_headers)


def test_title_is_the_name_the_review_page_showed(
        client, app, tenant_headers, auth_headers, tenant_id, action_registry,
        monkeypatch):
    """F1: a rename after the page was shown is refused, nothing is recorded,
    and the person's reload-then-submit is what gets signed.

    MUTATION: skip the digest comparison in review_submit -> red."""
    _rows, calls = _spy_rows(monkeypatch)
    action_id = _staged(client, app, tenant_headers, auth_headers, tenant_id,
                        monkeypatch)
    shown = reviewed(client, auth_headers, action_id, {'allergy-0': 'confirm'})
    _rename(client, auth_headers, 'Synthetic', 'Impostor')

    stale = _submit(client, app, auth_headers, action_id, shown)
    assert stale.status_code == 422, stale.get_data(as_text=True)
    assert STALE in stale.get_json()['error']
    assert _nothing_recorded(app, tenant_id, action_id)
    assert _refusals(app, action_id) == [MISMATCH]

    fresh = reviewed(client, auth_headers, action_id, {'allergy-0': 'confirm'})
    ok = _submit(client, app, auth_headers, action_id, fresh)
    assert ok.status_code == 200, ok.get_data(as_text=True)
    _require(_confirm(client, app, auth_headers, action_id).status_code == 200,
             'confirm')
    assert calls[-1]['subject_label'] == 'Synthetic Impostor'


def test_the_confirmed_allergy_row_is_the_row_the_page_showed(
        client, app, tenant_headers, auth_headers, tenant_id, action_registry,
        monkeypatch):
    """F1b: an allergy swapped after the page was shown, here through the
    #214 header the agent can send itself, is refused.

    MUTATION: leave the allergies out of _draft_digest -> red."""
    action_id = _staged(client, app, tenant_headers, auth_headers, tenant_id,
                        monkeypatch)
    shown = reviewed(client, auth_headers, action_id, {'allergy-0': 'confirm'})
    swapped = copy.deepcopy(ALLERGY_A)
    swapped['code'] = {'coding': [{
        'system': 'http://www.nlm.nih.gov/research/umls/rxnorm',
        'code': '2670'}]}
    swapped['clinicalStatus'] = {'coding': [{
        'system': 'http://terminology.hl7.org/CodeSystem/'
                  'allergyintolerance-clinical', 'code': 'active'}]}
    swapped['verificationStatus'] = {'coding': [{
        'system': 'http://terminology.hl7.org/CodeSystem/'
                  'allergyintolerance-verification', 'code': 'confirmed'}]}
    put = client.put('/r6/fhir/AllergyIntolerance/%s' % ALLERGY_A['id'],
                     headers=dict(auth_headers, **{'X-Human-Confirmed': 'true'}),
                     json=swapped)
    _require(put.status_code == 200, 'allergy PUT %s' % put.status_code)

    r = _submit(client, app, auth_headers, action_id, shown)
    assert r.status_code == 422, r.get_data(as_text=True)
    assert STALE in r.get_json()['error']
    assert _nothing_recorded(app, tenant_id, action_id)


def test_a_submit_without_the_pages_digest_is_refused(
        client, app, tenant_headers, auth_headers, tenant_id, action_registry,
        monkeypatch):
    """Missing, empty, forged and altered digests all record nothing.

    MUTATION: accept a submit with no digest, or skip the comparison
    -> red."""
    action_id = _staged(client, app, tenant_headers, auth_headers, tenant_id,
                        monkeypatch)
    real = page_digest(client, auth_headers, action_id)
    for digest in (None, '', '0' * 64, real.upper(), real[:-1] + 'x'):
        body = {'allergy-0': 'confirm'}
        if digest is not None:
            body['draft_digest'] = digest
        r = _submit(client, app, auth_headers, action_id, body)
        assert r.status_code == 422, (digest, r.get_data(as_text=True))
        # With no digest nothing was compared, so the refusal does not say
        # the page stopped matching.
        assert (STALE if digest else OUT_OF_DATE) in r.get_json()['error']
    assert _nothing_recorded(app, tenant_id, action_id)
    assert _refusals(app, action_id) == (
        ['review submit refused; no page digest sent'] * 2
        + [MISMATCH] * 3)


def test_a_page_open_during_the_upgrade_is_refused_then_works_after_a_reload(
        client, app, tenant_headers, auth_headers, tenant_id, action_registry,
        monkeypatch):
    """A page opened before pages carried a digest posts its answers without
    one. Nothing is recorded, the request still waits, and the reloaded page
    can be approved.

    MUTATION: accept a submit with no digest -> red."""
    action_id = _staged(client, app, tenant_headers, auth_headers, tenant_id,
                        monkeypatch)
    old_page = _submit(client, app, auth_headers, action_id,
                       {'allergy-0': 'confirm'})
    assert old_page.status_code == 422, old_page.get_data(as_text=True)
    assert old_page.get_json()['error'] == (
        'This page is out of date, so nothing was recorded. '
        'Reload the page and review it again.')
    assert _nothing_recorded(app, tenant_id, action_id)
    assert _status(app, action_id) == 'awaiting_confirmation'

    reloaded = _submit(client, app, auth_headers, action_id, reviewed(
        client, auth_headers, action_id, {'allergy-0': 'confirm'}))
    assert reloaded.status_code == 200, reloaded.get_data(as_text=True)


@pytest.mark.parametrize('arrived', [ALLERGY_A, MED_A],
                         ids=['allergy', 'medicine'])
def test_a_row_that_arrives_after_the_page_asks_for_a_reload(
        client, app, tenant_headers, auth_headers, tenant_id, action_registry,
        monkeypatch, arrived):
    """The new row is not on the person's screen, so telling them it was not
    acted on left them with nothing to do.

    MUTATION: check the rows before the digest again -> red."""
    action_id = _staged(client, app, tenant_headers, auth_headers, tenant_id,
                        monkeypatch, resources=(PATIENT,))
    shown = reviewed(client, auth_headers, action_id, {'nka': 'true'})
    _seed(app, tenant_id, [arrived])

    r = _submit(client, app, auth_headers, action_id, shown)
    assert r.status_code == 422, r.get_data(as_text=True)
    assert STALE in r.get_json()['error']
    assert 'Reload the page' in r.get_json()['error']
    assert _nothing_recorded(app, tenant_id, action_id)


@pytest.mark.parametrize('shown_record, code', [
    (MED_A, MED_B['medicationCodeableConcept']),
    (CONDITION_A, {'coding': [{'system': 'http://snomed.info/sct',
                               'code': '38341003'}]}),
], ids=['medicine', 'condition'])
def test_a_row_changed_after_the_page_is_refused(
        client, app, tenant_headers, auth_headers, tenant_id, action_registry,
        monkeypatch, shown_record, code):
    """The same number of rows, one of them now something else: every
    answer still lines up, so only the digest can tell.

    MUTATION: leave that section out of _draft_digest -> red."""
    action_id = _staged(client, app, tenant_headers, auth_headers, tenant_id,
                        monkeypatch, resources=(PATIENT, shown_record))
    shown = reviewed(client, auth_headers, action_id, {
        'nka': 'true', 'med-0': 'yes', 'condition-0': 'confirm'})
    field = ('medicationCodeableConcept'
             if shown_record is MED_A else 'code')
    with app.app_context():
        row = R6Resource.query.filter_by(
            tenant_id=tenant_id, id=shown_record['id']).one()
        row.update_resource(json.dumps(dict(shown_record, **{field: code})))
        db.session.commit()

    r = _submit(client, app, auth_headers, action_id, shown)
    assert r.status_code == 422, r.get_data(as_text=True)
    assert STALE in r.get_json()['error']
    assert _nothing_recorded(app, tenant_id, action_id)


def test_a_record_that_becomes_readable_after_the_page_is_refused(
        client, app, tenant_headers, auth_headers, tenant_id, action_registry,
        monkeypatch):
    """The page said the record could not be read, because an allergy on file
    names a patient we do not hold. That allergy then goes: the patient, the
    answers and the rows are the same, and only that notice differs.

    MUTATION: leave the record state out of _draft_digest -> red."""
    stray = dict(ALLERGY_A, patient={'reference': 'Patient/not-on-file'})
    action_id = _staged(client, app, tenant_headers, auth_headers, tenant_id,
                        monkeypatch, resources=(PATIENT, stray))
    page = client.get('/r6/actions/%s/review' % action_id,
                      headers=auth_headers).get_data(as_text=True)
    _require('could not read' in page, 'the page shows no unreadable notice')
    shown = reviewed(client, auth_headers, action_id, {'nka': 'true'})
    with app.app_context():
        R6Resource.query.filter_by(
            tenant_id=tenant_id, id=stray['id']).one().is_deleted = True
        db.session.commit()

    r = _submit(client, app, auth_headers, action_id, shown)
    assert r.status_code == 422, r.get_data(as_text=True)
    assert STALE in r.get_json()['error']
    assert _nothing_recorded(app, tenant_id, action_id)


def test_the_page_digest_is_computed_under_its_own_label():
    """One key signs three digests; the label keeps this one apart.

    MUTATION: drop _REVIEW_DRAFT_LABEL -> red."""
    import hashlib
    import hmac
    from r6.actions import confirmations
    bare = hmac.new(confirmations._digest_key(), b'a1:{}',
                    hashlib.sha256).hexdigest()
    assert confirmations.review_draft_digest('a1', {}) != bare
    assert confirmations.review_draft_digest(
        'a1', {}) != confirmations.reviewed_answers_digest('a1', '{}')


def test_the_rows_come_in_the_order_they_were_first_stored(
        client, app, tenant_headers, auth_headers, tenant_id, action_registry,
        monkeypatch):
    """#1354: not in whatever order the database returns them. The row
    stored second here is given the earlier time.

    MUTATION: drop the order_by in _gather_content -> red."""
    from datetime import datetime, timedelta
    from r6.actions import review
    action_id = _staged(client, app, tenant_headers, auth_headers, tenant_id,
                        monkeypatch, resources=(PATIENT, MED_A, MED_B))
    first = datetime(2026, 1, 1)
    with app.app_context():
        for i, med in enumerate((MED_B, MED_A)):
            R6Resource.query.filter_by(tenant_id=tenant_id, id=med['id']).one(
                ).created_at = first + timedelta(minutes=i)
        db.session.commit()
        _q, _p, draft, _c = review._draft_qr(
            db.session.get(ProposedAction, action_id), tenant_id)
        rows = review._section_repeats(draft, 'medications', 'medications.item')
        sources = [ext['valueReference']['reference'] for row in rows
                   for ext in review._source_marker(row)]
    assert sources == ['MedicationRequest/med-b', 'MedicationRequest/med-a']


def test_a_rewrite_that_changes_nothing_shown_is_not_a_stale_page(
        client, app, tenant_headers, auth_headers, tenant_id, action_registry,
        monkeypatch):
    """A re-import rewrites a row with the same content while the page is
    open: nothing shown changed, so the submit stands. This does not pin the
    row order (without it, a small Postgres table still passed here); the
    test above does, on both databases.

    MUTATION: put anything a rewrite moves, such as the row's version, in
    _draft_digest -> red."""
    action_id = _staged(client, app, tenant_headers, auth_headers, tenant_id,
                        monkeypatch, resources=(PATIENT, MED_A, MED_B))
    shown = reviewed(client, auth_headers, action_id,
                     {'med-0': 'yes', 'med-1': 'yes', 'nka': 'true'})
    with app.app_context():
        row = R6Resource.query.filter_by(
            tenant_id=tenant_id, id=MED_A['id']).one()
        row.update_resource(row.resource_json)
        db.session.commit()
    r = _submit(client, app, auth_headers, action_id, shown)
    assert r.status_code == 200, r.get_data(as_text=True)


def test_the_digest_says_whose_record_it_is():
    """Two people with nothing on file draw the same empty page.

    MUTATION: leave the Patient id out of _draft_digest -> red."""
    from r6.actions import review
    empty = review.IntakeContent(status=review.CONTENT_OK, reason='')
    first, second, nobody = (review._draft_digest('a1', who, {}, empty)
                             for who in ({'id': 'p1'}, {'id': 'p2'}, None))
    assert len({first, second, nobody}) == 3


def test_a_digest_from_another_actions_page_is_refused(
        client, app, tenant_headers, auth_headers, tenant_id, action_registry,
        monkeypatch):
    """Same records, two forms: the digest names the form it was shown for.

    MUTATION: leave the action id out of review_draft_digest -> red."""
    first = _staged(client, app, tenant_headers, auth_headers, tenant_id,
                    monkeypatch)
    second = _staged_form_fill(client, tenant_headers, auth_headers)
    _require(first != second, 'one action staged twice')
    r = _submit(client, app, auth_headers, second, {
        'allergy-0': 'confirm',
        'draft_digest': page_digest(client, auth_headers, first)})
    assert r.status_code == 422, r.get_data(as_text=True)
    assert STALE in r.get_json()['error']
    assert _nothing_recorded(app, tenant_id, second)


@pytest.mark.parametrize('answers, message', [
    ({'allergy-0': 'confirm'}, 'Medication row 1 was not acted on'),
    ({'med-0': 'yes'}, 'Allergy row 1 was not acted on'),
    ({'med-0': 'yes', 'allergy-0': 'remove'},
     'You must confirm at least one allergy'),
])
def test_an_unanswered_row_on_a_current_page_is_still_named(
        client, app, tenant_headers, auth_headers, tenant_id, action_registry,
        monkeypatch, answers, message):
    """Nothing changed, so the refusal says what is missing, not reload.

    MUTATION: skip the check on unanswered medicine rows -> red."""
    action_id = _staged(client, app, tenant_headers, auth_headers, tenant_id,
                        monkeypatch, resources=(PATIENT, MED_A, ALLERGY_A))
    r = _submit(client, app, auth_headers, action_id, reviewed(
        client, auth_headers, action_id, answers))
    assert r.status_code == 422, r.get_data(as_text=True)
    assert message in r.get_json()['error']
    assert STALE not in r.get_json()['error']
    assert _nothing_recorded(app, tenant_id, action_id)


def test_a_post_view_rename_to_a_label_and_value_is_refused(
        client, app, tenant_headers, auth_headers, tenant_id, action_registry,
        monkeypatch):
    """F1c, after the page was shown: refused by the digest.

    MUTATION: skip the digest comparison in review_submit -> red."""
    action_id = _staged(client, app, tenant_headers, auth_headers, tenant_id,
                        monkeypatch)
    shown = reviewed(client, auth_headers, action_id, {'allergy-0': 'confirm'})
    _rename(client, auth_headers, 'John. %s: Yes.' % SENTENCE, 'Smith')
    r = _submit(client, app, auth_headers, action_id, shown)
    assert r.status_code == 422, r.get_data(as_text=True)
    assert STALE in r.get_json()['error']
    assert _nothing_recorded(app, tenant_id, action_id)


def test_a_name_with_an_ascii_colon_is_not_shown_stored_or_in_the_title(
        client, app, tenant_headers, auth_headers, tenant_id, action_registry,
        monkeypatch):
    """F1c, planted before the page was shown: the bound keeps it off the
    page, out of the reviewed response and out of the title.

    MUTATION: make printable_answer accept everything -> red."""
    rows, calls = _spy_rows(monkeypatch)
    planted = copy.deepcopy(PATIENT)
    planted['name'] = [{'given': ['John. %s: Yes.' % SENTENCE],
                        'family': 'Smith'}]
    action_id = _staged(client, app, tenant_headers, auth_headers, tenant_id,
                        monkeypatch, resources=(planted, ALLERGY_A))
    page = client.get('/r6/actions/%s/review' % action_id,
                      headers=auth_headers).get_data(as_text=True)
    assert SENTENCE not in page and 'Smith' in page

    ok = _submit(client, app, auth_headers, action_id, reviewed(
        client, auth_headers, action_id, {'allergy-0': 'confirm'}))
    assert ok.status_code == 200, ok.get_data(as_text=True)
    with app.app_context():
        stored = R6Resource.query.filter_by(
            id=ok.get_json()['reviewed_qr_id']).first().resource_json
    assert 'patient confirmed' not in stored
    _require(_confirm(client, app, auth_headers, action_id).status_code == 200,
             'confirm')
    assert calls[-1]['subject_label'] == 'Smith'
    assert not [r for r in rows if SENTENCE in r and not r.startswith(
        SENTENCE)], rows


def test_real_names_and_phone_numbers_pass_the_bound(
        client, app, tenant_headers, auth_headers, tenant_id, action_registry,
        monkeypatch):
    """MUTATION: refuse digits in printable_answer -> red."""
    _rows, calls = _spy_rows(monkeypatch)
    person = copy.deepcopy(PATIENT)
    person['name'] = [{'given': ['Zoë'], 'family': "O'Brien-Núñez"}]
    person['telecom'] = [{'system': 'phone', 'value': '+1 (555) 010-0199'}]
    action_id = _staged(client, app, tenant_headers, auth_headers, tenant_id,
                        monkeypatch, resources=(person, ALLERGY_A))
    page = client.get('/r6/actions/%s/review' % action_id,
                      headers=auth_headers).get_data(as_text=True)
    _require(_submit(client, app, auth_headers, action_id, reviewed(
        client, auth_headers, action_id, {'allergy-0': 'confirm'}))
        .status_code == 200, 'review')
    _require(_confirm(client, app, auth_headers, action_id).status_code == 200,
             'confirm')
    assert 'O&#39;Brien-Núñez' in page or "O'Brien-Núñez" in page
    assert '+1 (555) 010-0199' in page
    assert calls[-1]['subject_label'] == "Zoë O'Brien-Núñez"


def test_a_response_reviewed_before_the_bound_is_refused_at_execution(
        client, app, tenant_headers, auth_headers, tenant_id, action_registry,
        monkeypatch):
    """The F5 shape for the bound: a response stored before it, under a
    digest that matches, is never rendered.

    MUTATION: drop the bound check from execute() -> red."""
    from r6.actions import review
    rows, _calls = _spy_rows(monkeypatch)
    action_id = _staged(client, app, tenant_headers, auth_headers, tenant_id,
                        monkeypatch)
    real_build = review._build_reviewed_qr

    def old_build(*a, **kw):
        qr = real_build(*a, **kw)
        for item in qr['item'][0]['item']:
            if item['linkId'] == 'demographics.given-name':
                item['answer'] = [{'valueString': '%s: Yes.' % SENTENCE}]
        return qr
    monkeypatch.setattr(review, '_build_reviewed_qr', old_build)
    _require(_submit(client, app, auth_headers, action_id, reviewed(
        client, auth_headers, action_id, {'allergy-0': 'confirm'}))
        .status_code == 200, 'review')
    monkeypatch.setattr(review, '_build_reviewed_qr', real_build)
    _require(_confirm(client, app, auth_headers, action_id).status_code == 200,
             'confirm')
    assert _status(app, action_id) == 'needs_review'
    assert not rows, rows


def test_the_digest_rides_in_no_payload(
        client, app, tenant_headers, auth_headers, tenant_id, action_registry,
        monkeypatch):
    """It is a check on the submit, not a record: nothing new is sealed.

    MUTATION: write the digest into the payload -> red."""
    action_id = _staged(client, app, tenant_headers, auth_headers, tenant_id,
                        monkeypatch)
    _require(_submit(client, app, auth_headers, action_id, reviewed(
        client, auth_headers, action_id, {'allergy-0': 'confirm'}))
        .status_code == 200, 'review')
    with app.app_context():
        payload = json.loads(
            db.session.get(ProposedAction, action_id).payload_json)
    assert 'draft_digest' not in payload
