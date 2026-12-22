"""Exceptions to the dependency audit stay narrow and end on their own."""
import datetime
import importlib.util
import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location(
    'audit_exceptions', ROOT / 'scripts' / 'audit_exceptions.py')
ax = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(ax)

PILLOW = 'CVE-2026-137940'


def _ids(day):
    return [e.advisory for e in ax.live(day)]


def test_the_pillow_exception_ends_on_its_date():
    assert PILLOW not in _ids(datetime.date(2026, 12, 21))
    assert PILLOW in _ids(datetime.date(2026, 12, 22))
    assert PILLOW in _ids(datetime.date(2027, 1, 9))
    assert PILLOW not in _ids(datetime.date(2027, 1, 10))


def test_every_exception_names_one_advisory_a_reason_and_a_near_date():
    for e in ax.EXCEPTIONS:
        assert re.fullmatch(r'(CVE-\d{4}-\d+|GHSA(-[a-z0-9]{4}){3}|PYSEC-\d{4}-\d+)',
                            e.advisory)
        assert e.package and len(e.reason) > 40
        assert 0 <= (e.last_day - e.approved).days <= ax.MAX_DAYS


def test_the_printed_flags_name_only_live_exceptions(monkeypatch, capsys):
    class Clock(datetime.datetime):
        day = 9

        @classmethod
        def now(cls, tz=None):
            return cls(2027, 1, cls.day, 23, 59, tzinfo=tz)

    monkeypatch.setattr(ax.datetime, 'datetime', Clock)
    assert ax.main() == 0
    assert capsys.readouterr().out.strip() == f'--ignore-vuln {PILLOW}'
    Clock.day = 10
    assert ax.main() == 0
    assert capsys.readouterr().out.strip() == ''


def test_ci_takes_its_exceptions_only_from_the_reviewed_list():
    text = (ROOT / '.github/workflows/ci.yml').read_text()
    assert text.count('$(uv run python scripts/audit_exceptions.py)') == 1
    assert '--ignore-vuln' not in text


def test_nothing_here_calls_imagemath():
    """The reason given for the Pillow exception, checked."""
    hits = subprocess.run(
        ['git', 'grep', '-l', 'ImageMath', '--', '*.py'],
        cwd=ROOT, capture_output=True, text=True)
    assert hits.returncode in (0, 1), hits.stderr
    assert set(hits.stdout.split()) <= {
        'scripts/audit_exceptions.py', 'tests/test_audit_exceptions.py'}
