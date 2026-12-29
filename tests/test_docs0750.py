# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The 0.75.0 release: its entry says how to go back to 0.74.0."""
from pathlib import Path

from release_docs import changelog_entry
from test_docs0663 import bullet

ROOT = Path(__file__).resolve().parents[1]
CHANGELOG = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
VERSION = "0.75.0"


def test_the_release_entry_says_how_to_go_back():
    rollback = bullet(changelog_entry(CHANGELOG, f"## {VERSION}"), "Rollback:")
    for command in ("hk compact install --release v0.74.0",
                    "git -C ~/.local/share/herdr-kit checkout --detach v0.74.0",
                    "sh <0.74.0 folder>/install.sh --in-place"):
        assert command in " ".join(rollback.split()), command
    for first in ("`gates`", "--min-free-mb"):                        # the older release rejects both
        assert rollback.index(first) < rollback.index("--release v0.74.0")
