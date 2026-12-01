# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Which changed files the project's PR gate reviews.

A project declares its agentic PR review in `.claude/review-gate.json`. The reviewer runs the expensive review
kinds only on the files that gate will not review. No declaration means no gate; a declaration or scope that
cannot be read puts every file out of scope, so a mistake costs money, never a missed review."""
import json
import os
import re
from dataclasses import dataclass
from pathlib import Path

GATE_FILE = ".claude/review-gate.json"
GATE_KEYS = {"schema", "workflow", "repo", "fails_closed", "review_check", "scope"}
GLOB_SPECIAL = set("?[]{}")


class ScopeError(Exception):
    pass


@dataclass
class Gate:
    workflow: str
    repo: str | None
    fails_closed: bool
    review_check: str | None
    scope: object          # "all" or a tuple of globs
    globs_file: str | None = None


def worktree_reader(project):
    """Read repo-relative files from the checkout itself (hk doctor: the project's own files)."""
    project = Path(project)

    def read(rel):
        path = project / rel
        if not path.exists():
            return None
        try:
            return path.read_text()
        except (OSError, UnicodeDecodeError) as e:
            raise ScopeError(f"{rel}: cannot read ({e})") from None
    return read


def default_branch_reader(project):
    """Read repo-relative files from the default branch (origin/HEAD), never from the change under review: a pull
    request must not be able to decide its own review scope."""
    import subprocess

    def git(*args):
        try:
            return subprocess.run(["git", "-C", str(project), *args], capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.SubprocessError) as e:
            raise ScopeError(f"git failed: {e}") from None
    r = git("rev-parse", "--verify", "--quiet", "refs/remotes/origin/HEAD^{commit}")
    if r.returncode:
        raise ScopeError("no default branch to read the declaration from (origin/HEAD)")
    ref = r.stdout.strip()

    def read(rel):
        if git("cat-file", "-e", f"{ref}:{rel}").returncode:
            return None
        r = git("show", f"{ref}:{rel}")
        if r.returncode:
            raise ScopeError(f"{rel}: cannot read from the default branch")
        return r.stdout
    return read


def _json(read, rel, what):
    text = read(rel)
    if text is None:
        return None
    try:
        return json.loads(text)
    except ValueError as e:
        raise ScopeError(f"{what} {rel}: not JSON ({e})") from None


def _globs(read, rel):
    d = _json(read, rel, "scope file")
    if d is None:
        raise ScopeError(f"scope file {rel} is missing")
    if not isinstance(d, dict) or d.get("schema") != 1:
        raise ScopeError(f"scope file {rel}: schema must be 1")
    globs = d.get("globs")
    if not isinstance(globs, list) or not all(isinstance(g, str) and g for g in globs):
        raise ScopeError(f"scope file {rel}: globs must be a list of strings")
    bad = [g for g in globs if GLOB_SPECIAL & set(g) or g.startswith("!")]
    if bad:
        raise ScopeError(f"scope file {rel}: glob {bad[0]!r} uses syntax other than * and **")
    return tuple(globs)


def load_gate(project, read=None):
    """The project's gate, or None without a declaration; ScopeError when the declaration or its scope is bad.
    `read` (default: the checkout) returns a repo-relative file's text, or None when it does not exist."""
    read = read or worktree_reader(project)
    d = _json(read, GATE_FILE, "declaration")
    if d is None:
        return None
    if not isinstance(d, dict):
        raise ScopeError(f"{GATE_FILE}: must be a JSON object")
    unknown = sorted(set(d) - GATE_KEYS)
    if unknown:
        raise ScopeError(f"{GATE_FILE}: unknown key {unknown[0]!r}")
    if d.get("schema") != 1:
        raise ScopeError(f"{GATE_FILE}: schema must be 1")
    for k in ("workflow", "scope", "fails_closed"):
        if k not in d:
            raise ScopeError(f"{GATE_FILE}: {k} is required")
    if not isinstance(d["workflow"], str) or not d["workflow"]:
        raise ScopeError(f"{GATE_FILE}: workflow must be a path")
    if not isinstance(d["fails_closed"], bool):
        raise ScopeError(f"{GATE_FILE}: fails_closed must be true or false")
    repo, check = d.get("repo"), d.get("review_check")
    if repo is not None and not (isinstance(repo, str) and re.fullmatch(r"[\w.-]+/[\w.-]+", repo)):
        raise ScopeError(f"{GATE_FILE}: repo must be owner/name")
    if not d["fails_closed"] and not (isinstance(check, str) and check):
        raise ScopeError(f"{GATE_FILE}: review_check is required when fails_closed is false")
    scope, globs_file = d["scope"], None
    if scope == "all":
        pass
    elif isinstance(scope, dict) and set(scope) == {"globs_file"} and isinstance(scope["globs_file"], str):
        globs_file = os.path.normpath(scope["globs_file"])
        scope = _globs(read, globs_file)
    else:
        raise ScopeError(f'{GATE_FILE}: scope must be "all" or {{"globs_file": <path>}}')
    return Gate(d["workflow"], repo, d["fails_closed"], check, scope, globs_file)


def _join(glob):
    out = ""
    segs = glob.split("/")
    for i, seg in enumerate(segs):
        last = i == len(segs) - 1
        if seg == "**":
            out += ".*" if last else "(?:[^/]+/)*"
        else:
            out += "[^/]*".join(re.escape(p) for p in seg.split("*")) + ("" if last else "/")
    return out + "$"


def glob_match(glob, path):
    """`*` matches within one path segment, `**` any number of whole segments; the rest is literal."""
    return re.match(_join(glob), path) is not None


def _relative(project, f):
    if os.path.isabs(f):
        try:
            return str(Path(os.path.normpath(f)).relative_to(project))
        except ValueError:
            return None
    rel = os.path.normpath(f)
    return None if rel.startswith("..") else rel


def _split(project, gate, files):
    inn, out = [], []
    for f in files:
        rel = _relative(project, f)
        if rel is not None and (gate.scope == "all" or any(glob_match(g, rel) for g in gate.scope)):
            inn.append(rel)
        else:
            out.append(f if rel is None else rel)
    return inn, out


def split(project, files, read=None):
    """(in_scope, out_of_scope, why_not_evaluated): files the gate reviews, the rest, and why everything is out."""
    project = Path(project)
    try:
        gate = load_gate(project, read)
    except ScopeError as e:
        return [], list(files), str(e)
    if gate is None:
        return [], list(files), None
    return (*_split(project, gate, files), None)


def _gh(argv, cwd):
    import subprocess
    r = subprocess.run(argv, cwd=cwd, capture_output=True, text=True, timeout=20)
    if r.returncode:
        lines = (r.stderr or r.stdout).strip().splitlines()
        raise OSError(lines[-1] if lines else f"exit {r.returncode}")
    return r.stdout


def _review_ran(gate, project, pr, runner):
    """None when the PR's review check succeeded, else why everything goes out of scope."""
    try:
        rows = json.loads(runner(["gh", "pr", "checks", str(pr), "--json", "name,state"], str(project)))
    except (OSError, ValueError) as e:
        return f"gh failed: {str(e)[:120]}"
    except Exception as e:  # subprocess.TimeoutExpired and the like: never fail the review
        return f"gh failed: {type(e).__name__}"
    if not isinstance(rows, list):
        return "gh failed: unexpected output"
    states = {r.get("name"): r.get("state") for r in rows if isinstance(r, dict)}
    if states.get(gate.review_check) != "SUCCESS":
        return f"the PR's review check {gate.review_check} did not run"
    return None


def scope_lines(project, files, pr=None, runner=None, read=None):
    """The output of `herdr-kit review scope`: the gate, why scope was not evaluated (if so), then in:/out: lines.
    The declaration and the scope file come from the default branch (`read`), never from the change."""
    project = Path(project)
    rels = [_relative(project, f) or f for f in files]
    head, gate, why = [], None, None
    try:
        gate = load_gate(project, read or default_branch_reader(project))
    except ScopeError as e:
        why = str(e)
    if gate is not None:
        head.append(f"gate: {gate.repo + '/' if gate.repo else ''}{gate.workflow} "
                    f"fails_closed={'true' if gate.fails_closed else 'false'}")
        # A pull_request workflow runs from the PR's head, so a change to the gate's own workflow can weaken it.
        gate_files = {GATE_FILE, gate.globs_file} | ({os.path.normpath(gate.workflow)} if gate.repo is None else set())
        if gate_files & set(rels):
            why = "the change edits the gate, its declaration or its scope file"
        elif pr is None:    # a pre-PR review: whatever the gate will do, it has reviewed nothing yet
            why = "no PR yet: the gate has not reviewed this change (rerun with --pr N once the PR exists)"
        elif not gate.fails_closed:
            why = _review_ran(gate, project, pr, runner or _gh)
    elif why is None:
        head.append("gate: none")
    if why:
        head.append(f"scope: not evaluated — {why}")
        inn, out = [], rels
    elif gate is None:
        inn, out = [], rels
    else:
        inn, out = _split(project, gate, files)
    order = {f: i for i, f in enumerate(rels)}
    body = sorted([(order.get(f, 0), f"in: {f}") for f in inn] + [(order.get(f, 0), f"out: {f}") for f in out])
    return head + [line for _, line in body]

AGENTIC_ACTION = "anthropics/claude-code-action"


def _agentic_workflow(repo):
    """The first workflow that runs an agentic review on pull requests, or None."""
    for f in sorted((repo / ".github" / "workflows").glob("*.y*ml")):
        try:
            text = f.read_text(errors="ignore")
        except OSError:
            continue
        if AGENTIC_ACTION in text and "pull_request" in text:
            return f.relative_to(repo)
    return None


def doctor_check(check, repos=None):
    """One warn line per project whose declaration is bad or missing next to an agentic PR workflow, one ok line
    when every declaration in the catalog's repositories is fine; never raises."""
    from .doctor import OK, WARN
    try:
        if repos is None:
            from . import agentcatalog
            cat = agentcatalog.load()
            repos = sorted({r for a in (cat.agents.values() if cat else ()) for r in a.git_repos})
        declared = problems = 0
        for repo in (Path(r) for r in repos):
            if not repo.is_dir():
                continue
            try:
                gate = load_gate(repo)
            except ScopeError as e:
                problems += 1
                check(WARN, f"review gate {repo}: {e}", "fix the declaration (docs/reference/review-and-judge.md: Review scope)", id="review_gates")
                continue
            if gate is None:
                wf = _agentic_workflow(repo)
                if wf:
                    problems += 1
                    check(WARN, f"review gate {repo}: {wf} runs an agentic PR review but {GATE_FILE} is missing, "
                                "so local review repeats it", "add the declaration (docs/reference/review-and-judge.md: Review scope)",
                          id="review_gates")
                continue
            if gate.repo is None and not (repo / gate.workflow).is_file():
                problems += 1
                check(WARN, f"review gate {repo}: workflow {gate.workflow} does not exist",
                      "fix workflow in the declaration", id="review_gates")
                continue
            declared += 1
        if declared and not problems:
            check(OK, f"review gates: {declared} declared", id="review_gates")
    except Exception as e:  # doctor never fails on this check
        check(WARN, f"review gates: not checked ({e})", id="review_gates")
