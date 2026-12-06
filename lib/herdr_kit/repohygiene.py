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
import re
from dataclasses import dataclass, field

DAY_H = 24.0
DEAD_BRANCH_HOURS = 24.0
MAX_NAMES = 10          # names listed in one alarm line, then "+N more"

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

