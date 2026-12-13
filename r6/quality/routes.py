"""FHIR $evaluate-measure for NQF 0018 — Flask handler.

Registered on r6_blueprint (under /r6/fhir) so it shares tenant enforcement.
Read-shaped: tenant-read-authenticated + AuditEvent. Computes the measure from
the tenant's stored Patient / Condition / Observation resources.
"""

import datetime as dt
import logging

from flask import request, jsonify

from r6.access import TenantSource, tenant_from_request
from models import db
from r6.models import R6Resource
from r6.audit import add_audit_event
from r6.safe_read import subject_reference
from r6.quality.measures import evaluate_nqf0018, evaluate_population
from r6.quality.report import (
    build_individual_report, build_summary_report, build_measure_resource,
)

logger = logging.getLogger(__name__)

MEASURE_ID = "nqf0018-controlling-high-bp"


def _default_measurement_period(today=None):
    today = today or dt.date.today()
    return f"{today.year}-01-01", f"{today.year}-12-31"


def register_quality_routes(blueprint, deps):
    operation_outcome = deps["operation_outcome"]
    authenticate_tenant_read = deps["authenticate_tenant_read"]

    def _param(params, name):
        for p in params.get("parameter", []):
            if p.get("name") == name:
                return (p.get("valueString") or p.get("valueDate")
                        or p.get("valueReference", {}).get("reference"))
        return None

    def _load(resource_type, tenant_id):
        # Live rows only: a deleted Patient is not in the population and a
        # deleted reading cannot decide whether BP is controlled.
        return [r.to_fhir_json() for r in R6Resource.query.filter_by(
            resource_type=resource_type, tenant_id=tenant_id,
            is_deleted=False).all()]

    def _for_subject(resources, patient_id):
        # Imported here, as labs and the brief do, not at module scope.
        from r6.caregaps.routes import referenced_patient_id
        # Relative, absolute and urn:uuid references all match (#893).
        # A subject of the wrong shape, or none, matches nobody (#879).
        # A Patient with no id matches nothing, or None == None would.
        if patient_id is None:
            return []
        return [r for r in resources
                if referenced_patient_id(subject_reference(r)) == patient_id]

    @blueprint.route(f"/Measure/{MEASURE_ID}", methods=["GET"])
    def get_measure():
        return jsonify(build_measure_resource()), 200

    @blueprint.route(f"/Measure/{MEASURE_ID}/$evaluate-measure",
                     methods=["POST", "GET"])
    def evaluate_measure():
        from r6.caregaps.routes import referenced_patient_id
        # enforce_tenant_id already refused an absent or malformed id.
        tenant_id = tenant_from_request(sources=(TenantSource.HEADER,)).id
        auth_err = authenticate_tenant_read(tenant_id)
        if auth_err is not None:
            return auth_err[0], auth_err[1]

        params = request.get_json(silent=True) or {}
        default_start, default_end = _default_measurement_period()
        period_start = (_param(params, "periodStart")
                        or request.args.get("periodStart")
                        or default_start)
        period_end = (_param(params, "periodEnd")
                      or request.args.get("periodEnd")
                      or default_end)
        subject = (_param(params, "subject")
                   or request.args.get("subject"))

        patients = _load("Patient", tenant_id)
        conditions = _load("Condition", tenant_id)
        observations = _load("Observation", tenant_id)

        if subject:
            subj_ref = (subject if "/" in subject or ":" in subject
                        else f"Patient/{subject}")
            pid = referenced_patient_id(subj_ref)
            patient = next(
                (p for p in patients
                 if pid is not None and p.get("id") == pid), None)
            if patient is None:
                return jsonify(operation_outcome(
                    "error", "not-found", "subject Patient not found")), 404
            result = evaluate_nqf0018(
                patient, _for_subject(conditions, pid),
                _for_subject(observations, pid), period_start, period_end)
            # The tenant's own Patient, not the reference as sent: an
            # absolute or urn:uuid subject names it on another server.
            report = build_individual_report(f"Patient/{pid}", result,
                                             period_start, period_end)
            # Not the result: one patient's control status is clinical (#1239).
            detail = "nqf0018 individual"
        else:
            cohort = [{
                "patient": p,
                "conditions": _for_subject(conditions, p.get("id")),
                "observations": _for_subject(observations, p.get("id")),
            } for p in patients]
            pop = evaluate_population(cohort, period_start, period_end)
            report = build_summary_report(pop, period_start, period_end)
            detail = (f"nqf0018 summary rate={pop['performance_rate']} "
                      f"n={pop['numerator']}/{pop['denominator']}")

        add_audit_event("read", "Measure", MEASURE_ID,
                        agent_id=request.headers.get("X-Agent-Id"),
                        tenant_id=tenant_id, detail=detail)
        db.session.commit()
        return jsonify(report), 200

    return evaluate_measure
