# r6/labs/creatinine.py
"""Creatinine level rules: the one home for the numbers both lab engines use.

r6/labs/interpret.py reads a single creatinine result against these, and
r6/labs/trend.py takes its floor, its SI factor and its units from here, so
the two engines cannot disagree about where a result stops being readable.

The level rules are our physician advisor's ruling on #899 (2026-10-08):

- below 0.1 mg/dL (8.84 umol/L) a result is not interpretable. It usually
  means a problem with the sample, and it is never scored as low;
- above 10 mg/dL (884 umol/L) it is very abnormal, and the person is told to
  contact their clinician today;
- above 25 mg/dL (2210 umol/L) it is also marked implausible, with the same
  message. It is never set aside in silence.

"Below" and "above" are strict: exactly 0.1 is readable, and exactly 10 is not
"contact today".

Decision support, not diagnosis.
"""

#: Serum/plasma creatinine, the specimen these levels are defined on.
CREATININE_LOINC = "2160-0"

#: umol/L per mg/dL. Creatinine molar mass 113.12 g/mol gives
#: 1 mg/dL = 88.4 umol/L: a creatinine-specific factor, not a general one
#: (source "si-creatinine" in interpret.REFERENCES).
UMOL_PER_MG_DL = 88.4

#: The units a creatinine result is read in, each mapped to the canonical
#: name used for quoting. Both micro spellings (U+00B5 micro sign, U+03BC
#: Greek mu) appear in real feeds. A result in any other unit, or with none,
#: is never given one of these.
UNITS = {"mg/dL": "mg/dL", "umol/L": "umol/L", "\u00b5mol/L": "umol/L",
         "\u03bcmol/L": "umol/L"}

#: Below this a result is not interpretable (#899). Also the trend engine's
#: plausibility floor: it keeps a near-zero baseline from producing a huge
#: or infinite ratio.
MIN_INTERPRETABLE_MG_DL = 0.1
#: Above this: "This result is very abnormal. Please contact your clinician
#: today." (#899).
CONTACT_TODAY_ABOVE_MG_DL = 10.0
#: Above this a result is also marked implausible, and still gets the
#: contact-today message (#899's optional rail).
IMPLAUSIBLE_ABOVE_MG_DL = 25.0


def from_mg_dl(value: float, unit: str) -> float:
    """A mg/dL `value` in `unit`, a canonical name from UNITS."""
    return value if unit == "mg/dL" else value * UMOL_PER_MG_DL


def limits(unit: str) -> tuple[float, float, float]:
    """(not interpretable below, contact today above, implausible above) in
    `unit`, a canonical name from UNITS.

    The range engine compares a result in the unit it was reported in, with
    these converted and rounded to six places: 0.1 mg/dL is 8.84 umol/L, as
    a lab writes it, not 8.840000000000002. So no tolerance is needed, and a
    censored ">10" mg/dL, which allows only values above 10, is "contact
    today" for every one of them. The trend engine converts to mg/dL and
    allows 1e-9 instead (trend._EPS). The two agree on every value a lab
    reports.
    """
    return (round(from_mg_dl(MIN_INTERPRETABLE_MG_DL, unit), 6),
            round(from_mg_dl(CONTACT_TODAY_ABOVE_MG_DL, unit), 6),
            round(from_mg_dl(IMPLAUSIBLE_ABOVE_MG_DL, unit), 6))
