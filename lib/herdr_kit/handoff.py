# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`hk handoff <from> <to>`: move every live agent of one Herdr session to another (another Claude profile:
`[[session]] env.CLAUDE_CONFIG_DIR`). Since 0.11.0 a move is not optional and the conversation moves with the agent.

In the foreground it only validates and prints the plan. Refused, each named, only what makes the move impossible:
an unknown or the same session, <from> not running, <to> running with agents or with panes whose conversation
Herdr resumes, a non-Claude agent, a project <to> does not have, `--agents` naming an agent that is not live. A
working agent, a hold (any holder, an HQ lease included) and background work are printed as notes: they do not
stop the move. Then a detached child (new session, no Herdr pane context, log under the state dir) does the rest:
1. a hold `<from>/<pane>@hk-handoff` on every agent for the whole run (the compact daemon leaves them alone);
2. `/compact` for an idle agent with context at or above its compact rule's soft threshold and a warm cache (cheap
   here; <to> starts every conversation on a cold cache), all at once, up to COMPACT_MINUTES for the proofs;
3. the notice to every agent (queued for a working one): the move is decided, there is no option to defer or
   decline; finish only the current step (one with an irreversible or external effect is finished, never cut),
   overwrite the state file (a backup), list every session cron and background task to re-create, end with
   READY-FOR-HANDOFF. Up to --wait-minutes for READY; a DEFER line, a missing READY or a bad state file is a
   warning, never a stop. An agent still working at the deadline is interrupted (Esc), with its last tool use noted;
4. stopped before `down <from>` only by `hk handoff abort` (any session, after this run started), <to> occupied
   meanwhile, or <to>'s weekly usage snapshot at LIMIT_PCT or more (a missing or old snapshot is a warning); then
   the agents that got the notice are told it is called off and every hold is released;
5. a saved layout of a stopped <to> moved aside to `bak-<time>/` (unless --keep-layout); `hk down <from>`; a wait
   until no claude process of <from> lives; each conversation copied to <to>'s profile at the same relative paths
   (transcript, `<sid>/`, file-history and tasks entries; an existing file renamed `.bak-<time>` first); the
   conversation is the one of the pane's interactive claude process (`<profile>/sessions/<pid>.json`) when Herdr
   names another (a nested `claude -p` in the pane); each folder <from>'s profile trusts is trusted in <to>'s
   (`.claude.json`, kept as `.bak-<time>` first); the active marker of <to> (handoff_progress) is written before
   `down <from>`; a [[watch]] pinned to a moved agent in <from> is pointed at <to> in the config file (a backup
   first); `hk up <to>` without autostart, then exactly the agents that ran in <from>, all at once, each in its own
   thread (one agent's failure never stops another's start); a pane whose shell is not ready yet (agent_pane_busy,
   agent_start_input_failed) is tried again with growing waits for PANE_WAIT_SECONDS (retry_waits);
6. an agent Herdr reports blocked during startup (a login or another dialog) is reported as waiting for the owner;
   herdr-kit never answers such a dialog;
7. an agent with work in progress (has_work: READY's work=yes or none, working, session crons, a hold or lease, a
   background task in its state file) gets the continue prompt as its `claude` start argument (its compact rule's
   own resume_template, else [handoff] resume_template; CronList first, then re-create only the missing crons, and
   the background tasks, refresh the addresses of other sessions with ListAgents, an interrupted agent is told
   which step was cut) plus the tail asking for RESUMED, looked for in <to>'s Claude profile after the move (the alarm
   "all N run; X prompted, Y asleep" comes first), however late; without it after RESEND_MINUTES the prompt is typed
   once more, after GIVE_UP_MINUTES the agent is reported with the command that sends it again. Any other agent starts with no prompt and its continue text
   (the project start prompt first, in words) waits in its `hk inbox` for the first prompt it gets;
8. a report per agent, compact log entries with herdr-kit's version and sha, and a notification.
With --no-start the run parks after the copy and the trust (step 5 up to `hk up <to>`): the plan, with each agent's
READY and copy, waits in `pending_path(<to>)`; `hk handoff resume <to>` runs the rest detached. A blocked agent (6)
is waited for up to DIALOG_MINUTES and then gets its prompt; the project path of an agent past startup in <from>
(and its cwd inside that path) is trusted in <to> even when <from>'s profile does not record it (`ran_in`); an abort
names the agents already compacted.
Every failure after `down <from>` raises an alarm; <to> is never stopped. The alarm names `hk open <from>` only while
no agent runs in <to>; after a partial result the log holds the continue prompt of every agent not resumed.
Rollback: `hk handoff <to> <from>` (the older copies of the conversations in <from> are kept as `.bak-<time>`)."""
import contextlib
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path

from . import (activate, compact, config as config_mod, context, crons, handoff_progress, herdr, hooks, i18n, inbox,
               pools as pools_mod, providers, reconcile, restart, spend, usage)
from .config import pane_agents

WAIT_MINUTES = 10
SWITCH_MINUTES = 30         # the holds outlast the READY wait by this much
RESEND_MINUTES = 15         # a prompted agent without RESUMED this long after its start gets its prompt once more
GIVE_UP_MINUTES = 30        # and after this long it is reported, with the command that sends it again
DIALOG_MINUTES = 30         # how long an agent blocked by a dialog in <to> is waited for to get its resume prompt
RECHECKS = 3                # a status read right after READY may lag; the recheck is tried this often
POLL = 5
TURN_SECONDS = 120          # a sleeper's first turn is counted this long after its inbox entry was read (an estimate)
START_PROMPT_SECONDS = 30   # an agent with a start prompt gets it first; the resume prompt queues behind it
COMPACT_MINUTES = 5         # how long the compact before the move may take per run
INTERRUPT_SETTLE = 15       # seconds after Esc before <from> is stopped
# A start into a pane whose shell has not shown its prompt yet (agent_pane_busy, or agent_start_input_failed for a
# line typed in canonical mode) is tried again after PANE_BUSY_SECONDS, doubling up to PANE_BUSY_MAX_SECONDS, for
# PANE_WAIT_SECONDS in all: with every agent starting at once a shell can take minutes (2026-10-30: 3 tries in 15 s
# left seven agents down), and each try re-reads Herdr's agents and panes, so the waits grow.
SHELL_NOT_READY = ("agent_pane_busy", "agent_start_input_failed")
PANE_WAIT_SECONDS = 180
PANE_BUSY_SECONDS = 5
PANE_BUSY_MAX_SECONDS = 30


def retry_waits():
    """The waits between start tries: 5, 10, 20, 30, 30 … s, PANE_WAIT_SECONDS or a little more in all."""
    waits, wait = [], PANE_BUSY_SECONDS
    while sum(waits) < PANE_WAIT_SECONDS:
        waits.append(wait)
        wait = min(wait * 2, PANE_BUSY_MAX_SECONDS)
    return waits
EXIT_SECONDS = 60           # how long `down <from>` may take to end its claude processes before the copy
LIMIT_PCT = 95              # <to>'s weekly usage at which the move is called off (no headroom there)
USAGE_MAX_AGE_HOURS = 6     # an older usage snapshot is not trusted (a warning, the move goes on)
COMPACT_FOCUS = ("keep: the work in progress and its next step, open decisions, every session cron (schedule and "
                 "prompt) and background task, and the addresses of other sessions")
BLOCKED = ("agent_not_ready", "blocked during startup")
PAST_STARTUP = ("working", "idle", "done")   # an agent in one of these got past any startup dialog
HOLDER = "hk-handoff"
KEEP_ENV = ("HERDR_KIT_", "HERDR_BIN_PATH", "HERDR_CONFIG_PATH")
OWNER = "waiting for the owner"
LAYOUT = ("session.json", "session-history.json", "session-snapshots")    # what Herdr restores a session from

# The [handoff] config keys and the catalog message (i18n, locales/) each one defaults to. The heading of the
# background-tasks section is [restart] state_section.
MESSAGES = {"prepare_template": "handoff.prepare", "resume_template": "handoff.resume",
            "resume_tail_template": "handoff.resume_tail", "cancel_template": "handoff.cancel",
            "prepare_fresh_template": "handoff.prepare_fresh", "fresh_template": "handoff.resume_new"}
# [handoff] conversation: "fresh" starts each agent in <to> with a new conversation from its state file (since
# 0.16.0; a conversation resumed on another profile is read again on a cold cache), "resume" continues it there.
CONVERSATIONS = ("fresh", "resume")
# [handoff] start_batch (0.30.0-0.38.x): agents per start batch. Since 0.39.0 every agent starts at once and only the
# agents with work in progress get a prompt (the load of 2026-10-26 came from 22 first turns, not from the starts);
# the key is still accepted and ignored.
START_BATCH = 4


def defaults(lang=i18n.DEFAULT):
    """The [handoff] keys, texts in `lang` (config.load merges the user's keys over them)."""
    return {**{k: i18n.message(m, lang) for k, m in MESSAGES.items()}, "conversation": CONVERSATIONS[0],
            "start_batch": START_BATCH}


def continues(cfg, name, wound, moved):
    """Whether the agent continues its moved conversation in <to> (--resume) instead of a new one: in "resume" mode,
    when no READY confirmed a state file written for the move (a new conversation would start from nothing), or when
    the run marked it `resume` (a migration between two sessions of one profile: the conversation is not copied, it
    is the same file)."""
    w = wound.get(name) or {}
    return bool(moved.get(name)) and (cfg.handoff["conversation"] == "resume" or not w.get("fresh_ok")
                                      or bool(w.get("resume")))


DEFAULTS = defaults()           # English; the keys config.load knows


def caller():
    """(session, pane) of the Herdr pane this command runs in, or (None, None)."""
    pane = os.environ.get("HERDR_PANE_ID")
    return (herdr.current_session(), pane) if os.environ.get("HERDR_ENV") == "1" and pane else (None, None)


def project_of(cfg, session, agent):
    for p in cfg.session_projects(session):
        if agent in {n for n, _ in pane_agents(p, max(p.pane_count, len(p.agents)))}:
            return p
    return None


def conditions(cfg, r, now, own_holds=(), working_ok=False):
    """Why this agent of <from> must not be stopped now: its status, background work (running or stale) and
    holds other than `own_holds`."""
    out = []
    if r["status"] not in compact.IDLE and not working_ok:
        out.append(f"status {r['status']}: only an idle agent")
    if r.get("cdir"):
        rule = compact.rule_for(cfg.compact, r["session"], r["agent"])
        running, stale = compact.background_tasks(r["cdir"], r["sid"], now, rule["busy_max_minutes"])
        if running or stale:
            out.append("background work: " + ", ".join(f"{t['kind']} {t['id']}" for t in running + stale))
    for k, v in restart.pane_holds(r["session"], r["pane"], now).items():
        if k in own_holds:
            continue
        out.append(f"hold {k} ({v.get('reason')})")
    return out


def live(cfg, sname, now):
    """{agent name: row} of every named agent in a running session: activate.rows for Claude agents, a bare
    row (no transcript) for others."""
    claude = {r["pane"]: r for r in activate.rows(cfg, now) if r["session"] == sname}
    out = {}
    for ag in herdr.result(sname, "agent", "list", check=False).get("agents", []):
        pane = ag.get("pane_id")
        if not pane:
            continue
        r = claude.get(pane) or {"session": sname, "agent": ag.get("name") or pane, "pane": pane, "sid": "", "cdir": "",
                                 "status": ag.get("agent_status", "unknown")}
        out[r["agent"]] = {**r, "kind": ag.get("agent") or "?", "cwd": ag.get("cwd") or ""}
    return out


def pane_sessions(sname, cdir):
    """{pane: [session id]} of the interactive claude processes of session `sname` with Claude profile `cdir`, each
    from the process's own `<cdir>/sessions/<pid>.json`. Herdr's agent_session is the session reported last in the
    pane: a nested `claude -p` there reports its own one-shot session (2026-10-14)."""
    out = {}
    for pid, pane in claude_procs(sname, cdir):
        try:
            d = json.loads((Path(cdir) / "sessions" / f"{pid}.json").read_text())
        except (OSError, ValueError):
            continue
        if pane and d.get("sessionId") and d.get("kind", "interactive") == "interactive":
            out.setdefault(pane, []).append(d["sessionId"])
    return out


def own_session(r, sessions):
    """(sid, note) of a live row: the session of the pane's one interactive claude process when it differs from
    Herdr's, else Herdr's (none or several such processes: Herdr's stays)."""
    found = sessions.get(r["pane"]) or []
    if len(found) == 1 and found[0] != r["sid"]:
        return found[0], (f"the pane's claude process runs {found[0]}, Herdr names {r['sid'] or 'none'}: "
                          f"{found[0]} moves")
    return r["sid"], None


def occupied(dname):
    """Why a running <to> cannot take the agents: agents in it, or panes whose conversation Herdr resumes on attach."""
    out = []
    there = [a.get("name") or a.get("pane_id") for a in herdr.result(dname, "agent", "list", check=False).get("agents", [])]
    if there:
        out.append(f"{dname} runs with agents ({', '.join(there)}); it must be stopped or have none")
    pending = [p["pane_id"] for p in herdr.result(dname, "pane", "list", check=False).get("panes", [])
               if p.get("agent_session") and not p.get("agent")]
    if pending:
        out.append(f"{dname} has panes with conversations pending resume ({', '.join(pending)}); stop it first")
    return out


def plan(cfg, src, dst, agents=None, now=None, here=(None, None), keep_layout=False):
    """What a handoff would do: {"from", "to", "move": [rows], "left": [rows], "layout": <to>'s session dir whose
    saved layout is moved aside, or None, "refusals": [why], "refused": {agent: [why]} (the refusals of one agent
    each, also in "refusals"), "conditions": {agent: [why]} (status, holds, background work: notes, not refusals)}.
    An agent whose adapter has no state-file move (every non-Claude kind) is pinned: a `left` row with the reason,
    and, only when there is one, `"pinned": {agent: [reason]}`; it stops with <from> and refuses nothing."""
    now = time.time() if now is None else now
    out = {"from": src.name, "to": dst.name, "move": [], "left": [], "layout": None, "refusals": [], "notes": [],
           "refused": {}, "conditions": {}}
    no = out["refusals"]
    running = herdr.sessions()
    if src.name == dst.name:
        no.append(f"{src.name}: <from> and <to> are the same session")
        return out
    why = pools_mod.crossing(cfg, src.name, dst.name, "hk handoff")     # the wall: before any write, whoever calls
    if why:
        no.append(why)
        return out
    if not running.get(src.name, {}).get("running"):
        no.append(f"{src.name} is not running: nothing to move")
        return out
    if pending_path(dst.name).exists():
        no.append(f"{dst.name} has a parked handoff ({pending_path(dst.name)}): `hk handoff resume {dst.name}` first")
    no.extend(f"{m}: a migration is working on {src.name} or {dst.name}; wait for it, or `hk handoff resume` or "
              "`abandon` its <to>" for m in handoff_progress.migrations_touching((src.name, dst.name)))
    if running.get(dst.name, {}).get("running"):
        no.extend(occupied(dst.name))
    elif not keep_layout:
        d = running.get(dst.name, {}).get("session_dir")
        if d and any((Path(d) / n).exists() for n in LAYOUT):
            out["layout"] = d
    rows = live(cfg, src.name, now)
    unknown = sorted(set(agents or ()) - set(rows))
    if unknown:
        no.append(f"--agents: not live in {src.name}: {', '.join(unknown)}")
    targets = {p.name for p in cfg.session_projects(dst)}
    no_claude = providers.not_accepted(cfg.profile(dst.profile), "claude")      # the conversations go to its Claude dir
    sessions = {}
    for name, r in sorted(rows.items()):
        if r.get("cdir"):
            if r["cdir"] not in sessions:
                sessions[r["cdir"]] = pane_sessions(src.name, r["cdir"])
            r["sid"], note = own_session(r, sessions[r["cdir"]])
            if note:
                out["notes"].append(f"{src.name}/{name}: {note}")
        moving = agents is None or name in agents
        me = (src.name, r["pane"]) == tuple(here)
        # Status, holds and background work do not stop a handoff (since 0.11.0, a move is not optional): they are
        # notes; a working agent gets the notice in its queue and is interrupted at the deadline.
        busy = conditions(cfg, r, now, own_holds={f"{src.name}/{r['pane']}"} if me else (), working_ok=me)
        out["notes"].extend(f"{src.name}/{name}: {w}" for w in busy)
        if busy:
            out["conditions"][name] = busy
        why = []
        # Only a known non-Claude kind is pinned: an agent Herdr reports no kind for (`?`) is refused below, as in 0.64.0
        pinned = providers.pinned_reason(r["kind"]) if moving and r["kind"] != "?" else None
        if pinned:
            out["left"].append({"agent": name, "pane": r["pane"], "status": r["status"], "pinned": pinned})
            out.setdefault("pinned", {})[name] = [pinned]
            continue
        if moving:
            proj = project_of(cfg, src, name)
            if not r.get("cdir"):
                why.append(f"a {r['kind']} agent: hk handoff moves Claude agents")
            if proj is None:
                why.append(f"not an agent of a project of {src.name}")
            elif proj.name not in targets:
                why.append(f"project {proj.name} is not in {dst.name}")
            elif no_claude and r.get("cdir"):
                why.append(no_claude)
            elif not Path(proj.path).expanduser().is_dir():
                why.append(f"project folder {proj.path} is gone: its start in {dst.name} would fail after "
                           f"{src.name} stops (restore it, `hk remove {proj.name}`, or leave it out with --agents)")
            out["move"].append({**{k: r.get(k) for k in ("agent", "pane", "sid", "cdir", "status", "cwd")},
                                "project": proj.name if proj else None, "caller": me})
        else:
            out["left"].append({"agent": name, "pane": r["pane"], "status": r["status"]})
        no.extend(f"{src.name}/{name}: {w}" for w in why)
        if why:
            out["refused"][name] = why
    if not out["move"]:
        no.append(f"no agent to move from {src.name}")
    return out


def walled(cfg, src, dst, what="hk handoff"):
    """True (after saying why) when a plan already made would now cross a pool wall: the config may have changed
    between the foreground `plan` and the detached run, a resume of a parked handoff or of a crashed move."""
    why = pools_mod.crossing(cfg, src, dst, what)
    if why:
        say(why)
    return bool(why)


def show(p, src, dst):
    cdirs = f"{src.env.get('CLAUDE_CONFIG_DIR') or '~/.claude'} -> {dst.env.get('CLAUDE_CONFIG_DIR') or '~/.claude'}"
    print(f"hk handoff {p['from']} -> {p['to']} (Claude profile {cdirs})")
    for a in p["move"]:
        print(f"  move  {a['agent']:<22} project {a['project'] or '?':<16} {a['status']}"
              + ("  (the caller)" if a["caller"] else ""))
    for a in p["left"]:
        if a.get("pinned"):
            print(f"  stop  {a['agent']:<22} {a['pinned']} (stops with {p['from']})")
        else:
            print(f"  stop  {a['agent']:<22} not moved (--agents), stops with {p['from']}")
    for n in p.get("notes", []):
        print(f"  note  {n} (does not stop the move)")
    if p.get("no_start"):
        print(f"  nothing starts in {p['to']} (--no-start): {p['from']} stops and the conversations are copied; "
              f"start them later with `hk handoff resume {p['to']}`")
    if p.get("layout"):
        print(f"  saved layout of {p['to']} in {p['layout']} is moved aside to bak-<time>/ (nothing deleted; "
              "--keep-layout keeps it)")
    if p["refusals"]:
        print("not handing off:\n  - " + "\n  - ".join(p["refusals"]))


def handoff(cfg, src, dst, agents=None, dry_run=False, wait_minutes=WAIT_MINUTES, keep_layout=False, no_start=False,
            keep_idle=False, via=None):
    """The foreground part: validate, print the plan, start the detached run. True when it went ahead (or would).
    With `no_start`, the run parks after the copy (see `park`). With `keep_idle` (hk switch), an agent not moved
    must be idle with no hold and no background work, now and again right before `down <from>`. `via` ("switch")
    marks a handoff the switch started: the plan has the key only then, and `stopped` hands only such a stop back
    to the switch's history."""
    here = caller()
    p = plan(cfg, src, dst, agents, here=here, keep_layout=keep_layout)
    p["no_start"] = no_start
    if via:
        p["via"] = via
    # An agent that stays stops with <from>: with `keep_idle` (hk switch) every one of them, else the pinned ones only
    # (0.64.0 refused them outright; a Claude agent left out with --agents was never looked at).
    stays = [a["agent"] for a in p["left"]] if keep_idle else sorted(p.get("pinned") or ())
    if keep_idle or stays:
        p["keep_idle"] = stays
        p["here"] = list(here)          # the detached run has no HERDR_* variable: its re-check reads the caller here
        p["refusals"].extend(stays_busy(p["from"], stays, p["conditions"]))
    show(p, src, dst)
    if p["refusals"]:
        return False
    if dry_run:
        print("dry run: nothing sent, nothing stopped")
        return True
    p["wait_minutes"] = wait_minutes
    lost = [n for n in p["notes"] if ": background work: " in n]
    if lost:
        # Subagents and background shells die with the claude process; the owner hears it now, not from the report.
        what = f"hk handoff {p['from']} -> {p['to']}: background work stops with the move: {'; '.join(lost)}"
        print(f"WARNING {what}")
        compact.alarm(p["from"], what)
    d = handoff_progress.directory(compact.pool_for(cfg, p["from"]))        # the pool's own folder
    d.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%dT%H%M%S")
    plan_path, log_path = d / f"{stamp}.json", d / f"{stamp}.log"
    p["log"] = str(log_path)
    plan_path.write_text(json.dumps(p, indent=1))
    detach(plan_path, log_path)
    print(f"handoff runs detached; log: {log_path}")
    return True


def pending_path(sname):
    """The parked handoff into session `sname` (`--no-start`): its plan, waiting for `hk handoff resume`."""
    return handoff_progress.folder(sname) / f"pending-{sname}.json"


def resume_parked(cfg, sname, dry_run=False):
    """`hk handoff resume <to>`: start the agents of the handoff parked into <to>, or finish a move into <to> whose run
    died (finish_crashed), detached. True when it went ahead."""
    path = pending_path(sname)
    if not path.exists() and "moved" not in (handoff_progress.load(sname) or {"moved": None}):
        return finish_crashed(cfg, sname, dry_run=dry_run)
    if not path.exists() and handoff_progress.load(sname) is not None:
        ok = finish_crashed(cfg, sname, dry_run=True)
        if not ok or dry_run:
            return ok
        log_path = handoff_progress.folder(sname) / f"{datetime.now():%Y%m%dT%H%M%S}-finish-{sname}.log"
        detach(handoff_progress.active_path(sname), log_path)
        print(f"the crashed move into {sname} is finished detached; log: {log_path}")
        return True
    if not path.exists():
        print(f"no parked handoff into {sname} (no {path})")
        return False
    try:
        p = json.loads(path.read_text())
    except (OSError, ValueError) as err:
        print(f"parked handoff into {sname} not readable ({path}: {err})")
        return False
    if walled(cfg, p["from"], sname):
        return False
    print(f"hk handoff resume {sname}: start in {sname} the agents moved from {p['from']}")
    for a in p["move"]:
        print(f"  start {a['agent']:<22} project {a['project'] or '?':<16} "
              + ("--resume " + a["sid"] if continues(cfg, a["agent"], p.get("wound") or {}, p.get("moved") or {})
                 else "new conversation from its state file"))
    problem = occupied(sname) if herdr.sessions().get(sname, {}).get("running") else []
    if problem:
        print("not starting:\n  - " + "\n  - ".join(problem))
        return False
    if dry_run:
        print("dry run: nothing started")
        return True
    log_path = path.parent / f"{datetime.now():%Y%m%dT%H%M%S}-resume.log"
    detach(path, log_path)
    print(f"resume runs detached; log: {log_path}")
    return True


DONE = ("prompted", "asleep", "woken", "resumed")      # an agent in one of these is never started or prompted again
RUNNING = ("started",) + DONE                           # a process exists for an agent in one of these


def finish_crashed(cfg, sname, dry_run=False):
    """`hk handoff resume <to>` after the run died (its active marker stale): an agent with no process in <to> is
    started (prompted or asleep, as start_all does); one that runs but was never prompted (planned, started, failed)
    gets its prompt typed or its inbox entry; DONE agents are left alone. A blocked start counts as prompted (its
    prompt went with the start). Then RESUMED is collected and the marker ends. True when nothing is left undone."""
    m = handoff_progress.load(sname)
    if m is None:
        print(f"no handoff into {sname} to finish")
        return False
    if not handoff_progress.stale(m) and m.get("pid") != os.getpid():
        print(f"{handoff_progress.summary(m)}: its run (pid {m.get('pid')}) still lives; nothing done")
        return False
    p, dst = m, cfg.session(sname)
    if dst is None:
        print(f"session {sname} is no longer in the config; nothing done")
        return False
    if walled(cfg, p["from"], sname):
        return False
    if "moved" not in m:            # it died between stopping <from> and the copy: agents in <to> could run twice
        if p.get("kind") == "migrate":      # <from> runs: `hk open <from>` starts nothing of a ledger entry
            print(f"the migration {p['from']} → {sname} died before the conversations were copied; nothing is started "
                  f"in {sname}. The agents' conversations are still in {p['from']}'s profile and the moved-out ledger "
                  f"still names them: `hk migrate --undo {p['from']} --agents {migrated(p)}` lets {p['from']} start "
                  f"them again" + ("" if dry_run else f" (the marker of {sname} is cleared)"))
        else:
            print(f"the handoff {p['from']} → {sname} died before the conversations were copied; nothing is started in "
                  f"{sname}. The agents' conversations are still in {p['from']}: bring them back with `hk open "
                  f"{p['from']}`" + ("" if dry_run else f" (the marker of {sname} is cleared)"))
        if not dry_run:
            handoff_progress.finish(p, "failed")
        return False
    running = herdr.sessions().get(sname, {}).get("running")
    live = {ag.get("name") for ag in herdr.result(sname, "agent", "list", check=False).get("agents", [])} if running \
        else set()
    start, prompt, held = [], [], {}
    print(f"hk handoff resume {sname}: finish the move from {p['from']} (its run, pid {p.get('pid')}, is gone)")
    for a in p["move"]:
        st = (p["progress"].get(a["agent"]) or {})
        state = "prompted" if st.get("state") == "failed" and st.get("why", "").startswith("blocked") else st.get("state")
        if a["agent"] in (p.get("blocked") or {}) and a["agent"] not in live and (
                why := hold_back(cfg, p, a)):             # a migration's agent that was held back: still no
            held[a["agent"]] = why
            print(f"  hold   {a['agent']:<22} {why}")
            continue
        if (state in DONE or state == "starting") and a["agent"] in live:     # its start carried its prompt
            what = f"{state}: untouched"
        elif a["agent"] in live:
            prompt.append(a)
            what = f"{state}: runs, prompt it (or its inbox entry)"
        else:
            start.append(a)
            what = f"{state}: start"
        print(f"  {'start' if a in start else 'prompt' if a in prompt else 'keep':<6} {a['agent']:<22} {what}")
    if dry_run:
        print("dry run: nothing done")
        return True
    if not handoff_progress.take(sname):     # another resume took it since the check above
        print(f"{handoff_progress.summary(m)}: another run took it meanwhile (pid "
              f"{(handoff_progress.load(sname) or {}).get('pid')}) and still lives; nothing done")
        return False
    wound, moved = p.get("wound") or {}, p.get("moved") or {}
    here = {**p, "move": [a for a in p["move"] if a["agent"] not in held]}      # the agents this run is about
    report = {a["agent"]: {"ready": (wound.get(a["agent"]) or {}).get("ready", ""), "started": "yes", "resumed": "",
                           "note": ""} for a in here["move"]}
    texts, problems = {}, [f"{name}: {why}" for name, why in held.items()]
    if p.get("kind") == "migrate":
        from . import migrate
        for a in start:         # a held-back agent that may start now: its conversation is copied now if it was not
            if a["agent"] in (p.get("blocked") or {}):
                migrate.release_blocked(cfg, p, wound, moved, a)
        handoff_progress.note(sname, wound=wound, moved=moved, blocked=held)
    if p.get("kind") == "migrate":      # the run that died never got to `start_in`, which follows them (idempotent)
        follow_watches(cfg, {**p, "move": start + prompt})
    if start:
        try:
            up(cfg, p, dst)
            ws = {w["label"]: w["workspace_id"] for w in herdr.result(sname, "workspace", "list")["workspaces"]}
        except (herdr.HerdrError, reconcile.ReconcileBusy, SystemExit) as err:
            return failed(p, f"hk up {sname} failed: {err}", report)
        texts.update(start_all(cfg, {**p, "move": start}, dst, ws, wound, moved, report))
        problems += [f"{a['agent']} not started: {report[a['agent']]['note']}" for a in start
                     if report[a["agent"]]["started"] != "yes"]
    hooked = inbox_hooked(compact.claude_dir(dst))
    for a in prompt:
        name = a["agent"]
        try:
            if not hooked or has_work(a, wound.get(name) or {}, section=cfg.restart["state_section"]):
                text, ident = resume_prompt(cfg, p, a, wound, moved)
                texts[name] = text = with_skill(cfg, a, text)
                herdr.prompt(sname, name, text, timeout=15)
                report[name].update(ident=ident, sent=time.time())
                handoff_progress.mark(p, name, "prompted")
            else:
                inbox.send(f"{sname}/{name}", wake_text(cfg, p, a, wound, moved), sender="herdr-kit", system=True)
                report[name]["resumed"] = "asleep"
                handoff_progress.mark(p, name, "asleep")
        except Exception as err:         # noqa: BLE001 - one agent's failure never stops the others
            why = (f"resume prompt held: unsent text in the input box; `hk handoff resume {sname}` types it once "
                   "the box is empty") if isinstance(err, herdr.InputHeld) else f"{type(err).__name__}: {err}"
            report[name].update(note=why)
            problems.append(f"{name}: {why}")
            handoff_progress.mark(p, name, "failed", why)
    waiting = {a["agent"]: a for a in start + prompt if a["agent"] in texts and report[a["agent"]].get("ident")}
    collect(cfg, here, dst, wound, waiting, texts, report, problems)
    ok = not problems
    summary = f"hk handoff resume {sname}: " + ("the move from " + p["from"] + " is finished" if ok
                                                 else "; ".join(problems))
    summary += end(p, ok)
    log(p, {}, "handoff_done" if ok else "handoff_failed", summary, session=sname)
    compact.alarm(sname, summary)
    return ok


def migrated(p):
    """The names of the agents of a migration that are held back, else those no process was started for (their progress
    is still `planned`), comma-joined: the ones `hk migrate --undo` can safely give back to <from>. The marker's, else
    the plan's."""
    m = handoff_progress.load(p["to"]) or p
    progress = m.get("progress") or {}
    names = set(p.get("blocked") or m.get("blocked") or ()) or {
        a["agent"] for a in (m.get("move") or p.get("move") or [])
        if (progress.get(a["agent"]) or {}).get("state", "planned") == "planned"}
    return ",".join(sorted(names)) or "<names>"


def hold_back(cfg, p, a):
    """Why the agent `a`, held back by a migration (its pane's process still ending, or still showing its
    conversation), cannot start yet, or '' (the plain handoff never holds an agent back)."""
    if p.get("kind") != "migrate":
        return ""
    from . import migrate
    return migrate.recheck(cfg, p, a)


def undone(sname):
    """The plan agents of the marker of `sname` with no process started for them (planned, starting, started or
    failed other than at a dialog): the ones `hk handoff resume` starts."""
    m = handoff_progress.load(sname) or {}
    out = []
    for name, st in (m.get("progress") or {}).items():
        state = st.get("state")
        if state not in DONE and not (state == "failed" and st.get("why", "").startswith("blocked")):
            out.append(name)
    return out


def end(p, ok):
    """The end of a run: the marker goes, unless an agent is left with no process; then it stays (nothing but the
    handoff starts the plan's agents in <to>, so `hk open <to>` starts no bare session in their panes) and
    `hk handoff resume <to>` starts them. The text added to the summary."""
    progress = (handoff_progress.load(p["to"]) or {}).get("progress") or {} if p.get("kind") == "migrate" else None
    for a in p.get("move", []):         # mail sent to <from> after the agent's start would be read by nobody
        if progress is not None and (progress.get(a["agent"]) or {}).get("state") not in RUNNING:
            continue                    # a migration's agent that is held back or not started yet: its mail waits in <from>
        carry_mail(p, a)
    back_home(p)                        # a handoff back to the session a migration left ends the entries too
    left = [] if ok else undone(p["to"])
    if not left:
        handoff_progress.finish(p, "done" if ok else "failed")
        return ""
    handoff_progress.keep(p)
    return (f"; not started: {', '.join(left)}: `hk handoff resume {p['to']}` starts them (until then the move's "
            f"marker keeps every start of its agents in {p['to']} to the "
            f"{'migration' if p.get('kind') == 'migrate' else 'handoff'})")


def way_home(name, start, origin):
    """The sessions, from `start` on, whose moved-out ledger names `name` along a path that ends at `origin`: `start`'s
    entry says it went to X, X's says it went on, and so on, the last to `origin` (A -> B -> C -> A gives A and B for the
    move C -> A). [] when the path breaks or ends elsewhere (the agent may still run where it says)."""
    from . import migrate_ledger
    chain, here = [], start
    while here not in chain:
        entry = migrate_ledger.read(here).get(name)
        if entry is None:
            return []
        chain.append(here)
        if entry["to"] == origin:
            return chain
        here = entry["to"]
    return []


def back_home(p):
    """An agent that now runs in <to> again (its start went through) after a migration moved it out of <to> (to <from>,
    or on, through other sessions, to <from>) has those entries in the moved-out ledgers taken out, and the note an
    `--undo` left, or `hk open <to>` would never start it there and the inbox would point at a session it left (a failed
    start keeps its entry). Any move that ends in <to> does it, a plain handoff too."""
    from . import migrate_ledger
    progress = (handoff_progress.load(p["to"]) or {}).get("progress") or {}
    running = [a["agent"] for a in p.get("move", []) if (progress.get(a["agent"]) or {}).get("state") in RUNNING]
    try:
        for name in running:
            for sname in way_home(name, p["to"], p["from"]):
                migrate_ledger.remove(sname, [name])
                migrate_ledger.drop_back(sname, [name])       # it runs there again: an earlier `--undo`'s note is void
                log(p, {}, "handoff_ledger", f"{name} runs in {p['to']} again: its entry in the moved-out ledger of "
                    f"{sname} is removed", session=p["to"])
    except migrate_ledger.LedgerError as err:
        log(p, {}, "handoff_warning", f"the moved-out ledger of {p['to']} was not cleaned: {err}", session=p["to"])


def abandon(cfg, sname):
    """`hk handoff abandon <to>`: the kept marker of a move into `sname` is set aside (archived, not deleted)."""
    m = handoff_progress.load(sname)
    if m is None:
        print(f"hk handoff abandon {sname}: no move into {sname} is kept")
        return False
    left = undone(sname)
    dest = handoff_progress.abandon(sname)
    if dest is None:
        print(f"{handoff_progress.summary(m)}: its run (pid {m.get('pid')}) still lives; nothing done")
        return False
    if m.get("kind") == "migrate":
        print(f"hk handoff abandon {sname}: the migration from {m.get('from')} is abandoned (marker kept in {dest}); "
              f"the moved-out ledger of {m.get('from')} keeps its entries, so `hk open {m.get('from')}` starts none of "
              f"those agents (`hk doctor` names them): `hk open {sname}` starts them as any session's (new "
              f"conversations), or `hk migrate --undo {m.get('from')} --agents {migrated(m)}` lets {m.get('from')} "
              f"start them again (not started: {', '.join(sorted(left)) or 'none'})")
        return True
    print(f"hk handoff abandon {sname}: the move from {m.get('from')} is abandoned (marker kept in {dest}); "
          f"`hk open {sname}` starts its agents as any session's (not started: {', '.join(sorted(left)) or 'none'})")
    return True


def detach(plan_path, log_path):
    """`hk handoff --run <plan>` in a new session, outside any Herdr pane (it stops the caller's session)."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("HERDR_") or k.startswith(KEEP_ENV)}
    lib = str(Path(__file__).resolve().parents[1])
    env["PYTHONPATH"] = lib + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    with open(log_path, "ab") as fh:
        subprocess.Popen([sys.executable, "-P", "-m", "herdr_kit", "handoff", "--run", str(plan_path)], env=env,
                         cwd=str(config_mod.home()), stdin=subprocess.DEVNULL, stdout=fh, stderr=fh,
                         start_new_session=True)


# --- the detached run ----------------------------------------------------------------------------------------

def label(p):
    """The command a plan came from, for the texts that name it: `hk migrate` for a migration, else `hk handoff`."""
    return "hk migrate" if p.get("kind") == "migrate" else "hk handoff"


def log(p, a, action, reason, session=None):
    """One compact-log row (`kind` stays `handoff`); a migration's rows are `migrate_*` instead of `handoff_*`."""
    if p.get("kind") == "migrate" and action.startswith("handoff_"):
        action = "migrate_" + action.removeprefix("handoff_")
    compact.log({"at": compact.iso(time.time()), "session": session or p["from"], "pane": a.get("pane", ""),
                 "agent": a.get("agent", ""), "action": action, "kind": "handoff", "reason": f"{reason} ({restart.build()})"})


def say(text):
    print(f"{datetime.now():%H:%M:%S} {text}", flush=True)


def run(cfg, p):
    """The detached part. True when every agent resumed in <to>. Nothing an agent answers stops it; only
    `hk handoff abort`, <to> occupied meanwhile or <to>'s weekly limit stop it, and only before `down <from>`."""
    src, dst = cfg.session(p["from"]), cfg.session(p["to"])
    if not src or not dst:
        say(f"session {p['from'] if not src else p['to']} is no longer in the config; nothing done")
        return False
    if walled(cfg, p["from"], p["to"], label(p)):
        return False
    if "progress" in p:             # the active marker of a run that died (an unparked one too): `hk handoff resume`
        return finish_crashed(cfg, p["to"])
    if p.get("kind") == "migrate":  # one runner, one marker: a migration is told apart by its plan's `kind` alone
        from . import migrate
        return migrate.run(cfg, p)
    if p.get("phase") == "start":
        return unpark(cfg, p, dst)
    p.setdefault("started", time.time())
    names = [a["agent"] for a in p["move"]]
    keys = {a["agent"]: f"{p['from']}/{a['pane']}@{HOLDER}" for a in p["move"]}
    for key in keys.values():
        restart.set_hold(key, p.get("wait_minutes", WAIT_MINUTES) + COMPACT_MINUTES + SWITCH_MINUTES, "handoff")
    try:
        if aborted(p):
            return stopped(cfg, p, "called off (hk handoff abort)")
        precompact(cfg, p)
        if aborted(p):
            return stopped(cfg, p, "called off (hk handoff abort)")
        wound = wind_down(cfg, p)
        if aborted(p):
            return stopped(cfg, p, "called off (hk handoff abort)", names)
        problem = recheck(cfg, p) or limit_reached(cfg, p, dst)
        if problem:
            return stopped(cfg, p, problem, names)
        if p.get("layout"):
            try:
                bak = move_layout(p["layout"])
            except LayoutError as err:
                return stopped(cfg, p, str(err), names)
            log(p, {}, "handoff_layout", f"saved layout of {p['to']} moved to {bak}", session=p["to"])
            say(f"saved layout of {p['to']} moved to {bak}")
        settle_switch(cfg, p)
        try:
            return switch(cfg, p, src, dst, wound)
        except Exception as err:       # anything unforeseen after `down <from>` still raises the alarm
            return failed(p, f"unexpected {type(err).__name__}: {err}")
    finally:
        for key in keys.values():
            restart.set_hold(key, 0, "", release=True)


def settle_switch(cfg, p):
    """The checks before `down <from>` passed: the refusals `hk switch` counted against <from> end."""
    from . import switch as switch_mod           # lazy: switch starts handoffs
    try:
        switch_mod.settled(cfg, p["from"])
    except OSError:
        pass


def abort_path():
    return config_mod.state_dir() / "handoff" / "ABORT"


def abort():
    """`hk handoff abort`: a running handoff stops at its next step before `down <from>` (after it, it goes on)."""
    path = abort_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(str(time.time()))
    print(f"abort requested ({path}): a running handoff stops before stopping its <from> session; "
          "once <from> is down it goes on")
    return True


def aborted(p):
    try:
        return float(abort_path().read_text().strip() or 0) >= p["started"]
    except (OSError, ValueError):
        return False


def cancel(cfg, p, name, why):
    """The "called off for you" prompt (`[handoff] cancel_template`) to an agent that got the notice and stays."""
    project = next((a["project"] or "" for a in p["move"] if a["agent"] == name), "")
    values = {"agent": name, "session": p["from"], "project": project, "ctx": "",
              "now": datetime.now(), "state_section": cfg.restart["state_section"], "from_session": p["from"],
              "to_session": p["to"], "why": why}       # the placeholders config.HANDOFF_TEMPLATE_KEYS allows
    try:
        herdr.prompt(p["from"], name, compact.fill(cfg.handoff["cancel_template"], values),
                   timeout=15)
    except herdr.HerdrError:
        pass


def stopped(cfg, p, what, asked=()):
    """A stop before anything was stopped; agents that got the notice are told it is called off."""
    for name in asked:
        cancel(cfg, p, name, what)
    if p.get("compacted"):         # a /compact cannot be taken back: the owner should know it happened
        what += f"; /compact already done: {', '.join(p['compacted'])}"
    log(p, {}, "handoff_stopped", what)
    from . import switch as switch_mod           # lazy: switch starts handoffs
    try:
        if p.get("via") == "switch" and switch_mod.forget(cfg, p["from"], p["to"], p.get("started") or time.time()):
            say(f"the switch {p['from']} -> {p['to']} moved nothing: it does not count for the cooldown")
    except OSError:
        pass
    say(f"stopped before anything was stopped: {what}; holds released")
    compact.alarm(p["from"], f"{label(p)} {p['from']} -> {p['to']}: stopped, nothing moved: {what}")
    return False


def precompact(cfg, p):
    """`/compact` for an idle agent with context >= its soft threshold and a warm cache: cheap here, while <to>
    resumes every conversation on a cold cache. All at once; waits for each proof up to COMPACT_MINUTES. Nothing
    when the agents start new conversations there."""
    if cfg.handoff["conversation"] == "fresh":
        return
    now = time.time()
    rows = live(cfg, p["from"], now)
    sent = {}
    for a in p["move"]:
        r = rows.get(a["agent"])
        if not r or r["status"] not in compact.IDLE or not a.get("sid"):
            continue
        rule = compact.rule_for(cfg.compact, p["from"], a["agent"])
        rec = context.find_record(cfg.context["state_dir"], a["sid"], p["from"], a["pane"], now=now) or {}
        ctx = rec.get("context_tokens")
        if not isinstance(ctx, int) or ctx < rule["soft"] or compact.cache_state(rec, now, rule["prewarm_minutes"]) == "cold":
            continue
        try:
            herdr.prompt(p["from"], a["agent"], "/compact " + COMPACT_FOCUS, timeout=15)
        except herdr.HerdrError as err:
            log(p, a, "handoff_warning", f"/compact not sent: {err}")
            continue
        sent[a["agent"]] = (a, time.time())
        log(p, a, "handoff_compact", f"/compact at {context.k(ctx)} (warm cache)")
    deadline = time.time() + COMPACT_MINUTES * 60
    while sent:
        for name, (a, at) in list(sent.items()):
            proof = compact.compact_proof(a["cdir"], a["sid"], at)
            if proof:
                log(p, a, "handoff_compacted", f"{proof[0]} -> {proof[1]} tokens")
                say(f"{name}: compacted")
                p.setdefault("compacted", []).append(name)
                del sent[name]
        if not sent or time.time() >= deadline:
            break
        time.sleep(POLL)
    for a, _ in sent.values():
        log(p, a, "handoff_warning", f"no compact proof within {COMPACT_MINUTES} min; moving as it is")


def wind_down(cfg, p):
    """The notice to every agent (no option to defer), then up to --wait-minutes for READY; an agent still working
    then is interrupted. A notice held by unsent text in the input box is tried again at every poll; one still held
    at the deadline is a warning and an alarm. {agent: {"ready", "state", "fresh_ok", "interrupted", "last_tool",
    "crons", "work", "status", "holds"}}: fresh_ok when READY named a state file written after the notice; crons the
    jobs of its CronList after the notice (None without one); work the READY line's work=yes|no (None without one);
    status and holds (other than the run's own) at the deadline, for has_work. Nothing here stops the move."""
    section = cfg.restart["state_section"]
    migrating = p.get("kind") == "migrate"      # a migration: its own notice, DEFER honoured, nobody interrupted
    if migrating:
        from . import migrate
        notice = i18n.message(migrate.notice_id(cfg, p), cfg.ui["language"])
    else:
        notice = cfg.handoff["prepare_fresh_template" if cfg.handoff["conversation"] == "fresh" else "prepare_template"]
    asked, out, pending = {}, {}, {}
    for a in p["move"]:
        rule = compact.rule_for(cfg.compact, p["from"], a["agent"])
        ident = secrets.token_hex(3)
        values = {"agent": a["agent"], "session": p["from"], "project": a["project"] or "", "ctx": "",
                  "now": datetime.now(), "id": ident, "state_section": section, "from_session": p["from"],
                  "to_session": p["to"]}
        state, latest = compact.state_paths(rule, values, compact.pool_for(cfg, p["from"]))
        values.update(state_file=state, state_file_latest=latest)
        out[a["agent"]] = {"ready": "no", "state": state, "fresh_ok": False, "interrupted": False, "last_tool": "",
                           "crons": None, "work": None, "status": None, "holds": []}
        text = compact.fill(notice, values) + "\n" + i18n.message("crons.list_first", cfg.ui["language"])
        pending[a["agent"]] = (a, ident, state, text, time.time())

    def notify():
        """Each notice still pending, typed unless a draft holds it (then it stays pending)."""
        for name, (a, ident, state, text, _) in list(pending.items()):
            sent = time.time()
            try:
                herdr.prompt(p["from"], name, text, timeout=15)
            except herdr.InputHeld:
                continue
            except herdr.HerdrError as err:
                del pending[name]
                log(p, a, "handoff_warning", f"notice not sent: {err}")
                continue
            del pending[name]
            log(p, a, "handoff_prepare", f"id {ident}; to {p['to']}; state {state}")
            rx = re.compile(rf"READY-FOR-HANDOFF\s+id={ident}((?:[ \t]+[a-z_]+=\S+)*)|(DEFER)-HANDOFF\s+id={ident}")
            asked[name] = (a, rx, sent)
    notify()
    say(f"notice sent to {len(asked)} agent(s)" + (f", held by unsent text for {len(pending)}" if pending else "")
        + f"; waiting up to {p.get('wait_minutes', WAIT_MINUTES)} min for READY")
    done, deadline = set(), time.time() + p.get("wait_minutes", WAIT_MINUTES) * 60
    while True:
        for name, (a, rx, sent) in asked.items():
            if name in done:
                continue
            m = restart.answer(a["cdir"], a["sid"], rx, sent - 5)
            if not m:
                continue
            done.add(name)
            if m.group(2):
                out[name]["ready"] = "defer"
                if migrating:
                    log(p, a, "handoff_defer", "DEFER-HANDOFF: it stays")
                    say(f"{name}: DEFER")
                    continue
                log(p, a, "handoff_warning", "DEFER-HANDOFF ignored: the move is not optional")
                say(f"{name}: DEFER ignored")
                continue
            fields = dict(f.split("=", 1) for f in (m.group(1) or "").split())
            if fields.get("work") in ("yes", "no"):
                out[name]["work"] = fields["work"]
            path = fields.get("state") or out[name]["state"]
            if bad := restart.state_ok(path, section) or fresh(path, sent):
                log(p, a, "handoff_warning", f"{bad} (the conversation moves and is resumed)")
            out[name].update(ready="yes", state=path, fresh_ok=not bad)
            if not bad and cfg.handoff["conversation"] == "fresh" and (miss := no_first_step(cfg, path)):
                log(p, a, "handoff_warning", miss)
            log(p, a, "handoff_ready", f"state {path}")
            say(f"{name}: READY")
        if (len(done) == len(asked) and not pending) or time.time() >= deadline:
            break
        time.sleep(POLL)
        if time.time() < deadline:      # past it, nobody waits for a READY: a held notice stays held
            notify()
    for name, (a, _, _, _, since) in pending.items():       # no READY: a handoff moves it as it is, a migration not
        what = (f"notice not sent: unsent text in the input box for {(time.time() - since) / 60:.0f} min; "
                + ("it stays" if migrating else "it moves without READY"))
        log(p, a, "handoff_warning", what)
        say(f"{name}: {what}")
        compact.alarm(p["from"], f"{label(p)} {p['from']} -> {p['to']}: {name}: {what}")
    for name, (a, _, sent) in asked.items():
        out[name]["crons"] = jobs = crons.listed(crons.transcript(a["cdir"], a["sid"]), sent - 5)
        if jobs is None:
            log(p, a, "handoff_warning", f"no CronList after the notice: its session crons are not checked in {p['to']}")
        else:
            log(p, a, "handoff_crons", f"{len(jobs)} session cron(s) in CronList: "
                + (", ".join(f"{j['id']} {j['cron']}" for j in jobs) or "none"))
    now = time.time()
    rows = live(cfg, p["from"], now)
    interrupted = False
    for a in p["move"]:
        name = a["agent"]
        if name in asked and name not in done:
            log(p, a, "handoff_warning", f"no READY within {p.get('wait_minutes', WAIT_MINUTES)} min")
        r = rows.get(name)
        out[name].update(status=(r or {}).get("status"), holds=sorted(
            restart.pane_holds(p["from"], a["pane"], now, exclude=f"{p['from']}/{a['pane']}@{HOLDER}")))
        if not r or r["status"] != "working" or migrating:      # a migration never interrupts: it stays
            continue
        out[name].update(interrupted=True, last_tool=last_tool_use(a["cdir"], a["sid"]))
        try:
            herdr.call(p["from"], "agent", "send-keys", name, "esc", timeout=15)
        except herdr.HerdrError as err:
            log(p, a, "handoff_warning", f"esc not sent: {err}")
        log(p, a, "handoff_interrupted", "still working at the deadline; last tool: " + (out[name]["last_tool"] or "?"))
        say(f"{name}: interrupted ({out[name]['last_tool'] or 'no tool use seen'})")
        interrupted = True
    if interrupted:
        time.sleep(INTERRUPT_SETTLE)
    return out


def no_first_step(cfg, path):
    """A warning when the state file a new conversation starts from names no first step (it still starts)."""
    heading = i18n.message("handoff.first_step", cfg.ui["language"])
    try:
        text = Path(config_mod.expand(path)).read_text(errors="replace")
        if any(h in text for h in i18n.every("handoff.first_step")):     # a heading in any catalog language
            return ""
    except OSError:
        pass
    return f'state file {path} has no section "{heading}": the new conversation starts without a named first step'


def last_tool_use(cdir, sid):
    """'<tool>: <first line of its input>' of the last tool_use in the agent's transcript, or ''."""
    for path in compact.glob.glob(str(Path(cdir) / "projects" / "*" / f"{compact.glob.escape(sid or '')}.jsonl")):
        try:
            with open(path, "rb") as fh:
                fh.seek(0, 2)
                fh.seek(max(0, fh.tell() - compact.TAIL_BYTES))
                lines = fh.read().splitlines()
        except OSError:
            continue
        for line in reversed(lines):
            if b'"tool_use"' not in line:
                continue
            try:
                content = (json.loads(line).get("message") or {}).get("content") or []
            except ValueError:
                continue
            for c in reversed(content if isinstance(content, list) else []):
                if isinstance(c, dict) and c.get("type") == "tool_use":
                    inp = c.get("input") or {}
                    first = next(iter(inp.values()), "") if isinstance(inp, dict) else inp
                    first = (first if isinstance(first, str) else json.dumps(first)).strip().splitlines()
                    return f"{c.get('name', '?')}: {(first[0] if first else '')[:160]}"
    return ""


def pinned_names(p):
    """The agents a plan pins, sorted. A handoff plan holds `{agent: [reason]}`, a migration plan (which keeps them
    running) `[{"agent", "pane", "reason"}]`: both read right."""
    pinned = p.get("pinned") or ()
    return sorted(a["agent"] if isinstance(a, dict) else a for a in pinned)


def stays_busy(sname, names, conds):
    """Refusals for the agents in `names` that stay in <from> and have `conds` (status, hold, background work)."""
    return [f"{sname}/{n}: {w} (it stays and would stop with {sname})" for n in names for w in conds.get(n, ())]


def recheck(cfg, p):
    """What makes the move impossible right before `down <from>`: <to> started meanwhile with agents or pending
    panes, or an agent that stays in <from> (`keep_idle`) or appeared there after the plan works, is held or has
    background work now. Each one is read as `plan` reads it: the caller's own pane (`p["here"]`) may work and keeps
    its own hold.
    An appeared agent that is idle stops with <from> (logged); nothing else is checked. What happens between this
    read and `down <from>` is not covered (a known gap, not closed here)."""
    now = time.time()
    rows = live(cfg, p["from"], now)
    here = tuple(p.get("here") or (None, None))       # the caller as `plan` saw it (the run itself has no pane)

    def conds(r):
        me = (p["from"], r["pane"]) == here
        if r.get("cdir"):
            r["sid"], _ = own_session(r, pane_sessions(p["from"], r["cdir"]))
        return conditions(cfg, r, now, own_holds={f"{p['from']}/{r['pane']}"} if me else (), working_ok=me)

    planned = {a["agent"] for a in p["move"] + p["left"]}
    problem = []
    for n in sorted(set(rows) - planned):
        why = conds(rows[n])
        problem.extend(f"{p['from']}/{n}: {w} (it appeared after the plan and would stop with {p['from']})"
                       for w in why)
        if not why:
            log(p, {"agent": n}, "handoff_warning", f"{n} appeared in {p['from']} after the plan; it stops with it")
    busy = {}
    for n in p.get("keep_idle", ()):
        r = rows.get(n)
        if r is None:
            log(p, {"agent": n}, "handoff_warning", f"{n} gone from {p['from']} before the move")
            continue
        busy[n] = conds(r)
    problem = stays_busy(p["from"], p.get("keep_idle", ()), busy) + problem
    if problem:
        return "; ".join(problem)
    if herdr.sessions().get(p["to"], {}).get("running"):
        problem = occupied(p["to"])
        if problem:
            return "; ".join(problem)
    return ""


def usage_snapshot(session):
    """The weekly usage snapshot of a session's Claude profile, or None: `<profile>.json` (the config dir's name
    without its leading dot) with `seven_day_pct` and `at` (epoch), in $HERDR_KIT_USAGE_DIR or
    ~/.local/state/herdr-kit/usage. A status line command can write it from Claude Code's `rate_limits`."""
    return usage.read(usage.profile(session.env.get("CLAUDE_CONFIG_DIR")))


def limit_reached(cfg, p, dst):
    """Why <to> cannot take the agents: its weekly limit at LIMIT_PCT or more. No snapshot or an old one: a warning.
    The figure is the one `hk usage` shows (`usage.status`): a snapshot whose week is over (its reset time has passed)
    is 0%, whatever it recorded before the reset."""
    snap = usage_snapshot(dst)
    pct, at = (snap or {}).get("seven_day_pct"), (snap or {}).get("at")
    if not isinstance(pct, (int, float)) or not isinstance(at, (int, float)):
        log(p, {}, "handoff_warning", f"no weekly usage snapshot for {p['to']}; moving without the limit check")
        return ""
    state, pct = usage.status(snap, time.time())
    if state == "reset":
        return ""
    if state == "stale":
        log(p, {}, "handoff_warning", f"weekly usage snapshot of {p['to']} is older than {USAGE_MAX_AGE_HOURS} h "
            f"({pct}%); moving without the limit check")
        return ""
    if pct >= LIMIT_PCT:
        return f"{p['to']} is at {pct}% of its weekly limit (>= {LIMIT_PCT}%): no headroom there"
    return ""


class LayoutError(Exception):
    pass


def move_layout(d):
    """Move <to>'s saved layout into `bak-<time>/` of its session dir; returns that dir. A LayoutError names what
    was moved before the failure."""
    bak, moved = Path(d) / f"bak-{datetime.now():%Y%m%dT%H%M%S}", []
    try:
        bak.mkdir()
        for n in LAYOUT:
            if (Path(d) / n).exists():
                shutil.move(str(Path(d) / n), str(bak / n))
                moved.append(n)
    except OSError as err:
        what = f"partly moved to {bak} ({', '.join(moved)}); move them back by hand" if moved else "not moved aside"
        raise LayoutError(f"saved layout of {Path(d).name} {what}: {err}") from err
    return bak


def fresh(path, sent):
    """'' when the state file named in READY was written after the prepare prompt (an older file holds older state)."""
    try:
        if os.stat(config_mod.expand(path)).st_mtime >= sent - 5:
            return ""
    except OSError:
        return f"state file {path} not readable"
    return f"state file {path} not written since the prepare prompt"


def partial(p):
    """The way on once agents run in <to>: opening <from> again would run them twice."""
    where = p.get("log") or str(handoff_progress.folder(p["from"]))
    if p.get("kind") == "migrate":      # <from> runs on: `hk open <from>` attaches to it and starts no moved agent
        return (f"agents already run in {p['to']}: for each agent not resumed, send its resume prompt from {where} in "
                f"{p['to']}, `hk handoff resume {p['to']}` starts the ones not started yet, and `hk migrate {p['to']} "
                f"{p['from']} --agents <names>` moves agents back once they are idle")
    return (f"agents already run in {p['to']}, so do not `hk open {p['from']}` (they would run twice); "
            f"for each agent not resumed, send its resume prompt from {where} in {p['to']}, "
            f"or run `hk handoff {p['to']} {p['from']}` once every agent is idle")


def way_back(p):
    """`hk handoff resume <to>` once the conversations are copied (the marker holds them for <to>), else `hk open
    <from>` while no agent runs in <to>, else the partial-result advice (also when unsure)."""
    if p.get("kind") == "migrate":
        if "moved" in (handoff_progress.load(p["to"]) or {}):
            return (f"`hk open {p['to']}` if it is not running, then `hk handoff resume {p['to']}` finishes the move "
                    f"(an agent held back for its still ending process or its saved conversation starts once that is "
                    f"over); `hk migrate --undo {p['from']} --agents {migrated(p)}` gives the agents back to "
                    f"{p['from']} instead")
        return (f"`hk migrate --undo {p['from']} --agents {migrated(p)}` lets {p['from']} start them again (each starts "
                f"with its own conversation when it is still in {p['from']}'s profile, else a new one)")
    if "moved" in (handoff_progress.load(p["to"]) or {}):
        return (f"`hk handoff resume {p['to']}` finishes the move (do not `hk open {p['from']}`: its conversations "
                f"would run there and again in {p['to']})")
    try:
        there = (herdr.result(p["to"], "agent", "list", check=False).get("agents", [])
                 if herdr.sessions().get(p["to"], {}).get("running") else [])
    except Exception:  # noqa: BLE001 - the alarm must still go out
        there = None
    if there == []:
        return f"`hk open {p['from']}` restores its layout and conversations"
    return partial(p)


def failed(p, what, report=None):
    """A failure after `down <from>`: logged and an alarm; <to> is left as it is."""
    log(p, {}, "handoff_failed", what, session=p["to"])
    say(f"FAILED after {'the agents left' if p.get('kind') == 'migrate' else 'stopping'} {p['from']}: {what}")
    compact.alarm(p["to"], f"{label(p)} {p['from']} -> {p['to']}: {what}; {way_back(p)}")
    if report:
        table(report)
    return False


RECONCILE_TRIES = 2


def up(cfg, p, dst):
    """`hk up <to>` without autostart. The fresh <to> server's startup hook reconciles at the same moment and holds
    the session's reconcile lock; a ReconcileBusy after LOCK_WAIT_SECONDS is tried once more (so up to twice that
    in all) before it fails the handoff. Once more, not a longer wait of its own: the hook's reconcile only
    creates workspaces and tabs and ends, so a second full wait covers a slow one, while a hook that hangs still
    ends the handoff with the alarm within minutes instead of leaving <from> down and <to> empty for longer."""
    began = time.monotonic()
    for attempt in range(1, RECONCILE_TRIES + 1):
        try:
            return reconcile.reconcile(cfg, dst, no_start=True)
        except reconcile.ReconcileBusy as err:
            waited = time.monotonic() - began
            if attempt == RECONCILE_TRIES:
                raise reconcile.ReconcileBusy(f"{err}; waited {waited:.0f} s in {attempt} tries") from err
            what = f"reconcile lock of {p['to']} busy after {waited:.0f} s (another reconcile, likely its startup hook)"
            log(p, {}, "handoff_wait", f"{what}; try {attempt} of {RECONCILE_TRIES}", session=p["to"])
            say(f"{what}; trying once more")


def claude_procs(sname, cdir):
    """(pid, pane) of claude processes still alive from Herdr session `sname` with Claude profile `cdir` (by their
    environment: HERDR_SOCKET_PATH under sessions/<sname>/ and CLAUDE_CONFIG_DIR; pane from HERDR_PANE_ID, "" when
    it is not there)."""
    try:
        out = subprocess.run(["ps", "eww", "-axo", "pid,command"], capture_output=True, text=True, timeout=15).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    procs = []
    process = providers.get("claude").process
    for line in out.splitlines()[1:]:
        pid, _, rest = line.strip().partition(" ")
        cmd = rest.split(" ", 1)[0]
        if Path(cmd).name != process or f"/sessions/{sname}/" not in rest or f"CLAUDE_CONFIG_DIR={cdir}" not in rest:
            continue
        m = re.search(r"(?:^|\s)HERDR_PANE_ID=(\S+)", rest)
        procs.append((int(pid), m.group(1) if m else ""))
    return procs


def wait_for_exit(p, src):
    """Wait until no claude process of <from> lives (a transcript copied while one still writes would be torn).
    Returns the panes whose process is still alive after EXIT_SECONDS ({"*"} when one cannot be placed): their
    agents start fresh from the state file instead of a copy."""
    cdir = str(compact.claude_dir(src))
    deadline = time.time() + EXIT_SECONDS
    while (procs := claude_procs(p["from"], cdir)) and time.time() < deadline:
        time.sleep(2)
    if not procs:
        return set()
    alive = ", ".join(f"{pid} {pane or '?'}" for pid, pane in procs)
    log(p, {}, "handoff_warning", f"claude processes of {p['from']} still alive after {EXIT_SECONDS} s "
        f"({alive}); their agents start fresh, no copy")
    return {pane or "*" for _, pane in procs}


def copy_conversation(src, dst, sid, stamp):
    """Copy a conversation from Claude profile `src` to `dst` at the same relative paths: its transcript, its
    `<sid>/` dir and its file-history and tasks entries. Anything already there is renamed `<name>.bak-<stamp>`
    first (nothing deleted). Returns the copied relative paths, or None when there is no transcript. When `src` and
    `dst` are the same folder (by real path: two sessions of one Claude profile, a symlinked config dir) nothing is
    copied or renamed and the paths are returned as they are: the conversation stays where it is."""
    src, dst = Path(src), Path(dst)
    found = compact.glob.glob(str(src / "projects" / "*" / f"{compact.glob.escape(sid)}.jsonl")) if sid else []
    if not found:
        return None
    t = Path(found[0])
    rel = t.parent.relative_to(src)
    items = [rel / t.name] + [x for x in (rel / sid, Path("file-history") / sid, Path("tasks") / sid) if (src / x).exists()]
    if os.path.realpath(src) == os.path.realpath(dst):
        return [str(x) for x in items]
    for x in items:
        target = dst / x
        if target.exists() or target.is_symlink():
            target.rename(target.with_name(f"{target.name}.bak-{stamp}"))
        target.parent.mkdir(parents=True, exist_ok=True)
        if (src / x).is_dir():
            shutil.copytree(src / x, target, symlinks=True)
        else:
            shutil.copy2(src / x, target)
    return [str(x) for x in items]


def profile_file(cdir):
    """The Claude profile's own settings file (`.claude.json`: projects, folder trust); ~/.claude.json for ~/.claude."""
    cdir = Path(cdir)
    f = cdir / ".claude.json"
    return f if f.exists() or cdir != Path.home() / ".claude" else Path.home() / ".claude.json"


def copy_trust(src, dst, paths, stamp, ran=()):
    """Trust in profile `dst` each folder of `paths` that profile `src` trusts (`projects[<path>]
    .hasTrustDialogAccepted`) or that is in `ran` (an agent of <from> runs there past the dialog, which Claude Code
    does not always record): the owner answered that dialog for the same folder there, and
    an agent that meets it in a fresh profile stops (or exits on its default "No"). The file is kept as
    `.bak-<stamp>` first and written by update_profile, every other key untouched. Returns the folders now trusted in
    `dst`. A file that is not JSON raises ValueError naming it; a lock that stays held raises TimeoutError."""
    g = profile_file(src)
    f = profile_file(dst)
    try:
        theirs = (json.loads(g.read_text()).get("projects") or {}) if g.exists() else {}
    except ValueError as err:
        raise ValueError(f"{g} is not JSON ({err})") from err
    ran = set(ran)

    def change(ours):
        projects = ours.setdefault("projects", {})
        added = [x for x in dict.fromkeys(paths)
                 if x and (x in ran or (theirs.get(x) or {}).get("hasTrustDialogAccepted"))
                 and not (projects.get(x) or {}).get("hasTrustDialogAccepted")]
        for x in added:
            projects.setdefault(x, {})["hasTrustDialogAccepted"] = True
        return added
    return update_profile(f, change, stamp)


PROFILE_LOCK_STALE = 10    # s: proper-lockfile's default, which Claude Code's lock uses; a live holder renews every 5 s
PROFILE_LOCK_WAIT = 15     # s: longer than STALE, so only a lock that stays renewed makes a writer give up


@contextlib.contextmanager
def profile_lock(f):
    """Hold `<f>.lock`, the directory Claude Code itself takes to save `.claude.json` (2.1.309, saveConfigWithLock:
    proper-lockfile), and one older than PROFILE_LOCK_STALE is a dead holder's. Raises TimeoutError after
    PROFILE_LOCK_WAIT."""
    lock = f.with_name(f"{f.name}.lock")
    deadline = time.monotonic() + PROFILE_LOCK_WAIT
    while True:
        try:
            lock.mkdir()
            break
        except FileExistsError:
            pass
        try:
            if time.time() - lock.stat().st_mtime > PROFILE_LOCK_STALE:
                lock.rmdir()
                continue
        except FileNotFoundError:
            continue
        if time.monotonic() >= deadline:
            raise TimeoutError(f"{lock} stays held")
        time.sleep(0.05)
    try:
        yield
    finally:
        with contextlib.suppress(FileNotFoundError):
            lock.rmdir()


def update_profile(f, change, stamp):
    """Apply `change` to a profile's `.claude.json` `f` under its lock, on what the file holds there, so that a live
    Claude's save and a parallel start's write both stay (HQ on #232). `change` edits the dict it gets and returns what
    it added; nothing added writes nothing, and a profile not there yet stays so. Returns what it added. A file that is
    not JSON raises ValueError naming it."""
    if not f.parent.is_dir() and not change({}):
        return []
    f.parent.mkdir(parents=True, exist_ok=True)
    with profile_lock(f):
        try:
            data = json.loads(f.read_text()) if f.exists() else {}
        except ValueError as err:
            raise ValueError(f"{f} is not JSON ({err})") from err
        added = change(data)
        if added:
            write_profile(f, data, stamp)
    return added


def write_profile(f, data, stamp):
    """Write a profile's `.claude.json` `f`: kept as `.bak-<stamp>` first, written whole by a rename from a temp file
    created 0600 (the file holds account metadata)."""
    if f.exists():
        shutil.copy2(f, f.with_name(f"{f.name}.bak-{stamp}"))
    tmp = f.with_name(f"{f.name}.tmp-{os.getpid()}")
    try:
        with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as out:
            out.write(json.dumps(data, indent=2, ensure_ascii=False))
        os.replace(tmp, f)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def ran_in(a, proj):
    """The folders an agent of <from> provably got past the trust dialog in: its config.toml project path, and its cwd
    when that resolves to the project or below it; only for a status past startup. A cwd elsewhere (a scratchpad, a
    clone, a symlink out of the project) or an agent without a project gives nothing."""
    if not proj or a.get("status") not in PAST_STARTUP:
        return []
    root = Path(proj.path).expanduser()
    out = [str(root)]
    cwd = a.get("cwd") or ""
    if cwd and Path(cwd).resolve().is_relative_to(root.resolve()):
        out.append(cwd)
    return out


def trust(cfg, p, src, dst, stamp):
    """copy_trust for the folders of the moved agents (the pane's cwd and the project's path), per source profile; the
    folders `ran_in` gives count as trusted even when <from>'s profile does not record them."""
    by_profile, ran = {}, set()
    for a in p["move"]:
        proj = cfg.project(a["project"]) if a.get("project") else None
        paths = [a.get("cwd") or ""] + ([str(Path(proj.path).expanduser())] if proj else [])
        by_profile.setdefault(a["cdir"] or str(compact.claude_dir(src)), []).extend(paths)
        ran.update(ran_in(a, proj))
    for cdir, paths in by_profile.items():
        try:
            added = copy_trust(cdir, compact.claude_dir(dst), paths, stamp, ran)
        except (OSError, ValueError) as err:
            log(p, {}, "handoff_warning", f"folder trust not copied from {cdir}: {err}", session=p["to"])
            continue
        if added:
            log(p, {}, "handoff_trust", f"trusted in {compact.claude_dir(dst)} as in {cdir}: {', '.join(added)}",
                session=p["to"])


def switch(cfg, p, src, dst, wound):
    report = {a["agent"]: {"ready": ("interrupted" if wound[a["agent"]]["interrupted"] else wound[a["agent"]]["ready"]),
                           "started": "", "resumed": "", "note": ""} for a in p["move"]}
    handoff_progress.begin(p)          # from here on nothing but this run starts the plan's agents in <to>
    if not herdr.stop(p["from"]):
        handoff_progress.active_path(p["to"]).unlink(missing_ok=True)
        return failed(p, f"{p['from']} still running after 60 s; nothing started in {p['to']}", report)
    pinned = f" (stopped with it, pinned: {', '.join(pinned_names(p))})" if pinned_names(p) else ""
    log(p, {}, "handoff_down", f"{p['from']} stopped{pinned}")
    say(f"{p['from']} stopped{pinned}")
    alive = wait_for_exit(p, src)
    stamp, dcdir = datetime.now().strftime("%Y%m%dT%H%M%S"), compact.claude_dir(dst)
    moved = {}
    for a in p["move"]:
        if "*" in alive or a["pane"] in alive:
            moved[a["agent"]] = None
            report[a["agent"]]["note"] = "process still alive after down: fresh start from the state file"
            log(p, a, "handoff_fallback", "process still alive after down: no copy, fresh start", session=p["to"])
            continue
        try:
            moved[a["agent"]] = copy_conversation(a["cdir"] or compact.claude_dir(src), dcdir, a["sid"], stamp)
        except OSError as err:
            moved[a["agent"]] = None
            log(p, a, "handoff_warning", f"conversation not copied: {err}")
        if moved[a["agent"]]:
            same = os.path.realpath(a["cdir"] or compact.claude_dir(src)) == os.path.realpath(dcdir)
            log(p, a, "handoff_copied", (f"conversation {a['sid']} stays in place in {dcdir} (one profile)" if same
                                         else f"conversation {a['sid']} to {dcdir}"), session=p["to"])
        else:
            report[a["agent"]]["note"] = "conversation not moved: fresh start from the state file"
            log(p, a, "handoff_fallback", "no transcript copied: fresh start from the state file", session=p["to"])
    trust(cfg, p, src, dst, stamp)
    handoff_progress.note(p["to"], wound=wound, moved=moved)
    if p.get("no_start"):
        return park(p, wound, moved, report)
    return start_in(cfg, p, dst, wound, moved, report)


def park(p, wound, moved, report):
    """--no-start: <from> is down and the conversations are in <to>'s profile; nothing starts. The plan, with what
    the run learned, waits in `pending_path(<to>)` for `hk handoff resume <to>` (after a machine restart, say)."""
    path = pending_path(p["to"])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({**p, "phase": "start", "wound": wound, "moved": moved, "report": report}, indent=1))
    handoff_progress.active_path(p["to"]).unlink(missing_ok=True)      # the parked plan holds <to> from here
    what = (f"hk handoff {p['from']} -> {p['to']}: {p['from']} stopped, conversations copied, nothing started "
            f"(--no-start); start them with `hk handoff resume {p['to']}`, not `hk open {p['to']}` (that would start "
            f"fresh conversations)")
    log(p, {}, "handoff_parked", f"{what}; plan {path}", session=p["to"])
    say(what)
    compact.alarm(p["to"], what)
    return True


def unpark(cfg, p, dst):
    """`hk handoff resume`: the start of a parked handoff. A <to> that runs with agents meanwhile starts nothing and
    keeps the parked plan."""
    if herdr.sessions().get(p["to"], {}).get("running"):
        problem = occupied(p["to"])
        if problem:
            what = f"hk handoff resume {p['to']}: nothing started: {'; '.join(problem)}"
            log(p, {}, "handoff_failed", what, session=p["to"])
            say(what)
            compact.alarm(p["to"], what)
            return False
    pending_path(p["to"]).unlink(missing_ok=True)       # from here on, agents start: never twice
    handoff_progress.begin(p)
    say(f"hk handoff resume {p['to']}: starting the agents parked by the handoff from {p['from']}")
    return start_in(cfg, p, dst, p.get("wound") or {}, p.get("moved") or {}, p.get("report") or {
        a["agent"]: {"ready": "", "started": "", "resumed": "", "note": ""} for a in p["move"]})


def has_work(a, w, rows=None, holds=None, section=None):
    """Whether an agent has work in progress and gets its resume prompt at the start (else it sleeps): its READY
    said work=yes or said nothing, or it was working, or it has session crons, a hold or an HQ lease, or its state
    file lists a background task. The facts override a work=no."""
    name = a["agent"]
    status = ((rows or {}).get(name) or {}).get("status") or w.get("status")
    keys = set(holds or ()) | set(w.get("holds") or ())
    pane = f"/{a.get('pane', '')}"
    unknown = "crons" in w and w["crons"] is None     # no CronList seen: it may have session crons
    return (w.get("work") != "no" or status == "working" or bool(w.get("crons")) or unknown
            or any(k.split("@", 1)[0].endswith(pane) for k in keys)
            or background_listed(w.get("state"), section))


def background_listed(path, section=None):
    """True when the state file's background-tasks section ([restart] state_section, or its heading in any catalog
    language) has a list item other than "none"."""
    try:
        lines = Path(config_mod.expand(path)).read_text(errors="replace").splitlines() if path else []
    except OSError:
        return False
    heads = {section, *i18n.every("restart.state_section")} - {None, ""}
    inside = False
    for line in lines:
        if line.lstrip().startswith("#"):
            inside = any(h in line for h in heads)
            continue
        item = re.match(r"\s*(?:[-*+]|\d+[.)])\s+(\S.*)", line)
        if inside and item and not re.match(r"(brak|none|nothing|nic|-|—)\b", item.group(1), re.I):
            return True
    return False


def start_prompt_of(cfg, a):
    """The project start prompt (start_prompts) of a plan agent, or ''."""
    proj = cfg.project(a["project"]) if a.get("project") else None
    if proj is None or not proj.start_prompts:
        return ""
    return proj.start_prompts.get(dict(pane_agents(proj, max(proj.pane_count, len(proj.agents)))).get(a["agent"], ""),
                                  "")


def with_skill(cfg, a, text):
    """`text` after the project start prompt in plain words („Uruchom skill <command>”): a slash command in an inbox
    entry or inside a longer prompt would not expand. Not when the text already names that skill (a rule's own
    resume template that runs it)."""
    start = start_prompt_of(cfg, a).strip()
    if not start:
        return text
    if not start.startswith("/"):       # a prompt in words goes first as it is
        return text if start in text else f"{start} {text}"
    if re.search(re.escape(start.split()[0]) + r"(?![\w-])", text):
        return text
    return i18n.message("handoff.wake_skill", cfg.ui["language"]).replace("{skill}", start[1:]) + " " + text


def wake_text(cfg, p, a, wound, moved):
    """A sleeper's inbox entry: its continue prompt without the RESUMED tail, the start prompt first in words."""
    return with_skill(cfg, a, resume_prompt(cfg, p, a, wound, moved, tail=False)[0])


def start_all(cfg, p, dst, ws, wound, moved, report):
    """Every plan agent started at once, each in its own thread and `try`: an agent with work in progress (has_work)
    with its resume prompt as the start argument (prompted), the others with no prompt and their wake text in their
    inbox (asleep). A plain session already in the pane is prompted, never started again. {agent: prompt text} of
    the prompted; each one's RESUMED id and send time in its report row."""
    extra = {a["agent"]: ["--resume", a["sid"]] for a in p["move"] if continues(cfg, a["agent"], wound, moved)}
    texts, section = {}, cfg.restart["state_section"]
    hooked = inbox_hooked(compact.claude_dir(dst))
    if cfg.handoff.get("start_batch", START_BATCH) != START_BATCH:
        log(p, {}, "handoff_warning", f"[handoff] start_batch = {cfg.handoff['start_batch']} is ignored since 0.39.0: "
            "every agent starts at once", session=p["to"])
    if not hooked:
        log(p, {}, "handoff_warning", f"no `herdr-kit inbox hook` in {compact.claude_dir(dst)}/settings.json: "
            "every agent is prompted, none sleeps", session=p["to"])

    def one(a):
        name, row = a["agent"], report[a["agent"]]
        w = wound.get(name) or {}
        carried = carry_mail(p, a)
        prompted = not hooked or bool(carried) or has_work(a, w, section=section)
        if not prompted:
            try:
                wake = wake_text(cfg, p, a, wound, moved)
                if all(m.get("body") != wake for _, m in inbox.scan(inbox.box(p["to"], name))[0]):    # a resume puts it once
                    inbox.send(f"{p['to']}/{name}", wake, sender="herdr-kit", system=True)
            except inbox.InboxError as err:
                log(p, a, "handoff_warning", f"wake text not put in the inbox ({err}): prompted instead", session=p["to"])
                prompted = True
        text, ident = resume_prompt(cfg, p, a, wound, moved) if prompted else (None, None)
        if text:
            text = with_skill(cfg, a, text)
        handoff_progress.mark(p, name, "starting")        # from here its process may exist, with its prompt
        sent = time.time()                                  # it may answer before a slow start call returns
        what, detail = start_one(cfg, p, dst, ws, a, extra.get(name), text)
        if what == "failed" and not any(b in detail.lower() for b in BLOCKED) and agent_up(p["to"], name):
            log(p, a, "handoff_warning", f"start reported {detail[:200]!r}, but the agent is up: started",
                session=p["to"])
            what, detail = "started", next((ag.get("pane_id", "") for ag in herdr.result(
                p["to"], "agent", "list", check=False).get("agents", []) if ag.get("name") == name), "")
        if what == "present" and p.get("kind") == "migrate":
            what = "occupied"        # nothing of ours runs in <to> yet: the agent in that pane is another one, never prompted
        if what == "present":
            log(p, a, "handoff_present", f"a session already runs in {detail}: not started again", session=p["to"])
            if text:
                try:
                    herdr.prompt(p["to"], name, text, timeout=15)
                except herdr.InputHeld:         # collect types it at RESEND_MINUTES, once the box is empty
                    log(p, a, "handoff_warning", "resume prompt held: unsent text in the input box; typed again at "
                        f"{RESEND_MINUTES} min", session=p["to"])
            what = "started"
        if what == "started":
            row.update(started="yes", began=time.time())
            log(p, a, "handoff_started", f"in {p['to']} {detail}" + (" --resume" if name in extra else "")
                + ("" if text else " (asleep)"), session=p["to"])
            handoff_progress.mark(p, name, "started")
            if start_prompt_of(cfg, a):
                try:
                    hooks.remember_start_prompt(p["to"], name, detail)
                except Exception as err:     # noqa: BLE001 - the agent runs; only the start-prompt hook may type
                    log(p, a, "handoff_warning", f"start prompt not remembered ({type(err).__name__}: {err}): the "
                        "start-prompt hook may type it once more", session=p["to"])
            if text:
                texts[name] = text
                row.update(ident=ident, sent=sent)
                handoff_progress.mark(p, name, "prompted")
            else:
                row["resumed"] = "asleep"
                handoff_progress.mark(p, name, "asleep")
        elif any(b in detail.lower() for b in BLOCKED):
            row.update(started="blocked", note=f"{OWNER}: a dialog in the pane; send the resume prompt from this log")
            if text:
                texts[name] = text
                row.update(ident=ident, sent=sent)
            log(p, a, "handoff_blocked", f"{OWNER}: {detail[:200]}", session=p["to"])
            handoff_progress.mark(p, name, "failed", f"blocked: {detail[:200]}")
        else:
            code = herdr_code(detail)
            why = {"pending": f"Herdr resumes a saved conversation of {p['to']} in {detail} on attach",
                   "occupied": f"slot {detail} in {p['to']} was taken by another agent: not started, nobody prompted"}.get(
                what, f"{code}: {detail[:200]}" if code else detail[:200])
            row.update(started="no", note=why)
            log(p, a, "handoff_failed", f"not started: {why}", session=p["to"])
            handoff_progress.mark(p, name, "failed", why)

    def guarded(a):
        try:
            one(a)
        except Exception as err:         # noqa: BLE001 - one agent's failure never stops another's start
            why = f"{type(err).__name__}: {err}"
            report[a["agent"]].update(started="no", note=why)
            log(p, a, "handoff_failed", f"not started: {why}", session=p["to"])
            handoff_progress.mark(p, a["agent"], "failed", why)
    with ThreadPoolExecutor(max_workers=max(1, len(p["move"]))) as pool:
        list(pool.map(guarded, p["move"]))
    return texts


def carry_mail(p, a):
    """Unread inbox entries of the agent in <from> moved to its box in <to> (its <from> box is read by nobody now):
    how many. Mail waiting for an agent is work, so it is prompted rather than left asleep."""
    n = 0
    for path, _ in inbox.scan(inbox.box(p["from"], a["agent"]))[0]:
        dest = inbox.box(p["to"], a["agent"])
        dest.mkdir(parents=True, exist_ok=True)
        try:
            os.replace(path, dest / path.name)
            n += 1
        except FileNotFoundError:                          # read meanwhile
            pass
        except OSError as err:                             # it stays in <from>; the move goes on
            log(p, a, "handoff_warning", f"inbox entry {path.name} not moved to {p['to']} ({err})", session=p["to"])
    if n:
        log(p, a, "handoff_mail", f"{n} unread inbox entries moved from {p['from']} to {p['to']}", session=p["to"])
    return n


def agent_up(sname, name):
    """True only when Herdr's agent list of `sname` names `name` (not knowing counts as no)."""
    try:
        return any(ag.get("name") == name for ag in herdr.result(sname, "agent", "list", check=False).get("agents", []))
    except herdr.HerdrError:
        return False


def inbox_hooked(cdir):
    """True when the profile `cdir` runs `herdr-kit inbox hook` on UserPromptSubmit, so a sleeper gets its text."""
    try:
        hooks_ = json.loads((Path(cdir) / "settings.json").read_text()).get("hooks", {}).get("UserPromptSubmit", [])
        return any(" inbox hook" in (h.get("command") or "") for e in hooks_ for h in e.get("hooks", []))
    except (OSError, ValueError, AttributeError, TypeError):
        return False


def herdr_code(detail):
    """Herdr's error code in a failed command's text (`"code":"agent_pane_busy"`), or None: it comes after the
    command, so a reason cut to its first 200 characters would lose it."""
    m = re.search(r'"code"\s*:\s*"([a-z_]+)"', detail)
    return m.group(1) if m else None


def start_one(cfg, p, dst, ws, a, extra, prompt):
    """reconcile.start_agents for one plan agent, a pane whose shell is not ready yet (SHELL_NOT_READY) tried again
    after each of retry_waits(): (outcome, detail)."""
    name, proj = a["agent"], cfg.project(a["project"]) if a.get("project") else None
    if proj is None or a["project"] not in ws:
        return "failed", f"no workspace {a['project']} in {p['to']}"
    waits = retry_waits()
    for attempt in range(1, len(waits) + 2):
        try:
            out = reconcile.start_agents(cfg, dst, ws[a["project"]], proj, False, only={name},
                                         extra={name: extra} if extra else None, prompts={name: prompt} if prompt else None)
        except herdr.HerdrError as err:
            out = {name: ("failed", str(err))}
        what, detail = out.get(name, ("failed", f"no pane for it in {p['to']}"))
        code = next((c for c in SHELL_NOT_READY if c in detail), None)
        if what != "failed" or code is None or attempt > len(waits):
            return what, detail
        log(p, a, "handoff_wait", f"{code} for {name}: shell not ready; try {attempt + 1} of {len(waits) + 1} in "
            f"{waits[attempt - 1]} s", session=p["to"])
        time.sleep(waits[attempt - 1])


def follow_watches(cfg, p):
    """Each [[watch]] pinned to a moved agent's <from>/<agent> now names <to>/<agent> in the config file (copied to
    `.bak-<time>` first, put back when the edited file does not load); a watch set in another layer is only logged."""
    moving = {f"{p['from']}/{a['agent']}": a for a in p["move"]}
    pinned = [w for w in cfg.watches if w.agent in moving]
    if not pinned:
        return
    path = config_mod.config_path()
    try:
        text = path.read_text()
    except OSError as err:
        log(p, {}, "handoff_warning", f"watches not moved, {path} not read: {err}", session=p["to"])
        return
    targets = {w.agent: f"{p['to']}/{w.agent.split('/', 1)[1]}" for w in pinned}
    lines, table, in_string, hit = text.splitlines(keepends=True), None, False, set()
    for i, line in enumerate(lines):
        if not in_string:
            head = re.match(r"[ \t]*\[\[?[ \t]*([^\]]+?)[ \t]*\]", line)
            table = head.group(1) if head else table
            m = re.match(r'([ \t]*agent[ \t]*=[ \t]*)"([^"]*)"', line)
            if table == "watch" and m and m.group(2) in targets:
                lines[i] = f'{m.group(1)}"{targets[m.group(2)]}"' + line[m.end():]
                hit.add(m.group(2))
        in_string ^= line.count('"""') % 2 == 1          # a multi-line string: its lines are text, not keys
    new, done = "".join(lines), []
    for w in pinned:
        target = targets[w.agent]
        if w.agent in hit:
            done.append((w, target))
        else:
            log(p, moving[w.agent], "handoff_warning", f"watch {w.name} names {w.agent} outside {path}: point it at "
                f"{target} by hand", session=p["to"])
    if not done:
        return
    backup = path.with_name(f"{path.name}.bak-{datetime.now():%Y%m%dT%H%M%S}")
    try:
        shutil.copy2(path, backup)
        path.write_text(new)
        config_mod.load(path, check_paths=False)
    except (OSError, config_mod.ConfigError) as err:
        if backup.exists():
            shutil.copy2(backup, path)
        log(p, {}, "handoff_warning", f"watches not moved ({err}); {path} as it was", session=p["to"])
        return
    for w, target in done:
        log(p, moving[w.agent], "handoff_watch", f"watch {w.name}: {w.agent} -> {target} in {path} (backup {backup})",
            session=p["to"])


def log_resumed(cfg, p, wound, moved):
    """A row for each agent whose conversation is resumed although `[handoff] conversation` is "fresh" because no READY
    confirmed a state file (what that costs on a cold cache). Not for a migration within one profile: it resumes in
    place by design, nothing is cold."""
    for a in p["move"]:
        if (continues(cfg, a["agent"], wound, moved) and cfg.handoff["conversation"] == "fresh"
                and not (wound.get(a["agent"]) or {}).get("resume")):
            rec = context.find_record(cfg.context["state_dir"], a["sid"], p["from"], a["pane"]) or {}
            ctx = rec.get("context_tokens")
            cost = f" ({context.k(ctx)} of context on a cold cache)" if isinstance(ctx, int) else ""
            log(p, a, "handoff_fallback", f"state file not confirmed: the conversation is resumed{cost}",
                session=p["to"])


def start_in(cfg, p, dst, wound, moved, report):
    """The watches pinned to <from> follow first (nothing after this may lose them), `hk up <to>` without autostart,
    every moved agent started at once (start_all), RESUMED of the prompted ones, the report, the alarm and the end
    of the active marker."""
    follow_watches(cfg, p)
    try:
        up(cfg, p, dst)
        ws = {w["label"]: w["workspace_id"] for w in herdr.result(p["to"], "workspace", "list")["workspaces"]}
    except (herdr.HerdrError, reconcile.ReconcileBusy, SystemExit) as err:
        return failed(p, f"hk up {p['to']} failed: {err}", report)
    log(p, {}, "handoff_up", f"{p['to']} up, no autostart", session=p["to"])
    before = log_usage(p, dst, "before the start")
    log_resumed(cfg, p, wound, moved)
    texts, problems = start_all(cfg, p, dst, ws, wound, moved, report), []
    runs = [r for r in report.values() if r["started"] == "yes"]
    asleep = sum(1 for r in runs if r["resumed"] == "asleep")
    what = f"all {len(report)} run" if len(runs) == len(report) else f"{len(runs)} of {len(report)} run"
    what = f"{label(p)} {p['from']} -> {p['to']}: {what}; {len(runs) - asleep} prompted, {asleep} asleep"
    log(p, {}, "handoff_running", what, session=p["to"])
    say(what)
    compact.alarm(p["to"], what)
    for a in p["move"]:
        row = report[a["agent"]]
        if row["started"] == "blocked":
            problems.append(f"{a['agent']} {OWNER}")
        elif row["started"] != "yes":
            problems.append(f"{a['agent']} not started: {row['note']}")
    blocked = {a["agent"]: a for a in p["move"] if report[a["agent"]]["started"] == "blocked"}
    if blocked:
        late = wait_dialogs(p, blocked)
        for name in late:
            report[name].update(started="yes", note="")
            problems.remove(f"{name} {OWNER}")
            log(p, late[name], "handoff_started", f"in {p['to']} once the dialog was closed", session=p["to"])
            handoff_progress.mark(p, name, "prompted" if name in texts else "asleep")
            if name not in texts:
                report[name]["resumed"] = "asleep"
    problems.extend((p.get("blocked") or {}).values())      # a migration's agent held back is not started: a problem
    waiting = {a["agent"]: a for a in p["move"] if a["agent"] in texts and report[a["agent"]]["started"] == "yes"}
    collect(cfg, p, dst, wound, waiting, texts, report, problems)
    table(report)
    for a in p["move"]:                 # what "send its resume prompt from the log" refers to
        if report[a["agent"]]["resumed"] not in ("yes", "asleep"):
            text = texts.get(a["agent"]) or resume_prompt(cfg, p, a, wound, moved)[0]
            say(f"resume prompt for {a['agent']} (send it in {p['to']} once the agent is ready):\n{text}")
    after = log_usage(p, dst, "after the start", before)
    ok = not problems
    asleep = sum(1 for r in report.values() if r["resumed"] == "asleep")
    done = (f"all {len(report)} run; {len(report) - asleep} resumed, {asleep} asleep" if asleep
            else "every agent resumed")
    if p.get("kind") == "migrate":      # "moved 2 of 3; stayed: kb (DEFER)", then what went wrong
        from . import migrate
        up_now = sum(1 for r in report.values() if r["started"] == "yes")
        line = migrate.report_line(p.get("total") or len(report), up_now, p.get("stayed") or {})
        summary = f"{label(p)} {p['from']} -> {p['to']}: " + "; ".join([line, *problems])
    else:
        summary = f"hk handoff {p['from']} -> {p['to']}: " + (done if ok else "; ".join(problems))
    if not ok:
        some = any(r["started"] in ("yes", "blocked") for r in report.values())
        summary += "; " + (partial(p) if some else way_back(p))
    try:
        low = compact.note_low_server(p["to"])      # a handoff must not leave <to> lagging
    except Exception as err:            # noqa: BLE001 - a check never fails a move that went well
        low = f"server priority not read: {err}"
    if low:
        say(low)
    log(p, {}, "handoff_done" if ok else "handoff_failed", summary, session=p["to"])
    try:
        summary += cost_text(cfg, p, dst, report, before, after)
    except Exception as err:            # noqa: BLE001 - a measurement never fails a move that went well
        log(p, {}, "handoff_warning", f"cost not measured: {type(err).__name__}: {err}", session=p["to"])
    summary += end(p, ok)
    compact.alarm(p["to"], summary)
    return ok


def cost(cfg, p, dst, report):
    """What the move cost in <to>, weighed by spend.weight (list-price dollars, a proxy for the limit): each agent's
    calls in its project's transcripts from its start (`sent`, else `began`) to its RESUMED, or the end of a woken
    sleeper's first turn, else now; a sleeper never woken counts nothing. A call counts once. {total, calls, agents}."""
    now, windows = time.time(), {}
    for a in p["move"]:
        row = report[a["agent"]]
        start = row.get("sent") or row.get("began")
        if start and (row["resumed"] != "asleep" or row.get("end")):
            windows[a["agent"]] = (a, start, row.get("end") or now)
    if not windows:
        return {"total": 0.0, "calls": 0, "agents": {}}
    calls = spend.scan([str(compact.claude_dir(dst))], min(w[1] for w in windows.values()) - 1,
                       max(w[2] for w in windows.values()))
    counted, agents = set(), {}
    for name, (a, start, end) in windows.items():
        proj = cfg.project(a["project"]) if a.get("project") else None
        encoded = re.sub(r"[^A-Za-z0-9]", "-", os.path.expanduser(str(proj.path))) if proj else ""
        mine = [c for c in calls if start <= c.at <= end and c.mid not in counted
                and (c.project == a["project"] or encoded.endswith("-" + c.project))]
        counted.update(c.mid for c in mine)
        agents[name] = sum(c.cost for c in mine)
    return {"total": sum(agents.values()), "calls": len(counted), "agents": agents}


def cost_text(cfg, p, dst, report, before, after):
    """The cost of the move, logged (handoff_cost) and as the tail of the final alarm ('' when no call was measured)."""
    c = cost(cfg, p, dst, report)
    if not c["calls"]:
        return ""
    line = f"estimated cost in {p['to']}: ${c['total']:.2f} at list prices ({c['calls']} calls; a proxy, not the limit's own weighting)"
    if isinstance(before, (int, float)) and isinstance(after, (int, float)):
        line += f"; status line {after - before:+g} pp of the week, may lag"
    log(p, {}, "handoff_cost", line + " " + json.dumps({k: round(v, 4) for k, v in c["agents"].items()}), session=p["to"])
    return "; " + line


def log_usage(p, dst, when, before=None):
    """Log <to>'s weekly usage (its status line snapshot, which may lag a few minutes); returns the percentage."""
    pct = (usage_snapshot(dst) or {}).get("seven_day_pct")
    if not isinstance(pct, (int, float)):
        return None
    delta = f" (+{pct - before} pp since the start; the status line may lag)" if isinstance(before, (int, float)) else ""
    log(p, {}, "handoff_usage", f"{p['to']} at {pct}% of its weekly limit {when}{delta}", session=p["to"])
    return pct


def wait_dialogs(p, blocked):
    """Wait up to DIALOG_MINUTES for agents blocked by a dialog in <to> (herdr-kit never answers one) to become idle,
    so each still gets its resume prompt. {agent: plan row} of those that did."""
    say(f"waiting up to {DIALOG_MINUTES} min for the owner to close the dialog of {', '.join(sorted(blocked))}")
    ready, deadline = {}, time.time() + DIALOG_MINUTES * 60
    while len(ready) < len(blocked) and time.time() < deadline:
        for name, a in blocked.items():
            if name in ready:
                continue
            ag = herdr.result(p["to"], "agent", "get", name, check=False).get("agent") or {}
            if ag.get("agent_status") in compact.IDLE:
                ready[name] = a
                say(f"{name}: dialog closed")
        if len(ready) < len(blocked):
            time.sleep(POLL)
    return ready


def resume_prompt(cfg, p, a, wound, moved, tail=True):
    """(text, id) of an agent's continue prompt in <to>. Its conversation resumed: its rule's own resume_template,
    else [handoff] resume_template; a new conversation by choice: the rule's own template, else [handoff]
    fresh_template (the state file, the old transcript to search); not moved: the fresh-start text. An interrupted
    agent is told which step was cut. Then the tail asking for RESUMED."""
    name, lang = a["agent"], cfg.ui["language"]
    w, resumed = wound.get(name) or {}, continues(cfg, name, wound, moved)
    template = compact.rule_for(cfg.compact, p["to"], name)["resume_template"]
    if template in i18n.every("compact.resume"):      # a built-in compact resume speaks of /clear
        template = (cfg.handoff["resume_template"] if resumed else cfg.handoff["fresh_template"] if moved.get(name)
                    else i18n.message("handoff.resume_fresh", lang))
    ident = secrets.token_hex(3)
    state = w.get("state") or ""
    transcript = str(compact.claude_dir(cfg.session(p["to"])) / moved[name][0]) if moved.get(name) else ""
    values = {"agent": name, "session": p["to"], "project": a["project"] or "", "ctx": "", "now": datetime.now(),
              "id": ident, "state_file": state, "state_file_latest": state,
              "state_section": cfg.restart["state_section"], "from_session": p["from"], "to_session": p["to"],
              "transcript": transcript}
    text = compact.fill(template, values)
    if resumed and template != cfg.handoff["resume_template"]:
        text += " " + i18n.message("handoff.moved_note", lang)     # a rule's own template speaks of its state file
    if w.get("interrupted"):
        text += " " + i18n.message("handoff.interrupted", lang).replace("{last_tool}", w.get("last_tool") or "?")
    if w.get("crons"):
        text += i18n.message("crons.recreate", lang).replace("{crons}", crons.render(w["crons"], crons_file(p, name)))
    return text + (compact.fill(cfg.handoff["resume_tail_template"], values) if tail else ""), ident


def crons_file(p, name):
    """Where a cron list too long for a prompt is written (next to the run's log)."""
    log_file = Path(p.get("log") or compact.log_path())
    return log_file.with_name(f"{log_file.stem}-{name}-crons.json")


def collect(cfg, p, dst, wound, waiting, texts, report, problems):
    """After the move: RESUMED from each prompted agent in `waiting` ({agent: plan row}; its prompt went with its
    start), however late; at RESEND_MINUTES the prompt once more (typed: the TUI is up by then), at GIVE_UP_MINUTES
    a problem naming the one command that sends it again. A sleeper whose inbox entry was read is marked woken."""
    cdir = str(compact.claude_dir(dst))
    resumed, resent = {}, set()
    waiting = {name: (a, re.compile(rf"RESUMED\s+id={report[name]['ident']}"), report[name]["sent"])
               for name, a in waiting.items()}
    asleep = {a["agent"] for a in p["move"] if report[a["agent"]]["resumed"] == "asleep"}

    def woken():
        for name in sorted(asleep):
            if not inbox.pending(p["to"], name):
                asleep.discard(name)
                report[name]["end"] = time.time() + TURN_SECONDS
                handoff_progress.mark(p, name, "woken")
                log(p, {"agent": name}, "handoff_woken", "its inbox entry was read", session=p["to"])

    def look():
        woken()
        for name, (a, rx, sent) in list(waiting.items()):
            if restart.answer(cdir, None, rx, sent - 5):
                report[name].update(resumed="yes", end=time.time())
                resumed[name] = (a, rx, sent)
                log(p, a, "handoff_resumed", f"in {cdir} after {(time.time() - sent) / 60:.0f} min", session=p["to"])
                handoff_progress.mark(p, name, "resumed")
                say(f"{name}: RESUMED in {p['to']}")
                del waiting[name]
            elif time.time() - sent >= RESEND_MINUTES * 60 and name not in resent:
                try:
                    herdr.prompt(p["to"], name, texts[name], timeout=15)
                except herdr.InputHeld:
                    continue                # a draft in the box: tried again at the next look
                except herdr.HerdrError as err:
                    resent.add(name)
                    log(p, a, "handoff_warning", f"continue prompt not sent again: {err}", session=p["to"])
                    continue
                resent.add(name)
                log(p, a, "handoff_resend", f"no RESUMED within {RESEND_MINUTES} min; continue prompt sent again",
                    session=p["to"])
    while True:
        look()
        if not waiting or all(time.time() - sent >= GIVE_UP_MINUTES * 60 for _, _, sent in waiting.values()):
            break
        time.sleep(POLL)
    woken()
    for name, (a, _, _) in waiting.items():
        command = resend_command(p, name, texts[name])
        report[name].update(resumed="no", note=f"no RESUMED within {GIVE_UP_MINUTES} min in {cdir}")
        log(p, a, "handoff_failed", f"no RESUMED within {GIVE_UP_MINUTES} min in {cdir}; resend: {command}",
            session=p["to"])
        problems.append(f"{name}: no RESUMED within {GIVE_UP_MINUTES} min; resend: {command}")
    check_crons(cfg, p, cdir, wound, resumed, report, problems)


def resend_command(p, name, text):
    """The shell command that sends an agent's continue prompt again, its text in a 0600 file next to the run's log."""
    log_file = Path(p.get("log") or compact.log_path())
    path = log_file.with_name(f"{log_file.stem}-{name}-prompt.txt")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as fh:
            fh.write(text)
    except OSError as err:
        return f"(prompt file {path} not written: {err})"
    return f'HERDR_SESSION={p["to"]} herdr agent prompt {name} "$(cat {path})"'


def check_crons(cfg, p, cdir, wound, resumed, report, problems):
    """After RESUMED: each agent's CronList in <to> against the crons its CronList showed in <from> (crons.verify;
    the missing ones named once more, then a problem). An agent whose crons in <from> are unknown is not checked."""
    lang, watch = cfg.ui["language"], {}
    for name, (a, rx, sent) in resumed.items():
        expected = (wound.get(name) or {}).get("crons")
        if expected is None:
            report[name]["crons"] = "?"
            continue
        if not expected:
            report[name]["crons"] = "0/0"
            continue
        path = crons.found(cdir, rx, sent - 5)
        if not path:
            report[name]["crons"] = "?"
            log(p, a, "handoff_warning", f"conversation with RESUMED not found in {cdir}: crons not checked",
                session=p["to"])
            continue
        watch[name] = {"cdir": cdir, "path": path, "expected": expected, "since": sent - 5}

    def send(name, missing):
        a = resumed[name][0]
        text = i18n.message("crons.missing", lang).replace("{crons}", crons.render(missing, crons_file(p, name)))
        try:
            herdr.prompt(p["to"], name, text, timeout=15)
        except herdr.HerdrError as err:
            log(p, a, "handoff_warning", f"missing crons not named: {err}", session=p["to"])
            return False
        log(p, a, "handoff_crons_resend", f"{len(missing)} session cron(s) missing; named once more", session=p["to"])
        return True
    got = crons.verify(watch, send, poll=POLL) if watch else {}
    for name, w in watch.items():
        a, jobs = resumed[name][0], got.get(name)
        report[name]["crons"] = crons.score(w["expected"], jobs)
        lost = crons.missing(w["expected"], jobs or [])
        if lost:
            what = "; ".join(f"{j['cron']} {' '.join(j['prompt'].split())[:60]!r}" for j in lost)
            log(p, a, "handoff_crons_missing", f"{len(lost)} of {len(w['expected'])} session cron(s) missing in "
                f"{p['to']}: {what}", session=p["to"])
            problems.append(f"{name}: {len(lost)} session cron(s) missing")
        else:
            log(p, a, "handoff_crons_ok", f"{len(w['expected'])} session cron(s) back", session=p["to"])
        if extra := crons.doubled(jobs or []):
            log(p, a, "handoff_warning", "session cron(s) doubled: " + ", ".join(f"{j['id']} {j['cron']}" for j in extra),
                session=p["to"])


def table(report):
    print(f"{'agent':<22} {'READY':<6} {'started':<8} {'RESUMED':<8} {'crons':<6} note", flush=True)
    for name, r in report.items():
        print(f"{name:<22} {r['ready']:<6} {r['started']:<8} {r['resumed']:<8} {r.get('crons', ''):<6} {r['note']}",
              flush=True)


def run_file(cfg, path):
    say(f"hk handoff --run {path} ({restart.build()})")
    p = json.loads(Path(path).read_text())
    p.setdefault("log", str(Path(path).with_suffix(".log")))
    return run(cfg, p)
