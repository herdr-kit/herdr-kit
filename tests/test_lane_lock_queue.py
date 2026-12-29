# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`lane_lock.run` takes the lane in arrival order: real waiter processes on a temporary lock directory."""
import io
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest

from herdr_kit import lane_lock as ll
from herdr_kit import lane_queue as lq

from test_lane_lock_run import driver, live_holder, run, wait_for

PY = sys.executable
FAST = "stale_s=0.5"


@pytest.fixture
def lock_dir(tmp_path):
    return str(tmp_path / "lanes")


@pytest.fixture
def procs():
    """Everything a test starts is stopped at its end."""
    started = []
    yield started
    for p in started:
        if p.poll() is None:
            p.send_signal(signal.SIGCONT)
            p.kill()
        p.wait()


def appends(out, letter):
    return [PY, "-c", f"open({str(out)!r}, 'a').write({letter!r})"]


def tickets(lock_dir, lane="heavy"):
    return sorted(lq.read_tickets(lq.queue_dir(lock_dir, lane)), key=lambda t: t.name)


def queued(lock_dir, label, lane="heavy"):
    """True once the waiter `label` holds a ticket (a loaded machine can take long to start a process)."""
    return wait_for(lambda: any(t.owner == label for t in tickets(lock_dir, lane)), timeout=60)


def ahead(lock_dir, pid, lane="heavy"):
    """A ticket named `front` that arrived clearly first: two made in the same millisecond are ordered by pid, and the
    test process would then sort ahead of its own child."""
    front = lq.Queue(lock_dir, lane, pid=pid, owner="front", cwd="/", argv=["x"], clock=lambda: time.time() - 1)
    assert front.join()
    return front


def start(procs, tmp_path, lock_dir, argv, label, extra):
    p = driver(tmp_path, lock_dir, argv, label=label, extra=extra)
    procs.append(p)
    assert queued(lock_dir, label, "light" if "lane='light'" in extra else "heavy")
    return p


def test_first_to_arrive_runs_first_although_the_second_polls_faster(lock_dir, tmp_path, procs):
    holder = live_holder(lock_dir, tmp_path)
    procs.append(holder)
    out = tmp_path / "order.txt"
    a = driver(tmp_path, lock_dir, appends(out, "A"), label="a", extra="sleep=lambda s: __import__('time').sleep(0.4)")
    procs.append(a)
    assert queued(lock_dir, "a")
    b = start(procs, tmp_path, lock_dir, appends(out, "B"), "b", "")
    time.sleep(0.3)
    holder.kill()
    holder.wait()
    assert a.wait(timeout=30) == 0 and b.wait(timeout=30) == 0
    assert out.read_text() == "AB"


def test_killed_front_waiter_does_not_block(lock_dir, tmp_path, procs):
    holder = live_holder(lock_dir, tmp_path)
    procs.append(holder)
    out = tmp_path / "order.txt"
    a = start(procs, tmp_path, lock_dir, appends(out, "A"), "a", "")
    b = start(procs, tmp_path, lock_dir, appends(out, "B"), "b", "")
    a.kill()
    a.wait()
    holder.kill()
    holder.wait()
    assert b.wait(timeout=30) == 0 and out.read_text() == "B"
    assert tickets(lock_dir) == []


def test_stopped_front_waiter_is_skipped_and_keeps_its_ticket(lock_dir, tmp_path, procs):
    holder = live_holder(lock_dir, tmp_path)
    procs.append(holder)
    out = tmp_path / "order.txt"
    a = start(procs, tmp_path, lock_dir, appends(out, "A"), "a", FAST)
    b = start(procs, tmp_path, lock_dir, appends(out, "B"), "b", FAST)
    os.kill(a.pid, signal.SIGSTOP)
    holder.kill()
    holder.wait()
    assert b.wait(timeout=30) == 0 and out.read_text() == "B"
    assert [t.owner for t in tickets(lock_dir)] == ["a"]
    os.kill(a.pid, signal.SIGCONT)
    assert a.wait(timeout=30) == 0 and out.read_text() == "BA"


def test_marker_of_a_queued_waiter_does_not_leave_the_lane_idle(lock_dir, tmp_path, procs):
    """An aged ticket is ahead of a priority waiter: it must not stand aside for that waiter's marker."""
    holder = live_holder(lock_dir, tmp_path)
    procs.append(holder)
    out, flag = tmp_path / "order.txt", tmp_path / "joined"
    bound = "yield_max_min=1, priority_prefixes=('priority:',)"
    # once the normal waiter's ticket is written, every clock is two minutes on: the ticket is aged (a ticket dated
    # before its process started would read as a reused pid)
    late = f"clock=lambda: __import__('time').time() + (120 if __import__('os').path.exists({str(flag)!r}) else 0)"
    aged = driver(tmp_path, lock_dir, appends(out, "N"), label="normal", timeout_min=10, extra=f"{bound}, {late}")
    procs.append(aged)
    assert queued(lock_dir, "normal")
    flag.touch()
    prio = start(procs, tmp_path, lock_dir, appends(out, "P"), "priority:x", f"{bound}, {late}")
    assert wait_for(lambda: (ll.read_marker(lock_dir) or {}).get("pid") == prio.pid)
    holder.kill()
    holder.wait()
    assert aged.wait(timeout=20) == 0 and prio.wait(timeout=20) == 0
    assert out.read_text() == "NP"


def test_ticket_is_gone_after_acquire_timeout_and_signal(lock_dir, tmp_path, procs):
    rc, _ = run(lock_dir, [PY, "-c", "pass"])
    assert rc == 0 and tickets(lock_dir) == []
    holder = live_holder(lock_dir, tmp_path)
    procs.append(holder)
    rc, err = run(lock_dir, [PY, "-c", "pass"], label="late", timeout_min=0.005)
    assert rc == 2 and tickets(lock_dir) == []
    waiter = start(procs, tmp_path, lock_dir, [PY, "-c", "pass"], "sig", "")
    waiter.send_signal(signal.SIGTERM)
    assert waiter.wait(timeout=20) == 130 and tickets(lock_dir) == []


def test_unusable_queue_runs_as_before_with_one_warning(lock_dir):
    os.makedirs(lock_dir)
    Path(lq.queue_dir(lock_dir, "heavy")).write_text("a file where the queue should be")
    rc, err = run(lock_dir, [PY, "-c", "pass"])
    assert rc == 0 and err.count("is not usable") == 1 and "ACQUIRED" in err


def test_nested_call_writes_no_ticket(lock_dir):
    rc, _ = run(lock_dir, [PY, "-c", "pass"], env={ll.HELD_ENV: "nested"})
    assert rc == 0 and not os.path.exists(lq.queue_dir(lock_dir, "heavy"))


def test_queued_line_names_the_position(lock_dir, tmp_path, procs):
    holder = live_holder(lock_dir, tmp_path)
    procs.append(holder)
    start(procs, tmp_path, lock_dir, [PY, "-c", "pass"], "first", "")
    err, shift = io.StringIO(), [0.0]

    def sleep(_):      # the deadline passes at the first sleep, however long the first look at the queue takes
        shift[0] += 3600

    rc = ll.run([PY, "-c", "pass"], lock_dir=lock_dir, label="second", err=err, poll_s=0.05, timeout_min=1,
                clock=lambda: time.time() + shift[0], sleep=sleep)
    assert rc == 2 and "(queued as 'second'); position 2 of 2" in err.getvalue()


@pytest.mark.parametrize("lane", ["heavy", "light"])
def test_waiters_that_disagree_about_the_order_do_not_leave_the_lane_idle(lock_dir, tmp_path, procs, lane):
    """One takes "promote:" as a priority, the other (a config changed in between) has no priority: each sees the other
    ahead and both keep polling."""
    kind = f"lane={lane!r}, light_slots=1, idle_s=1.0"
    out = tmp_path / "order.txt"
    holder = driver(tmp_path, lock_dir, [PY, "-c", "import time; time.sleep(60)"], label="hold", extra=kind)
    procs.append(holder)
    assert wait_for(lambda: any(o for o in [ll.read_owner(ll.heavy_lane(lock_dir) if lane == "heavy"
                                                          else ll.light_lane(lock_dir, 0))] if o), timeout=60)
    both = []
    for label, more in (("build", ""), ("promote:y", ", priority_prefixes=()")):
        both.append(driver(tmp_path, lock_dir, appends(out, label[0]), label=label, extra=kind + more,
                           timeout_min=10))
        procs.append(both[-1])
        assert queued(lock_dir, label, lane)
    holder.send_signal(signal.SIGTERM)
    holder.wait(timeout=30)
    assert [p.wait(timeout=60) for p in both] == [0, 0]      # long before any timeout or priority bound
    assert sorted(out.read_text()) == ["b", "p"]


def test_timeout_behind_a_free_lock_names_the_front_ticket(lock_dir, procs):
    other = subprocess.Popen([PY, "-c", "import time; time.sleep(30)"])
    procs.append(other)
    front = ahead(lock_dir, other.pid)
    stop = threading.Event()

    def keep():
        while not stop.wait(0.05):
            front.beat()
    threading.Thread(target=keep, daemon=True).start()
    try:
        rc, err = run(lock_dir, [PY, "-c", "pass"], label="late", timeout_min=0.005)
    finally:
        stop.set()
    assert rc == 2 and f"behind 'front' (pid {other.pid})" in err and "ACQUIRED" not in err


# --- the light lane ------------------------------------------------------------------------------------------------

def sleeping(procs):
    p = subprocess.Popen([PY, "-c", "import time; time.sleep(60)"])
    procs.append(p)
    return p


def hold_light(procs, lock_dir, cwd, slots):
    holders = [sleeping(procs) for _ in range(slots)]
    for p in holders:
        assert ll.try_acquire_light(lock_dir, slots, pid=p.pid, cwd=str(cwd), argv=["x"], owner=f"o{p.pid}") is not None
    return holders


def test_light_slot_goes_to_the_first_light_waiter(lock_dir, tmp_path, procs):
    holders = hold_light(procs, lock_dir, tmp_path, 2)
    out = tmp_path / "order.txt"
    stays = [PY, "-c", f"import time; open({str(out)!r}, 'a').write('A'); time.sleep(1)"]
    a = driver(tmp_path, lock_dir, stays, label="a",
               extra="lane='light', sleep=lambda s: __import__('time').sleep(0.4)")
    procs.append(a)
    assert queued(lock_dir, "a", "light")
    b = start(procs, tmp_path, lock_dir, appends(out, "B"), "b", "lane='light'")
    time.sleep(0.3)
    holders[0].kill()
    holders[0].wait()
    assert a.wait(timeout=30) == 0 and b.wait(timeout=30) == 0
    assert out.read_text() == "AB" and tickets(lock_dir, "light") == []


def test_a_slot_whose_holder_lost_its_directory_counts_as_takeable(lock_dir, tmp_path, procs):
    gone = tmp_path / "gone"
    gone.mkdir()
    hold_light(procs, lock_dir, gone, 1)
    assert ll.takeable_slots(lock_dir, 1) == 0 and ll.takeable_slots(lock_dir, 2) == 1
    gone.rmdir()
    assert ll.takeable_slots(lock_dir, 1) == 1
    rc, err = run(lock_dir, [PY, "-c", "pass"], lane="light", light_slots=1, timeout_min=0.2)
    assert rc == 0 and "ACQUIRED light slot 0" in err


def test_light_waiter_does_not_stand_behind_a_heavy_one(lock_dir, tmp_path, procs):
    holder = live_holder(lock_dir, tmp_path)
    procs.append(holder)
    start(procs, tmp_path, lock_dir, [PY, "-c", "pass"], "heavy", "")
    rc, err = run(lock_dir, [PY, "-c", "pass"], label="light", lane="light", timeout_min=0.2)
    assert rc == 0 and "ACQUIRED light slot 0" in err and "QUEUED" not in err


@pytest.mark.parametrize("lane", ["heavy", "light"])
def test_a_run_at_its_deadline_passes_a_front_waiter_that_does_not_poll(lock_dir, procs, lane):
    other = sleeping(procs)
    ahead(lock_dir, other.pid, lane)
    rc, err = run(lock_dir, [PY, "-c", "pass"], label="late", lane=lane, light_slots=1, timeout_min=0, quiet_s=0.5)
    assert rc == 0 and "ACQUIRED" in err


def test_a_light_call_of_the_heavy_holder_does_not_wait_in_the_light_queue(lock_dir, tmp_path, procs):
    holder = live_holder(lock_dir, tmp_path)
    procs.append(holder)
    other = sleeping(procs)
    front = ahead(lock_dir, other.pid, "light")
    stop = threading.Event()

    def keep():
        while not stop.wait(0.05):
            front.beat()
    threading.Thread(target=keep, daemon=True).start()
    try:
        rc, err = run(lock_dir, [PY, "-c", "pass"], label="inner", lane="light", light_slots=1, timeout_min=0.005,
                      quiet_s=0.5, env={ll.HELD_ENV: str(holder.pid)})
    finally:
        stop.set()
    assert rc == 0 and "ACQUIRED light slot 0" in err


# --- heavy patterns ------------------------------------------------------------------------------------------------

SIM = [PY, "-c", "pass", "sim-test"]
PATTERNS = ("sim-test$",)


def test_matching_light_run_takes_the_heavy_lane_and_says_why(lock_dir):
    rc, err = run(lock_dir, SIM, lane="light", heavy_patterns=PATTERNS)
    assert rc == 0 and "heavy_patterns" in err and "ACQUIRED by pid" in err and "ACQUIRED light slot" not in err
    rc, err = run(lock_dir, [PY, "-c", "pass"], lane="light", heavy_patterns=PATTERNS)
    assert rc == 0 and "ACQUIRED light slot 0" in err and "heavy_patterns" not in err


def test_matching_light_run_inside_the_heavy_holder_runs_at_once(lock_dir, tmp_path, procs):
    holder = live_holder(lock_dir, tmp_path)
    procs.append(holder)
    rc, err = run(lock_dir, SIM, lane="light", heavy_patterns=PATTERNS, timeout_min=0.05,
                  env={ll.HELD_ENV: str(holder.pid)})
    assert rc == 0 and "QUEUED" not in err and "ACQUIRED" not in err
    assert not os.path.exists(os.path.join(lock_dir, ll.LIGHT_DIR))


def test_matching_light_run_inside_a_light_slot_runs_at_once_with_a_warning(lock_dir, tmp_path, procs):
    holder = hold_light(procs, lock_dir, tmp_path, 1)[0]
    rc, err = run(lock_dir, SIM, lane="light", light_slots=1, heavy_patterns=PATTERNS, timeout_min=0.05,
                  env={ll.LIGHT_HELD_ENV: str(holder.pid)})
    assert rc == 0 and "belongs to the heavy lane" in err and "ACQUIRED" not in err
