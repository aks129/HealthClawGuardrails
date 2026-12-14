"""HealthClaw HTTP client — CareAgents' ONLY data path.

Every read is redacted and audited by the guardrail layer before it reaches
this process; every action goes through propose → commit → human review →
out-of-band confirm. This client adds no policy — it carries credentials the
browser never sees (the mint secret and tenant-bound step-up tokens).
"""

from __future__ import annotations

import hashlib
import hmac
import json
import re
import secrets
import time
from contextlib import contextmanager
from contextvars import ContextVar
from urllib.parse import quote

import logging

import requests

from careagents import tracing

logger = logging.getLogger(__name__)

#: A resource id: the FHIR charset, up to 128 characters, as the engine's
#: subject matcher reads it (r6/caregaps/routes.py). Live Epic Patient ids
#: reach 109 (#878), past FHIR's nominal 64. A Patient id from an upstream
#: feed is checked against it, in full, before it goes into a query string.
_FHIR_ID = re.compile(r"[A-Za-z0-9\-.]{1,128}")

#: How long a tenant's resolved `Patient/<id>` is reused (#867).
PATIENT_SUBJECT_TTL_SECONDS = 300.0

#: Which account a tenant-scoped call is made for (one assistant per person
#: spec, section 6.2). Set around a signed-in request and around a worker's
#: turn, and read only to label the engine's audit trail. Per thread and
#: always reset, so one request's account never labels the next one's call.
_ACTOR: ContextVar[str | None] = ContextVar("careagents_actor", default=None)

#: An account id as CareAgents mints it (`acct_<hex>`), the only thing that
#: becomes part of the header. Inside the engine's own id charset.
_ACCOUNT_ID = re.compile(r"acct_[A-Za-z0-9]{1,64}")


@contextmanager
def acting_for(account_id: str | None):
    """Label the tenant-scoped engine calls made inside this block with
    the account that asked for them."""
    token = _ACTOR.set(account_id)
    try:
        yield
    finally:
        _ACTOR.reset(token)


def act_as(account_id: str | None) -> None:
    """Name the acting account part-way through an `acting_for` block, once
    it is known (the worker learns it from the run). The block's exit
    still restores what was there before it."""
    _ACTOR.set(account_id)


def agent_header() -> str:
    """The `X-Agent-Id` for a tenant-scoped call: `careagents:<account id>`
    when an account is acting, else `careagents`. An opaque pointer, no
    PHI; the engine stores it as the audit row's agent id."""
    actor = _ACTOR.get()
    if isinstance(actor, str) and _ACCOUNT_ID.fullmatch(actor):
        return f"careagents:{actor}"
    return "careagents"


class HealthClawError(RuntimeError):
    def __init__(self, message: str, status: int = 0, code: str = "",
                 correlation_id: str = ""):
        super().__init__(message)
        self.status = status
        # Stable error code from the engine (e.g. `too_many_entries`,
        # `not_a_bundle`, `payload_too_large`). Preserved through the
        # CareAgents layer so the UI can render an actionable message
        # rather than collapsing everything into "sync failed" (#227).
        self.code = code
        # Server-side correlation id for engine failures (e.g. `commit_failed`,
        # per-entry `ingest_error`). PHI-safe: it is an opaque handle a user
        # can quote to support without exposing exception text.
        self.correlation_id = correlation_id


class HealthClawUnconfirmed(HealthClawError):
    """The request went out and the engine never answered.

    Not the same as a refusal (#220). A refusal is an observed response saying
    no; this is silence, and the engine may have done the thing. Any caller
    that only knows about HealthClawError still catches it and degrades to
    "failed" — which is why callers that can act on the difference must catch
    this FIRST.

    Silence is not only an absent response. A gateway 502/503/504 is a
    response, and a 200 carrying an interstitial is a response, but neither is
    the ENGINE's answer (#416).
    """


class HealthClawClient:
    def __init__(self, base: str, mint_secret: str, timeout: float = 25.0,
                 public_base: str | None = None):
        self.base = base.rstrip("/")
        # #539: `base` is the server-to-server address — in production the
        # internal Railway hostname, on purpose (2026-08-06 fair-use block).
        # A URL a person's browser will open must use the public hostname
        # instead, so the two browser-facing builders read this.
        self.public_base = (public_base or base).rstrip("/")
        self.fhir = f"{self.base}/r6/fhir"
        self.actions = f"{self.base}/r6/actions"
        self.mint_secret = mint_secret
        self.timeout = timeout
        self.http = requests.Session()
        # token cache: tenant -> (token, fetched_at). Step-up TTL is 5 min on
        # the layer; refresh comfortably before expiry.
        self._tokens: dict[str, tuple[str, float]] = {}
        self._token_ttl = 240.0
        # patient-subject cache: tenant -> (subject, expires_at), monotonic.
        # A pointer, not PHI; held in memory only, never in a table.
        self._subjects: dict[str, tuple[str, float]] = {}

    # --- transport ------------------------------------------------------------
    #
    # The one place a HealthClaw call becomes either a value or a
    # HealthClawError. `agent_worker_health` has always done both halves;
    # #403 applies the same shape to the rest of the seam, because a caller
    # must be able to tell "we looked and there is nothing" from "we could
    # not look". Anything else escaping this module is caught by no CareAgents
    # caller and reaches Flask as an unhandled 500 — the defect #267 fixed for
    # `ingest_bundle` alone rather than for the boundary.

    def _send(self, method: str, url: str, *, what: str,
              error: type[HealthClawError] = HealthClawError,
              timeout=None, **kwargs):
        """Issue one request; a transport failure becomes `error`.

        Dispatches to `Session.get`/`Session.post` rather than
        `Session.request` so the call surface is exactly what every method
        here used before, and the relay doubles the cross-layer tests
        substitute for a Session keep working. Resolved lazily for the same
        reason: some of those doubles define only the verb they relay.

        `timeout` bounds a single call instead of inheriting the
        client-wide one. It exists for callers that have a budget of their
        own: a probe answering inside a platform's health-check window cannot
        wait the 25s a chat turn is allowed to (#219). `None` inherits.

        `error` exists for one caller and one reason (#220). Losing the answer
        to a *retryable* call means it did not happen, which is an ordinary
        HealthClawError. Losing the answer to a call that can EXECUTE a
        clinical action means we do not know whether it happened, which is
        HealthClawUnconfirmed. Collapsing the two tells a person nothing was
        confirmed when it may already have run, and they confirm twice.
        """
        send = self.http.get if method == "GET" else self.http.post
        headers = kwargs.get("headers")
        trace = tracing.current_traceparent()
        if trace and headers is not None and "traceparent" not in headers:
            # So HealthClaw can record the trace id on the AuditEvents this
            # call causes. Absent without OpenTelemetry.
            kwargs["headers"] = {**headers, "traceparent": trace}
        try:
            return send(url, timeout=timeout or self.timeout, **kwargs)
        except requests.RequestException as exc:
            raise error(f"{what} failed", 0) from exc

    @staticmethod
    def _json_object(r, what: str) -> dict:
        """Decode a success body the caller will treat as a JSON object.

        A 200 carrying a proxy's HTML interstitial, or valid JSON of the
        wrong type, is a failed call and not data. Returning it moves the
        failure into whatever consumes it — an AttributeError in caller code,
        one layer away from the boundary that accepted it.
        """
        try:
            body = r.json()
        except ValueError as exc:
            raise HealthClawError(f"{what} returned invalid data",
                                  r.status_code) from exc
        if not isinstance(body, dict):
            raise HealthClawError(f"{what} returned invalid data",
                                  r.status_code)
        return body

    @staticmethod
    def _upstream_answered(status: int) -> bool:
        """Whether `status` is the ENGINE's own decision about the request.

        A 4xx other than 408/429 is an answer: either the engine declined, or
        an edge rejected the request before delivering it. Nothing ran either
        way, so a caller may say so.

        This asks "did it run?", which is the write path's question. A read
        path asks a different one and must use `_answered_about_data`: a 401
        settles whether an action executed (it did not) but says nothing about
        whether a patient has a brief.

        Everything else — 5xx, 408, 429 — is a gateway speaking on the
        upstream's behalf, quite possibly after the request was already
        delivered and executed. It is silence with a status code on it. For a
        call with no side effect that distinction does not matter; for one
        that can execute a clinical action it is the whole of #416.
        """
        return 400 <= status < 500 and status not in (408, 429)

    @staticmethod
    def _answered_about_data(status: int) -> bool:
        """Whether `status` is the engine answering about the RESOURCE.

        401 and 403 are the engine answering about our credential. Every read
        caller turns "answered" into a statement about the patient — an empty
        conversation, an absent brief, "this form is no longer awaiting
        review" — so classifying a rejected token as an answer reintroduces
        the exact collapses #416, #424 and #430 removed, through the one
        predicate they share. Web and worker drifting onto different
        credentials is a documented failure mode here, so a stale token is
        reachable rather than theoretical.

        A 404 stays an answer: the engine looked and there is no such thing.
        """
        return (HealthClawClient._upstream_answered(status)
                and status not in (401, 403))

    # --- tenant lifecycle ---------------------------------------------------

    @staticmethod
    def new_tenant_id() -> str:
        return f"ca-{secrets.token_hex(5)}"

    def mint_token(self, tenant: str) -> str:
        cached = self._tokens.get(tenant)
        if cached and (time.time() - cached[1]) < self._token_ttl:
            return cached[0]
        r = self._send(
            "POST", f"{self.fhir}/internal/step-up-token",
            json={"tenant_id": tenant},
            headers={"X-Tenant-Id": tenant,
                     "X-Internal-Secret": self.mint_secret},
            what="token mint")
        token = (self._json_object(r, "token mint").get("token")
                 if r.ok else None)
        if not token:
            raise HealthClawError(
                f"token mint failed ({r.status_code})", r.status_code)
        self._tokens[tenant] = (token, time.time())
        return token

    def seed(self, tenant: str, bundle: dict | None = None) -> int:
        """Seed the built-in sample, or `bundle` when given (the check-in
        test patient, careagents/checkin_wallet.py)."""
        body = {"tenant_id": tenant}
        if bundle is not None:
            body["bundle"] = bundle
        r = self._send(
            "POST", f"{self.fhir}/internal/seed",
            json=body,
            headers={"X-Tenant-Id": tenant,
                     "X-Internal-Secret": self.mint_secret},
            what="seed")
        if not r.ok:
            raise HealthClawError(f"seed failed ({r.status_code})",
                                  r.status_code)
        return int(self._json_object(r, "seed").get("count") or 0)

    def ingest_bundle(self, tenant: str, bundle: dict) -> dict:
        """Push a FHIR Bundle into a tenant via the engine's internal ingest.

        Used by the `direct` (upload) tile (#227). The engine is the source of
        truth for size/entry caps and per-entry validity — a failed engine
        pre-flight (413/415/400) is raised as HealthClawError carrying the
        engine's stable `error` code (e.g. `too_many_entries`, `not_a_bundle`),
        so the CareAgents layer can render an actionable message rather than
        collapsing everything to "sync failed". On 200, returns the engine's
        per-entry summary as-is.

        Contract: the engine derives tenant SOLELY from the `X-Tenant-Id`
        header. The JSON body carries ONLY `{"bundle": ...}` — sending a
        `tenant_id` in the body is rejected engine-side as a legacy selector.
        """
        # `application/json` — this is the CareAgents→engine internal
        # envelope call, NOT a raw FHIR Bundle post. `application/fhir+json`
        # would mis-label the envelope; the patient-facing route above
        # accepts fhir+json for the raw Bundle from the browser.
        r = self._send(
            "POST", f"{self.fhir}/internal/ingest-bundle",
            json={"bundle": bundle},
            headers={"X-Tenant-Id": tenant,
                     "X-Internal-Secret": self.mint_secret,
                     "Content-Type": "application/json"},
            what="ingest")
        if r.status_code != 200:
            # On the error path an unparseable body is expected — an edge or
            # proxy may answer instead of the engine — so fall back to a
            # synthetic code rather than losing the status.
            try:
                body = r.json()
            except ValueError:
                body = None
            if not isinstance(body, dict):
                body = None
            code = (body or {}).get("error") or f"http_{r.status_code}"
            msg = (body or {}).get("message") \
                or f"ingest failed ({code})"
            correlation = (body or {}).get("correlation_id") or ""
            raise HealthClawError(msg, r.status_code, code=code,
                                  correlation_id=correlation)
        # A 200 that will not decode is not "ingested nothing". It used to
        # become `{}`, which careagents/app.py reports to the upload tile as
        # a completed upload of zero records while the file never landed
        # (#403).
        return self._json_object(r, "ingest")

    def _headers(self, tenant: str) -> dict:
        return {"X-Tenant-Id": tenant,
                "X-Step-Up-Token": self.mint_token(tenant),
                "X-Agent-Id": agent_header()}

    def _internal_headers(self) -> dict:
        return {"X-Internal-Secret": self.mint_secret,
                "X-Agent-Id": "careagents-worker"}

    # --- consent handoff (spec §13.3, §13.4) ---------------------------------

    def consent_request(self, request_id: str) -> dict | None:
        """Who is asking, and for what: the parked authorization request.
        None when HealthClaw no longer holds it (expired or already decided)."""
        r = self._send("GET", f"{self.fhir}/oauth/consent/{request_id}",
                       headers=self._internal_headers(), what="consent request")
        if r.status_code == 404:
            return None
        if r.status_code != 200:
            raise HealthClawError(
                f"consent request failed ({r.status_code})", r.status_code)
        return self._json_object(r, "consent request")

    def discard_consent_request(self, request_id: str) -> bool:
        """Spend a parked request with no redirect (#846): the person said no
        to an address we do not recognize. 404 is already-gone, which is the
        state we wanted. Anything else raises."""
        r = self._send("POST", f"{self.fhir}/oauth/consent/{request_id}/discard",
                       headers=self._internal_headers(), what="consent discard")
        if r.status_code in (204, 404):
            return True
        raise HealthClawError(
            f"consent discard failed ({r.status_code})", r.status_code)

    def revoke_consent(self, consent_id: str) -> bool:
        """Take a consent back at HealthClaw: every token under it dies.
        404 is already-gone, which is the state we wanted. Anything else
        raises, and the caller must not claim the revocation happened."""
        r = self._send("POST", f"{self.fhir}/oauth/consent/{consent_id}/revoke",
                       headers=self._internal_headers(), what="consent revoke")
        if r.status_code in (200, 404):
            return True
        raise HealthClawError(
            f"consent revoke failed ({r.status_code})", r.status_code)

    # --- reads (redacted + audited by the layer) -----------------------------

    def search(self, tenant: str, resource_type: str,
               params: dict | None = None) -> dict:
        r = self._send("GET", f"{self.fhir}/{resource_type}",
                       params=params or {}, headers=self._headers(tenant),
                       what=f"search {resource_type}")
        if r.status_code != 200:
            raise HealthClawError(
                f"search {resource_type} failed ({r.status_code})",
                r.status_code)
        return self._json_object(r, f"search {resource_type}")

    def read(self, tenant: str, resource_type: str, resource_id: str) -> dict:
        """Read one resource by id, through the same redact+audit gate as
        search. Exists for reference-chasing (MedicationRequest → Medication);
        every call is a separately audited access, which is the point."""
        r = self._send("GET", f"{self.fhir}/{resource_type}/{resource_id}",
                       headers=self._headers(tenant),
                       what=f"read {resource_type}")
        if r.status_code != 200:
            raise HealthClawError(
                f"read {resource_type} failed ({r.status_code})",
                r.status_code)
        return self._json_object(r, f"read {resource_type}")

    # --- SMART Health Check-in export (FHI-53, r6/checkin.py) ---------------

    def mint_checkin_token(self, tenant: str, resource_types: list) -> str:
        """A token for one check-in export of exactly these types.

        The engine fixes the rest: read scope, audience `checkin-export`,
        `op` from the type set, 120 seconds, single use. Never cached, and
        kept apart from `mint_token`'s cache: each export spends its own,
        and the cached general token is refused by the checkin profile.
        It goes from here to the engine and nowhere else."""
        r = self._send(
            "POST", f"{self.fhir}/internal/step-up-token",
            json={"tenant_id": tenant, "purpose": "checkin",
                  "resource_types": list(resource_types)},
            headers={"X-Tenant-Id": tenant,
                     "X-Internal-Secret": self.mint_secret},
            what="checkin token mint")
        token = (self._json_object(r, "checkin token mint").get("token")
                 if r.ok else None)
        if not isinstance(token, str) or not token:
            raise HealthClawError(
                f"checkin token mint failed ({r.status_code})", r.status_code)
        return token

    def checkin_export(self, tenant: str, resource_types: list) -> bytes:
        """$share-bundle profile=checkin for the tenant's one Patient.

        The patient id is resolved here, from the tenant, never taken from
        the browser; a tenant without exactly one Patient raises with code
        `no_patient`. Looked up fresh rather than from `_patient_subject`'s
        cache, which also turns a failed lookup into "no subject". A token is
        minted for this call alone. Returns the engine's Bundle bytes as
        sent, for the relay to pass through; an error never carries the
        engine's body, only its status and a fixed code."""
        subject = self._find_patient_subject(tenant)
        if not subject:
            raise HealthClawError("checkin export has no single patient",
                                  0, code="no_patient")
        token = self.mint_checkin_token(tenant, resource_types)
        r = self._send(
            "POST", f"{self.fhir}/$share-bundle",
            json={"profile": "checkin",
                  "resource_types": list(resource_types),
                  "patient_id": subject.split("/", 1)[1]},
            headers={"X-Tenant-Id": tenant, "X-Step-Up-Token": token,
                     "X-Agent-Id": agent_header()},
            what="checkin export")
        if r.status_code == 413:
            raise HealthClawError("checkin export too large", 413,
                                  code="checkin_too_large")
        if r.status_code != 200:
            raise HealthClawError(
                f"checkin export failed ({r.status_code})", r.status_code)
        if self._json_object(r, "checkin export").get(
                "resourceType") != "Bundle":
            raise HealthClawError("checkin export returned invalid data",
                                  r.status_code)
        return r.content

    # --- SMART Health Link for a pharmacy (r6/ktc.py, deliver=link) -------

    def mint_ktc_token(self, tenant: str, resource_types: list) -> str:
        """A token for one ktc export of exactly these types (Patient among
        them). Read scope, audience `ktc-export`, 120 seconds, single use;
        never cached, and it goes from here to the engine and nowhere
        else."""
        r = self._send(
            "POST", f"{self.fhir}/internal/step-up-token",
            json={"tenant_id": tenant, "purpose": "ktc",
                  "resource_types": list(resource_types)},
            headers={"X-Tenant-Id": tenant,
                     "X-Internal-Secret": self.mint_secret},
            what="ktc token mint")
        token = (self._json_object(r, "ktc token mint").get("token")
                 if r.ok else None)
        if not isinstance(token, str) or not token:
            raise HealthClawError(
                f"ktc token mint failed ({r.status_code})", r.status_code)
        return token

    #: Engine refusals a caller can act on, by status: a fixed code each.
    _KTC_LINK_CODES = {403: "not_test_data", 404: "disabled",
                       413: "too_large", 422: "no_patient",
                       503: "link_unavailable"}

    def ktc_share_link(self, tenant: str, resource_types: list) -> dict:
        """$share-bundle profile=ktc, deliver=link, for the tenant's one
        Patient: the engine encrypts and stores the bundle and answers
        {link_id, shlink, exp}. Only that comes back; the records stay in
        the engine. The shlink carries the key: the caller hands it to the
        receiver and keeps it out of every log, row and text.

        An error carries the status and a fixed code, never the engine's
        body."""
        subject = self._find_patient_subject(tenant)
        if not subject:
            raise HealthClawError("ktc link has no single patient", 0,
                                  code="no_patient")
        token = self.mint_ktc_token(tenant, resource_types)
        r = self._send(
            "POST", f"{self.fhir}/$share-bundle",
            json={"profile": "ktc", "deliver": "link",
                  "resource_types": list(resource_types),
                  "patient_id": subject.split("/", 1)[1]},
            headers={"X-Tenant-Id": tenant, "X-Step-Up-Token": token,
                     "X-Agent-Id": agent_header()},
            what="ktc link")
        if r.status_code != 200:
            raise HealthClawError(
                f"ktc link failed ({r.status_code})", r.status_code,
                code=self._KTC_LINK_CODES.get(r.status_code, ""))
        body = self._json_object(r, "ktc link")
        shlink, exp = body.get("shlink"), body.get("exp")
        if (not isinstance(shlink, str) or not shlink.startswith("shlink:/")
                or not isinstance(exp, int)):
            raise HealthClawError("ktc link returned invalid data",
                                  r.status_code)
        return {"shlink": shlink, "exp": exp}

    def _patient_subject(self, tenant: str) -> str | None:
        """`Patient/<id>` for the tenant's one Patient, else None.

        CareAgents stores no patient id: a connection holds a tenant and
        nothing inside it. The id lives in the tenant — `demo-patient-rivera`
        for the sample records (r6/seed.py), the upstream Patient's own id
        for Fasten. So the tenant is asked, and only one answer counts.

        Two rows are enough to know the match is not unique, and with no
        Patient or more than one there is no subject: one person's trend
        must not be computed over two people's results (#865). The id comes
        from a feed, so it must have the FHIR id shape before it goes into a
        query string. The search is redacted and audited like any other read;
        only the id is kept.

        Kept in memory per tenant for PATIENT_SUBJECT_TTL_SECONDS, so a chat
        turn that reads labs twice searches once. Only a found subject is
        kept: a tenant whose records are still arriving must get its subject
        as soon as its Patient lands, not minutes later.
        """
        now = time.monotonic()
        hit = self._subjects.get(tenant)
        if hit and hit[1] > now:
            return hit[0]
        try:
            subject = self._find_patient_subject(tenant)
        except HealthClawError as exc:
            # The search is an addition to a read that worked without it.
            # Losing it costs the trend, never the labs (#878 QA): post with
            # no subject, as before #867, and try again next time.
            logger.warning("patient lookup failed for labs (%s); "
                           "interpreting without a subject", exc.status)
            subject = None
        if subject:
            if len(self._subjects) >= 4096:
                self._subjects = {t: v for t, v in self._subjects.items()
                                  if v[1] > now}
            self._subjects[tenant] = (subject, now + PATIENT_SUBJECT_TTL_SECONDS)
        else:
            self._subjects.pop(tenant, None)
        return subject

    def _find_patient_subject(self, tenant: str) -> str | None:
        bundle = self.search(tenant, "Patient", {"_count": "2"})
        entries = bundle.get("entry")
        if not isinstance(entries, list) or len(entries) != 1:
            return None
        res = entries[0].get("resource") if isinstance(entries[0], dict) \
            else None
        if not isinstance(res, dict) or res.get("resourceType") != "Patient":
            return None
        pid = res.get("id")
        if not isinstance(pid, str) or not _FHIR_ID.fullmatch(pid) \
                or pid in (".", ".."):
            return None
        return f"Patient/{pid}"

    def interpret_labs(self, tenant: str) -> dict:
        """POST $interpret; returns {'summary','consumer','disclaimer'}.

        With the tenant's one Patient as `subject` when there is exactly one
        (`_patient_subject`), which is what lets the engine run its trend
        checks (#867). Every caller goes through here — the chat's get_labs,
        the timeline tool and the chart endpoint — so they read the same set
        of results and cannot disagree about a value.
        """
        subject = self._patient_subject(tenant)
        url = f"{self.fhir}/Observation/$interpret"
        if subject:
            url += "?subject=" + quote(subject, safe="/")
        r = self._send("POST", url, json={},
                       headers=self._headers(tenant), what="$interpret")
        if r.status_code != 200:
            raise HealthClawError(f"$interpret failed ({r.status_code})",
                                  r.status_code)
        # `bundle` carries the ANNOTATED Observations — each already redacted,
        # audited and flagged by the engine. The timeline card builds its
        # series from these rather than issuing a second, differently-shaped
        # read, so the chart and the agent's prose can never disagree about a
        # value or a flag.
        out = {"summary": {}, "consumer": {}, "disclaimer": "", "bundle": {}}
        for p in self._json_object(r, "$interpret").get("parameter") or []:
            if p.get("name") == "summary":
                out["summary"] = json.loads(p.get("valueString") or "{}")
            elif p.get("name") == "consumerSummary":
                out["consumer"] = json.loads(p.get("valueString") or "{}")
            elif p.get("name") == "disclaimer":
                out["disclaimer"] = p.get("valueString") or ""
            elif p.get("name") == "return":
                out["bundle"] = p.get("resource") or {}
        return out

    def care_gaps(self, tenant: str) -> dict:
        r = self._send("GET", f"{self.fhir}/Patient/$care-gaps",
                       headers=self._headers(tenant), what="$care-gaps")
        if r.status_code != 200:
            raise HealthClawError(f"$care-gaps failed ({r.status_code})",
                                  r.status_code)
        out = {"summary": {}, "consumer": {}}
        for p in self._json_object(r, "$care-gaps").get("parameter") or []:
            if p.get("name") == "summary":
                out["summary"] = json.loads(p.get("valueString") or "{}")
            elif p.get("name") == "consumerSummary":
                out["consumer"] = json.loads(p.get("valueString") or "{}")
        return out

    # --- forms rail (propose → commit; review/confirm handled via app) -------

    def start_form_action(self, tenant: str) -> str:
        h = self._headers(tenant)
        r = self._send("POST", f"{self.actions}/propose", json={
            "kind": "form-fill",
            "payload": {"to": "Intake portal",
                        "questionnaire": "healthclaw-intake",
                        "body": "new patient intake"}},
            headers=h, what="propose")
        aid = self._json_object(r, "propose").get("id") if r.ok else None
        if not aid:
            raise HealthClawError(f"propose failed ({r.status_code})",
                                  r.status_code)
        r = self._send("POST", f"{self.actions}/{aid}/commit", headers=h,
                       what="commit")
        if r.status_code != 202:
            raise HealthClawError(f"commit failed ({r.status_code})",
                                  r.status_code)
        return aid

    def propose_sms(self, tenant: str, phone: str, body: str) -> str:
        """Stage a text to the person's own phone (careagents/text_self.py)
        and submit it for approval, as start_form_action does. Every field
        is the caller's, never the model's; `to` is the fixed label, so the
        number stays out of the engine's audit details."""
        from careagents.text_self import RECIPIENT_LABEL
        h = self._headers(tenant)
        r = self._send("POST", f"{self.actions}/propose", json={
            "kind": "sms",
            "payload": {"to": RECIPIENT_LABEL, "phone": phone,
                        "body": body}},
            headers=h, what="propose")
        aid = self._json_object(r, "propose").get("id") if r.ok else None
        if not aid:
            raise HealthClawError(f"propose failed ({r.status_code})",
                                  r.status_code)
        r = self._send("POST", f"{self.actions}/{aid}/commit", headers=h,
                       what="commit")
        if r.status_code != 202:
            raise HealthClawError(f"commit failed ({r.status_code})",
                                  r.status_code)
        return aid

    def pending_actions(self, tenant: str) -> list[dict]:
        """The tenant's proposals awaiting a person's answer (#215) — PHI-safe
        summaries from the engine's own list. Raises on any non-200: an
        outage must never read as an empty inbox."""
        r = self._send("GET", self.actions, headers=self._headers(tenant),
                       params={"status": "awaiting_confirmation"},
                       what="pending actions")
        if r.status_code != 200:
            raise HealthClawError(f"pending actions failed ({r.status_code})",
                                  r.status_code)
        body = self._json_object(r, "pending actions")
        items = body.get("actions")
        return [a for a in items if isinstance(a, dict)] if isinstance(items, list) else []

    def recent_actions(self, tenant: str) -> list[dict]:
        """Requests that moved past approval this week (#847): done, failed,
        or still running. Same summaries as `pending_actions`, and the same
        rule: raises on any non-200, never an empty list for an outage."""
        r = self._send("GET", self.actions, headers=self._headers(tenant),
                       params={"status": "recent"}, what="recent actions")
        if r.status_code != 200:
            raise HealthClawError(f"recent actions failed ({r.status_code})",
                                  r.status_code)
        body = self._json_object(r, "recent actions")
        items = body.get("actions")
        return [a for a in items if isinstance(a, dict)] if isinstance(items, list) else []

    def action_status(self, tenant: str, action_id: str) -> dict:
        r = self._send("GET", f"{self.actions}/{action_id}",
                       headers=self._headers(tenant), what="action status")
        if r.status_code != 200:
            raise HealthClawError(f"action status failed ({r.status_code})",
                                  r.status_code)
        return self._json_object(r, "action status")

    def confirm_action(self, tenant: str, action_id: str) -> dict:
        """Confirm a reviewed action. Raises on refusal, HealthClawUnconfirmed
        on silence.

        Three outcomes, and the caller must be able to tell them apart (#220).
        The mint is safely retryable, so a transport failure there means the
        confirm never went out — a refusal. The confirm POST is the one that
        can execute a clinical action, so losing its answer is NOT evidence
        that nothing happened.

        "Losing the answer" is wider than a dropped socket, which is the gap
        #416 closed: a gateway status (5xx, 408, 429) and a 200 whose body
        will not decode are both responses that say nothing about what the
        engine did. Only `_upstream_answered` is a refusal.
        """
        # Nothing was confirmed if this fails: we never reached the confirm.
        mint = self._send(
            "POST", f"{self.actions}/{action_id}/approval-token",
            headers={"X-Tenant-Id": tenant,
                     "X-Internal-Secret": self.mint_secret},
            what="approval token mint")
        token = (self._json_object(mint, "approval token mint").get("token")
                 if mint.ok else None)
        if not token:
            raise HealthClawError(
                f"approval token mint failed ({mint.status_code})",
                mint.status_code)
        # A lost answer HERE means the confirm may already have run, so it is
        # HealthClawUnconfirmed and not an ordinary failure. This is the one
        # call in the client that gets a different error type, and the reason
        # `_send` takes one.
        r = self._send("POST", f"{self.actions}/{action_id}/confirm",
                       headers={"X-Tenant-Id": tenant,
                                "X-Step-Up-Token": token,
                                "X-Agent-Id": agent_header()},
                       json={"approved_via": "review-page"},
                       what="confirm", error=HealthClawUnconfirmed)
        if not r.ok:
            if not self._upstream_answered(r.status_code):
                # An edge 502/503/504 IS a response, so `_send` handed it
                # back — but it is not the engine's, and the confirm may
                # already have run. Filing it as a refusal is what told a
                # patient "nothing has been sent, please try approving again"
                # for an action the engine had executed (#416).
                raise HealthClawUnconfirmed(
                    f"confirm unanswered ({r.status_code})", r.status_code)
            raise HealthClawError(f"confirm failed ({r.status_code})",
                                  r.status_code)
        try:
            return self._json_object(r, "confirm")
        except HealthClawError as exc:
            # Same rule on the success side: something answered 200, and a
            # body we cannot read says nothing about whether the engine
            # executed. Only a decodable answer is a confirmation.
            raise HealthClawUnconfirmed("confirm returned invalid data",
                                        r.status_code) from exc

    def decline_action(self, tenant: str, action_id: str) -> tuple[int, dict]:
        """The person's explicit no (#520). Same single-use credential as
        Approve, minted server-side and spent on use, so only this surface
        can record the answer. Returns (status, body) for any engine answer;
        raises only when the mint or the transport fails. Nothing executes on
        this path, so a lost answer is not the #220 shape: the page checks
        the status afterwards either way.
        """
        mint = self._send(
            "POST", f"{self.actions}/{action_id}/approval-token",
            headers={"X-Tenant-Id": tenant,
                     "X-Internal-Secret": self.mint_secret},
            what="approval token mint")
        token = (self._json_object(mint, "approval token mint").get("token")
                 if mint.ok else None)
        if not token:
            raise HealthClawError(
                f"approval token mint failed ({mint.status_code})",
                mint.status_code)
        r = self._send("POST", f"{self.actions}/{action_id}/decline",
                       headers={"X-Tenant-Id": tenant,
                                "X-Step-Up-Token": token,
                                "X-Agent-Id": agent_header()},
                       json={"declined_via": "review-page"},
                       what="decline")
        try:
            body = self._json_object(r, "decline")
        except HealthClawError:
            body = {}
        return r.status_code, body

    # --- review-page relay (credential-injecting proxy) ----------------------

    def fetch_review_page(self, tenant: str, action_id: str,
                          voice: str | None = None) -> tuple[int, str]:
        """`voice="sample"` asks the engine to word the intake review about
        the made-up sample person (r6/voice.py), with the internal secret it
        requires, as `fetch_appointment_brief` does. Without it the request
        is exactly what it was."""
        sample = voice == "sample"
        headers = self._headers(tenant)
        if sample:
            headers["X-Internal-Secret"] = self.mint_secret
        r = self._send("GET", f"{self.actions}/{action_id}/review"
                       + ("?voice=sample" if sample else ""),
                       headers=headers, what="review fetch")
        return r.status_code, r.text

    def submit_review(self, tenant: str, action_id: str,
                      decisions: dict) -> tuple[int, dict]:
        r = self._send("POST", f"{self.actions}/{action_id}/review",
                       json=decisions, headers=self._headers(tenant),
                       what="review submit")
        if r.ok:
            # The rule the rest of this client follows, which this method was
            # the one exemption from: a 200 carrying a proxy's interstitial is
            # a failed call and not data (`_json_object`). Substituting a body
            # and returning the status unchanged made the relay read it as the
            # engine saying "saved" — it then confirmed, and told a patient
            # their approval was recorded with no confirmation row anywhere
            # (QA on #566, reproduced against a running engine).
            #
            # HealthClawUnconfirmed rather than a plain error, for the reason
            # `confirm_action` raises it on its own unreadable 200: this POST
            # MINTS the ActionConfirmation (#528), so something answered and
            # whether an approval now exists is not knowable from here. Third
            # answer (#220), and the relay routes it to `confirmed: null`.
            try:
                return r.status_code, self._json_object(r, "review submit")
            except HealthClawError as exc:
                raise HealthClawUnconfirmed(
                    "review submit returned invalid data",
                    r.status_code) from exc
        try:
            body = r.json()
        except ValueError:
            body = None
        if not isinstance(body, dict):
            # A non-2xx is somebody's refusal and nothing was minted by it.
            # The contract is (status, dict); a non-object body would break
            # the caller's `.get`.
            body = {"error": "unexpected response"}
        return r.status_code, body

    # --- Fasten (verified-provider real records) -----------------------------

    def fasten_connect_url(self, tenant: str) -> str:
        """Route to HealthClaw's own Fasten Connect page for this tenant.

        That page (already wired on the deployment) embeds the Stitch widget
        with the server's FASTEN_PUBLIC_KEY and external-id=<tenant>; Fasten's
        HMAC-verified `patient.connection_success` webhook then registers the
        org_connection_id back to this tenant and ingests the records. We do
        NOT build a Fasten-hosted URL ourselves — the provider domain differs
        by TEFCA/mode and only the HealthClaw page has the verified key.

        The link carries a tag over the tenant, keyed from the secret both
        sides hold (app.py, connect_view_tag), so the engine shows its
        patient view: no HealthClaw nav, no tenant id, no assistant token,
        and a way back to the hub (#937). Without a secret, no tag, and the
        engine shows its developer page."""
        url = f"{self.public_base}/connect/{tenant}"
        if not self.mint_secret:
            return url
        key = hashlib.sha256(b"healthclaw-connect-view:"
                             + self.mint_secret.encode("utf-8")).digest()
        tag = hmac.new(key, tenant.encode("utf-8"), hashlib.sha256).hexdigest()
        return f"{url}?src=careagents&sig={tag}"

    def wearables_connect_url(self, tenant: str, provider: str) -> str:
        """Route to HealthClaw's wearables OAuth kickoff for this tenant +
        provider (Apple Health, Oura, Whoop, …). HealthClaw owns the Open
        Wearables handshake; if the sidecar isn't wired it returns a clear
        503 there rather than leaking any credential."""
        from urllib.parse import urlencode
        q = urlencode({"provider": provider, "tenant_id": tenant})
        return f"{self.public_base}/wearables/oauth/start?{q}"

    def tenant_has_records(self, tenant: str) -> bool:
        """Whether real records have landed (pending → active).

        Raises HealthClawError when the engine could not be asked. This used
        to answer False, which the poll endpoint renders as "pending" — so an
        outage left the patient watching "still fetching your records" on a
        condition that would never be re-evaluated, with nothing anywhere
        saying the record store was down (#403).
        """
        bundle = self.search(tenant, "Patient", {"_summary": "count"})
        return int(bundle.get("total") or 0) > 0

    # A Fasten job in none of these is still writing records (the engine's
    # r6/fasten/reaper.py TERMINAL_STATUSES; this app does not import r6).
    FASTEN_JOB_DONE = ("complete", "completed", "failed")

    def fasten_import_running(self, tenant: str) -> bool:
        """Whether a Fasten export is still being written into `tenant`.

        The engine ingests in a background thread and commits every ten
        resources, and a Patient lands first, so records exist long before
        the import is done. A count taken in between is a fraction of the
        record, shown as the whole (QA940-F1). Only `status` is read: the
        job rows carry no patient data, and failure detail is not needed.

        A job with no recognisable status counts as running, so the doubt
        withholds a number rather than showing one. Raises HealthClawError
        when the engine could not be asked, which is not the same answer as
        "nothing is importing".
        """
        return self.fasten_import_state(tenant) == "running"

    def fasten_import_state(self, tenant: str) -> str:
        """"running", "failed", "done" or "none" for `tenant`'s Fasten jobs.

        "failed" only when nothing runs and the newest job (the engine lists
        newest first) failed, so a retry that later succeeded is not shown
        as a failure. Raises HealthClawError on a failed or malformed
        answer, never "none".
        """
        r = self._send("GET", f"{self.base}/fasten/jobs",
                       headers=self._headers(tenant), what="import status")
        if r.status_code != 200:
            raise HealthClawError(f"import status failed ({r.status_code})",
                                  r.status_code)
        jobs = self._json_object(r, "import status").get("jobs")
        if not isinstance(jobs, list):
            raise HealthClawError("import status returned invalid data",
                                  r.status_code)
        return self._import_state(jobs)

    def _import_state(self, jobs: list) -> str:
        if any(not isinstance(j, dict)
               or j.get("status") not in self.FASTEN_JOB_DONE
               for j in jobs):
            return "running"
        if not jobs:
            return "none"
        return "failed" if jobs[0].get("status") == "failed" else "done"

    # Counted on refresh to report growth. Deliberately a fixed, clinically
    # meaningful set rather than every supported type — this is a progress
    # signal for the patient, not an inventory.
    COUNTED_TYPES = ("Condition", "Observation", "MedicationRequest",
                     "MedicationStatement",  # readable via search_records (#377)
                     "AllergyIntolerance", "Immunization")

    # Ingested and stored, deliberately NOT counted (#226, council D2 option
    # 3). Nothing can open one: `careagents/agent.py` search_records omits
    # DocumentReference from its enum, and gate G2 measured the attachments
    # coming back empty anyway — r6/redaction.py strips `data`, `url` and
    # `title` from anything carrying a `contentType`. Counting them told the
    # patient "247 records synced" where the notes dominating that number
    # were unreachable. They stay ingested; only the claim changes, and the
    # day a read path lands this moves back above.
    UNCOUNTED_TYPES = ("DocumentReference",)

    def record_count(self, tenant: str) -> int:
        """Total records across the counted resource types.

        Uses `_summary=count`, so this stays cheap and never pulls PHI into
        this app — only totals cross the boundary.

        Raises HealthClawError when any type could not be counted, rather
        than skipping it. A partial sum is indistinguishable from a genuinely
        smaller record set, and a total outage used to return 0 — which
        careagents/app.py reports to the patient, as fact, as the number of
        records they have (#403).
        """
        total = 0
        for rt in self.COUNTED_TYPES:
            bundle = self.search(tenant, rt, {"_summary": "count"})
            total += int(bundle.get("total") or 0)
        return total

    def uncounted_record_count(self, tenant: str) -> int:
        """How many records were synced that `record_count` leaves out.

        The source for the one clause that keeps the number above honest: it
        is a true count of what the patient can reach, and would be a silent
        omission without something saying documents exist and are not in it.

        Raises HealthClawError on the same terms as `record_count` — a 0 here
        reads as "no documents arrived", which is not the same fact as "could
        not ask".
        """
        total = 0
        for rt in self.UNCOUNTED_TYPES:
            bundle = self.search(tenant, rt, {"_summary": "count"})
            total += int(bundle.get("total") or 0)
        return total

    def fetch_appointment_brief(self, tenant: str,
                                voice: str | None = None) -> dict | None:
        """The brief, or None when the engine answered and there is none.

        Raises HealthClawError when we could not find out. The two were the
        same value before, and the template renders None as "Not available
        from your connected records" — a statement about the patient's
        records, made during an outage that read none of them. The same page
        already gets this right one section down, where the screening review
        requires an explicit "ok" before it claims anything (#381).

        A malformed 200 raises too: it means we did not learn whether a brief
        exists, which is the same fact as an unreachable engine.

        `voice="sample"` asks the engine to word its sentences about the
        made-up sample person (r6/voice.py), with the internal secret the
        engine requires before it will. Without it the request is exactly
        what it was.
        """
        sample = voice == "sample"
        headers = self._headers(tenant)
        if sample:
            headers["X-Internal-Secret"] = self.mint_secret
        r = self._send(
            "GET", f"{self.fhir}/AppointmentBrief"
            + ("?voice=sample" if sample else ""),
            headers=headers,
            what="appointment brief")
        if r.status_code == 200:
            # dict-or-None is what the brief renderer is written against.
            # A wrongly-shaped 200 used to be handed straight through as
            # though it were the FHIR Basic resource, moving the failure
            # one layer past the boundary that accepted it (#403).
            return self._json_object(r, "appointment brief")
        if self._answered_about_data(r.status_code):
            return None
        raise HealthClawError(
            f"appointment brief unavailable ({r.status_code})", r.status_code)

    def purge_tenant(self, tenant: str) -> dict:
        """Delete this tenant's records in HealthClaw. Raises on failure.

        Deliberately not best-effort: "deleted" is only reported to the
        patient when the engine confirms it, never fire-and-forget.
        """
        # The Patient goes with the records; so does our pointer to it.
        self._subjects.pop(tenant, None)
        r = self._send(
            "POST", f"{self.fhir}/internal/purge-tenant",
            json={"tenant_id": tenant},
            headers={"X-Tenant-Id": tenant,
                     "X-Step-Up-Token": self.mint_token(tenant),
                     "X-Internal-Secret": self.mint_secret},
            what="purge")
        if r.status_code != 200:
            raise HealthClawError(f"purge failed ({r.status_code})",
                                  r.status_code)
        return self._json_object(r, "purge")

    def revoke_fasten(self, tenant: str) -> dict:
        """Stop Fasten bringing records into this tenant. Raises on failure.

        The engine half of Disconnect: it tombstones the tenant, revokes
        its Fasten connections and stops unfinished jobs. Not best-effort,
        for the same reason as purge_tenant: "disconnected" is only shown
        once the engine confirms it. The engine gates this on the internal
        secret alone, so no step-up token is minted for it.
        """
        r = self._send(
            "POST", f"{self.fhir}/internal/fasten-revoke",
            json={"tenant_id": tenant},
            headers={"X-Tenant-Id": tenant,
                     "X-Internal-Secret": self.mint_secret},
            what="fasten revoke")
        if r.status_code != 200:
            raise HealthClawError(f"fasten revoke failed ({r.status_code})",
                                  r.status_code)
        body = self._json_object(r, "fasten revoke")
        # A 200 that does not say revoked (a proxy page, an older engine) is
        # not a confirmation, so Disconnect stays fail-closed (review F2).
        if body.get("revoked") is not True:
            raise HealthClawError("fasten revoke not confirmed", r.status_code)
        return body

    # --- conversation history -------------------------------------------------
    #
    # Chat history lives in HealthClaw, per tenant, NOT in the CareAgents
    # database. A conversation about someone's records is PHI-adjacent, and
    # CareAgents stores no PHI — putting transcripts in its tables would trade
    # away that boundary for a caching convenience. Keeping them tenant-scoped
    # in the engine also means "delete my records" already removes them
    # (r6/purge.py purges ConversationMessage).
    #
    # Only user and assistant text is persisted — never tool calls or their
    # results. Those are point-in-time facts about records that may since have
    # changed; replaying them as history would let a stale reading masquerade
    # as current truth. On a cold start the agent re-reads instead.

    @staticmethod
    def conversation_id(agent_id: str) -> str:
        """Stable default thread shared by every surface for one agent."""
        return f"careagents:{agent_id}"

    def _post_message(self, tenant: str, role: str, text: str,
                      agent_id: str | None = None,
                      conversation_id: str | None = None,
                      surface: str = "web",
                      request_id: str | None = None,
                      reply_to: str | None = None) -> tuple[int | None, dict | None]:
        try:
            r = self.http.post(
                f"{self.base}/command-center/api/conversations",
                json={"tenant_id": tenant, "role": role, "text": text,
                      "agent_id": agent_id,
                      "conversation_id": conversation_id,
                      "surface": surface,
                      "request_id": request_id,
                      "reply_to": reply_to,
                      "metadata": {"careagents_agent_id": agent_id}},
                headers={"X-Tenant-Id": tenant,
                         "X-Step-Up-Token": self.mint_token(tenant)},
                timeout=self.timeout)
            body = r.json() if r.status_code in (200, 201) else None
            return r.status_code, body
        except (requests.RequestException, HealthClawError, ValueError,
                AttributeError):
            logger.warning("could not persist a chat turn for %s", tenant)
            return None, None

    def claim_inbound_message(self, tenant: str, text: str, agent_id: str,
                              conversation_id: str, surface: str,
                              request_id: str) -> tuple[bool | None, str | None]:
        """Create an inbound turn once.

        Returns ``(True, id)`` when created, ``(False, id)`` on an idempotent
        replay, and ``(None, None)`` when durable storage is unavailable.
        """
        status, body = self._post_message(
            tenant, "user", text, agent_id, conversation_id, surface,
            request_id=request_id)
        if status not in (200, 201) or not body:
            if status is not None:
                logger.warning("chat turn rejected for %s: HTTP %s",
                               tenant, status)
            return None, None
        return status == 201, body.get("id")

    def log_message(self, tenant: str, role: str, text: str,
                    agent_id: str | None = None,
                    conversation_id: str | None = None,
                    surface: str = "web",
                    reply_to: str | None = None,
                    request_id: str | None = None) -> bool:
        """Append one turn. Returns False on failure rather than raising:
        losing a transcript must never break the conversation in progress.

        The command-center API treats ``agent_id`` as an opaque tenant-scoped
        identity, so CareAgents can preserve its own agent UUID explicitly.
        """
        status, _body = self._post_message(
            tenant, role, text, agent_id, conversation_id, surface,
            request_id=request_id, reply_to=reply_to)
        if status not in (200, 201):
            if status is not None:
                logger.warning("chat turn rejected for %s: HTTP %s",
                               tenant, status)
            return False
        return True

    def recent_messages(self, tenant: str, limit: int = 20,
                        conversation_id: str | None = None,
                        agent_id: str | None = None,
                        through_message_id: str | None = None) -> list[dict]:
        """Oldest-first [{role, text}] for rehydrating a conversation.

        An empty list means the engine answered and there is nothing to
        replay. Losing the thread raises instead, because the two were the
        same value and the collapse was invisible in both directions: the web
        tier rendered every return visit during an outage as a first visit,
        and the worker built the agent's context from it, so the model
        answered with amnesia and said nothing about it.
        """
        r = self._send(
            "GET", f"{self.base}/command-center/api/conversations",
            params={"limit": limit, "full": "1", "tenant": tenant,
                    "conversation_id": conversation_id,
                    "agent_id": agent_id,
                    "through_message_id": through_message_id},
            headers={"X-Tenant-Id": tenant,
                     "X-Step-Up-Token": self.mint_token(tenant)},
            what="chat history")
        if r.status_code != 200:
            if self._answered_about_data(r.status_code):
                return []
            raise HealthClawError(
                f"chat history unavailable ({r.status_code})", r.status_code)
        try:
            rows = r.json() or []
        except ValueError as exc:
            raise HealthClawError("chat history was not JSON", 200) from exc
        # A 200 of the wrong shape is a failed call, not history. Indexing it
        # raised AttributeError/TypeError out of this module, past the one
        # boundary whose job is to turn a bad call into a HealthClawError —
        # and app.py catches only HealthClawError, so each was a 500 on /chat.
        # #430 hardened the brief against exactly this and left the sibling.
        if not isinstance(rows, list):
            raise HealthClawError("chat history returned invalid data", 200)
        out = [{"role": m["role"], "content": m.get("text") or ""}
               for m in reversed(rows)          # endpoint returns newest-first
               if isinstance(m, dict)
               and m.get("role") in ("user", "assistant")]
        return out

    # --- durable agent runs --------------------------------------------------

    def create_agent_run(self, tenant: str, message_id: str,
                         deadline_seconds: int = 120) -> dict:
        """Create (or retrieve) the one durable run for an inbound message."""
        # The queue span gives the web process a current span to carry even
        # when its framework is not instrumented. The worker continues it
        # (careagents/tracing.py), so a chat turn is one trace.
        with tracing.span("careagents.queue_run"):
            trace = tracing.current_traceparent()
            r = self._send(
                "POST", f"{self.base}/command-center/api/runs",
                json={"tenant_id": tenant, "message_id": message_id,
                      "deadline_seconds": deadline_seconds,
                      **({"traceparent": trace} if trace else {})},
                headers=self._headers(tenant), what="run enqueue")
        if r.status_code not in (200, 201):
            raise HealthClawError(
                f"run enqueue failed ({r.status_code})", r.status_code)
        return self._json_object(r, "run enqueue")

    def get_agent_run(self, tenant: str, run_id: str) -> dict:
        r = self._send(
            "GET", f"{self.base}/command-center/api/runs/{run_id}",
            headers=self._headers(tenant), what="run lookup")
        if r.status_code != 200:
            raise HealthClawError(
                f"run lookup failed ({r.status_code})", r.status_code)
        return self._json_object(r, "run lookup")

    def agent_run_events(self, tenant: str, run_id: str, after: int = 0,
                         limit: int = 100) -> dict:
        r = self._send(
            "GET", f"{self.base}/command-center/api/runs/{run_id}/events",
            params={"after": max(0, int(after)), "limit": limit},
            headers=self._headers(tenant), what="run event replay")
        if r.status_code != 200:
            raise HealthClawError(
                f"run event replay failed ({r.status_code})", r.status_code)
        return self._json_object(r, "run event replay")

    def claim_agent_run(self, worker_id: str,
                        lease_seconds: int = 60) -> dict | None:
        r = self._send(
            "POST", f"{self.base}/command-center/api/runs/claim",
            json={"worker_id": worker_id,
                  "lease_seconds": lease_seconds},
            headers=self._internal_headers(), what="run claim")
        if r.status_code == 204:
            return None
        if r.status_code != 200:
            raise HealthClawError(
                f"run claim failed ({r.status_code})", r.status_code)
        return self._json_object(r, "run claim")

    def agent_worker_health(self, max_age_seconds: int = 30, *,
                            timeout=None) -> dict:
        """Return queue-backed worker readiness, including unavailable/503.

        `timeout` bounds this one call; `None` inherits the client's. The
        readiness probe passes its own, because the answer is only useful
        inside the window the platform gives it (#219).
        """
        r = self._send(
            "GET", f"{self.base}/command-center/api/runs/workers/health",
            params={"max_age_seconds": max_age_seconds},
            headers=self._internal_headers(), what="run worker health",
            timeout=timeout)
        if r.status_code not in (200, 503):
            raise HealthClawError(
                f"run worker health failed ({r.status_code})", r.status_code)
        result = self._json_object(r, "run worker health")
        result["available"] = r.status_code == 200 and bool(
            result.get("available"))
        return result

    def heartbeat_agent_run(self, run_id: str, worker_id: str,
                            lease_seconds: int = 60) -> dict:
        return self._run_internal_post(
            f"/{run_id}/heartbeat",
            {"worker_id": worker_id, "lease_seconds": lease_seconds})

    def transition_agent_run(self, run_id: str, worker_id: str, status: str,
                             *, event_type: str | None = None,
                             payload=None,
                             error_class: str | None = None,
                             available_in_seconds: int = 0) -> dict:
        body = {"worker_id": worker_id, "status": status,
                "available_in_seconds": available_in_seconds}
        if event_type is not None:
            body["event_type"] = event_type
        if payload is not None:
            body["payload"] = payload
        if error_class is not None:
            body["error_class"] = error_class
        return self._run_internal_post(f"/{run_id}/transition", body)

    def finalize_agent_run(self, run_id: str, worker_id: str, text: str,
                           checkpoint_id: str) -> dict:
        """Atomically persist the assistant answer and run completion."""
        return self._run_internal_post(
            f"/{run_id}/finalize",
            {"worker_id": worker_id, "text": text,
             "checkpoint_id": checkpoint_id},
        )

    def append_agent_run_event(self, run_id: str, worker_id: str,
                               event_type: str, payload=None) -> dict:
        body = {"worker_id": worker_id, "type": event_type}
        if payload is not None:
            body["payload"] = payload
        return self._run_internal_post(f"/{run_id}/events", body,
                                       expected=(201,))

    def register_agent_tool_call(self, run_id: str, worker_id: str,
                                 provider_call_id: str, tool_name: str,
                                 arguments: dict) -> dict:
        return self._run_internal_post(
            f"/{run_id}/tool-calls",
            {"worker_id": worker_id,
             "provider_call_id": provider_call_id,
             "tool_name": tool_name,
             "arguments": arguments},
            expected=(200, 201))

    def transition_agent_tool_call(self, run_id: str, call_id: str,
                                   worker_id: str, status: str, *,
                                   result=None, outcome_ref: str | None = None,
                                   error_class: str | None = None) -> dict:
        body = {"worker_id": worker_id, "status": status}
        if result is not None:
            body["result"] = result
        if outcome_ref is not None:
            body["outcome_ref"] = outcome_ref
        if error_class is not None:
            body["error_class"] = error_class
        return self._run_internal_post(
            f"/{run_id}/tool-calls/{call_id}/transition", body)

    def _run_internal_post(self, path: str, body: dict,
                           expected: tuple[int, ...] = (200,)) -> dict:
        r = self._send(
            "POST", f"{self.base}/command-center/api/runs{path}",
            json=body, headers=self._internal_headers(),
            what="run worker request")
        if r.status_code not in expected:
            raise HealthClawError(
                f"run worker request failed ({r.status_code})", r.status_code)
        return self._json_object(r, "run worker request")

    # --- surfaces: Telegram binding ------------------------------------------

    def bind_telegram(self, tenant: str, chat_id: int) -> bool:
        r = self._send(
            "POST", f"{self.fhir}/internal/bind-telegram",
            json={"tenant_id": tenant, "chat_id": chat_id},
            headers={"X-Tenant-Id": tenant,
                     "X-Step-Up-Token": self.mint_token(tenant),
                     "X-Internal-Secret": self.mint_secret},
            what="telegram bind")
        return r.ok

    # --- trust panel ----------------------------------------------------------

    #: The badge feeds public pages (/safety, /api/trust). A slow engine
    #: must not hold them for the client-wide timeout (#884 security).
    BADGE_TIMEOUT = 3

    def conformance_badge(self) -> dict:
        r = self._send("GET", f"{self.fhir}/$conformance",
                       params={"format": "shields"},
                       what="conformance badge",
                       timeout=min(self.timeout, self.BADGE_TIMEOUT))
        if not r.ok:
            return {"message": "unavailable"}
        return self._json_object(r, "conformance badge")
