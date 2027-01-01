"""A late Fasten failure event leaves a finished job alone, and a failure is
audited under the tenant of the job it matches (#1349). Synthetic ids only."""

from datetime import datetime
from unittest.mock import patch

import pytest

from models import db
from r6.fasten.models import FastenConnection, FastenJob
from r6.models import AuditEventRecord

TENANT = 'late-failure-tenant'
DONE_AT = datetime(2026, 1, 2, 3, 4, 5)


@pytest.fixture
def job(app):
    db.session.add(FastenConnection(org_connection_id='oc-1',
                                    tenant_id=TENANT))
    row = FastenJob(task_id='task-1', org_connection_id='oc-1',
                    tenant_id=TENANT, status='complete', ingested_resources=7,
                    completed_at=DONE_AT)
    db.session.add(row)
    db.session.commit()
    return row


def _fail(client, **ids):
    with patch('r6.fasten.routes.verify_webhook', return_value=True):
        resp = client.post('/fasten/webhook', json={
            'type': 'patient.ehi_export_failed',
            'data': {'task_id': 'task-1', 'failure_reason': 'timeout', **ids}})
    assert resp.status_code == 200   # acknowledged, so it is not resent
    db.session.expire_all()


def _audit():
    return [(r.tenant_id, r.event_type, r.outcome, r.detail)
            for r in AuditEventRecord.query]


NAMED, UNNAMED = {'org_connection_id': 'oc-1'}, {}
IDS = pytest.mark.parametrize('ids', [NAMED, UNNAMED],
                              ids=['named', 'no-connection'])
REFUSED = [(TENANT, 'fasten_import_refused', 'failure',
            'job=task-1 already complete')]


@IDS
def test_a_late_failure_leaves_a_complete_job_as_it_is(client, job, ids):
    _fail(client, **ids)
    assert (job.status, job.failure_reason, job.completed_at,
            job.ingested_resources) == ('complete', None, DONE_AT, 7)
    assert _audit() == REFUSED


def test_an_import_that_finishes_while_the_event_is_handled_stays_complete(
        client, job):
    """The ingest thread commits 'complete' after the handler has read the
    job as still importing."""
    from r6.fasten import routes
    job.status = 'ingesting'
    db.session.commit()
    real = routes._of_another_connection

    def finish_then_check(row, *args):
        assert row.status == 'ingesting'
        # Straight to the table, so the handler's loaded row stays stale.
        db.session.execute(db.update(FastenJob).values(status='complete')
                           .execution_options(synchronize_session=False))
        return real(row, *args)

    with patch.object(routes, '_of_another_connection', finish_then_check):
        _fail(client, **NAMED)
    assert (job.status, job.failure_reason) == ('complete', None)
    assert _audit() == REFUSED


@IDS
@pytest.mark.parametrize('status', ['pending', 'downloading', 'ingesting',
                                    'failed'])
def test_an_unfinished_job_still_fails_under_its_own_tenant(
        client, job, status, ids):
    job.status, job.completed_at = status, None
    db.session.commit()
    _fail(client, **ids)
    assert (job.status, job.failure_reason) == ('failed', 'timeout')
    assert job.completed_at is not None
    assert _audit() == [(TENANT, 'fasten_import_failed', 'failure',
                         'job=task-1')]


def test_the_jobs_own_connection_id_is_enough_when_its_row_is_gone(
        client, job):
    job.status = 'ingesting'
    db.session.delete(db.session.get(FastenConnection, 'oc-1'))
    db.session.commit()
    _fail(client, **NAMED)
    assert job.status == 'failed'
    assert [row[0] for row in _audit()] == [TENANT]


def test_a_failure_that_matches_no_job_keeps_the_unknown_tenant(client, app):
    _fail(client)
    assert [row[:2] for row in _audit()] == [
        ('unknown', 'fasten_import_failed')]
