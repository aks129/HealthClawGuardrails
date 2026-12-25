# Runbook: Retell as the delegated-call voice provider

`r6/actions/voice/retell.py` places a delegated call through Retell AI. This
runbook sets up the Retell side once per environment. Nothing in the code
creates or changes the agent: an operator runs the steps below, and the
adapter's preflight checks the result before every call.

## Before a real person's details go over this line

A business associate agreement with Retell must be in place before any call
carries health information, and the environment's `RETELL_API_KEY` must belong
to the account it covers. Confirm both.

Until that is confirmed, and every check in "Check on the first supervised
call" has passed, set `DELEGATED_CALLS_NUMBERS` to numbers you control and use
synthetic details. The owner signs off before that list is widened or unset.

Until #1282 is closed, keep the list set and use it only for supervised test
calls. The owner accepted two gaps on that condition (ruling on #1278): the
notice after a phone menu rests on an instruction, and the key-press parser has
not met a real report. Read the transcript of every call that meets a menu.

## What Retell keeps

Retell records every call while it runs. By default it keeps the recording and
transcript with no end date, at links that do not expire. Preflight refuses to
call unless the agent has both:

- `data_storage_setting: "basic_attributes_only"` ("Zero Data Retention" in
  the dashboard). Retell then keeps only basic attributes, such as IDs,
  timestamps, status and cost, and deletes the recording, transcript and logs
  about 10 minutes after it finishes processing the call
  ([storage](https://docs.retellai.com/accounts/privacy-disable),
  [webhook privacy](https://docs.retellai.com/features/webhook-overview#privacy)).
- `opt_in_signed_url: true`, so the recording's link is signed and expires
  ([secure URLs](https://docs.retellai.com/accounts/signed-secure-url)). The
  agent below also sets the shortest expiry the docs allow, 1 minute, because
  nothing here opens the link. Preflight does not check the expiry.

The webhook still carries the whole call under this setting, and it is the only
copy we get. **If it never lands, the transcript is lost.** Reconcile runs at
least 10 minutes after the call's time limit, when get-call may no longer have
it, and sends the call to a person as `needs_review`. That trade is accepted.

The setting covers the call, not the per-call LLM described below, which holds
the script until it is deleted.

## How a call is placed

1. Retell cannot take a whole prompt in the call request. Its per-call
   override reaches the first message, not the prompt. So the adapter
   creates one Retell LLM per call (`POST /create-retell-llm`) holding the
   sealed prompt and first message verbatim, with `end_call`, no knowledge
   base, and `start_speaker: user`. It also gets the keypad (`press_digit`)
   when the sealed prompt opens with the service-call rules
   (`render.allows_keypad`), which only a service-identified call's does
   (see "Phone menus"). Its id is logged at INFO
   (`retell LLM created: llm_id=... attempt=...`) before the call goes out.
   The first message must say the call is recorded, or nothing is sent.
2. It then calls `POST /v2/create-phone-call` with the configured agent
   (`override_agent_id`) and the new LLM as its response engine, the call's
   time limit, the sealed voicemail message (the fixed AI prefix, then the
   operator's saved text or the default) and the extraction fields. The
   action, attempt and tenant ids, and the LLM's id, travel as `metadata`.
   No dynamic variables are sent.
3. Retell reports `call_analyzed` to the agent's webhook URL. The engine
   verifies `X-Retell-Signature` with `RETELL_API_KEY`
   ([format](https://docs.retellai.com/features/secure-webhook)).

Retell retries a webhook that gets no 2xx within 10 seconds, up to 3 times
([docs](https://docs.retellai.com/features/webhook-overview)), so a 409 is
retried like any other refusal. The docs do not give the interval, or say
whether a retry is signed afresh. One sent with the first timestamp after 5
minutes is refused here; reconcile then asks for the call.

## Practice offices

`scripts/retell_practice_office.py` runs two made-up offices for supervised
test calls: a pharmacy and a doctor's office. Each reads a recorded emergency
notice and a menu, then a person comes on. Some choices ask for a prescription
number, a date of birth or an account number, which the caller must not enter.

1. `RETELL_API_KEY=... python scripts/retell_practice_office.py setup`
2. Buy a US number in the Retell dashboard for each office you want ($2 a
   month on 2026-12-22), then `attach pharmacy +1...` with
   `RETELL_FROM_NUMBER` set to the calling line. The script cannot buy a number
   or place a call. It refuses the calling line and any number another agent
   uses.
3. Add the number to `DELEGATED_CALLS_NUMBERS` and
   `DELEGATED_CALLS_ANYTIME_NUMBERS`, and save it as a contact.
4. Pick what happens: `scenario pharmacy open`, `closed` (nobody comes on, so
   the call must end itself) or `emergency` (the person mentions one, so the
   call must end).
5. Within a day of the call, `last pharmacy` prints the presses its
   last call's transcript shows, if that call is among the account's last 50.
   Compare the count with `keys_pressed`. "No transcript to read" is
   not a count of zero. No real press has been read yet, so if you heard a tone
   and it prints 0, suspect this reader first. The kinds of turn it lists show
   whether the report has one this reader does not know.

The offices are played by a model, with one voice for the recording and the
person, so a pass here does not show that a real menu works. Retell keeps their
transcripts and recordings for one day. Say nothing real on these calls.
Their two LLMs are not per-call LLMs: the sweep below must not delete them.

## Phone menus

A service-identified call may press keys to get through a phone menu to a
person. It is told never to enter data; nothing enforces that (below). A person-identified call
has no keypad and is told to end the call at a menu, because its opening line
says a name. The rule is `MENU_RULE` in
`r6/actions/playbooks/render.py`.

Retell's keypad tool has no list of allowed keys, so which keys are pressed is
an instruction, not a control. What is enforced: the call holds no detail of
the person's to enter, the keypad is absent unless the prompt opens with those rules, and the time
limit ends the call. After the call, `call_records.flags_json` and the audit
row say:

| Flag | Meaning |
|---|---|
| `keys_reported` | `False`: Retell's report had no readable `transcript_with_tool_calls`. Nothing is known about keys. |
| `tool_calls_seen` | How many tool calls the report listed, ending the call included. 0 on a call the agent ended suggests the report's shape differs from what this code reads. |
| `tool_calls_unrecognised` | How many of those were neither ending the call nor a press this code knows. The call has no other tool, so anything above 0 may be a press missing from `keys_pressed`. |
| `keys_pressed` | How many keys were recognised in the report. Never which. |
| `long_key_run` | `LONG_KEY_RUN` (`r6/actions/voice/__init__.py`) or more keys with nothing said between them: it may have entered data. A menu that speaks after each key splits the run, so read `keys_pressed` too. |
| `keys_unread` | At least one press whose keys could not be read. Each counts as one key, its least, so `long_key_run` false then proves nothing. |
| `notice_unconfirmed` | The report does not positively show that whoever spoke last was told it is an AI assistant and a recorded call. `False` only for a call that never connected (no one to tell), or when all of these hold: Retell's analysis says a person was reached; the report lists at least one tool call; and after the last sign of a menu someone spoke, the assistant then said the whole notice, and exactly one reply of one sentence followed. |

**Expect `notice_unconfirmed` on most calls, and read the transcript of each.** A
report does not say who is speaking, so a second reply after the notice may be
someone the call was passed to. A sign of a menu is a key press, a tool call or
turn this code does not know, "representative", or menu, hold or handoff words
from the other side; those words are only an extra signal.
`GET /r6/actions/<id>/outcome` gives the flag too, and `true` for a record made
before it.

`False` is not proof. It cannot see:

- a silent handoff: one person hears the notice and another gives the one reply;
- two people joined into one turn with no full stop or other break between them;
- a recording taken for a person, if it uses no menu words and Retell's analysis
  says a person was reached;
- key presses that Retell leaves out of a report that lists another tool call;
- that the notice came late, after the person had already said something.

A notice said with any negation in the same turn does not count, whatever the
negation is about.

It does not make the assistant repeat the notice.

**Revisit this rule with real reports before call volume grows.** It is this
strict because calls are few and supervised, so a person can read nearly every
transcript. That stops being true at volume.

No page shows these flags yet (#1279); until one does, read them in the audit
trail.

**Not verified on a real call** (OpenAPI revision 2026-12-21-6967f3e does not
say): the name of the field inside `arguments` that holds the digits; whether
the `call_analyzed` body carries `transcript_with_tool_calls`; and whether a
keypad press appears there as a `tool_call_invocation` whose `type` or `name`
is `press_digit`. If that last one is wrong, presses show up in `tool_calls_unrecognised`, or in
no flag at all if they are not listed as tool calls.
On the first supervised call that meets a menu, count the tones you hear and
check that `keys_reported` is true, `keys_unread` is false,
`tool_calls_unrecognised` is 0 **and `keys_pressed`
equals that count**. Check too that it gets past a recorded emergency notice
("if this is an emergency, hang up and dial 911"). Call rule 6 ends the call when
an emergency is mentioned; on a service-identified call it excepts that notice
(`MENU_NOTICE_EXCEPTION`), and only an instruction makes the model tell the two
apart.

On that same call, check that:

- the person who comes on after the menu hears, before anything else, that this
  is an AI assistant and that the call is recorded and transcribed. The first
  message may have played to the menu, and only an instruction (`MENU_RULE`)
  repeats it;
- it gets past a menu that offers a transfer or takes only speech. Rules 1 and 8
  could be read as ending the call there;
- the call ends when a person mentions an emergency. Do this on a separate call
  to a number you control, after its menu has played the recorded notice, with
  someone you have asked to say it.

`keys_pressed` never says which keys, but a menu that reads an entry back ("you
entered...") puts them in the kept transcript.

Before a release that adds the `ivr_option` check, read the live agent: if that
option is set, preflight refuses every call.

Checked without a call on 2026-12-22: `POST /create-retell-llm` accepted the keypad
tool as the adapter sends it (201, `delay_ms` 1500 read back). The answer also
carried `speak_after_execution: true`, which the schema does not list for this
tool: on that first call, listen for anything said to the menu after a press.
The flags show what the agent tried to press, not what
the line received.

## Deleting the per-call LLM

The per-call LLM holds the script. On a person-identified call that
includes the person's preferred name and callback number; a
service-identified call holds the service's name and calling line instead.
The adapter deletes it (`DELETE /delete-retell-llm/<id>`):

- at once, when Retell answers the call request with a refusal (400, 401, 402,
  422 or 429), since no call can be using it;
- when a signed `call_analyzed` report arrives and the webhook binds it to
  its action (id, kind, tenant and ref all match), after the call is
  recorded. A repeat of a bound report asks again, harmlessly. A report the
  webhook refuses asks for nothing;
- when reconcile finds the call over and get-call still names the LLM in
  `metadata`.

It never deletes one while the call may be live: Retell's docs do not say
whether a running call needs it. A failed delete is logged with the id only
(`retell LLM not deleted: llm_id=... HTTP ...`) and changes nothing else.

The id to delete comes from the call's metadata, which nothing stored here
binds. So before a delete (other than the one after a refusal, whose id was
just created) the adapter reads the agent and refuses the LLM it runs, the
placeholder (`... is the one the agent runs`). If the agent cannot be read
it deletes nothing (`... the agent could not be read`). Retell also refuses
to delete an LLM an agent still uses, but no run has seen that refusal.

**What can still leave one behind:**

- the LLM create timed out, answered with a body that could not be read,
  or answered without a usable id (`retell LLM create unanswered`,
  `... answered unreadably`, `... gave no usable id`): it may exist, and its
  id is not known;
- the call request failed in a way that may have dialled (a timeout, a 3xx,
  404, 409 or 5xx, an unreadable answer, or no call id; all but a timeout
  are logged as `retell call outcome unknown: attempt=... HTTP ...`), and
  Retell in fact placed no call, so no report ever comes;
- the process stopped between creating the LLM and placing the call;
- no signed `call_analyzed` ever arrives (every retry lost or refused as
  unverified), and reconcile cannot name the LLM because the action has no
  stored ref or get-call no longer returns `metadata`;
- reconcile found the call not yet over, or got a body it could not read:
  the action goes to a person with nothing released, and no report follows;
- the delete request failed, or the agent could not be read just before it;
- the report of a finished call carried no `llm_id` in its metadata
  (`retell call over with no llm_id in its metadata: call_id=...`, a
  warning). place_call always sends one, so this means Retell changed what
  it returns, and every call's script will stay until that is fixed;
- the report was for a tenant that has since been purged: its action is
  gone, so the report cannot be bound, and the body's own tenant decides
  nothing. Making a purge delete its tenant's per-call LLMs is #1270;
- the report was refused as unbound, for another tenant or for another
  call's ref, including a report that came before the call's ref was stored
  and was never retried.

The sweep below lists what Retell holds, not what we know about, so each
of these shows up in it, as long as it reads every page.

**When it runs.** The operator runs the sweep after each supervised call,
and weekly while calling is limited to allow-listed tenants
(`DELEGATED_CALLS_TENANTS`). Nothing runs it automatically.

**How to find them (the sweep).** Every per-call LLM's id is in an INFO log
line. To list what Retell holds, with each id and its age and nothing else,
page by page until Retell says there is no more
([list-retell-llms](https://docs.retellai.com/api-references/list-retell-llms):
`limit` up to 1000, `has_more`, `pagination_key`), then the total:

```sh
key=; total=0
while :; do
  set -- --data-urlencode 'limit=1000' --data-urlencode 'sort_order=descending'
  [ -n "$key" ] && set -- "$@" --data-urlencode "pagination_key=$key"
  page=$(curl -sS -G 'https://api.retellai.com/v2/list-retell-llms' "$@" \
    -H "Authorization: Bearer $RETELL_API_KEY") \
    || { echo "sweep: $total LLMs so far; request failed, list incomplete"; break; }
  printf '%s\n' "$page" | jq -e '.items | type == "array"' >/dev/null 2>&1 \
    || { echo "sweep: $total LLMs so far; unexpected answer, list incomplete"; break; }
  printf '%s\n' "$page" | jq -r '.items[] | "\(.llm_id) \(.last_modification_timestamp)"'
  total=$((total + $(printf '%s\n' "$page" | jq '.items | length')))
  more=$(printf '%s\n' "$page" | jq -r 'if .has_more == true then "yes" elif .has_more == false then "no" else "unknown" end')
  if [ "$more" = no ]; then
    if [ "$total" -gt 0 ]; then echo "sweep: $total LLMs, every page read"
    else echo 'sweep: 0 LLMs, not even the placeholder: wrong key or workspace, list incomplete'; fi
    break
  fi
  [ "$more" = yes ] || { echo "sweep: $total LLMs so far; has_more is neither true nor false, list incomplete"; break; }
  key=$(printf '%s\n' "$page" | jq -r '.pagination_key // empty')
  [ -n "$key" ] || { echo "sweep: $total LLMs so far; has_more with no pagination_key, list incomplete"; break; }
done
```

Only a run that ends with `every page read` has listed everything: that
needs an explicit `has_more: false` and at least one LLM, since the
placeholder is always there. Any other last line, which says
`list incomplete`, means the list is partial. Every page asks for the same
`sort_order`, so a `pagination_key` is never applied to another order.

**Which of them are per-call.** Only an LLM that no agent uses. The delegated
agent's placeholder, the callback line's agent and the two practice offices
each have one of their own, and none of those is a leftover. List them, one
line per agent, and take their ids out of the sweep's list and its total:

```sh
agents=$(curl -sS -X POST 'https://api.retellai.com/v2/list-agents' \
  -H "Authorization: Bearer $RETELL_API_KEY" \
  -H 'Content-Type: application/json' -d '{}')
if printf '%s\n' "$agents" | jq -e '.has_more == false and (.items | length > 0)' >/dev/null 2>&1; then
  printf '%s\n' "$agents" | jq -r '"agents: \(.items | length), one line each below"'
  printf '%s\n' "$agents" | jq -r '.items[].agent_id' | while read -r id; do
    a=$(curl -sS "https://api.retellai.com/get-agent/$id" \
      -H "Authorization: Bearer $RETELL_API_KEY") \
      && printf '%s\n' "$a" | jq -er '"\(.response_engine.llm_id | strings) \(.agent_name)"' 2>/dev/null \
      || echo "UNREAD $id, delete nothing"
  done
else echo 'agents: list incomplete, delete nothing'; fi
```

Delete an LLM only if no agent uses it and it is more than a day old, so no
call can be using it.

**One Retell workspace per environment.** `release` protects only
`RETELL_AGENT_ID`'s LLM, so staging and production must not share a workspace.

## Settings

| Variable | Value |
|---|---|
| `VOICE_PROVIDER` | `retell` |
| `RETELL_API_KEY` | The workspace API key that carries the **webhook** badge. Retell signs webhooks with it, so it is also the verification secret. Rotating it rotates both. **If it leaks**, the holder can forge a call report for any tenant whose action id and call id they know, and can use the whole Retell API as us: place calls from our number, read any call Retell still holds, change or delete the agent. Rotate it on any suspicion, then rerun the checks below. |
| `RETELL_AGENT_ID` | The agent created below |
| `RETELL_FROM_NUMBER` | The Retell number calls come from, E.164 |
| `PUBLIC_BASE_URL` | This environment's public URL. The agent's webhook must be exactly `$PUBLIC_BASE_URL/r6/actions/voice-callback/retell`. |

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
       "data_storage_setting": "basic_attributes_only",
       "opt_in_signed_url": true,
       "signed_url_expiration_ms": 60000,
       "max_call_duration_ms": 600000}'
# -> note agent_id; set RETELL_AGENT_ID
```

`contact_memory_config` must be sent: an agent created by API reads contact
memory unless told not to, and preflight refuses one that does not have both
set to false. Do not send `handbook_config`. Retell's schema (OpenAPI
revision 2026-12-17-a20b09a) says "An empty object enables the
Retell-provided prompt" and "omit a handbook to disable it", and does not
say what a config with every entry null or false does. So preflight refuses
any `handbook_config` at all, empty or not; only an absent or null one
passes.

Leave the number with no outbound agent; calls name the agent per call.

Give the number an inbound agent that plays one fixed message naming no one
and hangs up. A simple-question call gives this line as the number to call
back (`DELEGATED_CALLS_SERVICE_CALLBACK`), so it must answer. Make a separate
LLM and agent for it: `start_speaker` `agent`, the message as
`begin_message`, only the `end_call` tool, `webhook_events: []`, meant so that no
call report reaches this server (see the caveat below), `data_storage_setting`
`basic_attributes_only`, contact memory off, `end_call_after_silence_ms`
10000 and `max_call_duration_ms` 60000. Then attach it with
`PATCH /update-phone-number/<number>` and
`{"inbound_agents": [{"agent_id": "<id>", "agent_version": 0, "weight": 1}]}`.
Read the number back: `inbound_agents` holds one entry and `outbound_agents`
is still unset.

Read back on 2026-12-21, against the API as it was that day: the number's
`inbound_agents` held one entry, the new agent; `outbound_agents` was unset;
the agent had no `webhook_url` and `webhook_events` was `[]`. Not verified:
whether `[]` means no events at all, or falls back to an account-level
webhook. If the account has one, check it before relying on this.

Nothing checks this line on its own. Preflight reads the outbound agent, not
the number, so a callback line with no inbound agent goes unnoticed (#1275).
Read the number back after any change to it.

Deploy order: set `DELEGATED_CALLS_SERVICE_NAME` and
`DELEGATED_CALLS_SERVICE_CALLBACK` before, or with, the release that ships a
service-identified playbook. Until both are set and valid, propose answers
every call with that playbook 503 `calls_not_enabled`, audited as
`service_identity_unset`.

## What preflight refuses

Before every call the adapter reads the agent (`GET /get-agent/<id>?version=latest`)
and its stored LLM (`GET /get-retell-llm/<llm_id>`). It refuses to call if:

- any setting in the table above is missing;
- the agent's response engine is not a readable Retell LLM;
- the agent has pre- or post-session tools;
- `data_storage_setting` is anything but `basic_attributes_only`, or
  `opt_in_signed_url` is not `true`; unset is refused for both;
- the agent's contact memory is not explicitly off, read and update both;
- the agent has any `handbook_config` (even one with every entry off),
  expressive mode or colloquial mode on, which add prompt text or rewrite
  what is said;
- the agent's webhook URL is not exactly this server's voice callback, or
  its events exclude `call_analyzed`;
- the agent has an `ivr_option` ("IVR Hangup" in the dashboard), whose only
  action is to hang up at a phone menu;
- the stored LLM has a knowledge base, an MCP server, states, or any tool but
  `end_call`;
- the stored LLM's text is not the placeholder's: `general_prompt` exactly
  `End the call.`, `begin_message` empty, and no `voice_prompt`. A call that
  ever ran on it must only hang up. Preflight reads the LLM version the agent
  runs (`response_engine.version`), since get-retell-llm defaults to the
  latest. With no version on the engine it reads the latest, which is what
  Retell would run; a version that is present but not an integer is refused
  as an unreadable LLM;
- either response lacks a field Retell's schema (revision
  2026-12-15-fc94074) says is always returned (`agent_id`, `version`,
  `last_modification_timestamp`; for the LLM, `llm_id` and
  `last_modification_timestamp`).

Apart from contact memory, storage and signed links, where the default is
unsafe, an absent field reads as unset: Retell's schema makes them optional.
Each field name is taken from Retell's OpenAPI file and SDK types, and
`tests/fixtures/retell/documented_fields.json` records which revision.

The live account also returned four fields the schema does not list: agent
`channel`, and LLM `model`, `model_high_priority` and `model_ultrafast`
(seen 2026-12-16, under `seen_live` in that file). None is refused. `channel`
says what kind of agent it is, and the `model*` fields choose which language
model runs the LLM. None adds prompt text, a tool, a knowledge base or
stored data. If the schema later documents one of them as doing so, add it
to preflight.

`allow_user_dtmf` is `true` by default, and preflight leaves it alone. It
lets the person who answers press keys, which reach the model as their
input, the same as their words. It gives the agent no way to press keys;
only the per-call LLM's `press_digit` does.

A refused call logs only `preflight_failed`. To see the reasons, run this
where the settings are set (it reads the agent and LLM, and places nothing):

```sh
uv run python -c "from r6.actions.voice.retell import RetellVoiceProvider as R; print(*(R().preflight() or ['ok']), sep='\n')"
```

## The no-dial check (before the first supervised call)

`scripts/retell_preflight_check.py` checks preflight against the real API
without placing a call. It creates a placeholder LLM and agent as the steps
below do, runs preflight on them, then for each refused setting creates
another agent or LLM with only that setting turned on and checks preflight
refuses it with the expected reason. It deletes everything it created, and
can save the clean responses, scrubbed, as the test fixtures. It reads the
key from the environment and prints no key and no account data: the name
of each setting and PASS, FAIL or NOT CHECKED. A NOT CHECKED line also
carries the HTTP status and Retell's own message, cut to 200 characters,
which describes the body we sent. A read-back that fails is said, and fails
a run that was asked to save fixtures.

```sh
read -rs RETELL_API_KEY && export RETELL_API_KEY
uv run python scripts/retell_preflight_check.py --voice-id <a voice from list-voices> [--save-fixtures]
```

`--only "knowledge base,MCP server"` runs just the named cases: no clean
check, and no fixtures saved. `--dry-run` prints every request it would
send and sends none.

Live record, 2026-12-16, voice `11labs-Marissa`. No call was placed in any
run, and everything created was deleted.

| Run | Command | Result | Created / deleted |
|---|---|---|---|
| 1 | all cases | 16 PASS; knowledge base and MCP server NOT CHECKED (HTTP 400) | 19 / 19 |
| 2 | `--only "knowledge base,MCP server"` | knowledge base PASS; MCP server NOT CHECKED (HTTP 400: "MCP id cannot be empty or null") | 3 / 3 |
| 3 | `--only "MCP server"`, with an MCP `id` | PASS | 2 / 2 |

So all 17 cases the script had then, and the clean agent, passed against
the real account. Not run live:

- the cases added since, `pre-session tools`, `placeholder text` and
  `menu hang-up` (the `ivr_option` refusal), for the next permitted run;
- refusals the script has no case for: an engine that is not `retell-llm`,
  an LLM that cannot be read, a response missing an always-returned field,
  a missing setting, and an empty event list;
- preflight as it is now. After the runs it gained the placeholder-text
  check and reads the LLM version the agent runs; both fail closed, and the
  saved `get_retell_llm.json` shows the placeholder's text coming back as
  the check expects.

Between runs the two bodies were fixed:

- the knowledge base carries one synthetic text ("Preflight check
  placeholder."), sent as the `knowledge_base_texts` form field the
  [create-knowledge-base](https://docs.retellai.com/api-references/create-knowledge-base)
  cURL example uses, and is given to an LLM only once get-knowledge-base
  says `status: complete`, as that page asks;
- the MCP server's URL is `https://example.com/mcp`: Retell refuses one that
  is not publicly reachable ([MCP tools](https://docs.retellai.com/build/single-multi-prompt/mcp),
  FAQ), and `example.com` is reserved for documentation, resolves, and is
  never contacted because no call is placed. Run 2 showed Retell also needs
  an `id` on each MCP entry; the docs' MCP schema does not list one.

It only creates, reads and deletes agents, LLMs and one knowledge base; it
refuses any other request, so it cannot place a call.

## Check on the first supervised call

The docs do not settle these. Check each on a call to a number you control:

- With `start_speaker: user`, the agent waits for the callee to speak, then
  says the first message word for word. The message must say the call is
  recorded and transcribed. On a person-identified call, the greeting after
  that disclosure is the operator's caller setting when one is saved. A
  service-identified call (office-info) says the fixed service line instead:
  "I'm calling from {service} with a quick question." Either way it is shown
  on the approval card.
- Voicemail gets the plan's voicemail message, as shown on the approval card,
  and nothing else. Ring out to voicemail and listen to what was left.
- The call ran the per-call LLM, not the placeholder. The call object does not
  name the LLM, so judge by what was said: the placeholder only hangs up, so
  the agent must ask the sealed question.
- The transcript shows speaker roles (`agent`, `user`).
- `call_analyzed` arrives, verifies, and carries the extraction fields and all
  four ids in `metadata`, `llm_id` included, unchanged. The script is deleted
  only if `llm_id` comes back: check that the per-call LLM is gone from the
  sweep's list afterwards.

- About 15 minutes later, get-call returns no transcript, recording link or
  analysis. Note whether `call_status`, `disconnection_reason` and `metadata`
  are still there: the docs do not list them all.
- On a call that meets a phone menu, every check in "Phone menus". A first call
  that meets none leaves those checks open.

Then replace the fixtures in `tests/fixtures/retell/` that are written from
the docs (`call_analyzed.json`, `create_phone_call.json`,
`create_retell_llm.json`) with these payloads, using made-up names and
numbers. From the first call that meets a phone menu, also save a `call_analyzed`
payload that holds a `press_digit` press as a new fixture (#1282).
`get_agent.json` and `get_retell_llm.json` are already live: run 1
of the no-dial check saved them, scrubbed.
