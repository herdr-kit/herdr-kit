# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The heavy-lane lock (lane_lock.py): primitives, acquire, reap, release, abort, audit records."""
import io
import json
import os
import signal
import subprocess
import sys
import time

import pytest

from herdr_kit import lane_lock as ll

OWNER_KEYS = {"pid", "cwd", "argv", "owner", "childPid", "pgid", "since"}


@pytest.fixture
def lock_dir(tmp_path):
    return str(tmp_path / "lanes")


def dead_pid():
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    return p.pid


def hold(lock_dir, pid, cwd, label="holder", **extra):
    os.makedirs(ll.lock_path(lock_dir))
    ll.write_owner(lock_dir, {"pid": pid, "cwd": str(cwd), "argv": ["sleep", "9"], "owner": label, "childPid": None,
                              "pgid": None, "since": ll.iso_now(), **extra})


def acquire(lock_dir, pid, tmp_path, label="me", **kw):
    return ll.try_acquire(lock_dir, pid=pid, cwd=str(tmp_path), argv=["x"], owner=label, err=io.StringIO(), **kw)


def audit(lock_dir):
    try:
        with open(ll.audit_path(lock_dir), encoding="utf-8") as f:
            return f.read().splitlines()
    except OSError:
        return []


def test_write_owner_is_atomic_and_complete(lock_dir, tmp_path):
    hold(lock_dir, os.getpid(), tmp_path)
    assert set(ll.read_owner(lock_dir)) == OWNER_KEYS
    assert [n for n in os.listdir(ll.lock_path(lock_dir)) if n.endswith(".tmp")] == []
    assert ll.read_owner(lock_dir)["since"].endswith("Z")


def test_read_owner_tolerates_garbage(lock_dir):
    assert ll.read_owner(lock_dir) is None
    os.makedirs(ll.lock_path(lock_dir))
    for text in ("{bad", "[1]", ""):
        with open(os.path.join(ll.lock_path(lock_dir), ll.OWNER_FILE), "w") as f:
            f.write(text)
        assert ll.read_owner(lock_dir) is None


def test_pid_alive():
    assert ll.pid_alive(os.getpid())
    assert not ll.pid_alive(dead_pid())
    for bad in (True, 0, 1, -1, None, "7"):
        assert not ll.pid_alive(bad)


def test_holder_alive_rejects_reused_pid():
    now = time.time()
    since = ll.iso_now(lambda: now - 3600)
    me = {"pid": os.getpid(), "since": since}
    assert not ll.holder_alive(me, ps_etime=lambda pid: 5, clock=lambda: now)          # started after `since`
    assert ll.holder_alive(me, ps_etime=lambda pid: 7200, clock=lambda: now)           # started before it
    assert ll.holder_alive(me, ps_etime=lambda pid: None, clock=lambda: now)          # unreadable start: alive
    assert not ll.holder_alive({"pid": dead_pid(), "since": since})
    assert not ll.holder_alive({"pid": "x"})


def test_owner_label_order():
    assert ll.owner_label(42, {ll.OWNER_ENV: "a", "X": "b"}, ("X",)) == "a"
    assert ll.owner_label(42, {"X": "b"}, ("Y", "X")) == "b"
    assert ll.owner_label(42, {}, ("Y",)) == "unknown-42"


def test_first_acquire_writes_owner(lock_dir, tmp_path):
    assert acquire(lock_dir, os.getpid(), tmp_path)
    owner = ll.read_owner(lock_dir)
    assert set(owner) == OWNER_KEYS and owner["childPid"] is None and owner["owner"] == "me"
    assert owner["argv"] == ["x"] and owner["cwd"] == str(tmp_path)


def test_second_acquire_waits_for_live_holder(lock_dir, tmp_path):
    hold(lock_dir, os.getpid(), tmp_path)
    before = ll.read_owner(lock_dir)
    assert not acquire(lock_dir, 4242, tmp_path)
    assert ll.read_owner(lock_dir) == before


def test_dead_holder_is_reaped_and_audited(lock_dir, tmp_path):
    hold(lock_dir, dead_pid(), tmp_path, label="gone")
    assert acquire(lock_dir, os.getpid(), tmp_path)
    assert ll.read_owner(lock_dir)["owner"] == "me"
    [line] = audit(lock_dir)
    assert "event=REAPED signal=none reason=holder-pid-dead" in line and 'target_owner="gone"' in line
    assert not os.path.exists(os.path.join(lock_dir, ll.RECLAIM_NAME))


def test_vanished_cwd_holder_is_killed_by_group_then_pid(lock_dir, tmp_path):
    hold(lock_dir, os.getpid(), tmp_path / "gone-worktree", childPid=777, pgid=777)
    kills = []

    def kill(pid, sig):
        kills.append((pid, sig, len(audit(lock_dir))))      # the audit line is there before the first signal

    assert acquire(lock_dir, 4242, tmp_path, kill=kill)
    assert [(p, s) for p, s, _ in kills] == [(-777, signal.SIGKILL), (os.getpid(), signal.SIGKILL)]
    assert all(n == 1 for _, _, n in kills)
    assert "event=REAPED signal=SIGKILL reason=holder-cwd-vanished" in audit(lock_dir)[0]


def test_cwd_not_stat_able_is_not_vanished(lock_dir, tmp_path):
    if os.getuid() == 0:
        pytest.skip("root can stat anything")
    closed = tmp_path / "closed"
    (closed / "inner").mkdir(parents=True)
    closed.chmod(0)
    try:
        assert not ll.cwd_missing(str(closed / "inner"))
        assert ll.cwd_missing(str(tmp_path / "nowhere"))
        hold(lock_dir, os.getpid(), closed / "inner")
        assert not acquire(lock_dir, 4242, tmp_path, kill=lambda p, s: pytest.fail("killed a live holder"))
    finally:
        closed.chmod(0o700)


def test_ownerless_lock_dir_young_waits_old_is_reclaimed(lock_dir, tmp_path):
    os.makedirs(ll.lock_path(lock_dir))
    assert not acquire(lock_dir, 4242, tmp_path)
    old = time.time() - 60
    os.utime(ll.lock_path(lock_dir), (old, old))
    assert acquire(lock_dir, 4242, tmp_path)
    assert audit(lock_dir) == []        # nothing to blame: no owner was ever written


def test_reclaim_never_removes_a_fresh_lock(lock_dir, tmp_path):
    """B judged a dead holder stale; before B takes the reclaim mutex, A reclaims and acquires. B must re-judge under
    the mutex and leave A's lock alone."""
    hold(lock_dir, dead_pid(), tmp_path)
    ran = []

    def a_acquires_in_between():
        ran.append(acquire(lock_dir, os.getpid(), tmp_path, label="A"))

    assert not acquire(lock_dir, 4242, tmp_path, label="B", before_reclaim=a_acquires_in_between)
    assert ran == [True]
    assert ll.read_owner(lock_dir)["owner"] == "A"


def test_reclaim_mutex_held_blocks_and_stale_one_is_removed(lock_dir, tmp_path):
    hold(lock_dir, dead_pid(), tmp_path)
    mutex = os.path.join(lock_dir, ll.RECLAIM_NAME)
    os.mkdir(mutex)
    assert not acquire(lock_dir, os.getpid(), tmp_path)
    old = time.time() - 60
    os.utime(mutex, (old, old))
    assert acquire(lock_dir, os.getpid(), tmp_path)
    assert not os.path.exists(mutex)


def _race_worker(args):
    lock_dir, n = args
    return ll.try_acquire(lock_dir, pid=os.getpid(), cwd="/", argv=["x"], owner=f"w{n}", err=io.StringIO())


def test_two_reclaimers_exactly_one_wins(lock_dir, tmp_path):
    import multiprocessing
    hold(lock_dir, dead_pid(), tmp_path)
    with multiprocessing.get_context("spawn").Pool(8) as pool:
        got = pool.map(_race_worker, [(lock_dir, n) for n in range(8)])
    assert got.count(True) == 1


def test_reused_pid_holder_is_reclaimed(lock_dir, tmp_path):
    hold(lock_dir, os.getpid(), tmp_path)
    assert acquire(lock_dir, 4242, tmp_path, holder_alive=lambda owner: False)


def test_release_only_own_lock(lock_dir, tmp_path):
    hold(lock_dir, 4242, tmp_path)
    assert not ll.release(lock_dir, os.getpid())
    assert os.path.isdir(ll.lock_path(lock_dir))
    assert ll.release(lock_dir, 4242)
    assert not os.path.exists(ll.lock_path(lock_dir))


def test_release_never_removes_a_lock_without_an_owner(lock_dir):
    os.makedirs(ll.lock_path(lock_dir))             # a new holder between its mkdir and its owner write
    assert not ll.release(lock_dir, os.getpid())
    assert os.path.isdir(ll.lock_path(lock_dir))


def test_release_of_a_free_lane_is_ok(lock_dir):
    assert ll.release(lock_dir, os.getpid())


def test_release_takes_the_reclaim_mutex_and_gives_it_back(lock_dir, tmp_path):
    hold(lock_dir, 4242, tmp_path)
    assert ll.release(lock_dir, 4242)
    assert not os.path.exists(os.path.join(lock_dir, ll.RECLAIM_NAME))


def test_release_leaves_the_lock_when_a_reclaim_is_in_progress(lock_dir, tmp_path):
    hold(lock_dir, 4242, tmp_path)
    os.mkdir(os.path.join(lock_dir, ll.RECLAIM_NAME))
    assert not ll.release(lock_dir, 4242, wait_s=0.1)
    assert os.path.isdir(ll.lock_path(lock_dir))


def test_abort_does_not_remove_a_lock_another_waiter_took_meanwhile(lock_dir, tmp_path):
    hold(lock_dir, 4242, tmp_path, label="alice", childPid=900, pgid=900)

    def handover(pid, sig):                         # a reclaim hands the lane over while abort is killing
        ll.write_owner(lock_dir, {**ll.read_owner(lock_dir), "pid": 5555, "owner": "bob"})

    ok, message = ll.abort(lock_dir, "alice", kill=handover, err=io.StringIO(), alive=lambda o: True)
    assert ok and "not removed" in message
    assert ll.read_owner(lock_dir)["pid"] == 5555


def test_abort_leaves_the_lock_when_a_reclaim_is_in_progress(lock_dir, tmp_path):
    hold(lock_dir, 4242, tmp_path, label="alice")
    os.mkdir(os.path.join(lock_dir, ll.RECLAIM_NAME))
    ok, message = ll.abort(lock_dir, "alice", kill=lambda p, s: None, err=io.StringIO(), wait_s=0.1)
    assert ok and "not removed" in message
    assert os.path.isdir(ll.lock_path(lock_dir))


def test_attach_child_only_when_owner_matches(lock_dir, tmp_path):
    hold(lock_dir, 4242, tmp_path)
    assert not ll.attach_child(lock_dir, 1111, 5, 5)
    assert ll.attach_child(lock_dir, 4242, 5, 6)
    assert (ll.read_owner(lock_dir)["childPid"], ll.read_owner(lock_dir)["pgid"]) == (5, 6)


def test_abort_refused_on_other_label(lock_dir, tmp_path):
    hold(lock_dir, 4242, tmp_path, label="alice")
    ok, message = ll.abort(lock_dir, "bob", kill=lambda p, s: pytest.fail("signalled"), err=io.StringIO())
    assert not ok and "ABORT REFUSED" in message and "'alice'" in message and "pid 4242" in message
    assert os.path.isdir(ll.lock_path(lock_dir)) and audit(lock_dir) == []


def test_abort_matching_label_kills_group_then_wrapper_and_releases(lock_dir, tmp_path):
    hold(lock_dir, 4242, tmp_path, label="alice", childPid=900, pgid=900)
    kills = []
    ok, message = ll.abort(lock_dir, "alice", kill=lambda p, s: kills.append((p, s, len(audit(lock_dir)))),
                           err=io.StringIO(), alive=lambda o: True)
    assert ok and "ABORTED" in message and "'alice'" in message
    assert [(p, s) for p, s, _ in kills] == [(-900, signal.SIGKILL), (4242, signal.SIGKILL)]
    assert all(n == 1 for _, _, n in kills)
    assert not os.path.exists(ll.lock_path(lock_dir))
    assert "event=ABORTED signal=SIGKILL reason=label-match" in audit(lock_dir)[0]


def test_abort_free_lane_is_ok(lock_dir):
    ok, message = ll.abort(lock_dir, "anyone", err=io.StringIO())
    assert ok and "nothing to abort" in message


def test_kill_record_has_caller_and_target_and_no_environment(lock_dir, tmp_path, monkeypatch):
    monkeypatch.setenv("SECRET_PROBE", "s3cret-value")
    hold(lock_dir, 4242, tmp_path, label="alice", childPid=900, pgid=900)
    ll.abort(lock_dir, "alice", kill=lambda p, s: None, err=io.StringIO())
    text = "\n".join(audit(lock_dir))
    assert "s3cret-value" not in text and "SECRET_PROBE" not in text
    assert "caller_pid=" in text and "target_pgid=900" in text and "target_child_pid=900" in text


def test_failed_audit_append_does_not_block_the_kill(lock_dir, tmp_path):
    hold(lock_dir, 4242, tmp_path, label="alice", childPid=900, pgid=900)
    os.mkdir(ll.audit_path(lock_dir))               # a directory where the log file should be: the append fails
    kills, err = [], io.StringIO()
    ok, _ = ll.abort(lock_dir, "alice", kill=lambda p, s: kills.append(p), err=err, alive=lambda o: True)
    assert ok and kills == [-900, 4242]
    assert "audit line NOT written" in err.getvalue() and "event=ABORTED" in err.getvalue()


def test_kill_group_never_signals_init_or_everything():
    kills = []
    ll.kill_group_or_pid(1, 1, signal.SIGKILL, kill=lambda p, s: kills.append(p), err=io.StringIO())
    ll.kill_group_or_pid(0, -1, signal.SIGKILL, kill=lambda p, s: kills.append(p), err=io.StringIO())
    ll.kill_group_or_pid(None, None, signal.SIGKILL, kill=lambda p, s: kills.append(p), err=io.StringIO())
    assert kills == []


def test_stall_record_format():
    line = ll.format_stall_record(at="2026-12-06T10:00:00Z", owner="agent:x", stall_ms=1234.6, run_ms=5.2, rc=3,
                                  cmd=["mise", "run", "ci  test"])
    assert line == "2026-12-06T10:00:00Z owner=agent:x stall_ms=1235 run_ms=5 rc=3 cmd=mise run ci test lane=heavy"


def test_status_lines_free_and_held(lock_dir, tmp_path):
    free = ll.status_lines(lock_dir)
    assert free[0] == f"heavy lane: free ({lock_dir})" and free[-1] == "exclusive: free; light: 0/2"
    hold(lock_dir, os.getpid(), tmp_path / "gone", label="alice", childPid=900, pgid=900)
    held = ll.status_lines(lock_dir)
    text = "\n".join(held)
    assert held[-1] == "exclusive: HELD; light: 0/2"
    assert "held by 'alice'" in text and f"pid {os.getpid()}" in text and "MISSING (was:" in text and "sleep 9" in text
    assert json.dumps(held)      # plain strings


# --- stage 2: abort of light slots, status of slots and the priority marker -----------------------------------------

def light_hold(lock_dir, label, pid=None, child=None):
    pid = os.getpid() if pid is None else pid
    slot = ll.try_acquire_light(lock_dir, 2, pid=pid, cwd="/", argv=["work", label], owner=label, err=io.StringIO())
    if child:
        assert ll.attach_child(ll.light_lane(lock_dir, slot), pid, child, child)
    return slot


def test_abort_light_kills_only_own_slots(lock_dir):
    light_hold(lock_dir, "a", child=111)
    light_hold(lock_dir, "b", child=222)
    calls = []
    ok, message = ll.abort_light(lock_dir, "a", 2, kill=lambda pid, sig: calls.append((pid, sig)),
                                 caller=lambda: {"pid": 1, "ppid": 1, "ppid_cmd": "x", "cwd": "/", "argv": ["x"]},
                                 alive=lambda o: True)
    assert ok and "ABORTED" in message and "light slot 0" in message
    assert (-111, signal.SIGKILL) in calls and all(abs(p) != 222 for p, _ in calls)
    assert not os.path.exists(ll.light_lane(lock_dir, 0).lock) and os.path.isdir(ll.light_lane(lock_dir, 1).lock)
    log = open(ll.audit_path(lock_dir)).read()
    assert "event=ABORTED" in log and "lane=light" in log


def test_abort_light_refuses_another_label(lock_dir):
    light_hold(lock_dir, "a")
    calls = []
    ok, message = ll.abort_light(lock_dir, "z", 2, kill=lambda pid, sig: calls.append(pid))
    assert not ok and "ABORT REFUSED" in message and "'a'" in message and "light slot 0" in message
    assert calls == [] and os.path.isdir(ll.light_lane(lock_dir, 0).lock)


def test_abort_light_nothing_held(lock_dir):
    ok, message = ll.abort_light(lock_dir, "a", 2)
    assert ok and "nothing to abort" in message


def test_status_lists_slots_and_marker_and_ends_with_counts(lock_dir):
    light_hold(lock_dir, "a")
    ll.register_marker(lock_dir, os.getpid(), "promote:q")
    lines = ll.status_lines(lock_dir)
    text = "\n".join(lines)
    assert "light slot 0: held by pid" in text and "owner 'a'" in text and "priority waiter: 'promote:q'" in text
    assert lines[0] == f"heavy lane: free ({lock_dir})" and lines[-1] == "exclusive: free; light: 1/2"
    assert ll.status_lines(lock_dir, 3)[-1] == "exclusive: free; light: 1/3"


def test_status_dead_slot_and_dead_marker_do_not_count(lock_dir):
    light_hold(lock_dir, "a", pid=dead_pid())
    ll.register_marker(lock_dir, dead_pid(), "promote:q")
    lines = ll.status_lines(lock_dir)
    assert lines[-1] == "exclusive: free; light: 0/2" and "priority waiter" not in "\n".join(lines)


def test_abort_does_not_signal_a_holder_whose_pid_is_gone_or_reused(lock_dir, tmp_path):
    hold(lock_dir, 4242, tmp_path, label="alice", childPid=900, pgid=900)
    ok, message = ll.abort(lock_dir, "alice", kill=lambda p, s: pytest.fail("signalled"), err=io.StringIO(),
                           alive=lambda o: False)
    assert ok and "lock released" in message
    assert not os.path.isdir(ll.lock_path(lock_dir))
    assert "reason=label-match-holder-gone" in audit(lock_dir)[0] and "signal=none" in audit(lock_dir)[0]


def test_a_pid_beyond_pid_t_is_not_a_pid_and_never_raises(lock_dir, tmp_path):
    for huge in (2 ** 31, 10 ** 30):
        assert ll.pid_alive(huge) is False
        assert ll.holder_alive({"pid": huge}) is False
    ll.register_marker(lock_dir, 4242, "promote:x")
    path = ll.marker_path(lock_dir)
    with open(path, "w", encoding="utf-8") as f:
        f.write('{"pid": 1000000000000000000000, "owner": "x", "at": "2026-12-06T00:00:00Z"}')
    assert ll.read_marker(lock_dir) is None


def test_owner_and_marker_files_are_private_and_the_tmp_name_is_not_guessable(lock_dir, tmp_path, monkeypatch):
    hold(lock_dir, 4242, tmp_path, label="alice")
    assert ll.register_marker(lock_dir, 4242, "promote:x")
    for path in (os.path.join(ll.lock_path(lock_dir), ll.OWNER_FILE), ll.marker_path(lock_dir)):
        assert os.stat(path).st_mode & 0o777 == 0o600, path
    monkeypatch.setattr(ll.secrets, "token_hex", lambda n: "fixed")      # a planted link at the temporary name
    victim = tmp_path / "victim"
    victim.write_text("keep")
    os.symlink(victim, ll.marker_path(lock_dir) + ".fixed.tmp")
    assert ll.register_marker(lock_dir, 4242, "promote:x") is False
    assert victim.read_text() == "keep"


def test_abort_light_does_not_signal_a_holder_that_is_gone(lock_dir):
    light_hold(lock_dir, "a", child=111)
    ok, message = ll.abort_light(lock_dir, "a", 2, kill=lambda pid, sig: pytest.fail("signalled"), alive=lambda o: False,
                                 caller=lambda: {"pid": 1, "ppid": 1, "ppid_cmd": "x", "cwd": "/", "argv": ["x"]})
    assert ok and "lock released" in message and not os.path.exists(ll.light_lane(lock_dir, 0).lock)
    assert "reason=label-match-holder-gone" in open(ll.audit_path(lock_dir)).read()
