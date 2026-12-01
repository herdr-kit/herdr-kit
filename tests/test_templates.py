# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Shipped instruction templates carry the contracts the platform relies on."""
from pathlib import Path

from private_docs import changelog_entry

REPO = Path(__file__).resolve().parents[1]


def test_hq_and_fleet_rules_carry_the_messages_contract():
    for f in ("hq/AGENTS.md", "fleet-rules.md"):
        text = (REPO / "templates" / f).read_text()
        for needle in ("hk inbox send", "--wake", "act on", "acknowledg", "cop"):
            assert needle in text, (f, needle)
    hq = (REPO / "templates" / "hq" / "AGENTS.md").read_text()
    assert "hk usage --messages" in hq and "subagent" in hq


def test_messages_contract_commands_parse_on_python_3_11_and_name_the_hook():
    # Python 3.11 argparse leaves `to` empty for `send --wake <agent> <text>`; the option goes last
    for f in ("hq/AGENTS.md", "fleet-rules.md"):
        text = (REPO / "templates" / f).read_text()
        assert "--wake <agent>" not in text and '"<text>" --wake' in text, f
        assert "inbox hook" in text, f


def test_messages_contract_keeps_replies_a_rule_requires():
    # "no acknowledgement replies" must not cancel an answer a channel's rule requires (accepted <ID>, paused tasks)
    for f in ("hq/AGENTS.md", "fleet-rules.md"):
        assert "a reply a rule requires" in (REPO / "templates" / f).read_text(), f


def test_hq_template_knows_its_setup_and_its_platform_rule():
    text = (REPO / "templates" / "hq" / "AGENTS.md").read_text()
    flat = " ".join(text.split())
    for needle in ("hk map", "hk map --section specialists", "hk process find", "hk process add",
                   "If no platform operator is named, you run these platform actions yourself with hk"):
        assert needle in flat, needle
    section = flat.split("## Platform actions: whose they are", 1)[1]
    assert "## Platform actions are not yours" not in text     # the heading must not contradict the self case
    assert section.strip().startswith("When `hk map --section platform` names an operator")


def test_changelog_0_34_upgrade_sets_the_operator_first_and_rollback_restores_the_hq_file():
    flat = " ".join(changelog_entry((REPO / "CHANGELOG.md").read_text(), "## 0.34.0").split())
    assert "set `[hq] specialists.platform` before" in flat
    assert "restore your HQ file" in flat


def test_hq_template_chooses_models_from_outcomes_and_keeps_an_improvement_ledger():
    text = (REPO / "templates" / "hq" / "AGENTS.md").read_text()
    flat = " ".join(text.split())
    for needle in ("hk spawn-policy outcomes", "hk improve add", "hk improve close", "hk improve list"):
        assert needle in flat, needle
    improve = flat.split("## Improve", 1)[1].split(" ## ", 1)[0]
    assert "guard" in improve and "gate" in improve


def test_hq_and_fleet_rules_look_for_work_already_started():
    # the same change was implemented twice; open PRs, branches and worktrees are checked first (2026-11-01)
    for f in ("hq/AGENTS.md", "fleet-rules.md"):
        flat = " ".join((REPO / "templates" / f).read_text().split())
        for needle in ("drafts included", "without a pull request", "git worktree list", "uncommitted",
                       "resume"):
            assert needle in flat, (f, needle)
