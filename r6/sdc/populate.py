"""SDC $populate engine — Questionnaire + subject + content -> QuestionnaireResponse.

Pure function (no DB, no Flask). Supports three SDC population mechanisms:
  - Expression-based: items carrying an initialExpression (FHIRPath). These
    evaluate against a BOUNDED projection of the subject, never the stored
    Patient — see r6/sdc/expressions.py, which is where the allowlist lives
    and where the reasoning for a projection over a filter is written down.
  - Observation-based: items with an item.code (LOINC) matched against
    Observations in the supplied content.
  - List-resource-based: a `repeats: true` group whose leaves carry a
    `definition` naming a supported resource type (MedicationRequest /
    AllergyIntolerance / Condition) emits one repeat of the group per
    matching resource for the subject, resolving leaves at every nesting
    depth inside the group (see _populate_list_group).

THE THREE ARE NOT EXCLUSIVE AND NONE OF THEM DEPENDS ON WHERE THE LEAF SITS.
A leaf inside a list row that carries an initialExpression or an `item.code`
populates by that mechanism, exactly as it would outside one; the row's own
record is tried first and the rest is _resolve_answer's, which is the single
place this rule is implemented.

WHAT COUNTS AS ATTEMPTED, since it is one rule and it is read in two places:
an initialExpression, an `item.code`, or a `definition` on a leaf anywhere
under a `repeats: true` group. ALL THREE CLAUSES, INSIDE A LIST ROW AS WELL —
the engine used to implement the third alone there, so an expression leaf in
an AllergyIntolerance group was neither evaluated nor reported while the same
leaf in an Immunization group was both, which put _LIST_RESOURCE_CONFIG back
into the predicate by the back door (QA review of #584). The third clause
does NOT depend on the type the definition names — a repeating group of Immunizations is an attempted
population this file has no resolver for, so it answers nothing and reports
every leaf, rather than going silent and letting a caller read the silence
as "this patient has no immunizations".

Out of scope (v1): StructureMap-based and CQL populate.

SAFETY INVARIANT — read before touching list-resource population:
`allergies.no-known-allergies` (and `medications.no-current-medications`)
must NEVER be auto-answered here. They carry no `code` and no
initialExpression (see r6/sdc/intake.py), so the ordinary leaf-resolution
path already leaves them unanswered — and list-group population (this
module) only ever touches the *repeating* `<section>.item` groups, never
those sibling booleans. Zero matching resources means the repeating group
simply contributes zero repeats; it never flips a boolean to make up for
the absence. Enforced by tests/test_populate_lists.py::
test_zero_allergies_never_infers_no_known_allergies (the load-bearing one)
and test_zero_medications_never_infers_no_current_medications.
"""

from r6.medication_standing import LISTED, PAST, PAUSED, standing, status_note
from r6.safe_read import (as_dict, as_list, codes, codings, is_number,
                          string_field)
from r6.sdc.expressions import build_context, evaluate
from r6.sdc.intake import ANSWERED_IN_REVIEW_URL, MEDICINES_ON_HOLD_URL
from r6.terminology import canonical_system, is_encounter_concept
from r6.condition_names import join_same_name

#: Why attempted-but-unresolved leaves report, said ONCE PER RESPONSE. ONE
#: sentence for both causes, because the server does not tell the two apart
#: and must not appear to: "the projection withheld it" and "the patient has
#: no email address" read identically here on purpose.
#: `questionnaire_populate` is in the model-facing read tier, and text naming
#: a refusal would have a model tell a patient their record was held back
#: when it is simply empty.
#:
#: ONCE, not once per leaf. This constant is identical for every leaf of
#: every response, so a copy on each issue was pure repetition: it made the
#: response grow with the number of unanswered leaves TIMES a fixed
#: paragraph, and a 29.3KB request came back 3519.6KB over HTTP. The issues
#: now carry the only thing that varies — the linkId — and this sentence is
#: emitted once beside them (r6/sdc/routes.py:_issues_outcome). The CTO
#: ruling on the QA review of #576 chose this over a cap: a cap is a second
#: control to reason about and would silently truncate a legitimate long
#: form, while the amplification was entirely the repetition of a constant.
#:
#: What the caller gets instead is the allowlist, which is public — they can
#: compare it against their own expression without the server answering a
#: question about a patient to do it. (The constant this replaced was called
#: WITHHELD_BY_PROJECTION and said so; it was true for only some of the
#: leaves it was attached to, which is retro pattern 1 living in a name.)
#:
#: The expression is deliberately NOT echoed: a Questionnaire author controls
#: it, and a `where(value='...')` clause is a place to park a literal that
#: would then ride out on an OperationOutcome.
NOT_POPULATED = (
    'not populated: no value resolved. Each accompanying issue names one '
    'such item by linkId. $populate reads only the %patient projection '
    '(name, birthDate, gender, telecom phone/email, address '
    'line/city/state/postalCode) and coded content this server recognises; '
    'anything else is not read. Over this API the name, telecom and address '
    'are not shared with the assistant, so an item asking for one of them '
    'is never answered here, whatever the record holds.'
)

INITIAL_EXPRESSION_URL = (
    "http://hl7.org/fhir/uv/sdc/StructureDefinition/"
    "sdc-questionnaire-initialExpression"
)

# FHIR item.type -> QuestionnaireResponse.answer value[x] key for scalars.
_ANSWER_KEY_BY_TYPE = {
    "boolean": "valueBoolean",
    "decimal": "valueDecimal",
    "integer": "valueInteger",
    "date": "valueDate",
    "dateTime": "valueDateTime",
    "time": "valueTime",
    "string": "valueString",
    "text": "valueString",
    "url": "valueUri",
    "quantity": "valueQuantity",
}


def _codeable_concept_text(concept):
    """Best-effort human text for a CodeableConcept: .text, else first coding.display."""
    text = string_field(concept, "text")
    if text:
        return text
    for coding in codings(concept):
        display = string_field(coding, "display")
        if display:
            return display
    return None


def _medication_name(resource):
    return _codeable_concept_text(resource.get("medicationCodeableConcept"))


def _medication_dose(resource):
    instructions = as_list(resource.get("dosageInstruction"))
    return (string_field(instructions[0], "text") or None) if instructions \
        else None


def _allergy_allergen(resource):
    return _codeable_concept_text(resource.get("code"))


def _allergy_reaction(resource):
    for reaction in as_list(resource.get("reaction")):
        for manifestation in as_list(as_dict(reaction).get("manifestation")):
            text = _codeable_concept_text(manifestation)
            if text:
                return text
    return None


def _condition_name(resource):
    return _codeable_concept_text(resource.get("code"))


#: Not a set: a stored status can be a value that a set cannot hold.
#: An order with another status is listed with MEDICINE_STATUS_UNCLEAR.
_ACTIVE_MEDICATION_STATUSES = ("active", "on-hold")
#: The same for the intent. A plan is listed only when marked as reported.
_LISTED_INTENTS = ("order", "original-order", "reflex-order", "filler-order",
                   "instance-order", "plan")
_EXCLUDED_VERIFICATION_STATUSES = {"entered-in-error", "refuted"}
_ACTIVE_CONDITION_CLINICAL_STATUSES = {"active", "recurrence", "relapse"}
_CONFIRMED_CONDITION_VERIFICATION_STATUSES = {"confirmed", "provisional", "differential"}


def _status_codes(resource, field):
    return set(codes(resource.get(field)))


def _medication_request_included(resource):
    """An order on hold, or whose status is missing or unreadable, is listed
    (r6/medication_standing.py), since leaving it off would say nothing. A
    list can put those on hold apart (MEDICINES_ON_HOLD_URL). The review asks "Still taking?" of each row; a caller of $populate is told on
    the row (MEDICINE_STATUS_UNCLEAR_URL)."""
    return standing(resource) in (LISTED, PAUSED)


def _on_hold(item):
    """What a list says of orders on hold: "apart", "only" or nothing."""
    return next((ext.get("valueCode") for ext in map(
        as_dict, as_list(item.get("extension")))
        if ext.get("url") == MEDICINES_ON_HOLD_URL), None)


def _takes(item, resource):
    rule = _on_hold(item)
    return rule not in ("apart", "only") or (
        (standing(resource) == PAUSED) == (rule == "only"))


def medicine_orders(content_resources, subject):
    """[(order, name or None)] for the subject's orders, in the order given."""
    subject_ref = _reference(subject)
    return [(r, _medication_name(r)) for r in content_resources or []
            if r.get("resourceType") == "MedicationRequest"
            and _references_subject(r, "subject", subject_ref)]


def medicines_left_off(content_resources, subject):
    """[(standing, name or None, status note)] for each of the subject's orders that is
    not a row of the medicine list, in the order given. The caller must say
    so: a list with a hole in it looks complete (#1300)."""
    return [(standing(r), name, status_note(r))
            for r, name in medicine_orders(content_resources, subject)
            if not _medication_request_included(r)]


def _allergy_intolerance_included(resource):
    verification = _status_codes(resource, "verificationStatus")
    return not (verification & _EXCLUDED_VERIFICATION_STATUSES)


def _condition_included(resource):
    clinical = _status_codes(resource, "clinicalStatus")
    verification = _status_codes(resource, "verificationStatus")
    if clinical and not (clinical & _ACTIVE_CONDITION_CLINICAL_STATUSES):
        return False
    if verification and not (verification & _CONFIRMED_CONDITION_VERIFICATION_STATUSES):
        return False
    return True


#: Code systems that say a code is missing, not what the condition is.
_NO_CODE_SYSTEMS = ("/v3-NullFlavor", "/data-absent-reason")


def _condition_codes(resource):
    """Every (system, code) of a Condition as one set, or None when none of
    them says what it is. One we cannot read stays in the set, so it usually
    keeps two entries apart."""
    found, says_what = set(), False
    for c in map(as_dict, as_list(as_dict(resource.get("code")).get("coding"))):
        system, code = canonical_system(c.get("system")), c.get("code")
        readable = isinstance(code, (str, int)) and not isinstance(code, bool)
        code = "" if code is None else str(code).strip()
        found.add((system, code))
        if readable and system and code \
                and not system.endswith(_NO_CODE_SYSTEMS):
            says_what = True
    return frozenset(found) if says_what else None


#: The records a row stands for, when there is more than one. Not a string,
#: so no stored record can carry it.
_STANDS_FOR = object()


def one_row_per_condition(resources):
    """`resources` with the Conditions a form should list once each (#1364).

    A portal files one problem again at every visit, so a form listed it up
    to five times. Such repeats are one condition only when ALL their codes
    match. On codes that is stricter than the brief (`_identity` in
    r6/brief/engine.py), which leaves out a coding it cannot read: a form
    goes to a clinic, so in doubt it lists both. On clinical status it is
    looser: an active entry and a recurrence are one row here and two in the
    brief, because the form shows only the name.

    The one exception is a pair with the same name and statuses, one coded
    only in ICD-10-CM and one only in SNOMED CT (r6/condition_names.py).

    A row cites every record it stands for, so the person's answer covers
    all of them.

    An entry coded only as an examination or a screening is not a condition
    and is left out. Those we cannot name become one last row that says how
    many, so the person and the clinic know that they are on record.
    Conditions the form leaves out anyway, and other
    resources, pass through.

    Conditions are taken by id. Which entry stands for a merge, and so its
    name, must not depend on the order of the read: the page and the submit
    each read again.

    `resources` must be redacted, since only then is a name the server's
    own, and must hold one patient's Conditions: entries are compared and
    counted without looking at whose they are.
    """
    out, rows, seen, unnamed = [], [], {}, []
    for resource in sorted(resources, key=lambda r: (
            str(r.get("id")) if r.get("resourceType") == "Condition" else "")):
        if resource.get("resourceType") != "Condition" \
                or not _condition_included(resource):
            out.append(resource)
            continue
        coded = _condition_codes(resource)
        if coded and all(is_encounter_concept(*c) for c in coded):
            continue
        if coded in seen:
            seen[coded].append(resource)
            continue
        records = [resource]
        if coded:
            seen[coded] = records
        if _condition_name(resource):
            rows.append((_condition_name(resource), records))
        else:
            unnamed.append(records)
    out += [{**records[0], _STANDS_FOR: records} if len(records) > 1
            else records[0] for _name, records in join_same_name(rows)]
    if unnamed:
        text = ("1 condition on record, name not shown" if len(unnamed) == 1
                else f"{len(unnamed)} conditions on record, names not shown")
        out.append({**unnamed[0][0], "code": {"text": text},
                    _STANDS_FOR: [r for records in unnamed for r in records]})
    return out


# Per-resource-type: which element (definition path) resolves to which value,
# which field on the resource holds the subject reference (R4 is
# inconsistent here — AllergyIntolerance uses `patient`, not `subject`), and
# a status/verification filter deciding whether a resource is "current"
# enough to surface on the intake form. These map the *concrete* element
# paths used by r6/sdc/intake.py — this is intentionally not a general
# FHIRPath engine (see module docstring).
_LIST_RESOURCE_CONFIG = {
    "MedicationRequest": {
        "subject_field": "subject",
        "included": _medication_request_included,
        "resolvers": {
            "medicationCodeableConcept.text": _medication_name,
            "dosageInstruction.text": _medication_dose,
        },
    },
    "AllergyIntolerance": {
        "subject_field": "patient",
        "included": _allergy_intolerance_included,
        "resolvers": {
            "code.text": _allergy_allergen,
            "reaction.manifestation.text": _allergy_reaction,
        },
    },
    "Condition": {
        "subject_field": "subject",
        "included": _condition_included,
        "resolvers": {
            "code.text": _condition_name,
        },
    },
}


def populate_questionnaire(questionnaire, subject, content_resources):
    """Return (questionnaire_response, issues).

    questionnaire: Questionnaire dict.
    subject: Patient dict (or None).
    content_resources: list of resource dicts available for population —
        Observations, and the MedicationRequest / AllergyIntolerance /
        Condition rows the list groups match. NOT the subject: that arrives
        as `subject` above, and putting it here as well left an unredacted
        Patient reachable by anything walking this list (PR #562 review).
    issues: list of {'linkId'} — one entry per leaf OCCURRENCE where
        population was attempted and no value resolved. The reason is the
        same for all of them and is the module constant NOT_POPULATED, said
        once per response by r6/sdc/routes.py:_issues_outcome rather than
        copied onto each entry.
    """
    issues = []
    # Per-request, and threaded exactly like `issues` beside it: the set of
    # linkIds whose expression has already logged a failure. A leaf inside a
    # list group is evaluated once per row, so without this a malformed
    # expression logs a line per record — and the records come from the
    # caller's own inline `content` Bundle. See r6/sdc/expressions.py's
    # `warned`. It is NOT returned: nothing outside this call reads it.
    warned = set()
    # The context carries a BOUNDED projection of `subject`, never the stored
    # Patient (r6/sdc/expressions.py). `subject` itself stays whole here
    # because the list-group and reference paths below match on it; only the
    # FHIRPath environment is projected, which is where a questionnaire
    # author's expression can reach.
    context = build_context(subject=subject)
    observations = [r for r in (content_resources or [])
                    if r.get("resourceType") == "Observation"]

    answer_items = []
    for item in questionnaire.get("item", []):
        answer_items.extend(_populate_item(
            item, subject, context, observations, issues, content_resources,
            warned, in_repeating_group=False))

    qr = {
        "resourceType": "QuestionnaireResponse",
        "status": "in-progress",
        "questionnaire": _questionnaire_canonical(questionnaire),
        "item": answer_items,
    }
    subject_ref = _reference(subject)
    if subject_ref:
        qr["subject"] = subject_ref
    return qr, issues


def _populate_item(item, subject, context, observations, issues,
                   content_resources, warned, in_repeating_group):
    """Populate one questionnaire item. Always returns a list of zero or more
    QuestionnaireResponse items (zero or one for ordinary items; zero or many
    for a repeating list-resource group — one per matching resource).

    `in_repeating_group` is True once ANY ancestor group carries
    `repeats: true`. It is what makes a `definition` leaf an attempted
    population — see _resolve_answer's last branch, which is where the rule
    is written down.
    """
    link_id = item.get("linkId")
    item_type = item.get("type")

    if item_type == "group":
        if any(as_dict(ext).get("url") == ANSWERED_IN_REVIEW_URL
               for ext in as_list(item.get("extension"))):
            return []
        list_resource_type = _list_group_resource_type(item)
        if item.get("repeats") and list_resource_type:
            return _populate_list_group(item, list_resource_type, subject,
                                        context, observations,
                                        content_resources, issues, warned)
        # Ordinary group: recurse, keep the group only if it produced
        # child answers. A `repeats: true` group whose leaves name a type
        # with no resolver lands here too — that is what the flag carries
        # down, so its leaves still count as attempted.
        nested = in_repeating_group or bool(item.get("repeats"))
        children = []
        for child in item.get("item", []):
            children.extend(_populate_item(
                child, subject, context, observations, issues,
                content_resources, warned, nested))
        # A medicine list that leaves an order off says so on its group. An
        # order the record itself calls past is not a hole in the list.
        # Only for a list that sits directly in a group, as on the intake
        # form: a list anywhere else has no group of its own to mark.
        left_off = any(
            child.get("repeats")
            and _list_group_resource_type(child) == "MedicationRequest"
            and _on_hold(child) != "only"
            for child in item.get("item", [])) and any(
            why != PAST for why, *_ in medicines_left_off(
                content_resources, subject))
        if not children and not left_off:
            return []
        group = {"linkId": link_id}
        if children:
            group["item"] = children
        if left_off:
            group["extension"] = [{"url": MEDICINES_LEFT_OFF_URL,
                                   "valueBoolean": True}]
        return [group]

    answer_value, value_key, source = _resolve_answer(
        item, item_type, context, observations, issues, link_id, warned,
        in_repeating_group)
    # Leaf items are always emitted so the response mirrors the questionnaire's
    # structure; the answer array is attached only when a value resolved.
    answer_item = {"linkId": link_id}
    if answer_value is not None:
        answer_item["answer"] = [{value_key: answer_value}]
        # "From your records" (D10, #570): the same marker the repeating
        # rows carry (#719), on the answer item, naming the record it came
        # from. Absent on an item nobody populated, so its absence means
        # "typed or empty", never "we forgot".
        if source is _SUBJECT_SOURCE:
            source = (_reference(subject) or {}).get("reference")
        if source:
            answer_item["extension"] = [{
                "url": POPULATED_ROW_SOURCE_URL,
                "valueReference": {"reference": source},
            }]
    return [answer_item]


def _list_group_resource_type(item):
    """Return the resource type this group's leaves are `definition`-linked
    to, if it's a recognized list-resource group (see _LIST_RESOURCE_CONFIG);
    None otherwise.
    """
    for child in item.get("item", []):
        resource_type, _element_path = _parse_definition(child.get("definition"))
        if resource_type in _LIST_RESOURCE_CONFIG:
            return resource_type
    return None


def _parse_definition(definition):
    """Split a `<StructureDefinition url>#<Type>.<element.path>` definition
    into (resource_type, element_path). Returns (None, None) if not parseable.
    """
    if not definition or "#" not in definition:
        return None, None
    path = definition.split("#", 1)[1]
    parts = path.split(".", 1)
    if len(parts) != 2:
        return None, None
    return parts[0], parts[1]


def _populate_list_group(item, resource_type, subject, context, observations,
                         content_resources, issues, warned):
    """Emit one repeat of `item` per matching, currently-relevant resource of
    `resource_type` for `subject`. Returns [] when there are none — an empty
    repeating group, never a default answer for a sibling item (see module
    docstring's safety invariant).

    ROW COUNT EQUALS RECORD COUNT, always, for the records given; the intake
    review merges Conditions first (`one_row_per_condition`). A repeat is
    emitted for every matching resource even when not one of its leaves resolves — an
    unlabelled allergen is a row with no answer and an issue, never a
    dropped row. A patient with three allergies seeing two is a false
    negative on an allergy list, and an allergy section that renders empty
    is one click from someone ticking "no known allergies". Pinned by
    tests/test_populate_lists.py::
    test_three_unlabelled_allergies_still_produce_three_repeats.

    Leaves report through the same mechanism as everything else, and that
    is now literally true rather than nearly: a row's leaves end at
    `_resolve_answer`, the one function that decides what was attempted. A
    leaf with NO mechanism at all — no definition, no expression, no code —
    is left alone there, which is the same exclusion that keeps the
    attestation booleans out of the issue list, and it is why a future
    patient-entered leaf inside a repeating group will not be reported as
    something the server failed to fill.
    """
    config = _LIST_RESOURCE_CONFIG[resource_type]
    subject_ref = _reference(subject)
    resources = [
        r for r in (content_resources or [])
        if r.get("resourceType") == resource_type
        and _references_subject(r, config["subject_field"], subject_ref)
        and config["included"](r) and _takes(item, r)
    ]

    return [_row_with_source(
                {"linkId": item.get("linkId"),
                 "item": _populate_list_children(item.get("item", []),
                                                 resource_type, config, resource,
                                                 context, observations, issues,
                                                 warned)},
                resource_type, resource)
            for resource in resources]


#: A populated repeating-group row names the resource it came from (#572
#: part 2B1). Without it an extraction cannot tell a row that IS a stored
#: resource from a row the person typed, and would duplicate every existing
#: one. Row-level, so it is invisible to the leaves (_resolve_answer), the
#: PDF walk (which reads linkId, text, answer and item) and the answer index
#: (_index_answers reads answers). The review page carries rows verbatim
#: into the reviewed response, so it survives to whatever extracts it: a
#: marked row IS a stored resource and is never written again as a new one;
#: only an unsourced row is new. A row that counts several resources
#: (one_row_per_condition) carries one marker for each. A row from a resource
#: without an id carries no marker. The marker is caller-visible and forgeable, which is
#: harmless while nothing writes from it (#679 commits nothing); a future
#: PUT must check the reference exists, in this tenant, for this subject.
POPULATED_ROW_SOURCE_URL = (
    "http://healthclaw.io/fhir/StructureDefinition/populated-row-source")


#: On the group that holds a medicine list: some orders on record are not in
#: it. The page names them; the PDF prints one fixed sentence.
MEDICINES_LEFT_OFF_URL = (
    "http://healthclaw.io/fhir/StructureDefinition/medicines-left-off")

#: On the row of a medicine whose status or intent does not say whether it is
#: current: missing, malformed or not recognised.
#: The review page asks the person about every row; $populate has nobody to
#: ask, and the row stands under "Current medications".
MEDICINE_STATUS_UNCLEAR_URL = (
    "http://healthclaw.io/fhir/StructureDefinition/medicine-status-unclear")
MEDICINE_STATUS_UNCLEAR = (
    "The record does not say whether this is a current medicine. Ask the "
    "person before you rely on it.")


def _row_with_source(row, resource_type, resource):
    rids = [r.get("id") for r in resource.get(_STANDS_FOR, [resource])]
    markers = [{
        "url": POPULATED_ROW_SOURCE_URL,
        "valueReference": {"reference": "%s/%s" % (resource_type, rid)},
    } for rid in rids if isinstance(rid, str) and rid]
    if resource_type == "MedicationRequest" \
            and (resource.get("status") not in _ACTIVE_MEDICATION_STATUSES
                 or resource.get("intent") not in _LISTED_INTENTS):
        markers.append({"url": MEDICINE_STATUS_UNCLEAR_URL,
                        "valueString": MEDICINE_STATUS_UNCLEAR})
    if markers:
        row["extension"] = markers
    return row


def _populate_list_children(items, resource_type, config, resource, context,
                            observations, issues, warned):
    """Resolve one row's leaves, AT EVERY DEPTH AND BY EVERY MECHANISM, and
    report the ones that resolve nothing.

    THE ROW'S RECORD FIRST, THEN `_resolve_answer` FOR EVERYTHING ELSE. This
    loop used to resolve a leaf by `definition` and by nothing else, and to
    carry its own copy of the reporting decision (`elif
    child.get("definition")`). A leaf carrying an initialExpression or an
    `item.code` inside a MedicationRequest / AllergyIntolerance / Condition
    group was therefore neither evaluated nor reported — an unanswered leaf
    and no issue, which is the silence a caller reads as "this patient has
    no such value". The same leaf inside a repeating group naming a type
    with no resolver WAS evaluated and reported, because that group falls
    through to ordinary recursion: which mechanisms applied depended on
    whether `_LIST_RESOURCE_CONFIG` happened to contain the group's type,
    so deleting the type table from the predicate had moved it here rather
    than removed it (QA review of #584).

    Handing the leaf to `_resolve_answer` leaves ONE implementation of
    "attempted" in this file. A leaf whose definition names an element of
    this row's resource takes the record value; anything else — including a
    definition with no resolver — falls through to the shared predicate,
    which evaluates the other two mechanisms and makes the one reporting
    decision. Adding a fourth resource type still changes only which leaves
    ANSWER.

    NESTED GROUPS ARE WALKED, and that is the fix rather than an
    embellishment. This loop used to visit the repeating group's DIRECT
    children only and test `child.get("definition")`; a child that is itself
    a group carries none, so it was emitted as a bare item and its own
    leaves were never visited at all — no answer, no issue, and no item in
    the response. A stored `reaction.manifestation.text` and the leaf asking
    for it both simply vanished (QA addendum to the review of #576).

    The response mirrors the questionnaire's structure at every depth now,
    which is what makes "every leaf that could carry an answer and does not
    gets an issue" a checkable claim instead of a vacuous one: a leaf that
    is missing from the response is neither answered nor unanswered, so
    dropping it satisfies the biconditional while defeating its purpose.
    Pinned by tests/test_populate_issue_property.py's structural mirror.
    """
    children = []
    for child in items:
        if child.get("type") == "group":
            nested = _populate_list_children(child.get("item", []),
                                             resource_type, config, resource,
                                             context, observations, issues,
                                             warned)
            group_item = {"linkId": child.get("linkId")}
            if nested:
                group_item["item"] = nested
            children.append(group_item)
            continue
        link_id = child.get("linkId")
        child_resource_type, element_path = _parse_definition(
            child.get("definition"))
        resolver = None
        if child_resource_type == resource_type:
            resolver = config["resolvers"].get(element_path)
        value = resolver(resource) if resolver else None
        value_key = _ANSWER_KEY_BY_TYPE.get(child.get("type"), "valueString")
        if value is None:
            # This row's record held nothing for the leaf — or the leaf does
            # not name an element of it at all. The other two mechanisms and
            # the whole reporting decision are _resolve_answer's, including
            # the "nothing was attempted" exclusion the attestation booleans
            # depend on. A leaf carrying both a matching definition and an
            # expression is author-pathological and resolves record-first;
            # nothing in the intake form or the fixtures has one.
            value, value_key, _source = _resolve_answer(
                child, child.get("type"), context, observations, issues,
                link_id, warned, in_repeating_group=True)
        child_item = {"linkId": link_id}
        if value is not None:
            child_item["answer"] = [{value_key: value}]
        children.append(child_item)
    return children


def _references_subject(resource, subject_field, subject_ref):
    """True if `resource[subject_field].reference` matches subject_ref, or if
    there's no subject_ref to check against (permissive, matching the
    existing Observation-matching behavior which doesn't filter by subject
    either — content_resources is the caller's scoping responsibility).
    """
    if not subject_ref:
        return True
    ref = as_dict(resource.get(subject_field)).get("reference")
    return ref == subject_ref.get("reference")


#: Sentinel: the value came from the subject Patient. The caller turns it
#: into the Patient reference, which the resolver does not hold.
_SUBJECT_SOURCE = object()


def _resolve_answer(item, item_type, context, observations, issues, link_id,
                    warned, in_repeating_group):
    """Returns (value, value_key, source): `source` is `_SUBJECT_SOURCE` for
    an expression over the subject, `Observation/<id>` for a code match, or
    None when nothing resolved. D10's "from your records" marker rides on it
    (#570), so a reader can tell a populated answer from a typed one.
    """
    value_key = _ANSWER_KEY_BY_TYPE.get(item_type, "valueString")

    expr = _initial_expression(item)
    if expr:
        # The resource root is `context["patient"]` — the bounded projection,
        # not the stored Patient — so the allowlist applies to the
        # resource-root form (`Patient.name.family`) as well as to `%patient`.
        value = evaluate(expr, context.get("patient"), context,
                         link_id=link_id, warned=warned)
        if value is not None:
            return _coerce(value, item_type), value_key, _SUBJECT_SOURCE
        _report_unpopulated(issues, link_id)
        return None, value_key, None

    item_codes = item.get("code") or []
    if item_codes:
        # A code-matched item that found no Observation is an attempted
        # population that resolved nothing, exactly like the expression above.
        # The intake Questionnaire has no item.code items, so this is
        # invisible today — another Questionnaire will have them.
        value, obs = _observation_answer(item_codes, observations)
        if value is not None:
            oid = (obs or {}).get("id")
            return value, value_key, ("Observation/%s" % oid if oid else None)
        _report_unpopulated(issues, link_id)
        return None, value_key, None

    # No initialExpression and no code. Two cases, and the difference between
    # them is finding 1 of the QA review of #576.
    #
    # (a) A `definition` leaf inside a repeating group IS an attempted list
    # population — the questionnaire asked for one element of one record per
    # row. Leaves arrive here by both routes: from _populate_list_children,
    # once this row's record has produced no value for them, and from
    # ordinary recursion when the group names a type _LIST_RESOURCE_CONFIG
    # has no resolver for. Reporting lives HERE for both, which is what
    # keeps one rule in one place. They used to
    # return silently: unanswered leaves and ZERO issues — no `issues`
    # parameter on the response at all — which is exactly the state the
    # ruling set out to remove, a caller reading silence as "this patient has
    # no such value". The predicate is deliberately about the
    # QUESTIONNAIRE's structure and nothing else: not the record, and not
    # which resource types this file happens to implement, so adding a
    # fourth type cannot change who reports.
    if in_repeating_group and item.get("definition"):
        _report_unpopulated(issues, link_id)
        return None, value_key, None

    # (b) NOTHING WAS ATTEMPTED, so nothing is reported. THIS IS THE
    # EXCLUSION AND IT IS LOAD-BEARING —
    # `allergies.no-known-allergies` and `medications.no-current-medications`
    # reach exactly here. They carry no code and no expression precisely so
    # that no mechanism ever touches them (r6/sdc/intake.py). An issue
    # reading "not populated: no value resolved" against `no-known-allergies`
    # tells a model-facing reader that the system tried to determine NKA and
    # could not — which is a hair from inferring it, and inferring it is the
    # non-negotiable. Clause (a) cannot reach them for two independent
    # reasons: they carry no `definition`, and they are siblings of the
    # repeating `<section>.item` group rather than children of it. Pinned by
    # tests/test_populate_lists.py::
    # test_the_attestation_items_never_appear_in_the_issue_list.
    return None, value_key, None


def _report_unpopulated(issues, link_id):
    """Record that `link_id` was attempted and resolved nothing.

    ONE FIELD, and it is the only thing that varies between two of these.
    The reason is NOT_POPULATED — the same constant for every leaf of every
    response — so a copy per issue made the response grow with the number of
    unanswered leaves TIMES a fixed paragraph, measured at 3519.6KB back from
    a 29.3KB request. r6/sdc/routes.py:_issues_outcome says the sentence once
    and gives each issue its linkId.

    UNCONDITIONAL, and that is the design rather than an omission. The
    response already says which leaves have no answer — `_populate_item`
    attaches `answer` only on success — so an issue per unanswered attempted
    leaf is a redundant encoding of what the caller is holding, and carries
    no information about the patient BY CONSTRUCTION. There is nothing here
    to verify does not leak.

    Do not add a condition. Every predicate that has stood here was a
    question about the record or about the expression, and both shapes have
    already failed in this file: one evaluated the caller's expression
    against the unbounded Patient (a one-bit oracle — eleven HTTP requests
    recovered a stored identifier), and its replacement asked a constant
    probe instead, which was safe but reported only six of twelve withheld
    expressions, so the other six came back silent and a caller reads silence
    as "this patient has no such value". Both are `docs/2026-08-02-retro.md`
    pattern 1. Pinned by tests/test_populate_issue_property.py, which asserts
    the biconditional per item; any classifier reddens on the first leaf it
    silences.
    """
    issues.append({"linkId": link_id})


def _observation_answer(item_codes, observations):
    """Return (value, observation) for the most recent Observation matching
    any item code. The value is None when none matches or when the value is
    not of the type it claims."""
    # A list, since a stored code can be a value that a set cannot hold.
    wanted = [(c.get("system"), c.get("code")) for c in item_codes]
    matches = []
    for obs in observations:
        for coding in codings(obs.get("code")):
            if (coding.get("system"), coding.get("code")) in wanted:
                matches.append(obs)
                break
    if not matches:
        return None, None
    # Recency by effectiveDateTime only; other effective[x] types sort as oldest (v1).
    matches.sort(key=lambda o: string_field(o, "effectiveDateTime"), reverse=True)
    best = matches[0]
    if "valueQuantity" in best:
        quantity = as_dict(best["valueQuantity"])
        readable = is_number(quantity.get("value")) and all(
            isinstance(quantity.get(k, ""), str)
            for k in ("comparator", "unit", "system", "code"))
        return (quantity if readable else None), best
    if "valueString" in best:
        return string_field(best, "valueString") or None, best
    if "valueCodeableConcept" in best:
        return string_field(best["valueCodeableConcept"], "text") or None, best
    return None, None


def _initial_expression(item):
    for ext in item.get("extension", []):
        if ext.get("url") == INITIAL_EXPRESSION_URL:
            return (ext.get("valueExpression") or {}).get("expression")
    return None


def _coerce(value, item_type):
    if isinstance(value, dict):
        return value
    if item_type == "integer":
        try:
            return int(value)
        except (TypeError, ValueError):
            return value
    if item_type == "decimal":
        try:
            return float(value)
        except (TypeError, ValueError):
            return value
    if item_type == "boolean":
        return bool(value)
    return str(value)


def _reference(resource):
    if not resource:
        return None
    rtype = resource.get("resourceType")
    rid = resource.get("id")
    if rtype and rid:
        return {"reference": f"{rtype}/{rid}"}
    return None


def _questionnaire_canonical(questionnaire):
    url = questionnaire.get("url")
    if url:
        version = questionnaire.get("version")
        return f"{url}|{version}" if version else url
    qid = questionnaire.get("id")
    return f"Questionnaire/{qid}" if qid else None
