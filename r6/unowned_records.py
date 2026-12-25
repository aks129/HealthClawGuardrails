"""Has an import left this tenant with records that belong to nobody?

An import can store clinical records and no Patient. Nothing in the tenant
then says whose they are, so an app the account holder approved earlier must
not go on reading them (#1335). r6.oauth.grant_refusal is the one caller; it
asks for the read gate and for introspection.

The account holder's own app is not asked: it has to see the state to
explain it.
"""
from __future__ import annotations

from r6.runtime_config import is_public_tenant

#: The channels of r6/record_source.py that bring in somebody's records. Not
#: 'sample', which is made up, and not an untagged row, which is a direct
#: write or older than the tag.
IMPORTED = ('fasten', 'upload')


def imported_without_patient(tenant_id) -> bool:
    """True when an import stored records here and no live Patient is stored.

    The records are asked, not the state of the last job: a retry sets its
    job back to pending and zero while what an earlier run stored is still
    here. So it is also True while a first import has stored records and not
    yet its Patient, and False again as soon as the Patient lands.

    Records from before the channel tag are known only by a job that counted
    some. If such a job is retried, its count starts again and this answers
    False until the retry has stored something.

    False for a public tenant. A failed lookup raises, and no caller catches
    it, so nothing is served."""
    if not tenant_id or is_public_tenant(tenant_id):
        return False
    # Lazy: r6.fasten imports the access kernel, which imports r6.oauth.
    from r6.fasten.models import FastenJob
    from r6.models import R6Resource

    live = R6Resource.query.filter_by(tenant_id=tenant_id, is_deleted=False)
    if live.filter_by(resource_type='Patient').first() is not None:
        return False
    if live.filter(R6Resource.source.in_(IMPORTED)).first() is not None:
        return True
    return FastenJob.query.filter(
        FastenJob.tenant_id == tenant_id,
        FastenJob.ingested_resources > 0).first() is not None
