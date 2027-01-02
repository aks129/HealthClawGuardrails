# r6/labs/censored.py
"""Censored lab results: a limit the lab reported instead of a number.

A lab that cannot measure past a limit reports the limit: ">30.5" (above the
top of what it can measure) or "<0.2" (below the bottom). FHIR carries that
as `valueQuantity.comparator`, and some feeds write it as `valueString`.
Either way it is a bound, not the point 30.5. Both lab engines read it
through `censored_value`, so they agree on which results are censored
(#899): r6/labs/interpret.py scores one only when every value the bound
allows gets the same flag, and r6/labs/trend.py leaves it out of its
arithmetic.

Only a strict form is read from a string: a comparator, a number and at most
one unit token. Any other valueString is free text from the source system
(#877) and is not read here.
"""
import re

from r6.safe_read import is_number

#: Why a censored result was not scored. The trend engine skips one under the
#: same name.
CENSORED = "censored-value"

#: The comparators that bound a value. FHIR's fifth, "ad" (an amount added to
#: make a total), is not a bound: a result carrying it, or any other string,
#: is still censored, but it cannot be placed.
BOUNDS = frozenset({"<", "<=", ">=", ">"})

#: Longer than any strict form (">=123456.123456 umol/L" is 22).
_MAX_STRING = 32
#: ASCII digits only: `\d` matches other scripts' digits too.
_STRICT = re.compile(
    r"\s*(<=|>=|<|>)\s*([0-9]{1,6}(?:\.[0-9]{1,6})?)\s*(\S+)?\s*")


def censored_value(obs):
    """What a censored result reported, or None when it is not censored.

    {"comparator": str | None, "bound": float | None, "unit": str | None,
     "form": "quantity" | "string"}

    - "quantity": valueQuantity carries a comparator. `bound` is its value
      when that is a finite number. `unit` is None: the Quantity's own unit
      and code are read where they always are.
    - "string": there is no valueQuantity, and valueString is the strict
      form. `unit` is the token after the number as written, or None when
      there is none. It is the caller's to check; it is never echoed.

    `comparator` is None when the result is censored but cannot be placed:
    "ad", or anything else that is not one of BOUNDS.
    """
    if not isinstance(obs, dict):
        return None
    vq = obs.get("valueQuantity")
    if isinstance(vq, dict):
        comparator = vq.get("comparator")
        if not comparator:
            return None
        value = vq.get("value")
        return {"comparator": (comparator if isinstance(comparator, str)
                               and comparator in BOUNDS else None),
                "bound": float(value) if is_number(value) else None,
                "unit": None, "form": "quantity"}
    if vq is not None:
        return None
    text = obs.get("valueString")
    if not isinstance(text, str) or len(text) > _MAX_STRING:
        return None
    m = _STRICT.fullmatch(text)
    if m is None:
        return None
    return {"comparator": m[1], "bound": float(m[2]), "unit": m[3],
            "form": "string"}


def _plain(number):
    """30.5 as "30.5" and 884.0 as "884": the lab's own digits, no padding."""
    text = repr(float(number))
    return text[:-2] if text.endswith(".0") else text


def said(comparator, bound, unit=None):
    """How a censored value reads in a sentence: "above 30.5 mg/dL",
    "0.2 umol/L or below". `unit` is a canonical spelling or None."""
    number = _plain(bound)
    if unit:
        number = f"{number} {unit}"
    return {">": f"above {number}", ">=": f"{number} or above",
            "<": f"below {number}", "<=": f"{number} or below"}[comparator]


def limit_word(comparator):
    """Which of the lab's limits the bound is: "upper" for > and >=."""
    return "upper" if comparator in (">", ">=") else "lower"
