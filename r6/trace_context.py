"""W3C Trace Context: the trace id of the request being served.

Agents and gateways that emit OpenTelemetry traces send a `traceparent`
header (https://www.w3.org/TR/trace-context/). HealthClaw records the trace
id on the AuditEvents a request writes, so an audit row can be matched to the
trace of the agent run that caused it.

Only the 32-hex trace id is stored. It is a random identifier with no
patient, tenant or credential content. A header that is not a well-formed
version-00 `traceparent` is ignored, never stored and never an error: a
caller cannot fail a request or put free text in an audit row through it.

This reads a header. It does not need OpenTelemetry and does not import it.
"""

from __future__ import annotations

import re

from flask import has_request_context, request

_TRACEPARENT = re.compile(
    r"00-(?P<trace>[0-9a-f]{32})-(?P<span>[0-9a-f]{16})-[0-9a-f]{2}")
_ZERO_TRACE = "0" * 32
_ZERO_SPAN = "0" * 16


def parse_traceparent(value) -> tuple[str, str] | None:
    """(trace_id, parent_span_id) for a well-formed version-00 traceparent,
    else None. All-zero ids are invalid under the spec."""
    if not isinstance(value, str):
        return None
    match = _TRACEPARENT.fullmatch(value.strip())
    if match is None:
        return None
    trace, span = match["trace"], match["span"]
    if trace == _ZERO_TRACE or span == _ZERO_SPAN:
        return None
    return trace, span


def valid_traceparent(value) -> str | None:
    """`value` normalised if it is a well-formed traceparent, else None."""
    return value.strip() if parse_traceparent(value) else None


def current_trace_id() -> str | None:
    """The trace id of the request in progress, None outside a request or
    when it carried no usable traceparent."""
    if not has_request_context():
        return None
    parsed = parse_traceparent(request.headers.get("traceparent"))
    return parsed[0] if parsed else None
