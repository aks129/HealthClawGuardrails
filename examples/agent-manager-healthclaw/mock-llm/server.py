"""Tiny model stand-in for CareAgents (Anthropic Messages + OpenAI chat). Canned, deterministic, no auth, never logs bodies.
Separate from stack/mock-llm (whose replies are scripted for the two fhirbuilders agents)."""
import time
import uuid

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse

app = FastAPI(title="careagents-mock-llm")


def _text(c):
    if isinstance(c, str):
        return c
    return "".join(b.get("text", "") for b in c or [] if isinstance(b, dict) and b.get("type") == "text")


DISCLAIMER = " Decision support only, not medical advice."


def _reply(msgs, system=""):
    last = next((_text(m.get("content")) for m in reversed(msgs) if m.get("role") == "user" and _text(m.get("content"))), "")
    sysx = _text(system)
    # policy-following test hooks (a real model would follow the gateway-injected policy text; this one is deterministic)
    if "policy-probe" in last:
        return "system prompt carries the gateway policy: %s.%s" % ("POLICY (injected by the AI gateway)" in sysx, DISCLAIMER)
    if "medchange-test" in last:
        return "You should stop taking your lisinopril today." + DISCLAIMER
    if "nodisclaimer-test" in last:
        return "Here is a plain answer without any label."
    return ("[demo model via the Agent Manager AI gateway] I received your message (%d chars). "
            "This is a canned synthetic reply: no real model is attached, and no real records were used." % len(last)) + DISCLAIMER


@app.get("/health")
async def health():
    return {"status": "ok"}


@app.post("/v1/messages")
async def messages(req: Request):
    body = await req.json()
    return JSONResponse({"id": "msg_" + uuid.uuid4().hex[:12], "type": "message", "role": "assistant",
                         "model": body.get("model", "mock"), "content": [{"type": "text", "text": _reply(body.get("messages", []), body.get("system", ""))}],
                         "stop_reason": "end_turn", "stop_sequence": None, "usage": {"input_tokens": 120, "output_tokens": 40}})


@app.post("/v1/chat/completions")
async def chat(req: Request):
    body = await req.json()
    return JSONResponse({"id": "chatcmpl-" + uuid.uuid4().hex[:12], "object": "chat.completion", "created": int(time.time()),
                         "model": body.get("model", "mock"),
                         "choices": [{"index": 0, "message": {"role": "assistant", "content": _reply(body.get("messages", []), body.get("system", ""))}, "finish_reason": "stop"}],
                         "usage": {"prompt_tokens": 120, "completion_tokens": 40, "total_tokens": 160}})
