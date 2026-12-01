# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`hk migrate`, the foreground command: what it prints, what it starts detached, its flags and the pool wall.

The world is the one of `tests/test_migrate_plan.py` (the in-memory Herdr, two pools: `poola` holds `s1`, `s2` and
their kin, `poolb` holds `s3`). The detached runner is recorded, never started; no test raises a notification."""
import json
import subprocess

import pytest
from test_migrate_plan import CONFIG, W

from herdr_kit import cli, handoff, handoff_progress, herdr, migrate_ledger, shell


class Detached:
    """`handoff.subprocess` with `Popen` recorded instead of run."""

    def __init__(self):
        self.started = []

    def Popen(self, args, **kw):                                        # noqa: N802
        self.started.append([str(x) for x in args])

    def __getattr__(self, name):
        return getattr(subprocess, name)


@pytest.fixture
def w(home, write_config, monkeypatch):
    return W(home, write_config, monkeypatch)


@pytest.fixture
def detached(monkeypatch):
    d = Detached()
    monkeypatch.setattr(handoff, "subprocess", d)
    return d


@pytest.fixture(autouse=True)
def a_person(monkeypatch):
    """Every test is a person at a plain terminal unless it says it is an agent."""
    for k in ("HERDR_ENV", "HERDR_SESSION", "HERDR_PANE_ID", "HERDR_SOCKET_PATH"):
        monkeypatch.delenv(k, raising=False)


def run(argv, capsys):
    try:
        code = cli.main(argv)
    except SystemExit as e:
        code = e.code
    cap = capsys.readouterr()
    err = cap.err + (f"{code}\n" if isinstance(code, str) else "")      # what `sys.exit("text")` leaves on stderr
    return (code if isinstance(code, int) else (1 if code else 0)), cap.out, err


def plan_files(w):
    d = handoff_progress.directory("poola")
    return sorted(d.glob("*.json")) if d.exists() else []


def as_agent(monkeypatch, session):
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_SESSION", session)


# --- what it prints and starts -------------------------------------------------------------------------------

def test_hk_migrate_prints_the_plan_and_runs_detached(w, detached, capsys):
    code, out, err = run(["migrate", "s1", "s2", "--agents", "api", "--wait-minutes", "3"], capsys)
    assert code == 0 and err == ""
    (plan_path,) = plan_files(w)
    log_path = plan_path.with_suffix(".log")
    assert out == ("hk migrate s1 -> s2 (Claude profile pa -> pb)\n"
                   "  move  api                    project api              idle  -> new workspace\n"
                   "  stay  ops                    keeps running in s1\n"
                   "  stay  web                    keeps running in s1\n"
                   f"migration runs detached; log: {log_path}\n")
    assert "handoff runs detached" not in out
    assert len(detached.started) == 1
    py, *rest = detached.started[0]
    assert rest == ["-P", "-m", "herdr_kit", "handoff", "--run", str(plan_path)] and py
    assert log_path.exists() and plan_path.parent == handoff_progress.directory("poola")
    p = json.loads(plan_path.read_text())
    assert p["kind"] == "migrate" and p["release"] == migrate_ledger.release()
    assert [(a["agent"], a["project"]) for a in p["move"]] == [("api", "api")]
    assert sorted(p) == ["conditions", "from", "kind", "layout", "left", "log", "move", "notes", "pinned", "refusals",
                         "refused", "release", "slots", "to", "wait_minutes"]
    assert (p["from"], p["to"], p["wait_minutes"], p["log"]) == ("s1", "s2", 3, str(log_path))
    assert sorted(a["agent"] for a in p["left"]) == ["ops", "web"] and p["refusals"] == []
    assert p["slots"]["api"]["state"] == "workspace_missing"
    assert w.writes() == []                   # the foreground part sends and stops nothing


def test_the_default_wait_is_the_handoffs(w, detached, capsys):
    run(["migrate", "s1", "s2", "--agents", "api"], capsys)
    assert json.loads(plan_files(w)[0].read_text())["wait_minutes"] == handoff.WAIT_MINUTES


def test_migrate_waits_the_handoffs_ten_minutes_when_nobody_says(w, detached):
    from herdr_kit import config, migrate
    cfg = config.load(check_paths=False)
    assert migrate.migrate(cfg, cfg.session("s1"), cfg.session("s2"), migrate.Selector("agents", frozenset({"api"})))
    assert json.loads(plan_files(w)[0].read_text())["wait_minutes"] == 10 == handoff.WAIT_MINUTES


def test_a_refused_plan_prints_why_and_starts_nothing(w, detached, capsys):
    code, out, err = run(["migrate", "s1", "s2", "--agents", "ops"], capsys)
    assert code == 1 and out.endswith("not migrating:\n  - s1/ops: project ops is not in s2\n")
    assert detached.started == [] and plan_files(w) == [] and not handoff_progress.directory("poola").exists()


def test_dry_run_sends_and_stops_nothing_and_writes_no_file(w, detached, capsys):
    code, out, err = run(["migrate", "s1", "s2", "--all", "--dry-run"], capsys)
    assert code == 0 and err == ""
    assert out.splitlines()[-1] == "dry run: nothing sent, nothing stopped" and "detached" not in out
    assert "  move  api " in out and "  pin   ops " in out
    assert detached.started == [] and w.writes() == []
    assert not handoff_progress.directory("poola").exists() and not migrate_ledger.path("s1").exists()
    code, out, err = run(["migrate", "s1", "s2", "--agents", "ops", "--dry-run"], capsys)      # the control: a refusal
    assert code == 1 and "dry run" not in out and "not migrating:" in out


# --- the flags -----------------------------------------------------------------------------------------------

USAGE = "usage: hk migrate <from> <to> (--agents a,b | --project p,q | --all) [--dry-run] [--wait-minutes N]"


@pytest.mark.parametrize("argv", [
    ["migrate", "s1", "s2"],
    ["migrate", "s1", "s2", "--agents", "api", "--all"],
    ["migrate", "s1", "s2", "--agents", "api", "--project", "web"],
    ["migrate", "s1", "s2", "--project", "web", "--all"],
    ["migrate", "s1", "s2", "--agents", "api", "--project", "web", "--all"],
    ["migrate", "s1", "--all"],
    ["migrate", "--all"],
], ids=["none", "agents+all", "agents+project", "project+all", "three", "no target", "no sessions"])
def test_one_selector_is_required(w, detached, capsys, argv):
    code, out, err = run(argv, capsys)
    assert code == 1 and out == "" and err.startswith(USAGE), err
    assert w.fake.calls == [] and detached.started == [] and plan_files(w) == []     # nothing read, nothing done


@pytest.mark.parametrize("selector", [["--agents", "api"], ["--project", "api"], ["--all"]])
def test_each_selector_alone_goes_ahead(w, detached, capsys, selector):
    code, out, err = run(["migrate", "s1", "s2", *selector, "--dry-run"], capsys)
    assert code == 0 and "  move  api " in out and err == ""


@pytest.mark.parametrize("minutes", ["0", "-5"])
def test_wait_minutes_must_be_positive(w, detached, capsys, minutes):
    code, out, err = run(["migrate", "s1", "s2", "--all", "--wait-minutes", minutes], capsys)
    assert code == 1 and err.strip() == "hk migrate: --wait-minutes must be a positive number" and out == ""
    assert w.fake.calls == [] and detached.started == []
    assert run(["migrate", "s1", "s2", "--all", "--wait-minutes", "1", "--dry-run"], capsys)[0] == 0


def test_there_is_no_no_start_flag(w, detached, capsys):
    code, out, err = run(["migrate", "s1", "s2", "--all", "--no-start"], capsys)
    assert code == 2 and "--no-start" in err and w.fake.calls == [] and detached.started == []


def test_sessions_resolve_by_alias_and_suffix_and_the_ledger_uses_the_name(home, write_config, monkeypatch, detached,
                                                                           capsys):
    text = (CONFIG.replace('name = "s1"\nprofile = "pa"', 'name = "s1"\nalias = "uno"\nprofile = "pa"')
            .replace('name = "s2"', 'name = "work-s2"'))
    w = W(home, write_config, monkeypatch, text)
    w.fake.sessions["work-s2"] = w.fake.sessions["s2"]
    for src, dst in (("uno", "work-s2"), ("s1", "s2"), ("uno", "s2")):         # alias; a suffix; both
        detached.started.clear()
        for f in plan_files(w):
            f.unlink()
        code, out, err = run(["migrate", src, dst, "--agents", "api"], capsys)
        assert code == 0, (src, dst, out, err)
        p = json.loads(plan_files(w)[0].read_text())
        assert (p["from"], p["to"]) == ("s1", "work-s2")                       # the names, never what was typed
        assert out.startswith("hk migrate s1 -> work-s2 ")
    code, out, err = run(["migrate", "nosuch", "s2", "--all"], capsys)
    assert code == 1 and "unknown session 'nosuch'" in err


# --- the pool wall ---------------------------------------------------------------------------------------------

def test_an_agent_of_the_pool_may_migrate_inside_its_pool(w, detached, capsys, monkeypatch):
    as_agent(monkeypatch, "s1")
    code, out, err = run(["migrate", "s1", "s2", "--agents", "api"], capsys)
    assert code == 0 and err == "" and len(detached.started) == 1
    code, out, err = run(["migrate", "s2", "--agents", "api"], capsys)           # a second session is needed: usage
    assert code == 1 and err.startswith("usage: hk migrate")


def test_the_callers_own_agent_is_marked_in_the_printed_plan_and_counts_as_idle(w, detached, capsys, monkeypatch):
    as_agent(monkeypatch, "s1")
    monkeypatch.setenv("HERDR_PANE_ID", w.pane("api"))
    w.fake.agent("s1", "api")["agent_status"] = "working"
    code, out, err = run(["migrate", "s1", "s2", "--agents", "api,web", "--dry-run"], capsys)
    assert code == 0 and "  move  api                    project api              working  -> new workspace  (the caller)\n" in out
    assert "note" not in out                      # its own turn is the one that runs the command
    monkeypatch.delenv("HERDR_PANE_ID")
    code, out, err = run(["migrate", "s1", "s2", "--agents", "api,web", "--dry-run"], capsys)
    assert "(the caller)" not in out and "  note  s1/api: status working" in out     # the control: anybody else's turn is queued


def test_an_agent_of_another_pool_is_refused_naming_nothing_of_it(w, detached, capsys, monkeypatch):
    as_agent(monkeypatch, "s3")
    for argv in (["migrate", "s1", "s2", "--all"], ["migrate", "s3", "s2", "--all"], ["migrate", "s1", "s3", "--all"],
                 ["migrate", "nosuch", "s3", "--all"]):
        code, out, err = run(argv, capsys)
        assert code == 3 and out == "" and len(err.strip().splitlines()) == 1, (argv, out, err)
        assert err.strip().startswith("hk migrate: that session is not in pool poolb (s3)")
        for name in ("s1", "s2", "poola", "pa", "pb"):
            assert name not in err.replace("s3", "").replace("poolb", ""), (argv, name)
    assert detached.started == [] and plan_files(w) == []


def test_an_unknown_pane_on_several_pools_is_refused_with_exit_3_before_any_read(w, detached, capsys, monkeypatch):
    as_agent(monkeypatch, "ghost")
    monkeypatch.setattr(herdr, "call", lambda *a, **k: pytest.fail("the wall comes before any Herdr read"))
    code, out, err = run(["migrate", "s1", "s2", "--all"], capsys)
    assert code == 3 and out == "" and err.startswith("hk migrate: unknown pool for ghost")
    assert detached.started == []


def test_a_human_is_refused_across_pools_with_the_pool_names(w, detached, capsys):
    code, out, err = run(["migrate", "s1", "s3", "--all"], capsys)
    assert code == 1 and err == ""
    assert out.endswith("not migrating:\n  - hk migrate: s1 is in pool poola, s3 is in pool poolb; pools are walls, "
                        "change profile.pool in the config to move a profile\n")
    assert detached.started == [] and plan_files(w) == []


def test_an_agent_is_refused_when_the_config_does_not_load_because_the_wall_cannot_be_checked(w, detached, capsys,
                                                                                            monkeypatch, write_config):
    write_config("[[pool\nname = ")
    as_agent(monkeypatch, "s1")
    code, out, err = run(["migrate", "s1", "s2", "--all"], capsys)
    assert code == 3 and out == "" and err.startswith("hk migrate: the config does not load")
    assert detached.started == []


# --- completion ----------------------------------------------------------------------------------------------

def test_zsh_completion_names_sessions_after_migrate(w):
    out = shell.render("zsh")
    names = "s1 s2 s3 s4 s5 s6"
    assert f"    migrate) compadd -- {names} ;;\n" in out           # sessions only: `all` is no session of a migration
    assert f"    open|up|down|start) compadd -- {names} all ;;\n" in out         # the control: the others are as they were
    assert "migrate" not in shell.SUBCOMMANDS.split() and "handoff" not in shell.SUBCOMMANDS.split()
