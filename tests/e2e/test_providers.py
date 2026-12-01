# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""A Codex project on a new computer (v0.65.0): `hk up --start` runs the `codex` of the machine with the project's model as
`-m`, and nothing of Claude's (`--model`, `-n`) reaches it. The handoff half (a pinned agent is a `left` row of the plan, not a
refusal) is written and skipped, like the handoff and migration scenarios: Herdr in the container does not report a stub
process as an agent, so `agent list` is empty and the plan has nothing to show; the unit suite covers the plan.

A stub `codex` on `PATH` appends its arguments to one file and sleeps, as the stub `claude` of the migration scenario does;
nothing here runs the real `codex`. No scenario calls `hk init`, `uninstall`, `plugins`, `update` or `compact install`
beyond what the `installed` fixture does."""

import time

import pytest

SESSIONS = """

[[profile]]
name = "pf"
env = { CLAUDE_CONFIG_DIR = "~/.claude-f", CODEX_HOME = "~/.codex-f" }
providers = ["claude", "codex"]

[[profile]]
name = "pt"
env = { CLAUDE_CONFIG_DIR = "~/.claude-t", CODEX_HOME = "~/.codex-t" }
providers = ["claude", "codex"]

[[session]]
name = "sf"
profile = "pf"

[[session]]
name = "st"
profile = "pt"

[[project]]
name = "kb"
path = "~/code/kb"
agent = "codex"
model = "m1"
sessions = ["sf"]

[[project]]
name = "api"
path = "~/code/api"
agent = "claude"
sessions = ["sf"]
"""


def test_codex_m_flag_and_pin(installed):
    """A Codex project starts with its model as `-m`, and a pinned agent stays a row of the handoff plan. (The name is short
    and the sessions are `sf` and `st` on purpose: pytest names the HOME after the test and a Herdr socket path of a named
    session must fit the 108 bytes of `sun_path`.)"""
    m = installed("zsh")
    home = m.home
    cfg = home / ".config" / "herdr-kit" / "config.toml"
    cfg.write_text(cfg.read_text() + SESSIONS)
    m.run("mkdir -p ~/code/kb ~/code/api && git -C ~/code/kb init --quiet --initial-branch main")

    stub = home / "stub"
    stub.mkdir()
    (stub / "codex").write_text('#!/bin/sh\nmkdir -p "$HOME/ran"\necho "codex $*" >> "$HOME/ran/args"\nexec sleep 3600\n')
    (stub / "codex").chmod(0o755)

    def hk(command, **kw):
        try:
            return m.run(f'export PATH="$HOME/stub:$PATH"; {command}', **kw)
        except AssertionError as e:
            logs = m.run("tail -n 30 ~/.cache/herdr-kit/logs/*.log", check=False).stdout
            raise AssertionError(f"{e}\n--- logs\n{logs}") from e

    def started(kind):
        """The argument lines the stub of `kind` was started with so far, after giving the panes a moment."""
        args = home / "ran" / "args"
        for _ in range(40):
            if args.is_file() and f"{kind} " in args.read_text():
                break
            time.sleep(0.25)
        time.sleep(1)
        return [line for line in (args.read_text().splitlines() if args.is_file() else []) if line.startswith(f"{kind} ")]

    hk("hk up sf --start kb")
    ran = started("codex")
    assert len(ran) == 1 and " -m m1" in ran[0], ran                 # the project's model reached the CLI as `-m`
    assert "--model" not in ran[0] and "-n " not in ran[0], ran      # and nothing Claude's did


@pytest.mark.skip(reason="not runnable yet: Herdr in the container does not report a stub `codex` or `claude` as an agent "
                         "(`herdr agent list` is empty: process and screen detection), so `hk handoff --dry-run` has no "
                         "agent to plan; the unit suite covers the pinned row against an in-memory Herdr")
def test_a_pinned_agent_is_a_row_of_the_handoff_plan_not_a_refusal(installed):
    """Wanted: session `sf` holds a Claude agent and a Codex agent; `hk handoff sf st --dry-run` prints `pinned: codex has no
    state-file move (stops with sf)` for the Codex one, moves the Claude one, and does not print "hk handoff moves Claude
    agents"."""
    installed("zsh")
