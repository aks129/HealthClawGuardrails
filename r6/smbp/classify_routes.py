"""POST /r6/smbp/classify — the triage band for a reading, storing nothing.

For a client that cannot say whose reading it has, so must not save it, and
still has to give the person the right next step (#1345). The thresholds stay
in r6/smbp/triage.py.

It takes the same write grant as /reading, so a client needs no second
credential. No record is read or written, so there is no audit event, and the
numbers are not logged. POST, not GET, keeps them out of URLs.

Imported at the end of r6/smbp/routes.py, which owns the blueprint.
"""

from flask import jsonify

from r6.access import Scope, require_grant
from r6.body_guard import json_body_within_depth
from r6.smbp.routes import _oo, _tenant, smbp_blueprint
from r6.smbp.triage import classify


@smbp_blueprint.route("/classify", methods=["POST"])
def classify_reading():
    tenant = _tenant()
    if tenant is None:
        return jsonify(_oo("error", "security",
                           "X-Tenant-Id required")), 400
    # Above the parse, so an anonymous body is never read.
    require_grant(scope=Scope.WRITE, tenant=tenant,
                  absent_status=401, rejected_status=401)
    body, _too_deep = json_body_within_depth()
    try:
        systolic = int(body["systolic"])
        diastolic = int(body["diastolic"])
        symptoms = [s for s in body.get("symptoms") or []
                    if isinstance(s, str)]
    except (KeyError, ValueError, TypeError, OverflowError):
        return jsonify(_oo("error", "invalid",
                           "systolic and diastolic required")), 400
    return jsonify({"triage": classify(systolic, diastolic, symptoms)}), 200
