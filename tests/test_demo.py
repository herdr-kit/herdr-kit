# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""docs/demo/demo.sh prints a transcript of real commands run in a throwaway home: no Herdr, no network, no gh."""

import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DEMO = ROOT / "docs" / "demo" / "demo.sh"
TOOLS = ("sh", "env", "mkdir", "mktemp", "rm", "awk", "sed", "git", "dirname", "cat", "date")


def _tool(name: str) -> str:
    for directory in os.environ["PATH"].split(os.pathsep):
        candidate = Path(directory) / name
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    pytest.skip(f"{name} is not installed")


@pytest.fixture
def bare_path(tmp_path):
    """A PATH of symlinks to the few tools the demo needs: no herdr, no gh, no curl."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name in TOOLS:
        (bin_dir / name).symlink_to(_tool(name))
    (bin_dir / "python3").symlink_to(os.path.realpath(sys.executable))
    return bin_dir


def library_env() -> dict[str, str]:
    """What a stripped environment must keep for the interpreter to start: a Python from a toolcache (setup-python on a runner) is a
    shared-library build that finds libpython through LD_LIBRARY_PATH. Read when called, so a test can set it."""
    return {k: os.environ[k] for k in ("LD_LIBRARY_PATH",) if k in os.environ}


def _env(path, home, **extra):
    return {"PATH": str(path), "HOME": str(home), **library_env(), **extra}


def _run(script, path, home, **extra):
    env = _env(path, home, **extra)
    return subprocess.run(["sh", str(script)], env=env, capture_output=True, text=True, timeout=120, cwd=str(home))


def _listing(home):
    return sorted(str(p.relative_to(home)) for p in home.rglob("*"))


def test_the_demo_runs_without_herdr_network_or_gh(bare_path, tmp_path):
    home = tmp_path / "sentinel"
    home.mkdir()
    r = _run(DEMO, bare_path, home)
    assert r.returncode == 0, r.stderr
    assert r.stderr == ""
    for typed in ("$ hk add", "$ hk projects", "$ hk inbox send", "$ hk inbox list", "$ hk inbox read"):
        assert typed in r.stdout
    assert "PR 12 merged at 14:05" in r.stdout
    assert "queued for default/api (<id>)" in r.stdout
    assert "oldest <time>" in r.stdout


def test_the_demo_touches_nothing_of_the_callers_home(bare_path, tmp_path):
    home = tmp_path / "sentinel"
    (home / "keep").mkdir(parents=True)
    (home / "keep" / "note.txt").write_text("mine")
    before = _listing(home)
    r = _run(DEMO, bare_path, home)
    assert r.returncode == 0, r.stderr
    assert _listing(home) == before
    assert (home / "keep" / "note.txt").read_text() == "mine"


def test_the_control_variant_that_keeps_the_callers_home_is_caught(bare_path, tmp_path):
    """The assertion above has teeth: a copy of the script that hands the caller's HOME to hk changes the listing."""
    text = DEMO.read_text(encoding="utf-8")
    assert 'HOME="$WORK/demo-home"' in text
    variant_dir = tmp_path / "variant"
    variant_dir.mkdir()
    variant = variant_dir / "demo.sh"
    variant.write_text(text.replace('HOME="$WORK/demo-home"', 'HOME="$HOME"'), encoding="utf-8")
    home = tmp_path / "sentinel"
    home.mkdir()
    before = _listing(home)
    # HK names the launcher: the copy does not sit next to bin/.
    r = _run(variant, bare_path, home, HK=str(ROOT / "bin" / "herdr-kit"))
    assert r.returncode == 0, r.stderr
    assert _listing(home) != before


HOME_ASSIGNMENT = 'HOME="$WORK/demo-home"'


def env_lines_without_the_demo_home(text: str) -> list[str]:
    """The lines of a demo script that start a program under `env -i` and do not give it the throwaway HOME. Without HOME, Python
    falls back to the passwd home, which is the caller's real one, and the sentinel-home test above would not see it."""
    code = [line.strip() for line in text.splitlines() if not line.lstrip().startswith("#")]
    return [line for line in code if "env -i" in line and HOME_ASSIGNMENT not in line]


def test_every_env_line_of_the_demo_sets_the_throwaway_home():
    text = DEMO.read_text(encoding="utf-8")
    commands = sum("env -i" in line for line in text.splitlines() if not line.lstrip().startswith("#"))
    assert commands >= 2, "the demo has fewer env -i lines than the hk call and the git init"
    assert env_lines_without_the_demo_home(text) == []
    # positive controls, on the TEXT only (a mutant script is never run: without HOME it would use the real home): a copy
    # whose hk call has no HOME= is reported, and so is one whose HOME is the caller's
    hk_call = 'env -i PATH="$PATH" HOME="$WORK/demo-home" PYTHONDONTWRITEBYTECODE=1 ${LD_LIBRARY_PATH:+LD_LIBRARY_PATH="$LD_LIBRARY_PATH"} "$HK"'
    assert hk_call in text
    mutant = text.replace(hk_call, 'env -i PATH="$PATH" PYTHONDONTWRITEBYTECODE=1 "$HK"')
    reported = env_lines_without_the_demo_home(mutant)
    assert len(reported) == 1 and 'PYTHONDONTWRITEBYTECODE=1 "$HK"' in reported[0], reported
    assert len(env_lines_without_the_demo_home(text.replace(HOME_ASSIGNMENT, 'HOME="$HOME"'))) == commands


def test_the_output_has_no_machine_detail(bare_path, tmp_path):
    home = tmp_path / "sentinel"
    home.mkdir()
    r = _run(DEMO, bare_path, home)
    assert r.returncode == 0, r.stderr
    for fragment in ("/Users/", "/home/", "/private/", "/var/", "/tmp/", str(tmp_path), str(ROOT)):
        assert fragment not in r.stdout
    assert not re.search(r"\d{4}-\d{2}-\d{2}", r.stdout)
    assert not re.search(r"\d{10,}-[0-9a-f]{6}", r.stdout)


def test_a_temporary_folder_with_pattern_characters_changes_nothing(bare_path, tmp_path):
    """The throwaway home is replaced as a literal string. A temporary folder whose name holds characters that mean something in a
    regular expression or in a sed replacement gives the same transcript as an ordinary one, and never shows in it."""
    home = tmp_path / "sentinel"
    home.mkdir()
    ordinary = _run(DEMO, bare_path, home)
    assert ordinary.returncode == 0, ordinary.stderr
    odd = tmp_path / "w [1]*&|\\x"
    mktemp = bare_path / "mktemp"
    mktemp.unlink()
    used = tmp_path / "shim-used"
    mktemp.write_text(f"#!/bin/sh\n: >{shlex.quote(str(used))}\nmkdir -p {shlex.quote(str(odd))} && printf '%s\\n' {shlex.quote(str(odd))}\n",
                      encoding="utf-8")
    mktemp.chmod(0o755)
    r = _run(DEMO, bare_path, home)
    assert r.returncode == 0, r.stderr
    assert r.stderr == ""
    assert used.exists(), "the demo did not call the mktemp of the test"
    assert not odd.exists(), "the demo left its work folder behind"
    assert r.stdout == ordinary.stdout
    assert str(tmp_path) not in r.stdout


def test_a_failing_awk_fails_the_demo(bare_path, tmp_path):
    """The step that replaces the home is not allowed to fail silently: no exit 0 with an empty transcript."""
    home = tmp_path / "sentinel"
    home.mkdir()
    awk = bare_path / "awk"
    awk.unlink()
    awk.write_text("#!/bin/sh\necho 'awk of the test ran' >&2\nexit 1\n", encoding="utf-8")
    awk.chmod(0o755)
    r = _run(DEMO, bare_path, home)
    assert "awk of the test ran" in r.stderr, r.stderr
    assert r.returncode != 0
    assert r.stdout == ""


def test_the_demo_removes_its_work_folder(bare_path, tmp_path):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    home = tmp_path / "sentinel"
    home.mkdir()
    r = _run(DEMO, bare_path, home, TMPDIR=str(scratch))
    assert r.returncode == 0, r.stderr
    assert list(scratch.iterdir()) == []


def test_every_command_of_the_demo_runs_without_writing_bytecode(bare_path, tmp_path):
    """A run from a checkout must leave no .pyc files in it (an exported tree is scanned for binary files): `env -i` drops
    the caller's PYTHONDONTWRITEBYTECODE, so the script sets it itself for each command."""
    record = tmp_path / "record"
    launcher = tmp_path / "launcher"
    launcher.write_text(f'#!/bin/sh\necho "[$PYTHONDONTWRITEBYTECODE]" >> "{record}"\n', encoding="utf-8")
    launcher.chmod(0o755)
    home = tmp_path / "sentinel"
    home.mkdir()
    r = _run(DEMO, bare_path, home, HK=str(launcher))
    assert r.returncode == 0, r.stderr
    seen = record.read_text(encoding="utf-8").split()
    assert len(seen) >= 4 and set(seen) == {"[1]"}, seen


HK_CALL = 'env -i PATH="$PATH" HOME="$WORK/demo-home" PYTHONDONTWRITEBYTECODE=1 ${LD_LIBRARY_PATH:+LD_LIBRARY_PATH="$LD_LIBRARY_PATH"} "$HK"'


def hk_call_forwards_the_library_path(text: str) -> bool:
    """True when the line that runs hk under `env -i` passes LD_LIBRARY_PATH on, and only when the caller set it."""
    lines = [line for line in text.splitlines() if "env -i" in line and '"$HK"' in line]
    return len(lines) == 1 and '${LD_LIBRARY_PATH:+LD_LIBRARY_PATH="$LD_LIBRARY_PATH"}' in lines[0]


def test_the_demo_forwards_ld_library_path_to_hk_when_the_caller_has_it_and_nothing_else(bare_path, tmp_path):
    """`env -i` drops LD_LIBRARY_PATH, and a shared-library Python (the toolcache one on a CI runner) then cannot start:
    `libpython3.11.so.1.0: cannot open shared object file`. The script keeps it, only when it is set."""
    record = tmp_path / "record"
    launcher = tmp_path / "launcher"
    launcher.write_text(f'#!/bin/sh\necho "[${{LD_LIBRARY_PATH-unset}}|${{SOME_OTHER_VARIABLE-unset}}]" >> "{record}"\n', encoding="utf-8")
    launcher.chmod(0o755)
    home = tmp_path / "sentinel"
    home.mkdir()
    libdir = tmp_path / "some lib dir"             # a space: the value must survive as one word
    libdir.mkdir()
    base = {"PATH": str(bare_path), "HOME": str(home), "HK": str(launcher), "SOME_OTHER_VARIABLE": "leaks"}
    r = subprocess.run(["sh", str(DEMO)], env={**base, "LD_LIBRARY_PATH": str(libdir)}, capture_output=True, text=True, timeout=120,
                       cwd=str(home))
    assert r.returncode == 0, r.stderr
    seen = set(record.read_text(encoding="utf-8").split("\n")) - {""}
    assert seen == {f"[{libdir}|unset]"}, seen                      # forwarded, and nothing else of the caller's environment
    record.unlink()
    r = subprocess.run(["sh", str(DEMO)], env=base, capture_output=True, text=True, timeout=120, cwd=str(home))
    assert r.returncode == 0, r.stderr
    assert set(record.read_text(encoding="utf-8").split("\n")) - {""} == {"[unset|unset]"}       # not set by the caller: not set for hk


def test_the_demo_script_text_forwards_the_library_path_and_the_check_sees_a_missing_forwarding():
    text = DEMO.read_text(encoding="utf-8")
    assert HK_CALL in text and hk_call_forwards_the_library_path(text)
    mutant = text.replace(' ${LD_LIBRARY_PATH:+LD_LIBRARY_PATH="$LD_LIBRARY_PATH"}', "")
    assert mutant != text and not hk_call_forwards_the_library_path(mutant)
    assert not hk_call_forwards_the_library_path(text.replace("${LD_LIBRARY_PATH:+", "${LD_LIBRARY_PATH-"))     # unconditional: not the same
    assert env_lines_without_the_demo_home(text) == []                         # the HOME guard above still holds for the new line
    header = " ".join(line.lstrip("# ") for line in text.splitlines()[:20] if line.startswith("#"))
    assert "LD_LIBRARY_PATH" in " ".join(header.split()) and "a shared Python needs it" in " ".join(header.split())   # said honestly


def test_the_test_helpers_pass_the_library_path_on_when_it_is_set(monkeypatch, tmp_path):
    monkeypatch.delenv("LD_LIBRARY_PATH", raising=False)
    assert "LD_LIBRARY_PATH" not in _env(tmp_path, tmp_path)
    monkeypatch.setenv("LD_LIBRARY_PATH", str(tmp_path))
    assert _env(tmp_path, tmp_path)["LD_LIBRARY_PATH"] == str(tmp_path)
    assert set(_env(tmp_path, tmp_path)) == {"PATH", "HOME", "LD_LIBRARY_PATH"}          # and nothing else of the caller's environment
