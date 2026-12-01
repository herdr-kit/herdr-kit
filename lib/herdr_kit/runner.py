# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""A bounded child process: its own process group, a time limit, a cap on stdout."""
import os
import select
import signal
import subprocess
import time


class RunError(Exception):
    """The reason a run gave no output: cannot run, timed out, too much output or a non-zero exit."""


def run_bounded(argv, cwd, env, timeout, max_output):
    """The stdout bytes of `argv`; RunError(reason) on a start failure, timeout, over `max_output` or non-zero exit.

    The child runs in its own session, so a timeout (or any exit) kills what it started too. stdin and stderr are
    discarded.
    """
    try:
        proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, start_new_session=True)
    except (OSError, ValueError) as err:
        raise RunError(f"cannot run: {err}") from err
    deadline = time.monotonic() + timeout
    out = bytearray()
    fd = proc.stdout.fileno()
    failure = None
    code = None
    try:
        while True:
            left = deadline - time.monotonic()
            if left <= 0:
                failure = f"timed out after {timeout}s"
                break
            ready, _, _ = select.select([fd], [], [], left)
            if not ready:
                continue
            chunk = os.read(fd, 65536)
            if not chunk:
                break
            out += chunk
            if len(out) > max_output:
                failure = f"output over {max_output} bytes"
                break
        if failure is None:
            code = _wait_unreaped(proc, deadline)
            if code is _LATE:
                failure = f"timed out after {timeout}s"
    finally:
        _kill_group(proc)       # in every case: a background grandchild must not outlive the call
        proc.stdout.close()
        try:
            proc.wait(timeout=2)
        except subprocess.TimeoutExpired:
            pass                # killed but not reaped yet: never hang the caller for it
    if failure:
        raise RunError(failure)
    rc = proc.returncode if proc.returncode is not None else code
    if rc != 0:
        raise RunError(f"exit {rc}")
    return bytes(out)


_LATE = object()


def _wait_unreaped(proc, deadline):
    """The exit code of the leader once it has exited, or _LATE at the deadline.

    With os.waitid the leader stays a zombie (WNOWAIT), so its pid and group id stay reserved until _kill_group has
    run: killpg can never hit a foreign group that reused the pid. Without waitid (macOS) it reaps, as before.
    """
    waitid = getattr(os, "waitid", None)
    if waitid is None:
        try:
            return proc.wait(timeout=max(0.1, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            return _LATE
    while True:
        info = waitid(os.P_PID, proc.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        if info is not None:
            return info.si_status if info.si_code == os.CLD_EXITED else -info.si_status
        if time.monotonic() >= deadline:
            return _LATE
        time.sleep(0.02)


def _kill_group(proc):
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except OSError:
        pass
