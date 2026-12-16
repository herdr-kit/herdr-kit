# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The 0.71.2 release: its entry says how to go back to 0.71.1 and that no config changes. (The version in the three places is checked by
the test of the current release, tests/test_docs0720.py.)"""
from pathlib import Path

from release_docs import changelog_entry
from test_docs0663 import bullet

ROOT = Path(__file__).resolve().parents[1]
CHANGELOG = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
VERSION = "0.71.2"


def test_the_release_entry_says_how_to_go_back():
    rollback = bullet(changelog_entry(CHANGELOG, f"## {VERSION}"), "Rollback:")
    for command in ("hk compact install --release v0.71.1",
                    "git -C ~/.local/share/herdr-kit checkout --detach v0.71.1",
                    "sh <0.71.1 folder>/install.sh --in-place"):
        assert command in rollback, command
    assert "`hk compact install --release-file`" in rollback and "the 0.71.1 archive" in rollback
    assert rollback.index("auto_update = false") < rollback.index("checkout --detach v0.71.1")


def test_the_release_entry_says_that_no_config_changes_and_how_it_rolls_out():
    entry = changelog_entry(CHANGELOG, f"## {VERSION}")
    assert "No config change" in entry and "Rollout:" in entry
