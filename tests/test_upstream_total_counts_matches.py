"""When an upstream search sends no usable total, ours counts the matches and
not a warning entry. The Telegram bot refused a one-patient account because of
that warning. Synthetic data only.
"""

import os
import sys
from pathlib import Path
from unittest.mock import patch

import httpx
import pytest

from r6 import fhir_proxy

os.environ.setdefault('TELEGRAM_BOT_TOKEN', 'test-token-for-upstream-total')
sys.path.insert(0, str(Path(__file__).parent.parent / 'openclaw'))

import bot  # noqa: E402

UPSTREAM = 'https://upstream.example.org/fhir'
PATIENT = {'resource': {'resourceType': 'Patient', 'id': 'pat-a'},
           'search': {'mode': 'match'}}
SECOND = {'resource': {'resourceType': 'Patient', 'id': 'pat-b'}}
INCLUDED = {'resource': {'resourceType': 'Organization', 'id': 'org-1'},
            'search': {'mode': 'include'}}
WARNING = {'resource': {'resourceType': 'OperationOutcome', 'issue': [
               {'severity': 'warning', 'code': 'informational'}]},
           'search': {'mode': 'outcome'}}


@pytest.fixture
def search(client, tenant_headers, monkeypatch):
    """Search the engine for patients while the upstream answers `fields`."""
    monkeypatch.setenv('FHIR_UPSTREAM_URL', UPSTREAM)
    fhir_proxy.reset_proxy()
    proxy = fhir_proxy.get_proxy()

    def run(**fields):
        body = {'resourceType': 'Bundle', 'type': 'searchset', **fields}
        proxy._client = httpx.Client(
            base_url=UPSTREAM, transport=httpx.MockTransport(
                lambda request: httpx.Response(200, json=body)))
        with patch('r6.routes.get_proxy_for_request', return_value=proxy):
            resp = client.get('/r6/fhir/Patient?_count=2',
                              headers=tenant_headers)
        assert resp.status_code == 200
        return resp.get_json()

    yield run
    fhir_proxy.reset_proxy()


def _bots_patient(monkeypatch, bundle):
    monkeypatch.setattr(bot, '_fhir_get', lambda path: bundle)
    return bot._only_patient_ref()


@pytest.mark.parametrize('fields', [{}, {'total': None}, {'total': '1'}],
                         ids=['absent', 'null', 'text'])
def test_one_patient_and_a_warning_is_one_patient(
        search, monkeypatch, fields):
    bundle = search(entry=[PATIENT, WARNING], **fields)
    assert bundle['total'] == 1
    # The warning itself still reaches the caller.
    assert [e['resource']['resourceType'] for e in bundle['entry']] == [
        'Patient', 'OperationOutcome']
    assert _bots_patient(monkeypatch, bundle) == 'Patient/pat-a'


def test_an_included_record_is_not_a_match(search):
    assert search(entry=[PATIENT, INCLUDED])['total'] == 1


def test_only_a_warning_is_no_match(search):
    assert search(entry=[WARNING])['total'] == 0


@pytest.mark.parametrize('entry,fields', [
    ([PATIENT, SECOND], {}), ([PATIENT, SECOND, WARNING], {}),
    ([PATIENT, WARNING], {'total': 2}), ([PATIENT], {'total': 2})],
    ids=['two', 'two-and-warning', 'warning-on-a-short-page', 'short-page'])
def test_a_second_patient_is_still_refused(
        search, monkeypatch, entry, fields):
    bundle = search(entry=entry, **fields)
    assert bundle['total'] == 2
    with pytest.raises(bot.PatientUnclear):
        _bots_patient(monkeypatch, bundle)
