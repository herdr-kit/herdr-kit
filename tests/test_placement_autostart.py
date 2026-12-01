# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Autostart with placement (v0.63.0): `reconcile._reconcile` asks `placement.gate` once per project that a session
starts only because its `autostart` lists it.

Three sessions over two profiles (`sa`: work-a; `sb`, `sc`: work-b), every one of them listing `app` in its autostart
(`["*"]`). The fake Herdr answers every session; `reconcile.ensure_server` and `compact.alarm` are recorded."""
import json
import os
import re
import sys
import time

import pytest

from herdr_kit import cli, compact, handoff, handoff_progress, herdr, placement, reconcile, usage

DAY = 86400
MUTATING = {"create", "start", "rename", "split", "close"}

SESSIONS = """\
[[session]]
name = "sa"
profile = "work-a"
autostart = {sa}
[[session]]
name = "sb"
profile = "work-b"
autostart = {sb}
[[session]]
name = "sc"
profile = "work-b"
autostart = {sc}
"""
POOLS = """\
[[pool]]
name = "private"
[[profile]]
name = "priv"
pool = "private"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_p" }}
[[session]]
name = "sp"
profile = "priv"
autostart = {sp}
"""
BASE = """\
[features]
window_title = false
{mode}
[[profile]]
name = "work-a"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_a" }}
[[profile]]
name = "work-b"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_b" }}
{sessions}
{private}
[[project]]
name = "app"
path = "{home}/app"
agents = ["App"]
{extra}
{more}
"""
WORKSPACE = {"id": "w1", "label": "app", "tabs": [{"tab_id": "w1:t1", "label": "Agents"}],
             "panes": [{"pane_id": "w1:p1", "tab_id": "w1:t1"}]}


@pytest.fixture
def w(home, write_config, fake_herdr, monkeypatch):
    ensured, alarms = [], []
    monkeypatch.setattr(reconcile, "ensure_server", lambda s, dry=False: ensured.append(s.name) or True)
    monkeypatch.setattr(compact, "alarm", lambda *a, **k: alarms.append(a))
    (home / "app").mkdir()

    class World:
        pass
    o = World()
    o.home, o.fake, o.ensured, o.alarms, o.monkeypatch = home, fake_herdr, ensured, alarms, monkeypatch

    def setup(mode="act", running=("sa", "sb", "sc"), lists=None, extra="", pools=False, more="", workspaces=False):
        lists = {"sa": '["*"]', "sb": '["*"]', "sc": '["*"]', "sp": '["*"]', **(lists or {})}
        for n in ("web",):
            if f'name = "{n}"' in more:
                (home / n).mkdir(exist_ok=True)
        write_config(BASE.format(home=home, mode=f'[placement]\nmode = "{mode}"' if mode else "", extra=extra, more=more,
                                 sessions=SESSIONS.format(sa=lists["sa"], sb=lists["sb"], sc=lists["sc"]),
                                 private=POOLS.format(home=home, sp=lists["sp"]) if pools else ""))
        names = ["sa", "sb", "sc"] + (["sp"] if pools else [])
        fake_herdr.set({"sessions": {n: {"running": n in running, "workspaces": [WORKSPACE] if workspaces else [],
                                          "agents": []} for n in names}})
        (home / ".local" / "state" / "herdr-kit" / "compact" / "log.ndjson").unlink(missing_ok=True)
        (home / "herdr-calls.log").write_text("")
        ensured.clear()
        alarms.clear()
    o.setup = setup

    def snap(profile, pct):
        now = time.time()
        usage.write({"profile": profile, "at": now - 60, "seven_day_pct": pct, "seven_day_resets_at": str(now + 3 * DAY)})
    o.snap = snap

    def run(*argv):
        try:
            code = cli.main(list(argv))
            code = 0 if code is None else code
        except SystemExit as e:
            code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
            if isinstance(e.code, str):
                print(e.code, file=sys.stderr)
        return code
    o.run = run

    def calls():
        return [json.loads(x) for x in (home / "herdr-calls.log").read_text().splitlines()]
    o.calls = calls
    o.acts = lambda: [(c["session"], c["args"][:2]) for c in calls() if c["args"][1] in MUTATING]
    o.started = lambda: [c["session"] for c in calls() if c["args"][:2] == ["agent", "start"]]
    o.started_names = lambda: [(c["session"], c["args"][2]) for c in calls() if c["args"][:2] == ["agent", "start"]]

    def rows(*actions):
        p = home / ".local" / "state" / "herdr-kit" / "compact" / "log.ndjson"
        out = [r for r in (json.loads(x) for x in p.read_text().splitlines()) if r.get("kind") == "placement"] \
            if p.exists() else []
        return [r for r in out if not actions or r["action"] in actions]
    o.rows = rows
    return o


def go(w, capsys, *argv):
    capsys.readouterr()
    code = w.run(*argv)
    cap = capsys.readouterr()
    return code, cap.out, cap.err


def roomy_b(w):
    w.snap("claude_a", 90)
    w.snap("claude_b", 10)


def roomy_a(w):
    w.snap("claude_a", 10)
    w.snap("claude_b", 90)


# --- modes ---------------------------------------------------------------------------------------------------

def test_mode_off_and_report_start_the_project_in_every_session_as_today(w, capsys):
    w.setup("off")
    roomy_b(w)
    off = go(w, capsys, "up", "all")
    off_calls, off_acts = w.calls(), w.acts()
    assert w.started() == ["sa", "sb", "sc"] and w.rows() == []
    w.setup("report")
    rep = go(w, capsys, "up", "all")
    assert rep == off and w.acts() == off_acts and w.started() == ["sa", "sb", "sc"]
    rows = w.rows()
    # report starts as today, so sa starts app for real; sb and sc then find it running: `record` writes nothing for that
    assert [(r["session"], r["action"]) for r in rows] == [("sa", "placement_decision")]
    assert rows[0]["reason"].startswith("would start app in sb (profile work-b, ranking")
    # `off` reads nothing: its calls are the report calls without the read-only pairs placement added
    names = [(c["session"], c["args"][:2]) for c in off_calls]
    it = iter((c["session"], c["args"][:2]) for c in w.calls())
    assert all(any(n == m for m in it) for n in names)
    assert len(w.calls()) > len(off_calls)


def test_act_places_a_project_listed_in_two_sessions_once(w, capsys):
    w.setup("act")
    roomy_b(w)
    code, out, _ = go(w, capsys, "up", "all")
    assert code == 0 and w.started() == ["sb"]
    assert "[sa] = app: placement_skipped: app not started in sa, placed in sb" in out
    assert "[sc] = app: placement_skipped: app not started in sc, placed in sb" in out
    assert "[sb] = app" not in out
    skipped = w.rows("placement_skipped")
    assert [r["session"] for r in skipped] == ["sa", "sc"] and all(r["project"] == "app" for r in skipped)
    assert [r["session"] for r in w.rows("placement_decision")] == ["sb"]
    assert w.alarms == []


def test_one_session_listing_is_fixed_and_makes_no_decision(w, capsys):
    w.setup("act", lists={"sa": '["app"]', "sb": "[]", "sc": "[]"})
    roomy_b(w)
    code, out, _ = go(w, capsys, "up", "all")
    assert code == 0 and w.started() == ["sa"] and w.rows() == [] and "placement" not in out
    names = [tuple(c["args"][:2]) for c in w.calls()]
    assert names.count(("session", "list")) == 0                  # nothing read for a placement


def test_the_opened_session_runs_the_start_when_the_pick_does_not_run(w, capsys):
    w.setup("act", running=("sa",))
    w.snap("claude_a", 40)
    w.snap("claude_b", 10)
    code, out, _ = go(w, capsys, "up", "sa")
    assert code == 0 and w.started() == ["sa"] and w.ensured == ["sa"] and "placement_skipped" not in out
    assert w.rows("placement_decision")[0]["reason"].startswith("starting app in sa")


def test_hk_open_of_a_second_session_finds_the_project_already_running_and_leaves_it(w, capsys):
    w.setup("act")
    roomy_b(w)                                      # the ranking prefers work-b: only the already-running check says sa
    assert go(w, capsys, "up", "sa", "--start", "app")[0] == 0 and w.started() == ["sa"]
    code, out, _ = go(w, capsys, "up", "sb")
    assert code == 0 and w.started() == ["sa"]
    assert "[sb] = app: placement_skipped: app not started in sb, placed in sa" in out
    row = w.rows("placement_skipped")[0]
    assert row["session"] == "sb" and "placed in sa" in row["reason"]


def test_the_candidates_are_the_sessions_that_run_or_are_the_one_being_opened(w, capsys):
    w.setup("act", running=("sa", "sc"))
    roomy_b(w)
    code, out, _ = go(w, capsys, "up", "sa")                     # sb comes first in config order but does not run
    assert code == 0 and w.started() == [] and "placed in sc" in out and "placed in sb" not in out
    w.setup("act", running=("sa", "sc"))
    code, out, _ = go(w, capsys, "up", "sb")                     # sb is the one being opened: it is the pick
    assert code == 0 and w.started() == ["sb"] and "placement_skipped" not in out


def test_a_session_with_a_parked_handoff_or_a_moving_handoff_is_never_the_pick(w, capsys):
    w.setup("act")
    roomy_b(w)
    handoff.pending_path("sb").parent.mkdir(parents=True, exist_ok=True)
    handoff.pending_path("sb").write_text("{}")
    handoff_progress.active_path("sc").parent.mkdir(parents=True, exist_ok=True)
    handoff_progress.active_path("sc").write_text(json.dumps({"from": "zz", "to": "sc", "pid": 1, "began": time.time(),
                                                              "move": [], "progress": {}}))
    code, out, _ = go(w, capsys, "up", "sa")
    assert code == 0 and w.started() == ["sa"]
    assert w.rows("placement_decision")[0]["reason"].startswith("starting app in sa (profile work-a")


def test_autostart_never_picks_a_session_with_a_moving_handoff(w, capsys):
    w.setup("act")
    w.snap("claude_a", 10)                                       # sa would win the ranking
    w.snap("claude_b", 90)
    code, out, _ = go(w, capsys, "up", "sa")
    assert code == 0 and w.started() == ["sa"]                   # control: nothing moves, sa starts it
    w.setup("act")
    w.snap("claude_a", 10)
    w.snap("claude_b", 90)
    marker = handoff_progress.active_path("zz")                  # a handoff out of sa (to a session that is not here)
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(json.dumps({"from": "sa", "to": "zz", "pid": os.getpid(), "began": time.time(),
                                  "move": [], "progress": {}}))
    assert handoff_progress.load("sa") is None and not handoff.pending_path("sa").exists()
    code, out, _ = go(w, capsys, "up", "sa")
    assert code == 0 and w.started() == [] and "placed in sb" in out
    assert "starting app in sb" in w.rows("placement_skipped")[0]["reason"]


def test_a_session_of_the_profile_that_does_not_list_the_project_is_never_the_pick(w, capsys):
    """`ctx.only` keeps the candidates to the sessions whose autostart lists the project: `sd` (same profile as `sb`)
    runs, has the fewest agents and lists `app` in `projects`, but not in its autostart, so autostart in `sa` may not
    place the project there."""
    w.setup("act", more='[[session]]\nname = "sd"\nprofile = "work-b"\nautostart = []')
    roomy_b(w)
    busy = [{"name": "Other", "pane_id": "w1:p9", "agent_status": "idle", "workspace_id": "w1"}]
    w.fake.set({"sessions": {n: {"running": True, "workspaces": [], "agents": busy if n in ("sb", "sc") else []}
                             for n in ("sa", "sb", "sc", "sd")}})
    code, out, _ = go(w, capsys, "up", "sa")
    assert code == 0 and "placed in sb" in out and "sd" not in out
    assert [r["session"] for r in w.rows("placement_skipped")] == ["sa"] and "sd" not in w.rows("placement_skipped")[0]["reason"]


def test_every_profile_at_target_max_logs_the_refusal_alarms_the_opened_session_and_starts_nothing(w, capsys):
    w.setup("act")
    w.snap("claude_a", 96)
    w.snap("claude_b", 97)
    code, out, _ = go(w, capsys, "up", "sa")
    assert code == 0 and w.started() == []
    assert "[sa] = app: not started: every profile of pool default is at or above 95%" in out
    assert len(w.alarms) == 1 and w.alarms[0][0] == "sa" and "at or above 95%" in w.alarms[0][1]
    ref = w.rows("placement_refused")
    assert len(ref) == 1 and ref[0]["session"] == "sa" and ref[0]["project"] == "app"


def test_the_refusal_names_the_profiles_that_were_left_out_because_none_of_their_sessions_runs(w, capsys):
    w.setup("act", running=("sa",))                              # work-b has sb and sc, neither runs
    w.snap("claude_a", 96)
    w.snap("claude_b", 10)
    code, out, _ = go(w, capsys, "up", "sa")
    assert code == 0 and w.started() == []
    said = "every profile of pool default with a running session is at or above 95% (no session runs in: work-b)"
    assert f"[sa] = app: not started: {said}" in out
    assert len(w.alarms) == 1 and said in w.alarms[0][1] and said in w.rows("placement_refused")[0]["reason"]
    w.setup("act")                                               # every profile runs: the plain text
    w.snap("claude_a", 96)
    w.snap("claude_b", 97)
    code, out, _ = go(w, capsys, "up", "sa")
    assert "every profile of pool default is at or above 95%;" in out and "with a running session" not in out


def test_a_failing_alarm_still_leaves_the_refused_project_unstarted_and_is_logged(w, capsys):
    w.setup("act")
    w.snap("claude_a", 96)
    w.snap("claude_b", 97)

    def broken(*a, **k):
        raise OSError("no notification")
    w.monkeypatch.setattr(compact, "alarm", broken)
    code, out, _ = go(w, capsys, "up", "sa")
    assert code == 0 and w.started() == [] and "not started: every profile" in out
    err = w.rows("placement_error")
    assert len(err) == 1 and "alarm failed" in err[0]["reason"] and "no notification" in err[0]["reason"]
    assert len(w.rows("placement_refused")) == 1


def test_herdr_cannot_say_skips_the_gated_project_and_logs_it(w, capsys):
    w.setup("act")
    w.monkeypatch.setattr(herdr, "session_states", lambda timeout=2: None)
    code, out, _ = go(w, capsys, "up", "sa")
    assert code == 0 and w.started() == [] and w.alarms == []
    assert "Herdr did not say which session runs" in out
    ref = w.rows("placement_refused")
    assert len(ref) == 1 and "Herdr did not say" in ref[0]["reason"]


def test_a_placement_error_in_autostart_starts_the_project_as_today_and_logs_placement_error(w, capsys):
    w.setup("act")

    def boom(*a, **k):
        raise RuntimeError("boom")
    w.monkeypatch.setattr(placement, "decide", boom)
    code, out, _ = go(w, capsys, "up", "sa")
    assert code == 0 and w.started() == ["sa"]
    err = w.rows("placement_error")
    assert len(err) == 1 and err[0]["project"] == "app" and "RuntimeError: boom" in err[0]["reason"]


def test_a_placement_error_in_a_dry_run_writes_no_row(w, capsys):
    w.setup("act", workspaces=True)

    def boom(*a, **k):
        raise RuntimeError("boom")
    w.monkeypatch.setattr(placement, "decide", boom)
    code, out, _ = go(w, capsys, "up", "sa", "--dry-run")
    assert code == 0 and "[sa] > claude App as app" in out and w.rows() == []


def test_an_ambiguous_pool_is_not_gated_and_logs_placement_refused(w, capsys):
    w.setup("act", pools=True)                                   # sessions in two pools, no project.pool
    code, out, _ = go(w, capsys, "up", "sa")
    assert code == 0 and w.started() == ["sa"] and w.alarms == [] and "placement_skipped" not in out
    ref = w.rows("placement_refused")
    assert len(ref) == 1 and "set project.pool" in ref[0]["reason"] and ref[0]["session"] == "sa"


def test_an_ambiguous_pool_reads_no_session_list_and_an_unambiguous_one_does(w, capsys):
    """The README sentence of 0.64.0: the gate reads Herdr's session list (its agent lists follow it) only for a project it
    can place; an ambiguous pool is refused and nothing is read for it (the control: the same autostart in one pool reads)."""
    def reads():
        return [c for c in w.calls() if c["args"][:2] == ["session", "list"]]
    w.setup("act", pools=True)                                   # sessions in two pools, no project.pool
    assert go(w, capsys, "up", "sa")[0] == 0 and w.rows("placement_refused") and reads() == []
    w.setup("act")
    roomy_b(w)
    assert go(w, capsys, "up", "sa")[0] == 0 and reads()

def test_explicit_start_names_and_start_all_are_not_gated(w, capsys):
    web = '[[project]]\nname = "web"\npath = "{}/web"\nagents = ["Web"]\n'.format(w.home)
    # app is listed in all three sessions and the ranking prefers sb: a gated start in sa would be skipped
    w.setup("act")
    roomy_b(w)
    assert go(w, capsys, "up", "sa", "--start", "app")[0] == 0
    assert w.started_names() == [("sa", "app")] and w.rows() == []
    w.setup("act")
    roomy_b(w)
    assert go(w, capsys, "up", "sa", "--start-all")[0] == 0
    assert w.started_names() == [("sa", "app")] and w.rows() == []
    # `--with-autostart`: the named project starts, the others the session lists are still placed
    w.setup("act", more=web)
    roomy_b(w)
    code, out, _ = go(w, capsys, "start", "app", "--with-autostart", "--session", "sa")
    assert code == 0 and w.started_names() == [("sa", "app")]
    assert "[sa] = web: placement_skipped: web not started in sa, placed in sb" in out
    assert [r["project"] for r in w.rows("placement_skipped")] == ["web"]


def test_dry_run_prints_the_skip_and_writes_no_row_and_no_alarm(w, capsys):
    w.setup("act", workspaces=True)
    roomy_b(w)
    code, out, _ = go(w, capsys, "up", "sa", "--dry-run")
    assert code == 0 and "[sa] = app: placement_skipped: app not started in sa, placed in sb" in out
    assert w.rows() == [] and w.alarms == [] and w.started() == []
    w.setup("act", workspaces=True)
    w.snap("claude_a", 96)
    w.snap("claude_b", 97)
    code, out, _ = go(w, capsys, "up", "sa", "--dry-run")
    assert code == 0 and "not started: every profile" in out and w.rows() == [] and w.alarms == []


def test_hk_handoff_and_the_startup_hook_start_nothing(w, capsys):
    w.setup("act", workspaces=True)
    seen = []
    w.monkeypatch.setattr(placement, "gate", lambda *a, **k: seen.append(a))
    code, out, _ = go(w, capsys, "up", "sa", "--no-start")
    assert code == 0 and seen == [] and w.started() == []


def test_two_pools_gate_each_pool_on_its_own(w, capsys):
    w.setup("act", pools=True, extra='pool = "default"', lists={"sp": "[]"})
    roomy_b(w)
    w.snap("claude_p", 1)
    code, out, _ = go(w, capsys, "up", "all")
    # the project is the default pool's: placed among sa, sb and sc; the private session sp neither lists it, nor is a
    # candidate, nor is asked anything for it
    assert w.started_names() == [("sb", "app")]
    assert "[sa] = app: placement_skipped: app not started in sa, placed in sb" in out
    assert not any(c["session"] == "sp" and c["args"][:2] in (["agent", "list"], ["agent", "start"]) for c in w.calls())
    assert not any(re.search(r"placed in sp", r["reason"]) for r in w.rows())
    assert all(r["session"] != "sp" for r in w.rows())


# --- the act gate through every entry point that reconciles with the autostart (carry-over of the 0.63.0 review) ----

def _enter_open(w, capsys):
    """`hk open` of each session in turn (the attach is the fake's, which answers nothing)."""
    outs = []
    for s in ("sa", "sb", "sc"):
        outs.append(go(w, capsys, "open", s)[1])
    return "".join(outs)


def _enter_add(w, capsys):
    """`hk add` of a new project every session lists: it syncs the running sessions in config order."""
    folder = w.home / "webdir"
    folder.mkdir()
    assert go(w, capsys, "add", str(folder), "--name", "web")[0] == 0
    return ""


def _enter_config_sync(w, capsys):
    w.monkeypatch.setenv("EDITOR", "true")
    w.monkeypatch.delenv("VISUAL", raising=False)
    code, out, _ = go(w, capsys, "config", "--sync")
    assert code == 0
    return out


def _enter_pane_action(w, capsys):
    from herdr_kit import hooks
    w.monkeypatch.setenv("HERDR_ENV", "1")
    w.monkeypatch.setattr(hooks, "toast", lambda sname, msg: None)
    for s in ("sa", "sb", "sc"):
        w.monkeypatch.setenv("HERDR_SESSION", s)
        w.monkeypatch.delenv("HERDR_SOCKET_PATH", raising=False)
        hooks.reconcile_here()
    return ""


ENTRIES = {"open": _enter_open, "add": _enter_add, "config-sync": _enter_config_sync, "pane-action": _enter_pane_action}


def _names_started(w, project):
    return [s for s, n in w.started_names() if n == project]


def test_hk_open_gates_the_autostart_in_act(w, capsys):
    w.setup("act")
    roomy_b(w)
    out = _enter_open(w, capsys)
    assert _names_started(w, "app") == ["sb"]                    # none in sa, one in sb in the whole run of the fake
    assert "[sa] = app: placement_skipped: app not started in sa, placed in sb" in out


def test_hk_add_gates_the_autostart_in_act(w, capsys):
    w.setup("act")
    roomy_b(w)
    _enter_add(w, capsys)
    assert _names_started(w, "web") == ["sb"]
    assert _names_started(w, "app") == ["sb"]


def test_hk_config_sync_gates_the_autostart_in_act(w, capsys):
    w.setup("act")
    roomy_b(w)
    _enter_config_sync(w, capsys)
    assert _names_started(w, "app") == ["sb"]


def test_the_sync_workspaces_pane_action_gates_the_autostart_in_act(w, capsys):
    w.setup("act")
    roomy_b(w)
    _enter_pane_action(w, capsys)
    assert _names_started(w, "app") == ["sb"]


@pytest.mark.parametrize("entry", sorted(ENTRIES))
def test_the_same_entry_points_with_mode_off_start_the_project_in_every_session(w, capsys, entry):
    """Positive control of the four tests above: without the gate (mode off) each entry point starts the project in
    all three sessions, so `== ["sb"]` above is the gate's doing."""
    w.setup("off")
    roomy_b(w)
    ENTRIES[entry](w, capsys)
    assert _names_started(w, "app") == ["sa", "sb", "sc"]
    if entry == "add":
        assert _names_started(w, "web") == ["sa", "sb", "sc"]


# --- report mode under the session's lock (the README sentence of 0.63.0) ---------------------------------------

def test_report_reads_two_lists_and_writes_one_row_per_project_the_gate_decides_something_about_under_the_session_lock(w, capsys):
    import collections
    import contextlib
    web = '[[project]]\nname = "web"\npath = "{}/web"\nagents = ["Web"]\n'.format(w.home)
    w.setup("off", more=web)
    roomy_b(w)
    assert go(w, capsys, "up", "all")[0] == 0
    off_calls = collections.Counter((c["session"], tuple(c["args"])) for c in w.calls())
    off_started = w.started_names()
    assert w.rows() == [] and sorted(off_started) == sorted((s, p) for s in ("sa", "sb", "sc") for p in ("app", "web"))

    w.setup("report", more=web)
    roomy_b(w)
    held, seen = [0], []
    real_lock, real_gate = reconcile.session_lock, placement.gate

    @contextlib.contextmanager
    def lock(sname):
        with real_lock(sname):
            held[0] += 1
            try:
                yield
            finally:
                held[0] -= 1

    def gate(cfg, session, project, dry=False):
        seen.append((session.name, project.name, held[0]))
        return real_gate(cfg, session, project, dry)
    w.monkeypatch.setattr(reconcile, "session_lock", lock)
    w.monkeypatch.setattr(placement, "gate", gate)
    assert go(w, capsys, "up", "all")[0] == 0
    # report starts everything as `off` does
    assert sorted(w.started_names()) == sorted(off_started)
    # the gate ran for every session and project that lists it, each time with the session's lock held
    assert sorted((s, p) for s, p, _ in seen) == sorted((s, p) for s in ("sa", "sb", "sc") for p in ("app", "web"))
    assert [h for _, _, h in seen] == [1] * 6
    # one row per project, written by the session that examined it first (the others find it running: no row)
    rows = w.rows()
    assert sorted((r["session"], r["project"], r["action"]) for r in rows) == [
        ("sa", "app", "placement_decision"), ("sa", "web", "placement_decision")]
    # the only Herdr calls added to what `off` made: `session list` and `agent list`
    added = collections.Counter((c["session"], tuple(c["args"])) for c in w.calls()) - off_calls
    assert added and {a[1][:2] for a in added} <= {("session", "list"), ("agent", "list")}
    assert not (off_calls - collections.Counter((c["session"], tuple(c["args"])) for c in w.calls()))

    # a dry run writes no row (positive control: the run above wrote them)
    w.setup("report", more=web, workspaces=True)
    roomy_b(w)
    seen.clear()
    assert go(w, capsys, "up", "--dry-run", "all")[0] == 0
    assert w.rows() == [] and seen
