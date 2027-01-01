"""scripts/demo_smoke.py, run end to end on this engine.

It is the documented check before a demo (docs/demos/forms-rail-run-of-show.md)
and it submits a form review itself, so a change to what the review requires
breaks it with no other test noticing (#1168).
"""
import importlib.util
import pathlib
import sys

import requests

_PATH = pathlib.Path(__file__).resolve().parent.parent / 'scripts' / 'demo_smoke.py'
_BASE = 'http://engine'
_SECRET = 'demo-smoke-mint-secret'


def _script():
    spec = importlib.util.spec_from_file_location('demo_smoke', _PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_demo_smoke_script_passes_on_this_engine(
        client, monkeypatch, capsys):
    """MUTATION: send the review on the write token -> red."""
    monkeypatch.setenv('PUBLIC_BASE_URL', _BASE)
    monkeypatch.setenv('INTERNAL_TOKEN_MINT_SECRET', _SECRET)

    def _send(method, url, json=None, headers=None, timeout=None, **_kw):
        flask_answer = client.open(url.replace(_BASE, '', 1), method=method,
                                   json=json, headers=headers or {})
        answer = requests.Response()
        answer.status_code = flask_answer.status_code
        answer.headers.update(dict(flask_answer.headers))
        answer._content = flask_answer.get_data()
        return answer

    monkeypatch.setattr(requests, 'get',
                        lambda url, **kw: _send('GET', url, **kw))
    monkeypatch.setattr(requests.Session, 'request',
                        lambda self, method, url, **kw: _send(method, url, **kw))
    monkeypatch.setattr(sys, 'argv', [
        'demo_smoke.py', '--base', _BASE, '--tenant', 'desktop-demo',
        '--mint-secret', _SECRET])
    assert _script().main() == 0
    # The last step ran: nothing returned early.
    assert 'tampered delivery link refused (403)' in capsys.readouterr().out
