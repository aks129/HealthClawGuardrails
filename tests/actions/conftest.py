"""Fixtures for the action-contract test package."""
import pytest


@pytest.fixture(autouse=True)
def _fresh_nonce_cache():
    """The step-up replay guard is a process-global cache; /confirm consumes
    nonces (single-use execution credential), so clear it around every test
    to keep token consumption from leaking across tests."""
    from r6.stepup import clear_nonce_cache
    clear_nonce_cache()
    yield
    clear_nonce_cache()


#: The operator's service, for calls that name it instead of the person
#: (playbooks with "identifies": "service"). Synthetic; tests that need it
#: unset delete it.
SERVICE_NAME = 'Example Call Service'
SERVICE_CALLBACK = '+14125550199'


@pytest.fixture(autouse=True)
def _service_identity(monkeypatch):
    monkeypatch.setenv('DELEGATED_CALLS_SERVICE_NAME', SERVICE_NAME)
    monkeypatch.setenv('DELEGATED_CALLS_SERVICE_CALLBACK', SERVICE_CALLBACK)
