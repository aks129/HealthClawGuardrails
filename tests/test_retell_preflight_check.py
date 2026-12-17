"""scripts/retell_preflight_check.py, against a fake Retell. The real run
needs the owner's permission and a key; this proves the script's own logic:
what it sends, what it deletes and what it prints.

MUTATION, each run against the committed tree, then a test that fails
under it:
  check: may place a call
      -> test_it_cannot_place_a_call
  check: nothing deleted
      -> test_a_dry_run_sends_nothing_and_lists_every_request
  check: prints the key
      -> test_it_prints_no_key_and_no_account_data
  check: a case whose settings refuse nothing still passes
      -> test_every_refused_setting_is_refused_and_the_clean_one_passes
  check: every case passes whatever preflight finds
      -> test_a_wrong_or_missing_reason_fails_its_case
  check: fixtures not scrubbed
      -> test_saved_fixtures_are_scrubbed
  check: environment not put back
      -> test_it_puts_the_environment_back
  check: reads and deletes what it did not create
      -> test_it_reads_and_deletes_only_what_it_created
  check: real run unguarded
      -> test_every_request_of_a_real_run_passes_the_check
  check: dry run sends
      -> test_a_dry_run_sends_nothing_and_lists_every_request
  check: --only ignored
      -> test_a_refused_create_says_why
  check: knowledge base attached before indexing
      -> test_a_knowledge_base_that_never_indexes_is_not_checked
  check: knowledge base sent empty
      -> test_the_knowledge_base_has_content_and_is_indexed_first
  check: MCP on an unresolvable host
      -> test_the_mcp_case_names_a_public_reserved_host
  check: unknown --only name accepted
      -> test_only_refuses_a_name_it_does_not_know
  check: scrub only the top level
      -> test_saved_fixtures_are_scrubbed
  check: list strings kept
      -> test_saved_fixtures_are_scrubbed
  check: a failed read-back passes a fixture run
      -> test_a_failed_read_back_is_said_and_fails_a_fixture_run
  check: MCP id dropped
      -> test_the_mcp_case_names_a_public_reserved_host
  runbook: placeholder text drifts from PLACEHOLDER_TEXT
      -> test_the_runbook_placeholder_is_the_one_preflight_accepts
"""
import copy
import importlib.util
import json
import os
import re
from pathlib import Path

import pytest

from r6.actions.voice import retell as adapter

SCRIPT = (Path(__file__).resolve().parent.parent / 'scripts'
          / 'retell_preflight_check.py')
RUNBOOK = (Path(__file__).resolve().parent.parent / 'docs' / 'runbooks'
           / 'retell-voice-agent.md')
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
        self.kb_status = 'complete'   # what get-knowledge-base reports
        self.refuse = {}              # create path -> (status, message)
        self.bodies = []              # (path, json or form fields)

    def __call__(self, method, url, **kw):
        path = url[len(adapter.API):].split('?')[0]
        self.sent.append((method, path, kw.get('headers', {})))
        if method == 'POST' and path.startswith('/create-'):
            self.bodies.append((path, kw.get('json') or {
                k: v[1] for k, v in (kw.get('files') or {}).items()}))
            if path in self.refuse:
                status, message = self.refuse[path]
                return _Resp(status, {'status': 'error', 'message': message})
            self.n += 1
            kind = path[len('/create-'):]
            made = '%s_%d' % (kind.replace('-', '_'), self.n)
            body = dict(kw.get('json') or {})
            if kind == 'agent':
                body['agent_name'] = SECRET_NAME
                body['version_title'] = SECRET_NAME
                # Nested and listed, as real AgentResponse fields can be.
                body['assigned_tags'] = [SECRET_NAME, 'team ' + SECRET_NAME]
                body['user_dtmf_options'] = {'termination_key': SECRET_NAME}
                body['pii_config'] = {'mode': 'post_call',
                                      'categories': [{'x': SECRET_NAME}]}
            body.update({'agent': {'agent_id': made, 'version': 0},
                         'retell-llm': {'llm_id': made},
                         'knowledge-base': {'knowledge_base_id': made}}[kind])
            body['last_modification_timestamp'] = 1
            self.objects[made] = body
            return _Resp(201, body)
        if method == 'GET':
            made = path.rsplit('/', 1)[1]
            body = copy.deepcopy(self.objects.get(made, {}))
            if made.startswith('knowledge_base'):
                body['status'] = self.kb_status
            return _Resp(200 if made in self.objects else 404, body)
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


def test_a_wrong_or_missing_reason_fails_its_case(fake, capsys,
                                                 monkeypatch):
    """The verdict is the comparison: preflight giving another reason, or
    none, is a FAIL and the run exits 1."""
    module = _load()
    real = module.preflight
    calls = []

    def preflight(agent_id):
        calls.append(agent_id)
        found = real(agent_id)
        if found == ['the agent may keep transcripts and recordings']:
            return ['the agent does not sign its recording links']
        if found == ['the agent does not sign its recording links']:
            return []
        return found

    monkeypatch.setattr(module, 'preflight', preflight)
    assert module.main(['--voice-id', 'voice_x', '--only',
                        'storage: everything,signed links off']) == 1
    out = capsys.readouterr().out
    assert ('storage: everything: FAIL, got: the agent does not sign its '
            'recording links') in out
    assert 'signed links off: FAIL, got: nothing' in out
    assert ': PASS' not in out and len(calls) == 2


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
    saved = json.loads(agent)
    assert saved['version_title'] == 'scrubbed'
    assert saved['assigned_tags'] == ['scrubbed', 'scrubbed']
    assert saved['user_dtmf_options'] == {'termination_key': 'scrubbed'}
    # What we sent and schema enum values stay; so does the structure.
    assert saved['pii_config'] == {'mode': 'post_call',
                                   'categories': [{'x': 'scrubbed'}]}
    assert saved['data_storage_setting'] == 'basic_attributes_only'
    assert saved['webhook_events'] == ['call_ended', 'call_analyzed']
    assert 'llm_stored' in (fixtures / 'get_retell_llm.json').read_text()


def test_a_failed_read_back_is_said_and_fails_a_fixture_run(fake, capsys,
                                                           monkeypatch,
                                                           tmp_path):
    module = _load()
    monkeypatch.setattr(module, 'ROOT', tmp_path)
    real = module.Retell.read
    monkeypatch.setattr(module.Retell, 'read', lambda self, kind, made: (
        real(self, kind, made) if kind == 'knowledge-base' else None))
    assert module.main(['--voice-id', 'voice_x', '--save-fixtures']) == 1
    out = capsys.readouterr().out
    assert 'schema drift: NOT CHECKED' in out and 'fixtures: NOT SAVED' in out
    assert fake.objects == {}


def test_without_a_key_it_sends_nothing(fake, monkeypatch, capsys):
    monkeypatch.delenv('RETELL_API_KEY')
    assert _load().main(['--voice-id', 'voice_x']) == 1
    assert fake.sent == []


ONLY = ['--voice-id', 'voice_x', '--only', 'knowledge base,MCP server']


def test_only_runs_just_the_named_cases(fake, capsys):
    assert _load().main(ONLY) == 0
    out = capsys.readouterr().out
    assert [line for line in out.splitlines() if ': PASS' in line] == [
        'knowledge base: PASS', 'MCP server: PASS']
    # Both are LLM cases: no placeholder LLM, no clean agent, no fixtures.
    assert [p for p, _ in fake.bodies] == [
        '/create-knowledge-base', '/create-retell-llm', '/create-agent',
        '/create-retell-llm', '/create-agent']
    assert fake.objects == {} and 'created 5, deleted 5' in out


@pytest.mark.parametrize('only', ['knowledge base,nonsense', ' , ', 'MCP'])
def test_only_refuses_a_name_it_does_not_know(fake, capsys, only):
    assert _load().main(['--voice-id', 'voice_x', '--only', only]) == 1
    assert fake.sent == []
    assert 'unknown case' in capsys.readouterr().out


def test_the_knowledge_base_has_content_and_is_indexed_first(fake):
    """Per the create-knowledge-base doc: texts as a JSON form field, and
    the id given to an LLM only once its status is complete."""
    _load().main(ONLY)
    path, form = fake.bodies[0]
    assert path == '/create-knowledge-base'
    assert json.loads(form['knowledge_base_texts']) == [{
        'title': 'Preflight check', 'text': 'Preflight check placeholder.'}]
    gets = [i for i, (m, p, _) in enumerate(fake.sent)
            if m == 'GET' and p.startswith('/get-knowledge-base/')]
    llm = next(i for i, (m, p, _) in enumerate(fake.sent)
               if p == '/create-retell-llm')
    assert gets and gets[0] < llm


def test_a_knowledge_base_that_never_indexes_is_not_checked(fake, capsys,
                                                            monkeypatch):
    module = _load()
    monkeypatch.setattr(module, 'KB_WAIT_S', 0.05)
    monkeypatch.setattr(module, 'SLEEP', lambda s: None)
    fake.kb_status = 'in_progress'
    assert module.main(['--voice-id', 'voice_x', '--only',
                        'knowledge base']) == 1
    out = capsys.readouterr().out
    assert 'knowledge base: NOT CHECKED (the knowledge base did not finish' \
        in out
    assert fake.objects == {}


def test_the_mcp_case_names_a_public_reserved_host(fake):
    _load().main(ONLY)
    mcps = [body['mcps'] for path, body in fake.bodies
            if path == '/create-retell-llm' and 'mcps' in body]
    # Retell needs the id: without it the live create answered 400
    # "MCP id cannot be empty or null" (2026-12-16).
    assert mcps == [[{'id': 'preflight-check', 'name': 'check',
                      'url': 'https://example.com/mcp'}]]


def test_a_refused_create_says_why(fake, capsys):
    fake.refuse['/create-retell-llm'] = (400, 'mcps[0].url is not reachable')
    assert _load().main(['--voice-id', 'voice_x', '--only',
                         'MCP server']) == 1
    assert ('MCP server: NOT CHECKED (HTTP 400: mcps[0].url is not '
            'reachable)') in capsys.readouterr().out


def test_the_runbook_placeholder_is_the_one_preflight_accepts():
    """The runbook's create-retell-llm body is copied by hand. It must be
    the script's placeholder, and its text exactly PLACEHOLDER_TEXT, or
    preflight refuses every call on the agent it sets up."""
    found = re.findall(r"create-retell-llm \\\n.*?-d '(\{.*?\})'",
                       RUNBOOK.read_text(), re.S)
    assert len(found) == 1
    body = json.loads(found[0])
    assert body == _load().placeholder_llm()
    assert {k: body.get(k) for k in adapter.PLACEHOLDER_TEXT} == (
        adapter.PLACEHOLDER_TEXT)
