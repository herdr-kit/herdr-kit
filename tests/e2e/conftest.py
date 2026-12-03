# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""End-to-end scenarios: run only in the container of scripts/e2e.sh (HERDR_KIT_E2E=1).

Each scenario is a new computer: its own HOME (with the distribution's skeleton files), the user's login shell
(zsh or bash) started the way a terminal starts it, real Herdr and mise. herdr-kit is installed by its installer
from a git repository made of the tree under test, as a user would. Without HERDR_KIT_E2E and the mark of that image every
scenario here is skipped, also one named on the command line, which `collect_ignore` in tests/conftest.py does not cover."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
VERSION = (ROOT / "VERSION").read_text().strip()
USER_PATH = "/usr/local/bin:/usr/bin:/bin"
HERE = Path(__file__).resolve().parent
# Made only by tests/e2e/Dockerfile. HERDR_KIT_E2E alone can be left over or inherited on a host.
CONTAINER_MARK = Path("/etc/herdr-kit-e2e-container")


def in_container():
    return bool(os.environ.get("HERDR_KIT_E2E")) and CONTAINER_MARK.is_file()


def pytest_collection_modifyitems(items):
    """On a host, skip the scenarios of this folder. pytest hands this hook every collected item, so filter by path."""
    if in_container():
        return
    skip = pytest.mark.skip(reason="end-to-end scenarios run in a container: scripts/e2e.sh")
    for item in items:
        if HERE in item.path.resolve().parents:
            item.add_marker(skip)


def stop_herdr_servers():
    """Stop every Herdr process, only in the container: on a host they are the user's own."""
    if in_container():
        subprocess.run(["pkill", "-x", "herdr"], capture_output=True)


def git(cwd, *args):
    subprocess.run(["git", "-c", "user.name=e2e", "-c", "user.email=e2e@example.invalid", *args], cwd=cwd,
                   check=True, capture_output=True)


def make_repo(tmp, branch="main", tag=True):
    """A clone source made of the tree under test: one commit on `branch`, tagged with VERSION unless tag=False."""
    repo = tmp / f"source-{branch}-{'tag' if tag else 'notag'}"
    shutil.copytree(ROOT, repo, ignore=shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache"))
    git(repo, "init", "--quiet", "--initial-branch", branch)
    git(repo, "add", "--all")
    git(repo, "commit", "--quiet", "--message", "tree under test")
    if tag:
        git(repo, "tag", "--annotate", f"v{VERSION}", "--message", f"herdr-kit {VERSION}")
    return repo


@pytest.fixture(scope="session")
def source(tmp_path_factory):
    return make_repo(tmp_path_factory.mktemp("src"))


class Machine:
    def __init__(self, root, shell):
        self.home = root / "home"
        shutil.copytree("/etc/skel", self.home)
        self.shell = shell

    def run(self, script, check=True, terminal=True, env=None, timeout=300, cwd=None):
        """`script` in a new login shell; terminal=True also makes it interactive, as a terminal window does
        (its rc file is read, so `hk` is there once the installer added it)."""
        argv = [f"/bin/{self.shell}", "-lic" if terminal else "-lc", script]
        base = {"HOME": str(self.home), "USER": "e2e", "LOGNAME": "e2e", "SHELL": f"/bin/{self.shell}",
                "PATH": USER_PATH, "TERM": "dumb", "LANG": "C.UTF-8"}
        p = subprocess.run(argv, env={**base, **(env or {})}, cwd=cwd or self.home, capture_output=True, text=True,
                           timeout=timeout, stdin=subprocess.DEVNULL)
        if check and p.returncode:
            raise AssertionError(f"{self.shell}: {script!r} exited {p.returncode}\n--- stdout\n{p.stdout}\n--- stderr\n"
                                 f"{p.stderr}")
        return p

    def install(self, source, *args):
        return self.run(f"HERDR_KIT_SOURCE={source} sh {source}/install.sh --yes {' '.join(args)}", terminal=False)


@pytest.fixture
def machine(tmp_path):
    made = []

    def make(shell="zsh"):
        m = Machine(tmp_path / shell, shell)
        made.append(m)
        return m
    yield make
    # Herdr servers outlive the shell that started them; one scenario's servers never reach the next.
    stop_herdr_servers()


@pytest.fixture
def installed(machine, source):
    def make(shell="zsh"):
        m = machine(shell)
        m.install(source)
        return m
    return make
