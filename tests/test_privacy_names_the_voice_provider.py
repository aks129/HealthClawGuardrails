"""Privacy policy section 5 says what a delegated call sends to Retell,
and section 4 how long what comes back is kept.

Each place_call parameter maps to the words that disclose it, so a new
parameter fails here until the page covers it. What an adapter sends beyond
these parameters is not seen.

MUTATION, each run against the committed tree, then a test that fails
under it:
  privacy: transcripts not purged
      -> test_section_4_says_deleting_the_space_deletes_calls
  privacy: section 4 sentence dropped
      -> test_section_4_says_deleting_the_space_deletes_calls
  privacy: audit sentence dropped
      -> test_section_4_says_deleting_the_space_deletes_calls
  privacy: Retell entry dropped
      -> test_section_5_says_what_a_call_sends
  privacy: a new place_call parameter
      -> test_section_5_says_what_a_call_sends
"""
import inspect
from pathlib import Path

from r6.actions.voice import VoiceProvider
from r6.purge import _TENANT_TABLES

PRIVACY = Path(__file__).resolve().parent.parent / 'templates' / 'privacy.html'

DISCLOSED = {
    'to_e164': 'the number to call',
    'first_message': 'the script for the call',
    'agent_prompt': 'the script for the call',
    'voicemail_message': 'the voicemail message',
    'outcome_schema': 'the list of what to find out',
    'max_duration_s': 'the time limit',
    # The rail's three ids, and the adapter adds Retell's own LLM id.
    'metadata': 'one for the action, one for the attempt, one for your '
                "private space, and Retell's own ID for the script",
    'idempotency_key': 'one for the attempt',   # the attempt id again
}


def test_section_5_says_what_a_call_sends():
    text = PRIVACY.read_text(encoding='utf-8')
    section = text[text.index('<h2 id="third-party">'):
                   text.index('<h2 id="messaging">')]
    start = section.index('<strong>Retell AI</strong> (retellai.com)')
    entry = section[start:section.index('</li>', start)]
    sent = set(inspect.signature(VoiceProvider.place_call).parameters)
    assert sent - {'self'} == set(DISCLOSED)
    for words in DISCLOSED.values():
        assert words in entry, words
    assert 'sends back a transcript' in entry


def test_section_4_says_deleting_the_space_deletes_calls():
    text = ' '.join(PRIVACY.read_text(encoding='utf-8').split())
    section = text[text.index('<h2 id="data-storage">'):
                   text.index('<h2 id="third-party">')]
    assert 'until that space is deleted, and deleting it deletes them' \
        in section
    # The audit row a call leaves is kept, as audit rows are.
    assert 'how it ended and how long it lasted, with nothing that was said' \
        in section
    assert 'call_records' in dict(_TENANT_TABLES)


def test_the_page_lists_the_key_count_a_call_leaves(client):
    """MUTATION: drop either sentence from privacy.html -> red."""
    page = ' '.join(client.get('/privacy').get_data(as_text=True).split())
    assert ('We also keep how many keys the assistant pressed in a phone '
            'menu, and whether it may have keyed in more than a menu '
            'choice. We do not note which keys, though a menu that reads them '
            'back is in the transcript.') in page
    assert 'nothing that was said, and the same two notes about keys.' in page
    assert ('how many keys the assistant pressed and whether that looked like '
            'more than a menu choice;') in page
