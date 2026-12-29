# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The tickets of the lane lock: order, who is skipped, what is removed (`lane_queue.py`)."""
import json
import os
import shutil
import stat
import subprocess
import sys
import time
from pathlib import Path

import pytest

from herdr_kit import lane_lock as ll
from herdr_kit import lane_queue as lq

PREFIXES = ("priority:",)
T = 0.0      # the start of the running test (`now`): waiting times and the pid-reuse check are measured against it


@pytest.fixture(autouse=True)
def now():
    global T
    T = time.time()


@pytest.fixture
def lock_dir(tmp_path):
    return str(tmp_path / "lanes")


@pytest.fixture
def pids():
    """Three live helper processes."""
    procs = [subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"]) for _ in range(3)]
    yield [p.pid for p in procs]
    for p in procs:
        p.kill()
        p.wait()


def dead_pid():
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


class Clock:
    def __init__(self, now=0.0):
        self.now = now

    def __call__(self):
        return self.now


def queue(lock_dir, pid, owner="o", *, since, mono=None, **kw):
    """A joined queue of a waiter that arrived at wall time `since`."""
    wall = Clock(T + since)
    q = lq.Queue(lock_dir, pid=pid, owner=owner, cwd="/w", argv=["cmd"], clock=wall,
                 monotonic=mono or Clock(), **kw)
    assert q.join()
    q.wall = wall
    return q


def names(q, prefixes=PREFIXES, max_min=45):
    return [t.owner for t in q.ordered(prefixes, max_min)]


def test_tickets_order_by_arrival(lock_dir, pids):
    b = queue(lock_dir, pids[1], "b", since=2000.0)
    a = queue(lock_dir, pids[0], "a", since=1000.0)
    assert names(b) == ["a", "b"]
    assert a.position(PREFIXES, 45) == 1 and b.position(PREFIXES, 45) == 2


def test_each_lane_class_has_its_own_queue(lock_dir, pids):
    heavy = queue(lock_dir, pids[0], "h", since=1000.0)
    light = queue(lock_dir, pids[1], "l", since=2000.0, lane="light")
    assert light.position(PREFIXES, 45) == 1 and names(heavy) == ["h"]
    assert Path(lq.queue_dir(lock_dir, "heavy")).name == "heavy-lane.queue"
    assert Path(lq.queue_dir(lock_dir, "light")).name == "heavy-lane.light.queue"


def test_dead_ticket_is_removed(lock_dir, pids):
    gone = queue(lock_dir, dead_pid(), "gone", since=1000.0)
    a = queue(lock_dir, pids[0], "a", since=2000.0)
    assert names(a) == ["a"]
    assert not os.path.exists(gone.path)


def test_untouched_ticket_is_skipped_only_after_the_reader_watched_it(lock_dir, pids):
    front = queue(lock_dir, pids[0], "stopped", since=1000.0)
    mono = Clock(10.0)
    a = queue(lock_dir, pids[1], "a", since=2000.0, mono=mono)
    a.wall.now += 86400                       # the machine slept: the wall clock jumped, nothing was watched
    assert names(a) == ["stopped", "a"]
    mono.now += lq.STALE_S - 1
    assert names(a) == ["stopped", "a"]
    mono.now += 2
    assert names(a) == ["a"] and a.position(PREFIXES, 45) == 1
    assert os.path.exists(front.path)         # skipped, never removed
    assert front.pid in [t.pid for t in a.tickets()]
    os.utime(front.path, ns=(1, 1))           # it wakes and touches its ticket
    assert names(a) == ["stopped", "a"]


def test_a_reader_never_skips_its_own_ticket(lock_dir, pids):
    mono = Clock()
    a = queue(lock_dir, pids[0], "a", since=1000.0, mono=mono)
    a.ordered(PREFIXES, 45)
    mono.now += lq.STALE_S * 3
    assert a.position(PREFIXES, 45) == 1


def test_priority_goes_first_but_not_past_an_aged_ticket(lock_dir, pids):
    old = queue(lock_dir, pids[0], "old", since=1000.0)
    young = queue(lock_dir, pids[1], "young", since=1000.0 + 44 * 60)
    prio = queue(lock_dir, pids[2], "priority:x", since=1000.0 + 45 * 60)
    prio.wall.now = T + 1000.0 + 46 * 60      # `old` has waited 46 min, `young` 2 min
    assert names(prio) == ["old", "priority:x", "young"]
    assert {old.pid, young.pid} <= {t.pid for t in prio.tickets()}


def test_zero_yield_means_arrival_order(lock_dir, pids):
    queue(lock_dir, pids[0], "a", since=1000.0)
    prio = queue(lock_dir, pids[1], "priority:x", since=1001.0)
    assert names(prio, max_min=0) == ["a", "priority:x"]


def test_vanished_ticket_is_rewritten_with_the_same_name(lock_dir, pids):
    a = queue(lock_dir, pids[0], "a", since=1000.0)
    before = a.path
    os.remove(before)
    a.wall.now += 5000.0
    a.beat()
    assert os.path.exists(before) and a.position(PREFIXES, 45) == 1


def test_beat_touches_the_ticket(lock_dir, pids):
    a = queue(lock_dir, pids[0], "a", since=1000.0)
    os.utime(a.path, ns=(1, 1))
    a.beat()
    assert os.stat(a.path).st_mtime_ns > 1


def test_leave_removes_only_its_own_ticket(lock_dir, pids):
    a = queue(lock_dir, pids[0], "a", since=1000.0)
    b = queue(lock_dir, pids[1], "b", since=2000.0)
    a.leave()
    a.leave()
    assert names(b) == ["b"]


def test_unusable_directory_is_false_not_an_exception(lock_dir, pids):
    os.makedirs(lock_dir)
    Path(lq.queue_dir(lock_dir, "heavy")).write_text("a file where the queue should be")
    q = lq.Queue(lock_dir, pid=pids[0], owner="a", cwd="/w", argv=["x"])
    assert q.join() is False
    q.beat()
    assert q.tickets() == [] and q.position(PREFIXES, 45) == 0
    q.leave()


def test_foreign_file_in_the_queue_is_ignored(lock_dir, pids):
    a = queue(lock_dir, pids[0], "a", since=1000.0)
    folder = Path(lq.queue_dir(lock_dir, "heavy"))
    (folder / "notes.txt").write_text("x")
    (folder / "junk.json").write_text("x")
    (folder / lq.ticket_name(T + 500.0, pids[1])).write_text("{half")      # torn: the pid comes from the name
    assert names(a) == ["?", "a"]
    assert (folder / "junk.json").exists()


def test_ticket_is_private_and_carries_no_environment(lock_dir, pids):
    a = queue(lock_dir, pids[0], "a", since=1000.0)
    assert stat.S_IMODE(os.stat(a.path).st_mode) == 0o600
    assert set(json.loads(Path(a.path).read_text())) == {"pid", "owner", "cwd", "argv", "since"}
    assert Path(a.path).name == f"{int((T + 1000.0) * 1000):015d}-{pids[0]}.json"


def test_status_lists_each_queue_in_lane_order_and_keeps_the_last_line(lock_dir, pids):
    queue(lock_dir, pids[0], "a", since=0.0)
    queue(lock_dir, pids[1], "priority:x", since=540.0)
    queue(lock_dir, pids[2], "b", since=599.0, lane="light")
    gone = queue(lock_dir, dead_pid(), "gone", since=1.0)
    assert lq.status_lines(lock_dir, PREFIXES, 45, clock=lambda: T + 600.0) == [
        f"queue heavy #1: 'priority:x' (pid {pids[1]}, waiting 1 min)",
        f"queue heavy #2: 'a' (pid {pids[0]}, waiting 10 min)",
        f"queue light #1: 'b' (pid {pids[2]}, waiting 0 min)"]
    lines = ll.status_lines(lock_dir, priority_prefixes=PREFIXES)
    assert len([x for x in lines if x.startswith("queue ")]) == 3
    assert lines[-1] == "exclusive: free; light: 0/2"
    assert not os.path.exists(gone.path)


def test_a_reused_pid_ticket_is_removed_at_first_sight(lock_dir, pids):
    gone = queue(lock_dir, pids[0], "gone", since=-3600.0)      # arrived an hour before this process started
    a = queue(lock_dir, pids[1], "a", since=1000.0)
    assert names(a) == ["a"] and not os.path.exists(gone.path)


def test_ps_is_asked_at_first_sight_and_once_when_a_ticket_goes_stale(lock_dir, pids, monkeypatch):
    asked = []
    monkeypatch.setattr(ll, "holder_alive", lambda owner, **kw: asked.append(owner["pid"]) or True)
    queue(lock_dir, pids[0], "stopped", since=1000.0)
    mono = Clock()
    a = queue(lock_dir, pids[1], "a", since=2000.0, mono=mono)
    for _ in range(5):
        a.ordered(PREFIXES, 45)
        mono.now += lq.STALE_S
    assert asked == [pids[0], pids[0]]


def test_status_drops_a_reused_pid_ticket(lock_dir, pids):
    gone = queue(lock_dir, pids[0], "gone", since=-3600.0)
    queue(lock_dir, pids[1], "a", since=1000.0)
    lines = lq.status_lines(lock_dir, PREFIXES, 45)
    assert len(lines) == 1 and "'a'" in lines[0] and not os.path.exists(gone.path)


def test_a_file_that_cannot_be_looked_at_or_dated_is_ignored(lock_dir, pids):
    a = queue(lock_dir, pids[0], "a", since=1000.0)
    folder = Path(lq.queue_dir(lock_dir, "heavy"))
    loop = folder / lq.ticket_name(T, pids[1])
    loop.symlink_to(loop.name)                                   # stat fails with ELOOP, not "not found"
    (folder / f"999999999999999-{pids[2]}.json").write_text("{}")
    assert [t.name for t in lq.read_tickets(str(folder))] == [a.name]
    assert names(a) == ["a"]


def test_a_removed_queue_directory_is_made_again_at_the_next_beat(lock_dir, pids):
    a = queue(lock_dir, pids[0], "a", since=1000.0)
    shutil.rmtree(a.folder)
    a.beat()
    assert a.position(PREFIXES, 45) == 1
