# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT
# ruff: noqa: F811  (fixtures are imported, then named as arguments)

"""The seam (v0.65.0): the kind tests of the modules ask an adapter for a capability instead of comparing a name.

A stub adapter of the kind `zz` is put behind `providers.get`; a site that asks the adapter treats `zz` like Claude
when the stub declares the capability, and a site that still compares the name does not. Without a capability the
sites do what 0.64.0 did (`tests/test_providers_golden.py`, which passes unchanged)."""

import json
import re
import socket
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from fakes.compact_env import T0, env  # noqa: F401
from test_providers_golden import NOW, Wire, handoff_world, load, site  # noqa: F401

from herdr_kit import activate, compact, config, doctor, handoff, herdr, hooks, providers, restart
from herdr_kit.providers import Adapter

ROOT = Path(__file__).resolve().parents[1]


class Stub(Adapter):
    """A kind that is not Claude, with whatever the test gives it."""

    kind = "zz"
    process = "zz"

    def __init__(self, **attrs):
        for k, v in attrs.items():
            setattr(self, k, v)

    def account(self, session):
        return getattr(self, "_account", "")


def put(monkeypatch, _for="zz", **attrs):
    """`providers.get(_for)` answers a stub with `attrs`; every other kind answers as before."""
    stub, real = Stub(**attrs), providers.get
    monkeypatch.setattr(providers, "get", lambda kind: stub if kind == _for else real(kind))
    return stub


def claude_as(monkeypatch, process):
    """`providers.get("claude")` answers an adapter whose process name is `process`."""
    stub, real = Stub(kind="claude", process=process, declared=providers.get("claude").declared), providers.get
    monkeypatch.setattr(providers, "get", lambda kind: stub if kind == "claude" else real(kind))


# --- handoff.plan -----------------------------------------------------------------------------------------------------

def zz_plan(site, monkeypatch):
    cfg = handoff_world(site, monkeypatch, False)
    monkeypatch.setattr(activate, "rows", lambda cfg_, now=None, only=None: [
        {"session": "s1", "agent": "zzagent", "pane": "w2:p1", "sid": "sid-zz", "cdir": f"{site.home}/.claude-one",
         "status": "idle"}])
    site.herdr({"sessions": {"s1": {"running": True, "workspaces": [], "agents": [
        {"name": "zzagent", "agent": "zz", "pane_id": "w2:p1", "workspace_id": "w2", "agent_status": "idle"}]},
        "s2": {"running": False, "workspaces": [], "agents": []}}})
    return handoff.plan(cfg, cfg.session("s1"), cfg.session("s2"), ["zzagent"], now=NOW, here=(None, None))


def test_handoff_plan_moves_an_agent_whose_adapter_moves_by_handoff(site, monkeypatch):
    put(monkeypatch, moves_by_handoff=True)
    p = zz_plan(site, monkeypatch)
    assert not any("moves Claude agents" in w for ws in p["refused"].values() for w in ws)
    assert [m["agent"] for m in p["move"]] == ["zzagent"] and "pinned" not in p


def test_handoff_plan_pins_an_agent_whose_adapter_does_not_move(site, monkeypatch):
    put(monkeypatch)                                              # the positive control of the test above
    p = zz_plan(site, monkeypatch)
    assert p["pinned"] == {"zzagent": ["pinned: zz has no state-file move"]} and p["refused"] == {} and p["move"] == []


# --- compact.tick -----------------------------------------------------------------------------------------------------

def walked(env, monkeypatch, **attrs):
    cfg = env.config()
    cfg.compact["providers"] = ["claude", "zz"]                    # 0.66.2: the walk also needs the kind listed (`providers.acts`)
    env.agent(status="idle", ctx=100_000)
    state = env.fake.state()
    state["sessions"]["s1"]["agents"].append({"name": "coder", "agent": "zz", "pane_id": "w1:p2", "workspace_id": "w1",
                                              "agent_status": "idle", "state_change_seq": 1, "focused": False,
                                              "agent_session": {"value": "sid-2"}})
    env.fake.set(state)
    put(monkeypatch, **attrs)
    return [r["agent"] for r in compact.tick(cfg, now=T0, attached=lambda s: False, send=False)]


def test_compact_walk_takes_an_agent_whose_adapter_declares_compact(env, monkeypatch):
    assert walked(env, monkeypatch, declared=frozenset({"run", "compact"})) == ["reviewer", "coder"]


def test_compact_walk_leaves_an_agent_whose_adapter_does_not_declare_it(env, monkeypatch):
    assert walked(env, monkeypatch, declared=frozenset({"run"})) == ["reviewer"]


# --- hooks.window_title -----------------------------------------------------------------------------------------------

def title_of(site, monkeypatch, capsys, kind):
    cfg = load(site, top=f'[defaults]\nagent = "{kind}"')
    (site.home / ".claude-one" / ".claude.json").write_text(json.dumps({"oauthAccount": {"emailAddress": "dev@example.test"}}))
    site.herdr({"sessions": {"s1": {"running": True, "workspaces": [{"id": "w1", "label": "api", "tabs": [], "panes": []}],
                                    "agents": []}}})
    Wire.sent = []
    monkeypatch.setattr(socket, "socket", Wire)
    monkeypatch.setenv("HERDR_SOCKET_PATH", f"{site.home}/sessions/s1/herdr.sock")
    monkeypatch.setenv("HERDR_PLUGIN_EVENT_JSON", json.dumps({"data": {"workspace_id": "w1"}}))
    assert cfg.agent == kind
    hooks.window_title()
    capsys.readouterr()
    return json.dumps(Wire.sent)


def test_the_pane_title_asks_the_adapter_for_the_account(site, monkeypatch, capsys):
    put(monkeypatch, "codex", _account="zz-account@example.test")        # the config accepts only a known kind
    assert "zz-account@example.test" in title_of(site, monkeypatch, capsys, "codex")


def test_the_pane_title_of_an_adapter_with_no_account_has_none(site, monkeypatch, capsys):
    put(monkeypatch, "codex")                                     # the positive control: the Claude title still names one
    assert "dev@example.test" not in title_of(site, monkeypatch, capsys, "codex")
    assert "dev@example.test" in title_of(site, monkeypatch, capsys, "claude")


# --- doctor.pool_candidate_gaps ---------------------------------------------------------------------------------------

PROFILES = ('[[profile]]\nname = "one"\nenv = { CLAUDE_CONFIG_DIR = "~/.claude-one" }\n'
            '[[profile]]\nname = "two"\nenv = { CLAUDE_CONFIG_DIR = "~/.claude-two" }\n')


def gaps_with(site):
    cfg = load(site, top=PROFILES)
    cfg.project("cx").agent = "zz"
    return [g[3] for g in doctor.pool_candidate_gaps(cfg) if g[2] == "cx"]


def test_candidate_gaps_ask_the_adapter(site, monkeypatch):
    put(monkeypatch, moves_by_handoff=True)
    assert not any("runs zz" in g for g in gaps_with(site))


def test_candidate_gaps_name_an_adapter_that_does_not_move(site, monkeypatch):
    put(monkeypatch)                                              # the positive control
    assert set(gaps_with(site)) == {"runs zz: pinned (stops with its session)"}


# --- restart.start ----------------------------------------------------------------------------------------------------

def started_kind(site, **r):
    site.herdr({"sessions": {"s1": {"running": True, "workspaces": [], "agents": []}}})
    restart.start({"agent": "dev", "pane": "w1:p1", "session": "s1", **r}, [])
    args = site.calls()[-1][1]
    return args[args.index("--kind") + 1]


def test_restart_start_uses_the_adapters_kind(site, monkeypatch):
    put(monkeypatch, kind="zz-by-adapter")
    assert started_kind(site, kind="zz") == "zz-by-adapter"


def test_restart_start_of_a_row_with_no_kind_says_claude(site):
    assert started_kind(site) == "claude"                         # the positive control


# --- the process name -------------------------------------------------------------------------------------------------

def ps_line(proc):
    return f"  123 /usr/bin/{proc} -n Dev /sessions/s1/herdr.sock CLAUDE_CONFIG_DIR=/cdir HERDR_PANE_ID=w1:p1"


def run_ps(monkeypatch, proc):
    out = "  PID COMMAND\n" + ps_line(proc) + "\n"
    monkeypatch.setattr(handoff.subprocess, "run",
                        lambda *a, **k: subprocess.CompletedProcess(a, 0, out, ""))


def test_process_name_comes_from_the_adapter(monkeypatch):
    run_ps(monkeypatch, "zzproc")
    assert handoff.claude_procs("s1", "/cdir") == []              # the name of Claude's process is `claude`
    claude_as(monkeypatch, "zzproc")
    assert handoff.claude_procs("s1", "/cdir") == [(123, "w1:p1")]


def test_process_name_of_the_pane_comes_from_the_adapter(monkeypatch):
    monkeypatch.setattr(restart, "processes", lambda s, p, check=False: [
        {"argv0": "zzproc", "argv": ["zzproc", "-n", "Dev"]}, {"argv0": "x", "argv": ["/bin/claude"]}])
    assert restart.claude_process("s1", "w1:p1")["argv"] == ["/bin/claude"]
    claude_as(monkeypatch, "zzproc")
    assert restart.claude_process("s1", "w1:p1")["argv"] == ["zzproc", "-n", "Dev"]


@pytest.fixture
def renv(home, write_config, fake_herdr, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    cdir = home / ".claude-x"
    (cdir / "projects" / "-p").mkdir(parents=True)
    write_config(f'[[session]]\nname = "s1"\nenv = {{ CLAUDE_CONFIG_DIR = "{cdir}" }}\n')
    row = {"session": "s1", "agent": "release-bot", "pane": "w1:p1", "sid": "sid1", "cdir": str(cdir), "status": "idle",
           "age_days": 8.0, "stale": []}
    return SimpleNamespace(cfg=config.load(), row=row)


def refusals_of(env, monkeypatch, capsys, argv0):
    monkeypatch.setattr(activate, "rows", lambda cfg, now=None, only=None: [env.row])
    monkeypatch.setattr(restart, "refusals", lambda *a, **k: [])
    monkeypatch.setattr(restart, "claude_process", lambda s, p, check=False: {
        "argv": [f"/bin/{argv0}", "-n", "Release-Bot"], "argv0": argv0, "cwd": "/p"})
    restart.restart(env.cfg, "release-bot", dry_run=True)
    return capsys.readouterr().out


def test_restart_checks_the_process_name_of_the_adapter(renv, monkeypatch, capsys):
    assert "started as" in refusals_of(renv, monkeypatch, capsys, "zzproc")        # the name is not Claude's
    claude_as(monkeypatch, "zzproc")
    assert "started as" not in refusals_of(renv, monkeypatch, capsys, "zzproc")


def test_the_start_of_a_pane_process_is_looked_for_by_the_adapters_name(monkeypatch):
    monkeypatch.setattr(herdr, "result", lambda *a, **k: {"process_info": {"foreground_processes": [
        {"pid": 77, "argv0": "zzproc", "argv": ["zzproc"]}]}})
    asked = []
    monkeypatch.setattr(activate.subprocess, "run", lambda args, *a, **k: asked.append(args) or subprocess.CompletedProcess(
        args, 0, "Mon Jan  5 10:00:00 2026\n", ""))
    assert activate.process_start("s1", "w1:p1") is None and asked == []          # not claude: no pid
    claude_as(monkeypatch, "zzproc")
    assert activate.process_start("s1", "w1:p1") is not None and asked[0][-1] == "77"


# --- the guard --------------------------------------------------------------------------------------------------------

# Claude by design, or a check of a name that is not a kind test of the seam (the file, how many tests):
#   activate.py   the plugin activation of Claude agents
#   modelguard.py the model guard (Claude's model names)
#   rollout.py    the rollout of the plugins (Claude Code plugins)
#   wizard.py     the setup questions about Claude Code
#   migrate.py    the movers and pane states of a migration (unchanged in this release)
#   config.py     Claude's own model names, the Claude default of `[defaults]`, a profile's kinds
BY_DESIGN = {
    "activate.py": 1,
    "config.py": 5,
    "migrate.py": 3,
    "modelguard.py": 2,
    "rollout.py": 1,
    "wizard.py": 6,
}
KIND_TEST = re.compile(r"""(==|!=)\s*["']claude["']|["']claude["']\s+in\b""")


def kind_tests(root):
    found = {}
    for path in sorted((root / "lib" / "herdr_kit").glob("*.py")):
        n = len(KIND_TEST.findall(path.read_text()))
        if n:
            found[path.name] = n
    return found


def test_no_kind_string_test_outside_the_by_design_list():
    assert kind_tests(ROOT) == BY_DESIGN


def test_the_guard_sees_a_string_test(tmp_path):                  # the positive control
    (tmp_path / "lib" / "herdr_kit").mkdir(parents=True)
    (tmp_path / "lib" / "herdr_kit" / "x.py").write_text('if agent != "claude":\n    pass\nif "claude" in kinds:\n    pass\n')
    (tmp_path / "lib" / "herdr_kit" / "y.py").write_text("if agent == 'claude':\n    pass\n")
    assert kind_tests(tmp_path) == {"x.py": 2, "y.py": 1}
