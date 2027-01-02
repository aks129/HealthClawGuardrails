"""Does an order say that the person takes a medicine now? (#1293, #1300,
#1379)

One rule, so that the pages which list current medicines agree. It reads the
record's own flags and never its text. The one thing a page still decides is
what to do with an order that is on hold (PAUSED).

Why `intent: plan` is not simply "planned": US Core's Medication List page
(https://hl7.org/fhir/us/core/medication-list.html) uses it for REPORTED
medicines, the over-the-counter and self-prescribed ones among them, and asks
clients to read `intent=order,plan` for a list of active medicines.
"""

from r6.safe_read import referenced_id, subject_reference

#: May be listed as a current medicine.
LISTED = "listed"
#: On hold, and otherwise one that would be LISTED. The intake form lists it
#: apart from the current ones; the visit brief leaves it off.
PAUSED = "paused"
#: Finished, called off, made in error, or a draft.
PAST = "past"
#: An order NOT to use the medicine.
NOT_TO_USE = "not-to-use"
#: `doNotPerform` is there and is neither true nor false.
UNREADABLE = "unreadable"
#: A proposal, or one option among others.
ONLY_PLANNED = "only-planned"
#: A plan with no sign that it reports a medicine the person takes.
NOT_CONFIRMED = "not-confirmed"

_TELL = " Tell the clinic if you take it."
_CHECK = " Check with a pharmacist or doctor."
#: Always the same: no page compares the two lists. The heading and this
#: sentence stay together, however far off the other entry is. "As one to
#: take": two orders not to use a medicine do agree.
_ALSO_LISTED = (" If this medicine is also listed on this page as one to "
                "take, your records don't agree. Ask a pharmacist or doctor "
                "before you take it or stop it.")
#: What a page says of an order it does not list as current: a heading, a
#: sentence, and one more for the person whose records they are. In the order
#: they are shown. PAST and PAUSED have none.
WORDS = {
    NOT_TO_USE: ("Order not to use", "There is an order on record not to use "
                 "this.", _ALSO_LISTED),
    UNREADABLE: ("We can't tell", "We couldn't read whether this is an order "
                 "to use the medicine or an order not to use it.", _CHECK),
    ONLY_PLANNED: ("Only planned", "This was suggested, not prescribed.",
                   _TELL),
    NOT_CONFIRMED: ("Planned or reported", "This is not a prescription we "
                    "can confirm.", _TELL),
}

#: What a page adds about an order that is set apart when its status is not
#: "active": the order may not apply now.
ON_HOLD = "The record says the order is on hold."
MAY_HAVE_ENDED = "We can't tell if the order still applies."

#: "ended" is R6.
PAST_STATUSES = frozenset({"ended", "stopped", "completed", "cancelled",
                           "entered-in-error", "draft"})
_REPORTERS = ("Patient", "RelatedPerson")


def is_reported(order):
    """The record marks itself as a report of a medicine, not an order."""
    if order.get("reportedBoolean") is True or order.get("reported") is True:
        return True
    if subject_reference(order, "reportedReference"):
        return True
    requester = subject_reference(order, "requester") or ""
    # A urn:uuid does not say what kind of record it names.
    return not requester.startswith("urn:") and any(
        referenced_id(requester, kind) for kind in _REPORTERS)


def status_note(order):
    """ON_HOLD, MAY_HAVE_ENDED, or "" for an order whose status is active."""
    status = order.get("status")
    if status == "active":
        return ""
    return ON_HOLD if status == "on-hold" else MAY_HAVE_ENDED


def standing(order):
    """What a MedicationRequest says, as one of the words above.

    Status first: a stopped order is past, reported or not. Then the flag:
    an order not to use a medicine is that whatever its intent. A status or
    an intent that is missing, or that we do not recognise, does not take an
    order off the list; the page asks the person instead.
    """
    status = order.get("status")
    if isinstance(status, str) and status in PAST_STATUSES:
        return PAST
    not_to_use = order.get("doNotPerform")
    if not_to_use is True:
        return NOT_TO_USE
    if not_to_use is not None and not_to_use is not False:
        return UNREADABLE
    intent = order.get("intent")
    if intent in ("proposal", "option"):
        return ONLY_PLANNED
    if intent == "plan" and not is_reported(order):
        return NOT_CONFIRMED
    return PAUSED if status == "on-hold" else LISTED
