# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`[rules]` and `[[rules.repo]]` in config.toml: which repositories get a rules tree, which of their files it holds,
and when a change of their text (agent files) and of their guards (everything that carries code or permissions)
takes effect: after merge (`merged`, the default) or, for text, once a PR is accepted on its exact head sha
(`accepted`, with `accepted = "command:<cmd>"`, run as `<cmd> <repo path> <pr> <sha>`; exit 0 means accepted).
Guards come only from merged code: a verdict kept on this machine can be written by any process of the user, so
`guards_from = "accepted"` waits for a signal no agent session can give (a check run or commit status)."""
import contextlib
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

DEFAULT_AGENT_PATHS = ("CLAUDE.md", "AGENTS.md", "**/CLAUDE.md", ".claude/rules/**")
# subagents carry permissionMode and hooks, skills carry scripts, and plugins read their configs from .claude/*.json
DEFAULT_GUARD_PATHS = (".claude/settings.json", ".claude/settings.local.json", ".claude/hooks/**", ".claude/agents/**",
                       ".claude/skills/**", ".claude/commands/**", ".claude/*.json", ".mcp.json")
FROM = ("merged", "accepted")
REPO_KEYS = {"path", "name", "text_from", "guards_from", "accepted", "agent_paths", "guard_paths", "reviewers",
             "guard_restarts"}
RULES_KEYS = {"repo", "refresh_minutes"}
REFRESH_DEFAULT, REFRESH_MIN = 15, 5
NAME = re.compile(r"[a-z0-9][a-z0-9._-]{0,63}")


@dataclass(frozen=True)
class RulesRepo:
    name: str
    path: Path               # the main checkout
    text_from: str           # merged | accepted
    guards_from: str         # merged | accepted
    accepted: str | None     # "command:<cmd>"
    agent_paths: tuple
    guard_paths: tuple
    reviewers: tuple = ()    # herdr agent names whose verdicts count; none → nothing is accepted
    guard_restarts: bool = True   # the daemon restarts idle sessions onto newer guards and tells busy ones

    def tree_paths(self):
        """Every file the rules tree holds from `origin/<default>`."""
        return self.agent_paths + self.guard_paths

    def overlay_paths(self):
        """What an accepted PR may change in the tree."""
        return ((self.agent_paths if self.text_from == "accepted" else ())
                + (self.guard_paths if self.guards_from == "accepted" else ()))


def _paths(v, where, errors, default):
    if v is None:
        return default
    if (not isinstance(v, list) or not v
            or not all(isinstance(x, str) and x and not x.startswith("/") and ".." not in x.split("/") for x in v)):
        errors.append(f"{where}: use a non-empty list of paths relative to the repository (globs allowed, no ..)")
        return default
    return tuple(v)


def _repo(raw, i, errors, names, paths):
    where = f"rules.repo[{i}]"
    if not isinstance(raw, dict):
        errors.append(f"{where}: use a table")
        return None
    unknown = set(raw) - REPO_KEYS
    if unknown:
        errors.append(f"{where}: unknown key(s) {', '.join(sorted(unknown))}")
    p = raw.get("path")
    if not isinstance(p, str) or not os.path.isabs(os.path.expanduser(p)):
        errors.append(f"{where}.path: an absolute path (or ~/...) to the repository's main checkout")
        return None
    path = Path(os.path.expanduser(p))
    name = raw.get("name", path.name.lower())
    if not isinstance(name, str) or not NAME.fullmatch(name):
        errors.append(f"{where}.name = {name!r}: lower-case letters, digits and ._-")
        return None
    froms = {}
    for key in ("text_from", "guards_from"):
        v = raw.get(key, "merged")
        if v not in FROM:
            errors.append(f"{where}.{key} = {v!r}: use \"merged\" or \"accepted\"")
            v = "merged"
        froms[key] = v
    if froms["guards_from"] == "accepted":
        errors.append(f"{where}.guards_from = \"accepted\": not available yet: guards need an acceptance signal no "
                      "agent session can give (a check run or commit status); use \"merged\"")
        froms["guards_from"] = "merged"
    accepted = raw.get("accepted")
    if accepted is not None and not (isinstance(accepted, str) and accepted.startswith("command:")
                                     and accepted[len("command:"):].strip()):
        errors.append(f"{where}.accepted = {accepted!r}: use \"command:<command>\" (run as <command> <repo> <pr> "
                      "<sha>; exit 0 means a review without veto on that sha)")
        accepted = None
    for key in ("text_from", "guards_from"):
        if froms[key] == "accepted" and accepted is None and "accepted" not in raw:
            errors.append(f"{where}: {key} = \"accepted\" needs accepted = \"command:<command>\"")
    reviewers = raw.get("reviewers", [])
    if not isinstance(reviewers, list) or not all(isinstance(x, str) and NAME.fullmatch(x) for x in reviewers):
        errors.append(f"{where}.reviewers: a list of herdr agent names (lower-case letters, digits and ._-)")
        reviewers = []
    if froms["text_from"] == "accepted" and accepted is not None and not reviewers:
        errors.append(f"{where}: text_from = \"accepted\" needs reviewers = [<herdr agent names>]")
    guard_restarts = raw.get("guard_restarts", True)
    if not isinstance(guard_restarts, bool):
        errors.append(f"{where}.guard_restarts = {guard_restarts!r}: use true or false")
        guard_restarts = True
    if name in names:
        errors.append(f"{where}: name {name!r} is used twice")
    if str(path) in paths:
        errors.append(f"{where}: path {path} is used twice")
    names.add(name)
    paths.add(str(path))
    return RulesRepo(name, path, froms["text_from"], froms["guards_from"], accepted,
                     _paths(raw.get("agent_paths"), f"{where}.agent_paths", errors, DEFAULT_AGENT_PATHS),
                     # guard_paths only add: a list without .claude/agents/** would let a PR's file in there
                     # through as text, and the launch plugin copies it as an agent
                     tuple(dict.fromkeys(DEFAULT_GUARD_PATHS + _paths(raw.get("guard_paths"), f"{where}.guard_paths",
                                                                      errors, ()))),
                     tuple(reviewers), guard_restarts)


def load_rules(raw, errors):
    """([RulesRepo], refresh_minutes) from the config's `[rules]` table; every problem goes to `errors`."""
    st = raw.get("rules", {})
    if not isinstance(st, dict):
        errors.append("[rules]: use a table")
        return [], REFRESH_DEFAULT
    unknown = set(st) - RULES_KEYS
    if unknown:
        errors.append(f"[rules]: unknown key(s) {', '.join(sorted(unknown))}")
    minutes = st.get("refresh_minutes", REFRESH_DEFAULT)
    if isinstance(minutes, bool) or not isinstance(minutes, int) or minutes < REFRESH_MIN:
        errors.append(f"rules.refresh_minutes = {minutes!r}: a whole number of minutes, at least {REFRESH_MIN}")
        minutes = REFRESH_DEFAULT
    repos = st.get("repo", [])
    if not isinstance(repos, list):
        errors.append("rules.repo: use [[rules.repo]] tables")
        return [], minutes
    out, names, paths = [], set(), set()
    for i, r in enumerate(repos):
        repo = _repo(r, i, errors, names, paths)
        if repo:
            out.append(repo)
    return out, minutes


def _common_dir(path):
    try:
        r = subprocess.run(["git", "-C", path, "rev-parse", "--path-format=absolute", "--git-common-dir"],
                           capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return os.path.realpath(r.stdout.strip()) if r.returncode == 0 and r.stdout.strip() else None


_dirs = None        # {path: git common dir} while `cached_common_dirs` is open, else None


@contextlib.contextmanager
def cached_common_dirs():
    """Within the block every path is asked of git once (a view that resolves many projects against the same
    repositories). Not for code that changes a repository while it runs. Blocks nest (the inner one shares the outer
    one's cache; the cache is dropped when the outermost ends, also on an exception). The cache is one module global:
    single-threaded use only (every caller is a one-shot CLI command)."""
    global _dirs
    outer, _dirs = _dirs, {} if _dirs is None else _dirs
    try:
        yield
    finally:
        _dirs = outer


def _git_dir(path):
    if _dirs is None:
        return _common_dir(path)
    if path not in _dirs:
        _dirs[path] = _common_dir(path)
    return _dirs[path]


def repo_for(cfg, path):
    """The `[[rules.repo]]` whose repository `path` belongs to (its main checkout or a linked worktree), or None."""
    if not cfg.rules or not os.path.isdir(path):
        return None
    common = _git_dir(path)
    if common is None:
        return None
    for r in cfg.rules:
        if _git_dir(str(r.path)) == common:
            return r
    return None
