"""Whether a report shows that the person on a call heard the notice (#1282).

The opening line says this is an AI assistant and that the call is recorded.
It may play to a phone menu, or to someone who then passes the call on, and
only an instruction (render.MENU_RULE) makes the model say it again. So this
reads the report afterwards and flags the call for a person to look at,
unless the report positively shows the notice reaching whoever spoke last.

It does not look for handoffs, because no list of words finds them all. A
report does not say who is speaking, so any second reply after the notice
may be someone new, and is flagged. Most useful calls have one: expect most
calls to be flagged. The words in _MACHINE only add to that.

What it still cannot see is in docs/runbooks/retell-voice-agent.md. No real
report of a key press has been read yet, so the shape it reads is Retell's
documented one.
"""
import re

#: Kinds of step that are not speech (CallEvent.steps).
AGENT, CALLEE, OTHER = 'agent', 'callee', 'other'

#: Words of a menu, a queue or a handoff: an extra signal, never the only
#: one. After one of these the notice must be said again.
_MACHINE = re.compile(
    r'\b(press\w*|dial\w*|options?|menu|extension|keypad|pound|star|'
    r'hold|holding|queue|transfer\w*|connect\w*|forward\w*|representative|'
    r'operator|automated|listen|voicemail|mailbox|tone|beep|'
    r'moment|put you through|let me get|oprima|marque|presione)\b')
#: Anything that may end one sentence inside a turn.
_BREAK = re.compile(r'[.?!;\n\u2013\u2014\u2026]')
#: What MENU_RULE has the agent say to a menu that takes only speech.
_TO_A_MENU = re.compile(r'\brepresentative\b')
#: The two halves of render.DISCLOSURE, both wanted in one agent turn.
#: Other wording is flagged: a person can read it, this cannot.
_NOTICE = tuple(re.compile(r'\b%s\b' % part) for part in (
    'an ai assistant', 'call is being recorded and transcribed'))
#: Any negation in the turn that says the notice, wherever it is and whatever
#: it denies: then the notice was not plainly said. "isn't" reads as "isn t".
_NEGATED = re.compile(
    r'\b(no|not|never|none|nothing|neither|nor|cannot|without|\w+n t|'
    r'(is|are|was|were|wo|do|does|did|ca|would|could|should)nt)\b')


def _plain(text):
    """Lower case words with one space between them; "A.I." reads as "ai"."""
    text = re.sub(r'\ba\. ?i\b', 'ai', text.lower())
    return ' '.join(re.findall(r'[a-z0-9]+', text))


def _is_notice(text):
    text = _plain(text)
    return (all(part.search(text) for part in _NOTICE)
            and not _NEGATED.search(text))


def _is_a_person(text):
    """Whether these words read as a person's. Words with a letter this does
    not read, or no words at all, are not known to be."""
    words = _plain(text)
    return (bool(words) and not _MACHINE.search(words)
            and not any(ch.isalpha() and not ch.isascii() for ch in text))


def _may_be_two(text):
    """Whether one turn holds more than one sentence. A report can join what
    two people say, one after the other, into one turn."""
    return bool(_BREAK.search(text.strip().rstrip('.?!')))


def notice_unconfirmed(steps):
    """False only if `steps` shows, after the last sign of a menu: someone
    speaking, then the whole notice, then exactly one reply of one sentence.
    That reply is the person who was told. True for anything else.

    Someone must speak first because a notice said before anyone answers may
    have played to hold music, or to nobody."""
    answered = heard = False
    replies = 0
    for kind, text in steps or ():
        if kind == AGENT and not _TO_A_MENU.search(_plain(text)):
            if _is_notice(text):
                heard, replies = answered, 0
        elif kind == CALLEE and _is_a_person(text):
            answered = True
            replies += 2 if _may_be_two(text) else 1
        else:   # a key press, a menu's words, or anything that may be one
            answered = heard = False
    return not (heard and replies == 1)
