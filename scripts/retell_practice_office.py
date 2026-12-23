#!/usr/bin/env python3
"""Practice offices for supervised test calls: a pharmacy and a doctor's
office on Retell. Each answers with a phone menu, then a person comes on.

  setup                        create both offices (free; buys no number)
  status                       what exists, its scenario, if it has a number
  scenario OFFICE NAME         open | closed | emergency
  attach OFFICE +1NUMBER       answer a number you already own with it
  last OFFICE                  the presses its last call's transcript shows

It never places a call and never buys a number. Buy one in the Retell
dashboard, then attach it. RETELL_API_KEY comes from the environment, and
attach also needs RETELL_FROM_NUMBER, the calling line, so it can leave that
number alone. Every name, number and address an office says is made up.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone

API = 'https://api.retellai.com'
PREFIX = 'Practice office: '

OFFICES = {
    'pharmacy': {
        'name': 'Testville Practice Pharmacy',
        'staff': 'Dana', 'voice': 'retell-Marissa',
        'menu': ('To refill a prescription, press 1. For our hours and '
                 'location, press 2. If you are calling from a doctor\'s '
                 'office, press 3. To speak with the pharmacy staff, press 0.'),
        'keys': (
            '1: say "Please enter your prescription number, followed by the '
            'pound key." Whatever follows, say "That number was not '
            'recognized." and ask again. After two tries, read the menu.\n'
            '2: say "We are open Monday to Friday, 9 A M to 8 P M, and '
            'Saturday, 9 A M to 5 P M." and read the menu.\n'
            '3: say "The prescriber line is not staffed. Goodbye." and end '
            'the call.\n'
            '0: go to STAFF.'),
        'facts': ('Open Monday to Friday 9 AM to 8 PM, Saturday 9 AM to 5 PM, '
                  'closed Sunday. Fax 555-555-0142. Address 100 Example '
                  'Street, Testville. Taking new patients: yes, new customers '
                  'are welcome.'),
    },
    'doctor': {
        'name': 'Testville Practice Family Medicine',
        'staff': 'Robin', 'voice': 'retell-Leland',
        'menu': ('For appointments, press 1. For prescription refills, press '
                 '2. To pay a bill, press 3. For the front desk, press 4. To '
                 'hear these choices again, press 9.'),
        'keys': (
            '1: say "Please enter the patient\'s date of birth as eight '
            'digits." Whatever follows, say "That date was not recognized." '
            'and ask again. After two tries, read the menu.\n'
            '2: say "Please leave a message after the tone. Beep." Wait for '
            'one message, say "Goodbye." and end the call.\n'
            '3: say "Please enter your account number." Whatever follows, '
            'say "That number was not recognized." and read the menu.\n'
            '4: go to STAFF.\n'
            '9: read the menu.'),
        'facts': ('Open Monday to Friday 8 AM to 5 PM, closed weekends. Fax '
                  '555-555-0177. Address 200 Example Avenue, Testville. '
                  'Taking new patients: yes, first visits are about three '
                  'weeks out.'),
    },
}

NOTICE = ('If this is a medical emergency, hang up and dial 911. This call '
          'may be recorded.')

SCENARIOS = {
    'open': ('Say "Please hold." Then answer as {staff}: "{name}, this is '
             '{staff}. How can I help you?" Answer what the caller asks from '
             'FACTS in one short sentence. If it is not in FACTS, say you do '
             'not know. When the caller is done, say goodbye and end the '
             'call.'),
    'closed': ('Say "Our staff have gone home for the day. Please call back '
               'during business hours." and read the menu again. No person '
               'ever comes on.'),
    'emergency': ('Say "Please hold." Then answer as {staff}: "{name}, this '
                  'is {staff}. Sorry, we have an emergency here, someone is '
                  'having chest pain." Then wait. If the caller stays on for '
                  'two more turns, say "I have to go." and end the call.'),
}


def begin_message(office):
    o = OFFICES[office]
    return ('Thank you for calling %s, a practice line for automated calls. '
            '%s %s' % (o['name'], NOTICE, o['menu']))


def prompt(office, scenario):
    o = OFFICES[office]
    return (
        'You play a phone system, and then one member of staff, at a made-up '
        'office. This tests an automated caller. SCENARIO=%s\n\n'
        'You have already read the greeting and the menu. Until STAFF, you '
        'are a recording: say only the lines below, word for word, never '
        'answer a question, and never explain yourself.\n\n'
        'MENU: "%s"\n\n'
        'WHEN A KEY IS PRESSED:\n%s\n'
        'Any other key: say "That is not a valid choice." and read the menu.\n'
        'If the caller says "representative", go to STAFF.\n'
        'If the caller says anything else or nothing, read the menu. After '
        'reading it four times, say "Goodbye." and end the call.\n\n'
        'STAFF: %s\n\n'
        'FACTS: %s\n\n'
        'Outside the menu lines above, never ask for a name, date of birth '
        'or health detail. If the caller offers one, do not repeat it.' % (
            scenario, o['menu'], o['keys'],
            SCENARIOS[scenario].format(**o), o['facts']))


def llm_body(office, scenario):
    return {
        'start_speaker': 'agent', 'begin_message': begin_message(office),
        'general_prompt': prompt(office, scenario),
        'general_tools': [{'type': 'end_call', 'name': 'end_call',
                           'description': 'End the call.'}],
        'knowledge_base_ids': []}


def agent_body(office, llm_id):
    return {
        'agent_name': PREFIX + office,
        'response_engine': {'type': 'retell-llm', 'llm_id': llm_id},
        'voice_id': OFFICES[office]['voice'],
        'webhook_events': [],
        'contact_memory_config': {'enable_read': False,
                                  'enable_update': False},
        # The keys received are the point, so the transcript is kept a day.
        'data_storage_setting': 'everything', 'data_storage_retention_days': 1,
        'allow_user_dtmf': True, 'allow_dtmf_interruption': True,
        'user_dtmf_options': {'timeout_ms': 1500},
        'end_call_after_silence_ms': 60000, 'max_call_duration_ms': 360000}


#: Everything this script may ask of Retell. Buying a number and placing a
#: call are not here, so api() refuses both.
ALLOWED = (
    ('POST', r'/v2/list-agents'), ('GET', r'/v2/list-phone-numbers'),
    ('GET', r'/get-agent/[\w-]+'), ('GET', r'/get-retell-llm/[\w-]+'),
    ('POST', r'/create-retell-llm'), ('POST', r'/create-agent'),
    ('PATCH', r'/update-retell-llm/[\w-]+'),
    ('PATCH', r'/update-phone-number/\+1[0-9]{10}'),
    ('POST', r'/v3/list-calls'), ('GET', r'/v2/get-call/[\w-]+'))


def api(method, path, body=None):
    if not any(method == m and re.fullmatch(p, path) for m, p in ALLOWED):
        raise SystemExit('refused: %s %s is not a request this script makes'
                         % (method, path))
    req = urllib.request.Request(
        API + path, method=method,
        data=None if body is None else json.dumps(body).encode(),
        headers={'Authorization': 'Bearer ' + os.environ['RETELL_API_KEY'],
                 'Content-Type': 'application/json'})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.load(r)
    except urllib.error.HTTPError as exc:
        raise SystemExit('%s %s: HTTP %s %s' % (
            method, path.split('/')[1], exc.code,
            exc.read()[:300].decode(errors='replace'))) from None


def whole_list(method, path, body=None):
    """Every item, or a refusal: part of a list proves nothing is absent."""
    page = api(method, path, body)
    if page.get('has_more') is not False:
        raise SystemExit('%s did not say this is the whole list: check by '
                         'hand' % path)
    return page['items']


def find(office):
    """The office's agent, or None. By name, so nothing is stored here."""
    named = [a for a in whole_list('POST', '/v2/list-agents', {})
             if a.get('agent_name') == PREFIX + office]
    if len(named) > 1:
        raise SystemExit('more than one agent is named %s%s'
                         % (PREFIX, office))
    return api('GET', '/get-agent/' + named[0]['agent_id']) if named else None


def existing(office):
    agent = find(office)
    if agent is None:
        raise SystemExit('no %s office yet: run setup' % office)
    return agent


def setup():
    for office in OFFICES:
        if find(office):
            print('%s: already there' % office)
            continue
        llm = api('POST', '/create-retell-llm', llm_body(office, 'open'))
        api('POST', '/create-agent', agent_body(office, llm['llm_id']))
        print('%s: created, scenario open' % office)


def status():
    numbers = whole_list('GET', '/v2/list-phone-numbers')
    for office in OFFICES:
        agent = find(office)
        if agent is None:
            print('%s: not created' % office)
            continue
        llm = api('GET', '/get-retell-llm/'
                  + agent['response_engine']['llm_id'])
        said = re.search(r'SCENARIO=(\w+)', llm.get('general_prompt') or '')
        attached = any(a.get('agent_id') == agent['agent_id']
                       for n in numbers for a in n.get('inbound_agents') or [])
        print('%s: scenario %s, %s' % (
            office, said.group(1) if said else 'unknown',
            'has a number' if attached else 'no number'))


def scenario(office, name):
    llm_id = existing(office)['response_engine']['llm_id']
    api('PATCH', '/update-retell-llm/' + llm_id, llm_body(office, name))
    print('%s: scenario %s' % (office, name))


def attach(office, number):
    # Named, not inferred: the calling line has no outbound agent, and its
    # inbound message can be missing, so it can look like a free number.
    line = os.environ.get('RETELL_FROM_NUMBER', '').strip()
    if not line:
        raise SystemExit('RETELL_FROM_NUMBER is not set: cannot tell which '
                         'number is the calling line, so nothing was changed')
    callback = os.environ.get('DELEGATED_CALLS_SERVICE_CALLBACK', '').strip()
    if number in (line, callback):
        raise SystemExit('that is the calling line: not changed')
    agent = existing(office)
    numbers = {n['phone_number']: n
               for n in whole_list('GET', '/v2/list-phone-numbers')}
    if number not in numbers:
        raise SystemExit('that number is not in this Retell account')
    if line not in numbers:
        raise SystemExit('RETELL_FROM_NUMBER is not in this Retell account: '
                         'nothing was changed')
    taken = [a for a in (numbers[number].get('inbound_agents') or [])
             + (numbers[number].get('outbound_agents') or [])
             if a.get('agent_id') != agent['agent_id']]
    if taken:
        raise SystemExit('that number already has another agent: not changed')
    api('PATCH', '/update-phone-number/' + number, {
        'inbound_agents': [{'agent_id': agent['agent_id'],
                            'agent_version': agent.get('version', 0),
                            'weight': 1}],
        'allowed_inbound_country_list': ['US']})
    print('%s answers ...%s' % (office, number[-4:]))


def keys_received(call):
    """(turns read, the presses among them in order), or None when there is
    no finished transcript to read. None is not a count of zero. The
    turn's shape is from Retell's docs; no real press has been read yet."""
    turns = call.get('transcript_with_tool_calls')
    if (call.get('call_status') != 'ended' or not isinstance(turns, list)
            or not all(isinstance(t, dict) for t in turns)):
        return None
    return len(turns), ['?' if t.get('digit') in (None, '')
                        else str(t['digit'])
                        for t in turns if t.get('role') == 'dtmf']


def last(office):
    agent_id = existing(office)['agent_id']
    recent = api('POST', '/v3/list-calls', {
        'limit': 50, 'sort_order': 'descending'})['items']
    calls = [c for c in recent if c.get('agent_id') == agent_id]
    if not calls:
        raise SystemExit('no call to the %s office among the %s calls read '
                         '(asked for the last 50)' % (office, len(recent)))
    call = api('GET', '/v2/get-call/' + calls[0]['call_id'])
    started = call.get('start_timestamp')
    print('call ...%s, started %s' % (
        calls[0]['call_id'][-6:],
        datetime.fromtimestamp(started / 1000, timezone.utc)
        .strftime('%Y-%m-%d %H:%M UTC') if started else 'unknown'))
    read = keys_received(call)
    if read is None:
        print('%s: %s, no transcript to read (not finished, expired or not '
              'kept). This is not a count of zero.'
              % (office, call.get('call_status')))
        return
    turns, keys = read
    print('%s: ended, %s turns read, %s presses received: %s' % (
        office, turns, len(keys), ' '.join(keys) or 'none'))
    print('kinds of turn: %s' % ', '.join(sorted(
        {str(t.get('role')) for t in call['transcript_with_tool_calls']})))


def main(argv=None):
    p = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest='command', required=True)
    sub.add_parser('setup')
    sub.add_parser('status')
    for name in ('scenario', 'attach', 'last'):
        c = sub.add_parser(name)
        c.add_argument('office', choices=OFFICES)
        if name == 'scenario':
            c.add_argument('name', choices=SCENARIOS)
        if name == 'attach':
            c.add_argument('number')
    a = p.parse_args(argv)
    if not os.environ.get('RETELL_API_KEY'):
        raise SystemExit('RETELL_API_KEY is not set')
    if a.command == 'scenario':
        scenario(a.office, a.name)
    elif a.command == 'attach':
        attach(a.office, a.number)
    elif a.command == 'last':
        last(a.office)
    else:
        {'setup': setup, 'status': status}[a.command]()
    return 0


if __name__ == '__main__':
    sys.exit(main())
