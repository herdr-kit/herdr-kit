# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""install.sh: installing Herdr from the network needs a yes (asked on a terminal, or --yes)."""

import os
import shutil
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from stripped_env import library_env

ROOT = Path(__file__).resolve().parents[1]


pytestmark = pytest.mark.skipif(sys.platform not in ("darwin", "linux") or shutil.which("sh") is None,
                                reason="needs a POSIX shell")


def run_installer(tmp_path, *args, shims=None, extra_env=None, terminal=False):
    """install.sh with no Herdr on PATH, a stub curl that only records its call, and no controlling terminal.

    shims: name -> script text, written into the PATH folder instead of the real tool.
    terminal: give the installer a pseudo-terminal as its controlling terminal (see run_on_a_terminal)."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    (bin_dir / "curl").write_text(f'#!/bin/sh\necho "$*" >> "{tmp_path}/curl-calls"\n')
    (bin_dir / "curl").chmod(0o755)
    (bin_dir / "python3").symlink_to(sys.executable)
    shims = shims or {}
    for tool in ("sh", "git", "uname", "sed", "head", "cat", "dirname", "mkdir", "printf", "ln", "touch", "rm", "grep", "readlink"):
        found = shutil.which(tool)
        if found and tool not in shims:
            (bin_dir / tool).symlink_to(found)
    for name, text in shims.items():
        (bin_dir / name).write_text(text)
        (bin_dir / name).chmod(0o755)
    env = {"PATH": str(bin_dir), "HOME": str(tmp_path / "home"), **library_env(), **(extra_env or {})}
    cmd = [shutil.which("sh"), str(ROOT / "install.sh"), *args]
    if terminal:
        return run_on_a_terminal(cmd, env)
    # start_new_session: no controlling terminal, so /dev/tty cannot be opened (as under `curl | sh` in CI).
    return subprocess.run(cmd, capture_output=True, text=True, env=env, stdin=subprocess.DEVNULL,
                          start_new_session=True, timeout=60)


def run_on_a_terminal(cmd, env):
    """`cmd` in a new session whose controlling terminal is a fresh pseudo-terminal, so /dev/tty opens; stdin, stdout and
    stderr are as in the run without one. Nothing is ever typed there: whatever asks would wait, so the whole session is
    killed after the timeout."""
    import fcntl
    import termios

    master, slave = os.openpty()
    try:
        # preexec_fn runs after the new session is made: its leader takes the pseudo-terminal.
        p = subprocess.Popen(cmd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             text=True, start_new_session=True,
                             preexec_fn=lambda: fcntl.ioctl(slave, termios.TIOCSCTTY, 0))
        try:
            out, err = p.communicate(timeout=30)
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            p.communicate(timeout=10)
            raise
    finally:
        os.close(slave)
        os.close(master)
    return subprocess.CompletedProcess(cmd, p.returncode, out, err)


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


def git_shim(log, config="exit 1", run="exit 1"):
    """`git config` runs `config` and is not logged (a question, not a clone); every other call is logged, then runs `run`."""
    return (f'#!/bin/sh\nif [ "$1" = config ]; then {config}; fi\n'
            f'echo "git $* | GIT_TERMINAL_PROMPT=${{GIT_TERMINAL_PROMPT-unset}} | SSH=${{GIT_SSH_COMMAND-unset}}" >> "{log}"\n'
            f'{run}\n')


def field(call, n):
    return call.split(" | ")[n]


def clone_shims(tmp_path, gh_authenticated=None):
    """A git that logs every call (argv, whether git may prompt, the ssh command) and fails it; optionally a gh."""
    log = tmp_path / "clone-calls"
    shims = {
        "herdr": "#!/bin/sh\necho 'herdr 0'\n",
        "git": git_shim(log),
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
    assert field(calls[0], 1) == "GIT_TERMINAL_PROMPT=0", "git may prompt for a password in the HTTPS try"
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
    assert field(calls[0], 1) == "GIT_TERMINAL_PROMPT=0", calls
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


HTTPS_FAILURE = "fatal: unable to access: Could not resolve host"
# Fails nothing itself: on an HTTPS URL it writes a reason to stderr, between an earlier line and a blank one.
HTTPS_SAYS_WHY = f'case "$*" in *https://*) echo "warning: first line" >&2; echo "{HTTPS_FAILURE}" >&2; echo >&2 ;; esac'


def test_a_failed_https_try_says_why_when_ssh_fails_too(tmp_path):
    shims = clone_shims(tmp_path)
    shims["git"] = git_shim(tmp_path / "clone-calls", run=f"{HTTPS_SAYS_WHY}\nexit 1")
    p = run_installer(tmp_path, "--yes", shims=shims, extra_env={"HERDR_KIT_REPO": CLONE_REPO})
    assert p.returncode == 1
    assert f"  HTTPS: {HTTPS_FAILURE}\n" in p.stderr, p.stdout + p.stderr
    assert "warning: first line" not in p.stdout + p.stderr
    assert p.stderr.index("HTTPS: ") < p.stderr.index(f"could not clone {CLONE_REPO}"), p.stderr


@pytest.mark.parametrize("args", [("--yes",), ()], ids=["yes", "no-terminal"])
def test_ssh_never_prompts_when_nobody_can_be_asked(tmp_path, args):
    run_installer(tmp_path, *args, shims=clone_shims(tmp_path), extra_env={"HERDR_KIT_REPO": CLONE_REPO})
    calls = clone_calls(tmp_path)
    assert len(calls) == 2 and f"git@github.com:{CLONE_REPO}.git" in calls[1], calls
    assert field(calls[1], 2) == "SSH=ssh -o BatchMode=yes", calls
    assert field(calls[0], 2) == "SSH=unset", calls          # set for the SSH try only


AGENT_HINT = "load an SSH key that has a passphrase into ssh-agent first (ssh-add)"


@pytest.mark.parametrize("args", [("--yes",), ()], ids=["yes", "no-terminal"])
def test_where_nobody_can_be_asked_a_failed_ssh_try_names_ssh_agent(tmp_path, args):
    p = run_installer(tmp_path, *args, shims=clone_shims(tmp_path), extra_env={"HERDR_KIT_REPO": CLONE_REPO})
    assert p.returncode == 1
    line = next(line for line in p.stderr.splitlines() if f"could not clone {CLONE_REPO}" in line)
    assert AGENT_HINT in line and "set up an SSH key for GitHub" in line, p.stderr


@pytest.mark.parametrize("args, expected", [((), "SSH=unset"), (("--yes",), "SSH=ssh -o BatchMode=yes")],
                         ids=["someone-to-ask", "yes"])
def test_on_a_terminal_ssh_may_prompt_unless_yes(tmp_path, args, expected):
    p = run_installer(tmp_path, *args, shims=clone_shims(tmp_path), extra_env={"HERDR_KIT_REPO": CLONE_REPO},
                      terminal=True)
    calls = clone_calls(tmp_path)
    assert len(calls) == 2 and f"git@github.com:{CLONE_REPO}.git" in calls[1], calls
    assert field(calls[1], 2) == expected, calls
    assert p.returncode == 1 and f"could not clone {CLONE_REPO}" in p.stderr, p.stdout + p.stderr
    assert (AGENT_HINT in p.stderr) is bool(args), p.stderr     # who can be asked is asked for the passphrase by ssh


# Answers only when asked from /: like the clone itself, the question ignores the config of a surrounding repository.
CONFIGURED_SSH = ('if [ "$*" = "config --get core.sshCommand" ] && [ "$PWD" = / ]; '
                  'then echo "ssh -F /c"; exit 0; fi; exit 1')


@pytest.mark.parametrize("extra, config, expected", [
    ({"GIT_SSH_COMMAND": "ssh -i /k"}, CONFIGURED_SSH, "SSH=ssh -i /k -o BatchMode=yes"),
    ({"GIT_SSH": "/usr/bin/myssh"}, "exit 1", "SSH=unset"),
    ({}, CONFIGURED_SSH, "SSH=ssh -F /c -o BatchMode=yes"),
    ({"GIT_SSH": "/usr/bin/myssh"}, CONFIGURED_SSH, "SSH=ssh -F /c -o BatchMode=yes"),   # git prefers the config
], ids=["GIT_SSH_COMMAND", "GIT_SSH", "core.sshCommand", "core.sshCommand-over-GIT_SSH"])
def test_the_users_ssh_command_is_kept(tmp_path, extra, config, expected):
    shims = clone_shims(tmp_path)
    shims["git"] = git_shim(tmp_path / "clone-calls", config=config)
    run_installer(tmp_path, "--yes", shims=shims, extra_env={"HERDR_KIT_REPO": CLONE_REPO, **extra})
    calls = clone_calls(tmp_path)
    assert len(calls) == 2, calls
    assert field(calls[1], 2) == expected, calls


def fixture_repository(tmp_path):
    """A one-commit stand-in for herdr-kit with a release tag, built with the real git and no outside configuration."""
    repo = tmp_path / "fixture"
    (repo / "bin").mkdir(parents=True)
    (repo / "VERSION").write_text("9.9.9\n")
    (repo / "bin" / "herdr-kit").write_text('#!/bin/sh\necho "stub $*"\n')
    (repo / "bin" / "herdr-kit").chmod(0o755)
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path / "fixture-home"), "GIT_CONFIG_NOSYSTEM": "1",
           "GIT_AUTHOR_NAME": "Fixture", "GIT_AUTHOR_EMAIL": "fixture@example.com",
           "GIT_COMMITTER_NAME": "Fixture", "GIT_COMMITTER_EMAIL": "fixture@example.com", **library_env()}
    for cmd in (["init", "--quiet"], ["add", "."], ["commit", "--quiet", "-m", "fixture"], ["tag", "v9.9.9"]):
        subprocess.run([shutil.which("git"), "-C", str(repo), *cmd], check=True, capture_output=True, env=env)
    return repo


def install_from_fixture(tmp_path, url, before="", args=("--yes",), terminal=False, extra_shims=None):
    """The installer (with --yes unless `args` says otherwise) and a git that logs, serves the clone of `url` from the
    fixture repository, fails every other clone and is the real git for everything else. `before` is shell run first on
    every logged call."""
    repo = fixture_repository(tmp_path)
    real = shutil.which("git")
    run = (f'{before}\n'
           f'if [ "$1 $2 $3" = "clone --quiet {url}" ]; then exec "{real}" clone --quiet "{repo}" "$4"; fi\n'
           f'if [ "$1" = clone ]; then exit 1; fi\n'
           f'exec "{real}" "$@"')
    shims = {"herdr": "#!/bin/sh\necho 'herdr 0'\n",
             "git": git_shim(tmp_path / "clone-calls", config=f'exec "{real}" "$@"', run=run), **(extra_shims or {})}
    return run_installer(tmp_path, *args, shims=shims, terminal=terminal,
                         extra_env={"HERDR_KIT_REPO": CLONE_REPO, "GIT_CONFIG_NOSYSTEM": "1"})


def test_the_installer_links_hk_next_to_herdr_kit(tmp_path):
    """`hk` as a command too: a shell that never read the rc file (an agent's shell without its snapshot) has no
    shell function."""
    p = install_from_fixture(tmp_path, f"https://github.com/{CLONE_REPO}.git")
    assert p.returncode == 0, p.stdout + p.stderr
    ubin = tmp_path / "home" / ".local" / "bin"
    assert os.readlink(ubin / "hk") == os.readlink(ubin / "herdr-kit")
    assert f"command: {ubin / 'hk'}" in p.stdout, p.stdout


def test_an_install_into_another_folder_moves_hk_with_herdr_kit(tmp_path):
    """`hk` linked by an earlier install (to a copy that may be gone) follows `herdr-kit` to the new copy."""
    ubin = tmp_path / "home" / ".local" / "bin"
    ubin.mkdir(parents=True)
    (ubin / "hk").symlink_to(tmp_path / "old" / "bin" / "herdr-kit")
    p = install_from_fixture(tmp_path, f"https://github.com/{CLONE_REPO}.git")
    assert p.returncode == 0, p.stdout + p.stderr
    assert os.readlink(ubin / "hk") == os.readlink(ubin / "herdr-kit")
    assert f"command: {ubin / 'hk'}" in p.stdout and "stays a shell function" not in p.stdout, p.stdout


def test_the_installer_keeps_a_file_named_hk(tmp_path):
    ubin = tmp_path / "home" / ".local" / "bin"
    ubin.mkdir(parents=True)
    (ubin / "hk").write_text("#!/bin/sh\necho git hooks\n")
    p = install_from_fixture(tmp_path, f"https://github.com/{CLONE_REPO}.git")
    assert p.returncode == 0, p.stdout + p.stderr
    assert (ubin / "hk").read_text() == "#!/bin/sh\necho git hooks\n"
    assert "hk stays a shell function" in p.stdout, p.stdout


def test_the_installer_does_not_shadow_another_hk_on_path(tmp_path):
    p = install_from_fixture(tmp_path, f"https://github.com/{CLONE_REPO}.git",
                             extra_shims={"hk": "#!/bin/sh\necho git hooks\n"})
    assert p.returncode == 0, p.stdout + p.stderr
    assert not os.path.lexists(tmp_path / "home" / ".local" / "bin" / "hk")
    assert "hk stays a shell function" in p.stdout, p.stdout


def logged_clones(tmp_path):
    return [c for c in clone_calls(tmp_path) if c.startswith("git clone ")]


def test_a_public_repository_installs_over_https_without_gh(tmp_path):
    p = install_from_fixture(tmp_path, f"https://github.com/{CLONE_REPO}.git")
    out = p.stdout + p.stderr
    assert p.returncode == 0, out
    assert len(logged_clones(tmp_path)) == 1, clone_calls(tmp_path)
    assert not any("git@" in c for c in clone_calls(tmp_path)), clone_calls(tmp_path)
    assert "herdr-kit 9.9.9 in" in out and "stub init --yes" in out, out
    assert "HTTPS:" not in out, out


@pytest.mark.parametrize("args, terminal, wizard", [
    ((), False, "stub init --yes\n"),
    ((), True, "stub init\n"),
    (("--yes",), True, "stub init --yes\n"),
], ids=["no-terminal", "terminal", "terminal-yes"])
def test_the_wizard_asks_only_where_someone_can_be_asked(tmp_path, args, terminal, wizard):
    p = install_from_fixture(tmp_path, f"https://github.com/{CLONE_REPO}.git", args=args, terminal=terminal)
    assert p.returncode == 0, p.stdout + p.stderr
    assert p.stdout.endswith(wizard), p.stdout + p.stderr


def test_a_working_ssh_fallback_is_quiet_about_https(tmp_path):
    p = install_from_fixture(tmp_path, f"git@github.com:{CLONE_REPO}.git", before=HTTPS_SAYS_WHY)
    out = p.stdout + p.stderr
    assert p.returncode == 0, out
    assert len(logged_clones(tmp_path)) == 2, clone_calls(tmp_path)
    assert "herdr-kit 9.9.9 in" in out and "stub init --yes" in out, out
    assert HTTPS_FAILURE not in out and "HTTPS:" not in out, out
