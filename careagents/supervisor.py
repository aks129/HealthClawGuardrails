"""One container, both CareAgents roles: ``CARE_ROLE=all``.

Some platforms run one container per agent, expose one port, and probe that
port. The web role fits that shape. The durable worker (careagents/worker.py)
has no port, so a platform like that cannot start it as a second service. This
module starts both in one container:

* the web server, exactly the argv the ``web`` role runs (the Dockerfile and
  ``web_argv`` below are compared by tests/test_careagents_supervisor.py);
* ``python -m careagents.worker``.

The two share state the way two containers do, through the run queue in
HealthClaw and the account store at ``CARE_DATABASE_URL``. One container means
one filesystem, so a SQLite file works for a trial; it does not survive a
restart unless the path is on a volume, and real records need Postgres
(careagents/config.py).

Supervision, in the order it matters:

* If either process exits, the other is stopped and this process exits
  non-zero, so the platform restarts the container. A container whose worker
  died would still pass a TCP probe on the web port while nothing claimed a
  run.
* SIGTERM and SIGINT are forwarded to both children. The worker drains its
  leases on SIGTERM; gunicorn finishes open requests. After
  ``CARE_SUPERVISOR_GRACE_SECONDS`` (default 120) a child still running is
  killed.
* This process runs as the container's PID 1 through ``exec`` in the
  Dockerfile, so it receives the platform's SIGTERM directly.

Readiness: ``python -m careagents.healthcheck`` probes ``/healthz`` for this
role. That endpoint answers 503 when HealthClaw sees no fresh worker, so a
dead worker also fails the probe.
"""

from __future__ import annotations

import logging
import os
import signal
import subprocess
import sys
import time

logger = logging.getLogger("careagents.supervisor")

DEFAULT_GRACE_SECONDS = 120.0
_POLL_SECONDS = 0.2


def web_argv(env=None) -> list[str]:
    """The web role's command, as the Dockerfile's ``web)`` branch runs it."""
    env = os.environ if env is None else env
    return [
        "gunicorn", "careagents.wsgi:app",
        "--bind", f"0.0.0.0:{env.get('PORT') or '8600'}",
        "--workers", env.get("CARE_WEB_WORKERS") or "2",
        "--threads", "8",
        "--timeout", "180",
        "--access-logfile", "-",
        "--error-logfile", "-",
        "--access-logformat", '%(h)s "%(m)s %(U)s" %(s)s %(M)sms',
    ]


def worker_argv() -> list[str]:
    return [sys.executable, "-m", "careagents.worker"]


def _grace(env) -> float:
    try:
        value = float(env.get("CARE_SUPERVISOR_GRACE_SECONDS", ""))
    except ValueError:
        return DEFAULT_GRACE_SECONDS
    return value if value > 0 else DEFAULT_GRACE_SECONDS


def _stop(children: dict[str, subprocess.Popen], grace: float) -> None:
    for proc in children.values():
        if proc.poll() is None:
            proc.terminate()
    deadline = time.monotonic() + grace
    for name, proc in children.items():
        remaining = max(0.0, deadline - time.monotonic())
        try:
            proc.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            logger.error("%s did not stop within %.0fs; killing it", name,
                         grace)
            proc.kill()
            proc.wait()


def run(env=None, *, web=None, worker=None) -> int:
    """Start both roles and wait. Returns the process exit code.

    `web` and `worker` are argv lists; tests pass stand-ins.
    """
    env = os.environ if env is None else env
    grace = _grace(env)
    stopping = {"signal": False}
    children: dict[str, subprocess.Popen] = {}

    def forward(signum, _frame) -> None:
        stopping["signal"] = True
        for proc in children.values():
            if proc.poll() is None:
                proc.send_signal(signum)

    signal.signal(signal.SIGTERM, forward)
    signal.signal(signal.SIGINT, forward)

    child_env = dict(env)
    # Each child runs its own role code; the role names the process, not the
    # container's mode.
    for name, argv, role in (
            ("web", web or web_argv(env), "web"),
            ("worker", worker or worker_argv(), "worker")):
        children[name] = subprocess.Popen(argv, env={**child_env,
                                                     "CARE_ROLE": role})
    logger.info("careagents supervisor started web pid=%d worker pid=%d",
                children["web"].pid, children["worker"].pid)

    exited = None
    while exited is None:
        for name, proc in children.items():
            if proc.poll() is not None:
                exited = name
                break
        else:
            time.sleep(_POLL_SECONDS)

    code = children[exited].returncode
    if stopping["signal"]:
        _stop(children, grace)
        return 0 if all(p.returncode in (0, -signal.SIGTERM, -signal.SIGINT)
                        for p in children.values()) else 1
    logger.error("%s exited (code %s); stopping the other role so the "
                 "platform restarts the container", exited, code)
    _stop(children, grace)
    return code if code else 1


def main() -> None:
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"))
    raise SystemExit(run())


if __name__ == "__main__":
    main()
