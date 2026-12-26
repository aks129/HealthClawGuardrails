"""Names for codes from a file shipped with the app (#1364).

The live service answers eight codes in a read and each worker remembers its
own, so after a deploy one chart needed several reloads before its medicines
had names. Synthetic records only.
"""

import fnmatch
import json
import pathlib
import re
import sqlite3
import tomllib
import zipfile

import pytest

from scripts import build_code_names
from r6 import code_names, rxnav, terminology, terminology_resolver

ROOT = pathlib.Path(__file__).resolve().parents[1]
ICD10, RXNORM, CVX = terminology.ICD10, terminology.RXNORM, terminology.CVX


@pytest.fixture(autouse=True)
def _forget(monkeypatch):
    """No open file and no warning given yet, whatever ran before."""
    monkeypatch.setattr(code_names, "_LOCAL", type(code_names._LOCAL)())
    monkeypatch.setattr(code_names, "_said", False)


@pytest.fixture
def live(monkeypatch):
    """The live services, naming every code they are asked for."""
    asked = []

    class _Service:
        def _lookup_code(self, system, code):
            asked.append(code)
            return {"valid": True, "display": f"Live {code}"}

    def _fetch(code, **_kw):
        asked.append(code)
        return rxnav.Concept(code, "active", "SCD", f"Live {code}",
                             "product", None)
    monkeypatch.setenv(terminology_resolver.ENABLED_ENV, "true")
    monkeypatch.setattr(terminology_resolver, "_engine", lambda: _Service())
    monkeypatch.setattr(rxnav, "fetch", _fetch)
    terminology_resolver.reset_cache()
    yield asked
    terminology_resolver.reset_cache()


@pytest.mark.parametrize("system,code,name", [
    (ICD10, "L40.9", "Psoriasis, unspecified"),
    # A heading: portals send it, and the live service does not name it.
    (ICD10, "S25", "Injury of blood vessels of thorax"),
    (RXNORM, "248656", "azithromycin 500 MG Oral Tablet"),
    (CVX, "146", "DTaP,IPV,Hib,HepB")])
def test_a_shipped_name_needs_no_service(live, system, code, name):
    """MUTATION: ask the live service first in lookup -> red."""
    assert terminology.lookup(system, code) == name
    assert live == []


def test_our_own_wording_comes_before_the_file(live):
    """MUTATION: read the file before _LABELS -> red."""
    assert code_names.name_of(ICD10, "I10") == "Essential (primary) hypertension"
    assert terminology.lookup(ICD10, "I10") == (
        "High blood pressure (essential hypertension)")


def test_a_code_the_file_lacks_still_goes_to_the_service(live):
    """MUTATION: return the file's answer even when it is None -> red."""
    assert terminology.lookup(ICD10, "L40.7") == "Live L40.7"


def test_a_brand_is_named_by_its_generic_and_a_brand_name_alone_never():
    """The rule of r6/rxnav.py, for the file too. 617314 is a branded
    atorvastatin tablet, 153165 the brand name by itself.
    MUTATION: have the build script keep the RxNorm name as it is -> red."""
    assert code_names.name_of(RXNORM, "617314") == "atorvastatin 10 MG Oral Tablet"
    assert code_names.name_of(RXNORM, "153165") is None


def test_the_file_agrees_with_what_rxnav_answered():
    """The recorded answers of the live service, by the same rule.
    MUTATION: have the build script keep the RxNorm name of a brand -> red."""
    recorded = json.loads(
        (ROOT / "tests/fixtures/rxnav_concepts.json").read_text())
    checked = set()
    for code, concept in recorded.items():
        if concept["tty"] == "SBD":
            continue    # the fixture does not hold a brand's generic
        names = code_names.name_of(RXNORM, code), rxnav.name_for(concept)[0]
        if concept["tty"] in ("BPCK", "GPCK"):
            # A pack lists its ingredients in no fixed order.
            names = [sorted(re.split(" / | pack$", n)) for n in names]
        assert names[0] == names[1], code
        checked.add(concept["tty"])
    assert {"IN", "SCD", "BPCK"} <= checked


@pytest.mark.parametrize("code,name", [
    ("750149", "azithromycin pack"),                   # one branded part
    ("754509", "aprepitant pack"),                     # branded parts only
    ("846101", "doxycycline / salicylic acid pack")])  # branded and generic
def test_a_pack_with_branded_parts_names_every_ingredient(code, name):
    """MUTATION: have the build script keep the RxNorm name of a brand
    -> red."""
    assert code_names.name_of(RXNORM, code) == name


def _release(tmp_path, without=(), unlinked=(), also=(), others=(),
             readme="Readme_Full_Prescribe_12072026.txt"):
    """A made-up RxNorm release: a pack (1) of a plain medicine (2) and a
    brand (3), whose component (5) is also there under the brand name (6).
    `others` are the (code, term type, name) of another source."""
    concepts = {"1": "GPCK", "2": "SCD", "3": "SBD", "4": "SCDC", "5": "SCDC",
                "6": "SBDC", "7": "IN", "8": "IN"}
    links = [("1", "contains", "2"), ("1", "contains", "3"),
             ("2", "consists_of", "4"), ("3", "consists_of", "5"),
             ("3", "consists_of", "6"), ("4", "has_ingredient", "7"),
             ("6", "tradename_of", "5"), ("5", "has_ingredient", "8"), *also]

    def _row(fields):
        return "|".join(fields.get(n, "") for n in range(18)) + "|\n"
    path = tmp_path / "rx.zip"
    with zipfile.ZipFile(path, "w") as z:
        z.writestr(readme, "")
        z.writestr("rrf/RXNCONSO.RRF", "".join(
            _row({0: c, 11: "RXNORM", 12: tty, 14: f"Name{c}",
                  16: "O" if c in without else "N"})
            for c, tty in concepts.items()) + "".join(
            _row({0: c, 11: "MTHSPL", 12: tty, 14: name, 16: "N"})
            for c, tty, name in others))
        z.writestr("rrf/RXNREL.RRF", "".join(
            _row({4: a, 7: rela, 0: b, 10: "RXNORM"})
            for a, rela, b in links if (a, b) not in unlinked))
    return path


@pytest.mark.parametrize("unlinked", [(), [("3", "5")]])
def test_the_build_names_every_ingredient_of_a_pack(tmp_path, unlinked):
    """Also when a brand has its component under the brand name only.
    MUTATION: leave out components under a brand name -> red."""
    _version, names = build_code_names.rxnorm(
        _release(tmp_path, unlinked=unlinked))
    assert names["1"] == "name7 / name8 pack"


@pytest.mark.parametrize("missing", ["2", "3", "4", "5", "7", "8"])
def test_the_build_stops_when_a_part_of_a_pack_is_not_current(
        tmp_path, missing):
    """The pack would lose an ingredient without a word.
    MUTATION: skip a part that is not in the list -> red."""
    with pytest.raises(SystemExit, match="would leave one out"):
        build_code_names.rxnorm(_release(tmp_path, without=missing))


def test_the_build_stops_when_a_branded_component_has_no_plain_one(tmp_path):
    """The brand (3) also has a plain component (4) of another ingredient, so
    it would get a name, but without the ingredient of 6.
    MUTATION: leave out components under a brand name -> red."""
    path = _release(tmp_path, unlinked=[("3", "5"), ("6", "5")],
                    also=[("3", "consists_of", "4")])
    with pytest.raises(SystemExit, match="would leave one out"):
        build_code_names.rxnorm(path)


def test_the_build_uses_only_names_that_nlm_created(tmp_path):
    """The licence basis in THIRD_PARTY_NOTICES.md rests on this. The other
    source names a code we have (2, 7) and one we do not (9).
    MUTATION: drop the check of the source -> red."""
    path = _release(tmp_path, others=[
        ("2", "SCD", "Foreign"), ("7", "IN", "Foreign"),
        ("9", "IN", "Foreign")])
    _version, names = build_code_names.rxnorm(path)
    assert (names["1"], names["2"], names["7"]) == (
        "name7 / name8 pack", "Name2", "Name7")
    assert "9" not in names
    assert not [n for n in names.values() if "foreign" in n.lower()]


def test_the_build_refuses_another_release_of_rxnorm(tmp_path):
    """The full release needs a licence.
    MUTATION: accept a zip without a Prescribe_ file -> red."""
    path = _release(tmp_path, readme="Readme_Full_12072026.txt")
    with pytest.raises(SystemExit, match="not the Current Prescribable"):
        build_code_names.rxnorm(path)


def test_a_build_that_stops_leaves_the_old_file(tmp_path, monkeypatch):
    """MUTATION: write to the shipped file itself -> red."""
    folder = tmp_path / "data"
    folder.mkdir()
    monkeypatch.setattr(code_names, "PATH", folder / "names.sqlite3")
    code_names.PATH.write_bytes(b"the old file")
    icd, cvx = tmp_path / "icd.zip", tmp_path / "CVX.txt"
    with zipfile.ZipFile(icd, "w") as z:
        z.writestr("icd10cm-order-2027.txt",
                   "00001 X000    1 " + "Short".ljust(61) + "Made-up name\n")
    cvx.write_text("01|made-up vaccine|||||2026/09/10\n")
    with pytest.raises(SystemExit, match="would leave one out"):
        build_code_names.main(icd, _release(tmp_path, without="5"), cvx)
    assert code_names.PATH.read_bytes() == b"the old file"
    assert list(folder.iterdir()) == [code_names.PATH]
    # The same downloads without the gap do replace it.
    build_code_names.main(icd, _release(tmp_path), cvx)
    assert code_names.name_of(RXNORM, "1") == "name7 / name8 pack"
    assert code_names.name_of(ICD10, "X00.0") == "Made-up name"
    assert list(folder.iterdir()) == [code_names.PATH]


def test_the_build_reads_the_term_types_that_the_rule_names():
    """MUTATION: leave a term type out of the build script -> red."""
    assert build_code_names._NAMED == (
        rxnav._INGREDIENT_LEVEL | rxnav._COMPONENT_LEVEL | rxnav._PACKS
        | {"SCD", "SBD"})


def _all(sql):
    with sqlite3.connect(f"file:{code_names.PATH}?mode=ro", uri=True) as db:
        return db.execute(sql).fetchall()


def test_no_name_in_the_file_reads_as_an_absence():
    """MUTATION: keep CVX 998, "no vaccine administered" -> red."""
    names = [n for (n,) in _all("SELECT name FROM names")]
    assert len(names) > 150_000
    assert [n for n in names if re.match(r"(?i)no\b|none\b|unknown$", n)
            or terminology._ABSENCE_WORDING.search(n)] == []


def test_the_file_holds_only_the_three_sources():
    """No SNOMED CT and no LOINC: their licences do not allow it here.
    MUTATION: have the build script add a LOINC source -> red."""
    assert {s["system"] for s in code_names.sources()} == {ICD10, RXNORM, CVX}
    assert _all("SELECT count(*) FROM names WHERE source NOT IN "
                "(SELECT id FROM sources)") == [(0,)]


def test_a_name_from_the_file_that_states_an_absence_is_refused(monkeypatch):
    """MUTATION: return the file's name before the wording check -> red."""
    monkeypatch.setattr(code_names, "name_of",
                        lambda *_a: "No known allergies")
    assert terminology.lookup(ICD10, "L40.9") is None


@pytest.mark.parametrize("damage", ["missing", "text", "cut short", "no table"])
def test_a_damaged_file_leaves_today_s_behaviour(
        live, monkeypatch, tmp_path, caplog, damage):
    """MUTATION: let name_of raise -> red."""
    path = tmp_path / "names.sqlite3"
    if damage == "text":
        path.write_text("not a database " * 500)
    elif damage == "cut short":
        path.write_bytes(code_names.PATH.read_bytes()[:20_000])
    elif damage == "no table":
        sqlite3.connect(path).close()
    monkeypatch.setattr(code_names, "PATH", path)
    with caplog.at_level("WARNING"):
        assert terminology.lookup(ICD10, "L40.9") == "Live L40.9"
        assert terminology.lookup(ICD10, "L41.9") == "Live L41.9"
        assert terminology.lookup(ICD10, "I10")   # our own table
        assert code_names.sources() == []
    said = [r.getMessage() for r in caplog.records]
    assert len(said) == 1 and "L40.9" not in said[0]


def test_the_notices_name_the_versions_in_the_file(client):
    """MUTATION: change a version in THIRD_PARTY_NOTICES.md -> red."""
    notice = (ROOT / "THIRD_PARTY_NOTICES.md").read_text()
    page = client.get("/about").get_data(as_text=True)
    for text in (" ".join(notice.split()), " ".join(page.split())):
        assert "courtesy of the U.S. National Library of Medicine" in text
        assert "does not endorse or recommend this or any other product" in text
        assert "do not reflect the most current" in text
        assert len(code_names.sources()) == 3
        for source in code_names.sources():
            assert source["version"] in text and source["title"] in text


def test_the_about_page_works_without_the_file(client, monkeypatch, tmp_path):
    """MUTATION: show the section always -> red."""
    monkeypatch.setattr(code_names, "PATH", tmp_path / "none")
    page = client.get("/about")
    assert page.status_code == 200
    assert "code-names" not in page.get_data(as_text=True)


def _ignored_by(line):
    """Whether an ignore line covers the file or a folder it is in. Read
    broadly: a name without a slash counts at any depth."""
    line = line.strip()
    pattern = line.rstrip("/").removeprefix("/")
    while pattern.startswith("**/"):
        pattern = pattern[3:]
    path = code_names.PATH.relative_to(ROOT)
    return bool(pattern) and line[0] not in "#!" and any(
        fnmatch.fnmatch(str(p), pattern) or fnmatch.fnmatch(p.name, pattern)
        for p in (path, *path.parents) if p.name)


@pytest.mark.parametrize("line", [
    "*.sqlite*", "*.sqlite3", "**/data/", "data", "/r6/data", "r6/", "r6/**",
    "r6/data/*.sqlite3"])
def test_the_ignore_check_sees_each_way_to_leave_the_file_out(line):
    """MUTATION: compare the whole path only, not its folders -> red."""
    assert _ignored_by(line) and not _ignored_by(f"# {line}")


def test_the_file_is_shipped_and_a_refresh_is_deployed():
    """Docker copies the tree without what .dockerignore names, and *.db is
    in it. Railway builds only when a watched path changes.
    MUTATION: add *.sqlite* to .dockerignore, or drop r6/data/** from
    railway.toml -> red."""
    for ignore in (".dockerignore", ".gitignore"):
        lines = (ROOT / ignore).read_text().splitlines()
        assert "*.db" in lines
        assert [line for line in lines if _ignored_by(line)] == []
    # Vercel, where the demo runs, would read this file if we had one.
    assert not (ROOT / ".vercelignore").exists()
    railway = tomllib.loads((ROOT / "railway.toml").read_text())
    assert "r6/data/**" in railway["build"]["watchPatterns"]


@pytest.mark.extension
def test_the_brief_names_medicines_before_conditions(
        app, client, tenant_id, tenant_headers, live):
    """They share eight lookups. For codes that are not in the file.
    MUTATION: read Condition first in appointment_brief -> red."""
    from tests.test_brief_routes import _URL, _store
    for n in range(10):
        _store(app, {"resourceType": "Condition", "id": f"c{n}",
                     "clinicalStatus": {"coding": [{"code": "active"}]},
                     "code": {"coding": [{"system": ICD10,
                                          "code": f"L40.7{n}"}]}}, tenant_id)
    _store(app, {"resourceType": "MedicationRequest", "id": "m",
                 "status": "active", "medicationCodeableConcept": {"coding": [
                     {"system": RXNORM, "code": "99999991"}]}}, tenant_id)
    body = client.get(_URL, headers=tenant_headers).get_data(as_text=True)
    assert "Live 99999991" in body and len(live) == 8


@pytest.mark.extension
def test_the_brief_names_allergies_it_is_asked_for_before_conditions(
        app, client, tenant_id, tenant_headers, live):
    """The file holds no SNOMED CT, so an allergy may need the live service.
    MUTATION: read the asked-for sections after Condition -> red."""
    from tests.test_brief_routes import _URL, _store
    for n in range(10):
        _store(app, {"resourceType": "Condition", "id": f"c{n}",
                     "clinicalStatus": {"coding": [{"code": "active"}]},
                     "code": {"coding": [{"system": ICD10,
                                          "code": f"L40.7{n}"}]}}, tenant_id)
    _store(app, {"resourceType": "AllergyIntolerance", "id": "a",
                 "code": {"coding": [{"system": "http://snomed.info/sct",
                                      "code": "300916003"}]}}, tenant_id)
    body = client.get(_URL + "?include=allergies",
                      headers=tenant_headers).get_data(as_text=True)
    assert "Live 300916003" in body and len(live) == 8
