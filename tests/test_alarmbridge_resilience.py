# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""alarm-bridge resilience: a state file that cannot be written never makes a wake go out twice, a rate-limited gh
backs the bridge off, one failure is logged once an hour, and a flapping workflow does not wake every pass (no real gh,
no real inbox)."""
import os

import pytest
from test_alarmbridge_runs import ISSUE_KEY, RUN_KEY, set_runs, world, wrun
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


def test_the_old_fixed_temp_name_is_never_followed_or_truncated(tmp_path):
    p = tmp_path / "alarm-bridge.json"
    victim = tmp_path / "victim.txt"
    victim.write_text("keep me")
    old = tmp_path / f".{p.name}.{os.getpid()}.tmp"
    old.symlink_to(victim)                                                   # planted at the name an older bridge used
    assert ab.save_state(p, {"last_run": 1.0}) is True
    assert victim.read_text() == "keep me" and old.is_symlink() and ab.load_state(p) == {"last_run": 1.0}
    old.unlink()
    old.write_text("leftover")                                               # a file left by a crashed pass
    assert ab.save_state(p, {"last_run": 2.0}) is True
    assert old.read_text() == "leftover" and ab.load_state(p) == {"last_run": 2.0}
    assert oct(p.stat().st_mode & 0o777) == "0o600"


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


# --- rate limit -------------------------------------------------------------------------------------------------------

LIMITED = "gh api search/issues: exit 1: gh: API rate limit exceeded for user ID 1. (HTTP 403)"


def limit_gh(w, text=LIMITED):
    """Every gh call fails with `text` until the returned switch is called; the calls made are in `w.calls`."""
    real, on = w.run, [True]

    def run(args):
        if on[0]:
            w.calls.append(" ".join(args))
            raise ab.GhError(text)
        return real(args)
    w.run = run
    return lambda: on.__setitem__(0, False)


@pytest.mark.parametrize("text,limited", [
    (LIMITED, True), ("gh api x: exit 1: You have exceeded a secondary rate limit", True),
    ("gh api x: exit 1: gh: HTTP 429 Too Many Requests Retry-After: 60", True),
    ("gh api x: exit 1: gh: HTTP 403 retry-after: 30", True),
    ("gh api x: exit 1: gh: Resource not accessible by integration (HTTP 403)", False),
    ("gh api x: exit 1: gh: Not Found (HTTP 404)", False), ("gh api x: unexpected output", False)])
def test_what_says_rate_limit(text, limited):
    assert ab.rate_limited(text) is limited


def test_a_rate_limit_backs_the_bridge_off_and_doubles_until_a_clean_pass(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, [issue(7)])
    cfg = make_cfg()
    clear = limit_gh(w)
    res = w.tick(cfg)
    assert len(w.calls) == 1 and w.calls[0].startswith("repo list")        # the pass stops at the first limited call
    assert w.state()["backoff_until"] == NOW + 15 * M and w.sent == [] and any("backoff" in f for f in res["failed"])
    (line,) = w.actions("alarm_bridge_backoff")
    assert line["pool"] is None and line["minutes"] == 15 and "rate limit" in line["error"]
    assert w.actions("alarm_bridge_failed") == []                            # the backoff line says it
    w.calls.clear()
    w.tick(cfg, NOW + 6 * M)                                                 # every_minutes passed, the backoff has not
    w.tick(cfg, NOW + 14 * M)
    assert w.calls == [] and len(w.actions("alarm_bridge_backoff")) == 1
    at = NOW + 16 * M
    w.tick(cfg, at)                                                          # limited again: twice as long
    assert w.state()["backoff_until"] == at + 30 * M
    at += 31 * M
    w.tick(cfg, at)
    assert w.state()["backoff_until"] == at + 60 * M
    at += 61 * M
    w.tick(cfg, at)
    assert w.state()["backoff_until"] == at + 120 * M
    at += 121 * M
    w.tick(cfg, at)
    assert w.state()["backoff_until"] == at + 120 * M                        # never more than two hours
    assert [e["minutes"] for e in w.actions("alarm_bridge_backoff")] == [15, 30, 60, 120, 120]
    clear()
    at += 121 * M
    w.tick(cfg, at)                                                          # a clean pass ends it
    assert "backoff_until" not in w.state() and len(w.sent) == 1
    limit_gh(w)
    w.tick(cfg, at + 6 * M)
    assert w.state()["backoff_until"] == at + 6 * M + 15 * M                 # and the next hit starts again at 15


def test_a_rate_limit_in_the_middle_of_a_pass_sends_nothing_and_a_dry_run_writes_nothing(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, [issue(7)])
    real, seen = w.run, []

    def run(args):
        seen.append(args)
        if args[1].startswith("search/issues"):
            raise ab.GhError(LIMITED)
        return real(args)
    w.run = run
    cfg = make_cfg()
    before = w.path.read_text()
    res = ab.tick(cfg, NOW, run=w.run, send=w.send, agents=w.agents, path=w.path, dry_run=True)
    assert res["sent"] == [] and any("rate limit" in f for f in res["failed"])
    assert w.path.read_text() == before and w.logs == []
    w.tick(cfg)
    assert w.sent == [] and "backoff_until" in w.state() and len(seen) == 4   # list and search, twice


# --- one failure, one line an hour -------------------------------------------------------------------------------

def test_the_same_failure_is_logged_once_an_hour_but_stays_in_the_result(tmp_path, monkeypatch):
    w = world(tmp_path, monkeypatch, [wrun(501, NOW - H)])
    w.fail_runs = {("acme/widgets", 11)}
    cfg = make_cfg()
    results = [w.tick(cfg, NOW + i * 5 * M) for i in range(10)]               # ten passes over 45 minutes
    assert all(r["failed"] for r in results)                                  # the pass result always says it
    (line,) = w.actions("alarm_bridge_failed")
    assert (line["step"], line["repo"], line["workflow"]) == ("runs", "acme/widgets", "prod-redeploy.yml")
    assert len(w.state()["failed_logged"]) == 1
    w.tick(cfg, NOW + 61 * M)                                                 # an hour later it is logged again
    assert len(w.actions("alarm_bridge_failed")) == 2
    only = w.state()["failed_logged"]
    assert list(only.values()) == [NOW + 61 * M]                              # the old fingerprint was pruned


def test_a_different_failure_is_a_different_line(tmp_path, monkeypatch):
    w = world(tmp_path, monkeypatch, [wrun(501, NOW - H)], repos=("widgets", "gadgets"))
    w.fail_runs = {("acme/widgets", 11)}
    cfg = make_cfg()
    w.tick(cfg)
    real = w.run

    def run(args):
        if args[1].startswith("repos/acme/widgets/actions/workflows/11/runs"):
            raise ab.GhError("gh api: exit 1: HTTP 502 Bad Gateway")          # another error text for the same step
        return real(args)
    w.run = run
    w.tick(cfg, NOW + 5 * M)
    errors = [e["error"] for e in w.actions("alarm_bridge_failed")]
    assert errors == ["gh api: exit 1", "gh api: exit 1: HTTP 502 Bad Gateway"]


def test_the_first_80_characters_make_the_fingerprint(tmp_path, monkeypatch):
    w = world(tmp_path, monkeypatch, [wrun(501, NOW - H)])
    real, n = w.run, [0]

    def run(args):
        if args[1].startswith("repos/acme/widgets/actions/workflows/11/runs"):
            n[0] += 1
            raise ab.GhError("x" * 80 + f" request id {n[0]}")                 # the same error with another request id
        return real(args)
    w.run = run
    cfg = make_cfg()
    for i in range(3):
        w.tick(cfg, NOW + i * 5 * M)
    assert len(w.actions("alarm_bridge_failed")) == 1 and n[0] == 3


# --- a flapping workflow -----------------------------------------------------------------------------------------

def flap(tmp_path, monkeypatch):
    """The run alarm woken at NOW and fixed by a green run whose end is NOW + 20 min."""
    w = world(tmp_path, monkeypatch, [wrun(501, NOW - H)])
    cfg = make_cfg()
    w.tick(cfg)
    assert len(w.sent) == 1 and w.rec(RUN_KEY)["woken"] == [NOW]
    set_runs(w, wrun(502, NOW + 10 * M, conclusion="success"), wrun(501, NOW - H))
    w.tick(cfg, NOW + 25 * M)
    assert w.rec(RUN_KEY)["fixed"] == NOW + 20 * M
    return w, cfg


def test_a_failure_soon_after_the_fix_reopens_the_alarm_without_a_new_wake(tmp_path, monkeypatch):
    w, cfg = flap(tmp_path, monkeypatch)
    set_runs(w, wrun(503, NOW + 30 * M), wrun(502, NOW + 10 * M, conclusion="success"), wrun(501, NOW - H))
    w.tick(cfg, NOW + 40 * M)
    rec = w.rec(RUN_KEY)
    assert rec["fixed"] is None and rec["woken"] == [NOW] and rec["recurrences"] == 1
    assert rec["run_id"] == 503 and rec["run_ids"] == [501, 503] and rec["url"].endswith("/runs/503")
    assert len(w.sent) == 1 and len(w.actions("alarm_woken")) == 1             # the owner is not woken again
    set_runs(w, wrun(504, NOW + 41 * M, updated=NOW + 43 * M, conclusion="success"), wrun(503, NOW + 30 * M))
    w.tick(cfg, NOW + 45 * M)                                                  # and it flaps back: fixed again
    assert w.rec(RUN_KEY)["fixed"] == NOW + 43 * M and len(w.sent) == 1
    set_runs(w, wrun(505, NOW + 48 * M), wrun(504, NOW + 41 * M, conclusion="success"))
    w.tick(cfg, NOW + 52 * M)
    assert w.rec(RUN_KEY)["recurrences"] == 2 and len(w.sent) == 1             # a third time, still one wake
    w.tick(cfg, NOW + 59 * M)
    assert len(w.sent) == 1
    w.tick(cfg, NOW + 66 * M)                                                  # an hour after its last wake: the rewake
    assert len(w.sent) == 2 and w.rec(RUN_KEY)["woken"] == [NOW, NOW + 66 * M]
    assert len(w.actions("alarm_rewoken")) == 1 and len(w.actions("alarm_woken")) == 1


def test_a_failure_long_after_the_fix_is_a_new_alarm_that_wakes(tmp_path, monkeypatch):
    w, cfg = flap(tmp_path, monkeypatch)
    set_runs(w, wrun(503, NOW + 90 * M), wrun(502, NOW + 10 * M, conclusion="success"))
    w.tick(cfg, NOW + 100 * M)                                                 # 70 minutes after the fix
    rec = w.rec(RUN_KEY)
    assert rec["run_ids"] == [503] and rec["recurrences"] == 0 and rec["fixed"] is None
    assert len(w.sent) == 2 and len(w.actions("alarm_woken")) == 2


def test_a_reopened_alarm_keeps_its_reaction(tmp_path, monkeypatch):
    w, cfg = flap(tmp_path, monkeypatch)
    state = w.state()
    state["alarms"][RUN_KEY]["reacted"] = {"at": NOW + 5 * M, "how": "ack", "by": "alice"}
    ab.save_state(w.path, state)
    set_runs(w, wrun(503, NOW + 30 * M), wrun(502, NOW + 10 * M, conclusion="success"))
    w.tick(cfg, NOW + 40 * M)
    w.tick(cfg, NOW + 130 * M)
    assert w.rec(RUN_KEY)["reacted"]["how"] == "ack" and len(w.sent) == 1
