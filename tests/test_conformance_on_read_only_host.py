"""Guard: the read-only host does not grade itself.

healthclaw.io runs this code read-only: the harness's synthetic writes get
405 and there is no audit table, so `$conformance` there graded F and
answered 503 to every uptime check, about forty times a week. The grade is
a property of the stateful host, so the read-only host redirects to it.

MUTATION:
  remove the is_read_only() branch in r6/conformance/routes.py
      -> test_the_read_only_host_sends_the_check_to_the_stateful_host
  drop the query string from the redirect target
      -> test_the_redirect_keeps_the_format
  redirect unconditionally
      -> test_the_stateful_host_still_grades_itself
"""

from deployment import STATEFUL_HOST

PATH = "/r6/fhir/$conformance"


def test_the_read_only_host_sends_the_check_to_the_stateful_host(
        client, monkeypatch):
    monkeypatch.setenv("READ_ONLY_DEPLOYMENT", "1")
    response = client.get(PATH)
    assert response.status_code == 307
    assert response.headers["Location"] == STATEFUL_HOST + PATH
    assert response.headers["Cache-Control"] == "no-store"


def test_the_redirect_keeps_the_format(client, monkeypatch):
    monkeypatch.setenv("READ_ONLY_DEPLOYMENT", "1")
    response = client.get(PATH + "?format=shields")
    assert response.status_code == 307
    assert response.headers["Location"] == STATEFUL_HOST + PATH + "?format=shields"


def test_the_stateful_host_still_grades_itself(client, monkeypatch):
    """The stateful host runs the harness here and does not redirect.

    The JSON report is used, not `format=shields`: the badge answers 200
    with the same label at every grade, so it cannot show the harness ran.
    The JSON carries the measured properties, and its status follows
    `passed` (200 at Grade A, 503 otherwise).
    """
    monkeypatch.delenv("READ_ONLY_DEPLOYMENT", raising=False)
    monkeypatch.delenv("VERCEL", raising=False)
    response = client.get(PATH)
    assert response.headers.get("Location") is None
    body = response.get_json()
    assert body["grade"] in {"A", "B", "C", "D", "F"}
    assert body["properties"], "no measured properties: the harness did not run"
    assert response.status_code == (200 if body["passed"] else 503)
