# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Gates of the heavy lane: does this machine have the memory, swap and disk for one more heavy run?

A measurement that fails never blocks."""
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import NamedTuple

from .lane_lock import _q, heavy_lane, iso_now, pid_alive, takeable, write_json_atomic
from .procargs import brief

GIB = 1024 ** 3
MIB = 1024 ** 2
MEASURE_TIMEOUT_S = 10
COMMAND_TIMEOUT_S = 60
EXIT = {"headroom": 4, "pressure": 2}
OVERRIDE_ENV = "HK_LANE_OVERRIDE"
NOT_SET = ("", "0", "false", "no")
BARE = ("1", "true", "yes")          # a value that says "override" and gives no reason
REASON_MAX = 200
BLOCK_FILE = "heavy-lane.blocked.json"
BLOCK_STALE_S = 120.0                # a block file left untouched this long is nobody's

SWAPUSAGE_RE = re.compile(r"total = ([\d.]+)M\s+used = ([\d.]+)M")
FREE_PCT_RE = re.compile(r"free percentage:\s*(\d+)%")


class Sample(NamedTuple):
    """What was measured, in bytes and percent; None where it was not."""
    free_pct: float
    available: int
    swap_total: int
    swap_used: int
    disk_free: int
    disk_total: int
    volume: str
    problems: tuple


class Verdict(NamedTuple):
    gate: str
    block: bool
    memory: bool      # a memory floor blocks: light runs would keep what the heavy run waits for
    line: str


class Block(NamedTuple):
    """Why a run may not have the lane. `fatal`: waiting changes nothing."""
    status: int
    line: str
    memory: bool
    fatal: bool
    gate: str


def _run(argv):
    try:
        got = subprocess.run(argv, capture_output=True, text=True, timeout=MEASURE_TIMEOUT_S,
                             env={**os.environ, "LC_ALL": "C"})
    except (OSError, subprocess.SubprocessError):
        return None
    return got.stdout if got.returncode == 0 else None


def _total_memory():
    return os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")


def _mac_memory(run, total_mem, problems):
    free_pct = available = swap_total = swap_used = None
    swap = SWAPUSAGE_RE.search(run(["sysctl", "vm.swapusage"]) or "")
    if swap:
        swap_total, swap_used = (int(float(x) * MIB) for x in swap.groups())
    else:
        problems.append("sysctl vm.swapusage gave no reading")
    free = FREE_PCT_RE.search(run(["memory_pressure", "-Q"]) or "")
    if free:
        free_pct = float(free.group(1))
        available = int((total_mem or _total_memory()) * free_pct / 100)
    else:
        problems.append("memory_pressure -Q gave no reading")
    return free_pct, available, swap_total, swap_used


def _linux_memory(meminfo, problems):
    try:
        with open(meminfo, encoding="utf-8") as f:
            kb = {m.group(1): int(m.group(2)) for m in (re.match(r"(\w+):\s+(\d+)", line) for line in f) if m}
        total, available = kb["MemTotal"], kb["MemAvailable"]
        swap_total, swap_free = kb["SwapTotal"], kb["SwapFree"]
        free_pct = available / total * 100
    except (OSError, KeyError, ValueError, ZeroDivisionError):
        problems.append(f"{meminfo} gave no reading")
        return None, None, None, None
    return free_pct, available * 1024, swap_total * 1024, (swap_total - swap_free) * 1024


def measure(volume="", *, run=_run, platform=sys.platform, meminfo="/proc/meminfo", disk_usage=shutil.disk_usage,
            total_mem=None):
    """Read the machine. `volume` is a path on the file system whose free space counts (default: the home directory).
    Whatever cannot be read is None, with a line in `problems`."""
    problems = []
    if platform == "darwin":
        memory = _mac_memory(run, total_mem, problems)
    else:
        memory = _linux_memory(meminfo, problems)
    volume = volume or str(Path.home())
    disk_free = disk_total = None
    try:
        usage = disk_usage(volume)
        disk_free, disk_total = usage.free, usage.total
    except OSError as e:
        problems.append(f"free space of {volume} not read: {e.strerror or e}")
    return Sample(*memory, disk_free, disk_total, volume, tuple(problems))


def _unmeasured(gate, sample):
    why = "; ".join(sample.problems) or "nothing was read"
    return Verdict(gate, False, False, f"{gate} UNMEASURED ({why}) — proceeding")


def headroom(sample, conf):
    """Blocks only when swap is nearly full AND little memory is free: either alone is normal."""
    if sample.free_pct is None or sample.swap_total is None:
        return _unmeasured("headroom", sample)
    swap_pct = sample.swap_used / sample.swap_total * 100 if sample.swap_total else 0.0
    reading = f"swap {swap_pct:.0f}%, free {sample.free_pct:.0f}%"
    if swap_pct > conf["swap_pct"] and sample.free_pct < conf["free_pct"]:
        return Verdict("headroom", True, True,
                       f"headroom CRITICAL — {reading} (blocks when swap > {conf['swap_pct']}% and free < "
                       f"{conf['free_pct']}%)")
    return Verdict("headroom", False, False, f"headroom OK — {reading}")


def _short_of_need(sample, min_free_mb):
    """The line of a run's own declared need of memory that is not there, or None."""
    if not min_free_mb or sample.available is None or sample.available >= min_free_mb * MIB:
        return None
    return (f"available memory {sample.available / GIB:.1f} GiB is below the declared need of "
            f"{min_free_mb / 1024:.1f} GiB")


def pressure(sample, conf, min_free_mb=0):
    """Floors on free memory and on free disk; `min_free_mb` is a run's own declared need of memory."""
    reasons, memory, read = [], False, False
    if sample.free_pct is not None:
        read = True
        if sample.free_pct < conf["free_pct"]:
            memory = True
            reasons.append(f"free memory {sample.free_pct:.0f}% is below the {conf['free_pct']}% floor")
    need = _short_of_need(sample, min_free_mb)
    if need:
        read = memory = True
        reasons.append(need)
    if sample.disk_free is not None:
        read = True
        floor = max(2 * (sample.swap_total or 0), sample.disk_total * conf["disk_pct"] / 100,
                    conf["disk_min_gib"] * GIB)
        if sample.disk_free < floor:
            reasons.append(f"free disk {sample.disk_free / GIB:.1f} GiB on {sample.volume} is below the "
                           f"{floor / GIB:.1f} GiB floor")
    if not read:
        return _unmeasured("pressure", sample)
    if reasons:
        return Verdict("pressure", True, memory, "pressure FLOOR — " + "; ".join(reasons))
    free = "?" if sample.free_pct is None else f"{sample.free_pct:.0f}%"
    disk = "?" if sample.disk_free is None else f"{sample.disk_free / GIB:.1f} GiB free"
    unread = f" — UNMEASURED ({'; '.join(sample.problems)})" if sample.problems else ""
    return Verdict("pressure", False, False, f"pressure OK — free {free}, disk {disk}{unread}")


def block_path(lock_dir):
    return os.path.join(lock_dir, BLOCK_FILE)


def read_block(lock_dir):
    """The block on record: {since, pid, owner, reason}, or None."""
    try:
        with open(block_path(lock_dir), encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) and isinstance(data.get("since"), (int, float)) else None


def write_block(lock_dir, *, pid, owner, reason, clock=time.time):
    """The front heavy run waits for memory: written on every poll, keeping since when while the file stays touched, so
    a change or a restart of the front waiter does not start the pause again. Never raises."""
    now = clock()
    try:
        fresh = now - os.stat(block_path(lock_dir)).st_mtime <= BLOCK_STALE_S
    except OSError:
        fresh = False
    since = (read_block(lock_dir) or {}).get("since") if fresh else None
    try:
        os.makedirs(lock_dir, exist_ok=True)
        write_json_atomic(block_path(lock_dir), {"since": now if since is None else since, "pid": pid, "owner": owner,
                                                 "reason": reason})
    except OSError:
        pass


def clear_block(lock_dir):
    try:
        os.remove(block_path(lock_dir))
    except OSError:
        pass


class BlockWatch:
    """What a light waiter reads of the block: it takes no new slot while the exclusive lane is free and its front
    waiter waits for memory, for at most `max_min` minutes."""

    def __init__(self, lock_dir, max_min, *, stale_s=BLOCK_STALE_S, clock=time.time, monotonic=time.monotonic):
        self.lock_dir, self.max_min, self.stale_s = lock_dir, max_min, stale_s
        self.clock, self.monotonic = clock, monotonic
        self._seen = self._seen_at = None

    def paused(self):
        """The block that pauses the light lane now, or None."""
        block = read_block(self.lock_dir) if self.max_min > 0 else None
        if not block or not pid_alive(block.get("pid")):
            return None                  # its waiter is gone: nothing waits for memory
        if not takeable(heavy_lane(self.lock_dir), clock=self.clock):
            return None
        try:
            mtime = os.stat(block_path(self.lock_dir)).st_mtime_ns
        except OSError:
            return None
        if mtime != self._seen:          # untouched is judged by the reader's own clock: a sleep ages every file
            self._seen, self._seen_at = mtime, self.monotonic()
        elif self.monotonic() - self._seen_at >= self.stale_s:
            return None
        return block if self.clock() - block["since"] < self.max_min * 60 else None


class Gates:
    """The gates of one station, in list order. `before_queue` judges what refuses (a waiter's own conditions and the
    built-ins with on_block = "refuse"); `front` judges the built-ins a run waits for at the front of the queue."""

    def __init__(self, lanes_conf, *, measure=measure, run=subprocess.run, command_timeout_s=COMMAND_TIMEOUT_S):
        self.entries = list(lanes_conf["gates"])
        self.conf = {name: lanes_conf[name] for name in EXIT}
        self._measure, self._run, self._command_timeout_s = measure, run, command_timeout_s
        self._recorded = set()      # gates whose override is in the audit log

    def _waits_for(self, entry):
        return isinstance(entry, str) and self.conf[entry]["on_block"] == "wait"

    @property
    def waits(self):
        return any(self._waits_for(e) for e in self.entries)

    def _sample(self):
        return self._measure(self.conf["pressure"]["volume"])

    def _override(self, name, env):
        conf = self.conf[name]
        for var in (OVERRIDE_ENV, *conf["override_env"]):
            value = env.get(var, "").strip()
            if value.lower() not in NOT_SET:
                break
        else:
            return False, ""
        reason = next((env[r].strip() for r in conf["reason_env"] if env.get(r, "").strip()), "")
        if not reason and value.lower() not in BARE:
            reason = value
        return True, reason[:REASON_MAX]

    def _refuse(self, name, line, memory, *, env, label, argv, audit, say):
        """A built-in gate that does not pass: None when it is overridden (and the override is on record)."""
        over, reason = self._override(name, env)
        if not over:
            return Block(EXIT[name], line, memory, False, name)
        if name == "pressure" and not reason:
            say(f"{line} — the pressure override needs a reason: give it as the variable's value or in reason_env")
            return Block(EXIT[name], line, memory, True, name)
        if name not in self._recorded:
            record = (f"event=OVERRIDE gate={name} owner={_q(label)} reason={_q(reason)} verdict={_q(line)} "
                      f"cmd={_q(brief(argv))}")
            if not audit(record):
                say(f"{line} — the override could not be recorded in the audit log, so the lane does not start")
                return Block(2, line, memory, True, name)
            self._recorded.add(name)
            say(f"{line} — OVERRIDDEN")
        return None

    def _command(self, gate_argv, *, env, label, argv, say):
        """A project's own check: 0 proceeds, any other status refuses with it. It has no override."""
        command = [os.path.expanduser(gate_argv[0]), *gate_argv[1:]]
        try:
            with tempfile.TemporaryFile() as out:     # a pipe would wait for whatever the check leaves running
                got = self._run(command, env={**env, "HK_LANE_OWNER": label, "HK_LANE_CMD": " ".join(argv)},
                                stdout=out, timeout=self._command_timeout_s)
                out.seek(0)
                said = out.read().decode("utf-8", "replace").rstrip()
        except (OSError, subprocess.SubprocessError) as e:
            say(f"gate {gate_argv[0]} UNMEASURED ({getattr(e, 'strerror', None) or type(e).__name__}) — proceeding")
            return 0
        if said:
            say(said)
        if not got.returncode:
            return 0
        say(f"gate {gate_argv[0]} refused (exit {got.returncode})")
        return got.returncode if got.returncode > 0 else 2

    def status_lines(self, lock_dir, clock=time.time):
        """For `hk lanes status`: what each built-in gate says now, listed or not; a project's commands are only
        named; the block on record while its file is touched."""
        sample = self._sample()
        lines = []
        for name, judge in (("headroom", headroom), ("pressure", pressure)):
            state = " (off)" if name not in self.entries else " (waits)" if self._waits_for(name) else ""
            lines.append(f"gate {judge(sample, self.conf[name]).line}{state}")
        lines += [f"gate command: {' '.join(e['command'])} (run only by hk lanes run)"
                  for e in self.entries if isinstance(e, dict)]
        block = read_block(lock_dir)
        try:
            fresh = (block is not None and pid_alive(block.get("pid"))
                     and clock() - os.stat(block_path(lock_dir)).st_mtime < BLOCK_STALE_S)
        except OSError:
            fresh = False
        if fresh:
            since = iso_now(lambda: block["since"])
            lines.append(f"heavy lane blocked since {since}: '{block.get('owner')}' — {block.get('reason')}")
        return lines

    def before_queue(self, *, env, label, argv, audit, say, min_free_mb=0):
        """The exit status that refuses the run now, or None."""
        run = {"env": env, "label": label, "argv": argv, "say": say}
        if min_free_mb and "pressure" not in self.entries:
            say("no pressure gate is listed: --min-free-mb is not checked")
        sample = None
        for entry in self.entries:
            if isinstance(entry, dict):
                status = self._command(entry["command"], **run)
                if status:
                    return status
                continue
            if self._waits_for(entry) and not (entry == "pressure" and min_free_mb):
                continue
            sample = sample or self._sample()
            if self._waits_for(entry):      # the floors wait at the front; the run's own need does not
                line = _short_of_need(sample, min_free_mb)
                block = line and self._refuse(entry, f"pressure FLOOR — {line}", True, audit=audit, **run)
            else:
                verdict = (pressure(sample, self.conf[entry], min_free_mb) if entry == "pressure"
                           else headroom(sample, self.conf[entry]))
                if not verdict.block:
                    say(verdict.line)
                    continue
                block = self._refuse(entry, verdict.line, verdict.memory, audit=audit, **run)
            if block:
                if not block.fatal:     # a fatal one has said why
                    say(block.line)
                return block.status
        return None

    def front(self, *, env, label, argv, audit, say):
        """The first gate a run waits for that does not pass, or None; `memory` when any of them blocks for memory."""
        sample = first = None
        memory = False
        for entry in self.entries:
            if not self._waits_for(entry):
                continue
            sample = sample or self._sample()
            judge = pressure if entry == "pressure" else headroom
            verdict = judge(sample, self.conf[entry])
            if verdict.block:
                block = self._refuse(entry, verdict.line, verdict.memory, env=env, label=label, argv=argv,
                                     audit=audit, say=say)
                if block and block.fatal:
                    return block
                if block:
                    first, memory = first or block, memory or block.memory
        return first._replace(memory=memory) if first else None
