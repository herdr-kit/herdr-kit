# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`hk rules check` (SessionStart), `hk rules log` (InstructionsLoaded) and `hk rules guard` (PreToolUse)."""
import io
import json
import subprocess
from datetime import datetime, timezone

import pytest

from herdr_kit import config
from herdr_kit.rules import check, refresh, tree

T0 = datetime(2026, 10, 27, 22, 0, tzinfo=timezone.utc)


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


def put(repo, files, msg="c"):
    for rel, text in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        git(repo, "add", rel)
    git(repo, "commit", "-q", "-m", msg)


@pytest.fixture
def world(tmp_path, home, write_config):
    origin = tmp_path / "origin.git"
    git(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    up = tmp_path / "up"
    git(tmp_path, "clone", "-q", str(origin), str(up))
    put(up, {"CLAUDE.md": "rules v1\n", "AGENTS.md": "agents v1\n", ".claude/guard.json": '{"a": 1}\n'})
    git(up, "push", "-q", "origin", "HEAD:refs/heads/main")
    app = tmp_path / "app"
    git(tmp_path, "clone", "-q", str(origin), str(app))
    write_config('[[session]]\nname = "one"\nprojects = []\n[[rules.repo]]\n'
                 f'path = "{app}"\n')
    cfg = config.load(check_paths=False)

    class W:
        pass
    w = W()
    w.origin, w.up, w.app, w.cfg, w.repo = origin, up, app, cfg, cfg.rules[0]

    def upstream(files):
        if files:
            put(up, files)
            git(up, "push", "-q", "origin", "HEAD:refs/heads/main")
        res = refresh.refresh(cfg, w.repo, gh=lambda a: [], run_accept=lambda a: 1, notify=lambda t: None,
                              now=datetime.now(timezone.utc), name="own/app")
        assert res["error"] is None, res
    w.upstream = upstream
    upstream({})
    return w


def event(cwd, source="startup", sid="s1"):
    return {"session_id": sid, "cwd": str(cwd), "hook_event_name": "SessionStart", "source": source}


def test_check_silent_when_in_sync(world):
    assert check.check(event(world.app), world.cfg) is None


def test_check_names_stale_file_and_current_path(world):
    world.upstream({"CLAUDE.md": "rules v2\n"})
    text = check.check(event(world.app), world.cfg)
    cur = tree.rules_root(world.repo) / "current"
    assert "1 agent file(s) loaded here differ from the rules in force" in text
    assert f"CLAUDE.md — current copy {cur}/CLAUDE.md" in text
    assert "+rules v2" in text and "-rules v1" in text
    assert "The current copy overrides what you loaded" in text


def test_check_in_a_subdirectory_and_a_linked_worktree(world):
    world.upstream({"CLAUDE.md": "rules v2\n"})
    (world.app / "src").mkdir()
    assert "CLAUDE.md — current copy" in check.check(event(world.app / "src"), world.cfg)
    wt = world.app.parent / "app-wt"
    git(world.app, "worktree", "add", "-q", "--detach", str(wt), "HEAD")
    assert "CLAUDE.md — current copy" in check.check(event(wt), world.cfg)


def test_check_local_edit_is_named(world):
    (world.app / "CLAUDE.md").write_text("my local edit\n")
    text = check.check(event(world.app), world.cfg)
    assert "CLAUDE.md: local edit (not committed)" in text
    assert "differ from the rules in force" not in text


def test_check_own_branch_files_are_not_mismatch(world):
    git(world.app, "checkout", "-q", "-b", "feat")
    put(world.app, {"CLAUDE.md": "rules of my branch\n"})
    world.upstream({"AGENTS.md": "agents v2\n"})
    git(world.app, "fetch", "-q", "origin")
    text = check.check(event(world.app), world.cfg)
    assert "AGENTS.md — current copy" in text
    assert "CLAUDE.md — current copy" not in text


def test_session_reading_from_the_tree_gets_no_checkout_notice(world):
    world.upstream({"CLAUDE.md": "rules v2\n"})
    cur = tree.current(world.repo)
    check.log_loaded({"session_id": "s1", "file_path": str(tree.rules_root(world.repo) / "current" / "CLAUDE.md"),
                      "load_reason": "session_start"})
    assert check.check(event(world.app, sid="s1"), world.cfg) is None
    (line,) = (config.state_dir() / "rules" / "loaded" / "s1.jsonl").read_text().splitlines()
    assert json.loads(line)["path"] == str(cur / "CLAUDE.md")          # the resolved generation, not `current`


def test_notice_has_no_full_copy(world):
    world.upstream({"CLAUDE.md": "".join(f"line {i}\n" for i in range(200))})
    text = check.check(event(world.app), world.cfg)
    assert len(text.splitlines()) < 40
    assert "line 199" not in text


def test_settings_local_with_bypass_keys_reported(world):
    p = world.app / ".claude" / "settings.local.json"
    p.write_text(json.dumps({"disableAllHooks": True, "permissions": {"defaultMode": "bypassPermissions",
                                                                       "allow": ["Bash(*)"]}}))
    text = check.check(event(world.app), world.cfg)
    assert ".claude/settings.local.json sets disableAllHooks, permissions.defaultMode, permissions.allow" in text


def test_plugin_config_differs_reported(world):
    world.upstream({".claude/guard.json": '{"a": 2}\n'})
    text = check.check(event(world.app), world.cfg)
    assert ".claude/guard.json differs from the rules in force" in text
    assert "plugins read it from the project directory" in text


def test_check_unmanaged_behind_warns_with_prs(world, tmp_path):
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", str(world.origin), str(other))
    put(world.up, {"CLAUDE.md": "rules v9\n"})
    git(world.up, "push", "-q", "origin", "HEAD:refs/heads/main")
    git(other, "fetch", "-q", "origin")
    prs = [{"number": 5, "files": [{"path": "CLAUDE.md"}]}, {"number": 6, "files": [{"path": "src/x.py"}]}]
    text = check.check(event(other), world.cfg, gh=lambda args: prs, name="own/other")
    assert "1 commit(s) behind origin/main" in text
    assert "#5" in text and "#6" not in text


def test_check_unmanaged_in_sync_is_silent(world, tmp_path):
    other = tmp_path / "other"
    git(tmp_path, "clone", "-q", str(world.origin), str(other))
    assert check.check(event(other), world.cfg, gh=lambda args: [], name="own/other") is None


def test_check_outside_git_is_silent(world, tmp_path):
    (tmp_path / "plain").mkdir()
    assert check.check(event(tmp_path / "plain"), world.cfg) is None


def run_cli(args, stdin, monkeypatch, capsys):
    from herdr_kit import cli
    monkeypatch.setattr("sys.stdin", io.StringIO(stdin))
    try:
        cli.main(args)
        code = 0
    except SystemExit as e:
        code = e.code
    out = capsys.readouterr()
    return code, out.out, out.err


def test_check_never_raises(world, monkeypatch, capsys):
    for garbage in ("", "not json", "[]", '{"cwd": 5}'):
        assert run_cli(["rules", "check"], garbage, monkeypatch, capsys) == (0, "", "")


def test_cli_check_emits_session_start_context(world, monkeypatch, capsys):
    world.upstream({"CLAUDE.md": "rules v2\n"})
    code, out, _ = run_cli(["rules", "check"], json.dumps(event(world.app)), monkeypatch, capsys)
    ans = json.loads(out)["hookSpecificOutput"]
    assert code == 0 and ans["hookEventName"] == "SessionStart" and "CLAUDE.md" in ans["additionalContext"]


def test_rules_guard_refuses_write_under_rules(world):
    root = tree.rules_root(world.repo)
    deny = check.guard({"tool_name": "Write", "tool_input": {"file_path": str(root / "current" / "CLAUDE.md")}})
    assert deny and "rules tree" in deny
    assert check.guard({"tool_name": "Edit", "tool_input": {"file_path": str(world.app / "CLAUDE.md")}}) is None
    assert check.guard({"tool_name": "NotebookEdit", "tool_input": {"notebook_path": str(root / "x.ipynb")}})
    assert check.guard({"tool_name": "Write", "tool_input": {}}) is None


def test_status_lists_sessions_on_old_generation(world):
    old = tree.current(world.repo)
    check.log_loaded({"session_id": "s-old", "file_path": str(old / "CLAUDE.md")})
    world.upstream({"CLAUDE.md": "rules v2\n"})
    check.log_loaded({"session_id": "s-new", "file_path": str(tree.current(world.repo) / "CLAUDE.md")})
    (row,) = refresh.status(world.cfg)
    assert row["sessions_on_old"] == ["s-old"]


def test_doctor_warns_profile_without_hooks(world, tmp_path):
    prof = tmp_path / "prof"
    prof.mkdir()
    (prof / "settings.json").write_text(json.dumps({"hooks": {"SessionStart": [
        {"hooks": [{"type": "command", "command": "hk rules check || true"}]}]}}))
    rows = []
    check.doctor_profiles([str(prof)], lambda state, what, hint="", id=None, **k: rows.append(what))
    assert len(rows) == 2 and "rules log" in rows[0] and "rules guard" in rows[1]


def test_fast_path_hooks_as_processes(world, tmp_path):
    import os
    import sys
    env = {**os.environ, "PYTHONPATH": str(__import__("pathlib").Path(__file__).parents[1] / "lib")}
    root = tree.rules_root(world.repo)

    def hk(*args, stdin):
        return subprocess.run([sys.executable, "-m", "herdr_kit", "rules", *args], input=stdin, text=True,
                              capture_output=True, env=env)
    r = hk("guard", stdin=json.dumps({"tool_name": "Write", "tool_input": {"file_path": str(root / "x")}}))
    assert r.returncode == 2 and "rules tree" in r.stderr
    assert hk("guard", stdin=json.dumps({"tool_name": "Write", "tool_input": {"file_path": str(tmp_path / "x")}}
                                        )).returncode == 0
    assert hk("guard", stdin="garbage").returncode == 0
    f = world.app / "CLAUDE.md"
    r = hk("log", stdin=json.dumps({"session_id": "s9", "file_path": str(f), "load_reason": "session_start"}))
    assert r.returncode == 0 and check.loaded_paths("s9") == [os.path.realpath(f)]


def test_session_on_older_guards_is_told(world):
    old = tree.current(world.repo)
    world.upstream({"AGENTS.md": "agents v2\n"})
    root = tree.rules_root(world.repo)
    argv = ["claude", "--settings", str(root / "launch" / old.name / "settings.json")]
    text = check.check(event(world.app), world.cfg, argv=argv)
    base_old, base_new = tree.manifest(old)["base"][:7], tree.manifest(tree.current(world.repo))["base"][:7]
    assert (f"Guards: this session runs the guards of {base_old}; the rules in force have {base_new}; they take "
            "effect at the next session start.") in text
    cur_argv = ["claude", "--settings", str(root / "launch" / tree.current(world.repo).name / "settings.json")]
    assert "Guards:" not in (check.check(event(world.app), world.cfg, argv=cur_argv) or "")
