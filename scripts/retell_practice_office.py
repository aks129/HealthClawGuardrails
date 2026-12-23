#!/usr/bin/env python3
"""Practice offices for supervised test calls: a pharmacy and a doctor's
office on Retell. Each answers with a phone menu, then a person comes on.

  setup                        create both offices (free; buys no number)
  status                       what exists, its scenario and its number
  scenario OFFICE NAME         open | closed | emergency
  attach OFFICE +1NUMBER       answer a number you already own with it
  last OFFICE                  the keys its last call really received

It never places a call and never buys a number. Buy one in the Retell
dashboard, then attach it. RETELL_API_KEY comes from the environment. Every
name, number and address an office says is made up.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.request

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
        'Never ask for a real name, date of birth or health detail. If the '
        'caller offers one, do not repeat it.' % (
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


def find(office):
    """The office's agent, or None. By name, so nothing is stored here."""
    page = api('POST', '/v2/list-agents', {})
    if page.get('has_more'):
        raise SystemExit('more agents than one page: check by hand')
    named = [a for a in page['items']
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
    numbers = api('GET', '/v2/list-phone-numbers')['items']
    for office in OFFICES:
        agent = find(office)
        if agent is None:
            print('%s: not created' % office)
            continue
        llm = api('GET', '/get-retell-llm/'
                  + agent['response_engine']['llm_id'])
        said = re.search(r'SCENARIO=(\w+)', llm.get('general_prompt') or '')
        on = [n['phone_number'] for n in numbers
              if any(a.get('agent_id') == agent['agent_id']
                     for a in n.get('inbound_agents') or [])]
        print('%s: scenario %s, number %s' % (
            office, said.group(1) if said else 'unknown',
            ', '.join('...' + n[-4:] for n in on) or 'none'))


def scenario(office, name):
    llm_id = existing(office)['response_engine']['llm_id']
    api('PATCH', '/update-retell-llm/' + llm_id, llm_body(office, name))
    print('%s: scenario %s' % (office, name))


def attach(office, number):
    agent = existing(office)
    numbers = {n['phone_number']: n
               for n in api('GET', '/v2/list-phone-numbers')['items']}
    if number not in numbers:
        raise SystemExit('that number is not in this Retell account')
    # The calling line has an outbound agent or an inbound message of its
    # own; this never takes a number that is in use.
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
    """The presses the office heard, in order. Ground truth for the keypad
    count the engine keeps."""
    turns = call.get('transcript_with_tool_calls') or []
    return [str(t.get('digit') or '?') for t in turns
            if isinstance(t, dict) and t.get('role') == 'dtmf']


def last(office):
    agent_id = existing(office)['agent_id']
    calls = [c for c in api('POST', '/v3/list-calls', {
        'limit': 50, 'sort_order': 'descending'})['items']
        if c.get('agent_id') == agent_id]
    if not calls:
        raise SystemExit('no recent call to the %s office' % office)
    call = api('GET', '/v2/get-call/' + calls[0]['call_id'])
    keys = keys_received(call)
    print('%s: %s, %s presses received: %s' % (
        office, call.get('call_status'), len(keys), ' '.join(keys) or 'none'))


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
