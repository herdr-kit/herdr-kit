# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""alarm-bridge re-escalation: an alarm still open `reescalate_hours` after its reaction goes to `notify` again (no real
gh, no real inbox)."""
import pytest
from test_alarmbridge_react import H, ISSUE_KEY, M, closed, ev, rworld, to_agent, touch, woken
from test_alarmbridge_runs import RUN_KEY, run_url, world, wrun
from test_alarmbridge_schedules import KEY, REPO, cfg as schedule_cfg, red_and_woken, srun
from test_alarmbridge_tick import NOW, issue, make_cfg

from herdr_kit import alarmbridge as ab

HEAD = "[wake:ALARM] still open after the reaction: "
BOT = "github-actions[bot]"


def acked(tmp_path, monkeypatch, at=NOW + 10 * M, **kw):
    """Issue #7 woken at NOW and acked at `at`, with `reescalate_hours` 48."""
    w, cfg = woken(tmp_path, monkeypatch, make_cfg(reescalate_hours=48), **kw)
    assert ab.ack(cfg, ISSUE_KEY, "agent-a", now=at, path=w.path) == "acked"
    return w, cfg


def again(w):
    return [s for s in w.sent if s[1].startswith(HEAD)]


def test_an_alarm_still_open_after_its_reaction_goes_to_notify_every_48_hours(tmp_path, monkeypatch):
    w, cfg = acked(tmp_path, monkeypatch)
    at = NOW + 10 * M
    w.tick(cfg, at + 47 * H)
    assert again(w) == []
    res = w.tick(cfg, at + 48 * H)
    (to, text, wake), = again(w)
    assert (to, wake) == ("sess/agent-hq", True)
    assert text.startswith(HEAD + "1 alarm(s): acme/widgets #7")
    (line,) = [x for x in text.splitlines() if x.startswith("- ")]
    assert f"key {ISSUE_KEY}" in line and "owner agent-a" in line and f"reacted {ab.iso(at)} (ack)" in line
    assert "A reaction does not close an alarm" in text and "no new permission" in text
    assert res["sent"] == [{"to": "sess/agent-hq", "keys": [ISSUE_KEY], "mode": "reescalation", "text": text}]
    assert w.rec(ISSUE_KEY)["reescalated"] == [at + 48 * H] and w.rec(ISSUE_KEY)["reacted"]["how"] == "ack"
    w.tick(cfg, at + 49 * H)
    w.tick(cfg, at + 95 * H)
    assert len(again(w)) == 1
    w.tick(cfg, at + 96 * H)
    assert len(again(w)) == 2 and len(to_agent(w, "agent-a")) == 1
    (first, second) = w.actions("alarm_reescalated")
    assert (first["key"], first["to"], first["agent"]) == (ISSUE_KEY, "sess/agent-hq", "agent-a")


def test_off_by_default(tmp_path, monkeypatch):
    w, cfg = woken(tmp_path, monkeypatch)
    ab.ack(cfg, ISSUE_KEY, "agent-a", now=NOW + M, path=w.path)
    w.tick(cfg, NOW + 500 * H)
    assert len(w.sent) == 1 and "reescalated" not in w.rec(ISSUE_KEY)


def test_a_fixed_alarm_is_left_alone(tmp_path, monkeypatch):
    w, cfg = acked(tmp_path, monkeypatch)
    w.issues, w.states[7] = [], closed(NOW + H)
    w.tick(cfg, NOW + 2 * H)
    w.tick(cfg, NOW + 100 * H)
    assert len(w.sent) == 1 and w.rec(ISSUE_KEY)["fixed"] == NOW + H


def test_the_overdue_ones_are_one_message_when_it_is_turned_on(tmp_path, monkeypatch):
    w = rworld(tmp_path, monkeypatch, [issue(n) for n in range(1, 6)])
    off = make_cfg()
    w.tick(off)
    for n in range(1, 6):
        assert ab.ack(off, f"issue:acme/widgets#{n}", "agent-a", now=NOW + n * M, path=w.path) == "acked"
    res = w.tick(make_cfg(reescalate_hours=48), NOW + 100 * H)
    (to, text, _), = again(w)
    assert to == "sess/agent-hq" and text.startswith(HEAD + "5 alarm(s): ")
    assert sorted(res["sent"][0]["keys"]) == [f"issue:acme/widgets#{n}" for n in range(1, 6)]


def test_a_blocked_one_is_not_recorded_shows_in_the_list_and_goes_out_later(tmp_path, monkeypatch):
    w, cfg = acked(tmp_path, monkeypatch)
    w.present = {"agent-a"}
    res = w.tick(cfg, NOW + 50 * H)
    w.tick(cfg, NOW + 51 * H)
    assert {"key": ISSUE_KEY, "reason": "notify not running", "what": "reescalation", "agent": "agent-a"} \
        in res["blocked"]
    assert "reescalated" not in w.rec(ISSUE_KEY) and len(w.actions("alarm_reescalation_blocked")) == 1
    (row,) = ab.rows(cfg, now=NOW + 51 * H, path=w.path)
    assert row["state"] == "reacted" and row["blocked"] == ["reescalation: notify not running"]
    w.present.add("agent-hq")
    w.tick(cfg, NOW + 52 * H)
    assert len(again(w)) == 1
    (row,) = ab.rows(cfg, now=NOW + 52 * H, path=w.path)
    assert row["state"] == "reacted, re-escalated" and row["blocked"] == []


def test_the_line_counts_the_recurrences_since_the_reaction(tmp_path, monkeypatch):
    w, cfg = woken(tmp_path, monkeypatch, make_cfg(reescalate_hours=48))
    w.timelines[7] = [ev("commented", BOT, NOW + M), ev("commented", BOT, NOW + 2 * M),
                      ev("commented", "alice", NOW + 3 * M)]
    touch(w, 7, NOW + 3 * M)
    w.tick(cfg, NOW + 10 * M)
    w.timelines[7] += [ev("commented", BOT, NOW + H * n) for n in (1, 2, 3)]
    touch(w, 7, NOW + 3 * H)
    w.tick(cfg, NOW + 4 * H)
    w.tick(cfg, NOW + 49 * H)
    (_, text, _), = again(w)
    assert "recurrences since the reaction 3" in text and "recurrences 5" not in text


def test_no_recurrence_since_the_reaction_says_zero(tmp_path, monkeypatch):
    w, cfg = acked(tmp_path, monkeypatch)
    w.tick(cfg, NOW + 50 * H)
    assert "recurrences since the reaction 0" in again(w)[0][1]


def test_a_reaction_recorded_without_a_count_shows_the_total(tmp_path, monkeypatch):
    w, cfg = acked(tmp_path, monkeypatch)
    state = w.state()
    del state["alarms"][ISSUE_KEY]["recurred"]
    state["alarms"][ISSUE_KEY]["recurrences"] = 4
    ab.save_state(w.path, state)
    w.tick(cfg, NOW + 50 * H)
    text = again(w)[0][1]
    assert "recurrences 4 since the alarm opened" in text and "since the reaction" not in text


def test_a_run_and_its_issue_are_one_line(tmp_path, monkeypatch):
    w = world(tmp_path, monkeypatch, [wrun(501, NOW - H)], [issue(7, body=run_url(501))])
    cfg = make_cfg(reescalate_hours=48)
    w.tick(cfg)
    assert ab.ack(cfg, RUN_KEY, "agent-a", now=NOW + M, path=w.path) == "acked"
    res = w.tick(cfg, NOW + 50 * H)
    assert [s["keys"] for s in res["sent"]] == [[RUN_KEY]]
    assert w.rec(RUN_KEY)["reescalated"] == w.rec(ISSUE_KEY)["reescalated"] == [NOW + 50 * H]


def test_an_ack_after_it_moves_no_clock(tmp_path, monkeypatch):
    w, cfg = acked(tmp_path, monkeypatch)
    w.tick(cfg, NOW + 50 * H)
    assert ab.ack(cfg, ISSUE_KEY, "agent-hq", now=NOW + 97 * H, path=w.path) == "already"
    w.tick(cfg, NOW + 98 * H)
    assert len(again(w)) == 2


def test_a_dry_run_shows_it_and_writes_nothing(tmp_path, monkeypatch):
    w, cfg = acked(tmp_path, monkeypatch)
    before, sent = w.path.read_text(), len(w.sent)
    res = w.tick(cfg, NOW + 50 * H, dry_run=True)
    assert [(s["to"], s["mode"], s["keys"]) for s in res["sent"]] == [("sess/agent-hq", "reescalation", [ISSUE_KEY])]
    assert w.path.read_text() == before and len(w.sent) == sent


@pytest.mark.parametrize("green", [False, True])
def test_a_scheduled_workflow_is_read_again_before_it(tmp_path, monkeypatch, green):
    w, wf = red_and_woken(tmp_path, monkeypatch, schedule_cfg(reescalate_hours=48))
    c = schedule_cfg(reescalate_hours=48)
    assert ab.ack(c, KEY, "agent-a", now=NOW + 60, path=w.path) == "acked"
    w.tick(c, NOW + 47 * H)
    assert again(w) == []
    if green:
        w.runs[(REPO, wf)] = [srun(5, at=NOW + 47.5 * H)]
    w.tick(c, NOW + 49 * H)                             # within `every_hours` of the last read: only the reread sees it
    assert len(again(w)) == (0 if green else 1)
    assert bool(w.rec(KEY)["fixed"]) == green
