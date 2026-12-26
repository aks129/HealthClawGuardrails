"""scripts/demo_smoke.py, run end to end on this engine.

It is the documented check before a demo (docs/demos/forms-rail-run-of-show.md)
and it submits a form review itself, so a change to what the review requires
breaks it with no other test noticing (#1168).
"""
import importlib.util
import pathlib
import sys

import pytest
import requests

_PATH = pathlib.Path(__file__).resolve().parent.parent / 'scripts' / 'demo_smoke.py'
_BASE = 'http://engine'
_SECRET = 'demo-smoke-mint-secret'


def _script():
    spec = importlib.util.spec_from_file_location('demo_smoke', _PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _wire(client, monkeypatch, change=lambda method, url, body, answer: None):
    """Point the script at this engine; `change` may edit an answer first."""
    monkeypatch.setenv('PUBLIC_BASE_URL', _BASE)
    monkeypatch.setenv('INTERNAL_TOKEN_MINT_SECRET', _SECRET)

    def _send(method, url, json=None, headers=None, timeout=None, **_kw):
        flask_answer = client.open(url.replace(_BASE, '', 1), method=method,
                                   json=json, headers=headers or {})
        answer = requests.Response()
        answer.status_code = flask_answer.status_code
        answer.headers.update(dict(flask_answer.headers))
        answer._content = flask_answer.get_data()
        change(method, url, json, answer)
        return answer

    monkeypatch.setattr(requests, 'get',
                        lambda url, **kw: _send('GET', url, **kw))
    monkeypatch.setattr(requests.Session, 'request',
                        lambda self, method, url, **kw: _send(method, url, **kw))
    monkeypatch.setattr(sys, 'argv', [
        'demo_smoke.py', '--base', _BASE, '--tenant', 'desktop-demo',
        '--mint-secret', _SECRET])


def test_the_demo_smoke_script_passes_on_this_engine(
        client, monkeypatch, capsys):
    """MUTATION: send the review on the write token, or either submit without
    the page's digest -> red."""
    _wire(client, monkeypatch)
    assert _script().main() == 0
    # The last step ran: nothing returned early.
    assert 'tampered delivery link refused (403)' in capsys.readouterr().out


def test_the_demo_smoke_script_fails_when_another_check_refuses_the_probe(
        client, monkeypatch, capsys):
    """A stale page is a 422 too, so the status alone would pass a demo whose
    allergy check never ran.

    MUTATION: accept any 422 for the allergy probe -> red."""
    changed = []

    def stale(method, url, body, answer):
        if method == 'POST' and url.endswith('/review') and 'nka' not in body:
            changed.append(answer.status_code)
            answer._content = b'{"error": "This page is out of date."}'
    _wire(client, monkeypatch, stale)
    with pytest.raises(SystemExit) as stopped:
        _script().main()
    assert changed == [422] and stopped.value.code == 1
    assert 'not by the allergy check' in capsys.readouterr().out


def test_the_demo_smoke_script_fails_when_the_page_has_no_digest(
        client, monkeypatch, capsys):
    """MUTATION: drop the check for a missing digest -> red."""
    changed = []

    def bare(method, url, body, answer):
        if method == 'GET' and url.endswith('/review'):
            changed.append(b'name="draft_digest"' in answer.content)
            answer._content = answer.content.replace(b'draft_digest', b'x')
    _wire(client, monkeypatch, bare)
    with pytest.raises(SystemExit) as stopped:
        _script().main()
    assert changed == [True] and stopped.value.code == 1
    assert 'carries no draft digest' in capsys.readouterr().out
