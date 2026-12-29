# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`hk lanes run|abort|status` through the command line, against a temporary lock directory."""
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from herdr_kit import lane_lock as ll

LIB = str(Path(__file__).resolve().parents[1] / "lib")
PY = sys.executable


@pytest.fixture
def lock_dir(tmp_path):
    return str(tmp_path / "lanes")


@pytest.fixture
def hk(tmp_path, lock_dir):
    cfg = tmp_path / "config.toml"
    cfg.write_text(f'[lanes]\nlock_dir = "{lock_dir}"\n')

    def make(*args, extra_config="", env=None, wait=True):
        if extra_config:
            cfg.write_text(f'[lanes]\nlock_dir = "{lock_dir}"\n{extra_config}')
        full = {k: v for k, v in os.environ.items() if not k.startswith(("HK_LANE", "MY_"))}
        full.update({"PYTHONPATH": LIB, "HERDR_KIT_CONFIG": str(cfg), "HOME": str(tmp_path), **(env or {})})
        proc = subprocess.Popen([PY, "-m", "herdr_kit", *args], env=full, stdout=subprocess.PIPE,
                                stderr=subprocess.PIPE, text=True)
        if not wait:
            return proc
        out, err = proc.communicate(timeout=60)
        return subprocess.CompletedProcess(proc.args, proc.returncode, out, err)

    return make


def wait_for(cond, timeout=10.0):
    end = time.time() + timeout
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def test_run_returns_command_status(hk):
    got = hk("lanes", "run", "--", PY, "-c", "raise SystemExit(3)")
    assert got.returncode == 3 and "RELEASED — rc=3" in got.stderr


def test_run_without_command_exits_2(hk):
    got = hk("lanes", "run")
    assert got.returncode == 2
    assert "nothing to run" in got.stderr and "Traceback" not in got.stderr


def test_words_before_the_double_dash_are_not_a_command(hk):
    got = hk("lanes", "run", "echo", "hi")
    assert got.returncode == 2 and "after `--`" in got.stderr


def test_run_rejects_a_bad_timeout_and_owner(hk):
    assert "--timeout-min must be" in hk("lanes", "run", "--timeout-min", "0", "--", "true").stderr
    assert "--owner needs a label" in hk("lanes", "run", "--owner", " ", "--", "true").stderr
    assert hk("lanes", "run", "--owner", "-x", "--", "true").returncode == 2


def test_command_options_after_double_dash_are_the_commands(hk):
    got = hk("lanes", "run", "--owner", "t", "--", PY, "-c", "import sys; print(sys.argv[1:])", "--owner", "x", "-n")
    assert got.returncode == 0 and "['--owner', 'x', '-n']" in got.stdout


def test_owner_flag_labels_the_holder_and_abort_matches(hk, lock_dir):
    holder = hk("lanes", "run", "--owner", "t1", "--", "sleep", "30", wait=False)
    try:
        assert wait_for(lambda: (ll.read_owner(lock_dir) or {}).get("childPid"))
        child = ll.read_owner(lock_dir)["childPid"]
        refused = hk("lanes", "abort", "--as", "someone-else")
        assert refused.returncode == 1 and "ABORT REFUSED" in refused.stderr and "'t1'" in refused.stderr
        assert ll.pid_alive(child)
        done = hk("lanes", "abort", "--as", "t1")
        assert done.returncode == 0 and "ABORTED" in done.stdout
        assert wait_for(lambda: not ll.pid_alive(child))
        assert not os.path.exists(ll.lock_path(lock_dir))
    finally:
        holder.kill()
        holder.communicate()


def test_status_free_and_held_last_line(hk, lock_dir):
    free = hk("lanes", "status")
    assert free.returncode == 0 and free.stdout.splitlines()[-1] == "exclusive: free; light: 0/2"
    holder = hk("lanes", "run", "--owner", "agent:x", "--", "sleep", "30", wait=False)
    try:
        assert wait_for(lambda: (ll.read_owner(lock_dir) or {}).get("childPid"))
        held = hk("lanes", "status")
        assert held.stdout.splitlines()[-1] == "exclusive: HELD; light: 0/2"
        assert "held by 'agent:x'" in held.stdout and "cmd: sleep ..." in held.stdout
    finally:
        holder.send_signal(signal.SIGTERM)
        holder.communicate(timeout=30)


def test_status_names_a_vanished_cwd_holder(hk, lock_dir, tmp_path):
    os.makedirs(ll.lock_path(lock_dir))
    ll.write_owner(lock_dir, {"pid": os.getpid(), "cwd": str(tmp_path / "removed"), "argv": ["x"], "owner": "o",
                              "childPid": None, "pgid": None, "since": ll.iso_now()})
    assert "MISSING (was: " in hk("lanes", "status").stdout


def test_owner_env_and_held_env_from_config(hk, lock_dir):
    got = hk("lanes", "run", "--", PY, "-c", "print('x')", extra_config='owner_env = ["MY_AGENT"]\n',
             env={"MY_AGENT": "zed"})
    assert got.returncode == 0 and "owner 'zed'" in got.stderr
    holder = hk("lanes", "run", "--owner", "first", "--", "sleep", "30", wait=False)
    try:
        assert wait_for(lambda: (ll.read_owner(lock_dir) or {}).get("childPid"), 30.0)
        pid = str(ll.read_owner(lock_dir)["pid"])
        nested = hk("lanes", "run", "--", PY, "-c", "print('ran')", extra_config='held_env = ["MY_HELD"]\n',
                    env={"MY_HELD": pid})
        assert nested.returncode == 0 and "ran" in nested.stdout and "QUEUED" not in nested.stderr
    finally:
        holder.send_signal(signal.SIGTERM)
        holder.communicate(timeout=30)


def test_lock_commands_work_with_governor_disabled(hk):
    got = hk("lanes", "run", "--", PY, "-c", "pass")
    assert got.returncode == 0 and "ACQUIRED" in got.stderr


def test_run_lane_light_and_status_counts(hk, lock_dir):
    got = hk("lanes", "run", "--lane", "light", "--", PY, "-c", "pass")
    assert got.returncode == 0 and "ACQUIRED light slot 0" in got.stderr
    assert open(ll.audit_path(lock_dir)).read().splitlines()[-1].endswith("lane=light")
    holder = hk("lanes", "run", "--lane", "light", "--owner", "lw", "--", "sleep", "30", wait=False)
    try:
        assert wait_for(lambda: (ll.read_owner(ll.light_lane(lock_dir, 0)) or {}).get("childPid"), 30.0)
        status = hk("lanes", "status", extra_config="light_slots = 3\n")
        assert "light slot 0: held by pid" in status.stdout and status.stdout.splitlines()[-1] == (
            "exclusive: free; light: 1/3")
        refused = hk("lanes", "abort", "--lane", "light", "--as", "someone-else")
        assert refused.returncode == 1 and "ABORT REFUSED" in refused.stderr
        aborted = hk("lanes", "abort", "--lane", "light", "--as", "lw")
        assert aborted.returncode == 0 and "ABORTED" in aborted.stdout and "light slot 0" in aborted.stdout
    finally:
        holder.send_signal(signal.SIGTERM)
        holder.communicate(timeout=30)


def test_run_lane_bogus_is_a_usage_error(hk):
    got = hk("lanes", "run", "--lane", "bogus", "--", PY, "-c", "pass")
    assert got.returncode == 2 and "invalid choice" in got.stderr


def test_cli_passes_heavy_patterns(hk):
    got = hk("lanes", "run", "--lane", "light", "--", PY, "-c", "pass", "sim-test",
             extra_config='heavy_patterns = ["sim-test$"]\n')
    assert got.returncode == 0 and "heavy_patterns" in got.stderr and "ACQUIRED light slot" not in got.stderr
