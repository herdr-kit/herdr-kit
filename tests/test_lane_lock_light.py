# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The light lane: N slots under `<lock_dir>/heavy-lane.light/slot-N`, a pool apart from the exclusive lock."""
import json
import os
import subprocess
import sys

import pytest

from herdr_kit import lane_lock as ll


def acquire(lock_dir, pid, slots=2, **kw):
    return ll.try_acquire_light(str(lock_dir), slots, pid=pid, cwd=str(lock_dir), argv=["x"], owner=f"o{pid}", **kw)


@pytest.fixture
def lock_dir(tmp_path):
    return tmp_path / "lanes"


@pytest.fixture
def live_pids():
    """Two live helper processes: pids that pass `holder_alive`."""
    procs = [subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]) for _ in range(3)]
    yield [p.pid for p in procs]
    for p in procs:
        p.kill()
        p.wait()


def dead_pid():
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


def test_light_slots_are_taken_in_order(lock_dir, live_pids):
    assert acquire(lock_dir, live_pids[0]) == 0
    assert acquire(lock_dir, live_pids[1]) == 1
    assert acquire(lock_dir, live_pids[2]) is None
    for n in (0, 1):
        owner = json.loads((lock_dir / "heavy-lane.light" / f"slot-{n}" / "owner.json").read_text())
        assert owner["slot"] == n and owner["pid"] == live_pids[n]


def test_light_and_heavy_are_separate_pools(lock_dir, live_pids):
    assert ll.try_acquire(str(lock_dir), pid=live_pids[0], cwd=str(lock_dir), argv=["x"], owner="h")
    assert acquire(lock_dir, live_pids[1]) == 0
    other = lock_dir.parent / "other"
    assert acquire(other, live_pids[1]) == 0
    assert ll.try_acquire(str(other), pid=live_pids[2], cwd=str(other), argv=["x"], owner="h2")


def test_dead_light_holder_is_reaped(lock_dir, live_pids):
    gone = dead_pid()
    assert acquire(lock_dir, gone) == 0
    assert acquire(lock_dir, live_pids[0]) == 0           # the dead holder's slot is taken over
    log = (lock_dir / "lane-audit.log").read_text()
    assert log.count("event=REAPED") == 1 and "lane=light" in log


def test_young_ownerless_slot_is_skipped_not_reaped(lock_dir, live_pids):
    slot0 = lock_dir / "heavy-lane.light" / "slot-0"
    slot0.mkdir(parents=True)
    now = os.stat(slot0).st_mtime
    assert acquire(lock_dir, live_pids[0], clock=lambda: now + 1) == 1
    assert acquire(lock_dir, live_pids[1], clock=lambda: now + 31) == 0


def test_light_release_is_only_the_holders(lock_dir, live_pids):
    assert acquire(lock_dir, live_pids[0]) == 0
    lane = ll.light_lane(str(lock_dir), 0)
    assert ll.release(lane, live_pids[1]) is False
    assert os.path.isdir(lane.lock)
    assert ll.release(lane, live_pids[0]) is True
    assert not os.path.exists(lane.lock)


def test_light_owners_reports_free_and_dead_as_none(lock_dir, live_pids):
    assert acquire(lock_dir, live_pids[0], slots=3) == 0
    assert acquire(lock_dir, dead_pid(), slots=3) == 1
    owners = ll.light_owners(str(lock_dir), 3)
    assert owners[0]["pid"] == live_pids[0] and owners[1] is None and owners[2] is None


def test_lanes_name_their_paths(lock_dir):
    heavy, light = ll.heavy_lane(str(lock_dir)), ll.light_lane(str(lock_dir), 1)
    assert heavy.lock == str(lock_dir / "heavy-lane.lock") and heavy.mutex == str(lock_dir / "heavy-lane.reclaim")
    assert light.lock == str(lock_dir / "heavy-lane.light" / "slot-1")
    assert light.mutex == str(lock_dir / "heavy-lane.light" / "slot-1.reclaim")
    assert light.root == str(lock_dir) and light.kind == "light" and light.slot == 1


# --- `run --lane light` ------------------------------------------------------------------------------------------------

import io  # noqa: E402
import time  # noqa: E402

PY = sys.executable


def run_light(lock_dir, argv, label="t", **kw):
    err = io.StringIO()
    kw.setdefault("poll_s", 0.05)
    if "env" in kw:
        kw["env"] = {**os.environ, **kw["env"]}
    rc = ll.run(argv, lock_dir=str(lock_dir), label=label, err=err, lane="light", **kw)
    return rc, err.getvalue()


def sleeper():
    return subprocess.Popen([PY, "-c", "import time; time.sleep(30)"])


def hold_slots(lock_dir, slots):
    procs = [sleeper() for _ in range(slots)]
    for p in procs:
        assert acquire(lock_dir, p.pid, slots=slots) is not None
    return procs


def stop(procs):
    for p in procs:
        p.kill()
        p.wait()


def test_light_runs_while_heavy_is_held_and_reverse(lock_dir):
    holder = sleeper()
    assert ll.try_acquire(str(lock_dir), pid=holder.pid, cwd="/", argv=["x"], owner="h")
    try:
        rc, err = run_light(lock_dir, [PY, "-c", "pass"])
        assert rc == 0 and "ACQUIRED light slot 0" in err and "RELEASED" in err
    finally:
        stop([holder])
    slots = hold_slots(lock_dir, 2)
    try:
        err = io.StringIO()
        rc = ll.run([PY, "-c", "pass"], lock_dir=str(lock_dir), label="t", err=err, poll_s=0.05)
        assert rc == 0 and "ACQUIRED by pid" in err.getvalue()
    finally:
        stop(slots)


def test_light_third_waits_for_a_slot(lock_dir):
    slots = hold_slots(lock_dir, 1)
    err = io.StringIO()

    def sleep(seconds):     # the slot is freed once the waiter has said it queued, however slow the machine is
        if "QUEUED" in err.getvalue():
            stop(slots)
        time.sleep(seconds)

    try:
        rc = ll.run([PY, "-c", "pass"], lock_dir=str(lock_dir), label="t", err=err, lane="light", light_slots=1,
                    poll_s=0.05, sleep=sleep, timeout_min=1.0)
    finally:
        stop(slots)
    out = err.getvalue()
    assert rc == 0, out
    assert "QUEUED" in out and "light slot" in out and "ACQUIRED light slot 0" in out


def test_two_light_slots_run_two_at_once(lock_dir, tmp_path):
    out = tmp_path / "times.txt"
    code = f"import time; open({str(out)!r}, 'a').write(str(time.time()) + '\\n'); time.sleep(1.0)"
    drivers = []
    for i in range(3):
        script = tmp_path / f"d{i}.py"
        script.write_text(
            f"import sys\nsys.path.insert(0, {str(__import__('pathlib').Path(ll.__file__).parents[1])!r})\n"
            f"from herdr_kit import lane_lock as ll\n"
            f"sys.exit(ll.run([{PY!r}, '-c', {code!r}], lock_dir={str(lock_dir)!r}, label='l{i}', poll_s=0.05, "
            f"lane='light', light_slots=2))\n")
        drivers.append(subprocess.Popen([PY, str(script)], stderr=subprocess.DEVNULL))
    assert [d.wait(timeout=30) for d in drivers] == [0, 0, 0]
    starts = sorted(float(x) for x in out.read_text().split())
    assert starts[1] - starts[0] < 0.8 and starts[2] - starts[0] >= 0.9     # two at once, the third waited


def test_light_stale_held_env_does_not_skip_the_queue(lock_dir):
    slots = hold_slots(lock_dir, 1)
    try:
        rc, err = run_light(lock_dir, [PY, "-c", "pass"], light_slots=1, timeout_min=0.03,
                            env={ll.LIGHT_HELD_ENV: "999999"})
        assert rc == 2 and "QUEUED" in err
    finally:
        stop(slots)


def test_light_nested_runs_at_once(lock_dir):
    slots = hold_slots(lock_dir, 1)
    try:
        rc, err = run_light(lock_dir, [PY, "-c", "pass"], light_slots=1, env={ll.LIGHT_HELD_ENV: str(slots[0].pid)})
        assert rc == 0 and "ACQUIRED" not in err
    finally:
        stop(slots)


def test_light_held_env_names_from_config_count(lock_dir):
    rc, err = run_light(lock_dir, [PY, "-c", "pass"], light_held_env=("MY_LIGHT",), env={"MY_LIGHT": "yes"})
    assert rc == 0 and "ACQUIRED" not in err           # a non-numeric value is taken as "inside a slot"


def test_light_child_env(lock_dir, tmp_path):
    out = tmp_path / "env.txt"
    code = (f"import os; open({str(out)!r}, 'w').write(' '.join(os.environ.get(k) or '-' for k in "
            "('HK_LANE_LIGHT_HELD', 'HK_LANE_HELD', 'MY_LIGHT', 'MISE_TASK_PGID_MANAGED')))")
    rc, _ = run_light(lock_dir, [PY, "-c", code], light_held_env=("MY_LIGHT",), env={"HK_LANE_HELD": ""})
    assert rc == 0 and out.read_text() == f"{os.getpid()} - {os.getpid()} 1"


def test_stall_record_names_the_lane(lock_dir):
    rc, _ = run_light(lock_dir, [PY, "-c", "pass"])
    assert rc == 0
    [line] = (lock_dir / "lane-audit.log").read_text().splitlines()
    assert line.endswith("lane=light") and not os.path.exists(ll.light_lane(str(lock_dir), 0).lock)
