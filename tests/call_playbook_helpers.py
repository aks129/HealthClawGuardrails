"""Playbooks for call tests.

office-info ships service-identified (it names the operator's service, not
the person). The person-identified path, which names the person and gives
their callback number, is still the one any identity playbook takes, so
its tests run against this person-identified copy of office-info.
"""
import json

from r6.actions.playbooks import PLAYBOOK_DIR, load_all, parse_playbook


def person_office_info():
    raw = json.loads((PLAYBOOK_DIR / 'office-info.json').read_text())
    raw['identifies'] = 'person'
    return parse_playbook(raw, 'office-info')


def playbooks_with_person_office_info():
    return dict(load_all(), **{'office-info': person_office_info()})
