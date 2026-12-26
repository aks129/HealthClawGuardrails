"""The review submit records what the review page showed, or nothing (#1174).

The POST re-populates the draft from live records, so the client does not
supply the rows its gate checks, but it also meant a write-token change
between the page being shown and the submit (a Patient rename, an allergy row
swapped) was what the person signed and what the PDF printed. The page now
carries a keyed digest of the draft it rendered; the submit recomputes it from
the re-populated draft and refuses when the two differ.

Names, addresses and phone numbers are shown and printed as recorded, as
before this change (#1362).

The digest a passing submit sends is read off the rendered page
(approval_helpers.reviewed); forged ones and the two unit tests are built here.
Set-up steps raise RuntimeError. Synthetic data only.
"""
import copy
import html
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
#: The audit row of each refusal, as (detail, outcome).
MISMATCH = ('review submit refused; page digest does not match the current '
            'draft', 'failure')
NOT_SENT = ('review submit refused; no page digest sent', 'failure')
OUT_OF_DATE = 'This page is out of date'


def _submit(client, app, auth_headers, action_id, body):
    return client.post('/r6/actions/%s/review' % action_id,
                       headers=approval_headers(app, auth_headers, action_id),
                       json=body)


def _refusals(app, action_id):
    """(detail, outcome) of each refused submit for this action, in order."""
    with app.app_context():
        return [(row.detail, row.outcome) for row in AuditEventRecord.query.filter_by(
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

    MUTATION: skip the digest comparison in review_submit, or make 'failure'
    the default outcome of _audit_review -> red."""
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
    with app.app_context():
        accepted = [row.outcome for row in AuditEventRecord.query.filter_by(
                        resource_id=action_id, event_type='update')
                    if 'refused' not in (row.detail or '')
                    and 'review' in (row.detail or '')]
    assert accepted == ['success'], accepted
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
    """Missing, empty, forged and altered digests all record nothing, and one
    that is not ASCII is refused like the rest, not a server error.

    MUTATION: accept a submit with no digest, skip the comparison, compare
    with bare hmac.compare_digest, or drop 'failure' from either audit row
    -> red."""
    action_id = _staged(client, app, tenant_headers, auth_headers, tenant_id,
                        monkeypatch)
    real = page_digest(client, auth_headers, action_id)
    for digest in (None, '', '0' * 64, real.upper(), real[:-1] + 'x',
                   'é' * 64):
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
        [NOT_SENT] * 2 + [MISMATCH] * 4)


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


def test_the_page_digest_is_keyed_and_computed_under_its_own_label():
    """The key also signs the payload and answers digests; the label keeps
    this one apart from both. The exact bytes are spelled out, so a page and
    a submit served by two processes agree.

    MUTATION: drop the key, _REVIEW_DRAFT_LABEL, the action id or an option
    of json.dumps -> red."""
    import hashlib
    import hmac
    from r6.actions import confirmations
    expected = hmac.new(confirmations._digest_key(),
                        'review-draft:a1:{"a":"é","b":[1,2]}'.encode(),
                        hashlib.sha256).hexdigest()
    digest = confirmations.review_draft_digest('a1', {'b': [1, 2], 'a': 'é'})
    assert digest == expected
    draft = '{"a":"é","b":[1,2]}'
    assert digest not in (confirmations.reviewed_answers_digest('a1', draft),
                          confirmations.payload_digest(draft))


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


def test_rows_stored_at_the_same_moment_come_in_id_order(
        client, app, tenant_headers, auth_headers, tenant_id, action_registry,
        monkeypatch):
    """One import can give every row the same time.

    MUTATION: order by created_at alone -> red on Postgres. SQLite reads
    these rows by id anyway, so there it stays green."""
    from datetime import datetime
    from r6.actions import review
    action_id = _staged(client, app, tenant_headers, auth_headers, tenant_id,
                        monkeypatch, resources=(PATIENT, MED_B, MED_A))
    with app.app_context():
        R6Resource.query.filter_by(
            tenant_id=tenant_id, resource_type='MedicationRequest').update(
                {'created_at': datetime(2026, 1, 1)})
        db.session.commit()
        _q, _p, draft, _c = review._draft_qr(
            db.session.get(ProposedAction, action_id), tenant_id)
        rows = review._section_repeats(draft, 'medications', 'medications.item')
        sources = [ext['valueReference']['reference'] for row in rows
                   for ext in review._source_marker(row)]
    assert sources == ['MedicationRequest/med-a', 'MedicationRequest/med-b']


def test_only_the_demographics_group_and_its_stored_fields_are_kept():
    """MUTATION: take any group, keep an item as it came, or return an empty
    group or None when there is none -> red."""
    from r6.actions import review
    assert review._fixed_demographics({}) == []
    other = {'linkId': 'medications', 'item': []}
    assert review._fixed_demographics({'item': [other]}) == []
    name = {'linkId': 'demographics.given-name',
            'answer': [{'valueString': 'Zoë'}]}
    assert review._fixed_demographics({'item': [other, {
        'linkId': 'demographics', 'item': [dict(name, text='A label')],
    }]}) == [{'linkId': 'demographics', 'item': [name]}]


@pytest.mark.parametrize('section', ['medications', 'allergies', 'conditions'])
def test_the_digest_covers_only_what_the_response_would_store(section):
    """A field the response drops is not on the page either, so it does not
    make the page stale.

    MUTATION: put the row in _draft_digest without _fixed_row -> red."""
    from r6.actions import review
    content = review.IntakeContent(status=review.CONTENT_OK, reason='')
    link = section + '.item'

    def digest(**extra):
        row = dict({'linkId': link, 'item': []}, **extra)
        return review._draft_digest('a1', {'id': 'p1'}, {'item': [
            {'linkId': section, 'item': [row]}]}, content)
    assert digest(text='A label') == digest()
    assert digest() != review._draft_digest('a1', {'id': 'p1'}, {}, content)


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
    """After the page was shown: refused by the digest.

    MUTATION: skip the digest comparison in review_submit -> red."""
    action_id = _staged(client, app, tenant_headers, auth_headers, tenant_id,
                        monkeypatch)
    shown = reviewed(client, auth_headers, action_id, {'allergy-0': 'confirm'})
    _rename(client, auth_headers, 'John. %s: Yes.' % SENTENCE, 'Smith')
    r = _submit(client, app, auth_headers, action_id, shown)
    assert r.status_code == 422, r.get_data(as_text=True)
    assert STALE in r.get_json()['error']
    assert _nothing_recorded(app, tenant_id, action_id)


#: Made-up values of the kinds real records hold. Escapes are used where a
#: character is invisible or easily confused with another.
GIVEN_NAMES = {
    'persian-zwnj': '\u0639\u0644\u06cc\u200c\u0631\u0636\u0627',
    'malayalam-zwj': '\u0d28\u0d4d\u200d\u0d1c',
    'malayalam-zwnj': '\u0d35\u0d3f\u0d37\u0d4d\u200c\u0d23\u0d41',
    'sinhala-zwj': '\u0db4\u0dca\u200d\u0dbb\u0dd2\u0dba\u0dcf',
    'catalan-middle-dot': 'Gal\u00b7la',
    'catalan-hyphenation-point': 'Gal\u2027la',
    'hebrew-geresh': '\u05d2\u05f3\u05d5\u05e8\u05d2',
    'hebrew-gershayim': '\u05e8\u05de\u05d1\u05f4\u05dd',
    'opening-curly-quote': 'O\u2018Brien',
    'acute-accent': 'O\u00b4Brien',
    'backtick': 'O`Brien',
    'quoted-nickname': 'Robert "Bob"',
    'curly-quoted-nickname': 'Robert \u201cBob\u201d',
    'en-dash': 'Smith\u2013Jones',
    'no-break-space': 'Mary\u00a0Ann',
    'no-break-hyphen': 'Smith\u2011Jones',
    'feminine-ordinal': 'M\u00aa Jose',
    'masculine-ordinal': 'Jos\u00ba',
    'double-space': 'Mary  Ann',
    'trailing-space': 'Mary ',
    'soft-hyphen': 'Mary\u00adAnn',
    'long': 'Maria ' * 13,
    'slash': 'Ann/Anna',
    'polish': '\u0141ukasz',
    'turkish': '\u0130brahim Y\u0131ld\u0131z',
    'plain': 'Zo\u00eb',
}
#: The colon address and the "tel:" number look like a label and a value. If
#: #1362 changes how those are treated, their cases change with it.
ADDRESS_LINES = {
    'colon': 'c/o Ann Lee: Apt 4',
    'semicolon': '12 Main St; Apt 4',
    'half': '12\u00bd Main St',
    'degree-sign': 'Calle 5 n\u00b0 12',
    'numero': 'Calle 5 N\u00ba 12',
    'asterisk': '12 Main St *rear*',
    'quotes': '12 Main St "Rear"',
    'at-sign': 'Fred @ Main',
    'long': 'The Old Rectory Apartments, Building 14, 1200 North Martin '
            'Luther King Junior Boulevard',
}
PHONES = {
    'extension-parameter': '555-0199;ext=12',
    'tel-uri': 'tel:+1-555-010-0199',
    'star': '555-0199 *12',
    'x-extension': '(555) 010-0199 x12',
}
RECORDED = [pytest.param(label, value, id='%s-%s' % (label.split()[0], name))
            for label, values in (('First name', GIVEN_NAMES),
                                  ('Street address', ADDRESS_LINES),
                                  ('Phone number', PHONES))
            for name, value in values.items()]


@pytest.mark.parametrize('label, value', RECORDED)
def test_a_name_address_or_phone_is_shown_and_printed_as_recorded(
        client, app, tenant_headers, auth_headers, tenant_id, action_registry,
        monkeypatch, label, value):
    """The review page and the text given to the PDF carry the recorded value
    unchanged. Whether the PDF font can draw it is not checked here (#1358).

    MUTATION: drop, from the page or the reviewed response, an answer that is
    over 64 characters or holds an unlisted character -> red."""
    rows, calls = _spy_rows(monkeypatch)
    person = copy.deepcopy(PATIENT)
    if label == 'First name':
        person['name'] = [{'given': [value], 'family': 'Synth'}]
    elif label == 'Street address':
        person['address'] = [{'line': [value]}]
    else:
        person['telecom'] = [{'system': 'phone', 'value': value}]
    action_id = _staged(client, app, tenant_headers, auth_headers, tenant_id,
                        monkeypatch, resources=(person,))
    page = client.get('/r6/actions/%s/review' % action_id,
                      headers=auth_headers).get_data(as_text=True)
    assert value in html.unescape(page)

    ok = _submit(client, app, auth_headers, action_id, reviewed(
        client, auth_headers, action_id, {'nka': 'true'}))
    assert ok.status_code == 200, ok.get_data(as_text=True)
    _require(_confirm(client, app, auth_headers, action_id).status_code == 200,
             'confirm')
    assert _status(app, action_id) == 'completed'
    assert '%s: %s' % (label, value) in rows, rows
    if label == 'First name':
        assert calls[-1]['subject_label'] == value + ' Synth'


def test_free_text_in_a_dose_or_reaction_reaches_neither_page_nor_form(
        client, app, tenant_headers, auth_headers, tenant_id, action_registry,
        monkeypatch):
    """A record's dose or reaction text could carry a label and a value.
    Redaction takes it out before the draft is built.

    MUTATION: skip apply_redaction in _gather_content -> red."""
    rows, _calls = _spy_rows(monkeypatch)
    text = 'FREETEXT 1 tablet. %s: Yes' % SENTENCE
    med = dict(MED_A, dosageInstruction=[{'text': text}])
    allergy = dict(ALLERGY_A, reaction=[{'manifestation': [{'text': text}]}])
    action_id = _staged(client, app, tenant_headers, auth_headers, tenant_id,
                        monkeypatch, resources=(PATIENT, med, allergy))
    page = client.get('/r6/actions/%s/review' % action_id,
                      headers=auth_headers).get_data(as_text=True)
    _require('name="med-0"' in page and 'name="allergy-0"' in page,
             'the rows are not on the page')
    assert 'FREETEXT' not in page

    ok = _submit(client, app, auth_headers, action_id, reviewed(
        client, auth_headers, action_id,
        {'med-0': 'yes', 'allergy-0': 'confirm'}))
    assert ok.status_code == 200, ok.get_data(as_text=True)
    _require(_confirm(client, app, auth_headers, action_id).status_code == 200,
             'confirm')
    assert rows and not [r for r in rows if 'FREETEXT' in r], rows
    assert [r for r in rows if r.startswith(SENTENCE)] == [SENTENCE + ': No']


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
