# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT
# ruff: noqa: F811  (fixtures are imported, then named as arguments)

"""`hk restart` of an agent of another provider (v0.66.0): a listed Codex agent gets a dry-run plan (the launch line the
installed `codex resume --help` shows); a real run refuses with the reason, types nothing, starts nothing and sets no
hold. A pane whose process is not the adapter's is never "restarted" as one. A Claude agent restarts as in v0.65.0.

Herdr is an in-memory stub (`herdr.call`); no test runs `codex` or reads a provider's folder."""
import pytest
from test_providers0660_golden import restart_world, site, utc  # noqa: F401  (fixtures)

from herdr_kit import activate, compact, config, herdr, providers, restart

CONFIG = '''
[defaults]
model = "opus"
[compact]
providers = {listed}

[[session]]
name = "s1"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude-work" }}
projects = ["*"]
[[project]]
name = "sandbox"
path = "/home/user/sandbox"
agent = "codex"
agents = ["reviewer"]
agent_args = ["--sandbox", "read-only"]
models = {{ reviewer = {{ model = "m1" }} }}
[[project]]
name = "api-main"
path = "/home/user/api-main"
agents = ["release-bot"]
'''

CODEX_ROW = {"name": "reviewer", "agent": "codex", "pane_id": "w1:p1", "agent_status": "idle", "cwd": "/home/user/sandbox",
             "agent_session": {"value": "sid-1"}}
CODEX_PROC = {"argv": ["codex", "--sandbox", "read-only"], "argv0": "codex", "cwd": "/home/user/sandbox"}


def load(site, listed='["claude", "codex"]'):
    site.write_config(CONFIG.format(home=site.home, listed=listed))
    return config.load(check_paths=False)


class Hub:
    """The stub of Herdr: the agent list of `s1`, the foreground processes of every pane, and a log of every call."""

    def __init__(self, monkeypatch, agents, procs):
        self.calls, self.agents, self.procs, self.holds = [], agents, procs, []
        monkeypatch.setattr(herdr, "call", self.call)
        monkeypatch.setattr(restart, "processes", lambda sname, pane, check=False: self.procs)
        monkeypatch.setattr(activate, "rows", lambda cfg, now=None, only=None: [])
        monkeypatch.setattr(restart, "set_hold", lambda *a, **k: self.holds.append(a))
        monkeypatch.setattr(compact, "alarm", lambda s, text: None)
        monkeypatch.setattr(compact, "log", lambda e: None)

    def call(self, session, *args, **kw):
        self.calls.append((session, args))
        if args[:2] == ("session", "list"):
            return {"sessions": [{"name": "s1", "running": True}]}
        if args[:2] == ("agent", "list"):
            return {"result": {"agents": self.agents}}
        return ""

    READS = (("session", "list"), ("agent", "list"))     # all `restart_other` may ask Herdr; the pane's processes are stubbed

    def acted(self):
        """Every call other than a read of `session list` or `agent list`: whatever would type into, start, stop or change
        a pane (an allow-list: a call shape added later shows up here)."""
        return [a for _, a in self.calls if a[:2] not in self.READS]


@pytest.fixture
def hub(monkeypatch):
    return Hub(monkeypatch, [dict(CODEX_ROW)], [dict(CODEX_PROC)])


# --- the dry run ------------------------------------------------------------------------------------------------------

def test_dry_run_of_a_listed_codex_agent_prints_codex_resume_sid(site, hub, capsys):
    cfg = load(site)
    assert restart.restart(cfg, "reviewer", dry_run=True, reason="a model change") is True
    out = capsys.readouterr().out.splitlines()
    assert out == ["s1/reviewer: restart (a model change; resume); in /home/user/sandbox; "
                   "launch: codex resume sid-1 -m m1 --sandbox read-only",
                   "dry run only: the run needs a measurement on a logged-in Codex (not available)"]
    assert hub.acted() == [] and hub.holds == []


def test_dry_run_fresh_prints_the_start_args(site, hub, capsys):
    cfg = load(site)
    assert restart.restart(cfg, "reviewer", dry_run=True, new_conversation=True) is True
    first = capsys.readouterr().out.splitlines()[0]
    assert first == ("s1/reviewer: restart (asked by hand; new conversation from the state file); in /home/user/sandbox; "
                     "launch: codex -m m1 --sandbox read-only")
    assert "resume" not in first                                    # positive control: the plain run above does resume
    assert hub.acted() == [] and hub.holds == []


def test_dry_run_without_a_conversation_id_refuses_the_resume_and_not_the_fresh(site, hub, capsys):
    cfg = load(site)
    hub.agents[0]["agent_session"] = {}
    assert restart.restart(cfg, "reviewer", dry_run=True) is False
    assert "no conversation id to resume" in capsys.readouterr().out
    assert restart.restart(cfg, "reviewer", dry_run=True, new_conversation=True) is True        # --fresh needs none
    assert "launch: codex -m m1 --sandbox read-only" in capsys.readouterr().out


# --- the real run -----------------------------------------------------------------------------------------------------

def test_a_real_run_refuses_with_the_reason_and_types_nothing(site, hub, capsys, monkeypatch, utc):
    cfg = load(site)
    for fresh in (False, True):
        assert restart.restart(cfg, "reviewer", new_conversation=fresh, outside_window="by hand", reason="x") is False
        out = capsys.readouterr().out
        assert "not restarting" in out and "the run needs a measurement on a logged-in Codex (not available)" in out
        assert "launch:" not in out
    assert hub.acted() == [] and hub.holds == []
    assert not compact.holds_path().exists()
    assert all(a[0] != "pane" or a[1] == "process-info" for _, a in hub.calls)          # reads only
    # positive control: the same call as a dry run does plan the launch, so the refusal comes from the run, not the lookup
    assert restart.restart(cfg, "reviewer", dry_run=True) is True
    assert "launch: codex resume sid-1" in capsys.readouterr().out
    # positive control: a Claude agent in the same config proceeds (Task 1 golden: prompts, then the start)
    cfg2, calls, _ = restart_world(site, monkeypatch)
    assert restart.restart(load(site), "release-bot") is True
    steps = [c[1][:2] for c in calls if c[1][:2] not in (["pane", "get"], ["session", "list"])]   # the listing is the lookup's
    assert steps[:3] == [["agent", "prompt"], ["agent", "prompt"], ["agent", "start"]]


def test_the_cli_exit_code_of_a_refused_real_run_is_one(site, hub, capsys, monkeypatch):
    from herdr_kit import cli
    load(site)
    monkeypatch.setattr(cli, "act_scope", lambda cfg, what, sessions: None)
    args = cli.build_parser().parse_args(["restart", "reviewer"])
    with pytest.raises(SystemExit) as exc:
        cli.cmd_restart(args)
    assert exc.value.code == 1
    assert hub.acted() == []
    capsys.readouterr()
    with pytest.raises(SystemExit) as exc:
        cli.cmd_restart(cli.build_parser().parse_args(["restart", "reviewer", "--dry-run"]))
    assert exc.value.code == 0                                                           # positive control


GEMINI = '''
[defaults]
model = "opus"
[compact]
providers = ["claude", "gemini"]

[[session]]
name = "s1"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude-work" }}
projects = ["*"]
[[project]]
name = "tool"
path = "/home/user/tool"
agent = "gemini"
agents = ["scout"]
agent_args = ["--sandbox"]
models = {{ scout = {{ model = "g1" }} }}
'''


def test_gemini_has_no_resume_argv_and_a_listed_gemini_agent_cannot_restart(site, monkeypatch, capsys):
    site.write_config(GEMINI.format(home=site.home))
    cfg = config.load(check_paths=False)
    proj = next(p for p in cfg.projects if p.name == "tool")
    assert providers.get("gemini").resume_argv(proj, "scout", "sid") is None          # no resume line, even with a session id
    row = {"name": "scout", "agent": "gemini", "pane_id": "w1:p1", "agent_status": "idle", "cwd": "/home/user/tool",
           "agent_session": {"value": "sid"}}
    hub = Hub(monkeypatch, [row], [{"argv": ["gemini", "--sandbox"], "argv0": "gemini", "cwd": "/home/user/tool"}])
    # a dry run of a resume: refused with the reason that names Gemini
    assert restart.restart(cfg, "scout", dry_run=True) is False
    out = capsys.readouterr().out
    assert "gemini cannot resume" in out and "launch:" not in out
    # --fresh does not need a resume line: the start arguments, with the model flag
    assert restart.restart(cfg, "scout", dry_run=True, new_conversation=True) is True
    out = capsys.readouterr().out
    assert "launch: gemini -m g1 --sandbox" in out and "resume" not in out.splitlines()[0]
    # a real run, resume or fresh, types nothing, starts nothing and sets no hold
    for fresh in (False, True):
        assert restart.restart(cfg, "scout", new_conversation=fresh, outside_window="by hand", reason="x") is False
        assert "not restarting" in capsys.readouterr().out
    assert hub.acted() == [] and hub.holds == []                                       # the call log: reads only
    assert {a[:2] for _, a in hub.calls} == {("session", "list"), ("agent", "list")}


# --- the gate and the pane -------------------------------------------------------------------------------------------

def test_an_unlisted_codex_agent_is_refused_with_the_config_line(site, hub, capsys):
    cfg = load(site, listed='["claude"]')
    for dry in (True, False):
        assert restart.restart(cfg, "reviewer", dry_run=dry) is False
        out = capsys.readouterr().out
        assert 'add providers = ["claude", "codex"] to [compact] in the config' in out and "launch:" not in out
    assert hub.acted() == [] and hub.holds == []
    assert restart.restart(load(site), "reviewer", dry_run=True) is True                   # positive control: listed
    capsys.readouterr()
    with pytest.raises(SystemExit, match="0 agents named 'nobody'"):                       # an unknown name still errors
        restart.restart(cfg, "nobody", dry_run=True)


def test_the_hint_keeps_every_kind_already_listed(site, hub, capsys):
    cfg = load(site, listed='["claude", "gemini"]')                   # codex is the one that is not listed
    assert restart.restart(cfg, "reviewer", dry_run=True) is False
    out = capsys.readouterr().out
    assert 'add providers = ["claude", "gemini", "codex"] to [compact] in the config' in out
    cfg = load(site, listed='["claude"]')                             # the control: nothing else listed, as before
    assert restart.restart(cfg, "reviewer", dry_run=True) is False
    assert 'add providers = ["claude", "codex"] to [compact] in the config' in capsys.readouterr().out


def test_an_agent_that_no_project_of_the_session_names_is_refused_with_the_reason(site, hub, capsys):
    cfg = load(site)
    hub.agents[0]["name"] = "stranger"
    for dry in (True, False):
        assert restart.restart(cfg, "stranger", dry_run=dry) is False
        out = capsys.readouterr().out
        assert "no project of s1 has an agent named 'stranger', so its arguments are unknown" in out and "launch:" not in out
    hub.agents[0]["name"] = "reviewer"
    assert restart.restart(cfg, "reviewer", dry_run=True) is True                          # positive control: a named agent
    assert hub.acted() == [] and hub.holds == []


def test_without_the_key_no_extra_herdr_call_is_made_for_a_claude_agent(site, monkeypatch):
    seen = []
    monkeypatch.setattr(herdr, "call", lambda session, *a, **k: seen.append((session, a)) or "")
    cfg = load(site, listed='["claude"]')
    assert restart.provider_rows(cfg) == [] and seen == []
    assert providers.enabled(cfg, "claude") and not providers.enabled(cfg, "codex")


def test_the_pane_process_must_be_codex(site, hub, capsys):
    cfg = load(site)
    hub.procs[:] = [{"argv": ["claude", "-n", "Reviewer"], "argv0": "claude", "cwd": "/home/user/sandbox"}]
    for dry in (True, False):
        assert restart.restart(cfg, "reviewer", dry_run=dry) is False
        out = capsys.readouterr().out
        assert "no codex process in the pane" in out and "launch:" not in out and "dry run only" not in out
    hub.procs[:] = [{"name": "zsh", "cwd": "/home/user/sandbox"}]                          # a bare shell is no Codex either
    assert restart.restart(cfg, "reviewer", dry_run=True) is False
    assert "no codex process in the pane" in capsys.readouterr().out
    hub.procs[:] = [{"argv": ["/usr/local/bin/codex"], "cwd": "/home/user/sandbox"}]        # positive control: a path to codex
    assert restart.restart(cfg, "reviewer", dry_run=True) is True
    assert hub.acted() == [] and hub.holds == []


def test_the_pane_of_a_claude_agent_still_needs_claude_and_codex_is_no_claude(monkeypatch):
    procs = [{"argv": ["codex"], "argv0": "codex", "cwd": "/p"}]
    monkeypatch.setattr(restart, "processes", lambda sname, pane, check=False: procs)
    assert restart.claude_process("s1", "w1:p1") is None                                 # claude_process keeps its name
    assert restart.kind_process("s1", "w1:p1", "codex")["cwd"] == "/p"
    procs[:] = [{"argv": ["claude"], "argv0": "claude", "cwd": "/p"}]
    assert restart.claude_process("s1", "w1:p1")["cwd"] == "/p"                          # positive control


def test_an_agent_its_project_starts_as_another_kind_is_refused(site, hub, capsys):
    cfg = load(site)
    hub.agents[0]["name"] = "release-bot"                       # the pane runs Codex, the config says Claude
    assert restart.restart(cfg, "release-bot", dry_run=True) is False
    assert "its project api-main starts claude, not codex" in capsys.readouterr().out
    hub.agents[0]["name"] = "reviewer"
    assert restart.restart(cfg, "reviewer", dry_run=True) is True                          # positive control


# --- the lookup -------------------------------------------------------------------------------------------------------

def test_two_agents_of_one_name_in_both_row_sources_refuse(site, hub, monkeypatch):
    cfg = load(site)
    claude = {"session": "s1", "agent": "reviewer", "pane": "w1:p2", "sid": "sid-c", "cdir": "/x", "status": "idle"}
    monkeypatch.setattr(activate, "rows", lambda cfg_, now=None, only=None: [claude])
    with pytest.raises(SystemExit, match="2 agents named 'reviewer'"):
        restart.restart(cfg, "reviewer", dry_run=True)
    monkeypatch.setattr(activate, "rows", lambda cfg_, now=None, only=None: [])
    assert restart.restart(cfg, "reviewer", dry_run=True) is True                          # positive control: one source


def test_provider_rows_carry_the_documented_fields_and_only_listed_kinds(site, hub):
    cfg = load(site)
    hub.agents.append({"name": "tool", "agent": "gemini", "pane_id": "w1:p3", "agent_status": "working", "cwd": "/g"})
    hub.agents.append({"name": "main", "agent": "claude", "pane_id": "w1:p4"})
    rows = restart.provider_rows(cfg, 0)
    assert [r["agent"] for r in rows] == ["reviewer"]                                       # gemini is not listed, Claude is not here
    assert rows[0] == {"session": "s1", "agent": "reviewer", "pane": "w1:p1", "sid": "sid-1", "kind": "codex",
                       "home": providers.home_of(cfg, cfg.sessions[0], "codex"), "cdir": "", "status": "idle",
                       "cwd": "/home/user/sandbox"}
    assert [r["agent"] for r in restart.provider_rows(cfg, 0, only={"s2"})] == []          # `only` leaves a session unasked
    assert [r["agent"] for r in restart.other_agents(cfg)] == ["reviewer", "tool"]


# --- Claude is untouched ----------------------------------------------------------------------------------------------

def test_restart_of_a_claude_agent_is_what_0_65_0_gave(site, monkeypatch, capsys, utc):
    cfg, calls, logged = restart_world(site, monkeypatch)
    assert restart.restart(cfg, "release-bot", dry_run=True) is True
    assert calls == []                                                                      # a dry run calls nothing
    assert capsys.readouterr().out.startswith("s1/release-bot: restart (plugin version 8.0 d old; resume); in /p; launch: claude ")
    cfg, calls, logged = restart_world(site, monkeypatch)
    assert restart.restart(cfg, "release-bot") is True
    assert [c[1][:2] for c in calls if c[1][:2] != ["pane", "get"]][:3] == [["agent", "prompt"], ["agent", "prompt"], ["agent", "start"]]
    assert [c[1][3] for c in calls if c[1][:3] == ["agent", "start", "release-bot"]] == ["--kind"]
