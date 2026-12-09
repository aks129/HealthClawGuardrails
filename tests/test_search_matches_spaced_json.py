"""The local `code` and `status` search filters match seeded rows.

Both filters are substring matches on the stored JSON. The write routes store
compact JSON (`"code":"X"`), but seed_demo_data stores the default
json.dumps form (`"code": "X"`), so a filter that only looked for the compact
form returned nothing on freshly seeded sample records:
`Observation?code=55284-4` came back empty on a tenant holding the seeded
blood-pressure series. The filters now match either form, as the patient
filter above them already did.
"""
import json

from r6.seed import seed_demo_data


def _search(client, headers, query):
    resp = client.get(f"/r6/fhir/Observation?{query}", headers=headers)
    assert resp.status_code == 200, resp.get_data(as_text=True)
    return [e["resource"] for e in resp.get_json().get("entry", [])
            if e.get("search", {}).get("mode") != "outcome"]


def _codes(obs):
    return [c.get("code") for c in obs.get("code", {}).get("coding", [])]


def _post_compact_observation(client, auth_headers):
    # Written through the API, so stored compact: the form the filters
    # already matched, which must keep matching.
    resp = client.post(
        "/r6/fhir/Observation",
        data=json.dumps({
            "resourceType": "Observation", "id": "spaced-json-compact",
            "status": "amended",
            "code": {"coding": [{"system": "http://loinc.org",
                                 "code": "spaced-json-test-1"}]},
            "valueQuantity": {"value": 99, "unit": "mg/dL"},
        }),
        content_type="application/json",
        headers={**auth_headers, "X-Human-Confirmed": "true"})
    assert resp.status_code == 201, resp.get_data(as_text=True)


def test_code_search_finds_seeded_observations(app, client, tenant_id,
                                               tenant_headers):
    seed_demo_data(tenant_id)

    found = _search(client, tenant_headers, "code=55284-4")

    assert found, "seeded blood-pressure readings must be found by code"
    assert all("55284-4" in _codes(o) for o in found)


def test_status_search_finds_seeded_observations(app, client, tenant_id,
                                                 tenant_headers):
    seed_demo_data(tenant_id)

    found = _search(client, tenant_headers, "status=final")

    assert found, "seeded final Observations must be found by status"
    assert all(o["status"] == "final" for o in found)


def test_filters_still_match_compact_rows_and_still_filter(
        app, client, tenant_id, auth_headers, tenant_headers):
    seed_demo_data(tenant_id)
    _post_compact_observation(client, auth_headers)

    by_code = _search(client, tenant_headers, "code=spaced-json-test-1")
    assert [o["id"] for o in by_code] == ["spaced-json-compact"]

    by_status = _search(client, tenant_headers, "status=amended")
    assert [o["id"] for o in by_status] == ["spaced-json-compact"]

    # Either form matching does not mean anything matches.
    assert _search(client, tenant_headers, "code=no-such-code") == []
    assert _search(client, tenant_headers, "status=cancelled") == []


def test_like_wildcards_stay_literal_in_both_forms(app, client, tenant_id,
                                                   tenant_headers):
    """`%` and `_` are LIKE wildcards. Escaped, they match only themselves,
    so none of these finds a seeded row; a spaced-form clause added without
    autoescape would find the blood-pressure readings and every final one."""
    seed_demo_data(tenant_id)

    assert _search(client, tenant_headers, "code=5528%25") == []
    assert _search(client, tenant_headers, "status=fin%25") == []
    assert _search(client, tenant_headers, "code=55284_4") == []
    assert _search(client, tenant_headers, "status=fina_") == []
