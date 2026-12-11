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

A repository without a running owner (none configured, or the owner is not running) wakes nobody: its alarms go to
`notify` as one digest without a wake per `dedup_hours`, a list to archive or to give an owner, and `no-delete-on-merge`
is left out until the owner runs.

The rules are pure functions over the facts of one repository (`Repo`); the collector reads the facts with `gh`
(read-only subcommands, an injectable runner); `tick` batches the alarms per owner and dedups them. State:
repo-hygiene.json next to the compact log."""
import fcntl
import fnmatch
import json
import re
import shutil
import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable

from . import config as config_mod, idlewatch, inbox, pools as pools_mod
from .compact import iso, log, root, write_atomic

DAY_H = 24.0
DEAD_BRANCH_HOURS = 24.0
MAX_MESSAGE_LINES = 60  # alarm lines in one message to one owner, then "+N more line(s)"
MAX_NAMES = 10          # names listed in one alarm line, then "+N more"
SENDER = "herdr-kit repo hygiene"
GH_TIMEOUT = 30         # seconds per gh call
OPEN_LIMIT = 200        # open PRs read per repository
CLOSED_LIMIT = 200      # closed and merged PRs read per repository
REPO_LIMIT = 1000       # repositories read per organisation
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
    "no-delete-on-merge": "Turn on automatic branch deletion in the repository settings; it is the owner's own setting, "
                          "so no one needs to be asked first.",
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


_MUTATION = re.compile(r"\bmutation\b", re.IGNORECASE)
_NAME = r"[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9_])?"                         # an organisation or a user
_REPO_NAME = r"(?!\.{1,2}(?:/|$| ))[A-Za-z0-9._][A-Za-z0-9._-]*"         # a repository: `.github`, `foo-`, `a.b`; not `.` or `..`
_REPO_LIST = re.compile(rf"repo list {_NAME} --no-archived --limit \d+ --json [A-Za-z,]+")
_PR_LIST = re.compile(rf"pr list --repo {_NAME}/{_REPO_NAME} --state (?:open|closed|merged) --limit \d+ --json [A-Za-z,]+")
_BRANCHES = re.compile(rf"api repos/{_NAME}/{_REPO_NAME}/branches\?per_page=100 --paginate")
_GRAPHQL_VARIABLES = ("owner", "name", "after")      # the order in which `_graphql` passes them


def check_read_only(args):
    """Raises GhError unless `args` is exactly one of the calls this module builds, all of them reads: `repo list`, `pr
    list --state open|closed|merged`, the branches of a repository, and a GraphQL query (no mutation) with its `owner`,
    `name` and `after` variables. Anything else (another subcommand or flag, a method, a header, a host, a file) is refused
    before gh starts: a list of what is allowed, not of what is forbidden."""
    args = [str(a) for a in args]
    refused = GhError(f"gh {' '.join(args[:2])}: not read-only")
    if any(not a for a in args):
        raise refused
    line = " ".join(args)
    if _REPO_LIST.fullmatch(line) or _PR_LIST.fullmatch(line) or _BRANCHES.fullmatch(line):
        return
    if args[:3] != ["api", "graphql", "-f"] or len(args) < 4 or len(args) % 2 or not args[3].startswith("query="):
        raise refused
    if _MUTATION.search(args[3]) or args[3] == "query=" or args[3].startswith("query=@"):
        raise refused
    pairs = [(args[i], args[i + 1]) for i in range(4, len(args), 2)]
    names = [v.partition("=")[0] for _, v in pairs]
    if any(flag != "-f" for flag, _ in pairs) or names != [n for n in _GRAPHQL_VARIABLES if n in names] \
            or any(not re.fullmatch(r"[a-z]+=[^@\s][^\n]*|[a-z]+=", v) for _, v in pairs):
        raise refused


def default_runner(check=None):
    """A runner that calls the real gh (fixed path, timeout) and returns the parsed JSON. `check` is the allowlist
    every call must pass before gh starts (raises GhError): this module's `check_read_only` unless another is given."""
    gh = shutil.which("gh") or next((p for p in idlewatch.GH_FALLBACKS if shutil.which(p)), None)
    check = check or check_read_only

    def run(args):
        check(args)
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
    rows = run(["repo", "list", org, "--no-archived", "--limit", str(REPO_LIMIT), "--json",
                "name,isArchived,deleteBranchOnMerge,defaultBranchRef"])
    if not isinstance(rows, list):
        raise GhError("gh repo list: unexpected output")
    _truncated(len(rows), REPO_LIMIT, org, "repos", time.time())
    return [r for r in rows if isinstance(r, dict) and r.get("name") and not r.get("isArchived")
            and not any(fnmatch.fnmatchcase(f"{org}/{r['name']}", pat) for pat in skip)]


def _truncated(count, limit, repo, what, now):
    """One `repo_hygiene_truncated` log line when a list call returned exactly its limit: there may be more than was read."""
    if count == limit:
        log({"at": iso(now), "action": "repo_hygiene_truncated", "repo": repo, "what": what, "limit": limit})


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
    def one(n):      # an f-string, not a replace of a letter: `pullRequestNumber` has an N of its own
        return ("number commits(last:1){nodes{commit{statusCheckRollup{contexts(first:100){pageInfo{hasNextPage} nodes{__typename "
                f"... on CheckRun{{name conclusion completedAt isRequired(pullRequestNumber:{n})}} "
                f"... on StatusContext{{context state createdAt isRequired(pullRequestNumber:{n})}}}}}}}}}}}}}}")
    body = " ".join(f"p{n}: pullRequest(number:{n}){{{one(n)}}}" for n in numbers)
    return f"query($owner:String!,$name:String!){{repository(owner:$owner,name:$name){{{body}}}}}"


def _red(nodes, more=False):
    """(red_since, unverified) from the check contexts of a head commit: the oldest failing required check. `more`:
    the commit has more contexts than were read, so the answer is unverified."""
    times, unverified = [], bool(more)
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
            contexts = rollup.get("contexts") or {}
            out[n] = _red(contexts.get("nodes"), (contexts.get("pageInfo") or {}).get("hasNextPage") is True)
    return out


def collect(run, full, default_branch, delete_on_merge, now):
    """The facts of one repository. Raises GhError when any call fails, so the caller counts the repository as failed."""
    owner, _, name = full.partition("/")
    try:
        opened = run(["pr", "list", "--repo", full, "--state", "open", "--limit", str(OPEN_LIMIT), "--json",
                      "number,title,author,createdAt,headRefName,isDraft"])
        _truncated(len(opened), OPEN_LIMIT, full, "open prs", now)
        closed, most = [], 0
        for state in ("closed", "merged"):
            page = run(["pr", "list", "--repo", full, "--state", state, "--limit", str(CLOSED_LIMIT), "--json",
                        "headRefName,closedAt,isCrossRepository"])
            most = max(most, len(page))
            closed += page
        _truncated(most, CLOSED_LIMIT, full, "closed prs", now)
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
                    closed=[Closed(str(c["headRefName"]), parse_ts(c["closedAt"])) for c in closed
                            if c.get("closedAt") and not c.get("isCrossRepository")],      # a fork's PR is not on our branch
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


# --- the tick ---------------------------------------------------------------------------------------------------------

def state_path():
    return root() / "repo-hygiene.json"


def load_state(path):
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def mail(to, body, wake):
    inbox.send(to, body, sender=SENDER, wake=wake, system=True, lang=inbox.language())


def _walled(cfg, session, target, now, owner, what="repo hygiene notify", quiet=False):
    """True when a message to `target` (session, agent) would cross a pool wall from `session`: one `repo_hygiene_wall`
    line is logged (none when `quiet`, a dry run)."""
    why = pools_mod.crossing(cfg, session, target[0], what)
    if why and not quiet:
        log({"at": iso(now), "session": session, "agent": owner, "to": f"{target[0]}/{target[1]['name']}",
             "action": "repo_hygiene_wall", "reason": why})
    return bool(why)


def _read_repos(cfg, st, run, now, out):
    """([(repo, Repo)] of the repositories that could be read, set of org names that could not be listed, set of repos
    that could not be read). Fills the counters of `out`."""
    facts, bad_orgs, bad_repos = [], set(), set()
    for org in st["orgs"]:
        try:
            listed = list_repos(run, org, st["skip_repos"])
        except GhError as err:
            out["repos"] += 1
            out["failed"] += 1
            out["skipped"].append(org)
            bad_orgs.add(org)
            log({"at": iso(now), "action": "repo_hygiene_unreadable", "repo": org, "error": str(err)[:300]})
            continue
        for r in listed:
            full = f"{org}/{r['name']}"
            out["repos"] += 1
            try:
                facts.append(collect(run, full, (r.get("defaultBranchRef") or {}).get("name") or "main",
                                     r.get("deleteBranchOnMerge"), now))
            except Exception as err:     # noqa: BLE001 - one repository's problem never stops the others
                out["failed"] += 1
                out["skipped"].append(full)
                bad_repos.add(full)
                log({"at": iso(now), "action": "repo_hygiene_unreadable", "repo": full, "error": str(err)[:300]})
    return facts, bad_orgs, bad_repos


_worker = [None]


def tick_background(cfg, now=None):
    """The daemon's call: `tick` in a thread of its own, so a first pass over hundreds of repositories (minutes of `gh`
    calls) never holds the compact loop. At most one pass runs at a time; a failure is logged as `repo_hygiene_error`.
    True when a pass was started."""
    st = cfg.repo_hygiene
    running = _worker[0]
    if not st["enabled"] or not st["orgs"] or (running is not None and running.is_alive()):
        return False

    def go():
        try:
            tick(cfg, now)
        except Exception as e:     # noqa: BLE001 - the hygiene watch must never stop the daemon
            log({"at": iso(time.time()), "action": "repo_hygiene_error", "error": str(e)[:300]})

    _worker[0] = threading.Thread(target=go, name="repo-hygiene", daemon=True)
    _worker[0].start()
    return True


def tick(cfg, now=None, run=None, send=None, agents=None, path=None, dry_run=False, force=False, caller=None):
    """One pass over the repositories of `[repo_hygiene] orgs`. Returns {"repos", "failed", "sent": [{"to", "kinds",
    "items", "text", ...}], "skipped": [repositories or organisations gh could not read]}. It runs only when
    `every_minutes` have passed since the last run, and sends nothing while `enabled` is false. With `dry_run` it
    ignores both, sends nothing and writes no state: `sent` lists what would go out. `force` (a person's `hk
    repo-hygiene run`) ignores the interval only. A pass that sends or writes state holds an exclusive lock on
    `<state file>.lock`, so the daemon and a manual run never overlap: when it is held the result has `busy: True` and
    nothing was read, sent or written. A dry run takes no lock. `caller` is the session of the agent that made a manual
    run (`force`, not `dry_run`): every message, the copy to `notify` and the blind line included, is then checked against
    the pool wall from that session, and one that crosses is skipped (`walled` lists the targets) and not recorded, so the
    daemon's next pass delivers it. The daemon's own pass has no caller and checks only the copy to `notify`."""
    st = cfg.repo_hygiene
    out = {"repos": 0, "failed": 0, "sent": [], "skipped": [], "undelivered": [], "walled": []}
    if not st["orgs"] or not (st["enabled"] or dry_run):
        return out
    path = path or state_path()
    caller = caller if force and not dry_run else None
    if dry_run:
        return _tick(cfg, now, run, send, agents, path, dry_run, force, out, None)
    with open(path.with_name(path.name + ".lock"), "a+") as lock:      # closing the file releases the flock
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return {**out, "busy": True}
        return _tick(cfg, now, run, send, agents, path, dry_run, force, out, caller)


def _tick(cfg, now, run, send, agents, path, dry_run, force, out, caller):
    st = cfg.repo_hygiene
    now = time.time() if now is None else now
    state = load_state(path)
    last = state.get("last_run")
    if not (dry_run or force) and isinstance(last, (int, float)) and now - last < st["every_minutes"] * 60:
        return out
    run = run or default_runner()
    send = send or mail
    facts, bad_orgs, bad_repos = _read_repos(cfg, st, run, now, out)

    def unread(full):
        return full in bad_repos or full.split("/")[0] in bad_orgs

    current, orphans = {}, {k: v for k, v in (state.get("orphans") or {}).items() if unread(k)}
    for repo in facts:
        orphans[repo.full] = len(orphan_branches(repo, now))
        for item in evaluate(repo, now, st):
            current[f"{item.kind}|{item.repo}"] = item
    old = {k: v for k, v in (state.get("sent") or {}).items() if isinstance(v, (int, float))}
    new_sent = {k: v for k, v in old.items() if k in current or unread(k.split("|", 1)[-1])}
    blind = out["repos"] > 0 and out["failed"] * 2 > out["repos"]
    blind_at = state.get("blind") if blind else None
    blind_due = blind and not (isinstance(blind_at, (int, float)) and now - blind_at < st["dedup_hours"] * 3600)
    found = {}
    if current or blind_due:
        found = (agents or (lambda: idlewatch.running_agents(cfg)))()
    hq = found.get(st["notify"]) if st["notify"] else None
    origins = project_origins(cfg) if current else {}
    owners = {i.repo: owner_of(cfg, i.repo, origins) for i in current.values()}
    # A digest never marks an alarm as sent, so an owner that comes back gets it in the next pass; keys already sent stay,
    # so a pass that sees nobody running (a failed agent listing) does not wake every owner again.
    absent = {k for k, i in current.items() if not (owners[i.repo] and found.get(owners[i.repo]))}
    due = [i for k, i in sorted(current.items())
           if k not in absent and not (k in old and now - old[k] < st["dedup_hours"] * 3600)]
    if due:
        groups = {}
        for item in due:
            groups.setdefault(owners[item.repo], []).append(item)
        for owner in sorted(groups):
            _deliver(cfg, st, owner, groups[owner], found, hq, now, send, dry_run, out, new_sent, caller)
    digest_at = state.get("digest") if isinstance(state.get("digest"), (int, float)) else None
    unowned = {}
    for k in sorted(absent):
        if current[k].kind != "no-delete-on-merge":      # left out until the owner runs
            unowned.setdefault(owners[current[k].repo], []).append(current[k])
    if unowned:
        digest_at = _digest(cfg, st, unowned, hq, now, send, dry_run, out, digest_at, caller)
    if blind:
        if blind_due:
            text = (f"repo-hygiene: blind, {out['failed']} of {out['repos']} repos could not be read "
                    "(gh missing, no access or a timeout): nothing is being checked")
            if hq:
                to = f"{hq[0]}/{hq[1]['name']}"
                try:
                    if caller and _walled(cfg, caller, hq, now, None, "repo hygiene run"):
                        out["walled"].append(to)
                    else:
                        if not dry_run:
                            send(to, text, False)
                        out["sent"].append({"to": to, "kinds": ["blind"], "items": out["failed"], "text": text})
                        blind_at = now
                except Exception as err:     # noqa: BLE001 - tried again at the next tick
                    log({"at": iso(now), "action": "repo_hygiene_send_failed", "to": to, "error": str(err)[:300]})
    if dry_run:
        return out
    prev_ok = state.get("last_ok")
    last_run = state.get("last_run") if out["walled"] else now      # a walled message is the daemon's to send: no wait
    write_atomic(path, json.dumps({
        "last_run": last_run, "last_ok": now if not blind else prev_ok, "repos": out["repos"], "failed": out["failed"],
        "sent": new_sent, "orphans": orphans, **({"blind": blind_at} if blind and blind_at is not None else {}),
        **({"digest": digest_at} if digest_at is not None else {})}))
    return out


def _digest(cfg, st, groups, hq, now, send, dry_run, out, stamp, caller):
    """The alarms of repositories without a running owner, as one message without a wake to `notify` at most once per
    `dedup_hours` (a dry run shows it always). `groups` maps an owner (None = nobody) to its Items. Returns the new
    stamp, or `stamp` when nothing went out (not due, nobody to receive, walled or a failed send)."""
    if not dry_run and stamp is not None and now - stamp < st["dedup_hours"] * 3600:
        return stamp
    if hq is None:
        out["undelivered"].extend(sorted(groups, key=lambda o: (o is None, o or "")))
        return stamp
    rows = sorted(((i, o) for o, items in groups.items() for i in items), key=lambda r: (r[0].repo, r[0].kind))
    head = (f"repo-hygiene digest: {len({i.repo for i, _ in rows})} repositories without a running owner; "
            "archive each one or assign it an owner")
    shown = rows if dry_run or len(rows) <= MAX_MESSAGE_LINES else rows[:MAX_MESSAGE_LINES]
    lines = [f"- {i.text} " + (f"(owner not running: {o})" if o else "(no owner)") for i, o in shown]
    if len(shown) < len(rows):
        lines.append(f"- +{len(rows) - len(shown)} more line(s); run hk repo-hygiene run --dry-run for the full list")
    text = "\n".join([head, *lines])
    to = f"{hq[0]}/{hq[1]['name']}"
    try:
        if caller and _walled(cfg, caller, hq, now, None, "repo hygiene run"):
            out["walled"].append(to)          # the daemon's next pass sends it
            return stamp
        if not dry_run:
            send(to, text, False)
    except Exception as err:     # noqa: BLE001 - not stamped, so the next pass tries again
        log({"at": iso(now), "action": "repo_hygiene_send_failed", "to": to, "error": str(err)[:300]})
        return stamp
    out["sent"].append({"to": to, "owner": None, "kinds": ["digest"], "items": len(rows), "text": text, "digest": True})
    log({"at": iso(now), "action": "repo_hygiene_digest" if not dry_run else "repo_hygiene_dry_run", "to": to,
         "items": len(rows)})
    return now if not dry_run else stamp


def _deliver(cfg, st, owner, items, found, hq, now, send, dry_run, out, new_sent, caller=None):
    """One message with a wake for one running owner, and a copy without a wake to `notify` (owners that do not run go
    to the digest instead)."""
    here = found[owner]
    head = f"repo-hygiene: {len(items)} alarm line(s) for {owner}"
    shown = items if dry_run or len(items) <= MAX_MESSAGE_LINES else items[:MAX_MESSAGE_LINES]     # a dry run lists all
    lines = [f"- {i.text}" for i in shown]
    if len(shown) < len(items):
        lines.append(f"- +{len(items) - len(shown)} more line(s); run hk repo-hygiene run --dry-run for the full list")
    body = "\n".join([head, *lines])
    target = here
    to = f"{target[0]}/{target[1]['name']}"
    try:
        if caller and _walled(cfg, caller, target, now, owner, "repo hygiene run"):
            out["walled"].append(to)          # not recorded: the daemon's next pass delivers it
            return
        if caller and here and hq and hq != here and _walled(cfg, caller, hq, now, owner, "repo hygiene run"):
            out["walled"].append(f"{hq[0]}/{hq[1]['name']}")      # the copy waits with the message: sent apart, it would be lost
            return
        if not dry_run:
            send(to, f"[wake:ALARM] {body}", True)
    except Exception as err:     # noqa: BLE001 - not recorded, so the next tick sends it again
        log({"at": iso(now), "action": "repo_hygiene_send_failed", "to": to, "error": str(err)[:300]})
        return
    kinds = sorted({i.kind for i in items})
    out["sent"].append({"to": to, "owner": owner, "kinds": kinds, "items": len(items), "text": f"[wake:ALARM] {body}"})
    log({"at": iso(now), "action": "repo_hygiene_sent" if not dry_run else "repo_hygiene_dry_run", "to": to,
         "kinds": kinds, "items": len(items)})
    for i in shown:               # the cut lines are not recorded: they go out at the next pass
        new_sent[f"{i.kind}|{i.repo}"] = now
    if not (here and hq and hq != here):
        return
    copy_to = f"{hq[0]}/{hq[1]['name']}"
    try:
        walled = _walled(cfg, here[0], hq, now, owner, quiet=dry_run)      # the owner's own wall: the copy is dropped at every pass
    except Exception as err:     # noqa: BLE001 - the copy is skipped; the state is still written, so nothing is resent
        log({"at": iso(now), "action": "repo_hygiene_send_failed", "to": copy_to, "error": f"wall check: {err}"[:300]})
        return
    if not walled:
        if dry_run:
            out["sent"].append({"to": copy_to, "owner": owner, "kinds": kinds, "items": len(items), "text": body, "copy": True})
            return
        try:
            send(copy_to, body, False)
        except Exception:     # noqa: BLE001, S110 - the copy is a courtesy
            pass


# --- status and doctor ------------------------------------------------------------------------------------------------

def status(cfg, now=None, path=None):
    """What `hk repo-hygiene status` shows, from the state file."""
    now = time.time() if now is None else now
    state = load_state(path or state_path())
    sent = state.get("sent") if isinstance(state.get("sent"), dict) else {}
    orphans = state.get("orphans") if isinstance(state.get("orphans"), dict) else {}
    return {"enabled": cfg.repo_hygiene["enabled"], "every_minutes": cfg.repo_hygiene["every_minutes"],
            "orgs": cfg.repo_hygiene["orgs"], "last_run": state.get("last_run"), "last_ok": state.get("last_ok"),
            "repos": state.get("repos", 0), "failed": state.get("failed", 0),
            "alarms_24h": sum(1 for v in sent.values() if isinstance(v, (int, float)) and now - v < DAY_H * 3600),
            "orphans": dict(sorted(orphans.items())), "orphans_total": sum(v for v in orphans.values() if isinstance(v, int))}


def _ago(now, ts):
    if not isinstance(ts, (int, float)):
        return "never"
    minutes = int((now - ts) // 60)
    return f"{minutes} min ago" if minutes < 120 else f"{minutes // 60} h ago"


def render_status(doc, now=None):
    now = time.time() if now is None else now
    lines = [f"repo_hygiene: {'on' if doc['enabled'] else 'off'}, every {doc['every_minutes']} min, "
             f"orgs: {', '.join(doc['orgs']) or '(none)'}",
             f"last run: {_ago(now, doc['last_run'])}; last good run: {_ago(now, doc['last_ok'])}",
             f"repos seen: {doc['repos']}, failed: {doc['failed']}",
             f"alarms in the last 24 h: {doc['alarms_24h']}",
             f"branches without a PR, last commit older than 30 days: total {doc['orphans_total']}"]
    lines += [f"  {repo}  {n}" for repo, n in doc["orphans"].items() if n]
    return "\n".join(lines)


def doctor_check(cfg, check):
    """Rows `repo_hygiene` when it is on: no orgs, no good run in three intervals, an owner that is not a known agent.
    Never raises."""
    from .doctor import OK, WARN
    st = cfg.repo_hygiene
    if not st["enabled"]:
        return
    try:
        if not st["orgs"]:
            check(WARN, "repo_hygiene: orgs is empty, nothing is checked", "set repo_hygiene.orgs in config.toml",
                  id="repo_hygiene")
            return
        state = load_state(state_path())
        now = time.time()
        wait = 3 * st["every_minutes"] * 60
        ok = state.get("last_ok")
        if state and (not isinstance(ok, (int, float)) or now - ok > wait):
            check(WARN, f"repo_hygiene: no successful run in the last {3 * st['every_minutes']} min",
                  "hk repo-hygiene run --dry-run; hk compact status", id="repo_hygiene")
        else:
            check(OK, f"repo_hygiene: {len(st['orgs'])} org(s), {state.get('repos', 0)} repos, "
                  f"last good run {_ago(now, ok)}", id="repo_hygiene")
        known = {name for proj in cfg.projects for name, _ in config_mod.pane_agents(proj, max(proj.pane_count, len(proj.agents)))}
        for agent in dict.fromkeys(o["agent"] for o in st["owners"]):
            if agent not in known:
                check(WARN, f"repo_hygiene: owner {agent} is not a known agent", "fix repo_hygiene.owner in config.toml",
                      id=f"repo_hygiene:owner:{agent}")
    except Exception as err:    # noqa: BLE001 - doctor must go on with its other checks
        check(WARN, f"repo_hygiene: check failed ({err or type(err).__name__})", "hk compact status", id="repo_hygiene")
