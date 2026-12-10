# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The 0.70.1 release: its entry says how to go back to 0.70.0."""
from pathlib import Path

from private_docs import changelog_entry
from test_docs0663 import bullet

ROOT = Path(__file__).resolve().parents[1]
CHANGELOG = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
VERSION = "0.70.1"


def test_the_release_entry_says_how_to_go_back():
    rollback = bullet(changelog_entry(CHANGELOG, f"## {VERSION}"), "Rollback:")
    for command in ("hk compact install --release v0.70.0",
                    "git -C ~/.local/share/herdr-kit checkout --detach v0.70.0",
                    "sh <0.70.0 folder>/install.sh --in-place"):
        assert command in rollback, command
    assert "`hk compact install --release-file`" in rollback and "the 0.70.0 archive" in rollback
    assert rollback.index("auto_update = false") < rollback.index("checkout --detach v0.70.0")
    assert "`named` entry" in rollback

