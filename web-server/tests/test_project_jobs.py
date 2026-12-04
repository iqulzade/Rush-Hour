"""The copies in cron-server/project-jobs/ are the cron server's files as fetched on 4 Dec 2026
and are never edited: each has the sha256 its README lists, and every copy is listed.
.gitattributes keeps their line ends LF."""

import hashlib
import re
from pathlib import Path

import pytest

FOLDER = Path(__file__).resolve().parents[2] / "cron-server" / "project-jobs"
LINE = re.compile(r"^([0-9a-f]{64})  (\S+)$", re.MULTILINE)
LISTED = {path: sha for sha, path in LINE.findall((FOLDER / "README.md").read_text(encoding="utf-8"))}


@pytest.mark.parametrize("path, sha", sorted(LISTED.items()))
def test_a_copy_is_the_servers_file(path, sha):
    assert hashlib.sha256((FOLDER / path).read_bytes()).hexdigest() == sha


def test_every_copy_is_listed():
    found = {p.relative_to(FOLDER).as_posix() for p in FOLDER.rglob("*") if p.is_file()}
    assert found - {"README.md"} == set(LISTED)
    assert len(LISTED) == 13
