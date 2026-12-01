# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Placement: where the agent of a project that is not running starts (the placement design).

`decide(cfg, project, ctx)` is a pure function: everything it needs from the world (running sessions, live agents,
usage snapshots, history, the caller, the clock, the flags) is in `ctx`, which `read_world` fills and tests fill by hand.
Precedence, the first that applies: 1 `--session`, 2 `--profile`, 3 the project's pin (`project.profile`), 4 history
(the profile of the pool with the newest transcript of the project), 5 the ranking of `switch.rank`, 6 the default
(no profile has a figure). Candidates are profiles, one per profile, of the project's pool only.

The providers table is the one place that knows how a kind of agent leaves history and a usage figure (Claude's two
functions, and the reads of any other adapter that has them); a project whose agent has no entry has neither and takes
rule 6. A profile is a candidate only when it accepts the project's kind (`providers.not_accepted`) and, for a Claude
project, has Claude."""
import json
import math
import os
import re
import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Callable, NamedTuple

from . import compact, config as config_mod, herdr, pools as pools_mod, providers, switch, usage
from .providers import views as provider_views

SPARE_DROP = "the last empty session of the pool is kept for the switch"
MAX_DAYS = 36500        # `history_days` is clamped here: no window arithmetic can overflow
RULE_LABELS = {"session": "--session", "profile": "--profile", "pin": "pin", "history": "history",
               "ranking": "ranking", "default": "default"}


# --- providers ------------------------------------------------------------------------------------------------

def _encoded(spelling):
    return re.sub(r"[^A-Za-z0-9]", "-", spelling)


def claude_history(profile, project, now, days):
    """The newest mtime of a non-empty `*.jsonl` transcript of `project` in the Claude config dir of `profile` that is
    not older than `days` days, or None. Both spellings of the project path (as given and with symlinks resolved) are
    tried; one `scandir` per distinct folder, and only transcripts count (the memory folder is shared)."""
    try:
        days = int(days)
    except (TypeError, ValueError, OverflowError):
        days = 30
    window = max(1, min(days, MAX_DAYS)) * 86400
    if not getattr(profile, "has_claude", True):          # a profile without Claude has no config dir: nothing is read
        return None
    given = os.path.expanduser(str(project.path))
    base = os.path.join(os.path.expanduser(profile.cdir), "projects")
    names = []
    for spelling in (given, os.path.realpath(given)):
        spelling = spelling.rstrip("/")
        if spelling and _encoded(spelling) not in names:
            names.append(_encoded(spelling))
    newest = None
    for name in names:
        try:
            with os.scandir(os.path.join(base, name)) as it:
                for e in it:
                    try:
                        if not e.name.endswith(".jsonl") or not e.is_file():
                            continue
                        st = e.stat()
                    except OSError:
                        continue
                    if st.st_size > 0 and now - st.st_mtime <= window and (newest is None or st.st_mtime > newest):
                        newest = st.st_mtime
        except OSError:
            continue
    return newest


def claude_figure(profile):
    """The usage snapshot of the profile's Claude config dir, or None (also for a profile without Claude)."""
    if not getattr(profile, "has_claude", True):
        return None
    return usage.read(usage.profile(profile.cdir))


def has_figure(profile):
    """True when the profile has a usable weekly figure (fresh, stale or reset: placement ranks all three as known)."""
    return _figure(claude_figure(profile)) is not None


class Provider(NamedTuple):
    history: Callable        # (profile, project, now, days) -> newest transcript mtime within `days`, or None
    figure: Callable         # (profile) -> usage snapshot or None


def _other_provider(kind):
    """The entry of a kind other than Claude: its adapter's reads for a profile that has the kind (a home for it), None
    for one that has not."""
    def history(profile, project, now, days):
        if kind not in profile.kinds:
            return None
        return providers.get(kind).history(profile.home(kind), project.path, now, days)

    def figure(profile):
        if kind not in profile.kinds:
            return None
        return providers.get(kind).usage(profile.home(kind), time.time(), profile.pool)
    return Provider(history, figure)


def _reads(adapter):
    """True when the adapter declares a usage figure or has a history read of its own."""
    own = getattr(adapter.history, "__func__", adapter.history)
    return "usage" in adapter.declared or own is not providers.Adapter.history


class _Providers(Mapping):
    """kind -> Provider, built from the registry on every access: Claude's two functions, and every other kind whose
    adapter declares `usage` or reads a history. A kind that has neither is not in it."""

    def _entry(self, kind):
        adapter = providers.get(kind)
        if adapter is providers.get("claude"):
            return _CLAUDE
        return _other_provider(kind) if kind in providers.OTHERS and _reads(adapter) else None

    def __getitem__(self, kind):
        entry = self._entry(kind) if isinstance(kind, str) else None
        if entry is None:
            raise KeyError(kind)
        return entry

    def __iter__(self):
        return iter([k for k in providers.KINDS if self._entry(k) is not None])

    def __len__(self):
        return len(list(iter(self)))


_CLAUDE = Provider(claude_history, claude_figure)
PROVIDERS = _Providers()


def unaccepted(prof, project):
    """Why `prof` cannot take a start of `project` (an explicit `providers` list without the project's kind; a Claude
    project and a profile without Claude), or None."""
    why = providers.not_accepted(prof, project.agent)
    if why is None and not provider_views.is_other(project.agent) and not prof.has_claude:
        why = f"profile {prof.name} has no Claude"
    return why


# --- the shapes ------------------------------------------------------------------------------------------------

class Refusal(NamedTuple):
    code: str
    text: str
    wall: bool = False       # a refusal of the pool wall: the command exits 3


@dataclass
class Ctx:
    now: float
    mode: str                          # off | report | act
    caller: str                        # human | agent | autostart
    caller_session: str | None
    session: str | None = None         # --session
    profile: str | None = None         # --profile
    states: dict | None = None         # session -> running; None: Herdr cannot say
    agents: dict = field(default_factory=dict)    # session -> names of the live agents (running sessions only)
    snaps: dict = field(default_factory=dict)     # profile name -> usage snapshot or None
    history: dict = field(default_factory=dict)   # profile name -> newest transcript mtime within history_days, or None
    busy: frozenset = frozenset()      # sessions a handoff is moving: not candidates
    only: frozenset | None = None      # the sessions that may be candidates (autostart: the ones that list the project)


@dataclass
class Decision:
    project: str
    pool: str | None = None
    rule: str | None = None            # session | profile | pin | history | ranking | default | None
    session: str | None = None
    profile: str | None = None
    candidates: list = field(default_factory=list)   # switch-shaped rows (`session` = the profile name) + `sessions`
    refusal: Refusal | None = None
    already: str | None = None         # the session of the pool the project already runs in
    probe: list = field(default_factory=list)        # profile names whose figure a human may ask for first
    figure: str | None = None          # the provider whose figure ranked, named only with a non-Claude provider configured
    note: str = ""
    quiet: bool = False                # nothing to decide (fewer than two candidate sessions): no row

    def acts(self, mode):
        """True when the decision is applied in `mode`: a flag always, the rest only in `act`."""
        return self.rule in ("session", "profile") or (self.rule is not None and mode == "act")


# --- pools and sessions ------------------------------------------------------------------------------------------

def project_pool(cfg, project):
    """(pool, None) of a project, or (None, code): `placement_pool`; else the one pool of the sessions that may run
    it; `pool_ambiguous` when they span pools, `no_session` when none does."""
    if project.placement_pool:
        return project.placement_pool, None
    pools = []
    for s in cfg.sessions:
        p = pools_mod.pool_of(cfg, s.name)
        if project.name in s.projects and p is not None and p not in pools:
            pools.append(p)
    if not pools:
        return None, "no_session"
    return (pools[0], None) if len(pools) == 1 else (None, "pool_ambiguous")


def allowed_sessions(cfg, project, pool):
    """The sessions of `pool` that may run the project, in config order."""
    return [s for s in cfg.sessions if project.name in s.projects and pools_mod.pool_of(cfg, s.name) == pool]


def placeable(cfg, project):
    """A project placement may decide for: not a built-in coordinator, an agent, two or more sessions to choose from."""
    if project.builtin or project.agent == "none":
        return False
    pool, code = project_pool(cfg, project)
    if code == "no_session":
        return False
    if code:
        return len([s for s in cfg.sessions if project.name in s.projects]) >= 2
    return len(allowed_sessions(cfg, project, pool)) >= 2


# --- the decision ------------------------------------------------------------------------------------------------

def _figure(snap):
    """The snapshot when it is usable (a dict with a finite weekly percent and a numeric time), else None."""
    if not isinstance(snap, dict):
        return None
    pct, at = snap.get("seven_day_pct"), snap.get("at", 0)
    for v in (pct, at):
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v):
            return None
    return snap


def _runs(ctx, name):
    return bool((ctx.states or {}).get(name)) or (ctx.caller == "autostart" and name == ctx.caller_session)


def _eligible(ctx, sessions):
    """(sessions that can take the start, the busy ones left out). A human may start a session that does not run (the
    first of the profile in config order) when none runs; an agent or autostart only uses sessions that run."""
    busy = [s for s in sessions if s.name in ctx.busy]
    free = [s for s in sessions if s.name not in ctx.busy]
    running = [s for s in free if _runs(ctx, s.name)]
    if ctx.caller == "human":
        return (running or free[:1]), busy
    return running, busy


def _pick(ctx, names):
    """The session of a profile: the caller's own, else the one with the fewest live agents, ties by config order."""
    if ctx.caller_session in names:
        return ctx.caller_session
    return min(names, key=lambda n: (len(ctx.agents.get(n) or []), names.index(n)))


def _rows(cfg, project, pool, ctx):
    """One row per profile of the pool that has a session that may run the project, in config order. `dropped` says
    why a profile cannot take this start (no session runs for this caller, a handoff moves it)."""
    rows = []
    for prof in cfg.profiles:
        if prof.pool != pool:
            continue
        mine = [s for s in allowed_sessions(cfg, project, pool)
                if s.profile == prof.name and (ctx.only is None or s.name in ctx.only)]
        if not mine:
            continue
        snap = _figure(ctx.snaps.get(prof.name)) if project.agent in PROVIDERS else None
        row = switch.figure_row(prof.name, prof.name, snap, ctx.now)
        names, busy = _eligible(ctx, mine)
        row["sessions"] = [s.name for s in names]
        row["allowed"] = [s.name for s in mine]
        refused = unaccepted(prof, project)
        if refused:                                   # after the pool filter: only a profile of the pool gets here
            row["sessions"] = []
            row["dropped"] = refused
        elif not names:
            row["dropped"] = (f"busy: {', '.join(s.name for s in busy)} (a handoff is moving it)"
                              if busy and len(busy) == len(mine) else "no session runs")
        rows.append(row)
    return rows


def _spare(cfg, pool, ctx):
    """The one session of the pool that the switch needs empty, or None. With `[switch] enabled` and exactly one session
    of the pool on this host that has no live agent (a stopped one counts as empty; one a handoff is moving is no
    target for the switch and does not count), automatic placement leaves it alone."""
    if not cfg.switch["enabled"]:
        return None
    empty = [s.name for s in cfg.sessions if pools_mod.pool_of(cfg, s.name) == pool
             and not ctx.agents.get(s.name) and s.name not in ctx.busy]
    return empty[0] if len(empty) == 1 else None


def _keep_spare(rows, spare):
    """`rows` for rules 5 and 6 with the spare kept out: a profile with other sessions to choose from loses it from its
    `sessions`; a profile whose only eligible session it is, is dropped, unless no other profile is left to take the
    start."""
    if spare is None:
        return rows
    # strip the spare from a profile's `sessions` only when it has others; a profile whose single session it is keeps
    # it here and is dropped below (or kept, when it is the last candidate)
    kept = [{**r, "sessions": [n for n in r["sessions"] if n != spare]} if spare in r["sessions"] and len(r["sessions"]) > 1
            else r for r in rows]
    only = [r for r in kept if r["sessions"] == [spare] and not r["dropped"]]
    if not only or len(only) == len([r for r in kept if not r["dropped"]]):
        return kept
    return [{**r, "dropped": SPARE_DROP} if r in only else r for r in kept]


def _history_of(project, ctx, row):
    return ctx.history.get(row["profile"]) if project.agent in PROVIDERS else None


def _refuse(d, code, text, wall=False):
    d.refusal = Refusal(code, text, wall)
    return d


def _herdr_unknown(d):
    return _refuse(d, "herdr_unknown", "Herdr did not say which session runs: name one with --session")


def _choose(d, rule, row, ctx, note=""):
    d.rule, d.profile = rule, row["profile"]
    d.session = _pick(ctx, row["sessions"])
    d.note = note
    return d


def _session_rule(cfg, project, ctx, d, pool, code):
    s = cfg.session(ctx.session)
    if s is None or project.name not in s.projects:
        return _refuse(d, "session_not_allowed", f"session {ctx.session} may not run {project.name} "
                       "(session.projects and project.sessions decide)")
    spool = pools_mod.pool_of(cfg, s.name)
    if code is None and spool != pool:
        return _refuse(d, "pool_wall", f"session {s.name} is not in pool {pool}, the pool of {project.name}; "
                       "pools are walls, change profile.pool in the config to move a profile", wall=True)
    d.pool, d.rule, d.session, d.profile = spool, "session", s.name, s.profile
    return d


def _profile_rule(cfg, project, ctx, d, pool, code):
    prof = cfg.profile(ctx.profile)
    if prof is None:
        return _refuse(d, "unknown_profile", f"profile {ctx.profile}: not a profile of the config")
    if code is None and prof.pool != pool:
        return _refuse(d, "pool_wall", f"profile {prof.name} is not in pool {pool}, the pool of {project.name}; "
                       "pools are walls, change profile.pool in the config to move a profile", wall=True)
    d.pool = prof.pool
    if not [s for s in allowed_sessions(cfg, project, prof.pool) if s.profile == prof.name]:
        return _refuse(d, "no_session", f"profile {prof.name} has no session that runs {project.name} on this host")
    refused = unaccepted(prof, project)
    if refused:
        return _refuse(d, "not_accepted", refused)
    if ctx.states is None:
        return _herdr_unknown(d)
    rows = _rows(cfg, project, prof.pool, ctx)
    d.candidates = rows
    row = next(r for r in rows if r["profile"] == prof.name)
    if not row["sessions"]:
        first = row["allowed"][0]
        return _refuse(d, "not_running", f"no session of profile {prof.name} runs ({row['dropped']}): hk open {first}")
    own = _newest(project, ctx, rows)
    cold = (f"the conversation of {project.name} is in profile {own['profile']}: this start in {prof.name} is cold"
            if own and own["profile"] != prof.name else "")
    return _choose(d, "profile", row, ctx, cold)


def decide(cfg, project, ctx):
    """The decision for `project` started now (see the module doc). Pure: it reads nothing but its arguments."""
    d = Decision(project=project.name)
    if not placeable(cfg, project):
        d.quiet = True
        return d
    pool, code = project_pool(cfg, project)
    d.pool = pool
    if ctx.session:
        return _session_rule(cfg, project, ctx, d, pool, code)
    if ctx.profile:
        return _profile_rule(cfg, project, ctx, d, pool, code)
    if code:
        return _refuse(d, code, f"{project.name} may run in sessions of several pools: set project.pool in the config "
                       "(or start it with --session or --profile)")
    if ctx.states is None:
        return _herdr_unknown(d)
    names = {n for n, _ in config_mod.pane_agents(project, project.pane_count)} if project.agents else set()
    for s in allowed_sessions(cfg, project, pool):
        if names & set(ctx.agents.get(s.name) or []):
            d.already = s.name
            return d
    rows = _rows(cfg, project, pool, ctx)
    d.candidates = rows
    live = [r for r in rows if not r["dropped"]]
    if not live:
        first = next((r["allowed"][0] for r in rows), None)
        busy = [r for r in rows if r["dropped"].startswith("busy")]
        if busy and len(busy) == len(rows):
            return _refuse(d, "busy", f"every session of pool {pool} that may run {project.name} is being moved by a "
                           "handoff: try again when it is done, or name a session with --session")
        return _refuse(d, "nothing_runs", f"no session of pool {pool} runs: hk open {first}")
    # 3 the pin
    note = ""
    if project.profile:
        row = next((r for r in rows if r["profile"] == project.profile), None)
        if row is None:
            return _refuse(d, "pin_no_session", f"project.profile = {project.profile}: that profile has no session "
                           f"that runs {project.name} on this host")
        if not row["dropped"]:
            return _choose(d, "pin", row, ctx, _at_max(cfg, row))
        note = f"pin {project.profile} skipped: {row['dropped']}"
    # 4 history
    hist = _newest(project, ctx, rows)
    if hist and not hist["dropped"]:
        return _choose(d, "history", hist, ctx, "; ".join(x for x in (note, _at_max(cfg, hist)) if x))
    if hist:
        note = (note + "; " if note else "") + f"history in {hist['profile']} skipped: {hist['dropped']}"
    # 5 the ranking, 6 the default; with the switch on, the last empty session of the pool is kept for it
    spare = _spare(cfg, pool, ctx)
    live = [r for r in rows if not r["dropped"]]
    if all(r["estimate"] is None for r in live):
        rows = _keep_spare(rows, spare)
        d.candidates = rows
        return _default(d, [r for r in rows if not r["dropped"]], ctx, note)
    tmax = cfg.switch["target_max"]
    ranked = [{**r, "dropped": r["dropped"] or (f"at {r['estimate']}% (target_max {tmax}%)"
                                               if r["estimate"] is not None and r["estimate"] >= tmax else None)}
              for r in rows]
    ranked = _keep_spare(ranked, spare)
    d.candidates = ranked
    # a fresh figure wins a tie against a stale one: rank breaks ties by order, so the stale ones go last
    best = switch.rank(cfg.switch, sorted(ranked, key=lambda r: r["state"] == "stale"))
    if best is None:
        idle = [r["profile"] for r in rows if r["dropped"] == "no session runs"]
        phrase = (f"with a running session is at or above {tmax}% (no session runs in: {', '.join(idle)})"
               if idle else f"is at or above {tmax}%")
        return _refuse(d, "all_full", f"every profile of pool {pool} {phrase}; --session or --profile starts it anyway")
    if ctx.caller == "human" and ctx.mode == "act" and best["state"] in ("none", "stale") \
            and providers.get(project.agent).can_probe:        # a figure that cannot be probed is never asked for
        d.probe = [best["profile"]]
    if providers.configured(cfg):
        d.figure = project.agent
    return _choose(d, "ranking", best, ctx, note)


def _newest(project, ctx, rows):
    """The row of the profile with the newest transcript of the project, ties by config order."""
    have = [(h, i) for i, r in enumerate(rows) if (h := _history_of(project, ctx, r)) is not None]
    return rows[max(have, key=lambda t: (t[0], -t[1]))[1]] if have else None


def _at_max(cfg, row):
    est, tmax = row["estimate"], cfg.switch["target_max"]
    if est is not None and est >= tmax:
        return (f"profile {row['profile']} is at {est}% (target_max {tmax}%): the start goes there anyway; "
                "the switch moves the session when it reaches its limit")
    return ""


def _default(d, live, ctx, note):
    """Rule 6: what `hk start` does today, limited to the pool: the caller's own session when it is a candidate, else
    the first candidate that has a running session in config order, and only when none runs (a human may start one) the
    first candidate."""
    row = next((r for r in live if ctx.caller_session in r["sessions"]), None) \
        or next((r for r in live if any(_runs(ctx, n) for n in r["sessions"])), live[0])
    return _choose(d, "default", row, ctx, note)


# --- the world ---------------------------------------------------------------------------------------------------

def read_world(cfg, project, *, caller, caller_session, session=None, profile=None, mode=None, now=None):
    """The `Ctx` of a start now. Nothing is read in mode `off`, for a project that is not placeable, or for an explicit
    `--session` (it decides nothing from the world)."""
    now = time.time() if now is None else now
    mode = mode or cfg.placement["mode"]
    ctx = Ctx(now=now, mode=mode, caller=caller, caller_session=caller_session, session=session, profile=profile)
    if mode == "off" or session or not placeable(cfg, project):
        return ctx
    pool, code = project_pool(cfg, project)
    if code:
        named = cfg.profile(profile) if profile else None
        if named is None:
            return ctx                          # an ambiguous pool is refused: nothing to read
        pool = named.pool
    ctx.states = herdr.session_states()
    mine = allowed_sessions(cfg, project, pool)
    # candidates come from `mine`; with the switch on the spare needs the state of the whole own pool (never another
    # pool's: the wall), so agents and busy are read for every session of it
    seen = [s for s in cfg.sessions if pools_mod.pool_of(cfg, s.name) == pool] if cfg.switch["enabled"] else mine
    ctx.busy = frozenset(s.name for s in seen if _handoff_busy(s.name))
    for s in seen:
        if ctx.states and ctx.states.get(s.name):
            ctx.agents[s.name] = [a["name"] for a in herdr.result(s.name, "agent", "list", check=False).get("agents", [])
                                  if isinstance(a, dict) and a.get("name")]
    provider = PROVIDERS.get(project.agent)
    if provider:
        days = cfg.placement["history_days"]
        for prof in cfg.profiles:
            if prof.pool == pool and any(s.profile == prof.name for s in mine):
                ctx.snaps[prof.name] = provider.figure(prof)
                ctx.history[prof.name] = provider.history(prof, project, now, days)
    return ctx


def place(cfg, project, ctx, probe=usage.probe):
    """`decide`, and for a human in `act` mode one probe of the winner whose figure is missing or stale, then
    `decide` again once with the result (a failed probe keeps what was known)."""
    d = decide(cfg, project, ctx)
    if ctx.caller == "human" and ctx.mode == "act" and d.probe:
        prof = cfg.profile(d.probe[0])
        snap = probe(prof.cdir, timeout=60) if prof else None
        if snap is not None:
            ctx.snaps[prof.name] = snap
            d = decide(cfg, project, ctx)
    return d


# --- texts and log -----------------------------------------------------------------------------------------------

def text(d, mode, now):
    """The words of one row: what was decided, why, and the candidates written as `switch.line` does."""
    if d.refusal:
        return f"{'would refuse' if mode == 'report' else 'not started'}: {d.refusal.text}"
    if d.already:
        return f"{d.project} already runs in {d.already}"
    if d.rule is None:
        return ""
    verb = "starting" if d.acts(mode) else "would start"
    why = RULE_LABELS[d.rule]
    if d.rule == "ranking" and d.figure:
        why += f" ({d.figure} figure)"
    if d.rule == "default":
        why += ": no figure (measure with hk-statusline or `hk usage --probe`)"
    if d.note:
        why += f"; {d.note}"
    cands = "; ".join(switch.line(c, now) for c in d.candidates)
    return f"{verb} {d.project} in {d.session} (profile {d.profile}, {why}" + (f"; candidates: {cands})" if cands else ")")


def record(cfg, d, mode, *, session=None, now=None, action=None, reason=None):
    """One row of the compact log (`kind = "placement"`) for a decision that was made; nothing for `off`, for a
    decision that had nothing to decide and for a project that already runs. `reason` replaces the decision's text."""
    if mode == "off" or d.quiet or (d.already and not d.refusal):
        return
    now = time.time() if now is None else now
    if action is None:
        action = ("placement_refused" if d.refusal else "placement_default" if d.rule == "default"
                  else "placement_decision")
    compact.log({"at": compact.iso(now), "session": (d.session or "") if session is None else session, "pane": "",
                 "agent": "", "action": action, "kind": "placement",
                 "reason": text(d, mode, now) if reason is None else reason,
                 "pool": d.pool, "project": d.project, "rule": d.rule})


# --- `hk placement show|log` -------------------------------------------------------------------------------------

class UnknownProject(Exception):
    """A name `show` was given that the caller may not see: not a project, or one of a pool the caller does not see. One
    answer for both, so an agent cannot tell them apart."""

    def __init__(self, names, known):
        super().__init__(names)
        self.names, self.known = names, known


PROBE_TIMEOUT = 60


def _show_row(d):
    return {"project": d.project, "pool": d.pool, "rule": d.rule, "session": d.session, "profile": d.profile,
            "refusal": {"code": d.refusal.code, "text": d.refusal.text} if d.refusal else None,
            "already": d.already, "quiet": d.quiet, "candidates": d.candidates, "note": d.note,
            **({"figure": d.figure} if d.figure else {})}


def show_rows(cfg, who, names, show_all, probe, now):
    """(rows, hidden): the decision for each project the caller may see, as `hk start` would make it now, in any mode.
    The projects are `names` (a name the caller may not see raises `UnknownProject`), else all with `show_all`, else
    the placeable ones; `hidden` counts the projects of those that a pool wall leaves out. Read-only: the world is read
    as `read_world` does (a Herdr `session list` and, per running session, an `agent list`) and nothing is written. A
    person is decided for as `hk start` decides for a person, an agent as for an agent. `probe` (a person only): called
    as `usage.probe(cdir, timeout=)` once for each profile whose figure is none or stale (of a project whose agent has
    a provider), and the projects are decided again with what it returned."""
    def pool_of(p):
        return project_pool(cfg, p)[0]
    if names:
        seen, _ = pools_mod.visible(cfg, who, cfg.projects, pool_of)
        unknown = [n for n in names if n not in {p.name for p in seen}]
        if unknown:
            raise UnknownProject(unknown, sorted(p.name for p in seen))
        chosen, hidden = [p for p in seen if p.name in names], 0
    else:
        chosen, hidden = pools_mod.visible(
            cfg, who, [p for p in cfg.projects if (show_all and not p.builtin) or placeable(cfg, p)], pool_of)
    caller = "human" if who.kind == "human" else "agent"
    worlds = [(p, read_world(cfg, p, caller=caller, caller_session=who.session, mode="report", now=now))
              for p in chosen]
    decided = [decide(cfg, p, ctx) for p, ctx in worlds]
    if probe and who.kind == "human":
        asked = {}
        for d in decided:
            proj = cfg.project(d.project)
            if proj.agent in PROVIDERS and providers.get(proj.agent).can_probe:     # only a figure that can be probed
                for c in d.candidates:
                    prof = cfg.profile(c["profile"])
                    if c["state"] in ("none", "stale") and not (prof and unaccepted(prof, proj)):
                        asked.setdefault(c["profile"], None)
        for name in asked:
            prof = cfg.profile(name)
            asked[name] = probe(prof.cdir, timeout=PROBE_TIMEOUT) if prof else None
        got = {n: snap for n, snap in asked.items() if snap is not None}
        if got:
            for _, ctx in worlds:
                ctx.snaps.update({n: snap for n, snap in got.items() if n in ctx.snaps})
            decided = [decide(cfg, p, ctx) for p, ctx in worlds]
    return [_show_row(d) for d in decided], hidden


def show_text(row, now):
    """The lines of one row of `show_rows`: the decision, then each candidate as `switch.line` writes it."""
    name = row["project"]
    if row["quiet"]:
        return f"{name}: nothing to decide (fewer than two sessions may run it)"
    if row["already"] and not row["refusal"]:
        return f"{name} already runs in {row['already']}"
    if row["refusal"]:
        head = f"{name}: refused: {row['refusal']['text']}"
    else:
        why = RULE_LABELS.get(row["rule"], str(row["rule"]))
        if row["rule"] == "ranking" and row.get("figure"):
            why += f" ({row['figure']} figure)"
        if row["rule"] == "default":
            why += ": no figure (measure with hk-statusline or `hk usage --probe`)"
        if row["note"]:
            why += f"; {row['note']}"
        head = f"{name}: {row['session']} (profile {row['profile']}, {why})"
    return "\n".join([head] + [f"  {switch.line(c, now)}" for c in row["candidates"]])


def log_pool(cfg, row):
    """The pool of a placement row of the log: its `pool`; None (unknown) for an explicit null, a `pool` or `session`
    that is not a string, and a row with neither."""
    return pools_mod.logged_pool(cfg, row, None)


def log_rows(cfg, who, n):
    """(rows, hidden): the last `n` placement rows of the compact log that `who` may see, and how many rows (of all
    of them, before `n`) the pool wall leaves out. A line that is not JSON or not an object, and every row of another
    `kind`, is skipped and counted nowhere. A row whose pool cannot be told (a damaged `pool`, an explicit null) belongs
    to nobody: hidden from an agent on a config with more than one pool, shown to a person under `[no pool]`."""
    try:
        text = compact.log_path().read_text(encoding="utf-8", errors="replace")
    except OSError:
        text = ""
    rows = []
    for line in text.splitlines():
        try:
            row = json.loads(line)
        except (ValueError, RecursionError):
            continue
        if isinstance(row, dict) and row.get("kind") == "placement":
            rows.append(row)
    shown, hidden = pools_mod.visible(cfg, who, rows, lambda r: log_pool(cfg, r))
    return shown[-max(n, 1):], hidden


# --- autostart ---------------------------------------------------------------------------------------------------

def _handoff_busy(name):
    """True when a handoff is parked into the session, is moving into it or is moving out of it: never the pick of a
    start (`reconcile` skips starts there too)."""
    from . import handoff, handoff_progress
    return (handoff.pending_path(name).exists() or handoff_progress.load(name) is not None
            or handoff_progress.moving_out(name) is not None)


def _skipped(cfg, d, session, project, mode, now, text_, dry):
    if not dry:
        record(cfg, d, mode, session=session.name, now=now, action="placement_skipped",
               reason=text_ if d.rule is None else f"{text_}; {text(d, mode, now)}")
        if d.rule is None:      # `record` writes nothing for a project that already runs: the skip is its own row
            compact.log({"at": compact.iso(now), "session": session.name, "pane": "", "agent": "",
                         "action": "placement_skipped", "kind": "placement", "reason": text_, "pool": d.pool,
                         "project": project.name, "rule": None})
    return text_


def gate(cfg, session, project, dry=False):
    """Autostart of `project` in `session` (the session being opened), for a project that is there only because the
    session's `autostart` lists it. None: start as today. A string: do not start it here; it is the line to print
    (`placement_skipped: P not started in S, placed in T`, or a refusal) and, outside a dry run, a row of the log has
    been written. Candidates are the sessions of the pool whose autostart lists the project that run or are `session`;
    a project listed in one session only is fixed there. Never starts a server; `report` records and returns None.

    Known limits, accepted by the spec: "placed in T" is not checked against T (T is a candidate that lists the project
    and runs, but its own `hk open` may not have reached the project yet, or be gone by then); and two `hk open`
    running at the same moment hold only their own session locks, so each may decide on a world that does not yet
    show the other's start: the project may then start in both sessions or in neither."""
    mode = (getattr(cfg, "placement", None) or {}).get("mode", "off")
    if mode == "off" or project.builtin or project.agent == "none":
        return None
    pool, code = project_pool(cfg, project)
    if code == "no_session":
        return None
    listing = [s for s in cfg.sessions if project.name in s.projects and project.name in s.autostart]
    if code is None:
        listing = [s for s in listing if pools_mod.pool_of(cfg, s.name) == pool]
        if session.name not in {s.name for s in listing}:
            return None
        if len(listing) < 2:
            return None                              # one listing is the user's own placement
    else:                                            # an ambiguous pool: decide still says why it cannot place
        per_pool = {}
        for s in listing:
            per_pool.setdefault(pools_mod.pool_of(cfg, s.name), []).append(s)
        if not any(len(v) >= 2 for v in per_pool.values()):
            return None
    now = time.time()
    ctx = read_world(cfg, project, caller="autostart", caller_session=session.name, mode=mode, now=now)
    ctx.only = frozenset(s.name for s in listing)
    d = decide(cfg, project, ctx)
    if d.quiet:
        return None
    if d.refusal:
        if not dry:
            record(cfg, d, mode, session=session.name, now=now)
        if mode != "act" or d.refusal.code not in ("all_full", "herdr_unknown"):
            return None                              # start as today (an ambiguous pool, a busy handoff, ...)
        said = text(d, mode, now)
        if d.refusal.code == "all_full" and not dry:
            try:
                compact.alarm(session.name, f"{project.name}: {d.refusal.text}")
            except Exception as e:      # noqa: BLE001 - the refusal stands; only the notification failed
                compact.log({"at": compact.iso(now), "session": session.name, "pane": "", "agent": "",
                             "action": "placement_error", "kind": "placement", "pool": d.pool, "project": project.name,
                             "rule": None, "reason": f"alarm failed: {type(e).__name__}: {e}"})
        return said
    if d.already:
        if mode != "act" or d.already == session.name:
            return None
        return _skipped(cfg, d, session, project, mode, now,
                        f"placement_skipped: {project.name} not started in {session.name}, placed in {d.already}", dry)
    if d.rule is None:
        return None
    if mode != "act" or d.session == session.name:
        if not dry:
            record(cfg, d, mode, session=session.name, now=now)
        return None
    return _skipped(cfg, d, session, project, mode, now,
                    f"placement_skipped: {project.name} not started in {session.name}, placed in {d.session}", dry)
