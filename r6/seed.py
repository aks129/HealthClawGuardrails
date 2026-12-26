"""
r6/seed.py

Shared seed logic for the demo tenant. Used by:
- main.py auto-seed on first boot (SEED_DEMO_TENANT=1)
- POST /r6/fhir/internal/seed endpoint
- scripts/seed_demo_tenant.py CLI
"""

import json
import logging
from datetime import datetime, timedelta, timezone

from models import db
from r6.models import R6Resource
from r6.audit import AuditWriteError, add_audit_event
from r6.log_safety import loggable_id
from r6.reused_patient_id import refuse_reused_ids
from r6.sdc.intake import intake_questionnaire

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Built-in demo resources: Patient + Condition (ICD-9) + 3 Obs + MedRequest
#
# EVERY resource here carries a fixed `id`, and that is load-bearing rather
# than tidy. The service's pre-deploy command, as recorded in
# docs/development.md, is set to run `seed-demo --tenant-id desktop-demo` on
# every deploy. A resource without an id takes a generated UUID, so it was
# inserted again on each of those deploys: production reached 19 Patients and
# 12 diabetes Conditions against a seed set of one and one. Adding a resource
# here without an id silently restores that, for that resource alone.
# tests/test_demo_tenant_stays_one_patient.py holds the line.
# ---------------------------------------------------------------------------

#: Dated lab series, so the sample records can show a trend (CareAgents'
#: "Has my cholesterol changed?" and the KDIGO creatinine check, #865).
#: (id suffix, LOINC, UCUM unit, [(days before seeding, value), ...]).
#: Synthetic values. No `display`: labels come from r6/terminology.py by
#: code, never from the resource's own text.
_LAB_SERIES = (
    ("ldl", "13457-7", "mg/dL",
     [(540, 162), (360, 148), (180, 131), (30, 112)]),
    ("chol", "2093-3", "mg/dL",
     [(540, 248), (360, 232), (180, 214), (30, 196)]),
    # The fourth A1c is demo-obs-a1c below, dated at seeding.
    ("a1c", "4548-4", "%",
     [(540, 9.2), (360, 8.8), (180, 8.4)]),
    # Stable, then 0.8 -> 1.3 mg/dL over six days: KDIGO criterion B
    # (1.625 x baseline within 7 days), stage 1, and invisible to A.
    ("creat", "2160-0", "mg/dL",
     [(540, 0.8), (360, 0.82), (180, 0.79), (6, 0.8), (0, 1.3)]),
)

#: Dated blood pressure panels, so the sample records can chart one (QA
#: 2026-10-22: the chart showed none). Synthetic values that bounce as
#: office readings do. Each predates demo-obs-bp below, which stays the
#: latest reading, so care gaps and the BP-control measure see what they
#: saw before. Its code too (55284-4): under 85354-9 the model's lab list
#: named one test twice, "Blood pressure" and "Blood pressure panel".
#: [(days before seeding, systolic, diastolic), ...]
_BP_SERIES = [(540, 146, 92), (360, 141, 90), (270, 144, 91),
              (180, 136, 86), (90, 134, 85), (30, 131, 83)]


def _bp_series(now: datetime) -> list[dict]:
    def part(code: str, value: int) -> dict:
        return {"code": {"coding": [{"system": "http://loinc.org",
                                     "code": code}]},
                # As demo-obs-bp states it, so the series has one unit: a
                # UCUM code here would read as "mm[Hg]" beside its "mmHg".
                "valueQuantity": {"value": value, "unit": "mmHg"}}
    return [{
        "resourceType": "Observation",
        "id": f"demo-obs-bp-{n}",
        "status": "final",
        "code": {"coding": [{"system": "http://loinc.org",
                             "code": "55284-4"}]},
        "subject": {"reference": "Patient/__PATIENT_ID__"},
        "component": [part("8480-6", systolic), part("8462-4", diastolic)],
        "effectiveDateTime": (now - timedelta(days=days_ago)).strftime(
            '%Y-%m-%dT%H:%M:%SZ'),
    } for n, (days_ago, systolic, diastolic) in enumerate(_BP_SERIES,
                                                          start=1)]


def _stored_bp_date(tenant_id: str) -> datetime | None:
    """The date of the tenant's live demo-obs-bp, or None."""
    row = (R6Resource.query
           .filter_by(tenant_id=tenant_id, resource_type='Observation',
                      id='demo-obs-bp', is_deleted=False)
           .first())
    if row is None:
        return None
    raw = row.to_fhir_json().get('effectiveDateTime')
    try:
        return datetime.fromisoformat(str(raw).replace('Z', '+00:00'))
    except ValueError:
        return None


def _lab_series(now: datetime) -> list[dict]:
    out = _bp_series(now)
    for name, loinc, unit, points in _LAB_SERIES:
        for n, (days_ago, value) in enumerate(points, start=1):
            when = (now - timedelta(days=days_ago)).strftime(
                '%Y-%m-%dT%H:%M:%SZ')
            out.append({
                "resourceType": "Observation",
                "id": f"demo-obs-{name}-{n}",
                "status": "final",
                "code": {"coding": [{"system": "http://loinc.org",
                                     "code": loinc}]},
                "subject": {"reference": "Patient/__PATIENT_ID__"},
                "valueQuantity": {"value": value, "unit": unit,
                                  "system": "http://unitsofmeasure.org",
                                  "code": unit},
                "effectiveDateTime": when,
            })
    return out


def _built_in_resources() -> list[dict]:
    """Return the default demo resource set."""
    moment = datetime.now(timezone.utc)
    now = moment.strftime('%Y-%m-%dT%H:%M:%SZ')
    return [
        {
            "resourceType": "Patient",
            "id": "demo-patient-rivera",
            "name": [{"use": "official", "family": "Rivera", "given": ["Maria", "Elena"]}],
            "birthDate": "1985-03-15",
            "gender": "female",
            "address": [{"line": ["123 Clinical Ave"], "city": "Boston", "state": "MA", "postalCode": "02101"}],
            "telecom": [{"system": "phone", "value": "617-555-0198"}],
            "identifier": [{"system": "http://example.org/mrn", "value": "MRN-2026-4471"}],
        },
        {
            "resourceType": "Condition",
            "id": "demo-condition-dm2",
            "clinicalStatus": {"coding": [{"system": "http://terminology.hl7.org/CodeSystem/condition-clinical", "code": "active"}]},
            "verificationStatus": {"coding": [{"system": "http://terminology.hl7.org/CodeSystem/condition-ver-status", "code": "confirmed"}]},
            "code": {"coding": [{"system": "http://hl7.org/fhir/sid/icd-9-cm", "code": "250.00", "display": "Diabetes mellitus without mention of complication"}]},
            "subject": {"reference": "Patient/__PATIENT_ID__"},
        },
        {
            "resourceType": "Observation",
            "id": "demo-obs-glucose",
            "status": "final",
            "code": {"coding": [{"system": "http://loinc.org", "code": "2339-0", "display": "Glucose [Mass/volume] in Blood"}]},
            "subject": {"reference": "Patient/__PATIENT_ID__"},
            "valueQuantity": {"value": 180, "unit": "mg/dL", "system": "http://unitsofmeasure.org", "code": "mg/dL"},
            "effectiveDateTime": now,
        },
        {
            "resourceType": "Observation",
            "id": "demo-obs-a1c",
            "status": "final",
            "code": {"coding": [{"system": "http://loinc.org", "code": "4548-4", "display": "Hemoglobin A1c/Hemoglobin.total in Blood"}]},
            "subject": {"reference": "Patient/__PATIENT_ID__"},
            "valueQuantity": {"value": 8.1, "unit": "%", "system": "http://unitsofmeasure.org", "code": "%"},
            "effectiveDateTime": now,
        },
        {
            "resourceType": "Observation",
            "id": "demo-obs-bp",
            "status": "final",
            "code": {"coding": [{"system": "http://loinc.org", "code": "55284-4", "display": "Blood pressure systolic and diastolic"}]},
            "subject": {"reference": "Patient/__PATIENT_ID__"},
            "component": [
                {"code": {"coding": [{"system": "http://loinc.org", "code": "8480-6", "display": "Systolic BP"}]}, "valueQuantity": {"value": 138, "unit": "mmHg"}},
                {"code": {"coding": [{"system": "http://loinc.org", "code": "8462-4", "display": "Diastolic BP"}]}, "valueQuantity": {"value": 88, "unit": "mmHg"}},
            ],
            "effectiveDateTime": now,
        },
        {
            "resourceType": "MedicationRequest",
            "id": "demo-medreq-metformin",
            "status": "active",
            "intent": "order",
            "subject": {"reference": "Patient/__PATIENT_ID__"},
            "medicationCodeableConcept": {"coding": [{"system": "http://www.nlm.nih.gov/research/umls/rxnorm", "code": "861007", "display": "Metformin 500 MG Oral Tablet"}]},
        },
        *_lab_series(moment),
        intake_questionnaire(),
    ]


# ---------------------------------------------------------------------------
# Core seed function (no Flask request context needed)
# ---------------------------------------------------------------------------

#: Codes an earlier seed used for the wrong product (#1119): 860975 is the
#: extended-release metformin tablet, and the seed meant the plain 500 mg
#: tablet, 861007. A tenant seeded before the correction keeps the old row,
#: because a row that exists is skipped; this names the rows to rewrite.
_RETIRED_SEED_CODES = ("860975",)


def _carries_a_retired_seed_code(stored_json: str, seed_json: str) -> bool:
    """True when the stored seed row still carries a code the seed dropped."""
    return any('"%s"' % code in (stored_json or "")
               and '"%s"' % code not in seed_json
               for code in _RETIRED_SEED_CODES)


def seed_demo_data(tenant_id: str = 'desktop-demo', resources: list[dict] | None = None,
                   *, source: str | None = None) -> int:
    """
    Seed a tenant with demo FHIR resources.

    Args:
        tenant_id: Target tenant (default: desktop-demo)
        resources: Custom resource list; if None, uses built-in demo data

    Returns:
        Number of resources created

    Raises:
        ReusedPatientId: a supplied list would join another person's record.
            Raised before any of the list is stored.
    """
    # Only content we wrote is ours to call made up. The built-in set always
    # is. A caller-supplied list is content somebody else chose, so its rows
    # carry no source (FHI-42) unless a trusted in-process caller (the
    # `seed-demo-history` CLI) names one. The HTTP route never passes it.
    if resources is None:
        source = 'sample'
    if resources is None:
        resources = _built_in_resources()
        # A tenant seeded before the BP history keeps its demo-obs-bp and its
        # old date. Dated from now, the history would land after it and take
        # over as the latest reading, so it is dated from that reading.
        anchor = _stored_bp_date(tenant_id)
        if anchor is not None:
            try:
                history = {r['id']: r for r in _bp_series(anchor)}
            except OverflowError:
                # A stored date too near year 1 to date back from: keep
                # the history dated from now, as on a fresh tenant.
                history = {}
            resources = [history.get(r.get('id'), r) for r in resources]
    else:
        # Each resource commits on its own and a live Patient is skipped, so
        # another person's records would join the one stored (#1321). The key
        # is the raw id: the insert below takes any, also `p_1`. Checked here
        # only: a Patient another import stores after this is not caught, and
        # the list's records then join it (#1330).
        compared = refuse_reused_ids(tenant_id, resources, source,
                                     id_of=lambda raw: str(raw) if raw else None)
        logger.info('Seed: compared %d Patient(s) before storing', compared)

    patient_id = None
    created = 0
    skipped = 0

    for resource in resources:
        rtype = resource.get('resourceType')
        if not rtype:
            continue

        resource_str = json.dumps(resource)
        if patient_id and rtype != 'Patient':
            resource_str = resource_str.replace('__PATIENT_ID__', patient_id)

        # Skip what is already seeded, rather than inserting and catching the
        # primary-key collision below. The collision path logged a warning and
        # carried on, which is indistinguishable in a deploy log from a seed
        # that had nothing to do — so the one resource that DID have a stable
        # id failed quietly on every deploy while the six without ids
        # duplicated loudly in the UI and nowhere else.
        rid = resource.get('id')
        # The lookup must SEE a tombstone, and must not count it as present.
        # A soft-deleted row still holds the composite primary key: filtering
        # it out (`is_deleted=False`, as this did until the revive below) sent
        # a deleted demo patient to the insert, which collided with the
        # tombstone, logged a warning and left the demo empty. Counting it as
        # present is #422's shape (soft-deleted rows taken for data). So: a
        # live row is skipped, a tombstone is revived, nothing else inserts.
        existing = (R6Resource.query
                    .filter_by(tenant_id=tenant_id, resource_type=rtype, id=rid)
                    .first()) if rid else None
        stale = (existing is not None and not existing.is_deleted
                 and _carries_a_retired_seed_code(existing.resource_json,
                                                  resource_str))
        if existing is not None and not existing.is_deleted and not stale:
            # Resolve the placeholder against the patient already on file, or
            # every later resource in this pass points at nothing.
            if rtype == 'Patient':
                patient_id = str(existing.id)
            skipped += 1
            continue

        if existing is not None:
            # Revive through the ingest path's own upsert rather than a
            # second copy of it: it restores the seed content, lifts the
            # tombstone and writes the 'update' AuditEvent naming the revive
            # in this transaction (#558,
            # tests/test_revive_on_reingest_is_audited.py).
            from r6.fasten.ingester import _ingest_one
            try:
                result, _ = _ingest_one(
                    json.loads(resource_str), tenant_id, agent_id='seed',
                    detail=('seed record rewritten: corrected medication code'
                            if stale else
                            'seeded via auto-seed on first boot'),
                    # A supplied list was checked above. The built-in set is
                    # ours to restore, and must not stop the app from booting.
                    source=source, check_patient=False)
            except Exception:
                # The revive and its audit row share the transaction, so
                # nothing landed; abort loudly as an audit failure does below.
                db.session.rollback()
                logger.error("Seed aborted: could not revive %s", rtype)
                raise
            if result != 'ok':
                logger.warning("Seed could not revive %s: %s", rtype, result)
                continue
            db.session.commit()
            if rtype == 'Patient':
                patient_id = str(existing.id)
            created += 1
            continue

        try:
            r = R6Resource(
                resource_type=rtype,
                resource_json=resource_str,
                # Preserve the FHIR logical id as the PK so consumers can resolve
                # the resource by it (e.g. GET /Questionnaire/healthclaw-intake).
                resource_id=rid,
                tenant_id=tenant_id,
                source=source,
            )
            db.session.add(r)
            db.session.flush()
        except Exception as e:
            # Already-seeded resources no longer reach this branch, so anything
            # landing here is unexpected. Roll back the failed insert so it
            # can't poison the final commit; prior resources are already
            # durable (each commits with its audit row below).
            db.session.rollback()
            logger.warning("Seed failed for %s: %s", rtype, type(e).__name__)  # #306
            continue

        if rtype == 'Patient':
            patient_id = str(r.id)

        try:
            add_audit_event(
                event_type='create',
                resource_type=rtype,
                resource_id=str(r.id),
                tenant_id=tenant_id,
                agent_id='seed',
                detail='seeded via auto-seed on first boot',
            )
            db.session.commit()
        except Exception as exc:
            # NOT a per-resource problem: the guardrail itself is broken, so
            # every subsequent resource would land unaudited too. Propagate
            # instead of logging 7 warnings and answering 201/created-0 (#182).
            db.session.rollback()
            logger.error("Seed aborted: audit trail unavailable for %s", rtype)
            raise AuditWriteError(
                f'audit write failed: {type(exc).__name__}') from exc
        created += 1

    db.session.commit()
    if skipped:
        logger.info("Seed complete for %s: %d created, %d already present",
                    loggable_id(tenant_id), created, skipped)
    return created
