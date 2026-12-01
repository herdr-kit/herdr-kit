# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT
# ruff: noqa: F811  (the `utc` fixture is imported, then named as an argument)

"""`hk switch` with a provider other than Claude (v0.66.0): the sessions, the figures and the candidates of one kind,
decided by pure functions. A candidate of a kind that cannot be probed and has no fresh figure is dropped, never
ranked (a guess is never ranked). The daemon step is not changed: nothing here is reached by `tick`.

The stub adapter stands in for a provider that declares `usage`; no test runs `codex` or reads a provider's folder."""
import json

import pytest
from test_providers0660_golden import GOLDENS, decision, snap as claude_snap, utc  # noqa: F401  (the fixture)

from herdr_kit import compact, config, providers, switch, usage
from herdr_kit.providers.base import Adapter

NOW = 1_800_000_000
DAY = 86400

CONFIG = '''
[switch]
enabled = true
mode = "act"
at = 90

[compact]
providers = ["claude", "codex"]

[[profile]]
name = "a"
env = { CLAUDE_CONFIG_DIR = "~/.claude-a1", CODEX_HOME = "~/.codex_a" }
[[profile]]
name = "b"
env = { CLAUDE_CONFIG_DIR = "~/.claude-b1", CODEX_HOME = "~/.codex_b" }
[[profile]]
name = "c"
env = { CLAUDE_CONFIG_DIR = "~/.claude-c1", CODEX_HOME = "~/.codex_c" }
[[profile]]
name = "claude-only"
providers = ["claude"]
env = { CLAUDE_CONFIG_DIR = "~/.claude-d1", CODEX_HOME = "~/.codex_d" }
[[profile]]
name = "codex-only"
providers = ["codex"]
env = { CODEX_HOME = "~/.codex_e" }
[[session]]
name = "sa"
profile = "a"
projects = []
[[session]]
name = "sb"
profile = "b"
projects = []
[[session]]
name = "sc"
profile = "c"
projects = []
[[session]]
name = "sd"
profile = "claude-only"
projects = []
[[session]]
name = "se"
profile = "codex-only"
projects = []
'''


def figure(pct, age=60, resets_in=3 * DAY):
    return {"at": NOW - age, "seven_day_pct": pct, "seven_day_resets_at": str(NOW + resets_in)}


class Stub(Adapter):
    """A provider that declares `usage`, cannot be probed, and answers from a dict keyed by the folder's leaf name."""

    kind = "codex"
    home_var = "CODEX_HOME"
    default_home = "~/.codex"
    declared = frozenset({"run", "usage"})
    can_probe = False

    def __init__(self, figures, can_probe=False):
        self.figures, self.asked, self.can_probe = figures, [], can_probe

    def usage(self, home, now, pool=None):
        self.asked.append((home.name, now, pool))
        return self.figures.get(home.name)


@pytest.fixture
def world(home, write_config, monkeypatch):
    """The config above loaded, a stub registered for `codex`, Claude's figures from a dict, nothing running."""
    class World:
        stub = Stub({})
        claude = {}
        running = {}
    w = World()
    write_config(CONFIG)
    w.cfg = config.load()
    monkeypatch.setitem(providers._ADAPTERS, "codex", w.stub)
    monkeypatch.setattr(switch.usage, "read", lambda prof: w.claude.get(prof))
    monkeypatch.setattr(switch, "running_sessions", lambda cfg: dict(w.running))
    monkeypatch.setattr(switch, "handoff_running", lambda: False)
    monkeypatch.setattr(compact, "alarm", lambda s, text: None)
    return w


def by_session(d):
    return {c["session"]: c for c in d["candidates"]}


# --- the sessions of a kind ---------------------------------------------------------------------------------------------

def test_sessions_of_codex_lists_profiles_with_codex_and_never_counts_claude_dir(world):
    cfg = world.cfg
    got = switch.sessions_of(cfg, kind="codex")
    assert got == [("sa", "a"), ("sb", "b"), ("sc", "c"), ("se", "codex-only")]              # profile names, not `claude-a1`
    assert "sd" not in dict(got)                    # CODEX_HOME in its env, but its list says claude only: it does not accept codex
    assert [p for _, p in got if p.startswith("claude")] == []
    # the control: Claude's list is what it was, the usage name of each config dir; the profile without Claude is not in it
    assert switch.sessions_of(cfg) == [("sa", "claude-a1"), ("sb", "claude-b1"), ("sc", "claude-c1"), ("sd", "claude-d1")]
    assert switch.sessions_of(cfg, kind="claude") == switch.sessions_of(cfg)


def test_sessions_of_a_kind_keep_the_pool_filter(world):
    assert switch.sessions_of(world.cfg, "default", kind="codex") == switch.sessions_of(world.cfg, kind="codex")
    assert switch.sessions_of(world.cfg, "elsewhere", kind="codex") == []
    assert switch.sessions_of(world.cfg, "elsewhere") == []                    # the same for Claude: positive control


def test_snaps_of_a_kind_asks_the_adapter_for_the_account_folder_and_claude_reads_its_file(world):
    world.stub.figures = {".codex_a": figure(90), ".codex_b": figure(10)}
    world.claude = {"claude-a1": figure(1), "claude-b1": figure(2)}
    now = NOW + 5
    got = switch.snaps_of(world.cfg, [("sa", "a"), ("sb", "b")], "codex", now, "default")
    assert got == {"a": figure(90), "b": figure(10)}
    assert world.stub.asked == [(".codex_a", now, "default"), (".codex_b", now, "default")]
    assert switch.snaps_of(world.cfg, [("sa", "claude-a1"), ("sb", "claude-b1")], "claude", now) == {
        "claude-a1": figure(1), "claude-b1": figure(2)}
    assert len(world.stub.asked) == 2                                          # Claude's read asked the adapter nothing


def test_snaps_of_a_kind_is_none_while_the_capability_is_off(world, write_config):
    world.stub.figures = {".codex_a": figure(90)}
    on = switch.snaps_of(world.cfg, [("sa", "a")], "codex", NOW)
    assert on == {"a": figure(90)}                                             # positive control
    world.stub.declared = frozenset({"run"})                                   # the adapter does not declare `usage`
    assert switch.snaps_of(world.cfg, [("sa", "a")], "codex", NOW) == {"a": None}
    world.stub.declared = frozenset({"run", "usage"})
    write_config(CONFIG.replace('providers = ["claude", "codex"]', 'providers = ["claude"]'))   # declared, but not listed
    assert switch.snaps_of(config.load(), [("sa", "a")], "codex", NOW) == {"a": None}


def test_a_profile_is_asked_once_even_when_its_first_read_has_no_figure(world):
    world.stub.figures = {}                                                    # no figure for the profile
    assert switch.snaps_of(world.cfg, [("sa", "a"), ("sa", "a")], "codex", NOW) == {"a": None}
    assert world.stub.asked == [(".codex_a", NOW, None)]
    world.stub.asked.clear()
    world.stub.figures = {".codex_a": figure(90)}                              # the control: a figure is asked once too
    assert switch.snaps_of(world.cfg, [("sa", "a"), ("sa", "a")], "codex", NOW) == {"a": figure(90)}
    assert world.stub.asked == [(".codex_a", NOW, None)]


# --- one provider's figures trigger and rank --------------------------------------------------------------------------

def test_a_provider_figure_triggers_and_ranks_that_providers_candidates(world):
    world.stub.figures = {".codex_a": figure(95), ".codex_b": figure(20), ".codex_c": figure(60)}
    world.claude = {"claude-a1": figure(10), "claude-b1": figure(99), "claude-c1": figure(1)}       # the Claude figures are ignored
    world.running = {"sa": True}
    d = switch.evaluate(world.cfg, NOW, {}, "default", kind="codex")
    assert d["trigger"] == {"session": "sa", "profile": "a", "pct": 95, "age": 60}
    assert d["target"] == "sb" and d["via"] == "algorithm"
    rows = by_session(d)
    assert (rows["sb"]["estimate"], rows["sc"]["estimate"]) == (20, 60) and set(rows) == {"sb", "sc", "se"}
    # the control: the same sessions judged as Claude's say nothing of the kind
    c = switch.evaluate(world.cfg, NOW, {}, "default", kind="claude")
    assert c["trigger"] is None and by_session(c)["sb"]["estimate"] == 99


# --- a guess is never ranked (Review Focus 5) --------------------------------------------------------------------------

def test_a_candidate_without_a_figure_is_dropped_not_guessed(world):
    world.running = {"sa": True}
    world.stub.figures = {".codex_a": figure(95), ".codex_c": figure(60)}                      # sb has none, se has none
    d = switch.evaluate(world.cfg, NOW, {}, "default", kind="codex")
    rows = by_session(d)
    assert rows["sb"]["dropped"] == "no figure from codex" and rows["se"]["dropped"] == "no figure from codex"
    assert d["target"] == "sc" and d["probe"] == []                                         # the one with a figure, not a guess
    # a stale figure is no figure either
    world.stub.figures = {".codex_a": figure(95), ".codex_b": figure(20, age=30 * DAY), ".codex_c": figure(60)}
    d = switch.evaluate(world.cfg, NOW, {}, "default", kind="codex")
    assert by_session(d)["sb"]["state"] == "stale" and by_session(d)["sb"]["dropped"] == "no figure from codex"
    assert d["target"] == "sc"
    # positive control: with a fresh figure it ranks (and wins on headroom)
    world.stub.figures = {".codex_a": figure(95), ".codex_b": figure(20), ".codex_c": figure(60)}
    d = switch.evaluate(world.cfg, NOW, {}, "default", kind="codex")
    assert by_session(d)["sb"]["dropped"] is None and d["target"] == "sb"


def test_with_no_figure_anywhere_the_decision_is_no_candidate_and_asks_for_no_probe(world):
    world.running = {"sa": True}
    world.stub.figures = {".codex_a": figure(95)}
    d = switch.evaluate(world.cfg, NOW, {}, "default", kind="codex")
    assert d["trigger"]["session"] == "sa" and d["target"] is None and d["next"] is None
    assert d["blocked_code"] == "no_candidate" and d["probe"] == []


def test_no_probe_is_asked_for_a_non_probing_target(world, monkeypatch):
    probed = []
    monkeypatch.setattr(usage, "probe", lambda *a, **k: probed.append(a) or None)
    world.running = {"sa": True}
    world.stub.figures = {".codex_a": figure(95), ".codex_b": figure(30, age=30 * DAY)}
    d = switch.evaluate(world.cfg, NOW, {}, "default", kind="codex")
    assert d["probe"] == [] and d["target"] != "sb" and probed == []
    # the control: a Claude target without a fresh figure is the one probed, as before
    world.claude = {"claude-a1": figure(95), "claude-b1": None, "claude-c1": figure(97)}
    world.running = {"sa": True}
    c = switch.evaluate(world.cfg, NOW, {}, "default", kind="claude")
    assert c["target"] == "sb" and c["probe"] == ["sb"]
    # and a probing adapter of another kind keeps that behaviour (the filter follows `can_probe`, not the name)
    world.stub.can_probe = True
    again = switch.evaluate(world.cfg, NOW, {}, "default", kind="codex")
    assert again["target"] == "sb" and again["probe"] == ["sb"]


# --- the pool wall comes first -------------------------------------------------------------------------------------------

def test_the_pool_wall_runs_before_the_provider_filter(world):
    sessions = [("sa", "a"), ("sb", "b"), ("sc", "c")]
    snaps = {"a": figure(95), "b": figure(20), "c": None}
    pools = {"sa": "work", "sb": "lab", "sc": "work"}
    d = switch.decide(world.cfg.switch, sessions, snaps, {"sa": True}, {}, NOW, pools=pools, kind="codex")
    rows = by_session(d)
    assert rows["sb"]["dropped"] == "pool: work -> lab"                        # a figure, another pool: the pool is the reason
    assert rows["sc"]["dropped"] == "no figure from codex"                     # same pool, no figure: the provider filter
    unresolved = switch.decide(world.cfg.switch, sessions, {**snaps, "c": None}, {"sa": True}, {}, NOW,
                               pools={"sa": "work", "sb": "work"}, kind="codex")
    assert by_session(unresolved)["sc"]["dropped"] == "pool: work -> (none)"   # an unresolved pool: still the wall's reason
    same_pool = switch.decide(world.cfg.switch, sessions, snaps, {"sa": True}, {}, NOW,
                              pools={"sa": "work", "sb": "work", "sc": "work"}, kind="codex")
    assert same_pool["target"] == "sb"                                         # positive control: without the wall it ranks


# --- one session, two providers -----------------------------------------------------------------------------------------

def test_a_session_with_both_providers_is_judged_per_provider(world):
    world.running = {"sa": True}
    world.claude = {"claude-a1": figure(95), "claude-b1": figure(40), "claude-c1": figure(50)}
    world.stub.figures = {".codex_a": figure(10), ".codex_b": figure(40), ".codex_c": figure(50)}
    as_claude = switch.evaluate(world.cfg, NOW, {}, "default", kind="claude")
    as_codex = switch.evaluate(world.cfg, NOW, {}, "default", kind="codex")
    assert as_claude["trigger"]["session"] == "sa" and as_claude["target"] == "sb"
    assert as_codex["trigger"] is None and as_codex["target"] is None
    # the control: swap the figures and the verdicts swap
    world.claude = {"claude-a1": figure(10), "claude-b1": figure(40), "claude-c1": figure(50)}
    world.stub.figures = {".codex_a": figure(95), ".codex_b": figure(40), ".codex_c": figure(50)}
    assert switch.evaluate(world.cfg, NOW, {}, "default", kind="claude")["trigger"] is None
    assert switch.evaluate(world.cfg, NOW, {}, "default", kind="codex")["trigger"]["session"] == "sa"


# --- Claude is what 0.65.0 gave ------------------------------------------------------------------------------------------

def test_the_claude_decision_is_what_0_65_0_gave(utc, world):
    cases = {"limit": ({"claude_work": claude_snap(99), "claude_spare": claude_snap(40)}, {"s1": True}),
             "quiet": ({"claude_work": claude_snap(50), "claude_spare": claude_snap(40)}, {"s1": True}),
             "occupied": ({"claude_work": claude_snap(99), "claude_spare": claude_snap(40)}, {"s1": True, "s2": True}),
             "no-figure": ({"claude_work": claude_snap(99), "claude_spare": None}, {"s1": True})}
    got = {name: decision(*args) for name, args in cases.items()}
    assert got == GOLDENS["switch:decide"]                                     # decide and describe, with the stub registered
    assert got["limit"]["decision"]["target"] == "s2" and got["no-figure"]["decision"]["probe"] == ["s2"]


# --- the daemon step is unchanged ----------------------------------------------------------------------------------------

DAEMON_CONFIG = '''
[switch]
enabled = true
mode = "act"
{compact}
[[session]]
name = "sa"
env = {{ CLAUDE_CONFIG_DIR = "~/.claude-a1", CODEX_HOME = "~/.codex_a" }}
projects = []
[[session]]
name = "sb"
env = {{ CLAUDE_CONFIG_DIR = "~/.claude-b1", CODEX_HOME = "~/.codex_b" }}
projects = []
[[session]]
name = "sc"
env = {{ CLAUDE_CONFIG_DIR = "~/.claude-c1", CODEX_HOME = "~/.codex_c" }}
projects = []
'''


def test_the_daemon_tick_is_unchanged_by_a_listed_provider(home, write_config, monkeypatch):
    stub = Stub({".codex_a": figure(10), ".codex_b": figure(99), ".codex_c": figure(99)})   # a figure that would flip the target
    monkeypatch.setitem(providers._ADAPTERS, "codex", stub)
    claude = {"claude-a1": figure(99), "claude-b1": None, "claude-c1": figure(97)}   # b unknown, c over target_max
    monkeypatch.setattr(switch.usage, "read", lambda prof: claude.get(prof))
    monkeypatch.setattr(switch.usage, "probe", lambda cdir, **kw: None)
    monkeypatch.setattr(switch, "running_sessions", lambda cfg: {"sa": True})
    monkeypatch.setattr(switch, "handoff_running", lambda: False)
    started, alarms = [], []
    monkeypatch.setattr(switch, "start_handoff", lambda cfg, src, dst: started.append((src, dst)) or True)
    monkeypatch.setattr(compact, "alarm", lambda s, text: alarms.append((s, text)))
    monkeypatch.setattr(switch.time, "time", lambda: NOW)

    def run(extra):
        for p in (compact.log_path(), switch.state_path()):
            p.unlink(missing_ok=True)
        started.clear()
        alarms.clear()
        write_config(DAEMON_CONFIG.format(compact=extra))
        d = switch.tick(config.load(), NOW)
        log = [json.loads(x) for x in compact.log_path().read_text().splitlines()] if compact.log_path().exists() else []
        state = json.loads(switch.state_path().read_text())
        return {"d": d, "started": list(started), "alarms": list(alarms), "state": state,
                "log": [(e["action"], e["session"], e["kind"], e["reason"]) for e in log]}

    plain = run("")
    listed = run('[compact]\nproviders = ["claude", "codex"]')
    assert listed == plain and stub.asked == []                                # the stub was never asked: tick has no provider pass
    assert plain["d"]["trigger"]["session"] == "sa" and plain["d"]["probe"] == ["sb"]       # positive control: it did decide
    claude["claude-b1"] = figure(30)
    again = run('[compact]\nproviders = ["claude", "codex"]')
    assert again["started"] == [("sa", "sb")] and ("switch_started", "sa", "switch") == again["log"][-1][:3]
