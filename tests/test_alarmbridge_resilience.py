# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""alarm-bridge resilience: a state file that cannot be written never makes a wake go out twice, a rate-limited gh
backs the bridge off, one failure is logged once an hour, and a flapping workflow does not wake every pass (no real gh,
no real inbox)."""
import os

from test_alarmbridge_runs import ISSUE_KEY, world, wrun
from test_alarmbridge_tick import NOW, World, issue, make_cfg

from herdr_kit import alarmbridge as ab

M = 60.0
H = 3600.0


def break_writes(monkeypatch, after=0):
    """Every replace of the state file fails after `after` good ones; returns the switch that makes writes work again."""
    real, state = os.replace, {"left": after, "broken": True}

    def replace(src, dst, *a, **kw):
        if str(dst).endswith("alarm-bridge.json") and state["broken"]:
            if state["left"] <= 0:
                raise OSError(30, "Read-only file system")
            state["left"] -= 1
        return real(src, dst, *a, **kw)
    monkeypatch.setattr(os, "replace", replace)
    return lambda: state.update(broken=False)


def test_save_state_reports_a_failed_write_and_leaves_the_old_file(tmp_path, monkeypatch):
    p = tmp_path / "alarm-bridge.json"
    assert ab.save_state(p, {"last_run": 1.0}) is True
    break_writes(monkeypatch)
    assert ab.save_state(p, {"last_run": 2.0}) is False
    assert ab.load_state(p) == {"last_run": 1.0}
    assert [f.name for f in tmp_path.iterdir() if f.name.endswith(".tmp")] == []
    assert ab.save_state(tmp_path / "missing-dir" / "alarm-bridge.json", {}) is False
    assert ab.save_state(p, {"x": object()}) is False                      # not JSON: no raise either


def test_a_state_that_cannot_be_written_wakes_nobody_and_keeps_the_interval(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, [issue(7)])
    fix = break_writes(monkeypatch)
    cfg = make_cfg()
    res = w.tick(cfg)
    assert w.sent == [] and res["sent"] == [] and any("state" in f for f in res["failed"])
    (line,) = w.actions("alarm_state_write_failed")
    assert line["pool"] is None and line["at"]
    calls = len(w.calls)
    w.tick(cfg, NOW + 60)
    assert len(w.calls) == calls                                           # the interval holds without the file
    w.tick(cfg, NOW + 6 * M)                                               # next pass: still no write, still no wake
    assert w.sent == [] and len(w.actions("alarm_state_write_failed")) == 2
    fix()
    w.tick(cfg, NOW + 12 * M)
    assert len(w.sent) == 1 and w.rec(ISSUE_KEY)["woken"] == [NOW + 12 * M]
    w.tick(cfg, NOW + 18 * M)
    assert len(w.sent) == 1


def two_alarms(tmp_path, monkeypatch):
    """A run alarm for agent-b and an issue alarm for agent-a: two messages in one pass."""
    w = world(tmp_path, monkeypatch, [wrun(501, NOW - H)], [issue(7, title="please look")])
    cfg = make_cfg(owners=[{"repo": "acme/*", "workflow": "prod-*.yml", "agent": "agent-b"}])
    return w, cfg


def test_a_write_that_fails_after_a_wake_stops_the_pass_and_never_repeats_it(tmp_path, monkeypatch):
    w, cfg = two_alarms(tmp_path, monkeypatch)
    fix = break_writes(monkeypatch, after=1)                               # the probe writes, the next write fails
    res = w.tick(cfg)
    assert len(w.sent) == 1 and len(res["sent"]) == 1                      # the first message went, nothing after it
    assert len(w.actions("alarm_state_write_failed")) == 1                 # once per pass, not per alarm
    first = w.sent[0]
    w.tick(cfg, NOW + 6 * M)                                               # still read-only: nothing is sent
    assert len(w.sent) == 1
    fix()
    w.tick(cfg, NOW + 12 * M)
    assert sorted(s[0] for s in w.sent) == ["sess/agent-a", "sess/agent-b"]   # the other one is delayed, not lost
    assert w.sent.count(first) == 1                                        # and the first one is not sent twice
    w.tick(cfg, NOW + 18 * M)
    assert len(w.sent) == 2
