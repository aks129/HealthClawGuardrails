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


def refusal(tenant_id, resource_type, resource_id):
    """The audited 403 for an approved form's records, or None."""
    from r6.actions.rails.form_fill import delivered_record_locked
    if not delivered_record_locked(tenant_id, resource_type, resource_id):
        return None
    return _refuse(tenant_id, resource_type, resource_id)


def update(resource, new_json):
    """Rewrite the row. The same 403 when it became locked after `refusal`
    was asked: the form can start being made in between."""
    try:
        resource.update_resource(new_json)
    except RecordLocked as e:
        tenant_id = resource.tenant_id
        db.session.rollback()
        return _refuse(tenant_id, e.resource_type, e.resource_id)
    return None


def audit_refusal(tenant_id, resource_type, resource_id):
    """The one PHI-free audit row for a refused write to a locked record."""
    add_audit_event('update', resource_type=resource_type,
                    resource_id=resource_id, tenant_id=tenant_id,
                    agent_id=request.headers.get('X-Agent-Id'),
                    outcome='failure', detail=AUDIT_DETAIL)
    db.session.commit()


def _refuse(tenant_id, resource_type, resource_id):
    audit_refusal(tenant_id, resource_type, resource_id)
    return jsonify({'resourceType': 'OperationOutcome', 'issue': [{
        'severity': 'error', 'code': 'security',
        'diagnostics': LOCKED_RECORD_MESSAGE}]}), 403
