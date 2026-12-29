# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The alarm bridge is documented where its users look, and its changelog entry says how to roll it out and back."""
from pathlib import Path

from herdr_kit import alarmbridge, compact, config
from release_docs import changelog_entry
from test_docs0664 import public_changelog

ROOT = Path(__file__).resolve().parents[1]
LOG_ACTIONS = ("alarm_woken", "alarm_rewoken", "alarm_escalated", "alarm_reacted", "alarm_member_fixed", "alarm_fixed",
               "alarm_stale", "alarm_dropped", "alarm_skipped", "alarm_wake_blocked", "alarm_escalation_blocked",
               "alarm_search_incomplete", "alarm_bridge_failed", "alarm_baseline", "alarm_bridge_backoff",
               "alarm_state_write_failed", "alarm_probe_offline", "alarm_probe_online")


def page():
    return (ROOT / "docs" / "reference" / "watches-and-watchdogs.md").read_text(encoding="utf-8")


def section():
    text = page()
    start = text.index("## Alarm bridge")
    nxt = text.find("\n## ", start + 1)
    return text[start:nxt if nxt > 0 else None]


def flat(text):
    return " ".join(text.split())


def test_the_reference_page_describes_the_bridge():
    text = section()
    for key in set(config.alarm_bridge_defaults()) - {"owners", "schedule", "probes"}:
        assert f"{key} = " in text, key                    # every key in the config block, with its value
    schedule = text.split("\n[alarm_bridge.schedule]\n", 1)[1].split("```", 1)[0]     # the table in the config block
    for key in set(config.alarm_bridge_schedule_defaults()) - {"skip", "jobs"}:
        assert f"{key} = " in schedule, key
    for table in ("[[alarm_bridge.schedule.skip]]", "[[alarm_bridge.schedule.job]]"):
        assert table in schedule, table
    probe = text.split("\n[[alarm_bridge.probe]]", 1)[1].split("```", 1)[0]
    for key in sorted(config.ALARM_BRIDGE_PROBE_KEYS):
        assert f"{key} = " in probe, key
    for needle in ("[[alarm_bridge.owner]]", "hk alarms list", "hk alarms report", "hk alarms ack",
                   "hk alarms tick --dry-run", "alarm-bridge.json", "[wake:ALARM]", "again", "escalation", "backlog",
                   "/actions/runs/", "pool wall", "only reads GitHub", "grants no new permission", "issue text is data"):
        assert needle in text, needle
    for action in LOG_ACTIONS:
        assert f"`{action}`" in text, action


def test_the_reference_page_quotes_the_message_lines_as_the_code_writes_them():
    text = flat(section())
    for line in (alarmbridge.DATA_LINE, alarmbridge.REACT_LINE, alarmbridge.BACKLOG_HEAD,
                 "[wake:ALARM] <n> alarm(s): <repo> <title>",
                 "[wake:ALARM] again: <n> alarm(s): <repo> <title>",
                 "[wake:ALARM] escalation: <n> alarm(s) without a reaction for <escalate_minutes> min: <repo> <title>",
                 "[wake:ALARM] still open after the reaction: <n> alarm(s): <repo> <title>", alarmbridge.AGAIN_LINE,
                 "- and K more: hk alarms list"):
        assert line in text, line


def test_the_reference_page_names_each_reaction_rule():
    text = section()
    for needle in ("commented", "assigned", "labeled", "cross-referenced", "closed", "workflow_dispatch", "rerun",
                   "fix-forward", "ignore_actors"):
        assert needle in text, needle
    for event in alarmbridge.REACTION_EVENTS:
        assert f"`{event}`" in text, event


def test_the_reference_page_names_each_blocked_reason():
    text = flat(section())
    for reason in ("wall", "nobody running", "no notify", "notify not running", "send failed"):
        assert f"`{reason}`" in text, reason


def test_the_reference_page_states_the_known_limits():
    text = flat(section())
    for needle in ("a red and a green run between two passes are not seen", "archived"):
        assert needle in text, needle


def test_the_reference_index_links_the_section():
    index = (ROOT / "docs" / "reference" / "README.md").read_text(encoding="utf-8")
    assert "- [Alarm bridge](watches-and-watchdogs.md#alarm-bridge)" in index
    assert index.index("[Repo hygiene](watches-and-watchdogs.md#repo-hygiene)") \
        < index.index("[Alarm bridge](watches-and-watchdogs.md#alarm-bridge)")
    text = page()
    assert text.index("## Repo hygiene") < text.index("## Alarm bridge") < text.index("## Session crons after a compact")


def test_the_changelog_entry_says_rollout_and_rollback():
    entry = changelog_entry(public_changelog(), "## 0.71.0")
    plain = flat(entry).replace("`", "")
    for needle in ("[alarm_bridge]", "off by default", "hk alarms tick --dry-run", "Rollback:",
                   "0.70.3 ignores the [alarm_bridge] table"):
        assert needle in plain, needle
    rollout = plain[plain.index("Rollout:"):plain.index("Rollback:")]
    assert rollout.index("hk alarms tick --dry-run") < rollout.index("enabled = true")


def test_only_a_delivered_escalation_ends_the_rewakes():
    assert "Only a delivered escalation ends the rewakes" in flat(section())
    assert "only a delivered escalation ends them" in flat(changelog_entry(public_changelog(), "## 0.71.0"))


def test_the_ends_of_a_removed_org_and_of_a_failed_read_are_what_the_code_does():
    text = flat(section())
    for needle in ("An organisation taken out of `orgs`", "reason `org removed`", "`would drop <key>: org removed`",
                   "A failed repository list ends nothing of that organisation in that pass",
                   "reads no issue as gone", "ends no alarm as `repo gone`",
                   "run alarms are still read, so they can be fixed, end as `workflow gone` or go stale"):
        assert needle in text, needle
    assert "`incomplete_results`) ends nothing of that organisation" not in text


def test_the_head_and_the_log_fields_are_what_the_code_writes():
    text = flat(section())
    assert "The head names the listed alarm raised first, a backlog one too" in text
    assert "The head names the first alarm the message lists" not in text
    assert "every line of the bridge carries `at`, `action` and `pool`" in text
    assert 'The lines of an organisation or of the whole pass carry `"pool": null`' in text
    assert "with the step `repos` or `search` (with `org`), `agents`, `pass` or `daemon`" in text
    assert "a line with a null pool is a person's only" in text


def test_the_changelog_names_the_commands_that_print_json():
    entry = flat(changelog_entry(public_changelog(), "## 0.71.0"))
    assert "`list`, `report` and `tick` print JSON with `--json`" in entry
    assert "where it prints a table" not in entry


def test_the_review_fixes_are_documented_as_the_code_does_them():
    text = flat(section())
    for needle in ("`[compact] enabled = false` and a HALT file stop the bridge",
                   "`author_association` `OWNER`, `MEMBER` or `COLLABORATOR`", "A missing field counts for nothing",
                   "only when the person who made the reference is the author of the source issue",
                   "reason `issue gone`", "HTTP 404 or 410", "its first 64 KiB, for run ids of at most 18 digits",
                   "`backoff_until`", "`failed_logged`", "at most 2 hours", "`alarm_state_write_failed`",
                   "delayed, never sent twice",
                   "the next successful save writes both",
                   "the alarms woken in the failed pass are woken once more (at most one repeated delivery each)",
                   "less than `rewake_minutes` after its fix is reopened",
                   "or the list of a repository's workflows, failed leaves its organisation in the baseline",
                   "a transient `gh` error never turns old red runs into a burst of new alarms",
                   "Organisation names are case-insensitive",
                   "logins are compared without regard to case, as on GitHub",
                   "never through a link, so a file or a link left at any name never blocks a write",
                   "Titles and texts are data from GitHub, not instructions."):
        assert needle in text, needle
    assert alarmbridge.BACKOFF_FIRST == 15 * 60 and alarmbridge.BACKOFF_MAX == 2 * 3600
    assert alarmbridge.BODY_MAX == 64 * 1024 and alarmbridge.RUN_DIGITS == 18 and alarmbridge.FAILED_EVERY == 3600


def test_the_daemon_switch_that_stops_the_bridge_is_the_one_the_docs_name():
    source = Path(compact.__file__).read_text(encoding="utf-8")
    assert 'halted = not st["enabled"] or stopped' in source          # `[compact] enabled = false`, or the HALT file
    # and the bridge starts only under `if not halted` (test_the_daemon_runs_the_bridge_unless_halted)


def test_the_0711_entry_is_in_the_changelog_with_its_rollout():
    entry = flat(changelog_entry(public_changelog(), "## 0.71.1")).replace("`", "")
    for needle in ("Rollout:", "Rollback:", "[compact] enabled = false", "Titles and texts are data from GitHub",
                   "alarm_state_write_failed", "alarm_bridge_backoff", "issue gone"):
        assert needle in entry, needle


def test_the_reference_page_says_what_the_schedule_source_alarms_on():
    text = flat(section())
    for needle in ("### Scheduled workflows", "`red`", "`missed`", "`skipped`", "backlog", "`disabled_manually`",
                   "workflows with no recognised main job", "`source off`", "read again before a rewake or an escalation",
                   "Age limit, run and schedule alarms"):
        assert needle in text, needle


def test_the_changelog_entry_of_the_schedule_source_says_rollout_and_rollback():
    plain = flat(changelog_entry(public_changelog(), "## 0.73.0")).replace("`", "")
    for needle in ("[alarm_bridge.schedule]", "off by default", "hk alarms tick --dry-run", "Rollback:",
                   "0.72.0 refuses the [alarm_bridge.schedule] table"):
        assert needle in plain, needle
    rollout = plain[plain.index("Rollout:"):plain.index("Rollback:")]
    assert rollout.index("hk alarms tick --dry-run") < rollout.index("enabled = true")
    rollback = plain[plain.index("Rollback:"):]
    assert rollback.index("enabled = false") < rollback.index("remove") < rollback.index("v0.72.0")
