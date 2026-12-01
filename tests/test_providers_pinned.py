# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT
# ruff: noqa: F811  (fixtures are imported, then named as arguments)

"""Pinned agents (v0.65.0): an agent whose adapter has no state-file move (every non-Claude kind) is a `left` row of
the handoff plan, not a refusal of the whole handoff: the Claude agents move and the pinned one stops with its
session. `hk migrate` is untouched (tests/test_migrate_golden.py)."""

import json

import pytest
from test_handoff import env  # noqa: F401
from test_providers_golden import CONFIG, NOW, handoff_world, load, plan_of, site  # noqa: F401
from test_switch import reasons as _reasons
from test_switch import started  # noqa: F401

from herdr_kit import activate, cli, compact, config, doctor, handoff, providers, switch

REASON = "pinned: codex has no state-file move"


# --- handoff.plan -----------------------------------------------------------------------------------------------------

def test_a_codex_agent_is_left_pinned_and_the_claude_agents_move(site, monkeypatch):
    p = plan_of(site, monkeypatch, True)
    assert [m["agent"] for m in p["move"]] == ["dev"] and p["refusals"] == [] and p["refused"] == {}
    assert p["left"] == [{"agent": "cx", "pane": "w2:p1", "status": "idle", "pinned": REASON}]
    assert p["pinned"] == {"cx": [REASON]}


def test_a_session_with_only_pinned_agents_refuses_with_no_agent_to_move(site, monkeypatch):
    cfg = handoff_world(site, monkeypatch, True)
    state = json.loads((site.home / "herdr-state.json").read_text())
    state["sessions"]["s1"]["agents"] = [a for a in state["sessions"]["s1"]["agents"] if a["name"] == "cx"]
    site.herdr(state)
    p = handoff.plan(cfg, cfg.session("s1"), cfg.session("s2"), now=NOW, here=(None, None))
    assert p["move"] == [] and p["pinned"] == {"cx": [REASON]}
    assert p["refusals"] == ["no agent to move from s1"]


def test_show_prints_the_pinned_line_and_the_old_left_line_is_unchanged(site, monkeypatch, capsys):
    cfg = handoff_world(site, monkeypatch, True)
    handoff.show(handoff.plan(cfg, cfg.session("s1"), cfg.session("s2"), now=NOW, here=(None, None)),
                 cfg.session("s1"), cfg.session("s2"))
    out = capsys.readouterr().out
    assert f"  stop  cx                     {REASON} (stops with s1)" in out
    handoff.show(handoff.plan(cfg, cfg.session("s1"), cfg.session("s2"), ["dev"], now=NOW, here=(None, None)),
                 cfg.session("s1"), cfg.session("s2"))
    out = capsys.readouterr().out                    # a plain left row (an agent excluded with --agents), as in 0.64.0
    assert "  stop  cx                     not moved (--agents), stops with s1" in out and "no state-file move" not in out


def test_a_claude_agent_without_a_config_dir_is_still_a_refusal(site, monkeypatch):
    cfg = handoff_world(site, monkeypatch, False)
    monkeypatch.setattr(activate, "rows", lambda cfg_, now=None, only=None: [
        {"session": "s1", "agent": "dev", "pane": "w1:p1", "sid": "sid-dev", "cdir": "", "status": "idle"}])
    p = handoff.plan(cfg, cfg.session("s1"), cfg.session("s2"), now=NOW, here=(None, None))
    assert p["refused"] == {"dev": ["a claude agent: hk handoff moves Claude agents"]} and "pinned" not in p
    assert p["left"] == []                           # the control of the pinned tests: a refusal, not a pinned row


# --- the run -----------------------------------------------------------------------------------------------------------

def test_hk_handoff_moves_the_rest_and_the_pinned_agent_stops_with_the_session(env, capsys):
    env.fake.add("s1", agents=[("bok", "idle")])
    env.fake.agent("s1", "bok")["agent"] = "codex"
    p = env.plan()
    assert p["refusals"] == [] and [a["agent"] for a in p["move"]] == ["api", "web"]
    assert handoff.run(config.load(), {**p, "wait_minutes": 1}) is True
    assert env.fake.stops() == ["s1"]                                           # bok goes down with s1
    assert sorted(env.fake.started("s2")) == ["api", "web"]                     # only the Claude agents start in s2
    assert all(a != "bok" for _, a, _ in env.fake.prompts())                    # bok is never prompted
    down = [json.loads(x) for x in compact.log_path().read_text().splitlines() if "handoff_down" in x]
    assert down[0]["reason"] == "s1 stopped (stopped with it, pinned: bok) (herdr-kit 0.0.0 abc)"
    assert "s1 stopped (stopped with it, pinned: bok)" in capsys.readouterr().out
    assert not any(a == "handoff_stopped" for a in env.actions())


def test_a_handoff_of_claude_agents_only_logs_the_down_line_of_0_64_0(env):
    p = env.plan()
    assert "pinned" not in p
    assert handoff.run(config.load(), {**p, "wait_minutes": 1}) is True
    down = [json.loads(x) for x in compact.log_path().read_text().splitlines() if "handoff_down" in x]
    assert down[0]["reason"] == "s1 stopped (herdr-kit 0.0.0 abc)"                                    # the control: no pinned note without a pinned agent


# --- switch.start_handoff ----------------------------------------------------------------------------------------------

def test_switch_moves_the_rest_and_alarms_for_a_pinned_idle_agent(started):
    started.plan = {"move": [{"agent": "api"}], "refusals": [], "pinned": {"bok": [REASON]}}
    assert switch.start_handoff(config.load(), "c", "d") is True
    assert started.calls == [{"api"}] and started.kept == [True] and started.vias == ["switch"]
    (_, why), = [r for r in _reasons() if r[0] == "switch_partial"]
    assert "c/bok: " + REASON in why and "moving api" in why
    assert started.alarms and "without bok, which stops with c" in started.alarms[0]


@pytest.mark.parametrize("cond", ["status working", "hold c/w1:p2 (deploy)", "background work: subagent a1"])
def test_switch_refuses_when_a_pinned_agent_is_working_or_held(started, cond):
    started.plan = {"move": [{"agent": "api"}], "refusals": [], "pinned": {"bok": [REASON]}, "conditions": {"bok": [cond]}}
    assert switch.start_handoff(config.load(), "c", "d") is False
    assert started.calls == [] and started.alarms == []
    assert any(a == "switch_refused" and f"c/bok: {cond}" in r for a, r in _reasons())
    started.plan = {"move": [{"agent": "api"}], "refusals": [], "pinned": {"bok": [REASON]}, "conditions": {}}
    assert switch.start_handoff(config.load(), "c", "d") is True                # the positive control: idle, it moves
    assert started.calls == [{"api"}]


def test_switch_with_only_pinned_agents_moves_nothing(started):
    started.plan = {"move": [], "refusals": ["no agent to move from c"], "pinned": {"bok": [REASON]}}
    assert switch.start_handoff(config.load(), "c", "d") is False
    assert started.calls == [] and started.alarms == []


# --- doctor.pool_candidate_gaps ---------------------------------------------------------------------------------------

def test_candidate_gaps_say_pinned(site):
    cfg = load(site, top='[[profile]]\nname = "one"\nenv = { CLAUDE_CONFIG_DIR = "~/.claude-one" }\n'
                         '[[profile]]\nname = "two"\nenv = { CLAUDE_CONFIG_DIR = "~/.claude-two" }\n')
    gaps = {(g[2], g[3]) for g in doctor.pool_candidate_gaps(cfg)}
    assert ("cx", "runs codex: pinned (stops with its session)") in gaps
    assert ("web", "not allowed in s2 (its sessions list)") in gaps              # the control: a project gap is still a gap
    assert not any("moves Claude agents" in why for _, why in gaps)


# --- the marks of hk status and hk map ---------------------------------------------------------------------------------

def world(site, monkeypatch, codex_home):
    """The golden config, with CODEX_HOME in the env of s1 when `codex_home`; s1 runs a Claude and a Codex agent."""
    site.folders("api", "web", "cx", ".claude-one", ".claude-two")
    text = CONFIG.format(home=site.home, top="", api="", web="", cx="")
    if codex_home:
        text = text.replace(f'CLAUDE_CONFIG_DIR = "{site.home}/.claude-one"',
                            f'CLAUDE_CONFIG_DIR = "{site.home}/.claude-one", CODEX_HOME = "{site.home}/.codex_one"')
    site.write_config(text)
    monkeypatch.chdir(site.home)
    site.herdr({"sessions": {"s1": {
        "running": True, "workspaces": [{"id": "w1", "label": "api", "tabs": [], "panes": []},
                                        {"id": "w2", "label": "cx", "tabs": [], "panes": []}],
        "agents": [{"agent": "claude", "name": "dev", "pane_id": "w1:p1", "agent_status": "idle", "workspace_id": "w1"},
                   {"agent": "codex", "name": "cx", "pane_id": "w2:p1", "agent_status": "idle", "workspace_id": "w2"}]},
        "s2": {"running": False, "workspaces": [], "agents": []}}})


def views(site, capsys):
    out = {}
    for cmd in (["status", "-v"], ["map", "--section", "projects"], ["map", "--section", "projects", "--json"]):
        cli.main(cmd)
        out[" ".join(cmd)] = capsys.readouterr().out
    return out


def test_marks_appear_only_when_a_non_claude_provider_is_configured(site, monkeypatch, capsys):
    world(site, monkeypatch, True)
    assert providers.configured(config.load())
    got = views(site, capsys)
    status = got["status -v"].splitlines()
    assert any("cx" in line and line.endswith("[pinned: tier 1]") for line in status)
    assert not any("dev" in line and "pinned" in line for line in status)       # a Claude agent is never marked
    text = got["map --section projects"].splitlines()
    assert any(line.startswith("- cx (") and line.endswith("[pinned: tier 1]") for line in text)
    assert not any(line.startswith("- api (") and "pinned" in line for line in text)
    rows = {r["name"]: r for r in json.loads(got["map --section projects --json"])["projects"]}
    assert rows["cx"]["pinned"] == "tier 1" and "pinned" not in rows["api"]

    world(site, monkeypatch, False)                                             # the control: the same views, no provider
    assert not providers.configured(config.load())
    got = views(site, capsys)
    assert "pinned" not in "".join(got.values())


def test_pin_mark_is_none_for_claude_none_and_a_kind_that_moves(site, monkeypatch):
    world(site, monkeypatch, True)
    cfg = config.load()
    assert providers.pin_mark(cfg, "codex") == "[pinned: tier 1]"
    assert providers.pin_mark(cfg, "claude") is None and providers.pin_mark(cfg, "none") is None
    assert providers.pin_mark(cfg, None) is None


def test_pin_mark_needs_both_no_move_and_tier_1(site, monkeypatch):
    from test_providers_seam import put
    world(site, monkeypatch, True)
    cfg = config.load()
    put(monkeypatch, "zz", declared=frozenset({"run", "statefile"}))             # tier 2 and no handoff move
    assert providers.pinned_reason("zz") and providers.tier_of("zz") == 2 and providers.pin_mark(cfg, "zz") is None
    put(monkeypatch, "zz", moves_by_handoff=True, declared=frozenset({"run"}))   # tier 1, but a handoff moves it
    assert providers.pinned_reason("zz") is None and providers.pin_mark(cfg, "zz") is None
    put(monkeypatch, "zz", declared=frozenset({"run"}))                          # the control: both hold
    assert providers.pin_mark(cfg, "zz") == "[pinned: tier 1]"


# --- a destination whose profile takes no Claude (final review F1) -------------------------------------------------------

NO_CLAUDE = '''
[[profile]]
name = "cxonly"
providers = ["codex"]
env = {{ CODEX_HOME = "{home}/.codex_x" }}
[[session]]
name = "s1"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude-one" }}
projects = ["*"]
[[session]]
name = "s2"
profile = "cxonly"
projects = ["*"]
[[project]]
name = "api"
path = "{home}/api"
agents = ["Dev"]
'''
WHY = "profile cxonly lists providers [codex]; add \"claude\" to its providers in [[profile]] cxonly"


def no_claude_world(site, monkeypatch, dst_profile):
    site.folders("api", ".claude-one", ".claude-two")
    text = NO_CLAUDE.format(home=site.home)
    if not dst_profile:
        text = text.replace('profile = "cxonly"', f'env = {{ CLAUDE_CONFIG_DIR = "{site.home}/.claude-two" }}')
    site.write_config(text)
    cfg = config.load()
    agent = {"name": "dev", "agent": "claude", "pane_id": "w1:p1", "workspace_id": "w1", "agent_status": "idle",
             "agent_session": {"value": "sid-dev"}, "cwd": f"{site.home}/api"}
    site.herdr({"sessions": {"s1": {"running": True, "workspaces": [], "agents": [agent]},
                             "s2": {"running": False, "workspaces": [], "agents": []}}})
    monkeypatch.setattr(handoff, "claude_procs", lambda sname, cdir: [])
    monkeypatch.setattr(switch, "handoff_running", lambda *a, **k: False)
    return cfg


def test_a_handoff_into_a_session_whose_profile_takes_no_claude_is_refused_in_the_plan(site, monkeypatch):
    ok = no_claude_world(site, monkeypatch, False)       # positive control: the same world with a Claude destination
    p = handoff.plan(ok, ok.session("s1"), ok.session("s2"), now=NOW, here=(None, None))
    assert p["refusals"] == [] and [m["agent"] for m in p["move"]] == ["dev"]
    cfg = no_claude_world(site, monkeypatch, True)
    p = handoff.plan(cfg, cfg.session("s1"), cfg.session("s2"), now=NOW, here=(None, None))
    assert p["refusals"] == [f"s1/dev: {WHY}"] and p["refused"] == {"dev": [WHY]}


# --- a manual handoff does not cut a pinned agent that works; an unknown kind is a refusal ---------------

def with_codex(env, status="idle"):
    env.fake.add("s1", agents=[("bok", status)])
    env.fake.agent("s1", "bok")["agent"] = "codex"


def manual(env, **kw):
    cfg = config.load()
    return handoff.handoff(cfg, cfg.session("s1"), cfg.session("s2"), **kw)


@pytest.mark.parametrize("status", ["working", "blocked"])
def test_a_manual_handoff_refuses_while_a_pinned_agent_works(env, capsys, status):
    with_codex(env, status)
    assert manual(env) is False
    assert "s1/bok: status %s: only an idle agent (it stays and would stop with s1)" % status in capsys.readouterr().out
    assert env.fake.stops() == [] and env.fake.started("s2") == []


def test_a_manual_handoff_with_an_idle_pinned_agent_goes_ahead_and_keeps_its_stop_row(env, capsys):
    with_codex(env)
    assert manual(env, dry_run=True) is True                                 # the control of the test above
    assert "  stop  bok" in capsys.readouterr().out


def test_a_manual_handoff_refuses_while_a_pinned_agent_is_held(env, capsys):
    with_codex(env)
    from herdr_kit import restart
    restart.set_hold("s1/%s" % env.fake.agent("s1", "bok")["pane_id"], 30, "hq")
    assert manual(env) is False
    assert "s1/bok: hold" in capsys.readouterr().out and env.fake.stops() == []


def test_the_plan_of_a_manual_handoff_carries_the_pinned_names_for_the_recheck(env, monkeypatch):
    with_codex(env)
    sent = []
    monkeypatch.setattr(handoff.subprocess, "Popen", lambda args, **kw: sent.append(args))
    assert manual(env) is True
    p = json.loads(open(sent[0][-1]).read())
    assert p["keep_idle"] == ["bok"] and p["pinned"] == {"bok": [REASON]}


def test_recheck_after_a_plan_sees_what_the_plan_saw(env, monkeypatch):
    env.fake.add("s1", agents=[("sandbox", "idle")])
    env.fake.agent("s1", "sandbox")["agent"] = "codex"
    plans = []
    monkeypatch.setattr(handoff, "show", lambda p, src, dst: plans.append(p))
    assert manual(env, dry_run=True) is True
    p = plans[0]
    assert p["keep_idle"] == handoff.pinned_names(p) == ["sandbox"]           # the plan's own names, not written by hand
    p["wait_minutes"] = 1
    env.fake.agent("s1", "sandbox").update(agent_status="working")
    assert handoff.run(config.load(), p) is False and env.fake.stops() == []


def test_a_claude_only_manual_handoff_has_no_keep_idle_key(env, monkeypatch):
    sent = []
    monkeypatch.setattr(handoff.subprocess, "Popen", lambda args, **kw: sent.append(args))
    assert manual(env) is True
    assert "keep_idle" not in json.loads(open(sent[0][-1]).read())


def real_rows(monkeypatch):
    """`activate.rows` as it is in life: Claude agents only (the fixture's stand-in gives a folder to every agent)."""
    from herdr_kit import activate
    was = activate.rows
    monkeypatch.setattr(activate, "rows", lambda cfg, now=None: [r for r in was(cfg, now) if r["agent"] in ("api", "web")])


def test_an_agent_of_unknown_kind_refuses_the_handoff_as_in_0_64_0(env, monkeypatch):
    real_rows(monkeypatch)
    env.fake.add("s1", agents=[("bok", "idle")])
    env.fake.agent("s1", "bok")["agent"] = ""                                 # Herdr names no kind
    p = env.plan()
    assert p["refused"]["bok"][0] == "a ? agent: hk handoff moves Claude agents" and "pinned" not in p
    assert "s1/bok: a ? agent: hk handoff moves Claude agents" in p["refusals"]
    assert [a["agent"] for a in p["left"]] == [] and manual(env) is False and env.fake.stops() == []
    env.fake.agent("s1", "bok")["agent"] = "codex"                            # the control: a known kind is pinned
    p = env.plan()
    assert p["pinned"] == {"bok": [REASON]} and p["refusals"] == []


def test_a_claude_agent_with_a_folder_and_no_kind_is_not_pinned(env):
    env.fake.agent("s1", "api")["agent"] = ""                                 # a transient gap in what Herdr reports
    p = env.plan()
    assert [a["agent"] for a in p["move"]] == ["api", "web"] and "pinned" not in p and p["refusals"] == []


# --- the starting line of a server never prints an env value; the shape of `pinned` ---------------------------

def test_the_starting_server_line_names_env_keys_and_never_a_value(home, monkeypatch, capsys):
    from herdr_kit import reconcile
    sess = config.Session("sx", env={"MY_KEY": "value-never-printed", "OTHER": "second-never-printed"})
    monkeypatch.setattr(reconcile.herdr, "sessions", lambda: {})
    monkeypatch.setattr(reconcile.subprocess, "Popen", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("started")))
    with pytest.raises(RuntimeError, match="started"):
        reconcile.ensure_server(sess)
    out = capsys.readouterr().out
    assert "[sx] starting server (MY_KEY, OTHER)" in out and "never-printed" not in out
    with pytest.raises(RuntimeError):                                  # the control: a session with no env
        reconcile.ensure_server(config.Session("sy"))
    assert capsys.readouterr().out.strip() == "[sy] starting server"


def test_pinned_names_read_both_shapes_of_a_plan():
    assert handoff.pinned_names({"pinned": {"b": ["x"], "a": ["y"]}}) == ["a", "b"]            # a handoff plan
    assert handoff.pinned_names({"pinned": [{"agent": "b", "pane": "p", "reason": "r"}, {"agent": "a"}]}) == ["a", "b"]
    assert handoff.pinned_names({"pinned": []}) == [] and handoff.pinned_names({}) == []


def test_a_plan_with_the_list_shape_does_not_break_the_down_line(env, monkeypatch):
    """The migration plan's shape (a list of rows) reaches the same `down` line only through `handoff.switch`; it must
    read as a list too."""
    p = env.plan()
    p["pinned"] = [{"agent": "bok", "pane": "w9:p1", "reason": REASON}]
    assert handoff.run(config.load(), {**p, "wait_minutes": 1}) is True
    assert "stopped with it, pinned: bok" in compact.log_path().read_text()


# --- hk switch on the real plan (characterization) -----------------------------------------------------------

def switch_world(site, monkeypatch, with_codex, idle=True):
    cfg = handoff_world(site, monkeypatch, with_codex)
    calls = []
    monkeypatch.setattr(handoff, "handoff", lambda cfg_, s, d, agents=None, keep_idle=False, via=None:
                        calls.append((agents, keep_idle, via)) or True)
    monkeypatch.setattr(switch.compact, "alarm", lambda s, text: None)
    if not idle:
        state = json.loads((site.home / "herdr-state.json").read_text())
        for a in state["sessions"]["s1"]["agents"]:
            if a["name"] == "cx":
                a["agent_status"] = "working"
        site.herdr(state)
    return cfg, calls


def test_hk_switch_with_a_pinned_agent_moves_the_rest_and_does_not_refuse(site, monkeypatch):
    cfg, calls = switch_world(site, monkeypatch, True)
    assert switch.start_handoff(cfg, "s1", "s2") is True
    assert calls == [({"dev"}, True, "switch")]                         # only the Claude agent moves; the stay is rechecked
    (_, why), = [r for r in _reasons() if r[0] == "switch_partial"]
    assert "s1/cx: " + REASON in why and "moving dev" in why


def test_hk_switch_with_a_busy_pinned_agent_refuses_and_moves_nothing(site, monkeypatch):
    cfg, calls = switch_world(site, monkeypatch, True, idle=False)
    assert switch.start_handoff(cfg, "s1", "s2") is False and calls == []
    assert any(a == "switch_refused" and "s1/cx: status working" in r for a, r in _reasons())


def test_hk_switch_of_a_claude_only_session_moves_everything_as_before(site, monkeypatch):
    cfg, calls = switch_world(site, monkeypatch, False)                 # the control of both tests above
    assert switch.start_handoff(cfg, "s1", "s2") is True
    assert calls == [(None, False, "switch")] and not [r for r in _reasons() if r[0] == "switch_partial"]


def test_the_switch_candidates_skip_a_session_whose_profile_takes_no_claude(site):
    site.folders("api", ".claude-one", ".claude-two")
    site.write_config(f'''
[[profile]]
name = "cxonly"
providers = ["codex"]
env = {{ CODEX_HOME = "{site.home}/.codex_x" }}
[[session]]
name = "s1"
env = {{ CLAUDE_CONFIG_DIR = "{site.home}/.claude-one" }}
[[session]]
name = "s2"
profile = "cxonly"
[[session]]
name = "s3"
env = {{ CLAUDE_CONFIG_DIR = "{site.home}/.claude-two" }}
''')
    cfg = config.load()
    assert [s for s, _ in switch.sessions_of(cfg)] == ["s1", "s3"]        # s2 has no Claude figure to rank
