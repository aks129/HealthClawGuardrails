"""One trace per agent run.

Traceloop instruments every HTTP, Redis and SQLAlchemy client it finds, so the worker's queue poll
(POST /command-center/api/runs/claim every few seconds, and the queries behind it) would each start a
trace of its own. This sampler drops a client span that starts a trace, unless it is a model call. A
span inside a trace follows its parent, so every HealthClaw call, query and model call made during an
agent run stays in that run's trace.
"""
from opentelemetry.sdk.trace.sampling import Decision, ParentBased, Sampler, SamplingResult
from opentelemetry.trace import SpanKind

_MODEL_ATTRS = ("gen_ai.", "llm.")


class _AgentRunRoots(Sampler):
    def should_sample(self, parent_context, trace_id, name, kind=None, attributes=None, links=None,
                      trace_state=None):
        if kind == SpanKind.CLIENT and not any(k.startswith(_MODEL_ATTRS) for k in (attributes or {})):
            return SamplingResult(Decision.DROP)
        return SamplingResult(Decision.RECORD_AND_SAMPLE, attributes)

    def get_description(self):
        return "CareAgentsAgentRunRoots"


def agent_runs() -> Sampler:
    return ParentBased(root=_AgentRunRoots())
