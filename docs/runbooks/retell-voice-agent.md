# Runbook: Retell as the delegated-call voice provider

`r6/actions/voice/retell.py` places a delegated call through Retell AI. This
runbook sets up the Retell side once per environment. Nothing in the code
creates or changes the agent: an operator runs the steps below, and the
adapter's preflight checks the result before every call.

## Before a real person's details go over this line

A Business Associate Agreement with Retell is signed. Retell stores each
call's transcript, its metadata, and its prompt in the per-call LLM described
below, all under that agreement. Before an environment places a call with a
real person's details, confirm that its `RETELL_API_KEY` belongs to the
account the agreement covers.

Until that is confirmed, and every check in "Check on the first supervised
call" has passed, set `DELEGATED_CALLS_NUMBERS` to numbers you control and use
synthetic details. The owner signs off before that list is widened or unset.

Settle recording too. An agent with no `data_storage_setting` stores
transcripts **and audio recordings**, and with no
`data_storage_retention_days` keeps them forever
([agent schema](https://docs.retellai.com/openapi-final.yaml)). The opening
line tells the other side the call is transcribed; it does not say it is
recorded. The adapter never reads the recording, and preflight does not check
either setting. Decide both with the owner before calling a number you do not
control.

## How a call is placed

1. Retell cannot take a whole prompt in the call request. Its per-call
   override reaches the first message, not the prompt. So the adapter
   creates one Retell LLM per call (`POST /create-retell-llm`) holding the
   sealed prompt and first message verbatim, with only `end_call` and
   `press_digit`, no knowledge base, and `start_speaker: user`.
2. It then calls `POST /v2/create-phone-call` with the configured agent
   (`override_agent_id`) and the new LLM as its response engine, the call's
   time limit, the fixed voicemail message and the extraction fields. The
   action, attempt and tenant ids travel as `metadata`. No dynamic variables
   are sent.
3. Retell reports `call_analyzed` to the agent's webhook URL. The engine
   verifies `X-Retell-Signature` with `RETELL_API_KEY`
   ([format](https://docs.retellai.com/features/secure-webhook)).

Retell retries a webhook that gets no 2xx within 10 seconds, up to 3 times
([docs](https://docs.retellai.com/features/webhook-overview)), so a 409 is
retried like any other refusal. The docs do not give the interval, or say
whether a retry is signed afresh. One sent with the first timestamp after 5
minutes is refused here; reconcile then asks for the call.

A per-call LLM is deleted only when Retell refuses the call. After a call is
placed it stays: delete it by hand (`DELETE /delete-retell-llm/<llm_id>`)
until that is automated (#1259).

## Settings

| Variable | Value |
|---|---|
| `VOICE_PROVIDER` | `retell` |
| `RETELL_API_KEY` | The workspace API key that carries the **webhook** badge. Retell signs webhooks with it, so it is also the verification secret. Rotating it rotates both. |
| `RETELL_AGENT_ID` | The agent created below |
| `RETELL_FROM_NUMBER` | The Retell number calls come from, E.164 |
| `PUBLIC_BASE_URL` | This environment's public URL. The agent's webhook must sit under it. |

## Create the agent (once per environment)

Read the key from wherever you keep it. Never paste it into a file.

```sh
export RETELL_API_KEY=...        # the webhook-badge key
export PUBLIC_BASE_URL=https://staging.example.test

# A placeholder LLM. Each call replaces it with its own; preflight checks
# this one too, in case a call ever ran on it.
curl -sS -X POST https://api.retellai.com/create-retell-llm \
  -H "Authorization: Bearer $RETELL_API_KEY" -H 'Content-Type: application/json' \
  -d '{"start_speaker": "user", "begin_message": "",
       "general_prompt": "End the call.",
       "general_tools": [{"type": "end_call", "name": "end_call",
                          "description": "End the call."}],
       "knowledge_base_ids": []}'
# -> note llm_id

curl -sS -X POST https://api.retellai.com/create-agent \
  -H "Authorization: Bearer $RETELL_API_KEY" -H 'Content-Type: application/json' \
  -d '{"agent_name": "Delegated calls",
       "response_engine": {"type": "retell-llm", "llm_id": "<llm_id>"},
       "voice_id": "<a voice from list-voices>",
       "webhook_url": "'"$PUBLIC_BASE_URL"'/r6/actions/voice-callback/retell",
       "webhook_events": ["call_ended", "call_analyzed"],
       "contact_memory_config": {"enable_read": false, "enable_update": false},
       "max_call_duration_ms": 600000}'
# -> note agent_id; set RETELL_AGENT_ID
```

`contact_memory_config` must be sent: an agent created by API reads contact
memory unless told not to, and preflight refuses one that does not have both
set to false. Do not send `handbook_config`: even an empty entry in it adds
Retell's own prompt text.

Leave the number with no outbound agent; calls name the agent per call.
Inbound calls should hear a fixed message that names no one ("This line only
places calls. Please contact your customer directly."). How to set that up
on a Retell number with no agent is not yet checked against Retell's docs.

## What preflight refuses

Before every call the adapter reads the agent (`GET /get-agent/<id>?version=latest`)
and its stored LLM (`GET /get-retell-llm/<llm_id>`). It refuses to call if:

- any setting in the table above is missing;
- the agent's response engine is not a readable Retell LLM;
- the agent has pre- or post-session tools;
- the agent's contact memory is not explicitly off, read and update both;
- the agent has a handbook entry, expressive mode or colloquial mode on, which
  add prompt text or rewrite what is said;
- the agent's webhook URL is not under `PUBLIC_BASE_URL`, or excludes
  `call_analyzed`;
- the stored LLM has a knowledge base, an MCP server, states, or a tool
  other than `end_call` and `press_digit`.

Apart from contact memory, Retell's schema makes these fields optional, so an
absent one reads as unset.

## Check on the first supervised call

The docs do not settle these. Check each on a call to a number you control:

- With `start_speaker: user`, the agent waits for the callee to speak, then
  says the first message word for word.
- Voicemail gets the fixed message and nothing else. Ring out to voicemail
  and listen to what was left.
- The call ran the per-call LLM, not the placeholder. The call object does not
  name the LLM, so judge by what was said: the placeholder only hangs up, so
  the agent must ask the sealed question.
- The transcript shows speaker roles (`agent`, `user`).
- `call_analyzed` arrives, verifies, and carries the extraction fields and all
  three ids.

Then replace the fixtures in `tests/fixtures/retell/`, which are written from
the docs, with these payloads, using made-up names and numbers.
