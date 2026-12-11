# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The 0.70.3 release: its entry says how to go back to 0.70.2, and the compact reference says what holds back an
owed prompt."""
from pathlib import Path

from private_docs import changelog_entry
from test_docs0663 import bullet, flat

ROOT = Path(__file__).resolve().parents[1]
CHANGELOG = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
VERSION = "0.70.3"


def test_the_release_entry_says_how_to_go_back():
    rollback = bullet(changelog_entry(CHANGELOG, f"## {VERSION}"), "Rollback:")
    for command in ("hk compact install --release v0.70.2",
                    "git -C ~/.local/share/herdr-kit checkout --detach v0.70.2",
                    "sh <0.70.2 folder>/install.sh --in-place"):
        assert command in rollback, command
    assert "`hk compact install --release-file`" in rollback and "the 0.70.2 archive" in rollback
    assert rollback.index("auto_update = false") < rollback.index("checkout --detach v0.70.2")
    assert "`start-prompts-held.json`" in rollback
    assert "`input_guard`" in rollback


def test_the_release_entry_names_its_one_config_key():
    entry = changelog_entry(CHANGELOG, f"## {VERSION}")
    assert "`[features] input_guard`" in entry
    assert "No config change" not in entry


def test_the_compact_reference_says_what_holds_back_an_owed_prompt():
    text = flat((ROOT / "docs" / "reference" / "compact.md").read_text(encoding="utf-8"))
    for phrase in ("`input_held`", "`held wake`", "`held start prompt`", "`start_prompt`"):
        assert phrase in text, phrase
    owed = text[text.index("**Prompts held by a draft.**"):]
    owed = owed[:owed.index("**", len("**Prompts held by a draft.**"))]
    assert "only a HALT file stops them" in owed
    assert "`enabled = false`, `dry_run` or `exclude`" in owed


def test_the_compact_reference_names_every_held_prompt_and_when_an_owed_one_waits():
    from herdr_kit import compact
    text = flat((ROOT / "docs" / "reference" / "compact.md").read_text(encoding="utf-8"))
    owed = text[text.index("**Prompts held by a draft.**"):]
    owed = owed[:owed.index("**", len("**Prompts held by a draft.**"))]
    for kind in ("wake", "start", *compact.TYPED):            # every kind input_held is logged with
        assert f"`{kind}`" in owed, kind
    assert "after another daemon prompt" not in owed           # an owed start goes in the tick of an owed wake
    assert "a tick after a compact prompt" in owed
    assert "`start_prompt_dropped`" in owed
    entry = flat(changelog_entry(CHANGELOG, f"## {VERSION}"))
    assert "after another daemon prompt" not in entry and "`start_prompt_dropped`" in entry
