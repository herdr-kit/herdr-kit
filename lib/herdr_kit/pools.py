# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The one place that answers pool questions: which pool a session is in, whether an action may cross between two
sessions, who is calling, and which pools a caller sees in read-only views of names
(the pool design, "The model").

Pure but for one `os.stat` (the caller check looks at the Herdr socket path); no process access. `cfg` is a
config.Config (duck-typed, so no import cycle). Nothing here can be lowered by a flag or an environment variable;
the only way to change an answer is the config (`profile.pool`, `[[pool]] sees`). Fail closed: with more than one pool, a party whose pool cannot be
resolved is refused."""
import os
import stat
from pathlib import Path
from typing import NamedTuple

from .config import DEFAULT_POOL


def pool_of(cfg, session):
    """The pool of a session on this host (through its profile), or None when it is not a configured session."""
    if cfg is None:                                     # a config that does not load: no session has a pool
        return None
    s = cfg.session(session) if session else None
    p = cfg.profile(s.profile) if s else None
    return p.pool if p else None


def multi(cfg):
    """True when sessions are in more than one pool. A pool nobody's session is in (the implicit empty `default` next to
    an all-`work` config, a profile kept for later) is no wall: there is nothing on its other side. Counted over every
    configured session, also those machine.toml leaves off this host (`cfg.all_sessions`): a partial host of a
    multi-pool config is still a multi-pool install."""
    sessions = getattr(cfg, "all_sessions", None) or cfg.sessions
    if sessions is cfg.sessions:                        # a config without the whole list (a stand-in): this host's
        return len({pool_of(cfg, s.name) for s in sessions} - {None}) > 1
    profiles = {p.name: p.pool for p in cfg.profiles}
    return len({profiles.get(s.profile) for s in sessions} - {None}) > 1


def crossing(cfg, a, b, what):
    """Refusal text when `what` between sessions `a` and `b` would cross a pool wall, else None."""
    pa, pb = pool_of(cfg, a), pool_of(cfg, b)
    if pa is None or pb is None:
        if not multi(cfg):
            return None
        who = ", ".join(f"{n or '(none)'}" for n, p in ((a, pa), (b, pb)) if p is None)
        return (f"{what}: unknown pool for {who} (not a configured session); with more than one pool an action "
                "needs both parties in a configured profile")
    if pa == pb:
        return None
    return (f"{what}: {a} is in pool {pa}, {b} is in pool {pb}; "
            "pools are walls, change profile.pool in the config to move a profile")


class Caller(NamedTuple):
    kind: str                  # "agent" (a Herdr pane of a configured session), "human" (plain terminal), "unknown"
    session: str | None
    pool: str | None


def _is_socket(path):
    """True when `path` is, or links to, a Unix socket (a plain file, a directory, a dangling link or no file: False)."""
    try:
        return stat.S_ISSOCK(os.stat(path).st_mode)
    except OSError:
        return False


def caller(cfg, environ=os.environ):
    """Who is calling (`cfg` may be None, a config that does not load: then a human, or an `unknown` pane). No
    HERDR_ENV=1: a human. A Herdr pane: its session from HERDR_SESSION, checked against the Herdr socket path
    (HERDR_SOCKET_PATH, `.../sessions/<name>/herdr.sock`) when there is one: the socket path must be a Unix socket that
    exists (a link to one counts) and name the same session, else the caller is `unknown` (and refused on a multi-pool config); with no
    HERDR_SESSION the session of a good socket is used. This only compares what the process says about itself: an agent
    that rewrites HERDR_ENV, HERDR_SESSION and the socket path together can still pass as another pane. The wall is
    herdr-kit's own, not an OS sandbox. No process calls: `os.environ` and one `os.stat` only."""
    if environ.get("HERDR_ENV") != "1":
        return Caller("human", None, None)
    claimed = environ.get("HERDR_SESSION") or None
    sock = environ.get("HERDR_SOCKET_PATH") or ""
    if sock:
        from .herdr import session_of_socket        # lazily: `pools` stays free of the Herdr module at import
        parsed = session_of_socket(sock)
        if not _is_socket(sock) or (claimed and parsed != claimed):
            return Caller("unknown", claimed or parsed, None)
        claimed = claimed or parsed
    pool = pool_of(cfg, claimed)
    return Caller("agent" if pool else "unknown", claimed, pool)


def unknown_refusal(cfg, who, what):
    """Refusal text when `who` is an unknown caller (a Herdr pane of no configured session) and the config has more than
    one pool, else None: such a caller has no pool, so nothing may be shown or done for it."""
    if who.kind == "unknown" and multi(cfg):
        return (f"{what}: unknown pool for {who.session or '(none)'} (session not in the config, or its Herdr "
                "socket is missing or is not a Unix socket); with more than one pool an agent needs a configured profile (profile.pool)")
    return None


def session_refusal(what, who):
    """The one refusal for a session of another pool and for one that is not configured, to an agent: it names the
    caller's pool and session only, so the text cannot tell the two apart."""
    return (f"{what}: that session is not in pool {who.pool} ({who.session}); pools are walls, change profile.pool in the "
            "config to move a profile")


def caller_crossing(cfg, who, a, b, what):
    """`crossing`, as the caller may read it: a person gets the detailed text (both sessions and pools); an agent the
    `session_refusal` text for any session of another pool and any that is not configured; an unknown caller the
    `unknown_refusal` text, which names the caller only. Else None."""
    why = crossing(cfg, a, b, what)
    if why is None or who.kind == "human":
        return why
    if who.kind == "unknown":
        return unknown_refusal(cfg, who, what) or why
    return session_refusal(what, who)


def sees(cfg, who, pool):
    """May `who` see names of `pool` in a read-only view? Human: all. Agent: its pool and the pools its pool's
    `sees` lists. Unknown: nothing when multi-pool, everything on a single-pool install."""
    if who.kind == "human":
        return True
    if who.kind == "agent":
        own = cfg.pool(who.pool)
        return pool == who.pool or (own is not None and pool in own.sees)
    return not multi(cfg)


def visible(cfg, who, rows, pool_of_row):
    """(shown, hidden): the `rows` `who` may see in a read-only view, and how many were left out. `pool_of_row(row)`
    is the row's pool, or several (a project run by sessions of more than one pool: it is shown when any is seen),
    or None. A single-pool install hides nothing. With more than one, a row with no pool is shown to a human only."""
    rows = list(rows)
    if not multi(cfg):
        return rows, 0
    shown = [r for r in rows if _seen(cfg, who, pool_of_row(r))]
    return shown, len(rows) - len(shown)


def _seen(cfg, who, pool):
    named = [pool] if pool is None or isinstance(pool, str) else (list(pool) or [None])
    return any(who.kind == "human" or (p is not None and sees(cfg, who, p)) for p in named)


def hidden_line(n, what="project", plural=None):
    """The one line a view prints last when it left `n` rows out ("3 projects of another pool hidden"); "" for 0.
    `plural` names the noun when it is not `what` + "s" ("watches"). The noun "pool" is the one view whose rows are
    pools: "2 other pools hidden"."""
    if what == "pool":
        return f"{n} other pool{'' if n == 1 else 's'} hidden" if n else ""
    return f"{n} {what if n == 1 else plural or what + 's'} of another pool hidden" if n else ""


def groups(cfg, who, rows, pool_of_row):
    """[(heading, rows)]: a human on a multi-pool install gets the rows grouped by pool, each group under a heading
    (the config's pool order, rows without a pool last); everyone else gets one group with no heading."""
    rows = list(rows)
    if who.kind != "human" or not multi(cfg):
        return [(None, rows)]
    order = [p.name for p in cfg.pools]
    by = {}
    for r in rows:
        pool = pool_of_row(r)
        pool = pool if pool is None or isinstance(pool, str) else next(iter(pool), None)
        by.setdefault(pool if pool in order else None, []).append(r)
    return [(f"[pool {p}]", by[p]) for p in order if p in by] + ([("[no pool]", by[None])] if None in by else [])


def logged_pool(cfg, entry, fallback=DEFAULT_POOL):
    """The pool a log line belongs to: its `pool` field when it has one (None for an explicit null: unknown), else the
    pool of its `session` (None when that session is not configured), else `fallback`. A `pool` or a `session` that is not
    a string (a hand-edited or damaged line) names nobody: None."""
    if "pool" in entry:
        return entry["pool"] if isinstance(entry["pool"], str) else None
    if entry.get("session"):
        return pool_of(cfg, entry["session"]) if isinstance(entry["session"], str) else None
    return fallback


def log_rows(cfg, who, rows, fallback=DEFAULT_POOL, always=lambda r: False):
    """(shown, hidden) for log lines: `visible` over `logged_pool`, except that the rows for which `always(row)` is true
    (daemon-wide lines that name nobody) are shown to everyone."""
    rows = list(rows)
    seen = {id(r) for r in visible(cfg, who, [r for r in rows if not always(r)],
                                   lambda r: logged_pool(cfg, r, fallback))[0]}
    shown = [r for r in rows if always(r) or id(r) in seen]
    return shown, len(rows) - len(shown)


def project_pools(cfg, project):
    """The pools of the sessions that run `project` (in the config's session order); [] when none does."""
    return [pool_of(cfg, s.name) for s in cfg.sessions if project.name in s.projects]


def store_dir(cfg, who, what):
    """(folder, refusal) for the records HQ keeps (`hk process`, `hk improve`): a human, a default-pool agent and any
    caller on a single-pool install use the HQ folder as before; an agent of another pool uses its pool's own folder
    (`pools/<pool>/hq`, made on the first write); an agent of no known pool is refused on a multi-pool install."""
    from .config import pool_hq_dir
    if who.kind == "human" or not multi(cfg):
        return Path(cfg.hq_dir), None
    why = unknown_refusal(cfg, who, what)
    if why:
        return None, why
    return (Path(cfg.hq_dir) if who.pool == DEFAULT_POOL else pool_hq_dir(who.pool)), None


def pool_wall(cfg, who, pool, what):
    """Refusal text when `who` would act on something of `pool` that is not its own pool (a profile to adopt or add), else
    None. A human is never refused; on a single-pool install nobody is; an agent of no known pool is refused when there
    are several."""
    if who.kind == "human" or not multi(cfg):
        return None
    if who.pool is None:
        return unknown_refusal(cfg, who, what)
    if who.pool == pool:
        return None
    return (f"{what}: {who.session} is in pool {who.pool}, this is for pool {pool}; "
            "pools are walls, change profile.pool in the config to move a profile")
