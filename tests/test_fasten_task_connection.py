"""A Fasten event acts only on a job made for the connection it names (#1326,
#1156).

The job is looked up by task id alone. An event whose connection does not
match that job must record an audited refusal and change nothing else.
Synthetic ids only.
"""

import json
from unittest.mock import patch

import pytest

from models import db
from r6.fasten.models import FastenConnection, FastenJob
from r6.models import AuditEventRecord

MINE, THEIRS = 'task-conn-mine', 'task-conn-theirs'
LINK = 'https://export.invalid/x.jsonl'
OLD_LINK = 'https://export.invalid/old.jsonl'


@pytest.fixture
def job(app):
    """THEIRS has a pending job. MINE has its own connection, and THEIRS a
    second one."""
    for org, tenant in (('oc-mine', MINE), ('oc-theirs', THEIRS),
                        ('oc-theirs-2', THEIRS)):
        db.session.add(FastenConnection(org_connection_id=org,
                                        tenant_id=tenant))
    row = FastenJob(task_id='task-1', org_connection_id='oc-theirs',
                    tenant_id=THEIRS, status='pending', ingested_resources=7,
                    download_links_json=json.dumps([OLD_LINK]))
    db.session.add(row)
    db.session.commit()
    return row


def _send(client, kind, org, **fields):
    """Deliver an event; return the tenants an ingest was started for."""
    data = {'task_id': 'task-1', **fields}
    if org is not None:
        data['org_connection_id'] = org
    with patch('r6.fasten.routes.verify_webhook', return_value=True), \
            patch('r6.fasten.routes._launch_ingest') as launch:
        resp = client.post('/fasten/webhook', json={
            'type': f'patient.ehi_export_{kind}', 'data': data})
    assert resp.status_code == 200   # acknowledged, so it is not resent
    db.session.expire_all()
    return [call.args[2] for call in launch.call_args_list]


def _state():
    return [(j.tenant_id, j.org_connection_id, j.status, j.ingested_resources,
             j.failure_reason, j.completed_at, j.download_links_json)
            for j in FastenJob.query]


def _audit():
    return [(r.tenant_id, r.event_type, r.outcome, r.detail)
            for r in AuditEventRecord.query]


EVENTS = [('success', {'download_links': [LINK]}),
          ('success', {'download_links': []}),
          ('failed', {'failure_reason': 'timeout'})]


@pytest.mark.parametrize('org,tenant', [('oc-mine', MINE),
                                        ('oc-theirs-2', THEIRS)],
                         ids=['other-tenant', 'same-tenant'])
@pytest.mark.parametrize('kind,fields', EVENTS,
                         ids=['links', 'empty', 'failed'])
def test_another_connections_event_only_records_a_refusal(
        client, job, kind, fields, org, tenant):
    before = _state()
    assert _send(client, kind, org, **fields) == []
    assert _state() == before
    assert _audit() == [(tenant, 'fasten_import_refused', 'failure',
                         'job=task-1 other connection')]
    assert db.session.get(FastenConnection, org).last_export_at is None


def test_a_job_whose_tenant_is_not_the_connections_is_refused(client, job):
    """Same connection id, but the connection now belongs to another
    tenant."""
    db.session.get(FastenConnection, 'oc-theirs').tenant_id = MINE
    db.session.commit()
    before = _state()
    for kind, fields in EVENTS:
        assert _send(client, kind, 'oc-theirs', **fields) == []
    assert _state() == before
    assert {row[:2] for row in _audit()} == {(MINE, 'fasten_import_refused')}


def test_a_failure_from_an_unregistered_connection_is_refused(client, job):
    before = _state()
    _send(client, 'failed', 'oc-nobody', failure_reason='timeout')
    assert _state() == before
    assert [row[1] for row in _audit()] == ['fasten_import_refused']


def test_a_finished_job_is_refused_too_not_skipped_in_silence(client, job):
    job.status = 'complete'
    db.session.commit()
    _send(client, 'success', 'oc-mine', download_links=[LINK])
    assert [row[1] for row in _audit()] == ['fasten_import_refused']


def test_the_jobs_own_connection_still_imports(client, job):
    assert _send(client, 'success', 'oc-theirs',
                 download_links=[LINK]) == [THEIRS]
    assert json.loads(job.download_links_json) == [LINK]


@pytest.mark.parametrize('org', ['oc-theirs', None])
def test_the_jobs_own_failure_is_still_recorded(client, job, org):
    """An event with no connection id has nothing to compare, and dropping
    it would leave the person waiting on a job that has ended."""
    _send(client, 'failed', org, failure_reason='timeout')
    assert (job.status, job.failure_reason) == ('failed', 'timeout')
