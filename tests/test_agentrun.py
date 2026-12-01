# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`hk agents run <dir> <command>`: runs a project command in the project's directory for a catalog agent, which
starts in its caller's directory and whose guard refuses `cd`. The guard decides what may run; the wrapper only
changes directory."""
import os
import subprocess
import sys

import pytest

from herdr_kit.reconcile import ROOT

PWD = [sys.executable, "-c", "import os, sys; print(os.getcwd()); sys.exit(3)"]


@pytest.fixture(autouse=True)
def _isolated(home):
    """Never touch the real home directory."""


def _hk(args, launcher="module"):
    # the caller's environment (a CI interpreter may need LD_LIBRARY_PATH), with this checkout's lib
    env = {**os.environ, "PYTHONPATH": str(ROOT / "lib"), "HERDR_KIT_PYTHON": sys.executable}
    argv = [sys.executable, "-P", "-m", "herdr_kit"] if launcher == "module" else [str(ROOT / "bin" / "herdr-kit")]
    return subprocess.run([*argv, "agents", "run", *args], env=env, capture_output=True, text=True, timeout=30,
                          cwd="/")


@pytest.mark.parametrize("launcher", ["module", "bin"])
def test_runs_the_command_in_the_directory_and_keeps_its_exit_code(tmp_path, launcher):
    r = _hk([str(tmp_path), *PWD], launcher)
    assert r.returncode == 3, r.stderr
    assert r.stdout.strip() == os.path.realpath(tmp_path)


@pytest.mark.parametrize("args, reason", [
    (["relative/dir", "true"], "an absolute directory"),
    (["{tmp}/missing", "true"], "cannot enter"),
    (["{tmp}"], "a command after the directory"),
    ([], "a command after the directory"),
    (["{tmp}", "no-such-command-hk"], "cannot run"),
])
def test_refuses_what_it_cannot_run(tmp_path, args, reason):
    r = _hk([a.format(tmp=tmp_path) for a in args])
    assert r.returncode == 2 and r.stderr.startswith("hk agents run: ") and reason in r.stderr, r.stderr


def test_the_command_does_not_get_the_release_lib_on_its_python_path(tmp_path):
    # review of dae2406: the launcher puts <release>/lib first on PYTHONPATH; a project's tests would import it
    show = [sys.executable, "-c", "import os; print(os.environ.get('PYTHONPATH', ''))"]
    env = {**os.environ, "HERDR_KIT_PYTHON": sys.executable, "PYTHONPATH": "/keep/me"}
    r = subprocess.run([str(ROOT / "bin" / "herdr-kit"), "agents", "run", str(tmp_path), *show], env=env,
                       capture_output=True, text=True, timeout=30)
    assert r.returncode == 0, r.stderr
    assert r.stdout.strip() == "/keep/me"
