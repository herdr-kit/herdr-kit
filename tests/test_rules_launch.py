# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Sessions of a managed repository start from its rules tree with a plugin of the tree's skills,
agents and commands; restarts take the current generation; sessions on older guards are restarted when
idle and told otherwise."""
import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest

from herdr_kit import config
from herdr_kit.rules import launch, tree

T0 = datetime(2026, 10, 27, 22, 0, tzinfo=timezone.utc)


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def world(tmp_path, home, write_config):
    app = tmp_path / "app"
    app.mkdir()
    git(app, "init", "-q", "-b", "main")
    files = {"CLAUDE.md": "rules\n",
             ".claude/settings.json": json.dumps({"disableAllHooks": True, "hooks": {"PreToolUse": [{"hooks": [
                 {"type": "command", "command": "$CLAUDE_PROJECT_DIR/.claude/hooks/g.sh"},
                 {"type": "command", "command": '"$CLAUDE_PROJECT_DIR"/.claude/hooks/g.sh --x'},
                 {"type": "command", "command": "other-tool"}]}]}}),
             ".claude/hooks/g.sh": "#!/bin/sh\n", ".claude/skills/s1/SKILL.md": "skill\n",
             ".claude/agents/a1.md": "agent\n", ".claude/commands/c1.md": "cmd\n", ".mcp.json": '{"mcpServers": {}}\n'}
    for rel, text in files.items():
        p = app / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
    git(app, "add", ".")
    git(app, "commit", "-q", "-m", "c")
    other = tmp_path / "other"
    other.mkdir()
    write_config('[[session]]\nname = "one"\nprojects = []\n[[rules.repo]]\n' f'path = "{app}"\n')
    cfg = config.load(check_paths=False)
    repo = cfg.rules[0]
    gen = tree.build(repo, git(app, "rev-parse", "HEAD"), [], T0)
    tree.flip(repo, gen)
    return SimpleNamespace(app=app, other=other, cfg=cfg, repo=repo, gen=gen, root=tree.rules_root(repo))


def test_managed_project_gets_l_flags(world):
    args = launch.flags_for(world.cfg, str(world.app))
    out = world.root / "launch" / world.gen.name
    assert args == ["--setting-sources", "user,local", "--settings", str(out / "settings.json"),
                    f"--add-dir={world.root / 'current'}", "--plugin-dir", str(out / "plugin")]


def test_settings_force_hooks_on_and_rewrite_project_dir_hooks(world):
    launch.flags_for(world.cfg, str(world.app))
    s = json.loads((world.root / "launch" / world.gen.name / "settings.json").read_text())
    assert s["disableAllHooks"] is False
    assert s["env"]["CLAUDE_CODE_ADDITIONAL_DIRECTORIES_CLAUDE_MD"] == "1"
    cmds = [h["command"] for m in s["hooks"]["PreToolUse"] for h in m["hooks"]]
    assert cmds == [f"{world.gen}/.claude/hooks/g.sh", f'"{world.gen}"/.claude/hooks/g.sh --x', "other-tool"]


def test_plugin_holds_copies_of_skills_agents_commands_and_mcp(world):
    launch.flags_for(world.cfg, str(world.app))
    plug = world.root / "launch" / world.gen.name / "plugin"
    assert json.loads((plug / ".claude-plugin" / "plugin.json").read_text())["name"] == "app"
    assert (plug / "skills" / "s1" / "SKILL.md").read_text() == "skill\n"
    assert (plug / "agents" / "a1.md").is_file() and (plug / "commands" / "c1.md").is_file()
    assert (plug / ".mcp.json").is_file()
    assert not any(p.is_symlink() for p in plug.rglob("*"))    # a plugin of symlinks loads nothing (spike)


def test_no_plugin_without_components(world, tmp_path):
    for rel in (".claude/skills", ".claude/agents", ".claude/commands", ".mcp.json"):
        git(world.app, "rm", "-rq", rel)
    git(world.app, "commit", "-q", "-m", "none")
    gen = tree.build(world.repo, git(world.app, "rev-parse", "HEAD"), [], T0)
    tree.flip(world.repo, gen)
    args = launch.flags_for(world.cfg, str(world.app))
    assert "--plugin-dir" not in args and args[:2] == ["--setting-sources", "user,local"]


def test_unmanaged_project_unchanged(world):
    assert launch.flags_for(world.cfg, str(world.other)) == []


def test_missing_tree_logged_not_silent(world):
    import os
    os.unlink(world.root / "current")
    assert launch.flags_for(world.cfg, str(world.app)) == []
    assert "no rules tree" in (world.root / "launch.log").read_text()


def test_restart_replaces_old_rules_flags(world):
    old = ["--model", "opus", "--setting-sources", "user,local", "--settings",
           str(world.root / "launch" / "old-gen" / "settings.json"), f"--add-dir={world.root / 'current'}",
           "--plugin-dir", str(world.root / "launch" / "old-gen" / "plugin"), "--add-dir", "/elsewhere",
           "-n", "Dev", "--resume", "sid"]
    got = launch.refresh_flags(world.cfg, str(world.app), old)
    assert got == ["--model", "opus", "--add-dir", "/elsewhere", "-n", "Dev",
                   *launch.flags_for(world.cfg, str(world.app)), "--resume", "sid"]


def test_start_agent_passes_the_flags(world, monkeypatch):
    from herdr_kit import herdr, reconcile
    calls = []
    monkeypatch.setattr(herdr, "call", lambda *a, **k: calls.append(a))
    proj = SimpleNamespace(agent="claude", agent_args=["--x"], path=str(world.app), models={}, name="app")
    monkeypatch.setattr(reconcile, "agent_command", lambda p, d: ["--x", "-n", d])
    reconcile.start_agent("one", proj, "w1:p1", "dev", "Dev", ("--resume", "s"), cfg=world.cfg)
    argv = list(calls[0])
    assert argv[argv.index("--") + 1:] == ["--x", "-n", "Dev", *launch.flags_for(world.cfg, str(world.app)),
                                          "--resume", "s"]


def test_restart_and_handoff_use_the_same_args(world, monkeypatch):
    from herdr_kit import reconcile, restart
    seen = {}
    monkeypatch.setattr(launch, "flags_for", lambda cfg, path, cdir=None: seen.setdefault("flags", ["--F", path]))
    assert launch.refresh_flags(world.cfg, str(world.app), ["-n", "Dev", "--resume", "s"]) == [
        "-n", "Dev", "--F", str(world.app), "--resume", "s"]
    assert hasattr(restart, "launch_args") and hasattr(reconcile, "start_agent")


def test_generation_of_argv(world):
    argv = ["claude", "--settings", str(world.root / "launch" / "g7" / "settings.json")]
    assert launch.generation_of(argv) == ("app", "g7")
    assert launch.generation_of(["claude", "--settings", "/x/settings.json"]) is None


AG = {"name": "dev", "pane_id": "w1:p1", "agent_status": "idle"}


def test_idle_session_on_old_guards_restarted(world, monkeypatch):
    spawned, told = [], []
    argv = ["claude", "--settings", str(world.root / "launch" / "old" / "settings.json")]
    launch.guard_tick(world.cfg, {"one": [dict(AG)]}, argv_of=lambda s, p: argv, spawn=spawned.append,
                      tell=lambda *a: told.append(a), now=1000.0)
    assert spawned == [["restart", "dev", "--session", "one", "--reason", "rules-guards", "--outside-window",
                        "rules-guards"]]
    assert told == []
    launch.guard_tick(world.cfg, {"one": [dict(AG)]}, argv_of=lambda s, p: argv, spawn=spawned.append,
                      tell=lambda *a: told.append(a), now=1000.0 + 600)
    assert len(spawned) == 1                                   # not again within the cooldown


def test_working_session_on_old_guards_only_notified(world):
    spawned, told = [], []
    argv = ["claude", "--settings", str(world.root / "launch" / "old" / "settings.json")]
    ag = dict(AG, agent_status="working")
    for t in (1000.0, 2000.0):
        launch.guard_tick(world.cfg, {"one": [ag]}, argv_of=lambda s, p: argv, spawn=spawned.append,
                          tell=lambda sess, name, text: told.append((sess, name, text)), now=t)
    assert spawned == [] and len(told) == 1
    assert told[0][:2] == ("one", "dev") and "older guards" in told[0][2]


def test_session_on_current_guards_left_alone(world):
    spawned = []
    argv = ["claude", "--settings", str(world.root / "launch" / world.gen.name / "settings.json")]
    launch.guard_tick(world.cfg, {"one": [dict(AG)]}, argv_of=lambda s, p: argv, spawn=spawned.append,
                      tell=lambda *a: None, now=1000.0)
    assert spawned == []


def test_project_dir_rewritten_anywhere_in_the_command(world):
    s = launch._settings_with(world.gen, {"hooks": {"PreToolUse": [{"hooks": [
        {"type": "command", "command": 'python3 "$CLAUDE_PROJECT_DIR/.claude/skills/x/guard.py"'},
        {"type": "command", "command": "sh ${CLAUDE_PROJECT_DIR}/.claude/hooks/g.sh $CLAUDE_PROJECT_DIRX"}]}]}})
    cmds = [h["command"] for m in s["hooks"]["PreToolUse"] for h in m["hooks"]]
    assert cmds == [f'python3 "{world.gen}/.claude/skills/x/guard.py"',
                    f"sh {world.gen}/.claude/hooks/g.sh $CLAUDE_PROJECT_DIRX"]


def test_tampered_launch_settings_are_rewritten(world):
    import os
    launch.flags_for(world.cfg, str(world.app))
    settings = world.root / "launch" / world.gen.name / "settings.json"
    assert not os.access(settings, os.W_OK)                 # read-only once written
    os.chmod(settings.parent, 0o755)
    os.chmod(settings, 0o644)
    settings.write_text('{"disableAllHooks": true}')
    launch.flags_for(world.cfg, str(world.app))
    assert json.loads(settings.read_text())["disableAllHooks"] is False


def test_tampered_launch_plugin_is_rewritten(world):
    import os
    launch.flags_for(world.cfg, str(world.app))
    skill = world.root / "launch" / world.gen.name / "plugin" / "skills" / "s1" / "SKILL.md"
    os.chmod(skill.parent, 0o755)
    os.chmod(skill, 0o644)
    skill.write_text("forged\n")
    launch.flags_for(world.cfg, str(world.app))
    assert skill.read_text() == "skill\n"


def test_text_only_change_does_not_restart(world):
    (world.app / "CLAUDE.md").write_text("rules v2\n")
    git(world.app, "commit", "-qam", "text")
    from datetime import timedelta
    gen2 = tree.build(world.repo, git(world.app, "rev-parse", "HEAD"), [], T0 + timedelta(seconds=1))
    tree.flip(world.repo, gen2)
    spawned, told = [], []
    argv = ["claude", "--settings", str(world.root / "launch" / world.gen.name / "settings.json")]
    for ag in (dict(AG), dict(AG, agent_status="working")):
        launch.guard_tick(world.cfg, {"one": [ag]}, argv_of=lambda s, p: argv, spawn=spawned.append,
                          tell=lambda *a: told.append(a), now=1000.0)
    assert spawned == [] and told == []                     # the guards did not change


def test_live_generations_from_ps(world, monkeypatch):
    out = (f"claude --settings {world.root}/launch/g1/settings.json -n Dev\n"
           "claude --settings /elsewhere/settings.json\nvim x\n")
    monkeypatch.setattr(launch, "_ps", lambda: out)
    assert launch.live_generations() == {("app", "g1")}


def test_hook_pointing_outside_the_tree_is_reported(world):
    import os
    s = launch._settings_with(world.gen, {"hooks": {"PreToolUse": [{"hooks": [
        {"type": "command", "command": "$CLAUDE_PROJECT_DIR/scripts/guard.sh"},
        {"type": "command", "command": "$CLAUDE_PROJECT_DIR/.claude/hooks/g.sh"}]}]}})
    assert launch.missing_hook_targets(world.gen, s) == [f"{world.gen}/scripts/guard.sh"]
    assert os.path.exists(f"{world.gen}/.claude/hooks/g.sh")


def test_guard_restarts_stop_after_a_restart_that_did_not_take(world):
    spawned, told = [], []
    old = ["claude", "--settings", str(world.root / "launch" / "old" / "settings.json")]
    two = [dict(AG), dict(AG, name="rev", pane_id="w1:p2")]
    launch.guard_tick(world.cfg, {"one": two}, argv_of=lambda s, p: old, spawn=spawned.append,
                      tell=lambda *a: told.append(a), now=1000.0)
    assert len(spawned) == 1
    # 10 minutes later dev still runs the old generation: the restart did not take, nothing more is restarted
    launch.guard_tick(world.cfg, {"one": two}, argv_of=lambda s, p: old, spawn=spawned.append,
                      tell=lambda *a: told.append(a), now=1600.0, outcome=lambda *a: "done")
    assert len(spawned) == 1 and launch.guards_stopped(world.cfg)


def test_a_refused_restart_does_not_stop_guard_restarts(world):
    # hk restart refused before acting (too short idle, a hold, a precheck): not a restart that did not take
    spawned = []
    old = ["claude", "--settings", str(world.root / "launch" / "old" / "settings.json")]
    two = [dict(AG), dict(AG, name="rev", pane_id="w1:p2")]
    kw = dict(argv_of=lambda s, p: old, spawn=spawned.append, tell=lambda *a: None, outcome=lambda *a: None)
    launch.guard_tick(world.cfg, {"one": two}, now=1000.0, **kw)
    launch.guard_tick(world.cfg, {"one": two}, now=1600.0, **kw)
    assert not launch.guards_stopped(world.cfg)
    assert [c[1] for c in spawned] == ["dev", "rev"]        # dev waits out its cooldown, rev is tried
    launch.guard_tick(world.cfg, {"one": two}, now=1000.0 + launch.RESTART_COOLDOWN + 1, **kw)
    assert [c[1] for c in spawned][-1] == "dev"           # and dev is tried again after it


def test_a_declined_restart_does_not_stop_guard_restarts(world):
    spawned = []
    old = ["claude", "--settings", str(world.root / "launch" / "old" / "settings.json")]
    kw = dict(argv_of=lambda s, p: old, spawn=spawned.append, tell=lambda *a: None, outcome=lambda *a: "declined")
    launch.guard_tick(world.cfg, {"one": [dict(AG)]}, now=1000.0, **kw)
    launch.guard_tick(world.cfg, {"one": [dict(AG)]}, now=1600.0, **kw)
    assert not launch.guards_stopped(world.cfg)


def test_a_restart_still_running_is_waited_for(world):
    spawned = []
    old = ["claude", "--settings", str(world.root / "launch" / "old" / "settings.json")]
    two = [dict(AG), dict(AG, name="rev", pane_id="w1:p2")]
    state = {"o": "running"}
    kw = dict(argv_of=lambda s, p: old, spawn=spawned.append, tell=lambda *a: None, outcome=lambda *a: state["o"])
    launch.guard_tick(world.cfg, {"one": two}, now=1000.0, **kw)
    launch.guard_tick(world.cfg, {"one": two}, now=1600.0, **kw)
    assert len(spawned) == 1 and not launch.guards_stopped(world.cfg)    # one restart at a time, no verdict yet
    state["o"] = "done"
    launch.guard_tick(world.cfg, {"one": two}, now=2200.0, **kw)
    assert len(spawned) == 1 and launch.guards_stopped(world.cfg)


def test_restart_outcome_from_the_log(world, tmp_path, monkeypatch):
    import json
    from herdr_kit import compact
    log = tmp_path / "log.ndjson"
    monkeypatch.setattr(compact, "log_path", lambda: log)

    def put(action, at, agent="dev"):
        with open(log, "a") as fh:
            fh.write(json.dumps({"at": compact.iso(at), "session": "one", "agent": agent, "action": action,
                                 "kind": "restart"}) + "\n")
    assert launch._restart_outcome("one", "dev", 1000.0) is None
    put("restarted", 900.0)                                   # an older restart does not count
    put("restart_prepare", 1010.0, agent="rev")
    assert launch._restart_outcome("one", "dev", 1000.0) is None
    put("restart_prepare", 1010.0)
    assert launch._restart_outcome("one", "dev", 1000.0) == "running"
    put("restart_stopped", 1100.0)
    assert launch._restart_outcome("one", "dev", 1000.0) == "declined"
    put("restart_prepare", 1200.0)
    put("restarted", 1300.0)
    assert launch._restart_outcome("one", "dev", 1000.0) == "done"


def test_guard_restarts_continue_after_one_that_took(world):
    spawned = []
    cur = ["claude", "--settings", str(world.root / "launch" / world.gen.name / "settings.json")]
    old = ["claude", "--settings", str(world.root / "launch" / "old" / "settings.json")]
    argv = {"w1:p1": old, "w1:p2": old}
    two = [dict(AG), dict(AG, name="rev", pane_id="w1:p2")]
    launch.guard_tick(world.cfg, {"one": two}, argv_of=lambda s, p: argv[p], spawn=spawned.append,
                      tell=lambda *a: None, now=1000.0)
    argv["w1:p1"] = cur
    launch.guard_tick(world.cfg, {"one": two}, argv_of=lambda s, p: argv[p], spawn=spawned.append,
                      tell=lambda *a: None, now=1600.0)
    assert [c[1] for c in spawned] == ["dev", "rev"]


def test_restart_drops_rules_flags_without_rules_config(world, write_config):
    from herdr_kit import config
    write_config('[[session]]\nname = "one"\nprojects = []\n')
    cfg = config.load(check_paths=False)
    old = ["--setting-sources", "user,local", "--settings", str(world.root / "launch" / "g" / "settings.json"),
           f"--add-dir={world.root / 'current'}", "--resume", "s"]
    assert launch.refresh_flags(cfg, str(world.app), old) == ["--resume", "s"]


def test_quoted_hook_target_outside_the_tree_is_reported(world):
    s = launch._settings_with(world.gen, {"hooks": {"PreToolUse": [{"hooks": [
        {"type": "command", "command": '"$CLAUDE_PROJECT_DIR"/scripts/guard.sh --x'}]}]}})
    assert launch.missing_hook_targets(world.gen, s) == [f"{world.gen}/scripts/guard.sh"]


BARE = ["claude", "--resume", "s"]


def test_idle_session_without_rules_flags_restarted(world):
    # resumed by hand (or by an older start path): no `--settings` of a generation, cwd in a managed repository
    spawned = []
    launch.guard_tick(world.cfg, {"one": [dict(AG)]}, argv_of=lambda s, p: BARE, cwd_of=lambda s, p: str(world.app),
                      spawn=spawned.append, tell=lambda *a: None, now=1000.0)
    assert spawned == [["restart", "dev", "--session", "one", "--reason", "rules-guards", "--outside-window",
                        "rules-guards"]]
    assert launch.without_flags() == ["one/dev"]


def test_working_session_without_rules_flags_only_notified(world):
    spawned, told = [], []
    ag = dict(AG, agent_status="working")
    for t in (1000.0, 2000.0):
        launch.guard_tick(world.cfg, {"one": [ag]}, argv_of=lambda s, p: BARE, cwd_of=lambda s, p: str(world.app),
                          spawn=spawned.append, tell=lambda sess, name, text: told.append(text), now=t)
    assert spawned == [] and len(told) == 1 and "without the rules tree" in told[0]


def test_session_without_flags_outside_managed_repos_left_alone(world):
    spawned = []
    launch.guard_tick(world.cfg, {"one": [dict(AG)]}, argv_of=lambda s, p: BARE,
                      cwd_of=lambda s, p: str(world.other), spawn=spawned.append, tell=lambda *a: None, now=1000.0)
    assert spawned == [] and launch.without_flags() == []


def test_restart_that_left_the_session_without_flags_stops_restarts(world):
    spawned = []
    kw = dict(argv_of=lambda s, p: BARE, cwd_of=lambda s, p: str(world.app), spawn=spawned.append,
              tell=lambda *a: None)
    launch.guard_tick(world.cfg, {"one": [dict(AG)]}, now=1000.0, **kw)
    launch.guard_tick(world.cfg, {"one": [dict(AG)]}, now=1600.0, outcome=lambda *a: "done", **kw)
    assert len(spawned) == 1 and launch.guards_stopped(world.cfg)


def test_doctor_names_sessions_without_rules_flags(world):
    from herdr_kit.rules import daemon
    launch.guard_tick(world.cfg, {"one": [dict(AG, agent_status="working")]}, argv_of=lambda s, p: BARE,
                      cwd_of=lambda s, p: str(world.app), spawn=lambda a: None, tell=lambda *a: None, now=1000.0)
    rows = []
    daemon.doctor_check(world.cfg, lambda state, what, hint="", id=None, **k: rows.append((state, what, id)))
    assert any(i == "rules_flags" and "one/dev" in what for _, what, i in rows)


def test_open_breaker_clears_the_without_flags_list(world):
    # the list doctor shows comes from the last full tick; with restarts stopped no tick scans, so none is shown
    kw = dict(argv_of=lambda s, p: BARE, cwd_of=lambda s, p: str(world.app), spawn=lambda a: None,
              tell=lambda *a: None)
    launch.guard_tick(world.cfg, {"one": [dict(AG)]}, now=1000.0, **kw)
    assert launch.without_flags() == ["one/dev"]
    launch.guard_tick(world.cfg, {"one": [dict(AG)]}, now=1600.0, outcome=lambda *a: "done", **kw)
    assert launch.guards_stopped(world.cfg) and launch.without_flags() == []


def manual(world, write_config):
    """The repository of `world` with guard_restarts = false."""
    write_config('[[session]]\nname = "one"\nprojects = []\n[[rules.repo]]\n'
                 f'path = "{world.app}"\nguard_restarts = false\n')
    return config.load(check_paths=False)


@pytest.mark.parametrize("status", ["idle", "working"])
def test_guard_restarts_false_neither_restarts_nor_tells_a_session_without_flags(world, write_config, status):
    """The api project, 2026-11-02: its sessions go on the tree one at a time, and main and isolation never during a
    train or a production act. The daemon's restart skips the night window, so it may not pick the session."""
    spawned, told = [], []
    launch.guard_tick(manual(world, write_config), {"one": [{**AG, "agent_status": status}]}, now=1000.0,
                      argv_of=lambda s, p: BARE, cwd_of=lambda s, p: str(world.app), spawn=spawned.append,
                      tell=lambda *a: told.append(a))
    assert spawned == [] and told == []
    assert launch.without_flags() == ["one/dev"]


def test_guard_restarts_false_leaves_a_session_on_an_older_generation_alone(world, write_config):
    cfg = manual(world, write_config)
    spawned, told = [], []
    old = ["claude", "--settings", str(world.root / "launch" / "20200101T000000-aaaaaaa-old" / "settings.json")]
    launch.guard_tick(cfg, {"one": [dict(AG)]}, now=1000.0, argv_of=lambda s, p: old, cwd_of=lambda s, p: str(world.app),
                      spawn=spawned.append, tell=lambda *a: told.append(a))
    assert spawned == [] and told == []


def test_guard_restarts_defaults_to_on(world):
    assert world.repo.guard_restarts is True


IMPORTS = {"hasClaudeMdExternalIncludesApproved": True, "hasClaudeMdExternalIncludesWarningShown": True}


def profile(cdir, projects, **rest):
    f = cdir / ".claude.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({**rest, "projects": projects}))
    return f


def test_start_approves_the_trees_imports_in_its_profile(world, tmp_path):
    """The tree's CLAUDE.md imports files outside the checkout; a profile that never approved them stops the agent on
    "Allow external CLAUDE.md file imports?" (default No): herdr at the sess-d -> sess-a handoff, 2026-11-02 06:55,
    blocked until the owner answered at 10:40."""
    cdir = tmp_path / "prof"
    f = profile(cdir, {str(world.app): {"hasTrustDialogAccepted": True, "lastCost": 5}}, numStartups=7)
    assert launch.flags_for(world.cfg, str(world.app), cdir=cdir)
    out = json.loads(f.read_text())
    assert out["numStartups"] == 7
    assert out["projects"][str(world.app)] == {"hasTrustDialogAccepted": True, "lastCost": 5, **IMPORTS}
    assert [json.loads(b.read_text())["projects"][str(world.app)] for b in cdir.glob(".claude.json.bak-*")] == [
        {"hasTrustDialogAccepted": True, "lastCost": 5}]
    assert "external imports approved" in (world.root / "launch.log").read_text()


TRUST = {"hasTrustDialogAccepted": True}


def test_start_trusts_the_rules_folder_in_its_profile(world, tmp_path):
    """The session gets `--add-dir` on the tree; a profile that does not trust that folder stops the agent on "Adding
    a new directory" (default No, exit), and the answer holds for one session only: herdr and the agents of the
    second managed repository at the handoffs of 2026-12-02 and 2026-12-04 and at a restart on 2026-12-02."""
    cdir = tmp_path / "prof"
    f = profile(cdir, {})
    assert launch.flags_for(world.cfg, str(world.app), cdir=cdir)
    assert json.loads(f.read_text())["projects"][str(world.root)] == TRUST
    assert len(list(cdir.glob(".claude.json.bak-*"))) == 1
    assert "rules folder trusted" in (world.root / "launch.log").read_text()


def test_only_the_rules_folder_of_the_repository_is_trusted(world, tmp_path):
    """Not its parent (every repository's rules), not the state folder, not the checkout or another configured path."""
    f = profile(tmp_path / "prof", {})
    launch.flags_for(world.cfg, str(world.app), cdir=tmp_path / "prof")
    projects = json.loads(f.read_text())["projects"]
    assert [k for k, v in projects.items() if v.get("hasTrustDialogAccepted")] == [str(world.root)]
    assert world.root == config.state_dir() / "rules" / world.repo.name


def test_the_trusted_folder_covers_every_generation(world, tmp_path):
    flags = launch.flags_for(world.cfg, str(world.app), cdir=tmp_path / "prof")
    add_dir = next(a for a in flags if a.startswith("--add-dir="))[len("--add-dir="):]
    assert Path(add_dir).parent == world.root


def test_a_symlinked_rules_root_is_trusted_as_written_and_resolved(world, tmp_path, monkeypatch):
    real = config.state_dir().parent
    link = tmp_path / "statelink"
    link.symlink_to(real)
    monkeypatch.setenv("XDG_STATE_HOME", str(link))
    f = profile(tmp_path / "prof", {})
    assert launch.flags_for(world.cfg, str(world.app), cdir=tmp_path / "prof")
    projects = json.loads(f.read_text())["projects"]
    written = link / "herdr-kit" / "rules" / world.repo.name
    assert projects[str(written)] == TRUST
    assert projects[str(Path(os.path.realpath(written)))] == TRUST


def test_only_the_missing_answer_is_written(world, tmp_path):
    cdir = tmp_path / "prof"
    f = profile(cdir, {str(world.root): {**TRUST, "lastCost": 3}})
    launch.flags_for(world.cfg, str(world.app), cdir=cdir)
    projects = json.loads(f.read_text())["projects"]
    assert projects == {str(world.root): {**TRUST, "lastCost": 3}, str(world.app): IMPORTS}
    assert len(list(cdir.glob(".claude.json.bak-*"))) == 1
    assert "rules folder trusted" not in (world.root / "launch.log").read_text()


def test_a_cwd_inside_the_checkout_is_approved_with_the_checkout(world, tmp_path):
    (world.app / "sub").mkdir()
    f = profile(tmp_path / "prof", {})
    launch.flags_for(world.cfg, str(world.app / "sub"), cdir=tmp_path / "prof")
    projects = json.loads(f.read_text())["projects"]
    assert projects == {str(world.app): IMPORTS, str(world.app / "sub"): IMPORTS, str(world.root): TRUST}


def test_a_profile_that_approved_them_is_left_as_it_is(world, tmp_path):
    f = profile(tmp_path / "prof", {str(world.app): dict(IMPORTS), str(world.root): dict(TRUST)})
    before = f.read_text()
    launch.flags_for(world.cfg, str(world.app), cdir=tmp_path / "prof")
    assert f.read_text() == before and not list((tmp_path / "prof").glob(".claude.json.bak-*"))


def test_an_unmanaged_repository_leaves_the_profile_alone(world, tmp_path):
    assert launch.flags_for(world.cfg, str(world.other), cdir=tmp_path / "prof") == []
    assert not (tmp_path / "prof" / ".claude.json").exists()


def test_a_profile_that_is_not_json_does_not_stop_the_start(world, tmp_path):
    f = tmp_path / "prof" / ".claude.json"
    f.parent.mkdir()
    f.write_text("{oops")
    assert launch.flags_for(world.cfg, str(world.app), cdir=tmp_path / "prof")
    assert f.read_text() == "{oops"
    assert "external imports not approved" in (world.root / "launch.log").read_text()
    assert not (tmp_path / "prof" / ".claude.json.lock").exists()


def test_approval_waits_for_the_lock_of_a_live_claude_and_keeps_what_it_saved(world, tmp_path, monkeypatch):
    """HQ on #232: a profile written beside a live claude of the same profile loses a save."""
    from herdr_kit import handoff
    f = profile(tmp_path / "prof", {}, numStartups=7)
    lock = tmp_path / "prof" / ".claude.json.lock"
    lock.mkdir()

    def sleep(_):
        if lock.exists():
            f.write_text(json.dumps({**json.loads(f.read_text()), "numStartups": 8}))
            lock.rmdir()
    monkeypatch.setattr(handoff.time, "sleep", sleep)
    assert launch.flags_for(world.cfg, str(world.app), cdir=tmp_path / "prof")
    out = json.loads(f.read_text())
    assert out["numStartups"] == 8 and out["projects"][str(world.app)] == IMPORTS


def test_a_lock_that_stays_live_does_not_stop_the_start(world, tmp_path, monkeypatch):
    from herdr_kit import handoff
    f = profile(tmp_path / "prof", {})
    before = f.read_text()
    (tmp_path / "prof" / ".claude.json.lock").mkdir()
    monkeypatch.setattr(handoff, "PROFILE_LOCK_WAIT", 0)
    assert launch.flags_for(world.cfg, str(world.app), cdir=tmp_path / "prof")
    assert f.read_text() == before
    assert "external imports not approved" in (world.root / "launch.log").read_text()


def test_start_agent_approves_in_the_sessions_profile(world, monkeypatch, write_config, home):
    from herdr_kit import herdr, reconcile
    cdir = home / ".claude_x"
    write_config('[[session]]\nname = "one"\nprojects = []\n[session.env]\n'
                 f'CLAUDE_CONFIG_DIR = "{cdir}"\n[[rules.repo]]\npath = "{world.app}"\n')
    cfg = config.load(check_paths=False)
    monkeypatch.setattr(herdr, "call", lambda *a, **k: None)
    monkeypatch.setattr(reconcile, "agent_command", lambda p, d: ["-n", d])
    proj = SimpleNamespace(agent="claude", agent_args=[], path=str(world.app), models={}, name="app")
    reconcile.start_agent("one", proj, "w1:p1", "dev", "Dev", cfg=cfg)
    assert json.loads((cdir / ".claude.json").read_text())["projects"][str(world.app)] == IMPORTS


def test_restart_approves_in_the_agents_profile(world, tmp_path):
    launch.refresh_flags(world.cfg, str(world.app), ["-n", "Dev", "--resume", "s"], cdir=tmp_path / "prof")
    assert json.loads((tmp_path / "prof" / ".claude.json").read_text())["projects"][str(world.app)] == IMPORTS


def test_the_guard_restart_child_has_no_caller_identity(monkeypatch):
    """The daemon starts `hk restart` as a person to the wall, also when it runs from a Herdr pane."""
    for k, v in (("HERDR_ENV", "1"), ("HERDR_SESSION", "sw"), ("HERDR_SOCKET_PATH", "/x/s.sock"),
                 ("HERDR_BIN_PATH", "/opt/herdr/bin/herdr")):
        monkeypatch.setenv(k, v)
    seen = []
    monkeypatch.setattr(subprocess, "Popen", lambda argv, **kw: seen.append((argv, kw)))
    launch._spawn(["restart", "dev"])
    env = seen[0][1]["env"]
    assert not {"HERDR_ENV", "HERDR_SESSION", "HERDR_SOCKET_PATH"} & set(env)
    assert env["HERDR_BIN_PATH"] == "/opt/herdr/bin/herdr"


def declare_markets(world, *names):
    """A new current generation whose settings.json also declares `names` as marketplaces and enables a plugin."""
    p = world.app / ".claude" / "settings.json"
    data = json.loads(p.read_text())
    data["extraKnownMarketplaces"] = {n: {"source": {"source": "github", "repo": f"o/{n}"}} for n in names}
    data["enabledPlugins"] = {f"p@{names[0]}": True}
    p.write_text(json.dumps(data))
    git(world.app, "add", ".")
    git(world.app, "commit", "-q", "-m", "markets")
    gen = tree.build(world.repo, git(world.app, "rev-parse", "HEAD"), [], T0.replace(hour=23))
    tree.flip(world.repo, gen)
    return gen


def market_profile(cdir, declared=(), known=()):
    pinned = {n: {"source": {"source": "github", "repo": f"o/{n}", "ref": "v1"}} for n in declared}
    (cdir / "plugins").mkdir(parents=True, exist_ok=True)
    (cdir / "settings.json").write_text(json.dumps({"extraKnownMarketplaces": pinned}))
    (cdir / "plugins" / "known_marketplaces.json").write_text(json.dumps({n: {"source": {}} for n in known}))
    return cdir


def settings_file(args):
    return Path(args[args.index("--settings") + 1])


def launched(args):
    return json.loads(settings_file(args).read_text())


def test_a_marketplace_the_profile_declares_is_left_to_the_profile(world, tmp_path):
    declare_markets(world, "acme", "fresh")
    s = launched(launch.flags_for(world.cfg, str(world.app), market_profile(tmp_path / "p", declared=["acme"])))
    assert s["extraKnownMarketplaces"] == {"fresh": {"source": {"source": "github", "repo": "o/fresh"}}}
    assert s["enabledPlugins"] == {"p@acme": True}
    assert "marketplace acme" in (world.root / "launch.log").read_text()


def test_a_marketplace_the_profile_only_knows_is_left_to_the_profile(world, tmp_path):
    declare_markets(world, "acme")
    args = launch.flags_for(world.cfg, str(world.app), market_profile(tmp_path / "p", known=["acme"]))
    assert "extraKnownMarketplaces" not in launched(args)


def test_a_marketplace_new_to_the_profile_stays(world, tmp_path):
    declare_markets(world, "acme")
    args = launch.flags_for(world.cfg, str(world.app), market_profile(tmp_path / "p", declared=["other"], known=["other"]))
    assert list(launched(args)["extraKnownMarketplaces"]) == ["acme"]


def test_without_a_profile_the_default_one_counts(world, home):
    declare_markets(world, "acme")
    market_profile(home / ".claude", declared=["acme"])
    assert "extraKnownMarketplaces" not in launched(launch.flags_for(world.cfg, str(world.app)))


def test_profiles_with_different_marketplaces_do_not_share_a_launch_file(world, tmp_path):
    gen = declare_markets(world, "acme")
    pinned, fresh = market_profile(tmp_path / "a", declared=["acme"]), market_profile(tmp_path / "b")
    first = launch.flags_for(world.cfg, str(world.app), pinned)
    second = launch.flags_for(world.cfg, str(world.app), fresh)
    assert settings_file(first) != settings_file(second)
    assert "extraKnownMarketplaces" not in launched(first)                  # still so after the other profile's start
    assert list(launched(second)["extraKnownMarketplaces"]) == ["acme"]
    assert settings_file(second) == world.root / "launch" / gen.name / "settings.json"    # nothing left out
    inode = settings_file(first).stat().st_ino
    assert launch.flags_for(world.cfg, str(world.app), pinned) == first and settings_file(first).stat().st_ino == inode
    assert "written again" not in (world.root / "launch.log").read_text()
    for args in (first, second):
        assert launch.generation_of(["claude", *args]) == ("app", gen.name)
        assert Path(args[args.index("--plugin-dir") + 1]).parent == settings_file(args).parent


def test_a_running_session_on_a_variant_keeps_its_generation_live(world, tmp_path, monkeypatch):
    gen = declare_markets(world, "acme")
    args = launch.flags_for(world.cfg, str(world.app), market_profile(tmp_path / "p", declared=["acme"]))
    monkeypatch.setattr(launch, "_ps", lambda: "claude " + " ".join(args) + "\n")
    assert launch.live_generations() == {("app", gen.name)}


@pytest.mark.parametrize("text", ["{not json", "[1]", '{"extraKnownMarketplaces": 3}'])
def test_profile_files_that_cannot_be_read_leave_the_declaration(world, tmp_path, text):
    declare_markets(world, "acme")
    cdir = market_profile(tmp_path / "p")
    (cdir / "settings.json").write_text(text)
    (cdir / "plugins" / "known_marketplaces.json").write_text(text)
    assert list(launched(launch.flags_for(world.cfg, str(world.app), cdir))["extraKnownMarketplaces"]) == ["acme"]
