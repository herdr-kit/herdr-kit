# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""What a gate must not break: reaping, the light lane after a waiter left, the transcript, signals."""
import io
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from herdr_kit import config
from herdr_kit import lane_gates as lg
from herdr_kit import lane_lock as ll

LIB = str(Path(__file__).resolve().parents[1] / "lib")
PY = sys.executable
GIB = 1024 ** 3
FINE = lg.Sample(60.0, 40 * GIB, 8 * GIB, 1 * GIB, 200 * GIB, 1000 * GIB, "/v", ())
FULL = lg.Sample(5.0, 1 * GIB, 8 * GIB, int(7.9 * GIB), 200 * GIB, 1000 * GIB, "/v", ())
DISK = FINE._replace(disk_free=1 * GIB)
WAIT = {"on_block": "wait"}


@pytest.fixture
def lock_dir(tmp_path):
    return str(tmp_path / "lanes")


@pytest.fixture
def sleeper():
    proc = subprocess.Popen([PY, "-c", "import time; time.sleep(60)"])
    yield proc
    proc.kill()
    proc.wait()


class Machine:
    def __init__(self, *readings):
        self.readings, self.reads = list(readings), 0

    def __call__(self, volume):
        self.reads += 1
        return self.readings[self.reads % len(self.readings)]


def gates(machine, names=("pressure",), lanes_extra=None, **kw):
    errors = []
    lanes = config.load_lanes({"lanes": {"gates": list(names), **(lanes_extra or {})}}, errors)
    assert errors == []
    return lg.Gates(lanes, measure=machine, **kw)


def waiting(machine, *names):
    names = names or ("pressure",)
    return gates(machine, names, {n: WAIT for n in names})


def clean_env():
    return {k: v for k, v in os.environ.items() if not k.startswith("HK_LANE")}


def run(lock_dir, err, **kw):
    kw.setdefault("poll_s", 0.05)
    kw.setdefault("recheck_s", 0.05)
    return ll.run([PY, "-c", "pass"], lock_dir=lock_dir, label="t", env=clean_env(), err=err, **kw)


def wait_for(cond, timeout=20.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def hold(lock_dir, proc, cwd):
    assert ll.try_acquire(lock_dir, pid=proc.pid, cwd=str(cwd), argv=["x"], owner="other")


# --- a gate does not stop reaping ------------------------------------------------------------------------------------

@pytest.mark.parametrize("mode", [{}, WAIT])
def test_a_blocked_run_still_reaps_an_orphaned_holder(lock_dir, tmp_path, sleeper, mode):
    gone = tmp_path / "worktree"
    gone.mkdir()
    hold(lock_dir, sleeper, gone)
    gone.rmdir()
    chain = gates(Machine(FULL), lanes_extra={"pressure": mode})
    assert run(lock_dir, io.StringIO(), gates=chain, timeout_min=0.02) == 2
    assert sleeper.wait(timeout=10) == -signal.SIGKILL
    assert not Path(lock_dir, "heavy-lane.lock").exists()


def test_the_lock_of_a_dead_holder_does_not_count_as_held_for_the_light_pause(lock_dir, tmp_path, sleeper):
    hold(lock_dir, sleeper, tmp_path)
    sleeper.kill()
    sleeper.wait()
    lg.write_block(lock_dir, pid=os.getpid(), owner="big", reason="r")
    assert lg.BlockWatch(lock_dir, 45).paused()


# --- after the waiter is gone ----------------------------------------------------------------------------------------

def test_a_block_of_a_dead_waiter_pauses_nothing(lock_dir, sleeper):
    lg.write_block(lock_dir, pid=sleeper.pid, owner="big", reason="r")
    assert lg.BlockWatch(lock_dir, 45).paused()
    sleeper.kill()
    sleeper.wait()
    assert lg.BlockWatch(lock_dir, 45).paused() is None
    assert not any(x.startswith("heavy lane blocked") for x in gates(Machine(FINE)).status_lines(lock_dir))
    since = lg.read_block(lock_dir)["since"]
    lg.write_block(lock_dir, pid=os.getpid(), owner="next", reason="r2")      # the next waiter keeps the start
    assert lg.read_block(lock_dir)["since"] == since


# --- the transcript --------------------------------------------------------------------------------------------------

def test_a_block_with_changing_readings_is_announced_once(lock_dir):
    machine = Machine(FULL, FULL._replace(free_pct=4.0), FULL._replace(free_pct=3.0))
    err = io.StringIO()
    assert run(lock_dir, err, gates=waiting(machine), timeout_min=0.02) == 2
    assert machine.reads > 5 and err.getvalue().count("BLOCKED —") == 1


def test_a_held_lane_is_not_called_free_and_gated_after_the_block(lock_dir, tmp_path, sleeper):
    err, result = io.StringIO(), []
    going = threading.Thread(target=lambda: result.append(run(
        lock_dir, err, gates=waiting(Machine(FULL), "headroom"), timeout_min=0.03, report_s=0.1)), daemon=True)
    going.start()
    assert wait_for(lambda: "BLOCKED" in err.getvalue())
    hold(lock_dir, sleeper, tmp_path)
    going.join(timeout=30)
    assert result == [2], err.getvalue()                                  # a timeout behind a holder, not exit 4
    assert f"waiting for pid {sleeper.pid}" in err.getvalue()
    assert "STILL QUEUED — held by" in err.getvalue()


def test_a_disk_floor_does_not_hide_a_memory_floor(lock_dir):
    tight = DISK._replace(free_pct=15.0, swap_used=int(7.9 * GIB))       # pressure: disk; headroom: memory
    chain = waiting(Machine(tight), "pressure", "headroom")
    block = chain.front(env={}, label="t", argv=["x"], audit=lambda line: True, say=lambda text: None)
    assert (block.gate, block.memory) == ("pressure", True)


def test_the_block_file_goes_when_the_block_is_no_longer_for_memory(lock_dir):
    machine = Machine(FULL)
    err, result = io.StringIO(), []
    going = threading.Thread(target=lambda: result.append(run(
        lock_dir, err, gates=waiting(machine), timeout_min=0.05)), daemon=True)
    going.start()
    path = Path(lg.block_path(lock_dir))
    assert wait_for(path.exists)
    machine.readings = [DISK]
    assert wait_for(lambda: not path.exists(), timeout=2)
    machine.readings = [FINE]
    going.join(timeout=30)
    assert result == [0], err.getvalue()


# --- what was not measured is said -----------------------------------------------------------------------------------

def test_a_passing_verdict_names_what_it_did_not_measure():
    conf = {"free_pct": 10, "disk_pct": 3, "disk_min_gib": 16}
    got = lg.pressure(FINE._replace(disk_free=None, problems=("free space of /x not read: gone",)), conf)
    assert got.line == "pressure OK — free 60%, disk ? — UNMEASURED (free space of /x not read: gone)"
    got = lg.pressure(FINE._replace(free_pct=None, available=None, problems=("no memory_pressure",)), conf, 999999)
    assert not got.block and got.line.endswith("UNMEASURED (no memory_pressure)")


# --- command gates ---------------------------------------------------------------------------------------------------

def before(chain):
    return chain.before_queue(env=clean_env(), label="t", argv=["x"], audit=lambda line: True, say=lambda text: None)


def test_a_command_gate_that_leaves_a_child_behind_still_refuses():
    code = ("import subprocess, sys; "
            "subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(4)']); sys.exit(3)")
    chain = gates(Machine(FINE), [{"command": [PY, "-c", code]}], command_timeout_s=2)
    assert before(chain) == 3


def test_a_command_gate_path_may_start_at_home(tmp_path, monkeypatch):
    script = tmp_path / "check"
    script.write_text("#!/bin/sh\nexit 5\n")
    script.chmod(0o755)
    monkeypatch.setenv("HOME", str(tmp_path))
    assert before(gates(Machine(FINE), [{"command": ["~/check"]}])) == 5


# --- signals ---------------------------------------------------------------------------------------------------------

def cli(tmp_path, lock_dir, lanes):
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'[lanes]\nlock_dir = "{lock_dir}"\n{lanes}')
    env = {**clean_env(), "PYTHONPATH": LIB, "HERDR_KIT_CONFIG": str(cfg), "HOME": str(tmp_path)}
    command = [PY, "-m", "herdr_kit", "lanes", "run", "--", PY, "-c", "pass"]
    return subprocess.Popen(command, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def test_a_signal_during_a_command_gate_exits_130(tmp_path, lock_dir):
    started = tmp_path / "gate-started"
    code = f"import time; open({str(started)!r}, 'w').close(); time.sleep(30)"
    proc = cli(tmp_path, lock_dir, f'gates = [{{ command = ["{PY}", "-c", "{code.replace(chr(34), chr(39))}"] }}]\n')
    assert wait_for(started.exists)
    proc.send_signal(signal.SIGINT)
    _, err = proc.communicate(timeout=30)
    assert proc.returncode == 130 and "Traceback" not in err and "did not run" in err


def test_a_signal_while_blocked_exits_130_without_the_lock(tmp_path, lock_dir):
    proc = cli(tmp_path, lock_dir, 'gates = ["pressure"]\n[lanes.pressure]\ndisk_min_gib = 1000000\n'
                                   'on_block = "wait"\n')
    assert "BLOCKED" in proc.stderr.readline()
    proc.send_signal(signal.SIGTERM)
    _, err = proc.communicate(timeout=30)
    assert proc.returncode == 130 and "WITHOUT touching" in err
    assert not Path(lock_dir, "heavy-lane.lock").exists()
