# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT
"""The hook timeout watch: a hook that Claude Code cancelled on its timeout is reported.

A timed-out PreToolUse hook does not block the call, so a guard can be skipped under load without a word. Claude Code
writes each one to the transcript as a `hook_cancelled` attachment. `tick` (the compact daemon, at most every
SWEEP_SECONDS, `[hook_watch]`) reads what the transcripts of every configured profile grew by since the last pass,
logs each timeout, keeps a history of the load average and queues one message per recipient: the affected agent
(without a wake) and `notify` (with one), each at most every `cooldown_minutes`. The messages carry tool names,
counts of hooks and calls, times and the load, never a tool's input or transcript text; names that come from a transcript are cut to
plain characters. The first pass is a baseline."""
import glob
import json
import os
import re
import subprocess
import time
from collections import Counter
from datetime import datetime

from . import compact, herdr, idlewatch, pools as pools_mod
from .compact import iso, log, root

SENDER = "herdr-kit hook watch"
SWEEP_SECONDS = 60
MAX_AGE = 86400                          # an older record is history, not news
READ_BYTES = 32 * 1024 * 1024            # the most one pass reads of a file's growth
LOAD_HISTORY_BYTES = 2 * 1024 * 1024     # then the history moves to .1
QUEUE_MAX = 200                          # events kept for one recipient; more are only counted
LINES_MAX = 15                           # agent lines in the alarm
TOP = 5
KINDS_MAX = 5                            # hook and tool kinds named in one line
LINE_MAX = 200                           # a message line; with LINES_MAX it keeps a message inside a mailbox entry
PENDING_SECONDS = 600                    # an event waits this long for Herdr to list the agents of its session


def state_path():
    return root() / "hook-watch.json"


def history_path():
    return root() / "load-history.ndjson"


def private(path, flags):
    """A file object that only the owner can read."""
    return os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | flags, 0o600), "w", encoding="utf-8")


def save(st):
    tmp = state_path().with_name(f".{state_path().name}.{os.getpid()}.tmp")
    with private(tmp, os.O_TRUNC) as fh:
        fh.write(json.dumps(st))
    os.replace(tmp, state_path())


def clean(text, limit):
    """`text` from a transcript as a plain name: no line end, no bracket, at most `limit` characters."""
    return re.sub(r"[^\w.:-]+", "_", text)[:limit]


def load_state():
    try:
        st = json.loads(state_path().read_text())
        if isinstance(st["since"], (int, float)) and isinstance(st["offsets"], dict):
            return st
    except (OSError, ValueError, KeyError, TypeError):
        pass
    return None


def top_processes():
    """The busiest processes by CPU, names only (no arguments)."""
    try:
        r = subprocess.run(["ps", "-Ao", "pcpu=,comm="], capture_output=True, text=True, timeout=5, check=False,
                           env={**os.environ, "LC_ALL": "C"})
        rows = []
        for line in r.stdout.splitlines():
            cpu, _, comm = line.strip().partition(" ")
            rows.append((float(cpu), os.path.basename(comm.strip())))
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    return [f"{name} {cpu:.0f}%" for cpu, name in sorted(rows, reverse=True)[:TOP]]


def running(cfg):
    """({(session, Claude session id): agent}, {agent: session}, {session Herdr could not list}) of the running
    managed sessions."""
    up = herdr.sessions()
    by_sid, by_name, unknown = {}, {}, set()
    for s in cfg.sessions:
        if not up.get(s.name, {}).get("running"):
            continue
        agents = herdr.result(s.name, "agent", "list", check=False).get("agents")
        if agents is None:
            unknown.add(s.name)
            continue
        for ag in agents:
            name = ag.get("name")
            if not name:
                continue
            by_name.setdefault(name, s.name)
            sid = (ag.get("agent_session") or {}).get("value")
            if sid:
                by_sid[(s.name, sid)] = name
    return by_sid, by_name, unknown


def transcripts(cfg):
    """{path: [sessions of its profile]} of every transcript, subagents included; a shared profile counts once."""
    dirs = {}
    for s in cfg.sessions:
        dirs.setdefault(os.path.realpath(compact.claude_dir(s) / "projects"), []).append(s.name)
    out = {}
    for d, sessions in dirs.items():
        base = glob.escape(d)
        for pattern in (f"{base}/*/*.jsonl", f"{base}/*/*/subagents/**/*.jsonl"):
            for path in glob.glob(pattern, recursive=True):
                out[path] = sessions
    return out


def grown(path, offset, size):
    """(complete lines past `offset`, the new offset)."""
    if offset > size:                     # rewritten shorter: from the start
        offset = 0
    start = max(offset, size - READ_BYTES)
    with open(path, "rb") as fh:
        fh.seek(start)
        data = fh.read(size - start)
    end = data.rfind(b"\n")
    if end < 0:
        return [], offset
    return data[:end].split(b"\n"), start + end + 1


def timeout_of(line):
    """The record of a hook cancelled on its timeout, or None."""
    if b'"hook_cancelled"' not in line:
        return None
    try:
        rec = json.loads(line)
        att = rec["attachment"]
        if att.get("type") != "hook_cancelled" or att.get("timedOut") is not True:
            return None
        at = datetime.fromisoformat(rec["timestamp"].replace("Z", "+00:00")).timestamp()
        event, name = clean(str(att.get("hookEvent") or ""), 40), str(att.get("hookName") or "")
        return {"at": at, "sid": str(rec.get("sessionId") or ""), "cwd": str(rec.get("cwd") or ""),
                "uuid": str(rec.get("uuid") or f"{att.get('toolUseID')}:{name}:{at}"), "event": event,
                "tool": clean(name.partition(":")[2], 64), "call": clean(str(att.get("toolUseID") or ""), 64),
                "timeout_s": int(att.get("timeoutMs") or 0) // 1000}
    except Exception:          # noqa: BLE001 - whatever a line holds, it must not stop the lines after it
        return None


def collect(cfg, st, now):
    """The new timeouts since the last pass, oldest first; moves the offsets of `st` on."""
    found, offsets, seen = [], st["offsets"], st["seen"]
    since = max(st["since"], now - MAX_AGE)
    for path, sessions in transcripts(cfg).items():
        try:
            info = os.stat(path)
            if offsets.get(path) == info.st_size or (path not in offsets and info.st_mtime < since - 5):
                continue
            lines, offsets[path] = grown(path, offsets.get(path, 0), info.st_size)
        except OSError:
            continue
        for line in lines:
            event = timeout_of(line)
            if event and event["at"] >= since and event["uuid"] not in seen:
                seen[event["uuid"]] = event["at"]
                found.append({**event, "sessions": sessions})
    return sorted(found, key=lambda e: e["at"])


def baseline(cfg, now):
    offsets = {}
    for path in transcripts(cfg):
        try:
            info = os.stat(path)
        except OSError:
            continue
        if info.st_mtime >= now - MAX_AGE:
            offsets[path] = info.st_size
    return {"since": now, "offsets": offsets, "seen": {}, "queues": {}}


def prune(st, now):
    def recent(path):
        try:
            return os.stat(path).st_mtime >= now - 2 * MAX_AGE
        except OSError:
            return False
    st["offsets"] = {p: o for p, o in st["offsets"].items() if recent(p)}
    st["seen"] = {u: at for u, at in st["seen"].items() if at >= now - MAX_AGE}


def keep_load(now, loads):
    path = history_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        if path.stat().st_size > LOAD_HISTORY_BYTES:
            os.replace(path, path.with_name(path.name + ".1"))
    except FileNotFoundError:
        pass
    with private(path, os.O_APPEND) as fh:
        fh.write(json.dumps({"at": iso(now), "load": loads}) + "\n")


def attribute(event, by_sid):
    """The event with its `session`, `agent` (None without a pane) and `label`."""
    sessions = event.pop("sessions")
    for session in sessions:
        agent = by_sid.get((session, event["sid"]))
        if agent:
            return {**event, "session": session, "agent": agent, "label": f"{session}/{agent}"}
    return {**event, "session": sessions[0], "agent": None,
            "label": f"{clean(os.path.basename(event['cwd']), 40) or '?'} (no pane)"}


def attributed(raw, by_sid, unknown, now):
    """(events with their agent, events that wait because Herdr could not list their session)."""
    done, waiting = [], []
    for e in raw:
        found = any((s, e["sid"]) in by_sid for s in e["sessions"])
        if not found and unknown.intersection(e["sessions"]) and now - e["at"] < PENDING_SECONDS:
            waiting.append(e)
        else:
            done.append(attribute(e, by_sid))
    return done, waiting


def put(st, key, event):
    q = st["queues"].setdefault(key, {"events": [], "sent": None, "dropped": 0, "alarmed": False, "blocked": False})
    if len(q["events"]) < QUEUE_MAX:
        q["events"].append(event)
    else:
        q["dropped"] += 1


def queue(cfg, st, events, by_name):
    notify = cfg.hook_watch["notify"]
    for e in events:
        if e["event"] not in cfg.hook_watch["events"]:
            continue
        if e["agent"] and not (e["agent"] == notify and e["session"] == by_name.get(notify)):
            put(st, e["label"], e)          # `notify` itself only gets the alarm
        put(st, "notify", e)


def unwalled(cfg, events, hq, to, now):
    """The events `notify` in session `hq` may hear about; a pool wall keeps the others out."""
    ok = []
    for e in events:
        why = pools_mod.crossing(cfg, e["session"], hq, "hook watch notify")
        if why:
            log({"at": iso(now), "session": e["session"], "agent": e["agent"], "action": "hook_alarm_wall", "to": to,
                 "reason": why})
        else:
            ok.append(e)
    return ok


def clock(at):
    return datetime.fromtimestamp(at).strftime("%H:%M")


def span(events):
    first, last = clock(events[0]["at"]), clock(events[-1]["at"])
    return first if first == last else f"{first}–{last}"


def kinds(events):
    """"event tool ×hooks on N calls": several hooks can be cancelled on one call."""
    count, calls = Counter(), {}
    for e in events:
        name = " ".join(x for x in (e["event"], e["tool"]) if x)
        count[name] += 1
        if e["tool"]:                     # a hook without a tool belongs to no call
            calls.setdefault(name, set()).add(e.get("call") or e.get("uuid"))

    def on(name):
        n = len(calls.get(name, ()))
        return f" on {n} call{'' if n == 1 else 's'}" if n else ""
    text = ", ".join(f"{name} ×{n}{on(name)}" for name, n in sorted(count.most_common(KINDS_MAX)))
    return text + (f", and {len(count) - KINDS_MAX} more kinds" if len(count) > KINDS_MAX else "")


def total(q):
    return len(q["events"]) + q["dropped"]


def agent_text(q):
    events = q["events"]
    return (f"[hook watch] {total(q)} of your hooks timed out ({span(events)}, load {events[-1]['load'][0]:.1f}): "
            f"{kinds(events)[:4 * LINE_MAX]}.\nA timed-out PreToolUse hook does not block, so those calls may have run without that "
            "check: look at what they changed.")


def alarm_text(q):
    events = q["events"]
    who = {}
    for e in events:
        who.setdefault(e["label"], []).append(e)
    load = " / ".join(f"{x:.1f}" for x in events[-1]["load"])
    lines = [f"[wake:ALARM] hook watch: {total(q)} timed-out hook(s) {span(events)}, load {load}; "
             "the calls may not have been checked."]
    lines += [f"{label}: {kinds(mine)}"[:LINE_MAX] for label, mine in list(who.items())[:LINES_MAX]]
    if len(who) > LINES_MAX:
        lines.append(f"and {len(who) - LINES_MAX} more")
    lines.append("Log: hk compact log (hook_timeout, hook_load).")
    return "\n".join(lines)


def blocked(q, to, why, now):
    """One log line per batch that cannot go out; the events stay queued."""
    if not q["blocked"]:
        q["blocked"] = True
        log({"at": iso(now), "action": "hook_alarm_blocked", "to": to, "reason": why[:300]})


def deliver(cfg, st, by_name, now, send, alarm):
    notify = cfg.hook_watch["notify"]
    wait = cfg.hook_watch["cooldown_minutes"] * 60
    for key, q in list(st["queues"].items()):
        if not q["events"]:
            if q["sent"] is None or now - q["sent"] >= wait:
                del st["queues"][key]
            continue
        if q["sent"] is not None and now - q["sent"] < wait:
            continue
        boss = key == "notify"
        if boss and not q["alarmed"]:
            q["alarmed"] = True
            try:
                alarm(q["events"][-1]["session"], f"{total(q)} hook(s) timed out; calls may have run unchecked")
            except Exception:      # noqa: BLE001, S110 - the log entry and the message still say it
                pass
        to = key
        if boss and notify:
            session = by_name.get(notify)
            if not session:
                blocked(q, notify, f"{notify} is not running", now)
                continue
            to = f"{session}/{notify}"
            q["events"] = unwalled(cfg, q["events"], session, to, now)
            if not q["events"]:
                q.update(dropped=0, alarmed=False)
                continue
        if not boss or notify:
            try:
                send(to, alarm_text(q) if boss else agent_text(q), boss)
            except Exception as e:      # noqa: BLE001 - kept in the queue, the next pass tries again
                blocked(q, to, str(e) or e.__class__.__name__, now)
                continue
        if boss:
            log({"at": iso(now), "action": "hook_alarm", "to": to if notify else "", "events": total(q)})
        q.update(events=[], dropped=0, sent=now, alarmed=False, blocked=False)


def tick(cfg, now=None, *, muted=False, agents=None, send=None, alarm=compact.alarm, load=os.getloadavg,
         top=top_processes):
    """One pass, at most every SWEEP_SECONDS. Returns the new timeouts. `muted` (compact halted): read and log,
    send nothing and keep the queue."""
    if not cfg.hook_watch["enabled"]:
        return []
    now = time.time() if now is None else now
    st = load_state()
    if st and 0 <= now - st.get("last", 0) < SWEEP_SECONDS:
        return []
    loads = [round(x, 2) for x in load()]
    keep_load(now, loads)
    if st is None:
        save({**baseline(cfg, now), "last": now})
        return []
    st.setdefault("seen", {})
    st.setdefault("queues", {})
    raw = st.pop("pending", []) + collect(cfg, st, now)
    by_sid, by_name, unknown = {}, {}, set()
    if raw or any(q["events"] for q in st["queues"].values()):
        by_sid, by_name, unknown = (agents or (lambda: running(cfg)))()   # raises: nothing saved, the next pass rereads
    events, st["pending"] = attributed(raw, by_sid, unknown, now)
    events = [{**e, "load": loads} for e in events]
    for e in events:
        log({"at": iso(now), "event_at": iso(e["at"]), "session": e["session"], "agent": e["agent"],
             "action": "hook_timeout", "hook_event": e["event"], "tool": e["tool"], "call": e["call"],
             "timeout_s": e["timeout_s"],
             "load": loads[0]})
    if events:
        log({"at": iso(now), "action": "hook_load", "load": loads, "top": top()})
    queue(cfg, st, events, by_name)
    if not muted:
        deliver(cfg, st, by_name, now, send or idlewatch.mail, alarm)
    prune(st, now)
    st["last"] = now
    save(st)
    return events
