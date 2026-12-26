#!/usr/bin/env python3
"""Build r6/data/code_names.sqlite3 from the publishers' public files.

    uv run python scripts/build_code_names.py \\
        icd10cm-code-descriptions-2027.zip RxNorm_full_prescribe_12072026.zip \\
        CVX.txt

None of the three needs an account:

- ICD-10-CM: https://www.cdc.gov/nchs/icd/icd-10-cm/files.html, the "code
  descriptions" zip. Headings are kept, since portals send them.
- RxNorm: https://www.nlm.nih.gov/research/umls/rxnorm/docs/rxnormfiles.html,
  the "Current Prescribable Content". Only SAB=RXNORM, which NLM places in
  the public domain. Never use the full release here: it needs a licence.
- CVX: https://www2.cdc.gov/vaccines/iis/iisstandards/vaccines.asp?rpt=cvx,
  the flat file.

A medicine is named by the rule in r6/rxnav.py: a brand by its generic, a
pack by its ingredients, a brand name alone never. After a run, put the
printed versions in THIRD_PARTY_NOTICES.md; a test compares them.

Run it when ICD-10-CM changes (October, sometimes April), or sooner if new
medicines lack names. Each run adds about 11 MB to the git history, so not
for every monthly RxNorm release.
"""

import collections
import io
import os
import pathlib
import re
import sqlite3
import sys
import tempfile
import zipfile

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from r6 import code_names, rxnav, terminology  # noqa: E402

#: "no vaccine administered" and "unknown" name no vaccine.
_NOT_A_VACCINE = {"998", "999"}
_NAMED = {"SCD", "SBD", "GPCK", "BPCK", "IN", "PIN", "MIN",
          "SCDC", "SCDF", "SCDG"}
_LINKS = {"tradename_of", "contains", "consists_of", "has_ingredient"}


def icd10cm(path):
    """(version, {code: name}) from the order file."""
    with zipfile.ZipFile(path) as z:
        name = next(n for n in z.namelist()
                    if re.search(r"icd10cm-order-\d{4}\.txt$", n))
        lines = z.read(name).decode("utf-8").splitlines()
    names = {}
    for line in lines:
        code, long_name = line[6:14].strip(), line[77:].strip()
        if code and long_name:
            names[code[:3] + ("." + code[3:] if code[3:] else "")] = long_name
    return f"fiscal year {re.findall(r'[0-9]{4}', name)[-1]}", names


def _rows(archive, name):
    with archive.open(name) as f:
        for line in io.TextIOWrapper(f, "utf-8"):
            yield line.rstrip("\n").split("|")


def rxnorm(path):
    """(version, {code: name}) from the Current Prescribable Content."""
    concepts, branded = {}, set()
    links = collections.defaultdict(lambda: collections.defaultdict(set))
    with zipfile.ZipFile(path) as z:
        day = next((m for m in (re.search(
            r"Prescribe_(\d\d)(\d\d)(\d{4})\.txt$", n)
            for n in z.namelist()) if m), None)
        if day is None:
            sys.exit("RxNorm: this is not the Current Prescribable Content; "
                     "the full release needs a licence")
        for p in _rows(z, "rrf/RXNCONSO.RRF"):
            if p[11] == "RXNORM" and p[12] in _NAMED and p[16] == "N":
                concepts[p[0]] = (p[12], p[14])
            if p[11] == "RXNORM" and p[12] == "SBDC":
                branded.add(p[0])
        for p in _rows(z, "rrf/RXNREL.RRF"):
            # RXCUI2 (4) has the relationship RELA (7) to RXCUI1 (0).
            if p[10] == "RXNORM" and p[7] in _LINKS:
                links[p[4]][p[7]].add(p[0])

    def ingredients(rxcui):
        tty, name = concepts[rxcui]
        if tty == "IN":
            return {name.lower()}
        step = ("contains" if tty in ("GPCK", "BPCK")
                else "consists_of" if tty in ("SCD", "SBD")
                else "has_ingredient")
        # An SBDC is a component under a brand name: use the plain ones
        # (SCDC) it stands for. A part we do not know, or an SBDC that leads
        # to no plain one, would be left out of the name without a word.
        parts = set()
        for part in links[rxcui][step] - {rxcui}:
            plain = links[part]["tradename_of"] if part in branded else None
            parts |= plain or {part}
        if not parts or not parts <= concepts.keys():
            sys.exit(f"{tty} {rxcui} in a pack: a part or its ingredient is "
                     "not in the file, so the name would leave one out")
        return set().union(*map(ingredients, parts))

    names = {}
    for rxcui, (tty, name) in concepts.items():
        generic = [concepts[c][1] for c in links[rxcui]["tradename_of"]
                   if concepts.get(c, ("",))[0] == "SCD"]
        pack = tty in ("GPCK", "BPCK")
        label, _kind = rxnav.name_for({
            "status": "Active", "tty": tty, "name": name,
            "scd_name": generic[0] if len(generic) == 1 else "",
            "ingredients": [{"ingredient": i} for i in
                            sorted(ingredients(rxcui))] if pack else []})
        if label:
            names[rxcui] = label
    return "release of {2}-{0}-{1}".format(*day.groups()), names


def cvx(path):
    """(version, {code: name}). The file has no version, so the day of its
    newest entry stands for one."""
    rows = [[p.strip() for p in line.split("|")] for line in
            pathlib.Path(path).read_text(encoding="utf-8-sig").splitlines()]
    if not all(re.fullmatch(r"\d{4}/\d\d/\d\d", row[6]) for row in rows):
        sys.exit("CVX: the dates are not YYYY/MM/DD, so the newest is unknown")
    newest = max(row[6] for row in rows).replace("/", "-")
    return f"list last changed {newest}", {
        row[0]: row[1] for row in rows if row[0] not in _NOT_A_VACCINE}


def _write(path, icd_zip, rxnorm_zip, cvx_txt):
    db = sqlite3.connect(path)
    db.execute("CREATE TABLE sources (id INTEGER PRIMARY KEY, system TEXT "
               "UNIQUE, title TEXT, publisher TEXT, version TEXT)")
    db.execute("CREATE TABLE names (source INTEGER, code TEXT, name TEXT NOT "
               "NULL, PRIMARY KEY (source, code)) WITHOUT ROWID")
    cdc = "Centers for Disease Control and Prevention"
    for n, (system, title, publisher, (version, names)) in enumerate((
            (terminology.ICD10, "ICD-10-CM", cdc, icd10cm(icd_zip)),
            (terminology.RXNORM, "RxNorm Current Prescribable Content",
             "National Library of Medicine", rxnorm(rxnorm_zip)),
            (terminology.CVX, "CVX vaccine codes", cdc, cvx(cvx_txt))), 1):
        db.execute("INSERT INTO sources VALUES (?, ?, ?, ?, ?)",
                   (n, system, title, publisher, version))
        db.executemany("INSERT INTO names VALUES (?, ?, ?)",
                       ((n, *row) for row in sorted(names.items())))
        print(f"{title}, {version}: {len(names)} names")
    db.commit()
    db.execute("VACUUM")
    db.close()


def main(*downloads):
    """A build that stops leaves the old file as it was."""
    out = code_names.PATH
    out.parent.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as folder:
        new = pathlib.Path(folder) / out.name
        _write(new, *downloads)
        os.replace(new, out)


if __name__ == "__main__":
    if len(sys.argv) != 4:
        sys.exit(__doc__)
    main(*sys.argv[1:])
