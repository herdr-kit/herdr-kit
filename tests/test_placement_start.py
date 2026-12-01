# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`hk start` with placement (v0.63.0): the modes, `--profile`, the already-running check, the probe, the wall.

Two profiles, `work-a` (session `sa`) and `work-b` (sessions `sb`, `sc`), one project `app` that every session may
run. The fake Herdr answers every session; `reconcile.ensure_server` is recorded (the fake never marks a started
server running, so a start of a stopped session is proved by that record and by the call list)."""
import collections
import json
import re
import sys
import time
from pathlib import Path

import pytest

from herdr_kit import cli, compact, herdr, placement, reconcile, switch, usage

ROOT = Path(__file__).resolve().parent.parent
DAY = 86400
MUTATING = {"create", "start", "rename", "split", "close"}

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
{pools}
[[session]]
name = "sa"
profile = "work-a"
[[session]]
name = "sb"
profile = "work-b"
[[session]]
name = "sc"
profile = "work-b"
{private}
[[project]]
name = "app"
path = "{home}/app"
agents = ["App"]
{extra}
"""
PRIVATE = """\
[[session]]
name = "sp"
profile = "priv"
"""
POOLS = """\
[[pool]]
name = "private"
[[profile]]
name = "priv"
pool = "private"
env = { CLAUDE_CONFIG_DIR = "@HOME@/.claude_p" }
"""


def config_text(home, mode="act", extra="", pools=False, more=""):
    return BASE.format(home=home, mode=f'[placement]\nmode = "{mode}"' if mode else "", extra=extra,
                       pools=POOLS.replace("@HOME@", str(home)) if pools else "",
                       private=PRIVATE if pools else "") + more


def project_text(home, name, extra=""):
    return f'[[project]]\nname = "{name}"\npath = "{home}/{name}"\nagents = ["{name.title()}"]\n{extra}\n'


@pytest.fixture
def w(home, write_config, fake_herdr, monkeypatch):
    ensured = []
    monkeypatch.setattr(reconcile, "ensure_server", lambda s, dry=False: ensured.append(s.name) or True)
    alarms = []
    monkeypatch.setattr(compact, "alarm", lambda *a, **k: alarms.append(a))
    (home / "app").mkdir()

    class World:
        pass
    o = World()
    o.home, o.fake, o.ensured, o.alarms, o.monkeypatch = home, fake_herdr, ensured, alarms, monkeypatch

    def setup(mode="act", running=("sa", "sb", "sc"), agents=None, extra="", pools=False, more=""):
        for n in ("web", "docs"):
            if f'name = "{n}"' in more:
                (home / n).mkdir(exist_ok=True)
        write_config(config_text(home, mode, extra, pools, more))
        names = ["sa", "sb", "sc"] + (["sp"] if pools else [])
        fake_herdr.set({"sessions": {n: {"running": n in running, "workspaces": [],
                                          "agents": [{"name": a, "pane_id": "w1:p9", "agent_status": "idle",
                                                      "workspace_id": "w1"} for a in (agents or {}).get(n, [])]}
                                      for n in names}})
        (home / ".local" / "state" / "herdr-kit" / "compact" / "log.ndjson").unlink(missing_ok=True)
        (home / "herdr-calls.log").write_text("")
        ensured.clear()
    o.setup = setup

    def snap(profile, pct, age=60):
        now = time.time()
        usage.write({"profile": profile, "at": now - age, "seven_day_pct": pct,
                     "seven_day_resets_at": str(now + 3 * DAY)})
    o.snap = snap

    def agent(session):
        monkeypatch.setenv("HERDR_ENV", "1")
        monkeypatch.setenv("HERDR_SESSION", session)
    o.agent = agent

    def history(cdir, name="app"):
        d = home / cdir / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(home / name))
        d.mkdir(parents=True, exist_ok=True)
        (d / "s.jsonl").write_text("x")
    o.history = history

    def run(*argv):
        try:
            code = cli.main(["start", *argv])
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

    def acts():
        return [(c["session"], c["args"][:2]) for c in calls() if c["args"][1] in MUTATING]
    o.acts = acts

    def started():
        return [c["session"] for c in calls() if c["args"][:2] == ["agent", "start"]]
    o.started = started

    def rows():
        p = home / ".local" / "state" / "herdr-kit" / "compact" / "log.ndjson"
        return [r for r in (json.loads(x) for x in p.read_text().splitlines()) if r.get("kind") == "placement"] \
            if p.exists() else []
    o.rows = rows
    return o



def go(w, capsys, *argv):
    capsys.readouterr()
    code = w.run(*argv)
    cap = capsys.readouterr()
    return code, cap.out, cap.err


# --- modes -------------------------------------------------------------------------------------------------

def test_off_makes_no_decision_no_row_and_no_extra_call(w, capsys):
    w.setup("off", running=("sb",))
    code, out, err = go(w, capsys, "app")
    assert code == 0 and w.rows() == [] and w.started() == ["sb"]
    names = [tuple(c["args"][:2]) for c in w.calls()]
    assert names.count(("session", "list")) == 2                      # default_session twice, as 0.62.2 (check, then up)
    first_ws = names.index(("workspace", "list"))
    assert ("agent", "list") not in names[:first_ws]                   # nothing read for a placement


def test_report_logs_the_decision_and_starts_exactly_where_hk_start_did(w, capsys):
    w.setup("off", running=("sb",))
    w.snap("claude_a", 90)
    w.snap("claude_b", 10)
    off = go(w, capsys, "app")
    off_acts = w.acts()
    w.setup("report", running=("sb",))
    rep = go(w, capsys, "app")
    assert rep == off and w.acts() == off_acts and w.started() == ["sb"]
    rows = w.rows()
    assert len(rows) == 1 and rows[0]["action"] == "placement_decision" and rows[0]["kind"] == "placement"
    assert rows[0]["reason"].startswith("would start app in sb (profile work-b, ranking")


def test_act_starts_the_project_in_the_roomy_profile(w, capsys):
    w.setup("act")
    w.snap("claude_a", 90)
    w.snap("claude_b", 10)
    code, out, err = go(w, capsys, "app")
    assert code == 0 and w.started() == ["sb"] and w.ensured == ["sb"]
    assert w.rows()[0]["reason"].startswith("starting app in sb (profile work-b, ranking")


def test_act_with_history_starts_in_the_own_profile_not_the_roomy_one(w, capsys):
    w.setup("act")
    w.snap("claude_a", 90)
    w.snap("claude_b", 10)
    w.history(".claude_a")
    code, _, _ = go(w, capsys, "app")
    assert code == 0 and w.started() == ["sa"]
    assert "history" in w.rows()[0]["reason"]


def test_act_pin_starts_in_the_pinned_profile_report_only_shows_it(w, capsys):
    w.setup("act", extra='profile = "work-a"')
    w.snap("claude_a", 90)
    w.snap("claude_b", 10)
    assert go(w, capsys, "app")[0] == 0 and w.started() == ["sa"]
    w.setup("report", running=("sb",), extra='profile = "work-a"')
    code, _, _ = go(w, capsys, "app")
    assert code == 0 and w.started() == ["sb"]                         # as hk start did: the one session that runs
    assert w.rows()[0]["reason"].startswith("would start app in sa (profile work-a, pin")


def test_one_candidate_session_makes_no_row_and_no_extra_call(w, capsys):
    seen = []
    for mode in ("off", "report", "act"):
        w.setup(mode, running=("sa",), extra='sessions = ["sa"]')
        code, out, err = go(w, capsys, "app")
        assert code == 0 and w.rows() == [] and w.started() == ["sa"], mode
        seen.append((out, err, w.calls()))
    assert seen[0] == seen[1] == seen[2]


def test_hk_start_session_is_explicit_in_every_mode_and_logs_no_row(w, capsys):
    seen = []
    for mode in ("off", "report", "act"):
        w.setup(mode)
        w.snap("claude_a", 10)
        w.snap("claude_b", 80)
        code, out, err = go(w, capsys, "app", "--session", "sb")
        assert code == 0 and w.rows() == [] and w.started() == ["sb"], mode
        seen.append((out, err, w.calls()))
    assert seen[0] == seen[1] == seen[2]


# --- --profile ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("mode", ["off", "report", "act"])
def test_start_profile_acts_in_every_mode(w, capsys, mode):
    w.setup(mode)
    code, out, err = go(w, capsys, "app", "--profile", "work-b")
    assert code == 0 and w.started() == ["sb"] and w.ensured == ["sb"]
    assert w.rows() == [] if mode == "off" else w.rows()[0]["rule"] == "profile"


def test_start_profile_and_session_conflict_is_refused_before_any_effect(w, capsys):
    w.setup("act")
    code, out, err = go(w, capsys, "app", "--profile", "work-a", "--session", "sa")
    assert code == 1 and "--profile" in err and "--session" in err
    assert w.calls() == [] and w.ensured == []


def test_start_profile_unknown_profile_lists_the_projects_profiles_for_a_person(w, capsys):
    w.setup("act")
    code, out, err = go(w, capsys, "app", "--profile", "nope")
    assert code == 1 and "nope" in err and "work-a" in err and "work-b" in err
    assert w.acts() == []


def test_start_profile_of_another_pool_is_refused_with_exit_3_for_a_person_and_an_agent(w, capsys):
    w.setup("act", pools=True, extra='pool = "default"')
    code, out, err = go(w, capsys, "app", "--profile", "priv")
    assert code == 3 and "profile priv is not in pool default" in err and w.acts() == []
    w.agent("sa")
    code, out, err = go(w, capsys, "app", "--profile", "priv")
    assert code == 3 and w.acts() == []
    assert "private" not in out + err and "priv" not in out + err and "default" in err


def test_start_profile_by_an_agent_is_limited_to_its_own_pool(w, capsys):
    w.setup("act", pools=True)
    w.agent("sa")
    code, out, err = go(w, capsys, "app", "--profile", "work-b")
    assert code == 0 and w.started() == ["sb"]


def test_start_profile_with_no_session_for_the_project_is_refused_naming_the_profile(w, capsys):
    w.setup("act", extra='sessions = ["sa"]')
    code, out, err = go(w, capsys, "app", "--profile", "work-b")
    assert code == 1 and "work-b" in err and w.acts() == []
    code, out, err = go(w, capsys, "app", "--profile", "work-a")      # one candidate: the explicit way still works
    assert code == 0 and w.started() == ["sa"]


def test_start_profile_prints_a_note_when_history_lives_elsewhere(w, capsys):
    w.setup("act")
    w.history(".claude_a")
    code, out, err = go(w, capsys, "app", "--profile", "work-b")
    assert code == 0 and w.started() == ["sb"]
    assert "the conversation of app is in profile work-a: this start in work-b is cold" in out


def test_an_unknown_caller_is_refused_with_exit_3_for_start_profile(w, capsys):
    w.setup("act", pools=True)
    w.agent("ghost")
    code, out, err = go(w, capsys, "app", "--profile", "work-b")
    assert code == 3 and out == "" and err.strip() and w.calls() == []


# --- behaviour ---------------------------------------------------------------------------------------------

def test_a_human_start_runs_the_chosen_stopped_session_first_session_of_the_profile(w, capsys):
    w.setup("act", running=("sa",))
    w.snap("claude_a", 90)
    w.snap("claude_b", 10)
    code, _, _ = go(w, capsys, "app")
    assert code == 0 and w.ensured == ["sb"] and w.started() == ["sb"]         # sb, not sc: the first of the profile


def test_an_agent_start_never_starts_a_server_and_drops_a_stopped_profile(w, capsys):
    w.setup("act", running=("sa",))
    w.snap("claude_a", 90)
    w.snap("claude_b", 10)
    w.agent("sa")
    code, _, _ = go(w, capsys, "app")
    assert code == 0 and w.ensured == ["sa"] and w.started() == ["sa"]


def test_already_running_says_P_already_runs_in_S_and_starts_nothing(w, capsys):
    w.setup("act", agents={"sb": ["app"]})
    code, out, err = go(w, capsys, "app")
    assert code == 0 and "app already runs in sb" in out and w.started() == [] and w.acts() == []
    code, out, err = go(w, capsys, "app", "--profile", "work-a")
    assert code == 0 and w.started() == ["sa"]
    code, out, err = go(w, capsys, "app", "--session", "sc")
    assert code == 0 and w.started() == ["sa", "sc"]


def test_act_probes_once_for_a_human_when_the_winner_has_no_fresh_figure(w, capsys, monkeypatch):
    w.setup("act")
    w.snap("claude_a", 90)
    w.snap("claude_b", 10, age=10 * DAY)                       # stale
    probed = []

    def fake(cdir, timeout=180, **kw):
        probed.append((cdir, timeout))
        usage.write({"profile": "claude_b", "at": time.time(), "seven_day_pct": 12,
                     "seven_day_resets_at": str(time.time() + DAY)})
        return usage.read("claude_b")
    monkeypatch.setattr(usage, "probe", fake)
    code, _, _ = go(w, capsys, "app")
    assert code == 0 and len(probed) == 1 and probed[0][1] == 60 and probed[0][0].endswith(".claude_b")
    assert w.started() == ["sb"]
    probed.clear()
    w.setup("act")
    w.snap("claude_a", 90)
    w.snap("claude_b", 10, age=10 * DAY)
    monkeypatch.setattr(usage, "probe", lambda cdir, timeout=180, **kw: probed.append(timeout))
    code, _, _ = go(w, capsys, "app")                          # a failed probe keeps the old figure
    assert code == 0 and probed == [60] and w.started() == ["sb"]


def test_an_agent_never_probes(w, capsys, monkeypatch):
    w.setup("act")
    w.snap("claude_a", 90)
    w.snap("claude_b", 10, age=10 * DAY)
    monkeypatch.setattr(usage, "probe", lambda *a, **k: pytest.fail("an agent probed"))
    w.agent("sa")
    code, _, _ = go(w, capsys, "app")
    assert code == 0 and w.started() == ["sb"]


def test_act_refuses_when_herdr_cannot_say_which_session_runs(w, capsys, monkeypatch):
    w.setup("act")
    monkeypatch.setattr(herdr, "session_states", lambda timeout=2: None)
    code, out, err = go(w, capsys, "app")
    assert code == 1 and "Herdr did not say which session runs: name one with --session" in err
    assert w.acts() == [] and w.ensured == []


def test_act_refuses_when_every_profile_is_at_target_max_and_session_still_starts(w, capsys):
    w.setup("act")
    w.snap("claude_a", 97)
    w.snap("claude_b", 96)
    code, out, err = go(w, capsys, "app")
    assert code == 1 and "at or above" in err and w.acts() == []
    assert w.rows()[0]["action"] == "placement_refused"
    code, out, err = go(w, capsys, "app", "--session", "sa")
    assert code == 0 and w.started() == ["sa"]


def test_several_projects_are_placed_one_by_one_and_grouped_per_session(w, capsys):
    more = project_text(w.home, "web", 'profile = "work-b"') + project_text(w.home, "docs", 'profile = "work-b"')
    w.setup("act", extra='profile = "work-a"', more=more)
    code, _, _ = go(w, capsys, "app", "web", "docs")
    assert code == 0 and w.ensured == ["sa", "sb"]
    starts = [(c["session"], c["args"][2]) for c in w.calls() if c["args"][:2] == ["agent", "start"]]
    assert sorted(starts) == [("sa", "app"), ("sb", "docs"), ("sb", "web")]


def test_a_placement_exception_in_report_mode_never_blocks_a_start(w, capsys, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("boom")
    w.setup("report", running=("sb",))
    monkeypatch.setattr(placement, "decide", boom)
    code, out, err = go(w, capsys, "app")
    assert code == 0 and w.started() == ["sb"]
    rows = w.rows()
    assert len(rows) == 1 and rows[0]["action"] == "placement_error" and "boom" in rows[0]["reason"]
    w.setup("act", running=("sb",))
    code, out, err = go(w, capsys, "app")
    assert code == 1 and "boom" in err and w.acts() == []


def test_a_wall_on_an_explicit_session_of_another_pool_comes_from_the_wall_not_from_placement(w, capsys):
    w.setup("act", pools=True)
    w.agent("sa")
    code, out, err = go(w, capsys, "app", "--session", "sp")
    assert code == 3 and "private" not in out + err and w.acts() == []


SEES = """\
[features]
window_title = false
[placement]
mode = "{mode}"
[[pool]]
name = "default"
sees = ["private"]
[[pool]]
name = "private"
[[profile]]
name = "work-a"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_a" }}
[[profile]]
name = "p1"
pool = "private"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_1" }}
[[profile]]
name = "p2"
pool = "private"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_2" }}
[[session]]
name = "sa"
profile = "work-a"
projects = []
[[session]]
name = "s1"
profile = "p1"
[[session]]
name = "s2"
profile = "p2"
[[project]]
name = "app"
path = "{home}/app"
agents = ["App"]
sessions = ["s1", "s2"]
"""


@pytest.mark.parametrize("argv", [["app"], ["app", "--profile", "p1"], ["app", "--session", "s1"]],
                         ids=["flagless", "profile", "session"])
@pytest.mark.parametrize("mode", ["off", "report", "act"])
def test_an_agent_that_only_sees_a_pool_cannot_start_its_project_and_nothing_is_read(w, capsys, write_config, mode, argv):
    """`[[pool]] sees` widens what is shown, never what is done: before any read, row or print an agent of pool
    `default` is refused (exit 3, its own pool named only) the start of a project that runs in pool `private` only."""
    write_config(SEES.format(home=w.home, mode=mode))
    w.fake.set({"sessions": {n: {"running": True, "workspaces": [], "agents": []} for n in ("sa", "s1", "s2")}})
    (w.home / "herdr-calls.log").write_text("")
    w.agent("sa")
    code, out, err = go(w, capsys, *argv)
    assert code == 3 and out == "" and err.strip()
    assert "private" not in err and "s1" not in err and "s2" not in err and "p1" not in err and "default" in err
    assert w.calls() == [] and w.ensured == [] and w.rows() == []


def test_a_report_row_of_a_refusal_says_would_refuse_because_the_start_goes_on(w, capsys):
    w.setup("report", running=("sb",))
    w.snap("claude_a", 97)
    w.snap("claude_b", 96)
    code, _, _ = go(w, capsys, "app")
    assert code == 0 and w.started() == ["sb"]
    (row,) = w.rows()
    assert row["action"] == "placement_refused" and row["reason"].startswith("would refuse: ")
    assert "not started" not in row["reason"]
    w.setup("act")
    w.snap("claude_a", 97)
    w.snap("claude_b", 96)
    assert go(w, capsys, "app")[0] == 1
    assert w.rows()[0]["reason"].startswith("not started: ")


def test_the_session_wall_wording_is_about_a_session_and_an_unexpected_error_never_blocks_it(w, capsys, monkeypatch):
    w.setup("act", pools=True, extra='pool = "default"')
    w.agent("sa")
    code, out, err = go(w, capsys, "app", "--session", "sp")
    assert code == 3 and "--profile" not in err and "that session" in err and "private" not in err
    monkeypatch.delenv("HERDR_ENV")
    monkeypatch.delenv("HERDR_SESSION")

    def boom(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(placement, "placeable", boom)
    w.setup("off")
    code, out, err = go(w, capsys, "app", "--session", "sb")
    assert code == 0 and w.started() == ["sb"]
    assert [r["action"] for r in w.rows()] == ["placement_error"]


AUTOSTARTING = re.compile(r'(\[\[session\]\]\nname = "s[abc]"\nprofile = "work-[ab]"\n)')
PLACEMENT_CALLS = ("gate", "decide", "read_world", "place", "record")


@pytest.fixture
def listing(w, write_config, home):
    """Every session lists `app` in its autostart, so a reconcile that reaches the gate has something to decide; the
    update check of the startup hook is off."""
    w.setup("act")
    text = AUTOSTARTING.sub(r'\1autostart = ["*"]\n', config_text(home, "act")).replace(
        "window_title = false", "window_title = false\nauto_update = false")
    assert text.count("autostart") == 3 and "auto_update = false" in text
    write_config(text)
    w.snap("claude_a", 10)
    w.snap("claude_b", 90)
    return w


def _entry_reconcile_no_start(w):
    from herdr_kit import config as config_mod
    cfg = config_mod.load()
    reconcile.reconcile(cfg, cfg.session("sa"), no_start=True)


def _entry_startup_hook(w):
    from herdr_kit import hooks
    w.monkeypatch.setenv("HERDR_SESSION", "sa")
    w.monkeypatch.delenv("HERDR_SOCKET_PATH", raising=False)
    w.monkeypatch.setattr(hooks, "ci", lambda *a, **k: None)
    hooks.startup()


def _entry_up_start(w):
    assert cli.main(["up", "sa", "--start", "app"]) in (0, None)


def _entry_start_session(w):
    assert cli.main(["start", "app", "--session", "sa"]) in (0, None)


def _entry_switch_handoff(w):
    from herdr_kit import config as config_mod
    from herdr_kit import handoff
    w.monkeypatch.setattr(handoff, "handoff", lambda *a, **k: True)
    cfg = config_mod.load()
    switch.start_handoff(cfg, "sa", "sb")


ENTRIES = {"reconcile-no-start": _entry_reconcile_no_start, "startup-hook": _entry_startup_hook,
           "up-start": _entry_up_start, "switch-handoff": _entry_switch_handoff}


def forbid(w, names):
    for name in names:
        w.monkeypatch.setattr(placement, name, lambda *a, _n=name, **k: pytest.fail(f"placement.{_n} reached"))


@pytest.mark.parametrize("entry", sorted(ENTRIES))
def test_entry_points_that_place_nothing_never_reach_placement(listing, entry):
    """Each entry reconciles without the autostart or starts with an explicit name: none of the placement functions runs."""
    forbid(listing, PLACEMENT_CALLS)
    ENTRIES[entry](listing)


def test_hk_start_with_a_session_never_gates_places_or_records(listing):
    """`hk start P --session S` asks `decide` (with a `read_world` that returns at once for a named session) for the pool
    wall only; it never reaches `gate`, `place` or `record`."""
    forbid(listing, ("gate", "place", "record"))
    seen = []
    real = placement.read_world

    def counting(*a, **k):
        seen.append(k.get("session"))
        return real(*a, **k)
    listing.monkeypatch.setattr(placement, "read_world", counting)
    _entry_start_session(listing)
    assert seen == ["sa"]                  # positive control: the wall check ran, with the named session


def test_reconcile_here_does_reach_the_gate(listing, capsys):
    """Positive control of the test above: the same monkeypatch, counting instead of failing, sees one gate call from
    the pane action `reconcile` (it starts the session's autostart list)."""
    from herdr_kit import hooks
    seen = collections.Counter()
    for name in PLACEMENT_CALLS:
        real = getattr(placement, name)

        def counting(*a, _real=real, _n=name, **k):
            seen[_n] += 1
            return _real(*a, **k)
        listing.monkeypatch.setattr(placement, name, counting)
    listing.monkeypatch.setenv("HERDR_ENV", "1")
    listing.monkeypatch.setenv("HERDR_SESSION", "sa")
    listing.monkeypatch.delenv("HERDR_SOCKET_PATH", raising=False)
    listing.monkeypatch.setattr(hooks, "toast", lambda sname, msg: None)
    hooks.reconcile_here()
    assert seen["gate"] == 1


def test_a_start_with_the_switch_on_keeps_a_spare_and_writes_nothing_into_the_switch_state(w, capsys):
    w.setup("act", running=("sa", "sb", "sc"), agents={"sb": ["x"], "sc": ["y"]}, more="\n[switch]\nenabled = true\n")
    w.snap("claude_a", 10)                                       # sa is empty and the roomy one: it is the spare
    w.snap("claude_b", 50)
    state = switch.state_path()
    state.parent.mkdir(parents=True, exist_ok=True)
    state.write_text(json.dumps({"history": [{"from": "sb", "to": "sa", "at": time.time() - 60, "via": "algorithm"}]}))
    before, names = state.read_bytes(), sorted(x.name for x in state.parent.iterdir())
    code, out, _ = go(w, capsys, "app")
    assert code == 0 and w.started() == ["sb"] and "work-a" in w.rows()[0]["reason"]
    assert "the last empty session of the pool is kept for the switch" in w.rows()[0]["reason"]
    assert state.read_bytes() == before and sorted(x.name for x in state.parent.iterdir()) == names
