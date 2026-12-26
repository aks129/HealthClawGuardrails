"""Is this Patient our made-up sample person?

A form made from sample records must say so, and a real person's form must
never say it. So the answer comes only from what the server recorded: the
tenant allowlist, the channel the row arrived through, and the seed's own
record id. Never from a name, and never from a tag inside the record, which
an import or a write token can set.

NOT COVERED: a bundle a caller posts to /internal/seed. The seed records no
channel for it (r6/seed.py), because somebody else chose the content, so a
made-up person loaded that way into a private tenant reads as not a sample.
A record somebody writes directly under the sample's own id, with no channel,
reads as the sample.
"""

from models import db
from r6.access import audit
from r6.models import R6Resource
from r6.runtime_config import is_public_tenant

#: The built-in sample Patient's fixed id (r6/seed.py).
#: tests/actions/test_intake_pdf_sample_label.py holds the two equal.
SAMPLE_PATIENT_ID = 'demo-patient-rivera'


def is_sample_patient(tenant_id, patient_id) -> bool:
    """True when `patient_id` in this tenant is made up.

    A public tenant holds synthetic records only, by definition of the list.
    Elsewhere the recorded channel decides. Where there is none, the seed's
    own id does: rewriting the sample clears its channel, and a sample seeded
    before the channel existed never had one. A deleted row still counts, so
    a delete between the review and the PDF does not drop the label.

    The read of the Patient row adds its AuditEvent to the caller's
    transaction, so the caller must commit."""
    if is_public_tenant(tenant_id):
        return True
    if not patient_id:
        return False
    # The channel column alone: no content of the record is read.
    source = db.session.query(R6Resource.source).filter_by(
        tenant_id=tenant_id, resource_type='Patient', id=patient_id).scalar()
    audit(tenant=tenant_id, event_type='read', resource_type='Patient',
          resource_id=patient_id,
          detail='intake pdf; sample check, record channel only')
    if source is not None:
        return source == 'sample'
    return patient_id == SAMPLE_PATIENT_ID
