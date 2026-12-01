# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""A listed Codex (v0.66.0): with `[compact] providers = ["claude", "codex"]` a Codex project still starts with its model as
`-m`, and `hk doctor` says what a listed Codex does not do yet (`provider_inert:codex:<capability>`). Without the key there is no
such row. The `hk restart --dry-run` half is written and skipped, like the handoff one of `test_providers.py`: Herdr in the
container does not report a stub process as an agent, so `agent list` is empty and there is no agent to restart; the unit suite
covers the line.

The `codex` here is `tests/fakes/fake_codex.sh` on `PATH`; nothing runs the real one. No scenario calls `hk init`, `uninstall`,
`plugins`, `update` or `compact install` beyond what the `installed` fixture does."""

import json
import re
import shutil
import time

import pytest
from conftest import ROOT
from test_providers import SESSIONS

CAPS = ("compact", "statefile", "resume")


def doctor_rows(m):
    """{row id: row} of `hk doctor --json` (the report is the only thing on stdout; the human text goes to stderr)."""
    out = m.run('export PATH="$HOME/stub:$PATH"; hk doctor --json', check=False).stdout
    report = json.loads(out[out.index("\n{\n") + 1:] if "\n{\n" in out else out)
    return {c["id"]: c for c in report["checks"] if c["id"]}


def test_listed_codex_m_inert(installed):
    """Listing codex in `[compact] providers`: the project still starts with `-m m1`, and doctor says what is off. (The name is
    short on purpose: pytest names the HOME after the test and a Herdr socket path must fit the 108 bytes of `sun_path`.)"""
    m = installed("zsh")
    home = m.home
    cfg = home / ".config" / "herdr-kit" / "config.toml"
    cfg.write_text(cfg.read_text() + SESSIONS)
    m.run("mkdir -p ~/code/kb ~/code/api && git -C ~/code/kb init --quiet --initial-branch main")

    stub = home / "stub"
    stub.mkdir()
    shutil.copy(ROOT / "tests" / "fakes" / "fake_codex.sh", stub / "codex")
    (stub / "codex").chmod(0o755)

    absent = doctor_rows(m)                                           # the control: no key, no inert row
    assert not [i for i in absent if i.startswith("provider_inert:")], sorted(absent)

    cfg.write_text(cfg.read_text() + '\n[compact]\nproviders = ["claude", "codex"]\n')
    listed = doctor_rows(m)
    inert = {i: c for i, c in listed.items() if i.startswith("provider_inert:")}
    assert set(inert) == {f"provider_inert:codex:{c}" for c in CAPS}, sorted(listed)
    assert all(c["state"] == "warn" and "codex" in c["what"] for c in inert.values()), inert
    assert set(absent) <= set(listed)                                 # listing adds rows; it takes none away

    try:
        m.run('export PATH="$HOME/stub:$PATH"; hk up sf --start kb')
    except AssertionError as e:
        logs = m.run("tail -n 30 ~/.cache/herdr-kit/logs/*.log", check=False).stdout
        raise AssertionError(f"{e}\n--- logs\n{logs}") from e
    args = home / "ran" / "args"
    for _ in range(40):
        if args.is_file() and "codex " in args.read_text():
            break
        time.sleep(0.25)
    time.sleep(1)
    ran = [line for line in (args.read_text().splitlines() if args.is_file() else []) if line.startswith("codex ")]
    assert len(ran) == 1 and " -m m1" in ran[0], ran                  # the project's model reached the CLI as `-m`
    assert "--model" not in ran[0] and "-n " not in ran[0], ran       # and nothing Claude's did


@pytest.mark.skip(reason="not runnable yet: Herdr in the container does not report a stub `codex` as an agent (`herdr agent "
                         "list` is empty: process and screen detection), so `hk restart --dry-run` has no agent to plan; "
                         "the unit suite covers the Codex resume line against an in-memory Herdr. Two more things stand between "
                         "this body and a real run: the stub ends with `exec sleep 3600`, so the pane's foreground process is "
                         "`sleep`, not `codex` (`kind_process` would say `no codex process in the pane`), and a stub gives "
                         "Herdr no conversation id to resume")
def test_hk_restart_dry_run_prints_the_codex_resume_line(installed):
    """A Codex agent of session `sf` (project `kb`, `model = "m1"`, `[compact] providers = ["claude", "codex"]`) and `hk restart
    kb --dry-run` prints the `codex resume` line of the measured form (` -m m1` after the conversation id), says last that the
    run needs a measurement on a logged-in Codex, and starts nothing: the stub's `ran/args` gains no second line. The unit
    suite runs the same assertions against an in-memory Herdr: `tests/test_providers0660_restart.py::
    test_dry_run_of_a_listed_codex_agent_prints_codex_resume_sid` (and `test_a_real_run_refuses_with_the_reason_and_types_nothing`
    for the refusal of a real run).

    Not runnable until all three hold (the unit test gets the last two from stubs): (a) Herdr reports the stub as an agent of
    session `sf` (`herdr agent list` is empty in the container today); (b) the pane's foreground process is `codex`
    (`restart.kind_process` matches `argv0` or `argv[0]` against `codex`; `tests/fakes/fake_codex.sh` ends with `exec sleep
    3600`, so it is `sleep`, and the plan would say `no codex process in the pane` and print no `launch:` line); (c) the agent
    row carries a conversation id (`agent_session`, `sid-1` in the unit test's row; a stub gives Herdr none, and without it
    `hk restart` says `no conversation id to resume`)."""
    m = installed("zsh")
    home = m.home
    cfg = home / ".config" / "herdr-kit" / "config.toml"
    cfg.write_text(cfg.read_text() + SESSIONS + '\n[compact]\nproviders = ["claude", "codex"]\n')
    m.run("mkdir -p ~/code/kb ~/code/api && git -C ~/code/kb init --quiet --initial-branch main")

    stub = home / "stub"
    stub.mkdir()
    shutil.copy(ROOT / "tests" / "fakes" / "fake_codex.sh", stub / "codex")
    (stub / "codex").chmod(0o755)

    def hk(command, **kw):
        try:
            return m.run(f'export PATH="$HOME/stub:$PATH"; {command}', **kw)
        except AssertionError as e:
            logs = m.run("tail -n 30 ~/.cache/herdr-kit/logs/*.log", check=False).stdout
            raise AssertionError(f"{e}\n--- logs\n{logs}") from e

    def started():
        """The `codex ` lines the stub has logged, after giving the pane a moment to start it."""
        args = home / "ran" / "args"
        for _ in range(40):
            if args.is_file() and "codex " in args.read_text():
                break
            time.sleep(0.25)
        time.sleep(1)
        return [line for line in (args.read_text().splitlines() if args.is_file() else []) if line.startswith("codex ")]

    hk("hk up sf --start kb")
    before = started()
    assert len(before) == 1 and " -m m1" in before[0], before         # the agent is running: there is one to restart

    out = hk("hk restart kb --session sf --dry-run").stdout
    lines = out.strip().splitlines()
    launch = [ln for ln in lines if "launch:" in ln]
    assert len(launch) == 1 and re.search(r"launch: codex resume \S+ -m m1", launch[0]), out   # id first, then the model
    assert "the run needs a measurement on a logged-in Codex (not available)" in lines[-1], out
    assert started() == before, (before, started())                   # a dry run starts nothing: no second line
