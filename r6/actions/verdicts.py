"""verdict_state: a provider's verdict to an end state, for the webhook.

Some kinds never end completed. A delegated call is a third party's claim
about what happened on a phone line, so a person reads it: a provider that
reports "completed" for one gets needs_review. The voice webhook
(r6.actions.call_routes.voice_callback) passes its verdict through here
before transition_action; test_provider_completed_needs_review pins it.
Reconcile does not call this: its states come from call_records.verdict,
which never says completed.

A copy, deliberately minimal: #1251 builds the full verdict_state in
r6.actions.state, and #1256 folds this module into it. The copy is
deleted when the owner lands, so nothing compares the two:
test_the_verdict_state_copy_does_not_outlive_its_owner fails once a second
verdict_state exists anywhere in r6/, and
test_each_copy_names_the_issue_that_folds_it keeps the issue numbers here.
"""

#: Kinds whose actions a provider can never complete.
NEVER_COMPLETES = frozenset({'delegated-call'})


def verdict_state(kind, status):
    if status == 'completed' and kind in NEVER_COMPLETES:
        return 'needs_review'
    return status
