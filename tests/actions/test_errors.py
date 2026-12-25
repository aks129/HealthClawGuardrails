from r6.actions import errors


def test_taxonomy_is_frozen_and_complete():
    expected = {
        'provider_not_configured', 'daily_cap_reached',
        'payload_invalid', 'provider_error', 'extraction_ambiguous',
        'emergency_indicated', 'stale_source_data',
        # #559: the payload about to execute does not hash to what was approved.
        'approved_payload_mismatch',
        # Delegated calls, checked when a call is proposed.
        'contact_not_allowlisted', 'outside_calling_hours',
        'calls_not_enabled',
        # And when one is approved.
        'call_in_progress',
    }
    assert set(errors.ALL) == expected
    assert errors.EMERGENCY_INDICATED == 'emergency_indicated'
