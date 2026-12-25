"""Whether a report shows that the person on a call heard the notice (#1282).

The opening line says this is an AI assistant and that the call is recorded.
On a call that meets a phone menu it may play to the menu, and only an
instruction (render.MENU_RULE) makes the model say it again. So this reads
the report afterwards, and flags the call for a person to look at unless the
report shows the notice after the last sign of a menu.

It fails safe: anything it cannot read, or tell, is flagged. What it cannot
see is a recording that uses none of the words in _MACHINE: a menu that
sounds like a person is taken for one. No real report of a key press has
been read yet, so the shape it reads is Retell's documented one.
"""
import re

#: Kinds of step that are not speech (CallEvent.steps).
AGENT, CALLEE, OTHER = 'agent', 'callee', 'other'

#: Words of a menu, a queue or a transfer. After one of these, whoever speaks
#: next may be someone new. A person who says one ("hold on") is flagged too.
_MACHINE = re.compile(
    r'\b(press\w*|dial\w*|options?|menu|extension|keypad|pound|star|'
    r'hold|holding|queue|transfer\w*|connect\w*|forward\w*|representative|'
    r'operator|automated|listen|voicemail|mailbox|tone|beep|'
    r'oprima|marque|presione)\b')
#: What MENU_RULE has the agent say to a menu that takes only speech.
_TO_A_MENU = re.compile(r'\brepresentative\b')
#: The two halves of render.DISCLOSURE, both wanted in one agent turn.
#: Other wording is flagged: a person can read it, this cannot.
_NOTICE = ('an ai assistant', 'call is being recorded and transcribed')
_DENIED = re.compile(r"\b(not|isn t|never) (really )?an ai assistant\b")


def _plain(text):
    """Lower case words with one space between them; "A.I." reads as "ai"."""
    text = re.sub(r'\ba\. ?i\b', 'ai', text.lower())
    return ' '.join(re.findall(r'[a-z0-9]+', text))


def _is_notice(text):
    text = _plain(text)
    return all(part in text for part in _NOTICE) and not _DENIED.search(text)


def _is_a_person(text):
    """Whether these words read as a person's. Words with a letter this does
    not read, or no words at all, are not known to be."""
    words = _plain(text)
    return (bool(words) and not _MACHINE.search(words)
            and not any(ch.isalpha() and not ch.isascii() for ch in text))


def notice_unconfirmed(steps):
    """True unless `steps` shows the notice reaching whoever came on last.

    With no sign of a menu, the notice said at any point is enough. After
    one, someone must speak first and the agent must say it after that: a
    notice said before anyone answers may have played to the hold music."""
    if not steps:
        return True
    menu = heard = answered = False
    for kind, text in steps:
        if kind == AGENT and not _TO_A_MENU.search(_plain(text)):
            if _is_notice(text) and (answered or not menu):
                heard = True
        elif kind == CALLEE and _is_a_person(text):
            answered = True
        else:   # a key press, a menu's words, or anything that may be one
            menu, heard, answered = True, False, False
    return not heard
