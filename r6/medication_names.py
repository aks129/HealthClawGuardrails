"""Names for medicine records that point at a Medication (#1364).

A real portal sends MedicationRequest with `medicationReference` and no code
of its own: the RxNorm code is on a separate Medication. Read alone, every
such order is a medicine we cannot name. The visit brief and the intake
review both list medicines, so both follow the reference here.
"""

from r6.models import R6Resource
from r6.redaction import apply_redaction
from r6.safe_read import as_dict, as_list, referenced_id


def _reference(resource):
    """The reference a record needs for its name, or None when it says its
    medicine itself. After redaction a `text` is the server's own words for
    the code, so its presence means there is nothing to look up."""
    if as_dict(resource.get("medicationCodeableConcept")).get("text"):
        return None
    return as_dict(resource.get("medicationReference")).get("reference")


def _code(medication):
    """The redacted code of a Medication, or None if it was made in error."""
    medication = apply_redaction(medication)
    code = medication.get("code")
    return (code if isinstance(code, dict)
            and medication.get("status") != "entered-in-error" else None)


def _contained_code(resource, ref):
    """The code of the Medication inside the record that `#id` points at."""
    return next((_code(m) for m in map(as_dict, as_list(
        resource.get("contained")))
        if m.get("resourceType") == "Medication" and m.get("id")
        and ref == f"#{m['id']}"), None)


def with_medication_names(resources, tenant_id):
    """`resources`, where each record that names its medicine only by
    reference carries that Medication's code as `medicationCodeableConcept`.

    `resources` must already be redacted: a `text` on the record's own code
    is taken as its name. The Medication, stored or inside the record, is
    redacted here, so its name is r6/terminology.py's label for the code, never the
    `display` or `text` the source sent. Only a live Medication in
    `tenant_id` is read. When there is none, or it was made in error, the
    record comes back as it was: still listed, with no name. The records
    passed in are not changed.
    """
    refs = [_reference(resource) for resource in resources]
    wanted = {referenced_id(ref, "Medication") for ref in refs} - {None}
    rows = R6Resource.query.filter(
        R6Resource.tenant_id == tenant_id,
        R6Resource.resource_type == "Medication",
        R6Resource.is_deleted.is_(False),
        R6Resource.id.in_(wanted)).all() if wanted else []
    stored = {row.id: _code(row.to_fhir_json()) for row in rows}
    out = []
    for resource, ref in zip(resources, refs):
        concept = (stored.get(referenced_id(ref, "Medication"))
                   or _contained_code(resource, ref))
        out.append(dict(resource, medicationCodeableConcept=concept)
                   if concept else resource)
    return out
