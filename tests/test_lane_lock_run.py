# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`lane_lock.run` with real processes, against a temporary lock directory."""
import io
import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
from pathlib import Path

import pytest

from herdr_kit import lane_lock as ll

LIB = str(Path(__file__).resolve().parents[1] / "lib")
PY = sys.executable


@pytest.fixture
def lock_dir(tmp_path):
    return str(tmp_path / "lanes")


def run(lock_dir, argv, label="t", **kw):
    err = io.StringIO()
    kw.setdefault("poll_s", 0.05)
    if "env" in kw:                  # the command inherits it whole: keep PATH and the loader's variables of the runner
        kw["env"] = {**os.environ, **kw["env"]}
    rc = ll.run(argv, lock_dir=lock_dir, label=label, err=err, **kw)
    return rc, err.getvalue()


def audit(lock_dir):
    try:
        return Path(ll.audit_path(lock_dir)).read_text().splitlines()
    except OSError:
        return []


def driver(tmp_path, lock_dir, argv, label="drv", kill_grace_s=0.3, timeout_min=1.0):
    """Start `run` in a process of its own (it owns its signals there); returns the Popen."""
    script = tmp_path / "drv.py"
    script.write_text(textwrap.dedent(f"""
        import sys
        sys.path.insert(0, {LIB!r})
        from herdr_kit import lane_lock as ll
        sys.exit(ll.run({argv!r}, lock_dir={lock_dir!r}, label={label!r}, poll_s=0.05, kill_grace_s={kill_grace_s},
                        timeout_min={timeout_min}))
    """))
    return subprocess.Popen([PY, str(script)], stderr=subprocess.PIPE, text=True)


def wait_for(cond, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.02)
    return False


def live_holder(lock_dir, tmp_path, seconds=30):
    """A real process that holds the lane (owner.json names it), as another wrapper would."""
    proc = subprocess.Popen([PY, "-c", f"import time; time.sleep({seconds})"])
    os.makedirs(ll.lock_path(lock_dir), exist_ok=True)
    ll.write_owner(lock_dir, {"pid": proc.pid, "cwd": str(tmp_path), "argv": ["sleep"], "owner": "other",
                              "childPid": None, "pgid": None, "since": ll.iso_now()})
    return proc


def test_runs_command_returns_its_status_and_releases(lock_dir):
    rc, err = run(lock_dir, [PY, "-c", "raise SystemExit(7)"])
    assert rc == 7
    assert not os.path.exists(ll.lock_path(lock_dir))
    assert "ACQUIRED" in err and "RELEASED — rc=7" in err
    [line] = audit(lock_dir)
    assert " owner=t " in line and " rc=7 " in line and line.endswith("lane=heavy")


def test_command_sees_held_and_owner_env(lock_dir, tmp_path):
    out = tmp_path / "env.txt"
    code = f"import os; open({str(out)!r}, 'w').write(' '.join(os.environ.get(k, '-') for k in " \
           "('HK_LANE_HELD', 'MISE_TASK_PGID_MANAGED', 'HK_LANE_OWNER', 'MY_HELD')))"
    rc, _ = run(lock_dir, [PY, "-c", code], label="agent:z", held_env=("MY_HELD",))
    assert rc == 0
    assert out.read_text() == f"{os.getpid()} 1 agent:z {os.getpid()}"


def test_owner_json_records_child_and_pgid_while_running(lock_dir):
    seen = {}

    def watch():
        wait_for(lambda: (ll.read_owner(lock_dir) or {}).get("childPid"))
        seen.update(ll.read_owner(lock_dir) or {})

    t = threading.Thread(target=watch)
    t.start()
    rc, _ = run(lock_dir, [PY, "-c", "import time; time.sleep(0.6)"])
    t.join()
    assert rc == 0 and seen["pid"] == os.getpid() and seen["childPid"] == seen["pgid"] > 1
    assert seen["owner"] == "t" and seen["argv"][1] == "-c"


def test_queued_run_waits_for_holder_then_runs(lock_dir, tmp_path):
    holder = live_holder(lock_dir, tmp_path)
    threading.Timer(0.5, lambda: (holder.kill(), holder.wait())).start()
    t0 = time.time()
    rc, err = run(lock_dir, [PY, "-c", "pass"], report_s=0.1)
    assert rc == 0 and time.time() - t0 >= 0.4
    assert "QUEUED — held by pid" in err and "owner 'other'" in err and "STILL QUEUED" in err
    assert "REAPED" in err      # the holder died without releasing


def test_timeout_exits_2_without_touching_the_lock(lock_dir, tmp_path):
    holder = live_holder(lock_dir, tmp_path)
    try:
        before = ll.read_owner(lock_dir)
        rc, err = run(lock_dir, [PY, "-c", "pass"], timeout_min=0.002)
        assert rc == 2 and "TIMEOUT after" in err
        assert ll.read_owner(lock_dir) == before
    finally:
        holder.kill()
        holder.wait()


def test_reentrant_run_does_not_queue(lock_dir, tmp_path):
    holder = live_holder(lock_dir, tmp_path)
    try:
        before = ll.read_owner(lock_dir)
        rc, err = run(lock_dir, [PY, "-c", "raise SystemExit(5)"], env={ll.HELD_ENV: str(holder.pid)})
        assert rc == 5 and "QUEUED" not in err
        assert ll.read_owner(lock_dir) == before
    finally:
        holder.kill()
        holder.wait()


def test_stale_inherited_held_env_still_queues(lock_dir, tmp_path):
    holder = live_holder(lock_dir, tmp_path)
    try:
        rc, err = run(lock_dir, [PY, "-c", "pass"], env={ll.HELD_ENV: "999999"}, timeout_min=0.002)
        assert rc == 2 and "QUEUED" in err
    finally:
        holder.kill()
        holder.wait()


def test_non_integer_held_env_is_honoured(lock_dir, tmp_path):
    rc, err = run(lock_dir, [PY, "-c", "pass"], env={"MY_HELD": "yes"}, held_env=("MY_HELD",))
    assert rc == 0 and "ACQUIRED" not in err and not os.path.exists(ll.lock_path(lock_dir))


def test_unusable_lock_dir_exits_2_naming_it(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    target = str(blocker / "lanes")
    rc, err = run(target, [PY, "-c", "pass"])
    assert rc == 2 and f"lock directory {target} is not usable" in err and "Traceback" not in err


def test_missing_command_is_127_and_releases(lock_dir):
    rc, err = run(lock_dir, ["/no/such/command-xyz"])
    assert rc == 127 and "failed to start" in err and "RELEASED — rc=127" in err
    assert not os.path.exists(ll.lock_path(lock_dir))


def test_command_killed_by_signal_is_128_plus_n(lock_dir):
    rc, err = run(lock_dir, [PY, "-c", "import os, signal; os.kill(os.getpid(), signal.SIGKILL)"])
    assert rc == 128 + signal.SIGKILL and "child killed by SIGKILL" in err
    assert not os.path.exists(ll.lock_path(lock_dir))


def test_sigterm_while_holding_forwards_to_group_releases_and_exits_130(lock_dir, tmp_path):
    pidfile = tmp_path / "grandchild.pid"
    code = ("import subprocess, sys, time; "
            "p = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(60)']); "
            f"open({str(pidfile)!r}, 'w').write(str(p.pid)); time.sleep(60)")
    drv = driver(tmp_path, lock_dir, [PY, "-c", code])
    assert wait_for(lambda: pidfile.exists() and (ll.read_owner(lock_dir) or {}).get("childPid"))
    grandchild = int(pidfile.read_text())
    drv.send_signal(signal.SIGTERM)
    assert drv.wait(timeout=15) == 130
    assert wait_for(lambda: not ll.pid_alive(grandchild))
    assert not os.path.exists(ll.lock_path(lock_dir))
    assert any("event=SIGNALED signal=SIGTERM" in line for line in audit(lock_dir))


def test_sigterm_forwarded_to_a_command_that_ignores_it_is_followed_by_sigkill(lock_dir, tmp_path):
    ready = tmp_path / "ready"
    code = f"import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); open({str(ready)!r}, 'w'); time.sleep(60)"
    drv = driver(tmp_path, lock_dir, [PY, "-c", code], kill_grace_s=0.3)
    assert wait_for(ready.exists)
    child = ll.read_owner(lock_dir)["childPid"]
    drv.send_signal(signal.SIGTERM)
    assert drv.wait(timeout=15) == 130
    assert not ll.pid_alive(child) and not os.path.exists(ll.lock_path(lock_dir))


def test_sigterm_while_queued_leaves_the_other_holder_alone(lock_dir, tmp_path):
    holder = live_holder(lock_dir, tmp_path)
    try:
        drv = driver(tmp_path, lock_dir, [PY, "-c", "pass"])
        assert "QUEUED" in drv.stderr.readline()      # the handlers are installed before the queue line is printed
        drv.send_signal(signal.SIGTERM)
        assert drv.wait(timeout=15) == 130
        assert "WITHOUT touching" in drv.stderr.read()
        assert ll.read_owner(lock_dir)["pid"] == holder.pid
    finally:
        holder.kill()
        holder.wait()


def test_two_concurrent_runs_never_overlap(lock_dir, tmp_path):
    log = tmp_path / "marks.txt"
    code = (f"import time; f = open({str(log)!r}, 'a'); f.write('start %f\\n' % time.time()); f.flush(); "
            "time.sleep(0.4); f.write('end %f\\n' % time.time()); f.close()")
    drivers = [driver(tmp_path, lock_dir, [PY, "-c", code], label=f"d{i}") for i in range(3)]
    for d in drivers:
        assert d.wait(timeout=60) == 0
    marks = [line.split() for line in log.read_text().splitlines()]
    assert [m[0] for m in marks] == ["start", "end"] * 3
    times = [float(m[1]) for m in marks]
    assert times == sorted(times)
