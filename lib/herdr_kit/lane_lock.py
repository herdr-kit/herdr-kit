# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The exclusive heavy-lane lock: `hk lanes run|abort|status`.

One machine, one heavy lane. A process that wants it queues behind the holder, runs its command in a process group
of its own, and releases the lane when the command ends. The lock is a directory made with `mkdir` (atomic on every
POSIX filesystem), `heavy-lane.lock/owner.json` names the holder, and the waiting wrappers poll. There is no daemon
and no preemption: a running holder is never signalled by a waiter. The only paths that signal another holder are
`abort` (its own label only) and the reap of a holder whose working directory is gone, both written to the audit log
before the first signal. The lane governor (`lanes.py`) reads the same `owner.json` and puts every other heavy
process of the user into Darwin background while the lock is held.

Waiters take the lane in the order they arrived (`lane_queue.py`): each writes a ticket and tries the lock only at
the front. The lock stays the only thing that grants, so a waiter that writes no ticket still works on the same lock.

The layout and the `owner.json` fields are a wire format shared with other implementations of the same lock, so two
of them can work on one lock directory.
"""
import json
import os
import re
import secrets
import shutil
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import datetime, timezone

from .procargs import brief

LOCK_NAME = "heavy-lane.lock"
LIGHT_DIR = "heavy-lane.light"
LIGHT_HELD_ENV = "HK_LANE_LIGHT_HELD"
RECLAIM_NAME = "heavy-lane.reclaim"
RECLAIM_WAIT_S = 3.0
OWNER_FILE = "owner.json"
AUDIT_FILE = "lane-audit.log"
HELD_ENV = "HK_LANE_HELD"
OWNER_ENV = "HK_LANE_OWNER"
MISE_ENV = "MISE_TASK_PGID_MANAGED"      # makes a nested `mise run` stay in the group `abort` kills
POLL_S = 2.0
REPORT_S = 120.0
START_SLACK = 10          # seconds: a process start read from `ps` etime (whole seconds)
OWNERLESS_GRACE_S = 30.0  # a lock directory without owner.json this young is a holder between mkdir and its write
KILL_GRACE_S = 10.0       # a forwarded signal gets this long before the group is killed
SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)


@dataclass(frozen=True)
class Lane:
    """One lock directory and what belongs to it: `lock` is the directory made with `mkdir`, `mutex` its reclaim
    mutex, `root` the lock_dir (where the audit log lives). `kind` is "heavy" (the exclusive lock) or "light" (one
    slot of the light lane, `slot` its number)."""
    lock: str
    mutex: str
    root: str
    kind: str = "heavy"
    slot: "int | None" = None


def heavy_lane(lock_dir):
    return Lane(os.path.join(lock_dir, LOCK_NAME), os.path.join(lock_dir, RECLAIM_NAME), lock_dir)


def light_lane(lock_dir, slot):
    base = os.path.join(lock_dir, LIGHT_DIR)
    return Lane(os.path.join(base, f"slot-{slot}"), os.path.join(base, f"slot-{slot}.reclaim"), lock_dir, "light", slot)


def _lane(lane_or_dir):
    """Every primitive takes a lock_dir (the exclusive lane, as in stage 1) or a Lane."""
    return lane_or_dir if isinstance(lane_or_dir, Lane) else heavy_lane(lane_or_dir)


def lock_path(lock_dir):
    return os.path.join(lock_dir, LOCK_NAME)


def audit_path(lock_dir):
    return os.path.join(_lane(lock_dir).root, AUDIT_FILE)


def iso_now(clock=time.time):
    return datetime.fromtimestamp(clock(), timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def read_owner(lock_dir):
    """The holder's owner.json as a dict; None when it is missing, half-written or not an object."""
    try:
        with open(os.path.join(_lane(lock_dir).lock, OWNER_FILE), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def write_json_atomic(target, data):
    """Atomic and private: a reader sees the old bytes or the new ones, never a prefix. The temporary file has a random
    name, is created exclusively (never through a link planted at that name) and is readable by its owner only."""
    tmp = f"{target}.{secrets.token_hex(8)}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, target)
    except BaseException:
        try:
            os.remove(tmp)
        except OSError:
            pass
        raise


def write_owner(lock_dir, owner):
    """Atomic: a reader sees the old bytes or the new ones, never a prefix."""
    lane = _lane(lock_dir)
    if lane.slot is not None:
        owner = {**owner, "slot": lane.slot}
    write_json_atomic(os.path.join(lane.lock, OWNER_FILE), owner)


PID_MAX = 2 ** 31 - 1      # pid_t is a signed 32-bit integer: a larger number in a file is not a pid


def _pid(value):
    """A usable pid: an int above 1 that fits pid_t (not a bool, not init or a process group)."""
    return value if isinstance(value, int) and not isinstance(value, bool) and 1 < value <= PID_MAX else None


def pid_alive(pid):
    if _pid(pid) is None:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except (OSError, OverflowError):
        return False
    return True


def _ps_etime(pid):
    """Seconds since the process started, from `ps`; None when that cannot be read."""
    from .lanes import _seconds
    try:
        out = subprocess.run(["ps", "-o", "etime=", "-p", str(pid)], capture_output=True, text=True, timeout=5).stdout
        return _seconds(out.strip())
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


def holder_alive(owner, *, ps_etime=_ps_etime, clock=time.time):
    """The holder's pid is a live process, and not a pid reused after the holder died (it did not start after the
    owner's `since`). A start that cannot be read counts as alive: nothing is reaped on a guess."""
    pid = _pid(owner.get("pid"))
    if pid is None or not pid_alive(pid):
        return False
    from .lanes import _parse_since
    since = _parse_since(owner.get("since")) if owner.get("since") else None
    if since is None:
        return True
    etime = ps_etime(pid)
    return etime is None or clock() - etime <= since + START_SLACK


def owner_label(pid, env, owner_env=()):
    """HK_LANE_OWNER, else the first set name of `owner_env`, else `unknown-<pid>`. `abort` matches on it."""
    for name in (OWNER_ENV, *owner_env):
        if env.get(name):
            return env[name]
    return f"unknown-{pid}"


def cwd_missing(path):
    """True only when the path is gone (ENOENT): any other failure (EACCES, an unmounted volume) is not proof."""
    try:
        os.stat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False
    return False


def caller_identity():
    """Who runs this process: pid, ppid and its command, cwd, argv. Never raises, never reads the environment."""
    try:
        cwd = os.getcwd()
    except OSError:
        cwd = "?"
    ppid, cmd = os.getppid(), ""
    try:
        with open(f"/proc/{ppid}/cmdline", "rb") as f:
            cmd = f.read().replace(b"\0", b" ").decode("utf-8", "replace").strip()
    except OSError:
        pass
    if not cmd:
        try:
            cmd = subprocess.run(["ps", "-o", "args=", "-p", str(ppid)], capture_output=True, text=True,
                                 timeout=5).stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
    return {"pid": os.getpid(), "ppid": ppid, "ppid_cmd": cmd or "?", "cwd": cwd, "argv": list(sys.argv)}


def _say(err, text):
    print(f"lane: {text}", file=err, flush=True)


def _q(value):
    """A value of a one-line key=value record: whitespace collapsed, JSON-quoted."""
    text = " ".join(map(str, value)) if isinstance(value, (list, tuple)) else "" if value is None else str(value)
    return json.dumps(" ".join(text.split()))


def open_private_append(path):
    """A log opened for appending that only its owner reads; a wider mode left by an earlier release is narrowed."""
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        if os.fstat(fd).st_mode & 0o077:
            os.fchmod(fd, 0o600)
    except OSError:
        pass
    return os.fdopen(fd, "a", encoding="utf-8")


def append_audit(lock_dir, line):
    """One line to the audit log; False (never raises) when it cannot be written."""
    try:
        os.makedirs(_lane(lock_dir).root, exist_ok=True)
        with open_private_append(audit_path(lock_dir)) as f:
            f.write(line + "\n")
    except OSError:
        return False
    return True


def _shown(owner):
    """The command of a lane holder as it may be printed; "" when the owner file names none."""
    return brief(owner["argv"]) if owner.get("argv") else ""


def format_kill_record(*, at, event, signal_name, reason, caller, target, lane="heavy"):
    parts = [f"{at} event={event} signal={signal_name}"]
    if reason:
        parts.append(f"reason={reason}")
    parts.append(f"lane={lane}")
    if caller:
        parts += [f"caller_pid={caller['pid']} caller_ppid={caller['ppid']} caller_ppid_cmd={_q(brief(caller['ppid_cmd']))}",
                  f"caller_cwd={_q(caller['cwd'])} caller_argv={_q(brief(caller['argv']))}"]
    if target:
        pid = target.get("pid")
        parts += [f"target_owner={_q(target.get('owner') or f'unknown-{pid}')} target_pid={pid if pid else '?'}",
                  f"target_child_pid={target.get('childPid') or '?'} target_pgid={target.get('pgid') or '?'}",
                  f"target_cwd={_q(target.get('cwd'))} target_cmd={_q(_shown(target))}"]
    return " ".join(parts)


def audit_kill(lock_dir, *, event, signal_name, reason, target, caller=caller_identity, with_caller=True,
               clock=time.time, err=None):
    """Append one ABORTED / REAPED / SIGNALED line BEFORE any signal is sent. Never raises and never blocks the kill:
    a line that cannot be written is printed on stderr."""
    err = err or sys.stderr
    try:
        line = format_kill_record(at=iso_now(clock), event=event, signal_name=signal_name, reason=reason,
                                  caller=caller() if with_caller else None, target=target,
                                  lane=_lane(lock_dir).kind)
    except Exception as e:    # noqa: BLE001 - the audit must never be the reason a kill does not happen
        _say(err, f"{event} audit line could not be built ({e}) — proceeding")
        return False
    if append_audit(lock_dir, line):
        return True
    _say(err, f"{event} audit line NOT written to {audit_path(lock_dir)} — proceeding anyway: {line}")
    return False


def kill_group_or_pid(pid, pgid, sig, kill=os.kill, err=None):
    """Signal the process group first (`-pgid` reaches the command and every child that stayed in its group), the
    single pid when no group was recorded or the group signal failed. Best effort; returns "group" or "pid"."""
    err = err or sys.stderr
    if _pid(pgid):
        try:
            kill(-pgid, sig)
            _say(err, f"signalled process group -{pgid} with {signal.Signals(sig).name}")
            return "group"
        except OSError as e:
            _say(err, f"process-group kill of -{pgid} failed ({e.strerror or e}) — falling back to pid {pid}")
    if _pid(pid):
        try:
            kill(pid, sig)
        except OSError:
            pass      # already gone, or not ours to signal
    return "pid"


def _take_reclaim_mutex(path, clock):
    """The reclaim mutex is a directory; one older than the grace is a crashed reclaimer's and is removed.

    Removing a stale mutex is a stat followed by an rmdir, so it can remove a mutex that another process has just
    re-made. That is harmless: the grace (30 s) is far longer than the time anyone keeps the mutex (a few
    milliseconds), so only a mutex whose owner crashed is ever old enough to be judged stale."""
    for _ in range(2):
        try:
            os.mkdir(path)
            return True
        except FileExistsError:
            try:
                if clock() - os.stat(path).st_mtime <= OWNERLESS_GRACE_S:
                    return False
                os.rmdir(path)
            except OSError:
                return False
    return False


def _verdict(lock_dir, *, cwd_missing, holder_alive, clock):
    """None while the lock must be waited for; else (reason, owner) for a lock that may be reclaimed."""
    existing = read_owner(lock_dir)
    if existing is None:
        try:
            age = clock() - os.stat(_lane(lock_dir).lock).st_mtime
        except FileNotFoundError:
            return "gone", None
        except OSError:
            return None
        return ("ownerless", None) if age > OWNERLESS_GRACE_S else None
    if not holder_alive(existing):
        return "holder-pid-dead", existing
    cwd = existing.get("cwd")
    if isinstance(cwd, str) and cwd and cwd_missing(cwd):
        return "holder-cwd-vanished", existing
    return None


def try_acquire(lock_dir, *, pid, cwd, argv, owner, cwd_missing=cwd_missing, kill=os.kill, clock=time.time,
                caller=caller_identity, holder_alive=holder_alive, before_reclaim=lambda: None, err=None):
    """One attempt; True when this process now holds the lock. A stale lock is reclaimed: a holder whose pid is gone
    (or reused), or alive but whose working directory no longer exists (its agent was stopped and its worktree
    removed, the command kept running), is reaped; a lock directory without owner.json older than the grace is a
    crash between mkdir and the owner write. Reclaiming runs under its own mutex and judges the holder again under
    it, so a reclaimer that looked at the old holder never removes the fresh lock another waiter made since."""
    err = err or sys.stderr
    lock = _lane(lock_dir).lock
    os.makedirs(os.path.dirname(lock), exist_ok=True)
    try:
        os.mkdir(lock)
    except FileExistsError:
        if not _reclaim(lock_dir, cwd_missing=cwd_missing, kill=kill, clock=clock, caller=caller,
                        holder_alive=holder_alive, before_reclaim=before_reclaim, err=err):
            return False
    write_owner(lock_dir, {"pid": pid, "cwd": cwd, "argv": list(argv), "owner": owner, "childPid": None,
                           "pgid": None, "since": iso_now(clock)})
    return True


def reap_stale(lock_dir, *, cwd_missing=cwd_missing, kill=os.kill, clock=time.time, caller=caller_identity,
               holder_alive=holder_alive, err=None):
    """Reclaim a lock the reap rules would reclaim, without taking it: a waiter that may not have the lane yet still
    frees it from a holder that is gone or orphaned."""
    if os.path.isdir(_lane(lock_dir).lock):
        _reclaim(lock_dir, cwd_missing=cwd_missing, kill=kill, clock=clock, caller=caller, holder_alive=holder_alive,
                 before_reclaim=lambda: None, err=err or sys.stderr, remake=False)


def _reclaim(lock_dir, *, cwd_missing, kill, clock, caller, holder_alive, before_reclaim, err, remake=True):
    judge = dict(cwd_missing=cwd_missing, holder_alive=holder_alive, clock=clock)
    if _verdict(lock_dir, **judge) is None:
        return False
    before_reclaim()
    mutex = _lane(lock_dir).mutex
    if not _take_reclaim_mutex(mutex, clock):
        return False
    try:
        verdict = _verdict(lock_dir, **judge)
        if verdict is None:
            return False
        reason, existing = verdict
        if existing is not None:
            _reap(lock_dir, reason, existing, kill=kill, caller=caller, clock=clock, err=err)
        lock = _lane(lock_dir).lock
        shutil.rmtree(lock, ignore_errors=True)
        if not remake:
            return True
        try:
            os.mkdir(lock)
        except FileExistsError:
            return False
        return True
    finally:
        try:
            os.rmdir(mutex)
        except OSError:
            pass


def _reap(lock_dir, reason, existing, *, kill, caller, clock, err):
    label = existing.get("owner") or f"unknown-{existing.get('pid')}"
    if reason == "holder-cwd-vanished":
        _say(err, f"REAPED — holder {existing.get('pid')} owner '{label}' cwd vanished ({existing.get('cwd')})")
        audit_kill(lock_dir, event="REAPED", signal_name="SIGKILL", reason=reason, target=existing, caller=caller,
                   clock=clock, err=err)
        kill_group_or_pid(existing.get("childPid"), existing.get("pgid"), signal.SIGKILL, kill, err)
        kill_group_or_pid(existing.get("pid"), None, signal.SIGKILL, kill, err)
    else:
        _say(err, f"REAPED — holder {existing.get('pid')} owner '{label}' is gone")
        audit_kill(lock_dir, event="REAPED", signal_name="none", reason=reason, target=existing, caller=caller,
                   clock=clock, err=err)


def try_acquire_light(lock_dir, slots, *, pid, cwd, argv, owner, **kw):
    """One attempt over the light lane: the first of the slots `0..slots-1` that could be taken (its number), None when
    every slot has a live holder. Each slot is its own lock, reclaimed by the rules of `try_acquire`."""
    for slot in range(slots):
        if try_acquire(light_lane(lock_dir, slot), pid=pid, cwd=cwd, argv=argv, owner=owner, **kw):
            return slot
    return None


def light_owners(lock_dir, slots, *, alive=holder_alive):
    """Per slot its owner.json, None where the slot is free or its holder is gone (the next waiter reaps it)."""
    owners = []
    for slot in range(slots):
        owner = read_owner(light_lane(lock_dir, slot))
        owners.append(owner if owner and alive(owner) else None)
    return owners


def takeable(lock_dir, *, cwd_missing=cwd_missing, holder_alive=holder_alive, clock=time.time):
    """True when an attempt on this lock would get it now: it is free, or the reap rules would reclaim it."""
    lane = _lane(lock_dir)
    return not os.path.isdir(lane.lock) or _verdict(lane, cwd_missing=cwd_missing, holder_alive=holder_alive,
                                                    clock=clock) is not None


def takeable_slots(lock_dir, slots, *, cwd_missing=cwd_missing, holder_alive=holder_alive, clock=time.time):
    """How many light slots a waiter could take now: the free ones and those the reap rules would reclaim. Counted this
    way, the queue never waits for a slot that only a waiter's own attempt can free."""
    judge = dict(cwd_missing=cwd_missing, holder_alive=holder_alive, clock=clock)
    return sum(1 for n in range(slots) if takeable(light_lane(lock_dir, n), **judge))


MARKER_FILE = "heavy-lane.promote-waiting.json"


def marker_path(lock_dir):
    return os.path.join(lock_dir, MARKER_FILE)


def is_priority(label, prefixes):
    """The label starts with one of the (non-empty) priority prefixes."""
    return any(p and label.startswith(p) for p in prefixes)


def read_marker(lock_dir):
    """The priority marker `{pid, owner, at}`; None when it is missing, unreadable or names no usable pid."""
    try:
        with open(marker_path(lock_dir), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    pid = data.get("pid") if isinstance(data, dict) else None
    return data if _pid(pid) is not None else None


def register_marker(lock_dir, pid, owner, *, clock=time.time):
    """Announce a priority waiter: other waiters stand aside while it lives. Temporary file and rename, so a reader
    never sees a prefix; overwrites an earlier marker (as the other implementation of the lock does). False, never an
    exception, when it cannot be written: the waiter then queues like everyone else."""
    path = marker_path(lock_dir)
    try:
        os.makedirs(lock_dir, exist_ok=True)
        write_json_atomic(path, {"pid": pid, "owner": owner, "at": iso_now(clock)})
    except OSError:
        return False
    return True


def clear_marker(lock_dir, pid):
    """Remove the marker when it is `pid`'s or none is left; another waiter's marker stays (False)."""
    marker = read_marker(lock_dir)
    if marker and marker["pid"] != pid:
        return False
    try:
        os.remove(marker_path(lock_dir))
    except FileNotFoundError:
        pass
    except OSError:
        return False
    return True


def live_marker(lock_dir, *, alive=holder_alive):
    """The marker while its waiter is alive (a pid reused after `at` is not the waiter); a dead one is ignored and
    removed, best effort."""
    marker = read_marker(lock_dir)
    if marker is None:
        return None
    if alive({"pid": marker["pid"], "since": marker.get("at")}):
        return marker
    try:
        os.remove(marker_path(lock_dir))
    except OSError:
        pass
    return None


def decide_yield(label, marker, yielding_since, now, *, prefixes, max_min):
    """("go", "") to try the lock now, ("yield", text) to stand aside this poll, ("bound", text) when the waiter has
    stood aside for `max_min` minutes and proceeds. A priority waiter never stands aside; `max_min` 0 never yields.
    `marker` is None when there is none or it is the caller's own; `yielding_since` is None on the first look."""
    if marker is None or max_min <= 0 or is_priority(label, prefixes):
        return "go", ""
    who = f"'{marker.get('owner') or '?'}' (pid {marker['pid']})"
    waited = 0.0 if yielding_since is None else max(0.0, now - yielding_since)
    if waited >= max_min * 60:
        return "bound", (f"lane: YIELD BOUND REACHED after {waited / 60:.1f} min — proceeding although {who} is "
                         "still waiting")
    return "yield", (f"lane: YIELDING to {who} — waiting… (a priority waiter goes first; this lane stands aside for "
                     f"at most {max_min:g} min)")


def attach_child(lock_dir, pid, child_pid, pgid):
    """Record the command's pid and process group, so the governor and `abort` reach the whole tree. False when the
    lock no longer names `pid` (it was reaped): a stale owner file is never resurrected."""
    owner = read_owner(lock_dir)
    if not owner or owner.get("pid") != pid:
        return False
    write_owner(lock_dir, {**owner, "childPid": child_pid, "pgid": pgid})
    return True


def _remove_if_still(lock_dir, same, *, clock=time.time, wait_s=RECLAIM_WAIT_S):
    """Remove the lock directory under the reclaim mutex, and only while `same(owner)` holds for the owner read under
    it (no owner file counts as not the caller's). False when the mutex stayed busy or the lock is not the caller's
    any more: a dead holder's lock is then reaped by the next waiter, which is safe; a live one is never removed."""
    lane = _lane(lock_dir)
    if not os.path.isdir(lane.lock):
        return True
    mutex = lane.mutex
    deadline = time.monotonic() + wait_s
    while not _take_reclaim_mutex(mutex, clock):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.02)
    try:
        owner = read_owner(lock_dir)
        if not owner or not same(owner):
            return False
        shutil.rmtree(lane.lock, ignore_errors=True)
        return True
    finally:
        try:
            os.rmdir(mutex)
        except OSError:
            pass


def release(lock_dir, pid, *, wait_s=RECLAIM_WAIT_S):
    """Release the lock when it is still this process's; never someone else's, never one without an owner file."""
    return _remove_if_still(lock_dir, lambda owner: owner.get("pid") == pid, wait_s=wait_s)


def abort(lock_dir, caller_label, *, kill=os.kill, caller=caller_identity, clock=time.time, err=None,
          wait_s=RECLAIM_WAIT_S, alive=holder_alive):
    """Kill the holder's command (its process group) and wrapper and release the lane, only when the holder's label
    is the caller's. Returns (ok, message); a refusal signals nothing and leaves the lock. Never by process name."""
    owner = read_owner(lock_dir)
    if not owner:
        return True, f"lane: free ({lock_dir}) — nothing to abort"
    label = owner.get("owner") or f"unknown-{owner.get('pid')}"
    if label != caller_label:
        child = f", child pid {owner['childPid']}" if owner.get("childPid") else ""
        return False, (f"lane: ABORT REFUSED — lock is held by '{label}' (pid {owner.get('pid')}{child}, cwd "
                       f"{owner.get('cwd')}, since {owner.get('since')}), not '{caller_label}'. Only the owner of a "
                       f"lane may abort it: pass --as <label> or set {OWNER_ENV} to the label the holder used, or ask "
                       "its owner. Never kill the wrapper by process name.")
    live = alive(owner)
    audit_kill(lock_dir, event="ABORTED", signal_name="SIGKILL" if live else "none",
               reason="label-match" if live else "label-match-holder-gone", target=owner, caller=caller, clock=clock,
               err=err)
    if live:     # a pid that is gone, or was reused by another process, is never signalled
        if owner.get("childPid"):
            kill_group_or_pid(owner["childPid"], owner.get("pgid"), signal.SIGKILL, kill, err)
        kill_group_or_pid(owner.get("pid"), None, signal.SIGKILL, kill, err)
    child = f" (child {owner['childPid']}, process group {owner.get('pgid')})" if owner.get("childPid") else ""
    if not _remove_if_still(lock_dir, lambda now: now.get("pid") == owner.get("pid") and now.get("since") == owner.get("since"),
                            clock=clock, wait_s=wait_s):
        return True, (f"lane: ABORTED — killed pid {owner.get('pid')}{child} owned by '{label}'; the lock directory "
                      "was not removed (a reclaim is in progress or the lane changed hands) — the next waiter takes it")
    return True, f"lane: ABORTED — killed pid {owner.get('pid')}{child} owned by '{label}', lock released"


def abort_light(lock_dir, caller_label, slots, *, kill=os.kill, caller=caller_identity, clock=time.time, err=None,
                wait_s=RECLAIM_WAIT_S, alive=holder_alive):
    """`abort --lane light`: kill the command (process group) and wrapper of every light slot whose label is the
    caller's and release those slots. Returns (ok, message); a refusal (slots held, none the caller's) signals nothing."""
    held = [(n, o) for n, o in ((n, read_owner(light_lane(lock_dir, n))) for n in range(slots)) if o]
    if not held:
        return True, f"lane: free ({lock_dir}) — no light slot held, nothing to abort"
    def label_of(o):
        return o.get("owner") or f"unknown-{o.get('pid')}"

    mine = [(n, o) for n, o in held if label_of(o) == caller_label]
    if not mine:
        who = "; ".join(f"light slot {n}: '{label_of(o)}' (pid {o.get('pid')}, cwd {o.get('cwd')}, since "
                        f"{o.get('since')})" for n, o in held)
        return False, (f"lane: ABORT REFUSED — no light slot is held by '{caller_label}': {who}. Only the owner of a "
                       f"lane may abort it: pass --as <label> or set {OWNER_ENV} to the label the holder used, or ask "
                       "its owner. Never kill the wrapper by process name.")
    messages = []
    for n, owner in mine:
        lane = light_lane(lock_dir, n)
        live = alive(owner)
        audit_kill(lane, event="ABORTED", signal_name="SIGKILL" if live else "none",
                   reason="label-match" if live else "label-match-holder-gone", target=owner, caller=caller,
                   clock=clock, err=err)
        if live:     # a pid that is gone, or was reused by another process, is never signalled
            if owner.get("childPid"):
                kill_group_or_pid(owner["childPid"], owner.get("pgid"), signal.SIGKILL, kill, err)
            kill_group_or_pid(owner.get("pid"), None, signal.SIGKILL, kill, err)
        removed = _remove_if_still(lane, lambda now, o=owner: now.get("pid") == o.get("pid")
                                   and now.get("since") == o.get("since"), clock=clock, wait_s=wait_s)
        tail = "lock released" if removed else ("the slot directory was not removed (a reclaim is in progress or the "
                                                "slot changed hands) — the next waiter takes it")
        messages.append(f"lane: ABORTED — killed pid {owner.get('pid')} owned by '{caller_label}' (light slot {n}), "
                        f"{tail}")
    return True, "\n".join(messages)


def format_stall_record(*, at, owner, stall_ms, run_ms, rc, cmd, lane="heavy"):
    text = brief(cmd)
    return (f"{at} owner={owner} stall_ms={max(0, round(stall_ms))} run_ms={max(0, round(run_ms))} rc={rc} "
            f"cmd={text} lane={lane}")


def _holder_line(owner):
    if not owner:
        return "pid ? owner '?' since ? (?)"
    label = owner.get("owner") or f"unknown-{owner.get('pid')}"
    return f"pid {owner.get('pid')} owner '{label}' since {owner.get('since', '?')} ({_shown(owner) or '?'})"


def status_lines(lock_dir, slots=2, *, alive=holder_alive, cwd_missing=cwd_missing, priority_prefixes=("promote:",),
                 yield_max_min=45, extra=()):
    """The lock's part of `hk lanes status`: the exclusive lock, each held light slot, the live priority marker, the
    queues, the `extra` lines (the gates); the last line is `exclusive: HELD|free; light: n/N` (n live-held slots of N)."""
    owner = read_owner(lock_dir)
    if not owner:
        lines = [f"heavy lane: free ({lock_dir})"]
    else:
        label = owner.get("owner") or f"unknown-{owner.get('pid')}"
        live = "alive" if alive(owner) else "DEAD — will be reaped by the next waiter"
        cwd = owner.get("cwd")
        where = f"MISSING (was: {cwd})" if isinstance(cwd, str) and cwd and cwd_missing(cwd) else cwd
        child = f", child pid {owner['childPid']}" if owner.get("childPid") else ""
        group = f", pgid {owner['pgid']}" if owner.get("pgid") else ""
        lines = [f"heavy lane: held by '{label}' (pid {owner.get('pid')}, {live}{child}{group}, "
                 f"since {owner.get('since')})", f"  cwd: {where}", f"  cmd: {_shown(owner) or '?'}"]
    live_slots = 0
    for slot, held in enumerate(light_owners(lock_dir, slots, alive=alive)):
        if held:
            live_slots += 1
            lines.append(f"light slot {slot}: held by {_holder_line(held)}")
    marker = live_marker(lock_dir, alive=alive)
    if marker:
        lines.append(f"priority waiter: '{marker.get('owner') or '?'}' (pid {marker['pid']}, since "
                     f"{marker.get('at', '?')}) goes first; other waiters stand aside for it")
    from . import lane_queue
    lines += lane_queue.status_lines(lock_dir, priority_prefixes, yield_max_min)
    lines += extra
    lines.append(f"exclusive: {'HELD' if owner else 'free'}; light: {live_slots}/{slots}")
    return lines


class _Signalled(Exception):
    def __init__(self, signum):
        super().__init__(signum)
        self.signum = signum


def _raise_signalled(signum, frame):
    raise _Signalled(signum)


def _exit_status(returncode, err):
    if returncode < 0:
        _say(err, f"child killed by {signal.Signals(-returncode).name}")
        return 128 - returncode
    return returncode


def _spawn_env(env, label, pid, held_env, held_name=HELD_ENV):
    out = {**env, held_name: str(pid), MISE_ENV: "1", OWNER_ENV: label}
    out.update({name: str(pid) for name in held_env})
    return out


def _nested(lock_dir, env, held_env, light_slots=None):
    """An ancestor holds the lane (for the light lane: one of its slots): the command runs at once. A numeric value
    must name the live holder; an inherited value of a lane that has finished (or of another lock) does not skip the
    queue."""
    names = (HELD_ENV if light_slots is None else LIGHT_HELD_ENV, *held_env)
    values = [env[n] for n in names if env.get(n)]
    if not values:
        return False
    owners = [read_owner(lock_dir)] if light_slots is None else [read_owner(light_lane(lock_dir, n))
                                                                 for n in range(light_slots)]
    for value in values:
        if not value.isdigit():
            return True
        if any(o and o.get("pid") == int(value) for o in owners) and pid_alive(int(value)):
            return True
    return False


def _run_nested(argv, env, err):
    try:
        proc = subprocess.Popen(argv, env=env)
    except OSError as e:
        _say(err, f"failed to start '{argv[0]}': {e.strerror or e}")
        return 127
    old = {}

    def forward(signum, frame):
        try:
            proc.send_signal(signum)
        except OSError:
            pass
    try:
        for s in SIGNALS:
            old[s] = signal.signal(s, forward)
    except ValueError:
        old = {}      # not the main thread: no forwarding
    try:
        return _exit_status(proc.wait(), err)
    finally:
        for s, h in old.items():
            signal.signal(s, h)


def _queue_line(lock_dir, lane, light_slots):
    """Who the waiter queues behind, for the QUEUED / STILL QUEUED lines."""
    if lane != "light":
        return f"held by {_holder_line(read_owner(lock_dir))}"
    held = [o for o in light_owners(lock_dir, light_slots) if o]
    return f"all {light_slots} light slot(s) held by " + "; ".join(_holder_line(o) for o in held)


def run(argv, *, lock_dir, label, timeout_min=120.0, held_env=(), env=None, err=None, poll_s=POLL_S, report_s=REPORT_S,
        sleep=time.sleep, clock=time.time, kill_grace_s=KILL_GRACE_S, lane="heavy", light_slots=2, light_held_env=(),
        priority_prefixes=("promote:",), yield_max_min=45, release_wait_s=RECLAIM_WAIT_S, stale_s=None,
        quiet_s=None, heavy_patterns=(), idle_s=None, gates=None, min_free_mb=0, recheck_s=10.0):
    """Run `argv` while holding the heavy lane (`lane="light"`: one of `light_slots` light slots); returns the exit
    status of `hk lanes run`: the command's, 2 when the lane did not run (timeout, unusable lock_dir), 127 when the
    command did not start, 130 on a signal. A heavy waiter whose label starts with a priority prefix registers a
    marker while it waits and goes first; the others stand aside for at most `yield_max_min` minutes. A waiter tries
    the lock only when its ticket is at the front of its lane's queue (`lane_queue.py`): first for the exclusive
    lane, within the number of slots it could take for the light one. A ticket its owner has not touched for
    `stale_s` seconds is skipped; at its deadline, with the lane free, a waiter also passes the ones that stay
    untouched for `quiet_s` seconds. A lane that stays free for `idle_s` seconds is tried out of turn: waiters that
    read different priority settings can each see the other ahead, and `mkdir` still lets only one in. A light run
    of the heavy holder does not wait in the light queue. A light run whose command line matches one of
    `heavy_patterns` takes the exclusive lane. `gates` (`lane_gates.Gates`) may refuse an exclusive run before it
    queues (the gate's exit status), or hold it at the front of the queue, measuring every `recheck_s` seconds; while
    it waits there for memory, light waiters take no new slot. `min_free_mb` is the run's own declared need."""
    env = dict(os.environ if env is None else env)
    err = err or sys.stderr
    light = lane == "light"
    if light and any(re.search(p, " ".join(argv)) for p in heavy_patterns):
        # nesting first: inside the heavy holder, the heavy lane would be a wait for its own ancestor
        if _nested(lock_dir, env, held_env):
            return _run_nested(argv, env, err)
        if _nested(lock_dir, env, light_held_env, light_slots):
            _say(err, f"'{brief(argv)}' matches [lanes] heavy_patterns and belongs to the heavy lane — running "
                      "inside the light slot it already holds")
            return _run_nested(argv, env, err)
        _say(err, f"'{brief(argv)}' matches [lanes] heavy_patterns — taking the heavy lane instead of a light slot")
        lane, light = "heavy", False
    if _nested(lock_dir, env, light_held_env if light else held_env, light_slots if light else None):
        return _run_nested(argv, env, err)
    try:
        os.makedirs(lock_dir, exist_ok=True)
        if not os.access(lock_dir, os.W_OK | os.X_OK):
            raise PermissionError("not writable")
    except OSError as e:
        _say(err, f"lock directory {lock_dir} is not usable: {e.strerror or e}")
        return 2
    pid = os.getpid()
    asked = None          # what a gate needs to know about this run; None when no gate applies to it
    if gates and not light:
        asked = {"env": env, "label": label, "argv": argv, "say": lambda text: _say(err, text),
                 "audit": lambda line: append_audit(lock_dir, f"{iso_now(clock)} {line}")}
        handlers = {}
        try:
            try:
                for sig in SIGNALS:
                    handlers[sig] = signal.signal(sig, _raise_signalled)
            except ValueError:
                pass          # not the main thread: the caller owns its signals
            if gates.entries:
                reap_stale(lock_dir, clock=clock, err=err)
            status = gates.before_queue(min_free_mb=min_free_mb, **asked)
        except _Signalled as s:
            _say(err, f"{signal.Signals(s.signum).name} while a gate ran — exiting, the lane did not run")
            return 130
        finally:
            for sig, handler in handlers.items():
                signal.signal(sig, handler)
        if status is not None:
            _say(err, f"REFUSED by a gate — exit {status} (the lane did not run)")
            return status
    queued_at = clock()
    deadline = queued_at + timeout_min * 60
    cmd_text = brief(argv)
    # the heavy lane is held until such a light run ends: behind the queue it would hold it longer, or for ever
    inside_heavy = light and _nested(lock_dir, env, held_env)
    old, acquired, child, rc, started = {}, None, None, 2, clock()
    last_report = None
    prio = not light and is_priority(label, priority_prefixes)
    marker_ours = False
    yielding_since = bound_said = None
    from . import lane_gates, lane_queue
    front = asked is not None and gates.waits
    block = judged_at = None          # the gate that holds this run at the front, and when it was last judged
    block_watch = (lane_gates.BlockWatch(lock_dir, yield_max_min, clock=clock,
                                         stale_s=lane_queue.STALE_S if stale_s is None else stale_s)
                   if light and not inside_heavy else None)
    queue = lane_queue.Queue(
        lock_dir, lane, pid=pid, owner=label, cwd=os.getcwd(), argv=argv, clock=clock,
        stale_s=lane_queue.STALE_S if stale_s is None else stale_s, err=err)

    def attempt():
        if light:
            slot = try_acquire_light(lock_dir, light_slots, pid=pid, cwd=os.getcwd(), argv=argv, owner=label,
                                     clock=clock, err=err)
            return None if slot is None else light_lane(lock_dir, slot)
        return heavy_lane(lock_dir) if try_acquire(lock_dir, pid=pid, cwd=os.getcwd(), argv=argv, owner=label,
                                                   clock=clock, err=err) else None

    def take():
        nonlocal acquired
        if old:      # a signal that arrives while the lock is being taken waits until `acquired` is set
            signal.pthread_sigmask(signal.SIG_BLOCK, SIGNALS)
        try:
            acquired = attempt()
        finally:
            if old:
                signal.pthread_sigmask(signal.SIG_UNBLOCK, SIGNALS)

    def front_passes():
        """A run that waits for its gates tries the lock only right after they passed."""
        nonlocal block, judged_at
        if not front:
            return True
        if not takeable(lock_dir, clock=clock):
            block = judged_at = None       # a holder, not a gate, is in the way
            return False
        reap_stale(lock_dir, clock=clock, err=err)
        if judged_at is None or clock() - judged_at >= recheck_s:
            was, block, judged_at = block, gates.front(**asked), clock()
            if block is None or not block.memory:
                lane_gates.clear_block(lock_dir)
            if block is None:
                if was:
                    _say(err, "the gates pass — taking the lane")
            elif not block.fatal and (was is None or was.gate != block.gate):     # its readings change all the time
                _say(err, f"BLOCKED — {block.line}; keeping the place in the queue")
        if block is not None and block.memory and not block.fatal:
            lane_gates.write_block(lock_dir, pid=pid, owner=label, reason=block.line, clock=clock)
        return block is None

    def lane_free():
        if light:
            return takeable_slots(lock_dir, light_slots, clock=clock) > 0
        holder = read_owner(lock_dir)
        return not (holder and holder_alive(holder))

    try:
        for s in SIGNALS:
            old[s] = signal.signal(s, _raise_signalled)
    except ValueError:
        old = {}      # not the main thread: the caller owns its signals
    try:
        queue.join()
        if prio:
            marker_ours = register_marker(lock_dir, pid, label, clock=clock)
        last_owner = read_owner(lock_dir)
        idle_s = lane_queue.IDLE_S if idle_s is None else idle_s
        free_since = None      # since when this waiter has seen the lane free without its turn
        while True:
            stand_aside, aside_text = False, ""
            seen, waiting, place = [], [], 0
            if queue.joined:
                queue.beat()
                seen = queue.tickets()      # one read for the turn and for the marker: a later one may hold a newcomer
                waiting = queue.ordered(priority_prefixes, yield_max_min, seen)
                place = next((n for n, tk in enumerate(waiting, 1) if tk.name == queue.name), 0)
            # place 0: no queue to be had, so the lock is polled as without one
            turn = (inside_heavy or not place
                    or place <= (takeable_slots(lock_dir, light_slots, clock=clock) if light else 1))
            if not light and not prio and yield_max_min > 0:
                marker = live_marker(lock_dir)
                if marker and (marker["pid"] == pid or any(tk.pid == marker["pid"] for tk in seen)):
                    marker = None      # the tickets already order the two: a marker must not leave the lane idle
                verdict, aside_text = decide_yield(label, marker, yielding_since, clock(), prefixes=priority_prefixes,
                                                   max_min=yield_max_min)
                if marker is None:
                    yielding_since = bound_said = None
                elif verdict == "yield":
                    stand_aside = True
                    yielding_since = clock() if yielding_since is None else yielding_since
                elif verdict == "bound" and not bound_said:
                    bound_said = True
                    print(aside_text, file=err, flush=True)
            if not stand_aside:
                if not light:
                    current = read_owner(lock_dir)
                    if last_owner and not current:
                        _say(err, f"previous holder pid {last_owner.get('pid')} owner "
                                  f"'{last_owner.get('owner') or 'unknown'}' is no longer holding the lock")
                    last_owner = current
                if not turn:
                    if light:
                        free = takeable_slots(lock_dir, light_slots, clock=clock) > 0
                    else:       # without `ps`: every waiter looks at every poll, and `mkdir` decides anyway
                        holder = read_owner(lock_dir)
                        free = not holder or not pid_alive(holder.get("pid"))
                    free_since = (time.monotonic() if free_since is None else free_since) if free else None
                paused = block_watch.paused() if block_watch else None
                if not paused and (turn or (free_since is not None and time.monotonic() - free_since >= idle_s)):
                    if front_passes():
                        take()
                    elif block is not None and block.fatal:
                        return block.status
                else:
                    block = judged_at = None
                if acquired:
                    break
            else:
                block = judged_at = None
            now = clock()
            if now > deadline:
                # a short timeout never watches a ticket long enough to call it stale: look once before giving up
                if (not turn and not stand_aside and not (block_watch and block_watch.paused()) and lane_free()
                        and queue.quiet_ahead(priority_prefixes, yield_max_min,
                                              lane_queue.QUIET_S if quiet_s is None else quiet_s, sleep)
                        and front_passes()):
                    take()
                    if acquired:
                        break
                if block is not None:
                    _say(err, f"TIMEOUT after {timeout_min:g} min blocked by a gate: {block.line} — exit "
                              f"{block.status}")
                    return block.status
                if light:
                    _say(err, f"TIMEOUT after {timeout_min:g} min waiting for a light slot — exit 2")
                else:
                    holder = read_owner(lock_dir) or {}
                    if not holder and place > 1:
                        _say(err, f"TIMEOUT after {timeout_min:g} min behind '{waiting[0].owner}' (pid "
                                  f"{waiting[0].pid}) in the queue — exit 2")
                    else:
                        _say(err, f"TIMEOUT after {timeout_min:g} min waiting for pid {holder.get('pid', '?')} "
                                  f"({_shown(holder) or '?'}) — exit 2")
                return 2
            if last_report is None or now - last_report > report_s:
                verb = "QUEUED" if last_report is None else "STILL QUEUED"
                spot = f"; position {place} of {len(waiting)}" if place else ""
                paused = block_watch.paused() if block_watch else None
                what = (f"the heavy run '{paused.get('owner')}' waits for memory, so the light lane waits too "
                        f"({paused.get('reason')})" if paused
                        else f"the lane is free; a gate blocks: {block.line}" if block is not None
                        else _queue_line(lock_dir, lane, light_slots))
                _say(err, f"{verb} — {what}; waiting… (queued as '{label}'){spot}")
                if stand_aside:
                    print(aside_text, file=err, flush=True)
                last_report = now
            sleep(poll_s)
        if marker_ours:
            clear_marker(lock_dir, pid)
            marker_ours = False
        if not light:
            lane_gates.clear_block(lock_dir)
        queue.leave()
        started = clock()
        where = f" light slot {acquired.slot}" if light else ""
        _say(err, f"ACQUIRED{where} by pid {pid} owner '{label}' — running: {cmd_text}")
        spawn_env = (_spawn_env(env, label, pid, light_held_env, LIGHT_HELD_ENV) if light
                     else _spawn_env(env, label, pid, held_env))
        try:
            child = subprocess.Popen(argv, env=spawn_env, start_new_session=True)
        except OSError as e:
            _say(err, f"failed to start '{argv[0]}': {e.strerror or e}")
            rc = 127
        else:
            attach_child(acquired, pid, child.pid, child.pid)
            rc = _exit_status(child.wait(), err)
    except _Signalled as s:
        name = signal.Signals(s.signum).name
        rc = 130
        if not acquired:
            holder = None if light else read_owner(lock_dir)
            where = (f"the lock held by pid {holder.get('pid')} owner '{holder.get('owner')}' since "
                     f"{holder.get('since')}" if holder else "the lock, which is unheld" if not light
                     else "any light slot")
            _say(err, f"{name} while QUEUED — exiting cleanly WITHOUT touching {where}")
            return rc
        audit_kill(acquired, event="SIGNALED", signal_name=name, reason="wrapper-received", with_caller=False,
                   target=read_owner(acquired) or {"pid": pid, "owner": label, "argv": argv}, clock=clock, err=err)
        if child is not None:
            _say(err, f"forwarding {name} to the command's process group (pgid {child.pid})")
            kill_group_or_pid(child.pid, child.pid, s.signum, err=err)
            try:
                child.wait(timeout=kill_grace_s)
            except (subprocess.TimeoutExpired, _Signalled):
                kill_group_or_pid(child.pid, child.pid, signal.SIGKILL, err=err)
                child.wait()
    finally:
        for s, h in old.items():
            signal.signal(s, h)
        queue.leave()
        if marker_ours:
            clear_marker(lock_dir, pid)
        if acquired and not release(acquired, pid, wait_s=release_wait_s):
            holder = read_owner(acquired)
            if holder and holder.get("pid") == pid:
                _say(err, "could not remove the lock directory (the reclaim mutex stayed busy); the next waiter "
                          "takes it")
    run_ms = (clock() - started) * 1000
    stall_ms = (started - queued_at) * 1000
    logged = append_audit(lock_dir, format_stall_record(at=iso_now(clock), owner=label, stall_ms=stall_ms,
                                                       run_ms=run_ms, rc=rc, cmd=argv, lane=acquired.kind))
    where = f"recorded in {audit_path(lock_dir)}" if logged else "audit log NOT written — non-fatal"
    _say(err, f"RELEASED — rc={rc}, stalled {stall_ms / 1000:.1f}s waiting, ran {run_ms / 1000:.1f}s — owner "
              f"'{label}' ({where})")
    return rc
