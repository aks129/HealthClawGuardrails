"""Exceptions to the dependency audit stay narrow and end on their own.

Each MUTATION below was run and turned its test red (2026-12-22).
"""
import datetime
import importlib.util
import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    'audit_exceptions', ROOT / 'scripts' / 'audit_exceptions.py')
ax = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ax)

DAY = datetime.date


def _entry(advisory, approved, last_day):
    return ax.AuditException(advisory=advisory, package='example',
                             approved=approved, last_day=last_day,
                             reason='synthetic', approval='synthetic')


ONE = _entry('CVE-2030-1', DAY(2030, 1, 1), DAY(2030, 1, 9))
TOO_LONG = _entry('CVE-2030-2', DAY(2030, 1, 1), DAY(2030, 3, 1))


@pytest.fixture
def listed(monkeypatch):
    monkeypatch.setattr(ax, 'EXCEPTIONS', (ONE, TOO_LONG))


@pytest.mark.parametrize('day, expected', [
    (DAY(2029, 12, 31), []), (DAY(2030, 1, 1), [ONE]),
    (DAY(2030, 1, 9), [ONE]), (DAY(2030, 1, 10), [])])
def test_an_exception_applies_only_between_its_dates(listed, day, expected):
    """MUTATION: change either <= to < in live(), or drop the MAX_DAYS test."""
    assert ax.live(day) == expected


def test_every_exception_names_one_advisory_a_reason_an_approval_and_a_near_date():
    """MUTATION: set the real entry's last_day to 2027-03-09, or empty its
    approval."""
    for e in ax.EXCEPTIONS:
        assert re.fullmatch(r'(CVE-\d{4}-\d+|GHSA(-[a-z0-9]{4}){3}|PYSEC-\d{4}-\d+)',
                            e.advisory)
        assert e.package and len(e.reason) > 40
        assert re.fullmatch(r'https://github\.com/\S+#issuecomment-\d+', e.approval)
        assert 0 <= (e.last_day - e.approved).days <= ax.MAX_DAYS


def test_the_printed_flags_name_only_live_exceptions(listed, monkeypatch, capsys):
    """MUTATION: print from EXCEPTIONS instead of the live entries, or read
    the clock without UTC."""
    class Clock(datetime.datetime):
        day = 9

        @classmethod
        def now(cls, tz=None):
            assert tz is datetime.timezone.utc
            return cls(2030, 1, cls.day, 23, 59, tzinfo=tz)

    monkeypatch.setattr(ax.datetime, 'datetime', Clock)
    assert ax.main() == 0
    out = capsys.readouterr()
    assert out.out.strip() == '--ignore-vuln CVE-2030-1'
    assert 'CVE-2030-1 (example) applies until 2030-01-09' in out.err
    Clock.day = 10
    assert ax.main() == 0
    out = capsys.readouterr()
    assert out.out.strip() == ''
    assert 'CVE-2030-1 (example) does not apply today' in out.err


def test_ci_takes_its_exceptions_only_from_the_reviewed_list():
    """MUTATION: move the substitution off the pip-audit line into a comment,
    or write an --ignore-vuln flag into the workflow."""
    text = (ROOT / '.github/workflows/ci.yml').read_text()
    job = text.split('  dependency-audit:', 1)[1].split('\n  compliance-gates:', 1)[0]
    runs = [line for line in job.splitlines()
            if 'pip-audit --strict' in line and not line.lstrip().startswith('#')]
    assert len(runs) == 1
    assert runs[0].endswith(' $(uv run python scripts/audit_exceptions.py)')
    assert '--ignore-vuln' not in text


def test_nothing_here_calls_imagemath():
    """The reason given for the Pillow exception, checked.

    MUTATION: add `from PIL import ImageMath` to r6/sdc/pdf.py, or search a
    tree git does not track.
    """
    hits = subprocess.run(
        ['git', 'grep', '-l', 'ImageMath', '--', '*.py'],
        cwd=ROOT, capture_output=True, text=True)
    assert hits.returncode == 0, hits.stderr  # 1: the search saw nothing
    found = set(hits.stdout.split())
    assert 'tests/test_audit_exceptions.py' in found
    assert found <= {
        'scripts/audit_exceptions.py', 'tests/test_audit_exceptions.py'}
