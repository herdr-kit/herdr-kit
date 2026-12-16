# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The 0.72.0 release: its entry names the new table, how to roll it out and how to go back to 0.71.2, and the version is
the same in the three places that carry it."""
import re
import tomllib
from pathlib import Path

from release_docs import changelog_entry, is_private_repo
from test_docs0663 import bullet
from test_docs0664 import public_changelog

ROOT = Path(__file__).resolve().parents[1]
CHANGELOG = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
VERSION = "0.72.0"


def test_the_release_entry_says_how_to_go_back():
    rollback = bullet(changelog_entry(CHANGELOG, f"## {VERSION}"), "Rollback:")
    for command in ("hk compact install --release v0.71.2",
                    "git -C ~/.local/share/herdr-kit checkout --detach v0.71.2",
                    "sh <0.71.2 folder>/install.sh --in-place"):
        assert command in rollback, command
    assert "`hk compact install --release-file`" in rollback and "the 0.71.2 archive" in rollback
    assert rollback.index("auto_update = false") < rollback.index("checkout --detach v0.71.2")
    assert "`[hook_watch]`" in rollback


def test_the_release_entry_names_the_table_and_how_it_rolls_out():
    entry = changelog_entry(CHANGELOG, f"## {VERSION}")
    assert "`[hook_watch]`" in entry and "Rollout:" in entry


def test_the_version_is_the_same_in_the_three_places():
    assert (ROOT / "VERSION").read_text(encoding="utf-8").strip() == VERSION
    plugin = tomllib.loads((ROOT / "plugin" / "herdr-plugin.toml").read_text(encoding="utf-8"))
    assert plugin["version"] == VERSION
    headings = [h for h in re.findall(r"^## (\S+)", public_changelog(), re.M) if h != "Unreleased"]
    assert headings, "the public changelog has no version heading"
    assert headings[0] == VERSION
    if is_private_repo():                                                  # the entry sits above the 0.71.2 one
        assert CHANGELOG.index(f"\n## {VERSION}\n") < CHANGELOG.index("\n## 0.71.2\n")
