"""Keep one chat turn in one trace across the web -> worker boundary.

The web process queues a run and returns; a separate worker process claims it
and makes the model calls. Under an OpenTelemetry agent (for example Agent
Manager's `amp-instrument`) each process starts its own trace, so a turn
appears as unrelated one-span traces.

The fix is the W3C Trace Context carrier: the web reads the current span as a
`traceparent` string and sends it with the queued run; the worker restores it
as the parent of a `careagents.run` span around the whole run. Spans the
worker's instrumentation makes inside it (model calls, HTTP) join that trace.
HealthClawClient also sends the current `traceparent` on its requests, which
is what lets HealthClaw record the trace id on its AuditEvents.

OpenTelemetry is optional. It is imported only when present; without it every
function here does nothing and returns None, and the run is queued and worked
exactly as before. Nothing in this module can fail a turn.

Only the trace and span ids travel. No text, no account and no patient data.
"""

from __future__ import annotations

import contextlib
import logging
import re

logger = logging.getLogger(__name__)

_TRACEPARENT = re.compile(
    r"00-(?P<trace>[0-9a-f]{32})-(?P<span>[0-9a-f]{16})-[0-9a-f]{2}")


def valid_traceparent(value) -> str | None:
    """`value` if it is a well-formed version-00 traceparent with non-zero
    ids, else None. Same rule as r6/trace_context.py; this app does not
    import r6."""
    if not isinstance(value, str):
        return None
    match = _TRACEPARENT.fullmatch(value.strip())
    if match is None or set(match["trace"]) == {"0"} or set(match["span"]) == {"0"}:
        return None
    return value.strip()


def _otel():
    try:
        from opentelemetry import context, propagate, trace
    except ImportError:
        return None
    return context, propagate, trace


def current_traceparent() -> str | None:
    """The traceparent of the span in progress, None when OpenTelemetry is
    absent or no valid span is active."""
    otel = _otel()
    if otel is None:
        return None
    try:
        carrier: dict[str, str] = {}
        otel[1].inject(carrier)
        return valid_traceparent(carrier.get("traceparent"))
    except Exception:  # noqa: BLE001 - tracing never fails a turn
        logger.warning("could not read the current trace context")
        return None


@contextlib.contextmanager
def _in_span(name: str, parent_carrier: str | None = None):
    """Run the block inside a span called `name`. Under `parent_carrier` when
    one is given, else under whatever span is current (or as a new root).
    Without OpenTelemetry, or if the span cannot be opened, the block runs
    untouched. Exceptions from the block propagate and end the span."""
    otel = _otel()
    if otel is None:
        yield
        return
    _context, propagate, trace = otel
    try:
        parent = (propagate.extract({"traceparent": parent_carrier})
                  if parent_carrier else None)
        span_cm = trace.get_tracer("careagents").start_as_current_span(
            name, context=parent)
        span_cm.__enter__()
    except Exception:  # noqa: BLE001 - tracing never fails a turn
        logger.warning("could not open the %s span", name)
        yield
        return
    try:
        yield
    except BaseException as exc:
        span_cm.__exit__(type(exc), exc, exc.__traceback__)
        raise
    else:
        span_cm.__exit__(None, None, None)


def span(name: str):
    """A span around the block, so there is a current span whose traceparent
    can be carried. The web process needs this: its framework may not be
    instrumented, in which case no span is current when a run is queued."""
    return _in_span(name)


def continue_trace(traceparent, name: str = "careagents.run"):
    """Run the block as a span under `traceparent`. With no valid carrier the
    block runs untouched (a span with no parent would start a new trace and
    hide that the carrier was missing)."""
    carrier = valid_traceparent(traceparent)
    return _in_span(name, carrier) if carrier else contextlib.nullcontext()
