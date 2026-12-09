"""A model gateway that refuses on policy is a "blocked" turn, not a crash.

CareAgents can sit behind a gateway that applies guardrails to model traffic,
for example WSO2 Agent Manager's AI gateway (examples/agent-manager-healthclaw).
Before this change a refusal surfaced as the generic failure, and one shape of
it as an unhandled TypeError:

* request-side block: HTTP 422, body below. The SDK raised an APIStatusError,
  the adapter made it a plain LLMError (cause `model_other`), and the person
  read "Something went wrong on our side."
* response-side block in front of Anthropic's API: HTTP 200 with the same kind
  of body in place of a message. The SDK returned a Message whose `content` is
  None, and `for block in resp.content` raised TypeError: cause `internal`,
  and on the streamed-chat path, an uncaught exception.

The bodies below are captured from a live Agent Manager gateway (the 422
shapes on 2026-11-23, the 200 shape from the same gateway in front of
api.anthropic.com on 2026-11-24; the captures are in the PR's evidence). They are
served by a local HTTP server and read by the real Anthropic SDK, so the SDK's
own parsing is part of what is tested. The reason text in them is synthetic:
the live bodies quoted the regex that matched.

What this does not show: the guardrails themselves (that is the gateway's),
or a gateway other than Agent Manager's. Other gateways need their own
captured body added here.

Synthetic data only.
"""

from __future__ import annotations

import json
import logging
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import pytest

from careagents import agent, beta, causes, funnel, llm
from tests.test_careagents_failure_causes import (  # noqa: F401
    _failed_turn, _today, cfg, owner_mail, svc)

pytestmark = pytest.mark.extension

# Captured shapes (reason text replaced; keys, nesting and types as received).
REQUEST_BLOCK = {
    "message": {
        "action": "GUARDRAIL_INTERVENED",
        "actionReason": "Violation of regular expression detected.",
        "assessments": "CANARY-ASSESSMENT-4417 quoted the user's words",
        "direction": "REQUEST",
        "interveningGuardrail": "regex-guardrail"},
    "type": "REGEX_GUARDRAIL"}
RESPONSE_BLOCK = {
    "message": {
        "action": "GUARDRAIL_INTERVENED",
        "actionReason": "Violation of regular expression detected.",
        "assessments": "CANARY-ASSESSMENT-4417 quoted the model's words",
        "direction": "RESPONSE",
        "interveningGuardrail": "regex-guardrail"},
    "type": "REGEX_GUARDRAIL"}
PLAIN_MESSAGE = {
    "id": "msg_01", "type": "message", "role": "assistant",
    "model": "claude-haiku-5-5", "stop_reason": "end_turn",
    "content": [{"type": "text", "text": "Hello."}],
    "usage": {"input_tokens": 3, "output_tokens": 2}}


@pytest.fixture
def gateway():
    """A local server that answers POSTs with (status, body); yields a
    function to start one and a list of what it was asked."""
    servers = []

    def start(status, body):
        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):  # noqa: N802
                self.rfile.read(int(self.headers["content-length"]))
                data = json.dumps(body).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *_a):
                pass
        server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        servers.append(server)
        return SimpleNamespace(
            provider="anthropic", anthropic_api_key="k",
            anthropic_base_url=f"http://127.0.0.1:{server.server_port}",
            anthropic_model="claude-haiku-5-5", anthropic_max_tokens=16,
            anthropic_effort="low", anthropic_oauth_token="", routing=False,
            run_deadline_seconds=20)
    yield start
    for server in servers:
        server.shutdown()


def _ask(cfg_):
    return llm.complete(cfg_, "system", [{"role": "user", "content": "hi"}],
                        [])


# --- the Anthropic path through the real SDK ---------------------------------

def test_a_422_request_block_is_a_policy_block_not_a_plain_error(gateway):
    """MUTATION: drop the gateway_block check in _anthropic_call's except
    -> LLMError, not LLMPolicyBlocked -> red."""
    with pytest.raises(llm.LLMPolicyBlocked) as info:
        _ask(gateway(422, REQUEST_BLOCK))
    assert info.value.direction == "REQUEST"
    assert info.value.status == 422
    assert causes.cause_of(info.value) == "model_policy"


def test_a_200_response_block_is_a_policy_block_not_a_type_error(gateway):
    """The #24 shape. MUTATION: drop the `content is None` branch -> the
    TypeError comes back -> red."""
    with pytest.raises(llm.LLMPolicyBlocked) as info:
        _ask(gateway(200, RESPONSE_BLOCK))
    assert info.value.direction == "RESPONSE"
    assert causes.cause_of(info.value) == "model_policy"


def test_a_block_under_another_4xx_status_is_still_a_block(gateway):
    # The gateway chose 422 here; the body decides, not the number.
    with pytest.raises(llm.LLMPolicyBlocked):
        _ask(gateway(446, REQUEST_BLOCK))


def test_a_422_without_the_guardrail_body_is_an_ordinary_error(gateway):
    """Control: 422 alone is not a policy block. A malformed request is our
    defect, and calling it a policy block would hide it.
    MUTATION: classify on status 422 alone -> red."""
    body = {"type": "error", "error": {"type": "invalid_request_error",
                                       "message": "messages: field required"}}
    with pytest.raises(llm.LLMError) as info:
        _ask(gateway(422, body))
    assert not isinstance(info.value, llm.LLMPolicyBlocked)
    assert causes.cause_of(info.value) == "model_other"


@pytest.mark.parametrize("message", [
    {"direction": "REQUEST"},                       # no action
    {"action": "NONE", "direction": "REQUEST"},     # some other action
    "GUARDRAIL_INTERVENED",                         # not an object
])
def test_only_the_intervened_action_makes_a_block(gateway, message):
    """MUTATION: drop the `action` comparison in gateway_block -> red."""
    body = {"message": message, "type": "REGEX_GUARDRAIL"}
    with pytest.raises(llm.LLMError) as info:
        _ask(gateway(422, body))
    assert not isinstance(info.value, llm.LLMPolicyBlocked)


def test_a_5xx_carrying_the_block_body_is_not_a_policy_block(gateway):
    # A server fault is retried by the SDK and classified as transient; only
    # a 4xx refusal is a decision.
    with pytest.raises(llm.LLMTransient):
        _ask(gateway(500, REQUEST_BLOCK))


def test_a_model_reply_that_mentions_the_words_is_not_a_block(gateway):
    """Control against forging: the action text inside a real message."""
    said = dict(PLAIN_MESSAGE, content=[{
        "type": "text",
        "text": "The gateway code is GUARDRAIL_INTERVENED, I was told."}])
    turn = _ask(gateway(200, said))
    assert "GUARDRAIL_INTERVENED" in turn.text


def test_an_ordinary_reply_still_works(gateway):
    assert _ask(gateway(200, PLAIN_MESSAGE)).text == "Hello."


def test_a_200_with_no_content_and_no_block_is_an_error_not_a_type_error(
        gateway):
    with pytest.raises(llm.LLMError) as info:
        _ask(gateway(200, {"type": "message", "role": "assistant"}))
    assert not isinstance(info.value, llm.LLMPolicyBlocked)


# --- the OpenAI-compatible path ----------------------------------------------

class _OpenAICfg:
    provider = "openai"
    openai_base = "https://provider.invalid/v1"
    openai_api_key = "k"
    openai_model = "m"


class _Resp:
    headers: dict = {}

    def __init__(self, status, body):
        self.status_code = status
        self._body = body

    def json(self):
        return self._body


@pytest.mark.parametrize("status,body,direction", [
    (422, REQUEST_BLOCK, "REQUEST"),
    (422, RESPONSE_BLOCK, "RESPONSE"),
    (200, RESPONSE_BLOCK, "RESPONSE"),
])
def test_the_openai_path_reads_the_same_block(monkeypatch, status, body,
                                              direction):
    monkeypatch.setattr(llm.requests, "post",
                        lambda *a, **k: _Resp(status, body))
    with pytest.raises(llm.LLMPolicyBlocked) as info:
        llm.complete(_OpenAICfg(), "s", [{"role": "user", "content": "hi"}],
                     [])
    assert info.value.direction == direction


def test_a_blocked_openai_call_is_not_retried(monkeypatch):
    calls = []

    def post(*a, **k):
        calls.append(1)
        return _Resp(429, REQUEST_BLOCK)
    monkeypatch.setattr(llm.requests, "post", post)
    monkeypatch.setattr(llm._time_mod, "sleep", lambda _s: None)
    with pytest.raises(llm.LLMPolicyBlocked):
        llm.complete(_OpenAICfg(), "s", [{"role": "user", "content": "hi"}],
                     [])
    assert calls == [1], "the same call would be blocked again"


# --- what the person reads, what is logged, what is counted ------------------

def test_the_person_reads_a_policy_sentence_not_the_generic_failure():
    exc = llm.LLMPolicyBlocked("x", 422, "REQUEST")
    text = agent.failure_text(exc)
    assert text == agent.POLICY_BLOCKED_TEXT
    assert text != agent.GENERIC_FAILURE_TEXT
    assert "our side" not in text
    assert not causes.needs_owner(exc)


def test_a_blocked_chat_turn_end_to_end(cfg, svc, monkeypatch, owner_mail):  # noqa: F811
    """Through the real chat route and worker path, counted under its own
    cause, no owner email, and the gateway's reason text nowhere.
    MUTATION: remove the LLMPolicyBlocked branch in agent.failure_text
    -> the generic sentence is shown -> red."""
    exc = llm.LLMPolicyBlocked("blocked", 422, "REQUEST")
    frames, fake = _failed_turn(cfg, svc, monkeypatch, exc, "gw-block")
    errors = [f for f in frames if f["type"] == "error"]
    assert errors[-1]["text"] == beta.with_911(agent.POLICY_BLOCKED_TEXT)
    assert owner_mail == []
    today = _today(svc)
    assert today["chat_error"] == 1 and today["model_policy"] == 1
    assert "CANARY-ASSESSMENT-4417" not in json.dumps(frames)


def test_the_log_line_has_status_and_direction_never_the_reason(
        gateway, caplog):
    with caplog.at_level(logging.WARNING, logger="careagents.llm"):
        with pytest.raises(llm.LLMPolicyBlocked):
            _ask(gateway(422, REQUEST_BLOCK))
    assert "direction=REQUEST" in caplog.text and "422" in caplog.text
    assert "CANARY-ASSESSMENT-4417" not in caplog.text
    assert "regex" not in caplog.text


def test_the_cause_fits_the_funnel_column():
    assert "model_policy" in funnel.CHAT_ERROR_CAUSES
    assert len("model_policy") <= 24
