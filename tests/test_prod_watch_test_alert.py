"""prod-watch's test alert: proof that an alert reaches somebody.

A manual run with `test_alert` skips the production check and opens an issue
that says it is a test. These tests run the workflow's own shell step and its
own github-script body, the second against a fake octokit. They do not prove
that GitHub accepts the workflow or sends the notification: only a real
dispatch does.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

WORKFLOW = yaml.safe_load(
    (Path(__file__).parent.parent / ".github/workflows/prod-watch.yml")
    .read_text())
STEPS = {s.get("name"): s for s in WORKFLOW["jobs"]["watch"]["steps"]}
CHECK = STEPS["Check production"]
SYNC = STEPS["Sync the alert issues"]

OUTAGE = "prod-watch: production checks failing"
STALE = "prod-watch: deployed build is stale"
INCOMPLETE = "prod-watch: the watch is not running every check it declares"
TEST = "TEST ALERT - prod-watch: production checks failing"

HEALTHY = {"ok": True, "hard_ok": True, "complete": True, "checks": [],
           "missing": [], "unreadable": [],
           "builds": {"asserted": ["flask"], "failing": []}}
DOWN = {**HEALTHY, "ok": False, "hard_ok": False,
        "checks": [{"name": "healthclaw: alive", "ok": False}]}

# Keeps the issues between runs, so a sequence of runs can be replayed.
_HARNESS = r"""
const { script, runs, issues } = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const log = [];
(async () => {
  for (const [i, r] of runs.entries()) {
    const files = { 'result.txt': r.result };
    if (r.status) files['status.json'] = JSON.stringify(r.status);
    const fs = { readFileSync: (p) => {
      if (!(p in files)) throw new Error('ENOENT ' + p);
      return files[p];
    } };
    const find = (n) => issues.find(x => x.number === n);
    const github = { rest: {
      search: { issuesAndPullRequests: async () => (
        { data: { items: issues.filter(x => x.state === 'open') } }) },
      issues: {
        create: async ({ title, body }) => {
          issues.push({ number: 100 + issues.length, title, body, state: 'open' });
          log.push([i, 'create', title, body]);
        },
        createComment: async ({ issue_number, body }) =>
          log.push([i, 'comment', find(issue_number).title, body]),
        update: async ({ issue_number, ...change }) => {
          Object.assign(find(issue_number), change);
          log.push([i, change.state ?? 'edit', find(issue_number).title, change.body]);
        },
      } } };
    const env = { EXIT: r.exit, TEST_ALERT: r.test_alert };
    const fn = new Function('require', 'github', 'context', 'process',
      `return (async () => { ${script} })();`);
    await fn((m) => (m === 'fs' ? fs : require(m)), github,
      { serverUrl: 's', repo: { owner: 'o', repo: 'r' }, runId: i + 1 }, { env });
  }
  console.log(JSON.stringify({ log, issues }));
})();
"""


def _sync(runs, issues=()):
    """Replay runs through the workflow's github-script body."""
    node = shutil.which("node")
    if not node:
        if os.environ.get("CI"):
            pytest.fail("node is missing in CI, so the alarm path is untested")
        pytest.skip("node is not installed")
    issues = [{"number": 100 + i, "state": "open", **issue}
              for i, issue in enumerate(issues)]
    res = subprocess.run(
        [node, "-e", _HARNESS], capture_output=True, text=True, timeout=60,
        input=json.dumps({"script": SYNC["with"]["script"],
                          "runs": runs, "issues": issues}))
    assert res.returncode == 0, res.stderr
    out = json.loads(res.stdout.strip().splitlines()[-1])
    return out["log"], out["issues"]


def _open(issues):
    return {i["title"] for i in issues if i["state"] == "open"}


def _check(tmp_path, test_alert):
    """Run the check step's shell with stub `git` and `uv` on the PATH."""
    stubs = tmp_path / "bin"
    stubs.mkdir()
    for name, line in (("git", "echo " + "a" * 40),
                       ("uv", f'echo "$@" >> "{tmp_path}/uv-calls"')):
        (stubs / name).write_text(f"#!/bin/sh\n{line}\n")
        (stubs / name).chmod(0o755)
    output = tmp_path / "output"
    subprocess.run(
        ["bash", "-e", "-c", CHECK["run"]], cwd=tmp_path, timeout=60,
        capture_output=True, check=False,
        env={"PATH": f"{stubs}:{os.environ['PATH']}",
             "GITHUB_OUTPUT": str(output), "TEST_ALERT": test_alert})
    calls = tmp_path / "uv-calls"
    exit_code = output.read_text().strip().removeprefix("exit=")
    return exit_code, calls.read_text() if calls.exists() else ""


def _test_run():
    return {"exit": "1", "test_alert": "true", "status": None,
            "result": "TEST ALERT. Production was not checked."}


def _run(exit_code, status, test_alert=""):
    return {"exit": exit_code, "status": status, "result": "R",
            "test_alert": test_alert}


def test_a_test_alert_skips_the_production_check(tmp_path):
    """MUTATION: delete the TEST_ALERT branch from the shell step -> red."""
    exit_code, calls = _check(tmp_path, "true")
    assert calls == ""
    # Red on purpose: a green run would hide a red one from the last check.
    assert exit_code == "1"
    assert (tmp_path / "result.txt").read_text() == (
        "TEST ALERT. Production was not checked.\n")


@pytest.mark.parametrize("value", ["", "false"])
def test_any_other_run_checks_production(tmp_path, value):
    """Empty is what a scheduled run gets, `false` a plain manual one.

    MUTATION: test for `!= ""` or `!= "false"` instead -> red.
    """
    exit_code, calls = _check(tmp_path, value)
    assert "scripts/prod_watch.py" in calls
    assert exit_code == "0"


def test_the_input_is_off_by_default_and_reaches_both_steps():
    """The other tests set TEST_ALERT themselves, so only this one sees the
    workflow lose it. Without it in the second step, a test would fire the
    real outage alert.

    MUTATION: remove TEST_ALERT from either step's env -> red.
    """
    trigger = WORKFLOW[True]   # YAML 1.1 reads the key `on` as a boolean
    assert "schedule" in trigger
    declared = trigger["workflow_dispatch"]["inputs"]["test_alert"]
    assert declared["type"] == "boolean" and declared["default"] is False
    for step in (CHECK, SYNC):
        assert step["env"]["TEST_ALERT"] == "${{ inputs.test_alert }}"


def test_a_test_alert_cannot_cancel_a_waiting_run():
    """One pending run is kept per group, so the test needs its own.

    MUTATION: put the group back to `prod-watch` -> red.
    """
    assert WORKFLOW["concurrency"] == {
        "group": "prod-watch${{ inputs.test_alert && '-test' || '' }}",
        "cancel-in-progress": False}


def test_a_test_alert_opens_one_marked_issue():
    """MUTATION: give the test row the outage title -> red."""
    log, issues = _sync([_test_run()])
    assert [(e[1], e[2]) for e in log] == [("create", TEST)]
    assert "Production was not checked." in log[0][3]
    assert "Last checked" not in log[0][3]


@pytest.mark.parametrize("exit_code,status,left", [
    ("0", HEALTHY, set()),
    ("1", DOWN, {OUTAGE}),
    ("137", None, set()),
])
def test_the_next_normal_run_closes_it(exit_code, status, left):
    """Also when that run finds an outage, which then gets its own issue.

    MUTATION: make the test row resolve on `allPassed` -> red.
    """
    log, issues = _sync([_test_run(), _run(exit_code, status)])
    assert _open(issues) == left
    closing = [e[3] for e in log if e[1] == "comment" and e[2] == TEST]
    # It must not claim that a check passed.
    assert len(closing) == 1 and "passing" not in closing[0]


def test_a_test_alert_leaves_open_alarms_alone():
    """MUTATION: drop `!testing &&` from hardFailing -> red."""
    before = [{"title": t, "body": "the real failure"}
              for t in (OUTAGE, STALE, INCOMPLETE)]
    log, issues = _sync([_test_run()], before)
    assert [(e[1], e[2]) for e in log] == [("create", TEST)]
    assert [i["body"] for i in issues[:3]] == ["the real failure"] * 3
    assert _open(issues) == {OUTAGE, STALE, INCOMPLETE, TEST}


def test_a_second_test_alert_speaks_again():
    """An edit sends no notification, so a repeat has to comment.

    MUTATION: give the test row a constant fingerprint -> red.
    """
    log, _ = _sync([_test_run(), _test_run()])
    assert ("comment", TEST) in [(e[1], e[2]) for e in log if e[0] == 1]


@pytest.mark.parametrize("value", ["", "false"])
def test_a_normal_run_never_sends_a_test_alert(value):
    """MUTATION: make the test row fire on `true` -> red."""
    log, issues = _sync([_run("1", DOWN, value)])
    assert [(e[1], e[2]) for e in log] == [("create", OUTAGE)]
