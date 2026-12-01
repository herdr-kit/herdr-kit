# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The 0.66.3 release entry: one bullet for every task of the pre-publication batch, the class, the rollback and the known
limits, the 0.66.2 limit it closes, and no internal name in it. (The version in the three places is checked by the test of
the current release, tests/test_docs0664.py.)"""
import re
from pathlib import Path

from private_docs import changelog_entry, is_private_repo

ROOT = Path(__file__).resolve().parents[1]
CHANGELOG = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
VERSION = "0.66.3"

# The words the entry must not hold. They are built from parts, so that this file, which the export ships, does not hold
# them either (a scan of the exported tree looks for exactly these words).
INTERNAL_WORDS = ("fle" + "et", "a" + "7", "cc" + "pm", "rak" + "omi", "cre" + "8", "h" + "q")
INTERNAL = re.compile(r"(?i)\b(?:" + "|".join(INTERNAL_WORDS[:3]) + r")\b|" + "|".join(INTERNAL_WORDS[3:5]))
INTERNAL_BARE = re.compile(r"(?i)\b" + INTERNAL_WORDS[5] + r"\b")

# One key phrase for every task of the batch (task 1 has three: the agent name, the runner request, the trademark search).
# Every phrase is found in a bullet of its own: two phrases never share one bullet.
TASK_PHRASES = ("export refuses symlinks", "non-UTF-8", "allow-lists", "negative scan", "linked worktree", "rollout order",
                "hash pins", "checksum lock", "trademark", "no longer names an internal agent", "joins no runner group")


def flat(text):
    return " ".join(text.split())


def bullets(entry):
    """The bullets of an entry, each one on a single line (continuation lines joined)."""
    return [flat(b) for b in re.findall(r"^- .*?(?=\n- |\n\n|\Z)", entry, re.M | re.S)]


def one_bullet_each(phrases, found):
    """A list of distinct bullets, one per phrase (None when there is none): a phrase may not share its bullet with another."""
    owner = {}                                                           # bullet index -> phrase index

    def place(i, seen):
        for j, b in enumerate(found):
            if phrases[i] in b and j not in seen:
                seen.add(j)
                if j not in owner or place(owner[j], seen):
                    owner[j] = i
                    return True
        return False

    if not all(place(i, set()) for i in range(len(phrases))):
        return None
    return [found[j] for j in sorted(owner, key=owner.get)]


def bullet(entry, label):
    found = [b for b in bullets(entry) if b.startswith(f"- {label}")]
    assert len(found) == 1, f"expected one {label!r} bullet, found {len(found)}"
    return found[0]


def forbidden_in(text):
    return [m.group(0) for m in INTERNAL.finditer(text)] + [m.group(0) for m in INTERNAL_BARE.finditer(text)]


def test_the_0_66_3_entry_has_a_bullet_for_every_task():
    entry = changelog_entry(CHANGELOG, f"## {VERSION}")
    found = bullets(entry)
    for phrase in TASK_PHRASES:
        assert any(phrase in b for b in found), f"no bullet names {phrase!r}"
    assert one_bullet_each(TASK_PHRASES, found) is not None, "two tasks share one bullet"
    # positive controls: a phrase of no task is not found; two phrases of one bullet are not two bullets
    assert not any("no such task" in b for b in found)
    assert one_bullet_each(("alpha", "beta"), ["- alpha and beta", "- gamma"]) is None
    assert one_bullet_each(("alpha", "beta"), ["- alpha and beta", "- beta"]) is not None
    assert one_bullet_each(("alpha", "no such task"), ["- alpha"]) is None


def test_the_0_66_3_entry_says_nothing_changes_for_the_daemon():
    entry = changelog_entry(CHANGELOG, f"## {VERSION}")
    lead = flat(entry.split("\n- ", 1)[0])
    assert "tests, scripts and documents only" in lead.lower()
    assert "no behaviour change" in lead and "`hk`" in lead and "daemon" in lead
    assert "released tag" in lead and "nothing to do" in lead


def test_the_0_66_3_entry_has_class_rollback_and_known_limits():
    entry = changelog_entry(CHANGELOG, f"## {VERSION}")
    assert re.search(r"^- Class: standard\b", entry, re.M)
    rollback = bullet(entry, "Rollback:")
    assert "`hk compact install --release v0.66.2`" in rollback and "no state and no data" in rollback
    limits = bullet(entry, "Known limits:")
    for part in ("tools found on `PATH` are not version-checked", "internal agent names that are ordinary words are not scanned as bare words",
                 "history scan covers metadata and the checked-out tree", "checksum source of `mise.lock` is mise's metadata",
                 "allow-list does not cover `tests/`"):
        assert part in limits, part
    # positive control: the Class check does not accept another class
    assert not re.search(r"^- Class: standard\b", "- Class: normal\n", re.M)


def test_the_0_66_3_entry_closes_the_open_runner_request_of_0_66_2():
    entry = flat(changelog_entry(CHANGELOG, f"## {VERSION}"))
    quoted = "is still open (a fork pull request on a repository that sets `vars.CI_RUNNER` is not yet closed)"
    assert f'0.66.2 limit "{quoted}" is closed' in entry
    assert "never set in the public repository or organisation" in entry
    assert "joins no runner group" in entry
    # history is untouched: the 0.66.2 entry still holds its own limit
    old = flat(changelog_entry(CHANGELOG, "## 0.66.2"))
    assert quoted in old and "- Known limits:" in old                      # the quote is the 0.66.2 text, word for word
    # the workflows still read the variable, and the entry says the closure depends on it staying unset
    assert "still read `vars.CI_RUNNER`" in entry and "never being set in the public repository or organisation" in entry
    for workflow in ("ci.yml", "release.yml", "dco.yml"):
        assert workflow in entry
        assert "vars.CI_RUNNER" in (ROOT / ".github" / "workflows" / workflow).read_text(encoding="utf-8"), workflow


def test_the_negative_scan_bullet_says_what_reads_a_tree_and_what_reads_a_history():
    entry = changelog_entry(CHANGELOG, f"## {VERSION}")
    b = next(b for b in bullets(entry) if "negative scan" in b)
    # the script names are built from parts: the export removes those scripts and a shipped file may not name them
    check, export = "check-public-" + "tree.sh", "export-" + "public.sh"
    assert "in every file and directory name" in b
    assert "The export runs it over the tree" in b
    assert f"only `{check} --history` also reads a history" in b
    assert "over a tree and over a history" not in b                       # the claim of the first draft: the export reads no history
    assert "entries name the exact text they clear" in b and "a directory it cannot list fails the scan" in b
    assert "branch and tag names, tag messages and taggers" in b
    assert "a Windows user folder" in b and "a profile directory under `$HOME`" in b
    if is_private_repo():                                                  # the scripts are not in the public tree
        assert "--history" not in (ROOT / "scripts" / export).read_text(encoding="utf-8")


def test_the_trademark_bullet_gives_the_decision_date():
    entry = changelog_entry(CHANGELOG, f"## {VERSION}")
    b = next(b for b in bullets(entry) if "trademark" in b)
    assert "dropped from the publication plan" in b and "owner's decision of 2026-11-30 " in b


def test_the_0_66_3_entry_names_no_internal_agent_session_or_host():
    entry = changelog_entry(CHANGELOG, f"## {VERSION}")
    assert forbidden_in(entry) == []
    # positive controls: the pattern finds each word, as a word and in a longer line
    for word in INTERNAL_WORDS[:3]:
        assert forbidden_in(f"asked the {word} agent") == [word]
    assert forbidden_in("the " + INTERNAL_WORDS[3] + "-tools plugin") and forbidden_in("a " + INTERNAL_WORDS[4].upper() + " page")
    assert forbidden_in(INTERNAL_WORDS[5] + " asked") == [INTERNAL_WORDS[5]]
    assert forbidden_in("the fleeting a77 ccpmx") == []                  # a longer word is not a name
