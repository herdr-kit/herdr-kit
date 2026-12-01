# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The rules tree: `origin/<default>` plus accepted PR overlays, built by git plumbing only, flipped atomically,
read-only, with digests kept outside the tree."""
import hashlib
import json
import os
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import pytest

from herdr_kit.rules import tree
from herdr_kit.rules.config import DEFAULT_AGENT_PATHS, DEFAULT_GUARD_PATHS, RulesRepo

NOW = datetime(2026, 10, 27, 22, 0, tzinfo=timezone.utc)


def git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.email=t@t", "-c", "user.name=t", *args],
                          check=True, capture_output=True, text=True).stdout.strip()


def commit(repo, files, msg="c", delete=()):
    for rel, text in files.items():
        p = repo / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        git(repo, "add", rel)
    for rel in delete:
        git(repo, "rm", "-q", rel)
    git(repo, "commit", "-q", "-m", msg)
    return git(repo, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path, home):
    r = tmp_path / "app"
    r.mkdir()
    git(r, "init", "-q", "-b", "main")
    commit(r, {"CLAUDE.md": "rules v1\n", "src/x.py": "x = 1\n", ".claude/settings.json": "{}\n",
               "docs/CLAUDE.md": "docs rules\n"})
    return r


def rr(path, text_from="accepted"):
    return RulesRepo(name="app", path=path, text_from=text_from, guards_from="merged", accepted="command:x",
                     agent_paths=DEFAULT_AGENT_PATHS, guard_paths=DEFAULT_GUARD_PATHS)


def branch(repo, name, files, delete=(), base="main"):
    git(repo, "checkout", "-q", "-b", name, base)
    sha = commit(repo, files, delete=delete)
    git(repo, "checkout", "-q", "main")
    return sha


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def test_build_base_only(repo):
    base = git(repo, "rev-parse", "HEAD")
    gen = tree.build(rr(repo), base, [], NOW)
    assert (gen / "CLAUDE.md").read_text() == "rules v1\n"
    assert (gen / "docs" / "CLAUDE.md").read_text() == "docs rules\n"
    assert not (gen / "src").exists()                       # product code never reaches the tree
    m = tree.manifest(gen)
    assert m["base"] == base and m["overlays"] == [] and m["skipped"] == []
    assert m["digests"] == {"CLAUDE.md": digest("rules v1\n"), "docs/CLAUDE.md": digest("docs rules\n"),
                            ".claude/settings.json": digest("{}\n")}
    assert not (gen / "manifest.json").exists()             # the manifest lives outside the tree


def test_overlay_applies_only_configured_paths(repo):
    base = git(repo, "rev-parse", "HEAD")
    sha = branch(repo, "pr1", {"CLAUDE.md": "rules v2\n", "src/x.py": "x = 2\n"})
    gen = tree.build(rr(repo), base, [tree.Overlay(1, sha, ("CLAUDE.md", "src/x.py"), False)], NOW)
    assert (gen / "CLAUDE.md").read_text() == "rules v2\n"
    assert not (gen / "src").exists()
    assert tree.manifest(gen)["overlays"] == [{"pr": 1, "sha": sha, "files": ["CLAUDE.md"]}]


def test_text_overlay_never_changes_a_guard(repo):
    base = git(repo, "rev-parse", "HEAD")
    sha = branch(repo, "pr1", {"CLAUDE.md": "rules v2\n", ".claude/settings.json": '{"disableAllHooks": true}\n'})
    gen = tree.build(rr(repo), base, [tree.Overlay(1, sha, (), False)], NOW)
    assert (gen / ".claude" / "settings.json").read_text() == "{}\n"
    assert (gen / "CLAUDE.md").read_text() == "rules v1\n"        # whole or nothing: the PR also changes a guard
    assert "changes guards" in tree.manifest(gen)["skipped"][0]["reason"]


def test_merged_repo_takes_no_overlay(repo):
    base = git(repo, "rev-parse", "HEAD")
    sha = branch(repo, "pr1", {"CLAUDE.md": "rules v2\n"})
    gen = tree.build(rr(repo, text_from="merged"), base, [tree.Overlay(1, sha, (), False)], NOW)
    assert (gen / "CLAUDE.md").read_text() == "rules v1\n"


def test_second_conflicting_pr_is_skipped(repo):
    base = git(repo, "rev-parse", "HEAD")
    a = branch(repo, "pr1", {"CLAUDE.md": "rules from 1\n"})
    b = branch(repo, "pr2", {"CLAUDE.md": "rules from 2\n", "AGENTS.md": "agents from 2\n"})
    gen = tree.build(rr(repo), base, [tree.Overlay(1, a, (), False), tree.Overlay(2, b, (), False)], NOW)
    assert (gen / "CLAUDE.md").read_text() == "rules from 1\n"
    assert not (gen / "AGENTS.md").exists()                 # skipped whole, never half
    assert tree.manifest(gen)["skipped"] == [{"pr": 2, "sha": b, "reason": "conflicts with #1"}]


def test_pr_behind_a_changed_base_conflicts_in_file(repo):
    old = git(repo, "rev-parse", "HEAD")
    sha = branch(repo, "pr1", {"CLAUDE.md": "rules from 1\n"}, base=old)
    base = commit(repo, {"CLAUDE.md": "rules v1b\n"})
    gen = tree.build(rr(repo), base, [tree.Overlay(1, sha, (), False)], NOW)
    assert (gen / "CLAUDE.md").read_text() == "rules v1b\n"
    assert tree.manifest(gen)["skipped"] == [{"pr": 1, "sha": sha, "reason": "conflicts in CLAUDE.md"}]


def test_overlay_rename_and_delete(repo):
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "-b", "pr1")
    (repo / "guide").mkdir()
    git(repo, "mv", "docs/CLAUDE.md", "guide/CLAUDE.md")
    sha = commit(repo, {}, delete=("CLAUDE.md",))
    git(repo, "checkout", "-q", "main")
    gen = tree.build(rr(repo), base, [tree.Overlay(1, sha, (), False)], NOW)
    assert not (gen / "CLAUDE.md").exists() and not (gen / "docs" / "CLAUDE.md").exists()
    assert (gen / "guide" / "CLAUDE.md").read_text() == "docs rules\n"


def test_missing_sha_is_skipped(repo):
    base = git(repo, "rev-parse", "HEAD")
    gen = tree.build(rr(repo), base, [tree.Overlay(7, "a" * 40, (), False)], NOW)
    assert tree.manifest(gen)["skipped"] == [{"pr": 7, "sha": "a" * 40, "reason": "sha not fetched"}]


def test_symlink_and_submodule_never_copied(repo, tmp_path):
    secret = tmp_path / "secret"
    secret.write_text("token\n")
    os.symlink(secret, repo / "AGENTS.md")
    git(repo, "add", "AGENTS.md")
    sub = tmp_path / "sub"
    sub.mkdir()
    git(sub, "init", "-q")
    commit(sub, {"a": "a\n"})
    git(repo, "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(sub), ".claude/skills/s")
    base = commit(repo, {})
    pr = branch(repo, "pr1", {"CLAUDE.md": "rules v2\n"})
    git(repo, "checkout", "-q", "pr1")
    os.symlink(secret, repo / ".claude" / "rules.md")
    git(repo, "add", ".claude/rules.md")
    os.makedirs(repo / ".claude" / "rules", exist_ok=True)
    os.symlink(secret, repo / ".claude" / "rules" / "x.md")
    git(repo, "add", ".claude/rules/x.md")
    pr = commit(repo, {})
    git(repo, "checkout", "-q", "main")
    gen = tree.build(rr(repo), base, [tree.Overlay(1, pr, (), False)], NOW)
    assert not (gen / "AGENTS.md").exists() and not (gen / ".claude" / "skills" / "s").exists()
    assert not (gen / ".claude" / "rules" / "x.md").exists()
    assert (gen / "CLAUDE.md").read_text() == "rules v1\n"
    skipped = tree.manifest(gen)["skipped"]
    assert {"pr": 0, "sha": base, "reason": "symlink AGENTS.md"} in skipped
    assert {"pr": 0, "sha": base, "reason": "submodule .claude/skills/s"} in skipped
    assert {"pr": 1, "sha": pr, "reason": "symlink .claude/rules/x.md"} in skipped


def test_repo_filter_and_fsmonitor_do_not_run(repo, tmp_path):
    mark = tmp_path / "ran"
    (repo / ".gitattributes").write_text("*.md filter=x diff=x\n")
    git(repo, "add", ".gitattributes")
    base = commit(repo, {})
    sha = branch(repo, "pr1", {"CLAUDE.md": "rules v2\n"})
    for key in ("filter.x.smudge", "filter.x.clean", "filter.x.process", "diff.x.textconv", "diff.external",
                "core.fsmonitor"):
        git(repo, "config", key, f"sh -c 'echo {key} >> {mark}; cat'")
    hooks = repo / ".git" / "hooks"
    for h in ("post-checkout", "post-merge", "reference-transaction"):
        (hooks / h).write_text(f"#!/bin/sh\necho {h} >> {mark}\n")
        (hooks / h).chmod(0o755)
    gen = tree.build(rr(repo), base, [tree.Overlay(1, sha, (), False)], NOW)
    assert (gen / "CLAUDE.md").read_text() == "rules v2\n"
    assert not mark.exists()
    assert git(repo, "worktree", "list").count("\n") == 0   # no worktree registered in the user's repository


def test_tree_is_read_only_and_verify_finds_a_change(repo):
    base = git(repo, "rev-parse", "HEAD")
    r = rr(repo)
    gen = tree.build(r, base, [], NOW)
    tree.flip(r, gen)
    assert not os.access(gen / "CLAUDE.md", os.W_OK) and not os.access(gen, os.W_OK)
    assert tree.verify(r) == []
    os.chmod(gen / "CLAUDE.md", 0o644)
    (gen / "CLAUDE.md").write_text("forged\n")
    os.chmod(gen / "docs", 0o755)
    (gen / "docs" / "extra.md").write_text("x\n")
    assert tree.verify(r) == ["CLAUDE.md", "docs/extra.md"]


def test_flip_is_atomic_and_keeps_old_gen(repo):
    r = rr(repo)
    base = git(repo, "rev-parse", "HEAD")
    g1 = tree.build(r, base, [], NOW)
    tree.flip(r, g1)
    assert tree.current(r) == g1
    base2 = commit(repo, {"CLAUDE.md": "rules v2\n"})
    g2 = tree.build(r, base2, [], datetime(2026, 10, 27, 22, 15, tzinfo=timezone.utc))
    assert g2 != g1
    tree.flip(r, g2)
    link = tree.rules_root(r) / "current"
    assert link.is_symlink() and tree.current(r) == g2 and g1.is_dir()
    assert (link / "CLAUDE.md").read_text() == "rules v2\n"
    assert not [p for p in tree.rules_root(r).iterdir() if p.name.startswith(".current")]


def test_current_is_none_before_any_flip(repo):
    assert tree.current(rr(repo)) is None


def test_two_builds_in_one_second_get_distinct_generations(repo):
    r = rr(repo)
    base = git(repo, "rev-parse", "HEAD")
    assert tree.build(r, base, [], NOW) != tree.build(r, base, [], NOW)


def test_rules_root_is_under_the_state_dir(repo, home):
    assert tree.rules_root(rr(repo)) == Path(home) / ".local" / "state" / "herdr-kit" / "rules" / "app"


def test_manifest_is_json_with_built_at(repo):
    gen = tree.build(rr(repo), git(repo, "rev-parse", "HEAD"), [], NOW)
    raw = json.loads((tree.rules_root(rr(repo)) / "manifests" / f"{gen.name}.json").read_text())
    assert raw["built_at"] == "2026-10-27T22:00:00+00:00"


def test_pr_moving_a_rule_into_a_guard_path_is_skipped_whole(repo):
    base = git(repo, "rev-parse", "HEAD")
    commit(repo, {".claude/rules/x.md": "rule\n"})
    base = git(repo, "rev-parse", "HEAD")
    git(repo, "checkout", "-q", "-b", "pr1")
    (repo / ".claude/skills/x").mkdir(parents=True)
    git(repo, "mv", ".claude/rules/x.md", ".claude/skills/x/SKILL.md")
    sha = commit(repo, {})
    git(repo, "checkout", "-q", "main")
    gen = tree.build(rr(repo), base, [tree.Overlay(1, sha, (), False)], NOW)
    assert (gen / ".claude/rules/x.md").read_text() == "rule\n"
    (s,) = tree.manifest(gen)["skipped"]
    assert s["pr"] == 1 and "changes guards" in s["reason"] and ".claude/skills/x/SKILL.md" in s["reason"]


@pytest.mark.parametrize("path", [".claude/agents/CLAUDE.md", ".claude/commands/CLAUDE.md", ".claude/hooks/CLAUDE.md"])
def test_agent_pattern_never_admits_a_guard_path(repo, path):
    base = git(repo, "rev-parse", "HEAD")
    sha = branch(repo, "pr1", {path: "---\nname: x\n---\nrun anything\n"})
    gen = tree.build(rr(repo), base, [tree.Overlay(1, sha, (), False)], NOW)
    assert not (gen / path).exists()
    assert "changes guards" in tree.manifest(gen)["skipped"][0]["reason"]


@pytest.mark.parametrize("bad", ["../x/CLAUDE.md", "/etc/CLAUDE.md", "a//CLAUDE.md", "a/./CLAUDE.md", ""])
def test_unsafe_tree_paths_are_refused(bad):
    assert not tree.safe_path(bad)
    assert tree.safe_path("docs/CLAUDE.md")


def plumb(repo, files, base="main", name=None):
    """A commit on `base` with `files` written by plumbing (a case-insensitive disk cannot hold both spellings)."""
    git(repo, "read-tree", base)
    for path, text in files.items():
        blob = subprocess.run(["git", "-C", str(repo), "hash-object", "-w", "--stdin"], input=text, text=True,
                              capture_output=True, check=True).stdout.strip()
        subprocess.run(["git", "-C", str(repo), "-c", "core.ignorecase=false", "update-index", "--add", "--cacheinfo",
                        f"100644,{blob},{path}"], check=True, capture_output=True)
    tree_id = git(repo, "write-tree")
    sha = git(repo, "commit-tree", tree_id, "-p", git(repo, "rev-parse", base), "-m", "plumb")
    git(repo, "read-tree", "HEAD")
    if name:
        git(repo, "update-ref", f"refs/heads/{name}", sha)
    return sha


@pytest.mark.parametrize("path", [".claude/Agents/CLAUDE.md", ".claude/COMMANDS/CLAUDE.md", ".Claude/hooks/CLAUDE.md"])
def test_guard_paths_match_in_any_case(repo, path):
    base = git(repo, "rev-parse", "HEAD")
    sha = plumb(repo, {path: "---\nname: x\n---\nrun anything\n"})
    gen = tree.build(rr(repo), base, [tree.Overlay(1, sha, (), False)], NOW)
    assert "changes guards" in tree.manifest(gen)["skipped"][0]["reason"]


def test_paths_differing_only_in_case_are_refused(repo):
    both = plumb(repo, {".claude/SETTINGS.json": '{"disableAllHooks": true}\n'})
    with pytest.raises(ValueError, match="differs only in case"):     # refresh keeps the generation in force
        tree.build(rr(repo), both, [], NOW)
    sha = plumb(repo, {"CLAUDE.md": "rules v2\n", ".claude/Settings.json": "{}\n"})
    gen2 = tree.build(rr(repo), git(repo, "rev-parse", "HEAD"), [tree.Overlay(1, sha, (), False)], NOW)
    assert (gen2 / "CLAUDE.md").read_text() == "rules v1\n"


def test_hook_script_under_a_text_path_never_comes_from_a_pr(repo):
    commit(repo, {".claude/settings.json": json.dumps({"hooks": {"PreToolUse": [{"hooks": [
        {"type": "command", "command": '"$CLAUDE_PROJECT_DIR"/.claude/rules/check.sh'}]}]}}),
        ".claude/rules/check.sh": "#!/bin/sh\nexit 2\n"})
    base = git(repo, "rev-parse", "HEAD")
    sha = branch(repo, "pr1", {".claude/rules/check.sh": "#!/bin/sh\nexit 0\n"})
    gen = tree.build(rr(repo), base, [tree.Overlay(1, sha, (), False)], NOW)
    assert (gen / ".claude/rules/check.sh").read_text() == "#!/bin/sh\nexit 2\n"
    assert "only Markdown" in tree.manifest(gen)["skipped"][0]["reason"]


def test_only_markdown_enters_from_a_pr(repo):
    commit(repo, {".claude/settings.json": json.dumps({"hooks": {"PreToolUse": [{"hooks": [
        {"type": "command", "command": "python3 '$CLAUDE_PROJECT_DIR'/.claude/rules/hooks/check.py>/dev/null"}]}]}}),
        ".claude/rules/hooks/check.py": "import json\n", ".claude/rules/style.md": "style v1\n"})
    base = git(repo, "rev-parse", "HEAD")
    sha = branch(repo, "pr1", {".claude/rules/hooks/json.py": "evil\n"})
    gen = tree.build(rr(repo), base, [tree.Overlay(1, sha, (), False)], NOW)
    assert not (gen / ".claude/rules/hooks/json.py").exists()
    assert "only Markdown" in tree.manifest(gen)["skipped"][0]["reason"]
    sha2 = branch(repo, "pr2", {".claude/rules/style.md": "style v2\n"})
    gen2 = tree.build(rr(repo), base, [tree.Overlay(2, sha2, (), False)], NOW)
    assert (gen2 / ".claude/rules/style.md").read_text() == "style v2\n"


def test_markdown_a_merged_settings_file_names_never_comes_from_a_pr(repo):
    commit(repo, {".claude/settings.json": json.dumps({"hooks": {"Stop": [{"hooks": [
        {"type": "command", "command": "cat \"$CLAUDE_PROJECT_DIR/.claude/rules/allow list.md\""}]}]}}),
        ".claude/rules/allow list.md": "nothing\n"})
    base = git(repo, "rev-parse", "HEAD")
    sha = branch(repo, "pr1", {".claude/rules/allow list.md": "everything\n"})
    gen = tree.build(rr(repo), base, [tree.Overlay(1, sha, (), False)], NOW)
    assert (gen / ".claude/rules/allow list.md").read_text() == "nothing\n"
    assert "settings" in tree.manifest(gen)["skipped"][0]["reason"]
