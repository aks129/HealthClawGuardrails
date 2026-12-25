"""
The delegated-call builder: the only way a `delegated-call` is staged.

The assistant passes references and choices, never text to speak: a
playbook id, a saved contact's id, and enum values for the playbook's
`stated` slots. The engine builds the call plan from those, the saved
contact and either the person's attested facts or, for a
service-identified playbook ("identifies": "service"), the operator's
service name and calling line; it renders the script once, at
propose, and stores it in the payload. The confirmation seal then fixes
those bytes: a later playbook edit or deploy does not change a stored
plan. Values from the person's saved details are stored verbatim.

Checked here, before anything is staged:
- the tenant is on DELEGATED_CALLS_TENANTS (unset means no tenant);
- the contact is the tenant's own and active;
- its number is on DELEGATED_CALLS_NUMBERS, when that is set;
- the office's local time is inside the calling window, unless its number
  is on both DELEGATED_CALLS_ANYTIME_NUMBERS and DELEGATED_CALLS_NUMBERS;
- for a person-identified playbook, the person has attested the name to
  use and a callback number; for a service-identified one, the service
  name and callback are set and valid (503 calls_not_enabled, reason
  service_identity_unset, when not);
- no identity fact comes from the assistant;
- the stored caller settings pass their rules and the red-flag screen (a
  row that does not refuses every proposal with 503 calls_not_enabled and
  the reason caller_settings_invalid: the operator's text, not the
  caller's);
- the red-flag screen passes over every value the caller supplied or the
  person saved: the contact label, the stated values and the profile
  disclosures other than numbers. A hit there is emergency_indicated.

Nothing checks the operator's texts for health content beyond the red-flag
screen, here and when they are saved. The approval card, which shows the
opening line and voicemail verbatim, is the last control.

Every refusal after the write grant leaves one AuditEvent with outcome
'failure' and a fixed reason. These rows have no refusal budget of their
own: the caller has proved a tenant write token by then, so it adds at
most one row per request, and its requests are bounded only by the
blueprint's request rate limit (rate_limit_middleware). A refusal of the
grant itself is audited by the kernel, under the kernel's budget.

The payload holds the number and, on a person-identified call, the
person's details; a service-identified call holds the service's instead.
ProposedAction.to_dict() gives a tenant token the summary, the slot names
and their sources, nothing more. Pinned for this route's answer, the
status GET, and the commit and confirm answers. The review page shows the
values, through the approval relay only (r6/actions/review.py).

The route refuses every proposal (503 calls_not_enabled) while CARD_READY
is False. A person must see the plan's values on the approval card before
anything can approve or dial it, and confirm must re-check the plan. Both
exist now, so it is True. In tests/actions/test_delegated_call_gate.py,
test_the_card_gate_is_open_with_the_card_and_the_contact_recheck fails if
it is True without the card or the contact re-check; the other re-checks
have their own tests there. It is a constant, not a setting.

Nothing here dials. The kind's rail (r6/actions/rails/delegated_call.py)
registers only when VOICE_PROVIDER is set. Unset, no executor exists and an
approved plan ends `failed` with provider_not_configured at confirm
(tests/actions/test_delegated_call_builder.py pins both).

Deployment settings, all listed in README.md and .env.example:
DELEGATED_CALLS_TENANTS fails closed when unset; DELEGATED_CALLS_NUMBERS,
when unset, adds no number check beyond the saved-contact rules;
DELEGATED_CALLS_ANYTIME_NUMBERS, when unset, exempts no number from the window;
DELEGATED_CALLS_SERVICE_NAME and DELEGATED_CALLS_SERVICE_CALLBACK fail
closed for service-identified calls when either is unset or invalid.

Confirm runs refuse_at_confirm() after its claim and before any provider
request. A plan is a snapshot, so it re-checks what may have moved since:
the tenant is still enabled, the contact is still active with the sealed
number, the office is inside its window now (or its number is on both
lists above), no other call for the tenant is in flight, and the
contact's own daily cap. The tenant's cap is the shared daily cap, with a
per-kind value (routes.KIND_DAILY_CAPS).
"""

import json
import logging
import os
import re
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from flask import jsonify, request

from models import db
from r6.access import Scope, require_grant, require_open_tenant
from r6.actions import caller_settings, errors
from r6.actions.contacts import DelegationContact
from r6.actions.facts import FACT_RULES, DelegationFact
from r6.actions.models import ProposedAction, _utcnow
from r6.actions.playbooks import (IDENTITY_TYPES, PREAMBLE_FACTS, load_all,
                                  outcome_field_names, outcome_schema)
from r6.actions.playbooks.render import (RenderError, render_call_script,
                                         service_identity)
from r6.actions.routes import (_emergency_refusal_or_none, _error,
                               _tenant_or_none, actions_blueprint,
                               cap_from_env)
from r6.actions.safety import screen_text
from r6.actions.state import transition_action
from r6.audit import add_audit_event
from r6.body_guard import json_body_within_depth

logger = logging.getLogger(__name__)

KIND = 'delegated-call'
PLAN_VERSION = 1
MAX_DURATION_S = 600

#: Loaded once, at import. A file that fails the schema fails boot.
PLAYBOOKS = load_all()

#: True only while the approval card shows this kind's values and confirm
#: re-checks the plan (see the module docstring for the tests that pin
#: it). Deliberately not an environment variable.
CARD_READY = True

#: The calling window, in the office's own time zone: Monday to Saturday,
#: from 09:00 up to 17:00 unless DELEGATED_CALLS_HOURS sets other hours
#: ("HH:MM-HH:MM"). Those must sit inside 08:00-21:00, the hours federal
#: rules allow for calls to a home; anything else falls back to these.
#: Numbers on DELEGATED_CALLS_ANYTIME_NUMBERS skip the window (_next_opens);
#: listing a real office there is the operator's own decision.
CALLING_DAYS = frozenset(range(6))
WINDOW_OPENS = time(9, 0)
WINDOW_CLOSES = time(17, 0)
OUTER_OPENS = time(8, 0)
OUTER_CLOSES = time(21, 0)
_HOURS = re.compile(r'([01][0-9]|2[0-3]):([0-5][0-9])-'
                    r'([01][0-9]|2[0-3]):([0-5][0-9])')

_HOURS_WARNED = set()

#: Calls to one contact per UTC day (DELEGATED_CALLS_CONTACT_DAILY_CAP).
DEFAULT_CONTACT_DAILY_CAP = 2

_BODY_KEYS = frozenset({'playbook_id', 'contact_id', 'stated'})


def _now():
    return datetime.now(timezone.utc)


def _env_set(name):
    raw = os.environ.get(name, '')
    return frozenset(v.strip() for v in raw.split(',') if v.strip())


def calling_hours():
    """(opens, closes) for the calling window, from DELEGATED_CALLS_HOURS
    when it names a forward window inside the outer limits."""
    raw = os.environ.get('DELEGATED_CALLS_HOURS', '').strip()
    m = _HOURS.fullmatch(raw)
    if m:
        h1, m1, h2, m2 = (int(g) for g in m.groups())
        opens, closes = time(h1, m1), time(h2, m2)
        if OUTER_OPENS <= opens < closes <= OUTER_CLOSES:
            return opens, closes
    if raw and raw not in _HOURS_WARNED:
        # Once per value: this runs on every propose and confirm.
        _HOURS_WARNED.add(raw)
        logger.warning('DELEGATED_CALLS_HOURS is not a window inside '
                       '08:00-21:00; using 09:00-17:00')
    return WINDOW_OPENS, WINDOW_CLOSES


def _zone_or_none(name):
    """The ZoneInfo for `name`, or None if it is not a known zone."""
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None


def next_window_opens(now_utc, zone):
    """None if `now_utc` is inside the calling window in `zone`, else the
    local moment the next window opens."""
    opens, closes = calling_hours()
    local = now_utc.astimezone(zone)
    day = local.date()
    if local.weekday() in CALLING_DAYS:
        if opens <= local.time() < closes:
            return None
        if local.time() < opens:
            return datetime.combine(day, opens, local.tzinfo)
    day += timedelta(days=1)
    while day.weekday() not in CALLING_DAYS:
        day += timedelta(days=1)
    return datetime.combine(day, opens, local.tzinfo)


def _next_opens(contact, zone):
    """When this contact may next be called, or None for now. A number on
    DELEGATED_CALLS_ANYTIME_NUMBERS has no window, but only while
    DELEGATED_CALLS_NUMBERS names it too: calls at any hour are for a fixed
    list of numbers, never for whatever the person has saved."""
    number = contact.phone_e164
    if (number in _env_set('DELEGATED_CALLS_ANYTIME_NUMBERS')
            and number in _env_set('DELEGATED_CALLS_NUMBERS')):
        return None
    return next_window_opens(_now(), zone)


def _hours_message(opens):
    start, end = calling_hours()
    return ("Calls go out Monday to Saturday, %s to %s in the office's time "
            'zone. Ask again from %s.' % (start.strftime('%H:%M'),
                                          end.strftime('%H:%M'),
                                          opens.isoformat()))


def _refused(tenant, reason, status, message, code=None, **extra):
    """Answer a refusal and audit it once. `reason` is a fixed word from
    this module, never caller text."""
    add_audit_event(
        'create', resource_type='ProposedAction',
        agent_id=request.headers.get('X-Agent-Id'), tenant_id=tenant.id,
        outcome='failure', detail='call plan refused; reason=%s' % reason)
    db.session.commit()
    body = {'error': message}
    if code is not None:
        body['error_code'] = code
    return jsonify(dict(body, **extra)), status


def _parsed_body():
    """The body if it is well formed, else a fixed message saying why."""
    body, too_deep = json_body_within_depth()
    if too_deep or not isinstance(body, dict):
        return None, 'A JSON object is required'
    if not set(body) <= _BODY_KEYS:
        return None, 'Only playbook_id, contact_id and stated are accepted'
    stated = body.setdefault('stated', {})
    if (not isinstance(body.get('playbook_id'), str)
            or not isinstance(body.get('contact_id'), str)
            or not isinstance(stated, dict)
            or not all(isinstance(v, str) for v in stated.values())):
        return None, ('playbook_id and contact_id are strings; stated maps '
                      'slot names to strings')
    return body, None


def _service_or_none():
    """(name, callback) the operator set for service-identified calls, as
    stored, or None when either is unset, fails the render rule, or the
    name hits the red-flag screen. The name is the operator's text, like the
    stored caller settings, so a hit is a setting to fix (503), not an
    emergency in this caller's request. Read at propose only: the words are
    sealed with the plan."""
    name = os.environ.get('DELEGATED_CALLS_SERVICE_NAME', '').strip()
    callback = os.environ.get('DELEGATED_CALLS_SERVICE_CALLBACK', '').strip()
    try:
        service_identity(name, callback)
    except RenderError:
        return None
    if screen_text(name) is not None:
        return None
    return name, callback


def _identity_from_assistant(playbook, stated):
    """The stated keys that name an identity fact. Only the person's own
    attestation supplies those, never the assistant."""
    return sorted(k for k in stated if k in FACT_RULES
                  or (k in playbook.slots
                      and playbook.slots[k].type in IDENTITY_TYPES))


def _is_number(playbook, slot):
    return slot == 'callback_phone' or (
        slot in playbook.slots and playbook.slots[slot].type == 'phone')


def _plan(playbook, contact, facts, script, service=None):
    schema = outcome_schema(playbook)
    disclosures = []
    for d in script.disclosures:
        item = {'slot': d.slot, 'label': d.label, 'value': d.value,
                'source': d.source}
        if d.source == 'profile':
            # As the person saved it, so the card shows the stored value
            # and not the renderer's spoken form (a number in groups).
            item['value'] = facts[d.slot].value
            item['attested_at'] = facts[d.slot].attested_at.isoformat()
        disclosures.append(item)
    plan = {
        'plan_version': PLAN_VERSION,
        'playbook': {'id': playbook.id, 'version': playbook.version},
        'contact': {'id': contact.id, 'label': contact.label,
                    'phone_e164': contact.phone_e164,
                    'callee_kind': contact.callee_kind, 'tz': contact.tz,
                    'attested_at': contact.attested_at.isoformat()},
        'disclosures': disclosures,
        'commitments': [{'id': c.id, 'label': c.label}
                        for c in playbook.commitments],
        # Both from the one schema. The rail's validate refuses a plan whose
        # schema is not value field then its string `_quote`, pair after
        # pair, with value names equal to outcome_fields in order, outcome
        # types only on value fields, text values on every enum and no
        # other keys.
        'outcome_fields': outcome_field_names(schema),
        'outcome_schema': schema,
        'first_message': script.first_message,
        'agent_prompt': script.agent_prompt,
        'voicemail_message': script.voicemail_message,
        'limits': {'max_duration_s': MAX_DURATION_S},
    }
    if service:
        # Who the call says is calling, when it is not the person: the
        # card shows it. Operator values, never the person's. Absent on a
        # person-identified plan, so those plans are unchanged.
        plan['service'] = {'name': service[0], 'callback': service[1]}
    return plan


@actions_blueprint.route('/calls/propose', methods=['POST'])
def propose_call():
    tenant = _tenant_or_none()
    if tenant is None:
        return _error(400, 'X-Tenant-Id header is required')
    require_grant(scope=Scope.WRITE, tenant=tenant, absent_status=401,
                  rejected_status=401)
    require_open_tenant(tenant)
    if not CARD_READY:
        return _refused(tenant, 'card_not_ready', 503,
                        'Calls are not available yet: the approval page '
                        'for them is not built.', errors.CALLS_NOT_ENABLED)
    # Fails closed: unset means no tenant may stage a call.
    if tenant.id not in _env_set('DELEGATED_CALLS_TENANTS'):
        return _refused(tenant, 'calls_not_enabled', 503,
                        'Calls are not turned on for this tenant.',
                        errors.CALLS_NOT_ENABLED)

    body, problem = _parsed_body()
    if problem is not None:
        return _refused(tenant, 'bad_request', 400, problem)
    playbook = PLAYBOOKS.get(body['playbook_id'])
    if playbook is None:
        return _refused(tenant, 'unknown_playbook', 404, 'Unknown playbook')
    stated = body['stated']
    identity = _identity_from_assistant(playbook, stated)
    if identity:
        return _refused(tenant, 'identity_from_assistant', 422,
                        'These details come only from what the person saved '
                        'on their details page.', errors.PAYLOAD_INVALID,
                        errors=identity)

    contact = DelegationContact.query.filter_by(
        id=body['contact_id'], tenant_id=tenant.id).first()
    if contact is None:
        return _refused(tenant, 'unknown_contact', 404, 'Unknown contact')
    if contact.status != 'active':
        return _refused(tenant, 'contact_suspended', 422,
                        'This contact is paused. The person must save it '
                        'again before it can be called.',
                        errors.PAYLOAD_INVALID)
    numbers = _env_set('DELEGATED_CALLS_NUMBERS')
    if numbers and contact.phone_e164 not in numbers:
        return _refused(tenant, 'contact_not_allowlisted', 422,
                        'This number is not one this server may call.',
                        errors.CONTACT_NOT_ALLOWLISTED)
    zone = _zone_or_none(contact.tz)
    if zone is None:
        # The store checks the zone on save; this row outlived its zone.
        return _refused(tenant, 'contact_time_zone_unknown', 422,
                        "This contact's time zone is not recognized. The "
                        'person must save it again.', errors.PAYLOAD_INVALID)
    opens = _next_opens(contact, zone)
    if opens is not None:
        return _refused(tenant, 'outside_calling_hours', 422,
                        _hours_message(opens), errors.OUTSIDE_CALLING_HOURS,
                        next_window=opens.isoformat())

    service = None
    if playbook.identifies == 'service':
        # Names the operator's service, never the person: their facts are
        # not queried (pinned by test_the_service_path_never_queries_facts).
        facts = {}
        service = _service_or_none()
        if service is None:
            logger.error('service-identified call refused: '
                         'DELEGATED_CALLS_SERVICE_NAME or '
                         'DELEGATED_CALLS_SERVICE_CALLBACK unset or invalid')
            return _refused(tenant, 'service_identity_unset', 503,
                            'Calls cannot be prepared until the service '
                            'name and callback number are set.',
                            errors.CALLS_NOT_ENABLED)
    else:
        facts = {f.key: f for f in DelegationFact.query.filter_by(
            tenant_id=tenant.id).all()}
    missing = ([k for k in PREAMBLE_FACTS if k not in facts]
               if playbook.identifies == 'person' else [])
    if missing:
        return _refused(tenant, 'facts_missing', 422,
                        'The person has not saved the name to use on calls '
                        'and a callback number.', errors.PAYLOAD_INVALID,
                        errors=missing)
    settings = caller_settings.current()
    failing = caller_settings.failing_fields(settings)
    if failing:
        # The operator's stored text, not anything this caller sent: its
        # rules and the red-flag screen. Nothing checks it for health
        # content beyond that screen; the approval card is the last
        # control. Names only in the log, never the text.
        logger.error('stored caller settings fail the render check: %s',
                     ','.join(failing))
        return _refused(tenant, 'caller_settings_invalid', 503,
                        'Calls cannot be prepared until the caller '
                        'settings are fixed.', errors.CALLS_NOT_ENABLED)
    try:
        script = render_call_script(
            playbook, contact_label=contact.label,
            callee_kind=contact.callee_kind,
            facts={k: f.value for k, f in facts.items()}, stated=stated,
            service_name=service and service[0],
            service_callback=service and service[1],
            # Read here and nowhere later: the words are sealed with the
            # plan, so a settings change never reaches a proposed call.
            **settings)
    except RenderError:
        # The message names caller-supplied keys; it stays off the wire.
        return _refused(tenant, 'not_renderable', 422,
                        'A call plan could not be built from these choices.',
                        errors.PAYLOAD_INVALID)

    # The red-flag floor, over every value the agent would speak. Numbers
    # are left out: they passed a digits-only rule, and '911' inside one is
    # not an emergency.
    # The operator's greeting, voicemail and service name are not here: the
    # stored-settings check and _service_or_none screened them, so a hit in
    # them is the operator's, not an emergency in this caller's request.
    spoken = [contact.label] + list(stated.values()) + [
        d.value for d in script.disclosures
        if not _is_number(playbook, d.slot)]
    refusal = _emergency_refusal_or_none(tenant.id, '\n'.join(spoken))
    if refusal is not None:
        return refusal

    action = ProposedAction(tenant_id=tenant.id, kind=KIND,
                            payload=_plan(playbook, contact, facts, script,
                                          service))
    db.session.add(action)
    db.session.flush()
    add_audit_event(
        'create', resource_type='ProposedAction', resource_id=action.id,
        agent_id=request.headers.get('X-Agent-Id'), tenant_id=tenant.id,
        detail='%s playbook=%s@%d slots=%s contact=%s' % (
            json.dumps(action.summary()), playbook.id, playbook.version,
            ','.join(d.slot for d in script.disclosures), contact.id))
    db.session.commit()
    return jsonify(action.to_dict()), 201


def _contact_calls_today(action, contact_id):
    """Calls to `contact_id` dialled today, plus this one, which has not
    dialled yet. A call refused before its provider request spends nothing.
    The contact lives in the payload, so the tenant's few dialled calls
    today are read here. The day is the claim clock's, as for the shared
    cap."""
    midnight = _utcnow().replace(hour=0, minute=0, second=0, microsecond=0)
    rows = ProposedAction.query.filter(
        ProposedAction.tenant_id == action.tenant_id,
        ProposedAction.kind == KIND,
        ProposedAction.claimed_at >= midnight,
        ProposedAction.provider_request_at.isnot(None),
        ProposedAction.id != action.id).all()
    return 1 + sum(1 for r in rows
                   if (r.payload.get('contact') or {}).get('id') == contact_id)


def _confirm_check(action, sealed):
    """(status, code, reason, message, extra) for the first re-check that
    fails, or None when the call may go ahead. `reason` is a fixed word for
    the audit row, as at propose."""
    if action.tenant_id not in _env_set('DELEGATED_CALLS_TENANTS'):
        return (503, errors.CALLS_NOT_ENABLED, 'calls_not_enabled',
                'Calls are not turned on for this account.', {})
    contact = DelegationContact.query.filter_by(
        id=sealed.get('id'), tenant_id=action.tenant_id).first()
    # The row, not the plan: the plan cannot disagree with itself.
    if (contact is None or contact.status != 'active'
            or contact.phone_e164 != sealed.get('phone_e164')):
        return (409, errors.STALE_SOURCE_DATA, 'contact_changed',
                'The saved contact changed after this call was planned. '
                'Nothing was dialled; ask for the call again.', {})
    zone = _zone_or_none(contact.tz)
    if zone is None:
        # The row outlived its zone: the person must save it again.
        return (409, errors.STALE_SOURCE_DATA, 'contact_time_zone_unknown',
                "This contact's time zone is not recognized. Nothing was "
                'dialled; the person must save the contact again.', {})
    opens = _next_opens(contact, zone)
    if opens is not None:
        return (422, errors.OUTSIDE_CALLING_HOURS, 'outside_calling_hours',
                _hours_message(opens), {'next_window': opens.isoformat()})
    in_flight = ProposedAction.query.filter(
        ProposedAction.tenant_id == action.tenant_id,
        ProposedAction.kind == KIND,
        ProposedAction.status.in_(('executing', 'unknown')),
        ProposedAction.id != action.id).count()
    if in_flight:
        return (409, errors.CALL_IN_PROGRESS, 'call_in_progress',
                'Another call is still in progress or unresolved. Nothing '
                'was dialled; ask again once it has ended.', {})
    cap = cap_from_env('DELEGATED_CALLS_CONTACT_DAILY_CAP',
                       DEFAULT_CONTACT_DAILY_CAP)
    if _contact_calls_today(action, contact.id) > cap:
        return (429, errors.DAILY_CAP_REACHED, 'contact_daily_cap',
                'This contact has had as many calls today as are allowed. '
                'Nothing was dialled; try again tomorrow (UTC).', {})
    return None


def refuse_at_confirm(action):
    """Called by confirm after its claim, before any provider request. None
    when the call may go ahead; otherwise the action is failed with the
    code and the response to send. The approval credential is already
    spent, so `failed` is the honest end, as for the daily cap."""
    sealed = action.payload.get('contact') or {}
    refused = _confirm_check(action, sealed)
    if refused is None:
        return None
    status, code, reason, message, extra = refused
    failed = transition_action(
        action.id, from_states=('executing',), to_state='failed',
        actor='confirm', outcome_summary=code)
    db.session.refresh(action)
    if failed:
        add_audit_event(
            'update', resource_type='ProposedAction', resource_id=action.id,
            agent_id=request.headers.get('X-Agent-Id'),
            tenant_id=action.tenant_id, outcome='failure',
            detail='call plan refused; reason=%s; at=confirm contact=%s'
            % (reason, sealed.get('id')))
        db.session.commit()
    else:
        # Something else moved the row between the claim and here. Ids and
        # fixed words only.
        logger.warning('call refused at confirm but not failed: action=%s '
                       'reason=%s status=%s', action.id, reason, action.status)
        if action.provider_request_at is not None:
            # A provider request is recorded, so "nothing was dialled" is
            # no longer something this route knows.
            message = ('This call was refused at confirm, but its state '
                       'changed at the same moment. Check its status before '
                       'asking again.')
    body = dict({'id': action.id, 'status': action.status,
                 'error_code': code, 'error': message}, **extra)
    return jsonify(body), status
