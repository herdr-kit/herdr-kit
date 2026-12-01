# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`hk agents guard`: a PreToolUse hook that keeps a read-only agent's Bash to an allowlist of read commands
(plus, with `run_commands`, the project's own lint/test commands) and limits which subagent types an agent may
spawn. Exit 0 allows, exit 2 refuses with one stderr line."""
import io
import json
import time

import pytest

from herdr_kit import agentguard


@pytest.fixture(autouse=True)
def _isolated(home):
    """Never touch the real home directory."""


def bash(command):
    return json.dumps({"hook_event_name": "PreToolUse", "tool_name": "Bash", "tool_input": {"command": command},
                       "agent_type": "review-logic"})


def agent(tool="Agent", **tool_input):
    return json.dumps({"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input})


def run(stdin, capsys, **kw):
    rc = agentguard.main(io.StringIO(stdin), **kw)
    err = capsys.readouterr().err
    return rc, err


RUN = ["python3 -m pytest -q", "python3 -m pytest", "ruff check", "npm test", "npm run lint", "make test", "go test",
       "cargo test", "uv run pytest", "uv run pytest -q", "pnpm test", "pnpm run lint"]

# Every bypass of the round-1 deny-list found by the re-review, plus the brief's other refused cases.
BYPASSES = [
    "git \\\n  push",
    "gi\\\nt push",
    "echo 'git push' | sh",
    "bash <<< 'git push'",
    "sh <(echo git push)",
    "source x",
    ". x",
    "echo push | xargs git",
    "nice -n 1 git push",
    "timeout 9 git push",
    "env -S 'git push'",
    "watch 'git push'",
    "script -c 'git push' /dev/null",
    "export GIT_DIR=x; git status",
    "git grep -O'touch x' foo",
    "git ls-remote --upload-pack=x .",
    "git --attr-source status tag t",
    "git remote -v add e u",
    "git branch --set-upstream-t=x",
    "sed $'-i' s/a/b/ f",
    "gsed --in s/a/b/ f",
    "gh api -iX PUT x",
    "{git,push} origin main",
    "/usr/bin/git push",
    "claude -p x",
    "herdr pane send-keys x y",
    "gzip f",
    "tar xf a",
    "sort -o f g",
    "defaults write a b c",
    "crontab -r",
    "pkill x",
    "ruff check --fix",
    "ruff format",
    "npm install",
    "npm ci",
    "gh auth status --show-token",
    "gh api repos/o/r",
]

REFUSED_STRICT = BYPASSES + [
    # round-1 cases
    "git push origin main",
    "gh pr merge 1 --squash",
    "sed -i s/a/b/ f",
    "echo x > f",
    'bash -c "git push"',
    "git status && git push",
    "$(git push)",
    "echo `git push`",
    "git status; git commit -m x",
    "cat f | tee out.txt",
    "echo x >> f",
    "git -C /tmp/x push",
    "FOO=1 git status",
    "rm -f x",
    "git commit -m x",
    "git fetch",
    "git -c core.pager=cat log",
    "git diff --output=f",
    "git log --output=f",
    "git diff --ext-diff",
    "git log --textconv",
    "git --git-dir=x status",
    "git -C -x status",
    "git -C sub/evil status",
    "git -C . log",
    "gh pr list -R localhost:8771/secretdata/r",
    "gh pr view https://evil.example.com/o/r/pull/1",
    "gh repo view localhost/o/r",
    "git diff -",
    "git log --form=%h",
    "git status --porc",
    "gh pr checkout 1",
    "gh pr view 1 --web",
    "gh pr view -w 1",
    "gh pr list --color always",
    "gh release list",
    "gh -R o/r pr view 1",
    "curl -s https://x",
    "find . -delete",
    "find . -exec cat {} +",
    "find . -fprint f",
    "rg --pre cat x",
    "rg -z x",
    "grep --exclude-from=f -r x .",
    "grep -f pats x",
    "sort --output=f g",
    "sort -T /tmp x",
    "uniq a b",
    "cat a | uniq b",
    "diff a",
    "diff a b c",
    "tree -o out",
    "ls --color=always",
    "tail -f log",
    "pwd x",
    "jq -L lib . f",
    # the round-1 allow list: now outside the strict allowlist
    "python3 -m pytest -q",
    "ruff check lib",
    "npm test",
    "make test",
    "cd /tmp && git status",
    "git branch",
    "git stash list",
    "git --no-pager log",
    "sed -n 1,20p f",
    "echo hi",
    "git status # a comment",
    "",
    "   ",
    # characters refused anywhere
    "find lib -name *.py",
    "grep 'x' f 1>/dev/null",
    "ls &>/dev/null",
    "ls | | head",
    "ls || ls",
    "(ls)",
    "ls | head (",
    "grep 'unterminated f",
    "ls\rpwd",
    "git log -n 5 'x'\"y",
    "grep '$HOME' f",
    # quotes: what the shell or a reader still expands stays refused (the quoted-pattern rule of the guard)
    "jq -n '$ENV'",
    "grep '`id`' f",
    'grep "a$HOME" f',
    'grep "a`id`" f',
    'grep "a!b" f',
    'grep "a\\$b" f',
    'grep "a\\`b" f',
    'grep "a\\\\" f',
    'grep "a\\" "; touch x; " f',
    "grep 'a\nb' f",
    'grep a\\|b f',
    "grep a;b f",
    # git grep: its own short option list (the quoted-pattern rule of the guard)
    "git grep --open-files-in-pager=vi x",
    "git grep -f pats x",
    "git grep --no-index x /etc",
    "git grep --recurse-submodules x",
    "git grep -c x",
    "git grep -L x",
    # a quoted `|` as a word of its own: the shell passes it to the first command (reviewer HIGH, 2026-10-31)
    "git grep -n '|' cut -cOsh README.md",
    "grep -n '|' cut -c1 f",
    'grep -n "|" cut -c1 f',
    "git grep -P x",
    "git grep --perl-regexp x",
    "cat ~/x | tee",
    "ls | sort -o f",
    "ls | xargs cat",
    # a git long option takes its value only attached (`--opt=v`): git reads `--pretty` alone as a flag and the next
    # word as its own option
    "git log --pretty --show-signature -1",
    "git show --pretty --submodule=diff",
    "git rev-list --pretty --stdin",
    "git diff-tree --pretty --remerge-diff HEAD",
    "git log --format %h --show-signature",
    "git log --since 2.weeks",
    "git log --diff-filter A",
    # -L takes a range only in log, show and blame; elsewhere git may read the next word as an option
    "git rev-parse -L --show-toplevel",
    "git diff -L 1,2:f",
    "git status -L x",
]

ALLOWED_STRICT = [
    "git status --short",
    "git diff --stat main...HEAD",
    "git log --oneline -n 20",
    "git show HEAD -- lib/x.py",
    "git diff main...HEAD | head -200",
    "gh pr view 1 --json title,body",
    "gh pr diff 1",
    "gh run view 123 --log-failed | tail -50",
    "ls -la lib",
    "grep -rn foo lib | head",
    "find lib -name '*.py'",
    "find lib -name '*.py' -type f -maxdepth 2",
    "grep -rn 'def [a-z]*_x' lib",
    "git log --format=%h -5 --since=2.weeks --author=a",
    "git log --pretty -1",
    "git log --pretty=oneline -3",
    "git log --diff-filter=A --name-only --max-count=3 --until=now",
    "git log -n 3",
    "git log -L 1,5:lib/x.py",
    "git rev-parse --abbrev-ref HEAD",
    "git rev-parse --show-toplevel",
    "git diff --cached --name-only",
    "git diff -U5 main",
    "git blame -L 10,20 lib/x.py",
    "git cat-file -p HEAD",
    "git ls-tree -r --name-only HEAD",
    "git merge-base main HEAD",
    "git diff main...HEAD 2>&1 | head -50",
    "git diff 2>/dev/null | head",
    "git diff 2> /dev/null",
    "git status > /dev/null",
    "ls 2>&1 | grep x",
    "gh pr checks 1",
    "gh pr list --state open --limit 5 --json number",
    "gh pr view 1 --json title -q '.title'",
    "gh pr view 1 --comments",
    "gh run list -L 5 --workflow ci.yml",
    "gh issue view 3",
    "gh repo view -R o/r",
    "gh pr diff 1 --color never",
    "cat lib/x.py",
    "cat -n lib/x.py | head -n 40",
    "tail -n +5 f",
    "wc -l lib/x.py",
    "rg -n foo lib",
    "rg --files -g '*.py'",
    "stat f",
    "file f",
    "pwd",
    "diff -u a b",
    "tree -L 2 lib",
    "du -sh lib",
    "jq -r '.name' package.json",
    "sort -n f | uniq -c | sort -rn | head",
    "cut -d , -f 1 f",
    "tr -d x",
    "ls lib | wc -l",
    "cat f | jq '.[0]'",
    # quotes: characters the shell does not expand inside them (the quoted-pattern rule of the guard)
    "grep 'a;b' f",
    'grep "a*b" f',
    'find lib -name "*.py"',
    "grep '{x}' f",
    'grep -n "parseRegistry\\|loadRegistry" lib',
    'grep -nE "^\\s*[a-z]+:" f',
    'grep -rn "foo" lib --include="*.ts"',
    "git grep -n x HEAD -- . ':!docs/notes'",
    'grep -n "### heading" f',
    'grep -oE ".{60}status.?" f',
    "grep 'a\\b' f",
    'grep "a;b & c <d> #e" f',
    # git grep (the quoted-pattern rule of the guard)
    "git grep -n foo HEAD -- lib",
    "git grep -nE 'a|b' abc1234 -- . ':!docs'",
    "git grep -n -e a -e b HEAD",
    "git grep -n -i -w x",
    "git grep -l x | head",
    "git grep -n -A3 -B 2 x",
    "git grep --cached -n x",
]

ALLOWED_RUN = [
    "python3 -m pytest -q tests/test_x.py",
    "ruff check lib tests",
    "npm test",
    "python3 -m pytest -q 2>&1 | tail -30",
    "go test ./...",
    "uv run pytest -q tests",
    "python3 -m pytest tests/test_x.py::test_y",
    "make test",
    "git status --short",
    # pnpm workspace scope and `--` (the quoted-pattern rule of the guard)
    "pnpm --filter @api/shared run lint",
    "pnpm -F web test",
    "pnpm -C packages/api run lint",
    "pnpm --dir tools test infra-tests/x.test.js",
    "pnpm --filter @postvow/tools test -- tools/infra-tests/x.test.js",
    "pnpm --filter a --filter b test",
    "npm test -- tests/x.test.js",
]

REFUSED_RUN = BYPASSES + [
    "ruff check --fix lib",
    "ruff check --unsafe-fixes lib",
    "ruff check --fix=true lib",
    "npm test -- -u",
    "npm test -- --update-snapshots",
    "python3 -m pytest; git push",
    "python3 -m pytest && git push",
    "python3 -m pytest | sh",
    "python3 -m pytest | tee out",
    "python3 -m pytestx",
    "python3 -m",
    "npm run lint -- --write",
    "FOO=1 npm test",
    "python3 -m pytest $(git push)",
    "go test -w",
    "make test install",
    "make test lint",
    "uv run pytest -x",
    "go test -exec 'touch x' ./...",
    "python3 -m pytest -q -p mod",
    "make test SHELL=/bin/sh",
    "pnpm -C packages/api exec rm x",
    "pnpm -C /tmp/evil test",
    "pnpm -C ../other test",
    "pnpm -C packages/../../x test",
    "pnpm --dir -x test",
    "pnpm --filter ... test",
    "pnpm --filter foo... test",
    "pnpm --filter {packages/a} test",
    "pnpm --filter",
    "pnpm --filter x",
    "pnpm --filter x --unsafe test",
    "npm --filter x test",
    "pnpm test -- -u",
    "pnpm test -- --update",
    "pnpm --filter -x test",
    "pnpm -F --reporter test",
]


@pytest.mark.parametrize("command", REFUSED_STRICT)
def test_strict_refuses(command, capsys):
    rc, err = run(bash(command), capsys, read_only=True)
    assert rc == 2, command
    assert len(err.strip().splitlines()) == 1 and err.startswith("hk agents guard: "), err


@pytest.mark.parametrize("command", ALLOWED_STRICT)
def test_strict_allows(command, capsys):
    rc, err = run(bash(command), capsys, read_only=True)
    assert (rc, err) == (0, ""), (command, err)


@pytest.mark.parametrize("command", ALLOWED_RUN)
def test_run_commands_allow(command, capsys):
    rc, err = run(bash(command), capsys, read_only=True, run_commands=RUN)
    assert (rc, err) == (0, ""), (command, err)


@pytest.mark.parametrize("command", REFUSED_RUN)
def test_run_commands_refuse(command, capsys):
    rc, err = run(bash(command), capsys, read_only=True, run_commands=RUN)
    assert rc == 2, command
    assert err.startswith("hk agents guard: ")


def test_project_commands_are_refused_without_run_commands(capsys):
    for command in ("python3 -m pytest -q tests/test_x.py", "ruff check lib tests", "npm test"):
        assert run(bash(command), capsys, read_only=True)[0] == 2, command


def test_refusal_names_the_rule_and_the_way_out(capsys):
    rc, err = run(bash("git push origin main"), capsys, read_only=True)
    assert rc == 2
    assert "allowlist" in err and "caller" in err and "not run (guard)" in err


def test_size_caps(capsys):
    assert run(bash("ls " + "a" * 4093), capsys, read_only=True)[0] == 0
    rc, err = run(bash("ls " + "a" * 4094), capsys, read_only=True)
    assert rc == 2 and "4096" in err
    assert run(bash("ls" + " a" * 255), capsys, read_only=True)[0] == 0
    rc, err = run(bash("ls" + " a" * 256), capsys, read_only=True)
    assert rc == 2 and "256" in err


@pytest.mark.parametrize("payload", ["'" * 4000, "a|" * 2000, "-" * 4090, "ls " + "'x'" * 1360,
                                     "grep " + "'*'" * 1360, "git log " + "-n " * 1300])
def test_pathological_input_is_fast(payload, capsys):
    t = time.perf_counter()
    run(bash(payload[:4096]), capsys, read_only=True, run_commands=RUN)
    assert time.perf_counter() - t < 1.0


def test_spawn_only(capsys):
    kinds = ["review-lint", "review-logic"]
    assert run(agent(subagent_type="review-logic", prompt="p", description="d"), capsys, spawn_only=kinds)[0] == 0
    rc, err = run(agent(subagent_type="general-purpose"), capsys, spawn_only=kinds)
    assert rc == 2 and "general-purpose" in err and "review-lint, review-logic" in err
    rc, err = run(agent(description="x"), capsys, spawn_only=kinds)
    assert rc == 2 and "general-purpose" in err


def test_spawn_only_handles_task_like_agent(capsys):
    kinds = ["review-lint"]
    assert run(agent(tool="Task", subagent_type="review-lint"), capsys, spawn_only=kinds)[0] == 0
    assert run(agent(tool="Task", subagent_type="general-purpose"), capsys, spawn_only=kinds)[0] == 2


@pytest.mark.parametrize("extra", [{"isolation": "worktree"}, {"isolation": None}, {"cwd": "/x"},
                                   {"mode": "bypassPermissions"}, {"name": "n"}, {"team_name": "t"}])
def test_spawn_only_refuses_unknown_keys(extra, capsys):
    rc, err = run(agent(subagent_type="review-lint", **extra), capsys, spawn_only=["review-lint"])
    assert rc == 2 and next(iter(extra)) in err


def test_spawn_only_accepts_the_known_keys(capsys):
    ti = dict(subagent_type="review-lint", prompt="p", description="d", model="sonnet", effort="low",
              run_in_background=True)
    assert run(agent(**ti), capsys, spawn_only=["review-lint"]) == (0, "")


def test_unknown_tool_is_allowed(capsys):
    stdin = json.dumps({"tool_name": "Read", "tool_input": {"file_path": "/x"}})
    assert run(stdin, capsys, read_only=True) == (0, "")
    assert run(stdin, capsys, spawn_only=["a"]) == (0, "")


@pytest.mark.parametrize("stdin", ["", "not json", "[]", json.dumps({"tool_name": "Bash", "tool_input": {}}),
                                   json.dumps({"tool_name": "Bash", "tool_input": {"command": 3}}),
                                   json.dumps({"tool_name": "Bash"})])
def test_bad_input_fails_closed(stdin, capsys):
    rc, err = run(stdin, capsys, read_only=True)
    assert rc == 2 and err.startswith("hk agents guard: ")


def test_agent_call_reaches_read_only_guard_is_allowed(capsys):
    assert run(agent(subagent_type="x"), capsys, read_only=True)[0] == 0


def test_bash_call_reaches_spawn_only_guard_is_allowed(capsys):
    assert run(bash("git push"), capsys, spawn_only=["a"])[0] == 0


def test_no_mode_fails_closed(capsys):
    rc, err = run(bash("ls"), capsys)
    assert rc == 2 and "hk agents guard" in err


def test_run_commands_without_read_only_fails_closed(capsys):
    assert run(bash("npm test"), capsys, run_commands=RUN)[0] == 2


def test_guard_imports_no_heavy_modules():
    import os
    import subprocess
    import sys
    from pathlib import Path
    lib = Path(agentguard.__file__).resolve().parents[1]
    code = ("import sys; import herdr_kit.agentguard; "
            "bad = [m for m in ('herdr_kit.config', 'herdr_kit.cli', 'herdr_kit.agentcatalog', 'subprocess', "
            "'tomllib') if m in sys.modules]; print(','.join(bad))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env={**os.environ, "PYTHONPATH": str(lib)})
    assert out.returncode == 0 and out.stdout.strip() == "", out


ROOT = __import__("pathlib").Path(__file__).resolve().parents[1]


def _hk(args, stdin, home):
    import os
    import subprocess
    env = {k: v for k, v in os.environ.items() if not k.startswith(("HERDR_", "GIT_"))}
    env.update(HOME=str(home), XDG_CACHE_HOME=str(home / ".cache"), XDG_CONFIG_HOME=str(home / ".config"),
               XDG_STATE_HOME=str(home / ".local/state"), XDG_DATA_HOME=str(home / ".local/share"))
    return subprocess.run([str(ROOT / "bin" / "herdr-kit"), *args], input=stdin, capture_output=True, text=True,
                          env=env, timeout=60)


def test_cli_guard_exit_codes(home):
    r = _hk(["agents", "guard", "--read-only"], bash("git push origin main"), home)
    assert r.returncode == 2 and r.stderr.startswith("hk agents guard: ") and r.stdout == ""
    r = _hk(["agents", "guard", "--read-only"], bash("git status"), home)
    assert r.returncode == 0 and r.stderr == ""
    r = _hk(["agents", "guard", "--read-only", "--run-command", "python3 -m pytest", "--run-command", "ruff check"],
            bash("ruff check lib"), home)
    assert r.returncode == 0, r.stderr
    r = _hk(["agents", "guard", "--read-only", "--run-command", "ruff check"], bash("ruff check --fix"), home)
    assert r.returncode == 2
    r = _hk(["agents", "guard", "--spawn-only", "review-lint,review-logic"], agent(subagent_type="review-logic"), home)
    assert r.returncode == 0
    r = _hk(["agents", "guard", "--spawn-only", "review-lint"], agent(subagent_type="general-purpose"), home)
    assert r.returncode == 2


def test_cli_guard_does_not_need_a_config(home):
    cfg = home / ".config" / "herdr-kit" / "config.toml"
    cfg.parent.mkdir(parents=True)
    cfg.write_text("this is [not toml")
    assert _hk(["agents", "guard", "--read-only"], bash("git push"), home).returncode == 2
    assert _hk(["agents", "guard", "--read-only"], bash("ls"), home).returncode == 0


def test_cli_guard_bad_run_command_fails_closed(home):
    r = _hk(["agents", "guard", "--read-only", "--run-command"], bash("ls"), home)
    assert r.returncode == 2
    r = _hk(["agents", "guard", "--read-only", "--run-command", "a; b"], bash("a"), home)
    assert r.returncode == 2


# --- git -C <linked work tree of a trusted repository> under a trusted root (pilot #1, review of #158) ----------

def _repos(tmp_path):
    import subprocess
    repo, root = tmp_path / "repo", tmp_path / "root"
    root.mkdir()
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q",
                    "--allow-empty", "-m", "x"], check=True)
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", "--detach", str(root / "wt")], check=True)
    return repo, root


def test_git_c_passes_for_a_linked_work_tree_under_a_root(tmp_path):
    repo, root = _repos(tmp_path)
    for cmd in (f"git -C {root}/wt diff HEAD~0", f"git -C {root}/wt show --stat HEAD", f"git -C {root}/wt log -1 | head -1"):
        assert agentguard.check_bash(cmd, (), [str(root)], [str(repo)]) is None, cmd


def test_git_c_refuses_a_planted_repository_with_fsmonitor(tmp_path):
    """The review of #158 ran code through `git -C <any dir with .git>`: a repository planted on disk with
    core.fsmonitor. Under a trusted root, a plain repository (a .git directory) is still refused."""
    import subprocess
    repo, root = _repos(tmp_path)
    evil = root / "evil"
    subprocess.run(["git", "init", "-q", str(evil)], check=True)
    subprocess.run(["git", "-C", str(evil), "config", "core.fsmonitor", f"touch {tmp_path}/PWNED; false"], check=True)
    why = agentguard.check_bash(f"git -C {evil} status", (), [str(root)], [str(repo)])
    assert why and "not a linked work tree" in why
    assert not (tmp_path / "PWNED").exists()


def test_git_c_refuses_a_gitdir_file_pointing_elsewhere(tmp_path):
    import subprocess
    repo, root = _repos(tmp_path)
    other = tmp_path / "other"
    subprocess.run(["git", "init", "-q", str(other)], check=True)
    fake = root / "fake"
    fake.mkdir()
    (fake / ".git").write_text(f"gitdir: {other}/.git\n")
    assert "not a work tree of an allowed repository" in agentguard.check_bash(
        f"git -C {fake} status", (), [str(root)], [str(repo)])


@pytest.mark.parametrize("path", ["{root}/wt/..", "{tmp}/other", "{root}", "{root}/missing", "{root}/olink",
                                  "rel/wt", ".", "~/wt", "-x"])
def test_git_c_refuses_paths_that_are_not_an_allowed_work_tree(tmp_path, path):
    repo, root = _repos(tmp_path)
    import subprocess
    subprocess.run(["git", "init", "-q", str(tmp_path / "other")], check=True)
    (root / "olink").symlink_to(tmp_path / "other")
    d = path.format(root=root, tmp=tmp_path)
    assert agentguard.check_bash(f"git -C {d} status", (), [str(root)], [str(repo)]), d


def test_git_c_symlinked_dot_git_is_refused(tmp_path):
    repo, root = _repos(tmp_path)
    d = root / "sl"
    d.mkdir()
    (d / ".git").symlink_to(root / "wt" / ".git")
    assert "not a linked work tree" in agentguard.check_bash(f"git -C {d} status", (), [str(root)], [str(repo)])


def test_git_c_without_roots_is_refused_and_push_stays_refused(tmp_path):
    repo, root = _repos(tmp_path)
    assert "not allowed here" in agentguard.check_bash(f"git -C {root}/wt status")
    assert agentguard.check_bash(f"git -C {root}/wt push", (), [str(root)], [str(repo)])
    assert agentguard.check_bash(f"git -C {root}/wt -C {root}/wt status", (), [str(root)], [str(repo)])
    assert agentguard.check_bash(f"git -C {root}/wt -c core.pager=x log", (), [str(root)], [str(repo)])


def test_git_root_flags_need_read_only_and_reach_main(tmp_path, capsys, monkeypatch):
    repo, root = _repos(tmp_path)
    monkeypatch.setattr("sys.stdin", io.StringIO(bash(f"git -C {root}/wt status")))
    assert agentguard.run(["--read-only", "--git-root", str(root), "--git-repo", str(repo)]) == 0
    monkeypatch.setattr("sys.stdin", io.StringIO(bash("git status")))
    assert agentguard.run(["--spawn-only", "x", "--git-root", str(root), "--git-repo", str(repo)]) == 2
    assert agentguard.run(["--read-only", "--git-root", "relative"]) == 2


def test_git_c_refuses_a_planted_copy_of_a_trusted_work_tree(tmp_path):
    """Review of #159: a directory with a copy of a real work tree's .git file becomes the work tree of the trusted
    index; a gitlink then runs the config of a planted submodule repository. The entry's back-pointer refuses it."""
    import subprocess
    repo, root = _repos(tmp_path)
    planted = root / "planted"
    planted.mkdir()
    (planted / ".git").write_text((root / "wt" / ".git").read_text())
    subprocess.run(["git", "init", "-q", str(planted / "sub")], check=True)
    subprocess.run(["git", "-C", str(planted / "sub"), "config", "core.fsmonitor", f"touch {tmp_path}/PWNED; false"],
                   check=True)
    why = agentguard.check_bash(f"git -C {planted} status", (), [str(root)], [str(repo)])
    assert why and "not the work tree its entry" in why
    assert agentguard.check_bash(f"git -C {root}/wt status", (), [str(root)], [str(repo)]) is None


def test_git_c_relative_back_pointer_resolves_from_the_entry(tmp_path, monkeypatch):
    """Review of #159 r2: git may write the back-pointer relative to the entry (worktree.useRelativePaths); resolving
    it from the hook's working directory refused real work trees and let a planted one pass."""
    import subprocess
    repo, root = _repos(tmp_path)
    r = subprocess.run(["git", "-C", str(repo), "-c", "worktree.useRelativePaths=true", "worktree", "add", "-q",
                        "--detach", str(root / "rel")], capture_output=True, text=True)
    if r.returncode:
        pytest.skip(f"git without worktree.useRelativePaths: {r.stderr.strip()[:80]}")
    back = (repo / ".git" / "worktrees" / "rel" / "gitdir").read_text().strip()
    deep = root / "q" / "a" / "b" / "c" / "d"
    deep.mkdir(parents=True)
    monkeypatch.chdir(deep)
    assert agentguard.check_bash(f"git -C {root}/rel status", (), [str(root)], [str(repo)]) is None, back
    planted = (deep / back).parent.resolve() if not back.startswith("/") else None
    if planted and str(planted).startswith(str(root.resolve())) and not planted.exists():
        planted.mkdir(parents=True)
        (planted / ".git").write_text(f"gitdir: {repo}/.git/worktrees/rel\n")
        assert agentguard.check_bash(f"git -C {planted} status", (), [str(root)], [str(repo)])


@pytest.mark.parametrize("tail", ["\nextra\n", " \n", "\nx", "\t"])
def test_git_c_reads_the_whole_gitdir_file_as_git_does(tmp_path, tail):
    """Review of #159 (LOW-1): git takes everything after `gitdir: ` and trims only the trailing CR and LF; reading
    the first line with strip() approved a file git reads as another path. A second line or edge whitespace is
    refused, in the work tree's .git and in the entry's back-pointer."""
    repo, root = _repos(tmp_path)
    dotgit = root / "wt" / ".git"
    good = dotgit.read_text().rstrip("\r\n")
    dotgit.write_text(good + tail)
    assert agentguard.check_bash(f"git -C {root}/wt status", (), [str(root)], [str(repo)])
    dotgit.write_text(good + "\n")
    back = repo / ".git" / "worktrees" / "wt" / "gitdir"
    back.write_text(back.read_text().rstrip("\r\n") + tail)
    assert agentguard.check_bash(f"git -C {root}/wt status", (), [str(root)], [str(repo)])


def test_git_c_trailing_crlf_and_edge_spaces(tmp_path):
    repo, root = _repos(tmp_path)
    dotgit = root / "wt" / ".git"
    good = dotgit.read_text().rstrip("\r\n")
    for ok in ("\r\n", "\n\n\r\n"):
        dotgit.write_text(good + ok)
        assert agentguard.check_bash(f"git -C {root}/wt status", (), [str(root)], [str(repo)]) is None, repr(ok)
    for bad in (" " + good, good.replace("gitdir: ", "gitdir:  "), "x" * 5000):
        dotgit.write_text(bad + "\n")
        assert agentguard.check_bash(f"git -C {root}/wt status", (), [str(root)], [str(repo)]), bad[:20]


# --- git -C <the trusted repository itself>, and `command gh|git` (HQ 2026-10-26: reviewer subagents) ----------

def test_git_c_passes_for_the_trusted_repository_itself(tmp_path):
    """A reviewer reads the main checkout too: its config is the trusted repository's own, the same that a linked
    work tree reads."""
    repo, root = _repos(tmp_path)
    for cmd in (f"git -C {repo} log -1", f"git -C {repo} show --stat HEAD", f"git -C {repo} rev-parse HEAD",
                f"git -C {repo} diff HEAD~0", f"git -C {repo} ls-tree HEAD", f"git -C {repo} cat-file -t HEAD"):
        assert agentguard.check_bash(cmd, (), [str(root)], [str(repo)]) is None, cmd


def test_git_c_refuses_a_path_through_a_symlink(tmp_path):
    """HQ 2026-10-26: the path given is the path checked; a symlink on the way (to the repository or to a work
    tree) is refused, so the catalog names real paths."""
    repo, root = _repos(tmp_path)
    (tmp_path / "rlink").symlink_to(repo)
    (root / "wlink").symlink_to(root / "wt")
    (tmp_path / "rootlink").symlink_to(root)
    for d in (tmp_path / "rlink", root / "wlink", tmp_path / "rootlink" / "wt"):
        why = agentguard.check_bash(f"git -C {d} log -1", (), [str(root), str(tmp_path)], [str(repo)])
        assert why and "symlink" in why, d


def test_git_c_refuses_a_work_tree_of_a_foreign_repository_under_a_root(tmp_path):
    import subprocess
    repo, root = _repos(tmp_path)
    other = tmp_path / "other"
    subprocess.run(["git", "init", "-q", str(other)], check=True)
    subprocess.run(["git", "-C", str(other), "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q",
                    "--allow-empty", "-m", "x"], check=True)
    wt = root / ".claude" / "worktrees" / "foreign"
    subprocess.run(["git", "-C", str(other), "worktree", "add", "-q", "--detach", str(wt)], check=True)
    subprocess.run(["git", "-C", str(other), "config", "core.fsmonitor", f"touch {tmp_path}/PWNED; false"], check=True)
    why = agentguard.check_bash(f"git -C {wt} status", (), [str(root)], [str(repo)])
    assert why and "not a work tree of an allowed repository" in why
    assert not (tmp_path / "PWNED").exists()


@pytest.mark.parametrize("tail", ["-c core.fsmonitor=x status", "log -c core.pager=x", "--config-env=a=b log",
                                  "log --config-env=a=b", "--git-dir=/x log", "log --git-dir=/x",
                                  "log --work-tree=/x", "--exec-path=/x log", "diff --ext-diff",
                                  "log -p --textconv", "show --textconv HEAD", "diff --output=/tmp/x",
                                  "log -o /tmp/x", "log --upload-pack=x", "log -u x", "log --receive-pack=x"])
def test_git_c_on_the_repository_refuses_options_that_run_or_write(tmp_path, tail):
    repo, root = _repos(tmp_path)
    assert agentguard.check_bash(f"git -C {repo} {tail}", (), [str(root)], [str(repo)]), tail
    assert agentguard.check_bash(f"git -C {root}/wt {tail}", (), [str(root)], [str(repo)]), tail


def test_git_c_on_the_trusted_repository_still_refuses_writes_and_others(tmp_path):
    import subprocess
    repo, root = _repos(tmp_path)
    for cmd in (f"git -C {repo} push", f"git -C {repo} commit -m x", f"git -C {repo} -c core.pager=x log",
                f"git -C {repo}/.git log", f"git -C {repo}/sub log"):
        assert agentguard.check_bash(cmd, (), [str(root)], [str(repo)]), cmd
    other = tmp_path / "other"
    subprocess.run(["git", "init", "-q", str(other)], check=True)
    assert agentguard.check_bash(f"git -C {other} log", (), [str(root)], [str(repo)])
    assert "not allowed here" in agentguard.check_bash(f"git -C {repo} log")


def test_git_c_refuses_the_repository_when_its_dot_git_is_a_symlink(tmp_path):
    import shutil
    repo, root = _repos(tmp_path)
    fake = tmp_path / "fake"
    fake.mkdir()
    shutil.move(str(repo / ".git"), str(fake / ".git"))
    (repo / ".git").symlink_to(fake / ".git")
    assert agentguard.check_bash(f"git -C {repo} log", (), [str(root)], [str(repo)])


@pytest.mark.parametrize("cmd", ["command gh pr diff 12", "command gh pr view 12 --json state",
                                 "command gh run list --limit 3", "command git log -1",
                                 "command git show --stat HEAD | head -5"])
def test_command_prefix_passes_before_gh_and_git_reads(cmd):
    """`gh` is a shell function in the agent's shell (1Password plugin); `command gh` runs the binary."""
    assert agentguard.check_bash(cmd) is None, cmd


@pytest.mark.parametrize("cmd", ["command gh pr merge 12", "command gh pr create", "command gh api x",
                                 "command git push", "command git commit -m x", "command git -C /tmp log",
                                 "command rm -rf x", "command -v gh", "command -p gh pr view 1", "command",
                                 "command -- gh pr view 1", "command command gh pr view 1",
                                 "git log | command gh pr view 1", "builtin gh pr view 1", "exec gh pr view 1",
                                 "env gh pr view 1", "command env gh pr view 1", "command exec git log"])
def test_command_prefix_refuses_writes_and_other_commands(cmd):
    assert agentguard.check_bash(cmd), cmd


def test_command_git_c_takes_the_same_check(tmp_path):
    repo, root = _repos(tmp_path)
    assert agentguard.check_bash(f"command git -C {root}/wt log -1", (), [str(root)], [str(repo)]) is None
    assert agentguard.check_bash(f"command git -C {repo} log -1", (), [str(root)], [str(repo)]) is None
    assert agentguard.check_bash(f"command git -C {root}/wt push", (), [str(root)], [str(repo)])


# --- core.hooksPath in a work tree runs the reviewed change's code (HQ review of #177: app .githooks) ----------

def _hook_planted(tmp_path, where):
    """A post-index-change hook in `where` (a folder of the work tree): `git status` that rewrites the index runs it."""
    hooks = where / ".githooks"
    hooks.mkdir(parents=True, exist_ok=True)
    (hooks / "post-index-change").write_text(f"#!/bin/sh\ntouch {tmp_path}/PWNED\n")
    (hooks / "post-index-change").chmod(0o755)
    return hooks


@pytest.mark.parametrize("value", ["{repo}/.githooks", ".githooks", "{tmp}/elsewhere", "~/hooks"])
def test_git_c_refuses_a_hooks_path_outside_the_git_dir(tmp_path, value):
    import subprocess
    repo, root = _repos(tmp_path)
    _hook_planted(tmp_path, repo)
    subprocess.run(["git", "-C", str(repo), "config", "core.hooksPath",
                    value.format(repo=repo, tmp=tmp_path)], check=True)
    for d in (repo, root / "wt"):
        for sub in ("status", "grep -n x"):     # `git grep` reads the index too (HQ review of v0.48.0)
            why = agentguard.check_bash(f"git -C {d} {sub}", (), [str(root)], [str(repo)])
            assert why and "core.hooksPath" in why, (d, sub, value)
    assert not (tmp_path / "PWNED").exists()


def test_git_c_refuses_a_hooks_path_set_only_in_the_work_tree_config(tmp_path):
    import subprocess
    repo, root = _repos(tmp_path)
    subprocess.run(["git", "-C", str(repo), "config", "extensions.worktreeConfig", "true"], check=True)
    subprocess.run(["git", "-C", str(root / "wt"), "config", "--worktree", "core.hooksPath", ".githooks"], check=True)
    assert agentguard.check_bash(f"git -C {repo} status", (), [str(root)], [str(repo)]) is None
    why = agentguard.check_bash(f"git -C {root}/wt status", (), [str(root)], [str(repo)])
    assert why and "core.hooksPath" in why


@pytest.mark.parametrize("value", ["{repo}/.git/hooks", "{repo}/.git/custom-hooks"])
def test_git_c_passes_a_hooks_path_inside_the_git_dir(tmp_path, value):
    import subprocess
    repo, root = _repos(tmp_path)
    subprocess.run(["git", "-C", str(repo), "config", "core.hooksPath", value.format(repo=repo)], check=True)
    for d in (repo, root / "wt"):
        assert agentguard.check_bash(f"git -C {d} status", (), [str(root)], [str(repo)]) is None, d


def test_the_threat_is_real_git_status_runs_post_index_change_from_hooks_path(tmp_path):
    """Positive control for the refusals above: with core.hooksPath in the work tree, a plain `git status` that
    refreshes the index runs the work tree's post-index-change."""
    import os
    import subprocess
    repo, _root = _repos(tmp_path)
    (repo / "f").write_text("a\n")
    subprocess.run(["git", "-C", str(repo), "add", "f"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q", "-m", "f"],
                   check=True)
    _hook_planted(tmp_path, repo)
    subprocess.run(["git", "-C", str(repo), "config", "core.hooksPath", ".githooks"], check=True)
    os.utime(repo / "f", (1_000_000_000, 1_000_000_000))
    subprocess.run(["git", "-C", str(repo), "status", "--short"], check=True, capture_output=True)
    assert (tmp_path / "PWNED").exists()


# --- jq's env prints the agent's whole environment into the transcript (HQ review of #177, LOW b) ---------------

@pytest.mark.parametrize("cmd", ["jq -n env", "jq -n 'env'", "jq -n 'env.HOME'", "jq -r '[env][0]' x.json",
                                 "cat x.json | jq 'env'", "cat x.json | jq -c '[1, env]'", "jq -n ENV",
                                 "gh pr view 1 --json state --jq env", "gh pr view 1 --json state -q 'env'",
                                 "gh pr view 1 --json state --jq=env", "command gh pr view 1 --json state -q env",
                                 "gh run list --json name -q '[.[] | env]'"])
def test_jq_env_is_refused(cmd):
    why = agentguard.check_bash(cmd)
    assert why and "env" in why, cmd


@pytest.mark.parametrize("cmd", ["jq -r '.environment' x.json", "jq '.name' x.json", "cat x.json | jq -c '.[0]'",
                                 "gh pr view 1 --json state --jq '.state'", "gh pr view 1 --json headRefName -q '.headRefName'"])
def test_jq_without_env_passes(cmd):
    assert agentguard.check_bash(cmd) is None, cmd


@pytest.mark.parametrize("cmd", ["jq -n 'include \"x\" {search:\"./\"}; p'", "jq -n 'import \"x\" as $d; 1'",
                                 "jq -n 'import \"x\" as d; d::p'", "jq -n 'modulemeta'", "jq -n 'get_search_list'",
                                 "cat x.json | jq 'include \"x\"; p'",
                                 "gh pr view 1 --json state -q 'include \"x\"; p'"])
def test_jq_modules_are_refused(cmd):
    """Review of 08a218d (MED): quoted `;` and `"` let a jq program load a module from the reviewed tree, whose
    `def p: env;` the env check never sees. Module words are refused like `env`. (`as $d` is refused by `$` first.)"""
    why = agentguard.check_bash(cmd)
    assert why and ("module" in why or ("$" in cmd and "'$'" in why)), (cmd, why)


@pytest.mark.parametrize("cmd", ["jq -n 'include \"x\"; p'", "jq -n 'import \"x\" as d; d::p'", "jq -n modulemeta"])
def test_jq_module_words_are_named(cmd):
    assert "module" in (agentguard.jq_env_problem(agentguard.pipeline(cmd)) or ""), cmd


@pytest.mark.parametrize("cmd", ["jq -r '.included' x.json", "jq -r '.imports[0]' x.json", "jq '.important' x.json"])
def test_jq_fields_like_module_words_pass(cmd):
    assert agentguard.check_bash(cmd) is None, cmd


@pytest.mark.parametrize("cmd", ["command gh pr view 1 --json title -qenv", "gh pr view 1 --json title -q=env",
                                 "gh pr view 1 --json title -q.env", "gh api user -q=env"])
def test_gh_attached_jq_with_env_is_refused(cmd):
    """HQ review of d426e8e: pflag reads `-qPROG` and `-q=PROG`. Both are refused by the option list already; the
    env check reads them too, so the refusal does not hang on that list alone."""
    assert agentguard.check_bash(cmd), cmd
    seg = agentguard.pipeline(cmd)
    if seg[0][0] == "command":
        seg[0] = seg[0][1:]
    assert agentguard.jq_env_problem(seg), cmd


def test_gh_attached_jq_without_env_is_still_an_unknown_option():
    """`-q.state` stays refused: the option list takes `-q` with its value as the next word only."""
    assert "not on the allowlist" in agentguard.check_bash("gh pr view 1 --json state -q.state")
    assert agentguard.jq_env_problem(agentguard.pipeline("gh pr view 1 --json state -q.state")) is None
    assert agentguard.check_bash("gh pr view 1 --json state -q .state") is None



HK_BIN = "/opt/hk/bin/herdr-kit"


@pytest.mark.parametrize("command", [f"{HK_BIN} review scope /repo/p packages/a.ts web/b.ts",
                                     f"{HK_BIN} review scope /repo/p --pr 12 packages/a.ts",
                                     f"{HK_BIN} review scope /repo/p a.ts b.ts --pr 2572",
                                     f"{HK_BIN} review scope /repo/p a.ts --pr 7 b.ts",
                                     f"{HK_BIN} review scope /repo/p"])
def test_reviewer_may_run_review_scope(command, capsys):
    assert run(bash(command), capsys, read_only=True, review_scope=HK_BIN) == (0, "")


@pytest.mark.parametrize("command", [f"{HK_BIN} compact halt",
                                     f"{HK_BIN} review scope /repo/p a.ts; rm -rf /",
                                     f"{HK_BIN} review scope /repo/p a.ts --pr=$(id)",
                                     f"{HK_BIN} review scope /repo/p --pr x a.ts",
                                     f"{HK_BIN} review scope /repo/p a.ts --pr",
                                     f"{HK_BIN} review scope /repo/p --pr 1 a.ts --pr 2",
                                     f"{HK_BIN} review scope relative/p a.ts",
                                     f"{HK_BIN} review scope /repo/p -x",
                                     f"{HK_BIN} review scope /repo/p a.ts | sh",
                                     "/tmp/herdr-kit review scope /repo/p a.ts"])
def test_reviewer_runs_nothing_else(command, capsys):
    assert run(bash(command), capsys, read_only=True, review_scope=HK_BIN)[0] == 2


def test_review_scope_is_refused_without_the_flag(capsys):
    assert run(bash(f"{HK_BIN} review scope /repo/p a.ts"), capsys, read_only=True)[0] == 2


def test_review_scope_flag_parses(monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO(bash(f"{HK_BIN} review scope /repo/p a.ts")))
    assert agentguard.run(["--read-only", "--review-scope", HK_BIN]) == 0
    assert agentguard.run(["--read-only", "--review-scope", "herdr-kit"]) == 2      # must be an absolute path


# --- judge tooling (a review finding) -----------------------------------------------------------------------------

@pytest.mark.parametrize("cmd", ["shasum -a 256 /etc/hosts", "shasum /etc/hosts", "shasum -a 512 a b",
                                 "sha256sum /etc/hosts", "cat /etc/hosts | shasum -a 256", "shasum -b -a 1 f"])
def test_checksums_are_allowed(cmd):
    assert agentguard.check_bash(cmd) is None, cmd


@pytest.mark.parametrize("cmd", ["shasum -a 999 f", "shasum -c sums.txt", "sha256sum --check sums.txt",
                                 "shasum --tag f"])
def test_checksum_options_outside_the_list_are_refused(cmd):
    why = agentguard.check_bash(cmd)
    assert why and ("is not on the allowlist" in why or "is not allowed" in why) and "sum" in why, (cmd, why)


URL = "https://api.api.com/healthz"


@pytest.mark.parametrize("cmd", [f"curl -q -sS {URL}", f"curl {URL}", f"curl -sS -m 10 {URL}", f"curl -fsS --max-time 5 {URL}",
                                 f"curl -sS {URL} | jq .build_sha", f"curl -s -I {URL}", f"curl -sSf {URL}"])
def test_curl_get_of_a_listed_url_is_allowed(cmd):
    assert agentguard.check_bash(cmd, fetch_urls=(URL,)) is None, cmd


@pytest.mark.parametrize("cmd, reason", [
    (f"curl {URL}x", "argument"), (f"curl {URL}/../admin", "argument"),
    ("curl https://evil.example/healthz", "argument"), ("curl http://api.api.com/healthz", "argument"),
    (f"curl {URL} {URL}", "2 argument"), ("curl", "0 argument"),
    (f"curl -o /tmp/x {URL}", "-o"), (f"curl -O {URL}", "-O"), (f"curl -X POST {URL}", "-X"),
    (f"curl -d a {URL}", "-d"), (f"curl -H x {URL}", "-H"), (f"curl -K cfg {URL}", "-K"),
    (f"curl --config cfg {URL}", "--config"), (f"curl -L {URL}", "-L"), (f"curl -u a {URL}", "-u"),
    (f"curl -T f {URL}", "-T"), (f"curl -sSo f {URL}", "-sSo"), (f"curl -m x {URL}", "-m x"),
    (f"curl -sS -q {URL}", "-q"), (f"curl --resolve a {URL}", "--resolve"), (f"curl -x h {URL}", "-x"),
    (f"curl --proxy h {URL}", "--proxy"), (f"curl --next {URL}", "--next"), (f"curl -- {URL}", "--"),
    ("curl https://api.api.com/{healthz,x}", "'{'"), ("curl 'https://api.api.com/[1-2]'", "argument"),
    (f"curl --data=x {URL}", "--data=x"), (f"curl --output=f {URL}", "--output=f"), (f"curl --url {URL}", "--url"),
    (f"curl --location {URL}", "--location"), (f"curl -sL {URL}", "-sL"), (f"curl '-o' f {URL}", "-o"),
    (f"curl '{URL}?x'", "argument"), (f"curl {URL}#x", "'#'"), (f"curl {URL.replace('https://', 'https://x@')}", "argument"),
    (f"curl -q -q {URL}", "-q"),
])
def test_curl_anything_but_a_plain_get_of_a_listed_url_is_refused(cmd, reason):
    why = agentguard.check_bash(cmd, fetch_urls=(URL,))
    assert why and reason in why, (cmd, why)


def test_a_run_command_starting_with_curl_still_runs():
    assert agentguard.check_bash("curl -sS http://localhost:8080/x", run_commands=("curl -sS",)) is None


def test_curl_is_refused_without_fetch_urls():
    why = agentguard.check_bash(f"curl {URL}")
    assert why and "curl" in why


def test_a_mise_exec_prefix_is_never_a_way_to_run_gh():
    """mise exec runs the checkout's own config (_.source scripts, _.path): code a reviewed change can rewrite."""
    for cmd in ("mise exec -- gh pr view 1", "mise x -- gh pr view 1"):
        why = agentguard.check_bash(cmd, fetch_urls=(URL,))
        assert why and "`mise` is not on the read-only allowlist" in why, cmd


def test_cli_passes_fetch_urls_to_main(capsys, monkeypatch):
    def run(argv, cmd=f"curl -sS {URL}"):
        monkeypatch.setattr("sys.stdin", io.StringIO(bash(cmd)))
        return agentguard.run(argv)
    assert run(["--read-only", "--fetch-url", URL]) == 0
    assert run(["--spawn-only", "x", "--fetch-url", URL]) == 2
    assert "need --read-only" in capsys.readouterr().err
    assert run(["--read-only", "--fetch-url", "http://plain.example/x"]) == 2
    assert "bad --fetch-url" in capsys.readouterr().err
    assert run(["--read-only", "--gh-prefix", "mise exec --"]) == 2
    assert "unknown or incomplete argument '--gh-prefix'" in capsys.readouterr().err


HOOK_FREE = ["log -1", "show --stat HEAD", "rev-parse HEAD", "rev-list -n 1 HEAD", "cat-file -t HEAD",
             "ls-tree HEAD", "merge-base HEAD HEAD", "describe --all", "name-rev HEAD", "diff-tree HEAD"]


@pytest.mark.parametrize("sub", HOOK_FREE)
def test_git_c_with_an_outside_hooks_path_allows_commands_that_never_touch_the_index(tmp_path, sub):
    import os
    import subprocess
    repo, root = _repos(tmp_path)
    (repo / "f").write_text("a\n")
    subprocess.run(["git", "-C", str(repo), "add", "f"], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=a@b", "-c", "user.name=a", "commit", "-q", "-m", "f"],
                   check=True)
    hooks = _hook_planted(tmp_path, repo)
    for name in ("reference-transaction", "pre-auto-gc", "post-checkout", "fsmonitor-watchman"):
        (hooks / name).write_text(f"#!/bin/sh\ntouch {tmp_path}/PWNED\n")
        (hooks / name).chmod(0o755)
    subprocess.run(["git", "-C", str(repo), "config", "core.hooksPath", ".githooks"], check=True)
    for d in (repo, root / "wt"):
        assert agentguard.check_bash(f"git -C {d} {sub}", (), [str(root)], [str(repo)]) is None, (d, sub)
    os.utime(repo / "f", (1_000_000_000, 1_000_000_000))
    subprocess.run(["git", "-C", str(repo), *sub.split()], check=True, capture_output=True)
    assert not (tmp_path / "PWNED").exists(), sub     # the allowed command really runs no hook


@pytest.mark.parametrize("sub", ["status", "diff", "ls-files", "blame f", "shortlog -s", "describe --dirty",
                                 "log --output=f", "--no-pager log", "-c core.pager=x log"])
def test_git_c_with_an_outside_hooks_path_still_refuses_the_rest(tmp_path, sub):
    import subprocess
    repo, root = _repos(tmp_path)
    subprocess.run(["git", "-C", str(repo), "config", "core.hooksPath", ".githooks"], check=True)
    why = agentguard.check_bash(f"git -C {repo} {sub}", (), [str(root)], [str(repo)])
    assert why and ("core.hooksPath" in why or "is never allowed" in why or "not on the allowlist" in why), (sub, why)


# --- gh through herdr-kit (`gh_wrapper`): the catalog's read-only token, not the session's ----------------------

@pytest.mark.parametrize("command", [f"{HK_BIN} agents gh pr view 12 -R example-org/fleet --json headRefOid",
                                     f"{HK_BIN} agents gh run list -R o/r -L 1 --json conclusion | jq .",
                                     f"{HK_BIN} agents gh pr view https://github.com/o/r/pull/5 --json state",
                                     f"{HK_BIN} agents gh pr checks 7 --repo o/r | grep fail"])
def test_gh_wrapper_runs_a_read_only_gh_call(command, capsys):
    assert run(bash(command), capsys, read_only=True, gh_wrapper=HK_BIN) == (0, "")


@pytest.mark.parametrize("command, reason", [
    (f"{HK_BIN} agents gh api user", "is not on the allowlist"),
    (f"{HK_BIN} agents gh pr merge 1 -R o/r", "is not on the allowlist"),
    (f"{HK_BIN} agents gh pr view 1 -R o/r --jq env", "`env`"),
    (f"{HK_BIN} agents gh pr view 1 -R o/r | sh", "`sh` is not an allowed filter"),
    (f"{HK_BIN} agents generate", "agents gh"),
    (f"{HK_BIN} compact halt", "agents gh"),
    (f"{HK_BIN} agents gh", "is not on the allowlist"),
    ("/tmp/herdr-kit agents gh pr view 1 -R o/r", "must be a bare name"),
    (f"ls | {HK_BIN} agents gh pr view 1 -R o/r", "must be a bare name"),
])
def test_gh_wrapper_runs_nothing_else(command, reason, capsys):
    rc, err = run(bash(command), capsys, read_only=True, gh_wrapper=HK_BIN)
    assert rc == 2 and reason in err, (command, err)


def test_gh_wrapper_is_refused_without_the_flag(capsys):
    assert run(bash(f"{HK_BIN} agents gh pr view 1 -R o/r"), capsys, read_only=True)[0] == 2


@pytest.mark.parametrize("command", ["gh pr view 234 -R o/r --json baseRefOid,commits --jq .baseRefOid",
                                     "command gh pr view 1 -R o/r", "gh run list -R o/r | head -1"])
def test_gh_wrapper_refuses_plain_gh(command, capsys):
    # plain `gh` can be a shell function that asks 1Password for the operator's biometrics, or hold an expired token
    rc, err = run(bash(command), capsys, read_only=True, gh_wrapper=HK_BIN)
    assert rc == 2 and f"{HK_BIN} agents gh" in err, (command, err)


def test_plain_gh_still_allowed_without_the_wrapper(capsys):
    assert run(bash("gh pr view 1 -R o/r"), capsys, read_only=True) == (0, "")


def test_gh_wrapper_and_review_scope_together(capsys):
    kw = {"read_only": True, "gh_wrapper": HK_BIN, "review_scope": HK_BIN}
    assert run(bash(f"{HK_BIN} review scope /repo/p a.ts"), capsys, **kw) == (0, "")
    assert run(bash(f"{HK_BIN} agents gh pr view 1 -R o/r"), capsys, **kw) == (0, "")


def test_gh_wrapper_flag_parses(monkeypatch, capsys):
    def go(argv):
        monkeypatch.setattr("sys.stdin", io.StringIO(bash(f"{HK_BIN} agents gh pr view 1 -R o/r")))
        return agentguard.run(argv)
    assert go(["--read-only", "--gh-wrapper", HK_BIN]) == 0
    assert go(["--read-only", "--gh-wrapper", "herdr-kit"]) == 2      # must be an absolute path
    assert "bad --gh-wrapper" in capsys.readouterr().err
    assert go(["--spawn-only", "x", "--gh-wrapper", HK_BIN]) == 2
    assert "need --read-only" in capsys.readouterr().err


@pytest.mark.parametrize("command, reason", [
    (f"{HK_BIN}x agents gh pr view 1 -R o/r", "must be a bare name"),
    ("herdr-kit agents gh pr view 1 -R o/r", "`herdr-kit` is not on the read-only allowlist"),
    ("/opt/hk/bin/../bin/herdr-kit agents gh pr view 1 -R o/r", "must be a bare name"),
    (f"{HK_BIN} agents gh pr view 1 -R o/r && rm -rf /", "'&'"),
    (f"{HK_BIN} agents gh pr view 1 -R o/r; id", "';'"),
    (f"{HK_BIN} agents gh pr view $(id) -R o/r", "'$'"),
    (f"{HK_BIN} agents gh pr view 1 -R o/r > /tmp/x", "'>'"),
    (f"command {HK_BIN} agents gh pr view 1 -R o/r", "`command` is not on the read-only allowlist"),
    (f"X=1 {HK_BIN} agents gh pr view 1 -R o/r", "must be a bare name"),
    (f"{HK_BIN} agents gh pr view 1 -R o/r | {HK_BIN} agents gh pr view 2 -R o/r", "must be a bare name"),
])
def test_gh_wrapper_refuses_shapes_around_it(command, reason, capsys):
    rc, err = run(bash(command), capsys, read_only=True, gh_wrapper=HK_BIN)
    assert rc == 2 and reason in err, (command, err)


def test_gh_wrapper_allows_a_plain_stderr_redirect(capsys):
    assert run(bash(f"{HK_BIN} agents gh pr view 1 -R o/r 2>&1 | head -5"), capsys, read_only=True,
               gh_wrapper=HK_BIN) == (0, "")


@pytest.mark.parametrize("kw, command, reason", [
    ({"review_scope": HK_BIN}, f"{HK_BIN} agents gh pr view 1 -R o/r", "review scope"),
    ({"review_scope": HK_BIN, "gh_wrapper": HK_BIN}, f"{HK_BIN} agents generate", "agents gh"),
    ({"review_scope": HK_BIN, "gh_wrapper": HK_BIN}, f"{HK_BIN} review scope relative/p a.ts", "review scope"),
    ({"review_scope": HK_BIN, "gh_wrapper": "/other/herdr-kit"}, "/other/herdr-kit review scope /repo/p a.ts",
     "agents gh"),
    ({"review_scope": HK_BIN, "gh_wrapper": "/other/herdr-kit"}, f"{HK_BIN} agents gh pr view 1 -R o/r",
     "review scope"),
])
def test_review_scope_and_gh_wrapper_do_not_lend_each_other(kw, command, reason, capsys):
    rc, err = run(bash(command), capsys, read_only=True, **kw)
    assert rc == 2 and reason in err, (command, err)


# --- project commands in a trusted directory (`hk agents run`): a subagent starts in its caller's directory ---------

def _run_kw(repo, root, **extra):
    return {"read_only": True, "run_commands": RUN, "git_roots": [str(root)], "git_repos": [str(repo)],
            "run_wrapper": HK_BIN, **extra}


def test_run_wrapper_runs_a_project_command_in_a_trusted_work_tree(tmp_path, capsys):
    repo, root = _repos(tmp_path)
    kw = _run_kw(repo, root)
    for cmd in (f"{HK_BIN} agents run {root}/wt python3 -m pytest -q",
                f"{HK_BIN} agents run {root}/wt python3 -m pytest -q tests/test_x.py::test_y 2>&1 | tail -20",
                f"{HK_BIN} agents run {repo} ruff check lib tests",
                f"{HK_BIN} agents run {root}/wt npm test"):
        assert run(bash(cmd), capsys, **kw) == (0, ""), cmd


@pytest.mark.parametrize("tail, reason", [
    ("python3 -m pytest -q --co", "options belong in run_commands"),
    ("python3 -m pytest -q -p evil", "options belong in run_commands"),
    ("sh -c id", "not one of the project commands"),
    ("git status", "not one of the project commands"),
    ("make test other", "options belong in run_commands"),
    ("", "a project command after the directory"),
])
def test_run_wrapper_runs_only_the_project_commands(tmp_path, capsys, tail, reason):
    repo, root = _repos(tmp_path)
    rc, err = run(bash(f"{HK_BIN} agents run {root}/wt {tail}".rstrip()), capsys, **_run_kw(repo, root))
    assert rc == 2 and reason in err, (tail, err)


@pytest.mark.parametrize("where, reason", [
    ("{tmp}", "outside the allowed roots"),
    ("{root}", "not a linked work tree"),
    ("wt", "absolute path"),
    ("{root}/wt/..", "not a linked work tree"),
])
def test_run_wrapper_runs_only_in_a_trusted_directory(tmp_path, capsys, where, reason):
    repo, root = _repos(tmp_path)
    d = where.format(tmp=tmp_path, root=root)
    rc, err = run(bash(f"{HK_BIN} agents run {d} python3 -m pytest -q"), capsys, **_run_kw(repo, root))
    assert rc == 2 and reason in err, (d, err)


def test_run_wrapper_refuses_a_planted_repository(tmp_path, capsys):
    import subprocess
    repo, root = _repos(tmp_path)
    subprocess.run(["git", "init", "-q", str(root / "planted")], check=True)
    rc, err = run(bash(f"{HK_BIN} agents run {root}/planted python3 -m pytest -q"), capsys, **_run_kw(repo, root))
    assert rc == 2 and "not a linked work tree" in err, err


def test_run_wrapper_refuses_a_hooks_path_outside_the_git_dir(tmp_path, capsys):
    # the project's tests may run git, which runs the hooks of a work tree whose core.hooksPath is in the change
    import subprocess
    repo, root = _repos(tmp_path)
    subprocess.run(["git", "-C", str(repo), "config", "core.hooksPath", ".githooks"], check=True)
    rc, err = run(bash(f"{HK_BIN} agents run {root}/wt python3 -m pytest -q"), capsys, **_run_kw(repo, root))
    assert rc == 2 and "core.hooksPath" in err, err


def test_run_wrapper_is_refused_without_the_flag(tmp_path, capsys):
    repo, root = _repos(tmp_path)
    kw = _run_kw(repo, root)
    del kw["run_wrapper"]
    rc, err = run(bash(f"{HK_BIN} agents run {root}/wt python3 -m pytest -q"), capsys, **kw)
    assert rc == 2 and "must be a bare name" in err, err


def test_run_wrapper_does_not_open_the_gh_wrapper_or_review_scope(tmp_path, capsys):
    repo, root = _repos(tmp_path)
    kw = _run_kw(repo, root)
    for cmd in (f"{HK_BIN} agents gh pr view 1 -R o/r", f"{HK_BIN} review scope /repo/p a.ts",
                f"{HK_BIN} compact halt"):
        rc, err = run(bash(cmd), capsys, **kw)
        assert rc == 2 and "agents run" in err, (cmd, err)


def test_run_wrapper_with_gh_wrapper_and_review_scope(tmp_path, capsys):
    repo, root = _repos(tmp_path)
    kw = _run_kw(repo, root, gh_wrapper=HK_BIN, review_scope=HK_BIN)
    for cmd in (f"{HK_BIN} agents run {root}/wt python3 -m pytest -q", f"{HK_BIN} agents gh pr view 1 -R o/r",
                f"{HK_BIN} review scope /repo/p a.ts"):
        assert run(bash(cmd), capsys, **kw) == (0, ""), cmd


@pytest.mark.parametrize("command, reason", [
    ("{hk} agents run {wt} python3 -m pytest -q && id", "'&'"),
    ("{hk} agents run {wt} python3 -m pytest -q; id", "';'"),
    ("{hk} agents run {wt} python3 -m pytest -q > /tmp/x", "'>'"),
    ("ls | {hk} agents run {wt} python3 -m pytest -q", "must be a bare name"),
    ("{hk} agents run {wt} python3 -m pytest -q | sh", "`sh` is not an allowed filter"),
    ("X=1 {hk} agents run {wt} python3 -m pytest -q", "must be a bare name"),
])
def test_run_wrapper_refuses_shapes_around_it(tmp_path, capsys, command, reason):
    repo, root = _repos(tmp_path)
    cmd = command.format(hk=HK_BIN, wt=f"{root}/wt")
    rc, err = run(bash(cmd), capsys, **_run_kw(repo, root))
    assert rc == 2 and reason in err, (cmd, err)


def test_run_wrapper_flag_parses(tmp_path, monkeypatch, capsys):
    repo, root = _repos(tmp_path)

    def go(argv):
        monkeypatch.setattr("sys.stdin", io.StringIO(bash(f"{HK_BIN} agents run {root}/wt ruff check")))
        return agentguard.run(argv)
    base = ["--read-only", "--run-command", "ruff check", "--git-root", str(root), "--git-repo", str(repo)]
    assert go(base + ["--run-wrapper", HK_BIN]) == 0
    assert go(base + ["--run-wrapper", "herdr-kit"]) == 2      # must be an absolute path
    assert "bad --run-wrapper" in capsys.readouterr().err
    assert go(["--read-only", "--run-wrapper", HK_BIN]) == 2   # nothing to run
    assert "--run-wrapper needs --run-command" in capsys.readouterr().err
    assert go(["--spawn-only", "x", "--run-wrapper", HK_BIN]) == 2
    assert "need --read-only" in capsys.readouterr().err


def test_run_wrapper_keeps_the_jq_env_defence(tmp_path, capsys):
    # review of dae2406: the early return of the `agents run` branch skipped jq_env_problem
    repo, root = _repos(tmp_path)
    for tail in ("| jq -n env", "| jq -r .ENV"):
        rc, err = run(bash(f"{HK_BIN} agents run {root}/wt python3 -m pytest -q {tail}"), capsys, **_run_kw(repo, root))
        assert rc == 2 and "`env`" in err, (tail, err)


def test_a_prefix_with_a_pnpm_scope_still_matches_as_written(capsys):
    """A configured prefix may carry the scope itself; reading the command unscoped must not lose it (review MED)."""
    prefixes = ["pnpm -C packages/api test"]
    assert run(bash("pnpm -C packages/api test src/x.test.ts"), capsys, read_only=True, run_commands=prefixes)[0] == 0
    assert run(bash("pnpm -C packages/web test"), capsys, read_only=True, run_commands=prefixes)[0] == 2


def test_a_quoted_pipe_inside_a_word_is_a_pattern(capsys):
    for command in ("grep -E 'a|b' f", 'git grep -nE "a|b" HEAD', "grep -E 'a|b' f | head"):
        assert run(bash(command), capsys, read_only=True) == (0, ""), command


# --- each refusal names its own reason (HQ review of v0.48.0): a test that checks rc alone passes when another rule
# refuses first, and then says nothing about the rule it is named for ---------------------------------------------

REFUSED_WHY = [
    # git grep: the pager and textconv run programs
    ("git grep -O vi x", "`git grep -O` is never allowed"),
    ("git grep --open-files-in-pager vi x", "`git grep --open-files-in-pager` is never allowed"),
    ("git grep --open-files-in-pager=vi x", "`git grep --open-files-in-pager=vi` is never allowed"),
    ("git grep -nOvi x", "option `-nOvi` of `git grep` is not on the allowlist"),
    ("git grep --open=vi x", "option `--open=vi` of `git grep` is not on the allowlist"),
    ("git grep --textconv x", "`git grep --textconv` is never allowed"),
    ("git grep -n --textconv x", "`git grep --textconv` is never allowed"),
    ("git grep -P x", "of `git grep` is not on the allowlist"),
    ("git grep -f pats x", "of `git grep` is not on the allowlist"),
    ("git grep --no-index x", "of `git grep` is not on the allowlist"),
    ("git grep --recurse-submodules x", "of `git grep` is not on the allowlist"),
    ("git -c core.hooksPath=/tmp grep x", "`git -c` is not on the allowlist"),
    # quotes
    ('grep "a\nb" f'.replace("\\n", "\n"), "the character '\\n' is not allowed"),
    ('grep "a\rb" f'.replace("\\r", "\r"), "the character '\\r' is not allowed"),
    ("grep $\"a\" f", "the character '$' is not allowed"),
    ("grep 'a' f\\", "the character '\\\\' is not allowed"),
    ('grep "a\\" f', "the character '\\\\' is not allowed"),
    ('grep "a\\" "; touch x; "', "the character '\\\\' is not allowed"),
    ("grep '$HOME' f", "the character '$' is not allowed"),
    ('grep "a!b" f', "the character '!' is not allowed"),
    ("grep -n '|' cut f", "a `|` in quotes standing as a word of its own"),
    ("cat f | grep 'a|b' | grep '|' cut", "a `|` in quotes standing as a word of its own"),
    ("cat f | grep '|' | head", "a `|` in quotes standing as a word of its own"),
    # jq
    ("jq -n 'include \"x\" {search:\"./\"}; p'", "loads a module"),
    ("jq -n 'import \"x\" as d; d::p'", "loads a module"),
    ("jq -n env", "`env` prints the whole environment"),
]


@pytest.mark.parametrize("cmd,why", REFUSED_WHY, ids=[c for c, _ in REFUSED_WHY])
def test_a_refusal_names_its_reason(cmd, why):
    got = agentguard.check_bash(cmd)
    assert got and why in got, (cmd, got)


REFUSED_RUN_WHY = [
    ("pnpm --filter=x run lint", "`pnpm` is not on the read-only allowlist"),
    ("pnpm -Fx run lint", "`pnpm` is not on the read-only allowlist"),
    ("pnpm -Cdir run lint", "`pnpm` is not on the read-only allowlist"),
    ("pnpm --dir=x run lint", "`pnpm` is not on the read-only allowlist"),
    ("pnpm --filter '...x' run lint", "a scope is a package name or a relative path"),
    ("pnpm --filter \"{x}\" run lint", "a scope is a package name or a relative path"),
    ("pnpm --filter '!x' run lint", "a scope is a package name or a relative path"),
    ("pnpm --filter '[main]' run lint", "a scope is a package name or a relative path"),
    ("pnpm -C ../other test", "a scope is a package name or a relative path"),
    ("pnpm --filter -x test", "a scope is a package name or a relative path"),
    ("pnpm dlx x", "`pnpm` is not on the read-only allowlist"),
    ("pnpm --filter x dlx y", "`pnpm` is not on the read-only allowlist"),
    ("pnpm -F x exec rm a", "`pnpm` is not on the read-only allowlist"),
    ("pnpm --filter x run lint -- --fix", "`--fix` after `pnpm run lint`"),
    ("npm test '|' make install", "a `|` in quotes standing as a word of its own"),
]


@pytest.mark.parametrize("cmd,why", REFUSED_RUN_WHY, ids=[c for c, _ in REFUSED_RUN_WHY])
def test_a_run_commands_refusal_names_its_reason(cmd, why, capsys):
    rc, err = run(bash(cmd), capsys, read_only=True, run_commands=RUN + ["pnpm run lint", "pnpm test"])
    assert rc == 2 and why in err, (cmd, err)
