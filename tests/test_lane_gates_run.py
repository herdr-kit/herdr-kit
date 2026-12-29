# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`lane_lock.run` with gates: real processes and a real lock directory; only the reading of the machine is given."""
import io
import json
import os
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from herdr_kit import config
from herdr_kit import lane_gates as lg
from herdr_kit import lane_lock as ll
from herdr_kit import lane_queue as lq

LIB = str(Path(__file__).resolve().parents[1] / "lib")
PY = sys.executable
GIB = 1024 ** 3
FINE = lg.Sample(60.0, 40 * GIB, 8 * GIB, 1 * GIB, 200 * GIB, 1000 * GIB, "/v", ())
FULL = lg.Sample(5.0, 1 * GIB, 8 * GIB, int(7.9 * GIB), 200 * GIB, 1000 * GIB, "/v", ())


@pytest.fixture
def lock_dir(tmp_path):
    return str(tmp_path / "lanes")


class Machine:
    """A reading of the machine a test can change while a run waits."""

    def __init__(self, reading):
        self.reading, self.reads = reading, 0

    def __call__(self, volume):
        self.reads += 1
        return self.reading


def gates(machine, names=("pressure",), **tables):
    errors = []
    lanes = config.load_lanes({"lanes": {"gates": list(names), **tables}}, errors)
    assert errors == []
    return lg.Gates(lanes, measure=machine)


def clean_env(extra=()):
    env = {k: v for k, v in os.environ.items() if not k.startswith("HK_LANE")}
    env.update(dict(extra))
    return env


def run(lock_dir, argv, label="t", **kw):
    err = io.StringIO()
    kw.setdefault("poll_s", 0.05)
    kw["env"] = clean_env(kw.get("env", ()))
    rc = ll.run(argv, lock_dir=lock_dir, label=label, err=err, **kw)
    return rc, err.getvalue()


def marker(tmp_path):
    path = tmp_path / "ran"
    return path, [PY, "-c", f"open({str(path)!r}, 'w').close()"]


def cli(tmp_path, lock_dir, *args, lanes=""):
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'[lanes]\nlock_dir = "{lock_dir}"\n{lanes}')
    env = clean_env({"PYTHONPATH": LIB, "HERDR_KIT_CONFIG": str(cfg), "HOME": str(tmp_path)})
    command = [PY, "-m", "herdr_kit", "lanes", *args]
    return subprocess.run(command, env=env, capture_output=True, text=True, timeout=60)


def test_refused_before_the_queue(lock_dir, tmp_path):
    ran, argv = marker(tmp_path)
    rc, err = run(lock_dir, argv, gates=gates(Machine(FULL)))
    assert rc == 2 and not ran.exists()
    assert "pressure FLOOR" in err and "exit 2 (the lane did not run)" in err
    assert "QUEUED" not in err
    assert not Path(lock_dir, "heavy-lane.lock").exists() and not Path(lock_dir, "heavy-lane.queue").exists()


def test_passing_gates_run_the_command(lock_dir, tmp_path):
    ran, argv = marker(tmp_path)
    rc, err = run(lock_dir, argv, gates=gates(Machine(FINE), ("headroom", "pressure")))
    assert rc == 0 and ran.exists() and "pressure OK" in err


def test_the_declared_need_reaches_the_gate(lock_dir, tmp_path):
    ran, argv = marker(tmp_path)
    rc, err = run(lock_dir, argv, gates=gates(Machine(FINE)), min_free_mb=50 * 1024)
    assert rc == 2 and not ran.exists() and "declared need" in err


def test_light_and_nested_runs_skip_the_gates(lock_dir, tmp_path):
    ran, argv = marker(tmp_path)
    machine = Machine(FULL)
    assert run(lock_dir, argv, gates=gates(machine), lane="light")[0] == 0
    assert run(lock_dir, argv, gates=gates(machine), env={"HK_LANE_HELD": "yes"})[0] == 0
    assert machine.reads == 0 and ran.exists()


def test_a_light_run_upgraded_by_a_heavy_pattern_is_gated(lock_dir, tmp_path):
    ran, argv = marker(tmp_path)
    rc, _ = run(lock_dir, argv, gates=gates(Machine(FULL)), lane="light", heavy_patterns=("open",))
    assert rc == 2 and not ran.exists()


def test_cli_rejects_a_need_that_is_not_positive(tmp_path, lock_dir):
    got = cli(tmp_path, lock_dir, "run", "--min-free-mb", "0", "--", "true")
    assert got.returncode == 2 and "--min-free-mb must be" in got.stderr


def test_cli_applies_the_configured_gates(tmp_path, lock_dir):
    ran, argv = marker(tmp_path)
    gate = f'gates = [{{ command = ["{PY}", "-c", "raise SystemExit(9)"] }}]\n'
    got = cli(tmp_path, lock_dir, "run", "--", *argv, lanes=gate)
    assert got.returncode == 9 and not ran.exists()


# --- waiting at the front --------------------------------------------------------------------------------------------

WAIT = {"on_block": "wait"}


def waiting(machine, name="pressure", **table):
    return gates(machine, (name,), **{name: {**WAIT, **table}})


def block_file(lock_dir):
    return Path(lock_dir, "heavy-lane.blocked.json")


class InThread:
    """A run beside the test, which changes the machine while it waits (no signal handlers off the main thread)."""

    def __init__(self, lock_dir, argv, **kw):
        self.err, self.rc = io.StringIO(), None
        kw.setdefault("poll_s", 0.05)
        kw.setdefault("recheck_s", 0.05)
        kw.setdefault("label", "t")
        kw["env"] = clean_env(kw.get("env", ()))
        self.thread = threading.Thread(target=self._go, args=(argv, lock_dir, kw), daemon=True)
        self.thread.start()

    def _go(self, argv, lock_dir, kw):
        self.rc = ll.run(argv, lock_dir=lock_dir, err=self.err, **kw)

    def join(self):
        self.thread.join(timeout=30)
        assert not self.thread.is_alive(), self.err.getvalue()
        return self.rc, self.err.getvalue()


def wait_for(cond, timeout=20.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def test_a_blocked_run_keeps_its_place_and_runs_when_the_gate_passes(lock_dir, tmp_path):
    ran, argv = marker(tmp_path)
    machine = Machine(FULL)
    going = InThread(lock_dir, argv, gates=waiting(machine))
    assert wait_for(block_file(lock_dir).exists)
    assert not ran.exists() and not Path(lock_dir, "heavy-lane.lock").exists()
    assert [t.owner for t in lq.read_tickets(lq.queue_dir(lock_dir, "heavy"))] == ["t"]
    assert json.loads(block_file(lock_dir).read_text())["owner"] == "t"
    machine.reading = FINE
    rc, err = going.join()
    assert rc == 0 and ran.exists()
    assert "BLOCKED — pressure FLOOR" in err and "the gates pass" in err
    assert not block_file(lock_dir).exists()


@pytest.mark.parametrize("name, status", [("pressure", 2), ("headroom", 4)])
def test_a_run_blocked_until_its_timeout_exits_with_the_gates_status(lock_dir, tmp_path, name, status):
    ran, argv = marker(tmp_path)
    rc, err = run(lock_dir, argv, gates=waiting(Machine(FULL), name), timeout_min=0.005, recheck_s=0.05)
    assert rc == status and not ran.exists()
    assert "TIMEOUT" in err and "blocked by a gate" in err
    assert not Path(lock_dir, "heavy-lane.lock").exists()


@pytest.mark.parametrize("kw", [{"idle_s": 0.1}, {"quiet_s": 0.1}])
def test_the_ways_past_the_queue_order_also_pass_the_gate(lock_dir, tmp_path, kw):
    ran, argv = marker(tmp_path)
    ahead = lq.Queue(lock_dir, "heavy", pid=os.getppid(), owner="front", cwd="/", argv=["x"],
                     clock=lambda: time.time() - 1)
    assert ahead.join()
    rc, _ = run(lock_dir, argv, gates=waiting(Machine(FULL)), timeout_min=0.02, recheck_s=0.05, **kw)
    assert rc == 2 and not ran.exists()


def test_a_disk_floor_blocks_without_pausing_the_light_lane(lock_dir, tmp_path):
    ran, argv = marker(tmp_path)
    short = FINE._replace(disk_free=1 * GIB)
    going = InThread(lock_dir, argv, gates=waiting(Machine(short)), timeout_min=0.02)
    assert wait_for(lambda: "BLOCKED" in going.err.getvalue())
    assert not block_file(lock_dir).exists()
    assert going.join()[0] == 2


def test_a_block_that_cannot_be_waited_out_stops_the_run_at_once(lock_dir, tmp_path):
    ran, argv = marker(tmp_path)
    Path(ll.audit_path(lock_dir)).mkdir(parents=True)      # the override cannot be recorded
    started = time.monotonic()
    rc, err = run(lock_dir, argv, gates=waiting(Machine(FULL), "headroom"), env={"HK_LANE_OVERRIDE": "1"},
                  timeout_min=5)
    assert rc == 2 and not ran.exists() and time.monotonic() - started < 30
    assert "could not be recorded" in err


def test_the_block_keeps_its_start_while_it_is_touched(lock_dir):
    lg.write_block(lock_dir, pid=1, owner="a", reason="r", clock=lambda: 1000.0)
    os.utime(block_file(lock_dir), (1010.0, 1010.0))
    lg.write_block(lock_dir, pid=2, owner="b", reason="r2", clock=lambda: 1100.0)
    assert lg.read_block(lock_dir) == {"since": 1000.0, "pid": 2, "owner": "b", "reason": "r2"}
    os.utime(block_file(lock_dir), (1100.0, 1100.0))
    lg.write_block(lock_dir, pid=3, owner="c", reason="r3", clock=lambda: 1300.0)    # left over for 200 s
    assert lg.read_block(lock_dir)["since"] == 1300.0
    lg.clear_block(lock_dir)
    assert lg.read_block(lock_dir) is None
    lg.clear_block(lock_dir)


def test_the_light_lane_pauses_only_for_a_live_recent_block(lock_dir):
    now, ticks = [2000.0], [0.0]
    watch = lg.BlockWatch(lock_dir, 45, clock=lambda: now[0], monotonic=lambda: ticks[0])
    assert watch.paused() is None
    lg.write_block(lock_dir, pid=os.getpid(), owner="a", reason="r", clock=lambda: 2000.0)
    assert watch.paused()["owner"] == "a"
    ticks[0] = 119.0
    assert watch.paused()
    ticks[0] = 120.0                                            # untouched by the reader's own clock
    assert watch.paused() is None
    os.utime(block_file(lock_dir), (3000.0, 3000.0))           # touched again
    assert watch.paused()
    now[0] = 2000.0 + 45 * 60                                    # the pause has lasted long enough
    assert watch.paused() is None
    assert lg.BlockWatch(lock_dir, 0, clock=lambda: 2000.0).paused() is None
    Path(lock_dir, "heavy-lane.lock").mkdir()
    now[0] = 2000.0
    assert watch.paused() is None                                # the lane is held: nothing waits for memory


def test_a_light_run_waits_while_the_front_heavy_run_waits_for_memory(lock_dir, tmp_path):
    ran, argv = marker(tmp_path)
    lg.write_block(lock_dir, pid=os.getpid(), owner="big", reason="pressure FLOOR", clock=time.time)
    rc, err = run(lock_dir, argv, lane="light", timeout_min=0.01)
    assert rc == 2 and not ran.exists()
    assert "big" in err and "waits for memory" in err
    lg.clear_block(lock_dir)
    assert run(lock_dir, argv, lane="light")[0] == 0 and ran.exists()


def test_cli_status_shows_the_verdicts_above_its_last_line(tmp_path, lock_dir):
    got = cli(tmp_path, lock_dir, "status")
    lines = got.stdout.splitlines()
    assert got.returncode == 0 and lines[-1] == "exclusive: free; light: 0/2"
    assert [x.split()[1] for x in lines if x.startswith("gate ")] == ["headroom", "pressure"]
