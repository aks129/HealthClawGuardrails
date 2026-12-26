"""Type-safe readers for stored FHIR resources, and strict JSON out.

The write API stores what it is given, and so does an upstream feed, so any
field may hold a string, a list, a number or null where FHIR says object.
Read as `res.get("subject", {}).get("reference")`, one such row raised and
turned a whole operation into a 500 for every patient in the tenant (#869,
#879). Every engine reader goes through these instead: a field of the wrong
shape reads as absent, and the row is skipped or counted, never fatal.

The second half is the response. Python's json writes a non-finite float as
a bare `NaN` or `Infinity` token, which strict parsers, the browser's
`JSON.parse` among them, refuse. `StrictJSONProvider` drops each one (a
null property is invalid FHIR JSON) and then serializes with
`allow_nan=False`, so no Flask JSON response can carry one. `strict_dumps` does the same for JSON nested in a string,
such as a Parameters `valueString`.
"""

import json
import math
import re

from flask.json.provider import DefaultJSONProvider

from r6.resource_ids import RESOURCE_ID


def as_dict(value):
    """`value` when it is a JSON object, else {}."""
    return value if isinstance(value, dict) else {}


def as_list(value):
    """`value` when it is a JSON array, else []."""
    return value if isinstance(value, list) else []


def is_number(value):
    """An int or float that float arithmetic can hold. bool is an int
    subclass and is excluded, and so are NaN and the infinities: none of them
    is a measurement. So is an int too large for a float (`10**400` parses
    from JSON as one): `math.isfinite` and any mean over it raise
    OverflowError."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:
        return False


def subject_reference(res, field="subject"):
    """`res[field].reference` when it is a string, else None."""
    ref = as_dict(as_dict(res).get(field)).get("reference")
    return ref if isinstance(ref, str) else None


_ID = RESOURCE_ID
_VERSION = rf"(?:/_history/{_ID})?"
#: Each is matched in full (`fullmatch`): nothing before, nothing after, not
#: even a trailing newline. A relative reference is exactly <Type>/<id>; an
#: absolute one is a URL whose path ENDS in /<Type>/<id>.
_RELATIVE = re.compile(rf"([A-Za-z]+)/({_ID}){_VERSION}")
_ABSOLUTE = re.compile(
    rf"https?://[^/\s?#]+(?:/[^/\s?#]+)*/([A-Za-z]+)/({_ID}){_VERSION}")
_URN_UUID = re.compile(rf"urn:uuid:({_ID})")


def referenced_patient_id(ref):
    """The Patient id a reference names, or None (`referenced_id`)."""
    return referenced_id(ref, "Patient")


def referenced_id(ref, resource_type):
    """The id of the `resource_type` a reference names, or None.

    Three forms, because real feeds use all three and an exact string test
    against `Patient/<id>` silently dropped the other two (#867):

      <Type>/<id>                      relative, optionally /_history/<v>
      https://host/.../<Type>/<id>     absolute; the id decides, not the host
      urn:uuid:<id>                    a bundle-local id. The Fasten ingester
                                       and the upload path keep the upstream
                                       id as the row id and store no fullUrl,
                                       so it resolves against that id.

    A `urn:uuid:` names no type, so it is one only when the caller compares
    it with the id of a row of that type. Every tenant's rows are already
    scoped by tenant_id; the host of an absolute URL widens nothing.
    """
    if not isinstance(ref, str):
        return None
    # A dot-segment can walk a path anywhere ("Patient/../Patient/x",
    # "https://h/a/../Patient/x"), and "." or ".." is no one's id.
    if "." in ref and any(seg in (".", "..") for seg in ref.split("/")):
        return None
    m = _RELATIVE.fullmatch(ref) or _ABSOLUTE.fullmatch(ref)
    if m and m.group(1) != resource_type:
        return None
    m = m or _URN_UUID.fullmatch(ref)
    # The split above cannot see a `urn:uuid:` form, which has no "/", so
    # "urn:uuid:.." resolved to the id "..". Refuse it on the captured id,
    # which covers every form.
    rid = m.group(m.lastindex) if m else None
    return None if rid in (".", "..") else rid


#: Where a record names the patient it is about.
_PATIENT_FIELDS = ("subject", "patient", "beneficiary")


def patient_named(resource):
    """The id of the one patient `resource` names as its subject, patient or
    beneficiary, or None: it names nobody, two people, or somebody in a shape
    we cannot read."""
    ids = {referenced_patient_id(as_dict(resource[f]).get("reference"))
           for f in _PATIENT_FIELDS if resource.get(f) is not None}
    return ids.pop() if len(ids) == 1 else None


def is_about_patient(resource, patient_id):
    """True when `resource` names this patient and nobody else.

    The rule for a record leaving the account, so it never guesses: one that
    names no patient, or names one in a shape we cannot read, is not shown to
    be this patient's and is False (#1312). Not the rule for the owner's own
    reads, which is `subject_match` in r6/caregaps/routes.py.
    """
    return patient_id is not None and patient_named(resource) == patient_id


def codings(concept):
    """The Coding objects of a CodeableConcept, skipping anything else."""
    return [c for c in as_list(as_dict(concept).get("coding"))
            if isinstance(c, dict)]


def coding_code(coding):
    """`coding.code` when it is a non-empty string, else None."""
    code = as_dict(coding).get("code")
    return code if isinstance(code, str) and code else None


def coding_system(coding):
    """`coding.system` when it is a string, else ""."""
    system = as_dict(coding).get("system")
    return system if isinstance(system, str) else ""


def codes(concept):
    """The string codes of a CodeableConcept, in order."""
    return [c for c in map(coding_code, codings(concept)) if c]


#: Keys that make a dict a CodeableConcept rather than a Coding's own value.
_CONCEPT_KEYS = ("coding", "text", "extension")


def is_coding_shaped(node):
    """A dict that is, or poses as, a Coding: it has `system` or `code`, no
    `coding` list of its own, and is not a resource. Where it sits does not
    matter: valueCoding, an extension's valueCoding at any depth, `class`,
    meta.tag and meta.security all hold Codings with no `coding` around
    them (R886-1)."""
    return (isinstance(node, dict) and "resourceType" not in node
            and "coding" not in node and ("system" in node or "code" in node))


def code_shape(value, *, in_coding_list):
    """What a `code` beside a `system` holds, for redaction and the validator
    to treat alike: "string", "int", "codings", "concept" or "bad".

    Inside a `coding` list the dict is known to be a Coding, so its code is a
    string or an int and nothing else. Elsewhere a `code` key can belong to
    a parent element instead: a list of Codings (Questionnaire.item.code) or
    a CodeableConcept (component.code, even one carrying only an extension).
    Anything else, an object with none of a CodeableConcept's keys among
    them, is no code and can carry any text.
    """
    if isinstance(value, str):
        return "string"
    if isinstance(value, int) and not isinstance(value, bool):
        return "int"
    if in_coding_list:
        return "bad"
    if isinstance(value, list):
        return "codings"
    if isinstance(value, dict) and any(k in value for k in _CONCEPT_KEYS):
        return "concept"
    return "bad"


def string_field(res, field):
    """`res[field]` when it is a string, else ""."""
    value = as_dict(res).get(field)
    return value if isinstance(value, str) else ""


def _non_finite(value):
    return isinstance(value, float) and not math.isfinite(value)


def finite(value):
    """`value` with every non-finite float, at any depth, dropped: the key
    from an object, the element from an array. Not written as null, because
    a null property is invalid FHIR JSON. Only a bare top-level non-finite,
    which has nowhere to be dropped from, becomes None.

    Only dicts, lists and tuples are walked; dataclasses, UUIDs and Decimals
    pass through untouched for the JSON provider's `default` to handle.
    """
    if _non_finite(value):
        return None
    if isinstance(value, dict):
        return {k: finite(v) for k, v in value.items() if not _non_finite(v)}
    if isinstance(value, (list, tuple)):
        return [finite(v) for v in value if not _non_finite(v)]
    return value


def strict_dumps(value, **kwargs):
    """json.dumps that drops a non-finite float and never emits a bare NaN
    or Infinity token."""
    kwargs.setdefault("allow_nan", False)
    return json.dumps(finite(value), **kwargs)


class StrictJSONProvider(DefaultJSONProvider):
    """Flask's JSON provider with non-finite floats dropped.

    Sanitising first means `allow_nan=False` never raises for a stored NaN:
    the response is strict JSON, not a new 500.
    """

    def dumps(self, obj, **kwargs):
        kwargs.setdefault("allow_nan", False)
        return super().dumps(finite(obj), **kwargs)
