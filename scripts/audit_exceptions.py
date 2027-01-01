#!/usr/bin/env python3
"""Reviewed, expiring exceptions to the Python dependency audit.

The audit fails on every known vulnerability. An entry here lets one named
advisory through until its date, and only when a person has approved it.
After that date the audit fails on it again with nobody having to remember.

Prints one `--ignore-vuln ID` per live entry, for ci.yml to pass to
pip-audit. If this script fails it prints nothing, so the audit runs with
no exceptions.
"""
from __future__ import annotations

import datetime
import sys
from typing import NamedTuple

# The longest an exception may run from the day it is approved.
MAX_DAYS = 30


class AuditException(NamedTuple):
    advisory: str
    package: str
    approved: datetime.date
    last_day: datetime.date  # inclusive, UTC
    reason: str
    approval: str  # link to the owner's approval


EXCEPTIONS = (
    AuditException(
        advisory='CVE-2026-137940',
        package='pillow',
        approved=datetime.date(2026, 12, 22),
        last_day=datetime.date(2027, 1, 9),
        reason='ImageMath can crash on a crafted image. Pillow comes in only '
               'through reportlab, and nothing here calls ImageMath. The fix '
               'is merged upstream and due in Pillow 13.1.0 on 2027-01-02. '
               'Remove this entry when the lockfile moves to 13.1.0.',
        approval='https://github.com/aks129/HealthClawGuardrails/pull/1280#issuecomment-7964330009'),
)


def live(today: datetime.date) -> list[AuditException]:
    return [e for e in EXCEPTIONS
            if e.approved <= today <= e.last_day
            and (e.last_day - e.approved).days <= MAX_DAYS]


def main() -> int:
    today = datetime.datetime.now(datetime.timezone.utc).date()
    entries = live(today)
    for e in EXCEPTIONS:
        state = f'applies until {e.last_day}' if e in entries else 'does not apply today'
        print(f'::warning::audit exception for {e.advisory} ({e.package}) '
              f'{state}', file=sys.stderr)
    print(' '.join(f'--ignore-vuln {e.advisory}' for e in entries))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
