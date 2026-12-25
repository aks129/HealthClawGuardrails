"""Refusing a write to a completed form's records (#1171).

The rule itself is `delivered_record_locked` in r6/actions/rails/form_fill.py.
These are the FHIR routes' refusal and its audit row, kept out of
r6/routes.py because that file only shrinks.
"""

from flask import request

from models import db
from r6.audit import add_audit_event


def refuse_delivered_record(tenant_id, resource_type, resource_id):
    """True, with an audited refusal, for a completed form's records."""
    from r6.actions.rails.form_fill import delivered_record_locked
    if not delivered_record_locked(tenant_id, resource_type, resource_id):
        return False
    audit_refusal(tenant_id, resource_type, resource_id)
    return True


def audit_refusal(tenant_id, resource_type, resource_id):
    """The one PHI-free audit row for a refused write to a locked record."""
    add_audit_event('update', resource_type=resource_type,
                    resource_id=resource_id, tenant_id=tenant_id,
                    agent_id=request.headers.get('X-Agent-Id'),
                    outcome='failure',
                    detail='refused: record of a completed form')
    db.session.commit()
