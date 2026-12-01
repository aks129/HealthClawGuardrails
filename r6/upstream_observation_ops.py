"""Observation ``$lastn`` and ``$stats`` when a FHIR server sits behind HealthClaw.

Both routes read the local store and nothing else, so over an upstream they
returned an empty result with HTTP 200 while the server held the readings.
These two functions answer them from the upstream instead. Each takes the
proxy and the request's already-validated inputs and returns
``(body, status)``; the route turns that into a response.

What this must never lose
-------------------------
1. **Nothing identified leaves.** ``$lastn`` entries go through
   ``apply_redaction`` and carry our own ``fullUrl``. ``$stats`` returns an
   aggregate and never a resource.
2. **The upstream is not trusted to filter.** ``$stats`` applies ``code`` and
   ``patient`` again to what came back.
3. **A partial page is not a statistic.** ``$stats`` refuses (422) when the
   upstream holds more matches than one page returned.
4. **Every read is audited, a rejected one as a failure**, in the caller's
   transaction (``add_audit_event``), with counts and a status in the detail.
5. **An upstream error keeps its status.** It is the proxy's sanitized
   OperationOutcome, never an empty Bundle.
"""

from __future__ import annotations

from models import db
from r6.audit import add_audit_event
from r6.health_compliance import add_disclaimer
from r6.redaction import apply_redaction, unit_is_shaped
from r6.search_fidelity import upstream_entry, upstream_total

# Most Observations $stats reads from an upstream in one request. The upstream
# is searched rather than asked for `$stats` (servers differ on whether they
# implement it), so a larger result is refused, not summarised.
UPSTREAM_STATS_MAX = 1000


def stats_result(resources, code):
    """The $stats Parameters over `resources` (dicts), filtered by `code`.

    Shared by the local and upstream paths. Returns (Parameters, count).
    """
    # Extract numeric values matching the code filter, and the unit of the
    # first of them: not of whatever Observation the tenant stored first
    values, unit = [], None
    for resource in resources:
        if code:
            obs_codings = resource.get('code', {}).get('coding', [])
            if not any(c.get('code') == code for c in obs_codings):
                continue
        vq = resource.get('valueQuantity', {})
        if isinstance(vq, dict) and 'value' in vq:
            try:
                values.append(float(vq['value']))
                unit = unit or vq.get('unit')
            except (ValueError, TypeError):
                pass

    result = {
        'resourceType': 'Parameters',
        'parameter': [{'name': 'count', 'valueInteger': len(values)}],
    }
    if values:
        result['parameter'].extend([
            {'name': 'min', 'valueDecimal': round(min(values), 2)},
            {'name': 'max', 'valueDecimal': round(max(values), 2)},
            {'name': 'mean', 'valueDecimal': round(sum(values) / len(values), 2)},
        ])
    if unit and unit_is_shaped(unit):  # stored, unredacted: shape-check
        result['parameter'].append({'name': 'unit', 'valueString': unit})
    return result, len(values)


def _subject_is(resource, patient_ref):
    """True when `resource.subject` names `patient_ref` (Patient/{id})."""
    subject = resource.get('subject')
    ref = subject.get('reference') if isinstance(subject, dict) else None
    return isinstance(ref, str) and (
        ref == patient_ref or ref.endswith('/' + patient_ref))


def _audit(tenant_id, agent_id, detail, outcome='success'):
    add_audit_event('read', 'Observation', None, agent_id=agent_id,
                    tenant_id=tenant_id, outcome=outcome, detail=detail)
    db.session.commit()


def _outcome(code, diagnostics):
    return {'resourceType': 'OperationOutcome',
            'issue': [{'severity': 'error', 'code': code,
                       'diagnostics': diagnostics}]}


def upstream_stats(proxy, tenant_id, agent_id, code, patient_ref):
    """$stats over an upstream: search, filter again, aggregate."""
    params = {'_count': UPSTREAM_STATS_MAX}
    if code:
        params['code'] = code
    if patient_ref:
        params['patient'] = patient_ref
    bundle, status = proxy.search('Observation', params)
    if status != 200:
        _audit(tenant_id, agent_id,
               f'$stats (upstream): rejected HTTP {status}', 'failure')
        return bundle, status

    entries = bundle.get('entry')
    entries = entries if isinstance(entries, list) else []
    total = upstream_total(bundle.get('total'), len(entries))
    if total > len(entries) or len(entries) >= UPSTREAM_STATS_MAX:
        _audit(tenant_id, agent_id, '$stats (upstream): result too large',
               'failure')
        return _outcome(
            'too-costly',
            f'$stats reads at most {UPSTREAM_STATS_MAX - 1} Observations '
            'from an upstream server. Narrow the request with patient or '
            'code.'), 422

    resources = [e['resource'] for e in entries
                 if isinstance(e, dict) and isinstance(e.get('resource'), dict)
                 and e['resource'].get('resourceType') == 'Observation']
    if patient_ref:
        resources = [r for r in resources if _subject_is(r, patient_ref)]
    result, count = stats_result(resources, code)
    _audit(tenant_id, agent_id,
           f'$stats (upstream): code={code}, count={count}')
    return result, 200


def upstream_lastn(proxy, tenant_id, agent_id, host_url, code, patient_ref,
                   max_n):
    """$lastn forwarded to the upstream, then through the search guardrails.

    The upstream must implement `$lastn`. One that does not answers 404 or
    501, and that status reaches the caller instead of an empty Bundle.
    """
    params = {'max': max_n}
    if code:
        params['code'] = code
    if patient_ref:
        params['patient'] = patient_ref
    bundle, status = proxy.type_operation('Observation', 'lastn', params)
    if status != 200:
        _audit(tenant_id, agent_id,
               f'$lastn (upstream): rejected HTTP {status}', 'failure')
        return bundle, status

    entries = []
    bundle_entries = bundle.get('entry')
    for entry in bundle_entries if isinstance(bundle_entries, list) else []:
        resource = entry.get('resource') if isinstance(entry, dict) else None
        # `$lastn` returns Observations; anything else in the Bundle (an
        # OperationOutcome, a stray resource) is not passed on.
        if not isinstance(resource, dict) or resource.get('resourceType') != 'Observation':
            continue
        redacted = add_disclaimer(apply_redaction(resource), 'Observation')
        redacted['_source'] = 'upstream'
        entries.append(upstream_entry(host_url, redacted))

    _audit(tenant_id, agent_id,
           f'$lastn (upstream): code={code}, max={max_n}, results={len(entries)}')
    return {'resourceType': 'Bundle', 'type': 'searchset',
            'total': len(entries), 'entry': entries, '_source': 'upstream'}, 200
