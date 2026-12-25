"""Refusing a write to an approved form's records (#1171).

The rule itself is `delivered_record_locked` in r6/actions/rails/form_fill.py.
These are the FHIR routes' refusal and its audit row, kept out of
r6/routes.py because that file only shrinks.
"""

from flask import jsonify, request

from models import db
from r6.audit import add_audit_event
from r6.models import LOCKED_RECORD_MESSAGE, RecordLocked

#: The audit detail for a refused write, on every door. PHI-free.
AUDIT_DETAIL = 'refused: record of an approved form'


def update(resource, new_json):
    """Rewrite the row. Returns the audited 403 when it is an approved form's
    record, else None."""
    try:
        resource.update_resource(new_json)
    except RecordLocked as e:
        tenant_id = resource.tenant_id
        db.session.rollback()
        audit_refusal(tenant_id, e.resource_type, e.resource_id)
        return jsonify({'resourceType': 'OperationOutcome', 'issue': [{
            'severity': 'error', 'code': 'security',
            'diagnostics': LOCKED_RECORD_MESSAGE}]}), 403
    return None


def audit_refusal(tenant_id, resource_type, resource_id):
    """The one PHI-free audit row for a refused write to a locked record."""
    add_audit_event('update', resource_type=resource_type,
                    resource_id=resource_id, tenant_id=tenant_id,
                    agent_id=request.headers.get('X-Agent-Id'),
                    outcome='failure', detail=AUDIT_DETAIL)
    db.session.commit()


def keep_refusals(tenant_id, agent_id, entries, errors):
    """Audit again the locked records an import had refused before the whole
    import was dropped, since dropping it rolled those rows back.

    File upload only: the connected-app and portal imports do not call this,
    so they can still lose the row when the reused Patient id is found only
    while storing (#1342)."""
    from r6.fasten.ingester import storable_id
    for error in errors:
        if error['code'] == 'locked_record':
            resource = entries[error['index']]['resource']
            add_audit_event('update', resource_type=resource['resourceType'],
                            resource_id=storable_id(resource['id']),
                            tenant_id=tenant_id, agent_id=agent_id,
                            outcome='failure', detail=AUDIT_DETAIL)
    db.session.commit()
