# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""[rules] and [[rules.repo]]: which repositories get a rules tree, and when a change of their agent files or guards
takes effect."""
from pathlib import Path

import pytest

from herdr_kit import config
from herdr_kit.rules.config import DEFAULT_AGENT_PATHS, DEFAULT_GUARD_PATHS, RulesRepo

SESSIONS = '[[session]]\nname = "one"\nprojects = []\n'


def load(write_config, text):
    write_config(SESSIONS + text)
    return config.load()


def errors(write_config, text):
    write_config(SESSIONS + text)
    with pytest.raises(config.ConfigError) as e:
        config.load()
    return e.value.errors


def test_older_config_without_rules_loads(home, write_config):
    cfg = load(write_config, "")
    assert cfg.rules == [] and cfg.rules_refresh_minutes == 15


def test_defaults_are_merged(home, write_config):
    (r,) = load(write_config, '[[rules.repo]]\npath = "~/projects/app"\n').rules
    assert r == RulesRepo(name="app", path=Path(home) / "projects" / "app", text_from="merged",
                          guards_from="merged", accepted=None, agent_paths=DEFAULT_AGENT_PATHS,
                          guard_paths=DEFAULT_GUARD_PATHS)
    assert DEFAULT_AGENT_PATHS == ("CLAUDE.md", "AGENTS.md", "**/CLAUDE.md", ".claude/rules/**")
    # everything that carries code or permissions is a guard: subagents (permissionMode, hooks), skills with
    # scripts, commands, MCP servers, local settings and plugin configs
    assert DEFAULT_GUARD_PATHS == (".claude/settings.json", ".claude/settings.local.json", ".claude/hooks/**",
                                   ".claude/agents/**", ".claude/skills/**", ".claude/commands/**", ".claude/*.json",
                                   ".mcp.json")


def test_name_is_the_path_basename_unless_given(home, write_config):
    cfg = load(write_config, '[[rules.repo]]\npath = "/x/app"\n[[rules.repo]]\npath = "/y/apm2"\nname = "other"\n')
    assert [r.name for r in cfg.rules] == ["app", "other"]


def test_values_are_read(home, write_config):
    cfg = load(write_config, '[rules]\nrefresh_minutes = 30\n[[rules.repo]]\npath = "/x/app"\ntext_from = "accepted"\n'
               'accepted = "command:/opt/hk/bin/herdr-kit review verdict"\nreviewers = ["hq", "judge-host"]\n'
               'agent_paths = ["CLAUDE.md"]\nguard_paths = [".claude/settings.json"]\n')
    (r,) = cfg.rules
    assert cfg.rules_refresh_minutes == 30
    assert (r.text_from, r.guards_from, r.accepted) == ("accepted", "merged",
                                                        "command:/opt/hk/bin/herdr-kit review verdict")
    assert (r.agent_paths, r.guard_paths) == (("CLAUDE.md",), DEFAULT_GUARD_PATHS)     # guard_paths only add
    assert r.reviewers == ("hq", "judge-host")


def test_paths_include_guards_only_when_guards_are_accepted():
    base = dict(name="a", path=Path("/a"), accepted="command:x", agent_paths=("CLAUDE.md",),
                guard_paths=(".claude/settings.json",))
    assert RulesRepo(text_from="accepted", guards_from="merged", **base).overlay_paths() == ("CLAUDE.md",)
    assert RulesRepo(text_from="accepted", guards_from="accepted", **base).overlay_paths() == (
        "CLAUDE.md", ".claude/settings.json")
    assert RulesRepo(text_from="merged", guards_from="accepted", **base).overlay_paths() == (".claude/settings.json",)
    assert RulesRepo(text_from="merged", guards_from="merged", **base).tree_paths() == (
        "CLAUDE.md", ".claude/settings.json")


@pytest.mark.parametrize("text, msg", [
    ('[[rules.repo]]\npath = "/a"\naccepted = "label:ok"\ntext_from = "accepted"\n',
     "rules.repo[0].accepted = 'label:ok': use \"command:<command>\""),
    ('[[rules.repo]]\npath = "/a"\ntext_from = "accepted"\n', "rules.repo[0]: text_from = \"accepted\" needs accepted"),
    ('[[rules.repo]]\npath = "/a"\ntext_from = "accepted"\naccepted = "command:x"\n',
     "rules.repo[0]: text_from = \"accepted\" needs reviewers"),
    ('[[rules.repo]]\npath = "/a"\nreviewers = ["HQ x"]\n', "rules.repo[0].reviewers"),
    ('[[rules.repo]]\npath = "/a"\nguard_restarts = "no"\n', "rules.repo[0].guard_restarts"),
    ('[[rules.repo]]\npath = "/a"\nguards_from = "accepted"\naccepted = "command:x"\n',
     "rules.repo[0].guards_from = \"accepted\": not available yet"),
    ('[[rules.repo]]\npath = "/a"\ntext_from = "approved"\n', "rules.repo[0].text_from"),
    ('[[rules.repo]]\npath = "/a"\nguards_from = 1\n', "rules.repo[0].guards_from"),
    ('[[rules.repo]]\npath = "relative/a"\n', "rules.repo[0].path"),
    ('[[rules.repo]]\nname = "a"\n', "rules.repo[0].path"),
    ('[[rules.repo]]\npath = "/a"\n[[rules.repo]]\npath = "/b/a"\n', "rules.repo[1]: name 'a' is used twice"),
    ('[[rules.repo]]\npath = "/a"\n[[rules.repo]]\npath = "/a"\nname = "b"\n', "rules.repo[1]: path /a is used twice"),
    ('[[rules.repo]]\npath = "/a"\nname = "A b"\n', "rules.repo[0].name"),
    ('[[rules.repo]]\npath = "/a"\nagent_paths = []\n', "rules.repo[0].agent_paths"),
    ('[[rules.repo]]\npath = "/a"\nagent_paths = ["../x"]\n', "rules.repo[0].agent_paths"),
    ('[[rules.repo]]\npath = "/a"\nguard_paths = ["/etc/x"]\n', "rules.repo[0].guard_paths"),
    ('[[rules.repo]]\npath = "/a"\nfoo = 1\n', "rules.repo[0]: unknown key(s) foo"),
    ('[rules]\nrefresh_minutes = 2\n', "rules.refresh_minutes"),
    ('[rules]\nbar = 1\n', "[rules]: unknown key(s) bar"),
    ('[rules]\nrepo = "x"\n', "rules.repo"),
])
def test_errors_name_the_key(home, write_config, text, msg):
    errs = errors(write_config, text)
    assert any(msg in e for e in errs), errs


def test_repo_for_matches_the_checkout_and_its_linked_worktrees(home, write_config, tmp_path):
    import subprocess
    repo = tmp_path / "app"
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q",
                    "--allow-empty", "-m", "i"], check=True)
    wt = tmp_path / "app-wt"
    subprocess.run(["git", "-C", str(repo), "worktree", "add", "-q", str(wt)], check=True)
    cfg = load(write_config, f'[[rules.repo]]\npath = "{repo}"\n')
    from herdr_kit.rules.config import repo_for
    assert repo_for(cfg, str(repo)).name == "app"
    (wt / "sub").mkdir()
    assert repo_for(cfg, str(wt / "sub")).name == "app"
    assert repo_for(cfg, str(tmp_path)) is None
    assert repo_for(cfg, "/nonexistent/x") is None


def test_guards_from_accepted_is_refused(home, write_config):
    """A local verdict can be written by any process of the user, so guards come only from merged code until the
    acceptance signal is one no agent session can give."""
    errs = errors(write_config, '[[rules.repo]]\npath = "/a"\nguards_from = "accepted"\naccepted = "command:x"\n')
    assert any("rules.repo[0].guards_from" in e and "check run or commit status" in e for e in errs), errs


def test_guard_paths_only_add_to_the_defaults(write_config, tmp_path):
    from herdr_kit.rules.config import DEFAULT_GUARD_PATHS
    write_config('[[session]]\nname = "one"\nprojects = []\n[[rules.repo]]\n'
                 f'path = "{tmp_path}"\nguard_paths = ["scripts/guards/**"]\n')
    cfg = config.load(check_paths=False)
    assert cfg.rules[0].guard_paths == (*DEFAULT_GUARD_PATHS, "scripts/guards/**")


def test_cached_common_dirs_nests_and_restores_after_an_exception(monkeypatch):
    """Inside one block a path is asked of git once; a nested block shares the outer cache and does not end it; the cache
    is gone when the outermost block ends, also by an exception, so the next call asks git again."""
    from herdr_kit.rules import config as rules_config
    asked = []
    monkeypatch.setattr(rules_config, "_common_dir", lambda path: asked.append(path) or f"/common/{path}")
    assert rules_config._git_dir("/a") == "/common//a" and asked == ["/a"]       # no block: asked every time
    assert rules_config._git_dir("/a") == "/common//a" and asked == ["/a", "/a"]
    asked.clear()
    with rules_config.cached_common_dirs():
        rules_config._git_dir("/a")
        with rules_config.cached_common_dirs():
            rules_config._git_dir("/a")                                          # the outer cache answers
            rules_config._git_dir("/b")
        rules_config._git_dir("/b")                                              # the inner block's end left the cache alone
        assert asked == ["/a", "/b"] and rules_config._dirs is not None
    assert rules_config._dirs is None
    asked.clear()
    with pytest.raises(RuntimeError):
        with rules_config.cached_common_dirs():
            with rules_config.cached_common_dirs():
                rules_config._git_dir("/a")
                raise RuntimeError("a view failed half way")
    assert rules_config._dirs is None                                            # restored: nothing stays cached
    rules_config._git_dir("/a")
    rules_config._git_dir("/a")
    assert asked == ["/a", "/a", "/a"]
