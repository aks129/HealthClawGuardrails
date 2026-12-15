"""A call's record: an implausible duration, and a purge that races it (#1265).

The race test needs two database transactions, so it runs only where the test
database is Postgres (the CI Postgres lane). Elsewhere the purge is run by
hand at the point where it would commit.
"""
import json
import os
import threading
from datetime import datetime, timedelta

import pytest

from models import db
from r6.actions import call_records
from r6.actions.call_records import CallRecord, record_terminal_event
from r6.actions.models import ProposedAction
from r6.actions.voice import CallEvent
from r6.fasten import models as fasten_models
from r6.models import AuditEventRecord
from r6.purge import purge_tenant
from tests.actions.test_delegated_call_rail import (SENTINEL, TENANT, _ended,
                                                    _reap, _row)
from tests.actions.test_delegated_call_rail import fake, rail  # noqa: F401
from tests.actions.test_voice_webhook import _details, _post

OTHER = 'hardening-other-tenant'
START = datetime(2026, 12, 15, 15, 0)
LIMIT = call_records.MAX_PLAUSIBLE_DURATION_S

postgres_only = pytest.mark.skipif(
    not os.environ.get('SQLALCHEMY_DATABASE_URI', '').startswith('postgresql'),
    reason='two independent transactions need Postgres (CI postgres lane)')


# --- duration ------------------------------------------------------------

@pytest.mark.parametrize('started,ended,stored', [
    (START, START + timedelta(seconds=95), 95),
    (START, START, 0),
    (START, START + timedelta(seconds=LIMIT), LIMIT),
    (START, START + timedelta(seconds=LIMIT + 1), None),
    (START, START - timedelta(seconds=1), None),
    # About 6.4e10 seconds: more than a 32-bit column holds.
    (datetime(1, 1, 1), START, None),
    (START, datetime(9999, 12, 31, 23, 59, 59), None),
    (None, START, None),
])
def test_an_implausible_duration_is_not_stored(app, started, ended, stored):
    """MUTATION: drop either end of the bound in _duration_s -> red. On
    Postgres the year 1 row is also what proves that both timestamps, at
    either end of what Python can hold, are storable."""
    action_id = _row(age=timedelta(minutes=30))
    event = CallEvent(provider_ref='fake_ref_1', metadata_action_id=action_id,
                      terminal=True, disposition='human', started_at=started,
                      ended_at=ended)
    record_terminal_event(db.session.get(ProposedAction, action_id), event,
                          'fake')
    db.session.expire_all()
    record = CallRecord.query.filter_by(action_id=action_id).one()
    assert record.duration_s == stored
    assert (record.started_at, record.ended_at) == (started, ended)
    audit = AuditEventRecord.query.filter_by(resource_id=action_id).one()
    assert audit.detail == 'call ended; disposition=human; duration_s=%s' % (
        'unknown' if stored is None else stored)


def test_the_bound_leaves_room_past_the_longest_call():
    """MUTATION: raise MAX_DURATION_S past a third of the bound -> red."""
    from r6.actions.calls import MAX_DURATION_S
    assert LIMIT >= 3 * MAX_DURATION_S


# --- a purge that races the record -----------------------------------------

@pytest.fixture
def purge_before_the_write(monkeypatch):
    """Purge the tenant after the closed-tenant check and before the insert.
    This is a public tenant, so the purge leaves no closure behind and the
    call's text would be stored."""
    real = fasten_models.tenant_closed

    def then_purge(tenant_id):
        answer = real(tenant_id)
        purge_tenant(TENANT)
        db.session.commit()
        return answer
    monkeypatch.setattr(fasten_models, 'tenant_closed', then_purge)


def test_a_purge_during_the_webhook_leaves_no_record(
        client, fake, purge_before_the_write):  # noqa: F811
    """MUTATION: drop the _drop_record_of_a_purged_action call -> red."""
    action_id = _row(age=timedelta(minutes=1))
    raw = json.dumps({
        'provider_ref': 'fake_ref_1', 'action_id': action_id,
        'tenant_id': TENANT, 'terminal': True, 'disposition': 'human',
        'turns': [['callee', SENTINEL]]}).encode()
    assert _post(client, fake, raw).status_code == 404
    assert _details().count('voice webhook rejected: unbound') == 1
    assert CallRecord.query.count() == 0


def test_a_purge_during_reconcile_leaves_no_record(
        client, rail, fake, monkeypatch, purge_before_the_write):  # noqa: F811
    """The sweep survives the vanished row and still settles the next one.
    MUTATION: drop the _drop_record_of_a_purged_action call -> red."""
    action_id = _row(age=timedelta(minutes=30))
    later = ProposedAction(tenant_id=OTHER, kind='delegated-call', payload={})
    db.session.add(later)
    db.session.commit()
    later_id = later.id
    old = later.created_at - timedelta(hours=1)
    ProposedAction.query.filter_by(id=later_id).update(
        {'status': 'executing', 'claimed_at': old, 'updated_at': old},
        synchronize_session=False)
    db.session.commit()
    fake.calls['fake_ref_1'] = _ended(action_id)
    _reap(client, monkeypatch)
    assert db.session.get(ProposedAction, action_id) is None
    assert CallRecord.query.count() == 0
    assert db.session.get(ProposedAction, later_id).status == 'failed'


def test_the_cleanup_is_scoped_to_one_call_and_one_tenant(app):
    """MUTATION: drop the action id or the tenant from the delete, drop the
    tenant from the lookup, or delete whether or not the action is there ->
    red."""
    held = _row(age=timedelta(minutes=1))
    for action_id, tenant in (('gone', TENANT), ('other-call', TENANT),
                              (held, TENANT), ('theirs', OTHER)):
        db.session.add(CallRecord(action_id=action_id, tenant_id=tenant,
                                  provider='fake', disposition='human'))
    db.session.commit()

    def left():
        return {r.action_id for r in CallRecord.query.all()}
    call_records._drop_record_of_a_purged_action('gone', TENANT)
    assert left() == {'other-call', held, 'theirs'}
    call_records._drop_record_of_a_purged_action('theirs', TENANT)
    call_records._drop_record_of_a_purged_action(held, TENANT)
    assert left() == {'other-call', held, 'theirs'}
    # The action exists, but for another tenant than the record's.
    CallRecord.query.filter_by(action_id=held).update({'tenant_id': OTHER})
    db.session.commit()
    call_records._drop_record_of_a_purged_action(held, OTHER)
    assert left() == {'other-call', 'theirs'}


@postgres_only
def test_the_cleanup_waits_for_a_purge_that_is_still_running(app):
    """The purge has deleted the action and checked its tables, but has not
    committed, when the record is written. MUTATION: drop with_for_update ->
    the cleanup still sees the action, and the record outlives the purge."""
    action_id = _row(age=timedelta(minutes=1))
    purge_tenant(TENANT)   # uncommitted, in this session
    done = threading.Event()

    def report():
        with app.app_context():
            action = ProposedAction.query.filter_by(id=action_id).one()
            record_terminal_event(action, _ended(action_id), 'fake')
            done.set()
            db.session.remove()
    thread = threading.Thread(target=report)
    thread.start()
    waited = not done.wait(2)
    db.session.commit()
    thread.join(30)
    assert done.is_set()
    assert waited
    assert CallRecord.query.count() == 0
