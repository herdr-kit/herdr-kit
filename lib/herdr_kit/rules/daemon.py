# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Where the rules trees are refreshed: one due repository per daemon tick (the oldest first, to bound the tick),
the agent's repository right before a compact or clear, the project's repository before `hk start`; and what
`hk doctor` says about them."""
from datetime import datetime, timezone

from . import refresh, tree
from .config import repo_for


def _built(repo):
    """When the repository was last refreshed (tried), None before its first tree."""
    return refresh.last_refresh(repo)[0] if tree.current(repo) else None


def tick(cfg, now=None):
    """Refresh the most overdue repository, if any is due; returns its result or None."""
    now = now or datetime.now(timezone.utc)
    due = []
    for repo in cfg.rules:
        built = _built(repo)
        if built is None or (now - built).total_seconds() >= cfg.rules_refresh_minutes * 60:
            due.append((built or datetime.min.replace(tzinfo=timezone.utc), repo))
    if not due:
        return None
    _, repo = min(due, key=lambda d: d[0])
    return refresh.refresh(cfg, repo, now=now)


def before_reload(cfg, path, now=None):
    """Refresh the repository `path` belongs to, before its agent is compacted or cleared."""
    repo = repo_for(cfg, path) if path else None
    return refresh.refresh(cfg, repo, now=now) if repo else None


def before_start(cfg, path):
    return before_reload(cfg, path)


def doctor_check(cfg, check):
    from ..doctor import OK, WARN, in_view, pooled, pools_of, rules_repo_pools
    if not cfg.rules:
        return
    import os

    from .. import usage
    from .check import doctor_profiles
    for d in sorted({os.path.expanduser(d) for d in usage.profiles(cfg).values()}):
        doctor_profiles([d], pooled(check, pools_of(cfg, dirs=[d])))
    now = datetime.now(timezone.utc)
    from . import launch
    stop = launch.guards_stopped(cfg)
    if stop:
        check(WARN, f"rules: guard restarts stopped: {stop['session']}/{stop['agent']} did not come back on "
              f"{stop['repo']} {stop['gen']}", "see hk restart's log; a new generation resumes them", id="rules_guards",
              pools=pools_of(cfg, sessions=[stop["session"]]))
    bare = [b for b in launch.without_flags() if in_view(check, pools_of(cfg, sessions=[b.partition("/")[0]]))]
    if bare:
        check(WARN, f"rules: running without the rules flags: {', '.join(bare)}",
              "herdr-kit restarts them when idle (hk restart <agent>)", id="rules_flags")
    for row in refresh.status(cfg):
        name = row["repo"]
        rcheck = pooled(check, rules_repo_pools(cfg, name))         # a repository of another pool is not named
        if row["error"]:
            rcheck(WARN, f"rules: {name}: last refresh failed: {row['error']}", f"hk rules refresh {name}",
                  id="rules_tree")
        if not row["base"]:
            rcheck(WARN, f"rules: {name}: no rules tree yet", f"hk rules refresh {name}", id="rules_tree")
            continue
        repo = next(r for r in cfg.rules if r.name == name)
        age = int((now - refresh.last_refresh(repo)[1]).total_seconds() // 60)
        if age > 2 * cfg.rules_refresh_minutes:
            rcheck(WARN, f"rules: {name}: the rules tree is {age} min old (refresh every {cfg.rules_refresh_minutes})",
                  "is the compact daemon running? hk rules refresh " + name, id="rules_tree")
        elif not row["error"]:
            rcheck(OK, f"rules: {name}: base {row['base'][:7]}, {age} min old", id="rules_tree")
        cur = tree.current(repo)
        if cur is not None:
            from . import launch
            for path in launch.missing_hook_targets(cur, launch._settings(cur)):
                rcheck(WARN, f"rules: {name}: a hook names {path}, which the rules tree does not hold; that guard "
                      "would not run", "add its path to guard_paths", id="rules_hooks")
        for s in row["skipped"]:
            what = f"#{s['pr']}" if s["pr"] else "base"
            rcheck(WARN, f"rules: {name}: {what} at {s['sha'][:7]} skipped ({s['reason']})", "hk rules status",
                  id="rules_overlay")
