"""Names for codes from a file shipped with the app (#1364).

The live service answers eight codes in a read and each worker remembers its
own, so after a deploy one chart needed several reloads before its medicines
had names. Synthetic records only.
"""

import json
import pathlib
import re
import sqlite3

import pytest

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
    atorvastatin tablet, 153165 the brand name by itself."""
    assert code_names.name_of(RXNORM, "617314") == "atorvastatin 10 MG Oral Tablet"
    assert code_names.name_of(RXNORM, "153165") is None


def test_the_file_agrees_with_what_rxnav_answered():
    """The recorded answers of the live service, by the same rule."""
    recorded = json.loads(
        (ROOT / "tests/fixtures/rxnav_concepts.json").read_text())
    checked = 0
    for code, concept in recorded.items():
        # The fixture does not hold a brand's generic, and a pack lists its
        # ingredients in no fixed order.
        if concept["tty"] not in ("SBD", "BPCK", "GPCK"):
            assert code_names.name_of(RXNORM, code) == rxnav.name_for(concept)[0]
            checked += 1
    assert checked > 20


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
    """No SNOMED CT and no LOINC: their licences do not allow it here."""
    assert {s["system"] for s in code_names.sources()} == {ICD10, RXNORM, CVX}
    assert _all("SELECT count(*) FROM names WHERE source NOT IN "
                "(SELECT id FROM sources)") == [(0,)]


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


def test_the_file_is_shipped_and_a_refresh_is_deployed():
    """Docker copies the tree without what .dockerignore names, and *.db is
    in it. Railway builds only when a watched path changes."""
    assert code_names.PATH.suffix == ".sqlite3"
    for ignore in (".dockerignore", ".gitignore"):
        assert not re.search(r"(?m)^\S*(sqlite3|r6/data|^data)",
                             (ROOT / ignore).read_text())
    assert '"r6/data/**"' in (ROOT / "railway.toml").read_text()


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
