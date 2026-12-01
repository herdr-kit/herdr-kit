# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`migrate.plan`: the selectors, what refuses the whole command, what pins or refuses one agent, and `show`.

The world is the in-memory Herdr of `tests/fakes/herdr_memory.py` with a config of its own: pool `poola` holds
`s1` and `s4` (profile `pa`) and `s2` (profile `pb`), pool `poolb` holds `s3`. `s1` runs `api`, `web` and `ops`
(`ops` is not a project of `s2`), `s2` runs, `s3` runs. No test raises a notification or starts a server."""
import os
import subprocess

import pytest

from fakes.herdr_memory import world
from herdr_kit import activate, config, handoff, handoff_progress, herdr, migrate, migrate_ledger, pools, reconcile, restart, switch

CONFIG = '''
[[profile]]
name = "pa"
pool = "poola"
env = {{ CLAUDE_CONFIG_DIR = "{c1}" }}
[[profile]]
name = "pb"
pool = "poola"
env = {{ CLAUDE_CONFIG_DIR = "{c2}" }}
[[profile]]
name = "pc"
pool = "poolb"
env = {{ CLAUDE_CONFIG_DIR = "{c3}" }}
[[pool]]
name = "poola"
[[pool]]
name = "poolb"
[[session]]
name = "s1"
profile = "pa"
projects = ["api", "web", "ops"]
[[session]]
name = "s2"
profile = "pb"
projects = ["api", "web", "docs"]
[[session]]
name = "s3"
profile = "pc"
projects = ["api"]
[[session]]
name = "s4"
profile = "pa"
projects = ["api", "web"]
[[session]]
name = "s5"
profile = "pb"
projects = ["api"]
[[session]]
name = "s6"
profile = "pb"
projects = ["api"]
[[project]]
name = "api"
path = "~/api"
[[project]]
name = "web"
path = "~/web"
agents = ["Web", "Web-Review"]
layout = "split-right"
[[project]]
name = "ops"
path = "~/ops"
[[project]]
name = "docs"
path = "~/docs"
'''

HQ_CONFIG = '''
[features]
hq = true
[[session]]
name = "s1"
env = {{ CLAUDE_CONFIG_DIR = "{c1}" }}
[[session]]
name = "s2"
env = {{ CLAUDE_CONFIG_DIR = "{c2}" }}
[[project]]
name = "api"
path = "~/api"
'''

READS = {("session", "list"), ("agent", "list"), ("agent", "get"), ("agent", "read"), ("pane", "list"),
         ("pane", "process-info"), ("workspace", "list"), ("tab", "list")}


class W:
    """The world of this file: `world()` with this file's config, a running `s2` and `s3`, no real `ps`."""

    def __init__(self, home, write_config, monkeypatch, config_text=CONFIG):
        self.e = world(home, write_config, monkeypatch)
        self.home, self.monkeypatch = home, monkeypatch
        self.fake, self.c1, self.c2 = self.e.fake, self.e.c1, self.e.c2
        self.c3 = home / ".claude_three"
        write_config(config_text.format(c1=self.c1, c2=self.c2, c3=self.c3))
        self.fake.sessions["s2"]["running"] = True
        self.fake.add("s3")
        self.fake.add("s4", running=False)
        self.fake.add("s1", agents=[("ops", "idle")])
        monkeypatch.setattr(switch, "handoff_running", lambda: False)

    def plan(self, kind="agents", names=(), src="s1", dst="s2", here=(None, None)):
        cfg = config.load(check_paths=False)
        return migrate.plan(cfg, cfg.session(src), cfg.session(dst), migrate.Selector(kind, frozenset(names)),
                            here=here)

    def writes(self):
        """Every Herdr call that is not a read."""
        return [(s, a) for s, a in self.fake.calls if a[:2] not in READS]

    def pane(self, agent):
        return self.fake.agent("s1", agent)["pane_id"]


@pytest.fixture
def w(home, write_config, monkeypatch):
    return W(home, write_config, monkeypatch)


def moved(p):
    return sorted(a["agent"] for a in p["move"])


# --- selectors -----------------------------------------------------------------------------------------------

def test_a_plan_with_nothing_wrong_has_the_handoff_keys_and_the_migrate_ones(w):
    p = w.plan("agents", {"api"})
    assert p["refusals"] == []         # the positive control of every refusal below
    assert sorted(p) == sorted(["from", "to", "move", "left", "layout", "refusals", "notes", "refused", "conditions",
                                "kind", "release", "pinned", "slots"])
    assert (p["from"], p["to"], p["kind"], p["layout"], p["pinned"]) == ("s1", "s2", "migrate", None, [])
    assert p["slots"] == {"api": {"workspace": None, "pane": None, "state": "workspace_missing", "who": None}}
    assert p["release"] == migrate_ledger.release()
    assert sorted(p["move"][0]) == sorted(["agent", "pane", "sid", "cdir", "status", "cwd", "project", "caller"])
    assert p["move"][0]["project"] == "api" and p["move"][0]["sid"] == "sid-api" and p["move"][0]["caller"] is False


def test_agents_selector_moves_only_the_named_agents_and_leaves_the_rest_in_left(w):
    p = w.plan("agents", {"api"})
    assert moved(p) == ["api"]
    assert sorted(a["agent"] for a in p["left"]) == ["ops", "web"]
    assert sorted(p["left"][0]) == ["agent", "pane", "status"]


def test_project_selector_selects_every_live_agent_of_the_project(w):
    w.fake.add("s1", agents=[("web-review", "idle")])
    p = w.plan("project", {"web"})
    assert moved(p) == ["web", "web-review"] and sorted(a["agent"] for a in p["left"]) == ["api", "ops"]
    assert p["refusals"] == []
    assert moved(w.plan("project", {"web", "api"})) == ["api", "web", "web-review"]


def test_all_selector_selects_every_live_agent_that_can_move(w):
    p = w.plan("all")
    assert moved(p) == ["api", "web"] and p["left"] == []
    assert [x["agent"] for x in p["pinned"]] == ["ops"]        # not a project of s2: pinned, it keeps running
    assert p["refusals"] == []


def test_nothing_selected_and_nothing_movable_are_refusals(w):
    assert w.plan("agents", set())["refusals"] == ["no agent selected in s1"]
    assert w.plan("project", {"docs"})["refusals"] == ["no agent selected in s1"]      # no live agent of that project
    for a in ("api", "web"):
        w.fake.agent("s1", a)["agent"] = "codex"
    p = w.plan("all")
    assert p["move"] == [] and p["refusals"] == ["no agent can move from s1"]
    assert sorted(x["agent"] for x in p["pinned"]) == ["api", "ops", "web"]
    assert w.plan("agents", {"api"})["refusals"] == ["s1/api: a codex agent: moves with providers (stage 4)"]


# --- what refuses the whole command ---------------------------------------------------------------------------

def parked(s):
    def setup(w):
        path = handoff.pending_path(s)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}")
    return setup


def dead_pid():
    done = subprocess.Popen(["true"])
    done.wait()
    return done.pid


def marker(frm, to, kind=None, pid=None):
    def setup(w):
        m = {"from": frm, "to": to, "pid": pid or os.getpid(), "move": [], "progress": {}}
        if kind:
            m["kind"] = kind
        handoff_progress.write(handoff_progress.active_path(to), m)
    return setup


def stopped(s):
    return lambda w: w.fake.sessions[s].update(running=False)


def same_profile_of(probe):
    def setup(w):
        w.fake.sessions["s4"]["running"] = True
        w.monkeypatch.setattr(migrate, "PROBE", probe)
    return setup


SHARE = "s1 and s4 share one Claude profile: sessions of one profile need the Herdr probe result (not measured yet)"

WHOLE = {
    "same session": (lambda w: None, ("s1", "s1"), "s1 and s1 are the same session"),
    "other pool": (lambda w: None, ("s1", "s3"),
                   "hk migrate: s1 is in pool poola, s3 is in pool poolb; "
                   "pools are walls, change profile.pool in the config to move a profile"),
    "from down": (stopped("s1"), ("s1", "s2"), "s1 is not running: nothing to move"),
    "to down": (stopped("s2"), ("s1", "s2"),
                "s2 is not running: `hk open s2` first (a migration never starts a Herdr server)"),
    "parked into from": (parked("s1"), ("s1", "s2"),
                         "s1 has a parked handoff (HOME/.local/state/herdr-kit/pools/poola/handoff/pending-s1.json): "
                         "`hk handoff resume s1` first"),
    "parked into to": (parked("s2"), ("s1", "s2"),
                       "s2 has a parked handoff (HOME/.local/state/herdr-kit/pools/poola/handoff/pending-s2.json): "
                       "`hk handoff resume s2` first"),
    "handoff from to": (marker("s1", "s2"), ("s1", "s2"),
                        "handoff s1 → s2 in progress, 0/0 started: wait for it, or `hk handoff resume` or `abandon s2`"),
    "handoff to from": (marker("s2", "s1"), ("s1", "s2"),
                        "handoff s2 → s1 in progress, 0/0 started: wait for it, or `hk handoff resume` or `abandon s1`"),
    "migration into from": (marker("s4", "s1", "migrate"), ("s1", "s2"),
                            "migrate s4 → s1 in progress, 0/0 started: wait for it, or `hk handoff resume` or "
                            "`abandon s1`"),
    "migration out of to": (marker("s2", "s4", "migrate"), ("s1", "s2"),
                            "migrate s2 → s4 in progress, 0/0 started: wait for it, or `hk handoff resume` or "
                            "`abandon s4`"),
    "a marker whose run is gone": (marker("s1", "s2", pid=dead_pid()), ("s1", "s2"),
                                   "handoff s1 → s2 in progress, 0/0 started: wait for it, or `hk handoff resume` "
                                   "or `abandon s2`"),
    "a run": (lambda w: w.monkeypatch.setattr(switch, "handoff_running", lambda: True), ("s1", "s2"),
              "a handoff or migration is running (`hk handoff abort` stops it before it stops anything)"),
    "unknown --agents": (lambda w: None, ("s1", "s2"), "--agents: not live in s1: ghost, zed"),
    "one profile": (same_profile_of(None), ("s1", "s4"), SHARE),
    "one profile, the pane keeps its session and nothing clears it": (
        same_profile_of({"survives_exit": True, "clear": None, "trigger": "attach"}), ("s1", "s4"), SHARE),
}


@pytest.mark.parametrize("case", list(WHOLE))
def test_whole_command_refusals(w, case):
    setup, (src, dst), text = WHOLE[case]
    setup(w)
    names = {"api", "ghost", "zed"} if case == "unknown --agents" else {"api"}
    p = w.plan("agents", names, src=src, dst=dst)
    assert text.replace("HOME", str(w.home)) in p["refusals"]
    assert p["move"] == [] and w.writes() == []


DAMAGED = {
    "not json": "{not json",
    "a JSON list": "[]",
    "a dict without to": '{"from": "s7"}',          # not <from> or <to> of this plan by what it says: still no marker
    "a progress that is no table": '{"from": "s1", "to": "s2", "progress": [1]}',
    "a file that cannot be read": "{}",
}


@pytest.mark.parametrize("damage", list(DAMAGED))
def test_a_damaged_marker_refuses_naming_its_file_and_never_raises(w, damage):
    """A marker that cannot be read says nothing about who it moves: the plan must not go ahead as if there were none."""
    path = handoff_progress.active_path("s2")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(DAMAGED[damage])
    if damage == "a file that cannot be read":
        path.chmod(0)
    p = w.plan("agents", {"api"})
    path.chmod(0o644)
    assert p["refusals"] == [f"{path} is damaged: check it, then delete it (`hk handoff abandon s2` only archives a "
                             "marker that reads)"], p["refusals"]
    assert p["move"] == [] and w.writes() == []
    path.unlink()                                                   # the control: a good marker reads as it did
    marker("s1", "s2")(w)
    assert w.plan("agents", {"api"})["refusals"] == [
        "handoff s1 → s2 in progress, 0/0 started: wait for it, or `hk handoff resume` or `abandon s2`"]


def test_a_marker_that_finishes_while_the_plan_reads_is_no_marker(w, monkeypatch):
    """Listed, then gone: the run ended meanwhile, which is the normal end of a marker and not damage."""
    real = handoff_progress.folder("s1")
    real.mkdir(parents=True, exist_ok=True)

    class Folder:
        def exists(self):
            return True

        def glob(self, pattern):
            return [real / "active-gone.json"]

        def __truediv__(self, name):
            return real / name
    monkeypatch.setattr(handoff_progress, "folder", lambda s: Folder())
    assert w.plan("agents", {"api"})["refusals"] == []


def test_the_same_refusals_do_not_fire_without_their_cause(w):
    """The positive controls of the table: the same plans with the cause removed go through, and a marker or a parked
    handoff of two other sessions of the pool is no business of this command."""
    assert w.plan("agents", {"api"})["refusals"] == []
    marker("s5", "s6", "migrate")(w)
    parked("s6")(w)
    assert w.plan("agents", {"api"})["refusals"] == []
    w.fake.sessions["s4"]["running"] = True             # a session with its own profile: no probe needed
    w.monkeypatch.setattr(migrate, "PROBE", None)
    assert w.plan("agents", {"api"}, src="s1", dst="s2")["refusals"] == []


@pytest.mark.parametrize("probe", [
    {"survives_exit": False, "clear": None, "trigger": "exit"},
    {"survives_exit": True, "clear": ["agent", "rename", "{pane}", "--clear"], "trigger": "attach"},
])
def test_sessions_of_one_profile_go_ahead_once_the_probe_says_how(w, probe):
    same_profile_of(probe)(w)
    p = w.plan("agents", {"api"}, src="s1", dst="s4")
    assert p["refusals"] == [] and moved(p) == ["api"]


MEASURED_PROBE = {"survives_exit": False, "clear": None,
                  "trigger": "no resume was seen after /exit, a kill or a server restart; an attach of a client to a record "
                             "that outlived the server was not measured"}


def test_the_measured_probe_allows_one_profile_sessions(w):
    """The probe of the real Herdr was measured (0.66.0): the shipped constant is that result, with no monkeypatch."""
    assert migrate.PROBE == MEASURED_PROBE
    assert migrate.probe_missing() is False
    w.fake.sessions["s4"]["running"] = True
    p = w.plan("agents", {"api"}, src="s1", dst="s4")                  # two sessions of one profile
    assert p["refusals"] == [] and moved(p) == ["api"]
    assert not any("share one Claude profile" in r for r in p["refusals"])


def test_same_profile_compares_the_real_config_folders_and_never_the_profile_names(tmp_path, monkeypatch):
    real, link, other = tmp_path / "real", tmp_path / "link", tmp_path / "other"
    real.mkdir()
    other.mkdir()
    link.symlink_to(real)
    dirs = {"x": str(real), "y": str(link), "z": str(other), "t": "~/tilde", "t2": str(tmp_path / "tilde")}

    class Cfg:
        def profile(self, name):
            return type("P", (), {"cdir": dirs[name]})()

    def ses(profile):
        return type("S", (), {"profile": profile, "name": profile})()
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(other))        # never read inside the logic
    assert migrate.same_profile(Cfg(), ses("x"), ses("y")) is True          # two names, one folder through a link
    assert migrate.same_profile(Cfg(), ses("x"), ses("z")) is False
    assert migrate.same_profile(Cfg(), ses("x"), ses("x")) is True
    assert migrate.same_profile(Cfg(), ses("t"), ses("t2")) is True         # `~` is the home folder


def test_the_target_must_already_run_and_nothing_starts_a_server(w, monkeypatch):
    monkeypatch.setattr(reconcile, "ensure_server", lambda *a, **k: pytest.fail("a migration starts no server"))
    stopped("s2")(w)
    p = w.plan("all")
    assert any(r.startswith("s2 is not running") for r in p["refusals"]) and w.writes() == []
    w.fake.sessions["s2"]["running"] = True
    assert w.plan("all")["refusals"] == []


def test_a_target_in_another_pool_is_refused_before_any_read(w, monkeypatch):
    cfg = config.load()
    monkeypatch.setattr(herdr, "call", lambda *a, **k: pytest.fail("the wall comes before any Herdr read"))
    p = migrate.plan(cfg, cfg.session("s1"), cfg.session("s3"), migrate.Selector("all", frozenset()))
    assert p["refusals"] == [pools.crossing(cfg, "s1", "s3", "hk migrate")] and p["move"] == []


# --- one agent that cannot move -------------------------------------------------------------------------------

def without_row(w, agent):
    """The transcript row of `agent` is not found (activate.rows has none)."""
    rows, pane = activate.rows, w.pane(agent)
    w.monkeypatch.setattr(activate, "rows", lambda cfg, now=None: [r for r in rows(cfg, now) if r["pane"] != pane])


def workspace(w, session, label, panes=1, agent=None, ended=False):
    """A workspace `label` of `session` with its Agents tab and `panes` panes (the project's slots). `agent` runs in the
    first pane (`ended`: its process is gone, the pane still shows its conversation)."""
    s = w.fake.sessions[session]
    wid = f"w{len(s['workspaces']) + 1}"
    s["workspaces"].append({"id": wid, "label": label, "tabs": [{"tab_id": f"{wid}:t1", "label": "Agents"}],
                            "panes": [{"pane_id": f"{wid}:p{i}", "tab_id": f"{wid}:t1"} for i in range(1, panes + 1)]})
    if agent:
        pane = s["workspaces"][-1]["panes"][0]
        pane["agent"] = "claude"
        s["agents"].append({"name": agent, "agent": "claude", "pane_id": pane["pane_id"], "workspace_id": wid,
                            "agent_status": "idle", "agent_session": {"value": f"sid-{agent}"}})
        if ended:
            w.fake.end(s, s["agents"][-1])
    return wid


def instance(w, session, agent, status="idle"):
    """`agent` runs in `session` (a session of the pool that is not <from>)."""
    w.fake.sessions[session]["running"] = True
    w.fake.add(session, agents=[(agent, status)])


def collides(session, status="idle", sid=None, agent="api", src="s1"):
    return (f"{agent} also runs in {session} (status {status}, conversation {sid or 'sid-' + agent}): one name, one "
            f"instance in a pool; end it in its pane, leave {agent} out, or move that one the other way "
            f"(`hk migrate {session} {src} --agents {agent}`)")


REASONS = {
    "project not in to": ("ops", lambda w: None, "project ops is not in s2"),
    "folder gone": ("web", lambda w: (w.home / "web").rmdir(),
                    "project folder HOME/web is gone: its start in s2 would fail after s1 stops (restore it, "
                    "`hk remove web`, or leave it out with --agents)"),
    "not claude": ("api", lambda w: w.fake.agent("s1", "api").update(agent="codex"),
                   "a codex agent: moves with providers (stage 4)"),
    "claude without a conversation": ("api", lambda w: without_row(w, "api"),
                                      "a claude agent without a conversation in s1's profile: nothing to move"),
    "no project": ("stray", lambda w: w.fake.add("s1", agents=[("stray", "idle")]),
                   "not an agent of a project of s1"),
    "background work": ("api", lambda w: w.e.bg.update({"sid-api": [{"kind": "subagent", "id": "a1"},
                                                                      {"kind": "shell", "id": "b2"}]}),
                        "background work: subagent a1, shell b2: retry when it ends"),
    "a hold": ("api", lambda w: restart.set_hold(f"s1/{w.pane('api')}", 30, "deploy"), "hold s1/w1:p1 (deploy)"),
    "an HQ lease": ("api", lambda w: restart.set_hold(f"s1/{w.pane('api')}@w9:p1", 30, "hq"),
                    "hold s1/w1:p1@w9:p1 (hq)"),
    "the name lives in a third session of the pool": ("api", lambda w: instance(w, "s4", "api", "working"),
                                                      collides("s4", "working")),
    "the name lives in the target": ("api", lambda w: workspace(w, "s2", "api", agent="api"), collides("s2")),
    "the slot holds another agent": ("api", lambda w: workspace(w, "s2", "api", agent="stray"),
                                     "slot occupied: w1:p1 of api in s2 holds stray"),
    "the slot has a conversation pending resume": ("api", lambda w: workspace(w, "s2", "api", agent="old", ended=True),
                                                   "slot w1:p1 of api in s2 has a conversation pending resume"),
}


@pytest.mark.parametrize("case", list(REASONS))
def test_a_named_agent_that_cannot_move_refuses_the_whole_command(w, case):
    """`--agents api,<agent>`: the person asked for it, so one that cannot go refuses everything (a typo costs a refusal)."""
    agent, setup, reason = REASONS[case]
    reason = reason.replace("HOME", str(w.home))
    setup(w)
    p = w.plan("agents", {agent, "api", "web"})
    assert f"s1/{agent}: {reason}" in p["refusals"], p["refusals"]
    assert p["move"] == [] and p["pinned"] == [] and p["refused"][agent] == [reason] and w.writes() == []
    assert set(p["refused"]) == {agent}


@pytest.mark.parametrize("case", list(REASONS))
def test_a_selected_agent_that_cannot_move_is_pinned_and_the_others_go(w, case):
    agent, setup, reason = REASONS[case]
    reason = reason.replace("HOME", str(w.home))
    setup(w)
    p = w.plan("all")
    pins = {x["agent"]: x for x in p["pinned"]}
    assert p["refusals"] == [] and pins[agent]["reason"] == reason, (pins, p["refusals"])
    assert pins[agent]["pane"] == w.fake.agent("s1", agent)["pane_id"] and sorted(pins[agent]) == ["agent", "pane", "reason"]
    assert agent not in moved(p) and agent not in p["refused"] and agent not in {a["agent"] for a in p["left"]}
    assert set(moved(p)) == {"api", "web"} - {agent}


def test_a_pin_names_every_reason_of_the_agent(w):
    restart.set_hold(f"s1/{w.pane('ops')}", 30, "deploy")
    pin = next(x for x in w.plan("all")["pinned"] if x["agent"] == "ops")
    assert pin["reason"] == "project ops is not in s2; hold s1/w3:p1 (deploy)"
    assert w.plan("all")["conditions"] == {"ops": ["hold s1/w3:p1 (deploy)"]}      # what `hk switch` reads per agent


def test_an_expired_hold_is_no_hold(w):
    restart.set_hold(f"s1/{w.pane('api')}", 30, "deploy")
    assert w.plan("agents", {"api"})["refusals"] != []
    w.e.clock[0] += 31 * 60
    assert w.plan("agents", {"api"})["refusals"] == []


def test_the_project_selector_pins_an_agent_that_cannot_move_and_names_no_stray(w):
    w.fake.add("s1", agents=[("stray", "idle")])
    restart.set_hold(f"s1/{w.pane('api')}", 30, "deploy")
    p = w.plan("project", {"api", "web"})
    assert [x["agent"] for x in p["pinned"]] == ["api"] and moved(p) == ["web"] and p["refusals"] == []
    assert "stray" in {a["agent"] for a in p["left"]}          # not of the project: not selected, not pinned


def test_built_in_coordinators_are_pinned_by_all_and_movable_by_name(home, write_config, monkeypatch):
    w = W(home, write_config, monkeypatch, HQ_CONFIG)
    (home / ".local" / "state" / "herdr-kit" / "hq").mkdir(parents=True, exist_ok=True)
    w.fake.sessions["s1"]["agents"].clear()
    w.fake.add("s1", agents=[("hq", "idle"), ("api", "idle")])
    text = "a built-in coordinator: name it with --agents to move it"
    for kind, names in (("all", ()), ("project", {"hq"})):
        p = w.plan(kind, names)
        assert [(x["agent"], x["reason"]) for x in p["pinned"]] == [("hq", text)], kind
        assert "hq" not in moved(p)
    p = w.plan("agents", {"hq"})
    assert moved(p) == ["hq"] and p["refusals"] == [] and p["pinned"] == []      # named: it goes
    assert moved(w.plan("agents", {"hq", "api"})) == ["api", "hq"]
    assert [x["agent"] for x in w.plan("all")["pinned"]] == ["hq"] and moved(w.plan("all")) == ["api"]


# --- status, background work, holds, the caller ---------------------------------------------------------------

def test_status_other_than_idle_is_a_note_not_a_refusal(w):
    w.fake.agent("s1", "web")["agent_status"] = "working"
    w.fake.agent("s1", "api")["agent_status"] = "blocked"
    p = w.plan("agents", {"api", "web"})
    assert p["refusals"] == [] and moved(p) == ["api", "web"]
    assert p["notes"] == ["s1/api: status blocked: its notice is queued; the run waits for its answer",
                          "s1/web: status working: its notice is queued; the run waits for its answer"]
    assert w.plan("agents", {"api", "web"}, src="s1", dst="s2")["conditions"] == {}      # conditions: holds and work only
    w.fake.agent("s1", "web")["agent_status"] = "idle"
    w.fake.agent("s1", "api")["agent_status"] = "done"
    assert w.plan("agents", {"api", "web"})["notes"] == []


def test_the_callers_own_agent_counts_as_idle_and_its_hold_is_ignored(w):
    w.fake.agent("s1", "api")["agent_status"] = "working"
    here = ("s1", w.pane("api"))
    restart.set_hold(f"s1/{w.pane('api')}", 30, "handoff")
    p = w.plan("agents", {"api"}, here=here)
    assert p["refusals"] == [] and p["notes"] == [] and p["move"][0]["caller"] is True
    # the controls: the same hold on an agent that is not the caller refuses it; the caller's lease by another holder too
    other = w.plan("agents", {"api"}, here=("s1", w.pane("web")))
    assert other["refusals"] == [f"s1/api: hold s1/{w.pane('api')} (handoff)"] and other["move"] == []
    assert other["notes"] == ["s1/api: status working: its notice is queued; the run waits for its answer"]
    restart.set_hold(f"s1/{w.pane('api')}@w9:p1", 30, "hq")
    assert w.plan("agents", {"api"}, here=here)["refusals"] == [f"s1/api: hold s1/{w.pane('api')}@w9:p1 (hq)"]
    assert w.plan("agents", {"api"}, here=("s9", w.pane("api")))["notes"][0].startswith("s1/api: status working")


def test_the_callers_hold_on_another_session_is_not_its_own(w):
    """The own hold is `<from>/<pane>`: the same pane id in another session is somebody else's."""
    restart.set_hold("s2/w1:p1", 30, "other")
    assert w.plan("agents", {"api"}, here=("s1", w.pane("api")))["refusals"] == []


def test_the_sid_is_the_one_the_panes_claude_process_runs(w, monkeypatch):
    (w.c1 / "sessions").mkdir(parents=True, exist_ok=True)
    (w.c1 / "sessions" / "77.json").write_text('{"sessionId": "real-api", "kind": "interactive"}')
    monkeypatch.setattr(handoff, "claude_procs", lambda sname, cdir: [(77, w.pane("api"))])
    p = w.plan("agents", {"api"})
    assert p["move"][0]["sid"] == "real-api"
    assert p["notes"] == ["s1/api: the pane's claude process runs real-api, Herdr names sid-api: real-api moves"]
    assert w.plan("agents", {"web"})["move"][0]["sid"] == "sid-web"


def test_the_plan_does_not_write_anywhere(w):
    w.plan("all")
    w.plan("agents", {"ops"})
    assert w.writes() == []
    assert not handoff_progress.folder("s1").exists() and not migrate_ledger.path("s1").exists()


# --- show -----------------------------------------------------------------------------------------------------

def test_show_prints_move_pin_stay_and_note_lines(w, capsys):
    w.fake.agent("s1", "web")["agent_status"] = "working"
    restart.set_hold(f"s1/{w.pane('ops')}", 30, "deploy")
    cfg = config.load()
    p = migrate.plan(cfg, cfg.session("s1"), cfg.session("s2"), migrate.Selector("agents", frozenset({"api", "web"})),
                     here=("s1", w.pane("api")))
    migrate.show(p, cfg.session("s1"), cfg.session("s2"))
    assert capsys.readouterr().out == (
        "hk migrate s1 -> s2 (Claude profile pa -> pb)\n"
        "  move  api                    project api              idle  -> new workspace  (the caller)\n"
        "  move  web                    project web              working  -> new workspace\n"
        "  stay  ops                    keeps running in s1\n"
        "  note  s1/web: status working: its notice is queued; the run waits for its answer\n")
    w.fake.agent("s1", "web")["agent_status"] = "idle"
    migrate.show(w.plan("all"), cfg.session("s1"), cfg.session("s2"))
    assert capsys.readouterr().out == (
        "hk migrate s1 -> s2 (Claude profile pa -> pb)\n"
        "  move  api                    project api              idle  -> new workspace\n"
        "  move  web                    project web              idle  -> new workspace\n"
        "  pin   ops                    stays in s1: project ops is not in s2; hold s1/w3:p1 (deploy)\n")


def test_show_prints_the_refusals_last(w, capsys):
    cfg = config.load()
    p = w.plan("agents", {"ops", "api"})
    migrate.show(p, cfg.session("s1"), cfg.session("s2"))
    assert capsys.readouterr().out == (
        "hk migrate s1 -> s2 (Claude profile pa -> pb)\n"
        "  stay  web                    keeps running in s1\n"
        "not migrating:\n  - s1/ops: project ops is not in s2\n")


# --- one name, one instance in a pool ---------------------------------------------------------------------------

def test_a_name_live_in_a_third_session_of_the_pool_refuses_naming_the_other_instance(w):
    instance(w, "s4", "api", "working")
    text = collides("s4", "working")
    named = w.plan("agents", {"api"})
    assert named["refusals"] == [f"s1/api: {text}"] and named["move"] == []
    for part in ("s4", "status working", "conversation sid-api", "end it in its pane", "leave api out",
                 "move that one the other way", "hk migrate s4 s1 --agents api"):
        assert part in named["refusals"][0], part
    every = w.plan("all")
    assert every["refusals"] == [] and moved(every) == ["web"]
    assert [(x["agent"], x["reason"]) for x in every["pinned"] if x["agent"] == "api"] == [("api", text)]
    assert w.plan("agents", {"web"})["refusals"] == []         # the positive control: another name is no business of s4


def test_two_other_instances_are_two_reasons_one_per_instance(w):
    instance(w, "s4", "api")
    workspace(w, "s2", "api", agent="api")
    p = w.plan("agents", {"api"})
    assert p["refused"]["api"] == [collides("s2"), collides("s4")]


def test_the_same_name_in_another_pool_does_not_collide(w):
    w.fake.add("s3", agents=[("api", "idle")])
    p = w.plan("agents", {"api"})
    assert p["refusals"] == [] and moved(p) == ["api"]
    instance(w, "s4", "api")                                   # the control: the same instance in a session of the pool
    assert w.plan("agents", {"api"})["refusals"] == [f"s1/api: {collides('s4')}"]


def test_an_ended_record_in_another_session_does_not_collide_but_a_live_one_does(w):
    """`agent list` keeps an ended agent's record (status done, name, conversation): only a pane that still has a claude
    process counts, or every reverse migration would refuse."""
    instance(w, "s4", "api")
    ended = w.fake.agent("s4", "api")
    cfg = config.load()
    live = migrate.collisions(cfg, "api", cfg.session("s1"), 0)
    assert live == [{"session": "s4", "status": "idle", "sid": "sid-api", "pane": ended["pane_id"]}]
    w.fake.end(w.fake.sessions["s4"], ended)
    assert ended["agent_status"] == "done" and ended["name"] == "api"        # the record is still listed
    assert migrate.collisions(cfg, "api", cfg.session("s1"), 0) == []
    p = w.plan("agents", {"api"})
    assert p["refusals"] == [] and moved(p) == ["api"]


def test_collisions_use_the_agent_list_not_activate_rows(w, monkeypatch):
    """Cost: one `agent list` for each other running session of the pool (the target's is shared with the slot lookup),
    and the transcript rows of `activate.rows` are read once, for <from> only."""
    instance(w, "s4", "bystander")
    w.fake.add("s3", agents=[("api", "idle")])
    rows = activate.rows
    seen = []
    monkeypatch.setattr(activate, "rows", lambda cfg, now=None: seen.append(1) or rows(cfg, now))
    w.fake.calls.clear()
    p = w.plan("agents", {"api", "web"})
    assert p["refusals"] == [] and len(seen) == 1
    lists = [s for s, a in w.fake.calls if a[:2] == ("agent", "list")]
    assert sorted(lists) == ["s1", "s2", "s4"]       # not s3 (another pool), and no session twice


def test_only_a_session_that_runs_and_belongs_to_the_pool_counts(w):
    """The positive control is `test_a_name_live_in_a_third_session...`: the same instance in a running session counts."""
    w.fake.add("s4", agents=[("api", "idle")])                 # s4 is stopped (its record is what Herdr left)
    w.fake.add("s9", agents=[("api", "idle")])                 # a running Herdr session the config does not know
    assert w.fake.sessions["s4"]["running"] is False and w.fake.sessions["s9"]["running"] is True
    cfg = config.load()
    assert migrate.collisions(cfg, "api", cfg.session("s1"), 0) == []
    p = w.plan("agents", {"api"})
    assert p["refusals"] == [] and moved(p) == ["api"]
    w.fake.sessions["s4"]["running"] = True
    assert [c["session"] for c in migrate.collisions(cfg, "api", cfg.session("s1"), 0)] == ["s4"]


def test_a_running_session_the_config_does_not_know_is_in_no_pool(home, write_config, monkeypatch):
    """On a config with the one `default` pool a Herdr session nobody configured would share the pool's name, so the
    session must be configured to count."""
    w = W(home, write_config, monkeypatch, HQ_CONFIG)
    w.fake.add("s9", agents=[("api", "idle")])
    assert w.fake.sessions["s9"]["running"] is True
    cfg = config.load()
    assert migrate.collisions(cfg, "api", cfg.session("s1"), 0) == []
    w.fake.sessions["s1"]["agents"].clear()
    w.fake.add("s2", agents=[("api", "idle")])                 # the control: a configured session of the pool counts
    assert [c["session"] for c in migrate.collisions(cfg, "api", cfg.session("s1"), 0)] == ["s2"]


def test_collisions_name_only_rows_with_the_agents_name(w):
    instance(w, "s4", "web")
    cfg = config.load()
    assert migrate.collisions(cfg, "api", cfg.session("s1"), 0) == []
    assert [c["session"] for c in migrate.collisions(cfg, "web", cfg.session("s1"), 0)] == ["s4"]


# --- the slot in a running target ----------------------------------------------------------------------------

PAIR = (CONFIG.replace('projects = ["api", "web", "ops"]', 'projects = ["api", "web", "ops", "pair"]')
        .replace('projects = ["api", "web", "docs"]', 'projects = ["api", "web", "docs", "pair"]')
        + '[[project]]\nname = "pair"\npath = "~/pair"\nagents = ["Pair", "Pair-Two"]\n'
        + '[[project]]\nname = "trio"\npath = "~/trio"\nlayout = "split-right"\nagents = ["Trio", "Trio-Two", "Trio-Three"]\n')
PAIR = PAIR.replace('"ops", "pair"]', '"ops", "pair", "trio"]').replace('"docs", "pair"]', '"docs", "pair", "trio"]')

FREE = {"workspace": "w1", "pane": "w1:p1", "state": "free", "who": None}

SLOT_CASES = {
    "missing workspace": (lambda w: None, {"api"},
                          {"api": {"workspace": None, "pane": None, "state": "workspace_missing", "who": None}}, None),
    "missing second pane": (lambda w: workspace(w, "s2", "web"), {"web", "web-review"},
                            {"web": FREE, "web-review": {"workspace": "w1", "pane": None, "state": "pane_missing",
                                                         "who": None}}, None),
    "free pane of an existing workspace": (lambda w: workspace(w, "s2", "api"), {"api"}, {"api": FREE}, None),
    "occupied by another agent": (lambda w: workspace(w, "s2", "api", agent="stray"), {"api"},
                                  {"api": {**FREE, "state": "occupied", "who": "stray"}},
                                  "slot occupied: w1:p1 of api in s2 holds stray"),
    "pending resume": (lambda w: workspace(w, "s2", "api", agent="old", ended=True), {"api"},
                       {"api": {**FREE, "state": "pending", "who": None}},
                       "slot w1:p1 of api in s2 has a conversation pending resume"),
    "single layout with a second agent": (lambda w: workspace(w, "s2", "pair"), {"pair-two"},
                                          {"pair-two": {"workspace": None, "pane": None, "state": "no_pane",
                                                        "who": None}},
                                          "no slot for pair-two: project pair has 1 pane (layout single) in s2"),
    "split-right layout with a third agent": (lambda w: workspace(w, "s2", "trio", panes=2), {"trio-three"},
                                              {"trio-three": {"workspace": None, "pane": None, "state": "no_pane",
                                                              "who": None}},
                                              "no slot for trio-three: project trio has 2 panes (layout split-right) "
                                              "in s2"),
}


@pytest.mark.parametrize("case", list(SLOT_CASES))
def test_slot_cases(home, write_config, monkeypatch, case):
    setup, names, slots, refusal = SLOT_CASES[case]
    (home / "pair").mkdir()
    (home / "trio").mkdir()
    w = W(home, write_config, monkeypatch, PAIR)
    w.fake.add("s1", agents=[("pair", "idle"), ("pair-two", "idle"), ("web-review", "idle"), ("trio-three", "idle")])
    setup(w)
    p = w.plan("agents", names)
    assert p["slots"] == slots
    if refusal is None:                       # a missing workspace or a missing second pane is made by reconcile
        assert p["refusals"] == [] and sorted(a["agent"] for a in p["move"]) == sorted(names)
    else:
        assert p["refusals"] == [f"s1/{next(iter(names))}: {refusal}"] and p["move"] == []
        every = w.plan("all")
        assert every["refusals"] == [] and refusal in [x["reason"] for x in every["pinned"]]
    assert w.writes() == []


def test_split_project_second_agent_goes_to_its_own_pane_and_the_first_is_not_in_the_way(w):
    """`web` (pane 1) already runs in s2 and stays there; `web-review` moves to pane 2, which is free."""
    w.fake.add("s1", agents=[("web-review", "idle")])
    wid = workspace(w, "s2", "web", panes=2, agent="web")
    p = w.plan("agents", {"web-review"})
    assert p["refusals"] == [] and moved(p) == ["web-review"]
    assert p["slots"] == {"web-review": {"workspace": wid, "pane": f"{wid}:p2", "state": "free", "who": None}}
    assert w.writes() == []                    # no pane closed, split or renumbered, nobody renamed


@pytest.mark.parametrize("what", ["agent list", "workspace list", "tab list", "pane list"])
@pytest.mark.parametrize("how", ["error", "text", "items"])
def test_a_herdr_that_cannot_list_the_target_refuses_the_plan(w, monkeypatch, what, how):
    key = {"agent": "agents", "workspace": "workspaces", "tab": "tabs", "pane": "panes"}[what.split()[0]]
    workspace(w, "s2", "api")
    real = w.fake.call

    def call(session, *args, **kw):
        if session == "s2" and " ".join(args[:2]) == what:
            if how == "error":
                raise herdr.HerdrError("herdr: socket closed")
            return "garbage" if how == "text" else {"result": {key: ["x", 3]}}
        return real(session, *args, **kw)
    monkeypatch.setattr(herdr, "call", call)
    p = w.plan("agents", {"api"})
    assert len(p["refusals"]) == 1 and p["refusals"][0].startswith("s2: Herdr did not answer"), p["refusals"]
    assert what in p["refusals"][0] and p["move"] == [] and p["pinned"] == [] and p["refused"] == {}


def test_a_herdr_that_cannot_list_a_third_session_refuses_too(w, monkeypatch):
    """A name that cannot be checked is not known to be free: one refusal naming the session."""
    instance(w, "s4", "web")
    real = w.fake.call

    def call(session, *args, **kw):
        if session == "s4" and args[:2] == ("agent", "list"):
            raise herdr.HerdrError("herdr: socket closed")
        return real(session, *args, **kw)
    monkeypatch.setattr(herdr, "call", call)
    p = w.plan("agents", {"api"})
    assert len(p["refusals"]) == 1 and p["refusals"][0].startswith("s4: Herdr did not answer") and p["move"] == []


def test_workspaces_without_a_label_are_not_an_answer(w, monkeypatch):
    real = w.fake.call

    def call(session, *args, **kw):
        if session == "s2" and args[:2] == ("workspace", "list"):
            return {"result": {"workspaces": [{"workspace_id": "w1"}]}}
        return real(session, *args, **kw)
    monkeypatch.setattr(herdr, "call", call)
    p = w.plan("agents", {"api"})
    assert len(p["refusals"]) == 1 and p["refusals"][0].startswith("s2: Herdr did not answer") and p["move"] == []


def test_a_pane_whose_process_list_cannot_be_read_refuses_naming_the_session(w, monkeypatch):
    instance(w, "s4", "api")
    real = w.fake.call

    def call(session, *args, **kw):
        if session == "s4" and args[:2] == ("pane", "process-info"):
            raise herdr.HerdrError("herdr: timed out")
        return real(session, *args, **kw)
    monkeypatch.setattr(herdr, "call", call)
    p = w.plan("agents", {"api"})
    assert len(p["refusals"]) == 1 and p["refusals"][0].startswith("s4: Herdr did not answer") and p["move"] == []


def test_the_target_is_read_only_when_an_agent_could_go(w):
    """No candidate, no read of <to>'s workspaces (the cost of a plan that moves nothing)."""
    w.fake.calls.clear()
    p = w.plan("agents", {"ops"})            # ops is not a project of s2
    assert p["refusals"] == ["s1/ops: project ops is not in s2"]
    assert [a for s, a in w.fake.calls if s == "s2" and a[0] in ("workspace", "tab", "pane")] == []
    assert [s for s, a in w.fake.calls if a[:2] == ("agent", "list") and s != "s1"] == []     # nor of another session
    assert w.plan("agents", {"api"})["refusals"] == []         # the control: an agent that could go makes it read
    assert ("workspace", "list") in [a[:2] for s, a in w.fake.calls if s == "s2"]


def test_show_names_the_slot_of_every_moving_agent(w, capsys):
    workspace(w, "s2", "api")
    cfg = config.load()
    migrate.show(w.plan("agents", {"api", "web"}), cfg.session("s1"), cfg.session("s2"))
    assert capsys.readouterr().out == (
        "hk migrate s1 -> s2 (Claude profile pa -> pb)\n"
        "  move  api                    project api              idle  -> pane w1:p1\n"
        "  move  web                    project web              idle  -> new workspace\n"
        "  stay  ops                    keeps running in s1\n")
    w.fake.add("s1", agents=[("web-review", "idle")])
    workspace(w, "s2", "web")
    migrate.show(w.plan("agents", {"web", "web-review"}), cfg.session("s1"), cfg.session("s2"))
    out = capsys.readouterr().out
    assert "  move  web                    project web              idle  -> pane w2:p1\n" in out
    assert "  move  web-review             project web              idle  -> new pane\n" in out


def test_a_plan_that_is_refused_whole_asks_nothing_more_of_herdr(w):
    """A parked handoff refuses the command; the other sessions' lists and <to>'s workspaces are not read for it."""
    instance(w, "s4", "api")
    parked("s1")(w)
    w.fake.calls.clear()
    p = w.plan("all")
    assert p["move"] == [] and any("parked handoff" in r for r in p["refusals"])
    assert [(s, a[:2]) for s, a in w.fake.calls if s != "s1" and a[:2] != ("session", "list")] == []
    assert p["slots"] == {} and p["pinned"] == [x for x in p["pinned"] if x["agent"] == "ops"]


# --- a destination whose profile takes no Claude (final review F1) -------------------------------------------------

NO_CLAUDE = CONFIG.replace('name = "pb"\npool = "poola"\nenv = {{ CLAUDE_CONFIG_DIR = "{c2}" }}',
                           'name = "pb"\npool = "poola"\nproviders = ["codex"]\nenv = {{ CODEX_HOME = "{c2}" }}')
WHY = 'profile pb lists providers [codex]; add "claude" to its providers in [[profile]] pb'


def test_a_destination_whose_profile_takes_no_claude_refuses_the_agent(home, write_config, monkeypatch):
    w = W(home, write_config, monkeypatch, NO_CLAUDE)
    p = w.plan("agents", {"api"})
    assert p["move"] == [] and p["refused"] == {"api": [WHY]} and p["refusals"] == [f"s1/api: {WHY}"]
    p = w.plan("all")                                        # without --agents it is pinned: it keeps running
    assert p["move"] == [] and {x["agent"]: x["reason"] for x in p["pinned"]}["api"] == WHY
    assert w.writes() == []


def test_the_same_migration_to_a_destination_with_claude_is_planned(w):       # the control of the test above
    p = w.plan("agents", {"api"})
    assert p["refusals"] == [] and moved(p) == ["api"] and p["pinned"] == []
