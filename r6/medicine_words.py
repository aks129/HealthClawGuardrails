"""What the review page tells a person about a medicine their record says not
to take, one on hold, and one they say they stopped.

The sentences are our clinician reviewer's (2027-01-01), said as they stand.
They are the reviewer's input, not an approval of a rule. Only codes, flags,
dates and the names r6/terminology.py writes are read, never the source's own
words: they can hold a person's name. No Flask, no database.
"""

import re
from datetime import date, datetime, timezone

from r6.medication_standing import LISTED, is_reported, standing
from r6.safe_read import as_dict, as_list

SWELLING = ("If you have swelling of your face, lips, tongue or throat, or "
            "trouble breathing, call 911.")
WROTE = ("On {day}, your clinic wrote that you should not take {name}. "
         "{reason} If you still take it, call your pharmacist or clinic "
         "today.")
#: Ours, for an order with no date.
WROTE_NO_DATE = ("Your clinic wrote that you should not take {name}. We do "
                 "not see the date. {reason} If you still take it, call your "
                 "pharmacist or clinic today.")
NO_REASON = "We do not see the reason. Ask your clinic."
CHANGED = ("Your prescription changed. Follow your newest label. Call your "
           "pharmacist if you are not sure.")
DISAGREE = ("Your records say NOT to take {name}. They also list it as a "
            "medicine you take. We can't tell which is right. Call your "
            "pharmacist or clinic today, before your next dose if possible. "
            "If no one answers, call a 24-hour pharmacy or nurse line.")
STOP_SAFELY = ("Your record says not to take {name}. If you still take it, "
               "call your pharmacist or clinic now, before your next dose. "
               "This medicine can be unsafe to stop all at once. Ask how to "
               "stop it safely. If you can't reach anyone, call a nurse line "
               "or go to urgent care.")
SUGGESTED_NOT = ("A note in your record suggests you might not need {name}. "
                 "It is not an order. Don't change how you take it until you "
                 "talk to your clinic. Call them today.")
NOT_CLEAR = ("Your record is not clear about {name}. Call your pharmacist or "
             "clinic today to ask if you should take it.")
ON_HOLD = ("Paused: Your clinic paused this medicine. Don't take it again "
           "until your clinic tells you to. If you are still taking it, call "
           "them today.")
ON_HOLD_SAFELY = ("Paused: Your record says this medicine is paused. If you "
                  "still take it, call your clinic or pharmacist now, before "
                  "your next dose. It can be unsafe to stop all at once.")
TOLD_US = ("You told us you stopped {name}. Call your clinic today so they "
           "know. Some medicines are not safe to stop all at once.")
TOLD_US_SAFELY = ("You told us you stopped {name}. Call your clinic or "
                  "pharmacist now, before your next dose would be due. Some "
                  "medicines are not safe to stop all at once.")
UNNAMED = "a medicine we can't name"

#: Headings on the page for not_to_take.
STOPPED, ASK_ABOUT = "Stopped medicines", "Medicines to ask about"

#: Our words for FHIR's codes for why an order was stopped. Any other reason
#: is one we do not see. Left out: "clarif" and "non-avail", no reason to stop.
_REASON_SYSTEM = ("http://terminology.hl7.org/CodeSystem/"
                  "medicationrequest-status-reason")
_REASONS = {
    "altchoice": "another treatment is to be tried first",
    "drughigh": "the level of this medicine was too high",
    "hospadm": "a hospital stay",
    "labint": "it can affect a lab test",
    "preg": "pregnancy or breastfeeding",
    "salg": "an allergy",
    "sddi": "it can interact with another medicine",
    "sdupther": "it repeats another treatment",
    "sintol": "it may have caused a side effect",
    "surg": "a planned surgery",
    "washout": "another medicine has to leave the body first",
}

#: Medicines in none of the groups the reviewer named as unsafe to stop all
#: at once. Every other one, and one we cannot name, gets the "call now"
#: words, so a name missing here errs to those. The reviewer has still to
#: confirm this list.
_OTHER_KINDS = frozenset({
    "acetaminophen", "allopurinol", "amlodipine", "atorvastatin",
    "hydrochlorothiazide", "lisinopril", "loratadine", "losartan",
    "metformin", "pravastatin", "simvastatin", "trandolapril"})

_ORDERS = ("order", "original-order", "reflex-order", "filler-order",
           "instance-order")
_TAIL = re.compile(r"\s*[\[(].*$|\s+[\d.,]+\s*(?:mg|mcg|ug|g|ml|unt|unit|meq"
                   r"|%|hr).*$|\s+(?:extended|delayed|oral|tablet|capsule"
                   r"|injectable|injection|patch|product|solution"
                   r"|suspension)\b.*$")
_SALT = re.compile(r"(?<=\w)\s+(?:hydrochloride|hcl|sodium|potassium|calcium"
                   r"|succinate|tartrate|maleate|besylate|mesylate|fumarate"
                   r"|sulfate|bisulfate|hydrobromide)$")


def _ingredients(name):
    """"Lisinopril 10 mg" as {"lisinopril"}: one entry per ingredient."""
    parts = (_SALT.sub("", _TAIL.sub("", re.sub(
        r"^\d+ hr ", "", part.strip())).strip())
        for part in re.split(r" / | and | with ", (name or "").lower()))
    return frozenset(filter(None, parts))


def _safe_kind(name):
    parts = _ingredients(name)
    return bool(parts) and parts <= _OTHER_KINDS


def _inline(name):
    """The name inside a sentence; "NPH insulin" keeps its capitals."""
    name = name or UNNAMED
    return name if name[1:2].isupper() else name[0].lower() + name[1:]


def _codes(order):
    return {(c.get("system"), c.get("code")) for c in map(as_dict, as_list(
        as_dict(order.get("medicationCodeableConcept")).get("coding")))
        if isinstance(c.get("system"), str) and isinstance(c.get("code"), str)}


def _may_be_same(a, b):
    """(order, name) pairs that share a code or an ingredient."""
    return bool(_codes(a[0]) & _codes(b[0])
                or _ingredients(a[1]) & _ingredients(b[1]))


def _same(a, b):
    parts = _ingredients(a[1])
    return bool(_codes(a[0]) & _codes(b[0])
                or parts and parts == _ingredients(b[1]))


def _day(order):
    """The whole, real, past day the order was written, or None."""
    raw = order.get("authoredOn")
    try:
        day = date.fromisoformat(raw[:10])
    except (TypeError, ValueError):
        return None
    return day if day <= datetime.now(timezone.utc).date() else None


def _by_clinic(order):
    return order.get("intent") in _ORDERS and not is_reported(order)


def _against(order):
    """The sentence an order not to use a medicine starts from, or None for
    any other order and for one that was taken back."""
    flag, status = order.get("doNotPerform"), order.get("status")
    if flag is None or flag is False \
            or status in ("cancelled", "entered-in-error"):
        return None
    if flag is not True or status != "active":
        return NOT_CLEAR
    intent = order.get("intent")
    return (WROTE if intent in _ORDERS
            else SUGGESTED_NOT if intent in ("proposal", "option")
            else NOT_CLEAR)


def _reason(order):
    said = [_REASONS[c["code"]]
            for concept in map(as_dict, as_list(order.get("reasonCode")))
            for c in map(as_dict, as_list(concept.get("coding")))
            if c.get("system") == _REASON_SYSTEM
            and isinstance(c.get("code"), str) and c["code"] in _REASONS]
    return f"Reason: {' and '.join(dict.fromkeys(said))}." if said \
        else NO_REASON


def not_to_take(orders):
    """[(heading, name, message)], one for each medicine that an order says
    not to use. `orders` are (redacted MedicationRequest, name or None) for
    one patient, all of them: only together do they say whether they agree."""
    groups = []
    for pair in orders:
        if _against(pair[0]):
            group = next((g for g in groups if any(
                _same(pair, other) for other in g)), None)
            if group is None:
                groups.append([pair])
            else:
                group.append(pair)
    return [_say(group, orders) for group in groups]


def _say(group, orders):
    said = next(s for s in (WROTE, NOT_CLEAR, SUGGESTED_NOT)
                if any(_against(order) == s for order, _ in group))
    leads = [pair for pair in group if _against(pair[0]) == said]
    lead = max(leads, key=lambda pair: _day(pair[0]) or date.min)
    order, name = lead
    heading = ASK_ABOUT
    if said == WROTE:
        listed = [pair for pair in orders if standing(pair[0]) == LISTED
                  and _may_be_same(lead, pair)]
        # After every order that says not to take it, each with a real day.
        newer = all(_day(o) for o, _ in leads) and any(
            o.get("status") == "active" and _by_clinic(o) and _day(o)
            and _day(o) > _day(order) and _same(lead, (o, n))
            for o, n in listed)
        if not _safe_kind(name):
            said = STOP_SAFELY
        elif newer:
            # The one sentence that does not name its medicine.
            said = "%s: %s" % (name, CHANGED)
        elif listed:
            said = DISAGREE
        elif not _day(order):
            said = WROTE_NO_DATE
        heading = ASK_ABOUT if listed else STOPPED
    day = _day(order)
    return heading, name, "%s %s" % (said.format(
        name=_inline(name), reason=_reason(order),
        day=f"{day:%B} {day.day}, {day.year}" if day else ""), SWELLING)


def paused(pair, orders):
    """The sentence for an order on hold."""
    order, name = pair
    if not _safe_kind(name):
        return ON_HOLD_SAFELY
    if any(standing(o) == LISTED and _may_be_same(pair, (o, n))
           for o, n in orders):
        return f"{NOT_CLEAR.format(name=_inline(name))} {SWELLING}"
    return ON_HOLD if _by_clinic(order) else ON_HOLD_SAFELY


def told_us(name):
    """The sentence for a medicine the person says they no longer take."""
    return (TOLD_US if _safe_kind(name) else TOLD_US_SAFELY).format(
        name=_inline(name))
