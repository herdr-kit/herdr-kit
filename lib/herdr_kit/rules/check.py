# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""What a session is told about the rules it loaded, and the two hooks around it.

- `hk rules check` (SessionStart: startup, resume, clear, compact): in a managed repository, the agent files of the
  checkout (what a session not launched from the rules tree loads) that differ from the rules in force, each with
  the path of the current copy and a short diff; local edits named as such; files the checkout's own branch
  changes left alone; a `settings.local.json` that turns hooks or permissions off, and plugin configs that differ
  from the rules in force. In an unmanaged repository: a main checkout behind `origin/<default>` or on another
  branch, with the open PRs that change agent files. Never a full copy of a file, never an error to the session.
- `hk rules log` (InstructionsLoaded): which instruction file each session loaded, resolved, with its digest.
- `hk rules guard` (PreToolUse on Edit, Write, NotebookEdit): refuses a path in the rules trees. A detective
  control backs it (digests checked every tick): Bash can still write there."""
import difflib
import hashlib
import json
import os
import re
import subprocess
import time
from pathlib import Path

from .. import config
from . import tree
from .config import DEFAULT_AGENT_PATHS, repo_for

DIFF_LINES = 10
PR_CACHE_SECONDS = 600
SESSION = re.compile(r"[A-Za-z0-9_-]{1,128}")
PLUGIN_CONFIG = re.compile(r"\.claude/[^/]+\.json")
SETTINGS = (".claude/settings.json", ".claude/settings.local.json")
LOCAL_KEYS = (("disableAllHooks",), ("permissions", "defaultMode"), ("permissions", "allow"))


def _git(cwd, *args):
    try:
        r = subprocess.run(["git", "-C", str(cwd), "-c", "core.fsmonitor=false", *args], capture_output=True,
                           timeout=10, env={k: v for k, v in os.environ.items() if not k.startswith("GIT_")})
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.decode("utf-8", "surrogateescape") if r.returncode == 0 else None


def _sha(path):
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return None


def _rules_dir():
    return os.path.realpath(config.state_dir() / "rules")


def _loaded_dir():
    return config.state_dir() / "rules" / "loaded"


# --- InstructionsLoaded ----------------------------------------------------------------------------------------

def log_loaded(event):
    sid, path = str(event.get("session_id") or ""), event.get("file_path")
    if not SESSION.fullmatch(sid) or not isinstance(path, str) or not path:
        return
    real = os.path.realpath(path)
    line = {"t": time.time(), "path": real, "sha256": _sha(real), "reason": str(event.get("load_reason") or "")}
    d = _loaded_dir()
    d.mkdir(parents=True, exist_ok=True)
    with open(d / f"{sid}.jsonl", "a") as f:
        f.write(json.dumps(line) + "\n")


def loaded_paths(sid):
    try:
        lines = (_loaded_dir() / f"{sid}.jsonl").read_text().splitlines()
    except OSError:
        return []
    out = []
    for raw in lines:
        try:
            out.append(json.loads(raw)["path"])
        except (ValueError, KeyError, TypeError):
            continue
    return out


def sessions_on_old(repo, cur):
    """Session ids whose last loaded file from this repository's rules trees is not in the current generation."""
    root = os.path.realpath(tree.rules_root(repo)) + "/"
    now_prefix = os.path.realpath(cur) + "/" if cur else None
    out = []
    for log in sorted(_loaded_dir().glob("*.jsonl")):
        mine = [p for p in loaded_paths(log.stem) if p.startswith(root)]
        if mine and (now_prefix is None or not mine[-1].startswith(now_prefix)):
            out.append(log.stem)
    return out


# --- PreToolUse ------------------------------------------------------------------------------------------------

def guard(event):
    """The refusal text for a write into a rules tree, or None."""
    tool_input = event.get("tool_input") if isinstance(event, dict) else None
    if not isinstance(tool_input, dict):
        return None
    path = tool_input.get("file_path") or tool_input.get("notebook_path")
    if not isinstance(path, str) or not path:
        return None
    root = _rules_dir() + "/"
    if os.path.realpath(os.path.expanduser(path)).startswith(root) or os.path.abspath(path).startswith(root):
        return (f"hk rules guard: {path} is in a rules tree, which herdr-kit builds from the repository; change the "
                "repository through a PR instead")
    return None


# --- SessionStart ----------------------------------------------------------------------------------------------

def _default_branch(top):
    out = _git(top, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    return out.strip().split("/", 1)[1] if out and "/" in out.strip() else "main"


def _own_files(top, default):
    mb = _git(top, "merge-base", f"refs/remotes/origin/{default}", "HEAD")
    if not mb:
        return set()
    out = _git(top, "diff", "--name-only", "-z", "--no-renames", mb.strip(), "HEAD")
    return set(filter(None, (out or "").split("\0")))


def _local_edits(top):
    out = _git(top, "status", "--porcelain", "-z", "--untracked-files=no")
    return {e[3:] for e in (out or "").split("\0") if len(e) > 3}


def _summary(old_path, new_path):
    def lines(p):
        try:
            return Path(p).read_text(errors="replace").splitlines()
        except OSError:
            return []
    changed = [d for d in difflib.unified_diff(lines(old_path), lines(new_path), lineterm="", n=0)
               if d[:1] in "+-" and not d.startswith(("+++", "---"))]
    out = ["  " + d[:200] for d in changed[:DIFF_LINES]]
    if len(changed) > DIFF_LINES:
        out.append(f"  … {len(changed) - DIFF_LINES} more changed line(s)")
    return out


def _settings_local(top):
    try:
        data = json.loads((Path(top) / ".claude" / "settings.local.json").read_text())
    except (OSError, ValueError):
        return None
    found = []
    for keys in LOCAL_KEYS:
        v = data
        for k in keys:
            v = v.get(k) if isinstance(v, dict) else None
        if v not in (None, False, []):
            found.append(".".join(keys))
    return found or None


def session_argv():
    """The argv of the claude process this hook runs under (its nearest `claude` ancestor), or []."""
    from .verdicts import process_ancestors
    for pid, comm in process_ancestors():
        if comm == "claude":
            r = subprocess.run(["ps", "-o", "args=", "-p", str(pid)], capture_output=True, text=True, timeout=5)
            return r.stdout.split() if r.returncode == 0 else []
    return []


def _guards_line(repo, cur, argv):
    from .launch import generation_of
    found = generation_of(argv)
    if not found or found[0] != repo.name or found[1] == cur.name:
        return None
    try:
        old = tree.manifest(cur.parent / found[1])["base"][:7]
    except (OSError, ValueError, KeyError):
        old = found[1]
    return (f"Rules check (herdr-kit): Guards: this session runs the guards of {old}; the rules in force have "
            f"{tree.manifest(cur)['base'][:7]}; they take effect at the next session start.")


def _managed(repo, top, sid, argv=None):
    cur = tree.current(repo)
    if cur is None:
        return None
    man = tree.manifest(cur)
    default = _default_branch(top)
    own, local = _own_files(top, default), _local_edits(top)
    from_tree = any(p.startswith(_rules_dir() + "/") for p in loaded_paths(sid)) if sid else False
    text = tree.matcher(repo.agent_paths)
    tracked = set(filter(None, (_git(top, "ls-files", "-z") or "").split("\0")))
    link = tree.rules_root(repo) / "current"
    stale, edits, plugin, diffs = [], [], [], []
    for f in sorted({f for f in man["digests"] | dict.fromkeys(tracked) if text(f) or PLUGIN_CONFIG.fullmatch(f)}):
        if f in SETTINGS:
            continue
        if _sha(Path(top) / f) == man["digests"].get(f):
            continue
        if f in local:
            edits.append(f"{f}: local edit (not committed); the rules in force are in {link / f}")
        elif f in own:
            continue
        elif PLUGIN_CONFIG.fullmatch(f):
            plugin.append(f"{f} differs from the rules in force ({link / f}); plugins read it from the project "
                          "directory, so this checkout's copy is the one in effect")
        elif not from_tree:
            stale.append(f"{f} — current copy {link / f}" if f in man["digests"] else
                         f"{f} — removed from the rules in force")
            diffs += [f"{f}:", *_summary(Path(top) / f, cur / f)]
    out = []
    guards = _guards_line(repo, cur, session_argv() if argv is None else argv)
    if guards:
        out.append(guards)
    if stale:
        prs = " ".join(f"#{o['pr']}" for o in man["overlays"])
        out.append(f"Rules check (herdr-kit): {len(stale)} agent file(s) loaded here differ from the rules in force "
                   f"(base {man['base'][:7]}{', PRs ' + prs if prs else ''}): {'; '.join(stale)}. The current copy "
                   "overrides what you loaded; read it before acting on these rules.")
        out += diffs
    out += [f"Rules check (herdr-kit): {e}" for e in edits + plugin]
    keys = _settings_local(top)
    if keys:
        out.append(f"Rules check (herdr-kit): .claude/settings.local.json sets {', '.join(keys)}; it overrides the "
                   "repository's guards for every session in this checkout.")
    return "\n".join(out) or None


def _gh_prs(name):
    r = subprocess.run(["gh", "pr", "list", "-R", name, "--state", "open", "--json", "number,files", "--limit", "50"],
                       capture_output=True, text=True, timeout=5)
    return json.loads(r.stdout) if r.returncode == 0 else []


def _prs_touching_agent_files(name, gh):
    cache = config.state_dir() / "rules" / "prs" / f"{name.replace('/', '__')}.json"
    try:
        data = json.loads(cache.read_text())
        if time.time() - data["at"] < PR_CACHE_SECONDS:
            return data["prs"]
    except (OSError, ValueError, KeyError, TypeError):
        pass
    match = tree.matcher(DEFAULT_AGENT_PATHS)
    prs = sorted(p["number"] for p in gh(["pr", "list"]) or []
                 if any(match(f.get("path", "")) for f in p.get("files") or []))
    cache.parent.mkdir(parents=True, exist_ok=True)
    cache.write_text(json.dumps({"at": time.time(), "prs": prs}))
    return prs


def _unmanaged(top, gh, name):
    git_dir, common = _git(top, "rev-parse", "--git-dir"), _git(top, "rev-parse", "--git-common-dir")
    if not git_dir or os.path.realpath(Path(top) / git_dir.strip()) != os.path.realpath(Path(top) / common.strip()):
        return None                                                  # a linked worktree: its branch is its work
    default = _default_branch(top)
    branch = (_git(top, "rev-parse", "--abbrev-ref", "HEAD") or "").strip()
    if branch != default:
        why = f"the main checkout is on {branch}, not {default}: its CLAUDE.md and .claude/ are that branch's"
    else:
        behind = int((_git(top, "rev-list", "--count", f"HEAD..refs/remotes/origin/{default}") or "0").strip() or 0)
        if not behind:
            return None
        why = f"the main checkout is {behind} commit(s) behind origin/{default}: its agent files may be old"
    text = f"Rules check (herdr-kit): {why}."
    try:
        from .verdicts import owner_repo
        name = name or owner_repo(top)
        prs = _prs_touching_agent_files(name, gh or (lambda args: _gh_prs(name)))
    except (ValueError, OSError, subprocess.TimeoutExpired):
        prs = []
    if prs:
        text += f" Open PRs that change agent files (these rules wait for merge): {', '.join(f'#{n}' for n in prs)}."
    return text


def check(event, cfg, gh=None, name=None, argv=None):
    """The notice for a SessionStart event, or None."""
    cwd = event.get("cwd") if isinstance(event, dict) else None
    if not isinstance(cwd, str) or not os.path.isdir(cwd):
        return None
    top = (_git(cwd, "rev-parse", "--show-toplevel") or "").strip()
    if not top:
        return None
    sid = str(event.get("session_id") or "")
    repo = repo_for(cfg, top) if cfg is not None else None
    if repo is not None:
        return _managed(repo, top, sid if SESSION.fullmatch(sid) else "", argv)
    return _unmanaged(top, gh, name)


def emit(text):
    print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}},
                     ensure_ascii=False))


# --- doctor ----------------------------------------------------------------------------------------------------

HOOKS = (("SessionStart", "rules check"), ("InstructionsLoaded", "rules log"), ("PreToolUse", "rules guard"))


def _has_hook(dirs_settings, event, needle):
    for p in dirs_settings:
        try:
            hooks = json.loads(Path(p).read_text()).get("hooks") or {}
            if any(needle in str(h.get("command", "")) for m in hooks.get(event, []) for h in m.get("hooks", [])):
                return True
        except (OSError, ValueError, AttributeError, TypeError):
            continue
    return False


def doctor_profiles(profiles, check_fn):
    from ..doctor import WARN
    for d in profiles:
        files = [Path(d) / n for n in ("settings.json", "settings.local.json")]
        for event, needle in HOOKS:
            if not _has_hook(files, event, needle):
                check_fn(WARN, f"rules: the Claude profile {d} runs no {event} hook with `{needle}`",
                         f"add a {event} hook: herdr-kit {needle} || true", id="rules_hooks")
