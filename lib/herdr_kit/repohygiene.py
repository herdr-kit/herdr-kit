# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Repository hygiene: a standing watch over stale PRs and branches.

Pull requests and branches pile up unnoticed, and a cron inside an agent session dies with the session. This runs in
the compact daemon, is configured by `[repo_hygiene]` in config.toml and, every `every_minutes`, walks the
non-archived repositories of the configured organisations. It reports (never closes, deletes or merges) six things to
the agent that owns the repository, with a copy to `notify`:

- `stale-pr`: an open PR older than `pr_open_hours`; `stale-draft`: the same for a draft, counted apart;
- `bot-duplicates`: at least `bot_duplicates` open PRs of one bot whose titles share a prefix;
- `red-check`: a required check that has been red for more than `red_check_hours`;
- `dead-branch`: a branch whose PR closed at least a day ago and that has no open PR;
- `no-delete-on-merge`: a repository without automatic branch deletion.

The rules are pure functions over the facts of one repository (`Repo`); the collector reads the facts with `gh`
(read-only subcommands, an injectable runner); `tick` batches the alarms per owner and dedups them. State:
repo-hygiene.json next to the compact log."""
import fnmatch
import json
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from . import config as config_mod, idlewatch

DAY_H = 24.0
DEAD_BRANCH_HOURS = 24.0
MAX_NAMES = 10          # names listed in one alarm line, then "+N more"
GH_TIMEOUT = 30         # seconds per gh call
CLOSED_LIMIT = 200      # closed and merged PRs read per repository
CHECK_BATCH = 20        # open PRs whose checks are asked in one GraphQL request
REF_PAGES = 30          # pages of 100 branches read per repository
RED_CONCLUSIONS = {"FAILURE", "TIMED_OUT", "STARTUP_FAILURE"}
RED_STATES = {"FAILURE", "ERROR"}

HINTS = {
    "stale-pr": "Review, merge or close it.",
    "stale-draft": "Finish it, or close it.",
    "bot-duplicates": "Fix the bot at its source, merge the newest and close the older ones.",
    "red-check": "Fix the check or close the PR.",
    "dead-branch": "Delete the branch.",
    "no-delete-on-merge": "Turn on automatic branch deletion in the repository settings.",
}


@dataclass
class Pr:
    number: int
    title: str
    author: str
    is_bot: bool
    created_at: float
    is_draft: bool
    head: str
    red_since: float | None = None
    red_unverified: bool = False


@dataclass
class Closed:
    head: str
    closed_at: float


@dataclass
class Branch:
    name: str
    protected: bool
    committed_at: float


@dataclass
class Repo:
    full: str
    default_branch: str
    delete_on_merge: bool
    open_prs: list = field(default_factory=list)
    closed: list = field(default_factory=list)
    branches: list = field(default_factory=list)


@dataclass
class Item:
    kind: str
    repo: str
    text: str
    age_h: float


_HEX = re.compile(r"\b(?=[0-9a-f]*\d)[0-9a-f]{7,40}\b")
_VERSION = re.compile(r"\bv?\d+(?:\.\d+)+\S*")
_EMPTY_PARENS = re.compile(r"\(\s*\)")


def title_prefix(title):
    """The title without commit hashes (hex tokens of 7+ characters) and version numbers, whitespace collapsed,
    lower-cased: two titles of the same bot job share it."""
    text = _VERSION.sub("", _HEX.sub("", title))
    return " ".join(_EMPTY_PARENS.sub("", text).split()).lower()


def _hours(now, then):
    return (now - then) / 3600.0


def _listed(names):
    shown = names[:MAX_NAMES]
    more = len(names) - len(shown)
    return ", ".join(shown) + (f" +{more} more" if more > 0 else "")


def _pr_line(repo, kind, what, prs, now, tags=None):
    prs = sorted(prs, key=lambda p: p.number)
    tags = tags or {}
    age = max(_hours(now, p.created_at) for p in prs)
    names = [f"#{p.number}{tags.get(p.number, '')}" for p in prs]
    return Item(kind, repo.full, f"{repo.full}: {len(prs)} {what}, oldest {age:.0f} h: {_listed(names)}. {HINTS[kind]}", age)


def evaluate(repo, now, cfg):
    """The alarms of one repository as Items, at most one per kind (`bot-duplicates` names every group in its line)."""
    items = []
    old = [p for p in repo.open_prs if _hours(now, p.created_at) > cfg["pr_open_hours"]]
    pr_old = [p for p in old if not p.is_draft]
    draft_old = [p for p in old if p.is_draft]
    if pr_old:
        items.append(_pr_line(repo, "stale-pr", f"open PR(s) older than {cfg['pr_open_hours']} h", pr_old, now))
    if draft_old:
        items.append(_pr_line(repo, "stale-draft", f"draft PR(s) older than {cfg['pr_open_hours']} h", draft_old, now,
                              {p.number: " (draft)" for p in draft_old}))
    groups = {}
    for p in repo.open_prs:
        if p.is_bot:
            groups.setdefault((p.author, title_prefix(p.title)), []).append(p)
    dup = [sorted(g, key=lambda p: p.number) for _, g in sorted(groups.items()) if len(g) >= cfg["bot_duplicates"]]
    if dup:
        flat = [p for g in dup for p in g]
        age = max(_hours(now, p.created_at) for p in flat)
        parts = [f"{g[0].author}: {', '.join(f'#{p.number}' for p in g)} ({g[0].title!r})" for g in dup]
        items.append(Item("bot-duplicates", repo.full, f"{repo.full}: {len(flat)} duplicate bot PR(s), oldest {age:.0f} h: "
                          f"{_listed(parts)}. {HINTS['bot-duplicates']}", age))
    red = [p for p in repo.open_prs if p.red_since is not None and _hours(now, p.red_since) > cfg["red_check_hours"]]
    if red:
        red.sort(key=lambda p: p.number)
        age = max(_hours(now, p.red_since) for p in red)
        names = [f"#{p.number}" + (" (required unknown)" if p.red_unverified else "") for p in red]
        items.append(Item("red-check", repo.full, f"{repo.full}: {len(red)} PR(s) with a check red for more than "
                          f"{cfg['red_check_hours']} h, longest {age:.0f} h: {_listed(names)}. {HINTS['red-check']}", age))
    dead = _dead_branches(repo, now)
    if dead:
        age = max(a for _, a in dead)
        items.append(Item("dead-branch", repo.full, f"{repo.full}: {len(dead)} branch(es) of closed PRs, oldest {age:.0f} h "
                          f"since closing: {_listed([n for n, _ in dead])}. {HINTS['dead-branch']}", age))
    if not repo.delete_on_merge:
        items.append(Item("no-delete-on-merge", repo.full,
                          f"{repo.full}: branches are not deleted when a PR merges. {HINTS['no-delete-on-merge']}", 0.0))
    return items


def _dead_branches(repo, now):
    """[(name, hours since the last PR on it closed)] sorted by name."""
    closed = {}
    for c in repo.closed:
        closed[c.head] = max(closed.get(c.head, c.closed_at), c.closed_at)
    opened = {p.head for p in repo.open_prs}
    out = []
    for b in repo.branches:
        if b.name == repo.default_branch or b.protected or b.name in opened or b.name not in closed:
            continue
        age = _hours(now, closed[b.name])
        if age >= DEAD_BRANCH_HOURS:
            out.append((b.name, age))
    return sorted(out)


def orphan_branches(repo, now, days=30):
    """Branches that are not the default, not protected, have no open PR and no closed PR on them, and whose last
    commit is older than `days`."""
    seen = {p.head for p in repo.open_prs} | {c.head for c in repo.closed}
    return sorted(b.name for b in repo.branches
                  if b.name != repo.default_branch and not b.protected and b.name not in seen
                  and _hours(now, b.committed_at) > days * DAY_H)


# --- the collector: gh, read-only -------------------------------------------------------------------------------------

GhRunner = Callable[[list], Any]


class GhError(Exception):
    """gh could not answer (not installed, non-zero exit, timeout, unreadable output)."""


def _json_values(text):
    """The JSON values of `text`; a paginated `gh api` prints one array per page, back to back."""
    dec, i, out = json.JSONDecoder(), 0, []
    text = text.strip()
    while i < len(text):
        value, i = dec.raw_decode(text, i)
        out.append(value)
        while i < len(text) and text[i].isspace():
            i += 1
    return out


def default_runner():
    """A runner that calls the real gh (fixed path, timeout) and returns the parsed JSON."""
    gh = shutil.which("gh") or next((p for p in idlewatch.GH_FALLBACKS if shutil.which(p)), None)

    def run(args):
        if not gh:
            raise GhError("gh is not installed")
        try:
            r = subprocess.run([gh, *args], capture_output=True, text=True, timeout=GH_TIMEOUT, check=False)
        except (OSError, subprocess.SubprocessError) as err:
            raise GhError(f"gh {args[0]}: {type(err).__name__}") from err
        if r.returncode:
            raise GhError(f"gh {' '.join(args[:2])}: exit {r.returncode}: {(r.stderr or '').strip()[:200]}")
        try:
            values = _json_values(r.stdout)
        except ValueError as err:
            raise GhError(f"gh {' '.join(args[:2])}: unreadable output") from err
        if len(values) == 1:
            return values[0]
        if values and all(isinstance(v, list) for v in values):
            return [x for v in values for x in v]
        raise GhError(f"gh {' '.join(args[:2])}: unexpected output")
    return run


def list_repos(run, org, skip):
    """The non-archived repositories of `org` that no `skip` pattern ("org/repo" fnmatch) names."""
    rows = run(["repo", "list", org, "--no-archived", "--limit", "1000", "--json",
                "name,isArchived,deleteBranchOnMerge,defaultBranchRef"])
    if not isinstance(rows, list):
        raise GhError("gh repo list: unexpected output")
    return [r for r in rows if isinstance(r, dict) and r.get("name") and not r.get("isArchived")
            and not any(fnmatch.fnmatchcase(f"{org}/{r['name']}", pat) for pat in skip)]


def parse_ts(text):
    """Epoch seconds of a GitHub timestamp (`2026-12-06T12:00:00Z`)."""
    when = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    return (when if when.tzinfo else when.replace(tzinfo=timezone.utc)).timestamp()


def _graphql(run, query, **variables):
    args = ["api", "graphql", "-f", f"query={query}"]
    for k, v in variables.items():
        if v is not None:
            args += ["-f", f"{k}={v}"]
    answer = run(args)
    data = answer.get("data") if isinstance(answer, dict) else None
    if not isinstance(data, dict) or not isinstance(data.get("repository"), dict):
        raise GhError("gh api graphql: no data")
    return data["repository"]


REFS_QUERY = ("query($owner:String!,$name:String!,$after:String){repository(owner:$owner,name:$name){"
              "refs(refPrefix:\"refs/heads/\",first:100,after:$after){pageInfo{hasNextPage endCursor} "
              "nodes{name target{... on Commit{committedDate}}}}}}")


def _commit_dates(run, owner, name):
    """{branch: last commit time}, every page of the repository's branches."""
    out, after = {}, None
    for _ in range(REF_PAGES):
        refs = _graphql(run, REFS_QUERY, owner=owner, name=name, after=after).get("refs") or {}
        for node in refs.get("nodes") or []:
            date = (node.get("target") or {}).get("committedDate")
            if node.get("name") and date:
                out[node["name"]] = parse_ts(date)
        page = refs.get("pageInfo") or {}
        after = page.get("endCursor")
        if not page.get("hasNextPage") or not after:
            break
    return out


def _checks_query(numbers):
    one = ("number commits(last:1){nodes{commit{statusCheckRollup{contexts(first:100){nodes{__typename "
           "... on CheckRun{name conclusion completedAt isRequired(pullRequestNumber:N)} "
           "... on StatusContext{context state createdAt isRequired(pullRequestNumber:N)}}}}}}}")
    body = " ".join(f"p{n}: pullRequest(number:{n}){{{one.replace('N', str(n))}}}" for n in numbers)
    return f"query($owner:String!,$name:String!){{repository(owner:$owner,name:$name){{{body}}}}}"


def _red(nodes):
    """(red_since, unverified) from the check contexts of a head commit: the oldest failing required check."""
    times, unverified = [], False
    for node in nodes or []:
        if not isinstance(node, dict):
            continue
        if node.get("__typename") == "StatusContext":
            failing, when = node.get("state") in RED_STATES, node.get("createdAt")
        else:
            failing, when = node.get("conclusion") in RED_CONCLUSIONS, node.get("completedAt")
        if not failing or not when:
            continue
        required = node.get("isRequired")
        if required is False:
            continue
        unverified = unverified or required is None
        times.append(parse_ts(when))
    return (min(times) if times else None), unverified


def _red_by_pr(run, owner, name, numbers):
    out = {}
    for i in range(0, len(numbers), CHECK_BATCH):
        chunk = numbers[i:i + CHECK_BATCH]
        repo = _graphql(run, _checks_query(chunk), owner=owner, name=name)
        for n in chunk:
            commits = ((repo.get(f"p{n}") or {}).get("commits") or {}).get("nodes") or []
            rollup = ((commits[-1].get("commit") or {}).get("statusCheckRollup") or {}) if commits else {}
            out[n] = _red(((rollup.get("contexts") or {}).get("nodes")))
    return out


def collect(run, full, default_branch, delete_on_merge, now):
    """The facts of one repository. Raises GhError when any call fails, so the caller counts the repository as failed."""
    owner, _, name = full.partition("/")
    try:
        opened = run(["pr", "list", "--repo", full, "--state", "open", "--limit", "200", "--json",
                      "number,title,author,createdAt,headRefName,isDraft"])
        closed = []
        for state in ("closed", "merged"):
            closed += run(["pr", "list", "--repo", full, "--state", state, "--limit", str(CLOSED_LIMIT), "--json",
                           "headRefName,closedAt"])
        branches = run(["api", f"repos/{full}/branches?per_page=100", "--paginate"])
        dates = _commit_dates(run, owner, name)
        red = _red_by_pr(run, owner, name, sorted(p["number"] for p in opened))
        prs = []
        for p in opened:
            since, unverified = red[p["number"]]
            author = p.get("author") or {}
            prs.append(Pr(number=p["number"], title=str(p.get("title") or ""), author=str(author.get("login") or ""),
                          is_bot=bool(author.get("is_bot")), created_at=parse_ts(p["createdAt"]),
                          is_draft=bool(p.get("isDraft")), head=str(p.get("headRefName") or ""), red_since=since,
                          red_unverified=unverified))
        return Repo(full=full, default_branch=default_branch, delete_on_merge=bool(delete_on_merge), open_prs=prs,
                    closed=[Closed(str(c["headRefName"]), parse_ts(c["closedAt"])) for c in closed if c.get("closedAt")],
                    branches=[Branch(b["name"], bool(b.get("protected")), dates.get(b["name"], now)) for b in branches])
    except (KeyError, TypeError, ValueError, AttributeError) as err:
        raise GhError(f"{full}: unexpected gh answer ({type(err).__name__}: {err})") from err


# --- owners ---------------------------------------------------------------------------------------------------------

GIT_TIMEOUT = 10
_REMOTE = re.compile(r"^(?:git@github\.com:|(?:https?|ssh|git)://(?:[^@/]+@)?github\.com[:/])([^/\s]+/[^/\s]+?)(?:\.git)?/?$")


def git_origin(path):
    """The `origin` URL of the repository in `path`, or None."""
    try:
        r = subprocess.run(["git", "-C", path, "remote", "get-url", "origin"], capture_output=True, text=True,
                           timeout=GIT_TIMEOUT, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return r.stdout.strip() or None if r.returncode == 0 else None


def project_origins(cfg, remote=None):
    """{"org/repo": agent}: the first agent of the first project whose folder's origin is that GitHub repository."""
    remote = remote or git_origin
    out = {}
    for proj in cfg.projects:
        if not proj.agents:
            continue
        url = remote(proj.path)
        m = _REMOTE.match(url.strip()) if url else None
        if m:
            out.setdefault(m.group(1), config_mod.agent_name(proj.agents[0]))
    return out


def owner_of(cfg, full, origins):
    """The agent that is told about `full` ("org/repo"): the first `[[repo_hygiene.owner]]` match, else the project
    whose origin is that repository, else None."""
    for o in cfg.repo_hygiene["owners"]:
        if fnmatch.fnmatchcase(full, o["repo"]):
            return o["agent"]
    return origins.get(full)
