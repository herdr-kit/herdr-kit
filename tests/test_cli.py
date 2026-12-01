# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

import json

import pytest

from herdr_kit import cli, config


def test_resolve_session_by_name_alias_suffix(home, write_config, monkeypatch):
    write_config('[[session]]\nname = "team-a"\nalias = "ta"\n[[session]]\nname = "team-b"\n')
    _herdr(monkeypatch, states={})
    cfg = config.load()
    assert cli.resolve_session(cfg, None).name == "team-a"
    assert cli.resolve_session(cfg, "ta").name == "team-a"
    assert cli.resolve_session(cfg, "b").name == "team-b"
    assert cli.resolve_session(cfg, "team-b").name == "team-b"
    with pytest.raises(SystemExit):
        cli.resolve_session(cfg, "zzz")



# --- without --session, the session the fleet runs on (the default-session rule) -------------------------

TWO = '[[session]]\nname = "team-a"\n[[session]]\nname = "team-d"\n'


def _herdr(monkeypatch, here=None, states=None):
    from herdr_kit import herdr
    monkeypatch.setattr(herdr, "current_session", lambda: here)
    monkeypatch.setattr(herdr, "session_states", lambda timeout=2: states)


def test_default_session_is_the_callers_pane_session(home, write_config, monkeypatch):
    write_config(TWO)
    _herdr(monkeypatch, here="team-d", states={"team-a": True, "team-d": True})
    assert cli.resolve_session(config.load(), None).name == "team-d"


def test_default_session_is_the_one_running_session(home, write_config, monkeypatch):
    """The incident of 2026-10-31: the first session was empty after a handoff, the fleet ran in the second."""
    write_config(TWO)
    _herdr(monkeypatch, states={"team-a": False, "team-d": True})
    assert cli.resolve_session(config.load(), None).name == "team-d"


def test_default_session_refuses_a_guess_among_several_running(home, write_config, monkeypatch):
    write_config(TWO)
    _herdr(monkeypatch, states={"team-a": True, "team-d": True})
    with pytest.raises(SystemExit) as e:
        cli.resolve_session(config.load(), None)
    assert "--session" in str(e.value) and "team-a" in str(e.value) and "team-d" in str(e.value)


@pytest.mark.parametrize("states", [{"team-a": False, "team-d": False}, {}])
def test_default_session_is_the_first_when_none_runs(home, write_config, monkeypatch, states):
    write_config(TWO)
    _herdr(monkeypatch, states=states)
    assert cli.resolve_session(config.load(), None).name == "team-a"


def test_default_session_refuses_when_herdr_cannot_say(home, write_config, monkeypatch):
    """A timeout under load must not bring back the guess of 2026-10-31 (review of 0.49.0)."""
    write_config(TWO)
    _herdr(monkeypatch, states=None)
    with pytest.raises(SystemExit) as e:
        cli.resolve_session(config.load(), None)
    assert "--session" in str(e.value)


def test_a_pane_caller_needs_no_answer_from_herdr(home, write_config, monkeypatch):
    write_config(TWO)
    _herdr(monkeypatch, here="team-d", states=None)
    assert cli.resolve_session(config.load(), None).name == "team-d"


def test_one_session_needs_no_answer_from_herdr(home, write_config, monkeypatch):
    write_config('[[session]]\nname = "team-a"\n')
    _herdr(monkeypatch, states=None)
    assert cli.resolve_session(config.load(), None).name == "team-a"


def test_a_pane_of_an_unconfigured_session_does_not_count(home, write_config, monkeypatch):
    write_config(TWO)
    _herdr(monkeypatch, here="other", states={"team-a": False, "team-d": True, "other": True})
    assert cli.resolve_session(config.load(), None).name == "team-d"


def test_a_named_session_ignores_what_runs(home, write_config, monkeypatch):
    write_config(TWO)
    _herdr(monkeypatch, here="team-d", states={"team-a": False, "team-d": True})
    assert cli.resolve_session(config.load(), "team-a").name == "team-a"


def test_start_without_session_reconciles_the_running_session(home, write_config, monkeypatch):
    write_config(TWO + '[[project]]\nname = "p"\npath = "/tmp"\n')
    _herdr(monkeypatch, states={"team-a": False, "team-d": True})
    from herdr_kit import reconcile
    seen = []
    monkeypatch.setattr(reconcile, "reconcile", lambda cfg, s, *a, **k: seen.append(s.name))
    cli.main(["start", "p"])
    assert seen == ["team-d"]


def test_down_without_session_keeps_the_first_session(home, write_config, monkeypatch):
    """Stopping a session stays something that is named: a default of the running session would stop the fleet."""
    write_config(TWO)
    _herdr(monkeypatch, here="team-d", states={"team-a": False, "team-d": True})
    from herdr_kit import herdr
    stopped = []
    monkeypatch.setattr(herdr, "sessions", lambda: {"team-a": {"running": False}, "team-d": {"running": True}})
    monkeypatch.setattr(herdr, "stop", lambda name: stopped.append(name) or True)
    cli.main(["down"])
    assert stopped == []


def test_add_and_remove(home, write_config, fake_herdr, capsys):
    repo = home / "My Repo"
    repo.mkdir()
    write_config("")
    cli.main(["add", str(repo), "--command", "npm start"])
    cfg = config.load()
    p = cfg.project("my-repo")
    assert p.path == str(repo) and p.tabs[0].label == "Dev"
    with pytest.raises(SystemExit):
        cli.main(["add", str(repo)])
    cli.main(["remove", "my-repo"])
    assert config.load().projects == []


def test_add_without_a_herdr_binary_adds_the_project_and_exits_cleanly(home, write_config, capsys):
    """No `herdr` on the machine means no session is running: nothing to reconcile, no traceback (the demo runs this)."""
    repo = home / "api"
    repo.mkdir()
    write_config("")
    cli.main(["add", str(repo), "--name", "api"])   # `home` points HERDR_BIN_PATH at a file that does not exist
    assert "added project 'api'" in capsys.readouterr().out
    assert config.load().project("api") is not None


def _sync_fixture(home, write_config, name="api"):
    repo = home / name
    repo.mkdir()
    write_config("")
    return repo


def test_sync_running_returns_when_the_herdr_binary_is_missing(home, write_config, monkeypatch, capsys):
    """FileNotFoundError from herdr.sessions() (no binary) is the only error that means nothing is running."""
    from herdr_kit import herdr

    def missing():
        raise FileNotFoundError(2, "No such file or directory", "herdr")
    monkeypatch.setattr(herdr, "sessions", missing)
    repo = _sync_fixture(home, write_config)
    cli.main(["add", str(repo), "--name", "api"])
    assert config.load().project("api") is not None
    assert "added project 'api'" in capsys.readouterr().out


def test_sync_running_does_not_swallow_a_herdr_that_cannot_be_executed(home, write_config, monkeypatch):
    """A herdr file without the execute bit (PermissionError) is a broken install, not an absent Herdr."""
    fake = home / "herdr-no-exec"
    fake.write_text("#!/bin/sh\nexit 0\n")
    fake.chmod(0o644)
    monkeypatch.setenv("HERDR_BIN_PATH", str(fake))
    repo = _sync_fixture(home, write_config)
    with pytest.raises(PermissionError):
        cli.main(["add", str(repo), "--name", "api"])


def test_sync_running_does_not_swallow_a_herdr_error(home, write_config, monkeypatch):
    """Herdr answered with an error (HerdrError, a RuntimeError): raised, not hidden."""
    from herdr_kit import herdr

    def failing():
        raise herdr.HerdrError("herdr session list --json failed: boom")
    monkeypatch.setattr(herdr, "sessions", failing)
    repo = _sync_fixture(home, write_config)
    with pytest.raises(herdr.HerdrError):
        cli.main(["add", str(repo), "--name", "api"])


def test_add_start_without_a_herdr_binary_says_the_start_was_skipped(home, write_config, capsys):
    repo = _sync_fixture(home, write_config)
    cli.main(["add", str(repo), "--name", "api", "--start"])   # `home` points HERDR_BIN_PATH at a missing file
    out, err = capsys.readouterr()
    assert "added project 'api'" in out and "skipped" not in out
    assert config.load().project("api") is not None
    lines = err.strip().splitlines()
    assert len(lines) == 1 and "herdr" in lines[0] and "skipped" in lines[0] and "start" in lines[0]
    assert "Traceback" not in err


def test_plain_add_without_a_herdr_binary_stays_silent(home, write_config, capsys):
    """Nothing was asked of Herdr: no stderr (the README demo transcript merges stderr)."""
    repo = _sync_fixture(home, write_config)
    cli.main(["add", str(repo), "--name", "api"])
    assert capsys.readouterr().err == ""


def test_config_edit_sync_without_a_herdr_binary_says_the_sync_was_skipped(home, write_config, monkeypatch, capsys):
    write_config("")
    monkeypatch.setenv("EDITOR", "true")
    monkeypatch.delenv("VISUAL", raising=False)
    cli.main(["config", "--sync"])
    out, err = capsys.readouterr()
    assert "config OK" in out and "skipped" not in out
    lines = err.strip().splitlines()
    assert len(lines) == 1 and "herdr" in lines[0] and "skipped" in lines[0] and "sync" in lines[0]
    cli.main(["config"])           # without --sync nothing was asked of Herdr
    assert capsys.readouterr().err == ""


def test_up_while_another_reconcile_holds_the_session_exits_with_a_clear_message(home, write_config, fake_herdr,
                                                                                    monkeypatch):
    from herdr_kit import reconcile
    (home / "x").mkdir()
    write_config('[[session]]\nname = "s1"\n[[project]]\nname = "x"\npath = "~/x"\n')
    fake_herdr.set({"sessions": {"s1": {"running": True, "agents": [], "workspaces": []}}})
    monkeypatch.setattr(reconcile, "LOCK_WAIT_SECONDS", 0.2)
    import threading
    out = []

    def run():
        try:
            cli.main(["up", "s1"])
        except SystemExit as e:
            out.append(str(e.code))
    with reconcile.session_lock("s1"):
        t = threading.Thread(target=run)
        t.start()
        t.join(10)
    assert out and "another reconcile of this session" in out[0]


START_CONFIG = '''
[defaults]
autostart = ["auto"]
[[session]]
name = "s1"
[[project]]
name = "auto"
path = "~/auto"
[[project]]
name = "named"
path = "~/named"
'''


def started_agents(fake_herdr):
    return sorted(c["args"][2] for c in fake_herdr.calls() if c["args"][:2] == ["agent", "start"])


@pytest.mark.parametrize("argv, want", [
    (["start", "named"], ["named"]),                                   # owner decision 2026-10-11: only the named
    (["start", "named", "--with-autostart"], ["auto", "named"]),       # the earlier union, on request
    (["up", "s1"], ["auto"]),                                          # hk up: autostart, unchanged
    (["up", "s1", "--start", "named"], ["auto", "named"]),             # hk up --start: unchanged
])
def test_start_starts_only_the_named_projects(home, write_config, fake_herdr, argv, want):
    for d in ("auto", "named"):
        (home / d).mkdir()
    write_config(START_CONFIG)
    fake_herdr.set({"sessions": {"s1": {"running": True, "agents": [], "workspaces": []}}})
    cli.main(argv)
    assert started_agents(fake_herdr) == want


def test_hk_start_of_a_plan_agent_is_refused_during_a_move(home, write_config, fake_herdr):
    from herdr_kit import handoff_progress
    for d in ("auto", "named"):
        (home / d).mkdir()
    write_config(START_CONFIG)
    fake_herdr.set({"sessions": {"s1": {"running": True, "agents": [], "workspaces": []}}})
    handoff_progress.begin({"from": "s0", "to": "s1", "move": [{"agent": "named", "pane": "w2:p1", "project": "named"}]})
    with pytest.raises(SystemExit, match=r"handoff s0 → s1 in progress, 0/1 started.*--force"):
        cli.main(["start", "named"])
    assert started_agents(fake_herdr) == []
    cli.main(["start", "named", "--force"])
    assert started_agents(fake_herdr) == ["named"]


# --- hk open follows a handoff (2026-10-28) ----------------------------------------------------------------------

OPEN_CONFIG = '[[session]]\nname = "s1"\nprojects = []\n[[session]]\nname = "s2"\nprojects = []\n'


@pytest.fixture
def opener(home, write_config, monkeypatch):
    from herdr_kit import herdr, reconcile
    write_config(OPEN_CONFIG)
    monkeypatch.delenv("HERDR_ENV", raising=False)
    monkeypatch.setattr(herdr, "binary", lambda: "herdr")
    monkeypatch.setattr(herdr, "session_args", lambda name: ["--session", name])
    reconciled, clients, on_exit = [], [], []
    monkeypatch.setattr(reconcile, "reconcile", lambda cfg, s, **kw: reconciled.append((s.name, kw)))

    class Done:
        returncode = 0

    def run(args, **kw):
        clients.append(args[-1])
        if on_exit:
            on_exit.pop(0)()
        return Done()
    monkeypatch.setattr(cli.subprocess, "run", run)
    return reconciled, clients, on_exit


def test_open_follows_to_when_the_client_exits_by_a_handoff(opener, capsys):
    from herdr_kit import handoff_progress
    reconciled, clients, on_exit = opener
    on_exit.append(lambda: handoff_progress.begin({"from": "s1", "to": "s2", "move": []}))
    with pytest.raises(SystemExit) as e:
        cli.main(["open", "s1"])
    assert e.value.code == 0 and clients == ["s1", "s2"]
    assert [s for s, _ in reconciled] == ["s1"]                         # the handoff starts s2, not hk open
    assert "handoff s1 → s2: following to s2" in capsys.readouterr().out


def test_open_returns_when_the_client_exits_otherwise(opener):
    reconciled, clients, _ = opener
    with pytest.raises(SystemExit) as e:
        cli.main(["open", "s1"])
    assert e.value.code == 0 and clients == ["s1"]


def test_open_does_not_follow_a_move_older_than_its_own_attach(opener):
    from herdr_kit import handoff_progress
    handoff_progress.begin({"from": "s1", "to": "s2", "move": []})
    handoff_progress.finish({"from": "s1", "to": "s2"}, "done")      # moved before this client attached
    _, clients, _ = opener
    with pytest.raises(SystemExit):
        cli.main(["open", "s1"])
    assert clients == ["s1"]


def test_open_of_from_during_a_move_goes_to_to_without_reconciling_from(opener, capsys):
    """Reconciling <from> during the move (or after its run died) would autostart its agents next to <to>'s."""
    from herdr_kit import handoff_progress
    handoff_progress.begin({"from": "s1", "to": "s2", "move": [{"agent": "api"}], "moved": {}})
    reconciled, clients, _ = opener
    with pytest.raises(SystemExit):
        cli.main(["open", "s1"])
    assert [s for s, _ in reconciled] == ["s2"] and clients == ["s2"]
    assert "handoff s1 → s2" in capsys.readouterr().out


def test_open_of_to_during_a_move_attaches_through_the_plain_reconcile(opener):
    """reconcile itself leaves a running handoff's agents alone (reconcile.moving)."""
    from herdr_kit import handoff_progress
    handoff_progress.begin({"from": "s1", "to": "s2", "move": [{"agent": "api"}]})
    reconciled, clients, _ = opener
    with pytest.raises(SystemExit):
        cli.main(["open", "s2"])
    assert reconciled == [("s2", {})] and clients == ["s2"]


# --- hk profile and hk pool (the pool design, "Commands") -------------

OLD = ('[[session]]\nname = "a"\nenv = { CLAUDE_CONFIG_DIR = "~/.claude-a1" }\n'
       '[[session]]\nname = "b"\nenv = { CLAUDE_CONFIG_DIR = "~/.claude-b1" }\n')
TWO_POOLS = ('[[pool]]\nname = "work"\nhq = true\nsees = ["private"]\n[[pool]]\nname = "private"\n'
             '[[profile]]\nname = "acme"\npool = "work"\nenv = { CLAUDE_CONFIG_DIR = "~/.claude-work" }\n'
             '[[profile]]\nname = "home"\npool = "private"\nenv = { CLAUDE_CONFIG_DIR = "~/.claude-private" }\n'
             '[[session]]\nname = "w"\nprofile = "acme"\n[[session]]\nname = "p"\nprofile = "home"\n')


def test_profile_list_shows_implicit_profiles_of_an_old_config(home, write_config, capsys):
    write_config(OLD)
    cli.main(["profile", "list"])
    out = capsys.readouterr().out
    lines = out.splitlines()
    assert lines[0].split() == ["name", "pool", "config", "dir", "sessions"]
    assert lines[1].split() == ["claude-a1", "default", str(home / ".claude-a1"), "a", "(implicit)"]
    assert lines[2].split() == ["claude-b1", "default", str(home / ".claude-b1"), "b", "(implicit)"]
    assert "(implicit)" in out and len(lines) == 3


def test_profile_list_json(home, write_config, capsys):
    write_config(TWO_POOLS)
    cli.main(["profile", "list", "--json"])
    rows = json.loads(capsys.readouterr().out)
    assert rows == [
        {"name": "acme", "pool": "work", "config_dir": str(home / ".claude-work"), "sessions": ["w"], "implicit": False},
        {"name": "home", "pool": "private", "config_dir": str(home / ".claude-private"), "sessions": ["p"],
         "implicit": False}]


def test_profile_show_names_pool_dir_sessions_and_env_keys_not_values(home, write_config, capsys):
    write_config('[[profile]]\nname = "x"\nenv = { CLAUDE_CONFIG_DIR = "~/.cx", OPENAI_API_KEY = "sk-not-for-output" }\n'
                 '[[session]]\nname = "s"\nprofile = "x"\n')
    cli.main(["profile", "show", "x"])
    out = capsys.readouterr().out
    assert "x" in out and "default" in out and str(home / ".cx") in out and "s" in out
    assert "OPENAI_API_KEY" in out and "sk-not-for-output" not in out
    cli.main(["profile", "show", "x", "--json"])
    got = json.loads(capsys.readouterr().out)
    assert got["name"] == "x" and got["sessions"] == ["s"] and got["env_keys"] == ["CLAUDE_CONFIG_DIR", "OPENAI_API_KEY"]
    assert "sk-not-for-output" not in json.dumps(got)
    with pytest.raises(SystemExit) as e:
        cli.main(["profile", "show", "nope"])
    assert "no profile 'nope'" in str(e.value) and "x" in str(e.value)


def test_profile_show_marks_an_implicit_profile(home, write_config, capsys):
    write_config(OLD)
    cli.main(["profile", "show", "claude-a1"])
    assert "implicit" in capsys.readouterr().out


def test_profile_add_writes_the_table_and_a_backup(home, write_config, capsys):
    path = write_config('# my notes\n[[session]]\nname = "a"\n')
    before = path.read_text()
    cli.main(["profile", "add", "work", "--pool", "work", "--env", "CLAUDE_CONFIG_DIR=~/.claude-work",
              "--env", "OTHER_KEY=value one"])
    out = capsys.readouterr().out
    text = path.read_text()
    assert text.startswith(before.rstrip("\n")) and "# my notes" in text
    assert '[[profile]]\nname = "work"\npool = "work"\n' in text
    cfg = config.load(check_paths=False)
    prof = cfg.profile("work")
    assert prof.pool == "work" and prof.env["CLAUDE_CONFIG_DIR"] == str(home / ".claude-work")
    assert prof.env["OTHER_KEY"] == "value one" and not prof.implicit
    backups = list((home / ".local" / "state" / "herdr-kit" / "backups").glob("config.toml.bak-*"))
    assert len(backups) == 1 and backups[0].read_text() == before
    assert "backup" in out and str(backups[0]) in out


def test_profile_add_to_a_new_pool_says_so_in_one_line(home, write_config, capsys):
    write_config("")
    cli.main(["profile", "add", "work", "--pool", "work", "--env", "CLAUDE_CONFIG_DIR=~/.w1"])
    out = capsys.readouterr().out
    notes = [ln for ln in out.splitlines() if ln.startswith("note:")]
    assert len(notes) == 1 and "creates" in notes[0] and "pool 'work'" in notes[0] and "hk pool adopt" in notes[0]
    cli.main(["profile", "add", "work2", "--pool", "work", "--env", "CLAUDE_CONFIG_DIR=~/.w2"])
    assert "note:" not in capsys.readouterr().out          # the pool exists now
    cli.main(["profile", "add", "plain", "--env", "CLAUDE_CONFIG_DIR=~/.plain"])
    assert "note:" not in capsys.readouterr().out          # the default pool always exists


def test_profile_add_without_a_config_file_creates_it_and_needs_no_backup(home, capsys):
    from herdr_kit import config as config_mod
    cli.main(["profile", "add", "solo", "--env", "CLAUDE_CONFIG_DIR=~/.solo"])
    assert config_mod.load(check_paths=False).profile("solo")
    assert not (home / ".local" / "state" / "herdr-kit" / "backups").exists()


@pytest.mark.parametrize("args,why", [
    (["bad name"], "invalid profile name"),
    (["-x"], None),
    (["ok", "--pool", "Work"], "invalid pool name"),
    (["ok", "--env", "NOEQUALS"], "KEY=VALUE"),
    (["ok", "--env", "bad key=1"], "invalid environment key"),
    (["ok", "--env", "CLAUDE_CONFIG_DIR="], "CLAUDE_CONFIG_DIR"),
    (["ok", "--env", "A=1", "--env", "A=2"], "more than once"),
    (["claude-a1"], "already exists"),
])
def test_profile_add_refuses_bad_input_and_changes_nothing(home, write_config, capsys, args, why):
    path = write_config(OLD)
    before = path.read_text()
    with pytest.raises(SystemExit) as e:
        cli.main(["profile", "add", *args])
    if why:
        assert why in str(e.value)
    assert path.read_text() == before
    assert not (home / ".local" / "state" / "herdr-kit" / "backups").exists()


def test_profile_add_for_the_folder_of_an_implicit_profile_takes_its_sessions_over(home, write_config, capsys):
    """An explicit profile of a session's CLAUDE_CONFIG_DIR replaces the implicit one (how an existing account is named)."""
    write_config(OLD)
    cli.main(["profile", "add", "work", "--pool", "work", "--env", "CLAUDE_CONFIG_DIR=~/.claude-a1"])
    cfg = config.load(check_paths=False)
    assert cfg.session("a").profile == "work" and cfg.profile("work").pool == "work"
    assert cfg.profile("claude-a1") is None and cfg.session("b").profile == "claude-b1"


def test_profile_add_has_no_flag_that_moves_an_existing_profile(home, write_config):
    """A wall is never lowered by a command: re-running add for a profile that exists is refused, and there is no
    pool-changing verb."""
    path = write_config(TWO_POOLS)
    before = path.read_text()
    with pytest.raises(SystemExit):
        cli.main(["profile", "add", "acme", "--pool", "private"])
    assert path.read_text() == before
    with pytest.raises(SystemExit):
        cli.main(["profile", "move", "acme", "--pool", "private"])
    cli.main(["pool", "adopt", "acme", "--apply"])      # moves state, never the profile: the config is untouched
    assert path.read_text() == before


def test_profile_add_restores_the_config_when_the_result_would_not_load(home, write_config):
    path = write_config('[[profile]]\nname = "one"\nenv = { CLAUDE_CONFIG_DIR = "~/.same" }\n')
    before = path.read_text()
    with pytest.raises(SystemExit) as e:
        cli.main(["profile", "add", "two", "--env", "CLAUDE_CONFIG_DIR=~/.same"])
    assert "one config dir is one profile" in str(e.value)
    assert path.read_text() == before


def test_pool_list_json(home, write_config, capsys):
    write_config(TWO_POOLS)
    cli.main(["pool", "list", "--json"])
    rows = json.loads(capsys.readouterr().out)
    assert rows == [
        {"pool": "default", "profiles": [], "sessions": [], "hq": True, "sees": [], "declared": True},
        {"pool": "work", "profiles": ["acme"], "sessions": ["w"], "hq": True, "sees": ["private"], "declared": True},
        {"pool": "private", "profiles": ["home"], "sessions": ["p"], "hq": False, "sees": [], "declared": True}]


def test_pool_list_text_for_an_old_config_is_one_default_pool(home, write_config, capsys):
    write_config(OLD)
    cli.main(["pool", "list"])
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].split() == ["pool", "profiles", "sessions", "hq", "sees"]
    assert lines[1].split() == ["default", "claude-a1,claude-b1", "a,b", "yes", "-"] and len(lines) == 2


def test_profile_add_names_the_sessions_that_change_pool_even_for_an_existing_pool(home, write_config, capsys):
    write_config(TWO_POOLS + '[[session]]\nname = "x"\nenv = { CLAUDE_CONFIG_DIR = "~/.claude-x" }\n'
                 '[[session]]\nname = "y"\nenv = { CLAUDE_CONFIG_DIR = "~/.claude-y" }\n')
    cli.main(["profile", "add", "newone", "--pool", "work", "--env", "CLAUDE_CONFIG_DIR=~/.claude-x"])
    out = capsys.readouterr().out
    notes = [ln for ln in out.splitlines() if ln.startswith("note:")]
    assert len(notes) == 1 and "x (default -> work)" in notes[0] and "y (" not in notes[0]
    cfg = config.load(check_paths=False)
    assert cfg.session("x").profile == "newone" and cfg.session("y").profile == "claude-y"


def test_profile_add_names_a_session_on_the_default_folder_when_the_profile_has_none(home, write_config, capsys):
    write_config(TWO_POOLS + '[[session]]\nname = "plain"\n')
    cli.main(["profile", "add", "other", "--pool", "private"])
    assert "plain (default -> private)" in capsys.readouterr().out


@pytest.mark.parametrize("args", [["ok", "--env", "hunter2"], ["ok", "--env", "bad key=hunter2"]])
def test_profile_add_env_errors_never_echo_the_value(home, write_config, capsys, args):
    path = write_config(OLD)
    before = path.read_text()
    with pytest.raises(SystemExit) as e:
        cli.main(["profile", "add", *args])
    assert "hunter2" not in str(e.value) and "hunter2" not in "".join(capsys.readouterr())
    assert path.read_text() == before


def test_profile_add_that_cannot_write_says_nothing_changed(home, write_config, capsys):
    path = write_config(OLD)
    before = path.read_text()
    path.chmod(0o444)
    try:
        with pytest.raises(SystemExit) as e:
            cli.main(["profile", "add", "work", "--pool", "work"])
    finally:
        path.chmod(0o644)
    assert e.value.code not in (0, None) and "nothing changed" in str(e.value)
    assert path.read_text() == before


TWO_LEAVES = ('[[session]]\nname = "a"\nenv = { CLAUDE_CONFIG_DIR = "~/Volumes/work/.claude" }\n'
              '[[session]]\nname = "b"\n')


def test_profile_and_pool_list_show_two_implicit_profiles_with_one_leaf_name(home, write_config, capsys):
    """MED1: the same leaf name in two dirs is two profiles, and every view uses the same names."""
    write_config(TWO_LEAVES)
    cli.main(["profile", "list"])
    lines = capsys.readouterr().out.splitlines()
    assert [ln.split()[0] for ln in lines[1:]] == ["claude_work", "claude"]
    cli.main(["profile", "show", "claude_work"])
    assert "claude_work" in capsys.readouterr().out
    cli.main(["pool", "list"])
    assert "claude_work,claude" in capsys.readouterr().out
