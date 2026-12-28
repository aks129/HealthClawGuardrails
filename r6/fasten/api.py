"""Server-side Fasten Connect API client (Basic auth; keys never in browser).

Two calls. `fetch_connection_status` asks whether Fasten holds a live
authorization for a connection. `trigger_ehi_export` requests the export:
Fasten does NOT export records automatically after a connection — POST /v1/bridge/fhir/ehi-export must be
called with the org_connection_id (idempotent: repeat calls return the
existing task). Results arrive asynchronously via the ehi_export_success
webhook. Discovered live 2026-07-08 when a verified connection produced no
export for 24 hours.
"""

import logging
import os
from urllib.parse import quote

import requests

logger = logging.getLogger(__name__)

_FASTEN_API_BASE = os.environ.get(
    'FASTEN_API_BASE', 'https://api.connect.fastenhealth.com/v1').rstrip('/')


def trigger_ehi_export(org_connection_id: str):
    """Idempotently request a bulk records export for a connection.

    Returns {task_id, status} on success, None when keys are missing or the
    call fails (callers treat this as non-fatal: the export can be triggered
    again — idempotent — and the webhook path is unaffected).
    """
    public = os.environ.get('FASTEN_PUBLIC_KEY', '').strip()
    private = os.environ.get('FASTEN_PRIVATE_KEY', '').strip()
    if not public or not private:
        logger.warning('FASTEN_PUBLIC_KEY/FASTEN_PRIVATE_KEY not set — '
                       'cannot trigger EHI export (records will not arrive '
                       'until an export is requested)')
        return None
    try:
        resp = requests.post(
            f'{_FASTEN_API_BASE}/bridge/fhir/ehi-export',
            auth=(public, private),
            json={'org_connection_id': org_connection_id},
            timeout=15,
        )
    except requests.RequestException as exc:
        logger.error('EHI export trigger failed: %s', type(exc).__name__)
        return None
    if resp.status_code not in (200, 201):
        logger.error('EHI export trigger: http %s', resp.status_code)
        return None
    data = (resp.json() or {}).get('data') or {}
    logger.info('EHI export triggered: task=%s status=%s',
                data.get('task_id'), data.get('status'))
    return {'task_id': data.get('task_id'), 'status': data.get('status')}


def fetch_connection_status(org_connection_id: str):
    """What Fasten says this connection's status is now, or None.

    Documented values: authorized, revoked, refreshing
    (https://docs.connect.fastenhealth.com/api-reference/organization_connection/get,
    read 2026-12-26). None means no usable answer: missing keys, a failed
    call, or an answer about another connection. Callers must treat None as
    "not authorized".
    """
    public = os.environ.get('FASTEN_PUBLIC_KEY', '').strip()
    private = os.environ.get('FASTEN_PRIVATE_KEY', '').strip()
    if not public or not private:
        logger.warning('FASTEN_PUBLIC_KEY/FASTEN_PRIVATE_KEY not set — '
                       'cannot check a connection with Fasten')
        return None
    try:
        resp = requests.get(
            f'{_FASTEN_API_BASE}/bridge/org_connection/'
            f'{quote(org_connection_id, safe="")}',
            auth=(public, private),
            timeout=15,
        )
        if resp.status_code != 200:
            logger.error('Fasten connection status: http %s',
                         resp.status_code)
            return None
        data = resp.json()['data']
        if data['org_connection_id'] != org_connection_id:
            logger.error('Fasten connection status: answer names another '
                         'connection')
            return None
        return data['status']
    except (requests.RequestException, ValueError, KeyError, TypeError) as exc:
        logger.error('Fasten connection status failed: %s',
                     type(exc).__name__)
        return None
