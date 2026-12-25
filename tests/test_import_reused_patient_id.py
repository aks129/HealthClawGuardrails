"""An import whose Patient would replace another person's Patient under the same
id is refused whole (#1321).

Not covered, as r6/reused_patient_id.py says: an import that carries no Patient,
identical thin details, two people on one channel with one full birth date, and
a clash that arises while a seed bundle is being stored (#1330).
A portal import that meets the clash only while storing, because another import
stored the Patient in the meantime, keeps what it had committed and says so.

Rows are keyed by (tenant, type, id). A Patient id is only unique inside the
system that issued it, so two sources can each hold a Patient "1". The second
import used to overwrite the first person's Patient and leave both people's
records pointing at it. All people here are made up.
"""
import json
import logging
import shutil

import pytest

from models import db
from r6.fasten import ingester
from r6.fasten.models import FastenJob
from r6.models import AuditEventRecord, ContextEnvelope, R6Resource
from r6.reused_patient_id import (REFUSED_CODE, REFUSED_MESSAGE,
                                  STOPPED_PARTWAY_MESSAGE, ReusedPatientId,
                                  same_person_refresh)

SECRET = 'reused-id-secret'
PID = '1'

ANN = {'resourceType': 'Patient', 'id': PID, 'birthDate': '1950-03-04',
       'gender': 'female', 'name': [{'family': 'Testa', 'given': ['Ann']}],
       'address': [{'city': 'Oldtown'}]}
BEN = {'resourceType': 'Patient', 'id': PID, 'birthDate': '1988-11-12',
       'gender': 'male', 'name': [{'family': 'Sample', 'given': ['Ben']}]}


def reading(rid, value=120):
    return {'resourceType': 'Observation', 'id': rid, 'status': 'final',
            'code': {'coding': [{'system': 'http://loinc.org',
                                 'code': '8480-6'}]},
            'subject': {'reference': f'Patient/{PID}'},
            'valueQuantity': {'value': value}}


def rows(tenant):
    db.session.expire_all()
    return {(r.resource_type, r.id): json.loads(r.resource_json)
            for r in R6Resource.query.filter_by(tenant_id=tenant)}


def audits(tenant):
    return AuditEventRecord.query.filter_by(tenant_id=tenant).all()


def store(tenant, *resources, source=None):
    """Rows already on file, with the channel recorded or (None) unknown."""
    for resource in resources:
        db.session.add(R6Resource(
            resource_type=resource['resourceType'], resource_id=resource['id'],
            resource_json=json.dumps(resource), tenant_id=tenant,
            source=source))
    db.session.commit()


# --- One way in per source. Each returns True when the import was refused. ---

def by_file(client, tenant, resources, monkeypatch):
    monkeypatch.setenv('INTERNAL_TOKEN_MINT_SECRET', SECRET)
    r = client.post('/r6/fhir/internal/ingest-bundle',
                    json={'bundle': {'resourceType': 'Bundle',
                                     'type': 'collection',
                                     'entry': [{'resource': x}
                                               for x in resources]}},
                    headers={'X-Tenant-Id': tenant,
                             'X-Internal-Secret': SECRET})
    if r.status_code == 200:
        return False
    assert r.status_code == 409
    assert r.get_json() == {'error': REFUSED_CODE, 'message': REFUSED_MESSAGE}
    return True


class _Now:
    """The connected-app import, run in the request instead of a thread."""
    def __init__(self, target, args, daemon):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)


def by_connected_app(client, tenant, resources, monkeypatch):
    monkeypatch.setenv('SHC_WEBHOOK_SECRET', SECRET)
    monkeypatch.setattr('r6.shc.routes.threading.Thread', _Now)
    r = client.post('/shc/ingest',
                    json={'resourceType': 'Bundle', 'type': 'transaction',
                          'entry': [{'resource': x} for x in resources]},
                    headers={'X-Tenant-Id': tenant,
                             'Authorization': f'Bearer {SECRET}'})
    if r.status_code == 200:
        return False
    assert r.status_code == 409, r.get_data(as_text=True)
    assert r.get_json() == {'error': REFUSED_CODE, 'message': REFUSED_MESSAGE}
    return True


class _Export:
    def __init__(self, resources):
        self.lines = [json.dumps(x) for x in resources]

    def __enter__(self):
        return self

    def __exit__(self, *_exc):
        return False

    def raise_for_status(self):
        pass

    def iter_lines(self):
        return iter(self.lines)


def by_portal(client, tenant, resources, monkeypatch, task='job-1'):
    monkeypatch.setattr(ingester.httpx, 'stream',
                        lambda *a, **k: _Export(resources))
    job = FastenJob(task_id=f'{tenant}-{task}-{len(rows(tenant))}',
                    org_connection_id=f'conn-{task}', tenant_id=tenant,
                    status='pending')
    db.session.add(job)
    db.session.commit()
    job_id = job.id
    ingester.stream_ingest(client.application, job_id,
                           ['https://example.test/export'], tenant)
    db.session.expire_all()
    job = db.session.get(FastenJob, job_id)
    if job.status == 'complete':
        return False
    assert (job.status, job.failure_reason) == ('failed', REFUSED_CODE)
    return True


def by_context(client, tenant, resources, monkeypatch):
    from r6.stepup import generate_step_up_token
    r = client.post('/r6/fhir/Bundle/$ingest-context',
                    json={'resourceType': 'Bundle', 'type': 'transaction',
                          'entry': [{'resource': x} for x in resources]},
                    headers={'X-Tenant-Id': tenant, 'X-Step-Up-Token':
                             generate_step_up_token(tenant)})
    if r.status_code == 201:
        return False
    assert r.status_code == 409, r.get_data(as_text=True)
    assert r.get_json()['issue'][0]['diagnostics'] == REFUSED_MESSAGE
    return True


def by_seed(client, tenant, resources, monkeypatch):
    monkeypatch.setenv('INTERNAL_TOKEN_MINT_SECRET', SECRET)
    r = client.post('/r6/fhir/internal/seed',
                    json={'tenant_id': tenant,
                          'bundle': {'resourceType': 'Bundle', 'entry': [
                              {'resource': x} for x in resources]}},
                    headers={'X-Internal-Secret': SECRET})
    if r.status_code == 201:
        return False
    assert r.status_code == 409
    assert r.get_json() == {'error': REFUSED_CODE, 'message': REFUSED_MESSAGE}
    return True


WAYS = {'file': by_file, 'connected-app': by_connected_app,
        'portal': by_portal, 'context': by_context}
#: The core build has no Bundle/$ingest-context (bundled_extensions.py), so the
#: core-only CI job deselects that way and runs the others.
every_way = pytest.mark.parametrize('way', [
    pytest.param(way, id=name,
                 marks=[pytest.mark.extension] if way is by_context else [])
    for name, way in WAYS.items()])


@every_way
@pytest.mark.parametrize('patient_last', [False, True],
                         ids=['patient-first', 'records-first'])
def test_another_person_with_the_same_id_is_refused_whole(
        client, tenant_id, monkeypatch, way, patient_last):
    """More records than one commit batch, so an import that commits as it goes
    would have kept some.

    MUTATION: drop the check before storing (portal) or the rollback after a
    clash (upload) -> red, records-first."""
    store(tenant_id, ANN, reading('ann-bp'))
    before = rows(tenant_id)
    records = [reading(f'ben-{n}', 180) for n in range(25)]
    resources = [*records, BEN] if patient_last else [BEN, *records]

    assert way(client, tenant_id, resources, monkeypatch) is True

    assert rows(tenant_id) == before
    assert ContextEnvelope.query.filter_by(tenant_id=tenant_id).count() == 0


@every_way
def test_the_refusal_is_audited_without_health_details(
        client, tenant_id, monkeypatch, caplog, way):
    store(tenant_id, ANN)
    with caplog.at_level(logging.DEBUG):
        way(client, tenant_id, [BEN, reading('ben-bp')], monkeypatch)
    failures = [a for a in audits(tenant_id) if a.outcome == 'failure']
    assert len(failures) == 1
    assert REFUSED_CODE in failures[0].detail
    if way in (by_portal, by_connected_app):  # the two that log a refusal
        assert REFUSED_CODE in caplog.text
    said = failures[0].detail + caplog.text + REFUSED_MESSAGE
    for private in ('Testa', 'Ann', 'Sample', 'Ben', '1950', '1988'):
        assert private not in said
    assert [a for a in audits(tenant_id) if a.outcome == 'success'] == []


@every_way
@pytest.mark.parametrize('first,second', [(ANN, BEN), (BEN, ANN)],
                         ids=['ann-then-ben', 'ben-then-ann'])
def test_either_order_of_the_same_two_people(
        client, tenant_id, monkeypatch, way, first, second):
    assert way(client, tenant_id, [first, reading('a')], monkeypatch) is False
    assert way(client, tenant_id, [second, reading('b')], monkeypatch) is True
    assert rows(tenant_id) == {('Patient', PID): first,
                               ('Observation', 'a'): reading('a')}


@every_way
def test_a_refresh_with_a_new_name_and_address_still_works(
        client, tenant_id, monkeypatch, way):
    moved = {**ANN, 'name': [{'family': 'Newname', 'given': ['Ann']}],
             'address': [{'city': 'Newtown'}]}
    assert way(client, tenant_id, [ANN, reading('a')], monkeypatch) is False
    assert way(client, tenant_id, [reading('b'), moved], monkeypatch) is False
    after = rows(tenant_id)
    assert after[('Patient', PID)] == moved
    assert ('Observation', 'a') in after and ('Observation', 'b') in after


@every_way
def test_a_row_from_before_the_source_was_kept_can_be_refreshed(
        client, tenant_id, monkeypatch, way):
    store(tenant_id, ANN)
    assert way(client, tenant_id, [ANN, reading('a')], monkeypatch) is False
    assert ('Observation', 'a') in rows(tenant_id)


SOURCED = {'upload': by_file, 'connected-app': by_connected_app,
           'fasten': by_portal}


@pytest.mark.parametrize('second', SOURCED)
@pytest.mark.parametrize('first', SOURCED)
def test_each_pair_of_sources(client, tenant_id, monkeypatch, first, second):
    """A different recorded source is refused even when the details match: ids
    of its readings may clash as well. The same source is a refresh.

    MUTATION: drop the source comparison -> red."""
    assert SOURCED[first](client, tenant_id, [ANN], monkeypatch) is False
    assert R6Resource.query.filter_by(
        tenant_id=tenant_id).one().source == first
    refused = SOURCED[second](client, tenant_id, [ANN, reading('a')],
                              monkeypatch)
    assert refused is (first != second)
    assert (('Observation', 'a') in rows(tenant_id)) is (first == second)


@every_way
def test_two_people_with_one_id_inside_one_import(
        client, tenant_id, monkeypatch, way):
    """MUTATION: drop `seen` from refuse_reused_ids -> red."""
    assert way(client, tenant_id, [ANN, reading('a'), BEN],
               monkeypatch) is True
    assert rows(tenant_id) == {}


@every_way
def test_a_deleted_person_is_not_brought_back_as_someone_else(
        client, tenant_id, monkeypatch, way):
    """Their records can still be live, so the row is still theirs.

    MUTATION: look up live rows only -> red."""
    store(tenant_id, ANN, reading('ann-bp'))
    row = R6Resource.query.filter_by(tenant_id=tenant_id, id=PID).one()
    row.is_deleted = True
    db.session.commit()
    assert way(client, tenant_id, [BEN], monkeypatch) is True
    assert rows(tenant_id)[('Patient', PID)] == ANN


@every_way
def test_other_ids_and_other_tenants_are_untouched(
        client, tenant_id, monkeypatch, way):
    other = f'{tenant_id}-other'
    store(other, BEN)
    store(tenant_id, {**BEN, 'id': '2'})
    assert way(client, tenant_id, [ANN, reading('a')], monkeypatch) is False
    assert rows(other) == {('Patient', PID): BEN}
    assert rows(tenant_id)[('Patient', '2')] == {**BEN, 'id': '2'}


@pytest.fixture
def told(monkeypatch):
    """What the tenant's chat is sent."""
    sent = []
    monkeypatch.setattr('r6.telegram_push.notify_tenant',
                        lambda tenant, text, *a, **k: sent.append(text))
    return sent


def test_a_first_export_holding_two_people_keeps_nothing(
        client, tenant_id, monkeypatch, told):
    """MUTATION: skip the check before storing when the tenant has no Patient
    -> red: 30 readings are committed before the second Patient is met."""
    resources = [ANN, *(reading(f'a-{n}') for n in range(30)), BEN]
    assert by_portal(client, tenant_id, resources, monkeypatch) is True
    assert rows(tenant_id) == {}
    assert told == [REFUSED_MESSAGE]


@pytest.mark.parametrize('before,kept', [(3, 0), (25, 20)])
def test_a_portal_import_that_meets_the_clash_late_says_what_it_kept(
        client, tenant_id, monkeypatch, told, before, kept):
    """Another import can store the Patient after this one has checked.

    MUTATION: always send REFUSED_MESSAGE -> red, it would say that nothing
    was saved. MUTATION: drop the rollback -> red, the open batch is kept."""
    store(tenant_id, ANN)
    monkeypatch.setattr(ingester, 'refuse_reused_ids', lambda *a: 0)
    records = [reading(f'b-{n}') for n in range(before)]
    assert by_portal(client, tenant_id, [*records, BEN, reading('c')],
                     monkeypatch) is True
    after = rows(tenant_id)
    assert after.pop(('Patient', PID)) == ANN
    assert len(after) == kept
    assert told == [STOPPED_PARTWAY_MESSAGE if kept else REFUSED_MESSAGE]
    refused = [a for a in audits(tenant_id)
               if a.event_type == 'fasten_import_refused']
    assert [a.detail.split()[-1] for a in refused] == [f'kept={kept}']


def test_a_numeric_zero_id_is_checked_before_storing(
        client, tenant_id, monkeypatch, told):
    """MUTATION: take 0 for no id -> red, the readings before it are kept."""
    store(tenant_id, {**ANN, 'id': '0'})
    records = [reading(f'b-{n}') for n in range(25)]
    assert by_portal(client, tenant_id, [*records, {**BEN, 'id': 0}],
                     monkeypatch) is True
    assert set(rows(tenant_id)) == {('Patient', '0')}
    assert told == [REFUSED_MESSAGE]


@pytest.mark.parametrize('bad', ['patient_1', True, ['1']])
@pytest.mark.parametrize('way', [by_file, by_connected_app, by_portal],
                         ids=['file', 'connected-app', 'portal'])
def test_an_id_that_is_never_stored_cannot_clash(
        client, tenant_id, monkeypatch, way, bad):
    """Both Patients are dropped as invalid, as before; the reading stays.

    MUTATION: compare it anyway -> red."""
    store(tenant_id, {**ANN, 'id': 'True'})
    resources = [{**ANN, 'id': bad}, {**BEN, 'id': bad}, reading('a')]
    assert way(client, tenant_id, resources, monkeypatch) is False
    assert set(rows(tenant_id)) == {('Patient', 'True'), ('Observation', 'a')}


@every_way
def test_each_patient_is_compared_with_the_one_before_it(
        client, tenant_id, monkeypatch, told, way):
    """The third agrees with the first and not with the second, which is what
    the write would find stored by then.

    MUTATION: compare with the first one instead -> red, records are kept."""
    third = person('1950')
    assert same_person_refresh(ANN, 'fasten', third, 'fasten') is True
    resources = [ANN, *(reading(f'a-{n}') for n in range(25)),
                 person('1950-03-04', 'Zed', 'New'),
                 *(reading(f'b-{n}') for n in range(25)), third]
    assert way(client, tenant_id, resources, monkeypatch) is True
    assert rows(tenant_id) == {}
    assert told == ([REFUSED_MESSAGE] if way is by_portal else [])


def test_a_finished_import_counts_only_what_it_stored(
        client, tenant_id, monkeypatch, told):
    """MUTATION: keep counting the records rolled back -> red."""
    real = ingester._ingest_one

    def ingest_one(resource, *a, **k):
        if resource['id'] == 'bad':
            raise RuntimeError
        return real(resource, *a, **k)
    monkeypatch.setattr(ingester, '_ingest_one', ingest_one)
    records = [*(reading(f'a-{n}') for n in range(9)), reading('bad'),
               *(reading(f'b-{n}') for n in range(5))]
    assert by_portal(client, tenant_id, records, monkeypatch) is False
    assert len(rows(tenant_id)) == 5
    assert FastenJob.query.filter_by(
        tenant_id=tenant_id).one().ingested_resources == 5
    done = [a.detail for a in audits(tenant_id)
            if a.event_type == 'fasten_import_complete']
    assert len(done) == 1 and 'ingested=5 ' in done[0]
    assert '5 resources ingested' in told[0]


def test_records_lost_with_a_failed_one_are_not_counted_as_kept(
        client, tenant_id, monkeypatch, told):
    """MUTATION: count them as kept -> red, the person is told some were saved."""
    store(tenant_id, ANN)
    monkeypatch.setattr(ingester, 'refuse_reused_ids', lambda *a: 0)
    real = ingester._ingest_one

    def ingest_one(resource, *a, **k):
        if resource['id'] == 'bad':
            raise RuntimeError
        return real(resource, *a, **k)
    monkeypatch.setattr(ingester, '_ingest_one', ingest_one)
    records = [reading(f'b-{n}') for n in range(9)]
    assert by_portal(client, tenant_id, [*records, reading('bad'), BEN],
                     monkeypatch) is True
    assert rows(tenant_id) == {('Patient', PID): ANN}
    assert told == [REFUSED_MESSAGE]


def test_an_export_too_large_for_memory_is_stored_whole(
        client, tenant_id, monkeypatch):
    """Past the limit the copy moves to a real file, and is read twice."""
    monkeypatch.setattr(ingester, '_EXPORT_IN_MEMORY', 64)
    records = [reading(f'a-{n}') for n in range(25)]
    assert by_portal(client, tenant_id, [*records, ANN], monkeypatch) is False
    assert len(rows(tenant_id)) == 26
    assert by_portal(client, tenant_id, [*records, BEN], monkeypatch,
                     task='job-2') is True


@pytest.mark.parametrize('deleted', [False, True])
def test_a_callers_seed_bundle_is_refused_too(
        client, tenant_id, monkeypatch, deleted):
    """It skips a live Patient and commits one record at a time. MUTATION: do
    not check it first -> red, the readings join the person stored."""
    store(tenant_id, ANN)
    R6Resource.query.filter_by(tenant_id=tenant_id).one().is_deleted = deleted
    db.session.commit()
    assert by_seed(client, tenant_id, [reading('b'), BEN],
                   monkeypatch) is True
    assert rows(tenant_id) == {('Patient', PID): ANN}
    failures = [a for a in audits(tenant_id) if a.outcome == 'failure']
    assert [a.detail for a in failures] == [f'refused: {REFUSED_CODE}']
    assert by_seed(client, tenant_id, [ANN, reading('a')],
                   monkeypatch) is False


def test_the_seed_checks_an_id_only_it_would_store(
        client, tenant_id, monkeypatch):
    """Every other path drops `p_1` as invalid. MUTATION: use their id rule
    -> red."""
    ann = {**ANN, 'id': 'p_1'}
    assert by_seed(client, tenant_id, [ann], monkeypatch) is False
    assert by_seed(client, tenant_id, [reading('b'), {**BEN, 'id': 'p_1'}],
                   monkeypatch) is True
    assert rows(tenant_id) == {('Patient', 'p_1'): ann}


def test_the_built_in_patient_comes_back_after_an_edit_and_a_delete(
        client, tenant_id):
    """It is ours, and it is seeded when the app starts. MUTATION: check it
    as an import -> red, the app would not boot."""
    from r6.seed import seed_demo_data
    seed_demo_data(tenant_id)
    row = R6Resource.query.filter_by(
        tenant_id=tenant_id, resource_type='Patient').one()
    ours, pid = row.resource_json, row.id
    row.update_resource(json.dumps({**BEN, 'id': pid}))
    row.is_deleted = True
    db.session.commit()
    seed_demo_data(tenant_id)
    row = R6Resource.query.filter_by(
        tenant_id=tenant_id, resource_type='Patient').one()
    assert json.loads(row.resource_json) == json.loads(ours)
    assert row.is_deleted is False


def test_each_link_is_downloaded_once(client, tenant_id, monkeypatch):
    """MUTATION: open each link twice -> red."""
    store(tenant_id, ANN)
    asked = []

    def stream(_method, url, **_k):
        asked.append(url)
        return _Export([ANN, reading(url[-1])])
    monkeypatch.setattr(ingester.httpx, 'stream', stream)
    job = FastenJob(task_id='two-links', org_connection_id='conn-1',
                    tenant_id=tenant_id, status='pending')
    db.session.add(job)
    db.session.commit()
    links = ['https://example.test/a', 'https://example.test/b']
    ingester.stream_ingest(client.application, job.id, links, tenant_id)
    assert asked == links
    assert {rid for _type, rid in rows(tenant_id)} == {PID, 'a', 'b'}


def test_a_download_that_breaks_off_keeps_nothing(
        client, tenant_id, monkeypatch):
    """MUTATION: ignore the break and import what came -> red."""
    class Broken(_Export):
        def iter_lines(self):
            yield from self.lines
            raise ingester.httpx.ReadError('gone')
    monkeypatch.setattr(ingester.httpx, 'stream', lambda *a, **k: Broken(
        [ANN, *(reading(f'a-{n}') for n in range(30))]))
    job = FastenJob(task_id='broken', org_connection_id='conn-1',
                    tenant_id=tenant_id, status='pending')
    db.session.add(job)
    db.session.commit()
    job_id = job.id
    ingester.stream_ingest(client.application, job_id,
                           ['https://example.test/a'], tenant_id)
    db.session.expire_all()
    assert db.session.get(FastenJob, job_id).failure_reason == 'ReadError'
    assert rows(tenant_id) == {}


def _portal_job(client, tenant, task='one-job'):
    """Run a portal import over two links; its job afterwards."""
    job = FastenJob(task_id=task, org_connection_id='conn-1',
                    tenant_id=tenant, status='pending')
    db.session.add(job)
    db.session.commit()
    job_id = job.id
    ingester.stream_ingest(client.application, job_id,
                           ['https://example.test/a', 'https://example.test/b'],
                           tenant)
    db.session.expire_all()
    return db.session.get(FastenJob, job_id)


def test_an_export_over_the_size_limit_is_refused_whole(
        client, tenant_id, monkeypatch, told):
    """The limit is over all links together: the first one fits. MUTATIONS:
    no limit, or a limit for each link -> red, the job completes."""
    lines = [json.dumps(ANN), json.dumps(reading('a'))]
    size = sum(len(line) + 1 for line in lines)
    monkeypatch.setattr(ingester.httpx, 'stream',
                        lambda *a, **k: _Export([ANN, reading('a')]))
    monkeypatch.setattr(ingester, '_EXPORT_MAX_BYTES', 2 * size - 1)
    job = _portal_job(client, tenant_id)
    assert (job.status, job.failure_reason) == ('failed', 'export_too_large')
    assert job.completed_at is not None
    assert rows(tenant_id) == {}
    assert told == [ingester.TOO_LARGE_MESSAGE]
    assert [a.detail for a in audits(tenant_id) if a.outcome == 'failure'] == [
        'job=one-job reason=export_too_large kept=0']
    # At the limit exactly it is stored.
    monkeypatch.setattr(ingester, '_EXPORT_MAX_BYTES', 2 * size)
    assert _portal_job(client, tenant_id, 'two-job').status == 'complete'


@pytest.mark.parametrize('ending', [
    'complete', 'ReadError', 'export_too_large', REFUSED_CODE])
def test_the_temporary_file_is_gone_however_the_import_ends(
        client, tenant_id, monkeypatch, tmp_path, ending):
    """MUTATION: open it without `with` -> red, it is not closed."""
    class Portal(_Export):
        def iter_lines(self):
            yield from self.lines
            if ending == 'ReadError':
                raise ingester.httpx.ReadError('gone')
    if ending == REFUSED_CODE:
        store(tenant_id, ANN)
    if ending == 'export_too_large':
        monkeypatch.setattr(ingester, '_EXPORT_MAX_BYTES', 700)
    records = [BEN, *(reading(f'a-{n}') for n in range(12))]
    monkeypatch.setattr(ingester.httpx, 'stream', lambda *a, **k: Portal(records))
    monkeypatch.setattr(ingester, '_EXPORT_IN_MEMORY', 64)
    monkeypatch.setattr(ingester.tempfile, 'tempdir', str(tmp_path))
    made = []
    real = ingester.tempfile.SpooledTemporaryFile

    def temporary(**kwargs):
        made.append(real(**kwargs))
        return made[-1]
    monkeypatch.setattr(ingester.tempfile, 'SpooledTemporaryFile', temporary)
    job = _portal_job(client, tenant_id)
    assert (job.failure_reason or job.status) == ending
    assert len(made) == 1 and made[0]._rolled, 'it never reached the disk'
    assert made[0].closed


@pytest.mark.parametrize('spare', [0, -1])
def test_an_import_without_room_for_the_largest_export_is_refused(
        client, tenant_id, monkeypatch, tmp_path, caplog, told, spare):
    """MUTATIONS: measure another folder, only log it, refuse at the limit
    exactly, or download first -> red."""
    asked = []
    monkeypatch.setattr(ingester.httpx, 'stream',
                        lambda *a, **k: asked.append(1) or _Export([ANN]))
    monkeypatch.setattr(ingester, '_EXPORT_MAX_BYTES', 7 * 1024 ** 2)
    monkeypatch.setattr(ingester.tempfile, 'tempdir', str(tmp_path))
    monkeypatch.setattr(
        ingester.shutil, 'disk_usage',
        lambda path: shutil._ntuple_diskusage(
            0, 0, 7 * 1024 ** 2 + spare if path == str(tmp_path) else 0))
    with caplog.at_level(logging.INFO):
        job = _portal_job(client, tenant_id)
    assert (f'temporary directory {tmp_path}, {7 if spare == 0 else 6} MB free'
            in caplog.text)
    if spare == 0:
        assert job.status == 'complete'
        return
    assert (job.status, job.failure_reason) == ('failed', 'no_room_for_export')
    assert (asked, rows(tenant_id)) == ([], {})
    assert told == [ingester.NO_ROOM_MESSAGE]
    assert [a.detail for a in audits(tenant_id) if a.outcome == 'failure'] == [
        'job=one-job reason=no_room_for_export kept=0']


def test_an_empty_export_needs_no_room(client, tenant_id, monkeypatch, told):
    """MUTATION: look at the space without links -> red. It has no file."""
    monkeypatch.setattr(ingester.shutil, 'disk_usage',
                        lambda _path: shutil._ntuple_diskusage(0, 0, 0))
    job = FastenJob(task_id='empty', org_connection_id='conn-1',
                    tenant_id=tenant_id, status='pending')
    db.session.add(job)
    db.session.commit()
    job_id = job.id
    ingester.stream_ingest(client.application, job_id, [], tenant_id)
    db.session.expire_all()
    assert db.session.get(FastenJob, job_id).status == 'complete'
    assert ['No records came through' in message for message in told] == [True]


def test_a_database_error_still_ends_the_job(client, tenant_id, monkeypatch):
    """MUTATION: do not roll back first -> red, the job stays unfinished."""
    from sqlalchemy.exc import IntegrityError

    def broken(*_a):
        db.session.add(FastenJob(task_id='one-job', status='pending',
                                 org_connection_id='c', tenant_id=tenant_id))
        db.session.flush()  # the task id is taken
    monkeypatch.setattr(ingester.httpx, 'stream', lambda *a, **k: _Export([ANN]))
    monkeypatch.setattr(ingester, 'refuse_reused_ids', broken)
    job = _portal_job(client, tenant_id)
    assert (job.status, job.failure_reason) == ('failed',
                                                IntegrityError.__name__)


def test_a_refusal_after_a_disconnect_stays_a_disconnect(
        client, tenant_id, monkeypatch, told):
    """MUTATION: write the refusal without looking again -> red."""
    store(tenant_id, ANN)
    looks = []

    def closed(_tenant):
        looks.append(1)
        return len(looks) > 2  # taken back while the Patients are compared
    monkeypatch.setattr(ingester, 'tenant_closed', closed)
    monkeypatch.setattr(ingester.httpx, 'stream', lambda *a, **k: _Export([BEN]))
    job = FastenJob(task_id='closing', org_connection_id='conn-1',
                    tenant_id=tenant_id, status='pending')
    db.session.add(job)
    db.session.commit()
    job_id = job.id
    ingester.stream_ingest(client.application, job_id,
                           ['https://example.test/a'], tenant_id)
    db.session.expire_all()
    assert db.session.get(FastenJob, job_id).failure_reason == 'disconnected'
    assert told == []


def test_a_connected_app_import_that_meets_the_clash_late(
        client, tenant_id, told):
    """MUTATION: count the clash as one failed entry -> red."""
    from r6.shc.routes import _ingest_bundle
    store(tenant_id, ANN)
    counts = _ingest_bundle(client.application, [reading('b'), BEN],
                            tenant_id, 'smart', 'job1')
    assert (counts['ingested'], counts['refused']) == (0, 2)
    assert rows(tenant_id) == {('Patient', PID): ANN}
    assert told == [REFUSED_MESSAGE]
    assert not [a for a in audits(tenant_id)
                if a.event_type == 'shc_import_complete']


# --- Who counts as the same person ------------------------------------------

def person(birth=None, given='Ann', family='Testa', gender='female'):
    out = {'resourceType': 'Patient', 'id': PID}
    if birth:
        out['birthDate'] = birth
    if gender:
        out['gender'] = gender
    if given or family:
        out['name'] = [{'given': [given] if given else [],
                        **({'family': family} if family else {})}]
    return out


BARE = person(given=None, family=None, gender=None)


@pytest.mark.parametrize('stored,incoming,known,unknown', [
    # The same full birth date. One recorded source allows any new name;
    # an unknown one needs part of the name to stay.
    (person('1950-03-04'), person('1950-03-04', family='New'), True, True),
    (person('1950-03-04'), person('1950-03-04', 'Zed', 'New'), True, False),
    (person('1950-03-04'), person('1950-03-04', None, None), True, True),
    (person('1950-03-04'), person('1950-03-04', gender='male'), True, True),
    # A different one.
    (person('1950-03-04'), person('1950-03-05'), False, False),
    (person('1950'), person('1951-03-04'), False, False),
    # A birth year only, or none, needs the full name and no other conflict.
    (person('1950'), person('1950-03-04'), True, True),
    (person('1950'), person('1950-03-04', family='New'), False, False),
    (person('1950'), person('1950-03-04', given='Zed'), False, False),
    (person('1950'), person('1950', family='New'), False, False),
    (person(), person('1950-03-04'), True, True),
    (person(), person(gender='male'), False, False),
    (person(), person(given='Zed'), False, False),
    # Details on one side only show nothing.
    (BARE, person('1950-03-04'), False, False),
    (person('1950-03-04'), BARE, False, False),
    (person('1950-03-04', None, None), person(), False, False),
    # Identical details are a refresh, even when there are few or none.
    (person('1950', None, None), person('1950', None, None), True, True),
    (BARE, dict(BARE), True, True),
    # Spelling that is not a difference.
    (person('1950'), person('1950', 'ANN', 'testa'), True, True),
])
def test_who_is_the_same_person(stored, incoming, known, unknown):
    for a, b in ((stored, incoming), (incoming, stored)):
        assert same_person_refresh(a, 'upload', b, 'upload') is known
        assert same_person_refresh(a, None, b, 'upload') is unknown
        assert same_person_refresh(a, 'upload', b, None) is unknown
        assert same_person_refresh(a, 'fasten', b, 'upload') is False


def test_a_name_kept_only_as_text_is_still_compared():
    ann = {**BARE, 'name': [{'text': 'Ann Testa'}]}
    assert same_person_refresh(ann, None, person(gender=None), None) is True
    ben = {**BARE, 'name': [{'text': 'Ben Sample'}]}
    assert same_person_refresh(ann, None, ben, None) is False


@pytest.mark.parametrize('broken', [
    {'name': 'Ann'}, {'name': [None, 3, {'given': 'Ann', 'family': 7}]},
    {'birthDate': 1950}, {'gender': ['female']}])
def test_a_badly_formed_patient_is_not_an_error(broken):
    assert same_person_refresh(ANN, None, {**BARE, **broken}, None) is False


def test_the_message_says_nothing_was_saved():
    assert str(ReusedPatientId()) == REFUSED_MESSAGE
    assert 'Nothing from this import was saved' in REFUSED_MESSAGE
