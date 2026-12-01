# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""hk switch: the daemon moves a session to another Claude profile at the weekly limit, with an override and an off
switch. The decision is a pure function of config, state, usage snapshots and Herdr's running sessions."""
import pytest

from herdr_kit import config, switch

NOW = 1_800_000_000
DAY = 86400
SESSIONS = [("a", "claude-a1"), ("b", "claude-b1"), ("c", "claude-c1"), ("d", "claude-d1"), ("rk", "claude-c1")]


def conf(**kw):
    return {**config.SWITCH_DEFAULTS, "enabled": True, **kw}


def snap(pct, age=60, resets_in=3 * DAY):
    return {"at": NOW - age, "seven_day_pct": pct, "seven_day_resets_at": str(NOW + resets_in)}


def decide(c=None, snaps=None, running=None, state=None, busy=False):
    snaps = {"claude-a1": None, "claude-b1": None, "claude-c1": snap(99), "claude-d1": snap(40), **(snaps or {})}
    return switch.decide(c or conf(), SESSIONS, snaps, {"c": True} if running is None else running, state or {},
                         NOW, handoff_running=busy)


def dropped(d):
    return {x["session"]: x["dropped"] for x in d["candidates"] if x["dropped"]}


# --- trigger --------------------------------------------------------------------------------------------------

def test_a_fresh_figure_at_the_threshold_triggers():
    d = decide()
    assert d["trigger"] == {"session": "c", "profile": "claude-c1", "pct": 99, "age": 60}
    assert d["target"] == "d" and d["via"] == "algorithm" and d["blocked"] is None


@pytest.mark.parametrize("s, why", [(snap(98), "below 99%"), (snap(99, age=21 * 60), "too old")])
def test_no_trigger_below_the_threshold_or_on_an_old_figure(s, why):
    """A profile cut off by the limit renders no status line: its last figure stops, and must not trigger late."""
    d = decide(snaps={"claude-c1": s})
    assert d["trigger"] is None and d["target"] is None and why in d["why"]


def test_only_a_running_session_in_scope_triggers():
    assert decide(running={})["trigger"] is None
    assert decide(c=conf(sessions=["a"]))["trigger"] is None


# --- candidates and ranking -----------------------------------------------------------------------------------

def test_the_same_profile_and_an_occupied_session_are_never_candidates():
    d = decide(running={"c": True, "d": True})
    assert dropped(d)["rk"] == "same profile as the source (claude-c1)"
    assert dropped(d)["d"] == "running with agents"


def test_a_candidate_at_target_max_is_dropped():
    d = decide(snaps={"claude-d1": snap(95)})
    assert dropped(d)["d"] == "at 95% (target_max 95%)"


def test_the_earliest_reset_with_enough_headroom_wins():
    d = decide(snaps={"claude-a1": snap(50, resets_in=DAY), "claude-d1": snap(10, resets_in=5 * DAY)})
    assert d["target"] == "a"


def test_below_min_headroom_the_most_headroom_wins():
    d = decide(snaps={"claude-a1": snap(85, resets_in=DAY), "claude-d1": snap(90, resets_in=DAY // 2)},
               c=conf(target_max=95, min_headroom=20))
    assert d["target"] == "a"


def test_a_reset_week_counts_as_empty():
    d = decide(snaps={"claude-d1": snap(97, age=8 * DAY, resets_in=-DAY)})
    assert [x for x in d["candidates"] if x["session"] == "d"][0]["estimate"] == 0 and d["target"] == "d"


def test_figure_row_of_a_week_that_has_reset_is_known_zero_with_no_reset_time():
    row = switch.figure_row("d", "claude-d1", snap(40, resets_in=-60), NOW)
    assert (row["state"], row["estimate"], row["resets_at"]) == ("reset", 0, None)
    fresh = switch.figure_row("d", "claude-d1", snap(40), NOW)          # positive control: a live week names its reset
    assert (fresh["state"], fresh["estimate"], fresh["resets_at"]) == ("fresh", 40, NOW + 3 * DAY)


def test_unknown_candidates_come_last_and_are_probed():
    d = decide(snaps={"claude-d1": snap(96)})
    assert d["target"] == "a" and d["probe"] == ["a"]           # a and b unknown: config order
    assert decide()["probe"] == []


def test_the_candidates_order_breaks_ties():
    d = decide(c=conf(candidates=["b", "a"]), snaps={"claude-d1": snap(96)})
    assert d["target"] == "b"


# --- override ---------------------------------------------------------------------------------------------------

def test_the_override_wins_and_may_name_a_profile_without_data():
    d = decide(state={"override": {"target": "b", "keep": False}})
    assert d["target"] == "b" and d["via"] == "override" and d["probe"] == ["b"]


@pytest.mark.parametrize("target, why", [("rk", "same profile"), ("d", "running with agents")])
def test_an_override_that_cannot_be_used_is_refused_with_its_reason(target, why):
    d = decide(state={"override": {"target": target}}, running={"c": True, "d": True})
    assert d["target"] is None and why in d["blocked"]


# --- off, cooldown, daily cap -------------------------------------------------------------------------------------

@pytest.mark.parametrize("c, state, busy, why", [
    (conf(enabled=False), {}, False, "[switch] enabled = false"),
    (conf(), {"off": {"until": NOW + 3600, "reason": "night"}}, False, "hk switch off"),
    (conf(), {}, True, "a handoff is running"),
    (conf(), {"history": [{"from": "c", "to": "d", "at": NOW - 600}]}, False, "cooldown"),
    (conf(max_switches_per_day=2), {"history": [{"from": "a", "to": "b", "at": NOW - 5 * 3600},
                                                {"from": "b", "to": "c", "at": NOW - 3 * 3600}]}, False, "2 switches"),
])
def test_blocked_states_still_show_the_decision(c, state, busy, why):
    d = decide(c=c, state=state, busy=busy)
    assert why in d["blocked"] and d["target"] == "d"          # what it would do, for hk switch status


def test_an_expired_off_and_old_history_do_not_block():
    state = {"off": {"until": NOW - 1}, "history": [{"from": "c", "to": "d", "at": NOW - 2 * DAY}]}
    assert decide(state=state)["blocked"] is None


def test_a_candidate_whose_probe_found_nothing_is_skipped_for_a_while():
    state = {"probe_failed": {"a": NOW - 60}}
    d = decide(snaps={"claude-d1": snap(96)}, state=state)
    assert d["target"] == "b" and "no figure" in dropped(d)["a"]
    assert decide(snaps={"claude-d1": snap(96)}, state={"probe_failed": {"a": NOW - 3600}})["target"] == "a"


# --- state, CLI and the daemon step ------------------------------------------------------------------------------

import json  # noqa: E402

from herdr_kit import cli, compact  # noqa: E402

CONFIG = '''
[[session]]
name = "c"
env = { CLAUDE_CONFIG_DIR = "~/.claude-c1" }
projects = []
[[session]]
name = "b"
env = { CLAUDE_CONFIG_DIR = "~/.claude-b1" }
projects = []
[[session]]
name = "d"
env = { CLAUDE_CONFIG_DIR = "~/.claude-d1" }
projects = []
'''


@pytest.fixture
def live(home, write_config, monkeypatch):
    """A config with sessions c (running, at its limit), b (no data) and d (40%); the daemon step's world faked."""
    def setup(extra=""):
        write_config(CONFIG + extra)
    setup('[switch]\nenabled = true\n')

    class World:
        snaps = {"claude-c1": snap(99), "claude-b1": None, "claude-d1": snap(40)}
        running = {"c": True}
        busy = False
        started, probed, alarms = [], [], []
        probe_result = {}
    w = World()
    w.setup = setup
    monkeypatch.setattr(switch, "running_sessions", lambda cfg: dict(w.running))
    monkeypatch.setattr(switch, "handoff_running", lambda: w.busy)
    monkeypatch.setattr(switch.usage, "read", lambda prof: w.snaps.get(prof))

    def probe(cdir, **kw):
        prof = switch.usage.profile(cdir)
        w.probed.append(prof)
        if prof in w.probe_result:
            w.snaps[prof] = w.probe_result[prof]
        return w.probe_result.get(prof)
    monkeypatch.setattr(switch.usage, "probe", probe)

    def start(cfg, src, dst):
        w.started.append((src, dst))
        return True
    monkeypatch.setattr(switch, "start_handoff", start)
    monkeypatch.setattr(compact, "alarm", lambda s, text: w.alarms.append(text))
    monkeypatch.setattr(switch.time, "time", lambda: NOW)
    return w


def actions():
    p = compact.log_path()
    return [json.loads(x)["action"] for x in p.read_text().splitlines()] if p.exists() else []


def test_report_mode_logs_and_notifies_once_and_starts_nothing(live):
    cfg = config.load()
    switch.tick(cfg, NOW)
    switch.tick(cfg, NOW + 61)
    assert live.started == [] and actions().count("switch_decision") == 1
    assert len(live.alarms) == 1 and "would move c -> d" in live.alarms[0] and "b: none" in live.alarms[0]


def test_act_mode_starts_one_handoff_and_records_it(live):
    live.setup('[switch]\nenabled = true\nmode = "act"\n')
    switch.tick(config.load(), NOW)
    assert live.started == [("c", "d")] and "switch_started" in actions()
    assert switch.load_state()["history"][-1] == {"from": "c", "to": "d", "at": NOW, "via": "algorithm"}
    assert "moved c -> d" in live.alarms[-1]


def stopped_plan(src="c", dst="d", started=NOW + 5, via="switch"):
    """The plan of a handoff that stopped; `via` is what it was started by (a manual `hk handoff` has no such key)."""
    return {"from": src, "to": dst, "move": [], "started": started, **({"via": via} if via else {})}


def test_a_handoff_that_stopped_and_moved_nothing_is_no_switch_for_the_cooldown(live):
    from herdr_kit import handoff
    live.setup('[switch]\nenabled = true\nmode = "act"\n')
    cfg = config.load()
    switch.tick(cfg, NOW)
    assert switch.load_state()["history"][-1]["from"] == "c"
    handoff.stopped(cfg, stopped_plan(), "d is at 97% of its weekly limit")
    assert switch.load_state()["history"] == []
    switch.tick(cfg, NOW + switch.RETRY_SECONDS + 1)    # no "cooldown after the switch from c": nothing was moved
    assert live.started == [("c", "d"), ("c", "d")]


def stop_once(live, cfg, at):
    """One step that starts a handoff, which then stops before moving anything (as its run would, `at` seconds on)."""
    from herdr_kit import handoff
    before = len(live.started)
    live.snaps["claude-c1"] = {**snap(99), "at": at - 60}          # the status line keeps writing: still fresh
    d = switch.tick(cfg, at)
    assert len(live.started) == before + 1, (d and d['blocked'], switch.load_state())
    handoff.stopped(cfg, stopped_plan(started=at + 5), "d is at 97% of its weekly limit")


def test_a_stopped_handoff_counts_as_a_refusal_retry_waits(live):
    live.setup('[switch]\nenabled = true\nmode = "act"\n')
    cfg = config.load()
    stop_once(live, cfg, NOW)
    assert switch.load_state()["attempts"]["c"]["n"] == 1
    switch.tick(cfg, NOW + 61)                                       # a cause that stays: no new handoff yet
    assert len(live.started) == 1
    switch.tick(cfg, NOW + switch.RETRY_SECONDS + 2)                  # after RETRY_SECONDS it tries again
    assert len(live.started) == 2


def test_stopped_handoffs_park_the_source_with_an_alarm(live):
    live.setup('[switch]\nenabled = true\nmode = "act"\n')
    cfg = config.load()
    retries = cfg.switch["retries"]
    t = NOW
    for _ in range(retries + 1):
        stop_once(live, cfg, t)
        t += switch.RETRY_SECONDS + 2
    state = switch.load_state()
    assert state["parked"]["c"] == NOW + switch.PARK_SECONDS and "c" not in state["attempts"]
    assert any("hk switch: hk handoff c -> d stopped 3 times; parked for 1 h" in a for a in live.alarms)
    assert "switch_alarm" in actions()
    n = len(live.started)
    d = switch.tick(cfg, t)
    assert len(live.started) == n and d["blocked_code"] == "parked"


def test_settled_clears_the_refusals_of_a_source_that_went_past_the_checks(live):
    with switch.state() as data:
        data["attempts"] = {"c": {"n": 1, "at": NOW}, "b": {"n": 1, "at": NOW}}
    switch.settled(config.load(), "c")
    assert switch.load_state()["attempts"] == {"b": {"n": 1, "at": NOW}}
    switch.settled(config.load(), "c")                         # nothing to clear: no error
    switch.settled(config.load(), "nope")


def test_a_start_does_not_clear_the_refusals_the_run_has_not_settled(live):
    live.setup('[switch]\nenabled = true\nmode = "act"\n')
    with switch.state() as data:
        data["attempts"] = {"c": {"n": 1, "at": NOW - switch.RETRY_SECONDS - 5}}
    switch.tick(config.load(), NOW)
    assert live.started == [("c", "d")] and switch.load_state()["attempts"]["c"]["n"] == 1


@pytest.mark.parametrize("src, dst, started", [("c", "b", NOW + 5),        # another target: another switch
                                               ("c", "d", NOW + 4000)])    # a handoff that began long after the entry
def test_a_stopped_handoff_leaves_other_switches_in_the_history(live, src, dst, started):
    from herdr_kit import handoff
    live.setup('[switch]\nenabled = true\nmode = "act"\n')
    cfg = config.load()
    switch.tick(cfg, NOW)
    handoff.stopped(cfg, stopped_plan(src, dst, started), "stopped")
    assert [(h["from"], h["to"]) for h in switch.load_state()["history"]] == [("c", "d")]


def test_a_manual_handoff_of_the_same_pair_stopped_leaves_the_switch_history_and_attempts(live):
    """`hk handoff c d` typed by a person within FORGET_WINDOW of a switch's entry: its stop is no stop of the switch."""
    from herdr_kit import handoff
    live.setup('[switch]\nenabled = true\nmode = "act"\n')
    cfg = config.load()
    switch.tick(cfg, NOW)
    before = switch.load_state()
    handoff.stopped(cfg, stopped_plan(via=None), "d is at 97% of its weekly limit")
    after = switch.load_state()
    assert after["history"] == before["history"] != [] and after.get("attempts") == before.get("attempts")
    assert "switch_skipped" not in actions() and not any(a.startswith("hk switch: hk handoff") for a in live.alarms)


def test_a_stopped_handoff_with_no_history_or_an_old_file_is_harmless(live):
    from herdr_kit import handoff
    cfg = config.load()
    handoff.stopped(cfg, stopped_plan(), "stopped")             # no state file at all
    assert switch.load_state().get("history", []) == []


def test_the_step_runs_at_most_once_a_minute(live):
    live.setup('[switch]\nenabled = true\nmode = "act"\n')
    cfg = config.load()
    live.busy = False
    switch.tick(cfg, NOW)
    live.started.clear()
    switch.tick(cfg, NOW + 30)
    assert live.started == []


def test_a_target_without_data_is_probed_and_dropped_at_target_max(live):
    live.setup('[switch]\nenabled = true\nmode = "act"\n')
    live.snaps["claude-d1"] = snap(97)                  # d dropped: b (none) is the last resort
    live.probe_result["claude-b1"] = snap(96)
    switch.tick(config.load(), NOW)                     # probes b; the move waits for the next step
    switch.tick(config.load(), NOW + 61)
    assert live.probed == ["claude-b1"] and live.started == []
    assert "no candidate" in live.alarms[-1]


def test_a_probe_without_a_figure_skips_that_candidate(live):
    live.setup('[switch]\nenabled = true\nmode = "act"\n')
    live.snaps["claude-d1"] = snap(97)
    switch.tick(config.load(), NOW)
    assert live.probed == ["claude-b1"] and live.started == []
    assert "b" in switch.load_state()["probe_failed"]


def test_the_override_is_used_once_unless_kept(live, capsys):
    live.setup('[switch]\nenabled = true\nmode = "act"\n')
    assert cli.main(["switch", "target", "b"]) == 0
    live.probe_result["claude-b1"] = snap(10)
    switch.tick(config.load(), NOW)
    switch.tick(config.load(), NOW + 61)
    assert live.started == [("c", "b")] and "override" not in switch.load_state()
    assert cli.main(["switch", "target", "b", "--keep"]) == 0
    switch.tick(config.load(), NOW + 2 * 3600)
    assert switch.load_state()["override"]["target"] == "b"


def test_target_validates_the_session(live, capsys):
    with pytest.raises(SystemExit):
        cli.main(["switch", "target", "nope"])
    assert "override" not in switch.load_state()


def test_off_for_a_while_and_on(live, capsys):
    assert cli.main(["switch", "off", "--for", "2h", "--reason", "night"]) == 0
    assert switch.load_state()["off"] == {"until": NOW + 7200, "reason": "night", "at": NOW}
    assert cli.main(["switch", "status"]) == 0
    assert "hk switch off for 120 min more (night)" in capsys.readouterr().out
    assert cli.main(["switch", "on"]) == 0
    assert "off" not in switch.load_state()


def test_a_refused_handoff_is_retried_then_parked(live, monkeypatch):
    live.setup('[switch]\nenabled = true\nmode = "act"\nretries = 1\n')
    monkeypatch.setattr(switch, "start_handoff", lambda cfg, s, d: live.started.append((s, d)) or False)
    cfg = config.load()
    for t in (0, 61, 11 * 60, 22 * 60, 33 * 60):
        switch.tick(cfg, NOW + t)
    assert live.started == [("c", "d"), ("c", "d")]           # first try and one retry, 10 min apart
    assert "parked" in live.alarms[-1]


def test_status_json_names_every_candidate(live, capsys):
    assert cli.main(["switch", "status", "--json"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["decision"]["target"] == "d" and {c["session"] for c in out["decision"]["candidates"]} == {"b", "d"}
    assert out["enabled"] is True and out["mode"] == "report"


def test_now_moves_by_hand_even_when_disabled(live, capsys):
    live.setup("")
    live.snaps["claude-c1"] = snap(60)                          # no trigger: a planned move
    assert cli.main(["switch", "now", "d"]) == 0
    assert live.started == [("c", "d")]
    assert cli.main(["switch", "off"]) == 0
    with pytest.raises(SystemExit):
        cli.main(["switch", "now", "d"])


def test_an_error_in_the_step_never_stops_the_daemon(live, monkeypatch):
    monkeypatch.setattr(switch, "running_sessions", lambda cfg: 1 / 0)
    switch.safe_tick(config.load(), NOW)                       # logged, not raised
    assert "switch_error" in actions()


# --- doctor -----------------------------------------------------------------------------------------------------

def doctor_lines(cfg):
    from herdr_kit import doctor
    out = []
    doctor.switch_checks(cfg, lambda state, what, hint="", id=None, unlocks=None, **k: out.append((state, what)))
    return out


def test_doctor_is_silent_while_switch_is_off(live):
    live.setup("")
    assert doctor_lines(config.load()) == []


def test_doctor_names_mode_override_and_a_stopped_figure(live, monkeypatch):
    from herdr_kit import doctor
    live.setup('[switch]\nenabled = true\n[compact]\nenabled = true\n')
    live.snaps["claude-c1"] = snap(50, age=3 * 3600)
    lines = doctor_lines(config.load())
    assert (doctor.OK, "switch: on, mode report") in lines
    assert any(s == doctor.WARN and "claude-c1" in w and "3 h" in w for s, w in lines)


def test_doctor_warns_when_the_daemon_that_switches_is_off(live):
    from herdr_kit import doctor
    live.setup('[switch]\nenabled = true\n')
    assert any(s == doctor.WARN and "compact daemon" in w for s, w in doctor_lines(config.load()))


# --- review of the branch (2026-10-14 23:26) ------------------------------------------------------------------

def test_compact_halt_stops_switching(live, home):
    live.setup('[switch]\nenabled = true\nmode = "act"\n')
    cfg = config.load()
    halt = cfg.compact["halt_file"]
    from pathlib import Path
    Path(halt).parent.mkdir(parents=True, exist_ok=True)
    Path(halt).write_text("")
    switch.tick(cfg, NOW)
    assert live.started == [] and "hk compact halt" in live.alarms[-1]


def test_a_second_unprobed_target_is_probed_before_any_move(live):
    """b's probe fails, so c… d is at 97: the next pick would be another target without data, probed first."""
    live.setup('[switch]\nenabled = true\nmode = "act"\n' + '[[session]]\nname = "e"\nenv = { CLAUDE_CONFIG_DIR = "~/.claude-e" }\nprojects = []\n')
    live.snaps["claude-d1"] = snap(97)
    live.snaps["claude-e"] = None
    cfg = config.load()
    switch.tick(cfg, NOW)
    assert live.probed == ["claude-b1"] and live.started == []
    live.probe_result["claude-e"] = snap(10)
    switch.tick(cfg, NOW + 61)                          # e: no data either, probed first
    assert live.probed == ["claude-b1", "claude-e"] and live.started == []
    switch.tick(cfg, NOW + 122)
    assert live.started == [("c", "e")]


def test_a_standing_block_with_a_countdown_notifies_once(live):
    live.setup('[switch]\nenabled = true\nmode = "act"\n')
    with switch.state() as d:
        d["history"] = [{"from": "c", "to": "d", "at": NOW - 600}]
    cfg = config.load()
    for t in (0, 61, 122, 183):
        switch.tick(cfg, NOW + t)
    assert len(live.alarms) == 1 and actions().count("switch_skipped") == 1


def test_the_state_is_not_locked_while_probing(live, monkeypatch):
    import fcntl
    live.setup('[switch]\nenabled = true\nmode = "act"\n')
    live.snaps["claude-d1"] = snap(97)
    free = []

    def probe(cdir, **kw):
        with open(switch.state_path().parent / "state.lock", "w") as fh:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                free.append(True)
            except OSError:
                free.append(False)
        return None
    monkeypatch.setattr(switch.usage, "probe", probe)
    switch.tick(config.load(), NOW)
    assert free == [True]


def test_off_set_while_the_daemon_decides_stops_the_start(live, monkeypatch):
    """The start happens outside the lock: an `hk switch off` that lands just before it wins."""
    live.setup('[switch]\nenabled = true\nmode = "act"\n')
    monkeypatch.setattr(switch, "_before_start", lambda: cli.main(["switch", "off", "--reason", "now"]))
    switch.tick(config.load(), NOW)
    assert live.started == [] and "hk switch off" in actions_reasons()[-1]


def actions_reasons():
    p = compact.log_path()
    return [json.loads(x)["reason"] for x in p.read_text().splitlines()] if p.exists() else []


def test_unknown_names_in_candidates_are_skipped():
    d = decide(c=conf(candidates=["zz", "d"]))
    assert d["target"] == "d"


def test_now_uses_up_a_one_shot_override(live):
    live.setup("")
    live.snaps["claude-c1"] = snap(60)
    live.snaps["claude-b1"] = snap(10)
    assert cli.main(["switch", "target", "b"]) == 0
    assert cli.main(["switch", "now"]) == 0
    assert live.started == [("c", "b")] and "override" not in switch.load_state()


def test_safe_tick_also_catches_system_exit(live, monkeypatch):
    def boom(cfg):
        raise SystemExit("x")
    monkeypatch.setattr(switch, "running_sessions", boom)
    switch.safe_tick(config.load(), NOW)
    assert "switch_error" in actions()


# --- review of 0.13.0 (HQ 2026-10-14 23:31) -------------------------------------------------------------------

def test_the_daemon_probes_with_a_short_timeout(live, monkeypatch):
    """The probe runs in the daemon loop: well under the watchdog's silence limit."""
    live.setup('[switch]\nenabled = true\nmode = "act"\n')
    live.snaps["claude-d1"] = snap(97)
    seen = []
    monkeypatch.setattr(switch.usage, "probe", lambda cdir, **kw: seen.append(kw.get("timeout")))
    switch.tick(config.load(), NOW)
    assert seen == [switch.PROBE_TIMEOUT] and switch.PROBE_TIMEOUT <= 60 < compact.WATCHDOG_SILENT_SECONDS


def test_now_warns_on_a_target_without_a_figure_and_holds_no_lock(live, capsys, monkeypatch):
    import fcntl
    live.setup("")
    live.snaps["claude-c1"] = snap(60)
    free = []

    def probe(cdir, **kw):
        switch.state_path().parent.mkdir(parents=True, exist_ok=True)
        with open(switch.state_path().parent / "state.lock", "w") as fh:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                free.append(True)
            except OSError:
                free.append(False)
        return None
    monkeypatch.setattr(switch.usage, "probe", probe)
    assert cli.main(["switch", "now", "b"]) == 0
    assert free == [True] and live.started == [("c", "b")]
    assert "target without a figure" in capsys.readouterr().out


def test_handoff_running_matches_the_detached_handoffs_argv(home, monkeypatch, tmp_path):
    """handoff_running() looks for this text in `ps`: it must stay what detach() runs."""
    from herdr_kit import handoff
    seen = []
    monkeypatch.setattr(handoff.subprocess, "Popen", lambda argv, **kw: seen.append(argv))
    handoff.detach(tmp_path / "p.json", tmp_path / "p.log")
    assert switch.HANDOFF_NEEDLE in " ".join(str(x) for x in seen[0])


# --- the start: agents the handoff refuses one by one ----------------------------------------------------------

@pytest.fixture
def started(home, write_config, monkeypatch):
    """switch.start_handoff with handoff.plan faked: `w.plan` is its answer, `w.calls` the handoffs started."""
    from herdr_kit import handoff
    write_config(CONFIG + '[switch]\nenabled = true\n')

    class W:
        plan = {}
        calls, alarms, kept, vias = [], [], [], []
    w = W()
    monkeypatch.setattr(handoff, "plan", lambda cfg, s, d, **kw: {"move": [], "refused": {}, **w.plan})
    monkeypatch.setattr(handoff, "handoff", lambda cfg, s, d, agents=None, keep_idle=False, via=None:
                        w.calls.append(agents) or w.kept.append(keep_idle) or w.vias.append(via) or True)
    monkeypatch.setattr(compact, "alarm", lambda s, text: w.alarms.append(text))
    return w


def reasons():
    p = compact.log_path()
    return [(e["action"], e["reason"]) for e in map(json.loads, p.read_text().splitlines())] if p.exists() else []


def test_an_agent_the_handoff_refuses_stays_and_the_rest_moves_with_an_alarm(started):
    """2026-10-22 13:00: one agent the handoff could not move stopped the whole move of a session at 99%; its
    agents would have waited for the weekly reset."""
    started.plan = {"move": [{"agent": "api"}, {"agent": "sh"}], "refusals": ["c/sh: a shell agent: hk handoff "
                    "moves Claude agents"], "refused": {"sh": ["a shell agent: hk handoff moves Claude agents"]}}
    assert switch.start_handoff(config.load(), "c", "d") is True
    assert started.calls == [{"api"}] and started.kept == [True]      # the handoff rechecks the agents that stay
    assert started.vias == ["switch"]                                  # its stop is the switch's to forget
    (action, why), = [r for r in reasons() if r[0] == "switch_partial"]
    assert "c/sh: a shell agent" in why and "api" in why
    assert started.alarms and "c/sh" in started.alarms[0] and "stops with c" in started.alarms[0]


def test_a_refusal_of_the_whole_session_moves_nothing_and_logs_why(started):
    started.plan = {"move": [{"agent": "api"}], "refusals": ["d runs with agents (docs)"], "refused": {}}
    assert switch.start_handoff(config.load(), "c", "d") is False
    assert started.calls == []
    assert ("switch_refused", "c -> d: d runs with agents (docs) (herdr-kit") in [
        (a, r[:len("c -> d: d runs with agents (docs) (herdr-kit")]) for a, r in reasons()]


def test_without_refusals_the_whole_session_moves(started):
    started.plan = {"move": [{"agent": "api"}], "refusals": [], "refused": {}}
    assert switch.start_handoff(config.load(), "c", "d") is True
    assert started.calls == [None] and started.alarms == [] and started.vias == ["switch"]


@pytest.mark.parametrize("cond", ["status working", "hold c/w1:p2 (deploy)", "background work: subagent a1"])
def test_a_refused_agent_that_is_busy_keeps_the_whole_session(started, cond):
    """A refused agent stops with the source: the daemon never cuts one that works, is held or has background work."""
    started.plan = {"move": [{"agent": "api"}, {"agent": "sh"}], "refusals": ["c/sh: a shell agent"],
                    "refused": {"sh": ["a shell agent"]}, "conditions": {"sh": [cond]}}
    assert switch.start_handoff(config.load(), "c", "d") is False
    assert started.calls == [] and started.alarms == []
    assert any(a == "switch_refused" and f"c/sh: {cond}" in r for a, r in reasons())


def test_nothing_movable_or_a_refusal_of_the_session_beside_one_of_an_agent_moves_nothing(started):
    started.plan = {"move": [{"agent": "sh"}], "refusals": ["c/sh: a shell agent"], "refused": {"sh": ["a shell agent"]}}
    assert switch.start_handoff(config.load(), "c", "d") is False
    started.plan = {"move": [{"agent": "api"}, {"agent": "sh"}], "refusals": ["c/sh: a shell agent", "d runs with "
                    "agents (docs)"], "refused": {"sh": ["a shell agent"]}}
    assert switch.start_handoff(config.load(), "c", "d") is False
    assert started.calls == [] and [a for a, _ in reasons()] == ["switch_refused", "switch_refused"]


# --- rank is public (placement.decide calls it) -----------------------------------------------------------------

def _row(name, est, resets_in=None, dropped=None):
    return {"session": name, "profile": name, "state": "none" if est is None else "fresh", "estimate": est,
            "resets_at": None if resets_in is None else NOW + resets_in, "dropped": dropped}


def test_rank_is_public_and_picks_as_before():
    c = conf()
    assert not hasattr(switch, "_rank")
    roomy = [_row("x", 10, 5 * DAY), _row("y", 30, 2 * DAY), _row("z", 90, DAY)]
    assert switch.rank(c, roomy)["session"] == "y"                      # earliest reset among the roomy
    assert switch.rank(c, [_row("x", 90), _row("y", 85), _row("z", None)])["session"] == "y"   # most headroom
    assert switch.rank(c, [_row("x", None), _row("y", 50)])["session"] == "y"                  # known before unknown
    assert switch.rank(c, [_row("x", None), _row("y", None)])["session"] == "x"                # unknown: config order
    assert switch.rank(c, [_row("x", 10, dropped="no")]) is None
    assert switch.figure_row("p", "prof", None, NOW) == {
        "session": "p", "profile": "prof", "state": "none", "estimate": None, "resets_at": None, "dropped": None}
    assert switch.figure_row("p", "prof", snap(40, resets_in=DAY), NOW) == {
        "session": "p", "profile": "prof", "state": "fresh", "estimate": 40, "resets_at": NOW + DAY, "dropped": None}
