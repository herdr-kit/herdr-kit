# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""install.sh: installing Herdr from the network needs a yes (asked on a terminal, or --yes)."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]

# A Python outside the default prefix (setup-python on a self-hosted runner) loads libpython through
# LD_LIBRARY_PATH; a stripped environment keeps it so the interpreter still starts.
LIBRARY_ENV = {k: os.environ[k] for k in ("LD_LIBRARY_PATH",) if k in os.environ}


pytestmark = pytest.mark.skipif(sys.platform not in ("darwin", "linux") or shutil.which("sh") is None,
                                reason="needs a POSIX shell")


def run_installer(tmp_path, *args, shims=None, extra_env=None):
    """install.sh with no Herdr on PATH, a stub curl that only records its call, and no controlling terminal.

    shims: name -> script text, written into the PATH folder instead of the real tool."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "curl").write_text(f'#!/bin/sh\necho "$*" >> "{tmp_path}/curl-calls"\n')
    (bin_dir / "curl").chmod(0o755)
    (bin_dir / "python3").symlink_to(sys.executable)
    shims = shims or {}
    for tool in ("sh", "git", "uname", "sed", "head", "cat", "dirname", "mkdir", "printf"):
        found = shutil.which(tool)
        if found and tool not in shims:
            (bin_dir / tool).symlink_to(found)
    for name, text in shims.items():
        (bin_dir / name).write_text(text)
        (bin_dir / name).chmod(0o755)
    env = {"PATH": str(bin_dir), "HOME": str(tmp_path / "home"), **LIBRARY_ENV, **(extra_env or {})}
    # start_new_session: no controlling terminal, so /dev/tty cannot be opened (as under `curl | sh` in CI).
    return subprocess.run([shutil.which("sh"), str(ROOT / "install.sh"), *args], capture_output=True, text=True,
                          env=env, stdin=subprocess.DEVNULL, start_new_session=True, timeout=60)


def test_without_a_terminal_herdr_is_not_installed_unasked(tmp_path):
    p = run_installer(tmp_path)
    assert p.returncode == 1
    assert not (tmp_path / "curl-calls").exists(), "curl | sh ran without a yes"
    assert "re-run with --yes" in p.stdout + p.stderr


def test_yes_installs_herdr(tmp_path):
    p = run_installer(tmp_path, "--yes")
    assert (tmp_path / "curl-calls").read_text().strip() == "-fsSL https://herdr.dev/install.sh"
    assert p.returncode == 1 and "herdr still not on PATH" in p.stdout + p.stderr   # the stub installs nothing


def test_help_prints_the_usage_block_only(tmp_path):
    p = run_installer(tmp_path, "--help")
    assert p.returncode == 0
    assert p.stdout.startswith("# herdr-kit installer."), p.stdout[:80]
    assert "SPDX" not in p.stdout and "set -eu" not in p.stdout


def test_installer_leaves_out_what_update_leaves_out():
    sys.path.insert(0, str(ROOT / "lib"))
    from herdr_kit.update import SPARSE
    words = " ".join(f"'{p}'" for p in SPARSE)
    assert f"sparse-checkout set --no-cone {words}" in (ROOT / "install.sh").read_text()


# The clone block. The repository is a neutral name set through HERDR_KIT_REPO, so these tests read the same in
# the exported tree, where the default owner is replaced.
CLONE_REPO = "example-org/example-kit"


def clone_shims(tmp_path, gh_authenticated=None):
    """A git that logs every call (argv, and whether git may prompt) and fails it; optionally a gh."""
    log = tmp_path / "clone-calls"
    shims = {
        "herdr": "#!/bin/sh\necho 'herdr 0'\n",
        "git": f'#!/bin/sh\necho "git $* | GIT_TERMINAL_PROMPT=${{GIT_TERMINAL_PROMPT-unset}}" >> "{log}"\nexit 1\n',
    }
    if gh_authenticated is not None:
        status = 0 if gh_authenticated else 1
        shims["gh"] = (f'#!/bin/sh\nif [ "$1 $2" = "auth status" ]; then exit {status}; fi\n'
                       f'echo "gh $*" >> "{log}"\nexit 1\n')
    return shims


def clone_calls(tmp_path):
    log = tmp_path / "clone-calls"
    return log.read_text().splitlines() if log.exists() else []


def test_without_gh_the_clone_is_tried_over_https_first(tmp_path):
    p = run_installer(tmp_path, "--yes", shims=clone_shims(tmp_path), extra_env={"HERDR_KIT_REPO": CLONE_REPO})
    calls = clone_calls(tmp_path)
    assert len(calls) == 2, calls
    assert calls[0].startswith("git clone") and f"https://github.com/{CLONE_REPO}.git" in calls[0], calls
    assert calls[0].endswith("| GIT_TERMINAL_PROMPT=0"), "git may prompt for a password in the HTTPS try"
    assert f"git@github.com:{CLONE_REPO}.git" in calls[1], calls
    assert p.returncode == 1
    out = p.stdout + p.stderr
    assert f"could not clone {CLONE_REPO}" in out and "gh auth login" in out and "SSH" in out, out
    assert "network" in out, out          # the usual cause for a public repository, named before the private-repository hints


def test_a_gh_that_is_not_signed_in_is_as_good_as_no_gh(tmp_path):
    """`gh` on PATH but `gh auth status` failing: the clone goes HTTPS first, then SSH, and gh is never asked to clone."""
    p = run_installer(tmp_path, "--yes", shims=clone_shims(tmp_path, gh_authenticated=False),
                      extra_env={"HERDR_KIT_REPO": CLONE_REPO})
    calls = clone_calls(tmp_path)
    assert len(calls) == 2, calls
    assert not any(c.startswith("gh ") for c in calls), calls
    assert calls[0].startswith("git clone") and f"https://github.com/{CLONE_REPO}.git" in calls[0], calls
    assert calls[0].endswith("| GIT_TERMINAL_PROMPT=0"), calls
    assert f"git@github.com:{CLONE_REPO}.git" in calls[1], calls
    assert p.returncode == 1 and f"could not clone {CLONE_REPO}" in p.stdout + p.stderr


def test_with_an_authenticated_gh_the_clone_uses_gh_first(tmp_path):
    p = run_installer(tmp_path, "--yes", shims=clone_shims(tmp_path, gh_authenticated=True),
                      extra_env={"HERDR_KIT_REPO": CLONE_REPO})
    calls = clone_calls(tmp_path)
    assert calls == [f"gh repo clone {CLONE_REPO} {tmp_path}/home/.local/share/herdr-kit -- --quiet"], calls
    assert p.returncode == 1 and f"could not clone {CLONE_REPO}" in p.stdout + p.stderr


def test_a_source_override_is_cloned_as_given(tmp_path):
    source = "https://mirror.example/team/kit.git"
    p = run_installer(tmp_path, "--yes", shims=clone_shims(tmp_path, gh_authenticated=True),
                      extra_env={"HERDR_KIT_REPO": CLONE_REPO, "HERDR_KIT_SOURCE": source})
    calls = clone_calls(tmp_path)
    assert len(calls) == 1 and calls[0].startswith(f"git clone --quiet {source} "), calls
    assert "GIT_TERMINAL_PROMPT=0" not in calls[0]
    assert p.returncode == 1 and f"could not clone {source}" in p.stdout + p.stderr
