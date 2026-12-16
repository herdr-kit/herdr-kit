# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

import pytest
import re
import shlex

from herdr_kit import compact, config, handoff_progress, i18n, reconcile


def test_creates_missing_workspaces_tabs_and_starts_agents(home, write_config, fake_herdr, capsys):
    for d in ("web", "api"):
        (home / d).mkdir()
    write_config('''
[defaults]
agent_args = ["--fast"]
autostart = ["web"]
[[session]]
name = "s1"
env = { CLAUDE_CONFIG_DIR = "/tmp/c1" }
[[project]]
name = "web"
path = "~/web"
agents = ["Web-Lead", "Web-Dev"]
layout = "split-right"
[[project.tabs]]
label = "Dev"
lazy_command = "npm run dev"
[[project]]
name = "api"
path = "~/api"
''')
    fake_herdr.set({"sessions": {"s1": {"running": True, "agents": [], "workspaces": [
        {"id": "w9", "label": "api", "tabs": [{"tab_id": "w9:t1", "label": "Agents"}], "panes": [{"pane_id": "w9:p1", "tab_id": "w9:t1"}]}]}}})
    cfg = config.load()
    assert reconcile.reconcile(cfg, cfg.sessions[0]) == 1
    calls = [c["args"] for c in fake_herdr.calls()]
    create = next(c for c in calls if c[:2] == ["workspace", "create"])
    assert "--label" in create and "web" in create and "CLAUDE_CONFIG_DIR=/tmp/c1" in create
    assert any(c[:2] == ["pane", "split"] for c in calls)
    assert any(c[:2] == ["tab", "create"] and "Dev" in c for c in calls)
    starts = [c for c in calls if c[:2] == ["agent", "start"]]
    assert [c[2] for c in starts] == ["web-lead", "web-dev"]
    assert starts[0][starts[0].index("--") + 1:] == ["--fast", "-n", "Web-Lead"]
    assert not any(c[1] in ("close", "stop", "delete") for c in calls if len(c) > 1)
    # second run: nothing new
    fake_herdr.calls()
    assert reconcile.reconcile(cfg, cfg.sessions[0]) == 0


def test_agent_command_adds_model_and_effort(home, write_config):
    (home / "api").mkdir()
    write_config('''[defaults]
agent_args = ["--dangerously-skip-permissions"]
[[project]]
name = "api"
path = "~/api"
agents = ["API"]
model = "sonnet"
effort = "medium"
''')
    proj = config.load().project("api")
    assert reconcile.agent_command(proj, "API") == [
        "--dangerously-skip-permissions", "--model", "sonnet", "--effort", "medium", "-n", "API"]


def test_agent_none_and_non_claude_kinds(home, write_config, fake_herdr):
    (home / "x").mkdir()
    (home / "y").mkdir()
    write_config('''
[defaults]
autostart = ["*"]
[[project]]
name = "x"
path = "~/x"
agent = "none"
[[project]]
name = "y"
path = "~/y"
agent = "codex"
''')
    fake_herdr.set({"sessions": {"default": {"running": True, "agents": [], "workspaces": []}}})
    cfg = config.load()
    reconcile.reconcile(cfg, cfg.sessions[0])
    starts = [c["args"] for c in fake_herdr.calls() if c["args"][:2] == ["agent", "start"]]
    assert len(starts) == 1
    assert starts[0][starts[0].index("--kind") + 1] == "codex"
    assert "-n" not in starts[0]


def test_dry_run_changes_nothing(home, write_config, fake_herdr):
    (home / "x").mkdir()
    write_config('[[project]]\nname = "x"\npath = "~/x"\n')
    fake_herdr.set({"sessions": {"default": {"running": True, "agents": [], "workspaces": []}}})
    cfg = config.load()
    assert reconcile.reconcile(cfg, cfg.sessions[0], dry=True) == 1
    assert fake_herdr.state()["sessions"]["default"]["workspaces"] == []


def test_hq_dir_created_from_template_and_kept(home, write_config, fake_herdr):
    write_config("[features]\nhq = true\n")
    fake_herdr.set({"sessions": {"default": {"running": True, "agents": [], "workspaces": []}}})
    cfg = config.load()
    reconcile.reconcile(cfg, cfg.sessions[0], no_start=True)
    agents_md = cfg.hq_dir / "AGENTS.md"
    assert agents_md.exists() and (cfg.hq_dir / "CLAUDE.md").exists()
    agents_md.write_text("mine")
    reconcile.reconcile(cfg, cfg.sessions[0], no_start=True)
    assert agents_md.read_text() == "mine"


def test_dry_run_on_stopped_session_starts_nothing(home, write_config, fake_herdr):
    (home / "x").mkdir()
    write_config('[[session]]\nname = "off"\n[[project]]\nname = "x"\npath = "~/x"\n')
    fake_herdr.set({"sessions": {"off": {"running": False, "agents": [], "workspaces": []}}})
    cfg = config.load()
    assert reconcile.reconcile(cfg, cfg.sessions[0], dry=True) == 0
    assert all(c["args"][:2] == ["session", "list"] for c in fake_herdr.calls())


def test_start_agents_only_given_names_and_report_each(home, write_config, fake_herdr, monkeypatch):
    """hk handoff starts exactly the agents that ran in the other session, not autostart, and needs each outcome."""
    (home / "web").mkdir()
    write_config('[defaults]\nautostart = ["*"]\n[[project]]\nname = "web"\npath = "~/web"\n'
                 'agents = ["Web-Lead", "Web-Dev"]\nlayout = "split-right"\n')
    fake_herdr.set({"sessions": {"default": {"running": True, "agents": [], "workspaces": [
        {"id": "w1", "label": "web", "tabs": [{"tab_id": "w1:t1", "label": "Agents"}],
         "panes": [{"pane_id": "w1:p1", "tab_id": "w1:t1"}, {"pane_id": "w1:p2", "tab_id": "w1:t1"}]}]}}})
    cfg = config.load()
    s, web = cfg.sessions[0], cfg.project("web")
    got = reconcile.start_agents(cfg, s, "w1", web, False, only={"web-dev"})
    assert got == {"web-dev": ("started", "w1:p2")}
    assert [c["args"][2] for c in fake_herdr.calls() if c["args"][:2] == ["agent", "start"]] == ["web-dev"]
    assert reconcile.start_agents(cfg, s, "w1", web, False, only={"web-dev"}) == {"web-dev": ("present", "w1:p2")}

    def blocked(*a, **k):
        raise reconcile.herdr.HerdrError("agent_not_ready: blocked during startup")
    monkeypatch.setattr(reconcile, "start_agent", blocked)
    assert reconcile.start_agents(cfg, s, "w1", web, False, only={"web-lead"}) == {
        "web-lead": ("failed", "agent_not_ready: blocked during startup")}
    assert reconcile.start_agents(cfg, s, "w1", web, False) == {           # without only: as before, every agent
        "web-lead": ("failed", "agent_not_ready: blocked during startup"), "web-dev": ("present", "w1:p2")}


def web_session(home, write_config, fake_herdr, **extra):
    (home / "web").mkdir()
    write_config('[[project]]\nname = "web"\npath = "~/web"\n')
    fake_herdr.set({**extra, "sessions": {"default": {"running": True, "agents": [], "workspaces": [
        {"id": "w1", "label": "web", "tabs": [{"tab_id": "w1:t1", "label": "Agents"}],
         "panes": [{"pane_id": "w1:p1", "tab_id": "w1:t1"}]}]}}})
    cfg = config.load()
    return cfg, cfg.sessions[0], cfg.project("web")


def test_a_start_that_timed_out_with_no_agent_in_the_pane_is_tried_once_more(home, write_config, fake_herdr):
    """2026-10-22: a shell prompt in the pane took the first letter of the typed command; the start timed out and
    the agent stayed down until someone started it by hand."""
    cfg, s, web = web_session(home, write_config, fake_herdr, start_timeouts=1)
    assert reconcile.start_agents(cfg, s, "w1", web, False) == {"web": ("started", "w1:p1")}
    assert [c["args"][:2] for c in fake_herdr.calls()].count(["agent", "start"]) == 2


def test_a_start_that_times_out_twice_fails_without_a_third_try(home, write_config, fake_herdr):
    cfg, s, web = web_session(home, write_config, fake_herdr, start_timeouts=5)
    (outcome, detail), = reconcile.start_agents(cfg, s, "w1", web, False).values()
    assert outcome == "failed" and "timeout" in detail
    assert [c["args"][:2] for c in fake_herdr.calls()].count(["agent", "start"]) == 2


def starts(fake_herdr):
    return [c["args"] for c in fake_herdr.calls() if c["args"][:2] == ["agent", "start"]]


def test_start_agent_passes_the_prompt_last_on_one_line(home, write_config, fake_herdr):
    """hk handoff: the first prompt is part of the start, so nothing is typed into a TUI that may not be ready
    (2026-10-28: typed start prompts lost their Enter under load). Herdr refuses a newline in an argument."""
    cfg, s, web = web_session(home, write_config, fake_herdr)
    reconcile.start_agent(s.name, web, "w1:p1", "web", "Web", ("--resume", "sid"), prompt="a\nb\r\n\tc ")
    assert starts(fake_herdr)[0][-3:] == ["--resume", "sid", "a b c"]


def test_start_agent_passes_shell_characters_verbatim(home, write_config, fake_herdr):
    """Quotes, $, backticks and Polish letters reach Herdr as one argument, unchanged (Herdr quotes it for the shell;
    spike 2026-10-28); control characters become spaces, so none can end the quoting."""
    cfg, s, web = web_session(home, write_config, fake_herdr)
    text = "it's \"$HOME\" `id` $(id) \\ ż\u00f3łć; rm -rf /"
    reconcile.start_agent(s.name, web, "w1:p1", "web", "Web", prompt=text)
    assert starts(fake_herdr)[0][-1] == text
    reconcile.start_agent(s.name, web, "w1:p1", "web", "Web", prompt="a\x7fb\x1b[0mc\x03d\x00e")
    assert starts(fake_herdr)[1][-1] == "a b [0mc d e"


def test_start_agent_without_a_prompt_is_unchanged(home, write_config, fake_herdr):
    cfg, s, web = web_session(home, write_config, fake_herdr)
    reconcile.start_agent(s.name, web, "w1:p1", "web", "Web")
    assert starts(fake_herdr)[0][-2:] == ["-n", "Web"]


def test_start_agents_takes_a_prompt_per_agent(home, write_config, fake_herdr):
    (home / "web").mkdir()
    write_config('[[project]]\nname = "web"\npath = "~/web"\nagents = ["Web-Lead", "Web-Dev"]\nlayout = "split-right"\n')
    fake_herdr.set({"sessions": {"default": {"running": True, "agents": [], "workspaces": [
        {"id": "w1", "label": "web", "tabs": [{"tab_id": "w1:t1", "label": "Agents"}],
         "panes": [{"pane_id": "w1:p1", "tab_id": "w1:t1"}, {"pane_id": "w1:p2", "tab_id": "w1:t1"}]}]}}})
    cfg = config.load()
    reconcile.start_agents(cfg, cfg.sessions[0], "w1", cfg.project("web"), False, prompts={"web-dev": "go"})
    last = {a[2]: a[-1] for a in starts(fake_herdr)}
    assert last == {"web-lead": "Web-Lead", "web-dev": "go"}


def test_a_retry_after_a_timeout_keeps_the_prompt(home, write_config, fake_herdr):
    cfg, s, web = web_session(home, write_config, fake_herdr, start_timeouts=1)
    reconcile.start_agents(cfg, s, "w1", web, False, prompts={"web": "go on"})
    assert [a[-1] for a in starts(fake_herdr)] == ["go on", "go on"]


def typed(args):
    """The line Herdr types for a start: the agent kind and everything after `--` (matches Herdr's byte count)."""
    return shlex.join([args[args.index("--kind") + 1], *args[args.index("--") + 1:]]).encode()


def test_a_long_prompt_goes_through_a_file(home, write_config, fake_herdr):
    """2026-10-30 05:00: 14 handoff starts were refused with agent_start_input_failed (a 1195-2228 byte line in a
    terminal in canonical mode, limit 1024): the first prompt (Polish, UTF-8) made the typed line too long."""
    cfg, s, web = web_session(home, write_config, fake_herdr)
    prompt = "Przeczytaj plik stanu i zacznij od kroku; żółć\n " * 25
    reconcile.start_agent(s.name, web, "w1:p1", "web", "Web", ("--resume", "sid"), cfg=cfg, prompt=prompt)
    args = starts(fake_herdr)[0]
    path = compact.root() / "prompts" / f"{s.name}-web.txt"
    assert path.read_text() == reconcile.one_line(prompt)
    assert str(path) in args[-1] and args[-3:-1] == ["--resume", "sid"]
    assert len(typed(args)) <= reconcile.TYPED_LINE_MAX


def test_the_prompt_file_is_private(home, write_config, fake_herdr):
    """It tells the agent what to do, so only its owner may write or read it."""
    cfg, s, web = web_session(home, write_config, fake_herdr)
    reconcile.start_agent(s.name, web, "w1:p1", "web", "Web", cfg=cfg, prompt="a" * 2000)
    path = compact.root() / "prompts" / f"{s.name}-web.txt"
    assert path.parent.stat().st_mode & 0o777 == 0o700 and path.stat().st_mode & 0o777 == 0o600


def test_a_prompt_at_the_line_limit_stays_inline(home, write_config, fake_herdr):
    """The limit counts bytes: a line of TYPED_LINE_MAX bytes stays inline, one byte more goes through the file, and
    a Polish prompt shorter than the limit in characters but longer in bytes goes through the file too."""
    cfg, s, web = web_session(home, write_config, fake_herdr)
    reconcile.start_agent(s.name, web, "w1:p1", "web", "Web", cfg=cfg, prompt="a")
    fits = "a" * (reconcile.TYPED_LINE_MAX - len(typed(starts(fake_herdr)[0])) + 1)
    reconcile.start_agent(s.name, web, "w1:p1", "web", "Web", cfg=cfg, prompt=fits)
    assert starts(fake_herdr)[1][-1] == fits and len(typed(starts(fake_herdr)[1])) == reconcile.TYPED_LINE_MAX
    path = compact.root() / "prompts" / f"{s.name}-web.txt"
    for n, prompt in enumerate([fits + "a", "ż" * len(fits)], start=2):
        reconcile.start_agent(s.name, web, "w1:p1", "web", "Web", cfg=cfg, prompt=prompt)
        assert str(path) in starts(fake_herdr)[n][-1] and path.read_text() == prompt


def test_the_prompt_file_pointer_speaks_the_ui_language(home, write_config, fake_herdr):
    cfg, s, web = web_session(home, write_config, fake_herdr)
    cfg.ui["language"] = "pl"
    reconcile.start_agent(s.name, web, "w1:p1", "web", "Web", cfg=cfg, prompt="a" * 2000)
    path = compact.root() / "prompts" / f"{s.name}-web.txt"
    assert starts(fake_herdr)[0][-1] == i18n.message("start.prompt_file", "pl").replace("{path}", str(path))
    reconcile.start_agent(s.name, web, "w1:p1", "web", "Web", prompt="a" * 2000)
    assert starts(fake_herdr)[1][-1] == i18n.message("start.prompt_file").replace("{path}", str(path))


def test_a_retry_after_a_timeout_keeps_the_prompt_file(home, write_config, fake_herdr):
    cfg, s, web = web_session(home, write_config, fake_herdr, start_timeouts=1)
    reconcile.start_agents(cfg, s, "w1", web, False, prompts={"web": "b" * 2000})
    last = [a[-1] for a in starts(fake_herdr)]
    assert len(last) == 2 and last[0] == last[1] and "prompts" in last[0]


def moving_web(alive=True):
    """An active handoff into `default` whose plan holds the agent `web`."""
    p = {"from": "old", "to": "default", "move": [{"agent": "web", "pane": "w1:p1", "project": "web"}]}
    handoff_progress.begin(p)
    if not alive:
        m = handoff_progress.load("default")
        m["pid"] = 2 ** 22 + 12345
        handoff_progress.write(handoff_progress.active_path("default"), m)
    return p


def test_reconcile_during_a_handoff_starts_no_plan_agent(home, write_config, fake_herdr, capsys):
    """2026-10-28 12:53: `hc` (hk open) during a handoff started plain sessions in every pane the handoff had not
    reached; their agents never got a resume prompt."""
    cfg, s, web = web_session(home, write_config, fake_herdr)
    moving_web()
    reconcile.reconcile(cfg, s, start=["web"])
    out = capsys.readouterr().out
    assert starts(fake_herdr) == []
    assert "handoff old → default in progress, 0/1 started" in out and "only from the handoff" in out


def test_a_stale_handoff_marker_still_blocks_and_points_at_resume(home, write_config, fake_herdr, capsys):
    cfg, s, web = web_session(home, write_config, fake_herdr)
    moving_web(alive=False)
    reconcile.reconcile(cfg, s, start=["web"])
    assert starts(fake_herdr) == []
    assert "hk handoff resume default" in capsys.readouterr().out


def test_force_starts_a_plan_agent_and_logs_the_override(home, write_config, fake_herdr):
    cfg, s, web = web_session(home, write_config, fake_herdr)
    moving_web()
    reconcile.reconcile(cfg, s, start=["web"], force=True)
    assert [a[2] for a in starts(fake_herdr)] == ["web"]
    assert "handoff_override" in compact.log_path().read_text()


def test_an_agent_outside_the_plan_starts_as_usual(home, write_config, fake_herdr):
    cfg, s, web = web_session(home, write_config, fake_herdr)
    handoff_progress.begin({"from": "old", "to": "default", "move": [{"agent": "api", "pane": "w9:p1"}]})
    reconcile.reconcile(cfg, s, start=["web"])
    assert [a[2] for a in starts(fake_herdr)] == ["web"]


def test_a_timed_out_start_is_not_repeated_when_the_agent_is_in_the_pane(home, write_config, fake_herdr, monkeypatch):
    """The agent came up but was not ready in time (a dialog): typing the command again would go into its input."""
    cfg, s, web = web_session(home, write_config, fake_herdr)
    real = reconcile.herdr.call

    def slow(sname, *args, **kw):
        if args[:2] == ("agent", "start"):
            real(sname, *args, **kw)
            raise reconcile.herdr.HerdrError('failed: {"error":{"code":"timeout"}}')
        return real(sname, *args, **kw)
    monkeypatch.setattr(reconcile.herdr, "call", slow)
    (outcome, _), = reconcile.start_agents(cfg, s, "w1", web, False).values()
    assert outcome == "failed"
    assert [c["args"][:2] for c in fake_herdr.calls()].count(["agent", "start"]) == 1


def test_a_slow_start_gets_its_name_back(home, write_config, fake_herdr):
    """2026-10-30 handoff: HQ's claude took over 90 s at load 30; Herdr's start timed out and dropped the name, the
    agent ran on unnamed and the handoff reported it not started. The one unnamed agent in its pane takes the name."""
    cfg, s, web = web_session(home, write_config, fake_herdr, start_slow="working")
    assert reconcile.start_agents(cfg, s, "w1", web, False) == {"web": ("started", "w1:p1")}
    assert [(a["name"], a["pane_id"]) for a in fake_herdr.state()["sessions"]["default"]["agents"]] == [("web", "w1:p1")]
    assert len(starts(fake_herdr)) == 1


def test_a_slow_start_held_by_a_dialog_is_named_and_reported_blocked(home, write_config, fake_herdr):
    cfg, s, web = web_session(home, write_config, fake_herdr, start_slow="blocked")
    (outcome, detail), = reconcile.start_agents(cfg, s, "w1", web, False).values()
    assert outcome == "failed" and "blocked during startup" in detail
    assert [a["name"] for a in fake_herdr.state()["sessions"]["default"]["agents"]] == ["web"]
    assert len(starts(fake_herdr)) == 1


CANNOT_TELL = [
    [{"name": "other", "agent": "claude", "pane_id": "w1:p1"}],
    [{"name": None, "agent": "codex", "pane_id": "w1:p1"}],
    [{"name": None, "agent": "claude", "pane_id": "w1:p1"}] * 2,
]


def timed_out_start(monkeypatch, agents, rename_error=False):
    """herdr.call whose `agent start` times out and whose agent list is `agents`; the calls made, in order."""
    calls = []

    def call(sname, *args, **kw):
        calls.append(args)
        if args[:2] == ("agent", "start"):
            raise reconcile.herdr.HerdrError('failed: {"error":{"code":"timeout"}}')
        if args[:2] == ("agent", "rename") and rename_error:
            raise reconcile.herdr.HerdrError("rename failed")
        if args[:2] == ("agent", "list") and agents is None:
            raise reconcile.herdr.HerdrError("socket")
        return {"result": {"agents": agents}}
    monkeypatch.setattr(reconcile.herdr, "call", call)
    return calls


@pytest.mark.parametrize("agents", CANNOT_TELL)
def test_a_timed_out_start_never_names_an_agent_it_cannot_tell_apart(home, write_config, fake_herdr, monkeypatch,
                                                                     agents):
    """Fail closed: a named agent, another kind, or two agents in the pane are left as they are, and nothing is
    typed again into the pane."""
    cfg, s, web = web_session(home, write_config, fake_herdr)
    calls = timed_out_start(monkeypatch, agents)
    with pytest.raises(reconcile.herdr.HerdrError):
        reconcile.start_agent(s.name, web, "w1:p1", "web", "Web")
    assert [c[:2] for c in calls] == [("agent", "start"), ("agent", "list")]


@pytest.mark.parametrize("agents, rename_error", [(None, False),
                                                  ([{"name": None, "agent": "claude", "pane_id": "w1:p1"}], True)])
def test_a_timed_out_start_that_herdr_cannot_explain_is_not_repeated(home, write_config, fake_herdr, monkeypatch,
                                                                     agents, rename_error):
    """An agent list that cannot be read, or a rename that fails: the start fails, and is not typed again."""
    cfg, s, web = web_session(home, write_config, fake_herdr)
    calls = timed_out_start(monkeypatch, agents, rename_error)
    with pytest.raises(reconcile.herdr.HerdrError):
        reconcile.start_agent(s.name, web, "w1:p1", "web", "Web")
    assert [c[:2] for c in calls].count(("agent", "start")) == 1


def test_a_slow_second_start_gets_its_name_back_too(home, write_config, fake_herdr):
    """The first start's command was lost, the second one came up too slowly: it is named like the first would be."""
    cfg, s, web = web_session(home, write_config, fake_herdr, start_timeouts=1, start_slow="working")
    assert reconcile.start_agents(cfg, s, "w1", web, False) == {"web": ("started", "w1:p1")}
    assert [a["name"] for a in fake_herdr.state()["sessions"]["default"]["agents"]] == ["web"]
    assert len(starts(fake_herdr)) == 2


def test_a_slow_start_without_a_status_counts_as_started(monkeypatch):
    monkeypatch.setattr(reconcile.herdr, "call", lambda *a, **k: {})
    assert reconcile.claim_slow_start("s", "w1:p1", "web", "claude",
                                      [{"name": None, "agent": "claude", "pane_id": "w1:p1"}]) == "unknown"


def test_an_agent_list_that_cannot_be_read_counts_as_an_agent_in_the_pane(monkeypatch):
    """Not knowing counts as an agent: a second start would type `claude … --resume` into a live agent's input."""
    def error(*a, **k):
        raise reconcile.herdr.HerdrError("herdr agent list failed: socket")
    for answer in (error, lambda *a, **k: {"result": {}}, lambda *a, **k: "not json", lambda *a, **k: {"error": {}}):
        monkeypatch.setattr(reconcile.herdr, "call", answer)
        assert reconcile.agent_in_pane("s", "w1:p1", "web") is True
    monkeypatch.setattr(reconcile.herdr, "call", lambda *a, **k: {"result": {"agents": [{"name": "x", "pane_id": "w2:p1"}]}})
    assert reconcile.agent_in_pane("s", "w1:p1", "web") is False


def test_panes_start_without_the_shell_update_prompt(home, write_config, fake_herdr):
    """oh-my-zsh asks y/n before its update in a new shell; the answer key is the first letter of the command
    that `herdr agent start` types. The pane's shell gets DISABLE_AUTO_UPDATE=true; a session's env still wins."""
    (home / "web").mkdir()
    write_config('[[session]]\nname = "default"\nenv = { CLAUDE_CONFIG_DIR = "~/.claude-x" }\n'
                 '[[project]]\nname = "web"\npath = "~/web"\n')
    fake_herdr.set({"sessions": {"default": {"running": True, "agents": [], "workspaces": []}}})
    cfg = config.load()
    reconcile.reconcile(cfg, cfg.sessions[0])
    create, = [c["args"] for c in fake_herdr.calls() if c["args"][:2] == ["workspace", "create"]]
    assert "DISABLE_AUTO_UPDATE=true" in create and any(a.startswith("CLAUDE_CONFIG_DIR=") for a in create)
    assert reconcile.shell_env(cfg.sessions[0])["DISABLE_AUTO_UPDATE"] == "true"


def test_concurrent_reconciles_create_each_workspace_once(home, write_config, fake_herdr, monkeypatch):
    """The plugin's startup hook and `hk up` reconciled one fresh server at the same time; both read an empty
    workspace list and every project got two workspaces. The second caller now waits and sees the first one's."""
    import threading
    for d in ("web", "api"):
        (home / d).mkdir()
    write_config('[[session]]\nname = "s1"\n[[project]]\nname = "web"\npath = "~/web"\n'
                 '[[project]]\nname = "api"\npath = "~/api"\n')
    fake_herdr.set({"sessions": {"s1": {"running": True, "agents": [], "workspaces": []}}})
    cfg = config.load()
    real = reconcile.herdr.result
    first_read, second_read = threading.Event(), threading.Event()

    def result(sname, *args, **kw):
        r = real(sname, *args, **kw)
        if args[:2] == ("workspace", "list"):
            if not first_read.is_set():
                first_read.set()
                second_read.wait(1.5)   # without the lock the other caller reads the same empty list here
            else:
                second_read.set()
        return r
    monkeypatch.setattr(reconcile.herdr, "result", result)
    errors = []

    def run():
        try:
            reconcile.reconcile(cfg, cfg.sessions[0], no_start=True)
        except Exception as e:  # noqa: BLE001
            errors.append(e)
    a = threading.Thread(target=run)
    a.start()
    first_read.wait(5)
    b = threading.Thread(target=run)
    b.start()
    a.join(30)
    b.join(30)
    assert not errors
    labels = [w["label"] for w in fake_herdr.state()["sessions"]["s1"]["workspaces"]]
    assert sorted(labels) == ["api", "web"]
    assert (config.state_dir() / "locks" / "reconcile-s1.lock").exists()


def test_concurrent_reconciles_create_each_tab_once(home, write_config, fake_herdr, monkeypatch):
    """The same race on a workspace both callers found: each read its tab labels before the other created any, so
    a project got its tabs twice (seen 2026-10-11). The lock covers the tabs too."""
    import threading
    (home / "web").mkdir()
    write_config('[[session]]\nname = "s1"\n[[project]]\nname = "web"\npath = "~/web"\n'
                 '[[project.tabs]]\nlabel = "Dev"\n[[project.tabs]]\nlabel = "Lanes"\n')
    fake_herdr.set({"sessions": {"s1": {"running": True, "agents": [], "workspaces": [
        {"id": "w1", "label": "web", "tabs": [{"tab_id": "w1:t1", "label": "Agents"}],
         "panes": [{"pane_id": "w1:p1", "tab_id": "w1:t1"}]}]}}})
    cfg = config.load()
    real = reconcile.herdr.result
    first_read, second_read = threading.Event(), threading.Event()

    def result(sname, *args, **kw):
        r = real(sname, *args, **kw)
        if args[:2] == ("tab", "list"):
            if not first_read.is_set():
                first_read.set()
                second_read.wait(1.5)   # without the lock the other caller reads the same tab labels here
            else:
                second_read.set()
        return r
    monkeypatch.setattr(reconcile.herdr, "result", result)
    errors = []

    def run():
        try:
            reconcile.reconcile(cfg, cfg.sessions[0], no_start=True)
        except Exception as e:  # noqa: BLE001
            errors.append(e)
    a = threading.Thread(target=run)
    a.start()
    first_read.wait(5)
    b = threading.Thread(target=run)
    b.start()
    a.join(30)
    b.join(30)
    assert not errors
    [ws] = fake_herdr.state()["sessions"]["s1"]["workspaces"]
    assert sorted(t["label"] for t in ws["tabs"]) == ["Agents", "Dev", "Lanes"]


def test_reconcile_lock_wait_is_bounded(home, write_config, fake_herdr, monkeypatch):
    (home / "x").mkdir()
    write_config('[[session]]\nname = "s1"\n[[project]]\nname = "x"\npath = "~/x"\n')
    fake_herdr.set({"sessions": {"s1": {"running": True, "agents": [], "workspaces": []}}})
    cfg = config.load()
    monkeypatch.setattr(reconcile, "LOCK_WAIT_SECONDS", 0.3)
    with reconcile.session_lock("s1"):
        import threading
        errors = []

        def run():
            try:
                reconcile.reconcile(cfg, cfg.sessions[0], no_start=True)
            except reconcile.ReconcileBusy as e:
                errors.append(str(e))
        t = threading.Thread(target=run)
        t.start()
        t.join(10)
    assert errors and "s1" in errors[0] and "reconcile-s1.lock" in errors[0]
    assert fake_herdr.state()["sessions"]["s1"]["workspaces"] == []


def test_reconcile_logs_how_long_it_held_the_lock(home, write_config, fake_herdr, capsys):
    (home / "x").mkdir()
    write_config('[[session]]\nname = "s1"\n[[project]]\nname = "x"\npath = "~/x"\n')
    fake_herdr.set({"sessions": {"s1": {"running": True, "agents": [], "workspaces": []}}})
    cfg = config.load()
    reconcile.reconcile(cfg, cfg.sessions[0], no_start=True)
    assert "reconcile lock" not in capsys.readouterr().out      # no wait: nothing on the terminal or in hook output
    times = config.state_dir() / "locks" / "reconcile-s1.times"
    [line] = times.read_text().splitlines()
    assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d\S* held \d+\.\d s waited \d+\.\d s", line)


def test_lock_times_that_cannot_be_written_do_not_fail_the_reconcile(home, write_config, fake_herdr, capsys):
    """The times file is only for tuning: a full disk or a read-only lock folder must not turn a reconcile that did
    its work (`hk up`, a handoff) into an error."""
    write_config('[[session]]\nname = "s1"\n')
    times = config.state_dir() / "locks" / "reconcile-s1.times"
    times.parent.mkdir(parents=True, exist_ok=True)
    times.mkdir()                                               # opening it for append raises IsADirectoryError
    with reconcile.session_lock("s1"):
        pass


def test_reconcile_prints_the_lock_line_only_after_a_real_wait(home, write_config, fake_herdr, capsys, monkeypatch):
    write_config('[[session]]\nname = "s1"\n')
    clock = iter([100.0, 101.5, 103.0])                         # asked, got (waited 1.5 s), released
    monkeypatch.setattr(reconcile.time, "monotonic", lambda: next(clock))
    with reconcile.session_lock("s1"):
        pass
    out = capsys.readouterr().out
    assert re.search(r"^\[s1\] debug: reconcile lock held 1\.5 s \(waited 1\.5 s\)$", out, re.M)


def started_server(monkeypatch, running_before):
    """ensure_server against a scripted Herdr: running after the start; returns the sessions noted."""
    states = iter([running_before] + [True] * 5)
    monkeypatch.setattr(reconcile.herdr, "sessions", lambda: {"s1": {"running": next(states)}})
    monkeypatch.setattr(reconcile.subprocess, "Popen", lambda *a, **kw: None)
    monkeypatch.setattr(reconcile.time, "sleep", lambda s: None)
    noted = []
    monkeypatch.setattr(compact, "note_low_server", lambda s: noted.append(s) or "low")
    return noted


def test_ensure_server_notes_priority_after_start(home, monkeypatch):
    noted = started_server(monkeypatch, running_before=False)
    assert reconcile.ensure_server(config.Session(name="s1")) is True
    assert noted == ["s1"]


def test_ensure_server_running_already_not_noted(home, monkeypatch):
    noted = started_server(monkeypatch, running_before=True)
    assert reconcile.ensure_server(config.Session(name="s1")) is True
    assert noted == []


def test_ensure_server_survives_a_failing_note(home, monkeypatch):
    started_server(monkeypatch, running_before=False)
    monkeypatch.setattr(compact, "note_low_server", lambda s: 1 / 0)
    assert reconcile.ensure_server(config.Session(name="s1")) is True


# --- the CI tab of the HQ workspace goes away with [ci_view] ------------------------------------------

def ci_tab_workspace(pane_label):
    return {"running": True, "agents": [], "workspaces": [
        {"id": "w1", "label": "hq", "tabs": [{"tab_id": "w1:t1", "label": "Agents"}, {"tab_id": "w1:t2", "label": "CI"}],
         "panes": [{"pane_id": "w1:p1", "tab_id": "w1:t1"}, {"pane_id": "w1:p2", "tab_id": "w1:t2", "label": pane_label}]}]}


@pytest.mark.parametrize("ci,pane_label,kept", [("", "CI", False), ("[ci_view]\nenabled = true\ntab = false\n", "CI", False),
                                                ("[ci_view]\nenabled = true\n"
                                                 "dispatcher_state = { path = \"/x\" }\n", "CI", True),
                                                ("", "my notes", True)])
def test_reconcile_closes_the_ci_tab_only_when_ci_view_no_longer_asks_for_it(home, write_config, fake_herdr, ci, pane_label, kept):
    write_config('[features]\nhq = true\ncontext = false\n[hq]\npath = "~/hq"\n[[session]]\nname = "s1"\n' + ci)
    fake_herdr.set({"sessions": {"s1": ci_tab_workspace(pane_label)}})
    cfg = config.load()
    reconcile.reconcile(cfg, cfg.sessions[0], no_start=True)
    labels = [t["label"] for t in fake_herdr.state()["sessions"]["s1"]["workspaces"][0]["tabs"]]
    assert ("CI" in labels) is kept, labels


HQ_OFF = '[features]\nhq = true\ncontext = false\n[hq]\npath = "~/hq"\n[[session]]\nname = "s1"\n'


def ws_labels(fake_herdr):
    return [t["label"] for t in fake_herdr.state()["sessions"]["s1"]["workspaces"][0]["tabs"]]


def test_reconcile_ci_tab_with_a_mixed_pane_empty_tab_and_sidebar(home, write_config, fake_herdr):
    write_config(HQ_OFF)
    ws = ci_tab_workspace("CI")
    ws["workspaces"][0]["tabs"] += [{"tab_id": "w1:t3", "label": "CI"}, {"tab_id": "w1:t4", "label": "CI"}]
    ws["workspaces"][0]["panes"] += [
        {"pane_id": "w1:p3", "tab_id": "w1:t3", "label": "CI"}, {"pane_id": "w1:p4", "tab_id": "w1:t3", "label": "notes"},   # mixed
        {"pane_id": "w1:p5", "tab_id": "w1:t2", "label": "Sidebar"}]                                                          # docked
    fake_herdr.set({"sessions": {"s1": ws}})                      # t4 has no pane at all
    cfg = config.load()
    reconcile.reconcile(cfg, cfg.sessions[0], no_start=True)
    state = fake_herdr.state()["sessions"]["s1"]["workspaces"][0]
    assert [t["tab_id"] for t in state["tabs"]] == ["w1:t1", "w1:t3", "w1:t4"]      # only the clean one (t2, with its sidebar) went


def test_reconcile_ci_tab_dry_run_closes_nothing_and_a_second_run_changes_nothing(home, write_config, fake_herdr):
    write_config(HQ_OFF)
    fake_herdr.set({"sessions": {"s1": ci_tab_workspace("CI")}})
    cfg = config.load()
    reconcile.reconcile(cfg, cfg.sessions[0], no_start=True, dry=True)
    assert ws_labels(fake_herdr) == ["Agents", "CI"]
    reconcile.reconcile(cfg, cfg.sessions[0], no_start=True)
    assert ws_labels(fake_herdr) == ["Agents"]
    n = len(fake_herdr.calls())
    reconcile.reconcile(cfg, cfg.sessions[0], no_start=True)
    assert ws_labels(fake_herdr) == ["Agents"] and not [c for c in fake_herdr.calls()[n:] if c["args"][:2] == ["tab", "close"]]


def test_reconcile_ci_tab_of_another_project_is_left_alone(home, write_config, fake_herdr):
    (home / "web").mkdir()
    write_config('[[session]]\nname = "s1"\n[[project]]\nname = "web"\npath = "~/web"\n')
    ws = ci_tab_workspace("CI")
    ws["workspaces"][0]["label"] = "web"
    fake_herdr.set({"sessions": {"s1": ws}})
    cfg = config.load()
    reconcile.reconcile(cfg, cfg.sessions[0], no_start=True)
    assert ws_labels(fake_herdr) == ["Agents", "CI"]


def test_reconcile_never_closes_the_last_tab_of_the_workspace(home, write_config, fake_herdr):
    write_config(HQ_OFF)
    ws = ci_tab_workspace("CI")
    ws["workspaces"][0]["tabs"] = ws["workspaces"][0]["tabs"][1:]
    ws["workspaces"][0]["panes"] = ws["workspaces"][0]["panes"][1:]
    fake_herdr.set({"sessions": {"s1": ws}})
    cfg = config.load()
    reconcile.reconcile(cfg, cfg.sessions[0], no_start=True)
    assert ws_labels(fake_herdr) == ["CI"]


@pytest.mark.parametrize("fail", ["list", "no_tabs_key", "close"])
def test_failure_while_closing_the_ci_tab_does_not_stop_the_reconcile(home, write_config, fake_herdr, monkeypatch, capsys, fail):
    write_config(HQ_OFF)
    fake_herdr.set({"sessions": {"s1": ci_tab_workspace("CI")}})
    cfg = config.load()
    proj = cfg.project("hq")
    real_result, real_call = reconcile.herdr.result, reconcile.herdr.call

    def result(sname, *args, **kw):
        if args[:2] == ("tab", "list") and fail == "list":
            raise reconcile.herdr.HerdrError("socket gone")
        if args[:2] == ("tab", "list") and fail == "no_tabs_key":
            return {}
        return real_result(sname, *args, **kw)

    def call(sname, *args, **kw):
        if args[:2] == ("tab", "close") and fail == "close":
            raise reconcile.herdr.HerdrError("refused")
        return real_call(sname, *args, **kw)
    monkeypatch.setattr(reconcile.herdr, "result", result)
    monkeypatch.setattr(reconcile.herdr, "call", call)
    reconcile.retire_ci_tab(cfg.sessions[0], proj, "w1", False)          # does not raise
    assert ws_labels(fake_herdr) == ["Agents", "CI"]


def test_reconcile_closes_several_ci_tabs_when_herdr_renumbers_the_tabs_after_each_close(home, write_config, fake_herdr, monkeypatch):
    write_config(HQ_OFF)
    ws = ci_tab_workspace("CI")
    ws["workspaces"][0]["tabs"].append({"tab_id": "w1:t3", "label": "CI"})
    ws["workspaces"][0]["panes"].append({"pane_id": "w1:p3", "tab_id": "w1:t3", "label": "CI"})
    fake_herdr.set({"sessions": {"s1": ws}})
    cfg = config.load()
    real_call = reconcile.herdr.call

    def call(sname, *args, **kw):
        out = real_call(sname, *args, **kw)
        if args[:2] == ("tab", "close"):             # positional ids: the tabs after the closed one move up by one
            state = fake_herdr.state()
            w = state["sessions"][sname]["workspaces"][0]
            n = int(args[2].split(":t")[1])
            for item in w["tabs"] + w["panes"]:
                m = int(item["tab_id"].split(":t")[1])
                if m > n:
                    item["tab_id"] = f"w1:t{m - 1}"
            fake_herdr.set(state)
        return out
    monkeypatch.setattr(reconcile.herdr, "call", call)
    reconcile.reconcile(cfg, cfg.sessions[0], no_start=True)
    assert ws_labels(fake_herdr) == ["Agents"]


def one_pane_workspace(home, write_config, fake_herdr, layout):
    (home / "app").mkdir()
    write_config(f'''
[[project]]
name = "app"
path = "~/app"
agents = ["app", "dev"]
layout = "{layout}"
''')
    fake_herdr.set({"sessions": {"default": {"running": True, "agents": [], "workspaces": [
        {"id": "w9", "label": "app", "tabs": [{"tab_id": "w9:t1", "label": "Agents"}],
         "panes": [{"pane_id": "w9:p1", "tab_id": "w9:t1"}]}]}}})
    return config.load()


def test_an_existing_workspace_gets_the_missing_split_pane(home, write_config, fake_herdr):
    cfg = one_pane_workspace(home, write_config, fake_herdr, "split-right")
    reconcile.reconcile(cfg, cfg.sessions[0])
    calls = [c["args"] for c in fake_herdr.calls()]
    splits = [c for c in calls if c[:2] == ["pane", "split"]]
    assert len(splits) == 1 and splits[0][2] == "w9:p1" and splits[0][3:5] == ["--direction", "right"]
    panes = fake_herdr.state()["sessions"]["default"]["workspaces"][0]["panes"]
    assert len(panes) == 2
    reconcile.reconcile(cfg, cfg.sessions[0])
    assert len(fake_herdr.state()["sessions"]["default"]["workspaces"][0]["panes"]) == 2


def test_the_missing_split_pane_is_only_planned_in_a_dry_run(home, write_config, fake_herdr, capsys):
    cfg = one_pane_workspace(home, write_config, fake_herdr, "split-right")
    reconcile.reconcile(cfg, cfg.sessions[0], dry=True)
    assert len(fake_herdr.state()["sessions"]["default"]["workspaces"][0]["panes"]) == 1
    assert "pane app" in capsys.readouterr().out


def test_a_single_layout_workspace_is_left_alone(home, write_config, fake_herdr):
    cfg = one_pane_workspace(home, write_config, fake_herdr, "single")
    reconcile.reconcile(cfg, cfg.sessions[0])
    assert not any(c["args"][:2] == ["pane", "split"] for c in fake_herdr.calls())


def test_ensure_panes_with_no_panes_in_the_tab_does_not_crash(home, write_config, fake_herdr, monkeypatch):
    (home / "web").mkdir()
    write_config('[[project]]\nname = "web"\npath = "~/web"\nlayout = "split-right"\n')
    fake_herdr.set({"sessions": {"default": {"running": True, "agents": [], "workspaces": [
        {"id": "w1", "label": "web", "tabs": [{"tab_id": "w1:t1", "label": "Agents"}], "panes": []}]}}})
    cfg = config.load()
    proj = cfg.project("web")
    assert proj.pane_count == 2
    monkeypatch.setattr(reconcile, "agents_tab_panes", lambda *a: [])
    reconcile.ensure_panes(cfg, cfg.sessions[0], proj, "w1", dry=False)
    assert not any(c["args"][:2] == ["pane", "split"] for c in fake_herdr.calls())


NAME_LOST = 'failed: {"error":{"code":"agent_name_not_found","message":"named agent web no longer owns the target"}}'
UNNAMED = {"name": None, "agent": "claude", "pane_id": "w1:p1", "agent_status": "working"}


def lost_name_start(monkeypatch, *lists):
    """herdr.call whose `agent start` loses the name; each `agent list` gets the next of `lists`, the last repeats."""
    calls, left = [], list(lists)

    def call(sname, *args, **kw):
        calls.append(args)
        if args[:2] == ("agent", "start"):
            raise reconcile.herdr.HerdrError(NAME_LOST)
        if args[:2] == ("agent", "list"):
            return {"result": {"agents": left.pop(0) if len(left) > 1 else left[0]}}
        return {"result": {}}
    monkeypatch.setattr(reconcile.herdr, "call", call)
    monkeypatch.setattr(reconcile.time, "sleep", lambda s: None)
    return calls


@pytest.mark.parametrize("lists", [([UNNAMED],), ([], [], [UNNAMED])])
def test_a_start_that_lost_the_name_gives_it_back(home, write_config, fake_herdr, monkeypatch, lists):
    """2026-12-16 handoff: 9 of 32 starts answered agent_name_not_found at high load; claude ran on unnamed, mail
    could not wake it and the handoff reported it not started."""
    cfg, s, web = web_session(home, write_config, fake_herdr)
    calls = lost_name_start(monkeypatch, *lists)
    reconcile.start_agent(s.name, web, "w1:p1", "web", "Web")
    assert ("agent", "rename", "w1:p1", "web") in calls
    assert [c[:2] for c in calls].count(("agent", "start")) == 1


@pytest.mark.parametrize("agents", [[], *CANNOT_TELL])
def test_a_lost_name_is_not_given_when_the_pane_does_not_show_the_one_agent(home, write_config, fake_herdr,
                                                                            monkeypatch, agents):
    """Nothing is typed a second time either: something may be running in the pane."""
    cfg, s, web = web_session(home, write_config, fake_herdr)
    calls = lost_name_start(monkeypatch, agents)
    with pytest.raises(reconcile.herdr.HerdrError, match="agent_name_not_found"):
        reconcile.start_agent(s.name, web, "w1:p1", "web", "Web")
    assert [c[:2] for c in calls].count(("agent", "start")) == 1
    assert not [c for c in calls if c[:2] == ("agent", "rename")]
