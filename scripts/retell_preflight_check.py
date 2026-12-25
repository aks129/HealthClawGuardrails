"""Check the Retell adapter's preflight against the real API. Places no call.

For the owner or an operator to run once, with permission, before the first
supervised call (docs/runbooks/retell-voice-agent.md). It:

1. creates a placeholder LLM and an agent set up as the runbook says, reads
   both back and runs preflight, which must find nothing to refuse;
2. for each setting preflight refuses, creates one more agent (or LLM and
   agent) with only that setting turned on, and checks preflight gives
   exactly the expected reason;
3. deletes everything it created, agents before LLMs, and the knowledge
   base last, even if a step failed.

With --save-fixtures it writes the clean agent and LLM, as read back, to
tests/fixtures/retell/, with ids, timestamps and every text Retell made up
replaced by fixed values, at any depth.

With --dry-run it sends nothing: it prints, in order, every request a real
run would send, answering each one itself as Retell's schema says.

It reads RETELL_API_KEY. For its own run it sets PUBLIC_BASE_URL,
RETELL_FROM_NUMBER and RETELL_AGENT_ID, and puts them back as they were
when it ends.

The key comes from RETELL_API_KEY and is never printed. Output is the name of
each setting and PASS, FAIL or NOT CHECKED (Retell refused to create it:
the HTTP status and Retell's own message, cut to 200 characters, which
describes the body we sent). An id is printed only if its delete failed, so it can
be deleted by hand. Any request other than creating, reading or deleting an
agent, LLM or knowledge base is refused before it is sent: nothing here can
place a call.

Exit status: 0 if every check passed and everything was deleted, else 1.
"""
import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

import requests

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

API = 'https://api.retellai.com'
#: The only requests this script may send.
ALLOWED = re.compile(
    r'(POST /create-(agent|retell-llm|knowledge-base)'
    r'|GET /get-(agent|retell-llm|knowledge-base)/[A-Za-z0-9_-]+'
    r'|DELETE /delete-(agent|retell-llm|knowledge-base)/[A-Za-z0-9_-]+)')
BASE = 'https://staging.example.test'   # reserved: no report reaches it
FROM_NUMBER = '+14125550100'            # fictional: nothing is dialled
TIMEOUT = 30
#: How long a new knowledge base may take to index before its case is
#: NOT CHECKED, and how often to look.
KB_WAIT_S, KB_POLL_S = 180, 3
SLEEP = time.sleep


class Refused(Exception):
    """A request this script must not send."""


#: What this run created. A read or a delete may name nothing else.
OURS = set()


def allowed(method, url):
    """Raise Refused for any request this script must not send: anything
    but creating, or reading or deleting what this run created."""
    path = url[len(API):] if url.startswith(API + '/') else None
    path = path.split('?')[0] if path else None
    if path is None or not ALLOWED.fullmatch('%s %s' % (method, path)) or (
            method != 'POST' and path.rsplit('/', 1)[1] not in OURS):
        raise Refused('%s %s' % (method, url))


class Retell:
    def __init__(self, key):
        self._key = key
        self.created = []   # (kind, id), in creation order
        self.last_error = ''

    def send(self, method, path, **kw):
        allowed(method, API + path)
        return requests.request(
            method, API + path, timeout=TIMEOUT,
            headers={'Authorization': 'Bearer %s' % self._key}, **kw)

    def create(self, kind, body):
        """The new object's id, or the HTTP status Retell refused it with."""
        if kind == 'knowledge-base':
            resp = self.send('POST', '/create-knowledge-base',
                             files={k: (None, v) for k, v in body.items()})
            key = 'knowledge_base_id'
        else:
            resp = self.send('POST', '/create-%s' % kind, json=body)
            key = 'agent_id' if kind == 'agent' else 'llm_id'
        if resp.status_code not in (200, 201):
            self.last_error = _error_text(resp)
            return None, resp.status_code
        made = resp.json().get(key)
        if not isinstance(made, str) or not re.fullmatch(r'[A-Za-z0-9_-]+',
                                                          made):
            print('%s: created, but its id is unreadable; find it in the '
                  'dashboard' % kind)
            return None, resp.status_code
        OURS.add(made)
        self.created.append((kind, made))
        return made, resp.status_code

    def wait_indexed(self, kb_id):
        """True once the knowledge base has indexed. Retell indexes in the
        background; the create doc says to poll get-knowledge-base until
        its status is complete, before an LLM is given its id."""
        deadline = time.monotonic() + KB_WAIT_S
        while time.monotonic() < deadline:
            status = (self.read('knowledge-base', kb_id) or {}).get('status')
            if status == 'complete':
                return True
            if status == 'error':
                return False
            SLEEP(KB_POLL_S)
        return False

    def read(self, kind, made):
        resp = self.send('GET', '/get-%s/%s' % (kind, made))
        return resp.json() if resp.status_code == 200 else None

    def delete_all(self):
        """Delete what was created, agents first. Returns what is left."""
        from r6.actions.voice.retell import DELETED
        order = {'agent': 0, 'retell-llm': 1, 'knowledge-base': 2}
        left = []
        for kind, made in sorted(self.created, key=lambda c: order[c[0]]):
            try:
                status = self.send('DELETE', '/delete-%s/%s'
                                   % (kind, made)).status_code
            except requests.RequestException:
                status = None
            if status not in DELETED:
                left.append((kind, made, status))
        return left


class _Answer:
    def __init__(self, status, body):
        self.status_code, self._body = status, body

    def json(self):
        return json.loads(json.dumps(self._body))


class DryRun:
    """Stands in for the network: prints each request and answers it as
    Retell's schema says, so the order printed is a real run's."""

    def __init__(self):
        self.objects, self.n = {}, 0

    def __call__(self, method, url, **kw):
        allowed(method, url)
        path = url[len(API):]
        query = '&'.join('%s=%s' % kv for kv in (kw.get('params') or {}).items())
        print('would send: %s %s%s' % (method, path, '?' + query if query else ''))
        if method == 'POST':
            self.n += 1
            kind = path[len('/create-'):]
            made = 'new_%s_%d' % (kind.replace('-', '_'), self.n)
            body = dict(kw.get('json') or {}, last_modification_timestamp=1,
                        **{'agent': {'agent_id': made, 'version': 0},
                           'retell-llm': {'llm_id': made},
                           'knowledge-base': {'knowledge_base_id': made}}[kind])
            self.objects[made] = body
            return _Answer(201, body)
        made = path.split('?')[0].rsplit('/', 1)[1]
        if method == 'GET':
            return _Answer(200, dict(self.objects.get(made, {}),
                                     status='complete'))
        self.objects.pop(made, None)
        return _Answer(204, None)


def _error_text(resp):
    """Retell's reason for refusing one of our own create bodies, cut short.
    It describes what we sent, not the account."""
    try:
        message = resp.json().get('message')
    except (ValueError, AttributeError):
        return ''
    return message[:200] if isinstance(message, str) else ''


def placeholder_llm(**extra):
    return dict({'start_speaker': 'user', 'begin_message': '',
                 'general_prompt': 'End the call.',
                 'general_tools': [{'type': 'end_call', 'name': 'end_call',
                                    'description': 'End the call.'}],
                 'knowledge_base_ids': []}, **extra)


def clean_agent(llm_id, voice_id, **extra):
    from r6.actions.voice.retell import WEBHOOK_PATH
    return dict({'agent_name': 'Preflight check (delete me)',
                 'response_engine': {'type': 'retell-llm', 'llm_id': llm_id},
                 'voice_id': voice_id,
                 'webhook_url': BASE + WEBHOOK_PATH,
                 'webhook_events': ['call_ended', 'call_analyzed'],
                 'contact_memory_config': {'enable_read': False,
                                           'enable_update': False},
                 'data_storage_setting': 'basic_attributes_only',
                 'opt_in_signed_url': True,
                 'signed_url_expiration_ms': 60000,
                 'max_call_duration_ms': 600000}, **extra)


TOOL_REASON = 'the agent LLM has a tool beyond end_call'
#: name -> (which object, its settings, the one reason preflight must give).
#: Contact memory's update flag needs stored data, so that row stores
#: everything and expects that refusal too.
CASES = {
    'session tools': ('agent', {'post_session_tools': [{
        'type': 'custom', 'name': 'check', 'url': BASE + '/tool',
        'description': 'Never runs.'}]},
        ['the agent has session tools attached']),
    'pre-session tools': ('agent', {'pre_session_tools': [{
        'type': 'custom', 'name': 'check', 'url': BASE + '/tool',
        'description': 'Never runs.'}]},
        ['the agent has session tools attached']),
    'contact memory read': ('agent', {'contact_memory_config': {
        'enable_read': True, 'enable_update': False}},
        ['the agent does not have contact memory explicitly off']),
    'contact memory update': ('agent', {
        'data_storage_setting': 'everything',
        'contact_memory_config': {'enable_read': False,
                                  'enable_update': True}},
        ['the agent does not have contact memory explicitly off',
         'the agent may keep transcripts and recordings']),
    'handbook': ('agent', {'handbook_config': {'conversational': {}}},
                 ['the agent adds provider prompt text or rewrites what it '
                  'says (handbook, expressive or colloquial mode)']),
    'expressive mode': ('agent', {'enable_expressive_mode': True},
                        ['the agent adds provider prompt text or rewrites '
                         'what it says (handbook, expressive or colloquial '
                         'mode)']),
    'colloquial mode': ('agent', {'enable_colloquial_model': True},
                        ['the agent adds provider prompt text or rewrites '
                         'what it says (handbook, expressive or colloquial '
                         'mode)']),
    'storage: everything': ('agent', {'data_storage_setting': 'everything'},
                            ['the agent may keep transcripts and '
                             'recordings']),
    'storage: except PII': ('agent', {
        'data_storage_setting': 'everything_except_pii'},
        ['the agent may keep transcripts and recordings']),
    'storage: unset': ('agent', {'data_storage_setting': None},
                       ['the agent may keep transcripts and recordings']),
    'signed links off': ('agent', {'opt_in_signed_url': False},
                         ['the agent does not sign its recording links']),
    'signed links unset': ('agent', {'opt_in_signed_url': None},
                           ['the agent does not sign its recording links']),
    'menu hang-up': ('agent', {'ivr_option': {'action': {'type': 'hangup'}}},
                     ['the agent hangs up at a phone menu']),
    'webhook elsewhere': ('agent', {
        'webhook_url': BASE + '/r6/actions/callback/retell'},
        ["the agent webhook is not this server's voice callback"]),
    'webhook events': ('agent', {'webhook_events': ['call_ended']},
                       ['the agent webhook does not receive call_analyzed']),
    'knowledge base': ('llm', {'knowledge_base_ids': ['@kb']},
                       ['the agent LLM has a knowledge base attached']),
    # Retell refuses an MCP URL that is not publicly reachable
    # (docs.retellai.com/build/single-multi-prompt/mcp, FAQ "What transport
    # does Retell use"), and the reserved .test host does not resolve.
    # example.com is reserved for documentation (RFC 2606) and resolves;
    # nothing connects to it, because no call is placed.
    # Retell also requires each MCP entry to carry an id: it answered 400
    # "MCP id cannot be empty or null" without one (live run, 2026-12-16).
    'MCP server': ('llm', {'mcps': [{'id': 'preflight-check', 'name': 'check',
                                     'url': 'https://example.com/mcp'}]},
                   ['the agent LLM has MCP servers or states']),
    'states': ('llm', {'states': [{'name': 'only',
                                   'state_prompt': 'End the call.'}],
                       'starting_state': 'only'},
               ['the agent LLM has MCP servers or states']),
    'placeholder text': ('llm', {'general_prompt': 'Say hello.'},
                         ['the agent LLM says more than the placeholder']),
    'keypad tool': ('llm', {'general_tools': [
        {'type': 'end_call', 'name': 'end_call', 'description': 'End.'},
        {'type': 'press_digit', 'name': 'press_digit',
         'description': 'Press a digit.'}]}, [TOOL_REASON]),
}


def _without_unset(body):
    """A None in a case means: leave the setting out."""
    return {k: v for k, v in body.items() if v is not None}


def preflight(agent_id):
    from r6.actions.voice.retell import RetellVoiceProvider
    os.environ['RETELL_AGENT_ID'] = agent_id
    return RetellVoiceProvider().preflight()


#: Values Retell makes up, replaced in a saved fixture.
_SCRUB = {'agent_id': 'agent_fixture', 'llm_id': 'llm_stored',
          'last_modification_timestamp': 1765650000000,
          'agent_name': 'Delegated calls (staging)'}


#: Strings that may stay in a fixture besides what we sent: values of enums
#: in Retell's schema (openapi-final.yaml): LLMModel `tell-1`, ModelChoice
#: `cascading`, ServiceTier `standard`, PIIConfig mode `post_call`,
#: language `en-US`, and the marker this scrub writes.
SCHEMA_VALUES = frozenset({'tell-1', 'cascading', 'standard', 'post_call',
                           'en-US', 'scrubbed'})


def _strings(value):
    """Every string in a JSON value, at any depth."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _strings(item)
    elif isinstance(value, list):
        for item in value:
            yield from _strings(item)


def scrub(body, sent):
    """A response fit to commit. Our ids and times are fixed, and every
    string at any depth, in dicts and lists alike, is replaced unless it is
    one we sent (`sent`) or a schema enum value. Keys, numbers, booleans and
    nulls stay; so the structure is unchanged."""
    safe = SCHEMA_VALUES | set(_strings(sent))

    def walk(key, value):
        if key in _SCRUB:
            return _SCRUB[key]
        if key == 'response_engine' and isinstance(value, dict):
            return walk(None, dict(value, llm_id='llm_stored'))
        if isinstance(value, dict):
            return {k: walk(k, v) for k, v in value.items()}
        if isinstance(value, list):
            return [walk(None, v) for v in value]
        if isinstance(value, str) and value not in safe:
            return 'scrubbed'
        return value

    return walk(None, body)


#: The knowledge base the "knowledge base" case attaches. Create sends
#: multipart form fields, knowledge_base_texts as a JSON string, as the
#: create-knowledge-base doc's cURL example does
#: (docs.retellai.com/api-references/create-knowledge-base).
KB_BODY = {'knowledge_base_name': 'Preflight check (delete me)',
           'knowledge_base_texts': json.dumps([{
               'title': 'Preflight check',
               'text': 'Preflight check placeholder.'}])}


def _not_checked(retell, name, status):
    reason = ': %s' % retell.last_error if retell.last_error else ''
    print('%s: NOT CHECKED (HTTP %s%s)' % (name, status, reason))
    retell.last_error = ''


def run(retell, voice_id, save_fixtures, only=None):
    """Run the clean check and every case, or with `only` just the cases
    named, and the clean pair only if one of them needs its LLM."""
    results = {}
    cases = {k: v for k, v in CASES.items() if only is None or k in only}
    llm_id = None
    if only is None or any(t == 'agent' for t, _, _ in cases.values()):
        llm_id, status = retell.create('retell-llm', placeholder_llm())
        if llm_id is None:
            _not_checked(retell, 'placeholder LLM', status)
            return False
    if only is None:
        agent_id, status = retell.create('agent',
                                         clean_agent(llm_id, voice_id))
        if agent_id is None:
            _not_checked(retell, 'clean agent', status)
            return False
        results['clean agent'] = _clean(retell, agent_id, llm_id, voice_id,
                                        save_fixtures)

    kb_id = None
    for name, (target, settings, expected) in cases.items():
        if '@kb' in json.dumps(settings):
            if kb_id is None:
                kb_id, status = retell.create('knowledge-base', KB_BODY)
                if kb_id is not None and not retell.wait_indexed(kb_id):
                    print('%s: NOT CHECKED (the knowledge base did not '
                          'finish indexing)' % name)
                    results[name] = False
                    continue
            if kb_id is None:
                _not_checked(retell, name, status)
                results[name] = False
                continue
            settings = json.loads(json.dumps(settings).replace('@kb', kb_id))
        case_llm = llm_id
        if target == 'llm':
            case_llm, status = retell.create(
                'retell-llm', _without_unset(placeholder_llm(**settings)))
            settings = {}
        made = None
        if case_llm is not None:
            made, status = retell.create('agent', _without_unset(
                clean_agent(case_llm, voice_id, **settings)))
        if made is None:
            _not_checked(retell, name, status)
            results[name] = False
            continue
        found = preflight(made)
        results[name] = found == expected
        print('%s: %s' % (name, 'PASS' if found == expected else
                          'FAIL, got: %s' % ('; '.join(found) or 'nothing')))
    return all(results.values())


def _clean(retell, agent_id, llm_id, voice_id, save_fixtures):
    agent, llm = retell.read('agent', agent_id), retell.read('retell-llm',
                                                               llm_id)
    found = preflight(agent_id)
    print('clean agent: %s' % ('PASS' if found == [] else
                               'FAIL, refused: %s' % '; '.join(found)))
    if not (agent and llm):
        # Said, and a failure when fixtures were asked for: a skipped step
        # must not read as a passed one.
        print('schema drift: NOT CHECKED (the agent or LLM could not be '
              'read back)')
        if save_fixtures:
            print('fixtures: NOT SAVED')
            return False
    else:
        documented = json.loads((ROOT / 'tests/fixtures/retell/'
                                 'documented_fields.json').read_text())
        live = documented.get('seen_live', {})
        for read, schema, kind in ((agent, 'AgentResponse', 'agent'),
                                   (llm, 'RetellLLMResponse', 'LLM')):
            unknown = sorted(set(read) - set(documented[schema]['fields'])
                             - set(live.get(schema, ())))
            if unknown:
                print('%s fields not in the recorded schema: %s'
                      % (kind, ', '.join(unknown)))
        if save_fixtures:
            fixtures = ROOT / 'tests' / 'fixtures' / 'retell'
            sent = [clean_agent('llm_stored', voice_id), placeholder_llm()]
            for file, body in (('get_agent.json', agent),
                               ('get_retell_llm.json', llm)):
                (fixtures / file).write_text(
                    json.dumps(scrub(body, sent), indent=2) + '\n')
            print('fixtures saved: get_agent.json, get_retell_llm.json')
    return found == []


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--voice-id', required=True,
                        help='a voice_id from list-voices')
    parser.add_argument('--save-fixtures', action='store_true')
    parser.add_argument('--only', metavar='CASES',
                        help='comma-separated case names to run, and only '
                             'those (no clean check, no fixtures)')
    parser.add_argument('--dry-run', action='store_true',
                        help='print the requests a run would send; send none')
    args = parser.parse_args(argv)
    only = None
    if args.only is not None:
        only = [n.strip() for n in args.only.split(',') if n.strip()]
        unknown = [n for n in only if n not in CASES]
        if unknown or not only:
            print('unknown case: %s. Cases: %s' % (
                ', '.join(unknown) or '(none given)', ', '.join(CASES)))
            return 1
    key = os.environ.get('RETELL_API_KEY', '')
    if not key and not args.dry_run:
        print('RETELL_API_KEY is not set')
        return 1
    saved = {k: os.environ.get(k) for k in (
        'PUBLIC_BASE_URL', 'RETELL_FROM_NUMBER', 'RETELL_AGENT_ID',
        'RETELL_API_KEY')}
    real = requests.request
    os.environ.update(PUBLIC_BASE_URL=BASE, RETELL_FROM_NUMBER=FROM_NUMBER)
    if args.dry_run:
        print('DRY RUN: nothing is sent')
        os.environ['RETELL_API_KEY'] = 'dry-run'
        requests.request = DryRun()
    else:
        # Every request in the process, the adapter's own reads included,
        # passes the same check before it is sent.
        def guarded(method, url, **kw):
            allowed(method, url)
            return real(method, url, **kw)
        requests.request = guarded
    OURS.clear()
    retell = Retell(key or 'dry-run')
    ok, left = False, []
    try:
        ok = run(retell, args.voice_id,
                 args.save_fixtures and not args.dry_run and only is None,
                 only)
    finally:
        try:
            left = retell.delete_all()
            for kind, made, status in left:
                print('NOT DELETED, delete by hand: %s %s (HTTP %s)'
                      % (kind, made, status))
            print('created %d, deleted %d' % (
                len(retell.created), len(retell.created) - len(left)))
        finally:
            requests.request = real
            for name, value in saved.items():
                if value is None:
                    os.environ.pop(name, None)
                else:
                    os.environ[name] = value
    return 0 if ok and not left else 1


if __name__ == '__main__':
    sys.exit(main())
