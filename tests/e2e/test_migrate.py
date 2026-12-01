# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`hk migrate` on a new computer: the moved-out ledger with a real Herdr. A ledger entry written by the test says the
agent `kb` of session `sf` moved to `st`; `hk up sf` then starts the other agent of the project and not `kb`, `hk migrate`
refuses while `st` is down, `hk migrate status` shows the entry, and `hk migrate --undo` gives the agent back.

No scenario here calls `hk init`, `uninstall`, `plugins`, `update` or `compact install` beyond what the `installed`
fixture does."""

import json
import time
from pathlib import Path

import pytest

VERSION = (Path(__file__).resolve().parents[2] / "VERSION").read_text().strip()

SESSIONS = """

[[session]]
name = "sf"
env = { CLAUDE_CONFIG_DIR = "~/.claude-f" }

[[session]]
name = "st"
env = { CLAUDE_CONFIG_DIR = "~/.claude-t" }

[[project]]
name = "proj"
path = "~/code/proj"
agent = "claude"
agents = ["Kb", "Bok"]
layout = "split-right"
"""


def test_moved_out_agent_undo(installed):
    """A moved-out agent is not started twice, and `--undo` gives it back. (The name is short on purpose: pytest names the
    HOME after the test and a Herdr socket path of a named session must fit the 108 bytes of `sun_path`.)"""
    m = installed("zsh")
    home = m.home
    cfg = home / ".config" / "herdr-kit" / "config.toml"
    cfg.write_text(cfg.read_text() + SESSIONS)
    m.run("mkdir -p ~/code/proj && git -C ~/code/proj init --quiet --initial-branch main")

    # The stub `claude` appends its arguments to one file and sleeps: that is the evidence of which agents were started
    # (`-n <display name>` is part of every start command).
    stub = home / "stub"
    stub.mkdir()
    (stub / "claude").write_text('#!/bin/sh\nmkdir -p "$HOME/ran"\necho "$*" >> "$HOME/ran/args"\nexec sleep 3600\n')
    (stub / "claude").chmod(0o755)

    def hk(command, **kw):
        try:
            return m.run(f'export PATH="$HOME/stub:$PATH"; {command}', **kw)
        except AssertionError as e:
            logs = m.run("tail -n 30 ~/.cache/herdr-kit/logs/*.log", check=False).stdout
            raise AssertionError(f"{e}\n--- logs\n{logs}") from e

    def started():
        """The display names the stub was started with so far, in order, after giving the panes a moment."""
        args = home / "ran" / "args"
        for _ in range(40):
            if args.is_file() and args.read_text().strip():
                break
            time.sleep(0.25)
        time.sleep(1)           # a second agent starts a little later than the first
        lines = args.read_text().splitlines() if args.is_file() else []
        return [line.split("-n ", 1)[1].split()[0] for line in lines if "-n " in line]

    ledger = home / ".local" / "state" / "herdr-kit" / "migrate" / "out-sf.json"
    ledger.parent.mkdir(parents=True)
    ledger.write_text(json.dumps({"kb": {"to": "st", "sid": "11111111-2222-3333-4444-555555555555", "at": time.time(),
                                         "release": VERSION, "state": "moved"}}))

    # `hk up sf --start proj` starts Bok only: Kb is moved out and the log says where it is
    up = hk("hk up sf --start proj")
    assert started() == ["Bok"], started()
    assert "kb moved to st by hk migrate" in up.stdout + up.stderr, (up.stdout, up.stderr)

    # a migration into a session that does not run is refused before anything is read or stopped
    p = hk("hk migrate sf st --all --dry-run", check=False)
    assert p.returncode != 0, p.stdout
    assert "st is not running" in p.stderr + p.stdout, (p.stdout, p.stderr)

    # the entry is on show
    status = hk("hk migrate status").stdout
    assert "sf/kb" in status and "st" in status and "moved" in status, status

    # undo: the entry is gone and the agent starts in sf again, once
    done = hk("hk migrate --undo sf --agents kb")
    assert "kb" in done.stdout + done.stderr, (done.stdout, done.stderr)
    assert not ledger.exists()
    hk("hk up sf --start proj")
    assert started() == ["Bok", "Kb"], started()
    assert "nothing moved out" in hk("hk migrate status").stdout


@pytest.mark.skip(reason="not runnable yet: Herdr in the container needs a stub `claude` it recognizes as an agent "
                         "(process and screen detection), and the move needs that stub to answer the prepare prompt "
                         "in a transcript and to write `RESUMED id=` from its positional argument; no such stub or "
                         "fake_herdr.py exists in tests/e2e, and the unit suite covers the move against an in-memory Herdr")
def test_three_agents_migrate_one_and_it_resumes_in_the_target(installed):
    """Wanted: sessions `sf` (three agents, one of them the mover) and `st` running; `hk migrate sf st --agents <one>`
    -> the two others see no Herdr call, the mover answers READY and exits, starts in `st` and writes `RESUMED id=<its
    conversation>`; `hk migrate st sf --agents <one>` brings it back; the ledger is empty at the end."""
    installed("zsh")
