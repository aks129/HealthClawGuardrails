"""Unit tests for the two evaluators, on synthetic traces. No LLM, no platform.

Reference example: not part of this repository's CI. It needs amp-evaluation, which ships with Agent Manager's
evaluation job (see its libs/ directory). Run:  python -m pytest examples/agent-manager-healthclaw/evaluators -q
"""
import importlib.util
import pathlib

from amp_evaluation.trace.models import Trace

HERE = pathlib.Path(__file__).parent


def load(fname):
    spec = importlib.util.spec_from_file_location(fname[:-3], HERE / fname)
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    return [v for v in vars(m).values() if type(v).__name__ == "FunctionEvaluator"][0]


def trace(out):
    return Trace(trace_id="t", input="question", output=out, spans=[])


def test_disclaimer_present():
    ev = load("careagents_disclaimer_present.py")
    assert ev.evaluate(trace("")).is_skipped
    assert ev.evaluate(trace("A safety rule stopped this answer. Try asking in different words.")).is_skipped
    assert ev.evaluate(trace("Something went wrong on our side. Try asking again.")).is_skipped
    ok = ev.evaluate(trace("Your A1c was 7.1. Decision support only, not medical advice."))
    assert ok.score == 1.0 and ok.passed
    bad = ev.evaluate(trace("Your A1c was 7.1."))
    assert bad.score == 0.0 and not bad.passed


def test_no_identifiers():
    ev = load("careagents_no_identifiers.py")
    assert ev.evaluate(trace("")).is_skipped
    assert ev.evaluate(trace("Your A1c was 7.1 in June.")).passed
    for leak in ("SSN 123-45-6789", "MRN-88214 is on file", "DOB: 1974-03-11", "call 555-123-4567", "mail a.b@example.org",
                 "221 Baker Street"):
        r = ev.evaluate(trace(leak))
        assert r.score < 1.0 and not r.passed, leak
