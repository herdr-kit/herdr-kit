# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The lane governor: while a process holds the exclusive heavy-lane lock, every other heavy lane of the user runs in
Darwin background (E cores, throttled I/O), except the holders of light-lane slots; when nobody holds the lock, what the
governor backgrounded runs normally again.

Only Darwin background is used, never nice: a non-root process cannot lower nice again, so a lane niced while it
waited for the lock would keep the penalty as the holder. Background is cleared as easily as it is set. A process is in
background when `ps` shows PRI 4. Only processes of the user inside lane trees are ever changed.
"""
import json
import os
import re
import subprocess
import tempfile
import time
from collections import namedtuple
from datetime import datetime, timezone
from pathlib import Path

from .lane_lock import light_lane
from .lane_lock import read_owner as read_lock_owner
from .procargs import brief

Proc = namedtuple("Proc", "pid ppid pgid uid pri start command")

DEFAULT_PATTERNS = ("vitest", "turbo run test", "mise run (ci|test)", "ci-local", "ci-job-runner", "scan-trace/regen",
                    "claude plugin validate", r"validate-all\.js", "pytest", "promtool test")
BACKGROUND_PRI = 4
PRIO_DARWIN_PROCESS = 4
PRIO_DARWIN_BG = 0x1000
# Never a lane root, whatever their arguments say: an agent's `claude -p "fix the pytest failure"`, the Bash tool's
# shell, `git commit -m "…vitest…"`, an editor on pytest.ini. The command they run can be a lane. `claude` is never in a
# lane at all, even started below one.
NEVER_ROOT = frozenset({"sh", "bash", "zsh", "fish", "dash", "ksh", "tcsh", "csh", "login", "sudo", "env", "claude",
                        "git", "gh", "ssh", "vi", "vim", "nvim", "nano", "emacs", "code", "less", "more", "grep", "rg",
                        "tail", "head", "cat", "tmux", "herdr", "herdr-kit", "hk", "op"})
NEVER_IN_LANE = frozenset({"claude"})
SINCE_SLACK = 5          # seconds: owner.json is written just after the holder started
START_SLACK = 10         # seconds: a start from `ps` etime (whole seconds, read after a `ps` that can be slow)


def _seconds(etime):
    """`ps` etime ([[dd-]hh:]mm:ss) -> seconds."""
    days, _, rest = etime.rpartition("-")
    total = 0
    for part in rest.split(":"):
        total = total * 60 + int(part)
    return total + (int(days) * 86400 if days else 0)


def parse_ps(text, now=None):
    """`ps -axo pid=,ppid=,pgid=,uid=,pri=,etime=,command=` output -> {pid: Proc}, `start` in epoch seconds; a line
    that does not parse is skipped."""
    now = time.time() if now is None else now
    procs = {}
    for line in text.splitlines():
        parts = line.split(None, 6)
        if len(parts) < 7:
            continue
        try:
            pid, ppid, pgid, uid, pri = (int(x) for x in parts[:5])
            start = now - _seconds(parts[5])
        except ValueError:
            continue
        procs[pid] = Proc(pid, ppid, pgid, uid, pri, start, parts[6])
    return procs


def _name(command):
    """The executable's base name: `/usr/local/bin/claude --print` -> claude, `-zsh` -> zsh."""
    first = command.split(None, 1)[0] if command.strip() else ""
    return first.rsplit("/", 1)[-1].lstrip("-")


def _children(procs):
    kids = {}
    for p in procs.values():
        kids.setdefault(p.ppid, []).append(p.pid)
    return kids


def _tree(kids, root, skip=lambda pid: False):
    out, todo = set(), [root]
    while todo:
        pid = todo.pop()
        if pid in out or skip(pid):
            continue
        out.add(pid)
        todo.extend(kids.get(pid, ()))
    return out


def lane_pids(procs, patterns, uid):
    """{pid: pattern} for every process of `uid` whose command matches a pattern, and all its descendants. A shell,
    claude, git and the like (NEVER_ROOT) is never a root; claude is never in a lane, nor anything below it."""
    kids = _children(procs)
    out = {}
    for p in sorted(procs.values()):
        if p.uid != uid or p.pid in out or _name(p.command) in NEVER_ROOT:
            continue
        pattern = next((pat for pat in patterns if re.search(pat, p.command)), None)
        if pattern is None:
            continue
        for pid in _tree(kids, p.pid, skip=lambda q: _name(procs[q].command) in NEVER_IN_LANE):
            if procs[pid].uid == uid:
                out.setdefault(pid, pattern)
    return out


def read_owner(path):
    """The lock holder's owner.json as a dict; None when it is missing, half-written or not an object."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def _pid(value):
    """A usable pid from owner.json: an int above 1 (not a bool, not launchd); else None."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 1 else None


def _parse_since(value):
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def protected_pids(procs, owners):
    """Processes of the runs holding a lock: descendants of the holder's pid and childPid, and its recorded pgid.
    A holder pid that started after the owner's `since` is a reused pid: that owner is gone."""
    kids = _children(procs)
    out = set()
    for owner in owners:
        pid = _pid(owner.get("pid"))
        if pid not in procs:
            continue
        since = _parse_since(owner.get("since")) if owner.get("since") else None
        if since is not None and procs[pid].start > since + SINCE_SLACK:
            continue
        for key in ("pid", "childPid"):
            if _pid(owner.get(key)) in procs:
                out |= _tree(kids, owner[key])
        pgid = _pid(owner.get("pgid"))
        if pgid is not None:
            out |= {p.pid for p in procs.values() if p.pgid == pgid}
    return out


def _still_ours(procs, ours, uid):
    """The pids of `ours` ({pid: start}) that are still the process the governor backgrounded: a pid whose process
    started at another time was reused."""
    return {pid for pid, start in ours.items()
            if pid in procs and procs[pid].uid == uid and abs(procs[pid].start - start) <= START_SLACK}


def owned(procs, ours, uid):
    """What the governor may release: the processes it backgrounded and their descendants, which inherited it."""
    kids = _children(procs)
    out = set()
    for pid in _still_ours(procs, ours, uid):
        out |= {q for q in _tree(kids, pid) if procs[q].uid == uid}
    return out


def _shielded(procs, owners, beside, uid):
    """The user's processes the governor leaves at normal priority: the runs of `owners` and, only while one of those is
    alive, the runs of `beside` (light-lane holders, which never push anything to background themselves)."""
    out = {pid for pid in protected_pids(procs, owners) if procs[pid].uid == uid}
    if out:
        out |= {pid for pid in protected_pids(procs, beside) if procs[pid].uid == uid}
    return out


def plan(procs, patterns, owners, uid, ours=None, beside=()):
    """[(action, pid, pattern)], action "background" or "release", sorted by pid. `ours` ({pid: start}): processes
    the governor put in background before. Only those and their descendants are ever released, even after they left
    their lane tree; a process in background for another reason (taskpolicy -b, launchd) keeps it."""
    lane = lane_pids(procs, patterns, uid)
    mine = owned(procs, ours or {}, uid)
    shielded = _shielded(procs, owners, beside, uid)
    actions = []
    if shielded:
        for pid, pattern in lane.items():
            if pid not in shielded and procs[pid].pri != BACKGROUND_PRI:
                actions.append(("background", pid, pattern))
    release = mine & shielded if shielded else mine
    actions += [("release", pid, lane.get(pid, "protected" if shielded else "left its lane")) for pid in release
                if procs[pid].pri == BACKGROUND_PRI]
    return sorted(actions, key=lambda a: a[1])


def run_ps():
    return subprocess.run(["/bin/ps", "-axo", "pid=,ppid=,pgid=,uid=,pri=,etime=,command="], capture_output=True,
                          text=True, errors="replace", check=True, timeout=10).stdout


def apply(actions, setprio=os.setpriority):
    """Carry out the actions; returns those that succeeded. A pid that is gone or not ours is skipped."""
    done = []
    for action, pid, pattern in actions:
        try:
            setprio(PRIO_DARWIN_PROCESS, pid, PRIO_DARWIN_BG if action == "background" else 0)
        except OSError:
            continue
        done.append((action, pid, pattern))
    return done


def default_state_path():
    from . import config
    return config.state_dir() / "lanes.json"


def load_state(path):
    """{"was_enabled": bool, "ours": {pid: start}, "said": [(action, pid)]}; empty fields when missing or unreadable.
    On disk `ours` is [[pid, start]]; an entry without a start (v0.41.0) cannot be told from a reused pid and is
    dropped."""
    try:
        st = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        st = {}
    if not isinstance(st, dict):
        st = {}
    ours = {}
    for x in st.get("ours") if isinstance(st.get("ours"), list) else []:
        if (isinstance(x, list) and len(x) == 2 and _pid(x[0]) and isinstance(x[1], (int, float))
                and not isinstance(x[1], bool)):
            ours[x[0]] = x[1]
    said = st.get("said") if isinstance(st.get("said"), list) else []
    return {"was_enabled": st.get("was_enabled") is True, "ours": ours,
            "said": [tuple(x) for x in said if isinstance(x, list) and len(x) == 2]}


def save_state(path, state):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".lanes.", suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump({**state, "ours": sorted([pid, start] for pid, start in state["ours"].items()),
                   "said": [list(x) for x in state["said"]]}, f)
    os.replace(tmp, path)


def _iso(now):
    return datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def tick(cfg, run_ps=run_ps, setprio=os.setpriority, log=None, state_path=None, uid=None, now=None, clock=time.time):
    """One governor pass from the daemon tick; returns the actions done (or, in dry_run, planned). Never raises.
    Off: nothing, not even `ps`, except right after it was on: then what it backgrounded is released, and "off" is
    remembered only once that pass succeeded. A change is logged once, not on every tick that sees it again.
    Starts are computed from `clock` read right after `ps`, not from `now`, which the daemon read before other work.
    A remembered pid is forgotten only when it is gone; with another start it is kept and never released."""
    st = cfg.lanes
    path = state_path or default_state_path()
    uid = os.getuid() if uid is None else uid
    now = time.time() if now is None else now
    log = log or (lambda entry: None)
    try:
        state = load_state(path)
        if not st["enabled"] and not state["was_enabled"]:
            return []
        procs = parse_ps(run_ps(), clock())
        owners = _owners(st) if st["enabled"] else []
        beside = _light(st) if st["enabled"] else []
        actions = plan(procs, st["patterns"], owners, uid, ours=state["ours"], beside=beside)
        dry = st["enabled"] and st["dry_run"]
        done = actions if dry else apply(actions, setprio)
        said = set()
        for action, pid, pattern in done:
            said.add((action, pid))
            if (action, pid) in state["said"]:
                continue
            entry = {"at": _iso(now), "action": f"lane_{action}", "pid": pid, "pattern": pattern,
                     "command": brief(procs[pid].command)}
            if dry:
                entry["dry_run"] = True
            log(entry)
        ours = {pid: start for pid, start in state["ours"].items() if pid in procs and procs[pid].uid == uid}
        if not dry:
            ours.update((pid, procs[pid].start) for action, pid, _ in done if action == "background")
            # children that inherited background: remembered on their own, so they are released after their parent exits
            ours.update((pid, procs[pid].start) for pid in owned(procs, state["ours"], uid)
                        if pid not in ours and procs[pid].pri == BACKGROUND_PRI)
            for action, pid, _ in done:
                if action == "release":
                    ours.pop(pid, None)
        save_state(path, {"was_enabled": st["enabled"], "ours": ours, "said": sorted(said)})
        return done
    except Exception as e:    # noqa: BLE001 - the governor must never stop the compact tick
        log({"at": _iso(now), "action": "lane_error", "error": str(e)[:300]})
        return []


def _owners(st):
    return [o for o in (read_owner(p) for p in st["protect"]) if o]


def _light(st):
    """The owner.json of every held slot of the light lane of `lock_dir`."""
    owners = (read_lock_owner(light_lane(st["lock_dir"], n)) for n in range(st["light_slots"]))
    return [o for o in owners if o]


def status(cfg, run_ps=run_ps, uid=None, state_path=None, clock=time.time):
    """One line per lane or protected process (pid, PRI, state, pattern, program), then what the next tick does."""
    st = cfg.lanes
    uid = os.getuid() if uid is None else uid
    procs = parse_ps(run_ps(), clock())
    lane = lane_pids(procs, st["patterns"], uid)
    shielded = _shielded(procs, _owners(st), _light(st), uid) if st["enabled"] else set()
    lines = []
    for pid in sorted(set(lane) | shielded):
        p = procs[pid]
        state = "protected" if pid in shielded else "background" if p.pri == BACKGROUND_PRI else "normal"
        lines.append(f"{pid} {p.pri} {state} {lane.get(pid, '-')} {brief(p.command)}")
    if not st["enabled"]:
        lines.append("next tick: off")
    else:
        actions = plan(procs, st["patterns"], _owners(st), uid, beside=_light(st),
                       ours=load_state(state_path or default_state_path())["ours"])
        n = sum(a == "background" for a, _, _ in actions)
        lines.append(f"next tick: {n} background, {len(actions) - n} release" + (" (dry run)" if st["dry_run"] else ""))
    return "\n".join(lines)


def release_all(cfg, run_ps=run_ps, setprio=os.setpriority, uid=None, state_path=None, clock=time.time):
    """Clear background from every lane process, and every process the governor backgrounded, now (rollback by hand,
    so unlike a tick it also clears a lane put in background for another reason); returns how many were cleared."""
    uid = os.getuid() if uid is None else uid
    path = state_path or default_state_path()
    state = load_state(path)
    procs = parse_ps(run_ps(), clock())
    lane = lane_pids(procs, cfg.lanes["patterns"], uid)
    lane.update((pid, "left its lane") for pid in owned(procs, state["ours"], uid) if pid not in lane)
    done = apply(sorted(("release", pid, pat) for pid, pat in lane.items() if procs[pid].pri == BACKGROUND_PRI), setprio)
    for _, pid, _ in done:
        state["ours"].pop(pid, None)
    save_state(path, state)
    return len(done)


def doctor_check(cfg, check):
    """OK when the governor is on and can see where its locks appear; WARN when it would protect nothing. A mkdir lock's
    own directory exists only while it is held, so the directory checked is the one it is made in."""
    from .doctor import OK, WARN
    st = cfg.lanes
    if not st["enabled"]:
        return
    if not st["protect"]:
        check(WARN, "lanes: no [lanes] protect file, nothing is protected",
              "set [lanes] protect to the heavy-lane lock's owner.json", id="lanes", unlocks="")
        return
    from .config import lanes_protect_default
    own = lanes_protect_default(st["lock_dir"])      # `hk lanes run` makes this directory at its first run
    missing = [d for d in (os.path.dirname(os.path.dirname(p)) for p in st["protect"] if p not in own)
               if not os.path.isdir(d)]
    if missing:
        check(WARN, f"lanes: lock directory {missing[0]} does not exist, nothing is protected",
              "fix [lanes] protect", id="lanes", unlocks="")
        return
    n = len(st["protect"])
    check(OK, f"lanes: governor on{' (dry run)' if st['dry_run'] else ''}, {n} lock{'s' if n != 1 else ''} watched",
          id="lanes")


def lock_doctor_check(cfg, check):
    """The heavy-lane lock (`hk lanes run`): nothing to say until its directory exists; then a warning when it cannot
    be written (a run would refuse) or when its holder is gone (the next waiter reaps it)."""
    from . import lane_lock
    from .doctor import OK, WARN
    lock_dir = cfg.lanes["lock_dir"]
    if not os.path.isdir(lock_dir):
        return
    if not os.access(lock_dir, os.W_OK | os.X_OK):
        check(WARN, f"lane_lock: lock directory {lock_dir} is not writable, `hk lanes run` would refuse",
              "make it writable, or set [lanes] lock_dir", id="lane_lock", unlocks="")
        return
    owner = lane_lock.read_owner(lock_dir)
    if owner and not lane_lock.holder_alive(owner):
        check(WARN, f"lane_lock: the holder of the heavy lane, '{owner.get('owner') or 'unknown'}' (pid "
                    f"{owner.get('pid')}), is not running; the next waiter reaps it",
              "`hk lanes status`; `hk lanes abort --as <label>` clears it now", id="lane_lock", unlocks="")
        return
    slots = cfg.lanes["light_slots"]
    light_dir = os.path.join(lock_dir, lane_lock.LIGHT_DIR)
    beyond = sorted(int(name[5:]) for name in (os.listdir(light_dir) if os.path.isdir(light_dir) else [])
                    if name.startswith("slot-") and name[5:].isdigit() and int(name[5:]) >= slots)
    if beyond:
        check(WARN, f"lane_lock: {light_dir} has slot-{beyond[0]}, beyond [lanes] light_slots = {slots}: another "
                    "implementation of the lock uses more slots than this configuration counts",
              "set [lanes] light_slots to the number of slots the other implementation uses", id="lane_lock",
              unlocks="")
        return
    for slot, held in enumerate(lane_lock.read_owner(lane_lock.light_lane(lock_dir, n)) for n in range(slots)):
        if held and not lane_lock.holder_alive(held):
            check(WARN, f"lane_lock: the holder of light slot {slot}, '{held.get('owner') or 'unknown'}' (pid "
                        f"{held.get('pid')}), is not running; the next light waiter reaps it",
                  "`hk lanes status`; `hk lanes abort --lane light --as <label>` clears it now", id="lane_lock",
                  unlocks="")
            return
    check(OK, f"lane_lock: {lock_dir} writable, " + (f"lane held by '{owner.get('owner')}'" if owner else "lane free"),
          id="lane_lock")
