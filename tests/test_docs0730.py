# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The 0.73.0 release: its entry says how to go back to 0.72.0. (The version in the three places is checked by the
test of the current release, tests/test_docs0740.py.)"""
from pathlib import Path

from release_docs import changelog_entry
from test_docs0663 import bullet

ROOT = Path(__file__).resolve().parents[1]
CHANGELOG = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
VERSION = "0.73.0"


def test_the_release_entry_says_how_to_go_back():
    rollback = bullet(changelog_entry(CHANGELOG, f"## {VERSION}"), "Rollback:")
    for command in ("hk compact install --release v0.72.0",
                    "git -C ~/.local/share/herdr-kit checkout --detach v0.72.0",
                    "sh <0.72.0 folder>/install.sh --in-place"):
        assert command in " ".join(rollback.split()), command
    assert rollback.index("enabled = false") < rollback.index("remove the table") < rollback.index("--release v0.72.0")
