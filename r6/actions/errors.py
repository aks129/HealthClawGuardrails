"""Error-taxonomy codes returned at the action gate. Single source of truth;
API responses and tests both reference these constants (never string literals)."""

PROVIDER_NOT_CONFIGURED = 'provider_not_configured'
# A delegated call's number is not on the operator's DELEGATED_CALLS_NUMBERS.
# Revived now that saved contacts exist (human-gate spec 6.2).
CONTACT_NOT_ALLOWLISTED = 'contact_not_allowlisted'
# A delegated call proposed outside the office's local calling window.
OUTSIDE_CALLING_HOURS = 'outside_calling_hours'
# The tenant is not on DELEGATED_CALLS_TENANTS (unset means none is).
CALLS_NOT_ENABLED = 'calls_not_enabled'
# Another delegated call for the tenant is still executing or unknown.
CALL_IN_PROGRESS = 'call_in_progress'
# Per-tenant, per-kind, per-UTC-day cap on calls and texts, checked at
# confirm before any provider request (#216, human-gate spec 6.1).
DAILY_CAP_REACHED = 'daily_cap_reached'
PAYLOAD_INVALID = 'payload_invalid'
PROVIDER_ERROR = 'provider_error'
EXTRACTION_AMBIGUOUS = 'extraction_ambiguous'
EMERGENCY_INDICATED = 'emergency_indicated'
STALE_SOURCE_DATA = 'stale_source_data'
# The payload about to execute does not hash to what the human approved
# (#559, human-gate spec 8.3): a writer past the ORM seal, or a confirmation
# minted before digests existed. Never executes.
APPROVED_PAYLOAD_MISMATCH = 'approved_payload_mismatch'

ALL = (
    PROVIDER_NOT_CONFIGURED, DAILY_CAP_REACHED,
    PAYLOAD_INVALID, PROVIDER_ERROR, EXTRACTION_AMBIGUOUS,
    EMERGENCY_INDICATED, STALE_SOURCE_DATA, APPROVED_PAYLOAD_MISMATCH,
    CONTACT_NOT_ALLOWLISTED, OUTSIDE_CALLING_HOURS, CALLS_NOT_ENABLED,
    CALL_IN_PROGRESS,
)


# ---------------------------------------------------------------------------
# The payload seal, closed as a class (#620)
# ---------------------------------------------------------------------------

#: Fixed text, never built from the exception: PayloadSealed's message names
#: the action id, and the reflection rule keeps caller-adjacent text off the
#: wire (docs/agent-task-guide.md section 2).
SEALED_MESSAGE = ('This action has already been approved. Its payload is '
                  'sealed and cannot change; propose a new action instead.')


def register_error_handlers(app):
    """PayloadSealed answers 409 wherever it is raised.

    #566 caught it at the one review route that had produced a 500; any
    other raise site (a future writer, another route, a background job)
    still answered an unhandled 500. One handler closes the class.
    """
    import logging

    from flask import jsonify

    from r6.actions.models import PayloadSealed

    logger = logging.getLogger(__name__)

    def _render_payload_sealed(exc):
        logger.info('payload seal refused a write: %s', exc)
        return jsonify({'error': SEALED_MESSAGE}), 409

    app.register_error_handler(PayloadSealed, _render_payload_sealed)

