"""The connector walkthrough at least parses, bash and its embedded checker both.

`services/agent-orchestrator/qa/oauth-walkthrough.sh` is run by hand against
a deployed pair, so nothing else in CI would notice a syntax error until the
day somebody needs it. These tests never execute it: its default target is a
live host, and a test suite has no business reaching one.
"""
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "services" / "agent-orchestrator" / "qa" / "oauth-walkthrough.sh"
OPEN = "<<'PY_TOOLS'"
CLOSE = "PY_TOOLS"


def _embedded_checker(text: str) -> str:
    lines = text.splitlines()
    starts = [i for i, line in enumerate(lines) if line.rstrip().endswith(OPEN)]
    assert len(starts) == 1, f"expected one {OPEN} heredoc, found {len(starts)}"
    start = starts[0] + 1
    ends = [i for i in range(start, len(lines)) if lines[i] == CLOSE]
    assert ends, f"the {OPEN} heredoc is never closed"
    return "\n".join(lines[start:ends[0]]) + "\n"


def test_the_script_is_there():
    assert SCRIPT.is_file(), f"{SCRIPT} is missing"


def test_bash_parses_it():
    result = subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True, text=True)
    assert result.returncode == 0, result.stderr


def test_bash_refuses_a_broken_copy(tmp_path):
    # The check above can fail: an unclosed `if` is a parse error.
    broken = tmp_path / "broken.sh"
    broken.write_text(SCRIPT.read_text() + "\nif true; then\n")
    result = subprocess.run(["bash", "-n", str(broken)], capture_output=True, text=True)
    assert result.returncode != 0


def test_the_embedded_checker_compiles():
    source = _embedded_checker(SCRIPT.read_text())
    compile(source, f"{SCRIPT.name}:PY_TOOLS", "exec")


def test_a_broken_checker_does_not_compile():
    source = _embedded_checker(SCRIPT.read_text()) + "def broken(:\n"
    with pytest.raises(SyntaxError):
        compile(source, "broken", "exec")


@pytest.mark.skipif(shutil.which("shellcheck") is None, reason="shellcheck not installed")
def test_shellcheck_finds_no_errors():
    result = subprocess.run(
        ["shellcheck", "-S", "error", str(SCRIPT)], capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
