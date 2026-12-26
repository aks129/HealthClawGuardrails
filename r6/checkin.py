"""The `checkin` export: SMART Health Check-in's closed tables (FHI-53).

A check-in hands a clinic only the items the patient ticked, once. The engine
side is a short-lived, single-use token minted for an exact set of resource
types, and a `$share-bundle` profile that exports only those types, for one
named patient, and only rows that carry an allow-listed US Core or C4DIC
profile claim (r6/us_core_profiles.py), or that pass its light US Core check
and are claimed here for it (#1058). What each released resource keeps is
r6/access.py `_checkin_profile`.

One function, `operation`, builds the token's `op` claim for both the mint
and the export, so the two cannot disagree on spelling.

The two request handlers live here rather than in r6/routes.py, which is
pinned to shrink (tests/test_ratchets.py): `mint` is the check-in branch of
/internal/step-up-token and `export` the check-in branch of $share-bundle.
"""

import json
import os
from datetime import datetime, timezone
from urllib.parse import urlsplit

from flask import Response, jsonify, request

from models import db
from r6 import access, stepup
from r6 import us_core_profiles as _us_core_profiles
from r6.audit import add_audit_event
from r6.models import R6Resource
from r6.resource_ids import RESOURCE_ID_PATTERN
from r6.runtime_config import resolve_app_env
from r6.safe_read import is_about_patient

#: The six items a check-in may ask for. Organization is deliberately absent:
#: payor Organizations are fetched by the ids the exported Coverage
#: references, never by type, which would export every one in the tenant.
CHECKIN_TYPES = frozenset({
    'Patient', 'Condition', 'AllergyIntolerance', 'MedicationRequest',
    'Immunization', 'Coverage',
})

#: The `aud` claim of a check-in token. No other mint sets it, so the cached
#: general CareAgents token (no `aud`) is refused by this profile.
AUDIENCE = 'checkin-export'

#: Fixed; the caller does not choose it.
TOKEN_TTL_SECONDS = 120

#: A serialised bundle above this is refused (413), never truncated: a short
#: list read as complete is the worse failure. Leaves headroom for transport
#: overhead under the wallet's 512 KB.
MAX_BUNDLE_BYTES = 400_000

#: The agent id the export audits under. Fixed words: nothing the requester
#: wrote reaches the audit row.
AUDIT_AGENT = 'careagents-checkin'

_US_CORE = 'http://hl7.org/fhir/us/core/StructureDefinition/'

#: Which claims make a row of each type exportable. A claim for another
#: type does not count: a Condition claiming us-core-patient is unprofiled.
CLAIMS_BY_TYPE = {
    'Patient': frozenset({_US_CORE + 'us-core-patient'}),
    'Condition': frozenset({
        _US_CORE + 'us-core-condition',
        _US_CORE + 'us-core-condition-problems-health-concerns',
        _US_CORE + 'us-core-condition-encounter-diagnosis',
    }),
    'AllergyIntolerance': frozenset({_US_CORE + 'us-core-allergyintolerance'}),
    'MedicationRequest': frozenset({_US_CORE + 'us-core-medicationrequest'}),
    'Immunization': frozenset({_US_CORE + 'us-core-immunization'}),
    'Coverage': frozenset({
        _US_CORE + 'us-core-coverage',
        'http://hl7.org/fhir/us/insurance-card/StructureDefinition/'
        'C4DIC-Coverage',
    }),
}


def parse_types(value):
    """The requested types as a sorted list, or None if the request is not
    a non-empty JSON array of CHECKIN_TYPES strings."""
    if not isinstance(value, list) or not value:
        return None
    if not all(isinstance(t, str) and t in CHECKIN_TYPES for t in value):
        return None
    return sorted(set(value))


def operation(types):
    """The `op` claim for exactly this set of types."""
    return 'checkin:' + ','.join(sorted(set(types)))


def has_claim(resource):
    """True when the resource carries an allow-listed claim for its own type.

    Reads the profile list `to_fhir_json` already filtered; the base before
    any `|version` is what is compared."""
    wanted = CLAIMS_BY_TYPE.get(resource.get('resourceType'))
    meta = resource.get('meta')
    claims = meta.get('profile') if isinstance(meta, dict) else None
    if not wanted or not isinstance(claims, list):
        return False
    return any(isinstance(c, str) and c.partition('|')[0] in wanted
               for c in claims)


#: The patient a check-in names: the store's own id shape.
_PATIENT_ID = RESOURCE_ID_PATTERN

#: Types an entry's fullUrl may name: the six, plus the payor Organization.
_ENTRY_TYPES = CHECKIN_TYPES | {'Organization'}


def public_base():
    """The origin our fullUrls name, with one trailing slash (FHI-61).

    PUBLIC_BASE_URL, the setting the action rails and SDC delivery links
    already read. Not `request.host_url`: the CareAgents relay calls the
    engine server to server, so the request's host is the internal one, and
    a clinic would receive (and the wallet rewrite references to) a URL
    nobody outside can follow.

    Usable means http(s), a host, no credentials, no query or fragment; in
    production, https only. Unset or unusable: None in production, which
    the export refuses rather than publish the request host; elsewhere the
    request host, for local development."""
    raw = os.environ.get('PUBLIC_BASE_URL', '').strip().rstrip('/')
    production = resolve_app_env() == 'production'
    parts = urlsplit(raw)
    usable = (parts.scheme in (('https',) if production else ('http', 'https'))
              and parts.hostname and not parts.username
              and not parts.password and not parts.query
              and not parts.fragment and '#' not in raw and '?' not in raw)
    if usable:
        return raw + '/'
    return None if production else request.host_url


def full_url(resource):
    """`{public_base}r6/fhir/{type}/{id}`, or None when the type or id is
    not a shape we would serve, or there is no public base. The wallet
    matches records by fullUrl and resolves references against it (QA
    #963), so every entry needs one; an id that
    could walk the path (`.`, `..`) or carry anything but the store's id
    characters gets no URL, and its entry is not sent."""
    rtype, rid = resource.get('resourceType'), resource.get('id')
    if (rtype not in _ENTRY_TYPES or not isinstance(rid, str)
            or not _PATIENT_ID.fullmatch(rid) or rid in ('.', '..')):
        return None
    base = public_base()
    return f'{base}r6/fhir/{rtype}/{rid}' if base else None


def stored_meta(row):
    """The row's `meta` as stored. `to_fhir_json` replaces `meta`
    wholesale, which takes the HTEST test-data marker with it; the profile
    reads that one coding back from here (r6/access.py _test_markers)."""
    try:
        meta = json.loads(row.resource_json).get('meta')
    except (ValueError, AttributeError):
        return None
    return meta if isinstance(meta, dict) else None


def _entry(resource):
    url = full_url(resource)
    return {'fullUrl': url, 'resource': resource} if url else None


def _key(resource):
    return f"{resource.get('resourceType')}/{resource.get('id')}"


def _dangles(value, present):
    return (isinstance(value, dict) and isinstance(value.get('reference'), str)
            and value['reference'] not in present)


#: Backbone elements whose one reference is required: a performer without
#: its actor, or a link without its `other`, is not sent as a stub.
_REQUIRED_REFERENCE = ('actor', 'other')


def drop_dangling_references(node, present):
    """Remove, in place, every Reference whose `reference` names nothing in
    `present` (#1058): an Encounter, Practitioner or Location the bundle
    does not carry, a `#contained` id after `contained` went, an absolute
    URL. Dropped rather than kept as a pointer a receiver cannot follow, the
    way the payor and subscriber checks already drop theirs. A backbone
    element whose required reference went goes too (_REQUIRED_REFERENCE),
    and then every object or list left empty, children first.

    An explicit stack, not recursion, so a record nested past the frame
    limit cannot turn the export into a 500 (#1062 re-check, F5)."""
    order = []
    stack = [node]
    while stack:
        item = stack.pop()
        order.append(item)
        if isinstance(item, dict):
            for key in list(item):
                value = item[key]
                if _dangles(value, present):
                    del item[key]
                elif isinstance(value, list):
                    value[:] = [i for i in value if not _dangles(
                        i, present) and not (isinstance(i, dict) and any(
                            _dangles(i.get(k), present)
                            for k in _REQUIRED_REFERENCE))]
                    stack.append(value)
                elif isinstance(value, dict):
                    stack.append(value)
        elif isinstance(item, list):
            stack.extend(i for i in item if isinstance(i, (dict, list)))
    for item in reversed(order):
        if isinstance(item, dict):
            for key in [k for k, v in item.items()
                        if isinstance(v, (dict, list)) and not v]:
                del item[key]
        else:
            item[:] = [v for v in item
                       if not (isinstance(v, (dict, list)) and not v)]


def _payor_ids(resource):
    """The Organization ids a Coverage's payor names. Only a Coverage: a
    stray `payor` on another type pulls no Organization out, since the
    token's types are the patient's consent (security review of #1062,
    F4). A malformed payor is skipped, never raised on (F1)."""
    if resource.get('resourceType') != 'Coverage':
        return set()
    payors = resource.get('payor')
    ids = set()
    for p in payors if isinstance(payors, list) else []:
        ref = p.get('reference') if isinstance(p, dict) else None
        if isinstance(ref, str):
            rtype, _, rid = ref.partition('/')
            if rtype == 'Organization' and rid and '/' not in rid:
                ids.add(rid)
    return ids


def _medication_id(resource):
    """What follows `Medication/` in the reference a MedicationRequest names
    its medicine by, or None: another type (a stray reference pulls no codes
    onto it), a medicine already coded inline, or no such reference. Not
    checked to be an id: anything else (empty, or versioned) names a
    Medication only if one is stored under exactly that id."""
    if (resource.get('resourceType') != 'MedicationRequest'
            or resource.get('medicationCodeableConcept')):
        return None
    ref = resource.get('medicationReference')
    ref = ref.get('reference') if isinstance(ref, dict) else None
    rtype, _, rid = ref.partition('/') if isinstance(ref, str) else ('',) * 3
    return rid if rtype == 'Medication' else None


def _medicine_codes(tenant, resources):
    """{Medication id: (its code, codings only or None; its status_hold
    reason or None)} for the Medications that `resources` name, fetched by id
    in this tenant, as a Coverage's payor is."""
    ids = {_medication_id(r) for r in resources} - {None}
    if not ids:
        return {}
    medicines = {}
    for row in R6Resource.query.filter(
            R6Resource.tenant_id == tenant.id,
            R6Resource.is_deleted == False,  # noqa: E712
            R6Resource.resource_type == 'Medication',
            R6Resource.id.in_(sorted(ids))).all():
        medication = row.to_fhir_json()
        medicines[row.id] = (access._codes_only(medication.get('code')),
                             _us_core_profiles.status_hold(medication))
    return medicines


def has_live_patient(tenant, patient_id):
    """Whether this tenant holds this Patient, not deleted."""
    return R6Resource.query.filter_by(
        resource_type='Patient', id=patient_id, tenant_id=tenant.id,
        is_deleted=False).first() is not None


def collect(tenant, types, patient_id, profile, *, stamp=True):
    """The entries an export sends, the types among them, and a count of
    the records kept home, by (type, reason).

    Only `types`, only rows of the one patient (a Patient by id, anything
    else by its subject/patient/beneficiary reference, none of them
    naming anyone else: is_about_patient), not deleted. The caller
    refuses when that patient has no live Patient record (#1312). Each
    row goes through `profile`, then the payor Organizations its Coverage
    references are fetched by id in this tenant, never by type. An entry
    without a fullUrl we would serve is not sent.

    A MedicationRequest that names its medicine by reference carries the
    referenced Medication's codes instead (_medicine_codes): the Medication
    itself is not sent, and an order that names no medicine tells a clinic
    nothing. Codes only; its label is ours, like any other.

    A row its source marked entered-in-error, whose status is malformed, or
    that carries a modifierExtension is never sent, claimed or not
    (r6/us_core_profiles.py status_hold).

    The claim gate (#1058): a row that carries an allow-listed claim for
    its own type goes, read BEFORE `profile` runs (a profile may drop
    `meta.profile`). A row without one goes only if
    r6/us_core_profiles.py `classify` passes it, as it will leave; with
    `stamp`, it then carries that one claim and no other. Otherwise it is
    counted under classify's reason and not sent.

    References naming nothing in the bundle are dropped
    (drop_dangling_references), except the named patient's: a Condition's
    `subject` is required, and the clinic knows whose check-in it is. Any
    record the export changes is checked again: an unclaimed one by
    `classify`, one claimed on arrival for the required elements and
    references the export's drops and strips could take (`lost_required`),
    so no claim goes out on a record the export broke."""
    rows = R6Resource.query.filter(
        R6Resource.tenant_id == tenant.id,
        R6Resource.is_deleted == False,  # noqa: E712
        R6Resource.resource_type.in_(types),
    ).order_by(R6Resource.resource_type, R6Resource.id).all()

    own = f'Patient/{patient_id}'
    held = {}

    def hold(rtype, reason):
        held[(rtype, reason)] = held.get((rtype, reason), 0) + 1

    candidates = []
    loaded = [(row, row.to_fhir_json()) for row in rows]
    medicines = _medicine_codes(tenant, [
        s for _, s in loaded if isinstance(s.get('subject'), dict)
        and s['subject'].get('reference') == own])
    for row, stored in loaded:
        if row.resource_type == 'Patient':
            if row.id != patient_id:
                continue
        else:
            ref = next((r.get('reference') for r in (
                stored.get('subject'), stored.get('patient'),
                stored.get('beneficiary')) if isinstance(r, dict)), None)
            # Not counted in X-Records-Held yet (#1322): one that also names
            # somebody else, or names this patient by an absolute or
            # versioned reference.
            if ref != own or not is_about_patient(stored, patient_id):
                continue
        # A record its source withdrew, whose status we cannot read, or
        # that carries a modifier we would drop, is never sent, claimed or
        # not. Nor is an order for a Medication like that. The order is read
        # before its medicine is swapped in, which removes an element.
        medicine, withdrawn = medicines.get(_medication_id(stored),
                                            (None, None))
        reason = _us_core_profiles.status_hold(stored) or withdrawn
        if reason:
            hold(row.resource_type, reason)
            continue
        if medicine:
            del stored['medicationReference']
            stored['medicationCodeableConcept'] = medicine
        claimed = has_claim(stored)
        # Whether a claimed record met its required elements as stored (a
        # value given only as `_x` counts): if it did and the export's own
        # strips and drops take one away, it is held below.
        met = claimed and _us_core_profiles.lost_required(
            stored, as_stored=True) is None
        resource = profile(
            stored, patient_id=patient_id, stored_meta=stored_meta(row))
        if full_url(resource) is not None:
            candidates.append((resource, claimed, met))

    payor_ids = set()
    for resource, _, _ in candidates:
        payor_ids |= _payor_ids(resource)
    orgs = []
    if payor_ids:
        for org in R6Resource.query.filter(
                R6Resource.tenant_id == tenant.id,
                R6Resource.is_deleted == False,  # noqa: E712
                R6Resource.resource_type == 'Organization',
                R6Resource.id.in_(sorted(payor_ids)),
        ).order_by(R6Resource.id).all():
            resource = profile(org.to_fhir_json(), patient_id=patient_id,
                               stored_meta=stored_meta(org))
            if full_url(resource) is not None:
                orgs.append(resource)

    present = ({own} | {_key(r) for r, _, _ in candidates}
               | {_key(o) for o in orgs})
    kept = []
    for resource, claimed, met in candidates:
        drop_dangling_references(resource, present)
        if claimed:
            # The claim arrived with the record; what the export took from
            # it (a Coverage's only payor, a gender given only as
            # `_gender`) can break it. One that never met it upstream is
            # the upstream's claim, sent as before.
            reason = _us_core_profiles.lost_required(resource) if met else None
            if reason:
                hold(resource['resourceType'], reason)
                continue
        else:
            claim, reason = _us_core_profiles.classify(resource)
            if claim is None:
                hold(resource['resourceType'], reason)
                continue
            if stamp:
                meta = resource.get('meta')
                if not isinstance(meta, dict):
                    meta = resource['meta'] = {}
                meta['profile'] = [claim]
        kept.append((resource, claimed, met))

    # A held record takes its payor with it, and nothing kept may point at
    # it; a record the drop changes is checked again, as above, until
    # nothing more is held. Organizations are not classified: a payor is
    # named by reference.
    while True:
        payor_ids = set()
        for resource, _, _ in kept:
            payor_ids |= _payor_ids(resource)
        orgs = [o for o in orgs if o['id'] in payor_ids]
        present = ({own} | {_key(r) for r, _, _ in kept}
                   | {_key(o) for o in orgs})
        still = []
        for resource, claimed, met in kept:
            reason = None
            if _drop_changed(resource, present):
                if not claimed:
                    reason = _us_core_profiles.classify(resource)[1]
                elif met:
                    reason = _us_core_profiles.lost_required(resource)
            if reason:
                hold(resource['resourceType'], reason)
            else:
                still.append((resource, claimed, met))
        if len(still) == len(kept):
            break
        kept = still
    kept = [r for r, _, _ in kept] + orgs

    entries = [_entry(r) for r in kept]
    return entries, {r['resourceType'] for r in kept}, held


def _drop_changed(resource, present):
    """drop_dangling_references on `resource`; True if it removed
    anything."""
    before = json.dumps(resource, sort_keys=True)
    drop_dangling_references(resource, present)
    return json.dumps(resource, sort_keys=True) != before


def held_detail(held):
    """The audit detail's suffix for `held`: a count, no reasons."""
    return f'; held={sum(held.values())}' if held else ''


def held_header(held):
    """The X-Records-Held value for `held` (collect), or None when nothing
    was kept home: {type: {reason: count}}, every word ours."""
    if not held:
        return None
    out = {}
    for (rtype, reason), count in sorted(held.items()):
        out.setdefault(rtype, {})[reason] = count
    return json.dumps(out, separators=(',', ':'), sort_keys=True)


def collection(entries):
    """A `collection` Bundle of `entries`, stamped now."""
    return {
        'resourceType': 'Bundle',
        'type': 'collection',
        'timestamp': datetime.now(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%f')[:-3] + 'Z',
        'entry': entries,
    }


def mint(tenant_id, body):
    """The check-in branch of issue_step_up_token (r6/routes.py), behind its
    `_internal_mint_authorized` gate. A ttl, aud, op or scope in the body is
    refused, not ignored: a caller who asked for one would otherwise believe
    they had it."""
    if body.get('purpose') != 'checkin':
        return jsonify({'error': 'purpose must be "checkin" or absent'}), 400
    if set(body) - {'tenant_id', 'purpose', 'resource_types'}:
        return jsonify({'error': 'a checkin token takes only tenant_id, '
                                 'purpose and resource_types'}), 400
    types = parse_types(body.get('resource_types'))
    if types is None:
        return jsonify({'error': 'resource_types must be a non-empty array '
                                 'of: ' + ', '.join(sorted(CHECKIN_TYPES))}), 400
    try:
        token = stepup.generate_step_up_token(
            tenant_id, agent_id=AUDIT_AGENT, ttl_seconds=TOKEN_TTL_SECONDS,
            scope='read', audience=AUDIENCE, operation=operation(types))
    except ValueError as e:
        return jsonify({'error': str(e)}), 500
    return jsonify({'token': token, 'tenant_id': tenant_id, 'scope': 'read',
                    'expires_in': TOKEN_TTL_SECONDS})


def export(tenant, body):
    """$share-bundle profile=checkin (FHI-53).

    - Gate: a token minted for exactly this type set (`aud` checkin-export,
      `op` from r6/checkin.operation), single use. The cached general token
      has no `aud` and is refused; a subset or superset is refused.
    - `patient_id` and a valid type set are required, checked before the
      token is spent; a 400 is audited. Only that patient's rows go out.
    - Only rows carrying an allow-listed claim for their own type go out,
      or rows r6/us_core_profiles.py classify passes, which then carry
      that claim (collect, #1058). The rest are counted by fixed reason in
      the X-Records-Held header and the audit row; no record content.
    - No live Patient of that id (absent, deleted): 422, audited, token not
      spent.
    - References naming nothing in the bundle are dropped (collect).
    - Each row goes through r6/access.py _checkin_profile. Payor Organizations
      are fetched by the ids the exported Coverage references, in this
      tenant, never by type.
    - Every entry carries an absolute fullUrl on our public base (full_url,
      public_base). In production without one: 503, audited, token not
      spent.
    - A record's own HTEST test-data marker stays on it (stored_meta).
    - Over MAX_BUNDLE_BYTES: 413, no bundle, audited as a failure, and the
      token is not spent. Never truncated.
    - One AuditEvent, from fixed words.
    """
    # The request is checked BEFORE the grant, so a malformed one does not
    # spend the single-use token (#963 security review F4). Both checks are
    # about the request, not the credential, and answer the same to anyone.
    types = parse_types(body.get('resource_types'))
    patient_id = body.get('patient_id')
    if types is None or not (isinstance(patient_id, str)
                             and _PATIENT_ID.fullmatch(patient_id)):
        add_audit_event(
            'read', resource_type='Bundle', resource_id='share-bundle',
            agent_id=AUDIT_AGENT, tenant_id=tenant.id, outcome='failure',
            detail='share-bundle export (profile=checkin) refused: '
                   'resource_types or patient_id missing or malformed')
        db.session.commit()
        return jsonify({'resourceType': 'OperationOutcome', 'issue': [{
            'severity': 'error', 'code': 'required',
            'diagnostics': 'profile "checkin" requires resource_types from '
                           'the check-in set and a patient_id'}]}), 400

    # Fail closed before the grant (FHI-61): a production engine with no
    # public base would publish its internal host. Any caller gets the same
    # answer, and the token is not spent.
    if public_base() is None:
        add_audit_event(
            'read', resource_type='Bundle', resource_id='share-bundle',
            agent_id=AUDIT_AGENT, tenant_id=tenant.id, outcome='failure',
            detail='share-bundle export (profile=checkin) refused: '
                   'PUBLIC_BASE_URL is not configured')
        db.session.commit()
        return jsonify({'error': 'checkin_unavailable'}), 503

    # Checked here without spending; spent only once the bundle is known to
    # fit, so a 413 does not burn it. A narrower retry still needs a newly
    # minted token: the type set must match the token's `op` exactly.
    grant = dict(scope=access.Scope.TENANT_BOUND, tenant=tenant,
                 audience=AUDIENCE, operation=operation(types),
                 absent_status=401, rejected_status=401)
    access.require_grant(**grant)

    # Refused, not an empty bundle that reads as "no records", and the token
    # is not spent. After the grant, so only its holder learns it.
    if not has_live_patient(tenant, patient_id):
        add_audit_event(
            'read', resource_type='Bundle', resource_id='share-bundle',
            agent_id=AUDIT_AGENT, tenant_id=tenant.id, outcome='failure',
            detail='share-bundle export (profile=checkin) refused: '
                   'no live patient record')
        db.session.commit()
        return jsonify({'resourceType': 'OperationOutcome', 'issue': [{
            'severity': 'error', 'code': 'not-found',
            'diagnostics': 'the named patient has no patient record '
                           'here'}]}), 422

    entries, type_set, held = collect(tenant, types, patient_id,
                                      access._checkin_profile)
    bundle = collection(entries)
    payload = json.dumps(bundle)
    if len(payload.encode('utf-8')) > MAX_BUNDLE_BYTES:
        add_audit_event(
            'read', resource_type='Bundle', resource_id='share-bundle',
            agent_id=AUDIT_AGENT, tenant_id=tenant.id, outcome='failure',
            detail=('share-bundle export (profile=checkin) refused: over the '
                    f'size limit; types={",".join(types)}'))
        db.session.commit()
        return jsonify({'error': 'checkin_too_large'}), 413

    access.require_grant(**grant, consume_nonce=True)
    add_audit_event(
        'read', resource_type='Bundle', resource_id='share-bundle',
        agent_id=AUDIT_AGENT, tenant_id=tenant.id,
        detail=(f'share-bundle export (profile=checkin): {len(entries)} '
                f'resources across {len(type_set)} type(s); '
                f'types={",".join(types)}{held_detail(held)}'))
    db.session.commit()
    resp = Response(payload, status=200, mimetype='application/fhir+json')
    if held:
        resp.headers['X-Records-Held'] = held_header(held)
    return resp
