# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The verdict ledger behind `text_from = "accepted"`: `hk rules record` writes a reviewer's verdict on a PR's sha,
`hk rules verdict` (the acceptance command) says whether that sha is accepted.

Every process of the user can write a local file, so this is not proof; it only makes a forged acceptance a
deliberate forgery and never serves guards (those come from merged code). The rules:
- the reviewer is the herdr agent whose process (the pane's foreground process group, as the herdr server reports
  it) is an ancestor of the caller, never an argument, and it must be one of the repository's `reviewers`;
- an author of the PR (any `Agent-Session` trailer in its body or commits) cannot record; a PR without one cannot
  be accepted;
- a veto is sticky: it is lifted only by a later no-veto on a sha that descends from the vetoed one."""
import fcntl
import json
import os
import pwd
import re
import subprocess
import time

from .. import config

HEX40 = re.compile(r"[0-9a-f]{40}")
OWNER_REPO = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]*/[A-Za-z0-9._-]+")
TRAILER = re.compile(r"^Agent-Session:\s*(\S+)\s*$", re.M)
VERDICTS = ("no-veto", "veto")


def ledger_path():
    return config.state_dir() / "rules" / "verdicts.jsonl"


def _session(value):
    """The session id of an Agent-Session value (`<profile>/<id>` or `<id>`)."""
    return value.rsplit("/", 1)[-1]


def record(repo, pr, sha, verdict, by, authors, now=None):
    """Append one verdict. `by` is `<agent name>:<session id>`; `authors` the session ids of the PR's authors."""
    if not OWNER_REPO.fullmatch(repo or ""):
        raise ValueError(f"repository {repo!r}: use owner/name")
    if not HEX40.fullmatch(sha or ""):
        raise ValueError(f"sha {sha!r}: use the full 40 hex characters")
    if verdict not in VERDICTS:
        raise ValueError(f"verdict {verdict!r}: use no-veto or veto")
    if not authors:
        raise ValueError(f"PR #{pr} names no author (no Agent-Session trailer in its body or commits)")
    if _session(by.split(":", 1)[-1]) in {_session(a) for a in authors}:
        raise ValueError(f"{by} is an author of PR #{pr}: an author cannot record a verdict on it")
    line = {"t": time.time() if now is None else now, "repo": repo, "pr": int(pr), "sha": sha, "verdict": verdict,
            "by": by}
    p = ledger_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "ab") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        f.write((json.dumps(line) + "\n").encode())


def _lines(repo, pr):
    try:
        text = ledger_path().read_text()
    except OSError:
        return []
    out = []
    for raw in text.splitlines():
        try:
            e = json.loads(raw)
        except ValueError:
            continue
        if isinstance(e, dict) and e.get("repo") == repo and e.get("pr") == pr:
            out.append(e)
    return out


def no_veto(repo, pr, sha, newer_than, reviewers=None):
    """True when a reviewer's no-veto exists on exactly `sha` and, for every veto on the PR, `sha` descends from the
    vetoed sha and its no-veto came after the veto (`newer_than(a, b)`: a descends from b and is not b): a vetoed
    sha and its ancestors never come back. With `reviewers`, only their no-vetoes count; every veto counts."""
    lines = _lines(repo, pr)

    def ok(e):
        return e["verdict"] == "no-veto" and e["sha"] == sha and (
            reviewers is None or str(e.get("by", "")).split(":", 1)[0] in reviewers)
    if not any(ok(e) for e in lines):
        return False
    for i, v in enumerate(lines):
        if v["verdict"] != "veto":
            continue
        if not newer_than(sha, v["sha"]) or not any(ok(e) for e in lines[i + 1:]):
            return False
    return True


# The tools the identity rests on never come from the caller's PATH or HERDR_BIN_PATH: ps and git only from the
# system's directories; herdr and gh from the user's install directories, which an agent can write to, so a second
# copy there is refused instead of picked.
SYSTEM_DIRS = ("/usr/bin", "/bin")
USER_DIRS = ("~/.local/bin", "/opt/homebrew/bin", "/usr/local/bin")
SYSTEM_TOOLS = ("ps", "git")


def _home():
    return pwd.getpwuid(os.getuid()).pw_dir      # never $HOME: the caller sets it


def _candidates(name):
    dirs = SYSTEM_DIRS if name in SYSTEM_TOOLS else USER_DIRS
    out = []
    for d in dirs:
        p = os.path.join(_home() + d[1:] if d.startswith("~") else d, name)
        if os.path.isfile(p) and os.access(p, os.X_OK) and os.path.realpath(p) not in map(os.path.realpath, out):
            out.append(p)
    return out


def tool(name):
    found = _candidates(name)
    return found[0] if found else None


def _tool(name):
    found = _candidates(name)
    if not found:
        raise ValueError(f"{name} not found")
    if len(found) > 1 and name not in SYSTEM_TOOLS:
        raise ValueError(f"more than one {name} ({', '.join(found)}): remove the copy that is not yours")
    return found[0]


def clean_env(session=None):
    """The environment of an identity call, from an allowlist: HOME from the password database (HOME and
    XDG_CONFIG_HOME move herdr's sockets, DEVELOPER_DIR the git shim, GH_* and XDG_* gh's host and login), the system
    PATH, the locale, and an explicit herdr session."""
    env = {"HOME": _home(), "PATH": "/usr/bin:/bin"}
    env.update({k: os.environ[k] for k in ("LANG", "LC_ALL", "LC_CTYPE", "USER", "LOGNAME") if k in os.environ})
    if session:
        env["HERDR_SESSION"] = session
    return env


def git_newer_than(path):
    def newer_than(a, b):
        if a == b:
            return False
        r = subprocess.run([_tool("git"), "-C", str(path), "merge-base", "--is-ancestor", b, a],
                           capture_output=True, timeout=10, env=clean_env())
        return r.returncode == 0
    return newer_than


def authors_of(pr):
    """Session ids of every Agent-Session trailer in a PR's body and commit messages (`gh pr view --json
    body,commits`)."""
    texts = [pr.get("body") or ""] + [c.get("messageBody") or "" for c in pr.get("commits") or []]
    return frozenset(_session(m) for t in texts for m in TRAILER.findall(t))


# The caller's identity.

def process_ancestors(pid=None):
    """[(pid, command name)] from the parent of `pid` (default: this process) up to pid 1."""
    out, pid = [], os.getpid() if pid is None else pid
    while pid > 1:
        r = subprocess.run([_tool("ps"), "-o", "ppid=,comm=", "-p", str(pid)], capture_output=True, text=True,
                           timeout=5, env=clean_env())
        parts = r.stdout.split(None, 1)
        if r.returncode != 0 or len(parts) < 2:
            break
        pid = int(parts[0])
        if pid < 1:
            break
        r = subprocess.run([_tool("ps"), "-o", "comm=", "-p", str(pid)], capture_output=True, text=True, timeout=5,
                           env=clean_env())
        out.append((pid, os.path.basename(r.stdout.strip())))
    return out


def herdr_agents():
    """Every agent of every running herdr session, each with its "session"."""
    herdr = _tool("herdr")
    r = subprocess.run([herdr, "session", "list", "--json"], capture_output=True, text=True, timeout=10,
                       env=clean_env())
    if r.returncode != 0:
        raise ValueError("herdr session list failed")
    out = []
    for s in json.loads(r.stdout).get("sessions", []):
        if not s.get("running"):
            continue
        r = subprocess.run([herdr, "agent", "list"], capture_output=True, text=True, timeout=10,
                           env=clean_env(s["name"]))
        if r.returncode == 0:
            out += [{**a, "session": s["name"]} for a in json.loads(r.stdout).get("result", {}).get("agents", [])]
    return out


def pane_pgid(pane_id, session=None):
    """The foreground process group of a herdr pane (its agent's process), as the herdr server reports it."""
    r = subprocess.run([_tool("herdr"), "pane", "process-info", "--pane", pane_id], capture_output=True, text=True,
                       timeout=10, env=clean_env(session))
    if r.returncode != 0:
        return None
    return json.loads(r.stdout).get("result", {}).get("process_info", {}).get("foreground_process_group_id")


def caller_identity(reviewers, ancestors=process_ancestors, agents=herdr_agents, pane_pgid=pane_pgid):
    """`<agent name>:<session id>` of the reviewer whose agent process is an ancestor of the caller; ValueError
    otherwise. The herdr server names each pane's foreground process; a caller cannot make itself a descendant of
    another pane's agent."""
    pids = {pid for pid, _comm in ancestors()}
    for a in agents():
        if a.get("name") not in reviewers:
            continue
        session = (a.get("agent_session") or {}).get("value")
        if session and pane_pgid(a.get("pane_id"), a.get("session")) in pids:
            return f"{a['name']}:{session}"
    raise ValueError("not run from the session of a reviewer of this repository "
                     f"({', '.join(reviewers) or 'none configured'}): a verdict is recorded by the reviewer itself")


# CLI.

def owner_repo(path):
    r = subprocess.run([_tool("git"), "-C", str(path), "remote", "get-url", "origin"], capture_output=True,
                       text=True, timeout=10, env=clean_env())
    m = re.search(r"github\.com[:/]([^/]+/[^/]+?)(?:\.git)?/?$", r.stdout.strip())
    if r.returncode != 0 or not m:
        raise ValueError(f"{path}: origin is not a GitHub repository")
    return m.group(1)


def _repo(cfg, path):
    from .config import repo_for
    repo = repo_for(cfg, path)
    if repo is None:
        raise ValueError(f"{path} is not a [[rules.repo]] in config.toml")
    return repo


def _gh_pr(name, pr):
    r = subprocess.run([_tool("gh"), "pr", "view", str(pr), "-R", name, "--json", "body,commits"], capture_output=True,
                       text=True, timeout=30, env=clean_env())
    if r.returncode != 0:
        raise ValueError(f"gh pr view {pr} -R {name} failed: {r.stderr.strip()[:200]}")
    return json.loads(r.stdout)


def cmd_record(cfg, path, pr, sha, verdict):
    repo = _repo(cfg, path)
    by = caller_identity(repo.reviewers)
    name = owner_repo(repo.path)
    record(name, int(pr), sha, verdict, by, authors_of(_gh_pr(name, pr)))
    return f"recorded {verdict} on {name}#{pr} at {sha[:7]} by {by.split(':')[0]}"


def cmd_verdict(cfg, path, pr, sha):
    """Exit status of the acceptance command: 0 accepted, 1 not."""
    if not HEX40.fullmatch(sha or ""):
        return 1
    try:
        repo = _repo(cfg, path)
        name = owner_repo(repo.path)
    except ValueError:
        return 1
    return 0 if no_veto(name, int(pr), sha, git_newer_than(repo.path), reviewers=repo.reviewers) else 1
