# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

from herdr_kit.ciview import alarms, model

NOW = datetime(2026, 11, 7, 10, 0, tzinfo=timezone.utc)
FIX = Path(__file__).parent / "fixtures" / "ciview"


def ago(minutes):
    return (NOW - timedelta(minutes=minutes)).isoformat().replace("+00:00", "Z")


def board(rows, main=None):
    d = {"version": 1, "rows": rows}
    if main:
        d["main"] = main
    return model.load_board(d)


def row(key, **kw):
    return {"key": key, "stage": "grant", **kw}


def kinds(b, th=None):
    return [(a.kind, a.key) for a in alarms.compute_alarms(b, NOW, th or alarms.Thresholds())]


def test_slot_wait_alarm_at_19_20_21_minutes():
    for minutes, expected in ((19, []), (20, [("slot_wait", "PR #1")]), (21, [("slot_wait", "PR #1")])):
        assert kinds(board([row("PR #1", waiting_since=ago(minutes))])) == expected


def test_slot_wait_only_for_the_grant_stage():
    assert kinds(board([row("PR #1", stage="tests", waiting_since=ago(90))])) == []


def test_stale_status_threshold_60():
    def b(minutes):
        return board([row("PR #1", stale_statuses=[{"context": "ci-heavy-grant", "state": "pending", "since": ago(minutes)}])])
    assert kinds(b(59)) == []
    assert kinds(b(60)) == [("stale_status", "PR #1")]


def test_stale_status_ignores_a_settled_state():
    b = board([row("PR #1", stale_statuses=[{"context": "x", "state": "success", "since": ago(600)}])])
    assert kinds(b) == []


def test_orphan_5h_is_an_alarm():
    b = model.load_board(json.loads((FIX / "board-v1.json").read_text()))
    found = [a for a in alarms.compute_alarms(b, datetime(2026, 11, 7, 10, 0, tzinfo=timezone.utc), alarms.Thresholds())
             if a.kind == "stale_status"]
    assert [(a.key, a.minutes) for a in found] == [("PR #102", 300)]
    assert "ci-heavy-grant" in found[0].text


def test_red_main_alarm():
    assert ("red_main", "main") in kinds(board([], main={"sha": "abc", "verdict": "red", "verdict_at": ago(5)}))
    assert kinds(board([], main={"sha": "abc", "verdict": "green"})) == []


def test_future_since_clamps_to_zero():
    r = board([row("PR #1", waiting_since=ago(-30))]).rows[0]
    assert alarms.wait_minutes(r, NOW) == 0


def test_missing_since_gives_none():
    assert alarms.wait_minutes(board([row("PR #1")]).rows[0], NOW) is None


def test_sort_order():
    b = board([
        row("green", stage="done"),
        row("run", stage="tests"),
        row("wait", waiting_since=ago(5)),
        row("long", waiting_since=ago(15)),
        row("slot", waiting_since=ago(30)),
        row("red", stage="tests", red_jobs=["j"]),
        row("main", sha="m1", stage="tests"),
    ], main={"sha": "m1", "verdict": "red", "verdict_at": ago(1)})
    al = alarms.compute_alarms(b, NOW, alarms.Thresholds())
    assert [r.key for r in alarms.sort_rows(b, al, NOW)] == ["main", "slot", "red", "long", "wait", "run", "green"]
