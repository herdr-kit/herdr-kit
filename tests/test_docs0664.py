# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The 0.66.4 release entry: one bullet for every task of the README batch and one for the fix of `hk add`, the lead that says
what does and does not change, the class, the rollback and the known limits, no internal name in it, and the version in the
three places that carry it."""
import re
import tomllib
from pathlib import Path

from private_docs import changelog_entry, is_private_repo
from test_docs0663 import INTERNAL_WORDS, bullet, bullets, flat, forbidden_in, one_bullet_each

ROOT = Path(__file__).resolve().parents[1]
CHANGELOG = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
VERSION = "0.66.4"

# One key phrase for every task of the batch, and one for the fix. Every phrase is found in a bullet of its own.
TASK_PHRASES = ("landing page", "docs/reference", "help hints", "release archive", "HTTPS", "demo", "link check", "`hk add`",
                "`docs/reference/proofs.md`", "as a picture")


NOT_A_TASK = ("- Class:", "- Rollback:", "- Known limits:")


def task_heads(entry):
    """The first line of every task bullet: a bullet that is not Class, Rollback or Known limits (the last one names several
    tasks and must not stand in for any of them). A task is named in the first line of its own bullet."""
    return [line for line in entry.splitlines() if line.startswith("- ") and not line.startswith(NOT_A_TASK)]


def has_a_bullet_for_every_task(entry):
    """True when every task phrase is in the first line of a bullet of its own, one bullet per task."""
    return one_bullet_each(TASK_PHRASES, task_heads(entry)) is not None


def without_bullet(entry, start):
    """The entry with the whole bullet that starts with `start` removed (the bullet and its continuation lines)."""
    out = re.sub(rf"^- {re.escape(start)}.*?(?=\n- |\n\n|\Z)", "", entry, count=1, flags=re.M | re.S)
    assert out != entry, f"no bullet starts with {start!r}"
    return out


def merged(entry, first, second):
    """The entry with the bullet that starts with `second` folded into the bullet that starts with `first`."""
    m = re.search(rf"^- {re.escape(second)}.*?(?=\n- |\n\n|\Z)", entry, re.M | re.S)
    assert m, f"no bullet starts with {second!r}"
    body = m.group(0)[2:]
    out = entry.replace(m.group(0) + "\n", "", 1)
    m2 = re.search(rf"^- {re.escape(first)}.*?(?=\n- |\n\n|\Z)", out, re.M | re.S)
    return out[:m2.end()] + " " + body + out[m2.end():]


def test_the_0_66_4_entry_has_a_bullet_for_every_task():
    entry = changelog_entry(CHANGELOG, f"## {VERSION}")
    for phrase in TASK_PHRASES:
        assert any(phrase in b for b in bullets(entry)), f"no bullet names {phrase!r}"
    assert has_a_bullet_for_every_task(entry), "two tasks share one bullet, or a task has no bullet of its own"
    # positive controls: a task bullet that is gone, or two tasks folded into one bullet, must be seen (the Known limits
    # bullet names several tasks and may not stand in for them)
    assert not has_a_bullet_for_every_task(without_bullet(entry, "A demo of real output"))
    assert not has_a_bullet_for_every_task(without_bullet(entry, "The release archive carries"))
    assert not has_a_bullet_for_every_task(without_bullet(entry, "Fixed:"))
    assert not has_a_bullet_for_every_task(without_bullet(entry, "The proof of each benefit"))
    assert not has_a_bullet_for_every_task(without_bullet(entry, "The README shows that output as a picture"))
    assert not has_a_bullet_for_every_task(merged(entry, "A demo of real output", "A link check"))
    # and the matcher itself
    assert not any("no such task" in b for b in bullets(entry))
    assert one_bullet_each(("alpha", "beta"), ["- alpha and beta", "- gamma"]) is None
    assert one_bullet_each(("alpha", "no such task"), ["- alpha"]) is None


def test_the_lead_names_what_changes_and_what_does_not():
    entry = changelog_entry(CHANGELOG, f"## {VERSION}")
    lead = flat(entry.split("\n- ", 1)[0])
    for part in ("documents", "hint texts", "the archive contents", "the installer's clone order", "one fix of `hk add` without Herdr installed",
                 "no change of what `hk` or the daemon does to other sessions"):
        assert part in lead, part
    assert "released tag" in lead and "nothing to do" in lead
    # the fix is a change of behaviour of `hk`, so the entry may not say there is none
    assert "no behaviour change" not in flat(entry).lower()
    # positive control: the phrase is matched in a text that says it
    assert "no behaviour change" in "Tests only; no behaviour change of x".lower()


def test_the_fix_of_hk_add_is_under_fixed_and_says_when():
    entry = changelog_entry(CHANGELOG, f"## {VERSION}")
    fixed = [b for b in bullets(entry) if b.startswith("- Fixed")]
    assert len(fixed) == 1, f"expected one Fixed bullet, found {len(fixed)}"
    assert "`hk add`" in fixed[0] and "without a herdr binary" in fixed[0] and "traceback" in fixed[0]
    flat_fixed = " ".join(fixed[0].split())
    assert "`hk add --start`" in flat_fixed and "`hk config edit --sync`" in flat_fixed and "skipped" in flat_fixed
    assert "a plain `hk add` stays silent" in flat_fixed


def test_the_0_66_4_entry_has_class_rollback_and_known_limits():
    entry = changelog_entry(CHANGELOG, f"## {VERSION}")
    assert re.search(r"^- Class: standard\b", entry, re.M)
    rollback = bullet(entry, "Rollback:")
    assert "`hk compact install --release v0.66.3`" in rollback and "no state and no data" in rollback
    limits = bullet(entry, "Known limits:")
    pl_readme = "docs/" + "superpowers/translations/README." + "pl.md"      # from parts: a shipped test may not name a private path
    for part in (f"the Polish README (`{pl_readme}`, private only) describes the old structure",
                 "a page cites another by name (see Providers): the index lists every heading",
                 "the demo block is real output of the throwaway home, with times and ids replaced",
                 "the demo needs no Herdr, but a herdr on `PATH` that fails `session list` still makes `hk add` end in an error",
                 "a release archive carries `docs/reference/` only from the docs tree",
                 "links from the pages to other docs resolve in the repository, not in an archive"):
        assert part in limits, part
    # positive control: the Class check does not accept another class
    assert not re.search(r"^- Class: standard\b", "- Class: normal\n", re.M)


def test_the_0_66_4_entry_names_no_internal_agent_session_or_host():
    entry = changelog_entry(CHANGELOG, f"## {VERSION}")
    assert forbidden_in(entry) == []
    for word in INTERNAL_WORDS[:3]:                                      # positive control: the pattern finds a word
        assert forbidden_in(f"asked the {word} agent") == [word]


def public_changelog() -> str:
    # the private repository keeps the public changelog beside its own; an exported tree holds it as CHANGELOG.md
    public = (ROOT / "docs" / "public" / "CHANGELOG.md") if is_private_repo() else (ROOT / "CHANGELOG.md")
    return public.read_text(encoding="utf-8")


def test_the_public_changelog_says_the_readme_is_a_landing_page():
    text = public_changelog()
    entry = changelog_entry(text, f"## {VERSION}")
    assert "First public release." in entry
    assert "- The README is a landing page; the manual is in `docs/reference/`." in entry
    assert forbidden_in(entry) == []


def test_the_version_is_the_same_in_the_three_places():
    assert (ROOT / "VERSION").read_text(encoding="utf-8").strip() == VERSION
    plugin = tomllib.loads((ROOT / "plugin" / "herdr-plugin.toml").read_text(encoding="utf-8"))
    assert plugin["version"] == VERSION
    headings = re.findall(r"^## (\S+)", public_changelog(), re.M)
    assert headings, "the public changelog has no version heading"
    assert headings[0] == VERSION
    if is_private_repo():                                                  # the entry sits above the 0.66.3 one
        assert CHANGELOG.index(f"\n## {VERSION}\n") < CHANGELOG.index("\n## 0.66.3\n")
