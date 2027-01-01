"""Inbound email relay — Resend receiving webhook -> forward to the maintainer.

support@ / privacy@ healthclaw.io are MX-routed to Resend; Resend POSTs an
`email.received` (svix-signed) webhook here. We verify the signature, fetch
the received message from the Resend API, and re-send it with the original
sender as Reply-To. Any address on the domain is accepted. Mail goes to
SUPPORT_FORWARD_TO unless SUPPORT_FORWARD_ROUTES sends that address elsewhere.
Both are settings, not code: this repository is public.

Fail-closed: RESEND_INBOUND_WEBHOOK_SECRET or SUPPORT_FORWARD_TO unset -> 503;
bad signature -> 403.
No PHI concerns beyond ordinary support mail; message bodies are relayed, not
stored, and nothing is logged beyond ids/status.
"""

import base64
import hashlib
import hmac
import json
import logging
import os

import re

import requests
from flask import Blueprint, request

from r6 import constant_time

logger = logging.getLogger(__name__)

email_blueprint = Blueprint("email_inbound", __name__)

RESEND_API = "https://api.resend.com"
_SIG_TOLERANCE_SECONDS = 5 * 60

# Resend webhooks are account-wide: this endpoint also receives events for
# mail sent to other domains on the same Resend account. Forward only mail
# addressed to healthclaw.io. Matches "x@healthclaw.io" and "Name <x@healthclaw.io>".
# The group is the name before the @.
_OWN_ADDRESS = re.compile(r"([^\s<>@]+)@healthclaw\.io>?$", re.IGNORECASE)
# One whole address, and nothing else.
_ONE_ADDRESS = re.compile(r"[^@\s;,<>]+@[^@\s;,<>]+\.[^@\s;,<>]+")


def _own_recipients(data: dict) -> list:
    """Recipients on our domain, from `to` and `received_for` (either may be absent)."""
    found = []
    for field in ("to", "received_for"):
        value = data.get(field) or []
        if isinstance(value, str):
            value = [value]
        for addr in value:
            if isinstance(addr, str) and _OWN_ADDRESS.search(addr.strip()) and addr not in found:
                found.append(addr)
    return found


def _forward_routes() -> dict:
    """Per-address destinations from SUPPORT_FORWARD_ROUTES.

    Format: "name=inbox@example.com,other=inbox@example.com", where name is the
    part before @healthclaw.io. Repeat a name to send its mail to several
    inboxes. Malformed entries are skipped, so that mail still reaches the
    default inbox.
    """
    routes = {}
    for entry in os.environ.get("SUPPORT_FORWARD_ROUTES", "").split(","):
        name, _, dest = entry.partition("=")
        name, dest = name.strip().lower(), dest.strip()
        if name and _ONE_ADDRESS.fullmatch(dest):
            routes.setdefault(name, []).append(dest)
        elif entry.strip():
            logger.warning("SUPPORT_FORWARD_ROUTES: skipped a malformed entry")
    return routes


def _destinations(own: list, default: str) -> list:
    """Inboxes for our recipients, in order and without duplicates."""
    routes = _forward_routes()
    found = []
    for addr in own:
        # Not parseaddr: it reads "Smith, Ann <ann@...>" as the name "Smith".
        name = _OWN_ADDRESS.search(addr.strip())[1].lower()
        for dest in routes.get(name, [default]):
            if dest not in found:
                found.append(dest)
    return found


def _verify_svix(secret: str, headers, payload: bytes) -> bool:
    """Verify a svix-style webhook signature (v1, HMAC-SHA256)."""
    msg_id = headers.get("svix-id", "")
    timestamp = headers.get("svix-timestamp", "")
    signatures = headers.get("svix-signature", "")
    if not (msg_id and timestamp and signatures):
        return False
    try:
        import time
        if abs(time.time() - int(timestamp)) > _SIG_TOLERANCE_SECONDS:
            return False
        key = base64.b64decode(secret.split("_", 1)[1] if secret.startswith("whsec_") else secret)
    except Exception:
        return False
    signed = f"{msg_id}.{timestamp}.{payload.decode()}".encode()
    expected = base64.b64encode(hmac.new(key, signed, hashlib.sha256).digest()).decode()
    for part in signatures.split(" "):
        if "," in part and constant_time.equal(part.split(",", 1)[1], expected):
            return True
    return False


@email_blueprint.route("/email/inbound", methods=["POST"])
def inbound_email():
    secret = os.environ.get("RESEND_INBOUND_WEBHOOK_SECRET")
    forward_to = os.environ.get("SUPPORT_FORWARD_TO", "").strip()
    if not secret or not forward_to:
        return {"error": "inbound relay not configured"}, 503

    payload = request.get_data()
    if not _verify_svix(secret, request.headers, payload):
        logger.warning("inbound email webhook: signature rejected")
        return {"error": "invalid signature"}, 403

    event = json.loads(payload)
    if event.get("type") != "email.received":
        return {"status": "ignored"}, 200

    data = event.get("data", {})
    own = _own_recipients(data)
    if not own:
        # Another domain's mail on the shared Resend account: not ours to
        # forward. 200 so Resend does not retry.
        return {"status": "ignored", "reason": "other domain"}, 200

    email_id = data.get("email_id") or data.get("id")
    api_key = os.environ.get("RESEND_API_KEY", "")
    auth = {"Authorization": f"Bearer {api_key}"}

    # Pull the full message (webhook payload carries metadata only). Received
    # mail lives under /emails/receiving/{id}; /emails/{id} is the *sent*-mail
    # endpoint and has no body for an inbound message.
    body_text, body_html = "", None
    sender = data.get("from", "unknown")
    subject = data.get("subject", "(no subject)")
    if email_id:
        try:
            resp = requests.get(
                f"{RESEND_API}/emails/receiving/{email_id}", headers=auth, timeout=15
            )
            fetch_status = resp.status_code
        except requests.RequestException:
            fetch_status = None
        if fetch_status == 200:
            msg = resp.json()
            sender = msg.get("from") or sender
            subject = msg.get("subject") or subject
            body_text = msg.get("text") or ""
            body_html = msg.get("html")
        else:
            # Still forward, but say so: a silent empty body looks like an
            # empty message. The id lets the owner find it in Resend.
            logger.warning("inbound email %s: body fetch failed: %s", email_id, fetch_status)
            body_text = (
                "[The message body could not be retrieved from Resend. "
                f"Resend email id: {email_id}]"
            )

    to_addr = own[0]
    fwd = {
        "from": "HealthClaw Support <support@healthclaw.io>",
        "to": _destinations(own, forward_to),
        "reply_to": sender,
        "subject": f"[{to_addr}] {subject}",
        "text": f"From: {sender}\nTo: {to_addr}\n\n{body_text}",
    }
    if body_html:
        fwd["html"] = body_html
    resp = requests.post(f"{RESEND_API}/emails", headers=auth, json=fwd, timeout=15)
    logger.info("inbound email %s forwarded: %s", email_id, resp.status_code)
    return {"status": "forwarded", "code": resp.status_code}, 200
