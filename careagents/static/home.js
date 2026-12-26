/* CareAgents hub and settings: add records, the assistant's menu, the
   waiting band. Small vanilla JS; the server is authoritative. */
(function () {
  const $ = (id) => document.getElementById(id);
  async function post(url, body) {
    const r = await fetch(url, {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}),
    });
    return { ok: r.ok, d: await r.json().catch(() => ({})) };
  }

  // The terms version the consent cards on this page show, as rendered.
  // Every consent sends it back so the server records the wording the
  // person read. A 428 to a consent that carried it means the terms changed
  // after this page loaded: reload to show the current card. Never resend
  // the version the 428 names; that would accept wording nobody saw.
  const versioned = document.querySelector("[data-consent-version]");
  const shownConsentVersion = versioned ? versioned.dataset.consentVersion : "";
  const termsChanged = (res) =>
    !res.ok && res.d.error === "consent_required";
  // What a refusal says to a person: its `message`, or an `error` that is a
  // sentence. A bare code (sign_in_again, records_paused) is never shown
  // (#934 QA F1); the fallback is said instead.
  const refusal = (d, fallback) =>
    (d && typeof d.message === "string" && d.message) ||
    (d && typeof d.error === "string" && d.error.includes(" ") && d.error) ||
    fallback;

  // --- a page to open after a request: the popup iOS blocks (#937) ---
  // iOS Safari and in-app browsers block window.open unless it runs inside
  // the tap itself, and the connect page's address only exists after an
  // await. So the window opens empty on the tap and is pointed at the page
  // once the answer is in. `noopener` cannot be passed here (open would
  // return null, leaving nothing to point); the opener is cut instead.
  function openBlank() {
    let w = null;
    try { w = window.open("", "_blank"); } catch (e) { w = null; }
    if (w) { try { w.opener = null; } catch (e) { /* nothing to cut */ } }
    return w;
  }
  function dropBlank(w) {
    if (w && !w.closed) { try { w.close(); } catch (e) { /* gone */ } }
  }
  // Point the window opened on the tap at `url`. Blocked, or closed by the
  // person meanwhile: say so with a link, since a tapped link always opens.
  // Returns whether the page opened.
  function sendTo(w, url, anchor, msgEl) {
    if (w && !w.closed) {
      try { w.location.href = url; return true; } catch (e) { /* below */ }
    }
    say(anchor, msgEl, "Your browser didn't open the connect page.",
        { href: url, text: "Open the connect page" });
    return false;
  }

  // A confirm-link session (#920 F1): #940's code-is-coming copy, and a
  // link to the code sign-in that comes back to the hub.
  const addSection = $("connect-section");
  const linkSession = !!(addSection && addSection.dataset.linkSession);
  const CODE_FIRST = "To connect your own records, sign in again first. " +
    "We'll email you a code to sign in. Then you'll come back here.";
  const CODE_SIGN_IN = { href: "/auth?connect=1",
                         text: "Sign in again to connect your records",
                         sameTab: true };
  // The normal way forward, so it reads in the next-step teal, not as an
  // error (patient tester recheck on #944).
  function sayNext(tile) {
    $("connect-msg").classList.add("is-next");
    say(tile, $("connect-msg"), CODE_FIRST, CODE_SIGN_IN);
  }

  // --- connector marketplace: one handler for every tile ---
  document.querySelectorAll(".connector-tile").forEach((tile) => {
    tile.addEventListener("click", async () => {
      const id = tile.dataset.connector;
      let body = {};
      // Only Fasten answers with a page to open (connect_url).
      const opensPage = id === "fasten";
      let page = null;
      $("connect-msg").hidden = true;
      // Only the code sign-in reads as a next step; anything else said
      // under a tile keeps the message colour.
      $("connect-msg").classList.remove("is-next");
      // An upload row still waiting for its file is where this tap belongs
      // (QA #944 F1, as #860's startFileUpload): its consent was given when
      // it was made, and its picker opens inside this tap.
      if (id === "direct") {
        const waiting = document.querySelector(
          '.conn-card[data-kind="direct"][data-status="empty"] .conn-upload');
        if (waiting) {
          waiting.closest(".conn-card").scrollIntoView({ block: "center" });
          return waiting.click();
        }
      }
      // Opened from the confirm link: real records wait on a code sign-in
      // (#920 F1). Say so on the tap, before any terms, with the way there.
      if (tile.dataset.consent && linkSession) {
        return sayNext(tile);
      }
      if (id === "direct") return startFileUpload(tile);
      if (tile.dataset.providers) {
        const provider = await pickProvider(JSON.parse(tile.dataset.providers));
        if (!provider) return;
        body.provider = provider;
      }
      // Real-record sources: informed consent before anything happens. The
      // server refuses (428) without it, so this card is UX, not the gate.
      // "I agree" is the last tap before the request, so the window for the
      // connect page opens inside it.
      if (tile.dataset.consent) {
        const agreed = await showConsentCard(
          opensPage ? () => { page = openBlank(); } : null);
        if (!agreed) return;
        body.consent = true;
        body.consent_version = shownConsentVersion;
      } else if (opensPage) {
        page = openBlank();
      }
      tile.disabled = true;
      const res = await post("/api/connections/" + id, body);
      tile.disabled = false;
      if (!res.ok || !res.d.connect_url) dropBlank(page);
      if (body.consent && termsChanged(res)) { location.reload(); return; }
      if (!res.ok && res.d.error === "sign_in_again") {
        // A page from before the session changed: the same way forward.
        return sayNext(tile);
      }
      if (!res.ok) {
        // Inline, directly under the tile that was tapped: never blocks, never
        // needs dismissing, and the page stays usable.
        return say(tile, $("connect-msg"),
                   refusal(res.d, "Couldn't connect that source."));
      }
      if (res.d.redirect) { location.assign(res.d.redirect); return; }
      // Blocked: stay on this page with the link rather than reload it away.
      if (res.d.connect_url &&
          !sendTo(page, res.d.connect_url, tile, $("connect-msg"))) return;
      location.reload();
    });
  });

  // Consent card: resolves true only on an explicit "I agree". `onAgree`
  // runs inside the agree tap itself, for what a browser allows only there.
  function showConsentCard(onAgree) {
    return new Promise((resolve) => {
      const modal = document.getElementById("consent-modal");
      const agree = document.getElementById("consent-agree");
      const cancel = document.getElementById("consent-cancel");
      const done = (v) => { modal.hidden = true; resolve(v); };
      agree.onclick = () => { if (onAgree) onAgree(); done(true); };
      cancel.onclick = () => done(false);
      modal.hidden = false;
    });
  }

  // Accept the current terms for real connections made under older ones
  // (beta spec 4.3). Its own card, not the first-connect one; the server
  // refuses (428) without an explicit `consent: true`.
  function showReconsentCard() {
    return new Promise((resolve) => {
      const modal = $("reconsent-modal");
      const done = (v) => { modal.hidden = true; resolve(v); };
      $("reconsent-agree").onclick = () => done(true);
      $("reconsent-cancel").onclick = () => done(false);
      modal.hidden = false;
    });
  }
  document.querySelectorAll("[data-reconsent]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const agreed = await showReconsentCard();
      if (!agreed) return;
      btn.disabled = true;
      const res = await post(
        `/api/connections/${btn.dataset.reconsent}/consent`,
        { consent: true, consent_version: shownConsentVersion });
      if (termsChanged(res)) { location.reload(); return; }
      if (!res.ok) {
        btn.disabled = false;
        return announce(btn.parentElement.querySelector(".inline-msg"),
                        "That didn't work. Try again.");
      }
      location.reload();
    });
  });

  // One shared primitive for the dialogs below: unhide a static modal, resolve
  // once when it closes. ESC and a backdrop tap both abandon it — every one of
  // these is safe to walk away from. The consent card deliberately does NOT go
  // through this: its gate is explicit buttons only.
  function openDialog(modal) {
    let resolve;
    const result = new Promise((r) => { resolve = r; });
    const invoker = document.activeElement;
    let closed = false;
    const onKey = (e) => { if (e.key === "Escape") close(null); };
    const onBackdrop = (e) => { if (e.target === modal) close(null); };
    function close(value) {
      if (closed) return;
      closed = true;
      document.removeEventListener("keydown", onKey);
      modal.removeEventListener("click", onBackdrop);
      modal.hidden = true;
      if (invoker && document.contains(invoker)) invoker.focus();
      resolve(value);
    }
    document.addEventListener("keydown", onKey);
    modal.addEventListener("click", onBackdrop);
    modal.hidden = false;
    return { close, result };
  }

  // How long the empty live region sits in the page before its text lands.
  //
  // A wall-clock number, not a frame count. What has to elapse is time for
  // assistive technology to register the region; requestAnimationFrame
  // measures paints, so the two nested frames this replaces were ~33ms on a
  // 60Hz phone, ~16ms at 120Hz and never at all in a backgrounded tab —
  // under the ~100ms that accessibility libraries conventionally allow. 150ms
  // clears that and stays below the ~200ms where a person feels a wait, and
  // `:empty` in the stylesheet keeps the window from drawing anything.
  //
  // Chosen from documented practice, not measured against a screen reader —
  // no screen reader has been run against any of this (#590).
  const ANNOUNCE_DELAY_MS = 150;
  const announceTimers = new WeakMap();

  // Put `text` into a message element so a live region actually announces it.
  //
  // A live region announces only a change made while it is IN the
  // accessibility tree, and `hidden` is display:none. Text written in the same
  // task as the unhide is a change nothing was listening for, which is exactly
  // the FIRST message on any of these elements — the one a tester meets. So a
  // hidden region is revealed empty, and the text follows a beat later.
  //
  // An already-settled visible region is written straight into: that is the
  // textbook live-region update, and deferring it would blank the message
  // between "Checking…" and its result for no gain. It also keeps the two 5s
  // pollers quiet — while the record store is down they repeat one sentence
  // every tick, and clearing the region for each would blink the card and
  // re-announce it.
  //
  // A pending write that is overtaken is cancelled and re-armed with the newer
  // text. Delete arms "Deleting…" and then awaits the request; a failure that
  // lands inside the wait would otherwise be papered over by the stale
  // "Deleting…" arriving on top of "Your records were not deleted."
  // After a write: make the contact address a mailto link, from nodes.
  const CONTACT = "contactus@healthclaw.io";
  function linkContact(el) {
    const text = el.textContent;
    if (text.indexOf(CONTACT) < 0) return;
    el.textContent = "";
    text.split(CONTACT).forEach((part, i) => {
      if (i) {
        const a = document.createElement("a");
        a.href = "mailto:" + CONTACT;
        a.textContent = CONTACT;
        el.appendChild(a);
      }
      if (part) el.appendChild(document.createTextNode(part));
    });
  }

  function announce(el, text, after) {
    const pending = announceTimers.get(el);
    if (pending) clearTimeout(pending);
    const write = () => {
      el.textContent = text; linkContact(el); if (after) after(); };
    if (!el.hidden && !pending) return write();
    el.textContent = "";
    el.hidden = false;
    announceTimers.set(el, setTimeout(() => {
      announceTimers.delete(el);
      write();
    }, ANNOUNCE_DELAY_MS));
  }

  // The one sentence for "how many records you can now read", shared by the
  // refresh poll and the upload card so the two counters on this page cannot
  // drift again (#226). `note` is the server's uncounted_note, a complete
  // sentence about documents the number leaves out. `documents`, from the
  // upload, is how many unreadable documents arrived: "you can read" is
  // said only when some did, and a file that held only personal details
  // reads "No new records added." with its reason (#953 QA). The poll does
  // not pass it and keeps its wording.
  function readableCountLine(n, note, documents) {
    const unreadable = documents === undefined ? !!note : documents > 0;
    const lead = n > 0
      ? `${n} new record${n === 1 ? "" : "s"} added.`
      : unreadable ? "No new records you can read." : "No new records added.";
    return lead + (note ? ` ${note}` : "");
  }

  // Whether an upload redraws the hub: only when it added records the card
  // counts (the #948 rule), since only then does the card change. A file
  // that added none keeps its message on screen instead of reloading it
  // away (#953 QA).
  function uploadReloads(d) {
    return typeof d.records_added === "number" && d.records_added > 0;
  }

  // Inline message: shown in the page beside what the user touched.
  //
  // The element is MOVED next to `anchor` before it is shown. A message that
  // renders in its template position can land hundreds of pixels below the
  // fold on a phone — which looks exactly like the dead browser dialog this
  // replaced, so the position is part of the fix, not decoration. Moving the
  // one element keeps the id stable for anything addressing it.
  // `link` ({href, text}), when given, follows the sentence as a real link.
  function say(anchor, el, text, link) {
    if (anchor && el.previousElementSibling !== anchor) {
      // The move is a remove-then-insert, so the region leaves the
      // accessibility tree even when it was already on screen. Hide it first
      // and announce() brings it back the way it brings back any newly shown
      // region — present and empty before the text arrives.
      el.hidden = true;
      anchor.insertAdjacentElement("afterend", el);
    } else if (!el.hidden && el.textContent === text) {
      // Re-tapping the same closed tile repeats the same sentence, and
      // rewriting a string with itself is not a change anything has to
      // announce. Send it back through the reveal, the way a moved one goes.
      el.hidden = true;
    }
    announce(el, text, () => {
      if (link) {
        const a = document.createElement("a");
        a.href = link.href;
        // A sign-in continues in this tab; a provider's page opens beside it.
        if (!link.sameTab) {
          a.target = "_blank";
          a.rel = "noopener";
        }
        a.className = "open-connect-page";
        a.textContent = link.text;
        el.append(" ", a);
      }
      // Only scrolls if it isn't already fully visible, and only as far as it
      // has to — no jump when the message is already under the user's thumb.
      // Never while a dialog is up: the message is behind the overlay, so the
      // scroll moves nothing the user can see and everything they come back to
      // (#269). Open state is the absence of `hidden` — that attribute is what
      // openDialog() and the consent card toggle.
      if (!document.querySelector(".modal:not([hidden])")) {
        el.scrollIntoView({ block: "nearest" });
      }
    });
  }

  // Scroll a section into view and pulse it — the in-page way to point at the
  // step that has to happen first. The message rides along to the section
  // being scrolled to, or the words explaining the flash end up off-screen in
  // the section the user just left.
  function flashSection(el, msgEl, text) {
    if (!el) { if (msgEl) say(null, msgEl, text); return; }
    if (msgEl) {
      // Moved, so out of the accessibility tree and back in — hidden across
      // the move for the same reason say() hides.
      msgEl.hidden = true;
      el.insertAdjacentElement("afterend", msgEl);
      announce(msgEl, text);
    }
    el.scrollIntoView({ behavior: "smooth", block: "center" });
    el.classList.add("flash");
    setTimeout(() => el.classList.remove("flash"), 1400);
  }

  // Provider picker: one large row per provider, one tap to choose.
  function pickProvider(provs) {
    const rows = $("picker-rows");
    rows.textContent = "";
    const dlg = openDialog($("provider-picker"));
    provs.forEach((p) => {
      const row = document.createElement("button");
      row.type = "button";
      row.className = "picker-row";
      row.dataset.providerId = p.id;
      row.textContent = p.label;   // server-supplied label: text, never markup
      row.addEventListener("click", () => dlg.close(p.id));
      rows.appendChild(row);
    });
    $("picker-cancel").onclick = () => dlg.close(null);
    const first = rows.querySelector(".picker-row");
    if (first) first.focus();
    return dlg.result;
  }

  // Pairing-code card. The visible string and the clipboard string are the
  // same string: if the clipboard is blocked the user copies the selection by
  // hand, and that must not be a different code.
  function showCodeCard(codeString, instructions) {
    const codeEl = $("pair-code");
    const state = $("copy-state");
    codeEl.textContent = codeString;
    $("code-instructions").textContent = instructions;
    state.textContent = "Copy";
    let revert = 0;
    const dlg = openDialog($("code-card"));
    $("copy-code").onclick = async () => {
      // navigator.clipboard is missing or blocked in several in-app browsers
      // (Telegram's among them). Falling back to a selection keeps the flow
      // alive instead of dead-ending on a silent failure.
      clearTimeout(revert);
      try {
        await navigator.clipboard.writeText(codeString);
        // Confirmation is transient; the instruction it replaces is not.
        state.textContent = "Copied ✓";
        revert = setTimeout(() => { state.textContent = "Copy"; }, 1500);
      } catch (err) {
        // This IS the recovery instruction — it stays until the card closes,
        // or it disappears while the user is still pressing and holding.
        selectContents(codeEl);
        state.textContent = "Press and hold to copy";
      }
    };
    $("code-done").onclick = () => dlg.close(null);
    $("code-done").focus();  // never the code itself — that pops the keyboard
    // A pairing code is a short-lived credential; don't leave it in the DOM
    // after the card that needed it is gone. The iMessage instructions quote
    // the code (and the handle), so they have to go with it.
    dlg.result.then(() => {
      clearTimeout(revert);
      codeEl.textContent = "";
      $("code-instructions").textContent = "";
    });
  }

  function selectContents(el) {
    const sel = window.getSelection();
    if (!sel) return;
    const range = document.createRange();
    range.selectNodeContents(el);
    sel.removeAllRanges();
    sel.addRange(range);
  }

  // Poll pending connection cards until active.
  document.querySelectorAll('.conn-card .status-pending').forEach((el) => {
    const card = el.closest(".conn-card");
    const tenant = card.dataset.tenant;
    const msg = card.querySelector(".conn-refresh-msg");
    let saidUnavailable = false;
    const iv = setInterval(async () => {
      const r = await fetch(`/api/connections/${tenant}/poll`);
      const d = await r.json().catch(() => ({}));
      // 503 here means the server could not look, which is not the same as
      // "not here yet". Say so rather than leaving the card spinning on
      // "pending" forever, and keep polling so it clears itself when the
      // record store comes back.
      if (r.status === 503 && d.error === "records_unavailable") {
        announce(msg, d.message);
        saidUnavailable = true;
        return;
      }
      if (!r.ok) return;
      // Only clear what this poller wrote — the refresh flow shares this
      // element and its message must survive.
      if (saidUnavailable) { msg.hidden = true; saidUnavailable = false; }
      // Disconnected (perhaps in another tab): stop and show the real state.
      if (d.status === "active" || d.status === "revoked") {
        clearInterval(iv); location.reload();
      }
    }, 5000);
  });

  // --- refresh an existing connection: check the provider for new records ---
  // Same server endpoint every surface uses, so the consent rules and the
  // "what did we actually pull" reporting can't drift between web and chat.
  document.querySelectorAll(".conn-refresh").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const card = btn.closest(".conn-card");
      const msg = card.querySelector(".conn-refresh-msg");
      // Named apart from the module-scope say(anchor, el, text): this one is
      // card-local and takes only the text.
      const report = (t) => announce(msg, t);
      // Refresh answers with the provider's sign-in page (Fasten, devices):
      // open the window on this tap, as the tiles do (#937). A consent card
      // in between replaces it with one opened on "I agree".
      let page = openBlank();
      btn.disabled = true;
      report("Checking…");
      let res = await post(`/api/connections/${btn.dataset.conn}/refresh`);
      // 428 means this deployment wants consent re-affirmed for the re-pull.
      if (!res.ok && res.d.error === "consent_required") {
        dropBlank(page);
        page = null;
        const agreed = await showConsentCard(() => { page = openBlank(); });
        if (!agreed) { btn.disabled = false; msg.hidden = true; return; }
        res = await post(`/api/connections/${btn.dataset.conn}/refresh`,
                         { consent: true, consent_version: shownConsentVersion });
        if (termsChanged(res)) { dropBlank(page); location.reload(); return; }
      }
      btn.disabled = false;
      if (!res.ok || !res.d.reauth_url) dropBlank(page);
      // `message` first: a coded refusal (records_paused) carries its
      // sentence there, and the code itself is never shown (#856 review).
      if (!res.ok) return report(refusal(res.d,
                                         "Couldn't refresh right now."));
      if (res.d.unsupported) return report(res.d.reason);
      if (res.d.reauth_url) {
        if (!sendTo(page, res.d.reauth_url, null, msg)) return;
        report("Finish signing in to your provider — new records appear here.");
        watchForNewRecords(card, msg);
      }
    });
  });

  // --- upload: paste your own FHIR Bundle into a `direct` connection (#227) ---
  // Every code the engine or CareAgents can return maps to a short,
  // patient-facing sentence. We never surface raw exception text or the
  // internal tenant id — the user only ever sees an actionable message
  // and (when applicable) a support-quotable correlation id.
  const UPLOAD_MSG = {
    payload_too_large:
      "That file is larger than the 5 MB limit — export a smaller range " +
      "or split into smaller bundles.",
    content_type_required:
      "Please upload a FHIR JSON file — check that the filename ends " +
      "in .json.",
    invalid_json:
      "That file can't be read here. Choose the records file your portal " +
      "or app exported; its name ends in .json, not .pdf.",
    invalid_body:
      "We couldn't read the file. Try re-exporting from your provider.",
    not_a_bundle:
      "That file doesn't look like a FHIR Bundle. Export a Bundle from " +
      "your provider or app and try again.",
    invalid_bundle:
      "That FHIR Bundle looks incomplete. Try re-exporting a full " +
      "Bundle from your provider and upload again.",
    too_many_entries:
      "That bundle has more than 500 records. Split it into smaller " +
      "bundles and upload each.",
    wrong_connector_kind:
      "This connection doesn't accept file uploads.",
    unknown_connection:
      "That connection is no longer available. Refresh and try again.",
    legacy_body_selector:
      "Upload was rejected. Please retry — if it repeats, refresh this page.",
    commit_failed:
      "Something went wrong saving the records. Try again in a moment.",
    ingest_failed:
      "The records service couldn't accept this upload. Try again in a " +
      "moment.",
    "sign in":
      "You've been signed out. Reload this page and sign in again.",
    offline:
      "The upload couldn't start. Check your connection and try again.",
    start_failed:
      "The upload couldn't start on our side. Try again in a moment.",
    records_paused:
      "Your records are paused, so new records can't be added right now. " +
      "If you didn't expect this, write to contactus@healthclaw.io.",
  };
  // Failures that may repeat get a way to reach us, and a support code only
  // when the server sent one: a sentence never promises a code it lacks.
  const UPLOAD_SUPPORT = { commit_failed: 1, ingest_failed: 1 };
  const uploadErrorLine = (code, supportCode) =>
    (UPLOAD_MSG[code] || "The upload didn't go through. Try again in a moment.")
    + ((UPLOAD_SUPPORT[code] || !UPLOAD_MSG[code])
      ? (" If it keeps happening, write to contactus@healthclaw.io" +
         (supportCode ? " and quote this code: " + supportCode + "." : "."))
      : "");
  function messageForError(code) { return uploadErrorLine(code, ""); }

  // Reused file input — the current owner card is tracked here.
  const fileInput = $("upload-file");
  let currentUploadCard = null;

  function sayUpload(msg, text, cls) {
    // Class first, text through announce(): the result box is styled while it
    // is still empty, and `:empty` keeps it from drawing until it has words.
    msg.className = "conn-refresh-msg" + (cls ? " " + cls : "");
    announce(msg, text);
  }

  function openPicker(owner) {
    currentUploadCard = owner;
    fileInput.value = "";
    fileInput.click();
  }

  document.querySelectorAll(".conn-upload").forEach((btn) => {
    btn.addEventListener("click", () => {
      openPicker({ card: btn.closest(".conn-card"), btn, conn: btn.dataset.conn });
    });
  });

  // The "Upload a file" tile (shakeout finding 5). Tapping it made an empty
  // card above the fold and never opened the picker, so a person tapped
  // again and got a second card. Now the picker opens inside the tap that
  // agrees to the consent card: phones refuse a picker opened after a
  // network wait. Nothing is created until a file is chosen.
  async function startFileUpload(tile) {
    // An earlier try on this page made the connection and then failed.
    if (tile.dataset.conn) {
      return openPicker({ tile, btn: tile, conn: tile.dataset.conn });
    }
    // The picker opens inside the "I agree" click itself.
    await showConsentCard(() => openPicker({ tile, btn: tile, conn: null }));
  }

  // Send one file to a `direct` connection and say what happened, in one
  // sentence and a style. Never throws.
  async function sendFile(connId, file) {
    const fail = (code, cid) =>
      ({ ok: false, line: uploadErrorLine(code, cid), cls: "form-error" });
    let text;
    try {
      text = await file.text();
    } catch (e) {
      return fail("invalid_body");
    }
    let r, d;
    try {
      r = await fetch(`/api/connections/${connId}/upload`, {
        method: "POST",
        headers: { "Content-Type": "application/fhir+json" },
        body: text,
      });
      d = await r.json().catch(() => ({}));
    } catch (e) {
      return fail("offline");   // the person's signal, not our service
    }
    if (!r.ok) return fail(r.status === 401 ? "sign in" : d.error, d.correlation_id);
    // Success or partial success — show a plain-language summary of
    // what actually landed. When entries failed, surface the unique
    // opaque correlation ids from `errors[]` (never the raw messages
    // or objects — they can carry PHI-shaped SQL fragments) so the
    // user has a support-quotable code per distinct failure.
    // `ingested` also counts documents nothing here can open, so the line
    // leads with `records_added` and the same sentence a refresh uses.
    const ing = d.ingested | 0;
    const skp = d.skipped | 0;
    const fld = d.failed | 0;
    const readable = typeof d.records_added === "number" ? d.records_added : ing;
    const parts = [readableCountLine(readable, d.uncounted_note,
                                     d.documents_added)];
    // Every part is a whole sentence, because the lead is one.
    if (skp) parts.push(`${skp} not saved (unsupported record types).`);
    if (fld) parts.push(`${fld} could not be saved.`);
    if (fld > 0) {
      const codes = Array.from(new Set(
        (d.errors || [])
          .map((e) => e && e.correlation_id)
          .filter(Boolean)));
      if (codes.length) {
        parts.push("Support code" + (codes.length === 1 ? "" : "s")
                   + ": " + codes.join(", ") + ".");
      }
    }
    return { ok: true, reloads: uploadReloads(d), line: parts.join(" "),
             cls: (fld || skp) ? "form-warn" : "form-ok" };
  }

  if (fileInput) {
    fileInput.addEventListener("change", async () => {
      const owner = currentUploadCard;
      currentUploadCard = null;
      const file = fileInput.files && fileInput.files[0];
      if (!owner || !file) return;
      const { card, tile, btn } = owner;
      // A card answers in its own line; the tile, under itself.
      const show = card
        ? (text, cls) => sayUpload(card.querySelector(".conn-refresh-msg"), text, cls)
        : (text) => say(tile, $("connect-msg"), text);
      // Front-line size check so we never send a request we already know
      // will be refused (server enforces the same cap).
      const MAX = 5 * 1024 * 1024;
      if (file.size > MAX) {
        return show(messageForError("payload_too_large"), "form-error");
      }
      btn.disabled = true;
      show("Uploading " + file.name + "…");
      let conn = owner.conn;
      if (!conn) {
        // Consent was given on the card that opened this picker. The server
        // hands back a connection still waiting for a file, if there is one.
        let res;
        try {
          res = await post("/api/connections/direct",
                         { consent: true, consent_version: shownConsentVersion });
        } catch (e) {
          res = null;   // no signal: say so, and leave the tile tappable
        }
        if (!res || !res.ok || !res.d.id) {
          btn.disabled = false;
          // No answer at all is the signal; an answer is our side failing.
          const code = !res ? "offline"
            : res.d.error === "sign in" ? "sign in" : "start_failed";
          return show((res && res.d.message) || messageForError(code),
                      "form-error");
        }
        conn = tile.dataset.conn = res.d.id;
      }
      const out = await sendFile(conn, file);
      btn.disabled = false;
      if (!card) {
        // The new card is drawn by the reload; the sentence rides along.
        return out.reloads ? carryNotice(out.line) : show(out.line, out.cls);
      }
      // Reload so the card is redrawn from the server with its new count
      // and the agent picker sees it. The sentence rides across the
      // reload (carryNotice, #847), so it is never shown beside a card
      // that still says "No records yet". An upload that added none keeps
      // its message on screen (#953 QA).
      if (out.reloads) return carryNotice(out.line);
      show(out.line, out.cls);
    });
  }

  // --- what the last action did, across its reload (#847) ---
  // Delete and disconnect reload the hub so every card is redrawn from the
  // server, and the reload threw away the one sentence saying what happened.
  // The sentence rides through sessionStorage, which only this tab reads;
  // it holds a count and a sentence, never a record. Storage that is
  // blocked (private mode, some in-app browsers) costs only the sentence.
  const NOTICE_KEY = "careagents.hubNotice";
  function carryNotice(text) {
    try { if (text) sessionStorage.setItem(NOTICE_KEY, text); } catch (e) { /* reload anyway */ }
    // The reload would otherwise restore the scroll position of the card
    // that was tapped, far below the notice (seen in the 375px walk).
    try { history.scrollRestoration = "manual"; } catch (e) { /* older browsers */ }
    location.reload();
  }
  (function showCarriedNotice() {
    const el = $("hub-notice");
    if (!el) return;
    let text = null;
    try {
      text = sessionStorage.getItem(NOTICE_KEY);
      sessionStorage.removeItem(NOTICE_KEY);
    } catch (e) { text = null; }
    if (text) announce(el, text, () => el.scrollIntoView({ block: "center" }));
  })();

  // --- disconnect: ask first, stop new records, keep what's already here ---
  function askToDisconnect(label, readers) {
    $("disconnect-name").textContent = label;   // the person's label: text only
    // A disconnected connection is no longer a way to its requests (#215),
    // so an assistant reading it keeps its chat but loses its approvals.
    const who = $("disconnect-readers");
    who.textContent = readers
      ? readers + " reads these records. It can still answer questions " +
        "about them, but anything it prepares can't be approved."
      : "";
    who.hidden = !readers;
    const dlg = openDialog($("disconnect-modal"));
    $("disconnect-confirm").onclick = () => dlg.close(true);
    $("disconnect-cancel").onclick = () => dlg.close(false);
    $("disconnect-cancel").focus();
    return dlg.result;
  }
  document.querySelectorAll(".conn-disconnect").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const card = btn.closest(".conn-card");
      const msg = card.querySelector(".conn-refresh-msg");
      if (!(await askToDisconnect(btn.dataset.label || "these records",
                                  btn.dataset.readers || ""))) return;
      btn.disabled = true;
      const res = await post(`/api/connections/${btn.dataset.conn}/disconnect`);
      if (!res.ok) {
        btn.disabled = false;
        announce(msg, refusal(res.d, "Couldn't disconnect."));
        return;
      }
      carryNotice(res.d.message || "Disconnected.");
    });
  });

  // --- delete: purge the records themselves ---
  // Typed confirmation rather than a one-tap OK: deletion is irreversible and
  // the patient should not be able to do it by reflex.
  document.querySelectorAll(".conn-delete").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const card = btn.closest(".conn-card");
      const msg = card.querySelector(".conn-refresh-msg");
      // Whose records go, once someone the holder cares for is here (#951):
      // "Sample records (Mom's records)". Text only, never markup.
      const label = btn.dataset.label || "these records";
      const agreed = await askToDelete(
        btn.dataset.whose ? label + " (" + btn.dataset.whose + ")" : label,
        btn.dataset.readers || "", btn.dataset.leaves || "");
      if (!agreed) return;

      btn.disabled = true;
      announce(msg, "Deleting…");
      // The typed word goes with the request: the server checks it too.
      const r = await fetch(`/api/connections/${btn.dataset.conn}`, {
        method: "DELETE", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ confirm: "DELETE" }) });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) {
        btn.disabled = false;
        // Never imply a partial wipe — and never assert a whole one either
        // way. This fallback said "Your records were not deleted", which the
        // server itself can no longer say: a purge that ran and lost its
        // answer reaches here too. Announced, not just set, so the live
        // region reads it (#590).
        announce(msg, d.message ||
          "We couldn't confirm your records were deleted.");
        return;
      }
      // The count the consent box promises, shown after the reload (#847).
      carryNotice(d.message || "Your records were deleted.");
    });
  });

  // --- delete the account itself (#554): the same typed gate, then the
  // server purges every connection before the row goes. ---
  const acctBtn = $("account-delete");
  if (acctBtn) acctBtn.addEventListener("click", async () => {
    const msg = $("account-msg");
    // settings.html renders the account wording; there is no label to fill.
    const agreed = await askToDelete();
    if (!agreed) return;
    acctBtn.disabled = true;
    announce(msg, "Deleting…");
    const r = await fetch("/api/account/delete", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ confirm: "DELETE" }) });
    const d = await r.json().catch(() => ({}));
    if (!r.ok) {
      acctBtn.disabled = false;
      announce(msg, d.message || "We couldn't confirm your records were deleted.");
      return;
    }
    // replace, not assign: Back must not return to the settings of an
    // account that is gone (#884 G7).
    location.replace("/?deleted=1");
  });

  // The word, in any case, with the whitespace trimmed: phones capitalise
  // the first letter, and "Delete" is plainly the person agreeing.
  const deleteTyped = (v) => v.trim().toUpperCase() === "DELETE";

  // Resolves true only after the patient types DELETE. Two gates on
  // purpose: the button ships disabled and is only enabled on a match,
  // and the click handler checks the value again — so a future markup change
  // that drops `disabled` still can't turn this into a one-tap delete.
  function askToDelete(label, readers, leaves) {
    const input = $("delete-input");
    const ok = $("delete-confirm");
    const named = $("delete-label");
    if (named) named.textContent = label;
    // Deleting a connection deletes the assistants that read it. Said
    // before the tap, by name (#853). Absent on the account page.
    const who = $("delete-readers");
    if (who) {
      who.textContent = readers
        ? readers + " reads these records and will be deleted too."
        : "";
      who.hidden = !readers;
    }
    // The only records of someone the holder cares for: deleting them
    // takes that person off the hub too, said before the tap (FHI-45).
    const gone = $("delete-leaves");
    if (gone) {
      gone.textContent = leaves || "";
      gone.hidden = !leaves;
    }
    input.value = "";
    ok.disabled = true;
    const dlg = openDialog($("delete-modal"));
    // A third gate when the page came from the email link: the code
    // sign-in the server requires, done in the dialog (codeGate).
    const gate = codeGate(() => input.oninput());
    input.oninput = () => {
      ok.disabled = !deleteTyped(input.value);
      if (gate && !gate.done()) ok.disabled = true;
    };
    ok.onclick = () => { if (deleteTyped(input.value)) dlg.close(true); };
    if (gate) {
      const typed = ok.onclick;
      ok.onclick = () => { if (gate.done()) typed(); };
    }
    // Enter goes through the same check; there is no form here to submit.
    input.onkeydown = (e) => { if (e.key === "Enter") ok.onclick(); };
    $("delete-cancel").onclick = () => dlg.close(false);
    input.focus();
    return dlg.result;
  }

  // Deleting the account needs a code sign-in once the page was opened by
  // the link in our email (the server's full_sign_in_required). The dialog
  // does it in place (_delete_modal.html), to the account's own address,
  // so the delete is never a dead end. The server still decides: this only
  // gets the person to the sign-in it asks for. Text only, never markup.
  let codeDone = false;
  // The resend countdown: one for the page, so reopening the dialog never
  // leaves an earlier one running against the same button.
  let tick = null;
  function codeGate(onDone) {
    const step = $("delete-code-step");
    if (!step) return null;
    const email = step.dataset.email || "";
    const why = $("delete-code-why");
    const entry = $("delete-code-entry");
    const send = $("delete-code-send");
    const note = $("delete-code-note");
    const err = $("delete-code-err");
    const oops = (m) => { err.textContent = m; err.hidden = false; };
    const finished = () => {
      why.textContent = "That's you. Now type delete below to finish.";
      send.hidden = true;
      entry.hidden = true;
      err.hidden = true;
    };
    if (codeDone) finished();
    send.onclick = async () => {
      err.hidden = true;
      send.disabled = true;
      const res = await post("/api/auth/email", { email });
      send.disabled = false;
      if (!res.ok) {
        return oops(refusal(res.d, "We couldn't send a code. Please try again."));
      }
      // Only `true` is a send we saw (#262, #220), as on the sign-in page.
      let lede;
      if (res.d.sent === true) {
        lede = "We sent an 8-digit code to " + email + ".";
      } else if (res.d.sent === false) {
        lede = "We sent a code moments ago to " + email + ".";
      } else {
        lede = res.d.notice ||
          "We couldn't confirm the code reached " + email + ".";
      }
      entry.hidden = false;
      // The resend wait first, counted down as on /auth, then the way to a
      // new code: not "Send a new code" the moment one went out (10-20
      // patient walk). The server's wait, or its resend cooldown.
      send.hidden = true;
      send.textContent = "Send a new code";
      countdown(res.d.sent === false ? res.d.retry_after
        : step.dataset.resendWait, lede);
      $("delete-code").focus();
    };
    function countdown(seconds, lede) {
      clearInterval(tick);
      let left = Math.max(0, Math.ceil(Number(seconds) || 0));
      const say = () => {
        note.textContent = lede + " " + (left > 0
          ? `Check your inbox and spam folder. You can request a new one in ${left} seconds.`
          : "Check your inbox and spam folder. You can ask for a new code now.");
        send.hidden = left > 0;
      };
      say();
      if (left <= 0) return;
      tick = setInterval(() => {
        left -= 1;
        say();
        if (left <= 0) clearInterval(tick);
      }, 1000);
    }
    $("delete-code-check").onclick = async () => {
      err.hidden = true;
      const res = await post("/api/auth/verify",
        { email, code: $("delete-code").value.trim() });
      if (!res.ok) {
        // A wrong or used-up code: the way to a new one, as on /auth.
        clearInterval(tick);
        send.hidden = false;
        return oops(refusal(res.d, "That code is wrong or expired."));
      }
      clearInterval(tick);
      codeDone = true;
      finished();
      onDone();
    };
    return { done: () => codeDone };
  }

  // After a re-authorization, poll until the provider delivers, then report
  // the growth the server measured against the pre-refresh baseline.
  function watchForNewRecords(card, msg) {
    const tenant = card.dataset.tenant;
    let ticks = 0;
    const iv = setInterval(async () => {
      if (++ticks > 60) return clearInterval(iv);  // ~5 min, then stop quietly
      const r = await fetch(`/api/connections/${tenant}/poll`);
      const d = await r.json().catch(() => ({}));
      // Same distinction as the pending poller: an unreachable record store
      // is reported, never rendered as "nothing new yet".
      if (r.status === 503 && d.error === "records_unavailable") {
        announce(msg, d.message);
        return;
      }
      if (!r.ok) return;
      if (typeof d.new_records !== "number") return;
      // Four outcomes, not two. Gating the whole render on new_records > 0
      // dropped the case where a refresh delivers only documents: the page
      // said nothing, which a person cannot tell from a sync that did
      // nothing (#226). `uncounted_note` is a complete sentence the server
      // sends only when it established something worth saying.
      if (d.new_records === 0 && !d.uncounted_note) return;   // genuinely quiet
      announce(msg, readableCountLine(d.new_records, d.uncounted_note));
      // Only a readable record ends the watch. The document-only and
      // could-not-check messages are interim: readable records may still
      // land, and the message should upgrade rather than freeze.
      if (d.new_records > 0) clearInterval(iv);
    }, 5000);
  }

  // --- waiting for you (spec section 3) ---
  // "Checking" until the count answers. A failed or malformed answer says
  // so; it is never rendered as zero (#215, #403).
  const waiting = $("waiting");
  const requests = (n) => n + (n === 1 ? " request" : " requests");
  // A queue whose assistant was deleted has no page to open yet: say how
  // to reach it instead of linking nowhere. Names are the person's own
  // words, so they go in as text, never markup.
  // With an assistant on other records, the one Chat button opens a chat
  // that cannot see these requests: the step is to switch it (#847).
  // A queue says whose records it is when they are not the holder's own
  // (spec section 5): "Juniper (Mom's records)". Text only, like every name.
  const orphanLine = (q) => requests(q.count) + " waiting on " + q.name +
    (q.whose ? " (" + q.whose + ")" : "") + ". " +
    (q.has_assistant
      ? "To review " + (q.count === 1 ? "it" : "them") + ", switch your " +
        "assistant to " + q.name + ": More, then Change records."
      : "Start a chat to review " + (q.count === 1 ? "it" : "them") + ".");

  // What became of requests already answered (#847). Before this, an
  // approval that finished left the band at "Nothing yet" with no way to the
  // result, and one that failed vanished. Each line says what happened and,
  // where there is one, the next step. Labels and names go in as text.
  // The one contact address (#856), linked by showRecent.
  const SUPPORT = "Email " + CONTACT + " to check.";
  const recentLine = (r) => {
    // Whose, when not the holder's own (patient test on #952).
    const what = r.label + (r.whose ? " (" + r.whose + ")" : "") +
      (r.to ? " to " + r.to : "") + ": ";
    // A form with its PDF is "ready": it went nowhere, it waits for the
    // person to save, print or send it (#853).
    if (r.state === "done") return { text: what + (r.link ? "Ready." : "Done."),
      link: r.link ? { href: r.link, text: "Open the PDF", away: true } : null };
    if (r.state === "failed") return { text: what + "Didn't finish.",
      link: r.chat ? { href: r.chat, text: "Ask " + r.agent_name + " to try again" } : null,
      after: r.chat ? ""
        : r.has_assistant
          ? " To try again, switch your assistant to " + r.records +
            ": More, then Change records."
          : " Start a chat to try again." };
    if (r.state === "in_progress") return { text: what + "In progress." };
    if (r.state === "needs_review") return { text: what +
      "Didn't finish. We couldn't confirm it went through. " + SUPPORT };
    if (r.state === "unknown") return { text: what +
      "Didn't finish. It may have gone out, so it won't be sent again. " + SUPPORT };
    return null;
  };
  function showRecent(d) {
    if (d.recent_unavailable) {
      const p = document.createElement("p");
      p.className = "recent-note";
      p.textContent = "Couldn't check what happened to earlier requests.";
      waiting.appendChild(p);
      return;
    }
    if (!Array.isArray(d.recent) || !d.recent.length) return;
    const head = document.createElement("h3");
    head.className = "recent-head";
    head.textContent = "Recently";
    const list = document.createElement("ul");
    list.className = "recent-list";
    d.recent.forEach((r) => {
      const line = recentLine(r);
      if (!line) return;
      const li = document.createElement("li");
      li.textContent = line.text;
      linkContact(li);   // before any link below: it rewrites the text
      if (line.link && /^(https?:\/\/|\/)/.test(line.link.href)) {
        const a = document.createElement("a");
        a.href = line.link.href;
        a.textContent = line.link.text;
        if (line.link.away) { a.target = "_blank"; a.rel = "noopener"; }
        li.append(" ", a);
      }
      if (line.after) li.append(line.after);
      list.appendChild(li);
    });
    if (list.children.length) waiting.append(head, list);
  }

  function showWaiting(state, d) {
    const line = waiting.querySelector(".waiting-line");
    waiting.dataset.state = state;
    if (state === "fail") { line.textContent = "Couldn't check for requests."; return; }
    showRecent(d);
    if (state === "none") {
      // "Nothing yet" above a list of finished requests reads as though
      // they never happened.
      line.textContent = Array.isArray(d.recent) && d.recent.length
        ? "Nothing waiting for you now."
        : "Nothing yet. Anything your assistant prepares, " +
          "like a form or a reminder, waits here for your OK.";
      return;
    }
    // The approvals page reads one assistant's records, so each assistant
    // with something waiting is its own link. One queue reads as one line.
    const queues = Array.isArray(d.queues) && d.queues.length
      ? d.queues : [{ href: d.href, count: d.count }];
    if (queues.length === 1) {
      if (!queues[0].href) { line.textContent = orphanLine(queues[0]); return; }
      const a = document.createElement("a");
      a.href = queues[0].href;
      a.textContent = requests(d.count) + " waiting for your approval" +
        (queues[0].whose ? " on " + queues[0].whose : "");
      line.replaceChildren(a);
      return;
    }
    line.textContent = requests(d.count) + " waiting for your approval:";
    const list = document.createElement("ul");
    list.className = "waiting-queues";
    queues.forEach((q) => {
      const li = document.createElement("li");
      if (q.href) {
        const a = document.createElement("a");
        a.href = q.href;
        a.textContent = q.name + (q.whose ? " (" + q.whose + ")" : "") +
          ": " + requests(q.count);
        li.appendChild(a);
      } else {
        li.textContent = orphanLine(q);
      }
      list.appendChild(li);
    });
    line.after(list);
  }
  if (waiting) {
    fetch("/api/approvals/count").then(async (r) => {
      const d = await r.json().catch(() => ({}));
      if (!r.ok || typeof d.count !== "number") return showWaiting("fail", d);
      showWaiting(d.count > 0 ? "pending" : "none", d);
    }).catch(() => showWaiting("fail", {}));
  }

  // --- switch to your records (spec section 5) ---
  const sw = $("switch-prompt");
  if (sw) {
    const answer = async (a) => {
      const res = await post("/api/hub/switch-prompt", {
        answer: a, agent_id: sw.dataset.agent, connection_id: sw.dataset.conn });
      if (!res.ok) return announce($("switch-msg"), "That didn't work. Try again.");
      location.reload();
    };
    $("switch-yes").addEventListener("click", () => answer("switch"));
    $("switch-later").addEventListener("click", () => answer("later"));
  }

  // --- your assistant: start, rename, change records, delete ---
  // Start a chat: an account with records and no assistant (its first one
  // was deleted) gets one with the first-run defaults. The server checks
  // the connection is this account's, as for any new assistant.
  const startChat = $("start-chat");
  if (startChat) startChat.addEventListener("click", async () => {
    startChat.disabled = true;
    const res = await post("/api/agents", {
      name: "Juniper", persona: "calm", connection_id: startChat.dataset.conn });
    if (res.ok) { location.href = "/chat?agent=" + res.d.id; return; }
    startChat.disabled = false;
    announce($("start-chat-msg"), "Couldn't start a chat. Refresh and try again.");
  });

  const agentMsg = (btn) => btn.closest(".agent-card").querySelector(".agent-msg");

  function askForName(current) {
    const input = $("rename-input");
    input.value = current || "";
    const dlg = openDialog($("rename-modal"));
    $("rename-save").onclick = () => dlg.close(input.value.trim() || null);
    input.onkeydown = (e) => { if (e.key === "Enter") $("rename-save").onclick(); };
    $("rename-cancel").onclick = () => dlg.close(null);
    input.focus();
    return dlg.result;
  }
  document.querySelectorAll(".agent-rename").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const name = await askForName(btn.dataset.name);
      if (!name) return;
      const res = await post(`/api/agents/${btn.dataset.agent}/rename`, { name });
      if (!res.ok) return announce(agentMsg(btn), refusal(res.d, "Couldn't rename."));
      location.reload();
    });
  });

  let moveChoices = [];
  try { moveChoices = JSON.parse(($("agents") && $("agents").dataset.records) || "[]"); }
  catch (e) { moveChoices = []; }
  // A card carries its own person's records (spec section 9); the list on
  // #agents is the holder's, for a card that carries none.
  function pickRecords(currentId, own) {
    let choices = moveChoices;
    try { if (own) choices = JSON.parse(own); } catch (e) { choices = moveChoices; }
    const rows = $("records-rows");
    rows.textContent = "";
    const dlg = openDialog($("records-picker"));
    choices.filter((c) => c.id !== currentId).forEach((c) => {
      const row = document.createElement("button");
      row.type = "button";
      row.className = "picker-row";
      const name = document.createElement("span");
      name.textContent = c.label;   // server-supplied label: text, never markup
      if (c.note) {   // two records share this name: when each was added
        const note = document.createElement("span");
        note.className = "picker-row-note";
        note.textContent = c.note;
        name.append(" ", note);
      }
      row.appendChild(name);
      row.addEventListener("click", () => dlg.close(c.id));
      rows.appendChild(row);
    });
    $("records-cancel").onclick = () => dlg.close(null);
    const first = rows.querySelector(".picker-row");
    if (first) first.focus();
    return dlg.result;
  }
  document.querySelectorAll(".agent-move").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const conn = await pickRecords(btn.dataset.conn, btn.dataset.records);
      if (!conn) return;
      const res = await post(`/api/agents/${btn.dataset.agent}/connection`,
                             { connection_id: conn });
      if (!res.ok) {
        return announce(agentMsg(btn), "Those records aren't available. Refresh and try again.");
      }
      location.reload();
    });
  });

  function askToRemoveAgent(name) {
    $("agent-delete-name").textContent = name;
    const dlg = openDialog($("agent-delete-modal"));
    $("agent-delete-confirm").onclick = () => dlg.close(true);
    $("agent-delete-cancel").onclick = () => dlg.close(false);
    $("agent-delete-cancel").focus();
    return dlg.result;
  }
  // Remove: an older account's extra assistant only (owner decision D5).
  // The primary's card has no button.
  document.querySelectorAll(".agent-remove").forEach((btn) => {
    btn.addEventListener("click", async () => {
      if (!(await askToRemoveAgent(btn.dataset.name))) return;
      const r = await fetch(`/api/agents/${btn.dataset.agent}`, { method: "DELETE" });
      if (!r.ok) return announce(agentMsg(btn), "Couldn't remove. Try again.");
      location.reload();
    });
  });

  // --- someone you care for (spec section 6), made-up records only ---
  // The server checks the relationship and the 24-character nickname; this
  // only stops an empty choice before the round trip.
  const addPerson = $("add-person-form");
  // A pick answers "Choose who they are to you.", so the line goes now.
  if (addPerson) addPerson.addEventListener("change", (e) => {
    if (e.target.name === "relationship") $("add-person-msg").hidden = true;
  });
  if (addPerson) addPerson.addEventListener("submit", async (e) => {
    e.preventDefault();
    const picked = addPerson.querySelector('input[name="relationship"]:checked');
    if (!picked) return announce($("add-person-msg"), "Choose who they are to you.");
    const nickname = $("add-person-nickname").value.trim();
    const submit = addPerson.querySelector('button[type="submit"]');
    submit.disabled = true;
    const res = await post("/api/people", nickname
      ? { relationship: picked.value, nickname } : { relationship: picked.value });
    if (res.ok) { location.reload(); return; }
    submit.disabled = false;
    announce($("add-person-msg"), refusal(res.d, "Couldn't add them. Try again."));
  });

  // --- iMessage surface (settings page) ---
  // The page names the assistant to bind on the tile itself: settings has
  // no assistant cards to read one from.
  const im = $("im-surface");
  if (im) im.addEventListener("click", async () => {
    $("surfaces-msg").hidden = true;
    $("surfaces-msg").classList.remove("is-ok");
    const agentId = im.dataset.agent;
    if (!agentId) {
      return say(im, $("surfaces-msg"),
        "Start a chat with your assistant first, then connect iMessage.");
    }
    const res = await post("/api/surfaces/imessage", { agent_id: agentId });
    if (!res.ok) return say(im, $("surfaces-msg"), refusal(res.d, "That didn't work."));
    $("im-state").textContent = "pending — text to finish";
    // iMessage needs the whole "care <code>" line as the text body.
    showCodeCard("care " + res.d.code, res.d.instructions || "Text this code to connect:");
  });
  // Disconnect, one phone per tile: its texts stop reaching the assistant.
  // Texting again later sends a fresh sign-in link. Success is said in the
  // calm style; only a failure uses the error colour.
  document.querySelectorAll(".im-disconnect").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const tile = btn.closest(".surface");
      const msg = $("surfaces-msg");
      btn.disabled = true;
      const res = await post("/api/surfaces/imessage/disconnect",
                             { surface_id: btn.dataset.surface });
      if (!res.ok) {
        btn.disabled = false;
        msg.classList.remove("is-ok");
        return say(tile, msg, "Couldn't disconnect. Try again.");
      }
      btn.remove();
      tile.classList.remove("on");
      tile.querySelector(".im-state").textContent = "disconnected";
      msg.classList.add("is-ok");
      say(tile, msg,
        "Disconnected. Texts from that phone won't reach your assistant.");
    });
  });
  // --- grants: revoke a consent given to a third-party agent (spec §13.4) ---
  // HealthClaw is asked first; the card changes only on its yes, and a
  // failure is announced on the card's live region, never assumed away.
  document.querySelectorAll(".grant-revoke").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const card = btn.closest(".grant-card");
      const msg = card && card.querySelector(".grant-msg");
      btn.disabled = true;
      const res = await post(`/api/grants/${btn.dataset.grant}/revoke`, {});
      if (res.ok && res.d.revoked) {
        btn.remove();
        const status = card && card.querySelector(".status");
        if (status) { status.textContent = "revoked"; status.className = "status status-revoked"; }
      } else {
        btn.disabled = false;
        if (msg) announce(msg, refusal(res.d, "That didn't work."));
      }
    });
  });
})();
