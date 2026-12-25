"""A call's record: an implausible duration, and a purge that races it (#1265).

The race tests need two database transactions, so they run only where the
test database is Postgres (the CI Postgres lane). Elsewhere the purge is run
by hand at the point where it would commit.
"""
import json
import os
import threading
import time
import types
from datetime import datetime, timedelta

import pytest
from sqlalchemy import event, text
from sqlalchemy.exc import IntegrityError

from models import db
from r6.actions import call_records, call_routes
from r6.actions.call_records import CallRecord, record_terminal_event
from r6.actions.models import ProposedAction
from r6.actions.rails import delegated_call
from r6.actions.voice import CallEvent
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
    (START, START + timedelta(seconds=LIMIT, milliseconds=500), None),
    (START, START + timedelta(milliseconds=500), 0),
    (START, START - timedelta(milliseconds=500), None),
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
    assert audit.detail == ('call ended; disposition=human; '
                            'duration_s=%s; keys_reported=False; '
                            'notice_unconfirmed=True') % (
        'unknown' if stored is None else stored)


def test_the_bound_is_six_times_the_longest_call():
    """MUTATION: change MAX_DURATION_S or the bound alone -> red."""
    from r6.actions.calls import MAX_DURATION_S
    assert LIMIT == 6 * MAX_DURATION_S


# --- a purge that races the record -----------------------------------------

@pytest.fixture
def purge_before_the_lock(monkeypatch):
    """Purge the first reported call's tenant once the writer holds the
    action's ids and before it takes the row. Returns what was purged."""
    verdict, record = call_records.verdict, call_records.record_terminal_event
    reported, purged = [], []

    def noted(action, event, provider):
        reported.append((action.id, action.tenant_id))
        return record(action, event, provider)

    def purge_then(disposition):
        if not purged:
            action_id, tenant_id = reported[0]
            purge_tenant(tenant_id)
            db.session.commit()
            purged.append(action_id)
        return verdict(disposition)
    monkeypatch.setattr(call_records, 'verdict', purge_then)
    monkeypatch.setattr(call_routes, 'record_terminal_event', noted)
    monkeypatch.setattr(delegated_call, 'record_terminal_event', noted)
    return purged


def _ended_rows(*action_ids):
    return AuditEventRecord.query.filter(
        AuditEventRecord.resource_id.in_(action_ids),
        AuditEventRecord.detail.like('call ended;%')).count()


def test_a_purge_during_the_webhook_leaves_no_record(
        client, fake, purge_before_the_lock):  # noqa: F811
    """MUTATION: write the record though the action is gone -> red."""
    action_id = _row(age=timedelta(minutes=1))
    raw = json.dumps({
        'provider_ref': 'fake_ref_1', 'action_id': action_id,
        'tenant_id': TENANT, 'terminal': True, 'disposition': 'human',
        'turns': [['callee', SENTINEL]]}).encode()
    assert _post(client, fake, raw).status_code == 404
    assert purge_before_the_lock == [action_id]   # it reached the writer
    assert _details().count('voice webhook rejected: unbound') == 1
    assert CallRecord.query.count() == 0
    assert _ended_rows(action_id) == 0


def test_a_purge_during_reconcile_leaves_no_record(
        client, rail, fake, monkeypatch, purge_before_the_lock):  # noqa: F811
    """Two calls in two tenants; the one swept first is purged under the
    sweep, whichever that is. The sweep survives it and settles the other.
    MUTATION: write the record though the action is gone -> red."""
    ids = [_row(age=timedelta(minutes=30), ref=ref) for ref in 'ab']
    ProposedAction.query.filter_by(id=ids[1]).update(
        {'tenant_id': OTHER, 'updated_at': START - timedelta(days=1)},
        synchronize_session=False)   # still stale, so the sweep takes it
    db.session.commit()
    for action_id, ref in zip(ids, 'ab'):
        fake.calls[ref] = _ended(action_id, ref=ref)
    _reap(client, monkeypatch)
    [gone] = purge_before_the_lock
    [other] = set(ids) - {gone}
    assert db.session.get(ProposedAction, gone) is None
    assert db.session.get(ProposedAction, other).status == 'needs_review'
    assert [r.action_id for r in CallRecord.query.all()] == [other]
    assert (_ended_rows(gone), _ended_rows(other)) == (0, 1)


def test_an_action_of_another_tenant_gets_no_record(app):
    """MUTATION: drop the tenant from the locked lookup -> red."""
    action_id = _row(age=timedelta(minutes=1))
    bound = types.SimpleNamespace(id=action_id, tenant_id=OTHER)
    record_terminal_event(bound, _ended(action_id), 'fake')
    assert CallRecord.query.count() == 0


def test_a_failed_write_leaves_the_session_usable(app):
    """The function rolls back what it raised on, so the caller's session
    needs no rollback of its own. MUTATION: re-raise without the rollback
    -> red."""
    action = db.session.get(ProposedAction, _row(age=timedelta(minutes=30)))
    with pytest.raises(IntegrityError):   # provider is not nullable
        record_terminal_event(action, _ended(action.id), None)
    assert ProposedAction.query.filter_by(id=action.id).count() == 1


def _report_in_a_thread(app, action_id):
    """(loaded, done, result, thread): the writer, in a transaction of its
    own. result holds what it returned, or what it raised, for the test to
    assert: an assert in the thread would not fail the test."""
    loaded, done, result = threading.Event(), threading.Event(), {}

    def report():
        with app.app_context():
            try:
                action = ProposedAction.query.filter_by(id=action_id).one()
                loaded.set()
                result['verdict'] = record_terminal_event(
                    action, _ended(action_id), 'fake')
            except Exception as exc:   # noqa: BLE001 — asserted by the test
                result['raised'] = exc
            finally:
                done.set()
                db.session.remove()
    thread = threading.Thread(target=report, daemon=True)
    thread.start()
    return loaded, done, result, thread


def _blocked_or_done(done, timeout=30):
    """Wait until the writer has finished or is waiting on this session's
    locks, and say which. Polled, not timed: a slow writer is neither."""
    waiting_on_me = text(
        'SELECT count(*) FROM pg_stat_activity '
        'WHERE pg_backend_pid() = ANY(pg_blocking_pids(pid))')
    for _ in range(int(timeout / 0.05)):
        if done.is_set():
            return 'done'
        if db.session.execute(waiting_on_me).scalar():
            return 'blocked'
        time.sleep(0.05)
    return 'neither'


@postgres_only
def test_the_writer_waits_for_a_purge_that_is_still_running(app):
    """The purge has deleted the action and checked its tables, but has not
    committed, when the call is reported. MUTATION: drop with_for_update ->
    the writer still sees the action, and the record outlives the purge."""
    action_id = _row(age=timedelta(minutes=1))
    purge_tenant(TENANT)   # uncommitted, in this session
    loaded, done, result, thread = _report_in_a_thread(app, action_id)
    assert loaded.wait(30)
    seen = _blocked_or_done(done)
    db.session.commit()
    thread.join(30)
    assert seen == 'blocked'
    assert done.is_set() and 'raised' not in result
    assert CallRecord.query.count() == 0


@postgres_only
def test_a_repeat_does_not_wait_on_a_purge_that_waits_on_it(app):
    """A purge has deleted the record and not yet the action, and the same
    call is reported again. The writer holds the action, so it must not wait
    for the record: that is a deadlock. It finds the record instead, and
    returns the first report's verdict. MUTATION: insert without looking for
    the record first -> red."""
    action_id = _row(age=timedelta(minutes=1))
    first = record_terminal_event(db.session.get(ProposedAction, action_id),
                                  _ended(action_id), 'fake')
    CallRecord.query.filter_by(tenant_id=TENANT).delete()   # uncommitted
    _loaded, done, result, thread = _report_in_a_thread(app, action_id)
    seen = _blocked_or_done(done)
    db.session.rollback()
    thread.join(30)
    assert seen == 'done'
    assert result == {'verdict': first}


@postgres_only
def test_a_purge_already_past_the_records_fails_loudly(app, monkeypatch):
    """A purge that has to wait for a new record has already passed
    call_records. It must not report success; run again, it takes the
    record. MUTATION: skip the count check in purge_tenant -> red."""
    action_id = _row(age=timedelta(minutes=1))
    written, go_on = threading.Event(), threading.Event()
    real = call_records.add_audit_event

    def hold(*args, **kwargs):
        real(*args, **kwargs)
        written.set()
        go_on.wait(30)
    monkeypatch.setattr(call_records, 'add_audit_event', hold)

    def past_the_records(conn, cursor, statement, *args):
        # The purge has deleted call_records and is about to wait for the
        # action's row: only now may the writer commit.
        if statement.startswith('DELETE FROM proposed_actions'):
            go_on.set()
    _loaded, done, result, thread = _report_in_a_thread(app, action_id)
    assert written.wait(30)
    event.listen(db.engine, 'before_cursor_execute', past_the_records)
    try:
        with pytest.raises(RuntimeError, match='call_records still holds'):
            purge_tenant(TENANT)
    finally:
        event.remove(db.engine, 'before_cursor_execute', past_the_records)
    db.session.rollback()
    thread.join(30)
    assert done.is_set() and 'raised' not in result
    assert purge_tenant(TENANT)['call_records'] == 1
    db.session.commit()
    assert CallRecord.query.count() == 0
