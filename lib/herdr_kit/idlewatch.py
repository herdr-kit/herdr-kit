# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The idle watchdog: a named agent that sat idle with no open PR of its own is woken, and HQ is told.

A cron inside a Claude session dies with a compact, a restart or a profile switch, so a lane agent that stopped
could sit unnoticed for hours. This runs in the compact daemon (launchd), is configured by `[idle_watch]` in
config.toml and finds agents by name in `herdr agent list` of every running session, never by profile.

An agent counts as stalled when its status is idle for `idle_minutes`, it has no background task, and the open PRs
(`gh pr list`, in the agent's own folder) hold none whose head branch matches the agent's `pr_branch` and not
`pr_branch_not`: the PRs of the gh account, and those of the entry's `pr_authors` updated within PR_FRESH_MINUTES (a
GitHub App is often shared and keeps PRs open for days, which would silence the watch for good). If `gh` cannot
answer, the PR condition is left out: a needless wake costs one turn, a missed stall hours. Herdr shows
an agent that waits for its own background shell or Monitor as idle, so the transcript is asked too: a background
task younger than BACKGROUND_MAX_MINUTES counts as work, and the idle clock starts when it ends. An older one no
longer counts, so a hung process does not hide the agent for good; only a background shell still counts while its output
file was written within SHELL_QUIET_MINUTES, for at most SHELL_MAX_MINUTES (a long test run). An agent whose own
PR stays open for hours (waiting for CI or a review) is never woken: that wait is the coordinator's PR-merge tick,
not a stall.

Each check, at most once per `idle_minutes`, wakes the agent (`message`, first line `[wake:KIND] ...`) and sends a copy
to `notify` without a wake. After `wakes_before_alarm` wakes in a row that changed nothing (no PR, no long stretch
of work in between) `notify` gets an ALARM with a wake, once, and the agent is left alone until it has worked for
`idle_minutes` or opened a PR. A stretch of work shorter than a minute (a message answered with one short turn) does not restart the clock. A failed
send counts as a failed wake. State: idle-watch.json next to the compact log."""
import json
import os
import re
import shutil
import subprocess
import time
from datetime import datetime

from . import compact, config as config_mod, context, herdr, inbox, pooladopt, pools as pools_mod
from .compact import iso, log, root, write_atomic

SENDER = "herdr-kit idle watch"
GH_TIMEOUT = 20
BLIP_SECONDS = 60       # a stretch of work shorter than this does not restart the idle clock
BACKGROUND_MAX_MINUTES = 120    # a background task older than this no longer counts as work
SHELL_QUIET_MINUTES = 30        # ... unless it is a shell whose output file was written within this
SHELL_MAX_MINUTES = 24 * 60     # ... and even such a shell stops counting at this age
PR_FRESH_MINUTES = 120          # a PR of a further author counts only while it was updated within this
GH_FALLBACKS = ("/opt/homebrew/bin/gh", "/usr/local/bin/gh")


def state_path():
    return root() / "idle-watch.json"


def load_state(path):
    try:
        data = json.loads(path.read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def running_agents(cfg):
    """{agent name: (session, agent)} for the agents of every running managed session; the first session wins."""
    running = herdr.sessions()
    out = {}
    for s in cfg.sessions:
        if not running.get(s.name, {}).get("running"):
            continue
        for ag in herdr.result(s.name, "agent", "list", check=False).get("agents", []):
            name = ag.get("name")
            if name and name not in out:
                out[name] = (s.name, ag)
    return out


def _fresh(updated, now):
    try:
        when = datetime.fromisoformat(str(updated).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return False
    return now - when <= PR_FRESH_MINUTES * 60


def open_prs(cwd, authors=(), now=None):
    """Head branches of the open PRs in the repository of `cwd`: those of the gh account, and those of `authors` that
    were updated within PR_FRESH_MINUTES. A query that fails leaves its author out; None when gh cannot say at all."""
    gh = shutil.which("gh") or next((p for p in GH_FALLBACKS if shutil.which(p)), None)
    if not gh or not cwd:
        return None
    now = time.time() if now is None else now
    branches = None
    for author in ("@me", *authors):
        mine = author == "@me"
        try:
            r = subprocess.run([gh, "pr", "list", "--state", "open", "--author", author, "--limit", "100", "--json",
                                "headRefName" if mine else "headRefName,updatedAt"], cwd=cwd, capture_output=True,
                               text=True, timeout=GH_TIMEOUT, check=False)
            if r.returncode:
                continue
            found = [str(p.get("headRefName") or "") for p in json.loads(r.stdout)
                     if mine or _fresh(p.get("updatedAt"), now)]
        except (OSError, ValueError, subprocess.SubprocessError, TypeError, AttributeError):
            continue
        branches = (branches or []) + found
    return branches


def still_writing(task, now):
    """Whether the task is a shell, at most SHELL_MAX_MINUTES old, whose output file was written lately."""
    if not task.get("output") or now - task["at"] > SHELL_MAX_MINUTES * 60:
        return False
    try:
        return now - os.stat(task["output"]).st_mtime <= SHELL_QUIET_MINUTES * 60
    except OSError:
        return False


def running_background(cfg, session, ag, now):
    """The background tasks (shells, Monitors, subagents) the agent's conversation still waits for, those older than
    BACKGROUND_MAX_MINUTES left out unless `still_writing`. [] when they cannot be read: a needless wake costs one
    turn, a missed stall hours."""
    try:
        s = next(x for x in cfg.sessions if x.name == session)
        sid = (ag.get("agent_session") or {}).get("value") or ""
        rec = context.find_record(cfg.context["state_dir"], sid, session, ag.get("pane_id"), None, now)
        sid = context.conversation_id(rec, sid, [compact.claude_dir(s)])
        running, stale = compact.background_tasks(str(compact.claude_dir(s)), sid, now, BACKGROUND_MAX_MINUTES)
        return running + [t for t in stale if still_writing(t, now)]
    except Exception as err:     # noqa: BLE001 - the watch goes on with the agent's status alone
        log({"at": iso(now), "action": "idle_watch_error", "session": session, "agent": ag.get("name"),
             "error": f"background tasks: {err}"[:300]})
        return []


def own_prs(branches, entry):
    pick, drop = entry["pr_branch"], entry["pr_branch_not"]
    return [b for b in branches if (not pick or re.search(pick, b)) and not (drop and re.search(drop, b))]


def mail(to, body, wake):
    inbox.send(to, body, sender=SENDER, wake=wake, system=True, lang=inbox.language())


def notify_target(cfg, found, session):
    """(session, agent) that is told about the idle agent of `session`, or None. `notify` names one agent; when that is
    the default coordinator and the idle agent is in another pool, the coordinator of the idle agent's own pool is told
    (`hq-<pool>`, when that pool has one and it runs). Otherwise it is `found[notify]`, and `walled` refuses it."""
    notify = cfg.idle_watch["notify"]
    hq = found.get(notify) if notify else None
    pool = pools_mod.pool_of(cfg, session)
    if hq is None or pool is None or pool == pools_mod.pool_of(cfg, hq[0]):
        return hq
    if notify != pooladopt.hq_agent(cfg, config_mod.DEFAULT_POOL):
        return hq
    own = pooladopt.hq_agent(cfg, pool)
    return (found.get(own) or hq) if own else hq


def walled(cfg, session, hq, now, name):
    """True when HQ (the `notify` agent) is in another pool than the idle agent's session: nothing is sent, one line
    `idle_watch_wall` is logged. The subject agent's session is the sender."""
    why = pools_mod.crossing(cfg, session, hq[0], "idle watch notify")
    if why:
        log({"at": iso(now), "session": session, "agent": name, "to": f"{hq[0]}/{hq[1]['name']}",
             "action": "idle_watch_wall", "reason": why})
    return bool(why)


def clock(ts):
    return datetime.fromtimestamp(ts).strftime("%H:%M")


def tick(cfg, now=None, agents=None, prs=None, send=None, alarm=compact.alarm, path=None,
         background=None):
    """One pass: wake or alarm for the stalled agents. Returns [{"agent", "action": wake|alarm|wake_failed}]. Never
    raises for one agent's problem."""
    st_cfg = cfg.idle_watch
    if not st_cfg["enabled"] or not st_cfg["agents"]:
        return []
    now = time.time() if now is None else now
    path = path or state_path()
    send = send or mail
    prs = prs or open_prs
    background = background or (lambda session, ag, now: running_background(cfg, session, ag, now))
    found = (agents or (lambda: running_agents(cfg)))()
    state = load_state(path)
    wait = st_cfg["idle_minutes"] * 60
    events = []
    names = {e["name"] for e in st_cfg["agents"]}
    state = {k: v for k, v in state.items() if k in names}      # a removed agent is forgotten
    for entry in st_cfg["agents"]:
        name = entry["name"]
        here = found.get(name)
        if not here:
            state.pop(name, None)
            continue
        session, ag = here
        hq = notify_target(cfg, found, session)
        e = state.setdefault(name, {"idle_since": None, "busy_since": None, "seq": None, "wakes": 0, "alarmed": False,
                                    "last_check": None})
        seq = ag.get("state_change_seq")
        seen, e["last_seen"] = e.get("last_seen"), now
        if ag.get("agent_status") not in compact.IDLE or background(session, ag, now):
            if e.get("idle_since") is not None:
                e["resume_idle"] = e["idle_since"]          # a short episode of work gives this clock back
            e["idle_since"] = None
            e["busy_since"] = e.get("busy_since") or now
            e["seq"] = seq
            if now - e["busy_since"] >= wait:
                e["wakes"], e["alarmed"], e["resume_idle"] = 0, False, None
            continue
        blip = e.get("busy_since") is not None and now - e["busy_since"] < BLIP_SECONDS
        resume = e.pop("resume_idle", None)
        e["busy_since"] = None
        if e.get("idle_since") is None and blip and resume is not None:
            e["idle_since"], e["seq"] = resume, seq
        elif e.get("idle_since") is not None and e.get("seq") != seq and seen is not None and now - seen < BLIP_SECONDS:
            e["seq"] = seq                                  # worked and idle again between two ticks: still the same wait
        elif e.get("idle_since") is None or e.get("seq") != seq:
            e["idle_since"], e["seq"], e["last_check"] = now, seq, None
        if now - e["idle_since"] < wait or (e.get("last_check") is not None and now - e["last_check"] < wait):
            continue
        e["last_check"] = now
        try:
            cwd, authors = ag.get("cwd") or "", entry["pr_authors"]
            branches = prs(cwd, authors, now) if authors else prs(cwd)
            if branches is not None and own_prs(branches, entry):
                e["wakes"], e["alarmed"] = 0, False
                continue
            if e["wakes"] >= st_cfg["wakes_before_alarm"]:
                if not e["alarmed"]:
                    e["alarmed"] = True
                    events.append(_alarm(cfg, st_cfg, entry, e, hq, session, now, send, alarm))
                continue
            events.append(_wake(cfg, entry, e, session, hq, now, send))
        except Exception as err:     # noqa: BLE001 - one agent's problem never stops the others or the tick
            log({"at": iso(now), "action": "idle_watch_error", "session": session, "agent": name,
                 "error": str(err)[:300]})
    write_atomic(path, json.dumps(state))
    return events


def _wake(cfg, entry, e, session, hq, now, send):
    name, since = entry["name"], clock(e["idle_since"])
    body = entry["message"].replace("{since}", since)
    e["wakes"] += 1
    e["last_wake"] = now
    try:
        send(f"{session}/{name}", body, True)
        action, why = "wake", ""
    except Exception as err:     # noqa: BLE001 - counts as a failed wake, the next check decides again
        action, why = "wake_failed", str(err)[:300]
    log({"at": iso(now), "session": session, "agent": name, "action": f"idle_{action}", "idle_since": iso(e["idle_since"]),
         "wakes": e["wakes"], "reason": why})
    if hq and not walled(cfg, session, hq, now, name):
        try:
            send(f"{hq[0]}/{hq[1]['name']}", f"idle-watch: {name} idle since {since}; wake {e['wakes']} "
                 f"{'sent' if action == 'wake' else 'FAILED: ' + why}", False)
        except Exception:     # noqa: BLE001, S110 - the copy is a courtesy
            pass
    return {"agent": name, "action": action}


def _alarm(cfg, st_cfg, entry, e, hq, session, now, send, alarm):
    name, since = entry["name"], clock(e["idle_since"])
    text = (f"[wake:ALARM] idle-watch: {name} still idle since {since} after {e['wakes']} wakes, no PR of its own. "
            "Look at the agent.")
    log({"at": iso(now), "session": session, "agent": name, "action": "idle_alarm", "idle_since": iso(e["idle_since"]),
         "wakes": e["wakes"]})
    if hq and not walled(cfg, session, hq, now, name):
        try:
            send(f"{hq[0]}/{hq[1]['name']}", text, True)
        except Exception:     # noqa: BLE001, S110 - the desktop alarm below still says it
            pass
    try:
        alarm(session, text.removeprefix("[wake:ALARM] "))
    except Exception:     # noqa: BLE001, S110 - the log entry and the message still say it
        pass
    return {"agent": name, "action": "alarm"}


def doctor_check(cfg, check):
    """A WARN for a configured agent that is not running. Never raises."""
    from .doctor import WARN, agent_pools
    try:
        if not cfg.idle_watch["enabled"]:
            return
        found = running_agents(cfg)
        for entry in cfg.idle_watch["agents"]:
            if entry["name"] not in found:
                check(WARN, f"idle_watch: {entry['name']} is not running", "hk start; hk status",
                      id=f"idle_watch:{entry['name']}", pools=agent_pools(cfg, entry["name"]))
    except Exception as err:    # noqa: BLE001 - doctor must go on with its other checks
        check(WARN, f"idle_watch: check failed ({err or type(err).__name__})", "hk compact status", id="idle_watch_check")
