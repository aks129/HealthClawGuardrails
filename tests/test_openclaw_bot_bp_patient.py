"""A blood pressure typed to the Telegram bot is saved only when the account
holds one patient record (#1314).

The bot runs here against the real engine: its HTTP calls are handed to the
Flask test client, so the search, the write and the stored row are real.
Synthetic records only.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import urlsplit

import pytest
import requests

os.environ.setdefault('TELEGRAM_BOT_TOKEN', 'test-token-for-bp-patient')
sys.path.insert(0, str(Path(__file__).parent.parent / 'openclaw'))

import bot  # noqa: E402


class _Response:
    def __init__(self, response):
        self.status_code = response.status_code
        self._body = response.get_json(silent=True)

    def raise_for_status(self):
        if self.status_code >= 400:
            raise requests.HTTPError(f'status {self.status_code}')

    def json(self):
        return self._body


@pytest.fixture
def say(client, tenant_id, step_up_token, monkeypatch):
    """Send the bot a sentence; return its replies as one string."""
    def forward(method):
        def call(url, headers=None, json=None, timeout=None):
            parts = urlsplit(url)
            path = parts.path + (f'?{parts.query}' if parts.query else '')
            return _Response(client.open(
                path, method=method, headers=headers, json=json))
        return call

    monkeypatch.setattr(bot, 'TENANT_ID', tenant_id)
    monkeypatch.setattr(bot, 'FHIR_BASE_URL', 'http://engine.test/r6/fhir')
    monkeypatch.setattr(bot, '_get_step_up_token', lambda: step_up_token)
    monkeypatch.setattr(bot.requests, 'get', forward('GET'))
    monkeypatch.setattr(bot.requests, 'post', forward('POST'))
    monkeypatch.setattr(bot, '_persist_turn', lambda *a, **k: None)

    def send(text):
        sent = []

        async def reply(update, body, agent_id, **kwargs):
            sent.append(body)

        monkeypatch.setattr(bot, '_reply', reply)
        update = SimpleNamespace(effective_message=SimpleNamespace(text=text))
        asyncio.run(bot.on_text(update, None))
        return '\n'.join(sent)
    return send


@pytest.fixture
def add_patient(app, tenant_id):
    from models import db
    from r6.models import R6Resource

    def add(patient_id, deleted=False):
        row = R6Resource(
            resource_type='Patient', tenant_id=tenant_id,
            resource_id=patient_id,
            resource_json=json.dumps(
                {'resourceType': 'Patient', 'id': patient_id}))
        row.is_deleted = deleted
        db.session.add(row)
        db.session.commit()
    return add


@pytest.fixture
def readings(app, tenant_id):
    from r6.models import R6Resource

    def subjects():
        return [json.loads(r.resource_json)['subject']['reference']
                for r in R6Resource.query.filter_by(
                    resource_type='Observation', tenant_id=tenant_id)]
    return subjects


@pytest.mark.extension   # stores through r6/smbp
def test_one_patient_gets_the_reading(say, add_patient, readings):
    add_patient('pat-a')
    assert 'Recorded: *150/94*' in say('bp 150/94')
    assert readings() == ['Patient/pat-a']


def test_two_patients_store_nothing_and_the_reply_says_so(
        say, add_patient, readings):
    add_patient('pat-a')
    add_patient('pat-b')
    reply = say('bp 150/94')
    assert readings() == []
    assert 'Not saved: *150/94*' in reply
    assert 'more than one patient record' in reply
    assert 'Recorded' not in reply
    # Retrying cannot help, so the reply must not read as an outage.
    assert 'try again' not in reply.lower()
    assert 'pat-a' not in reply and 'pat-b' not in reply


@pytest.mark.extension   # stores through r6/smbp
def test_a_deleted_second_patient_does_not_block_the_reading(
        say, add_patient, readings):
    add_patient('pat-a')
    add_patient('pat-gone', deleted=True)
    assert 'Recorded' in say('bp 150/94')
    assert readings() == ['Patient/pat-a']


def test_no_patient_stores_nothing(say, readings):
    assert 'not logged' in say('bp 150/94')
    assert readings() == []


def test_two_patients_and_a_red_flag_symptom_still_says_911(
        say, add_patient, readings):
    add_patient('pat-a')
    add_patient('pat-b')
    reply = say('bp 118/76 and I have chest pain')
    assert reply.index('Call 911') < reply.index('Not saved')
    assert readings() == []


def test_an_outage_and_a_red_flag_symptom_still_says_911(say, monkeypatch):
    def down(*args, **kwargs):
        raise requests.ConnectionError('down')
    monkeypatch.setattr(bot.requests, 'get', down)
    reply = say('bp 118/76 and I have chest pain')
    assert reply.index('Call 911') < reply.index('not logged')


def test_an_unsaved_reading_without_a_symptom_does_not_say_911(
        say, add_patient):
    add_patient('pat-a')
    add_patient('pat-b')
    assert '911' not in say('bp 150/94')


def test_a_short_page_with_a_larger_total_is_refused(monkeypatch):
    monkeypatch.setattr(bot, '_fhir_get', lambda path: {
        'total': 2,
        'entry': [{'resource': {'resourceType': 'Patient', 'id': 'pat-a'}}]})
    with pytest.raises(bot.PatientUnclear):
        bot._only_patient_ref()


def test_the_bot_asks_for_two_so_a_missing_total_cannot_hide_the_second(
        monkeypatch):
    rows = [{'resource': {'resourceType': 'Patient', 'id': i}}
            for i in ('pat-a', 'pat-b')]
    monkeypatch.setattr(bot, '_fhir_get', lambda path: {
        'entry': rows[:int(path.rsplit('_count=', 1)[1])]})
    with pytest.raises(bot.PatientUnclear):
        bot._only_patient_ref()


# --- an unsaved reading still says what to do next (#1345) -------------------

@pytest.fixture
def two_patients(add_patient):
    add_patient('pat-a')
    add_patient('pat-b')


@pytest.mark.extension   # classified by r6/smbp
def test_an_unsaved_crisis_reading_gets_the_same_advice_as_a_saved_one(
        say, two_patients, readings):
    reply = say('bp 200/130')
    assert 'Not saved: *200/130*' in reply
    assert bot._BAND_LINES['crisis'] in reply
    assert readings() == []


@pytest.mark.extension
@pytest.mark.parametrize('text,expected', [
    ('150/94', 'Stage 2'), ('134/82', 'Stage 1'), ('118/76', 'target range')])
def test_an_unsaved_reading_says_its_band_and_never_that_it_was_logged(
        say, two_patients, text, expected):
    reply = say(text)
    assert expected in reply
    assert 'logging' not in reply and 'Logged' not in reply


def test_a_symptom_is_never_followed_by_a_reassuring_band(say, two_patients):
    reply = say('bp 118/76 and I have chest pain')
    assert 'Call 911' in reply and 'target range' not in reply


def test_a_failed_classification_is_said_not_guessed(
        say, two_patients, monkeypatch):
    def down(*args):
        raise requests.ConnectionError('down')
    monkeypatch.setattr(bot, '_smbp_triage', down)
    reply = say('bp 200/130')
    assert 'could not check how high' in reply
    assert not any(line in reply for line in bot._BAND_LINES.values())


def test_every_band_has_a_line_for_an_unsaved_reading():
    """An emergency band needs none: it takes a symptom, which is answered
    with 911 before any band."""
    from r6.smbp.triage import classify
    bands = {classify(s, d)['band'] for s in range(60, 260, 5)
             for d in range(30, 160, 5)}
    assert bands == {'at_goal', 'stage1', 'stage2', 'crisis'}
    assert bands <= set(bot._BAND_LINES)
