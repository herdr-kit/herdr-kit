# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""A new computer: the installer, then `hk` in a new terminal, then `hk doctor`."""

import pytest

from conftest import VERSION, make_repo


@pytest.mark.parametrize("shell", ["zsh", "bash"])
def test_fresh_install_gives_hk_in_a_new_terminal_and_a_clean_doctor(machine, source, shell):
    m = machine(shell)
    out = m.install(source).stdout
    assert f"herdr-kit {VERSION}" in out
    p = m.run("command -v hk && hk version")
    assert VERSION in p.stdout
    p = m.run("hk doctor", check=False)
    assert p.returncode == 0, p.stdout + p.stderr
    assert "✗" not in p.stdout, p.stdout


def test_installer_reruns_without_changes(machine, source):
    m = machine("zsh")
    m.install(source)
    rc = (m.home / ".zshrc").read_text()
    m.install(source)
    assert (m.home / ".zshrc").read_text() == rc


def test_installer_takes_a_mirror_whose_default_branch_is_not_main(machine, tmp_path):
    m = machine("bash")
    m.install(make_repo(tmp_path, branch="master", tag=False))
    assert VERSION in m.run("hk version").stdout
