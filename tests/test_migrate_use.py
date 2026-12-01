# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The moved-out ledger in use: `reconcile` of <from> starts nothing for a ledger agent, `hk start` refuses, the inbox
hint, `hk migrate status|--settle|--undo` (and the force path for a ledger that cannot be read), and `hk pool adopt`
carrying the ledger with the rest of a session's state.

The world is `tests/test_migrate_plan.py`'s with `s1` autostarting every project: the in-memory Herdr, `s1` (profile
`pa`) running api, web and ops, `s2` (profile `pb`, same pool) running and empty, `s3` in the other pool. The ledger is
written with `migrate_ledger` directly (the run that writes it is `tests/test_migrate_run.py`'s); an agent that left
`s1` is taken out of the in-memory Herdr (`vanish`). No test raises a notification or runs a real `ps`."""
import contextlib
import json
import os
import time

import pytest
from test_migrate_cmd import run
from test_migrate_plan import CONFIG, W, dead_pid
from test_pools_state import CFG, put, state

from herdr_kit import cli, compact, config, handoff_progress, herdr, hooks, inbox, migrate, migrate_ledger, pooladopt

USE = CONFIG.replace('projects = ["api", "web", "ops"]', 'projects = ["api", "web", "ops"]\nautostart = ["*"]')
WATCHES = '''
[[watch]]
name = "api-gate"
agent = "s2/api"
command = ["/bin/true"]
every = "5m"
[[watch]]
name = "web-gate"
agent = "s2/web"
command = ["/bin/true"]
every = "5m"
'''
WAY_ON = ("api moved to s2 by hk migrate: `hk open s2`, then `hk migrate --settle s1 --agents api`, or "
          "`hk migrate --undo s1 --agents api`")
OLD_TEXT = ("no agent {agent} in Herdr session s1 (running: api, ops, web), so nobody would read the message; check "
            "the address, or --queue to leave it for an agent that starts later")


@pytest.fixture(autouse=True)
def a_person(monkeypatch):
    """Every test is a person at a plain terminal unless it says it is an agent."""
    for k in ("HERDR_ENV", "HERDR_SESSION", "HERDR_PANE_ID", "HERDR_SOCKET_PATH"):
        monkeypatch.delenv(k, raising=False)


@pytest.fixture
def w(home, write_config, monkeypatch):
    return W(home, write_config, monkeypatch, USE)


@pytest.fixture(autouse=True)
def one_lock(monkeypatch):
    """`migrate_ledger.locked` is not reentrant: this one fails the test where a second entry would hang it."""
    held = []
    real = migrate_ledger.locked

    @contextlib.contextmanager
    def tracked(sname):
        assert not held, f"the ledger lock of {sname} taken while {held} holds it: flock is not reentrant"
        held.append(sname)
        try:
            with real(sname):
                yield
        finally:
            held.pop()
    monkeypatch.setattr(migrate_ledger, "locked", tracked)


def entry(agent, to="s2", state_="moved", age=0, sname="s1"):
    """A ledger entry `age` seconds old, written by the module itself."""
    migrate_ledger.add(sname, agent, to, f"sid-{agent}", state_, "0.64.0")
    if age:
        data = json.loads(migrate_ledger.path(sname).read_text())
        data[agent]["at"] -= age
        migrate_ledger.path(sname).write_text(json.dumps(data))


def vanish(w, session, agent):
    """The agent is gone from the session: no record, nothing in its pane (a free slot for a start)."""
    s = w.fake.sessions[session]
    rec = w.fake.agent(session, agent)
    s["agents"].remove(rec)
    for ws in s["workspaces"]:
        for p in ws["panes"]:
            if p["pane_id"] == rec["pane_id"]:
                p.pop("agent", None)


def runs_in(w, session, *agents):
    for a in agents:
        w.fake.add(session, agents=[(a, "idle")])


def started(w, session="s1"):
    return sorted(w.fake.started(session))


def body(out):
    """The output without the pool headings a person gets on a config of several pools."""
    return "".join(x for x in out.splitlines(True) if not x.startswith("[pool "))


def rows(w):
    return [json.loads(x) for x in compact.log_path().read_text().splitlines()]


def stubbed_attach(monkeypatch):
    monkeypatch.setattr(cli.subprocess, "run", lambda args, **kw: type("R", (), {"returncode": 0})())
    monkeypatch.setattr(cli.subprocess, "Popen", lambda *a, **k: None)


def up(w, capsys):
    return run(["up", "s1"], capsys)


def open_(w, capsys):
    return run(["open", "s1"], capsys)


def start_with_autostart(w, capsys):
    return run(["start", "ops", "--session", "s1", "--with-autostart"], capsys)


def pane_action(w, capsys):
    return run_here(w, capsys)


def run_here(w, capsys):
    """The `sync workspaces` pane action: the session reconciles itself (the toast is not shown)."""
    w.monkeypatch.setenv("HERDR_ENV", "1")
    w.monkeypatch.setenv("HERDR_SESSION", "s1")
    w.monkeypatch.setattr(hooks, "toast", lambda sname, msg: None)
    hooks.reconcile_here()
    out = capsys.readouterr()
    return 0, out.out, out.err


ENTRIES = {"up": up, "open": open_, "start --with-autostart": start_with_autostart, "pane action": pane_action}


# --- reconcile of <from> --------------------------------------------------------------------------------------

def test_without_a_ledger_reconcile_starts_everything_and_says_nothing_new(w, capsys, monkeypatch):
    """The positive control of the tests below, and the claim that an install that never ran `hk migrate` sees nothing."""
    vanish(w, "s1", "api")
    vanish(w, "s1", "ops")
    code, out, err = up(w, capsys)
    assert code == 0 and started(w) == ["api", "ops", "web-review"]
    assert "migrate" not in out + err and not migrate_ledger.path("s1").exists()


@pytest.mark.parametrize("entry_point", list(ENTRIES))
def test_reconcile_of_from_starts_nothing_for_a_ledger_agent_and_names_the_way_on(w, capsys, monkeypatch, entry_point):
    stubbed_attach(monkeypatch)
    entry("api")
    vanish(w, "s1", "api")
    vanish(w, "s1", "ops")                              # the control: another project's agent starts
    before = migrate_ledger.read("s1")
    code, out, err = ENTRIES[entry_point](w, capsys)
    assert f"[s1] = {WAY_ON}" not in out                # the line is `[s1] = <agent>: <text>`, below
    assert f"[s1] = api: {WAY_ON}" in out
    assert started(w) == ["ops", "web-review"]          # not api; the other agent of web (split-right) starts
    assert migrate_ledger.read("s1") == before          # reconcile only reads the ledger


def test_a_server_start_hook_starts_no_agent_so_it_never_needs_the_ledger(w, capsys, monkeypatch):
    entry("api")
    vanish(w, "s1", "api")
    vanish(w, "s1", "ops")
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_SESSION", "s1")
    monkeypatch.setattr(hooks, "ci", lambda **kw: None)
    hooks.startup()
    assert started(w) == [] and "api moved" not in capsys.readouterr().out
    run_here(w, capsys)                                 # the control: the pane action of the same session starts
    assert started(w) == ["ops", "web-review"]


def test_the_ledger_outlives_a_dead_target_and_a_reboot(w, capsys):
    entry("api")
    entry("ops")
    for a in ("api", "web", "ops"):                    # the reboot: nothing runs in s1, and s2 is down
        vanish(w, "s1", a)
    w.fake.sessions["s2"]["running"] = False
    before = migrate_ledger.read("s1")
    for _ in range(2):
        code, out, err = up(w, capsys)
        assert code == 0
    assert started(w) == ["web", "web-review"]         # web has no entry: it starts
    assert migrate_ledger.read("s1") == before         # never pruned by itself
    assert w.fake.started("s2") == []                  # and nothing started in s2 either: one instance at most
    assert out.count("= api: api moved to s2") == 1 and "= ops: ops moved to s2" in out


def test_reconcile_of_from_starts_nothing_when_its_ledger_is_unreadable(w, capsys):
    vanish(w, "s1", "ops")
    path = migrate_ledger.path("s1")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json")
    code, out, err = up(w, capsys)
    assert code == 0 and started(w) == []
    assert str(path) in out and "no agent is started in s1" in out
    assert "`hk migrate --undo s1 --force` (or `--settle`) sets the file aside" in out
    assert path.read_text() == "{not json"             # reading never repairs it
    path.unlink()                                       # the control: a session with no ledger starts its agents
    code, out, err = up(w, capsys)
    assert started(w) == ["ops", "web-review"]


def test_a_server_start_hook_and_a_no_start_run_do_not_read_the_ledger_at_all(w, capsys):
    """Nothing would start, so a ledger that cannot be read is not even looked at (and says nothing)."""
    path = migrate_ledger.path("s1")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json")
    code, out, err = run(["up", "s1", "--no-start"], capsys)
    assert code == 0 and "ledger" not in out + err and str(path) not in out + err and started(w) == []
    code, out, err = up(w, capsys)                                  # the control: a run that would start reads it
    assert "no agent is started in s1" in out and str(path) in out


def test_force_starts_the_agent_anyway_and_logs_it(w, capsys):
    entry("api")
    vanish(w, "s1", "api")
    code, out, err = run(["start", "api", "--session", "s1", "--force"], capsys)
    assert code == 0 and started(w) == ["api"]
    (row,) = [r for r in rows(w) if r["action"] == "migrate_override"]
    assert (row["session"], row["kind"]) == ("s1", "handoff") and "--force" in row["reason"] and "api" in row["reason"]
    assert migrate_ledger.read("s1")["api"]["to"] == "s2"      # the override changes nothing in the ledger
    assert [r for r in rows(w) if r["action"] == "handoff_override"] == []


def test_force_does_not_start_anything_when_the_ledger_cannot_be_read(w, capsys):
    vanish(w, "s1", "api")
    migrate_ledger.path("s1").parent.mkdir(parents=True, exist_ok=True)
    migrate_ledger.path("s1").write_text("[]")
    code, out, err = run(["start", "api", "--session", "s1", "--force"], capsys)
    assert started(w) == [] and "cannot be read" in out + err


# --- hk start ---------------------------------------------------------------------------------------------------

def test_hk_start_of_a_ledger_project_refuses_and_force_starts(w, capsys):
    entry("api")
    vanish(w, "s1", "api")
    vanish(w, "s1", "ops")
    code, out, err = run(["start", "api", "--session", "s1"], capsys)
    assert code == 1 and err.strip() == (
        "s1: api (project api) moved to s2 by hk migrate: its agents start there (`hk open s2`); `hk migrate --settle "
        "s1 --agents api` confirms it, `hk migrate --undo s1 --agents api` gives them back to s1 (--force starts them "
        "in s1 anyway, logged)")
    assert started(w) == [] and not compact.log_path().exists()          # nothing started, nothing logged
    code, out, err = run(["start", "ops", "--session", "s1"], capsys)     # the control: a project with no entry starts
    assert code == 0 and started(w) == ["ops"]
    code, out, err = run(["start", "api", "--session", "s1", "--force"], capsys)
    assert code == 0 and started(w) == ["api", "ops"]
    assert len([r for r in rows(w) if r["action"] == "migrate_override"]) == 1


def test_hk_start_refuses_a_project_by_any_of_its_agents(w, capsys):
    """`web` has two agents; the entry names the second."""
    entry("web-review")
    code, out, err = run(["start", "web", "--session", "s1"], capsys)
    assert code == 1 and "web-review (project web) moved to s2" in err and "hk migrate --undo s1 --agents web-review" in err
    assert run(["start", "ops", "--session", "s1"], capsys)[0] == 0


def test_hk_start_of_a_project_refuses_when_the_ledger_cannot_be_read(w, capsys):
    migrate_ledger.path("s1").parent.mkdir(parents=True, exist_ok=True)
    migrate_ledger.path("s1").write_text("not json")
    code, out, err = run(["start", "ops", "--session", "s1"], capsys)
    assert code == 1 and str(migrate_ledger.path("s1")) in err and "--undo s1 --force" in err and started(w) == []


def test_hk_start_force_does_not_get_past_a_ledger_that_cannot_be_read(w, capsys):
    """`--force` starts a moved agent anyway, but a ledger nobody can read is not a moved agent: say so, exit 1."""
    migrate_ledger.path("s1").parent.mkdir(parents=True, exist_ok=True)
    migrate_ledger.path("s1").write_text("not json")
    code, out, err = run(["start", "ops", "--session", "s1", "--force"], capsys)
    assert code == 1 and started(w) == []
    assert str(migrate_ledger.path("s1")) in err and "hk migrate --undo s1 --force" in err
    assert "`hk start --force` does not start anything past it" in err
    migrate_ledger.path("s1").unlink()                                    # the control: --force with a readable ledger
    entry("api")
    vanish(w, "s1", "api")
    assert run(["start", "api", "--session", "s1", "--force"], capsys)[0] == 0 and started(w) == ["api"]


def test_hk_start_force_still_starts_agents_that_a_handoff_into_the_session_would_start(w, capsys):
    """The handoff refusal is lifted by --force as before (the ledger check moved next to it must not change that)."""
    handoff_progress.write(handoff_progress.active_path("s1"), {
        "from": "s2", "to": "s1", "pid": os.getpid(), "began": time.time(), "move": [{"agent": "ops", "project": "ops"}]})
    vanish(w, "s1", "ops")
    code, out, err = run(["start", "ops", "--session", "s1"], capsys)
    assert code == 1 and "its agents start only from the handoff" in err and started(w) == []
    assert run(["start", "ops", "--session", "s1", "--force"], capsys)[0] == 0 and started(w) == ["ops"]


# --- hk migrate --settle ------------------------------------------------------------------------------------------

def test_settle_removes_the_entry_only_while_the_agent_runs_in_to(w, capsys, one_lock):
    entry("api")
    entry("web")
    runs_in(w, "s2", "api")
    code, out, err = run(["migrate", "--settle", "s1", "--agents", "web"], capsys)       # web runs nowhere
    assert code == 1 and out == "" and "web: not live in s2" in err and "hk migrate --undo s1 --agents web" in err
    assert sorted(migrate_ledger.read("s1")) == ["api", "web"]
    code, out, err = run(["migrate", "--settle", "s1", "--agents", "api"], capsys)
    assert code == 0 and err == "" and out == "hk migrate --settle s1: api belongs to s2 now; its entry is removed\n"
    assert sorted(migrate_ledger.read("s1")) == ["web"]
    (row,) = [r for r in rows(w) if r["action"] == "migrate_settled"]
    assert (row["session"], row["agent"], row["kind"]) == ("s1", "api", "handoff")


def test_settle_of_a_target_that_is_not_running_is_refused(w, capsys):
    entry("api")
    runs_in(w, "s2", "api")
    w.fake.sessions["s2"]["running"] = False
    code, out, err = run(["migrate", "--settle", "s1"], capsys)
    assert code == 1 and "api: not live in s2 (s2 is not running)" in err and migrate_ledger.read("s1")
    w.fake.sessions["s2"]["running"] = True                  # the control
    assert run(["migrate", "--settle", "s1"], capsys)[0] == 0 and migrate_ledger.read("s1") == {}


def test_settle_and_undo_are_all_or_nothing(w, capsys):
    entry("api")
    entry("web")
    runs_in(w, "s2", "api", "web")
    code, out, err = run(["migrate", "--settle", "s1", "--agents", "api,nosuch"], capsys)
    assert code == 1 and "nosuch: no ledger entry in s1" in err and sorted(migrate_ledger.read("s1")) == ["api", "web"]
    code, out, err = run(["migrate", "--undo", "s1", "--agents", "api,nosuch"], capsys)
    assert code == 1 and "nosuch: no ledger entry in s1" in err and sorted(migrate_ledger.read("s1")) == ["api", "web"]
    vanish(w, "s2", "web")                                   # web is not live in s2 any more: settle refuses the pair
    code, out, err = run(["migrate", "--settle", "s1"], capsys)          # no --agents: every entry of s1
    assert code == 1 and "web: not live in s2" in err and "api" not in err
    assert sorted(migrate_ledger.read("s1")) == ["api", "web"]           # api would have been settled alone
    code, out, err = run(["migrate", "--settle", "s1", "--agents", "api"], capsys)       # the control
    assert code == 0 and sorted(migrate_ledger.read("s1")) == ["web"]


def test_settle_and_undo_of_a_session_with_no_entries_say_so(w, capsys):
    for flag in ("--settle", "--undo"):
        code, out, err = run(["migrate", flag, "s1"], capsys)
        assert code == 0 and out == f"hk migrate {flag} s1: nothing moved out of s1\n" and err == ""
    code, out, err = run(["migrate", "--undo", "s1", "--agents", "api"], capsys)       # an agent named: it must exist
    assert code == 1 and "api: no ledger entry in s1" in err


# --- hk migrate --undo --------------------------------------------------------------------------------------------

def test_undo_removes_the_entry_lets_from_start_the_agent_and_repoints_the_watch(w, capsys, one_lock):
    path = config.config_path()
    path.write_text(path.read_text() + WATCHES)
    transcript = w.e.transcript("api")
    bytes_before = transcript.read_bytes()
    entry("api")
    entry("web")
    vanish(w, "s1", "api")
    runs_in(w, "s2", "web")                                  # web runs in s2
    code, out, err = run(["migrate", "--undo", "s1", "--agents", "api"], capsys)
    assert code == 0 and err == "", err
    assert out == "hk migrate --undo s1: api is out of the ledger; s1 starts it again (hk up s1, hk open s1)\n"
    assert sorted(migrate_ledger.read("s1")) == ["web"]
    text = path.read_text()
    assert 'agent = "s1/api"' in text and 'agent = "s2/api"' not in text           # the swapped endpoints
    assert 'agent = "s2/web"' in text                        # the control: web's watch is not touched
    assert list(path.parent.glob("config.toml.bak-*"))
    (row,) = [r for r in rows(w) if r["action"] == "migrate_undone"]
    assert (row["session"], row["agent"], row["kind"]) == ("s1", "api", "handoff")
    assert "api-gate" in "".join(r["reason"] for r in rows(w) if r["action"] == "migrate_watch")
    code, out, err = run(["up", "s1"], capsys)               # s1 starts the agent again, from its own transcript
    assert started(w) == ["api", "web-review"] and transcript.read_bytes() == bytes_before and "api moved to" not in out


def start_args(w, agent, session="s1"):
    """The arguments of the last `agent start` of `agent` in `session`."""
    return [a for s, a in w.fake.calls if s == session and a[:2] == ("agent", "start") and a[2] == agent][-1]


def test_an_undone_agent_starts_in_from_with_resume_of_the_conversation_its_entry_names(w, capsys):
    """`--undo` promises "its own untouched conversation": the start that follows resumes `sid` of the entry when its
    transcript is in <from>'s profile (the control below: it is not, and the start says so)."""
    entry("api")
    vanish(w, "s1", "api")
    assert run(["migrate", "--undo", "s1", "--agents", "api"], capsys)[0] == 0
    code, out, err = run(["up", "s1"], capsys)
    assert code == 0 and "api" in started(w)
    args = start_args(w, "api")
    assert args[args.index("--resume") + 1] == "sid-api"
    assert migrate_ledger.read_back("s1") == {}                       # one start, one resume: the hint is used up
    vanish(w, "s1", "api")
    run(["up", "s1"], capsys)
    assert "--resume" not in start_args(w, "api")                     # a second start is an ordinary one


def test_an_agent_that_leaves_again_after_an_undo_takes_its_resume_hint_with_it(w, capsys):
    """`--undo` notes sid-api; api is then moved again (a new entry, a new conversation): the old note is void, and the
    start after the settle is an ordinary one, never a resume of the old conversation."""
    entry("api")
    vanish(w, "s1", "api")
    assert run(["migrate", "--undo", "s1", "--agents", "api"], capsys)[0] == 0
    assert migrate_ledger.read_back("s1") == {"api": "sid-api"}
    migrate_ledger.add("s1", "api", "s2", "sid-api-NEW", "moved", "0.64.0")          # moved out again
    assert migrate_ledger.read_back("s1") == {}
    runs_in(w, "s2", "api")
    assert run(["migrate", "--settle", "s1", "--agents", "api"], capsys)[0] == 0
    assert migrate_ledger.read_back("s1") == {}
    run(["up", "s1"], capsys)
    assert "api" in started(w) and "--resume" not in start_args(w, "api")


def test_a_settle_forgets_the_resume_hint_of_the_agents_it_settles(w, capsys):
    """Belt and braces: a hint that stands next to an entry (written by hand, or by an older run) is gone with the settle."""
    entry("api")
    entry("web")
    migrate_ledger.put_back("s1", {"api": "sid-old", "ops": "sid-ops"})
    runs_in(w, "s2", "api", "web")
    assert run(["migrate", "--settle", "s1", "--agents", "api"], capsys)[0] == 0
    assert migrate_ledger.read_back("s1") == {"ops": "sid-ops"}          # api's is gone, an unrelated one stays


def test_an_undo_of_two_agents_notes_each_ones_own_conversation(w, capsys):
    entry("api")
    entry("web")
    assert migrate_ledger.read("s1")["api"]["sid"] != migrate_ledger.read("s1")["web"]["sid"]
    assert run(["migrate", "--undo", "s1"], capsys)[0] == 0
    assert migrate_ledger.read_back("s1") == {"api": "sid-api", "web": "sid-web"}


def test_a_second_undo_adds_to_the_hints_of_the_first(w, capsys):
    entry("api")
    entry("web")
    assert run(["migrate", "--undo", "s1", "--agents", "api"], capsys)[0] == 0
    assert run(["migrate", "--undo", "s1", "--agents", "web"], capsys)[0] == 0
    assert migrate_ledger.read_back("s1") == {"api": "sid-api", "web": "sid-web"}


def test_a_start_of_another_project_leaves_the_hint_of_an_agent_it_did_not_start(w, capsys):
    entry("api")
    vanish(w, "s1", "api")
    vanish(w, "s1", "ops")
    assert run(["migrate", "--undo", "s1", "--agents", "api"], capsys)[0] == 0
    assert run(["start", "ops", "--session", "s1"], capsys)[0] == 0
    assert "ops" in started(w) and "api" not in started(w)
    assert migrate_ledger.read_back("s1") == {"api": "sid-api"}           # not api's start: not its hint
    run(["up", "s1"], capsys)                                              # the control: its own start uses it up
    assert "--resume" in start_args(w, "api") and migrate_ledger.read_back("s1") == {}


def test_a_start_that_fails_keeps_the_resume_hint_for_the_next_one(w, capsys, monkeypatch):
    from herdr_kit import reconcile
    entry("api")
    vanish(w, "s1", "api")
    assert run(["migrate", "--undo", "s1", "--agents", "api"], capsys)[0] == 0
    real = reconcile.start_agent

    def broken(sname, proj, pane_id, name, *a, **k):
        if name == "api":
            raise herdr.HerdrError("agent start failed: boom")
        return real(sname, proj, pane_id, name, *a, **k)
    monkeypatch.setattr(reconcile, "start_agent", broken)
    run(["up", "s1"], capsys)
    assert "api" not in started(w) and migrate_ledger.read_back("s1") == {"api": "sid-api"}
    monkeypatch.setattr(reconcile, "start_agent", real)
    run(["up", "s1"], capsys)
    assert "--resume" in start_args(w, "api") and migrate_ledger.read_back("s1") == {}


def test_an_undone_agent_whose_conversation_is_gone_starts_new_and_the_start_says_so(w, capsys):
    entry("ops")                                                      # the world has no transcript for sid-ops
    vanish(w, "s1", "ops")
    assert run(["migrate", "--undo", "s1", "--agents", "ops"], capsys)[0] == 0
    code, out, err = run(["up", "s1"], capsys)
    assert code == 0 and "ops" in started(w) and "--resume" not in start_args(w, "ops")
    assert "ops: its conversation sid-ops is not in" in out + err and "a new conversation" in out + err
    assert migrate_ledger.read_back("s1") == {}


def test_an_undo_that_cannot_note_the_conversation_still_gives_the_agent_back_and_says_so(w, capsys, monkeypatch):
    entry("api")
    vanish(w, "s1", "api")

    def refuse(sname, sids):
        raise OSError("disk full")
    monkeypatch.setattr(migrate_ledger, "put_back", refuse)
    code, out, err = run(["migrate", "--undo", "s1", "--agents", "api"], capsys)
    assert code == 0 and migrate_ledger.read("s1") == {}
    assert "the conversations to resume could not be noted (disk full)" in err and "a new conversation" in err
    run(["up", "s1"], capsys)
    assert "api" in started(w) and "--resume" not in start_args(w, "api")


def test_undo_is_refused_while_the_agent_runs_in_to_and_points_at_the_reverse_migration(w, capsys):
    entry("api")
    entry("web")
    runs_in(w, "s2", "web")
    code, out, err = run(["migrate", "--undo", "s1"], capsys)         # every entry: web runs in s2, so nothing at all
    assert code == 1 and out == ""
    assert "web: runs in s2: use the reverse migration (`hk migrate s2 s1 --agents web`)" in err and "api:" not in err
    assert sorted(migrate_ledger.read("s1")) == ["api", "web"]
    code, out, err = run(["migrate", "--undo", "s1", "--agents", "web", "--force"], capsys)       # --force is not a way past
    assert code == 1 and sorted(migrate_ledger.read("s1")) == ["api", "web"]
    assert run(["migrate", "--undo", "s1", "--agents", "api"], capsys)[0] == 0         # the control


def test_undo_of_a_stale_moving_entry_whose_agent_still_runs_in_from(w, capsys):
    """The run died before `/exit`: the agent never left, the entry says `moving`."""
    entry("web", state_="moving", age=40)
    code, out, err = run(["migrate", "status"], capsys)
    assert code == 0 and "moving" in out and "not moved: still runs in s1" in out
    code, out, err = run(["migrate", "--settle", "s1", "--agents", "web"], capsys)
    assert code == 1 and "web: not live in s2" in err and migrate_ledger.read("s1")
    code, out, err = run(["migrate", "--undo", "s1", "--agents", "web"], capsys)
    assert code == 0 and migrate_ledger.read("s1") == {}


def test_undo_removes_the_entries_last_and_says_when_one_was_already_gone(w, capsys, monkeypatch):
    path = config.config_path()
    path.write_text(path.read_text() + WATCHES)
    entry("api")
    entry("web")
    marker(w, agents=("api", "web", "ops"), pid=dead_pid())      # ops stays in it, so the marker stays to be read
    seen = []
    real = migrate_ledger.remove

    def spy(sname, agents=None):
        seen.append(("api" in handoff_progress.load("s2")["progress"], 'agent = "s1/api"' in path.read_text()))
        real(sname, ["api"])                          # a concurrent `--undo` took api out first
        return real(sname, agents)
    monkeypatch.setattr(migrate_ledger, "remove", spy)
    code, out, err = run(["migrate", "--undo", "s1", "--agents", "api,web"], capsys)
    assert seen == [(False, True)]                    # the marker and the watch were done before the entries went
    assert code == 0 and "api: already out of the ledger" in out and migrate_ledger.read("s1") == {}
    done = [r["agent"] for r in rows(w) if r["action"] == "migrate_undone"]
    assert done == ["web"]                            # a row only for what this call removed


def test_undo_does_not_need_from_to_answer(w, capsys):
    """A dead <from> keeps its agents held until `--undo`: it must work without a single call to <from>."""
    entry("api")
    entry("web")
    w.fake.sessions["s1"]["running"] = False
    w.fake.calls.clear()
    code, out, err = run(["migrate", "--undo", "s1"], capsys)
    assert code == 0 and migrate_ledger.read("s1") == {}
    assert [c for c in w.fake.calls if c[0] == "s1"] == []


def test_undo_refuses_while_a_running_target_does_not_answer_about_the_agent(w, capsys, monkeypatch):
    """Not knowing is not "not running": `hk up s1` would start a second instance of an agent that may run in s2."""
    entry("api")
    real = herdr.call

    def silent(sname, *args, **kw):
        if sname == "s2" and args[:2] == ("agent", "list"):
            raise herdr.HerdrError("no answer")
        return real(sname, *args, **kw)
    monkeypatch.setattr(herdr, "call", silent)
    code, out, err = run(["migrate", "--undo", "s1"], capsys)
    assert code == 1 and "api: s2 did not answer" in err and "second time" in err and "nothing was removed" in err
    assert list(migrate_ledger.read("s1")) == ["api"]
    monkeypatch.setattr(herdr, "call", real)                                    # the control: it answers (api not there)
    assert run(["migrate", "--undo", "s1"], capsys)[0] == 0 and migrate_ledger.read("s1") == {}


def test_undo_refuses_while_the_targets_agent_list_exits_non_zero_and_passes_for_an_empty_one(w, capsys, monkeypatch):
    """`herdr.call(check=False)` does not raise for an exit code: the text it gives reads as an empty list, which must not
    read as "the agent is not there" (`hk up s1` would start a second instance). A real empty list is the control."""
    entry("api")
    real = herdr.call

    def failing(sname, *args, check=True, **kw):
        if sname == "s2" and args[:2] == ("agent", "list"):
            if check:
                raise herdr.HerdrError("herdr agent list failed: exit 1")
            return ""
        return real(sname, *args, check=check, **kw)
    monkeypatch.setattr(herdr, "call", failing)
    code, out, err = run(["migrate", "--undo", "s1"], capsys)
    assert code == 1 and "api: s2 did not answer" in err and list(migrate_ledger.read("s1")) == ["api"]
    monkeypatch.setattr(herdr, "call", real)
    assert run(["migrate", "--undo", "s1"], capsys)[0] == 0 and migrate_ledger.read("s1") == {}


def test_undo_run_again_after_a_ledger_error_in_remove_finishes_cleanly(w, capsys, monkeypatch):
    """The marker and the watch are put back before the entries go; when `remove` fails the entries stay and a second
    `--undo` does the same over again without harm (the watch is already at s1, the marker already without the agent)."""
    path = config.config_path()
    path.write_text(path.read_text() + WATCHES)
    entry("api")
    marker(w, agents=("api", "ops"), pid=dead_pid())
    real = migrate_ledger.remove

    def failing(sname, agents=None):
        raise migrate_ledger.LedgerError("disk full")
    monkeypatch.setattr(migrate_ledger, "remove", failing)
    code, out, err = run(["migrate", "--undo", "s1", "--agents", "api"], capsys)
    assert code == 1 and "disk full" in err and list(migrate_ledger.read("s1")) == ["api"]
    assert "api" not in handoff_progress.load("s2")["progress"] and 'agent = "s1/api"' in path.read_text()
    monkeypatch.setattr(migrate_ledger, "remove", real)
    code, out, err = run(["migrate", "--undo", "s1", "--agents", "api"], capsys)
    assert code == 0 and migrate_ledger.read("s1") == {} and 'agent = "s1/api"' in path.read_text()
    assert [r["agent"] for r in rows(w) if r["action"] == "migrate_undone"] == ["api"]       # one row, for the one removal


def test_undo_refuses_when_session_list_does_not_answer(w, capsys, monkeypatch):
    entry("api")
    monkeypatch.setattr(migrate, "running_sessions", lambda: None)
    code, out, err = run(["migrate", "--undo", "s1"], capsys)
    assert code == 1 and "s2 did not answer" in err and list(migrate_ledger.read("s1")) == ["api"]


def test_undo_passes_when_the_target_is_not_running(w, capsys):
    """The dead-target case stays: Herdr says s2 does not run, so the agent is nowhere and `hk up s1` may start it."""
    entry("api")
    w.fake.sessions["s2"]["running"] = False
    assert run(["migrate", "--undo", "s1"], capsys)[0] == 0 and migrate_ledger.read("s1") == {}


def marker(w, agents=("api", "web"), pid=None, progress="planned"):
    """The marker of a migration s1 -> s2: its run is `pid`'s."""
    handoff_progress.write(handoff_progress.active_path("s2"), {
        "from": "s1", "to": "s2", "kind": "migrate", "pid": pid or os.getpid(), "began": time.time(),
        "move": [{"agent": a, "pane": f"w9:{a}", "project": a} for a in agents],
        "progress": {a: {"state": progress, "why": "", "at": 0} for a in agents},
        "blocked": {a: "still ending" for a in agents}, "wound": {a: {"ready": ""} for a in agents},
        "moved": {a: None for a in agents}})


def test_a_running_migration_keeps_its_entries_whatever_else_happens(w, capsys):
    entry("api")
    marker(w, ("api",))                                      # its run lives (this process)
    runs_in(w, "s2", "api")
    for flag in ("--settle", "--undo"):
        code, out, err = run(["migrate", flag, "s1", "--agents", "api"], capsys)
        assert code == 1 and "api: the migration s1 -> s2 is still running" in err, flag
    assert migrate_ledger.read("s1") and handoff_progress.load("s2")
    handoff_progress.note("s2", pid=dead_pid())               # the control: its run is gone
    assert run(["migrate", "--settle", "s1", "--agents", "api"], capsys)[0] == 0


def test_undo_takes_the_agent_out_of_a_kept_marker_or_resume_would_start_it_in_to_too(w, capsys):
    entry("api")
    entry("web")
    marker(w, pid=dead_pid())
    code, out, err = run(["migrate", "--undo", "s1", "--agents", "api"], capsys)
    assert code == 0 and err == ""
    m = handoff_progress.load("s2")
    assert [a["agent"] for a in m["move"]] == ["web"]                       # web: the control, still listed
    for key in ("progress", "blocked", "wound", "moved"):
        assert list(m[key]) == ["web"], key
    assert run(["migrate", "--undo", "s1", "--agents", "web"], capsys)[0] == 0
    assert handoff_progress.load("s2") is None                              # the last one takes the marker with it
    assert not handoff_progress.last_path("s1").exists()                    # a migration leaves no last-from


@pytest.mark.parametrize("alive", [True, False])
def test_undo_leaves_the_marker_of_another_migration_alone(w, capsys, alive):
    """A running migration of s4 lists an agent of the same name: it does not keep s1's entry, and it keeps its row."""
    entry("api")
    handoff_progress.write(handoff_progress.active_path("s2"), {
        "from": "s4", "to": "s2", "kind": "migrate", "pid": os.getpid() if alive else dead_pid(),
        "move": [{"agent": "api", "pane": "p"}], "progress": {"api": {"state": "planned", "why": "", "at": 0}}})
    assert run(["migrate", "--undo", "s1", "--agents", "api"], capsys)[0] == 0
    assert [a["agent"] for a in handoff_progress.load("s2")["move"]] == ["api"]


def test_a_running_handoff_is_no_migration_that_keeps_an_entry(w, capsys):
    entry("api")
    handoff_progress.write(handoff_progress.active_path("s2"), {
        "from": "s1", "to": "s2", "pid": os.getpid(), "move": [{"agent": "api", "pane": "p"}],
        "progress": {"api": {"state": "planned", "why": "", "at": 0}}})
    assert run(["migrate", "--undo", "s1", "--agents", "api"], capsys)[0] == 0
    assert [a["agent"] for a in handoff_progress.load("s2")["move"]] == ["api"]       # and it is not touched


def test_settle_leaves_a_kept_marker_alone(w, capsys):
    entry("api")
    runs_in(w, "s2", "api")
    marker(w, ("api",), pid=dead_pid())
    assert run(["migrate", "--settle", "s1", "--agents", "api"], capsys)[0] == 0
    assert [a["agent"] for a in handoff_progress.load("s2")["move"]] == ["api"]


# --- a ledger that cannot be read ----------------------------------------------------------------------------

def damage(text="{not json"):
    path = migrate_ledger.path("s1")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


@pytest.mark.parametrize("flag", ["--settle", "--undo"])
def test_a_damaged_ledger_refuses_naming_the_file_and_the_flag_that_sets_it_aside(w, capsys, flag):
    path = damage()
    code, out, err = run(["migrate", flag, "s1"], capsys)
    assert code == 1 and out == "" and str(path) in err
    assert f"hk migrate {flag} s1 --force" in err and ".bak-" in err
    assert path.read_text() == "{not json"                       # not touched without the flag
    assert list(path.parent.glob("out-s1.json.bak-*")) == []


@pytest.mark.parametrize("flag", ["--settle", "--undo"])
def test_force_sets_a_damaged_ledger_aside_and_from_starts_its_agents(w, capsys, flag, one_lock):
    path = damage("{not json")
    vanish(w, "s1", "ops")
    code, out, err = run(["migrate", flag, "s1", "--force"], capsys)
    assert code == 0 and err == ""
    (aside,) = path.parent.glob("out-s1.json.bak-*")
    assert aside.read_text() == "{not json" and not path.exists()           # archived, not deleted
    assert str(aside) in out and "hk status" in out
    assert any(r["action"] == ("migrate_undone" if flag == "--undo" else "migrate_settled") for r in rows(w))
    run(["up", "s1"], capsys)                                   # nothing stops the session starting its agents now
    assert started(w) == ["ops", "web-review"]


def test_setting_a_ledger_aside_twice_in_one_second_keeps_both_files(w, capsys, monkeypatch):
    monkeypatch.setattr(time, "strftime", lambda fmt, *a: "20261129T120000")
    for text in ("first", "second"):
        damage(text)
        assert run(["migrate", "--undo", "s1", "--force"], capsys)[0] == 0
    kept = sorted(p.read_text() for p in migrate_ledger.path("s1").parent.glob("out-s1.json.bak-*"))
    assert kept == ["first", "second"]


def test_force_cannot_honour_agents_of_a_ledger_nobody_can_read(w, capsys):
    path = damage()
    code, out, err = run(["migrate", "--undo", "s1", "--agents", "api", "--force"], capsys)
    assert code == 1 and "--agents" in err and path.exists()


def test_status_of_a_damaged_ledger_is_one_error_row_naming_the_file_and_exit_1(w, capsys):
    path = damage()
    entry("api", sname="s4")                                    # the control: the other ledgers are still listed
    code, out, err = run(["migrate", "status"], capsys)
    assert code == 1 and err == ""
    assert out.count("error") == 1 and f"{path}: not JSON" in out
    assert "hk migrate --undo s1 --force" in out and "s4/api" in out
    code, out, err = run(["migrate", "status", "--json"], capsys)
    data = json.loads(out)
    assert code == 1 and [r["kind"] for r in data] == ["error", "entry"] and data[0]["file"] == str(path)


# --- hk migrate status -------------------------------------------------------------------------------------------

def test_status_lists_entries_with_state_age_and_where_the_agent_is(w, capsys):
    entry("api", age=7200)
    entry("web", age=3 * 86400)
    entry("ops", state_="moving", age=40)
    runs_in(w, "s2", "api")
    code, out, err = run(["migrate", "status"], capsys)
    assert code == 0 and err == ""
    assert body(out) == ("  s1/api -> s2  moved   2h   runs in s2\n"
                   "  s1/ops -> s2  moving  40s  not moved: still runs in s1\n"
                   "  s1/web -> s2  moved   3d   runs nowhere\n")
    code, out, err = run(["migrate", "status", "--json"], capsys)
    data = json.loads(out)
    assert code == 0 and err == "" and isinstance(data, list)
    assert [(r["kind"], r["from"], r["agent"], r["to"], r["state"], r["where"]) for r in data] == [
        ("entry", "s1", "api", "s2", "moved", "to"), ("entry", "s1", "ops", "s2", "moving", "from"),
        ("entry", "s1", "web", "s2", "moved", "nowhere")]
    assert [r["age"] for r in data] == [7200, 40, 3 * 86400] and all(r["release"] == "0.64.0" for r in data)


@pytest.mark.parametrize("seconds, text", [(0, "0s"), (59, "59s"), (60, "1m"), (300, "5m"), (3599, "59m"), (3600, "1h"),
                                           (7200, "2h"), (86399, "23h"), (86400, "1d"), (3 * 86400, "3d"), (-5, "0s")])
def test_ages_are_in_the_coarsest_unit(seconds, text):
    from herdr_kit import migrate
    assert migrate.age_text(seconds) == text


def test_an_ended_record_in_from_is_not_an_agent_that_never_left(w, capsys):
    """A `moving` entry whose agent has ended (its record stays, no claude in its pane) runs nowhere, not in <from>."""
    entry("web", state_="moving")
    code, out, err = run(["migrate", "status", "--json"], capsys)
    assert json.loads(out)[0]["where"] == "from"                          # the control: its claude runs
    w.fake.end(w.fake.sessions["s1"], w.fake.agent("s1", "web"))
    code, out, err = run(["migrate", "status", "--json"], capsys)
    assert json.loads(out)[0]["where"] == "nowhere"


def test_status_asks_herdr_for_the_sessions_once_however_many_entries_there_are(w, capsys):
    for a in ("api", "web", "ops"):
        entry(a)
    run(["migrate", "status"], capsys)
    assert [c for c in w.fake.calls if c[1][:2] == ("session", "list")].__len__() == 1


def test_status_of_a_marker_that_cannot_be_read_is_an_error_row_naming_the_file(w, capsys):
    path = handoff_progress.active_path("s2")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{broken")
    code, out, err = run(["migrate", "status"], capsys)
    assert code == 1 and str(path) in out and "error" in out
    path.unlink()                                                       # the control
    assert run(["migrate", "status"], capsys)[0] == 0


def test_status_asks_herdr_nothing_about_the_entries_of_another_pool(w, capsys, monkeypatch):
    entry("api")
    migrate_ledger.add("s3", "kb", "s2", "sid-kb", "moved", "0.64.0")        # poolb: hidden from an agent of poola
    asked = []
    real = migrate.locate
    monkeypatch.setattr(migrate, "locate", lambda running, src, agent, e: asked.append(src) or real(running, src, agent, e))
    as_agent(monkeypatch, "s1")
    assert run(["migrate", "status"], capsys)[0] == 0
    assert asked == ["s1"]
    monkeypatch.delenv("HERDR_ENV")
    monkeypatch.delenv("HERDR_SESSION")
    asked.clear()
    assert run(["migrate", "status"], capsys)[0] == 0                       # the control: a person sees both
    assert sorted(asked) == ["s1", "s3"]
    only = [x for x in (migrate_ledger.path("s1"),) if x.exists()]
    only[0].unlink()
    as_agent(monkeypatch, "s1")
    monkeypatch.setattr(herdr, "call", lambda *a, **k: pytest.fail("only a hidden entry: nothing to ask Herdr"))
    code, out, err = run(["migrate", "status"], capsys)
    assert code == 0 and out.endswith("1 entry of another pool hidden\n")


def test_status_of_an_agent_with_only_hidden_rows_says_how_many_and_not_that_there_are_none(w, capsys, monkeypatch):
    entry("api")
    as_agent(monkeypatch, "s3")
    code, out, err = run(["migrate", "status"], capsys)
    assert code == 0 and out == "1 entry of another pool hidden\n"


def test_status_of_nothing_says_so(w, capsys, monkeypatch):
    monkeypatch.setattr(herdr, "call", lambda *a, **k: pytest.fail("no entry, no Herdr call"))
    code, out, err = run(["migrate", "status"], capsys)
    assert code == 0 and out == "nothing moved out, no migration in progress\n"
    code, out, err = run(["migrate", "status", "--json"], capsys)
    assert code == 0 and json.loads(out) == []


def test_status_names_a_migration_in_progress_and_one_whose_run_is_gone(w, capsys):
    marker(w, ("api",))
    code, out, err = run(["migrate", "status"], capsys)
    assert body(out) == "  run   migrate s1 → s2 in progress, 0/1 started\n"
    marker(w, ("api",), pid=dead_pid())
    code, out, err = run(["migrate", "status"], capsys)
    assert body(out) == ("  run   migrate s1 → s2 in progress, 0/1 started (its run is gone: `hk handoff resume s2`)\n")
    handoff_progress.write(handoff_progress.active_path("s2"), {"from": "s1", "to": "s2", "pid": os.getpid(),
                                                                "move": [], "progress": {}})       # a handoff: not listed
    assert run(["migrate", "status"], capsys)[1] == "nothing moved out, no migration in progress\n"


def test_status_does_not_guess_where_an_agent_is_when_herdr_does_not_answer(w, capsys, monkeypatch):
    entry("api")
    monkeypatch.setattr(herdr, "sessions", lambda *a, **k: (_ for _ in ()).throw(herdr.HerdrError("no answer")))
    code, out, err = run(["migrate", "status"], capsys)
    assert code == 0 and body(out) == "  s1/api -> s2  moved   0s  unknown (Herdr did not answer)\n"


# --- the pool wall -------------------------------------------------------------------------------------------

def as_agent(monkeypatch, session):
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_SESSION", session)


def test_status_through_the_wall(w, capsys, monkeypatch):
    entry("api")
    migrate_ledger.add("s3", "kb", "s2", "sid-kb", "moved", "0.64.0")        # the other pool's session
    as_agent(monkeypatch, "s1")
    code, out, err = run(["migrate", "status"], capsys)
    assert code == 0 and "s1/api" in out and "kb" not in out + err and "s3" not in out + err
    assert out.endswith("1 entry of another pool hidden\n")
    code, out, err = run(["migrate", "status", "--json"], capsys)
    assert [r["agent"] for r in json.loads(out)] == ["api"]                # stdout stays valid JSON
    assert err == "1 entry of another pool hidden\n"
    monkeypatch.delenv("HERDR_ENV")
    monkeypatch.delenv("HERDR_SESSION")
    code, out, err = run(["migrate", "status"], capsys)                    # a person sees every pool, grouped
    assert "[pool poola]\n  s1/api" in out and "[pool poolb]\n  s3/kb" in out and "hidden" not in out + err


def test_an_unknown_caller_of_status_is_refused_before_anything_is_read(w, capsys, monkeypatch):
    entry("api")
    as_agent(monkeypatch, "ghost")
    monkeypatch.setattr(herdr, "call", lambda *a, **k: pytest.fail("the wall comes before any Herdr read"))
    monkeypatch.setattr(migrate_ledger, "read", lambda s: pytest.fail("nor a ledger read"))
    code, out, err = run(["migrate", "status"], capsys)
    assert code == 3 and out == "" and err.startswith("hk migrate: unknown pool for ghost")


@pytest.mark.parametrize("who", ["s3", "ghost"])
@pytest.mark.parametrize("flag", ["--settle", "--undo"])
def test_settle_and_undo_refuse_across_the_wall_before_any_read(w, capsys, monkeypatch, who, flag):
    entry("api")
    runs_in(w, "s2", "api")
    as_agent(monkeypatch, who)
    monkeypatch.setattr(herdr, "call", lambda *a, **k: pytest.fail("the wall comes before any Herdr read"))
    monkeypatch.setattr(migrate_ledger, "read", lambda s: pytest.fail("nor a ledger read"))
    code, out, err = run(["migrate", flag, "s1"], capsys)
    assert code == 3 and out == "" and len(err.strip().splitlines()) == 1, err
    if who == "s3":
        assert "s1" not in err and "poola" not in err           # names nothing of the other pool
    assert list(json.loads(migrate_ledger.path("s1").read_text())) == ["api"]       # the entry is what it was


def test_an_agent_of_the_pool_may_settle(w, capsys, monkeypatch):
    """The control of the wall test: the pool's own agent gets through."""
    entry("api")
    runs_in(w, "s2", "api")
    as_agent(monkeypatch, "s1")
    assert run(["migrate", "--settle", "s1"], capsys)[0] == 0 and migrate_ledger.read("s1") == {}


# --- the flags -----------------------------------------------------------------------------------------------

@pytest.mark.parametrize("argv", [
    ["migrate", "--settle", "s1", "--undo", "s1"],
    ["migrate", "--settle", "s1", "s2"],
    ["migrate", "--undo", "s1", "--all"],
    ["migrate", "--undo", "s1", "--project", "api"],
    ["migrate", "--settle", "s1", "--dry-run"],
    ["migrate", "--settle", "s1", "--json"],
    ["migrate", "--undo", "s1", "--agents", ","],
    ["migrate", "status", "--agents", "api"],
    ["migrate", "status", "--force"],
    ["migrate", "status", "--all"],
    ["migrate", "s1", "s2", "--all", "--force"],
    ["migrate", "s1", "s2", "--all", "--json"],
])
def test_flag_combinations_that_mean_nothing_are_usage_errors(w, capsys, argv):
    entry("api")
    code, out, err = run(argv, capsys)
    assert code == 1 and out == "" and err.startswith("usage: hk migrate"), (argv, err)
    assert migrate_ledger.read("s1") and w.writes() == []


# --- the inbox ----------------------------------------------------------------------------------------------

MOVED_TEXT = ("{agent} moved out of s1 to s2 by hk migrate, so nobody in s1 would read the message: "
              "hk inbox send s2/{agent}")


def test_inbox_send_to_a_moved_agent_names_where_it_went_not_what_runs_in_from(w):
    migrate_ledger.add("s1", "kb", "s2", "sid-kb", "moved", "0.64.0")
    with pytest.raises(inbox.InboxError) as e:
        inbox.send("s1/kb", "hi", as_="s1/api")
    assert str(e.value) == MOVED_TEXT.format(agent="kb") and "running:" not in str(e.value)
    with pytest.raises(inbox.InboxError) as e:                           # the control: never moved
        inbox.send("s1/zz", "hi", as_="s1/api")
    assert str(e.value) == OLD_TEXT.format(agent="zz")
    assert not inbox.box("s1", "kb").exists() and not inbox.box("s2", "kb").exists()       # no forwarding, no waiting copy


def test_a_moving_entry_says_the_agent_was_being_moved_not_that_it_moved(w):
    """The exit may not have come: `moving` is "was being moved out", `moved` is "moved out" (the control, above)."""
    entry("kb", state_="moving")
    with pytest.raises(inbox.InboxError) as e:
        inbox.send("s1/kb", "hi", as_="s1/api")
    assert str(e.value) == MOVED_TEXT.format(agent="kb").replace("kb moved out", "kb was being moved out")
    assert "kb moved out" not in str(e.value)


def test_a_configured_agent_that_moved_out_is_refused_too_or_the_hint_would_never_be_seen(w):
    """`api` is a project's agent, so the old rule let the message wait for it; its entry says it runs elsewhere."""
    entry("api")
    vanish(w, "s1", "api")
    with pytest.raises(inbox.InboxError) as e:
        inbox.send("s1/api", "hi", as_="s1/web")
    assert str(e.value) == MOVED_TEXT.format(agent="api")
    inbox.send("s1/ops", "hi", as_="s1/web")                              # the control: a configured agent with no entry
    assert [m["body"] for _, m in inbox.pending("s1", "ops")] == ["hi"]
    inbox.send("s1/api", "hi", as_="s1/web", queue=True)                   # --queue is the explicit way to leave one
    assert [m["body"] for _, m in inbox.pending("s1", "api")] == ["hi"]


def test_a_moved_entry_with_the_agent_still_listed_does_not_say_it_is_not_there(w):
    """Herdr still lists `api` (an ended record, a pane not yet cleared): the old text "no agent api in s1 (running: api, ...)"
    would contradict the hint that follows it, so with an entry only the hint's sentence is said."""
    entry("api")
    assert w.fake.agent("s1", "api")
    with pytest.raises(inbox.InboxError) as e:
        inbox.send("s1/api", "hi", as_="s1/web")
    assert str(e.value) == MOVED_TEXT.format(agent="api") and "no agent" not in str(e.value)


def test_a_moving_entry_does_not_refuse_an_agent_that_still_runs_in_from(w):
    entry("web", state_="moving")
    inbox.send("s1/web", "hi", as_="s1/api")
    assert [m["body"] for _, m in inbox.pending("s1", "web")] == ["hi"]


def test_nothing_is_refused_on_a_guess_when_herdr_lists_no_agents(w):
    """The old rule, and the ledger does not change it: a session that lists nothing refuses no message."""
    entry("api")
    w.fake.sessions["s1"]["agents"] = []
    inbox.send("s1/api", "hi", as_="s1/web")
    assert [m["body"] for _, m in inbox.pending("s1", "api")] == ["hi"]


def test_a_damaged_ledger_never_breaks_a_send(w):
    path = migrate_ledger.path("s1")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("not json")
    with pytest.raises(inbox.InboxError) as e:
        inbox.send("s1/zz", "hi", as_="s1/api")
    assert str(e.value) == OLD_TEXT.format(agent="zz")
    inbox.send("s1/ops", "hi", as_="s1/api")


# --- hk pool adopt carries the ledger -----------------------------------------------------------------------

KB = {"kb": {"to": "sw2", "sid": "sid-kb", "at": 1.0, "release": "0.64.0", "state": "moved"}}


@pytest.fixture
def adopt_cfg(home, write_config):
    write_config(CFG.format(home=home))
    return config.load(check_paths=False)


def test_adopt_moves_the_moved_out_ledger_and_its_lock_with_the_rest_of_a_sessions_state(home, adopt_cfg):
    old = put(state("migrate", "out-sw.json"), json.dumps(KB))
    lock = put(state("migrate", "out-sw.lock"), "")
    other = put(state("migrate", "out-sd.json"), json.dumps(KB))        # a session of the default pool: not this profile's
    assert migrate_ledger.read("sw") == {}                              # the hole: the pool's path is the new place
    got = pooladopt.adopt(adopt_cfg, "pw", apply=True)
    assert {m.src for m in got} >= {old, lock}
    assert not old.exists() and not lock.exists()
    assert migrate_ledger.path("sw") == state("pools", "work", "migrate", "out-sw.json")
    assert migrate_ledger.read("sw") == KB                              # `hk open sw` still skips kb
    assert state("pools", "work", "migrate", "out-sw.lock").exists()
    assert other.exists() and migrate_ledger.read("sd") == KB           # the control: another pool's file is not moved


def test_adopt_moves_the_resume_hints_of_an_undo_with_the_ledger(home, adopt_cfg):
    hint = put(state("migrate", "back-sw.json"), json.dumps({"kb": "sid-kb"}))
    other = put(state("migrate", "back-sd.json"), json.dumps({"kb": "sid-kb"}))
    got = pooladopt.adopt(adopt_cfg, "pw", apply=True)
    assert {m.src for m in got} == {hint} and not hint.exists() and other.exists()
    assert migrate_ledger.read_back("sw") == {"kb": "sid-kb"}


def test_adopt_plan_lists_the_ledger_and_moves_nothing(home, adopt_cfg):
    old = put(state("migrate", "out-sw.json"), json.dumps(KB))
    moves = pooladopt.adopt(adopt_cfg, "pw")
    assert [m.src for m in moves] == [old] and not state("pools").exists()


def test_the_journal_of_an_adopt_that_moved_the_ledger_validates_and_undo_puts_it_back(home, adopt_cfg):
    old = put(state("migrate", "out-sw.json"), json.dumps(KB))
    lock = put(state("migrate", "out-sw.lock"), "")
    got = pooladopt.adopt(adopt_cfg, "pw", apply=True)
    data = pooladopt.read_journal(got.journal)                          # validated against the old and new places
    assert {m["src"] for m in data["moves"]} == {str(old), str(lock)}
    pooladopt.undo(got.journal)
    assert old.read_text() == json.dumps(KB) and lock.exists()
    assert not state("pools", "work", "migrate", "out-sw.json").exists()
    assert migrate_ledger.read("sw") == {}                              # back in the old place the pool does not read


def test_a_failed_adopt_rolls_the_ledger_back_with_the_others(home, adopt_cfg, monkeypatch):
    pending = put(state("handoff", "pending-sw.json"), '{"to": "sw"}')
    old = put(state("migrate", "out-sw.json"), json.dumps(KB))
    lock = put(state("migrate", "out-sw.lock"), "")
    real = pooladopt.move_file

    def failing(src, dst):
        if src.name == "out-sw.lock":
            raise pooladopt.AdoptError("disk full")
        return real(src, dst)
    monkeypatch.setattr(pooladopt, "move_file", failing)
    with pytest.raises(pooladopt.AdoptError, match="rolled back"):
        pooladopt.adopt(adopt_cfg, "pw", apply=True)
    assert pending.exists() and old.exists() and lock.exists()
    assert not state("pools", "work").exists() or not list(state("pools", "work").rglob("*.json"))
