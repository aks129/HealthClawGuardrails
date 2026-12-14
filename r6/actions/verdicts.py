"""verdict_state: the one mapping from a provider's verdict to an end state.

Some kinds never end completed. A delegated call is a third party's claim
about what happened on a phone line, so a person reads it: a provider that
reports "completed" for one gets needs_review. Every writer of a call's end
state passes through here before transition_action.
"""

#: Kinds whose actions a provider can never complete.
NEVER_COMPLETES = frozenset({'delegated-call'})


def verdict_state(kind, status):
    if status == 'completed' and kind in NEVER_COMPLETES:
        return 'needs_review'
    return status
