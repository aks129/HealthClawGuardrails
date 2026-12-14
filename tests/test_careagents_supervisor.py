"""CARE_ROLE=all: web and worker in one container (careagents/supervisor.py).

Agent Manager runs one container per agent with one port and a TCP probe. The
worker has no port, so it could not run beside the web role there. The
supervisor starts both and keeps the container honest: when either dies the
container exits, because a live web port with no worker accepts chat turns and
never answers them.

These tests start real child processes (small Python stand-ins) and send real
signals. They do not start gunicorn or the real worker, and they do not build
the image; the single-container run against a live gateway is in the PR text.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from careagents import healthcheck, supervisor
from tests.test_careagents_container_roles import WEB_ARGV, _cmd_script

pytestmark = pytest.mark.extension

REPO = Path(__file__).resolve().parent.parent


def _child(tmp_path: Path, name: str, body: str) -> list[str]:
    path = tmp_path / f"{name}.py"
    path.write_text(textwrap.dedent(body))
    return [sys.executable, str(path)]


def _launch(tmp_path, web_body, worker_body, **env):
    """The supervisor in its own process, so signals reach it as they do in a
    container. Returns the Popen; the children write markers under tmp_path."""
    web = _child(tmp_path, "web", web_body)
    worker = _child(tmp_path, "worker", worker_body)
    runner = tmp_path / "runner.py"
    runner.write_text(textwrap.dedent(f"""
        import sys
        from careagents import supervisor
        sys.exit(supervisor.run(web={web!r}, worker={worker!r}))
    """))
    return subprocess.Popen(
        [sys.executable, str(runner)], cwd=REPO,
        env={**os.environ, "PYTHONPATH": str(REPO),
             "MARK": str(tmp_path), "CARE_SUPERVISOR_GRACE_SECONDS": "5",
             **env})


def _wait_for(path: Path, seconds=10.0) -> bool:
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        if path.exists():
            return True
        time.sleep(0.05)
    return False


# A child that records that it started, then waits for SIGTERM and records it.
SERVES_UNTIL_TERM = """
    import os, signal, sys, time
    role = os.environ["CARE_ROLE"]
    mark = os.environ["MARK"]
    open(f"{mark}/{role}.started", "w").write(role)
    def stop(*_):
        open(f"{mark}/{role}.term", "w").write("1")
        sys.exit(0)
    signal.signal(signal.SIGTERM, stop)
    while True:
        time.sleep(0.1)
"""
DIES_AT_ONCE = """
    import os, sys
    open(os.environ["MARK"] + "/" + os.environ["CARE_ROLE"] + ".started", "w")
    sys.exit(3)
"""


def test_each_child_runs_under_its_own_role(tmp_path):
    proc = _launch(tmp_path, SERVES_UNTIL_TERM, SERVES_UNTIL_TERM)
    try:
        # The marker name is taken from CARE_ROLE, so a child that inherited
        # CARE_ROLE=all would write all.started and fail here.
        assert _wait_for(tmp_path / "web.started")
        assert _wait_for(tmp_path / "worker.started")
        assert not (tmp_path / "all.started").exists()
    finally:
        proc.send_signal(signal.SIGTERM)
        proc.wait(timeout=15)


def test_sigterm_reaches_both_children_and_exits_zero(tmp_path):
    """Both roles see the platform's SIGTERM and the container exits 0.

    This test alone does not pin the forwarding: `_stop` also terminates the
    second child, so removing the forward to the worker leaves it green. The
    grace-period test below goes red for that mutation (it measures how long
    stopping takes), and this one is the end-to-end happy path."""
    proc = _launch(tmp_path, SERVES_UNTIL_TERM, SERVES_UNTIL_TERM)
    assert _wait_for(tmp_path / "web.started")
    assert _wait_for(tmp_path / "worker.started")
    proc.send_signal(signal.SIGTERM)
    assert proc.wait(timeout=15) == 0
    assert (tmp_path / "web.term").exists()
    assert (tmp_path / "worker.term").exists()


def test_a_dead_worker_takes_the_container_down(tmp_path):
    """The failure that matters: web keeps its port open, the worker is gone,
    and chat turns queue forever. The container must exit, non-zero, with the
    web child stopped.

    MUTATION: looping only on the web child (ignoring the worker's exit)
    leaves this running until the timeout -> red."""
    proc = _launch(tmp_path, SERVES_UNTIL_TERM, DIES_AT_ONCE)
    code = proc.wait(timeout=15)
    assert code == 3
    assert _wait_for(tmp_path / "web.term"), "the surviving role was not stopped"


def test_a_dead_web_server_takes_the_container_down(tmp_path):
    proc = _launch(tmp_path, DIES_AT_ONCE, SERVES_UNTIL_TERM)
    assert proc.wait(timeout=15) == 3
    assert _wait_for(tmp_path / "worker.term")


def test_a_clean_exit_of_one_role_is_still_a_failure(tmp_path):
    # Neither role is meant to stop on its own. Exit 0 from one of them
    # must not report the container as having finished its work.
    clean = "import os,sys; open(os.environ['MARK']+'/web.started','w'); sys.exit(0)"
    proc = _launch(tmp_path, clean, SERVES_UNTIL_TERM)
    assert proc.wait(timeout=15) == 1


def test_a_child_that_ignores_sigterm_is_killed_after_the_grace(tmp_path):
    stubborn = """
        import os, signal, time
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        open(os.environ["MARK"] + "/" + os.environ["CARE_ROLE"] + ".started", "w")
        while True:
            time.sleep(0.1)
    """
    proc = _launch(tmp_path, stubborn, SERVES_UNTIL_TERM,
                   CARE_SUPERVISOR_GRACE_SECONDS="1")
    assert _wait_for(tmp_path / "web.started")
    assert _wait_for(tmp_path / "worker.started")
    start = time.monotonic()
    proc.send_signal(signal.SIGTERM)
    code = proc.wait(timeout=20)
    assert time.monotonic() - start < 10
    assert code == 1, "a killed child is not a clean stop"


# --- the web command is the web role's, not a second copy that can drift ---

def test_the_supervisors_web_command_is_the_dockerfiles_web_command():
    """Pins one definition of how the web process starts. WEB_ARGV is parsed
    from the Dockerfile's `web)` branch by the container-roles test.

    MUTATION: change --threads in supervisor.web_argv -> red."""
    assert supervisor.web_argv({}) == WEB_ARGV


def test_the_web_command_honours_port_and_worker_count():
    argv = supervisor.web_argv({"PORT": "9999", "CARE_WEB_WORKERS": "7"})
    assert argv[argv.index("--bind") + 1] == "0.0.0.0:9999"
    assert argv[argv.index("--workers") + 1] == "7"


def test_an_empty_port_falls_back_like_the_dockerfile_does():
    # `${PORT:-8600}` treats an empty value as unset.
    assert supervisor.web_argv({"PORT": ""})[3] == "0.0.0.0:8600"


def test_the_dispatch_in_the_dockerfile_reaches_the_supervisor():
    assert "all) exec python -m careagents.supervisor" in _cmd_script()


# --- readiness for the role -------------------------------------------------

def test_the_all_role_is_probed_on_the_web_port(monkeypatch):
    # A worker-style probe needs HEALTHCLAW_BASE and the mint secret and asks
    # HealthClaw; the web probe asks this container's /healthz, which already
    # reports whether HealthClaw sees a worker. `all` must take the web path.
    seen = []

    class _Resp:
        status = 200

        def __enter__(self):
            return self

        def __exit__(self, *_a):
            return False

    def fake_open(request, timeout):
        seen.append(request.full_url)
        return _Resp()

    monkeypatch.setattr(healthcheck.urllib.request, "urlopen", fake_open)
    assert healthcheck.healthy({"CARE_ROLE": "all", "PORT": "8700"}) is True
    assert seen == ["http://127.0.0.1:8700/healthz"]


# --- the runbook says what the code does ----------------------------------------

def test_the_runbook_documents_the_all_role_and_the_gateway_behaviour():
    """Docs change with behaviour. MUTATION: delete the CARE_SUPERVISOR_GRACE_SECONDS row from the runbook -> red."""
    runbook = (REPO / "docs" / "runbooks" / "careagents-durable-worker.md").read_text()
    for needle in ("CARE_ROLE=all", "careagents/supervisor.py", "CARE_SUPERVISOR_GRACE_SECONDS",
                   "model_policy", "CARE_REAL_RECORDS_MODEL_HOSTS", "ANTHROPIC_BASE_URL",
                   "audit_events.trace_id"):
        assert needle in runbook, needle
    # the default the runbook states is the one the code uses
    assert f"(default {int(supervisor.DEFAULT_GRACE_SECONDS)})" in runbook
