"""Privacy policy section 5 names each directory r6/directory.py asks.

Reads `https://` literals in r6/directory.py only. A host from
configuration, an import or `http://` is not seen, nor is another module's,
and what is sent is not checked here.

MUTATION, each run against the committed tree:
  drop the AINPI entry from privacy.html section 5
      -> test_section_5_names_each_directory_host
  add a third `https://` address to r6/directory.py
      -> test_section_5_names_each_directory_host
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_section_5_names_each_directory_host():
    source = (ROOT / "r6" / "directory.py").read_text(encoding="utf-8")
    hosts = set(re.findall(r"https://([A-Za-z0-9.-]+)", source))
    # Exact, so a reader that finds nothing fails here.
    assert hosts == {"ainpi.dev", "npiregistry.cms.hhs.gov"}, (
        "r6/directory.py asks a different set of hosts: list each in "
        "privacy.html section 5, then update this set")
    text = (ROOT / "templates" / "privacy.html").read_text(encoding="utf-8")
    start = text.index('<h2 id="third-party">')
    section = text[start:text.index("<h2 ", start + 1)]
    for host in sorted(hosts):
        assert f"</strong> ({host})" in section, host
