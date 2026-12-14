"""The run queue carries the trace context of the request that queued a run.

CareAgents' web process queues a run and a separate worker process claims it.
Without a carrier, the worker's work (model calls, HealthClaw reads) starts a
new trace, so one chat turn shows up as unrelated one-span traces. The web
sends `traceparent` when it queues the run; HealthClaw keeps it on the
`run.queued` event and returns it on claim. A malformed value is dropped.

Synthetic data only.
"""

from __future__ import annotations

import pytest

from r6.agent_runs.models import AgentRunEvent
from tests.test_agent_runs import (  # noqa: F401
    _claim, _message, _run, internal_headers)

pytestmark = pytest.mark.extension

TRACE = "4bf92f3577b34da6a3ce929d0e0e4736"
GOOD = f"00-{TRACE}-00f067aa0ba902b7-01"


def test_a_queued_run_hands_its_traceparent_to_the_claiming_worker(
        client, auth_headers, internal_headers):  # noqa: F811
    """MUTATION: drop result["traceparent"] in claim_agent_run -> red."""
    message = _message(client, auth_headers, request_id="trace-1")
    created = client.post(
        "/command-center/api/runs", headers=auth_headers,
        json={"tenant_id": "test-tenant", "message_id": message["id"],
              "traceparent": GOOD})
    assert created.status_code == 201
    claimed = _claim(client, internal_headers).get_json()
    assert claimed["traceparent"] == GOOD


def test_a_run_queued_without_one_claims_with_none(
        client, auth_headers, internal_headers):  # noqa: F811
    message = _message(client, auth_headers, request_id="trace-2")
    assert _run(client, auth_headers, message["id"]).status_code == 201
    assert _claim(client, internal_headers).get_json()["traceparent"] is None


def test_a_malformed_traceparent_on_a_run_is_dropped_not_stored(
        client, auth_headers, internal_headers):  # noqa: F811
    message = _message(client, auth_headers, request_id="trace-3")
    created = client.post(
        "/command-center/api/runs", headers=auth_headers,
        json={"tenant_id": "test-tenant", "message_id": message["id"],
              "traceparent": "00-evil CANARY-TRACE-9921"})
    assert created.status_code == 201
    assert _claim(client, internal_headers).get_json()["traceparent"] is None
    assert not [e for e in AgentRunEvent.query.all()
                if "CANARY-TRACE-9921" in (e.payload_json or "")]
