# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`hk migrate <from> <to> (--agents a,b | --project p,q | --all)`: move chosen agents of a running Herdr session into
another running session of the same pool. A partial handoff (what is not chosen keeps running) and a join (<to> may
already run agents).

This first part is the plan, made in the foreground before anything is sent or stopped, and the command that prints it
and starts the detached run. The plan writes nothing, in Herdr or in a state file, and calls nothing that starts a
server. A whole-command refusal (the same session, a pool wall, a session that does not run, a handoff or migration in
progress or a marker that cannot be read, an unknown `--agents` name, two sessions of one Claude profile before the
probe result exists, a Herdr that does not answer about <to> or about the other sessions of the pool) leaves `move`
empty. An agent that cannot move is pinned (`--project`, `--all`: it keeps running, with its reason) or, when it was
named with `--agents`, refuses the whole command: the person asked for it, so a typo costs a refusal. An agent's status
is never a reason, only a note; background work, a hold of another holder (the caller's own hold on its pane is
ignored), the same name running in another session of the pool and a slot in <to> that is taken are.

The second part, `run`, is the detached run (`hk handoff --run` dispatches to it on the plan's `kind`): the notice, who
goes, the cases that call everything off, and the per-agent `/exit` with the moved-out ledger written before it. Then
`move`, what is done to the agents whose claude has ended: a process that outlived its `/exit` keeps its agent in
<from>, the conversation is copied (between two profiles) or stays where it is (one profile, resumed in place, behind
the probe gate and the read-back of the pane's `agent_session`), and the folders are trusted in <to>'s profile."""
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import NamedTuple

from . import (
    compact,
    config as config_mod,
    handoff,
    handoff_progress,
    herdr,
    migrate_ledger,
    pools as pools_mod,
    providers,
    reconcile,
    restart,
    switch,
)
from .procargs import brief

# What a probe of Herdr and Claude Code measured about two sessions that share one Claude profile: `None` while it has not
# been measured (`SHARED` is then the refusal); else `{"survives_exit": bool, "clear": [<herdr args, "{pane}" for the pane>]
# | None, "trigger": <text>}` (does an ended agent's pane keep its conversation, what clears it, what makes Herdr resume it).
# Measured with Claude Code 2.1.326 and a real Herdr: after `/exit`, after a `kill -9` and after a server restart the pane
# shows no `agent_session` within 5 s, so there is nothing to clear. A client attaching to a record that outlived the
# server (an agent that was alive when the server stopped) was NOT measured: `shown()` before the start in <to> guards it.
PROBE = {"survives_exit": False, "clear": None,
         "trigger": "no resume was seen after /exit, a kill or a server restart; an attach of a client to a record that "
                    "outlived the server was not measured"}

WHAT = "hk migrate"
OUTLIVED = "claude still running in its pane after /exit"
COORDINATOR = "a built-in coordinator: name it with --agents to move it"
SHARED = ("{src} and {dst} share one Claude profile: sessions of one profile need the Herdr probe result "
          "(not measured yet)")
SAME_PROFILE_OFF = "{src} and {dst} share one Claude profile: [features] migrate_same_profile is false"


class Selector(NamedTuple):
    kind: str                   # "agents" | "project" | "all"
    names: frozenset            # agent names (lower case, as Herdr lists them) or project names; empty for "all"


class Mover(NamedTuple):
    can_move: Callable          # (live row) -> why the agent cannot move, or None


def _claude(row):
    if not row.get("cdir"):
        return f"a claude agent without a conversation in {row['session']}'s profile: nothing to move"
    return None


MOVERS = {"claude": Mover(_claude)}     # keyed by the kind Herdr reports; later stages add the providers' kinds


def can_move(row):
    """Why the agent of this live row cannot move by its kind, or None."""
    mover = MOVERS.get(row["kind"])
    return f"a {row['kind']} agent: moves with providers (stage 4)" if mover is None else mover.can_move(row)


def same_profile(cfg, src, dst):
    """True when the two sessions run one Claude profile: the same real config folder, whatever the profiles are
    called (two profile names cannot share a folder in a loaded config, two sessions of one profile do)."""
    profiles = [cfg.profile(s.profile) for s in (src, dst)]
    if not all(getattr(p, "has_claude", True) for p in profiles):         # no Claude config folder to share: one profile only by its name
        return profiles[0].name == profiles[1].name
    folders = [config_mod.dir_key(p.cdir) for p in profiles]
    return folders[0] == folders[1]


def same_profile_refusal(cfg, src, dst):
    """Why `hk migrate` may not move agents from <src> to <dst> when they run one Claude profile, else None: the probe
    result is missing (`SHARED`), or `[features] migrate_same_profile` is false (`SAME_PROFILE_OFF`)."""
    if not same_profile(cfg, src, dst):
        return None
    if probe_missing():
        return SHARED.format(src=src.name, dst=dst.name)
    if not cfg.feature("migrate_same_profile"):
        return SAME_PROFILE_OFF.format(src=src.name, dst=dst.name)
    return None


def probe_missing():
    """True when sessions of one profile cannot be migrated yet: no probe result, or the pane keeps the ended agent's
    conversation and nothing is known that clears it."""
    return PROBE is None or bool(PROBE.get("survives_exit")) and PROBE.get("clear") is None


def damaged(path):
    """The refusal for a marker file that cannot be read as a handoff or migration marker: it says nothing about who it
    moves, so the plan does not go ahead as if there were none."""
    name = path.stem.removeprefix("active-")
    return (f"{path} is damaged: check it, then delete it (`hk handoff abandon {name}` only archives a marker that "
            "reads)")


def runs_between(src, dst):
    """Why a handoff or migration already touching <from> or <to> (either direction) forbids this one: a parked
    handoff into either, any active marker naming either as its <from> or its <to>, a marker that cannot be read."""
    out = []
    for s in (src, dst):
        if handoff.pending_path(s).exists():
            out.append(f"{s} has a parked handoff ({handoff.pending_path(s)}): `hk handoff resume {s}` first")
    folder = handoff_progress.folder(src)
    for path in sorted(folder.glob("active-*.json")) if folder.exists() else ():
        try:
            m = json.loads(path.read_text())
            if {m["from"], m["to"]} & {src, dst}:
                out.append(f"{handoff_progress.summary(m)}: wait for it, or `hk handoff resume` or `abandon {m['to']}`")
        except FileNotFoundError:           # finished meanwhile
            continue
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            out.append(damaged(path))
    return out


def selected(selector, name, project):
    """Whether the agent `name` (of `project`, or None) is chosen by the selector."""
    if selector.kind == "all":
        return True
    if selector.kind == "agents":
        return name in selector.names
    return project is not None and project.name in selector.names


def claude_in(sname, pane):
    """The pane's foreground claude process, or None. A `pane process-info` that fails raises HerdrError (it is not "no
    claude process": `restart.claude_process` reads that failure as an empty pane), except for a pane that is gone,
    which has none."""
    try:
        return restart.claude_process(sname, pane, check=True)
    except herdr.HerdrError as err:
        if "not_found" in str(err):
            return None
        raise


class Unreadable(Exception):
    """Herdr did not answer a question about a running session the way a session answers."""


def listing(session, what, *args):
    """The list of dicts `herdr <args>` answers for `session` under `what`; `Unreadable` for an error, an answer that is
    not an object, or a list with anything else in it (never a guess: not knowing is not "nobody there")."""
    try:
        r = herdr.call(session, *args)
    except herdr.HerdrError as e:
        raise Unreadable(f"{session}: Herdr did not answer `herdr {' '.join(args)}` ({e})") from None
    items = r.get("result", {}).get(what) if isinstance(r, dict) and isinstance(r.get("result"), dict) else None
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        raise Unreadable(f"{session}: Herdr did not answer `herdr {' '.join(args)}` with a list of {what}")
    return items


def agents_of(session, lists):
    """`agent list` of `session`, read once per plan (`lists` keeps it)."""
    if session not in lists:
        lists[session] = listing(session, "agents", "agent", "list")
    return lists[session]


COLLISION = ("{agent} also runs in {session} (status {status}, conversation {sid}): one name, one instance in a pool; "
             "end it in its pane, leave {agent} out, or move that one the other way "
             "(`hk migrate {session} {src} --agents {agent}`)")


def collisions(cfg, name, src, now, running=None, lists=None):
    """Every other live instance of the agent `name` in the pool of `src`: `{"session", "status", "sid", "pane"}` of each
    row named `name` in the `agent list` of every running session of that pool other than `src` (<to> included), where
    the row's pane still has a claude process (`agent list` keeps an ended agent's record, which must not collide).
    One `agent list` per session (`lists` shares them), never `activate.rows`. `now` is the plan's clock."""
    running = herdr.sessions() if running is None else running
    lists = {} if lists is None else lists
    pool = compact.pool_for(cfg, src.name)
    found = []
    for sname in sorted(running):
        if sname == src.name or not running[sname].get("running") or cfg.session(sname) is None:
            continue
        if compact.pool_for(cfg, sname) != pool:
            continue
        for ag in agents_of(sname, lists):
            pane = ag.get("pane_id")
            if ag.get("name") != name or not pane:
                continue
            try:
                alive = claude_in(sname, pane)
            except herdr.HerdrError as e:
                raise Unreadable(f"{sname}: Herdr did not answer `herdr pane process-info --pane {pane}` ({e})") from None
            if alive:
                found.append({"session": sname, "status": ag.get("agent_status") or "unknown",
                              "sid": (ag.get("agent_session") or {}).get("value") or "", "pane": pane})
    return found


def slots(cfg, dst, rows, lists=None):
    """Where each moving agent starts in <to>: `{agent: {"workspace", "pane", "state", "who"}}` for the rows (`agent`,
    `project`). The slot is the pane of the agent's own name in the Agents tab of the workspace labelled with its
    project (`state`: `free`; `workspace_missing` and `pane_missing`, which `reconcile(no_start=True)` creates;
    `occupied`: the pane has an agent, `who`; `pending`: it shows a conversation Herdr resumes on attach; `no_pane`: the
    layout has no pane for this agent). Reads <to> only; `Unreadable` when Herdr does not answer as it should."""
    lists = {} if lists is None else lists
    out, workspaces, panes = {}, None, {}
    for r in rows:
        proj = cfg.project(r["project"])
        names = [n for n, _ in config_mod.pane_agents(proj, max(proj.pane_count, len(proj.agents)))]
        i = names.index(r["agent"]) if r["agent"] in names else len(names)
        slot = {"workspace": None, "pane": None, "state": "no_pane", "who": None}
        out[r["agent"]] = slot
        if i >= proj.pane_count:
            continue
        if workspaces is None:
            found = listing(dst.name, "workspaces", "workspace", "list")
            if not all(isinstance(w.get("label"), str) and isinstance(w.get("workspace_id"), str) for w in found):
                raise Unreadable(f"{dst.name}: Herdr did not answer `herdr workspace list` with labelled workspaces")
            workspaces = {w["label"]: w["workspace_id"] for w in found}
        ws = workspaces.get(proj.name)
        slot.update(workspace=ws, state="workspace_missing")
        if ws is None:
            continue
        if ws not in panes:
            try:
                panes[ws] = reconcile.agents_tab_panes(dst.name, ws, cfg.tab_label)
            except (herdr.HerdrError, KeyError, IndexError, TypeError, ValueError, AttributeError) as e:
                raise Unreadable(f"{dst.name}: Herdr did not answer `herdr tab list` and `herdr pane list` of workspace "
                                 f"{ws} as a session does ({type(e).__name__}: {e})") from None
        if i >= len(panes[ws]):
            slot["state"] = "pane_missing"
            continue
        pane = panes[ws][i]
        slot.update(pane=pane["pane_id"], state="free")
        if pane.get("agent"):
            who = next((a.get("name") for a in agents_of(dst.name, lists) if a.get("pane_id") == pane["pane_id"]), None)
            slot.update(state="occupied", who=who or pane["agent"])
        elif pane.get("agent_session"):
            slot["state"] = "pending"
    return out


def slot_reason(slot, proj, agent, dst):
    """Why the slot does not take the agent, or None."""
    state = slot["state"]
    if state == "occupied":
        return f"slot occupied: {slot['pane']} of {proj.name} in {dst.name} holds {slot['who']}"
    if state == "pending":
        return f"slot {slot['pane']} of {proj.name} in {dst.name} has a conversation pending resume"
    if state == "no_pane":
        n = proj.pane_count
        return (f"no slot for {agent}: project {proj.name} has {n} pane{'s' if n != 1 else ''} (layout {proj.layout}) "
                f"in {dst.name}")
    return None


def slot_text(slot):
    """What `show` says of a free slot."""
    if slot["state"] == "workspace_missing":
        return "  -> new workspace"
    if slot["state"] == "pane_missing":
        return "  -> new pane"
    return f"  -> pane {slot['pane']}" if slot["state"] == "free" else ""


def plan(cfg, src, dst, selector, now=None, here=(None, None)):
    """What a migration would do: the keys of `handoff.plan` (`from`, `to`, `move`, `left`, `layout` (always None: a
    running <to> keeps its layout), `refusals`, `notes`, `refused` ({agent: [why]}), `conditions`) plus `kind`
    ("migrate"), `release`, `pinned` ([{"agent", "pane", "reason"}]: selected, cannot move, keep running) and `slots`
    (filled by `slots`). `left` holds the agents that are not selected and keep running. With any refusal `move` is
    empty. Writes nothing."""
    now = time.time() if now is None else now
    out = {"from": src.name, "to": dst.name, "move": [], "left": [], "layout": None, "refusals": [], "notes": [],
           "refused": {}, "conditions": {}, "kind": "migrate", "release": migrate_ledger.release(), "pinned": [],
           "slots": {}}
    no = out["refusals"]
    if src.name == dst.name:
        no.append(f"{src.name} and {dst.name} are the same session")
        return out
    why = pools_mod.crossing(cfg, src.name, dst.name, WHAT)     # the wall: before any read, whoever calls
    if why:
        no.append(why)
        return out
    if selector.kind == "project" and (bad := sorted(selector.names - {x.name for x in cfg.projects})):
        no.append(f"--project: no such project: {', '.join(bad)}")      # a typo among valid names is not ignored
        return out
    try:
        running = herdr.sessions()
    except herdr.HerdrError as err:
        no.append(f"Herdr did not answer `herdr session list` ({err})")
        return out
    if not running.get(src.name, {}).get("running"):
        no.append(f"{src.name} is not running: nothing to move")
        return out
    if not running.get(dst.name, {}).get("running"):
        no.append(f"{dst.name} is not running: `hk open {dst.name}` first (a migration never starts a Herdr server)")
        return out
    no.extend(runs_between(src.name, dst.name))
    if switch.handoff_running():
        no.append("a handoff or migration is running (`hk handoff abort` stops it before it stops anything)")
    why = same_profile_refusal(cfg, src, dst)
    if why:
        no.append(why)
    try:
        rows = handoff.live(cfg, src.name, now)
    except herdr.HerdrError as err:
        no.append(f"{src.name}: Herdr did not answer about its agents ({err})")
        return out
    unknown = sorted(selector.names - set(rows)) if selector.kind == "agents" else []
    if unknown:
        no.append(f"--agents: not live in {src.name}: {', '.join(unknown)}")
    targets = {p.name for p in cfg.session_projects(dst)}
    no_claude = providers.not_accepted(cfg.profile(dst.profile), "claude")      # the conversations go to its Claude dir
    sessions, lists = {}, {}
    entries, picked = [], 0
    for name, r in sorted(rows.items()):
        proj = handoff.project_of(cfg, src, name)
        if not selected(selector, name, proj):
            out["left"].append({"agent": name, "pane": r["pane"], "status": r["status"]})
            continue
        picked += 1
        if r.get("cdir"):
            if r["cdir"] not in sessions:
                sessions[r["cdir"]] = handoff.pane_sessions(src.name, r["cdir"])
            r["sid"], note = handoff.own_session(r, sessions[r["cdir"]])
            if note:
                out["notes"].append(f"{src.name}/{name}: {note}")
        me = (src.name, r["pane"]) == tuple(here)
        busy = handoff.conditions(cfg, r, now, own_holds={f"{src.name}/{r['pane']}"} if me else (), working_ok=True)
        if busy:
            out["conditions"][name] = busy
        if r["status"] not in compact.IDLE and not me:
            out["notes"].append(f"{src.name}/{name}: status {r['status']}: its notice is queued; the run waits for "
                                "its answer")
        why = [can_move(r)]
        if proj is None:
            why.append(f"not an agent of a project of {src.name}")
        elif proj.name not in targets:
            why.append(f"project {proj.name} is not in {dst.name}")
        elif no_claude and r.get("cdir"):
            why.append(no_claude)
        elif not Path(proj.path).expanduser().is_dir():
            why.append(f"project folder {proj.path} is gone: its start in {dst.name} would fail after "
                       f"{src.name} stops (restore it, `hk remove {proj.name}`, or leave it out with --agents)")
        if proj is not None and proj.builtin and proj.coordinates is not None and selector.kind != "agents":
            why.append(COORDINATOR)
        why.extend(w + ": retry when it ends" if w.startswith("background work") else w for w in busy)
        why = [w for w in why if w]
        if not why and not no:      # Herdr is asked about other sessions only for an agent that could go
            try:
                for c in collisions(cfg, name, src, now, running=running, lists=lists):
                    why.append(COLLISION.format(agent=name, src=src.name, session=c["session"], status=c["status"],
                                                sid=c["sid"] or "none"))
            except Unreadable as e:
                return unreadable(out, e)
        entries.append((name, r, proj, me, why))
    try:
        out["slots"] = slots(cfg, dst, [{"agent": n, "project": proj.name} for n, _, proj, _, why in entries
                                        if not why and not no], lists=lists)
    except Unreadable as e:
        return unreadable(out, e)
    chosen = []
    for name, r, proj, me, why in entries:
        if name in out["slots"] and (reason := slot_reason(out["slots"][name], proj, name, dst)):
            why = [*why, reason]
        if why and selector.kind == "agents":
            out["refused"][name] = why
            no.extend(f"{src.name}/{name}: {w}" for w in why)
        elif why:
            out["pinned"].append({"agent": name, "pane": r["pane"], "reason": "; ".join(why)})
        else:
            chosen.append({**{k: r.get(k) for k in ("agent", "pane", "sid", "cdir", "status", "cwd")},
                           "project": proj.name if proj else None, "caller": me})
    if not no:
        out["move"] = chosen
        if not chosen:
            no.append(f"no agent selected in {src.name}" if not picked else f"no agent can move from {src.name}")
    return out


def unreadable(out, e):
    """The plan of a Herdr that did not answer: one refusal, nothing chosen on a guess."""
    out["refusals"].append(str(e))
    return out


def show(p, src, dst):
    """Print the plan: the agents that move, those that stay (not chosen, or pinned with their reason), the notes and,
    last, what refuses it."""
    print(f"hk migrate {p['from']} -> {p['to']} (Claude profile {src.profile} -> {dst.profile})")
    for a in p["move"]:
        print(f"  move  {a['agent']:<22} project {a['project'] or '?':<16} {a['status']}"
              + slot_text(p["slots"].get(a["agent"]) or {"state": "?"}) + ("  (the caller)" if a["caller"] else ""))
    for a in p["pinned"]:
        print(f"  pin   {a['agent']:<22} stays in {p['from']}: {a['reason']}")
    for a in p["left"]:
        print(f"  stay  {a['agent']:<22} keeps running in {p['from']}")
    for n in p["notes"]:
        print(f"  note  {n}")
    if p["refusals"]:
        print("not migrating:\n  - " + "\n  - ".join(p["refusals"]))


def migrate(cfg, src, dst, selector, dry_run=False, wait_minutes=handoff.WAIT_MINUTES):
    """The foreground part of `hk migrate`: plan, print it, and start the detached run (`hk handoff --run`, which
    dispatches on the plan's `kind`). True when it went ahead (or would with `dry_run`), False after a refusal."""
    p = plan(cfg, src, dst, selector, here=handoff.caller())
    show(p, src, dst)
    if p["refusals"]:
        return False
    if dry_run:
        print("dry run: nothing sent, nothing stopped")
        return True
    p["wait_minutes"] = wait_minutes
    d = handoff_progress.directory(compact.pool_for(cfg, src.name))         # the pool's own folder
    d.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    plan_path, log_path = d / f"{stamp}.json", d / f"{stamp}.log"
    p["log"] = str(log_path)
    plan_path.write_text(json.dumps(p, indent=1))
    handoff.detach(plan_path, log_path)
    print(f"migration runs detached; log: {log_path}")
    return True


# --- the detached run ------------------------------------------------------------------------------------------

def notice_id(cfg, p):
    """The catalog id of the notice the agents get: the new-conversation text only when the conversation does not
    resume (`[handoff] conversation = "fresh"` between two Claude profiles; one profile always resumes in place)."""
    fresh = cfg.handoff["conversation"] == "fresh" and not same_profile(cfg, cfg.session(p["from"]),
                                                                       cfg.session(p["to"]))
    return "migrate.prepare_fresh" if fresh else "migrate.prepare"


def other_runs(own_pid):
    """The `ps` lines of detached handoff or migration runners other than this process (`switch.handoff_running` would
    see this very run too). An empty list when `ps` cannot be run, as `switch.handoff_running` reads it."""
    try:
        out = subprocess.run(["ps", "-axo", "pid,command"], capture_output=True, text=True, timeout=15).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    found = []
    for line in out.splitlines():
        parts = line.split(None, 1)
        if switch.HANDOFF_NEEDLE in line and parts and parts[0] != str(own_pid):
            found.append(f"{parts[0]} {brief(parts[1])}")
    return found


def refusal(cfg, p, a, wound, row, now):
    """Why the agent `a` of the plan does not go (a word for the report and the cancel text), or ''. `wound` is what
    the notice learned of it, `row` its fresh live row (None: gone from <from>)."""
    name = a["agent"]
    if wound.get("ready") == "defer":
        return "DEFER"
    if wound.get("ready") != "yes":
        return f"no READY in {p.get('wait_minutes', handoff.WAIT_MINUTES)} min"
    if bad := restart.state_ok(wound.get("state") or "", cfg.restart["state_section"]):
        return bad
    if row is None:
        return f"gone from {p['from']}"
    if row.get("cdir"):
        row["sid"], _ = handoff.own_session(row, handoff.pane_sessions(p["from"], row["cdir"]))
    if row.get("sid") != a.get("sid"):
        return f"its conversation changed since the plan ({a.get('sid') or 'none'} -> {row.get('sid') or 'none'})"
    if row["status"] not in compact.IDLE and not a["caller"]:
        return f"still {row['status']}"
    own = {f"{p['from']}/{a['pane']}@{handoff.HOLDER}"} | ({f"{p['from']}/{a['pane']}"} if a["caller"] else set())
    if busy := handoff.conditions(cfg, row, now, own_holds=own, working_ok=True):
        return "; ".join(busy)
    try:
        found = collisions(cfg, name, cfg.session(p["from"]), now)
    except Unreadable as e:
        return str(e)
    if found:
        c = found[0]
        return COLLISION.format(agent=name, src=p["from"], session=c["session"], status=c["status"],
                                sid=c["sid"] or "none")
    return ""


def verdicts(cfg, p, wound, now):
    """Who goes and who stays once the notices were answered (or not): `(go, stay)`, `go` the plan rows that go and
    `stay` {agent: why} for the others. Nothing is sent or changed here."""
    rows = handoff.live(cfg, p["from"], now)
    go, stay = [], {}
    for a in p["move"]:
        why = refusal(cfg, p, a, wound.get(a["agent"]) or {}, rows.get(a["agent"]), now)
        if why:
            stay[a["agent"]] = why
        else:
            go.append(a)
    return go, stay


def called_off(cfg, p, dst):
    """Why the whole migration is called off (nothing stopped), or '': <to> no longer runs, a handoff or migration now
    touches <from> or <to>, or <to> is at its weekly limit."""
    if not herdr.sessions().get(p["to"], {}).get("running"):
        return f"{p['to']} no longer runs"
    if busy := runs_between(p["from"], p["to"]):
        return "; ".join(busy)
    return handoff.limit_reached(cfg, p, dst)


def report_line(total, moved, stay):
    """`moved 1 of 3; stayed: kb (no READY in 10 min), bok (DEFER)`."""
    line = f"moved {moved} of {total}"
    return line + (f"; stayed: {', '.join(f'{n} ({w})' for n, w in stay.items())}" if stay else "")


def exit_agent(cfg, p, a, rule):
    """`/exit` of one going agent: True once its claude process is gone. Business as the restart does it
    (`restart.confirm_exit` picks "Exit and stop tasks" only for session crons alone and otherwise answers "Stay");
    False when it stays up: refused, not gone within the wait, or the prompt was not delivered."""
    r = {"session": p["from"], "agent": a["agent"], "pane": a["pane"], "cdir": a["cdir"], "sid": a["sid"]}
    try:
        herdr.prompt(p["from"], a["agent"], "/exit", timeout=15)
    except herdr.HerdrError as err:
        handoff.log(p, a, "migrate_warning", f"/exit not sent: {err}")
        return False
    handoff.log(p, a, "migrate_exit", f"/exit sent; conversation {a['sid']}")
    if restart.wait_shell(p["from"], a["pane"], restart.EXIT_SECONDS):
        return True
    exited = restart.confirm_exit(r, rule, label=WHAT)
    if exited is None:
        handoff.log(p, a, "migrate_warning", "/exit refused (background work other than crons): it stays")
    elif not exited:
        handoff.log(p, a, "migrate_warning", "claude did not exit within 60 s: it stays")
    return bool(exited)


def release_hold(key):
    restart.set_hold(key, 0, "", release=True)


def run(cfg, p):
    """The detached part of `hk migrate`. True when the run did what it could (nothing moving is not a failure); False
    when it was called off before anything was stopped. Only the agents that answered READY, are idle with a usable
    state file and no hold, background work or second instance go; the others are told and keep running. The moved-out
    ledger entry of each going agent is written before its `/exit` and marked `moved` after it."""
    if handoff.walled(cfg, p["from"], p["to"], WHAT):
        return False
    why = same_profile_refusal(cfg, cfg.session(p["from"]), cfg.session(p["to"]))
    if why:
        return handoff.stopped(cfg, p, why, ())
    p.setdefault("started", time.time())
    if other_runs(os.getpid()):       # two runners started together both stand down (each sees the other's line)
        return handoff.stopped(cfg, p, "another handoff or migration is running", ())
    keys = {a["agent"]: f"{p['from']}/{a['pane']}@{handoff.HOLDER}" for a in p["move"]}
    minutes = p.get("wait_minutes", handoff.WAIT_MINUTES) + handoff.COMPACT_MINUTES + handoff.SWITCH_MINUTES
    for key in keys.values():
        restart.set_hold(key, minutes, "migrate")
    try:
        return go_on(cfg, p, cfg.session(p["to"]), keys)
    finally:
        for key in keys.values():
            release_hold(key)


def go_on(cfg, p, dst, keys):
    names = list(keys)
    off = "called off (hk handoff abort)"
    if handoff.aborted(p):
        return handoff.stopped(cfg, p, off)
    if not same_profile(cfg, cfg.session(p["from"]), dst):
        handoff.precompact(cfg, p)
    if handoff.aborted(p):
        return handoff.stopped(cfg, p, off)
    wound = handoff.wind_down(cfg, p)
    if handoff.aborted(p):
        return handoff.stopped(cfg, p, off, names)
    try:
        problem = called_off(cfg, p, dst)
        verdict = None if problem else verdicts(cfg, p, wound, time.time())
    except herdr.HerdrError as err:     # the notices went out: the agents are told it is called off
        return handoff.stopped(cfg, p, f"Herdr did not answer ({err})", names)
    if problem:
        return handoff.stopped(cfg, p, problem, names)
    go, stay = verdict
    for a in p["move"]:
        if a["agent"] in stay:
            tell_stays(cfg, p, a, stay[a["agent"]], keys)
    total = len(p["move"])
    p["total"] = total                  # "moved N of M": M survives into the marker, for a resume's report
    p["stayed"] = stay
    if go and handoff.aborted(p):       # still before the first /exit
        for a in go:
            handoff.cancel(cfg, p, a["agent"], off)
        return handoff.stopped(cfg, p, off)
    if not go:
        return nothing_goes(p, total, stay)
    go = write_ledger(cfg, p, go, stay, keys)
    if go:
        go = last_look(cfg, p, go, stay, keys)
    if not go:
        return nothing_goes(p, total, stay)
    p["move"] = go
    try:
        handoff_progress.begin(p)       # from here on nothing but this run starts the plan's agents in <to>
    except OSError as err:              # nothing is stopped yet: everybody stays and the entries are taken back
        return unwritten(cfg, p, go, stay, keys, total, err)
    exited = exit_all(cfg, p, go, stay, keys)
    handoff_progress.note(p["to"], move=exited, stayed=stay, progress=kept(p["to"], exited))
    for a in exited:
        mark_moved(p, a)
    if not exited:
        handoff_progress.finish(p, "done")
        return nothing_goes(p, total, stay)
    p["move"] = exited
    report = {a["agent"]: {"ready": wound[a["agent"]]["ready"], "started": "", "resumed": "", "note": ""}
              for a in exited}
    moved = move(cfg, p, cfg.session(p["from"]), dst, exited, wound, report)
    if not p["move"]:
        if not p.get("blocked"):        # every claude stayed: nobody moved, nothing to start
            handoff_progress.finish(p, "done")
            return nothing_goes(p, total, p["stayed"])
        return held_back(p, total)
    report = {name: row for name, row in report.items() if name in {a["agent"] for a in p["move"]}}
    return handoff.start_in(cfg, p, dst, wound, moved, report)      # the handoff's own start, report and end


def held_back(p, total):
    """Every agent that left <from> is held back (a process still ending, a pane still showing its conversation): the
    marker stays for `hk handoff resume`, and the report says so."""
    summary = (f"{handoff.label(p)} {p['from']} -> {p['to']}: "
               + "; ".join([report_line(total, 0, p["stayed"]), *p["blocked"].values()]))
    summary += handoff.end(p, False) + f"; {handoff.way_back(p)}"
    handoff.log(p, {}, "handoff_failed", summary, session=p["to"])
    handoff.say(summary)
    compact.alarm(p["to"], summary)
    return False


def wait_gone(p, src, panes):
    """Wait until no claude process of <from> lives in the panes `panes` (the exited agents': the other agents of <from>
    run on purpose, so `handoff.wait_for_exit`, which waits for all of them, is not used). The panes whose process is
    still alive after `handoff.EXIT_SECONDS`; a process whose pane cannot be told is nobody's of these."""
    cdirs = {a["cdir"] or str(compact.claude_dir(src)) for a in p["move"] if a["pane"] in panes}
    deadline = time.time() + handoff.EXIT_SECONDS
    while True:
        procs = [x for cdir in sorted(cdirs) for x in handoff.claude_procs(p["from"], cdir)]
        alive = {pane for _, pane in procs if pane in panes}
        if not alive or time.time() >= deadline:
            for pid, pane in procs:
                if not pane:            # whose it is cannot be told: it is not waited for, but it is not hidden either
                    handoff.log(p, {}, "migrate_warning", f"claude process {pid} of {p['from']} has no pane "
                                "(HERDR_PANE_ID): not waited for")
            return alive
        time.sleep(2)


def clear_ended_name(r):
    """Take the name off the ended agent's record (`agent rename <pane> --clear`) so nothing in <from> keeps it, only
    when `agent get` shows this pane's own record with status `done` and no claude runs in the pane. True when the
    name was taken off; a record that is gone (the real CLI probably answers `agent_not_found`) or a refused rename is
    False, never an error."""
    try:
        rec = herdr.result(r["session"], "agent", "get", r["pane"]).get("agent") or {}
    except herdr.HerdrError:
        return False
    if rec.get("pane_id") != r["pane"] or rec.get("agent_status") != "done" or restart.claude_process(
            r["session"], r["pane"]):
        return False
    try:
        herdr.call(r["session"], "agent", "rename", r["pane"], "--clear", timeout=15)
    except herdr.HerdrError:
        return False
    return True


def release_record(p, a):
    """The probe's command that takes the pane's saved conversation off (`PROBE["clear"]`, `{pane}` filled in), for an
    agent of one profile; nothing when the probe knows none. A refusal is logged: the read-back decides."""
    clear = (PROBE or {}).get("clear")
    if not clear:
        return
    try:
        herdr.call(p["from"], *(x.replace("{pane}", a["pane"]) for x in clear), timeout=15)
    except herdr.HerdrError as err:
        handoff.log(p, a, "handoff_warning", f"clearing the pane's record failed: {err}")


def shown(p, a):
    """Whether the pane of <from> still shows `agent_session` (Herdr would resume a conversation there that a second
    process is about to write): True or False; None when Herdr does not answer. A pane that is not listed shows nothing."""
    try:
        panes = herdr.result(p["from"], "pane", "list").get("panes") or []
    except herdr.HerdrError:
        return None
    return any(x.get("pane_id") == a["pane"] and x.get("agent_session") for x in panes)


def release_pane(cfg, p, a):
    """What takes a same-profile agent's saved conversation off its pane of <from> (its claude is gone): the ended
    name taken off the record and the probe's clear. Nothing is cleared while a process may still write."""
    clear_ended_name({"session": p["from"], "agent": a["agent"], "pane": a["pane"]})
    release_record(p, a)


def pane_state(cfg, p, a):
    """What is left of the claude of agent `a` in its pane of <from> after its `/exit`: `claude` (a claude process in the
    pane's foreground: it is alive), `ending` (only a shell in front, but a claude process of that pane is still
    alive), `gone`, or `unknown` (Herdr does not answer about the pane). Only `claude` shows the agent alive: nothing
    is typed to a pane for any other state."""
    try:
        if herdr.sessions().get(p["from"], {}).get("running") and claude_in(p["from"], a["pane"]):
            return "claude"
    except herdr.HerdrError:
        return "unknown"
    cdir = a.get("cdir") or str(compact.claude_dir(cfg.session(p["from"])))
    if any(pane == a["pane"] for _, pane in handoff.claude_procs(p["from"], cdir)):
        return "ending"
    return "gone"


def ending_text(p, a, state):
    what = ("cannot be read" if state == "unknown" else "has a claude process that is still ending")
    return (f"{a['agent']}: {p['from']}'s pane {a['pane']} {what} after /exit: held back, not started in {p['to']}, so no "
            "second process writes its conversation")


def recheck(cfg, p, a):
    """Why the agent `a`, held back by a migration, still cannot start in <to>, or '': a claude process of its pane in
    <from> is still alive or cannot be looked at, or (one profile) the pane still shows its conversation."""
    state = pane_state(cfg, p, a)
    if state == "claude":
        return f"{a['agent']}: claude runs in {p['from']}'s pane {a['pane']}: not started in {p['to']}"
    if state != "gone":
        return ending_text(p, a, state)
    if same_profile(cfg, cfg.session(p["from"]), cfg.session(p["to"])):
        release_pane(cfg, p, a)         # `move` skipped it for an agent held back: the process is gone only now
        if (still := shown(p, a)) is not False:
            return blocked_text(p, a, unreadable=still is None)
    return ""


def release_blocked(cfg, p, wound, moved, a):
    """A held-back agent that `recheck` lets go: its conversation is copied now when it was not (a process that was
    still ending could write it), its folder trusted, and within one profile it resumes in place. Changes `wound` and
    `moved`."""
    name = a["agent"]
    if name in moved:
        return
    src, dst, stamp = cfg.session(p["from"]), cfg.session(p["to"]), datetime.now().strftime("%Y%m%dT%H%M%S")
    same = same_profile(cfg, src, dst)
    try:
        moved[name] = handoff.copy_conversation(a["cdir"] or compact.claude_dir(src), compact.claude_dir(dst), a["sid"],
                                                stamp)
    except OSError as err:
        moved[name] = None
        handoff.log(p, a, "handoff_warning", f"conversation not copied: {err}")
    if same:
        wound.setdefault(name, {})["resume"] = True
    else:
        handoff.trust(cfg, {**p, "move": [a]}, src, dst, stamp)


def blocked_text(p, a, unreadable=False):
    what = ("cannot be read (Herdr does not answer)" if unreadable
            else "still shows its conversation (agent_session) after its claude ended")
    return f"{a['agent']}: {p['from']}'s pane {a['pane']} {what}: not started in {p['to']}, so no second process writes it"


def move(cfg, p, src, dst, go, wound, report):
    """What follows the exits, for the agents `go` (their claude is gone, their ledger entry is `moved`, `p["move"]` is
    `go`): an agent whose claude process outlived its `/exit` stays where it is (ledger entry out, cancel text, the
    marker narrowed); then per agent the ended name taken off and, within one profile, the probe's clear and the
    read-back (a record still shown blocks that agent's start: alarm, marker and ledger kept, `p["blocked"]`); the
    conversation copied between two profiles (nothing copied within one: it is resumed in place, `wound[agent]
    ["resume"]`) and the folders trusted in <to>'s profile; `wound` and `moved` noted in the marker. `p["move"]` ends
    as the agents to start; `report` rows get their note. Returns `moved`, {agent: relative paths | None}."""
    same = same_profile(cfg, src, dst)
    keys = {a["agent"]: f"{p['from']}/{a['pane']}@{handoff.HOLDER}" for a in go}
    suspect = set(p.pop("suspect", ()))         # the exits that were not seen to end claude (exit_all)
    alive = wait_gone(p, src, {a["pane"] for a in go})
    stays, ending = [], {}
    for a in go:                                # the final look, for the agents that may still have a claude
        if a["pane"] not in alive and a["agent"] not in suspect:
            continue
        state = pane_state(cfg, p, a)
        if state == "claude":                   # in the foreground: it is alive, so it stays and is told
            stays.append(a)
        elif state != "gone":                   # a process still ending, or not readable: held back, nothing typed
            ending[a["agent"]] = ending_text(p, a, state)
    for a in stays:
        p["stayed"][a["agent"]] = OUTLIVED
        drop_entry(p, a)
        tell_stays(cfg, p, a, OUTLIVED, keys)
    go = [a for a in go if a not in stays]
    if stays:
        p["move"] = go
        handoff_progress.note(p["to"], move=go, stayed=p["stayed"], progress=kept(p["to"], go))
    stamp, dcdir, moved, blocked = datetime.now().strftime("%Y%m%dT%H%M%S"), compact.claude_dir(dst), {}, dict(ending)
    for a in go:
        name = a["agent"]
        if name in ending:                      # nothing is copied while a process may still write the conversation
            report[name]["note"] = ending[name]
            continue
        clear_ended_name({"session": p["from"], "agent": name, "pane": a["pane"]})
        if same:
            wound.setdefault(name, {})["resume"] = True
            release_record(p, a)
            if (still := shown(p, a)) is not False:
                blocked[name] = report[name]["note"] = blocked_text(p, a, unreadable=still is None)
        try:
            moved[name] = handoff.copy_conversation(a["cdir"] or compact.claude_dir(src), dcdir, a["sid"], stamp)
        except OSError as err:
            moved[name] = None
            handoff.log(p, a, "handoff_warning", f"conversation not copied: {err}")
        if moved[name]:
            handoff.log(p, a, "handoff_copied", (f"conversation {a['sid']} stays in place in {dcdir} (one profile)" if same
                                                 else f"conversation {a['sid']} to {dcdir}"), session=p["to"])
        else:
            report[name]["note"] = "conversation not moved: fresh start from the state file"
            handoff.log(p, a, "handoff_fallback", "no transcript copied: fresh start from the state file",
                        session=p["to"])
    p["move"] = [a for a in go if a["agent"] not in ending]
    if not same and p["move"]:
        handoff.trust(cfg, p, src, dst, stamp)
    p["blocked"] = blocked
    handoff_progress.note(p["to"], wound=wound, moved=moved, blocked=blocked)
    if blocked and len(blocked) < len(go):      # every agent held back: `held_back` says it, once, with the way back
        handoff.failed(p, "; ".join(blocked.values()))
    p["move"] = [a for a in go if a["agent"] not in blocked]
    return moved


def nothing_goes(p, total, stay):
    line = report_line(total, 0, stay)
    handoff.log(p, {}, "migrate_done", line)
    handoff.say(line)
    compact.alarm(p["from"], f"{handoff.label(p)} {p['from']} -> {p['to']}: {line}")
    return True


def write_ledger(cfg, p, go, stay, keys):
    """The ledger entry (`moving`) of every going agent, before any `/exit`: an agent whose entry cannot be written (no
    conversation id) stays. A ledger that cannot be written at all (damaged) keeps everybody where they are."""
    kept, written, told = [], [], set()
    for a in go:
        try:
            migrate_ledger.add(p["from"], a["agent"], p["to"], a["sid"], "moving", p.get("release"))
        except ValueError:
            why = "no conversation id to record: nothing can be moved"
        except migrate_ledger.LedgerError as err:
            for name in written:
                try:
                    migrate_ledger.remove(p["from"], [name])
                except migrate_ledger.LedgerError:
                    pass
            for x in go:
                if x["agent"] in told:          # told already, with its own reason: once is enough
                    continue
                stay[x["agent"]] = f"the moved-out ledger cannot be written: {err}"
                tell_stays(cfg, p, x, stay[x["agent"]], keys)
            return []
        else:
            written.append(a["agent"])
            kept.append(a)
            continue
        stay[a["agent"]] = why
        told.add(a["agent"])
        tell_stays(cfg, p, a, why, keys)
    return kept


def last_look(cfg, p, go, stay, keys):
    """The going agents once more, just before the marker and the first `/exit` (the verdicts are older: the notices,
    the cancel texts and the ledger took time): one that began work meanwhile, or is gone, stays (its entry taken out,
    the cancel text typed). The caller's own agent counts as idle, as in `refusal`. A Herdr that does not answer keeps
    everybody in place: nobody is stopped on a status that could not be read."""
    try:
        rows = handoff.live(cfg, p["from"], time.time())
    except herdr.HerdrError as err:
        why = f"Herdr did not answer at the last look ({err})"
        for a in go:
            stay[a["agent"]] = why
            drop_entry(p, a)
            tell_stays(cfg, p, a, why, keys)
        return []
    kept = []
    for a in go:
        row = rows.get(a["agent"])
        why = (f"gone from {p['from']}" if row is None else
               f"still {row['status']}" if row["status"] not in compact.IDLE and not a["caller"] else "")
        if not why:
            kept.append(a)
            continue
        stay[a["agent"]] = why
        drop_entry(p, a)
        tell_stays(cfg, p, a, why, keys)
    return free_slots(cfg, p, kept, stay, keys)


def free_slots(cfg, p, go, stay, keys):
    """The slot of each going agent in <to> read again (the plan's reading is older): one another agent took, or that
    holds a conversation pending resume, keeps its agent in place, with the reason in the report. A <to> that cannot be
    read keeps everybody in place."""
    if not go:
        return go
    unreadable = None
    try:
        found = slots(cfg, cfg.session(p["to"]), [{"agent": a["agent"], "project": a["project"]} for a in go])
    except Unreadable as err:
        unreadable = f"Herdr did not answer at the last look ({err})"
        found = {}
    kept = []
    for a in go:
        slot = found.get(a["agent"])
        why = unreadable or (slot_reason(slot, cfg.project(a["project"]), a["agent"], cfg.session(p["to"]))
                             if slot is not None else None)
        if not why:
            kept.append(a)
            continue
        stay[a["agent"]] = why
        drop_entry(p, a)
        tell_stays(cfg, p, a, why, keys)
    return kept


def tell_stays(cfg, p, a, why, keys):
    """The agent of the plan stays: its hold is released, the log and the run's output say why, and it gets the cancel
    text (nothing else is ever sent to it)."""
    release_hold(keys[a["agent"]])
    handoff.log(p, a, "handoff_stays", why)
    handoff.cancel(cfg, p, a["agent"], why)
    handoff.say(f"{a['agent']}: stays ({why})")


def exit_all(cfg, p, go, stay, keys):
    """`/exit` for every going agent at once. The agents that are gone (the plan rows) are returned. One whose exit was
    not seen to end claude is looked at once more: only a claude demonstrably in the pane's foreground stays (ledger
    entry taken out, cancel text typed); one that has ended by now, or whose process is still ending or cannot be
    looked at, goes on as exited and `p["suspect"]` names it for `move`, which decides (a cancel text typed into a
    shell would be a command)."""
    rules = {a["agent"]: compact.rule_for(cfg.compact, p["from"], a["agent"]) for a in go}
    with ThreadPoolExecutor(max_workers=len(go)) as pool:
        futures = {a["agent"]: pool.submit(exit_agent, cfg, p, a, rules[a["agent"]]) for a in go}
    exited, suspect = [], []
    for a in go:
        try:
            ok = futures[a["agent"]].result()
        except Exception as err:     # noqa: BLE001 - one agent's failure never takes the others' exit with it
            handoff.log(p, a, "migrate_warning", f"/exit failed unexpectedly: {type(err).__name__}: {err}")
            ok = False
        if not ok and pane_state(cfg, p, a) != "claude":
            handoff.log(p, a, "migrate_warning", "claude was not seen to end within the wait, and is not in the "
                        "pane's foreground now: settled after the exits")
            suspect.append(a["agent"])
            ok = True
        if ok:
            exited.append(a)
            continue
        stay[a["agent"]] = "/exit refused or claude did not exit"
        drop_entry(p, a)
        tell_stays(cfg, p, a, stay[a["agent"]], keys)
    p["suspect"] = suspect
    return exited


def drop_entry(p, a):
    """The agent's ledger entry taken out (it stays in <from>); a ledger that cannot be written is a warning that says
    the entry still names the agent as moved."""
    try:
        migrate_ledger.remove(p["from"], [a["agent"]])
    except migrate_ledger.LedgerError as err:
        handoff.log(p, a, "migrate_warning", f"ledger entry not removed: {err}; it still says {a['agent']} moved to "
                    f"{p['to']}: `hk migrate --undo {p['from']} --agents {a['agent']}` takes it out")


def unwritten(cfg, p, go, stay, keys, total, err):
    """The marker could not be written (before any `/exit`): the entries just written are taken back and everybody stays."""
    why = f"the migration marker cannot be written: {err}"
    try:
        migrate_ledger.remove(p["from"], [a["agent"] for a in go])
    except migrate_ledger.LedgerError as e2:
        handoff.log(p, {}, "migrate_warning", f"ledger entries not taken back: {e2}")
    for a in go:
        stay[a["agent"]] = why
        tell_stays(cfg, p, a, why, keys)
    return nothing_goes(p, total, stay)


def kept(to, exited):
    """The marker's progress of the agents that exited only (a staying agent has nothing to start in <to>)."""
    m = handoff_progress.load(to) or {}
    names = {a["agent"] for a in exited}
    return {k: v for k, v in (m.get("progress") or {}).items() if k in names}


def mark_moved(p, a):
    try:
        migrate_ledger.mark(p["from"], a["agent"], "moved")
    except KeyError:        # taken out meanwhile (`--undo`): the conversation is still copied and started
        handoff.log(p, a, "migrate_warning", "its ledger entry is gone: not marked moved")
    except migrate_ledger.LedgerError as err:
        handoff.log(p, a, "migrate_warning", f"ledger not marked moved: {err}")


# --- the ledger in use: status, settle, undo -------------------------------------------------------------------

def age_text(seconds):
    """`40s`, `5m`, `2h`, `3d`: how long ago, in the one coarsest unit."""
    seconds = max(0, int(seconds))
    for unit, size in (("d", 86400), ("h", 3600), ("m", 60)):
        if seconds >= size:
            return f"{seconds // size}{unit}"
    return f"{seconds}s"


def running_sessions():
    """{session: {"running": bool}} of Herdr, or None when it does not answer (nothing is guessed from that)."""
    try:
        return herdr.sessions()
    except herdr.HerdrError:
        return None


def live_in(running, sname, agent):
    """True only when session `sname` runs and its agent list names `agent` (not knowing counts as no)."""
    return bool(running and running.get(sname, {}).get("running") and handoff.agent_up(sname, agent))


def agent_state(running, sname, agent):
    """`live` (session `sname` runs and lists `agent`), `down` (Herdr says the session does not run, or lists no such agent),
    or `unknown` (Herdr does not answer `session list` or `agent list` of a session it says runs): only `down` is proof
    that the agent is not running there."""
    if running is None:
        return "unknown"
    if not running.get(sname, {}).get("running"):
        return "down"
    try:
        rows = listing(sname, "agents", "agent", "list")        # an exit code, a wrong shape: not knowing, never "down"
    except Unreadable:
        return "unknown"
    return "live" if any(r.get("name") == agent for r in rows) else "down"


def still_in(sname, agent):
    """True when `agent` of `sname` has a claude process in its pane (an ended agent's record, which Herdr keeps, is not
    it), False when it has none or no record, None when Herdr does not answer."""
    try:
        rows = listing(sname, "agents", "agent", "list")
        pane = next((r.get("pane_id") for r in rows if r.get("name") == agent), None)
        return bool(pane and claude_in(sname, pane))
    except (Unreadable, herdr.HerdrError):
        return None


def locate(running, src, agent, entry):
    """Where the agent of a ledger entry runs now: `to` (the session it moved to), `from` (the run ended before its `/exit`:
    it never left), `nowhere`, or `unknown` (Herdr does not answer)."""
    if running is None:
        return "unknown"
    state = agent_state(running, entry["to"], agent)
    if state == "live":
        return "to"
    if state == "unknown":              # an agent list that fails is no proof that the agent is not there
        return "unknown"
    if entry["state"] == "moving" and running.get(src, {}).get("running"):
        here = still_in(src, agent)
        if here is None:
            return "unknown"
        if here:
            return "from"
    return "nowhere"


def ghost(running, src, agent, entry):
    """True when a pane of <from> `src` still shows the conversation of a ledger entry with no agent in it (Herdr would
    resume it on attach, or when <from> restarts: the agent would run twice). Found by the conversation's id, or by the
    pane of the ended record that still has the agent's name. A read only; False when <from> is not running or Herdr does
    not answer."""
    if not (running and running.get(src, {}).get("running")):
        return False
    try:
        panes = [x for x in herdr.result(src, "pane", "list").get("panes") or [] if isinstance(x, dict)]
        records = herdr.result(src, "agent", "list", check=False).get("agents") or []
    except herdr.HerdrError:
        return False
    named = {r.get("pane_id") for r in records if isinstance(r, dict) and r.get("name") == agent}

    def shows(x):
        sess = x.get("agent_session")
        return bool(sess) and not x.get("agent") and (
            (isinstance(sess, dict) and sess.get("value") == entry["sid"]) or x.get("pane_id") in named)
    return any(shows(x) for x in panes)


def where_text(row):
    return {"to": f"runs in {row['to']}", "from": f"not moved: still runs in {row['from']}", "nowhere": "runs nowhere",
            "unknown": "unknown (Herdr did not answer)"}[row["where"]]


def ledger_rows(cfg, now, locate_in=None):
    """[row] of every ledger entry of the config's sessions (`kind` "entry": from, agent, to, state, age, release, where)
    and, where a ledger cannot be read, one `error` row naming the file. `locate_in(session)` says whether to ask Herdr
    where the entries of that session's agents run; a row not located has `where` None (a view that hides it anyway
    asks nothing about it)."""
    out, known = [], []
    for s in cfg.sessions:
        try:
            entries = migrate_ledger.read(s.name)
        except migrate_ledger.LedgerError as err:
            out.append({"kind": "error", "from": s.name, "file": str(migrate_ledger.path(s.name)), "error": str(err)})
            continue
        for agent, e in sorted(entries.items()):
            here = None
            if locate_in is None or locate_in(s.name):
                if not known:           # one `session list` for all, and none when there is nothing to place
                    known.append(running_sessions())
                here = locate(known[0], s.name, agent, e)
            out.append({"kind": "entry", "from": s.name, "agent": agent, "to": e["to"], "state": e["state"],
                        "age": max(0, int(now - e["at"])), "release": e["release"], "where": here})
    return out


def run_rows(cfg):
    """[row] of the migrations in progress or kept for `hk handoff resume` (`kind` "run": from, to, summary, stale), one
    for each active marker of every pool that is a migrate marker; a marker that cannot be read is an `error` row."""
    out = []
    for pool in sorted({config_mod.DEFAULT_POOL, *(p.name for p in cfg.pools)}):
        folder = handoff_progress.directory(pool)
        for path in sorted(folder.glob("active-*.json")) if folder.exists() else ():
            try:
                m = json.loads(path.read_text())
                if handoff_progress.is_migrate(m):
                    out.append({"kind": "run", "from": m["from"], "to": m["to"], "summary": handoff_progress.summary(m),
                                "stale": handoff_progress.stale(m)})
            except FileNotFoundError:
                continue
            except (OSError, ValueError, KeyError, TypeError, AttributeError):
                out.append({"kind": "error", "from": None, "file": str(path), "error": damaged(path)})
    return out


def status_text(rows):
    """The printed lines of the visible rows: the entries aligned, then the runs, then the errors."""
    entries = [r for r in rows if r["kind"] == "entry"]
    left = max((len(f"{r['from']}/{r['agent']}") for r in entries), default=0)
    to = max((len(r["to"]) for r in entries), default=0)
    ages = [age_text(r["age"]) for r in entries]
    wide = max((len(x) for x in ages), default=0)
    lines = [f"  {r['from'] + '/' + r['agent']:<{left}} -> {r['to']:<{to}}  {r['state']:<6}  {age:<{wide}}  {where_text(r)}"
             for r, age in zip(entries, ages, strict=True)]
    for r in rows:
        if r["kind"] == "run":
            lines.append(f"  run   {r['summary']}" + (f" (its run is gone: `hk handoff resume {r['to']}`)" if r["stale"] else ""))
    for r in rows:
        if r["kind"] == "error":
            who = r["from"]
            way = (f"; `hk migrate --undo {who} --force` (or `--settle`) sets the file aside" if who and "out-" in r["file"]
                   else "")
            lines.append(f"  error {r['error']}{way}")
    return lines


def status(cfg, who, as_json=False, now=None):
    """`hk migrate status`: the moved-out ledger of every session and the migrations in progress, through the pool wall (an
    agent sees its pool's rows and a line counts the rest; a person sees every pool under a heading). Exit code: 1 when a
    ledger or a marker cannot be read, else 0."""
    now = time.time() if now is None else now
    def seen(sname):
        return bool(pools_mod.visible(cfg, who, [sname], lambda n: pools_mod.pool_of(cfg, n))[0])
    rows = ledger_rows(cfg, now, seen) + run_rows(cfg)
    shown, hidden = pools_mod.visible(cfg, who, rows, lambda r: pools_mod.pool_of(cfg, r["from"]))
    if as_json:
        print(json.dumps(shown, indent=2))
    elif not shown and not hidden:
        print("nothing moved out, no migration in progress")
    else:
        for heading, group in pools_mod.groups(cfg, who, shown, lambda r: pools_mod.pool_of(cfg, r["from"])):
            if heading:
                print(heading)
            if group:
                print("\n".join(status_text(group)))
    if hidden:      # the list keeps its shape: with --json the count goes to stderr, stdout stays valid JSON
        print(pools_mod.hidden_line(hidden, "entry", "entries"), file=sys.stderr if as_json else sys.stdout)
    return 1 if any(r["kind"] == "error" for r in shown) else 0


def refuse_lines(verb, name, lines):
    print(f"hk migrate {verb} {name}: not done, nothing was removed:\n  - " + "\n  - ".join(lines), file=sys.stderr)
    return False


def damaged_ledger(name, verb, agents, force, err):
    """`--settle`/`--undo` of a ledger that cannot be read: the one way on is `--force`, which sets the whole file aside
    (`<file>.bak-<time>`, nothing deleted) and so ends every entry in it: the entries cannot be read, so neither can an
    `--agents` list be honoured nor a liveness be checked."""
    path = migrate_ledger.path(name)
    if not force:
        print(f"hk migrate {verb} {name}: {err}; `hk migrate {verb} {name} --force` sets the file aside "
              f"({path.name}.bak-<time>, in the same folder) and ends every entry in it", file=sys.stderr)
        return False
    if agents is not None:
        print(f"hk migrate {verb} {name}: --agents cannot be honoured, {path} cannot be read; --force alone sets the "
              f"whole file aside", file=sys.stderr)
        return False
    dest = migrate_ledger.set_aside(name)
    action = "migrate_undone" if verb == "--undo" else "migrate_settled"
    handoff.log({"kind": "migrate", "from": name}, {}, action, f"{path} could not be read ({err}); set aside as {dest}")
    print(f"hk migrate {verb} {name}: the ledger of {name} could not be read; it is set aside as {dest}, nothing in it "
          f"was read, so {name} may start every agent it lists now: check that none runs elsewhere (`hk status`, "
          f"`hk migrate status`)")
    return True


def kept_marker(src, entry, agent):
    """The migration marker into `entry["to"]` that still lists `agent` as one of its agents of `src`, or None."""
    m = handoff_progress.load(entry["to"])
    if m and handoff_progress.is_migrate(m) and m.get("from") == src and agent in handoff_progress.plan_agents(m):
        return m
    return None


def leave_marker(src, to, names):
    """`--undo` of agents that a kept marker (its run is gone) of the migration `src` -> `to` still lists: they leave it,
    or `hk handoff resume <to>` would start them in <to> as well as in <from>. A marker left with no agent is removed
    (a migration leaves no `last-from`)."""
    with handoff_progress.locked(to):
        m = handoff_progress.load(to)
        if m is None or not handoff_progress.is_migrate(m) or m.get("from") != src:
            return
        drop = set(names) & handoff_progress.plan_agents(m)
        if not drop:
            return
        m["move"] = [a for a in m.get("move", []) if a["agent"] not in drop]
        for key in ("progress", "blocked", "wound", "moved", "stayed"):
            if isinstance(m.get(key), dict):
                for a in drop:
                    m[key].pop(a, None)
        if m["move"]:
            handoff_progress.write(handoff_progress.active_path(to), m)
        else:
            handoff_progress.active_path(to).unlink(missing_ok=True)


def conclude(cfg, src, agents, undo, force=False):
    """`hk migrate --settle|--undo <from> [--agents a,b]`: end the ledger entries of `agents` (None: every entry of <from>).
    All or nothing: every agent is checked first and one refusal leaves the whole ledger as it was. `--settle` confirms a
    move and needs the agent live in <to> (<to> not running counts as not live); `--undo` gives the agent back to <from>
    and refuses while it is live in <to> (the reverse migration is the way then) or <to> does not answer
    (it may be live); an agent that a migration still running
    is moving keeps its entry either way. `--undo` also points the `[[watch]]` that the move repointed back at <from>, and
    takes the agent out of a kept marker. It reads nothing from <from>'s Herdr, so a dead <from> is no obstacle. `force`
    is only the way past a ledger that cannot be read (`damaged_ledger`); no other check gives way to it. True when done
    (or when there was nothing to do)."""
    verb, name = ("--undo" if undo else "--settle"), src.name
    try:
        entries = migrate_ledger.read(name)
    except migrate_ledger.LedgerError as err:
        return damaged_ledger(name, verb, agents, force, err)
    if agents is None and not entries:
        print(f"hk migrate {verb} {name}: nothing moved out of {name}")
        return True
    names = sorted(entries) if agents is None else sorted(agents)
    running, no = running_sessions(), []
    for agent in names:
        e = entries.get(agent)
        if e is None:
            no.append(f"{agent}: no ledger entry in {name} (`hk migrate status` lists them)")
        elif (m := kept_marker(name, e, agent)) and not handoff_progress.stale(m):
            no.append(f"{agent}: the migration {name} -> {e['to']} is still running; its entries stay until it ends "
                      f"(`hk handoff abort` stops it before it stops anything)")
        elif undo and (alive := agent_state(running, e["to"], agent)) != "down":
            no.append(f"{agent}: runs in {e['to']}: use the reverse migration (`hk migrate {e['to']} {name} --agents "
                      f"{agent}`)" if alive == "live" else
                      f"{agent}: {e['to']} did not answer, so it is not known whether {agent} runs there; {name} would "
                      f"start it a second time: try again when {e['to']} answers")
        elif not undo and not live_in(running, e["to"], agent):
            why = (f"{e['to']} is not running" if running is not None and not running.get(e["to"], {}).get("running")
                   else f"{e['to']} lists no such agent" if running is not None else "Herdr did not answer")
            no.append(f"{agent}: not live in {e['to']} ({why}): `hk open {e['to']}` first, or `hk migrate --undo {name} "
                      f"--agents {agent}` gives it back to {name}")
    if no:
        return refuse_lines(verb, name, no)
    if undo:                    # the entries go last: a failure before it leaves them, and the undo can be run again
        try:                    # the conversation each agent resumes when <from> starts it (reconcile reads the hints)
            migrate_ledger.put_back(name, {a: entries[a]["sid"] for a in names})
        except OSError as err:
            print(f"hk migrate --undo {name}: the conversations to resume could not be noted ({err}): {name} starts "
                  f"a new conversation for them", file=sys.stderr)
        for to in sorted({entries[a]["to"] for a in names}):
            mine = [a for a in names if entries[a]["to"] == to]
            leave_marker(name, to, mine)
            handoff.follow_watches(cfg, {"kind": "migrate", "from": to, "to": name,
                                         "move": [{"agent": a} for a in mine]})     # the endpoints swapped
    try:
        gone = migrate_ledger.remove(name, names)
    except migrate_ledger.LedgerError as err:
        return refuse_lines(verb, name, [str(err)])
    if not undo:                # a settled agent belongs to <to>: a note of an earlier `--undo` for it is void
        migrate_ledger.drop_back(name, names)
    if set(gone) != set(names):         # taken out meanwhile (a second `--undo`): it is out, nothing more to do for it
        print(f"hk migrate {verb} {name}: {', '.join(sorted(set(names) - set(gone)))}: already out of the ledger")
        names = [a for a in names if a in gone]
    action = "migrate_undone" if undo else "migrate_settled"
    p = {"kind": "migrate", "from": name}
    for agent in names:
        e = entries[agent]
        handoff.log(p, {"agent": agent}, action, f"{agent} moved to {e['to']} by hk migrate: its ledger entry is "
                    f"removed ({'it starts in ' + name + ' again' if undo else 'it belongs to ' + e['to'] + ' now'})")
    listed = ", ".join(names)
    if undo:
        print(f"hk migrate --undo {name}: {listed} {'is' if len(names) == 1 else 'are'} out of the ledger; {name} starts "
              f"{'it' if len(names) == 1 else 'them'} again (hk up {name}, hk open {name})")
    else:
        print(f"hk migrate --settle {name}: {listed} belong{'s' if len(names) == 1 else ''} to "
              f"{' and '.join(sorted({entries[a]['to'] for a in names}))} now; "
              f"{'its entry is' if len(names) == 1 else 'their entries are'} removed")
    return True
