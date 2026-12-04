# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The 0.66.6 release: its entry says how to go back to 0.66.5."""
from pathlib import Path

from private_docs import changelog_entry
from test_docs0663 import bullet

ROOT = Path(__file__).resolve().parents[1]
CHANGELOG = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
VERSION = "0.66.6"


def test_the_release_entry_says_how_to_go_back():
    entry = changelog_entry(CHANGELOG, f"## {VERSION}")
    # what a reader copies: each one unbroken in the file
    for command in ("hk compact install --release v0.66.5",
                    "git -C ~/.local/share/herdr-kit checkout --detach v0.66.5",
                    "sh <0.66.5 folder>/install.sh --in-place"):
        assert command in entry, command
    rollback = bullet(entry, "Rollback:")
    assert "`hk compact install --release-file`" in rollback
    assert "the 0.66.5 archive" in rollback and "`SHA256SUMS`" in rollback and "`SHA256SUMS.sigstore.json`" in rollback
    assert rollback.index("auto_update = false") < rollback.index("checkout --detach v0.66.5")
    # 0.66.5 reads a marker only alone on its line: a note goes before its installer runs
    archive = rollback[rollback.index("The command of an unpacked archive"):]
    steps = ("take any note off the marker lines", "install.sh --in-place", "from a terminal", "open a new terminal")
    at = [archive.index(step) for step in steps]
    assert at == sorted(at), archive


def test_the_way_back_names_the_launch_files_that_0665_does_not_see():
    # 0.66.5 reads <generation>+<digest> as another generation: it does not count the session as using it
    rollback = bullet(changelog_entry(CHANGELOG, f"## {VERSION}"), "Rollback:")
    find = "`ps -axww -o args= | grep '/launch/[^/ ]*+[0-9a-f]*/settings.json'`"
    assert find in rollback, find
    assert rollback.index(find) < rollback.index("hk compact install --release v0.66.5")
    text = " ".join(rollback.split())
    assert "end every session" in text and "archive and remove the generation" in text
    assert "writes no new state" not in text
