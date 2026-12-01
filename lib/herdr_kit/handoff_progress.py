# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The active handoff marker `handoff/active-<to>.json`: the run's plan with each agent's progress, rewritten after
every step. While it exists nothing but the handoff starts the plan's agents in <to> (reconcile, `hk open`,
`hk start`); when the run dies, `hk handoff resume <to>` finishes from it; `hk open <from>` follows it to <to>."""
import contextlib
import fcntl
import json
import os
import re
import time
from pathlib import Path

from . import config as config_mod

STATES = ("planned", "starting", "started", "prompted", "asleep", "woken", "resumed", "failed")
FOLLOW_SECONDS = 600            # how long after a move `hk open <from>` still follows it to <to>
BOOT_SLACK = 600                # a marker this much older than the read boot: the boot read moves with clock steps


def directory(pool=config_mod.DEFAULT_POOL):
    """The handoff folder of `pool`: today's `handoff` for `default`, `pools/<pool>/handoff` for any other. A handoff
    is within one pool (the wall refuses the rest), so everything of it lives in the pool of its sessions."""
    return config_mod.pool_state(pool, "handoff")


def folder(sname):
    """The handoff folder of the pool session `sname` is in."""
    return directory(config_mod.session_pool(sname))


def active_path(sname):
    return folder(sname) / f"active-{sname}.json"


def last_path(sname):
    """Where the last finished handoff out of `sname` went."""
    return folder(sname) / f"last-from-{sname}.json"


def is_migrate(m):
    """True for the marker of an `hk migrate` run (`kind: migrate`); a marker without `kind` is a handoff's. A migration
    moves some agents of <from> and <from> goes on, so it is no move out of <from> to follow and leaves no
    `last-from` file."""
    return m.get("kind") == "migrate"


def write(path, data):
    """Whole file by a rename from a 0600 temp file: readers never see half of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as fh:
        fh.write(json.dumps(data, indent=1))
    os.replace(tmp, path)


@contextlib.contextmanager
def locked(sname):
    path = folder(sname) / f"active-{sname}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)      # the run's start threads and `hk handoff resume` mark the same file
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def begin(p):
    """The marker for <to>, every agent `planned`, before <from> is stopped."""
    with locked(p["to"]):
        write(active_path(p["to"]), {**p, "pid": os.getpid(), "began": time.time(), "progress": {
            a["agent"]: {"state": "planned", "why": "", "at": time.time()} for a in p["move"]}})


def mark(p, agent, state, why=""):
    """An agent's progress; the marker is re-read under the lock, so concurrent marks never lose each other."""
    if state not in STATES:
        raise ValueError(f"unknown handoff progress {state!r}")
    with locked(p["to"]):
        m = load(p["to"])
        if m is None:
            return
        m["progress"][agent] = {"state": state, "why": why, "at": time.time()}
        write(active_path(p["to"]), m)


def note(sname, **fields):
    """Fields the run learned (wound, moved) added to the marker, for `hk handoff resume` after a crash."""
    with locked(sname):
        m = load(sname)
        if m is not None:
            write(active_path(sname), {**m, **fields})


def load(sname):
    """The active marker of <to> `sname`, or None (none, or not readable)."""
    try:
        return json.loads(active_path(sname).read_text())
    except (OSError, ValueError):
        return None


def boot_time():
    """When this computer started (epoch), or None when it cannot be read: now less the clock that counts from the
    boot, sleep included (CLOCK_BOOTTIME on Linux; CLOCK_MONOTONIC on macOS counts sleep too)."""
    clock = getattr(time, "CLOCK_BOOTTIME", None) or getattr(time, "CLOCK_MONOTONIC", None)
    try:
        return time.time() - time.clock_gettime(clock) if clock is not None else None
    except OSError:
        return None


def stale(m):
    """True when the run that wrote the marker is gone: its pid no longer exists, or the marker is older than the
    boot (the pid may name another process now)."""
    boot = boot_time()
    if boot and m.get("began", boot) < boot - BOOT_SLACK:
        return True
    try:
        os.kill(int(m.get("pid") or 0), 0)
    except ProcessLookupError:
        return True
    except (PermissionError, ValueError, OverflowError):
        return False
    return not m.get("pid")


def take(sname):
    """The marker of `sname` claimed by this process when its run is gone (or is this process), in one step under
    the lock: of two `hk handoff resume` only one goes on. False when it has no marker or its run lives."""
    with locked(sname):
        m = load(sname)
        if m is None or not stale(m) and m.get("pid") != os.getpid():
            return False
        write(active_path(sname), {**m, "pid": os.getpid()})
        return True


def keep(p):
    """The run ends with the marker kept for `hk handoff resume`: its pid goes, so no process that reuses it makes the
    ended run look alive."""
    with locked(p["to"]):
        m = load(p["to"])
        if m is not None:
            m.pop("pid", None)
            write(active_path(p["to"]), {**m, "ended": time.time()})
        if not is_migrate(p):
            write(last_path(p["from"]), {"to": p["to"], "at": time.time(), "outcome": "failed"})


ABANDONED_STAMP = "%Y%m%dT%H%M%S"


def abandoned_name(sname, stamp):
    """The file name a stopped marker of `sname` gets: `abandoned-<sname>-<YYYYmmddTHHMMSS>.json`."""
    return f"abandoned-{sname}-{stamp}.json"


def abandoned_glob(sname):
    """The matcher (a compiled regex, `.match(file name)`) of `abandoned_name(sname, <stamp>)` and nothing else: a
    session `a` does not match the marker `abandoned-a-b-<stamp>.json` of session `a-b`."""
    return re.compile(rf"^abandoned-{re.escape(sname)}-\d{{8}}T\d{{6}}\.json$")


def abandon(sname):
    """The marker of `sname` moved aside to `abandoned-<to>-<time>.json` when its run is gone: where it went, or None
    (no marker, or its run lives). The agents it did not start stay unstarted, and `hk open <to>` starts them again."""
    with locked(sname):
        m = load(sname)
        if m is None or not stale(m):
            return None
        dest = folder(sname) / abandoned_name(sname, time.strftime(ABANDONED_STAMP))
        os.replace(active_path(sname), dest)
        if m.get("from") and not is_migrate(m):
            write(last_path(m["from"]), {"to": sname, "at": time.time(), "outcome": "abandoned"})
        return dest


def moving_out(sname):
    """<to> of a move out of `sname` whose marker is there, or None. A run that died before the conversations were
    copied does not count: <from> is the way back from it."""
    here = folder(sname)           # a move out of `sname` is within its pool: its marker is in this pool's folder
    for path in here.glob("active-*.json") if here.exists() else ():
        with contextlib.suppress(OSError, ValueError):
            m = json.loads(Path(path).read_text())
            if is_migrate(m):
                continue
            if m.get("from") == sname and ("moved" in m or not stale(m)):
                return m["to"]
    return None


def migrations_touching(names):
    """The summaries of the active migrate markers that name one of `names` as <from> or <to> (a handoff may not start
    into or out of a session a migration is working on); a marker that cannot be read is skipped here."""
    out = []
    for here in {folder(n) for n in names}:
        for path in sorted(here.glob("active-*.json")) if here.exists() else ():
            with contextlib.suppress(OSError, ValueError, KeyError, TypeError, AttributeError):
                m = json.loads(Path(path).read_text())
                if is_migrate(m) and {m["from"], m["to"]} & set(names):
                    out.append(summary(m))
    return out


def plan_agents(m):
    return {a["agent"] for a in m.get("move", [])}


def summary(m):
    started = sum(1 for v in m.get("progress", {}).values() if v["state"] not in ("planned", "failed"))
    return f"{'migrate' if is_migrate(m) else 'handoff'} {m['from']} → {m['to']} in progress, {started}/{len(m.get('move', []))} started"


def finish(p, outcome):
    """The move is over: the marker goes, and where <from>'s agents went is kept for `hk open <from>`."""
    with locked(p["to"]):
        if not is_migrate(p):
            write(last_path(p["from"]), {"to": p["to"], "at": time.time(), "outcome": outcome})
        active_path(p["to"]).unlink(missing_ok=True)


def followed_to(sname, now, since=0):
    """<to> of a move out of `sname` that runs now or ended less than FOLLOW_SECONDS ago (and not before `since`),
    else None."""
    here = folder(sname)
    for path in here.glob("active-*.json") if here.exists() else ():
        with contextlib.suppress(OSError, ValueError):
            m = json.loads(Path(path).read_text())
            if is_migrate(m):
                continue
            if m.get("from") == sname and not (stale(m) and m.get("began", 0) < since):
                return m["to"]          # a dead run older than the attach does not redirect it
    try:
        last = json.loads(last_path(sname).read_text())
    except (OSError, ValueError):
        return None
    at = last.get("at", 0)
    return last["to"] if now - at < FOLLOW_SECONDS and at >= since else None
