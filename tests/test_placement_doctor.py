# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`hk doctor` rows of placement (v0.63.0): `placement_no_usage` and `placement_pool_ambiguous`, both WARN, both tagged
with the pools they name so an agent sees only its own pool's rows; nothing at all with `[placement] mode = "off"`.

One pool of two profiles (`a`, `b`) with a session each, or two pools (`work` with profiles `wa`, `wb` and sessions
`swa`, `swb`; `private` with `pa`, `pb`, `spa`, `spb`). Pool, profile and session names of the second pool are spelt so
that a leak into an agent's view is a plain substring."""
import json
import sys
import time

import pytest

from herdr_kit import cli, compact, doctor, usage

NO_USAGE = "placement_no_usage"
AMBIGUOUS = "placement_pool_ambiguous"
FIX = "turn on measuring: put hk-statusline as the Claude status line or run hk usage --probe"

ONE_POOL = """\
{placement}
[[profile]]
name = "a"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_a" }}
[[profile]]
name = "b"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_b" }}
[[session]]
name = "sa"
profile = "a"
[[session]]
name = "sb"
profile = "b"
[[project]]
name = "api"
path = "{home}"
agent = "claude"
"""

TWO_POOLS = """\
{placement}
[[pool]]
name = "work"
[[pool]]
name = "private"
[[profile]]
name = "wa"
pool = "work"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_wa" }}
[[profile]]
name = "wb"
pool = "work"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_wb" }}
[[profile]]
name = "pa"
pool = "private"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_pa" }}
[[profile]]
name = "pb"
pool = "private"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_pb" }}
[[session]]
name = "swa"
profile = "wa"
[[session]]
name = "swb"
profile = "wb"
[[session]]
name = "spa"
profile = "pa"
[[session]]
name = "spb"
profile = "pb"
[[project]]
name = "shared"
path = "{home}"
agent = "claude"
sessions = ["swa", "spa"]{pool_line}
[[project]]
name = "mine"
path = "{home}"
agent = "claude"
sessions = ["swa", "swb"]
"""


@pytest.fixture
def env(home, write_config, fake_herdr, monkeypatch):
    """Hermetic doctor (as tests/test_doctor.py): a PATH holding python3 only, Herdr 0.9.3 linked."""
    bindir = home / "bin"
    bindir.mkdir()
    (bindir / "python3").symlink_to(sys.executable)
    (bindir / "claude").write_text("#!/bin/sh\nexit 0\n")
    (bindir / "claude").chmod(0o755)
    monkeypatch.setenv("PATH", str(bindir))
    monkeypatch.setenv("SHELL", "/bin/zsh")
    monkeypatch.setattr(doctor.herdr, "version", lambda: (0, 9, 3))
    monkeypatch.setattr(doctor.setup, "plugin_status", lambda: "linked")
    monkeypatch.setattr(compact, "service_state", lambda: "missing")
    monkeypatch.setattr(compact, "watchdog_problem", lambda cfg: None)

    class Env:
        def config(self, text, mode="", pool_line=""):
            placement = f'[placement]\nmode = "{mode}"\n' if mode else ""
            write_config(f'[defaults]\nagent = "none"\n[context]\nstate_dir = "{home}/records"\n'
                         + text.format(home=home, placement=placement, pool_line=pool_line))

        def snap(self, profile, age=60):
            now = time.time()
            usage.write({"profile": profile, "at": now - age, "seven_day_pct": 40,
                         "seven_day_resets_at": str(now + 3 * 86400)})

        def json(self, capsys):
            code = doctor.run(as_json=True)
            report = json.loads(capsys.readouterr().out)
            assert report["exit_code"] == code
            return report, {c["id"]: c for c in report["checks"]}
    return Env()


def whats(report, check_id):
    return [c["what"] for c in report["checks"] if c["id"] == check_id]


def as_agent(monkeypatch, session):
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_SESSION", session)


def cli_doctor(capsys, *flags):
    try:
        code = cli.main(["doctor", *flags])
    except SystemExit as e:
        code = e.code
    cap = capsys.readouterr()
    return code, cap.out, cap.err


# --- the rows ------------------------------------------------------------------------------------------------

def test_no_row_for_an_old_config_or_mode_off(env, capsys, home):
    # an old config: no [[profile]], no [[pool]], one implicit profile: nothing to choose between
    env.config('[[session]]\nname = "one"\n[[session]]\nname = "two"\n'
               '[[project]]\nname = "api"\npath = "{home}"\nagent = "claude"\n')
    _, by = env.json(capsys)
    assert NO_USAGE not in by and AMBIGUOUS not in by
    # mode off: not one row, though the same config has both with the default mode
    env.config(TWO_POOLS, mode="off")
    _, by = env.json(capsys)
    assert NO_USAGE not in by and AMBIGUOUS not in by
    env.config(TWO_POOLS)                                            # the control: the default mode is "report"
    _, by = env.json(capsys)
    assert NO_USAGE in by and AMBIGUOUS in by


def test_placement_no_usage_warns_when_a_pool_has_two_profiles_and_no_figure(env, capsys):
    env.config(ONE_POOL)
    report, by = env.json(capsys)
    got = by[NO_USAGE]
    assert got["state"] == "warn" and got["unlocks"] == ""
    assert "a" in got["what"] and "b" in got["what"] and "default" in got["what"]
    assert got["fix"] == FIX
    assert report["exit_code"] == 0


@pytest.mark.parametrize("age", [60, 5 * 86400])
def test_placement_no_usage_is_silent_with_one_figure(env, capsys, age):
    """One profile with a figure is enough, and a stale figure counts (placement ranks a stale one as known)."""
    env.config(ONE_POOL)
    env.snap("claude_a", age)
    _, by = env.json(capsys)
    assert NO_USAGE not in by


def test_placement_no_usage_is_silent_for_a_pool_of_one_profile(env, capsys):
    env.config(TWO_POOLS)
    report, _ = env.json(capsys)
    got = whats(report, NO_USAGE)
    assert len(got) == 2 and any("pool work" in w for w in got) and any("pool private" in w for w in got)    # the control
    env.config(TWO_POOLS.replace('name = "wb"\npool = "work"', 'name = "wb"\npool = "private"'))
    report, _ = env.json(capsys)
    got = whats(report, NO_USAGE)
    assert len(got) == 1 and "pool private" in got[0] and "pool work" not in got[0]    # `work` holds `wa` only


def test_placement_pool_ambiguous_warns_for_a_project_whose_sessions_span_pools_without_project_pool(env, capsys):
    env.config(TWO_POOLS)
    report, by = env.json(capsys)
    got = by[AMBIGUOUS]
    assert got["state"] == "warn" and got["unlocks"] == ""
    assert "shared" in got["what"] and "work" in got["what"] and "private" in got["what"]
    assert "mine" not in got["what"]                                  # every session of `mine` is in the pool work
    assert "project.pool" in got["fix"]
    assert report["exit_code"] == 0


def test_pool_project_sessions_skips_a_project_that_names_its_pool(env, capsys):
    env.config(TWO_POOLS)
    _, by = env.json(capsys)
    assert "shared" in by["pool_project_sessions"]["what"] and AMBIGUOUS in by      # the control
    env.config(TWO_POOLS, pool_line='\npool = "work"')
    _, by = env.json(capsys)
    assert "pool_project_sessions" not in by and AMBIGUOUS not in by


@pytest.mark.parametrize("session, own, other", [("swa", "work", "private"), ("spa", "private", "work")])
def test_an_agent_sees_only_the_rows_of_its_own_pool_and_a_hidden_count(env, capsys, monkeypatch, session, own, other):
    env.config(TWO_POOLS)
    plain, _ = env.json(capsys)
    rows = [c for c in plain["checks"] if c["id"] == NO_USAGE]
    assert len(rows) == 2 and {("work" in c["what"], "private" in c["what"]) for c in rows} == {(True, False), (False, True)}
    as_agent(monkeypatch, session)
    code, out, _ = cli_doctor(capsys, "--json")
    seen = json.loads(out)
    mine = [c for c in seen["checks"] if c["id"] == NO_USAGE]
    assert len(mine) == 1 and own in mine[0]["what"] and other not in mine[0]["what"]
    assert AMBIGUOUS not in {c["id"] for c in seen["checks"]}         # it names both pools: nobody sees it
    assert other not in " ".join(c["what"] + c["fix"] for c in seen["checks"] if c["id"].startswith("placement"))
    assert seen["hidden"] == len(plain["checks"]) - len(seen["checks"]) >= 2
    assert (seen["problems"], seen["warnings"], seen["exit_code"]) == (
        plain["problems"], plain["warnings"], plain["exit_code"]) and code == seen["exit_code"]


def test_doctor_exit_code_is_unchanged_by_the_new_rows(env, capsys):
    """The rows are warnings: the same config with `mode = "off"` has the same exit code and level."""
    env.config(TWO_POOLS, mode="off")
    off, _ = env.json(capsys)
    env.config(TWO_POOLS)
    on, by = env.json(capsys)
    assert by[NO_USAGE]["state"] == by[AMBIGUOUS]["state"] == "warn"
    assert (on["exit_code"], on["level"]) == (off["exit_code"], off["level"])
    assert on["warnings"] == off["warnings"] + 3 and on["problems"] == off["problems"]    # two no_usage rows and one ambiguous


def test_a_project_that_placement_does_not_decide_for_gets_no_ambiguous_row(env, capsys):
    """`agent = "none"` is never placed: it spans pools, and `pool_project_sessions` says so, but placement has no row."""
    env.config(TWO_POOLS.replace('name = "shared"\npath = "{home}"\nagent = "claude"', 'name = "shared"\npath = "{home}"\nagent = "none"'))
    report, by = env.json(capsys)
    assert "pool_project_sessions" in by and AMBIGUOUS not in by


def test_a_profile_without_a_session_does_not_count_toward_no_usage(env, capsys):
    """`work` has profiles `wa` (a session) and `wb` (none on this host): one candidate, nothing to rank."""
    env.config(TWO_POOLS.replace('[[session]]\nname = "swb"\nprofile = "wb"\n', '')
               .replace('sessions = ["swa", "swb"]', 'sessions = ["swa", "spa"]'))
    report, _ = env.json(capsys)
    got = whats(report, NO_USAGE)
    assert len(got) == 1 and "pool private" in got[0] and "pool work" not in got[0]


def test_pool_project_sessions_row_points_at_project_pool(env, capsys):
    env.config(TWO_POOLS)
    _, by = env.json(capsys)
    row = by["pool_project_sessions"]
    assert "project.pool" in row["what"] and "project.pool" in row["fix"]
