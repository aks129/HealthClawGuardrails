"""The voice-provider adapter: what the delegated-call rail needs from any
provider that places a phone call, so the rail itself names none.

An adapter places a call with what place_call is given and nothing else: the
number, the sealed texts, outcome schema and duration limit, and the
action, attempt and tenant ids. It verifies its provider's webhook over the
raw bytes and headers, and reads a call back for reconcile. Which adapter
runs is VOICE_PROVIDER, looked up in ADAPTERS; a name not in the map is no
provider, and the rail fails loud.

Two adapters: `retell` (voice/retell.py), the one real provider, and
`fake`, which places no call. The fake's preflight refuses in production,
so it can never stand in for a real call there.
"""
import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Mapping, Optional, Protocol, runtime_checkable

logger = logging.getLogger(__name__)

#: disposition -> (end state, the fixed code ProposedAction.outcome_summary
#: may carry). A call that connected to anything (a person, voicemail or a
#: phone menu) said something to someone, so a person must read what: it
#: ends needs_review. Only a call that never connected ends failed. No
#: disposition ends completed.
DISPOSITIONS = {
    'no_answer': ('failed', 'no_answer'),
    'busy': ('failed', 'busy'),
    'failed_to_connect': ('failed', 'failed_to_connect'),
    'voicemail': ('needs_review', 'call_ended:voicemail'),
    'ivr_only': ('needs_review', 'call_ended:ivr_only'),
    'human': ('needs_review', 'call_ended:human'),
    'ended_by_limit': ('needs_review', 'call_ended:ended_by_limit'),
    'unknown': ('needs_review', 'call_ended:unknown'),
}


def verdict(disposition):
    """(end state, fixed code) for a disposition. Anything a provider sends
    that is not in the table is 'unknown': its text never becomes a code."""
    return DISPOSITIONS.get(disposition, DISPOSITIONS['unknown'])


#: Keys in one stretch that read as entering data, not choosing from a menu.
LONG_KEY_RUN = 3


def keypad_flags(event):
    """What is kept about the keys the agent pressed: whether the provider
    reported them, how many, and whether any stretch looks like data entry.
    Never the keys, which could be a date of birth. A press that could not
    be read counts as one key, its least, and is flagged as unread, so a
    run of them still reads as long. No presses means none was recognised
    in the report, not that none was made: tool_calls_unrecognised counts
    the tool calls that may have been presses this code did not know. No
    page shows these yet (#1279)."""
    if event.key_runs is None:
        return {'keys_reported': False}
    counts = [sum(1 if keys is None else len(keys) for keys in run)
              for run in event.key_runs]
    return {'keys_reported': True,
            'tool_calls_seen': event.tool_calls_seen,
            'tool_calls_unrecognised': event.tool_calls_unrecognised,
            'keys_pressed': sum(counts),
            'long_key_run': any(n >= LONG_KEY_RUN for n in counts),
            'keys_unread': any(None in run for run in event.key_runs)}


@dataclass(frozen=True)
class PlacedCall:
    provider_ref: str


@dataclass(frozen=True)
class CallEvent:
    provider_ref: str
    metadata_action_id: str
    terminal: bool
    disposition: str
    #: What the provider holds for this one call and nothing else, such as a
    #: stored copy of the script. Set only once the call is over. It is
    #: deleted once the webhook binds the report to its action, or reconcile
    #: names it; a report the route refuses deletes nothing.
    release_ref: str = ''
    turns: tuple = ()          # ((role, text), ...); role is agent | callee
    extracted: dict = field(default_factory=dict)
    started_at: Optional[datetime] = None   # naive UTC
    ended_at: Optional[datetime] = None
    #: The tenant_id the call was placed with, as the signed body returns
    #: it. Only a cross-check: the webhook binds on the action id, kind and
    #: ref, and refuses an event whose tenant is not the bound row's.
    metadata_tenant_id: str = ''
    #: The keys the agent pressed: one tuple for each stretch between two
    #: things the other side said, holding one entry per press, the keys as
    #: text or None if they could not be read. None in place of it all means
    #: the provider did not say. Never stored: call_records keeps only what
    #: keypad_flags makes of it.
    key_runs: Optional[tuple] = None
    #: What was said and done, in order: ('agent' | 'callee', words) or
    #: ('other', '') for a key press or anything not known. None: the
    #: provider did not say. Never stored: call_records keeps only
    #: notice_unconfirmed (r6/actions/voice/menu_notice.py).
    steps: Optional[tuple] = None
    #: How many tool calls of any kind the same report listed.
    tool_calls_seen: int = 0
    #: How many of those were neither a press nor ending the call.
    tool_calls_unrecognised: int = 0


@runtime_checkable
class VoiceProvider(Protocol):
    name: str
    required_env: tuple
    signing_secret_env: str

    def preflight(self) -> list: ...   # [] ok; else reasons it must not run

    def place_call(self, *, to_e164: str, first_message: str,
                   agent_prompt: str, voicemail_message: str,
                   outcome_schema: dict,
                   max_duration_s: int, metadata: dict,
                   idempotency_key: str) -> PlacedCall:
        """Place one call. `outcome_schema` is the sealed plan's
        `{'fields': [...]}`, pairs in plan order: an outcome field, a dict
        with `name` and `type` (`enum`, `datetime` or `bool`; an enum also
        has `values`, a non-empty list of text), then directly after it
        `{'name': '<name>_quote', 'type': 'string'}` for the callee's exact
        words. No field has any other key, and nothing else is in the
        list. Send it as given; never add to it. Raises
        r6.actions.rails._ProviderTransportError on a transport failure.

        `metadata` is {action_id, attempt_id, tenant_id}. The first two
        are random. A tenant id may be readable and may identify a person,
        so only tenants with generated ids belong in
        DELEGATED_CALLS_TENANTS; nothing here checks that.
        The adapter attaches it to the call and the provider must return
        it, unchanged, inside the signed webhook body; parse_event reads it
        back into metadata_action_id and metadata_tenant_id. An adapter may
        add its own keys, to find what it must release.

        The sealed opening line tells the callee the call is recorded and
        transcribed. An adapter that does otherwise needs another line."""
        ...

    def verify_webhook(self, headers: Mapping[str, str],
                       raw_body: bytes) -> bool: ...

    def parse_event(self, raw_body: bytes) -> CallEvent: ...
    # raises ValueError, and only ValueError, for a malformed body

    def fetch_call(self, provider_ref: str) -> Optional[CallEvent]: ...

    def release(self, release_ref: str) -> None: ...
    # deletes exactly what CallEvent.release_ref names; safe to repeat
    # (test_a_repeated_report_releases_again, test_a_failed_release_logs_the_id_only)


def release(adapter, event):
    """Delete what the provider still holds for a finished call. Best
    effort, after the call is recorded: a failure is logged without its text
    and never changes what the call is reported as
    (test_voice_release_never_changes_the_verdict,
    test_a_failed_release_keeps_the_answer_and_the_verdict)."""
    if not event.release_ref:
        return
    try:
        adapter.release(event.release_ref)
    except Exception as exc:  # noqa: BLE001 - the verdict is already stored
        logger.error('voice release failed: provider=%s (%s)', adapter.name,
                     type(exc).__name__)


def _fake():
    from r6.actions.voice.fake import FakeVoiceProvider
    return FakeVoiceProvider()


def _retell():
    from r6.actions.voice.retell import RetellVoiceProvider
    return RetellVoiceProvider()


#: name -> factory. Closed: VOICE_PROVIDER names one of these or nothing.
ADAPTERS = {'fake': _fake, 'retell': _retell}


def get_adapter(name):
    factory = ADAPTERS.get(name or '')
    return factory() if factory is not None else None
