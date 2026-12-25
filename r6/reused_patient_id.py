"""Is an incoming Patient the person already stored under that id? (#1321)

A row is keyed by (tenant, type, id), and a Patient id is unique only inside
the system that issued it. Small FHIR servers and hand-made files use ids like
"1", so two people can arrive with the same one. Overwriting the first with
the second leaves both people's readings pointing at one Patient, so an import
that would do it is refused, and nothing it has not yet committed is kept.

The recorded channel (`R6Resource.source`) is unknown on older rows and is the
same for two portals or two connected apps, so the people are compared too.
The details are compared in memory only: never log, audit or return them.

Not covered: an import that carries no Patient, or a reading that reuses
another reading's id, goes through unchecked. Two people under one id with
identical thin details (say, only a birth year), or with one recorded channel
and the same full birth date, still count as one person. A caller's bundle to
the seed is checked only before it is stored (#1330).
"""
import json

from models import db
from r6.audit import add_audit_event
from r6.models import R6Resource

REFUSED_CODE = 'patient_id_in_use'
REFUSED_MESSAGE = (
    'These records were not added. They use a patient number that other '
    'records here already use, and we could not tell that both are about the '
    'same person. Nothing from this import was saved. Trying again will give '
    'the same answer, so please contact support.')
STOPPED_PARTWAY_MESSAGE = (
    'This import stopped partway. It uses a patient number that other records '
    'here already use, and we could not tell that both are about the same '
    'person. Some of its records were saved before we found this, so the '
    'records here may mix two people. Please contact support before relying '
    'on them.')


class ReusedPatientId(Exception):
    """The import must stop; keep nothing that is not already committed."""

    def __init__(self):
        super().__init__(REFUSED_MESSAGE)


def _words(value):
    """Lower-case words of a string or a list of strings; else none."""
    values = value if isinstance(value, list) else [value]
    return frozenset(word for v in values if isinstance(v, str)
                     for word in v.casefold().split())


def _details(patient):
    """(birth date, sex, given names, family names), '' or empty if absent."""
    birth = patient.get('birthDate')
    gender = patient.get('gender')
    names = patient.get('name')
    given, family = frozenset(), frozenset()
    for name in names if isinstance(names, list) else []:
        if not isinstance(name, dict):
            continue
        first, last = _words(name.get('given')), _words(name.get('family'))
        if not first and not last:
            # Only free text: any word of it may be either.
            first = last = _words(name.get('text'))
        given, family = given | first, family | last
    return (birth if isinstance(birth, str) else '',
            gender if isinstance(gender, str) and gender != 'unknown' else '',
            given, family)


def same_person_refresh(stored, stored_source, incoming, incoming_source):
    """True when `incoming` may replace `stored` as a refresh of one person."""
    if stored_source and incoming_source and stored_source != incoming_source:
        return False
    old, new = _details(stored), _details(incoming)
    if old == new:
        # Even when thin or empty, or such a file could never be refreshed. Two
        # people whose files say equally little are not told apart here.
        return True
    old_birth, old_sex, old_given, old_family = old
    new_birth, new_sex, new_given, new_family = new
    # A year or a month agrees with a full date inside it.
    if old_birth and new_birth and not (old_birth.startswith(new_birth)
                                        or new_birth.startswith(old_birth)):
        return False
    if old_birth == new_birth and len(old_birth) == len('YYYY-MM-DD'):
        # People change their name and sex on record, not their birth date.
        # The same recorded channel is taken as a refresh whatever the name;
        # it is not proof, since two portals share one channel.
        old_name, new_name = old_given | old_family, new_given | new_family
        return bool((stored_source and incoming_source)
                    or not old_name or not new_name or old_name & new_name)
    return bool(old_given & new_given and old_family & new_family
                and not (old_sex and new_sex and old_sex != new_sex))


def refuse_reused_id(row, incoming, source):
    """Raise ReusedPatientId unless `incoming` refreshes the stored `row`.

    A deleted row counts: that person's other records may still be live."""
    if not same_person_refresh(json.loads(row.resource_json), row.source, incoming, source):
        raise ReusedPatientId()


def refuse_reused_ids(tenant_id, resources, source, id_of=None):
    """The same check before anything is written, over any iterable of parsed
    resources. Returns how many Patients it compared. `_ingest_one` checks
    again at each write. The query reads deleted rows on purpose. `id_of`
    gives the key a writer stores an id under; by default `_ingest_one`'s."""
    from r6.fasten.ingester import storable_id  # it imports this module

    seen, compared = {}, 0
    for patient in resources:
        if not isinstance(patient, dict) or (
                patient.get('resourceType') != 'Patient'):
            continue
        patient_id = (id_of or storable_id)(patient.get('id'))
        if patient_id is None:
            continue  # none, so it gets a new one, or the writer refuses it
        compared += 1
        row = R6Resource.query.filter_by(
            tenant_id=tenant_id, resource_type='Patient',
            id=patient_id).first()
        if row is not None:
            refuse_reused_id(row, patient, source)
        # With the one before it, not the first: that is what the write meets.
        previous = seen.get(patient_id)
        if previous is not None and not same_person_refresh(
                previous, source, patient, source):
            raise ReusedPatientId()
        seen[patient_id] = patient
    return compared


def refuse_import(tenant_id, event_type, agent_id, detail='',
                  resource_type=None):
    """Drop what the request had written, audit why, and return the answer."""
    db.session.rollback()
    add_audit_event(event_type, resource_type, None, agent_id=agent_id,
                    tenant_id=tenant_id, outcome='failure',
                    detail=f'{detail} refused: {REFUSED_CODE}'.strip())
    db.session.commit()
    return {'error': REFUSED_CODE, 'message': REFUSED_MESSAGE}
