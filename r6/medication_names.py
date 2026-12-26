"""Names for medicine records that point at a Medication (#1364).

A real portal sends MedicationRequest with `medicationReference` and no code
of its own: the RxNorm code is on a separate Medication. Read alone, every
such order is a medicine we cannot name. The visit brief and the intake
review both list medicines, so both follow the reference here.
"""

from r6.models import R6Resource
from r6.redaction import apply_redaction
from r6.safe_read import as_dict, referenced_id


def _medication_id(resource):
    """The Medication a record needs for its name, or None when it has a
    name already or points at none we can follow. After redaction a `text`
    is the server's own label, so its presence means the record is named."""
    if as_dict(resource.get("medicationCodeableConcept")).get("text"):
        return None
    return referenced_id(
        as_dict(resource.get("medicationReference")).get("reference"),
        "Medication")


def with_medication_names(resources, tenant_id):
    """`resources`, where each record that names its medicine only by
    reference carries that Medication's code as `medicationCodeableConcept`.

    `resources` must already be redacted. The Medication is redacted here
    too, so its name is r6/terminology.py's label for the code, never the
    `display` or `text` the source sent. Only a live Medication in
    `tenant_id` is read. When there is none, or it was made in error, the
    record comes back as it was: still listed, with no name. The records
    passed in are not changed.
    """
    wanted = {mid for mid in map(_medication_id, resources) if mid}
    if not wanted:
        return resources
    rows = R6Resource.query.filter(
        R6Resource.tenant_id == tenant_id,
        R6Resource.resource_type == "Medication",
        R6Resource.is_deleted.is_(False),
        R6Resource.id.in_(wanted)).all()
    concepts = {}
    for row in rows:
        medication = apply_redaction(row.to_fhir_json())
        code = medication.get("code")
        if isinstance(code, dict) \
                and medication.get("status") != "entered-in-error":
            concepts[row.id] = code
    out = []
    for resource in resources:
        concept = concepts.get(_medication_id(resource))
        out.append(dict(resource, medicationCodeableConcept=concept)
                   if concept else resource)
    return out
