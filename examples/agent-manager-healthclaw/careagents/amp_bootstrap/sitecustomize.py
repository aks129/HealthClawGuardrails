"""Loaded by Python at startup (this directory is on PYTHONPATH, see Dockerfile.amp).

Sets a tracer provider with the agent-run sampler, then runs amp-instrumentation's own bootstrap.
Traceloop adds its exporter to a provider that is already set, so everything amp-instrumentation
configures (endpoint, API key header, instrumentors) is unchanged.
"""
import os

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider

from careagents_amp_sampler import agent_runs

_attrs = {"service.name": os.getenv("OTEL_SERVICE_NAME") or "careagents"}
if os.getenv("AMP_AGENT_VERSION"):
    _attrs["agent-manager/agent-version"] = os.environ["AMP_AGENT_VERSION"]
trace.set_tracer_provider(TracerProvider(resource=Resource.create(_attrs), sampler=agent_runs()))

import amp_instrumentation._bootstrap.sitecustomize  # noqa: E402,F401  initializes on import
