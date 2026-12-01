# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Projects on a new computer: `hk add`, `hk up` (Herdr started without a terminal), `hk status`."""

import json

import pytest


def workspaces(m):
    out = m.run("herdr workspace list").stdout
    return [w["label"] for w in json.loads(out)["result"]["workspaces"]]


@pytest.mark.parametrize("shell", ["zsh", "bash"])
def test_added_project_gets_one_workspace_however_often_up_runs(installed, shell):
    m = installed(shell)
    m.run("mkdir -p ~/code/api && git -C ~/code/api init --quiet --initial-branch main")
    m.run("hk add ~/code/api")
    m.run("hk up")
    m.run("hk up")
    assert workspaces(m) == ["api"]
    assert "default" in m.run("hk status").stdout


def test_a_second_project_adds_a_second_workspace(installed):
    m = installed("zsh")
    for name in ("api", "web"):
        m.run(f"mkdir -p ~/code/{name} && git -C ~/code/{name} init --quiet --initial-branch main && hk add ~/code/{name}")
    m.run("hk up")
    assert sorted(workspaces(m)) == ["api", "web"]
