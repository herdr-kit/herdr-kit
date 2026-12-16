# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The 0.71.1 release: its entry says how to go back to 0.71.0 and names the two additive state keys. (The version in the
three places is checked by the test of the current release, tests/test_docs0712.py.)"""
from pathlib import Path

from release_docs import changelog_entry
from test_docs0663 import bullet

ROOT = Path(__file__).resolve().parents[1]
CHANGELOG = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
VERSION = "0.71.1"


def test_the_release_entry_says_how_to_go_back():
    rollback = bullet(changelog_entry(CHANGELOG, f"## {VERSION}"), "Rollback:")
    for command in ("hk compact install --release v0.71.0",
                    "git -C ~/.local/share/herdr-kit checkout --detach v0.71.0",
                    "sh <0.71.0 folder>/install.sh --in-place"):
        assert command in rollback, command
    assert "`hk compact install --release-file`" in rollback and "the 0.71.0 archive" in rollback
    assert rollback.index("auto_update = false") < rollback.index("checkout --detach v0.71.0")
    assert "`alarm-bridge.json`" in rollback


def test_the_release_entry_names_the_additive_state_keys_and_no_config_change():
    entry = changelog_entry(CHANGELOG, f"## {VERSION}")
    assert "No config change" in entry and "`backoff_until`" in entry and "`failed_logged`" in entry
    assert "Rollout:" in entry
