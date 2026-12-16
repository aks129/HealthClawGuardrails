"""scripts/retell_preflight_check.py, against a fake Retell. The real run
needs the owner's permission and a key; this proves the script's own logic:
what it sends, what it deletes and what it prints.

MUTATION, each run against the committed tree:
  let ALLOWED match create-phone-call
      -> test_it_cannot_place_a_call
  skip delete_all on a failed run
      -> test_everything_it_creates_is_deleted_even_on_failure
  print the key
      -> test_it_prints_no_key_and_no_account_data
  restore no setting at the end
      -> test_it_puts_the_environment_back
"""
import copy
import importlib.util
import os
from pathlib import Path

import pytest

from r6.actions.voice import retell as adapter

SCRIPT = (Path(__file__).resolve().parent.parent / 'scripts'
          / 'retell_preflight_check.py')
KEY = 'sk-test-not-a-real-key'
SECRET_NAME = 'Account Owner Name'


def _load():
    spec = importlib.util.spec_from_file_location('retell_check', SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class FakeRetell:
    """Creates, reads and deletes; answers like the documented schema."""

    def __init__(self):
        self.objects, self.sent, self.fail_deletes = {}, [], False
        self.n = 0

    def __call__(self, method, url, **kw):
        path = url[len(adapter.API):].split('?')[0]
        self.sent.append((method, path, kw.get('headers', {})))
        if method == 'POST' and path.startswith('/create-'):
            self.n += 1
            kind = path[len('/create-'):]
            made = '%s_%d' % (kind.replace('-', '_'), self.n)
            body = dict(kw.get('json') or {})
            if kind == 'agent':
                body['agent_name'] = SECRET_NAME
                body['version_title'] = SECRET_NAME
            body.update({'agent': {'agent_id': made, 'version': 0},
                         'retell-llm': {'llm_id': made},
                         'knowledge-base': {'knowledge_base_id': made}}[kind])
            body['last_modification_timestamp'] = 1
            self.objects[made] = body
            return _Resp(201, body)
        if method == 'GET':
            made = path.rsplit('/', 1)[1]
            return _Resp(200 if made in self.objects else 404,
                         copy.deepcopy(self.objects.get(made, {})))
        if method == 'DELETE':
            made = path.rsplit('/', 1)[1]
            if self.fail_deletes:
                return _Resp(500, {})
            self.objects.pop(made, None)
            return _Resp(204, None)
        raise AssertionError('unexpected %s %s' % (method, path))


class _Resp:
    def __init__(self, status, body):
        self.status_code, self._body = status, body

    def json(self):
        return copy.deepcopy(self._body)


@pytest.fixture
def fake(monkeypatch):
    server = FakeRetell()
    monkeypatch.setattr('requests.request', server)
    monkeypatch.setenv('RETELL_API_KEY', KEY)
    return server


def test_every_refused_setting_is_refused_and_the_clean_one_passes(
        fake, capsys):
    assert _load().main(['--voice-id', 'voice_x']) == 0
    out = capsys.readouterr().out
    assert 'clean agent: PASS' in out
    assert out.count(': PASS') == 1 + len(_load().CASES)
    assert 'FAIL' not in out and 'NOT CHECKED' not in out


def test_everything_it_creates_is_deleted_even_on_failure(fake, capsys,
                                                          monkeypatch):
    module = _load()
    monkeypatch.setattr(module, 'preflight', lambda agent_id: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        module.main(['--voice-id', 'voice_x'])
    assert fake.objects == {}
    assert 'created 2, deleted 2' in capsys.readouterr().out


def test_an_undeleted_object_is_named_and_fails_the_run(fake, capsys):
    fake.fail_deletes = True
    assert _load().main(['--voice-id', 'voice_x']) == 1
    assert 'NOT DELETED, delete by hand: agent agent_2' in \
        capsys.readouterr().out


@pytest.mark.parametrize('method,path', [
    ('POST', '/v2/create-phone-call'), ('POST', '/create-phone-call'),
    ('POST', '/v2/create-web-call'), ('POST', '/create-batch-call'),
    ('PATCH', '/update-agent/a'), ('PATCH', '/update-retell-llm/l'),
    ('GET', '/v2/get-call/c'), ('DELETE', '/delete-call/c'),
    ('POST', '/v2/stop-call/c'), ('GET', '/list-voices')])
def test_it_cannot_place_a_call(fake, method, path):
    """Nor change, read or delete anything outside its own objects."""
    module = _load()
    with pytest.raises(module.Refused):
        module.Retell(KEY).send(method, path)
    with pytest.raises(module.Refused):
        module.allowed(method, module.API + path)
    assert fake.sent == []


def test_every_request_of_a_real_run_passes_the_check(fake, monkeypatch):
    """The adapter's own reads too: the run guards requests.request."""
    module = _load()
    seen = []
    real = module.allowed
    monkeypatch.setattr(module, 'allowed',
                        lambda m, url: (seen.append((m, url)), real(m, url)))
    assert module.main(['--voice-id', 'voice_x']) == 0
    checked = {(m, url.split('?')[0]) for m, url in seen}
    assert {(m, module.API + p) for m, p, _ in fake.sent} <= checked


def test_it_reads_and_deletes_only_what_it_created(fake):
    module = _load()
    module.OURS.clear()
    fake.objects['agent_owner'] = {'agent_id': 'agent_owner'}
    for method, path in (('GET', '/get-agent/agent_owner'),
                         ('DELETE', '/delete-agent/agent_owner'),
                         ('DELETE', '/delete-retell-llm/llm_stored')):
        with pytest.raises(module.Refused):
            module.Retell(KEY).send(method, path)
    assert fake.sent == [] and 'agent_owner' in fake.objects


def test_a_dry_run_sends_nothing_and_lists_every_request(fake, capsys,
                                                         monkeypatch):
    monkeypatch.delenv('RETELL_API_KEY')
    assert _load().main(['--voice-id', 'voice_x', '--dry-run']) == 0
    out = capsys.readouterr().out
    assert fake.sent == []
    lines = [line for line in out.splitlines()
             if line.startswith('would send: ')]
    assert lines[0] == 'would send: POST /create-retell-llm'
    assert 'would send: GET /get-agent/new_agent_2?version=latest' in lines
    assert lines[-1].startswith('would send: DELETE /delete-knowledge-base/')
    assert not any('phone-call' in line for line in lines)


def test_it_puts_the_environment_back(fake, monkeypatch):
    monkeypatch.setenv('PUBLIC_BASE_URL', 'https://mine.example.test')
    monkeypatch.delenv('RETELL_AGENT_ID', raising=False)
    monkeypatch.delenv('RETELL_FROM_NUMBER', raising=False)
    real = __import__('requests').request
    _load().main(['--voice-id', 'voice_x'])
    assert os.environ['PUBLIC_BASE_URL'] == 'https://mine.example.test'
    assert 'RETELL_AGENT_ID' not in os.environ
    assert 'RETELL_FROM_NUMBER' not in os.environ
    assert __import__('requests').request is real


def test_it_prints_no_key_and_no_account_data(fake, capsys):
    _load().main(['--voice-id', 'voice_x'])
    out = capsys.readouterr().out
    assert KEY not in out and SECRET_NAME not in out
    assert all(h == {'Authorization': 'Bearer %s' % KEY}
               for _, _, h in fake.sent if h)


def test_saved_fixtures_are_scrubbed(fake, tmp_path, monkeypatch):
    module = _load()
    monkeypatch.setattr(module, 'ROOT', tmp_path)
    fixtures = tmp_path / 'tests' / 'fixtures' / 'retell'
    fixtures.mkdir(parents=True)
    (fixtures / 'documented_fields.json').write_text(
        (module.Path(__file__).resolve().parent / 'fixtures' / 'retell'
         / 'documented_fields.json').read_text())
    assert module.main(['--voice-id', 'voice_x', '--save-fixtures']) == 0
    agent = (fixtures / 'get_agent.json').read_text()
    assert SECRET_NAME not in agent and 'agent_fixture' in agent
    assert '"version_title": "scrubbed"' in agent
    assert 'llm_stored' in (fixtures / 'get_retell_llm.json').read_text()


def test_without_a_key_it_sends_nothing(fake, monkeypatch, capsys):
    monkeypatch.delenv('RETELL_API_KEY')
    assert _load().main(['--voice-id', 'voice_x']) == 1
    assert fake.sent == []
