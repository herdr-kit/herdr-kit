# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""herdr-kit command line (`hk` in your shell)."""
import argparse
import dataclasses
import json
import os
import re
import shlex
import signal
import subprocess
import sys
import time
from pathlib import Path

from . import config as config_mod, configfile, herdr, pools as pools_mod, providers
from .config import ConfigError, slug

ORDER = {"blocked": 0, "working": 1, "done": 2, "unknown": 3, "idle": 4}
ICON = {"blocked": "⚠", "working": "⟳", "done": "✓", "idle": "·", "unknown": "?"}


def load(check_paths=True):
    try:
        return config_mod.load(check_paths=check_paths)
    except ConfigError as e:
        sys.exit(f"herdr-kit: config error in {e}\nFix it with: herdr-kit config")


def default_session(cfg):
    """The session the fleet runs on: the calling pane's, else the one running session; several running and none
    the caller's, or Herdr unable to say, is refused; none running gives the first, as before. A guessed first
    session once started its server next to the fleet."""
    if len(cfg.sessions) == 1:
        return cfg.sessions[0]
    here = herdr.current_session()
    if here and cfg.session(here) is not None:
        return cfg.session(here)
    states = herdr.session_states()
    if states is None:
        sys.exit("Herdr did not say which session runs: name one with --session")
    running = [s for s in cfg.sessions if states.get(s.name)]
    if len(running) > 1:
        sys.exit(f"several sessions run ({', '.join(s.name for s in running)}): name one with --session")
    return running[0] if running else cfg.sessions[0]


def resolve_session(cfg, token):
    """Session by name, alias, or unique suffix ("work" -> "claude-work"); None token = default_session()."""
    if not token:
        return default_session(cfg)
    for s in cfg.sessions:
        if token in (s.name, s.alias):
            return s
    hits = [s for s in cfg.sessions if s.name.endswith("-" + token)]
    if len(hits) == 1:
        return hits[0]
    known = ", ".join(s.name + (f" ({s.alias})" if s.alias else "") for s in cfg.sessions)
    sys.exit(f"unknown session {token!r}; configured: {known}")


def sessions_arg(cfg, token):
    return list(cfg.sessions) if token == "all" else [resolve_session(cfg, token)]


def wall_who(cfg, what):
    """The caller when the pool wall applies to an act on sessions (an agent, on a config with more than one pool),
    else None (a person, or one pool: nothing is walled). An unknown caller is refused (exit 3) before anything."""
    who = pools_mod.caller(cfg)
    if who.kind == "human" or not pools_mod.multi(cfg):
        return None
    if why := pools_mod.unknown_refusal(cfg, who, what):
        refuse(why)
    return who


def wall_targets(cfg, what, token, first=False, who=None):
    """The sessions `hk up|start|down` may reach for `--session`/`session` `token`. A person and one pool: as before
    (`sessions_arg`; with `first`, no token means the first configured session, which `down` keeps). An agent on several
    pools: the sessions of its own pool; no token gives its own session, `all` its pool's sessions, a name, alias or
    unique `-suffix` is matched among them only. A session of another pool and one that is not configured are one
    refusal (exit 3) that names neither, before anything starts or stops."""
    who = who or wall_who(cfg, what)
    if who is None:
        return sessions_arg(cfg, token or (cfg.sessions[0].name if first else None))
    mine = [s for s in cfg.sessions if pools_mod.pool_of(cfg, s.name) == who.pool]
    if token == "all":
        return mine
    if not token:
        return [s for s in mine if s.name == who.session]
    hits = [s for s in mine if token in (s.name, s.alias)] or [s for s in mine if s.name.endswith("-" + token)]
    if len(hits) != 1:
        refuse_session(what, who)
    return hits


def refuse_session(what, who):
    """The one refusal for a session of another pool and for one that is not configured: it names the caller's pool only."""
    refuse(pools_mod.session_refusal(what, who))


def load_walled(what):
    """(cfg, who) for `hk up|start`, loaded so the pool wall comes before the project folders are checked: a missing
    folder of another pool's project must not reach an agent as a config error (it names that project and its path), nor
    turn an unknown caller's refusal (exit 3) into exit 1. A person and any caller of one pool get the whole check, as
    before; an agent on several pools gets the folders of the projects it may see checked."""
    try:
        cfg = config_mod.load(check_paths=False)
    except ConfigError:
        return load(), None       # another config error: load() names it together with any missing folder, as before
    who = wall_who(cfg, what)
    if who is None:
        return load(), None
    mine, _ = pools_mod.visible(cfg, who, cfg.projects, lambda p: pools_mod.project_pools(cfg, p))
    errors = [f"project {p.name!r}.path {p.path} does not exist (fix it or `hk remove {p.name}`)"
              for p in mine if not Path(p.path).is_dir()]
    if errors:
        sys.exit(f"herdr-kit: config error in {ConfigError(config_mod.config_path(), errors)}\nFix it with: herdr-kit config")
    return cfg, who


def cmd_up(a, what="hk up"):
    from .reconcile import reconcile
    cfg, who = load_walled(what)
    targets = wall_targets(cfg, what, a.session, who=who) if who else None
    mine, _ = pools_mod.visible(cfg, who, cfg.projects, lambda p: pools_mod.project_pools(cfg, p)) if who else (cfg.projects, 0)
    names = {p.name for p in mine}
    unknown = [n for n in a.start if n not in names]
    if unknown:
        sys.exit(f"unknown project(s): {', '.join(unknown)}; known: {', '.join(sorted(names)) or '(none: hk add <path>)'}")
    for s in targets if who else sessions_arg(cfg, a.session):
        reconcile(cfg, s, a.start, a.start_all, a.dry_run, a.no_start, autostart=getattr(a, "with_autostart", True),
                  force=getattr(a, "force", False))


def placement_wall_text(who, what="profile", flag="hk start --profile"):
    """The refusal an agent gets for a profile, project or session of another pool (or a profile that does not exist):
    its own pool only."""
    return (f"{flag}: that {what} is not in pool {who.pool} ({who.session}); pools are walls, "
            "change profile.pool in the config to move a profile")


def placement_error(name, exc):
    """One `placement_error` row of the compact log for a placement step that raised (never the start's failure)."""
    from . import compact
    try:
        compact.log({"at": compact.iso(time.time()), "session": "", "pane": "", "agent": "",
                     "action": "placement_error", "kind": "placement", "reason": f"{type(exc).__name__}: {exc}",
                     "pool": None, "project": name, "rule": None})
    except OSError:
        pass


def placement_probe(cdir, timeout):
    from . import usage
    print(f"measuring {usage.profile(cdir)} (up to {timeout} s) …", flush=True)
    return usage.probe(cdir, timeout=timeout)


def placement_profile_session(cfg, project, profile, caller):
    """The session `--profile` starts a project that has nothing to choose between (placement is quiet): the one session
    of the profile that may run it. A caller that is not a person never starts a server."""
    mine = [s for s in cfg.sessions if s.profile == profile and project.name in s.projects]
    if not mine:
        sys.exit(f"hk start --profile: profile {profile} has no session that runs {project.name} on this host")
    s = mine[0]
    if caller != "human":
        states = herdr.session_states()
        if states is None:
            sys.exit("Herdr did not say which session runs: name one with --session")
        if not states.get(s.name):
            sys.exit(f"hk start --profile: no session of profile {profile} runs: hk open {s.name}")
    return s.name


def placement_groups(cfg, who, a):
    """Where each project of `hk start` goes: {session name: [project...]}, the key None being the default session as
    `hk start` always chose it; None when nothing changes (the old path runs). `{}`: nothing to start. Flags act in
    every mode, the rest only in `act`; in `report` and `off` the old path is kept and only a row is written."""
    from . import placement
    mode = cfg.placement["mode"]
    names = list(a.projects)
    me = pools_mod.caller(cfg)
    caller = "human" if me.kind == "human" else "agent"
    known = {p.name: p for p in (pools_mod.visible(cfg, who, cfg.projects, lambda p: pools_mod.project_pools(cfg, p))[0]
                                 if who else cfg.projects)}
    if any(n not in known for n in names):
        return None                                         # the old path names the unknown project
    if who:
        # `[[pool]] sees` shows names, it never lets an agent act: a project that runs only in another pool is refused
        # before anything is read, logged or printed, whatever the mode and the flags
        for n in names:
            pool, code = placement.project_pool(cfg, known[n])
            if code is None and pool != who.pool:
                refuse(placement_wall_text(who, "project", "hk start"))
    if a.session:
        try:
            s = resolve_session(cfg, a.session)
        except SystemExit:
            return None                                     # the old path names the unknown session
        try:
            for n in names:
                if who and pools_mod.pool_of(cfg, s.name) != who.pool:
                    refuse_session("hk start", who)
                if placement.placeable(cfg, known[n]):         # decide is quiet for the rest: nothing to cross
                    d = placement.decide(cfg, known[n], placement.read_world(
                        cfg, known[n], caller=caller, caller_session=me.session, session=s.name))
                    if d.refusal and d.refusal.wall:
                        refuse(placement_wall_text(who, "session", "hk start --session") if who else d.refusal.text)
        except SystemExit:
            raise
        except Exception as e:      # noqa: BLE001 - placement never blocks a start that worked before
            for n in names:
                placement_error(n, e)
        return None
    flag = a.profile
    if mode == "off" and not flag:
        return None
    if flag:
        prof = cfg.profile(flag)
        if who and (prof is None or pools_mod.pool_wall(cfg, who, prof.pool, "hk start --profile")):
            refuse(placement_wall_text(who))
        if prof is None:
            have = sorted({x.profile for x in cfg.sessions if any(n in x.projects for n in names)})
            sys.exit(f"hk start --profile: {flag!r} is not a profile of the config; "
                     f"profiles that run {', '.join(names)}: {', '.join(have) or '(none)'}")
    groups = {}
    for name in names:
        p = known[name]
        try:
            if flag and not placement.placeable(cfg, p):
                groups.setdefault(placement_profile_session(cfg, p, flag, caller), []).append(name)
                continue
            ctx = placement.read_world(cfg, p, caller=caller, caller_session=me.session, profile=flag,
                                       mode="report" if mode == "off" else mode)
            d = placement.place(cfg, p, ctx, probe=placement_probe)
            if d.quiet:
                groups.setdefault(None, []).append(name)
                continue
            placement.record(cfg, d, mode if mode == "off" or not flag else "act")     # a flag acts in every mode
            now = time.time()
            if d.refusal:
                if flag or mode == "act":
                    if d.refusal.wall:
                        refuse(placement_wall_text(who) if who else d.refusal.text)
                    sys.exit(d.refusal.text)
            elif d.already and mode == "act":
                print(placement.text(d, mode, now))
                continue
            elif d.acts(mode) and d.session:
                if flag:
                    if d.note:
                        print(d.note)
                else:
                    print(placement.text(d, mode, now))
                groups.setdefault(d.session, []).append(name)
                continue
        except Exception as e:      # noqa: BLE001 - placement never blocks a start that worked before
            placement_error(name, e)
            if flag or mode == "act":
                sys.exit(f"hk start: placement of {name} failed: {e}")
        groups.setdefault(None, []).append(name)
    return None if groups == {None: names} else groups


def moved_out_refusal(cfg, sname, names, force=False):
    """Why `hk start <names>` in session `sname` is refused: an agent of one of the projects was moved out of it by
    `hk migrate` (its ledger entry), or the ledger cannot be read. None when nothing stands in the way. With `force` only
    the ledger that cannot be read refuses (`--force` starts a moved agent anyway, but never past a ledger nobody can
    read: it is `hk migrate --undo|--settle --force` that sets the file aside)."""
    from . import migrate_ledger
    try:
        entries = migrate_ledger.read(sname)
    except migrate_ledger.LedgerError as err:
        return (f"{err}: the moved-out ledger of {sname} cannot be read, so nothing is started there; `hk migrate "
                f"--undo {sname} --force` (or `--settle`) sets the file aside"
                + ("; `hk start --force` does not start anything past it" if force else ""))
    for proj in cfg.session_projects(cfg.session(sname)):
        if force:
            break
        if proj.name not in names:
            continue
        mine = {n for n, _ in config_mod.pane_agents(proj, max(proj.pane_count, len(proj.agents)))} & set(entries)
        for agent in sorted(mine):
            return (f"{sname}: {agent} (project {proj.name}) moved to {entries[agent]['to']} by hk migrate: its agents "
                    f"start there (`hk open {entries[agent]['to']}`); `hk migrate --settle {sname} --agents {agent}` "
                    f"confirms it, `hk migrate --undo {sname} --agents {agent}` gives them back to {sname} (--force "
                    f"starts them in {sname} anyway, logged)")
    return None


def provider_refusal(cfg, sname, names):
    """Why `hk start <names>` in session `sname` is refused: a project's agent is of a kind its profile's explicit
    `providers` list leaves out. None when nothing stands in the way (an absent list refuses nothing)."""
    s = cfg.session(sname)
    prof = cfg.profile(s.profile) if s else None
    for proj in cfg.session_projects(s) if s else ():
        if proj.name in names and (why := providers.not_accepted(prof, proj.agent)):
            return f"hk start: {sname}/{proj.name}: {why}"
    return None


def cmd_start(a):
    """Only the named projects; --with-autostart adds the session's autostart list. Placement (`[placement]`, `--profile`)
    chooses the session of each project; without it the default session, as before."""
    a.start, a.start_all, a.dry_run, a.no_start = a.projects, False, False, False
    a.profile = getattr(a, "profile", None)
    if not a.projects:
        sys.exit("usage: hk start [--session S | --profile P] [--with-autostart] [--force] <project…>")
    if a.profile and a.session:
        sys.exit("hk start: --profile and --session cannot be used together: --session names the session, "
                 "--profile lets herdr-kit pick one of that profile's sessions")
    cfg, who = load_walled("hk start")
    groups = placement_groups(cfg, who, a)
    if groups is None:
        groups = {None: list(a.projects)}
    from . import handoff_progress
    for token, names in groups.items():
        for s in wall_targets(cfg, "hk start", token or a.session, who=who):
            m = handoff_progress.load(s.name)
            if not a.force and m and {x.get("project") for x in m.get("move", [])} & set(names):
                sys.exit(f"{handoff_progress.summary(m)}: its agents start only from the handoff "
                         f"(--force starts them anyway, logged)")
            if why := moved_out_refusal(cfg, s.name, names, a.force):
                sys.exit(why)
            if why := provider_refusal(cfg, s.name, names):
                sys.exit(why)
    session = a.session
    for token, names in groups.items():
        a.session, a.start = token or session, names
        cmd_up(a, "hk start")


OPEN_HOPS = 3      # how many handoffs in a row one `hk open` follows (a client ended by a move re-attaches)


def cmd_open(a):
    from .reconcile import reconcile
    if os.environ.get("HERDR_ENV") == "1":
        sys.exit("you are inside a Herdr pane already — detach first (ctrl+b q)")
    from . import handoff_progress
    cfg = load()
    s = resolve_session(cfg, a.session)
    to = handoff_progress.moving_out(s.name)       # its agents run (or will) in <to>: reconciling <from> doubles them
    if to and cfg.session(to) is not None:
        print(f"handoff {s.name} → {to} in progress: opening {to}", flush=True)
        s = cfg.session(to)
    reconcile(cfg, s)
    for hop in range(OPEN_HOPS + 1):
        if cfg.feature("window_title"):
            # The window title needs an attached client; refresh it right after attach.
            env = {**herdr.base_env(), "HERDR_SESSION": s.name}
            subprocess.Popen(["sh", "-c", f"sleep 2; {shlex.quote(herdr.binary())} plugin action invoke "
                              "herdr-kit.window-title"], env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL, start_new_session=True)
        attached, args = time.time(), [herdr.binary(), *herdr.session_args(s.name)]
        old = signal.signal(signal.SIGINT, signal.SIG_IGN)      # ctrl+c belongs to the client
        try:
            rc = subprocess.run(args, env={**herdr.base_env(), **s.env}).returncode
        finally:
            signal.signal(signal.SIGINT, old)
        to = handoff_progress.followed_to(s.name, time.time(), since=attached)
        if not to or to == s.name or cfg.session(to) is None or hop == OPEN_HOPS:
            sys.exit(rc)
        print(f"handoff {s.name} → {to}: following to {to}", flush=True)
        s = cfg.session(to)        # the handoff starts <to> itself: no reconcile here


def cmd_down(a):
    cfg = load(check_paths=False)
    # Stopping a session stays something that is named: without --session, a person (or any caller on one pool) gets
    # the first configured session, an agent on several pools its own session; never the running one.
    for s in wall_targets(cfg, "hk down", a.session, first=True):
        if not herdr.sessions().get(s.name, {}).get("running"):
            print(f"{s.name} is not running")
        elif herdr.stop(s.name):
            print(f"{s.name} stopped (layout and conversations come back with: {s.alias or 'hk open ' + s.name})")
        else:
            sys.exit(f"{s.name} still running after 75 s — see {config_mod.cache_dir() / 'logs' / (s.name + '.log')}")


def wall_sessions(cfg, sessions=None, who=None):
    """(who, shown, hidden) for a read-only view of sessions: the sessions (default: all) the caller's pool wall lets
    it see, and how many it hides (the pool wall, layer 2)."""
    who = who or pools_mod.caller(cfg)
    shown, hidden = pools_mod.visible(cfg, who, cfg.sessions if sessions is None else sessions,
                                      lambda s: pools_mod.pool_of(cfg, s.name))
    return who, shown, hidden


def cmd_models(a):
    """The model and effort each running claude agent has against the config; exit 1 on a difference."""
    from . import modelguard
    cfg = load(check_paths=False)
    who, shown, hidden = wall_sessions(cfg)
    rows = modelguard.sweep(cfg, sessions=shown)
    others = modelguard.provider_rows(cfg, sessions=shown)      # [] unless a non-Claude provider is configured
    if others:
        order = {s.name: i for i, s in enumerate(shown)}
        rows = sorted(rows + others, key=lambda r: order[r["session"]])
    print("\n\n".join(f"{h}\n{modelguard.render(g)}" if h else modelguard.render(g)
                      for h, g in pools_mod.groups(cfg, who, rows, lambda r: pools_mod.pool_of(cfg, r["session"]))))
    if hidden:
        print(pools_mod.hidden_line(hidden, "session"))
    if any(r["problem"] for r in rows):
        sys.exit(1)


def cmd_status(a):
    from . import priorities
    cfg = load(check_paths=False)
    running = herdr.sessions()
    who, shown, hidden = wall_sessions(cfg)
    for heading, group in pools_mod.groups(cfg, who, shown, lambda s: pools_mod.pool_of(cfg, s.name)):
        if heading:
            print(heading)
        for s in group:
            if not running.get(s.name, {}).get("running"):
                print(f"{s.name:12} (stopped — start: {s.alias or 'hk open ' + s.name})")
                continue
            agents = herdr.result(s.name, "agent", "list", check=False).get("agents", [])
            ws = {w["workspace_id"]: w["label"] for w in herdr.result(s.name, "workspace", "list", check=False).get("workspaces", [])}
            counts = {}
            for ag in agents:
                counts[ag["agent_status"]] = counts.get(ag["agent_status"], 0) + 1
            summary = "  ".join(f"{ICON.get(k, k)} {k} {v}" for k, v in sorted(counts.items(), key=lambda kv: ORDER.get(kv[0], 9)))
            print(f"{s.name:12} {len(agents):2} agent(s)   {summary}")
            for ag in sorted(agents, key=lambda x: ORDER.get(x["agent_status"], 9)):
                if a.verbose or ag["agent_status"] != "idle":
                    note = priorities.status_note(s.name, ag.get("name") or "")
                    mark = providers.pin_mark(cfg, ag.get("agent"))
                    print(f"    {ICON.get(ag['agent_status'], '?')} {ag.get('name') or ag['pane_id']:22} "
                          f"{ag['agent_status']:8} {ws.get(ag['workspace_id'], '')}" + (f"  {note}" if note else "")
                          + (f"  {mark}" if mark else ""))
    from . import compact
    line = compact.summary(cfg, sessions={s.name for s in shown} if hidden else None)
    if line:
        print(line)
    if hidden:
        print(pools_mod.hidden_line(hidden, "session"))


def refuse(why):
    """The wall's refusal: one line on stderr, exit 3, nothing read or written before it."""
    print(why, file=sys.stderr)
    sys.exit(3)


def wall_cfg(what):
    """(cfg, who) for a diagnosis command that must run when the config does not load: a person gets everything, an
    agent only when the config files provably allow no pool but `default` (`config.lone_default_pool`), else it is
    refused (exit 3). With a config that does not load `cfg` is None (no filter, no grouping) and one stderr line
    says so. With a good config: the caller, refused when it is an unknown pane on several pools."""
    try:
        cfg = config_mod.load(check_paths=False)
    except ConfigError as e:
        who = pools_mod.caller(None)
        if who.kind != "human" and not config_mod.lone_default_pool():
            refuse(f"{what}: the config does not load, so the pool wall cannot be checked for an agent; "
                   "run it in a plain terminal, or fix the config (hk doctor)")
        first = (e.errors[0] if e.errors else str(e)).replace("\n", " ")
        print(f"{what}: the config does not load ({first[:160]}); showing every line", file=sys.stderr)
        return None, who
    who = pools_mod.caller(cfg)
    why = pools_mod.unknown_refusal(cfg, who, what)
    if why:
        refuse(why)
    return cfg, who


def load_unwalled(what):
    """The config (paths not checked, as the daemon) for a command that acts without the wall's help when the config does
    not load: a person, or an agent of a config that provably holds no pool but `default`, gets the config error as for
    any command (one message, exit 1, no traceback); any other agent is refused (exit 3), one line, with no config text."""
    try:
        return config_mod.load(check_paths=False)
    except ConfigError as e:
        if pools_mod.caller(None).kind != "human" and not config_mod.lone_default_pool():
            refuse(f"{what}: the config does not load, so the pool wall cannot be checked for an agent; "
                   "run it in a plain terminal, or fix the config (hk doctor)")
        sys.exit(f"herdr-kit: config error in {e}\nFix it with: herdr-kit config")


def doctor_caller(fix=False):
    """Who runs `hk doctor`, for the pool wall. On a config that does not load the caller has no pool (`caller(None)`),
    never None: a person still gets every line, an agent the reduced text of `doctor.collect`. An agent of no configured
    session is refused (exit 3) when there is more than one pool. `--fix` writes into every profile's config folder, so
    an agent gets it only on a config with a single pool (a config that does not load: only when it mentions none)."""
    try:
        cfg = config_mod.load(check_paths=False)
    except Exception:       # noqa: BLE001 - a broken config is one of the things doctor reports
        cfg = None
    who = pools_mod.caller(cfg)
    if cfg is not None:
        why = pools_mod.unknown_refusal(cfg, who, "hk doctor")
        if why:
            refuse(why)
    if fix and who.kind != "human":
        across = pools_mod.multi(cfg) if cfg is not None else not config_mod.lone_default_pool()
        if across:
            who_is = f"an agent of pool {who.pool}" if cfg is not None and who.pool else "an agent"
            refuse("hk doctor --fix: it writes into every profile's config folder, so a person runs it from a plain "
                   f"terminal; an agent may run it only when there is a single pool; caller: {who_is} "
                   "(profile.pool in the config)")
    return who


def compact_log_wall(cfg, who):
    """(keep, group) for the compact log of a caller: `keep(entry)` is True for the lines it may see (None for a caller
    that sees everything: any caller of a single-pool config, a human on several); `group(lines)` puts a human's lines
    under pool headings, the daemon's own lines (`compact.daemon_line`) first, without one. A line that names a pool
    or a session belongs to it, an old line with neither to `default`."""
    from . import compact
    if not pools_mod.multi(cfg):
        return None, None

    daemon = compact.daemon_line

    def keep(entry):
        e = entry if entry is not None else {"pool": None}      # a line that is not JSON names no pool: hidden
        return bool(pools_mod.log_rows(cfg, who, [e], always=daemon)[0])
    if who.kind != "human":
        return keep, None

    def group(lines):
        rows = [(ln, compact.parsed(ln) or {"pool": None}) for ln in lines]
        first = [ln for ln, e in rows if daemon(e)]
        by = pools_mod.groups(cfg, who, [r for r in rows if not daemon(r[1])],
                              lambda r: pools_mod.logged_pool(cfg, r[1]))
        return ([(None, first)] if first else []) + [(h, [ln for ln, _ in g]) for h, g in by]
    return None, group


def cmd_compact(a):
    from . import compact
    if a.dry_run and a.action != "once":
        sys.exit(f"hk compact {a.action}: --dry-run belongs to `hk compact once`; nothing was done")
    if a.action == "run":
        return compact.run_loop()
    if a.action == "install":
        if a.release and a.release_file:
            sys.exit("hk compact install: give either --release <tag> or --release-file <archive>, not both")
        if a.sha256 and not a.release_file:
            sys.exit("hk compact install: --sha256 goes with --release-file")
        if a.bundle and not a.release_file:
            sys.exit("hk compact install: --bundle goes with --release-file")
        if a.release_file:
            return compact.install_release_file(a.release_file, a.sha256, a.bundle)
        if a.release:
            return compact.install_release(a.release)
        compact.install()
        from . import setup
        return compact.link_plugin(setup.ROOT)      # the daemon runs this code again: Herdr's hooks follow it
    if a.action == "uninstall":
        return compact.uninstall()
    if a.action in ("hold", "release"):
        return compact.hold(a.for_, a.reason, release=a.action == "release", agent=a.agent)
    if a.action in ("halt", "resume"):
        try:
            config_mod.load(check_paths=False)
        except ConfigError:
            # a config that does not load: a person, or an agent of a config that provably holds no pool but
            # `default`, gets the config error as before; any other agent is refused before any effect, with no config text
            if pools_mod.caller(None).kind != "human" and not config_mod.lone_default_pool():
                refuse(f"hk compact {a.action}: the config does not load, so the pool wall cannot be checked for an "
                       "agent; run it in a plain terminal, or fix the config (hk doctor)")
        cfg = load(check_paths=False)
        who = pools_mod.caller(cfg)
        why = pools_mod.unknown_refusal(cfg, who, f"hk compact {a.action}")
        if why:
            refuse(why)
        if who.kind != "human" and pools_mod.multi(cfg):
            refuse(f"hk compact {a.action}: the halt file is one switch for every pool (the compact daemon, the switch, "
                   f"the rules daemon, the watchdog), so a person {'sets' if a.action == 'halt' else 'lifts'} it from a "
                   f"plain terminal; caller: an agent of pool {who.pool} (pools are walls, see profile.pool in the config)")
        return compact.halt(a.action == "halt", cfg)
    if a.action in ("log", "report"):
        cfg, who = wall_cfg("hk compact")
        keep, group = (None, None) if cfg is None else compact_log_wall(cfg, who)
        if a.action == "report":
            return compact.report(a.days, as_json=a.json, keep=keep)
        try:
            return compact.tail(a.n, a.follow, keep=keep, group=group)
        except KeyboardInterrupt:
            return
    cfg = load(check_paths=False)
    if a.action == "watchdog":
        sys.exit(compact.watchdog(cfg))
    if a.action == "reset":
        if not a.agent:
            sys.exit("usage: hk compact reset <agent|session/pane|all>")
        who = pools_mod.caller(cfg)
        why = pools_mod.unknown_refusal(cfg, who, "hk compact reset")
        if why:
            refuse(why)
        keep = None if who.kind == "human" or not pools_mod.multi(cfg) else (
            lambda key, e: pools_mod.pool_of(cfg, key.partition("/")[0]) == who.pool)
        return compact.reset(cfg, a.agent, keep=keep)
    if a.action == "once":
        who = pools_mod.caller(cfg)
        if who.kind != "human" and pools_mod.multi(cfg):
            refuse(pools_mod.unknown_refusal(cfg, who, "hk compact once")
                   or f"hk compact once: the pass covers every pool (watches, lanes, rules, every session), so a person "
                      f"runs it from a plain terminal; caller: an agent of pool {who.pool} (pools are walls, see "
                      "profile.pool in the config)")
        return compact.once(cfg, as_json=a.json, dry_run=a.dry_run)
    who, shown, hidden = wall_sessions(cfg)
    print(compact.summary(cfg, sessions={s.name for s in shown} if hidden else None)
          or "compact: off ([compact] enabled = false)")
    root = compact.service_root()
    print(f"service: {compact.service_state()}" + (f" from {root}" if root else "") + f"; log: {compact.log_path()}")


def cmd_activate(a):
    from . import activate
    cfg = load(check_paths=False)
    if a.action == "drift":
        who = pools_mod.caller(cfg)
        why = pools_mod.unknown_refusal(cfg, who, "hk activate drift")
        if why:
            refuse(why)
        return activate.drift(cfg, as_json=a.json, who=who)
    if a.action in ("classify", "exercise", "soak"):
        from . import rollout
        who = pools_mod.caller(cfg)
        why = pools_mod.unknown_refusal(cfg, who, f"hk activate {a.action}")
        if why:
            refuse(why)
        if a.action == "classify":
            return rollout.classify_cmd(cfg, market=a.marketplace, days=a.days, as_json=a.json, who=who)
        if a.action == "exercise":
            if not a.plugin or len(a.plugin) > 1:
                sys.exit("hk activate exercise: exactly one --plugin is required")
            sys.exit(0 if rollout.exercise(cfg, a.plugin[0], as_json=a.json, market=a.marketplace, who=who) else 1)
        if not a.since:
            sys.exit("hk activate soak: --since HH:MM is required")
        r = rollout.soak(cfg, rollout.parse_since(a.since), sessions=a.session, agents=a.agent, as_json=a.json,
                         cls=a.cls, ring=a.ring, plugins=a.plugin, who=who)
        sys.exit({"PASS": 0, "ALARM": 1, "WAIT": 3, "INCONCLUSIVE": 4}.get(r.get("verdict"), 0))
    only = act_scope(cfg, "hk activate reload", a.session)
    done = activate.reload(cfg, sessions=a.session, agents=a.agent, dry_run=a.dry_run, as_json=a.json, only=only)
    sys.exit(1 if any(r.get("action") == "failed" for r in done) else 0)


def act_scope(cfg, what, sessions):
    """The sessions an act on agents may reach (None: all), before anything is sent. A person and a single pool: all.
    An agent: the sessions of its own pool; a named session of another pool, or one that is not configured, is refused
    (exit 3) with one answer that names neither; an agent of no known pool is refused."""
    who = pools_mod.caller(cfg)
    if who.kind == "human" or not pools_mod.multi(cfg):
        return None
    if why := pools_mod.unknown_refusal(cfg, who, what):
        refuse(why)
    if any(pools_mod.crossing(cfg, who.session, s, what) for s in sessions or ()):
        refuse(f"{what}: that session is not in pool {who.pool} ({who.session}); pools are walls, change profile.pool in "
               "the config to move a profile")
    return {s.name for s in cfg.sessions if pools_mod.pool_of(cfg, s.name) == who.pool}


def cmd_restart(a):
    from . import restart
    cfg = load(check_paths=False)
    only = act_scope(cfg, "hk restart", [a.session] if a.session else None)
    ok = restart.restart(cfg, a.agent, session=a.session, reason=a.reason, outside_window=a.outside_window,
                         dry_run=a.dry_run, new_conversation=a.fresh, only=only)
    sys.exit(0 if ok else 1)


def cmd_switch(a):
    from . import switch
    if a.action == "target" and not a.session and not a.clear:
        sys.exit("usage: hk switch target <session> [--keep] | hk switch target --clear")
    return switch.cmd(load(check_paths=False), a)


def cmd_placement(a):
    """`hk placement show|log`: where a new project's agent starts. Read-only; an agent sees its own pool (and the pools its
    pool sees) and a line counts the rest, a person sees every pool under a heading when there is more than one."""
    from . import placement, usage
    what = f"hk placement {a.action}"
    cfg = load(check_paths=False)
    who = pools_mod.caller(cfg)
    if why := pools_mod.unknown_refusal(cfg, who, what):
        refuse(why)
    if a.action == "log":
        if a.projects or a.all or a.probe:
            sys.exit(f"{what}: project names, --all and --probe are for show")
        rows, hidden = placement.log_rows(cfg, who, a.n)
        noun = "row"
        if a.json:
            print(json.dumps(rows, indent=2))
        elif not rows and not hidden:
            print("no placement rows in the log")
        else:
            for heading, group in pools_mod.groups(cfg, who, rows, lambda r: placement.log_pool(cfg, r)):
                if heading:
                    print(heading)
                for r in group:
                    print(f"{r.get('at', '')} {str(r.get('action', '')):<18} {str(r.get('session', '')):<8} "
                          f"{r.get('reason', '')}")
    else:
        if a.probe and who.kind != "human":
            sys.exit("hk placement: --probe is for a person at a terminal")

        def probe(cdir, timeout):
            print(f"measuring {usage.profile(cdir)} (up to {timeout} s) …", file=sys.stderr, flush=True)
            return usage.probe(cdir, timeout=timeout)
        try:
            rows, hidden = placement.show_rows(cfg, who, a.projects, a.all, probe if a.probe else None, time.time())
        except placement.UnknownProject as e:
            sys.exit(f"{what}: unknown project(s): {', '.join(e.names)}; known: {', '.join(e.known) or '(none)'}")
        noun = "project"
        if a.json:
            print(json.dumps(rows, indent=2))
        elif not rows and not hidden:
            print("no project has two or more sessions to choose between (--all lists every project)")
        else:
            now = time.time()
            for heading, group in pools_mod.groups(cfg, who, rows, lambda r: r["pool"]):
                if heading:
                    print(heading)
                for r in group:
                    print(placement.show_text(r, now))
    if hidden:      # the list keeps its shape: with --json the count goes to stderr, stdout stays valid JSON
        print(pools_mod.hidden_line(hidden, noun), file=sys.stderr if a.json else sys.stdout)
    return 0


def spend_view(cfg, flag, who=None):
    """(dirs, hidden) for a `hk usage` view of spend: the config dirs the caller's pool wall lets it scan (None: all of
    them) and how many sessions that leaves out. The baseline is shared, so writing it (`flag` --save-baseline or
    --rebaseline) takes a human in a plain terminal once there is more than one pool."""
    from . import spend
    who, shown, hidden = wall_sessions(cfg, who=who)
    if flag and who.kind != "human" and pools_mod.multi(cfg):
        who_is = f"an agent of pool {who.pool}" if who.kind == "agent" else "a pane outside every configured session"
        print(f"hk usage {flag}: the baseline holds the totals of every pool, so only a human in a plain terminal may "
              f"write it when the config has more than one pool (caller: {who_is}; pools are walls, change "
              "profile.pool in the config to move a profile)", file=sys.stderr)
        sys.exit(3)
    return (spend.config_dirs(cfg, {s.name for s in shown}) if hidden else None), hidden


def cmd_usage(a):
    if a.messages:
        if a.save_baseline or a.rebaseline or a.breakdown:
            sys.exit("hk usage --messages: use it without --breakdown, --save-baseline and --rebaseline "
                     "(the baseline is for --breakdown)")
        from . import spend
        cfg = load(check_paths=False)
        dirs, hidden = spend_view(cfg, None)
        return spend.show_messages(cfg, days=7 if a.days is None else a.days, as_json=a.json, dirs=dirs, hidden=hidden)
    if a.rebaseline:
        if a.save_baseline or a.days is not None:
            sys.exit("hk usage --rebaseline: use it alone (it keeps the baseline's own window; "
                     "--save-baseline and --days do not apply)")
        from . import spend
        cfg = load(check_paths=False)
        dirs, _ = spend_view(cfg, "--rebaseline")
        return spend.rebaseline(cfg, dirs=dirs)
    if a.breakdown or a.save_baseline:
        from . import spend
        cfg = load(check_paths=False)
        dirs, hidden = spend_view(cfg, "--save-baseline" if a.save_baseline else None)
        return spend.show(cfg, days=7 if a.days is None else a.days, as_json=a.json, save=a.save_baseline, dirs=dirs,
                          hidden=hidden)
    from . import usage
    cfg = load(check_paths=False)
    who, shown, hidden = wall_sessions(cfg)
    return usage.show(cfg, as_json=a.json, probe_names=a.probe, sessions={s.name for s in shown},
                      split=lambda rows: pools_mod.groups(cfg, who, rows, lambda r: pools_mod.pool_of(cfg, r["sessions"][0])),
                      hidden=pools_mod.hidden_line(hidden, "session"))


def cmd_agents(a):
    if a.action == "guard":
        from . import agentguard
        sys.exit(agentguard.run((["--read-only"] if a.read_only else [])
                                + [w for c in a.run_command or () for w in ("--run-command", c)]
                                + (["--spawn-only", a.spawn_only] if a.spawn_only else [])))
    from . import agentcatalog
    rc = agentcatalog.cmd_generate(force=a.force) if a.action == "generate" else agentcatalog.cmd_status(as_json=a.json)
    sys.exit(rc)


def cmd_review(a):
    from . import reviewscope
    print("\n".join(reviewscope.scope_lines(a.project, a.files, pr=a.pr)))
    sys.exit(0)


def cmd_map(a):
    from . import map as setup_map
    return setup_map.show(load(check_paths=False), section=a.section, as_json=a.json, parser=build_parser())


def store_cfg(cfg, what):
    """`cfg` with HQ's record folder of the caller's pool (see pools.store_dir); an agent of no known pool is refused
    (exit 3, as `hk priorities show`)."""
    folder, why = pools_mod.store_dir(cfg, pools_mod.caller(cfg), what)
    if why:
        print(why, file=sys.stderr)
        sys.exit(3)
    return cfg if folder == Path(cfg.hq_dir) else dataclasses.replace(cfg, hq_dir=folder)


def cmd_process(a):
    from . import processes
    return processes.cli(store_cfg(load(check_paths=False), "hk process"), a)


def cmd_improve(a):
    from . import improve
    return improve.cli(store_cfg(load(check_paths=False), "hk improve"), a)


def cmd_rules(a):
    from .rules import refresh, verdicts
    try:
        cfg = load(check_paths=False)
    except Exception:     # noqa: BLE001 - `check` still warns in unmanaged repositories
        if a.action != "check":
            raise
        cfg = None
    if a.action == "check":
        from .rules import check
        try:      # a SessionStart hook: never an error to the session
            text = check.check(json.loads(sys.stdin.read() or "null"), cfg)
            if text:
                check.emit(text)
        except Exception:     # noqa: BLE001, S110
            pass
        return
    if a.action in ("status", "refresh"):
        from .rules.config import repo_for
        who = pools_mod.caller(cfg)

        by_repo = {}
        walked = []

        def run_by(row):        # the pools whose sessions run a project in this repository
            if not walked:      # one pass over the projects, on first use: a path is asked of git once
                walked.append(True)
                from .rules.config import cached_common_dirs
                of_path = {}
                with cached_common_dirs():
                    for s in cfg.sessions:
                        for p in cfg.session_projects(s):
                            if p.builtin:
                                continue
                            if p.path not in of_path:
                                of_path[p.path] = repo_for(cfg, p.path)
                            if (r := of_path[p.path]) is not None:
                                by_repo.setdefault(r.name, []).append(pools_mod.pool_of(cfg, s.name))
            return by_repo.get(row["repo"], [])

        walled = who.kind != "human" and pools_mod.multi(cfg)      # an agent behind a pool wall

        def table(rows):        # what the caller may see of `rows`, as the one text (or JSON) both actions print
            rows, hidden = pools_mod.visible(cfg, who, rows, run_by)
            if not rows and hidden:
                text = "no rules repo visible to this pool"
            else:
                text = refresh.render(rows, count_only=walled)
            if walled:      # the ids name sessions of any pool that runs the repository: count them, name none
                rows = [{**{k: v for k, v in r.items() if k != "sessions_on_old"},
                         "sessions_on_old_count": len(r["sessions_on_old"])} for r in rows]
            return rows, "\n".join([text] + ([pools_mod.hidden_line(hidden, "rules repo")] if hidden else [])), hidden
    if a.action == "status":
        rows, text, hidden = table(refresh.status(cfg))
        if a.json:      # a bare list; an agent that left rows out gets them counted, as `hk quality report --json`
            print(json.dumps({"repos": rows, "hidden": hidden} if walled and hidden else rows, indent=1))
        else:
            print(text)
        return
    if a.action == "refresh":
        if why := pools_mod.unknown_refusal(cfg, who, "hk rules refresh"):
            refuse(why)
        repos = [r for r in cfg.rules if a.path in (None, r.name)]
        if who.kind != "human" and pools_mod.multi(cfg):
            # an action, not a view: `[[pool]] sees` widens what an agent sees, never what it refreshes. A name that is no
            # repository at all gets the answer of another pool's (an agent learns nothing from the exit code).
            mine = {r.name for r in repos if who.pool in run_by({"repo": r.name})}
            if a.path is not None and a.path not in mine:
                refuse(f"hk rules refresh: {a.path}: not a repository of pool {who.pool}; pools are walls")
            repos = [r for r in repos if r.name in mine]
            if not repos:
                raise SystemExit("hk rules refresh: no rules repo of this pool")
        elif not repos:
            raise SystemExit(f"hk rules refresh: no [[rules.repo]] named {a.path!r}")
        results = [refresh.refresh(cfg, r) for r in repos]
        print(table(refresh.status(cfg))[1])
        if any(r["error"] for r in results):
            raise SystemExit(1)
        return
    if a.path is None or a.pr is None or a.sha is None:
        raise SystemExit(f"hk rules {a.action}: give the checkout, the PR number and its sha")
    if a.action == "verdict":
        raise SystemExit(verdicts.cmd_verdict(cfg, a.path, a.pr, a.sha))
    if a.verdict is None:
        raise SystemExit("hk rules record: give the verdict, no-veto or veto")
    try:
        print(verdicts.cmd_record(cfg, a.path, a.pr, a.sha, a.verdict))
    except ValueError as e:
        print(f"hk rules record: {e}", file=sys.stderr)
        raise SystemExit(2) from None


def cmd_msg_policy(a):
    from . import msgpolicy
    if a.action == "report":
        cfg, who = wall_cfg("hk msg-policy report")
        if cfg is None or not pools_mod.multi(cfg):
            return msgpolicy.report(a.days, as_json=a.json)
        if who.kind == "human":
            def by_pool(rows):      # every pool, in the config's order: a pool with no send still has mailboxes
                got = dict(pools_mod.groups(cfg, who, rows, lambda e: pools_mod.logged_pool(cfg, e)))
                return [(h, got.get(h, [])) for h in [f"[pool {p.name}]" for p in cfg.pools] + ["[no pool]"]]

            def sessions_of(heading):
                pool = heading[len("[pool "):-1] if heading.startswith("[pool ") else None
                return lambda s: pools_mod.pool_of(cfg, s) == pool
            return msgpolicy.report(a.days, as_json=a.json, group=by_pool, group_sessions=sessions_of)
        return msgpolicy.report(a.days, as_json=a.json,
                                keep=lambda e: bool(pools_mod.log_rows(cfg, who, [e])[0]),
                                keep_session=lambda s: bool(pools_mod.visible(cfg, who, [s],
                                                                              lambda x: pools_mod.pool_of(cfg, x))[0]))
    if a.action == "snippet":
        cfg = load(check_paths=False)
        print(msgpolicy.snippet(cfg.msg_policy, cfg.ui["language"]))
        return 0
    return msgpolicy.hook(sys.stdin)


def cmd_spawn_policy(a):
    from . import spawnpolicy
    if a.action == "report":
        cfg, who = wall_cfg("hk spawn-policy report")
        if cfg is None or not pools_mod.multi(cfg):
            return spawnpolicy.report(a.days, as_json=a.json)
        if who.kind == "human":
            return spawnpolicy.report(a.days, as_json=a.json,
                                      group=lambda rows: pools_mod.groups(cfg, who, rows,
                                                                          lambda e: pools_mod.logged_pool(cfg, e)))
        return spawnpolicy.report(a.days, as_json=a.json,
                                  keep=lambda e: bool(pools_mod.log_rows(cfg, who, [e])[0]))
    if a.action == "outcomes":
        cfg = load(check_paths=False)
        dirs, hidden = spend_view(cfg, None)
        return spawnpolicy.outcomes(cfg, a.days, agent=a.agent, as_json=a.json, dirs=dirs, hidden=hidden)
    return spawnpolicy.hook(sys.stdin)


def _min_int(low):
    def parse(text):
        try:
            value = int(text)
        except ValueError:
            raise argparse.ArgumentTypeError(f"{text!r} is not a whole number") from None
        if value < low:
            raise argparse.ArgumentTypeError(f"use {low} or more")
        return value
    return parse


def cmd_quality(a):
    from . import quality
    cfg = load(check_paths=False)
    if a.action == "report":
        if a.project or a.kind:
            a.quality_parser.error("report takes no positional arguments")
        projects, hidden = pools_mod.visible(cfg, pools_mod.caller(cfg), cfg.projects,
                                             lambda p: pools_mod.project_pools(cfg, p))
        return quality.report(cfg, days=a.days, weeks=a.weeks, as_json=a.json, projects=projects, hidden=hidden)
    if not a.project or not a.kind:
        a.quality_parser.error("note needs <project> <kind>")
    try:
        e = quality.note(a.project, a.kind, text=a.text, pr="" if a.pr is None else a.pr,
                         known=[p.name for p in cfg.projects])
    except quality.QualityError as err:
        print(str(err), file=sys.stderr)
        sys.exit(2)
    print(json.dumps(e, ensure_ascii=False))
    return 0


def cmd_audit(a):
    from . import audit
    cfg = load(check_paths=False)
    who = pools_mod.caller(cfg)
    dirs, _ = spend_view(cfg, None, who)
    projects, hidden = pools_mod.visible(cfg, who, cfg.projects, lambda p: pools_mod.project_pools(cfg, p))
    return audit.startup(cfg, days=a.days, as_json=a.json, dirs=dirs, projects=projects,
                         split=lambda rows: pools_mod.groups(cfg, who, rows, lambda r: pools_mod.project_pools(
                             cfg, cfg.project(r["project"]))),
                         hidden=pools_mod.hidden_line(hidden, "project"))


def cmd_lanes(a):
    from . import lane_lock, lanes
    cfg = config_mod.load(check_paths=False)
    lock_dir = cfg.lanes["lock_dir"]
    if a.action == "status":
        from . import lane_gates
        print(lanes.status(cfg, run_ps=lanes.run_ps))
        print("\n".join(lane_lock.status_lines(lock_dir, cfg.lanes["light_slots"],
                                                priority_prefixes=cfg.lanes["priority_prefixes"],
                                                yield_max_min=cfg.lanes["priority_yield_max_min"],
                                                extra=lane_gates.Gates(cfg.lanes).status_lines(lock_dir))))
    elif a.action == "release":
        n = lanes.release_all(cfg, run_ps=lanes.run_ps, setprio=lanes.os.setpriority)
        print(f"released {n} lane process(es) from background")
    elif a.action == "abort":
        label = a.as_label or lane_lock.owner_label(os.getpid(), os.environ, cfg.lanes["owner_env"])
        if a.lane == "light":
            ok, message = lane_lock.abort_light(lock_dir, label, cfg.lanes["light_slots"])
        else:
            ok, message = lane_lock.abort(lock_dir, label)
        print(message, file=sys.stdout if ok else sys.stderr)
        sys.exit(0 if ok else 1)
    else:
        from . import lane_gates
        command = a.command
        problem = ("nothing to run; pass the command after `--`" if not command
                   else "--owner needs a label" if a.owner is not None and not a.owner.strip()
                   else "--timeout-min must be a positive number" if a.timeout_min <= 0
                   else "--min-free-mb must be a positive number" if a.min_free_mb is not None and a.min_free_mb <= 0
                   else "")
        if problem:
            print(f"hk lanes run: {problem}", file=sys.stderr)
            sys.exit(2)
        env = dict(os.environ)
        if a.owner:
            env[lane_lock.OWNER_ENV] = a.owner
        label = lane_lock.owner_label(os.getpid(), env, cfg.lanes["owner_env"])
        sys.exit(lane_lock.run(command, lock_dir=lock_dir, label=label, timeout_min=a.timeout_min,
                               held_env=cfg.lanes["held_env"], env=env, lane=a.lane,
                               light_slots=cfg.lanes["light_slots"], light_held_env=cfg.lanes["light_held_env"],
                               priority_prefixes=cfg.lanes["priority_prefixes"],
                               yield_max_min=cfg.lanes["priority_yield_max_min"],
                               heavy_patterns=cfg.lanes["heavy_patterns"], gates=lane_gates.Gates(cfg.lanes),
                               min_free_mb=a.min_free_mb or 0))


def cmd_watch(a):
    from . import watch
    if a.action == "status":
        cfg = load_unwalled("hk watch status")
        who = pools_mod.caller(cfg)
        why = pools_mod.unknown_refusal(cfg, who, "hk watch status")
        if why:
            refuse(why)
        return watch.status(cfg, as_json=a.json, who=who)
    if not a.name:
        sys.exit("hk watch run: give the [[watch]] name")
    # check_paths=False, as the daemon: a missing project path must not make every run fail before its lock
    cfg = load_unwalled("hk watch run")
    who = pools_mod.caller(cfg)
    why = pools_mod.unknown_refusal(cfg, who, "hk watch run")
    if why:
        refuse(why)
    # A watch of another pool, or of a session that is not configured, is not told from a name that does not exist
    # (the daemon starts this without the caller's identity, so it is a person to the wall).
    walled = who.kind != "human" and pools_mod.multi(cfg)
    mine = [w for w in cfg.watches if not walled or watch.pool_of_watch(cfg, w) == who.pool]
    w = next((w for w in mine if w.name == a.name), None)
    if w is None:
        sys.exit(f"hk watch: no [[watch]] named {a.name!r}" + (f" in pool {who.pool}" if walled else ""))
    t0 = time.time()
    action = watch.run(w)["action"]
    st = watch.load_state(w.name) if action != "busy" else {}
    err = st.get("wake_error") if (st.get("last_attempt") or 0) >= t0 else None     # only a send of this run
    print(f"{action} (wake failed: {err})" if err else action)
    return 0


def cmd_repo_hygiene(a):
    from . import repohygiene
    cfg = load_unwalled(f"hk repo-hygiene {a.action}")
    who = pools_mod.caller(cfg)
    why = pools_mod.unknown_refusal(cfg, who, f"hk repo-hygiene {a.action}")
    if why:
        refuse(why)
    if a.action == "status":
        doc = repohygiene.status(cfg)
        print(json.dumps(doc, indent=2) if a.json else repohygiene.render_status(doc))
        return 0
    if not (a.dry_run or cfg.repo_hygiene["enabled"]):
        print("repo_hygiene is off: set enabled = true in [repo_hygiene], or look first with --dry-run")
        sys.exit(2)
    if not cfg.repo_hygiene["orgs"]:
        print("repo_hygiene.orgs is empty: nothing to check")
        sys.exit(2)
    # a real manual run by an agent of a pool delivers only where the wall allows (status and --dry-run send nothing)
    res = repohygiene.tick(cfg, dry_run=a.dry_run, force=True, caller=who.session if who.kind == "agent" else None)
    if a.json:
        print(json.dumps(res, indent=2))
        if res.get("busy"):
            sys.exit(2)
        return 0
    if res.get("busy"):
        print("another repo-hygiene pass is running (the daemon's, or another `hk repo-hygiene run`): nothing was read or sent; try again in a few minutes")
        sys.exit(2)
    for msg in res["sent"]:
        print(f"{'would send' if a.dry_run else 'sent'} to {msg['to']}:\n{msg['text']}\n")
    for to in res["walled"]:
        print(f"skipped {to}: it is in another pool than {who.session} (pool wall); the daemon sends it at its next pass")
    for owner in res["undelivered"]:
        print(f"nobody to receive the alarms for {owner or '(no owner)'}: the owner and `notify` are not running"
              + ("; they are sent when one of them runs" if not a.dry_run else ""))
    print(f"{res['repos']} repos, {res['failed']} failed" + (f" ({', '.join(res['skipped'])})" if res["skipped"] else "")
          + (f", {len(res['sent'])} message(s) would be sent (dry run: nothing sent, no state written)" if a.dry_run
             else f", {len(res['sent'])} message(s)")
          + (f", {len(res['undelivered'])} owner(s) with nobody to receive" if res["undelivered"] else ""))
    return 0


def _age(minutes):
    return f"{minutes}m" if minutes < 120 else f"{minutes // 60}h" if minutes < 48 * 60 else f"{minutes // 1440}d"


def _span(seconds):
    if seconds is None:
        return "-"
    return f"{seconds:.0f}s" if seconds < 120 else f"{seconds / 60:.0f}m" if seconds < 7200 else f"{seconds / 3600:.1f}h"


def _table(head, body):
    widths = [max(len(str(r[i])) for r in [head, *body]) for i in range(len(head))]
    return ["  ".join(str(c).ljust(w) for c, w in zip(r, widths, strict=True)).rstrip() for r in [head, *body]]


def _alarm_by(who):
    """Who acknowledges: the calling pane's agent, its session when Herdr does not name it, or `person`."""
    if who.kind == "human":
        return "person"
    from . import inbox
    here = inbox.whoami(timeout=5)
    return here[1] if here else (who.session or "agent")


def cmd_alarms(a):
    from . import alarmbridge as ab, compact, repohygiene
    what = f"hk alarms {a.action}"
    cfg = load_unwalled(what)
    who = pools_mod.caller(cfg)
    why = pools_mod.unknown_refusal(cfg, who, what)
    if why:
        refuse(why)

    def pools_of(rec):
        return ab.alarm_pools(cfg, rec)

    if a.action == "list":
        rows, hidden = pools_mod.visible(cfg, who, ab.rows(cfg), pools_of)
        if a.json:
            print(json.dumps(rows, indent=2))
        elif not rows:
            print("no open alarms")
        else:
            body = [(r["key"], r["owner"] or "-", _age(r["age_min"]),
                     r["state"] + (f" ({'; '.join(r['blocked'])})" if r["blocked"] else ""), r["recurrences"]) for r in rows]
            print("\n".join(_table(("KEY", "OWNER", "AGE", "STATE", "RECUR"), body)))
        if hidden:
            print(pools_mod.hidden_line(hidden, "alarm"), file=sys.stderr if a.json else sys.stdout)
        return 0
    if a.action == "report":
        if a.days < 1:
            print("--days must be at least 1")
            sys.exit(2)
        doc = ab.report(cfg, days=a.days, who=who)
        if a.json:
            print(json.dumps(doc, indent=2))
            return 0

        def cells(d):
            return (d["alarms"], f"{d['reacted']['n']} / {_span(d['reacted']['median_s'])} / {_span(d['reacted']['max_s'])}",
                    f"{d['fixed']['n']} / {_span(d['fixed']['median_s'])} / {_span(d['fixed']['max_s'])}",
                    d["escalated"], d["recurrences"], d["backlog"], d["stale"])
        print(f"last {a.days} day(s): {doc['alarms']} alarm(s), {doc['escalated']} escalated, {doc['recurrences']} "
              f"recurrence(s), {doc['backlog']} backlog, {doc['stale']} stale"
              + (f", {doc['reescalated']} re-escalated" if doc["reescalated"] else ""))
        print(f"reaction: n {doc['reacted']['n']}, median {_span(doc['reacted']['median_s'])}, max "
              f"{_span(doc['reacted']['max_s'])}; fix: n {doc['fixed']['n']}, median {_span(doc['fixed']['median_s'])}, "
              f"max {_span(doc['fixed']['max_s'])} (backlog and stale alarms left out)")
        if doc["went_offline"] or doc["offline"]:
            now_off = "".join(f", now since {compact.iso(since)} (probe {name})" for name, since in doc["offline"].items())
            print(f"machine offline: {doc['went_offline']} time(s){now_off}")
        if doc["owners"]:
            print("\n".join(_table(("OWNER", "ALARMS", "REACTED n/median/max", "FIXED n/median/max", "ESCALATED", "RECUR",
                                     "BACKLOG", "STALE"), [(o, *cells(d)) for o, d in doc["owners"].items()])))
        if doc["hidden"]:
            print(pools_mod.hidden_line(doc["hidden"], "alarm"))
        return 0
    if a.action == "ack":
        if not a.key:
            print("hk alarms ack needs the KEY of an alarm (hk alarms list)")
            sys.exit(2)
        rec = ab.current_state(ab.state_path()).get("alarms", {})
        rec = rec.get(a.key) if isinstance(rec, dict) else None
        if not isinstance(rec, dict) or not pools_mod.visible(cfg, who, [rec], pools_of)[0]:
            print(f"unknown alarm {a.key}")
            sys.exit(2)
        got = ab.ack(cfg, a.key, _alarm_by(who), wait=ab.ACK_WAIT)
        if got == "unknown":
            print(f"unknown alarm {a.key}")
            sys.exit(2)
        if got == "busy":
            print(f"busy: an alarm-bridge pass held the state file for {ab.ACK_WAIT:.0f}s; nothing was recorded, try again")
            sys.exit(2)
        if got == "unwritable":
            print("the alarm-bridge state file could not be written; nothing was recorded")
            sys.exit(2)
        hours = cfg.alarm_bridge["reescalate_hours"]
        later = f"; while it stays open, notify hears of it again every {hours} h" if hours else ""
        print({"acked": f"acked {a.key}: no more rewakes or escalation for it{later}",
               "already": f"{a.key} already had a reaction: nothing changed",
               "fixed": f"{a.key} is fixed or ended: nothing to ack"}[got])
        return 0
    if not a.dry_run:
        print("the daemon makes the real passes; use --dry-run")
        sys.exit(2)
    if not ab.orgs_of(cfg):
        print("alarm_bridge.orgs and repo_hygiene.orgs are empty: nothing to read")
        sys.exit(2)
    res = ab.tick(cfg, dry_run=True, with_schedule=a.with_schedule)
    sent, hidden_sent = pools_mod.visible(cfg, who, res["sent"], lambda m: pools_mod.pool_of(cfg, m["to"].split("/", 1)[0]))
    blocked, hidden_blocked = pools_mod.visible(cfg, who, res["blocked"], lambda b: pools_of({"owner": b["agent"]}))
    dropped, hidden_dropped = pools_mod.visible(cfg, who, res["dropped"], lambda d: pools_of({"owner": d["agent"]}))
    failed = res["failed"] if who.kind == "human" or not pools_mod.multi(cfg) else []
    probed, _ = pools_mod.visible(cfg, who, res["probes"], lambda p: pools_of({"owner": p["agent"]}))
    origins = repohygiene.project_origins(cfg) if res["no_main_job"] else {}
    unnamed, _ = pools_mod.visible(cfg, who, res["no_main_job"],      # an agent needs its own names to write the entries
                                   lambda w: ab.repo_pool(cfg, *w.split(":", 1), origins))
    if a.json:
        print(json.dumps({**res, "sent": sent, "blocked": blocked, "dropped": dropped, "failed": failed,
                          "no_main_job": unnamed, "probes": probed,
                          "hidden": hidden_sent + hidden_blocked + hidden_dropped}, indent=2))
        return 0
    for msg in sent:
        print(f"would send to {msg['to']}:\n{msg['text']}\n")
    for p in probed:
        print(f"probe {p['name']}: {p['reading']}")
    for b in blocked:
        print(f"blocked {b['key']} ({b['what']}): {b['reason']}")
    for d in dropped:
        print(f"would drop {d['key']}: {d['reason']}")
    for f in failed:
        print(f"failed: {f}")
    if unnamed:
        print("workflows with no recognised main job:\n" + "\n".join(f"  {w}" for w in unnamed))
    print(f"{len(sent)} message(s) would be sent, {len(blocked)} delivery(ies) blocked, {len(res['failed'])} read(s) "
          "failed (dry run: nothing sent, no state written)")
    for n, noun in ((hidden_sent, "message"), (hidden_blocked + hidden_dropped, "alarm")):
        if n:
            print(pools_mod.hidden_line(n, noun))
    return 0


def cmd_crons(a):
    from . import cronwarn
    return cronwarn.hook()


def cmd_priorities(a):
    from . import priorities
    if a.action == "hook":
        return priorities.hook()
    rc = priorities.show(a.target, a.full)
    if rc:
        sys.exit(rc)
    return 0


def cmd_inbox(a):
    from . import inbox
    if a.action == "hook":
        return inbox.hook()
    try:
        if a.action == "send":
            if not a.to or not a.text:
                sys.exit("usage: hk inbox send <agent|session/agent> [--wake] [--queue] [--from NAME] [--as SESSION/AGENT] <text…|->")
            body = sys.stdin.read() if a.text == ["-"] else " ".join(a.text)
            msg, err = inbox.send(a.to, body, sender=a.from_, wake=a.wake, lang=inbox.language(), queue=a.queue,
                                  as_=a.as_)
            if err:
                print(f"saved {msg['id']} for {msg['to']}, but the wake failed ({err}); "
                      "it is read at the recipient's next turn", file=sys.stderr)
                sys.exit(1)
            if msg.get("clearing"):
                print(f"saved {msg['id']} for {msg['to']}; not woken: its pane is being cleared. It arrives after the "
                      "resume; do not send it again")
                return 0
            if msg.get("held"):
                print(f"saved {msg['id']} for {msg['to']}; not woken: unsent text in its input box. It arrives with "
                      "the next prompt typed there, or when the box is empty; do not send it again")
                return 0
            print(f"{'sent and woke' if a.wake else 'queued for'} {msg['to']} ({msg['id']})")
            return 0
        if a.action == "read":
            return inbox.read(a.as_, peek=a.peek, as_json=a.json)
        return inbox.listing(as_json=a.json)
    except inbox.Refused as e:
        print(e if str(e).startswith("hk inbox") else f"hk inbox: {e}", file=sys.stderr)       # the wall's text has its own
        sys.exit(3)
    except inbox.InboxError as e:
        sys.exit(f"hk inbox: {e}")


def handoff_session(cfg, who, token, what="hk handoff"):
    """The session a `hk handoff` form names. A person and one pool: `resolve_session` (its error lists the sessions). An
    agent on several pools: a session of its own pool only; `all`, a session of another pool and one that is not
    configured are one refusal that names the caller's pool and nothing else."""
    if who is None:
        return resolve_session(cfg, token)
    if token == "all":
        refuse_session(what, who)
    return wall_targets(cfg, what, token, who=who)[0]


def handoff_switch_wall(cfg, what):
    """`abort` and `--run` are not walled by a session name: the ABORT flag is one switch for every pool and `--run`
    is a side door past the session checks. An agent on a config with more than one pool is refused (exit 3, one line,
    its own pool only, nothing written); a person and one pool are not."""
    who = wall_who(cfg, "hk handoff")       # an unknown caller is refused here
    if who is not None:
        refuse(f"hk handoff {what}: " + ("the abort flag is one switch for every pool, so a person sets it from a plain "
                                         "terminal" if what == "abort" else "the detached run of a plan is started by "
                                         "`hk handoff` itself, a person runs it from a plain terminal")
               + f"; caller: an agent of pool {who.pool} (pools are walls, see profile.pool in the config)")


def cmd_handoff(a):
    from . import handoff
    if pools_mod.caller(None).kind != "human":
        try:
            config_mod.load(check_paths=False)
        except ConfigError:
            # a config that does not load: a person, or an agent of a config that provably holds no pool but `default`,
            # gets the config error as before; any other agent is refused before any effect, with no config text
            if not config_mod.lone_default_pool():
                refuse("hk handoff: the config does not load, so the pool wall cannot be checked for an agent; "
                       "run it in a plain terminal, or fix the config (hk doctor)")
    if a.run:       # the detached run of a plan that was already checked; started by the CLI, a person's environment
        if pools_mod.caller(None).kind != "human":
            handoff_switch_wall(load(check_paths=False), "--run")
        sys.stdout.reconfigure(line_buffering=True)
        sys.exit(0 if handoff.run_file(load(check_paths=False), a.run) else 1)
    resuming = a.src in ("resume", "abandon") and a.dst
    if a.src == "abort" and not a.dst:
        if pools_mod.caller(None).kind != "human":          # a person needs no config; an agent needs the wall's
            handoff_switch_wall(load(check_paths=False), "abort")
        sys.exit(0 if handoff.abort() else 1)
    if not resuming:
        if not a.src or not a.dst:
            sys.exit("usage: hk handoff <from> <to> [--agents a,b] [--dry-run] [--wait-minutes N] [--keep-layout]"
                     " [--no-start] | hk handoff resume <to> [--dry-run] | hk handoff abandon <to> | hk handoff abort")
        if a.wait_minutes <= 0:
            sys.exit("hk handoff: --wait-minutes must be a positive number")
    cfg = load(check_paths=False)
    who = wall_who(cfg, "hk handoff")     # an unknown caller is refused here; an agent on several pools is walled below
    if resuming:
        name = handoff_session(cfg, who, a.dst).name
        if a.src == "resume":
            sys.exit(0 if handoff.resume_parked(cfg, name, a.dry_run) else 1)
        sys.exit(0 if handoff.abandon(cfg, name) else 1)
    agents = {n.strip() for n in a.agents.split(",") if n.strip()} if a.agents else None
    src, dst = handoff_session(cfg, who, a.src), handoff_session(cfg, who, a.dst)
    ok = handoff.handoff(cfg, src, dst, agents, a.dry_run, a.wait_minutes, a.keep_layout, a.no_start)
    sys.exit(0 if ok else 1)


MIGRATE_USAGE = ("usage: hk migrate <from> <to> (--agents a,b | --project p,q | --all) [--dry-run] "
                 "[--wait-minutes N]\n"
                 "       hk migrate status [--json]\n"
                 "       hk migrate (--settle | --undo) <from> [--agents a,b] [--force]")


def cmd_migrate(a):
    from . import migrate
    if pools_mod.caller(None).kind != "human":
        try:
            config_mod.load(check_paths=False)
        except ConfigError:
            if not config_mod.lone_default_pool():
                refuse("hk migrate: the config does not load, so the pool wall cannot be checked for an agent; "
                       "run it in a plain terminal, or fix the config (hk doctor)")
    if a.settle or a.undo or (a.src == "status" and not a.dst):
        return migrate_ledger_command(a)
    chosen = [k for k in ("agents", "project", "all") if getattr(a, k) not in (None, False)]
    if not a.src or not a.dst or len(chosen) != 1 or a.force or a.json:
        sys.exit(MIGRATE_USAGE)
    if a.wait_minutes <= 0:
        sys.exit("hk migrate: --wait-minutes must be a positive number")
    cfg = load(check_paths=False)
    who = wall_who(cfg, "hk migrate")      # an unknown caller is refused here; an agent on several pools is walled below
    names = frozenset(n.strip() for n in (a.agents or a.project or "").split(",") if n.strip())
    selector = migrate.Selector(chosen[0], names)
    src, dst = handoff_session(cfg, who, a.src, "hk migrate"), handoff_session(cfg, who, a.dst, "hk migrate")
    sys.exit(0 if migrate.migrate(cfg, src, dst, selector, a.dry_run, a.wait_minutes) else 1)


def migrate_ledger_command(a):
    """`hk migrate status [--json]` and `hk migrate --settle|--undo <from> [--agents a,b] [--force]`: the moved-out ledger in
    use. Both go through the pool wall before anything is read: an unknown caller on several pools gets exit 3, an agent
    reaches the sessions and the rows of its own pool only."""
    from . import migrate
    if a.settle and a.undo:
        sys.exit(MIGRATE_USAGE)
    if not (a.settle or a.undo):                                    # status: a read-only view
        if a.agents or a.project or a.all or a.dry_run or a.force:
            sys.exit(MIGRATE_USAGE)
        cfg = load(check_paths=False)
        who = pools_mod.caller(cfg)
        if why := pools_mod.unknown_refusal(cfg, who, "hk migrate"):
            refuse(why)
        sys.exit(migrate.status(cfg, who, a.json))
    names = {n.strip() for n in a.agents.split(",") if n.strip()} if a.agents is not None else None
    if a.src or a.dst or a.project or a.all or a.dry_run or a.json or (names is not None and not names):
        sys.exit(MIGRATE_USAGE)
    cfg = load(check_paths=False)
    who = wall_who(cfg, "hk migrate")      # an unknown caller is refused here, before any read
    src = handoff_session(cfg, who, a.settle or a.undo, "hk migrate")
    sys.exit(0 if migrate.conclude(cfg, src, names, undo=bool(a.undo), force=a.force) else 1)


def cmd_restart_precheck(a):
    from . import prechecks
    specs = load(check_paths=False).restart["prechecks"]
    if a.check not in specs:
        sys.exit(f"hk restart-precheck: unknown check {a.check!r}; known: {', '.join(sorted(specs)) or 'none'}"
                 " (define one as [restart.prechecks.<name>]; example: docs/examples/restart-prechecks.toml)")
    ok, why = prechecks.run(specs, a.check, a.dir, timeout=a.timeout)
    print(why)
    sys.exit(0 if ok else 1)


def cmd_ci(a):
    from .ciview import tui
    sys.exit(tui.run(load(check_paths=False), once=a.once, as_json=a.json))


def cmd_context(a):
    from . import context
    cfg = load(check_paths=False)
    here = herdr.current_session()
    if a.session:
        sessions = sessions_arg(cfg, a.session)
    elif not a.all and here and cfg.session(here):
        sessions = [cfg.session(here)]
    else:
        sessions = list(cfg.sessions)
    who, shown, hidden = wall_sessions(cfg, sessions)
    context.run(cfg, shown, as_json=a.json, watch=a.watch, all_sessions=len(sessions) == len(cfg.sessions) > 1,
                split=lambda rows: pools_mod.groups(cfg, who, rows, lambda r: pools_mod.pool_of(cfg, r["session"])),
                hidden=hidden)


def cmd_projects(a):
    from .config import pane_agents
    cfg = load(check_paths=False)
    who = pools_mod.caller(cfg)
    shown, hidden = pools_mod.visible(cfg, who, cfg.projects, lambda p: pools_mod.project_pools(cfg, p))
    if a.names:         # for completion: filtered, never a heading or a hidden line
        print("\n".join(p.name for p in shown if not p.builtin))
        return
    if not cfg.projects:
        print("no projects yet — add one with: hk add <path>")
    for heading, group in pools_mod.groups(cfg, who, shown, lambda p: pools_mod.project_pools(cfg, p)):
        if heading:
            print(heading)
        for p in group:
            agents = ", ".join(n for n, _ in pane_agents(p, max(p.pane_count, len(p.agents)))) if p.agent != "none" else "-"
            print(f"{p.name:24} {p.agent:8} agents: {agents:30} {configfile.tilde(p.path)}")
    if hidden:
        print(pools_mod.hidden_line(hidden, "project"))


def trust_target(target):
    """(project name or "", folder) for `hk trust` / `hk untrust`: a configured project's name, else a path."""
    cfg = None
    try:
        cfg = config_mod.load(check_paths=False)
    except ConfigError:
        pass
    if target and cfg and cfg.project(target) and not cfg.project(target).builtin:
        return target, Path(cfg.project(target).path)
    path = Path(target or ".").expanduser()
    if not path.is_dir():
        known = ", ".join(p.name for p in cfg.projects if not p.builtin) if cfg else ""
        sys.exit(f"{target!r} is neither a configured project nor a folder" + (f"; projects: {known}" if known else ""))
    path = path.resolve()
    name = next((p.name for p in cfg.projects if Path(p.path).resolve() == path), "") if cfg else ""
    return name, path


def cmd_trust(a):
    import json
    from . import projectfiles as pf_mod
    if a.list:
        # A trusted folder is a project, and a project has pools (the sessions that run it); a folder that is no
        # configured project is a person's only. A config that does not load: wall_cfg (everything or exit 3).
        cfg, who = wall_cfg("hk trust --list")
        store = pf_mod.load_store()
        owners = {}
        if cfg is not None:
            owners = {str(Path(p.path).resolve()): pools_mod.project_pools(cfg, p) for p in cfg.projects if not p.builtin}
        rows = sorted(store.items())

        def folder_pools(row):
            return owners.get(str(Path(row[0]).resolve()))
        shown, hidden = pools_mod.visible(cfg, who, rows, folder_pools) if cfg is not None else (rows, 0)
        if not store:
            print("no trusted project folders")
        for heading, group in (pools_mod.groups(cfg, who, shown, folder_pools) if cfg is not None else [(None, shown)]):
            if heading:
                print(heading)
            for k, rec in group:
                pf = pf_mod.read(k)
                now = ("missing" if not pf.found else "invalid" if pf.problems
                       else "trusted" if pf.digest == rec["sha256"] else "changed since trust")
                level = pf_mod.policy_mod.Policy.from_record(rec).describe().replace(" (at trust time)", "")
                print(f"{configfile.tilde(k):50} {now:20} {rec.get('trusted_at', '')}  level {level}")
        print(f"\n(stored in {configfile.tilde(pf_mod.trust_path())})")
        if hidden:
            print(pools_mod.hidden_line(hidden, "trusted folder"))
        return
    store = pf_mod.load_store()
    name, folder = trust_target(a.target)
    pf = pf_mod.read(folder)
    if not pf.found:
        sys.exit(f"{folder}: no {pf_mod.DIR}/config.toml or {pf_mod.DIR}/config.local.toml; nothing to trust")
    if pf.problems:
        sys.exit(f"{folder}: cannot trust, fix the project files first:\n" + "\n".join(f"  - {p}" for p in pf.problems))
    from . import layers
    path = config_mod.config_path()
    user = layers.read(path, config_mod.machine_path(path), config_mod.SCHEMA_VERSION, project_files=False)
    pol = user.trust.policy("project", folder)
    simulated = pf_mod.trust(pf, dict(store), pol=pol)
    state = None
    if name:          # as the config would read it with this trust: the user's layers, then this project
        _, states, _ = pf_mod.collect(user.raw, store=simulated, settings=user.trust)
        state = next((st for st in states if st.name == name), None)
    if state is None:
        _, state = pf_mod.layers_for(folder.name, folder, {}, simulated, pol=pol)
    values = {f"{label}:{pf_mod.shown(k)}": v for label, _, data in pf.files for k, v in data.items()}
    print(f"{'would trust' if a.dry_run else 'trusting'} {folder}" + (f" (project {name})" if name else "")
          + f"\n  sha256 {pf.digest}\n  level  {pol.describe()}  (what these files may set; [[trust.source]] in "
          "your config changes it, and a wider level later needs hk trust again)")
    for f in state.files:
        print(f"  file   {configfile.tilde(f)}")
    if state.applied:
        print("  applied after trust (read them: commands run on this machine, prompts are sent to agents):")
        for k in state.applied:
            print(f"    {k} = {json.dumps(values.get(k), ensure_ascii=False)}")
    if state.ignored:
        print("  ignored, never applied:")
        for k, why in state.ignored:
            print(f"    {k}: {why}")
    if state.conflicts:
        print("  conflicts with your config: these project files would be SKIPPED as a whole (your values stay)"
              " until the conflict is resolved:")
        for c in state.conflicts:
            print(f"    {c}")
    if state.requires:
        print(f"  requires (report only, not installed): {json.dumps(state.requires, ensure_ascii=False)}")
    if not name:
        print("  note: this folder is not a project in your config; trust takes effect once it is (hk add)")
    if a.dry_run:
        return
    try:
        pf_mod.save_store(pf_mod.trust(pf, store, pol=pol))
    except OSError as e:
        sys.exit(f"hk trust: {e}")
    print(f"stored in {configfile.tilde(pf_mod.trust_path())}; any change of these files needs hk trust again"
          f"\nundo: hk untrust {shlex.quote(name or str(folder))}")


def cmd_untrust(a):
    from . import projectfiles as pf_mod
    store = pf_mod.load_store()
    name, folder = trust_target(a.target)
    k = pf_mod.key(folder)
    if k not in store:
        main = pf_mod.main_checkout(folder)
        hint = (f"; a worktree inherits trust from its main checkout: hk untrust {shlex.quote(str(main))}"
                if main is not None and pf_mod.key(main) in store else "")
        sys.exit(f"{folder} is not trusted{hint}")
    pf_mod.trust_mod.forget(store, folder)
    try:
        pf_mod.save_store(store)
    except OSError as e:
        sys.exit(f"hk untrust: {e}")
    print(f"untrusted {folder}: its active keys are no longer applied (hk up to sync running sessions)")


def cmd_add(a):
    cfg = load(check_paths=False)
    path = Path(a.path or ".").expanduser().resolve()
    if not path.is_dir():
        sys.exit(f"{path} is not a folder")
    name = a.name or slug(path.name)
    if not config_mod.NAME_RE.fullmatch(name):
        sys.exit(f"invalid project name {name!r}; pass --name (lowercase letters, digits, - and _)")
    if cfg.project(name):
        sys.exit(f"project {name!r} already exists (choose another with --name)")
    if any(Path(p.path) == path for p in cfg.projects):
        sys.exit(f"{path} is already a project")
    tabs = [(a.tab, a.command)] if a.command else []
    configfile.append_project(cfg.path, name=name, path=str(path), agents=[a.agent_name] if a.agent_name else None,
                              agent=a.agent, tabs=tabs)
    print(f"added project {name!r} ({configfile.tilde(path)}) to {configfile.tilde(cfg.path)}")
    sync_running(load(check_paths=False), start=[name] if a.start else [], what="start" if a.start else "")


def cmd_remove(a):
    cfg = load(check_paths=False)
    if not cfg.exists or not configfile.remove_project(cfg.path, a.name):
        sys.exit(f"no project {a.name!r} in {cfg.path}")
    print(f"removed project {a.name!r} (its open workspaces stay until you close them: ctrl+b then x on the workspace)")


ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _profile_row(cfg, prof):
    return {"name": prof.name, "pool": prof.pool, "config_dir": config_mod.expand(prof.cdir) if prof.has_claude else "-",
            "sessions": [s.name for s in cfg.sessions if s.profile == prof.name], "implicit": prof.implicit}


def provider_rows(cfg, prof):
    """One row per kind of the profile for `hk profile show`: its folder, the CLI's version (None: not found), the
    tier and the capabilities that are on, and why each other one is off. Nothing here holds an env value."""
    rows = []
    for kind in prof.kinds:
        adapter = providers.get(kind)
        homes = providers.profile_homes(cfg, prof, kind)
        found = adapter.probe(homes[0]) if homes else adapter.probe(None)
        rows.append({"kind": kind, "home": str(homes[0]) if homes else "-", "cli": providers.cli_version(kind),
                     "tier": providers.tier(found.caps), "caps": [c for c in providers.CAPS if c in found.caps],
                     "off": {c: found.reasons.get(c, "off") for c in providers.CAPS if c not in found.caps}})
    return rows


def cmd_profile(a):
    """hk profile list|show|add. None of these can change the pool of a profile that exists."""
    if a.action != "list" and not a.name:
        sys.exit(f"hk profile {a.action}: name the profile")
    cfg = load(check_paths=False)
    who = pools_mod.caller(cfg)
    shown, hidden = pools_mod.visible(cfg, who, cfg.profiles, lambda p: p.pool)
    if a.action == "list":
        rows = [_profile_row(cfg, p) for p in shown]
        if a.json:
            print(json.dumps(rows, indent=2))
            if hidden:      # the list keeps its shape: the count goes to stderr, stdout stays valid JSON
                print(pools_mod.hidden_line(hidden, "profile"), file=sys.stderr)
            return
        width = max([4] + [len(r["name"]) for r in rows]) + 2
        pwidth = max([4] + [len(r["pool"]) for r in rows]) + 2
        dwidth = max([10] + [len(r["config_dir"]) for r in rows]) + 2
        print(f"{'name':{width}}{'pool':{pwidth}}{'config dir':{dwidth}}sessions")
        for r in rows:
            print(f"{r['name']:{width}}{r['pool']:{pwidth}}{r['config_dir']:{dwidth}}"
                  f"{','.join(r['sessions']) or '-'}{'  (implicit)' if r['implicit'] else ''}")
        if hidden:
            print(pools_mod.hidden_line(hidden, "profile"))
        return
    if a.action == "show":
        prof = cfg.profile(a.name)
        if prof is None or prof not in shown:
            sys.exit(f"no profile {a.name!r}; configured: {', '.join(p.name for p in shown) or '(none)'}")
        row = {**_profile_row(cfg, prof), "env_keys": sorted(prof.env)}      # values stay out of the output
        rows = provider_rows(cfg, prof) if any(k in providers.OTHERS for k in prof.kinds) else []
        if rows:
            row["providers"] = rows
        if a.json:
            print(json.dumps(row, indent=2))
            return
        print(f"profile    {row['name']}{'  (implicit: no [[profile]] table, made from its sessions)' if row['implicit'] else ''}")
        print(f"pool       {row['pool']}")
        print(f"config dir {row['config_dir']}")
        print(f"sessions   {', '.join(row['sessions']) or '-'}")
        print(f"env keys   {', '.join(row['env_keys']) or '-'}")
        for r in rows:
            off = "; ".join(f"{c} ({why})" for c, why in r["off"].items())
            print(f"provider   {r['kind']}  home {r['home']}  cli {r['cli'] or 'not found'}  tier {r['tier']}  "
                  f"caps {','.join(r['caps'])}" + (f"  off: {off}" if off else ""))
        return
    why = pools_mod.pool_wall(cfg, who, a.pool or config_mod.DEFAULT_POOL, "hk profile add")
    if why:
        print(why, file=sys.stderr)
        sys.exit(3)
    profile_add(a, cfg)


def profile_add(a, cfg):
    name = a.name
    if not config_mod.SESSION_RE.fullmatch(name):
        sys.exit(f"invalid profile name {name!r}: letters, digits, '.', '-' and '_'")
    if cfg.profile(name):
        sys.exit(f"profile {name!r} already exists" + (" (an implicit one, made from its sessions)"
                                                       if cfg.profile(name).implicit else ""))
    if a.pool is not None and not config_mod.NAME_RE.fullmatch(a.pool):
        sys.exit(f"invalid pool name {a.pool!r}: lowercase letters, digits, - and _, starting with a letter (max 30)")
    env = {}
    for item in a.env:
        key, eq, value = item.partition("=")
        if not eq:
            sys.exit("--env: use KEY=VALUE")             # the item is never echoed: a value may be a secret
        if not ENV_KEY_RE.match(key):
            sys.exit(f"--env: invalid environment key {key!r}")
        if key in env:
            sys.exit(f"--env {key}: given more than once")
        if key == "CLAUDE_CONFIG_DIR" and not value.strip():
            sys.exit("--env CLAUDE_CONFIG_DIR: use a folder path")
        env[key] = value
    pool = a.pool or config_mod.DEFAULT_POOL
    who = pools_mod.caller(cfg)
    if who.kind != "human" and pools_mod.multi(cfg):
        # a profile takes the sessions that run in its config folder without a profile of their own: an agent may not
        # move a session of another pool that way
        key = config_mod.dir_key(config_mod.expand_env(env).get("CLAUDE_CONFIG_DIR") or "~/.claude")
        taken = [s.name for s in cfg.sessions if cfg.profile(s.profile) and cfg.profile(s.profile).implicit and cfg.profile(s.profile).has_claude
                 and config_mod.dir_key(cfg.profile(s.profile).cdir) == key and pools_mod.pool_of(cfg, s.name) != who.pool]
        if taken:
            print(f"hk profile add: its config folder is the one of session {', '.join(taken)}, which is in another "
                  "pool than yours; adding the profile would move it; pools are walls", file=sys.stderr)
            sys.exit(3)
    path = cfg.path
    before = path.read_bytes() if path.exists() else None

    def restore():
        try:
            if before is None:
                path.unlink(missing_ok=True)
            else:
                path.write_bytes(before)
        except OSError:
            pass                                    # best effort: the write that failed left the file as it was

    try:
        backup = config_mod.backup(path) if before is not None else None
        configfile.append_profile(path, name=name, pool=a.pool, env=env)
    except OSError as e:
        restore()
        sys.exit(f"hk profile add: cannot write {path} ({e.strerror or type(e).__name__}); nothing changed")
    try:
        new = config_mod.load(check_paths=False)
    except ConfigError as e:                    # e.g. the config folder is another profile's: leave the file as it was
        restore()
        sys.exit(f"hk profile add: the result would not load; nothing changed\n{e}")
    print(f"added profile {name!r} (pool {pool}) to {configfile.tilde(path)}")
    if backup:
        print(f"backup: {backup}\nundo:   cp {shlex.quote(str(backup))} {shlex.quote(str(path))}")
    if cfg.pool(pool) is None:
        print(f"note: this creates pool {pool!r}; moving a profile that already has state into a pool other than "
              f"default needs `hk pool adopt {name}` (a plan first, then --apply)")
    moved = [(s.name, pools_mod.pool_of(cfg, s.name), pools_mod.pool_of(new, s.name)) for s in cfg.sessions]
    moved = [(n, was, now) for n, was, now in moved if was != now]
    if moved:                                   # the new profile took the config folder of sessions that were elsewhere
        print("note: these sessions use the config folder of the new profile, so they change pool: "
              + ", ".join(f"{n} ({was} -> {now})" for n, was, now in moved))


def cmd_pool_adopt(cfg, a):
    """`hk pool adopt <profile> [--apply | --resume JOURNAL | --undo JOURNAL]`: the plan to move the profile's state into
    its pool's tree (nothing moves without --apply; --apply backs up first, journals, and deletes nothing; a failure
    rolls back; --resume finishes an interrupted run and --undo puts a run back, both by the journal --apply printed)."""
    from . import pooladopt
    if not a.profile:
        sys.exit("usage: hk pool adopt <profile> [--apply | --resume JOURNAL | --undo JOURNAL [--force-journal]]")
    if sum(map(bool, (a.apply, a.resume, a.undo))) > 1:
        sys.exit("hk pool adopt: --apply, --resume and --undo are separate runs; give one")
    if a.force_journal and not a.undo:
        sys.exit("usage: hk pool adopt <profile> --undo JOURNAL --force-journal (--force-journal is valid only with --undo)")
    prof = cfg.profile(a.profile)
    who = pools_mod.caller(cfg)
    if who.kind != "human" and pools_mod.multi(cfg):
        # One answer for a profile that does not exist and for one of another pool, naming neither (the exit code and the
        # profile list would tell an agent which names exist); an agent of no known pool is refused before the lookup.
        why = pools_mod.unknown_refusal(cfg, who, "hk pool adopt")
        wall = (f"hk pool adopt: no such profile in pool {who.pool} ({who.session}); pools are walls, "
                "change profile.pool in the config to move a profile")
        if not why and (prof is None or prof.pool != who.pool):
            why = wall
        if why:
            refuse(why)
    if a.resume or a.undo:
        journal = Path(a.resume or a.undo).expanduser()
        if who.kind != "human" and pools_mod.multi(cfg):
            # a journal of another profile or pool is as unknown as a profile of another pool: refused before the journal
            # is read any further, so no text of it (names, paths, commands) reaches an agent; an unreadable one falls
            # through to the read below, whose message names only the path the caller gave
            head = pooladopt.journal_header(journal)
            if head is not None and head != (a.profile, who.pool):
                refuse(wall)
        try:
            data = pooladopt.read_journal(journal, a.profile, prof.pool if prof else None)
            if data["profile"] != a.profile:
                raise pooladopt.AdoptError(f"hk pool adopt: the journal {journal} is of profile {data['profile']}, "
                                           f"not {a.profile}")
            done = pooladopt.resume(journal) if a.resume else pooladopt.undo(journal, force=a.force_journal)
        except (OSError, pooladopt.AdoptError) as e:        # an OSError names the journal: that is what to run again
            sys.exit(f"hk pool adopt: {e} (journal {journal}; run the same command again)" if isinstance(e, OSError)
                     else str(e))
        try:
            kept = pooladopt.read_journal(journal, a.profile).get("kept", []) if a.undo else []
        except (OSError, pooladopt.AdoptError) as e:        # the undo is done: a retry would only answer "already undone"
            sys.exit(f"hk pool adopt {a.profile}: undone, {len(done)} file(s) moved, but the journal {journal} could not be "
                     f"read again ({e}); the files left where they are (changed since the move) are not listed")
        print(f"hk pool adopt {a.profile}: {'resumed' if a.resume else 'undone'}, {len(done)} file(s) moved "
              f"(journal {journal})")
        for left in kept:
            print(f"  left where they are (changed since the move; the journal is closed): {left}")
        return
    try:
        moves = pooladopt.adopt(cfg, a.profile, apply=a.apply)
    except (OSError, pooladopt.AdoptError) as e:
        sys.exit(f"hk pool adopt: {e}" if isinstance(e, OSError) else str(e))
    prof = cfg.profile(a.profile)
    if moves.journal:
        print(f"journal: {moves.journal}")
    if not moves:
        print(f"hk pool adopt {a.profile}: nothing to move; " + ("what is left in the old place is already in the pool's "
              "tree with the same content" if moves.identical else "no state of its sessions is left in the old place")
              + f" (pool {prof.pool})")
    else:
        print(f"hk pool adopt {a.profile} (pool {prof.pool}): " + ("moving" if a.apply else "plan, nothing moved yet"))
        for m in moves:
            print(f"  move {m.src}\n    -> {m.dst}")
    for i in moves.identical:
        print(f"  already there (same content): {i.dst}")
    for note in pooladopt.left_behind(cfg, a.profile):
        print(f"  {note.why}" + (f"\n    {note.src}" if note.src else ""))
    for src in moves.left:
        print(f"  left in place (the verified copy is in the pool; the source could not be removed): {src}")
    if not moves:
        return
    if a.apply:
        print(f"done: backed up to {config_mod.backup_dir()} first; nothing was deleted; "
              f"`--undo {moves.journal}` puts it back")
        print(pooladopt.BACKUP_NOTE.format(dir=config_mod.backup_dir()))
    else:
        print("nothing was changed. `--apply` backs every file up, then moves (nothing is deleted)")


def cmd_pool(a):
    cfg = load(check_paths=False)
    if a.action == "adopt":
        return cmd_pool_adopt(cfg, a)
    rows = []
    who = pools_mod.caller(cfg)
    shown, hidden = pools_mod.visible(cfg, who, cfg.pools, lambda p: p.name)
    for p in shown:
        profiles = [q.name for q in cfg.profiles if q.pool == p.name]
        rows.append({"pool": p.name, "profiles": profiles,
                     "sessions": [s.name for s in cfg.sessions if s.profile in profiles], "hq": p.hq,
                     "sees": [n for n in p.sees if pools_mod.sees(cfg, who, n)], "declared": p.declared})
    if a.json:
        print(json.dumps(rows, indent=2))
        if hidden:          # the list keeps its shape: the count goes to stderr, stdout stays valid JSON
            print(pools_mod.hidden_line(hidden, "pool"), file=sys.stderr)
        return
    width = max([4] + [len(r["pool"]) for r in rows]) + 2
    pw = max([8] + [len(",".join(r["profiles"])) for r in rows]) + 2
    sw = max([8] + [len(",".join(r["sessions"])) for r in rows]) + 2
    print(f"{'pool':{width}}{'profiles':{pw}}{'sessions':{sw}}{'hq':5}sees")
    for r in rows:
        print(f"{r['pool']:{width}}{','.join(r['profiles']) or '-':{pw}}{','.join(r['sessions']) or '-':{sw}}"
              f"{'yes' if r['hq'] else 'no':5}{','.join(r['sees']) or '-'}"
              + ("" if r["declared"] else "  (no [[pool]] table)"))
    if hidden:
        print(pools_mod.hidden_line(hidden, "pool"))


def sync_running(cfg, start=(), what=""):
    """Reconcile every running managed session (after the project list changed). `what` names what the person asked of
    Herdr ("start", "sync"); without a herdr binary it is said on stderr, and an empty `what` stays silent."""
    from .reconcile import reconcile
    try:
        running = herdr.sessions()
    except FileNotFoundError:   # no herdr binary: no session is running, nothing to reconcile
        if what:
            print(f"herdr was not found, so the {what} was skipped" + (
                " (the project is in the config; start it when Herdr is installed)" if what == "start" else ""),
                file=sys.stderr)
        return
    for s in cfg.sessions:
        if running.get(s.name, {}).get("running"):
            reconcile(cfg, s, start=start)


def config_show(a):
    """Effective values after merging the layers; with --origin, the layer and file each came from."""
    import json
    from . import layers
    try:
        config_mod.load(check_paths=False)
    except ConfigError:
        # a config that does not load has no effective values: a person, or an agent of a config that provably holds no
        # pool but `default`, gets the config error as before; any other agent is refused, with no config text
        if pools_mod.caller(None).kind != "human" and not config_mod.lone_default_pool():
            refuse("hk config show: the config does not load, so the pool wall cannot be checked for an agent; "
                   "run it in a plain terminal, or fix the config (hk doctor); the pool is set by profile.pool")
    cfg = load(check_paths=False)    # validate first: a config that does not load has no effective values
    who = pools_mod.caller(cfg)
    if who.kind != "human" and pools_mod.multi(cfg):
        # Every pool's profiles, sessions, projects and watches; the rows are not keyed by pool, so it cannot be filtered.
        refuse(pools_mod.unknown_refusal(cfg, who, "hk config show")
               or (f"hk config show: the whole config, every pool's, is not shown to an agent when there is more than one "
                   f"pool; you are in pool {who.pool} ({who.session}, profile.pool in the config); see your own pool with "
                   "hk map, hk profile show or hk pool list, or run it in a plain terminal"))
    for w in cfg.warnings:
        print(f"warning: {w}", file=sys.stderr)
    got = layers.read(cfg.path, config_mod.machine_path(cfg.path), config_mod.SCHEMA_VERSION)
    rows = [(k, v, *got.origins[k]) for _, k, v in layers.leaves(got.raw)]
    seen = {k for k, *_ in rows}
    defaults = {"defaults": {"agent": "claude", "agent_args": [], "autostart": [], "tab_label": "Agents"},
                "features": config_mod.FEATURE_DEFAULTS, "context": config_mod.CONTEXT_DEFAULTS,
                "notifications": {"on": ["blocked", "done"], "terminal": "auto"}, "update": {"channel": "stable"},
                "shell": {"short_alias": True}, "compact": {**config_mod.COMPACT_GLOBAL, **config_mod.COMPACT_RULE}}
    rows += [(k, v, "default", "") for _, k, v in layers.leaves(defaults) if k not in seen]
    if a.json:
        print(json.dumps([{"key": k, "value": v, "layer": lb, "file": f} for k, v, lb, f in rows],
                         indent=2, ensure_ascii=False))
        return
    if a.origin:
        for lb, f in got.files:
            print(f"# {lb:8} {configfile.tilde(f)}{source_note(got, lb, f)}")
        shown = {str(f) for _, f in got.files}
        for st in got.projects:          # project files that set nothing (yet) are sources, too
            for f in (f for f in st.files if f not in shown):
                lb = "project-local" if f.endswith(".local.toml") else "project"
                print(f"# {lb:8} {configfile.tilde(f)}{source_note(got, lb, f)}")
        for e in got.trust.unused():
            print(f"# trust.source[{e.index}] {e.path}: matches no include file or project folder")
    for k, v, lb, f in rows:
        text = json.dumps(v, ensure_ascii=False)
        text = text if len(text) <= 60 else text[:57] + "..."
        line = f"{k} = {text}"
        print(f"{line:72} # {lb}{' ' + configfile.tilde(f) if f else ''}" if a.origin else line)


def source_note(got, label, f):
    """`  [trust: …]` after an include or project file in `hk config show --origin`: its policy and keys."""
    src = next((s for s in got.sources if s.file == str(f)), None)
    if src is not None:
        return f"  [trust {src.policy.describe()}; sets {', '.join(src.keys) or 'nothing'}]"
    st = next((st for st in got.projects if str(f) in st.files), None)
    if st is None or label not in ("project", "project-local"):
        return ""
    own = [k for k in st.applied if k.startswith(label + ":")]
    held = [k for k in st.held if k.startswith(label + ":")]
    refused = [k for k, _ in st.ignored if k.startswith(label + ":")]
    return (f"  [trust {st.policy}; {st.status}; applied {', '.join(own) or 'nothing'}"
            + (f"; held {', '.join(held)}" if held else "") + (f"; refused {', '.join(refused)}" if refused else "")
            + "]")


def config_differences(old, new):
    """Fields of two loaded configs whose effective values differ, as printable lines."""
    import dataclasses
    a, b = dataclasses.asdict(old), dataclasses.asdict(new)
    out = []
    for k in a:
        if k not in ("path", "exists", "warnings") and a[k] != b[k]:
            out.append(f"  {k}: {str(a[k])[:120]} -> {str(b[k])[:120]}")
    return out


def write_atomic(path, text):
    """Write via a temporary file next to the real file, fsync, then rename over it. A symlinked path is
    written through to its target (the link stays a link). Mode and, where allowed, owner are kept."""
    import stat
    target = Path(os.path.realpath(path))
    ref = target if target.exists() else None
    tmp = target.with_name(f".{target.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w") as f:
            f.write(text)
            f.flush()
            if ref is not None:
                st = ref.stat()
                os.fchmod(f.fileno(), stat.S_IMODE(st.st_mode))
                try:
                    os.fchown(f.fileno(), st.st_uid, st.st_gid)
                except PermissionError:
                    pass
            os.fsync(f.fileno())
        os.replace(tmp, target)
    finally:
        tmp.unlink(missing_ok=True)


def config_migrate(a):
    """Version 1 -> 2: only the version line changes, and only when the effective config stays the same
    (or --accept-changes). Explicit, atomic, with a timestamped backup in the state dir."""
    import re
    import tomllib
    path = config_mod.config_path()
    if not path.is_file():
        sys.exit(f"hk config migrate: no config at {path}")
    before = load(check_paths=False)          # migrate only a config that loads today
    text = path.read_text()
    version = tomllib.loads(text).get("version", 1)
    if version >= config_mod.SCHEMA_VERSION:
        print(f"{path}: already version {version}; nothing to do")
        return
    head, sep, rest = ("", "", text) if text.lstrip().startswith("[") else text.partition("\n[")   # top-level keys
    line = re.compile(r"^version(\s*=\s*)1\b", re.M)
    new = (line.sub(rf"version\g<1>{config_mod.SCHEMA_VERSION}", head, count=1) + sep + rest
           if line.search(head) else f"version = {config_mod.SCHEMA_VERSION}\n" + text)
    tmp = path.with_name(f".{path.name}.migrate.tmp")    # same folder: the same machine.toml and includes
    tmp.write_text(new)
    try:
        after = config_mod.load(tmp, check_paths=False)
    except ConfigError as e:
        sys.exit(f"hk config migrate: as version {config_mod.SCHEMA_VERSION} the config would not load; "
                 f"nothing changed\n{e}")
    finally:
        tmp.unlink(missing_ok=True)
    diff = config_differences(before, after)
    print(f"{path}: version {version} -> {config_mod.SCHEMA_VERSION}")
    if diff:
        print("the effective config would change (include, machine.toml or [machine] start to apply):\n"
              + "\n".join(diff))
        if not a.accept_changes:
            sys.exit("hk config migrate: not migrated; fix the files above or run again with --accept-changes")
    else:
        print("the effective config stays the same")
    print("note: herdr-kit releases before layers refuse version 2; install the release everywhere first"
          " (the daemon included) and roll back by restoring the backup before an older tag")
    if a.dry_run:
        print(f"dry run: would back up to {config_mod.backup_dir() / (path.name + '.bak-<time>')}")
        return
    backup = config_mod.backup(path)          # the state dir's backups folder, mode kept
    write_atomic(path, new)
    print(f"backup: {backup}\nundo:   cp {shlex.quote(str(backup))} {shlex.quote(str(path))}")


def cmd_config(a):
    if a.action == "show":
        return config_show(a)
    if a.action == "migrate":
        return config_migrate(a)
    if a.action == "keys":
        from . import keys
        print(keys.table(markdown=a.markdown))
        return
    path = config_mod.config_path()
    if a.path:
        print(path)
        return
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(configfile.render())
    editor = os.environ.get("VISUAL") or os.environ.get("EDITOR") or "vi"
    while True:
        subprocess.run([*shlex.split(editor), str(path)])
        try:
            config_mod.load()
            print(f"config OK: {path}")
            if a.sync:
                sync_running(config_mod.load(), what="sync")
            return
        except ConfigError as e:
            print(e, file=sys.stderr)
            if not sys.stdin.isatty() or input("Edit again? (Y/n) ").strip().lower().startswith("n"):
                sys.exit(1)


def cmd_plugins(a):
    from . import keybindings, plugins
    cfg = load(check_paths=False)
    if a.action in ("add", "remove"):
        if not a.ids:
            sys.exit(f"usage: hk plugins {a.action} <id…>")
        available = plugins.items(cfg)
        unknown = [i for i in a.ids if i not in available and i != "recommended"]
        if unknown:
            sys.exit(f"unknown: {', '.join(unknown)}; available: {', '.join(sorted(available))}")
        ids = list(cfg.plugins)
        for i in plugins.expand_install(a.ids) if a.action == "add" else a.ids:
            if a.action == "add" and i not in ids:
                ids.append(i)
            elif a.action == "remove" and i in ids:
                ids.remove(i)
        configfile.set_plugins(cfg.path, ids)
        cfg = load(check_paths=False)
        if a.action == "remove":
            for i in a.ids:
                item = available[i]
                if item.get("kind", "plugin") == "plugin" and i in plugins.installed():
                    herdr.call(None, "plugin", "uninstall", i, check=False, timeout=60)
                    print(f"uninstalled Herdr plugin {i}")
    if a.action in ("add", "remove", "sync"):
        failed = plugins.sync(cfg) if a.action != "remove" else 0
        if cfg.feature("keybindings") and keybindings.install(cfg, quiet=True):
            print(f"updated shortcuts in {keybindings.herdr_config_path()}")
            running = herdr.sessions()
            for name, s in running.items():
                if s.get("running"):
                    herdr.call(name, "server", "reload-config", check=False)
        if failed:
            sys.exit(1)
        if a.action == "sync":
            print("plugins in sync")
        return
    # list
    inst = plugins.installed()
    wanted = set(cfg.plugins)
    for i, item in sorted(plugins.items(cfg).items(), key=lambda kv: (kv[0] not in wanted, not kv[1].get("recommended"), kv[0])):
        st, detail = plugins.state(item, inst) if i in wanted else ("-", "")
        mark = {"ok": "✓", "missing": "✗", "outdated": "↑", "local": "~", "needs-tool": "!"}.get(st, " ")
        tag = "on " if i in wanted else ("rec" if item.get("recommended") else "   ")
        keys = ", ".join(k["key"].replace("prefix+", "^b ") for k in item.get("keys", []))
        print(f"{mark} {tag} {i:22} {item.get('description', '')}")
        if keys or detail:
            print(f"        {keys}{'   [' + detail + ']' if detail else ''}")
    print("\non = in your config, rec = recommended. hk plugins add <id> / remove <id> / sync")


def cmd_update(a):
    from . import update
    print(update.update(check_only=a.check, channel=a.channel))


def cmd_release(a):
    from . import release
    from .reconcile import ROOT
    try:
        path, digest = release.build(a.tag, Path(a.out).expanduser(), Path(a.repo).expanduser() if a.repo else ROOT)
    except release.ReleaseError as e:
        sys.exit(f"hk release build: {e}")
    print(f"{path}\nsha256 {digest} (added to {path.parent / release.SUMS})")


def cmd_uninstall(a):
    from . import keybindings, setup
    from .reconcile import ROOT
    if not a.yes and sys.stdin.isatty():
        if input("Remove herdr-kit's shell hook, Herdr shortcuts and plugin link? Your config and sessions stay. (y/N) ").strip().lower()[:1] != "y":
            return
    unwritten = []

    def not_written(path, error):
        unwritten.append(path)
        print(f"could not remove the shell hook from {path}: {error}; delete the herdr-kit block from it by hand")
    for path in setup.remove_rc(not_written):
        print(f"removed shell hook from {path}")
    path = keybindings.herdr_config_path()
    if path.exists() and keybindings.BEGIN in path.read_text():
        path.write_text(keybindings.BLOCK_RE.sub("", path.read_text()).rstrip("\n") + "\n")
        print(f"removed shortcuts from {path}")
    if setup.plugin_status() != "missing":
        herdr.call(None, "plugin", "unlink", setup.PLUGIN_ID, check=False)
        print("unlinked Herdr plugin herdr-kit")
    link = Path.home() / ".local" / "bin" / "herdr-kit"
    if link.is_symlink():
        link.unlink()
        print(f"removed {link}")
    if setup.is_kit_link(setup.user_bin() / "hk"):     # the installer's `hk`, never another program of that name
        (setup.user_bin() / "hk").unlink()
        print(f"removed {setup.user_bin() / 'hk'}")
    print(f"left in place: your config {config_mod.config_path()} and the code in {ROOT}"
          + (" (delete that folder to finish)" if (ROOT / ".managed").exists() else ""))
    if unwritten:
        sys.exit(1)


def cmd_version(_):
    from . import update
    print(f"herdr-kit {update.version()} ({update.describe()})")


def build_parser():
    """The `hk` argument parser (also read by `hk map` for the list of commands)."""
    ap = argparse.ArgumentParser(prog="hk", description="herdr-kit: Herdr workspaces for your projects and coding agents.")
    sub = ap.add_subparsers(dest="cmd", metavar="command")

    p = sub.add_parser("init", help="interactive setup (safe to re-run)")
    p.add_argument("--yes", "-y", action="store_true", help="accept all defaults without asking")
    p.add_argument("--force", action="store_true", help="start a new config even if one exists")
    p = sub.add_parser("add", help="add a project (default: current folder)")
    p.add_argument("path", nargs="?")
    p.add_argument("--name", help="workspace name (default: from the folder name)")
    p.add_argument("--agent", help="agent kind for this project (default: [defaults] agent)")
    p.add_argument("--agent-name", help="agent display name (default: the project name)")
    p.add_argument("--command", help="command for an extra lazily started tab, e.g. 'npm run dev'")
    p.add_argument("--tab", default="Dev", help="label of that tab (default: Dev)")
    p.add_argument("--start", action="store_true", help="also start the agent now")
    p = sub.add_parser("profile", help="Claude accounts (profiles): list, show, add")
    p.add_argument("action", choices=["list", "show", "add"])
    p.add_argument("name", nargs="?", help="profile name (show, add)")
    p.add_argument("--pool", help="add: the pool of the new profile (default: the default pool)")
    p.add_argument("--env", action="append", default=[], metavar="KEY=VALUE",
                   help="add: an environment variable of the profile, e.g. CLAUDE_CONFIG_DIR=~/.claude-work (repeatable)")
    p.add_argument("--json", action="store_true", help="list, show: JSON output")
    p = sub.add_parser("pool", help="pools: groups of profiles that are walled off from each other")
    p.add_argument("action", nargs="?", default="list", choices=["list", "adopt"])
    p.add_argument("profile", nargs="?", help="adopt: the profile whose state moves into its pool's tree")
    p.add_argument("--apply", action="store_true", help="adopt: back up and move (without it: print the plan only)")
    p.add_argument("--resume", metavar="JOURNAL", help="adopt: finish the run of that journal (the path --apply printed)")
    p.add_argument("--undo", metavar="JOURNAL", help="adopt: put the run of that journal back")
    p.add_argument("--force-journal", action="store_true", help="adopt --undo: close a journal that cannot be undone because a "
                   "moved file changed; those files stay where they are and are listed")
    p.add_argument("--json", action="store_true", help="list: JSON output")
    p = sub.add_parser("remove", help="remove a project from the config")
    p.add_argument("name")
    p = sub.add_parser("up", help="create missing workspaces/tabs, start autostart agents (no attach)")
    p.add_argument("session", nargs="?", help="session name, alias or 'all' (default: first session)")
    p.add_argument("--start", nargs="+", default=[], metavar="PROJECT", help="also start agents in these projects")
    p.add_argument("--start-all", action="store_true", help="start agents in every project")
    p.add_argument("--dry-run", action="store_true", help="only show what would change")
    p.add_argument("--no-start", action="store_true", help="layout only; start no agents")
    p = sub.add_parser("open", help="sync and attach to a session")
    p.add_argument("session", nargs="?")
    p = sub.add_parser("start", help="start agents in the named projects only, without attaching")
    p.add_argument("projects", nargs="*")
    p.add_argument("--session", "-s")
    p.add_argument("--profile", metavar="PROFILE",
                   help="start in a session of this profile (herdr-kit picks the session); not with --session")
    p.add_argument("--with-autostart", action="store_true",
                   help="also start the session's autostart projects, as hk start did before")
    p.add_argument("--force", action="store_true",
                   help="start agents of a handoff moving into the session too (an emergency path, logged)")
    p = sub.add_parser("down", help="stop a session (frees memory; layout and conversations come back on open)")
    p.add_argument("session", nargs="?")
    sub.add_parser("models", help="model and effort of every running claude agent against the config")
    p = sub.add_parser("status", help="agent states in all sessions")
    p.add_argument("-v", "--verbose", action="store_true", help="also list idle agents")
    p = sub.add_parser("context", help="context size, cache warm/cold and cost of asking each agent now")
    p.add_argument("session", nargs="?", help="session name, alias or 'all' (default: the current one inside Herdr)")
    p.add_argument("--all", "-a", action="store_true", help="every configured session")
    p.add_argument("--json", action="store_true", help="machine-readable output (for HQ)")
    p.add_argument("--watch", "-w", action="store_true", help="refresh every [context] refresh_seconds")
    p = sub.add_parser("ci", help="CI at a glance: a read-only terminal view of the dispatcher's board ([ci_view])")
    p.add_argument("action", nargs="?", default="view", choices=["view"])
    p.add_argument("--once", action="store_true", help="print one frame and exit")
    p.add_argument("--json", action="store_true", help="print the board as JSON and exit")
    p = sub.add_parser("compact", help="automatic /compact of Claude agents at a convenient moment")
    p.add_argument("action", nargs="?", default="status",
                   choices=["status", "once", "run", "log", "halt", "resume", "reset", "hold", "release", "install",
                            "uninstall", "watchdog", "report"])
    p.add_argument("agent", nargs="?", help="reset: agent name, session/pane or 'all'; hold/release: an agent of "
                   "this session (default: the calling pane)")
    p.add_argument("--json", action="store_true", help="once: machine-readable decisions")
    p.add_argument("--dry-run", action="store_true", help="once: decide and log, send nothing")
    p.add_argument("--for", dest="for_", help="hold: how long, e.g. 30m (at most 60)")
    p.add_argument("--reason", help="hold: one word, shown in status and the Context tab")
    p.add_argument("--release", help="install: run the daemon from this released tag (e.g. v0.8.3), not this checkout")
    p.add_argument("--release-file", metavar="ARCHIVE", help="install: run the daemon from this release archive "
                   "(herdr-kit-X.Y.Z.tar.gz), checked against the (signed) SHA256SUMS next to it or --sha256; "
                   "needs no git")
    p.add_argument("--sha256", metavar="HEX", help="install --release-file: the archive's expected SHA-256")
    p.add_argument("--bundle", metavar="PATH", help="install --release-file: the Sigstore bundle over SHA256SUMS "
                   "(default: SHA256SUMS.sigstore.json next to the archive); checked with cosign")
    p.add_argument("-n", type=int, default=20, help="log: number of lines")
    p.add_argument("--days", type=int, default=7, help="report: how many days back")
    p.add_argument("-f", "--follow", action="store_true", help="log: keep printing new lines")
    p = sub.add_parser("activate", help="activate plugin updates in running Claude agents (/reload-plugins)")
    p.add_argument("action", nargs="?", default="drift", choices=["drift", "reload", "classify", "exercise", "soak"])
    p.add_argument("--session", action="append", help="reload/soak: only this session (repeatable)")
    p.add_argument("--agent", action="append", help="reload/soak: only this agent (repeatable)")
    p.add_argument("--plugin", action="append",
                   help="exercise: the plugin (name or name@marketplace); soak: the version under soak "
                        "(repeatable; default: every installed user-scope plugin, as drift)")
    p.add_argument("--marketplace", help="classify/exercise: the marketplace (default: [activate] marketplace)")
    p.add_argument("--since", help="soak: count events since HH:MM (local) or an ISO time")
    p.add_argument("--days", type=int, default=2, help="classify: plugins updated in the last N days")
    p.add_argument("--class", dest="cls", choices=["A", "B", "C"], help="soak: verdict against this class's minimums")
    p.add_argument("--ring", choices=["01", "2a", "2b"], default="01",
                   help="soak: rings 0+1, 2a, or 2b closing the rollout with the 2a minimums (default 01)")
    p.add_argument("--dry-run", action="store_true", help="reload: show what would be reloaded")
    p.add_argument("--json", action="store_true", help="machine-readable output")
    p = sub.add_parser("restart", help="new claude process for an agent, resuming its conversation")
    p.add_argument("agent", help="the agent's Herdr name")
    p.add_argument("--session", help="the Herdr session (when the name is not unique)")
    p.add_argument("--reason", help="why before plugin day 7 (e.g. reload refused, plugin monitor)")
    p.add_argument("--outside-window", metavar="WHY", help="why outside 03:00-05:30")
    p.add_argument("--dry-run", action="store_true", help="check the conditions and show the launch line")
    p.add_argument("--fresh", action="store_true",
                   help="a new conversation from the agent's state file instead of --resume (e.g. a model change)")
    p = sub.add_parser("handoff", help="move every agent of a session to another session (another Claude profile)")
    p.add_argument("src", nargs="?", metavar="from",
                   help="the session the agents leave (it is stopped); `abort` stops a running handoff before that; "
                        "`resume <to>` starts the agents of a handoff parked with --no-start, or finishes a move "
                        "into <to> whose run died (starts only what is missing, prompts only the unprompted); `abandon <to>` sets "
                        "aside the kept marker of such a move instead (archived), so `hk open <to>` starts its agents")
    p.add_argument("dst", nargs="?", metavar="to", help="the session they continue in (not running, or no agents)")
    p.add_argument("--agents", help="only these agents (comma-separated); the others stop with <from>")
    p.add_argument("--dry-run", action="store_true", help="show the plan and the refusals; send and stop nothing")
    p.add_argument("--wait-minutes", type=int, default=10, help="how long to wait for READY before a working agent is interrupted (default 10)")
    p.add_argument("--keep-layout", action="store_true",
                   help="keep <to>'s saved Herdr layout (default: moved aside, so no old conversation is restored)")
    p.add_argument("--no-start", action="store_true",
                   help="stop <from> and copy the conversations, start nothing (e.g. before a machine restart); "
                        "then `hk handoff resume <to>`")
    p.add_argument("--run", metavar="PLAN", help=argparse.SUPPRESS)
    p = sub.add_parser("migrate", help="move chosen agents of a running session into another running session of the "
                                       "same pool (a partial handoff)")
    p.add_argument("src", nargs="?", metavar="from", help="the running session the agents leave (it keeps running)")
    p.add_argument("dst", nargs="?", metavar="to", help="the running session they continue in (it may already run agents)")
    p.add_argument("--agents", help="these agents (comma-separated, as Herdr names them); one that cannot move refuses "
                                    "the whole command")
    p.add_argument("--project", help="every agent of these projects (comma-separated); one that cannot move stays, "
                                     "with its reason")
    p.add_argument("--all", action="store_true", help="every agent that can move; the others stay, with their reasons")
    p.add_argument("--dry-run", action="store_true", help="show the plan and the refusals; send and stop nothing")
    p.add_argument("--wait-minutes", type=int, default=10,
                   help="how long to wait for READY before an agent that has not answered stays (default 10)")
    p.add_argument("--settle", metavar="FROM", help="confirm that the agents moved out of FROM belong to <to> now: their "
                                                     "ledger entries are removed (--agents: only these)")
    p.add_argument("--undo", metavar="FROM", help="give the agents moved out of FROM back to it: their ledger entries are "
                                                   "removed and FROM starts them again (--agents: only these)")
    p.add_argument("--force", action="store_true", help="--settle/--undo: set a ledger that cannot be read aside "
                                                         "(a .bak file) and end every entry in it")
    p.add_argument("--json", action="store_true", help="status: machine-readable")
    p = sub.add_parser("usage", help="weekly usage of every Claude profile (recorded by bin/hk-statusline)")
    p.add_argument("--json", action="store_true", help="machine-readable")
    p.add_argument("--probe", nargs="*", metavar="PROFILE",
                   help="ask these profiles (default: those without a fresh figure) with one minimal claude -p")
    p.add_argument("--breakdown", action="store_true",
                   help="where the usage went: model, profile, project, agent, trigger, context size (transcripts)")
    p.add_argument("--messages", action="store_true",
                   help="woken turns per sender → project: what cross-session messages cost (transcripts)")
    p.add_argument("--days", type=int, default=None, help="--breakdown or --messages over the last N days (default 7)")
    p.add_argument("--save-baseline", action="store_true", help="--breakdown and keep it as the baseline to compare")
    p.add_argument("--rebaseline", action="store_true",
                   help="re-price the saved baseline's own window at the current prices (old file kept as .bak-*)")
    p = sub.add_parser("inbox", help="file mailbox for messages between agents, read at the recipient's next turn "
                                    "(send, read, list, hook)")
    p.add_argument("action", nargs="?", default="list", choices=["send", "read", "list", "hook"])
    p.add_argument("to", nargs="?", help="send: <agent> (the caller's session; outside a pane the running session that "
                                        "holds it) or <session>/<agent>")
    p.add_argument("text", nargs="*", help="send: the message; - reads it from stdin")
    p.add_argument("--wake", action="store_true",
                   help="send: also prompt the recipient now (only for what it must act on now: a review request, "
                        "a verdict, an order from a person)")
    p.add_argument("--queue", action="store_true",
                   help="send: leave the message even when the recipient's Herdr session is not running")
    p.add_argument("--from", dest="from_", metavar="NAME", help="send outside a Herdr pane: who sends")
    p.add_argument("--as", dest="as_", metavar="SESSION/AGENT", help="read: this mailbox, not the calling pane's (an agent reads "
                                                "only its own pool's; a person reads any); send: who sends, from a plain "
                                                "terminal (needed when the config has more than one pool; send never crosses a pool)")
    p.add_argument("--peek", action="store_true", help="read: show without marking as read")
    p.add_argument("--json", action="store_true", help="machine-readable")
    p = sub.add_parser("priorities", help="the project's priorities card: `hook` is a SessionStart hook that puts it "
                                          "into the agent's context; `show` prints it")
    p.add_argument("action", choices=["hook", "show"])
    p.add_argument("target", nargs="?", metavar="SESSION/AGENT", help="show: this agent (default: the calling pane's)")
    p.add_argument("--full", action="store_true", help="show: every row, no limit")
    p = sub.add_parser("crons", help="`hook` is a SessionStart hook that tells an agent which session crons its state "
                                     "file lists, to re-create after a compact, a restart or a profile change")
    p.add_argument("action", choices=["hook"])
    p = sub.add_parser("watch", help="project scripts run outside the model: `run` runs one watch now and wakes its "
                                     "agent only on a change, blindness or a heartbeat; `status` lists them")
    p.add_argument("action", choices=["run", "status"])
    p.add_argument("name", nargs="?", help="run: the [[watch]] name")
    p.add_argument("--json", action="store_true", help="status: machine-readable")
    p = sub.add_parser("repo-hygiene", help="stale PRs and branches of your organisations ([repo_hygiene]): `run` makes "
                                            "one pass now (`--dry-run` sends nothing and writes no state), `status` shows "
                                            "the last run")
    p.add_argument("action", choices=["run", "status"])
    p.add_argument("--dry-run", action="store_true", help="run: print the alarms, send nothing, write no state")
    p.add_argument("--json", action="store_true", help="machine-readable")
    p = sub.add_parser("alarms", help="alarm issues and failed deploy runs that wake their owner ([alarm_bridge]): `list` "
                                      "the open ones, `report` reaction and fix times, `ack KEY` takes one up, "
                                      "`tick --dry-run` prints what a pass would send")
    p.add_argument("action", choices=["list", "report", "ack", "tick"])
    p.add_argument("key", nargs="?", help="ack: the alarm's key, as `hk alarms list` prints it")
    p.add_argument("--days", type=int, default=7, help="report: the last N days (default 7)")
    p.add_argument("--dry-run", action="store_true", help="tick: one pass that prints what it would send; it sends "
                                                          "nothing and writes no state")
    p.add_argument("--with-schedule", action="store_true",
                   help="tick --dry-run: also read the scheduled workflows while that source is off (takes minutes)")
    p.add_argument("--json", action="store_true", help="machine-readable")
    p = sub.add_parser("lanes", help="the heavy lane ([lanes]): `run -- COMMAND` holds the machine's exclusive lane "
                                     "while it runs, `abort` stops your own holder, `status` shows the holder and what "
                                     "the governor does, `release` takes every lane out of background now")
    p.add_argument("action", choices=["status", "release", "run", "abort"])
    p.add_argument("command", nargs="*", help="run: the command, after `--`")
    p.add_argument("--owner", help="run: the label of this lane (default $HK_LANE_OWNER, or unknown-<pid>)")
    p.add_argument("--timeout-min", type=float, default=120.0, help="run: give up queueing after N minutes (exit 2)")
    p.add_argument("--as", dest="as_label", help="abort: the label of the holder to stop (default: your own label)")
    p.add_argument("--min-free-mb", type=int, help="run: the memory this run needs; the pressure gate refuses when "
                                                   "less is available")
    p.add_argument("--lane", choices=["heavy", "light"], default="heavy",
                   help="run, abort: the exclusive lane (default) or one slot of the light lane")
    p = sub.add_parser("improve", help="HQ's ledger of improvements: `add` one with its evidence, `close` it as done or "
                                       "dropped, `list` the open ones and this week's")
    p.add_argument("action", choices=["add", "list", "close"])
    p.add_argument("text", nargs="*", help="add: the title; close: the id")
    p.add_argument("--why", help="add: the evidence that it is worth doing")
    p.add_argument("--signal", default="", help="add: what will show that it worked")
    p.add_argument("--result", help="close: what changed, or why it was dropped")
    p.add_argument("--dropped", action="store_true", help="close: dropped, not done")
    p.add_argument("--open", action="store_true", help="list: only the open ones")
    p.add_argument("--days", type=int, default=7, help="list: closed items of the last N days (default 7)")
    p.add_argument("--json", action="store_true", help="list: machine-readable")
    p = sub.add_parser("rules", help="the rules tree of each [[rules.repo]]: `status`, `refresh [repo]`; `record` a "
                                     "reviewer's verdict on a PR's sha (run by the reviewer in its own session), "
                                     "`verdict` says whether a sha is accepted (exit 0)")
    p.add_argument("action", choices=["status", "refresh", "record", "verdict", "check", "log", "guard"],
                   help="check, log, guard: the SessionStart, InstructionsLoaded and PreToolUse hooks (event on stdin)")
    p.add_argument("path", nargs="?", help="record/verdict: the repository's checkout; refresh: the repo's name")
    p.add_argument("pr", nargs="?", type=int)
    p.add_argument("sha", nargs="?", help="the PR's head sha, 40 hex")
    p.add_argument("verdict", nargs="?", choices=["no-veto", "veto"], help="record: the verdict")
    p.add_argument("--json", action="store_true", help="status: machine-readable")
    p = sub.add_parser("spawn-policy", help="subagent model policy: `hook` is a PreToolUse hook that logs what the "
                                           "policy would do with each Agent call and, in enforce mode, refuses the listed "
                                           "agents' spawns that break it; `report` counts the log")
    p.add_argument("action", choices=["hook", "report", "outcomes"])
    p.add_argument("--days", type=int, default=7, help="report/outcomes: how many days back (default 7)")
    p.add_argument("--agent", help="outcomes: only the runs this agent spawned")
    p.add_argument("--json", action="store_true", help="report/outcomes: machine-readable")
    p = sub.add_parser("msg-policy", help="message policy: `hook` is a PreToolUse hook on SendMessage that logs which "
                                         "cross-session messages would wake their recipient; `report` reads the log; "
                                         "`snippet` prints the rule for an AGENTS.md or CLAUDE.md")
    p.add_argument("action", choices=["hook", "report", "snippet"])
    p.add_argument("--days", type=int, default=2, help="report: how many days back (default 2)")
    p.add_argument("--json", action="store_true", help="report: machine-readable")
    p = sub.add_parser("map", help="what this setup offers (projects, agents, skills, plugins, hk commands, "
                                   "specialists, knowledge sources), read on demand")
    p.add_argument("--section", help="only this section: projects, profiles, catalog, commands, specialists, "
                                     "knowledge or platform")
    p.add_argument("--json", action="store_true", help="machine-readable")
    p = sub.add_parser("process", help="written processes HQ finds before solving a kind of problem again: "
                                       "add, find, show, list")
    p.add_argument("action", choices=["add", "find", "show", "list"])
    p.add_argument("name", nargs="?", help="add, show: the process name (lowercase letters, digits and -); "
                                           "find: the first word")
    p.add_argument("words", nargs="*", help="find: more words")
    p.add_argument("--when", help="add: what kind of problem it is for")
    p.add_argument("--route", help="add: who or what handles it (agent, skill, subagent type)")
    p.add_argument("--model", help="add: the model that did it well")
    p.add_argument("--file", help="add: the brief (default: read from stdin)")
    p.add_argument("--replace", action="store_true", help="add: rewrite an existing process (the old one is backed up)")
    p.add_argument("--json", action="store_true", help="find, list: machine-readable")
    p = sub.add_parser("quality", help="quality signals: `note` records a veto, a finding, a logic error or a "
                                      "correction for a project; `report` compares each GitHub repository's "
                                      "week with the previous ones")
    p.add_argument("action", choices=["note", "report"])
    p.add_argument("project", nargs="?", help="note: the project")
    p.add_argument("kind", nargs="?", help="note: veto, finding, logic-error or correction")
    p.add_argument("--days", type=_min_int(1), default=7, help="report: window length in days (default 7)")
    p.add_argument("--weeks", type=_min_int(0), default=3, help="report: how many earlier windows to compare (default 3)")
    p.add_argument("--json", action="store_true", help="report: machine-readable")
    p.add_argument("--pr", type=int, default=None, metavar="N", help="the pull request the note is about")
    p.add_argument("--text", default="", help="what was found")
    p.set_defaults(quality_parser=p)
    p = sub.add_parser("audit", help="audit what a project loads at Claude Code startup: `startup` reports, per "
                                    "project, the first-call context and the size of CLAUDE.md, rules, MEMORY and "
                                    "MCP servers (read-only)")
    p.add_argument("action", choices=["startup"])
    p.add_argument("--days", type=_min_int(1), default=7, help="window of transcripts in days (default 7)")
    p.add_argument("--json", action="store_true", help="machine-readable")
    p = sub.add_parser("agents", help="subagent catalog (agents.toml): `generate` writes the definitions to the "
                                     "state dir, `status` compares them with the projects, `guard` is the "
                                     "PreToolUse hook of read_only / spawn_only agents; `hk agents gh <gh "
                                     "arguments>` runs a read-only gh call with the [gh_tokens] token; `hk agents run <dir> "
                                     "<command>` runs a catalog agent's project command in <dir>")
    p.add_argument("action", choices=["generate", "status", "guard"])
    p.add_argument("--json", action="store_true", help="status: machine-readable")
    p.add_argument("--force", action="store_true",
                   help="generate: replace a hand-written file in a direct target (it is backed up first)")
    p.add_argument("--read-only", action="store_true", help="guard: refuse Bash commands that write")
    p.add_argument("--spawn-only", metavar="A,B", help="guard: allow only these subagent types")
    p.add_argument("--run-command", action="append", metavar="PREFIX",
                   help="guard (with --read-only): also allow the project command starting with this prefix")
    p = sub.add_parser("review", help="`scope`: which changed files the project's PR gate reviews; the "
                                     "reviewer runs the expensive review kinds only on the rest")
    p.add_argument("action", choices=["scope"])
    p.add_argument("project", help="the project checkout (its .claude/review-gate.json)")
    p.add_argument("files", nargs="*", help="changed files, repo-relative or absolute")
    p.add_argument("--pr", type=_min_int(1), metavar="N",
                   help="a gate that can skip its review: everything is out of scope unless PR N's review check ran")
    p = sub.add_parser("switch", help="move a session to another Claude profile at the weekly limit (status, on, off, "
                                     "target, now, report)")
    p.add_argument("action", nargs="?", default="status", choices=["status", "on", "off", "target", "now", "report"])
    p.add_argument("session", nargs="?", help="target: the session to switch to next; now: the target (optional)")
    p.add_argument("--json", action="store_true", help="status: machine-readable")
    p.add_argument("--for", dest="for_", metavar="D", help="off: for this long (30m, 2h, 1d); default until on")
    p.add_argument("--reason", help="off: why (shown in status and the log)")
    p.add_argument("--keep", action="store_true", help="target: for every next switch, not only the next one")
    p.add_argument("--clear", action="store_true", help="target: forget the override")
    p.add_argument("-n", type=int, default=20, help="report: how many entries")
    p.add_argument("--pool", help="the pool to act on (each pool is switched on its own); needed with more than one "
                                  "pool when not run by an agent of one")
    p = sub.add_parser("placement", help="where a new project's agent starts: show the decision now, log the last ones "
                                         "(show, log)")
    p.add_argument("action", nargs="?", default="show", choices=["show", "log"])
    p.add_argument("projects", nargs="*", metavar="PROJECT", help="show: only these projects (the default is every "
                                                                   "project that has two or more sessions to choose between)")
    p.add_argument("--all", action="store_true", help="show: every project, also those with nothing to choose between")
    p.add_argument("--probe", action="store_true", help="show: measure every profile whose figure is none or stale "
                                                        "first (a person at a terminal only)")
    p.add_argument("--json", action="store_true", help="machine-readable")
    p.add_argument("-n", type=_min_int(1), default=20, help="log: how many rows")
    p = sub.add_parser("restart-precheck", help="a check for a rule's restart_precheck (exit 0 only when clear)")
    p.add_argument("check", help="a check defined as [restart.prechecks.<name>] in the config")
    p.add_argument("--dir", help="the folder the check runs in (the built-in checks need it)")
    p.add_argument("--timeout", type=int, help="seconds (default: the check's timeout, 60)")
    p = sub.add_parser("projects", help="list projects and their agent names")
    p.add_argument("--names", action="store_true", help=argparse.SUPPRESS)
    p = sub.add_parser("config", help="edit the config in $EDITOR (validated on save); show; migrate")
    p.add_argument("action", nargs="?", default="edit", choices=["edit", "show", "migrate", "keys"],
                   help="show: effective values after the layers; migrate: version 1 -> 2 with a backup; "
                        "keys: every key's class and the trust levels that allow it")
    p.add_argument("--markdown", action="store_true", help="keys: as a Markdown table")
    p.add_argument("--path", action="store_true", help="print the config path")
    p.add_argument("--sync", action="store_true", help="sync running sessions after saving")
    p.add_argument("--origin", action="store_true", help="show: the layer and file of every value")
    p.add_argument("--json", action="store_true", help="show: machine-readable")
    p.add_argument("--dry-run", action="store_true", help="migrate: say what would change")
    p.add_argument("--accept-changes", action="store_true",
                   help="migrate: go ahead although the effective config changes (it lists how)")
    p = sub.add_parser("trust", help="apply a project's .herdr/ files fully (tab commands, start prompts, agents)")
    p.add_argument("target", nargs="?", help="a project name or a folder (default: the current folder)")
    p.add_argument("--list", action="store_true", help="trusted folders and whether their files changed")
    p.add_argument("--dry-run", action="store_true", help="show what trust would apply; store nothing")
    p = sub.add_parser("untrust", help="stop applying a project's active .herdr/ keys")
    p.add_argument("target", nargs="?", help="a project name or a folder (default: the current folder)")
    p = sub.add_parser("doctor", help="check the setup and show your level (exit 1 only when the core is broken)")
    p.add_argument("--fix", action="store_true", help="fix what can be fixed automatically")
    p.add_argument("--json", action="store_true", help="machine-readable report")
    p = sub.add_parser("update", help="update herdr-kit")
    p.add_argument("--check", action="store_true", help="only check")
    p.add_argument("--auto", action="store_true", help=argparse.SUPPRESS)
    p.add_argument("--channel", choices=["stable", "main"])
    p = sub.add_parser("release", help="maintainers: build a reproducible release archive and SHA256SUMS from a tag")
    p.add_argument("action", choices=["build"])
    p.add_argument("tag", help="the release tag, e.g. v0.8.3 (must be on origin/main)")
    p.add_argument("--out", default="dist", help="output folder (default: ./dist)")
    p.add_argument("--repo", help="the herdr-kit git checkout to build from (default: this one)")
    p = sub.add_parser("plugins", help="recommended Herdr plugins and shortcuts: list, add, remove, sync")
    p.add_argument("action", nargs="?", default="list", choices=["list", "add", "remove", "sync"])
    p.add_argument("ids", nargs="*")
    sub.add_parser("version", help="print the version")
    p = sub.add_parser("uninstall", help="remove the shell hook, shortcuts and plugin link (keeps your config)")
    p.add_argument("--yes", "-y", action="store_true")
    p = sub.add_parser("shell-init", help="shell code for your rc file")
    p.add_argument("shell", choices=["zsh", "bash"])
    p = sub.add_parser("focus", help="focus a project's workspace (and tab) and bring up its terminal window")
    p.add_argument("workspace")
    p.add_argument("--tab", help="tab label, e.g. Dev")
    p.add_argument("--session", "-s", help="session name or alias (default: the running one with this workspace)")
    p = sub.add_parser("_hook")
    p.add_argument("name")
    p = sub.add_parser("_click")
    p.add_argument("session")
    p.add_argument("pane")
    p = sub.add_parser("_post-update")
    p.add_argument("old")
    return ap


def main(argv=None):
    ap = build_parser()

    # Python 3.11 does not give nargs="?"/"*" positionals the words after an option ("send --wake x text", "send x
    # --wake text"); hk inbox takes them as the address, if it has none yet, and the message.
    # The same Python 3.11 limit hits `hk lanes run --owner x -- COMMAND`: the command after `--` is cut off before
    # argparse sees it and put back, as the words of `command`, after.
    argv = sys.argv[1:] if argv is None else list(argv)
    lane_command = None
    if argv[:1] == ["lanes"] and "--" in argv:
        cut = argv.index("--")
        argv, lane_command = argv[:cut], argv[cut + 1:]
    a, extra = ap.parse_known_args(argv)
    if lane_command is not None:
        a.command = lane_command
    elif a.cmd == "lanes" and a.command:
        ap.error("hk lanes: put the command after `--`")
    if extra:
        if a.cmd != "inbox" or any(w.startswith("-") and w != "-" for w in extra):
            ap.error(f"unrecognized arguments: {' '.join(extra)}")
        if a.to is None:
            a.to, *extra = extra
        a.text = [*a.text, *extra]
    if a.cmd is None:
        ap.print_help()
        return 0
    if a.cmd == "init":
        from . import wizard
        return wizard.run(a.yes, a.force)
    if a.cmd == "doctor":
        from . import doctor
        return doctor.run(a.fix, as_json=a.json, who=doctor_caller(a.fix))
    if a.cmd == "shell-init":
        from . import shell
        sys.stdout.write(shell.render(a.shell))
        return 0
    if a.cmd == "_hook":
        from . import hooks
        hooks.run(a.name)
        return 0
    if a.cmd == "_click":
        from . import hooks
        hooks.click(a.session, a.pane)
        return 0
    if a.cmd == "focus":
        from . import hooks
        sname = None
        if a.session:
            sname = resolve_session(load(check_paths=False), a.session).name
        hooks.focus_workspace(a.workspace, a.tab, sname)
        return 0
    if a.cmd == "_post-update":
        from . import update
        update.post_update(a.old)
        return 0
    if a.cmd == "update" and a.auto:
        from . import update
        update.update(auto=True)
        return 0
    from .reconcile import ReconcileBusy
    try:
        {"add": cmd_add, "profile": cmd_profile, "pool": cmd_pool, "remove": cmd_remove, "up": cmd_up, "open": cmd_open, "start": cmd_start, "down": cmd_down,
         "status": cmd_status, "models": cmd_models, "context": cmd_context, "ci": cmd_ci, "compact": cmd_compact, "activate": cmd_activate,
         "restart": cmd_restart, "restart-precheck": cmd_restart_precheck, "handoff": cmd_handoff, "migrate": cmd_migrate, "inbox": cmd_inbox,
         "priorities": cmd_priorities, "crons": cmd_crons, "watch": cmd_watch, "lanes": cmd_lanes, "usage": cmd_usage, "switch": cmd_switch,
         "repo-hygiene": cmd_repo_hygiene, "alarms": cmd_alarms, "placement": cmd_placement, "spawn-policy": cmd_spawn_policy,
         "improve": cmd_improve, "map": cmd_map,
         "process": cmd_process, "quality": cmd_quality, "audit": cmd_audit,
         "agents": cmd_agents, "review": cmd_review, "rules": cmd_rules, "msg-policy": cmd_msg_policy,
         "projects": cmd_projects, "config": cmd_config, "trust": cmd_trust, "untrust": cmd_untrust,
         "update": cmd_update, "release": cmd_release,
         "version": cmd_version, "uninstall": cmd_uninstall, "plugins": cmd_plugins}[a.cmd](a)
    except ReconcileBusy as e:
        sys.exit(str(e))
    return 0
