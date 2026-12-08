# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The repo-hygiene watch is documented where its users look, and its changelog entry says how to roll it out and back."""
import re
from pathlib import Path

from private_docs import changelog_entry
from test_docs0664 import public_changelog

ROOT = Path(__file__).resolve().parents[1]
KEYS = ("enabled", "every_minutes", "orgs", "notify", "pr_open_hours", "red_check_hours", "bot_duplicates", "dedup_hours",
        "skip_repos", "owner")
KINDS = ("stale-pr", "stale-draft", "bot-duplicates", "red-check", "dead-branch", "no-delete-on-merge")


def page():
    return (ROOT / "docs" / "reference" / "watches-and-watchdogs.md").read_text(encoding="utf-8")


def section():
    text = page()
    start = text.index("## Repo hygiene")
    nxt = text.find("\n## ", start + 1)
    return text[start:nxt if nxt > 0 else None]


def test_the_reference_page_describes_the_watch():
    text = section()
    for needle in ("hk repo-hygiene run --dry-run", "hk repo-hygiene status", "repo-hygiene.json", "delete_branch_on_merge",
                   "[[repo_hygiene.owner]]", "owner not running", "no owner", "+N more", "blind"):
        assert needle in text, needle


def test_the_reference_page_names_every_kind_and_every_key():
    text = section()
    for kind in KINDS:
        assert f"`{kind}`" in text, kind
    for key in KEYS:
        assert key in text, key


def test_the_reference_page_describes_the_digest():
    text = section()
    for needle in ("repo-hygiene digest", "one message without a wake", "archive", "left out until the owner runs",
                   "the next pass", "no one needs to be asked first"):
        assert needle in text, needle


def test_the_changelog_entry_names_the_digest():
    entry = changelog_entry(public_changelog(), "## Unreleased")
    for needle in ("digest", "without a wake", "no-delete-on-merge", "Rollback:"):
        assert needle in entry, needle


def test_the_reference_page_says_it_only_reads_github():
    assert "never closes, deletes or merges" in section()


def test_the_changelog_entry_says_additive_rollout_and_rollback():
    text = public_changelog()
    entry = changelog_entry(text, "## 0.69.0")
    assert "Additive" in entry and "[repo_hygiene]" in entry and "hk repo-hygiene" in entry
    assert "Rollout:" in entry and entry.index("release") < entry.index("every copy of `hk`") < entry.index("keys")
    rollback = entry[entry.index("Rollback:"):]
    assert "remove the `[repo_hygiene]` table" in rollback and "--release v0.68.0" in rollback


def test_the_reference_page_describes_the_lock_the_limits_the_cap_and_the_wall():
    text = section()
    assert re.search(r"\block\b", text)
    for needle in ("at most 60 alarm lines", "exits 2", "repo_hygiene_truncated", "repo_hygiene_wall",
                   "not marked as sent", "`status` and `run --dry-run`",
                   "the whole message waits with it", "never sent, at any pass", "isCrossRepository", "double hyphen"):
        assert needle in text, needle


def test_the_changelog_entry_names_the_lock_the_limits_and_the_wall():
    entry = changelog_entry(public_changelog(), "## 0.69.0")
    assert re.search(r"\block\b", entry)
    for needle in ("repo_hygiene_truncated", "60 alarm lines", "repo_hygiene_wall"):
        assert needle in entry, needle
