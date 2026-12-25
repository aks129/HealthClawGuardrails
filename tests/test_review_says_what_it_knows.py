"""The approval page must never report an unknown outcome as a rejection.

#220 and #416 established the three-answer contract for a clinical approval:

    confirmed True   the engine confirmed it
    confirmed False  nothing was sent; retrying is safe
    confirmed None   the engine never answered; it MAY have run

`careagents/app.py` gets this right and answers 502 with `confirmed: null`
and a `message` explaining the uncertainty.

The page then threw it away. Its submit handler read:

    gateMsg.textContent = res.b.error || 'Submission rejected.';

The 502 body carries `message`, not `error`. So the one outcome the backend
took two issues to model honestly rendered to the patient as the words
"Submission rejected." — a definite failure, for an approval that may
already have executed. Told their approval was rejected, a reasonable person
approves again. That is the double-send #416 exists to prevent, reintroduced
in the last four lines of the journey.

#419 filed the other half: the message told the patient to "check the
request's status first", and nothing in CareAgents let them do that. The
status endpoint existed with no caller.

These tests cover both, and the third defect found alongside them: the shell
never defined `.alert-success`, so the happy path rendered unstyled.
"""

from __future__ import annotations

import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
TEMPLATES = ROOT / "templates"
#: All three relayed pages share one submit/decline handler
#: (templates/_review_handlers.html); every guard below runs over each page
#: with that include inlined, so none can drift from the others.
PAGES = ("action_review.html", "action_approve.html",
         "action_review_blocked.html")
SHELL = TEMPLATES / "review_base.html"


def _with_includes(name: str) -> str:
    raw = (TEMPLATES / name).read_text(encoding="utf-8")
    return re.sub(r'{%\s*include\s+"([^"]+)"\s*%}',
                  lambda m: (TEMPLATES / m.group(1)).read_text(encoding="utf-8"),
                  raw)


@pytest.fixture(scope="module", params=PAGES)
def page(request) -> str:
    return _with_includes(request.param)


@pytest.fixture(scope="module")
def shell() -> str:
    return SHELL.read_text(encoding="utf-8")


def _submit_handler(page: str) -> str:
    """The body of the fetch().then() that renders the submit response."""
    start = page.index("form.addEventListener('submit'")
    return page[start:page.index("evaluate();", start)]


def _code_only(js: str) -> str:
    """Strip `//` comments.

    The guards below look for strings the page must not PRINT. A comment
    quoting the old wording to explain why it was removed is documentation,
    not a defect, and the first version of this file went red on its own
    explanation. Scan what runs.
    """
    return "\n".join(re.sub(r"//.*$", "", line) for line in js.splitlines())


def _as_printed(js: str) -> str:
    """Comment-stripped code with JS string concatenation joined up.

    The forbidden-claims guards below compare banned sentences against the
    source with `in`. Every message in this page is built the same way —

        gateMsg.textContent =
          'We could not tell what happened to your approval, so we ' +
          'cannot say whether it went through.';

    — so a banned sentence written in the page's own idiom is never a
    substring of the source, and both guards were green against every
    mutation that split one. Measured (QA, final stack review): a literal
    `'nothing was sent'` was caught; `'Nothing was ' + 'sent.'` and a
    three-line `'Your approval is ' + 'recorded and it did not ' + 'go
    through.'` were both MISSED, by the case-sensitive guard and the
    case-insensitive one alike. That is a control whose only enforcement was
    its own description, which is what docs/2026-08-02-retro.md is about.

    Collapsing `' + '` is exactly and only string concatenation, so this
    joins nothing a reader would not read as one sentence. Whitespace is
    normalised afterwards so a claim broken across lines inside one literal
    is caught too.
    """
    joined = re.sub(r"['\"]\s*\+\s*['\"]", "", _code_only(js))
    return re.sub(r"\s+", " ", joined)


def test_there_is_a_submit_handler_to_examine(page):
    """A pass over a handler that no longer exists is not a pass."""
    body = _submit_handler(page)
    assert "fetch(" in body and "gateMsg" in body, "the submit handler moved"


# --- the severe one: unknown must not render as rejected -------------------

def test_the_failure_branch_renders_the_message_the_server_sent(page):
    """MUTATION: drop `res.b.message` from the fallback chain -> red.

    The 502 body sets `message`. Reading only `error` fell through to the
    literal string below.
    """
    body = _code_only(_submit_handler(page))
    # Presence anywhere is not enough: `res.b.message` also appears in the
    # confirmed-null branch, so the first version of this guard stayed green
    # when the failure branch was reverted to reading `error` alone. Pin the
    # ORDER of the fallback chain instead.
    assert re.search(r"res\.b\.message\s*\|\|\s*res\.b\.error", body), (
        "the failure branch does not fall back through `message` before "
        "`error`; `message` is the field the server uses when it has "
        "something specific to say")


def test_no_branch_can_call_an_unknown_outcome_a_rejection(page):
    """MUTATION: restore `'Submission rejected.'` as an unguarded fallback -> red.

    A fallback string is fine. A fallback string that asserts an OUTCOME is
    not, because it fires exactly when the server declined to assert one.

    Scans `_as_printed`, not the raw source: every sentence on this page is
    assembled from concatenated fragments, so `in` against the source read
    as coverage while catching only a claim nobody would write that way.
    """
    body = _as_printed(_submit_handler(page))
    for claim in ("Submission rejected", "was rejected", "did not go through",
                  "nothing was sent"):
        assert claim not in body, (
            f"the page can print {claim!r} without knowing it. On a 502 the "
            f"server said `confirmed: null` on purpose; the page must not "
            f"convert that into a definite failure.")


def test_the_unconfirmed_case_is_handled_separately_from_a_plain_error(page):
    """null is a third answer, not a flavour of false.

    MUTATION: delete the `confirmed === null` branch -> red.
    """
    body = _code_only(_submit_handler(page))
    assert re.search(r"if\s*\(\s*res\.b\.confirmed\s*===\s*null\s*\)", body), (
        "no branch distinguishes `confirmed: null` from an ordinary failure, "
        "so the three-answer contract collapses back to two")


# --- #419: every instruction must be one the patient can carry out ---------

def test_the_page_can_actually_check_the_status_it_talks_about(page):
    """The filed defect. The copy said "check the request's status first"
    and `form_status` had no caller anywhere in CareAgents.

    MUTATION: remove the status fetch -> red.
    """
    body = _code_only(_submit_handler(page))
    assert "/api/form/" in body, (
        "nothing on this page calls the status endpoint, so an instruction "
        "to check the status has no destination (#419)")


def test_the_status_call_passes_the_agent_the_endpoint_requires(page):
    """`form_status` 404s without ?agent=. A call that always 404s is not a
    status surface, it is a status-shaped hole.

    MUTATION: drop the agent query parameter -> red.
    """
    body = _code_only(_submit_handler(page))
    call = body[body.index("/api/form/"):]
    assert "agent=" in call[:400], (
        "the status call omits ?agent=, which form_status requires; it would "
        "404 every time and look like 'no status available'")


def test_the_page_does_not_instruct_an_action_with_no_destination(page):
    """The general form of #419, as a property of the whole page.

    Any imperative pointing the patient somewhere must correspond to
    something on the page. This is deliberately narrow: it checks the
    specific instruction that shipped, not English generally.

    MUTATION: reinstate the copy without adding the status call -> red.
    """
    body = _submit_handler(page)
    instructs_lookup = "check the request's status" in body.lower()
    if instructs_lookup:
        assert "/api/form/" in body, (
            "the page tells the patient to check the status and provides no "
            "way to do it")


# --- the third defect, found alongside -------------------------------------

def test_every_class_the_javascript_assigns_is_defined_by_the_shell(page, shell):
    """The class-coverage guard read the HTML and not the script.

    `gateMsg.className = 'alert alert-success'` is set from JS on the happy
    path, and `.alert-success` was never defined in the self-contained shell,
    so a successful approval rendered unstyled. The existing guard could not
    see it because the class name appears only inside a string literal.

    MUTATION: delete `.alert-success` from review_base.html -> red.
    """
    assigned = set()
    for m in re.finditer(r"""className\s*=\s*['"]([^'"]+)['"]""", page):
        assigned.update(m.group(1).split())
    # Ternaries assign from either arm: className = ok ? 'a b' : 'c d'
    for m in re.finditer(r"""className\s*=\s*[^;]*?\?\s*['"]([^'"]+)['"]\s*:\s*['"]([^'"]+)['"]""", page):
        assigned.update(m.group(1).split())
        assigned.update(m.group(2).split())

    assert assigned, "no JS-assigned classes found; the guard is looking at nothing"

    defined = set(re.findall(r"\.([a-zA-Z][\w-]*)\s*(?:,|\{)", shell))
    missing = sorted(c for c in assigned if c not in defined)
    assert not missing, (
        f"the script assigns classes the shell never defines: {missing}. "
        f"The relayed page loads no other stylesheet, so these render as "
        f"nothing at all.")


# --- #528 follow-on: the answers the page could receive but never rendered --
#
# PR #550 sealed the payload once a confirmation exists, and its QA follow-up
# made a resubmitted review answer 409 instead of raising the seal out of the
# handler as a Werkzeug HTML 500. That fixed the server half. The page still
# had two holes on the client half:
#
#   - `r.json()` had no `.catch`, so ANY non-JSON body — the HTML 500 that
#     started this, a gateway's own 502 page — rejected the promise and the
#     whole chain went silent. Nothing rendered and the button stayed
#     enabled, which is the invitation to double-tap that produced the error.
#     The 409 closed one cause of an unreadable body; it did not close the
#     branch.
#   - the 409 itself fell into the generic failure arm and rendered red, with
#     the button still enabled. A red failure for a request that WAS approved
#     is the #416 shape one status code over: told it failed, a reasonable
#     person approves again.
#
# The same template is what a CareAgents patient sees — careagents/app.py
# review() proxies it and rewrites only the submit URL, and review_submit()
# relays a 409 verbatim because _answered_about_data(409) is true. So these
# guard both surfaces.


def _block(js: str, anchor: str) -> str:
    """The brace-matched `{...}` block following `anchor`.

    Run this over COMMENT-STRIPPED code: a `{` inside the paragraph
    explaining a branch would otherwise unbalance the count. No string
    literal in this handler contains a brace.
    """
    start = js.index(anchor)
    open_at = js.index("{", start)
    depth = 0
    for i in range(open_at, len(js)):
        if js[i] == "{":
            depth += 1
        elif js[i] == "}":
            depth -= 1
            if depth == 0:
                return js[open_at:i + 1]
    raise AssertionError(f"unbalanced block after {anchor!r}")


def _condition(js: str, anchor: str) -> str:
    """The text from `anchor` to the `{` that opens its branch.

    `_block` returns the branch BODY, so a guard about what a branch is keyed
    ON has to read this instead — two of these guards were written against
    `_block` first and passed nothing, because the condition is not in it.
    """
    start = js.index(anchor)
    return js[start:js.index("{", start)]


def test_the_json_parse_has_a_catch(page):
    """MUTATION: delete the `.catch` after `r.json()` -> red.

    Scoped to the parse itself. `checkStatus` has its own `.catch` further
    down the same handler, and a guard that searched the whole body stayed
    green with this one deleted.
    """
    body = _code_only(_submit_handler(page))
    parse = body[body.index("r.json()"):body.index(".then(function (res)")]
    assert ".catch(" in parse, (
        "the response parse has no .catch, so a body that is not JSON "
        "rejects the promise and nothing renders at all — the button stays "
        "enabled on a request that may already have run")


def test_an_unreadable_body_leaves_the_button_disabled(page):
    """MUTATION: drop `btn.disabled = true` from the unreadable branch -> red.

    We could not read the answer, so we do not know whether the approval ran.
    Re-arming Approve there is exactly the double-send #416 exists to prevent.
    """
    block = _block(_code_only(_submit_handler(page)), "!res.readable")
    assert re.search(r"btn\.disabled\s*=\s*true", block), (
        "the unreadable-body branch leaves Approve enabled on an outcome "
        "nobody observed")


def test_a_409_is_handled_as_its_own_answer(page):
    """MUTATION: delete the `res.r.status === 409` branch -> red."""
    body = _code_only(_submit_handler(page))
    assert re.search(r"res\.r\.status\s*===\s*409", body), (
        "no branch distinguishes 409 — already approved — from an ordinary "
        "failure, so a successful approval renders to the patient as one")


def test_the_409_branch_disables_the_button_and_checks_the_status(page):
    """The two things the 409 branch exists to do.

    MUTATION: remove either `btn.disabled = true` or `checkStatus()` -> red.
    Leaving Approve enabled invites the second tap that produced the 409;
    without the status call the page states a fact and then abandons it,
    which is the #419 shape.
    """
    block = _block(_code_only(_submit_handler(page)), "res.r.status === 409")
    assert re.search(r"btn\.disabled\s*=\s*true", block), (
        "the 409 branch leaves Approve enabled, which invites the double-tap "
        "that produced the 409")
    assert "checkStatus()" in block, (
        "the 409 branch never resolves where the request actually stands")


def test_the_409_branch_does_not_render_as_a_failure(page):
    """MUTATION: set `alert alert-danger` in the 409 branch -> red.

    The action carries a confirmation. Painting that red is a claim the page
    did not observe, and the person's reasonable response to it is to
    approve again.
    """
    block = _block(_code_only(_submit_handler(page)), "res.r.status === 409")
    assert "alert-danger" not in block, (
        "a 409 means the request was already approved; rendering it as an "
        "error tells the patient their approval failed when it did not")


def test_the_409_branch_runs_before_the_generic_failure_message(page):
    """MUTATION: move the 409 branch below the fallback -> red.

    The fallback assigns `alert alert-danger` and returns nothing, so a 409
    check placed after it is dead code that still reads as handled.
    """
    body = _code_only(_submit_handler(page))
    assert body.index("res.r.status === 409") < body.index("alert alert-danger"), (
        "the 409 branch sits below the generic failure arm and can never run")


# --- the outer fetch rejection ---------------------------------------------
#
# The parse `.catch` above covers a body that will not decode. A rejection of
# the fetch ITSELF — the connection dropped, the service unreachable — never
# produces a response to parse, and that path was silent too: nothing
# rendered and Approve stayed enabled with no explanation.
#
# RULED (coordinator, this PR): this branch alone leaves Approve ENABLED. A
# dropped connection most often means the request never left the device, and
# a disabled button with no way forward strands a patient mid-approval. Name
# the uncertainty, point at the check, let them act. The option ruled out is
# the silent failure it used to be.


def test_the_fetch_itself_has_a_catch(page):
    """MUTATION: delete the `.catch` between fetch() and the parse -> red.

    Scoped to the segment between the fetch call and the parse `then`, so the
    parse's own catch and checkStatus's cannot stand in for a missing one.
    """
    body = _code_only(_submit_handler(page))
    outer = body[body.index("fetch("):body.index(".then(function (r)")]
    assert ".catch(" in outer, (
        "a rejected fetch — a dropped connection — is unhandled, so the "
        "chain goes silent and Approve stays enabled with nothing said")


def test_an_unreachable_service_leaves_the_button_enabled(page):
    """The ruling, pinned. MUTATION: set `btn.disabled = true` here -> red.

    The opposite of most sibling branches, which is exactly why it needs a
    guard: the next person to tidy these into one shape would disable it for
    consistency and strand the patient. It read "every sibling branch" until
    the relay's own 503s were ruled the same way for the same reason; the
    sentence had outlived the fact, which is the thing this file exists to
    catch, so it is stated as it is rather than as it was.
    """
    block = _block(_code_only(_submit_handler(page)), "!res.reached")
    assert "btn.disabled = false" in block, (
        "the unreachable-service branch does not explicitly leave Approve "
        "enabled")
    assert "btn.disabled = true" not in block, (
        "the unreachable-service branch disables Approve. A dropped "
        "connection usually means the request never left the device; "
        "disabling the only way forward strands the patient mid-approval")
    # Two reasons, and the second is the one that bites quietly.
    # checkStatus's terminal message says "Please do not approve a second
    # time", which would countermand the enabled button above. And its
    # awaiting_confirmation arm says "Your approval is recorded" — true for
    # every OTHER caller, false here, where nothing is known about whether
    # the request even left the device.
    assert "checkStatus()" not in block, (
        "the unreachable-service branch polls the status. Its terminal copy "
        "contradicts the enabled button, and its awaiting_confirmation arm "
        "would claim an approval this branch never established")


def test_the_unreachable_branch_claims_nothing_about_the_request(page):
    """It reached nothing, so it knows nothing — including whether the
    request arrived.

    The global forbidden-claims guard above already scans this branch. This
    pins the positive half: it must say we could not reach the service, not
    invent an outcome for the approval.
    """
    block = _block(_code_only(_submit_handler(page)), "!res.reached")
    assert "could not reach" in block, (
        "the unreachable-service branch does not say what actually happened")


# --- the terminus: a recorded approval is not an unknown outcome -----------
#
# The loop this PR closes ended here. The 409 branch and the relay's
# confirm-failure both point the patient at the status; checkStatus handled
# completed/sent/pending/approved and nothing else, so `awaiting_confirmation`
# — exactly where the action sits in both cases — fell to the terminal "we
# still cannot tell whether your approval went through". That is weaker than
# what is on file: the approval IS recorded.


def test_awaiting_confirmation_is_not_reported_as_an_unknown_outcome(page):
    """MUTATION: delete the `awaiting_confirmation` arm -> red.

    Without it the status the action actually holds falls through to the
    terminal unknown, and the instruction to go and check the status returns
    less than the branch that issued it already knew.
    """
    body = _code_only(_submit_handler(page))
    assert "awaiting_confirmation" in body, (
        "checkStatus does not handle awaiting_confirmation, which is the "
        "status the action holds after a review is submitted; it reports a "
        "recorded approval as an outcome nobody can determine")


def test_the_awaiting_confirmation_arm_says_only_what_the_status_carries(page):
    """Rewritten from `..._never_invites_a_second_approval`, which pinned
    "recorded" and "will not resend" — the copy #566 shipped.

    Both clauses were true of the callers that existed when it was written
    and false of the caller added since (an unreadable answer to the review
    POST, where nothing may have been saved). `awaiting_confirmation` is set
    at COMMIT, before any human approval (r6/actions/models.py), so the
    status does not carry a recorded approval, and `/api/form/` returns the
    status alone — the poll cannot recover what the status does not say.
    Telling that patient their approval is on file is the HIGH of QA #566;
    telling them re-approving cannot help strands them mid-approval.

    So: the arm states the state, and leaves the way back open.

    MUTATION: restore either clause -> red.
    """
    block = _block(_code_only(_submit_handler(page)), "'awaiting_confirmation'")
    assert "recorded" not in block, (
        "the awaiting_confirmation arm claims an approval is on file. The "
        "status does not establish that, and one caller reaches here with no "
        "confirmation anywhere")
    assert "will not resend" not in block and "not resend" not in block, (
        "the arm tells the patient re-approving cannot help. On the "
        "unreadable-answer path nothing may have been saved, and that "
        "instruction is the one thing standing between them and a request "
        "that never gets made")
    assert "carried out yet" in block, (
        "the arm no longer says the thing the status DOES establish: this "
        "request has not run")
    assert "reload" in block.lower(), (
        "every branch that reaches this arm has disabled Approve, so an arm "
        "that leaves re-approval open must say how (#419: an instruction "
        "needs a destination)")


def test_the_unknown_branchs_own_fallback_is_true_for_both_its_producers(page):
    """A fallback is a sentence too, and this one gained a second producer.

    `confirmed: null` was written for one case — the confirm went out and was
    never answered, where the review HAD been saved. It now also carries the
    answer to a review POST that nobody could read, where it may not have
    been. The server sends a message on both, so the fallback fires only if
    one is missing; it still may not assert what only one producer knows.

    MUTATION: restore "Your review was saved." as the fallback -> red.
    """
    block = _block(_code_only(_submit_handler(page)),
                   "res.b.confirmed === null")
    assert "review was saved" not in block, (
        "the unknown branch's fallback claims the review was saved. One of "
        "its two producers is an answer nobody could read, where nothing "
        "observed says it was")


def test_the_relay_confirm_failure_gets_the_destination_it_points_at(page):
    """The other half of the loop.

    The relay's 502 tells the patient to check where the request stands. The
    page rendered that in the generic failure arm, which polls nothing and
    leaves Approve armed for a retry that now answers 409.

    MUTATION: remove the `status === 502` branch, or its `checkStatus()`,
    or its `btn.disabled` -> red.
    """
    body = _code_only(_submit_handler(page))
    assert re.search(r"res\.r\.status\s*===\s*502", body), (
        "no branch handles the relay's confirm-failure, so its instruction "
        "to check the status has nothing behind it")
    block = _block(body, "res.r.status === 502")
    assert "checkStatus()" in block, (
        "the confirm-failure branch points at the status and never reads it")
    assert re.search(r"btn\.disabled\s*=\s*true", block), (
        "the confirm-failure branch leaves Approve armed for a retry that "
        "answers 409")


def test_the_confirm_failure_branch_is_not_keyed_on_confirmed_alone(page):
    """`confirmed: false` is also sent by two 503s, for a review that never
    reached the engine. Polling the status there reports on a request that
    was never made.

    MUTATION: drop the status test and key on `confirmed === false` alone
    -> red.
    """
    body = _code_only(_submit_handler(page))
    assert re.search(
        r"res\.r\.status\s*===\s*502\s*&&\s*res\.b\.confirmed\s*===\s*false",
        body), (
        "the confirm-failure branch does not test BOTH the 502 and "
        "`confirmed === false`, so it cannot distinguish the answer that has "
        "an approval on file from the 503s that do not")


# --- QA #566: the precondition that is a comment, and the vocabulary gap ----
#
# The `awaiting_confirmation` arm says "Your approval is recorded". The status
# alone does not carry that: `awaiting_confirmation` is set at COMMIT
# (r6/actions/routes.py:415), before any human approval. The sentence is true
# only because of WHO calls `checkStatus` — a 200 review mints a confirmation,
# and the 409 fires only when one is present.
#
# That precondition was enforced by a paragraph. docs/2026-08-02-retro.md is
# about controls that look like one thing and quietly do another; a
# load-bearing invariant whose only enforcement is a comment is the same
# category. One `checkStatus()` added to the unreachable branch — the tidy-up
# a reviewer would call consistency, and which the author had to write a
# separate test to forbid — makes this page tell a patient their approval is
# recorded when nothing left the device.


def _checkstatus_call_sites(body: str) -> list[int]:
    """Offsets of every CALL to checkStatus, excluding its definition."""
    return [m.start() for m in re.finditer(r"checkStatus\(\)", body)
            if not body[:m.start()].rstrip().endswith("function")]


def test_check_status_is_only_called_where_the_relay_answered(page):
    """The comment's invariant, made a check. Renamed, and the invariant
    restated, because the copy it protected has changed.

    As written (QA #566) this guard protected the sentence "Your approval is
    recorded" in the `awaiting_confirmation` arm: every caller had
    established that a confirmation EXISTS. That is no longer true of the
    `confirmed: null` branch — the relay now also answers null when nobody
    could read the engine's answer to the review POST, where no confirmation
    may exist. Rather than keep a caller-conditioned claim alive by passing
    the fact into the poll, the fix removed the claim: every arm of
    checkStatus now says only what the status itself carries, so the poll is
    honest for any caller.

    What the call-site restriction still protects, and why it stays: the
    three branches below are the ones where SOMETHING answered the submit, so
    a status lookup describes the same request the patient just acted on. The
    two branches deliberately outside it — the unreachable service, and a
    gateway 5xx that is not the relay's — have no evidence the submit reached
    CareAgents at all, and both send the patient to a reload instead.

    MUTATION: add `checkStatus();` to the `!res.reached` branch -> red.
    """
    body = _code_only(_submit_handler(page))
    # The 404 was added to this list, not around it: it is the engine's own
    # answer about this action — ownership was verified before the submit, so
    # the action exists and is this tenant's — which is exactly the property
    # the list encodes. The two branches deliberately outside it still are.
    # The success branch joined it with #847: a 2xx is the relay's own
    # answer that the review was saved and confirmed, the strongest of all
    # these, and the lookup is what takes the person on to the result.
    anchors = ("if (res.r.ok)",
               "res.r.status === 409",
               "res.b.confirmed === null",
               "res.r.status === 502 &&",
               "res.r.status === 404 &&")
    allowed = []
    for anchor in anchors:
        block = _block(body, anchor)
        allowed.append((body.index(block, body.index(anchor)), len(block)))

    sites = _checkstatus_call_sites(body)
    assert sites, "no call to checkStatus at all; this guard reads nothing"

    for site in sites:
        assert any(off <= site < off + length for off, length in allowed), (
            "checkStatus is called from a branch that has NOT established a "
            "confirmation. Its awaiting_confirmation arm says 'Your approval "
            "is recorded' — a false statement about the human gate whenever "
            "the caller has not approved yet, because that status is set at "
            "commit, before any approval exists.")


def test_the_forbidden_claims_guard_is_not_defeated_by_capitalisation(page):
    """The claims the page must never print, matched case-INSENSITIVELY.

    The sibling guard compares with `in` against the raw source, so "Nothing
    was sent" at the start of a sentence walks straight past a list written
    in lower case — and every one of these reads most naturally capitalised,
    which is exactly how the copy it was written against did:
    "Nothing has been sent — please try approving again."

    MUTATION: set any branch's text to 'Nothing was sent.' -> red here,
    green on the original guard.

    Also scans `_as_printed`: capitalisation was the first way past this
    list and concatenation was the second, and the second is the one the
    page's own house style produces by default.
    """
    body = _as_printed(_submit_handler(page)).lower()
    for claim in ("submission rejected", "was rejected", "did not go through",
                  "nothing was sent",
                  # Added with the QA #566 fix. This is the HIGH's own
                  # sentence: it was printed from the page's own text, off a
                  # status that is set at commit, for a caller that may have
                  # no confirmation anywhere. The relay may still send it in
                  # `message` on the one branch that observed the mint; the
                  # page may never assert it on its own authority.
                  "approval is recorded"):
        assert claim not in body, (
            f"the page can print {claim!r} without knowing it")


def test_the_forbidden_claims_guard_is_not_defeated_by_concatenation():
    """The guard's own mutation test, run over a synthetic page.

    Both guards above compare with `in`. The page writes every sentence as
    `'half a ' + 'sentence'` across lines, so before `_as_printed` a banned
    claim written the way this file writes claims was invisible to both.
    Measured on the real page (QA, final stack review):

        CAUGHT  'nothing was sent'                 (one literal)
        CAUGHT  'Nothing Was Sent'                 (capitalisation guard)
        MISSED  'Nothing was ' + 'sent.'
        MISSED  'Your approval is ' + 'recorded and it did not ' +
                'go through.'
        MISSED  'Submission ' + 'rejected.'

    This runs those same shapes through the normaliser rather than trusting
    that it works. MUTATION: revert `_as_printed` to `_code_only` -> red.
    """
    prologue = "form.addEventListener('submit', function (e) {\n"
    epilogue = "\n});\nevaluate();"
    shapes = {
        "one literal": "  gateMsg.textContent = 'nothing was sent';",
        "capitalised": "  gateMsg.textContent = 'Nothing Was Sent';",
        "joined by a +": "  gateMsg.textContent = 'Nothing was ' + 'sent.';",
        "the page's own idiom":
            "  gateMsg.textContent =\n"
            "    'Your approval is ' +\n"
            "    'recorded and it did not ' +\n"
            "    'go through.';",
        "split mid-word-boundary":
            "  gateMsg.textContent = 'Submission ' + 'rejected.';",
        "mixed quote styles":
            "  gateMsg.textContent = 'nothing was ' + \"sent\";",
    }
    banned = ("submission rejected", "was rejected", "did not go through",
              "nothing was sent", "approval is recorded")
    for name, snippet in shapes.items():
        fake = prologue + snippet + epilogue
        printed = _as_printed(_submit_handler(fake)).lower()
        assert any(claim in printed for claim in banned), (
            f"a false claim written as {name} walks past the forbidden-"
            f"claims list. The page builds every sentence this way, so a "
            f"guard that misses it reads as coverage and is not.")


def test_a_relay_stall_is_not_painted_as_a_refusal(page):
    """QA ruling on the finished stack: red style, armed button, honest text.

    All three of the relay's 503 sites answer `review_unavailable` and say
    some version of "we could not tell" or "we could not check". Driven in a
    browser at 390x844 they all painted `alert-danger` with Approve still
    enabled — the style saying the request was refused, the control saying
    carry on. Nothing was refused on any of them, and on all three a second
    approval is the recovery.

    MUTATION: delete this branch, or set its class to `alert-danger` -> red.
    """
    body = _code_only(_submit_handler(page))
    anchor = "res.r.status === 503"
    assert anchor in body, (
        "no branch separates the relay's own stall from a refusal, so an "
        "honest 'we could not tell' renders in the failure style")
    block = _block(body, anchor)
    assert "alert-warning" in block, (
        "the relay's 503 renders in the failure style. Red states a refusal "
        "the relay never made")
    assert "alert-danger" not in block
    assert "btn.disabled = false" in block, (
        "the stall branch does not leave Approve enabled. A second approval "
        "is the recovery here: nothing ran, and if the POST did land the "
        "review route answers 409 rather than sending anything twice")
    assert "checkStatus()" not in block, (
        "the stall branch polls. A 503 establishes nothing to poll for — "
        "the request may never have reached the relay at all")


def test_a_body_that_parses_but_is_not_an_object_is_unreadable(page):
    """`null` is valid JSON, and the renderer reads fields off the body.

    Driven in a browser: a 502 carrying the body `null` threw inside the
    renderer — where nothing catches, by design — so the page still read
    "Ready to generate. The server will re-verify every item on submit."
    with Approve ENABLED, after the patient had tapped it. That is the exact
    silent failure the parse `.catch` was added to remove, reached through a
    body shape that parses.

    MUTATION: delete the type check in the parse `.then` -> red.
    """
    body = _code_only(_submit_handler(page))
    parse = body[body.index("r.json()"):body.index(".then(function (res)")]
    assert "typeof b !== 'object'" in parse and "b === null" in parse, (
        "a JSON body that is not an object is treated as readable, so the "
        "renderer dereferences it and throws with nothing to catch: the "
        "screen does not move and Approve stays armed")
    assert "readable: false" in parse


def test_an_action_that_moved_on_is_not_rendered_as_a_bare_failure(page):
    """Second tab, or the back button, after the approval went through.

    `_load_form_fill_action` requires `awaiting_confirmation` and runs before
    the 409 pre-check, so once the confirm has claimed the action a second
    submit answers 404 `{"error": "Unknown action"}` — the relay passes it
    through untouched. Driven end to end against a running HealthClaw on
    :5601 through the real relay, an ordinary form-fill approval reached

        first approval  -> 502, engine status: failed  (approval consumed)
        second approval -> 404 {"error": "Unknown action"}

    and in a browser at 390x844 that painted:

        alert alert-danger / "Unknown action" / Approve ENABLED

    A machine string, in the failure style, for a request the patient really
    did approve and that really did run — with the button re-armed. That is
    the shape the 409 branch exists to remove. The 404 also cannot be told
    apart here from the relay's own `{"error": "not yours"}`, so a fix has to
    read the body, not just the status; that is the part that is a claim
    about state rather than presentation, which is why QA pinned it instead
    of writing it.

    Fixed here, and the pin's marker removed with it. The properties below
    are the ones the browser walk measured as wrong, so the guard checks each
    rather than only that a branch exists — a 404 arm that still painted red,
    or still re-armed Approve, would have satisfied the original assertion.

    MUTATION: delete the branch; render it `alert-danger`; leave the button
    enabled; drop the `not yours` exclusion; drop `checkStatus()` -> red, one
    at a time.
    """
    body = _code_only(_submit_handler(page))
    assert re.search(r"res\.r\.status\s*===\s*404", body), (
        "no branch handles the 404 a second approval gets once the action "
        "has moved on, so an approved-and-executed request renders as a red "
        "'Unknown action' with Approve re-armed")
    block = _block(body, "res.r.status === 404")
    assert "alert-danger" not in block, (
        "the action was approved and ran; painting that as a failure is the "
        "shape the 409 branch exists to remove")
    assert re.search(r"btn\.disabled\s*=\s*true", block), (
        "Approve is re-armed for an action that no longer accepts one — a "
        "further tap answers 404 again")
    assert "not yours" in _condition(body, "res.r.status === 404"), (
        "the relay's own 404 is `{'error': 'not yours'}`, a denial about the "
        "account rather than about the action's state; without excluding it "
        "this branch tells someone else's form it merely moved on")
    assert "checkStatus()" in block, (
        "the branch says the request is no longer waiting and then abandons "
        "it (#419). Claimed-and-ran and expired both reach this 404, and "
        "only the status tells them apart")
    assert body.index("res.r.status === 404") < body.index("alert alert-danger"), (
        "the 404 branch sits below the generic failure arm and can never run")


def test_a_signed_out_submit_is_not_reported_as_an_unknown_outcome(page):
    """The patient left the form open and the cookie expired.

    `/review/<agent>/<action>/submit` is not under `/api/`, so
    `login_required` answers a 302 to the sign-in page rather than a 401
    (careagents/app.py:189-192). `fetch` follows redirects by default, so
    what arrives is `200 text/html` — the login page. That parses as
    unreadable, and the page says, verbatim in a browser at 390x844:

        alert alert-warning / Approve DISABLED
        "We could not read the answer to your approval, so we cannot tell
         you whether it went through. We have not sent it again. Reload
         this page to see where this request stands."

    Nothing was submitted and nothing could have been: the request never
    passed the session gate. The screen reports an unknown approval
    outcome, takes the only control away, and points at a reload that lands
    on a sign-in page saying nothing about the request. `res.r.redirected`
    and `res.r.url` are both on the response and neither is read.

    Scope: the rendering above was executed in a browser against the real
    template, with the submit answered `200 text/html`. The 302 mechanics
    are read from `login_required`, not driven through a genuinely expired
    session.

    Fixed here, and the pin's marker removed with it. Three properties, not
    one: the redirect has to be READ, the branch has to run before the
    unreadable arm that used to swallow it, and it has to leave Approve
    alone — signing in and tapping Approve is the whole recovery, so a
    branch that reads the redirect and still disables the button fixes only
    the sentence.

    Keyed on the destination too. A redirect somewhere that is not our
    sign-in page is not evidence about the session, and must keep falling
    through to the unreadable branch.

    MUTATION: delete the branch; move it below `!res.readable`; disable the
    button in it; drop the URL test -> red, one at a time.
    """
    body = _code_only(_submit_handler(page))
    assert "res.r.redirected" in body, (
        "the page cannot tell a signed-out submit from an unreadable answer, "
        "so an expired session is reported as an approval whose outcome is "
        "unknown, with Approve disabled")
    assert body.index("res.r.redirected") < body.index("!res.readable"), (
        "the redirect is read after the unreadable branch, which returns "
        "first — the sign-in page parses as unreadable, so the new branch "
        "can never run")
    block = _block(body, "res.r.redirected")
    assert "auth" in _condition(body, "res.r.redirected"), (
        "the branch treats ANY redirect as a sign-out. A captive portal or "
        "an enterprise proxy says nothing about the session, and claiming it "
        "does is the same shape one layer out")
    assert re.search(r"btn\.disabled\s*=\s*false", block), (
        "Approve is taken away from a patient whose only problem is an "
        "expired cookie, on the one branch where nothing was submitted and "
        "a second tap is the recovery")


# QA #566 (MEDIUM), filed as a strict xfail and fixed here, so the marker is
# gone and the reason is kept as the record of what it caught:
#
#   checkStatus handled 'sent', 'pending' and 'approved', none of which
#   _TRANSITIONS can produce, and none of 'executing', 'failed',
#   'needs_review', 'expired' or 'unknown', all of which it can. A form-fill
#   confirm reaches 'failed' on a deployment with no provider configured —
#   verified against a running engine — so the #220 third answer, the case
#   checkStatus exists for, terminated at "we still cannot tell whether your
#   approval went through" while the status said it ran.

def test_the_poll_reads_statuses_the_state_machine_can_actually_produce(page):
    """The poll's vocabulary against the state machine's, both read from source.

    Reported per-status so a failure names the missing arm rather than just
    saying two sets differ.

    Accepts either quoting style: pinned on single quotes alone, a fix written
    with double quotes would leave this xfailed instead of turning it red, and
    nobody would come back to it. It still reads `status === '...'` only — a
    rewrite to `switch (status)` defeats it, so re-express this guard if the
    poll is ever restructured that way.
    """
    table = re.search(r"_TRANSITIONS = \{(.*?)\n\}",
                      (ROOT / "r6/actions/models.py").read_text(), re.S)
    # 'proposed' is unreachable from this page: the review route 404s unless
    # the action is already awaiting_confirmation.
    real = set(re.findall(r"'([a-z_]+)'", table.group(1))) - {"proposed"}

    body = _code_only(_submit_handler(page))
    handled = set(re.findall(r"""status === ["']([a-z_]+)["']""", body))
    assert handled, "no status comparisons found; this guard reads nothing"

    impossible = sorted(handled - real)
    unhandled = sorted(real - handled)
    assert not impossible, (
        f"checkStatus branches on statuses this system cannot produce: "
        f"{impossible}. Dead arms read as coverage.")
    assert not unhandled, (
        f"checkStatus has no arm for {unhandled}, so each falls through to "
        f"the terminal 'we still cannot tell whether your approval went "
        f"through' — an unknown outcome reported for a status that is known.")


# --- QA #566 MEDIUM 2: a gateway that spoke for a service that said nothing --
#
# `_upstream_answered` (careagents/healthclaw.py) is the project's rule for
# this on the server side: a 4xx other than 408/429 is somebody's decision
# about the request; a 5xx is a gateway speaking for an upstream that may
# already have run the thing. The page had no such rule. It keyed its honest
# arms on bodies the RELAY writes, so a gateway 502 carrying JSON — no
# `confirmed` key, nothing the relay would ever send — fell to the red arm
# with a machine string as the message and Approve still armed. That is the
# #416 shape, one body shape over from the unreadable branch that handles it.


def _poll_body(page: str) -> str:
    """checkStatus only, comment-stripped."""
    body = _code_only(_submit_handler(page))
    return body[body.index("function checkStatus"):]


def _answered_predicate(page: str) -> str:
    """The body of the page's own `answeredAboutRequest`.

    It is defined outside the submit handler, so `_submit_handler` does not
    reach it.
    """
    m = re.search(r"function answeredAboutRequest\(status\) \{(.*?)\n    \}",
                  page, re.S)
    assert m, "the page's status predicate moved or was renamed"
    return m.group(1)


@pytest.mark.extension
def test_the_page_classifies_a_status_exactly_as_the_relay_does(page):
    """Equivalence, not resemblance.

    The page now answers the same question `_upstream_answered` answers — did
    anyone actually decide about this request — and two implementations of one
    rule drift. So evaluate the page's expression and the relay's predicate
    over the statuses that reach this handler and require the same answer,
    rather than checking that the JS looks about right.

    MUTATION: drop `status !== 408` from the page's predicate -> red.
    """
    from careagents.healthclaw import HealthClawClient

    src = _answered_predicate(page).strip()
    expr = src.removeprefix("return").rstrip(";").strip()
    py = expr.replace("&&", "and").replace("!==", "!=")
    assert "||" not in py and "===" not in py, (
        "the predicate was re-expressed in a form this guard cannot "
        "translate; re-express the guard with it rather than deleting it")

    for status in (200, 400, 401, 403, 404, 408, 409, 422, 429,
                   500, 502, 503, 504):
        assert eval(py, {"status": status}) is \
            HealthClawClient._upstream_answered(status), (
            f"the page and the relay disagree about {status}: one calls it "
            f"an answer about the request and the other calls it silence")


def test_a_5xx_the_relay_did_not_write_is_not_rendered_as_a_refusal(page):
    """MUTATION: delete the `!relayAnswered` branch -> red.

    Every answer the relay writes on this route carries `confirmed` (its two
    502s) or the `review_unavailable` code (its 503s). A 5xx with neither is
    a gateway's, and nothing about it says the relay did not run the whole
    submit — so it must not be painted as a definite failure, and Approve
    must not be left armed under it.
    """
    body = _code_only(_submit_handler(page))
    assert "relayAnswered" in body, (
        "nothing distinguishes an answer the relay wrote from one a gateway "
        "wrote, so a gateway 5xx renders as a refusal of the approval")
    block = _block(body, "!relayAnswered")
    assert "alert-danger" not in block, (
        "a gateway 5xx is silence with a status code on it; painting it red "
        "tells the patient their approval was refused, which nobody observed")
    assert re.search(r"btn\.disabled\s*=\s*true", block), (
        "the branch leaves Approve armed on a request that may already have "
        "been submitted and confirmed")
    assert "reload" in block.lower(), (
        "the branch states an uncertainty and offers nothing to resolve it "
        "(#419); it cannot poll, because it has not established that the "
        "relay ran at all")
    assert body.index("!relayAnswered") < body.index("alert alert-danger"), (
        "the branch sits below the generic failure arm and can never run")


def test_the_branch_that_cannot_poll_does_not_poll(page):
    """The other half of the call-site guard, from the new branch's side.

    MUTATION: add `checkStatus();` to the `!relayAnswered` branch -> red here
    AND in the call-site guard above.
    """
    assert "checkStatus()" not in _block(_code_only(_submit_handler(page)),
                                         "!relayAnswered"), (
        "a branch with no evidence the relay ran polls for the status of the "
        "request it may never have made")


# --- the instruction that strands a patient mid-approval --------------------


def test_the_poll_never_tells_the_patient_not_to_approve_again(page):
    """The terminus ended "Please do not approve a second time."

    Reachable now from a caller whose review may never have been saved (the
    unreadable answer to the review POST, QA #566 HIGH). Obeyed there, the
    request is never made at all. The page may say a second approval cannot
    send it twice — the review route answers 409 once a confirmation exists —
    but it may not forbid one, because on that path re-approving is the whole
    recovery.

    MUTATION: restore the clause in either terminal arm -> red.
    """
    body = _poll_body(page).lower()
    for instruction in ("do not approve", "don't approve", "not approve a"):
        assert instruction not in body, (
            f"the poll tells the patient {instruction!r}. On the "
            f"unreadable-answer path that instruction is the difference "
            f"between a request that gets made and one that does not")


def test_every_terminal_arm_of_the_poll_offers_a_way_forward(page):
    """A terminus that says "we cannot tell" and stops is where #419 started.

    MUTATION: drop the reload sentence from either terminal arm -> red.
    """
    body = _poll_body(page)
    ends = [m.start() for m in re.finditer("still cannot tell", body)]
    assert len(ends) == 2, (
        f"expected the two terminal arms (the poll's own and its .catch), "
        f"found {len(ends)}")
    for at in ends:
        assert "Reload this page" in body[at:at + 400], (
            "a terminal arm reports an unknown outcome and offers nothing "
            "the patient can do about it")


def _decline_handler(page: str) -> str:
    start = page.index("declineBtn.addEventListener('click'")
    return page[start:page.index("})();\n</script>", start)]


def test_the_decline_handler_reads_the_status_only_where_the_engine_answered(
        page):
    """The submit handler's rule, applied to Decline (#520): a status lookup
    describes the request the person just acted on only when something
    answered about it. `declined === false` is the relay saying the engine
    refused (already approved, lapsed, moved on); a lost request (status 0)
    or a gateway 503 is not, and those send the person to a reload.

    MUTATION: call checkStatus() from the final fallback branch -> red.
    """
    body = _code_only(_decline_handler(page))
    sites = _checkstatus_call_sites(body)
    assert sites, "Decline never reads the status back; this guard reads nothing"
    block = _block(body, "res.b.declined === false")
    off = body.index(block, body.index("res.b.declined === false"))
    for site in sites:
        assert off <= site < off + len(block), (
            "checkStatus is called from a Decline branch where nothing "
            "answered about this request")


def test_decline_never_claims_the_answer_was_recorded_without_seeing_it(page):
    """The success sentence is printed only on the relay's own `declined:
    true`, never on a bare 200 or a parse failure."""
    body = _code_only(_decline_handler(page))
    sentence = "This request was declined and will not be carried out."
    block = _block(body, "res.status === 200 && res.b.declined === true")
    assert sentence.split(" and ")[0] in _as_printed(block)
    assert _as_printed(body).count(sentence.split(" and ")[0]) == 1


def test_every_element_the_handler_dereferences_exists_on_the_page(page):
    """The shared handler runs on three pages with different forms. An
    element it reaches for and uses in the same expression —
    `form.querySelector('#nka').checked` — throws on the page without that
    element, before `fetch` is called, and the button silently does nothing.
    A lookup assigned to a variable and null-checked is fine.

    MUTATION: in _review_handlers.html, `if (nka && nka.checked)` ->
    `if (nka.checked)` with `var nka = form.querySelector('#nka')` inlined
    back into the expression -> red on action_approve.html.
    """
    code = _code_only(page)
    dereferenced = set()
    for m in re.finditer(
            r"(?:getElementById\('([\w-]+)'\)|querySelector\('#([\w-]+)'\))\s*\.",
            code):
        dereferenced.add(m.group(1) or m.group(2))
    present = set(re.findall(r'\bid="([\w-]+)"', page))
    missing = sorted(dereferenced - present)
    assert not missing, (
        "the handler dereferences elements this page does not have: %s"
        % missing)


def test_the_success_message_is_the_server_next_step_said_once(page):
    """The approved message read "Review recorded. Review recorded and
    approval issued…": the page prefixed a sentence the server's
    `next_step` already opens with (r6/actions/review.py:_FORM_NEXT_STEP).

    MUTATION: restore the `'Review recorded. ' +` prefix -> red.
    """
    from r6.actions.review import _FORM_NEXT_STEP
    assert _FORM_NEXT_STEP.startswith("Review recorded")
    printed = _as_printed(_submit_handler(page))
    ok = printed.index("if (res.r.ok)")
    branch = printed[ok:printed.index("return;", ok)]
    assert "gateMsg.textContent = res.b.next_step ||" in branch, branch
    assert "'Review recorded. ' +" not in branch, branch
