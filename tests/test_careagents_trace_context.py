"""One chat turn, one trace, across the web -> worker boundary (#18 in Agent
Manager's issue list: LLM spans arrived as one-span traces).

The web process queues a run; another process works it. `traceparent` rides on
the queued run, the worker restores it, and HealthClawClient sends it on its
requests so HealthClaw can put the trace id on its AuditEvents.

These tests use the real OpenTelemetry SDK with an in-memory exporter (a
dev-only dependency; the image does not install it) and the real HealthClaw
engine behind the real HealthClawClient. The worker runs after the web
span has ended, with no active span, as a separate process would.

Not shown: a real Agent Manager or `amp-instrument` run. That check is in the
PR text, with the trace ids from it.

Synthetic data only.
"""

from __future__ import annotations

import threading

import pytest

from careagents import tracing
from careagents.worker import RunWorker
from tests.test_beta_acceptance_rows import TENANT, Chain
from tests.test_careagents import _login, cfg, svc  # noqa: F401

pytestmark = pytest.mark.extension

trace_api = pytest.importorskip("opentelemetry.trace")
sdk_trace = pytest.importorskip("opentelemetry.sdk.trace")
export = pytest.importorskip("opentelemetry.sdk.trace.export")
memory = pytest.importorskip(
    "opentelemetry.sdk.trace.export.in_memory_span_exporter")

BAD = ["", "garbage", "00-" + "0" * 32 + "-" + "1" * 16 + "-01",
       "00-" + "a" * 32 + "-" + "0" * 16 + "-01",
       "ff-" + "a" * 32 + "-" + "b" * 16 + "-01",
       "00-" + "A" * 32 + "-" + "b" * 16 + "-01", None, 7]


@pytest.fixture
def spans():
    """A fresh tracer provider for one test, restored after.

    OpenTelemetry allows setting the global provider once per process; this
    resets that guard (private attributes) so each test owns its provider.
    """
    exporter = memory.InMemorySpanExporter()
    provider = sdk_trace.TracerProvider()
    provider.add_span_processor(export.SimpleSpanProcessor(exporter))
    saved = (trace_api._TRACER_PROVIDER, trace_api._TRACER_PROVIDER_SET_ONCE._done)
    trace_api._TRACER_PROVIDER = None
    trace_api._TRACER_PROVIDER_SET_ONCE._done = False
    trace_api.set_tracer_provider(provider)
    yield exporter
    trace_api._TRACER_PROVIDER, trace_api._TRACER_PROVIDER_SET_ONCE._done = saved


def _in_fresh_thread(fn):
    """Run `fn` with an empty OpenTelemetry context, as another process."""
    out = {}

    def run():
        try:
            out["value"] = fn()
        except BaseException as exc:  # noqa: BLE001
            out["error"] = exc
    t = threading.Thread(target=run)
    t.start()
    t.join(30)
    if "error" in out:
        raise out["error"]
    return out.get("value")


def _hex(trace_id: int) -> str:
    return f"{trace_id:032x}"


# --- the carrier --------------------------------------------------------------

def test_no_span_means_no_traceparent(spans):
    assert tracing.current_traceparent() is None


def test_an_active_span_gives_a_valid_traceparent_for_its_trace(spans):
    tracer = trace_api.get_tracer("t")
    with tracer.start_as_current_span("web") as web:
        carrier = tracing.current_traceparent()
    ctx = web.get_span_context()
    # Flags are the SDK's to choose (01, or 03 with the random-trace-id bit).
    assert carrier.rsplit("-", 1)[0] == f"00-{_hex(ctx.trace_id)}-{ctx.span_id:016x}"
    assert tracing.valid_traceparent(carrier) == carrier


def test_without_opentelemetry_everything_is_a_no_op(monkeypatch):
    """The base image has no OpenTelemetry. MUTATION: raise instead of
    returning None in _otel's ImportError branch -> red."""
    monkeypatch.setattr(tracing, "_otel", lambda: None)
    assert tracing.current_traceparent() is None
    ran = []
    with tracing.continue_trace("00-" + "a" * 32 + "-" + "b" * 16 + "-01"):
        ran.append(1)
    assert ran == [1]


def test_the_import_failure_path_really_runs_without_the_package(monkeypatch):
    import builtins
    real = builtins.__import__

    def refuse(name, *a, **k):
        if name.startswith("opentelemetry"):
            raise ImportError(name)
        return real(name, *a, **k)
    monkeypatch.setattr(builtins, "__import__", refuse)
    assert tracing._otel() is None
    assert tracing.current_traceparent() is None


@pytest.mark.parametrize("bad", BAD)
def test_a_malformed_carrier_runs_the_block_with_no_span(spans, bad):
    ran = []
    with tracing.continue_trace(bad):
        ran.append(1)
    assert ran == [1]
    assert spans.get_finished_spans() == ()


# --- the worker side ------------------------------------------------------------

def test_the_worker_span_joins_the_web_trace_and_its_children_follow(spans):
    """The #18 defect: separate traces. MUTATION: pass no `context=` to
    start_as_current_span in continue_trace -> a new trace id -> red."""
    tracer = trace_api.get_tracer("t")
    with tracer.start_as_current_span("web") as web:
        carrier = tracing.current_traceparent()

    def worker():
        assert trace_api.get_current_span().get_span_context().trace_id == 0
        with tracing.continue_trace(carrier):
            with tracer.start_as_current_span("anthropic.chat"):
                pass
    _in_fresh_thread(worker)

    by_name = {s.name: s for s in spans.get_finished_spans()}
    assert set(by_name) == {"web", "careagents.run", "anthropic.chat"}
    web_trace = web.get_span_context().trace_id
    assert {s.context.trace_id for s in by_name.values()} == {web_trace}
    assert by_name["careagents.run"].parent.span_id == web.get_span_context().span_id
    assert by_name["anthropic.chat"].parent.span_id == by_name[
        "careagents.run"].context.span_id


def test_an_exception_in_the_block_propagates_and_ends_the_span(spans):
    tracer = trace_api.get_tracer("t")
    with tracer.start_as_current_span("web"):
        carrier = tracing.current_traceparent()

    def worker():
        with pytest.raises(ValueError):
            with tracing.continue_trace(carrier):
                raise ValueError("boom")
    _in_fresh_thread(worker)
    run = [s for s in spans.get_finished_spans() if s.name == "careagents.run"]
    assert len(run) == 1
    assert not trace_api.get_current_span().get_span_context().is_valid


# --- the whole path on the real engine ------------------------------------------

@pytest.fixture
def world(spans, monkeypatch, cfg, svc):  # noqa: F811
    return Chain(cfg, svc, monkeypatch)


def test_the_turn_is_one_trace_on_the_real_engine(world, spans, monkeypatch,
                                                  cfg, svc):  # noqa: F811
    """web request span -> queued run -> worker on another thread -> model
    call -> HealthClaw request, all under the web request's trace id; the
    AuditEvent HealthClaw wrote for the queued run carries the same id.

    MUTATION: drop `traceparent` from create_agent_run's body -> the worker
    starts no span under the web trace -> red. Drop the header injection in
    HealthClawClient._send -> the audit row has no trace id -> red."""
    from careagents import llm
    from r6.models import AuditEventRecord

    c = world.app.test_client()
    _login(c, svc, monkeypatch, email="acceptance@example.com")
    # A worker has to have asked the queue once, or chat refuses to admit a
    # turn (run_workers_unavailable). It finds nothing to claim yet.
    RunWorker(cfg, world.hc, svc, "trace-probe").run_once()
    tracer = trace_api.get_tracer("t")
    seen = {}

    def model(*_a, **_k):
        ctx = trace_api.get_current_span().get_span_context()
        seen["model_trace"] = ctx.trace_id
        return llm.LLMTurn(text="Decision support only, not medical advice.")
    monkeypatch.setattr("careagents.worker.llm.complete", model)

    with tracer.start_as_current_span("POST /api/chat") as web:
        r = c.post("/api/chat", json={"agent_id": world.agent,
                                      "message": "hi",
                                      "request_id": "trace-e2e"},
                   buffered=False)
        r.close()
    web_trace = web.get_span_context().trace_id

    # The web span has ended, so the worker starts with no active span, as a
    # separate process would. (A fresh thread is not an option here: the
    # account store is in-memory SQLite, which another thread cannot see.)
    assert not trace_api.get_current_span().get_span_context().is_valid
    assert RunWorker(cfg, world.hc, svc, "trace-worker").run_once() is True

    assert seen["model_trace"] == web_trace
    by_name = {s.name: s for s in spans.get_finished_spans()}
    assert by_name["careagents.queue_run"].context.trace_id == web_trace
    assert by_name["careagents.queue_run"].parent.span_id == web.get_span_context().span_id
    assert by_name["careagents.run"].context.trace_id == web_trace
    assert by_name["careagents.run"].parent.span_id == by_name[
        "careagents.queue_run"].context.span_id

    with world.engine_app.app_context():
        rows = AuditEventRecord.query.filter_by(
            tenant_id=TENANT, resource_type="AgentRun").all()
        traced = {row.trace_id for row in rows}
    assert _hex(web_trace) in traced


def test_a_turn_is_one_trace_even_when_the_web_framework_is_not_instrumented(
        world, spans, monkeypatch, cfg, svc):  # noqa: F811
    """Flask under amp-instrument produced no server span in the first live
    run (the traces' roots were `POST` and `GET` client spans), so no span
    was current when the run was queued and there was nothing to carry.
    careagents.queue_run is that span.

    MUTATION: drop the tracing.span(...) wrapper in create_agent_run -> no
    traceparent -> the worker's spans start a different trace -> red."""
    from careagents import llm
    seen = {}

    def model(*_a, **_k):
        seen["trace"] = trace_api.get_current_span().get_span_context().trace_id
        return llm.LLMTurn(text="Decision support only, not medical advice.")
    monkeypatch.setattr("careagents.worker.llm.complete", model)
    c = world.app.test_client()
    _login(c, svc, monkeypatch, email="acceptance@example.com")
    RunWorker(cfg, world.hc, svc, "bare-probe").run_once()
    assert not trace_api.get_current_span().get_span_context().is_valid
    r = c.post("/api/chat", json={"agent_id": world.agent, "message": "hi",
                                  "request_id": "bare"}, buffered=False)
    r.close()
    assert RunWorker(cfg, world.hc, svc, "bare-worker").run_once() is True
    by_name = {s.name: s for s in spans.get_finished_spans()}
    queued = by_name["careagents.queue_run"]
    assert queued.parent is None, "the queue span is the trace's root here"
    assert by_name["careagents.run"].context.trace_id == queued.context.trace_id
    assert seen["trace"] == queued.context.trace_id


def test_span_is_a_no_op_without_opentelemetry(monkeypatch):
    monkeypatch.setattr(tracing, "_otel", lambda: None)
    ran = []
    with tracing.span("x"):
        ran.append(tracing.current_traceparent())
    assert ran == [None]


def test_a_run_queued_with_no_tracing_is_worked_as_before(
        world, spans, monkeypatch, cfg, svc):  # noqa: F811
    """The image has no OpenTelemetry. Simulated by making the import fail:
    no span, no traceparent on the run, and the turn still completes."""
    from careagents import llm
    monkeypatch.setattr(tracing, "_otel", lambda: None)
    monkeypatch.setattr(
        "careagents.worker.llm.complete",
        lambda *a, **k: llm.LLMTurn(
            text="Decision support only, not medical advice."))
    c = world.app.test_client()
    _login(c, svc, monkeypatch, email="acceptance@example.com")
    RunWorker(cfg, world.hc, svc, "plain-probe").run_once()
    r = c.post("/api/chat", json={"agent_id": world.agent, "message": "hi",
                                  "request_id": "no-trace"}, buffered=False)
    r.close()
    claimed = world.hc.claim_agent_run("plain-worker", cfg.run_lease_seconds)
    assert claimed is not None and claimed["traceparent"] is None
    RunWorker(cfg, world.hc, svc, "plain-worker").process(claimed)
    assert spans.get_finished_spans() == ()
