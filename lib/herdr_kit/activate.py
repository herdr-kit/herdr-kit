# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Activate Claude Code plugin updates in running agents (`hk activate drift|reload`).

A plugin update changes only the shared plugin cache on disk (`<claude dir>/plugins`); every running
Claude Code process keeps the version it loaded until `/reload-plugins` or a restart. `drift` lists, per
Claude agent in the managed Herdr sessions, the user-scope plugins updated after the agent last loaded
them: the later of its process start (`herdr pane process-info` + `ps`; `/clear` and `/compact` keep the
process) and its last `/reload-plugins` (this module's state, or the command in its transcript). `reload` types `/reload-plugins` into idle
agents that are not on `hk compact hold` and checks the pane for Claude Code's "Reloaded:" line; busy
agents are left alone and show up again in the next run. Old version folders marked `.orphaned_at` are
deleted by Claude Code after 14 days, which bounds how long an agent can stay on an old version. Each stale
plugin's age counts from when the version the agent loaded was superseded (its `.orphaned_at`, or the
install of the current version); from day 7 an idle agent is due for a restart (`hk restart`), and from
day 10 a busy or held one goes to its owner, a person, to decide."""
import functools
import glob
import json
import os
import re
import subprocess
import sys
import time
import unicodedata
from datetime import datetime
from pathlib import Path

from . import compact, herdr, pools as pools_mod, providers, usage

ORPHAN_DAYS = 14
RESTART_DAY = 7          # an idle agent is due for a restart in the night window
DIRECTOR_DAY = 10        # a working, held or deferring agent goes to its owner (a person)
RELOADED = "Reloaded:"
VERIFY_SECONDS = 20


def state_path():
    return compact.root() / "activate.json"


def read_state():
    try:
        return json.loads(state_path().read_text())
    except (OSError, ValueError):
        return {}


def write_state(data):
    state_path().parent.mkdir(parents=True, exist_ok=True)
    state_path().write_text(json.dumps(data, indent=1))


def log(entry):
    compact.log({**entry, "kind": "activate"})


SCOPES = ("user", "managed", "project", "local")


def record(e):
    """One install record as `records` keeps it, or None (unknown scope, no time)."""
    if not isinstance(e, dict) or e.get("scope") not in SCOPES:
        return None
    at = compact.ts_of(e.get("lastUpdated") or e.get("installedAt"))
    return {"scope": e["scope"], "version": str(e.get("version") or "?"), "at": at, "path": e.get("projectPath") or "",
            "install": e.get("installPath") or ""} if at else None


def records(cdir):
    """{plugin id: [record]} of a Claude config dir's install records, in the file's order. A record is a dict:
    scope, version, at (updated epoch), path (projectPath, "" for user and managed), install (installPath)."""
    try:
        data = json.loads((Path(cdir) / "plugins" / "installed_plugins.json").read_text())
    except (OSError, ValueError):
        return {}
    out = {}
    for pid, entries in (data.get("plugins") or {}).items():
        for e in entries if isinstance(entries, list) else [entries]:
            if r := record(e):
                out.setdefault(pid, []).append(r)
    return out


def nfc(path):
    return unicodedata.normalize("NFC", path)


@functools.lru_cache(maxsize=256)
def checkout_root(path):
    """The canonical checkout a folder is in, as Claude Code finds it: the nearest git root upward; a worktree maps
    to its main checkout; a plain repository, a submodule or a --separate-git-dir repository is its own root.
    None outside a checkout."""
    try:
        p = subprocess.run(["git", "-C", path, "rev-parse", "--path-format=absolute", "--show-toplevel", "--git-dir",
                            "--git-common-dir"], capture_output=True, text=True, timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        return None
    lines = p.stdout.split("\n")
    if p.returncode or len(lines) < 3 or not lines[0]:
        return None
    top, git_dir, common = lines[0], lines[1].rstrip("/"), lines[2].rstrip("/")
    if git_dir == common:                 # not a worktree
        return top
    return os.path.dirname(common) if os.path.basename(common) == ".git" else top


def applies(rec, cwd, root_of=checkout_root):
    """Whether Claude Code reads a record in a session started in `cwd` (its start folder; `herdr agent list`
    gives it as `cwd`, a physical path): a user or managed record always; a project
    or local record when its folder is `cwd` (compared as text, NFC) or both are in the same checkout (`root_of`).
    A project or local record without a folder applies nowhere."""
    if rec["scope"] in ("user", "managed"):
        return True
    path = nfc(rec["path"])
    if not path:
        return False
    if path == cwd:
        return True
    root = root_of(cwd)
    return root is not None and root == root_of(path)


def choose(recs, cwd, root_of=checkout_root, exists=os.path.isdir):
    """The record Claude Code (2.1.296) loads in `cwd`: of the applicable records, in the file's order, the first
    whose installPath exists, else the first with an installPath, else the first. There is no scope precedence.
    Without `cwd`, the first user record. None when no record applies."""
    if not cwd:
        return next((r for r in recs if r["scope"] == "user"), None)
    cwd = nfc(str(cwd))
    ok = [r for r in recs if applies(r, cwd, root_of)]
    return next((r for r in ok if r["install"] and exists(r["install"])), None) or \
        next((r for r in ok if r["install"]), None) or (ok[0] if ok else None)


def loaded(recs, cwd):
    return choose(recs, cwd)


def installed(cdir, cwd=None, recs=None):
    """[(plugin id, version, updated epoch)] in a Claude config dir: the user records, or with `cwd` the record
    Claude Code loads in that folder (`loaded`)."""
    recs = records(cdir) if recs is None else recs
    return sorted((pid, r["version"], r["at"]) for pid, rs in recs.items() if (r := loaded(rs, cwd)))


def older(a, b):
    """Whether version `a` is older than `b` (numeric parts compared as numbers; a commit id is never older)."""
    def key(v):
        return [int(x) if x.isdigit() else x for x in re.split(r"[.+-]", v)]
    try:
        return key(a) < key(b)
    except TypeError:
        return False


def behind(cdir, cwd, recs=None):
    """[{plugin, version, scope, user_version}] for the plugins whose record loaded in `cwd` is a local or project
    one with an older version than the user record."""
    if not cwd:
        return []
    recs = records(cdir) if recs is None else recs
    out = []
    for pid, rs in sorted(recs.items()):
        here, user = loaded(rs, cwd), loaded(rs, None)
        if here and user and here["scope"] in ("local", "project") and older(here["version"], user["version"]):
            out.append({"plugin": pid, "version": here["version"], "scope": here["scope"],
                        "user_version": user["version"]})
    return out


def orphan_epoch(marker):
    """Epoch written in an `.orphaned_at` marker (ms, s or ISO), else the file's mtime, or None."""
    try:
        raw = marker.read_text().strip()
        at = compact.ts_of(raw) if not raw.isdigit() else int(raw) / (1000 if len(raw) > 11 else 1)
        return at if at is not None else marker.stat().st_mtime
    except OSError:
        return None


def orphans(cdir, now):
    """[(plugin, version, days left)] of old version folders Claude Code will delete."""
    out = []
    for marker in glob.glob(str(Path(cdir) / "plugins" / "cache" / "*" / "*" / "*" / ".orphaned_at")):
        p = Path(marker)
        at = orphan_epoch(p)
        if at is not None:
            out.append((p.parent.parent.name, p.parent.name, round(ORPHAN_DAYS - (now - at) / 86400, 1)))
    return sorted(out)


def orphan_times(cdir, pid):
    """{version: orphaned epoch} of one plugin's (`name@marketplace`) old version folders."""
    name, _, market = pid.partition("@")
    out = {}
    for marker in glob.glob(str(Path(cdir) / "plugins" / "cache" / glob.escape(market) / glob.escape(name) /
                                "*" / ".orphaned_at")):
        at = orphan_epoch(Path(marker))
        if at is not None:
            out[Path(marker).parent.name] = at
    return out


def superseded(cdir, pid, updated, at):
    """(version the agent loaded, or None if unknown; epoch it was superseded) for a plugin updated after
    `at`: the first version orphaned after the agent loaded, or the install of the current version."""
    events = [(t, v) for v, t in orphan_times(cdir, pid).items() if at is not None and t > at]
    return min(events + [(updated, None)], key=lambda e: e[0])[::-1]


def ages(cdir, plugins, at, now):
    """Per stale plugin: the loaded version, days since it was superseded, days to its purge."""
    out = []
    for pid, version, upd in plugins:
        if at is not None and upd <= at:
            continue
        loaded, since = superseded(cdir, pid, upd, at) if at is not None else (None, upd)
        days = round((now - since) / 86400, 1)
        out.append({"plugin": pid, "current": version, "loaded": loaded, "days": days,
                    "purge_in": round(ORPHAN_DAYS - days, 1) if loaded else None})
    return out


def restart_step(age_days, status, hold):
    """The restart ladder for an agent whose oldest stale plugin is `age_days` old: "restart" (idle, no hold),
    "wait" (busy or held), "owner" (busy or held from day 10: a person decides), or None. A read-out only:
    `hk restart` checks its own conditions (HQ lease, start skill, prechecks) before acting."""
    if age_days is None or age_days < RESTART_DAY:
        return None
    idle = status in compact.IDLE and not hold      # background work dies on a restart: not idle here
    if age_days >= DIRECTOR_DAY and not idle:
        return "owner"
    return "restart" if idle else "wait"


def transcript_reload(cdir, sid):
    """Epoch of the last /reload-plugins typed in a conversation (its transcript), or None. Read from the end
    back to the newest one, however far: one further back than compact.TAIL_BYTES went unseen (2026-12-03)."""
    last = None
    for path in glob.glob(str(Path(cdir) / "projects" / "*" / f"{glob.escape(sid)}.jsonl")) if sid else []:
        try:
            for raw in compact.lines_from_end(path):
                if b"<command-name>/reload-plugins</command-name>" not in raw:
                    continue
                try:
                    e = json.loads(raw)
                except ValueError:
                    continue
                content = (e.get("message") or {}).get("content")
                # Only the command typed at the prompt (a string), not text that mentions it.
                if e.get("type") == "user" and isinstance(content, str) and \
                        content.lstrip().startswith("<command-name>/reload-plugins</command-name>"):
                    last = max(last or 0, compact.ts_of(e.get("timestamp")) or 0) or last
                    break
        except OSError:
            continue
    return last


def process_start(sname, pane):
    """Start epoch of the `claude` process in a pane (Herdr's process info + ps), or None."""
    info = herdr.result(sname, "pane", "process-info", "--pane", pane, check=False).get("process_info") or {}
    name = providers.get("claude").process
    pid = next((p.get("pid") for p in info.get("foreground_processes") or []
                if p.get("argv0") == name or (p.get("argv") or [""])[0].endswith(name)), None)
    if not pid:
        return None
    try:
        out = subprocess.run(["ps", "-o", "lstart=", "-p", str(pid)], capture_output=True, text=True,
                             timeout=5, env={**os.environ, "LC_ALL": "C"}).stdout.strip()
        return datetime.strptime(out, "%a %b %d %H:%M:%S %Y").timestamp() if out else None
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return None


def loaded_at(started, mine, reloaded):
    """When an agent last loaded its plugins: the later of its process start and its last reload."""
    times = [t for t in (started, mine, reloaded) if t]
    return max(times) if times else None


def pane_sids(sname, ag, cstate=None):
    """The conversation ids of an agent's pane, current first, each once: a /clear starts a new conversation in
    the same process, and the compact daemon lists the earlier ones (`past_sids`). `cstate` is the daemon's state
    (read when None)."""
    cstate = compact.read_state() if cstate is None else cstate
    sid = (ag.get("agent_session") or {}).get("value") or ""
    past = (cstate.get(f"{sname}/{ag.get('pane_id') or ''}") or {}).get("past_sids") or []
    return list(dict.fromkeys(x for x in [sid, *past] if x))


def agent_loaded_at(sname, cdir, ag, state=None, cstate=None):
    """When one agent (a `herdr agent list` entry) last loaded its plugins, or None if unknown. A /clear starts
    a new conversation in the same process: the reload counts from the pane's earlier conversations too (the
    compact daemon lists them); one in an earlier process is older than this one's start."""
    pane = ag.get("pane_id") or ""
    st = read_state() if state is None else state
    started = process_start(sname, pane) if pane else None
    reloaded = max((t for t in (transcript_reload(cdir, x) for x in pane_sids(sname, ag, cstate)) if t), default=None)
    return loaded_at(started, (st.get(f"{sname}/{pane}") or {}).get("at"), reloaded)


def rows(cfg, now=None, only=None):
    """One row per Claude agent in the running managed sessions; `only` (session names) leaves the other sessions unasked."""
    now = time.time() if now is None else now
    running = herdr.sessions()
    st, cst = read_state(), compact.read_state()
    out = []
    for s in cfg.sessions:
        if not running.get(s.name, {}).get("running") or (only is not None and s.name not in only) \
                or not usage.has_claude(cfg, s):
            continue
        cdir = compact.claude_dir(s)
        recs = records(cdir)
        for ag in herdr.result(s.name, "agent", "list", check=False).get("agents", []):
            if ag.get("agent") != "claude" or not ag.get("pane_id"):
                continue
            plugins = installed(cdir, ag.get("cwd"), recs)
            pane, sid = ag["pane_id"], (ag.get("agent_session") or {}).get("value") or ""
            key = f"{s.name}/{pane}"
            at = agent_loaded_at(s.name, cdir, ag, st, cst)
            stale = [f"{p} {v}" for p, v, upd in plugins if at is None or upd > at]
            age = ages(cdir, plugins, at, now)
            status = ag.get("agent_status", "unknown")
            if status == "working" and compact.turn_end(str(cdir), sid):
                status = "idle (background)"     # turn ended, only background subagents run
            hold = (compact.hold_for(key, now) or {}).get("reason")
            oldest = max((a["days"] for a in age), default=None)
            purge = [a["purge_in"] for a in age if a["purge_in"] is not None]
            out.append({"session": s.name, "agent": ag.get("name") or pane, "pane": pane, "sid": sid,
                        "cdir": str(cdir), "status": status, "seq": ag.get("state_change_seq"),
                        "focused": bool(ag.get("focused")), "loaded_at": local(at) if at else None,
                        "stale": stale, "age": age, "age_days": oldest, "purge_in": min(purge, default=None),
                        "restart_step": restart_step(oldest, status, hold), "hold": hold,
                        "behind": behind(cdir, ag.get("cwd"), recs)})
    return out


def drift(cfg, as_json=False, who=None):
    """Per agent when it loaded its plugins and what is stale, then the cache folders Claude Code is about to purge.
    `who` (a pools.Caller; default: the caller) sets what the pool wall shows: an agent sees the agents of its pool (and
    the pools it sees) and the cache lines of their config folders, a last line (on stderr for `--json`, whose list keeps
    its shape) counts the agents left out; a person sees every pool, under a heading per pool on a config with several."""
    rs = rows(cfg)
    who = who or pools_mod.caller(cfg)
    pool = lambda r: pools_mod.pool_of(cfg, r["session"])       # noqa: E731
    shown, hidden = pools_mod.visible(cfg, who, rs, pool)
    note = pools_mod.hidden_line(hidden, "agent")
    if as_json:
        print(json.dumps(shown, indent=1))
        if note:
            print(note, file=sys.stderr)
        return
    for heading, group in pools_mod.groups(cfg, who, shown, pool):
        if heading:
            print(heading)
        for r in group:
            when = r["loaded_at"] or "unknown         "
            state = "current" if not r["stale"] else f"{len(r['stale'])} stale: " + ", ".join(r["stale"])
            if r["stale"]:
                purge = f", purge in {r['purge_in']:.1f} d" if r["purge_in"] is not None else ""
                state += f" (oldest {r['age_days']:.1f} d{purge})"
            hold = f" [hold: {r['hold']}]" if r["hold"] else ""
            for b in r["behind"]:
                hold += f" [{b['scope']} record behind: {b['plugin']} {b['version']} < {b['user_version']}]"
            flag = {"restart": " [restart due]", "owner": " [to the owner]",
                    "wait": " [restart once idle]"}.get(r["restart_step"], "")
            print(f"{r['session']:<10} {r['agent']:<22} {r['status']:<8} loaded {when}  {state}{hold}{flag}")
    seen = set()
    for s in pools_mod.visible(cfg, who, cfg.sessions, lambda s: pools_mod.pool_of(cfg, s.name))[0]:
        if not usage.has_claude(cfg, s):
            continue
        cdir = compact.claude_dir(s)
        cache = (cdir / "plugins").resolve()
        if cache in seen:
            continue
        seen.add(cache)
        for p, v, days in orphans(cdir, time.time()):
            if days <= 3:
                print(f"! {p} {v}: Claude Code deletes this old version in {max(days, 0):.1f} days ({cache})")
    if note:
        print(note)


def pane_text(sname, agent, lines=80):
    try:
        return str(herdr.call(sname, "agent", "read", agent, "--source", "recent-unwrapped",
                              "--lines", str(lines), timeout=15))
    except herdr.HerdrError:
        return ""


def reload_one(sname, agent):
    """Type /reload-plugins and wait for the "Reloaded:" line. Returns (ok, detail)."""
    wait = VERIFY_SECONDS
    before = pane_text(sname, agent).count(RELOADED)
    herdr.prompt(sname, agent, "/reload-plugins", timeout=15)
    deadline = time.monotonic() + wait       # monotonic: a wall clock step must not end the wait; one read always
    while True:
        time.sleep(2)
        text = pane_text(sname, agent)
        if text.count(RELOADED) > before:
            line = next((ln for ln in reversed(text.splitlines()) if RELOADED in ln), RELOADED)
            return True, line[line.index(RELOADED):].strip()[:200]
        if "--force" in text.split("/reload-plugins")[-1]:
            return False, "refused without --force (would add/remove an MCP/LSP server)"
        if time.monotonic() >= deadline:
            break
    return False, f"no '{RELOADED}' line within {wait}s"


def changed(r):
    """Why the agent is no longer safe to type into (fresh status, seq and hold), or ''."""
    fresh = herdr.result(r["session"], "agent", "get", r["pane"], check=False).get("agent") or {}
    status = fresh.get("agent_status")
    if status == "working" and compact.turn_end(r["cdir"], r["sid"]):
        status = "idle (background)"
    if status != r["status"] or fresh.get("state_change_seq") != r["seq"]:
        return f"changed ({status})"
    hold = compact.hold_for(f"{r['session']}/{r['pane']}", time.time())
    if hold:
        return f"hold ({hold.get('reason')})"
    return ""


def precheck(cfg, r):
    """(ok, why): the same precheck `hk restart` runs (the compact rule's restart_precheck; an agent in
    restart_precheck_required without one fails), so a reload never skips what a restart would check."""
    from . import restart    # late import: restart -> activate
    return restart.precheck(cfg, compact.rule_for(cfg.compact, r["session"], r["agent"]), r["agent"])


def unmatched(every, sessions, agents):
    """Print each `--session` with no agent and each `--agent` with no pane there, so a typo or a wrong session is
    not read as "nothing to reload"."""
    for s in sessions or ():
        if not any(r["session"] == s for r in every):
            print(f"no agent in session {s}")
    where = [r for r in every if not sessions or r["session"] in sessions]
    for a in agents or ():
        if not any(r["agent"] == a for r in where):
            print(f"no agent named {a}" + (f" in session {', '.join(sessions)}" if sessions else ""))


def reload(cfg, sessions=None, agents=None, dry_run=False, as_json=False, attached=None, only=None):
    from .hooks import attached as hooks_attached
    attached = attached or hooks_attached
    now = time.time()
    st = read_state()
    done = []
    every = rows(cfg, now, **({} if only is None else {"only": only}))
    if not as_json:
        unmatched(every, sessions, agents)
    for r in every:
        if not r["stale"] or (sessions and r["session"] not in sessions) or (agents and r["agent"] not in agents):
            continue
        if r["status"] not in (*compact.IDLE, "idle (background)"):
            r.update(action="skip", reason=f"{r['status']}: reload after it goes idle")
        elif r["hold"]:
            r.update(action="skip", reason=f"hold ({r['hold']})")
        elif r["focused"] and attached(r["session"]):
            r.update(action="skip", reason="focused pane in an attached session (someone may be typing)")
        elif not (pre := precheck(cfg, r))[0]:
            r.update(action="skip", reason=pre[1])
        elif dry_run:
            r.update(action="would reload", reason="")
        elif why := changed(r):
            r.update(action="skip", reason=why)
        else:
            try:
                ok, detail = reload_one(r["session"], r["agent"])
            except herdr.InputHeld:     # the operator's draft: nothing typed, the reload is still owed
                r.update(action="skip", reason="unsent text in the input box")
                done.append(r)
                continue
            except herdr.HerdrError as err:
                ok, detail = False, str(err)[:200]
            r.update(action="reloaded" if ok else "failed", reason=detail)
            if ok:
                st[f"{r['session']}/{r['pane']}"] = {"at": time.time(), "agent": r["agent"]}
                write_state(st)
            log({"at": compact.iso(time.time()), "session": r["session"], "pane": r["pane"], "agent": r["agent"],
                 "action": "plugins_reloaded" if ok else "plugins_reload_failed", "reason": detail,
                 "stale": r["stale"]})
        done.append(r)
    for r in done:
        r.pop("cdir", None)
    if as_json:
        print(json.dumps(done, indent=1))
    elif not done and (not (sessions or agents) or any(
            (not sessions or r["session"] in sessions) and (not agents or r["agent"] in agents) for r in every)):
        print("every agent runs the installed plugin versions" if not (sessions or agents)
              else "every matching agent runs the installed plugin versions")
    for r in done if not as_json else []:
        print(f"{r['session']:<10} {r['agent']:<22} {r['action']:<13} {r['reason']}")
    return done


def local(ts):
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")
