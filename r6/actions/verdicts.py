"""verdict_state: a provider's verdict to an end state, for the webhook.

Some kinds never end completed. A delegated call is a third party's claim
about what happened on a phone line, so a person reads it: a provider that
reports "completed" for one gets needs_review. The voice webhook
(r6.actions.call_routes.voice_callback) passes its verdict through here
before transition_action; test_provider_completed_needs_review pins it.
Reconcile does not call this: its states come from call_records.verdict,
which never says completed.

A copy, deliberately minimal: #1251 builds the full verdict_state in
r6.actions.state, and #1256 folds this module into it.
test_copied_verdict_state_agrees_with_its_owner fails if the two drift.
"""

#: Kinds whose actions a provider can never complete.
NEVER_COMPLETES = frozenset({'delegated-call'})


def verdict_state(kind, status):
    if status == 'completed' and kind in NEVER_COMPLETES:
        return 'needs_review'
    return status
