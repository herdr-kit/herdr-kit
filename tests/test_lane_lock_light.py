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
