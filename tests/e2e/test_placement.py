# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Placement on a new computer: two sessions with their own profile, one nearly full and one roomy, a project that
either session may run. In `report` `hk start` leaves the project where it always went and only logs the decision; in
`act` it creates the workspace in the roomy session and nowhere else.

No scenario here installs, updates or uninstalls anything beyond what the `installed` fixture does."""

import json
import time


SESSIONS = """

[[session]]
name = "sf"
env = { CLAUDE_CONFIG_DIR = "~/.claude-full" }

[[session]]
name = "sr"
env = { CLAUDE_CONFIG_DIR = "~/.claude-roomy" }
"""


def snapshot(usage_dir, profile, pct, now):
    """The status line's snapshot of a profile: fresh, its week resets in the future."""
    (usage_dir / f"{profile}.json").write_text(json.dumps({
        "profile": profile, "at": int(now), "seven_day_pct": pct, "seven_day_resets_at": str(int(now) + 3 * 86400),
        "five_hour_pct": 5, "five_hour_resets_at": str(int(now) + 3600)}) + "\n")


def workspaces(m, session):
    out = m.run(f"herdr --session {session} workspace list", check=False).stdout
    try:
        return [w["label"] for w in json.loads(out)["result"]["workspaces"]]
    except (ValueError, KeyError):
        return []


def test_start_by_headroom(installed):
    """In `report` the start goes where it always went and the log says "would start proj in sr"; in `act` it lands in
    the roomy session only. (The name is short on purpose: pytest names the HOME after it and a Herdr socket path of a
    named session must fit the 108 bytes of `sun_path`.)"""
    m = installed("zsh")
    home = m.home
    cfg = home / ".config" / "herdr-kit" / "config.toml"
    cfg.write_text(cfg.read_text() + SESSIONS)

    usage_dir = home / "usage"
    usage_dir.mkdir()
    now = time.time()
    snapshot(usage_dir, "claude-full", 90, now)
    snapshot(usage_dir, "claude-roomy", 10, now)

    # The stub `claude` records where it was started (profile and project) and sleeps: that is the evidence of which
    # session ran the agent, since a workspace also exists without one.
    stub = home / "stub"
    stub.mkdir()
    (stub / "claude").write_text('#!/bin/sh\nmkdir -p "$HOME/ran"\n'
                                 'echo "$(basename "$CLAUDE_CONFIG_DIR")" >> "$HOME/ran/$(basename "$PWD")"\n'
                                 'exec sleep 3600\n')
    (stub / "claude").chmod(0o755)
    env = {"HERDR_KIT_USAGE_DIR": str(usage_dir)}

    def hk(command, **kw):
        try:
            return m.run(f'export PATH="$HOME/stub:$PATH"; {command}', env=env, **kw)
        except AssertionError as e:
            logs = m.run("tail -n 30 ~/.cache/herdr-kit/logs/*.log", check=False).stdout
            raise AssertionError(f"{e}\n--- logs\n{logs}") from e

    def ran(project):
        """The profile folders the stub was started under for `project`, after giving the pane a moment to start it."""
        for _ in range(40):
            p = home / "ran" / project
            if p.is_file():
                return p.read_text().split()
            time.sleep(0.25)
        return []

    hk("hk up sf")                  # only sf runs: where `hk start` outside a pane always sent the project
    for name in ("proj", "proj2"):
        m.run(f"mkdir -p ~/code/{name} && git -C ~/code/{name} init --quiet --initial-branch main")
        hk(f"hk add ~/code/{name} --agent claude")
    assert workspaces(m, "sr") == []                             # sr does not run: nothing reached it

    # report (the default): the project goes where `hk start` always sent it, the decision is only logged
    hk("hk start proj")
    assert ran("proj") == [".claude-full"], ran("proj")
    assert workspaces(m, "sr") == []                             # still not running: nothing was placed there
    log = hk("hk placement log").stdout
    assert "would start proj in sr" in log, log

    # act: the second project starts in the roomy session (its server is started for it), under its profile
    cfg.write_text(cfg.read_text() + '\n[placement]\nmode = "act"\n')
    hk("hk start proj2")
    assert ran("proj2") == [".claude-roomy"], ran("proj2")
    assert "proj2" in workspaces(m, "sr")
    assert ran("proj") == [".claude-full"]                       # and nothing else started again
