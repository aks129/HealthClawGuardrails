"""
The delegated-call builder: the only way a `delegated-call` is staged.

The assistant passes references and choices, never text to speak: a
playbook id, a saved contact's id, and enum values for the playbook's
`stated` slots. The engine builds the call plan from those, the person's
attested facts and the saved contact, renders the script once, at
propose, and stores it in the payload. The confirmation seal then fixes
those bytes: a later playbook edit or deploy does not change a stored
plan. Values from the person's saved details are stored verbatim.

Checked here, before anything is staged:
- the tenant is on DELEGATED_CALLS_TENANTS (unset means no tenant);
- the contact is the tenant's own and active;
- its number is on DELEGATED_CALLS_NUMBERS, when that is set;
- the office's local time is inside the calling window;
- the person has attested the name to use and a callback number;
- no identity fact comes from the assistant;
- the red-flag screen passes over every value the agent would speak.

Every refusal after the write grant leaves one AuditEvent with outcome
'failure' and a fixed reason. These rows have no refusal budget of their
own: the caller has proved a tenant write token by then, so it adds at
most one row per request, and its requests are bounded only by the
blueprint's request rate limit (rate_limit_middleware). A refusal of the
grant itself is audited by the kernel, under the kernel's budget.

The payload holds the person's details and the number.
ProposedAction.to_dict() gives a tenant token the summary, the slot names
and their sources, nothing more. Pinned for this route's answer, the
status GET, and the commit and confirm answers. The review page is not
covered here; it gets its section for this kind with the approval card.

The route refuses every proposal (503 calls_not_enabled) while CARD_READY
is False. A person must see the plan's values on the approval card before
anything can approve or dial it, and that card ships separately, with the
confirm re-checks. CARD_READY is a constant, not a setting, so no
deployment can open the route before that change lands.

Nothing here dials. The kind's rail (r6/actions/rails/delegated_call.py)
registers only when VOICE_PROVIDER is set. Unset, no executor exists and an
approved plan ends `failed` with provider_not_configured at confirm
(tests/actions/test_delegated_call_builder.py pins both).

Deployment settings, both listed in README.md and .env.example:
DELEGATED_CALLS_TENANTS fails closed when unset; DELEGATED_CALLS_NUMBERS,
when unset, adds no number check beyond the saved-contact rules.
"""

import json
import os
from datetime import datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from flask import jsonify, request

from models import db
from r6.access import Scope, require_grant, require_open_tenant
from r6.actions import errors
from r6.actions.contacts import DelegationContact
from r6.actions.facts import FACT_RULES, DelegationFact
from r6.actions.models import ProposedAction
from r6.actions.playbooks import (COMMON_OUTCOME, IDENTITY_TYPES,
                                  PREAMBLE_FACTS, load_all)
from r6.actions.playbooks.render import RenderError, render_call_script
from r6.actions.routes import (_emergency_refusal_or_none, _error,
                               _tenant_or_none, actions_blueprint)
from r6.audit import add_audit_event
from r6.body_guard import json_body_within_depth

KIND = 'delegated-call'
PLAN_VERSION = 1
MAX_DURATION_S = 600

#: Loaded once, at import. A file that fails the schema fails boot.
PLAYBOOKS = load_all()

#: False until the approval card shows this kind's values and confirm
#: re-checks the contact, the hours and the caps. The change that adds
#: those sets it True. Deliberately not an environment variable.
CARD_READY = False

#: The calling window, in the office's own time zone: Monday to Saturday,
#: from 09:00 up to 17:00.
CALLING_DAYS = frozenset(range(6))
WINDOW_OPENS = time(9, 0)
WINDOW_CLOSES = time(17, 0)

_BODY_KEYS = frozenset({'playbook_id', 'contact_id', 'stated'})


def _now():
    return datetime.now(timezone.utc)


def _env_set(name):
    raw = os.environ.get(name, '')
    return frozenset(v.strip() for v in raw.split(',') if v.strip())


def _zone_or_none(name):
    """The ZoneInfo for `name`, or None if it is not a known zone."""
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        return None


def next_window_opens(now_utc, zone):
    """None if `now_utc` is inside the calling window in `zone`, else the
    local moment the next window opens."""
    local = now_utc.astimezone(zone)
    day = local.date()
    if local.weekday() in CALLING_DAYS:
        if WINDOW_OPENS <= local.time() < WINDOW_CLOSES:
            return None
        if local.time() < WINDOW_OPENS:
            return datetime.combine(day, WINDOW_OPENS, local.tzinfo)
    day += timedelta(days=1)
    while day.weekday() not in CALLING_DAYS:
        day += timedelta(days=1)
    return datetime.combine(day, WINDOW_OPENS, local.tzinfo)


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


def _identity_from_assistant(playbook, stated):
    """The stated keys that name an identity fact. Only the person's own
    attestation supplies those, never the assistant."""
    return sorted(k for k in stated if k in FACT_RULES
                  or (k in playbook.slots
                      and playbook.slots[k].type in IDENTITY_TYPES))


def _is_number(playbook, slot):
    return slot == 'callback_phone' or (
        slot in playbook.slots and playbook.slots[slot].type == 'phone')


def _outcome_schema(playbook):
    """Every outcome field with its type and any enum values, each followed
    by `<field>_quote`, a string for the callee's exact words. Sealed with
    the plan, so a voice adapter reads the extraction schema from the
    approved payload and from nowhere else."""
    typed = [(name, kind, playbook.outcome_values.get(name, ()))
             for name, kind in playbook.outcome.items()]
    typed += [(name, kind, values)
              for name, (kind, values) in COMMON_OUTCOME.items()]
    fields = []
    for name, kind, values in typed:
        field = {'name': name, 'type': kind}
        if kind == 'enum':
            field['values'] = list(values)
        fields += [field, {'name': name + '_quote', 'type': 'string'}]
    return {'fields': fields}


def _plan(playbook, contact, facts, script):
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
    return {
        'plan_version': PLAN_VERSION,
        'playbook': {'id': playbook.id, 'version': playbook.version},
        'contact': {'id': contact.id, 'label': contact.label,
                    'phone_e164': contact.phone_e164,
                    'callee_kind': contact.callee_kind, 'tz': contact.tz,
                    'attested_at': contact.attested_at.isoformat()},
        'disclosures': disclosures,
        'commitments': [{'id': c.id, 'label': c.label}
                        for c in playbook.commitments],
        'outcome_fields': list(script.outcome_fields),
        'outcome_schema': _outcome_schema(playbook),
        'first_message': script.first_message,
        'agent_prompt': script.agent_prompt,
        'voicemail_message': script.voicemail_message,
        'limits': {'max_duration_s': MAX_DURATION_S},
    }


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
    opens = next_window_opens(_now(), zone)
    if opens is not None:
        return _refused(tenant, 'outside_calling_hours', 422,
                        'Calls go out Monday to Saturday, 9 to 5 in the '
                        "office's time zone. Ask again from %s."
                        % opens.isoformat(), errors.OUTSIDE_CALLING_HOURS,
                        next_window=opens.isoformat())

    facts = {f.key: f for f in
             DelegationFact.query.filter_by(tenant_id=tenant.id).all()}
    missing = [k for k in PREAMBLE_FACTS if k not in facts]
    if missing:
        return _refused(tenant, 'facts_missing', 422,
                        'The person has not saved the name to use on calls '
                        'and a callback number.', errors.PAYLOAD_INVALID,
                        errors=missing)
    try:
        script = render_call_script(
            playbook, contact_label=contact.label,
            callee_kind=contact.callee_kind,
            facts={k: f.value for k, f in facts.items()}, stated=stated)
    except RenderError:
        # The message names caller-supplied keys; it stays off the wire.
        return _refused(tenant, 'not_renderable', 422,
                        'A call plan could not be built from these choices.',
                        errors.PAYLOAD_INVALID)

    # The red-flag floor, over every value the agent would speak. Numbers
    # are left out: they passed a digits-only rule, and '911' inside one is
    # not an emergency.
    spoken = [contact.label] + list(stated.values()) + [
        d.value for d in script.disclosures
        if not _is_number(playbook, d.slot)]
    refusal = _emergency_refusal_or_none(tenant.id, '\n'.join(spoken))
    if refusal is not None:
        return refusal

    action = ProposedAction(tenant_id=tenant.id, kind=KIND,
                            payload=_plan(playbook, contact, facts, script))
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
