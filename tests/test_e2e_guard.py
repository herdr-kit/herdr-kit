# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The guard of tests/e2e/conftest.py on a host. No test here runs a real scenario: a scenario acts on the machine it runs
on. The child pytest gets a throwaway tree with a copy of that conftest and a synthetic scenario that requests no fixture
and only fails."""

import importlib.util
import os
import shutil
import site
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
E2E_CONFTEST = ROOT / "tests" / "e2e" / "conftest.py"
RAN = "the synthetic scenario ran"
MARK = "/etc/herdr-kit-e2e-container"           # the file that only the image of the scenarios has
# Writes down the HOME and the pkill that anything running beside it would get, then fails.
SCENARIO = f"""import os
import shutil
from pathlib import Path


def test_scenario():
    Path("seen").write_text(os.environ["HOME"] + "\\n" + str(shutil.which("pkill")) + "\\n")
    raise AssertionError({RAN!r})
"""


def run_synthetic_tree(tmp_path, mark=False, **env):
    """pytest on a synthetic scenario and on a passing test outside tests/e2e, in a tree of their own: its own pytest.ini,
    and neither HERDR_KIT_E2E nor extra pytest options from the caller unless `env` gives them. The child runs on this
    machine, also with HERDR_KIT_E2E: its HOME is a throwaway one and the first `pkill` on its PATH does nothing. The
    copied conftest looks for the container's mark in the test's own folder; `mark` puts it there."""
    tree = tmp_path / "tree"
    (tree / "tests" / "e2e").mkdir(parents=True)
    here = tmp_path / "container-mark"
    if mark:
        here.touch()
    conftest = E2E_CONFTEST.read_text(encoding="utf-8")
    assert conftest.count(f'"{MARK}"') == 1
    (tree / "tests" / "e2e" / "conftest.py").write_text(conftest.replace(f'"{MARK}"', repr(str(here))), encoding="utf-8")
    shutil.copy(ROOT / "VERSION", tree / "VERSION")                     # the conftest reads it at import
    (tree / "pytest.ini").write_text("[pytest]\n")
    (tree / "tests" / "e2e" / "test_scenario.py").write_text(SCENARIO)
    (tree / "tests" / "test_outside.py").write_text("def test_outside():\n    pass\n")
    home, stubs = tmp_path / "home", tmp_path / "stubs"
    home.mkdir()
    stubs.mkdir()
    (stubs / "pkill").write_text("#!/bin/sh\nexit 0\n")
    (stubs / "pkill").chmod(0o755)
    base = {k: v for k, v in os.environ.items()
            if k not in ("PYTEST_ADDOPTS", "PYTEST_PLUGINS", "ZDOTDIR") and not k.startswith(("HERDR_", "XDG_"))}
    base.update(HOME=str(home), PATH=f"{stubs}{os.pathsep}{os.environ['PATH']}",
                PYTHONUSERBASE=site.getuserbase())                      # a pytest installed for the user stays importable
    return subprocess.run([sys.executable, "-m", "pytest", "-q", "-rs", "-p", "no:cacheprovider",
                           "tests/e2e/test_scenario.py", "tests/test_outside.py"],
                          cwd=tree, env={**base, **env}, capture_output=True, text=True, timeout=120)


@pytest.mark.parametrize("mark, env", [(False, {}), (False, {"HERDR_KIT_E2E": "1"}), (True, {})],
                         ids=["a host", "a host with the variable", "the mark without the variable"])
def test_a_scenario_asked_for_on_a_host_is_skipped_with_the_reason(tmp_path, mark, env):
    p = run_synthetic_tree(tmp_path, mark, **env)
    out = p.stdout + p.stderr
    assert p.returncode == 0, out
    assert "1 passed, 1 skipped" in out, out                            # the test outside tests/e2e is not touched
    assert "end-to-end scenarios run in a container: scripts/e2e.sh" in out, out
    assert RAN not in out, out


def test_in_the_container_a_scenario_runs(tmp_path):
    p = run_synthetic_tree(tmp_path, True, HERDR_KIT_E2E="1")
    out = p.stdout + p.stderr
    assert p.returncode == 1, out
    assert "1 failed, 1 passed" in out and RAN in out, out
    # HERDR_KIT_E2E on a host: whatever a fixture or hook did there, it would find a throwaway home and an inert pkill
    assert (tmp_path / "tree" / "seen").read_text().splitlines() == [str(tmp_path / "home"), str(tmp_path / "stubs" / "pkill")]


@pytest.mark.parametrize("variable, mark, expected", [(False, False, []), (True, False, []), (False, True, []),
                                                      (True, True, [["pkill", "-x", "herdr"]])])
def test_herdr_servers_are_stopped_only_in_the_container(monkeypatch, tmp_path, variable, mark, expected):
    spec = importlib.util.spec_from_file_location("e2e_conftest_under_test", E2E_CONFTEST)
    conftest = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(conftest)
    calls = []
    # Patched before the helper is looked up, in both cases: no state of the code reaches a real pkill from here.
    monkeypatch.setattr(conftest.subprocess, "run", lambda argv, *a, **kw: calls.append(argv))

    def no_process(*a, **kw):
        raise AssertionError(f"a process would have been started: {a}")
    monkeypatch.setattr(conftest.subprocess, "Popen", no_process)
    here = tmp_path / "container-mark"
    if mark:
        here.touch()
    monkeypatch.setattr(conftest, "CONTAINER_MARK", here, raising=False)
    if variable:
        monkeypatch.setenv("HERDR_KIT_E2E", "1")
    else:
        monkeypatch.delenv("HERDR_KIT_E2E", raising=False)
    conftest.stop_herdr_servers()
    assert calls == expected


def test_the_image_of_the_scenarios_makes_the_mark():
    dockerfile = (ROOT / "tests" / "e2e" / "Dockerfile").read_text(encoding="utf-8")
    assert f'CONTAINER_MARK = Path("{MARK}")' in E2E_CONFTEST.read_text(encoding="utf-8")
    assert f"touch {MARK}" in dockerfile
    assert dockerfile.index(f"touch {MARK}") < dockerfile.index("USER e2e")      # made by root, before the user is left
