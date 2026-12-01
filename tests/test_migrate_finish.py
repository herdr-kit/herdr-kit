# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The end of a migration: the going agents started in <to>, the report, the failure cases, `hk handoff resume` and
`abandon` of a migrate marker, the reverse migration, and what happens to an agent whose `/exit` is not settled.

The world is `tests/test_migrate_plan.py`'s: the in-memory Herdr, `s1` (profile `pa`) running api, web and ops, `s2`
(profile `pb`, same pool) running and empty. The run goes all the way: `reconcile.reconcile` of <to> and the starts run
against the in-memory Herdr; `compact.alarm` is the world's recorder, `compact.note_low_server` a recorder, the `ps`
check of `other_runs` and the detached runner are replaced. No test raises a notification or runs a real `ps`."""
import json
import os
import re
import subprocess
import time
from types import SimpleNamespace

import pytest
from test_migrate_copy import CLEARS, forgetting, one_profile, put, trusted
from test_migrate_plan import CONFIG, W, dead_pid, workspace
from test_migrate_run import (NOTICE_MARK, cfg_of, exits, hook_prompts, is_cancel, plan_of, rows,
                              run, three, typed)

from fakes.herdr_memory import given
from herdr_kit import (cli, compact, config, handoff, handoff_progress, herdr, inbox, migrate, migrate_ledger,
                       reconcile, restart, switch)

REAL_HANDOFF_RUNNING = switch.handoff_running
WATCHES = '''
[[watch]]
name = "api-gate"
agent = "s1/api"
command = ["/bin/true"]
every = "5m"
[[watch]]
name = "ops-gate"
agent = "s1/ops"
command = ["/bin/true"]
every = "5m"
'''


def resume_args(args):
    """The two arguments before the start prompt (or the last two without one): `--resume <sid>` when resumed."""
    return list(args[-3:-1] if given(args) else args[-2:])


class Reached(Exception):
    pass


@pytest.fixture(autouse=True)
def quiet(monkeypatch):
    """No other runner, no real server-priority look; the second is what was asked."""
    monkeypatch.setattr(migrate, "other_runs", lambda pid: [])
    lows = []
    monkeypatch.setattr(compact, "note_low_server", lambda s, probe=None: lows.append(s) or "")
    return lows


@pytest.fixture
def w(home, write_config, monkeypatch):
    return W(home, write_config, monkeypatch, CONFIG + '\n[handoff]\nconversation = "resume"\n')


def marker(to="s2"):
    return handoff_progress.load(to)


def started(w, session="s2"):
    return sorted(w.fake.started(session))


def pane_of(w, session, project):
    """The pane an agent of `project` starts in: the first pane of the workspace labelled so."""
    return next(f"{x['id']}:p1" for x in w.fake.sessions[session]["workspaces"] if x["label"] == project)


def die_before_the_end(w, monkeypatch=None, what="start_in"):
    """The run ends at the point where the agents would be started in <to>, as a crash there would leave it: the marker
    stays, with a pid nobody has."""
    with w.monkeypatch.context() as m:
        m.setattr(handoff, what, lambda *a, **kw: (_ for _ in ()).throw(Reached()))
        with pytest.raises(Reached):
            run(w)
    handoff_progress.note("s2", pid=dead_pid())


def resume(w, to="s2"):
    """What `hk handoff resume` does for a crashed move: the detached runner runs the marker."""
    sent = []

    def detach(path, log_path):
        sent.append(path)
        handoff.run_file(cfg_of(w), str(path))
    w.monkeypatch.setattr(handoff, "detach", detach)
    ok = handoff.resume_parked(cfg_of(w), to)
    return ok, sent


# --- the start in <to> --------------------------------------------------------------------------------------------

def test_the_going_agents_start_at_once_in_their_slots_and_resume(w, monkeypatch, quiet, capsys):
    path = config.config_path()
    path.write_text(path.read_text() + WATCHES)
    reconciles = []
    real = reconcile.reconcile
    monkeypatch.setattr(reconcile, "reconcile", lambda cfg, s, **kw: (reconciles.append((s.name, kw)),
                                                                      real(cfg, s, **kw))[1])
    ok, p = run(w)
    assert ok is True
    assert started(w) == ["api", "web"]
    starts = {a[2]: a[a.index("--pane") + 1] for s, a in w.fake.calls if s == "s2" and a[:2] == ("agent", "start")}
    assert starts == {"api": pane_of(w, "s2", "api"), "web": pane_of(w, "s2", "web")}
    assert {a[2]: resume_args(a) for s, a in w.fake.calls if s == "s2" and a[:2] == ("agent", "start")} == {
        "api": ["--resume", "sid-api"], "web": ["--resume", "sid-web"]}
    assert reconciles == [("s2", {"no_start": True})] and quiet == ["s2"]
    assert set(w.e.read_in) == {str(w.c2)}                         # RESUMED was looked for in <to>'s profile
    table = capsys.readouterr().out
    assert re.search(r"^api\s+yes\s+yes\s+yes\s", table, re.M) and re.search(r"^web\s+yes\s+yes\s+yes\s", table, re.M)
    text = path.read_text()
    assert 'agent = "s2/api"' in text and 'agent = "s1/ops"' in text           # only the moved agent's watch follows
    assert len(list(path.parent.glob("config.toml.bak-*"))) == 1
    assert marker() is None and sorted(migrate_ledger.read("s1")) == ["api", "web"]
    assert {v["state"] for v in migrate_ledger.read("s1").values()} == {"moved"}


def test_the_other_agents_of_to_and_the_staying_agents_of_from_see_no_herdr_call_but_the_cancel_prompt(w):
    """Review focus 5: `web` (pane 1 of the split pair) runs in s2 and stays there, `web-review` moves into pane 2; `api`
    is selected but never answers READY, `ops` and the s1 `web` are not selected; `docs` runs in s2. Every call that is
    not a read is accounted for."""
    w.fake.add("s1", agents=[("web-review", "idle")])
    wid = workspace(w, "s2", "web", panes=2, agent="web")
    workspace(w, "s2", "docs", agent="docs")
    w.e.replies["api"] = ""                                         # selected, but never answers: it stays
    w.e.replies["web-review"] = "READY-FOR-HANDOFF id={id} state={state}"
    w.e.resumed.discard("api")
    w.e.resumed.add("web-review")
    ok, p = run(w, ("api", "web-review"))
    assert ok is True and exits(w) == ["web-review"] and started(w) == ["web-review"]
    reads = {("session", "list"), ("agent", "list"), ("agent", "get"), ("agent", "read"), ("pane", "list"),
             ("pane", "process-info"), ("workspace", "list"), ("tab", "list")}
    assert not w.fake.stops()
    s1 = [a for s, a in w.fake.calls if s == "s1" and a[:2] not in reads]
    assert {a[:2] for a in s1} == {("agent", "prompt"), ("agent", "rename")}        # no key, no stop, no start in s1
    assert {a[2] for a in s1} == {"api", "web-review", w.pane("web-review")}        # not ops, not the s1 web
    api = [a[3] for a in s1 if a[:3] == ("agent", "prompt", "api")]
    assert len(api) == 2 and api[0].startswith(NOTICE_MARK) and is_cancel(cfg_of(w), api[1], "no READY")
    s2 = [a for s, a in w.fake.calls if s == "s2" and a[:2] not in reads]
    assert {a[:2] for a in s2} <= {("agent", "start"), ("agent", "prompt"), ("workspace", "create"), ("tab", "rename")}
    assert not [a for a in s2 if a[:2] in (("agent", "start"), ("agent", "prompt")) and a[2] in ("web", "docs", "api")]
    assert [a[a.index("--pane") + 1] for a in s2 if a[:2] == ("agent", "start")] == [f"{wid}:p2"]
    assert w.fake.agent("s2", "web")["pane_id"] == f"{wid}:p1"                      # the first of the pair is as it was


def test_the_marker_ends_with_no_last_from_so_open_of_from_attaches_to_from(w, monkeypatch, capsys):
    ok, _ = run(w)
    assert ok is True and marker() is None
    assert not handoff_progress.last_path("s1").exists()
    assert handoff_progress.moving_out("s1") is None and handoff_progress.followed_to("s1", time.time()) is None
    attached, opened = [], []
    real = subprocess.run

    def fake_run(args, *a, **kw):
        if args and args[0] == herdr.binary():
            attached.append(args)
            return subprocess.CompletedProcess(args, 0)
        return real(args, *a, **kw)
    monkeypatch.setattr(cli.subprocess, "run", fake_run)
    monkeypatch.setattr(reconcile, "reconcile", lambda cfg, s, **kw: opened.append(s.name))
    with pytest.raises(SystemExit):
        cli.cmd_open(SimpleNamespace(session="s1"))
    assert opened == ["s1"] and len(attached) == 1 and "s1" in " ".join(attached[0])
    assert "following" not in capsys.readouterr().out


def test_unread_mail_of_a_going_agent_is_carried_to_its_box_in_to(w):
    inbox.send("s1/api", "please look at the build", sender="herdr-kit", system=True)
    assert len(inbox.pending("s1", "api")) == 1
    ok, _ = run(w)
    assert ok is True
    assert inbox.pending("s1", "api") == []
    assert [m["body"] for _, m in inbox.pending("s2", "api")] == ["please look at the build"]
    assert inbox.pending("s2", "web") == [] and inbox.pending("s1", "web") == []        # the control: nobody else's


# --- the report ---------------------------------------------------------------------------------------------------

def test_the_report_says_moved_n_of_m_and_why_each_stayed(w):
    names = three(w)
    ok, p = run(w, names)
    assert ok is True and started(w) == ["api"]
    line = "moved 1 of 3; stayed: web (DEFER), web-review (no READY in 1 min)"
    assert w.e.alarms[-1] == ("s2", f"hk migrate s1 -> s2: {line}")
    done = [r for r in rows(w) if r["action"] == "migrate_done"]
    assert len(done) == 1 and done[0]["reason"].startswith(f"hk migrate s1 -> s2: {line}")
    assert not [r for r in rows(w) if r["action"].startswith("handoff_")]
    assert marker() is None


def test_a_move_that_ends_with_a_problem_says_what_and_how_to_go_on(w):
    w.e.resumed.discard("web")                                       # web never answers RESUMED
    ok, p = run(w)
    assert ok is False
    text = w.e.alarms[-1][1]
    assert text.startswith("hk migrate s1 -> s2: moved 2 of 2; web: no RESUMED within 30 min")
    assert "hk handoff s1 -> s2" not in text and "do not `hk open s1`" not in text
    assert "hk handoff resume s2" in text and "hk migrate s2 s1 --agents" in text
    assert marker() is None or marker()["progress"]["web"]["state"] != "resumed"


def test_a_slot_taken_between_the_last_look_and_the_start_is_not_a_start_and_prompts_nobody(w, monkeypatch):
    """Another agent takes api's pane in s2 after the last look: api has already exited, so its entry and the marker stay
    and the alarm says it was not started; the agent in the pane is never prompted (`present` is no start of ours)."""
    real = migrate.last_look

    def look_then_squat(cfg, p, go, stay, keys):
        kept = real(cfg, p, go, stay, keys)
        workspace(w, "s2", "api", agent="squatter")
        return kept
    monkeypatch.setattr(migrate, "last_look", look_then_squat)
    ok, _ = run(w)
    assert ok is False and started(w) == ["web"]
    text = w.e.alarms[-1][1]
    assert "api not started: slot w1:p1 in s2 was taken by another agent" in text and "hk handoff resume s2" in text
    assert not [x for x in w.fake.prompts("s2") if x[1] == "squatter"]            # nothing was said to the other agent
    assert marker() is not None and marker()["progress"]["api"]["state"] == "failed"
    assert sorted(migrate_ledger.read("s1")) == ["api", "web"]                   # api is out of s1 and runs nowhere yet


# --- to dies, the runner dies ---------------------------------------------------------------------------------------

def to_dies(w, monkeypatch):
    def boom(cfg, s, **kw):
        raise herdr.HerdrError("herdr workspace list failed: socket closed")
    monkeypatch.setattr(reconcile, "reconcile", boom)


def test_to_dying_mid_start_raises_the_alarm_and_keeps_marker_and_ledger(w, monkeypatch, capsys):
    to_dies(w, monkeypatch)
    ok, _ = run(w)
    assert ok is False
    assert "FAILED after the agents left s1: hk up s2 failed" in capsys.readouterr().out
    text = w.e.alarms[-1][1]
    assert text.startswith("hk migrate s1 -> s2: hk up s2 failed: ")
    assert "`hk open s2`" in text and "`hk handoff resume s2`" in text
    assert "do not `hk open s1`" not in text and "hk handoff s1" not in text
    assert marker() is not None and "moved" in marker()
    assert sorted(migrate_ledger.read("s1")) == ["api", "web"] and not handoff_progress.last_path("s1").exists()
    assert [r["action"] for r in rows(w)].count("migrate_failed") == 1


def test_the_failed_alarm_of_a_handoff_keeps_its_own_words(w):
    """The control of the test above: a plan without `kind`."""
    p = plan_of(w)
    del p["kind"]
    handoff_progress.begin(p)
    handoff_progress.note("s2", moved={"api": None})
    assert handoff.failed(p, "boom") is False
    assert w.e.alarms[-1][1] == "hk handoff s1 -> s2: boom; `hk handoff resume s2` finishes the move (do not `hk open s1`: " \
                                "its conversations would run there and again in s2)"


def test_hk_handoff_resume_finishes_a_crashed_migration_and_keeps_its_ledger(w, monkeypatch):
    die_before_the_end(w, monkeypatch)
    assert "moved" in marker() and started(w) == []
    w.fake.sessions["s1"]["running"] = False                        # s1 is gone by now: nothing needs it
    ok, sent = resume(w)
    assert ok is True and len(sent) == 1
    assert started(w) == ["api", "web"] and marker() is None
    assert not handoff_progress.last_path("s1").exists()
    assert {v["state"] for v in migrate_ledger.read("s1").values()} == {"moved"} and len(migrate_ledger.read("s1")) == 2


def test_the_resume_of_a_crashed_migration_moves_the_watches_of_the_agents_it_starts(w, monkeypatch):
    """A run that died before `start_in` never followed the watches: the resume does it for the agents it starts, and
    leaves the watch of an agent that stays (`ops`) where it is."""
    path = config.config_path()
    path.write_text(path.read_text() + WATCHES)
    die_before_the_end(w, monkeypatch)
    assert 'agent = "s1/api"' in path.read_text()                  # the crash left them pinned to <from>
    w.fake.sessions["s1"]["running"] = False
    ok, _ = resume(w)
    text = path.read_text()
    assert ok is True and started(w) == ["api", "web"]
    assert 'agent = "s2/api"' in text and 'agent = "s1/ops"' in text and 'agent = "s1/api"' not in text


def test_a_run_that_died_before_the_copy_names_the_undo_not_hk_open_from(w, monkeypatch, capsys):
    monkeypatch.setattr(migrate, "move", lambda *a, **kw: (_ for _ in ()).throw(Reached()))
    with pytest.raises(Reached):
        run(w)
    handoff_progress.note("s2", pid=dead_pid())
    assert "moved" not in marker()
    capsys.readouterr()
    assert handoff.finish_crashed(cfg_of(w), "s2") is False
    out = capsys.readouterr().out
    assert "hk migrate --undo s1 --agents api,web" in out and "hk open s1" not in out and "died before" in out
    assert marker() is None and sorted(migrate_ledger.read("s1")) == ["api", "web"]
    assert not handoff_progress.last_path("s1").exists()


def test_the_handoff_text_of_the_same_case_is_unchanged(w, capsys):
    """The control of the test above: a handoff marker without `moved`."""
    p = plan_of(w)
    del p["kind"]
    handoff_progress.begin(p)
    handoff_progress.note("s2", pid=dead_pid())
    assert handoff.finish_crashed(cfg_of(w), "s2") is False
    out = capsys.readouterr().out
    assert "bring them back with `hk open s1`" in out and "--undo" not in out
    assert handoff_progress.last_path("s1").exists()


def test_from_dying_while_migrating_leaves_the_exited_agents_in_the_marker_and_resume_starts_them(w, monkeypatch):
    die_before_the_end(w, monkeypatch)
    w.fake.sessions["s1"]["running"] = False
    m = marker()
    assert sorted(a["agent"] for a in m["move"]) == ["api", "web"] and set(m["progress"]) == {"api", "web"}
    assert {s["state"] for s in m["progress"].values()} == {"planned"}
    ok, _ = resume(w)
    assert ok is True and started(w) == ["api", "web"]
    assert sorted(migrate_ledger.read("s1")) == ["api", "web"]       # settled or undone by a person, never by the run


def test_hk_handoff_abandon_of_a_migrate_marker_keeps_the_entries_and_says_so(w, monkeypatch, capsys):
    die_before_the_end(w, monkeypatch)
    capsys.readouterr()
    assert handoff.abandon(cfg_of(w), "s2") is True
    out = capsys.readouterr().out
    assert "ledger" in out and "hk migrate --undo s1 --agents api,web" in out and "hk open s2" in out
    assert marker() is None and sorted(migrate_ledger.read("s1")) == ["api", "web"]
    assert not handoff_progress.last_path("s1").exists() and list(handoff_progress.folder("s2").glob("abandoned-s2-*"))


def test_the_abandon_text_of_a_handoff_is_unchanged(w, capsys):
    """The control of the test above."""
    p = plan_of(w)
    del p["kind"]
    handoff_progress.begin(p)
    handoff_progress.note("s2", pid=dead_pid())
    assert handoff.abandon(cfg_of(w), "s2") is True
    out = capsys.readouterr().out
    assert "the move from s1 is abandoned" in out and "ledger" not in out


# --- the reverse migration, one run into a session at a time ---------------------------------------------------------

def answer_for_new_conversations(w):
    """The agents a migration started in s2 are new records (`new-<name>`): what they answer in the reverse."""
    ids = {}

    def on(sname, agent, text):
        m = re.search(r"id=([0-9a-f]{6})", text)
        if m:
            ids[(sname, agent)] = m.group(1)
    hook_prompts(w, on)
    inner = restart.answer

    def answer(cdir, sid, rx, since):
        if sid and sid.startswith("new-"):
            return rx.search(f"READY-FOR-HANDOFF id={ids.get(('s2', sid[4:]))} state={w.e.state}")
        if sid is None and cdir == str(w.c1):
            return rx.search(" ".join(f"RESUMED id={i}" for (s, _), i in ids.items() if s == "s1"))
        return inner(cdir, sid, rx, since)
    w.monkeypatch.setattr(restart, "answer", answer)


def test_the_reverse_migration_removes_the_entries_of_the_agents_it_started(w):
    w.fake.session_survives_exit = False                             # a ended pane shows nothing: s1's slots are free
    ok, _ = run(w)
    assert ok is True and sorted(migrate_ledger.read("s1")) == ["api", "web"]
    answer_for_new_conversations(w)
    w.fake.raises["web"] = herdr.HerdrError("herdr agent start web failed: agent_pane_busy: not an available shell")
    ok, p = run(w, ("api", "web"), src="s2", dst="s1")
    assert ok is False                                               # web did not start
    assert w.e.alarms[-1][1].startswith("hk migrate s2 -> s1: moved 1 of 2; web not started")
    assert [a for _, a in w.fake.calls if a[:2] == ("agent", "start") and a[2] == "api"][-1]
    assert sorted(migrate_ledger.read("s1")) == ["web"]              # api runs in s1 again: its entry is gone
    own = migrate_ledger.read("s2")
    assert sorted(own) == ["api", "web"] and {e["to"] for e in own.values()} == {"s1"}


def test_a_second_run_into_the_same_session_is_refused_while_a_marker_exists(w, monkeypatch):
    die_before_the_end(w, monkeypatch)
    handoff_progress.note("s2", pid=os.getpid())       # its run lives
    p = w.plan("agents", {"ops"}, src="s1", dst="s2")
    assert any("migrate s1 → s2 in progress" in r for r in p["refusals"])
    assert p["move"] == []


def test_a_plan_into_the_same_session_goes_ahead_once_the_marker_is_gone(w):
    """The positive control of the test above."""
    run(w, ("api",))
    assert marker() is None
    p = w.plan("agents", {"web"}, src="s1", dst="s2")
    assert p["refusals"] == [] and [a["agent"] for a in p["move"]] == ["web"]


def test_a_handoff_into_from_or_to_is_refused_while_a_migration_runs_and_the_switch_sees_it(w, monkeypatch, tmp_path):
    die_before_the_end(w, monkeypatch)
    handoff_progress.note("s2", pid=os.getpid())
    cfg = cfg_of(w)
    w.fake.add("s4", running=False)
    for src, dst in (("s1", "s4"), ("s4", "s2")):                    # <from> of the migration, and <to> of it
        w.fake.sessions[src]["running"] = True
        refusals = handoff.plan(cfg, cfg.session(src), cfg.session(dst))["refusals"]
        assert any("migrate s1 → s2 in progress" in r for r in refusals), (src, dst, refusals)
    ended = marker()
    handoff_progress.finish(ended, "done")
    w.fake.sessions["s1"]["running"] = True
    refusals = handoff.plan(cfg, cfg.session("s1"), cfg.session("s4"))["refusals"]
    assert not [r for r in refusals if "in progress" in r]           # the control: gone with the marker
    # the detached runner is the handoff's own: the same ps line, so the switch sees a migration as a handoff
    seen = []
    monkeypatch.setattr(handoff, "subprocess", SimpleNamespace(Popen=lambda argv, **kw: seen.append(argv), DEVNULL=subprocess.DEVNULL))
    handoff.detach(tmp_path / "plan.json", tmp_path / "plan.log")
    line = " ".join(seen[0])
    ps = lambda out: (lambda *a, **kw: subprocess.CompletedProcess(a, 0, out, ""))      # noqa: E731
    monkeypatch.setattr(switch.subprocess, "run", ps(f"zsh\n{line}\n"))
    assert REAL_HANDOFF_RUNNING() is True
    monkeypatch.setattr(switch.subprocess, "run", ps("zsh\n/usr/bin/python3 other.py\n"))
    assert REAL_HANDOFF_RUNNING() is False


def test_a_handoff_marker_does_not_make_another_handoff_refuse_as_a_migration_does(w):
    """The control of the test above: the refusal is for a migration's marker only."""
    p = plan_of(w)
    del p["kind"]
    handoff_progress.begin(p)
    w.fake.add("s4", running=False)
    cfg = cfg_of(w)
    assert not [r for r in handoff.plan(cfg, cfg.session("s1"), cfg.session("s4"))["refusals"]
                if "a migration is working" in r]


def test_the_foreground_part_starts_the_handoffs_own_detached_runner(w, monkeypatch):
    called = []
    monkeypatch.setattr(handoff, "detach", lambda path, log_path: called.append((path, log_path)))
    cfg = cfg_of(w)
    assert migrate.migrate(cfg, cfg.session("s1"), cfg.session("s2"), migrate.Selector("agents", frozenset({"api"})))
    assert len(called) == 1 and json.loads(called[0][0].read_text())["kind"] == "migrate"


# --- M3: an agent whose /exit is not settled -----------------------------------------------------------------------------

def never_seen_gone(w, monkeypatch):
    """`restart.wait_shell` answers "still there" (the shell never showed within the wait): the final look decides."""
    monkeypatch.setattr(restart, "wait_shell", lambda sname, pane, seconds=60: False)


def ps_shows(w, monkeypatch, *panes):
    monkeypatch.setattr(handoff, "claude_procs", lambda sname, cdir: [(4100 + i, p) for i, p in enumerate(panes)])


def test_m3_a_claude_that_is_in_the_foreground_at_the_final_look_stays_and_is_told(w, monkeypatch):
    w.fake.dialog["api"] = "claude is thinking about it"             # the /exit does not take: claude stays in the pane
    never_seen_gone(w, monkeypatch)
    ok, p = run(w)
    assert ok is True and started(w) == ["web"]
    assert is_cancel(cfg_of(w), typed(w, "api")[-1], "/exit refused or claude did not exit")
    assert sorted(migrate_ledger.read("s1")) == ["web"] and "api" in p["stayed"]


def test_m3_a_claude_in_the_foreground_at_the_final_look_of_the_move_stays_and_is_told(w, monkeypatch):
    """The exit looked finished (`wait_shell`), but `move` finds claude in the pane's foreground: alive, so told."""
    w.fake.dialog["api"] = "claude is thinking about it"
    monkeypatch.setattr(restart, "wait_shell", lambda *a, **kw: True)
    ps_shows(w, monkeypatch, w.pane("api"))
    ok, p = run(w)
    assert ok is True and started(w) == ["web"] and p["stayed"] == {"api": migrate.OUTLIVED}
    assert is_cancel(cfg_of(w), typed(w, "api")[-1], migrate.OUTLIVED)
    assert sorted(migrate_ledger.read("s1")) == ["web"]


def test_m3_every_claude_in_the_foreground_at_the_final_look_ends_the_marker_and_moves_nothing(w, monkeypatch):
    w.fake.dialog["api"] = w.fake.dialog["web"] = "claude is thinking about it"
    monkeypatch.setattr(restart, "wait_shell", lambda *a, **kw: True)
    ps_shows(w, monkeypatch, w.pane("api"), w.pane("web"))
    ok, p = run(w)
    assert ok is True and started(w) == [] and marker() is None and migrate_ledger.read("s1") == {}
    assert w.e.alarms[-1][1] == (f"hk migrate s1 -> s2: moved 0 of 2; stayed: api ({migrate.OUTLIVED}), "
                                 f"web ({migrate.OUTLIVED})")


def test_m3_a_claude_that_ended_after_the_wait_goes_on_as_exited(w, monkeypatch):
    never_seen_gone(w, monkeypatch)                                  # the /exit landed late: only a shell is there now
    ok, p = run(w)
    assert ok is True and started(w) == ["api", "web"] and p.get("stayed") == {}
    assert typed(w, "api")[-1] != "" and not any(is_cancel(cfg_of(w), t, "") for t in typed(w, "api")[1:])
    assert sorted(migrate_ledger.read("s1")) == ["api", "web"]


def trust_both(w):
    put(w.c1, ".claude.json", json.dumps({"projects": {str(w.home / n): {"hasTrustDialogAccepted": True}
                                                       for n in ("api", "web")}}))


def test_m3_a_process_still_ending_blocks_the_agent_and_nothing_is_typed(w, monkeypatch, capsys):
    never_seen_gone(w, monkeypatch)
    ps_shows(w, monkeypatch, w.pane("api"))                          # only a shell in front, a claude of that pane alive
    trust_both(w)
    ok, p = run(w)
    assert ok is False and started(w) == ["web"]
    assert typed(w, "api") == [typed(w, "api")[0], "/exit"] and NOTICE_MARK in typed(w, "api")[0]    # no cancel text
    assert migrate_ledger.read("s1")["api"]["state"] == "moved"
    m = marker()
    assert "api" in m["blocked"] and "still ending" in m["blocked"]["api"] and "api" in {a["agent"] for a in m["move"]}
    assert m["progress"]["api"]["state"] == "planned" and "api" not in p["stayed"]
    assert not (w.c2 / "projects/-api").exists()                     # nothing copied while a process may still write
    alarm = [t for s, t in w.e.alarms if "api" in t and "still ending" in t]
    assert alarm and all(t.startswith("hk migrate s1 -> s2: ") and "hk handoff resume s2" in t for t in alarm)
    assert not [t for _, t in w.e.alarms if "hk handoff s1" in t or "do not `hk open s1`" in t]
    texts = [t for _, t in w.e.alarms]
    assert "hk migrate s1 -> s2: all 1 run; 1 prompted, 0 asleep" in texts      # the report is about the agents that started
    first = next(t for t in texts if "still ending" in t)
    assert "`hk migrate --undo s1 --agents api` gives" in first             # web runs in s2: it is not given back
    assert "FAILED after the agents left s1: api: " in capsys.readouterr().out
    assert trusted(w.c2) == {str(w.home / "web")}                           # api's folder waits with api
    assert any("to the migration)" in t for t in texts)


def test_m3_the_resume_starts_the_blocked_agent_only_once_its_process_is_gone(w, monkeypatch):
    never_seen_gone(w, monkeypatch)
    ps_shows(w, monkeypatch, w.pane("api"))
    trust_both(w)
    run(w)
    assert marker() is not None and marker().get("pid") is None
    resume(w)
    assert "api" not in started(w) and "api" in marker()["blocked"] and marker().get("pid") is None   # still ending
    assert typed(w, "api").count("/exit") == 1 and not any("called off" in t for t in typed(w, "api"))
    monkeypatch.setattr(handoff, "claude_procs", lambda sname, cdir: [])                   # gone now
    ok, _ = resume(w)
    assert ok is True and "api" in started(w) and marker() is None
    assert (w.c2 / "projects/-api/sid-api.jsonl").exists()           # copied once nothing writes it any more
    assert trusted(w.c2) == {str(w.home / "api"), str(w.home / "web")}
    assert migrate_ledger.read("s1")["api"]["state"] == "moved"


def test_m3_of_two_held_back_agents_the_resume_starts_the_one_whose_process_is_gone(w, monkeypatch):
    never_seen_gone(w, monkeypatch)
    ps_shows(w, monkeypatch, w.pane("api"), w.pane("web"))
    run(w)
    assert sorted(marker()["blocked"]) == ["api", "web"] and started(w) == []
    ps_shows(w, monkeypatch, w.pane("web"))                          # api's process is gone, web's is not
    resume(w)
    assert started(w) == ["api"] and sorted(marker()["blocked"]) == ["web"] and sorted(marker()["moved"]) == ["api"]
    assert not (w.c2 / "projects/-web").exists()


def test_m3_a_foreground_that_cannot_be_read_blocks_instead_of_telling_it_to_stay(w, monkeypatch):
    never_seen_gone(w, monkeypatch)
    real = w.fake.call

    def call(sname, *args, **kw):
        if sname == "s1" and args[:2] == ("pane", "process-info") and w.pane("api") in args and kw.get("check") is not False \
                and any(a == ("agent", "prompt", "api", "/exit") for _, a in w.fake.calls):
            raise herdr.HerdrError("herdr pane process-info failed: socket closed")
        return real(sname, *args, **kw)
    monkeypatch.setattr(herdr, "call", call)
    ok, p = run(w)
    assert started(w) == ["web"] and "api" not in p["stayed"]
    assert not any(is_cancel(cfg_of(w), t, "") for t in typed(w, "api"))
    assert migrate_ledger.read("s1")["api"]["state"] == "moved" and "api" in marker()["blocked"]


def test_a_claude_with_no_pane_among_the_ps_lines_of_from_is_logged(w, monkeypatch):
    ps_shows(w, monkeypatch, "")
    ok, _ = run(w)
    assert ok is True and started(w) == ["api", "web"]
    assert any("no pane" in r["reason"] and "4100" in r["reason"] for r in rows(w) if r["action"] == "migrate_warning")


# --- the carry-forward of the reviews ------------------------------------------------------------------------------------

def test_a_project_named_in_no_project_of_the_config_refuses_the_command(w):
    p = w.plan("project", {"nosuch"})
    assert p["refusals"] == ["--project: no such project: nosuch"] and p["move"] == []
    p = w.plan("project", {"web", "nosuch"})                         # a typo among valid names is not ignored
    assert p["refusals"] == ["--project: no such project: nosuch"] and p["move"] == []


def test_a_known_project_with_no_live_agent_is_an_empty_selection_not_an_unknown_name(w):
    """The control of the test above."""
    assert w.plan("project", {"docs"})["refusals"] == ["no agent selected in s1"]
    p = w.plan("project", {"web", "docs"})
    assert p["refusals"] == [] and [a["agent"] for a in p["move"]] == ["web"]


def test_a_process_info_that_fails_does_not_read_as_no_claude_process(w, monkeypatch):
    w.fake.add("s2", agents=[("api", "idle")])
    inner = w.fake.call

    def call(sname, *args, check=True, **kw):
        if args[:2] == ("pane", "process-info") and sname == "s2":
            if check:
                raise herdr.HerdrError("herdr pane process-info failed: exit status 1")
            return ""                                                 # what `herdr.call(check=False)` gives for a failure
        return inner(sname, *args, check=check, **kw)
    monkeypatch.setattr(herdr, "call", call)
    p = w.plan("agents", {"api"})
    assert len(p["refusals"]) == 1 and p["refusals"][0].startswith("s2: Herdr did not answer `herdr pane process-info")
    assert p["move"] == []


def test_a_pane_that_is_gone_is_an_ended_agent_not_a_failure(w, monkeypatch):
    """The control of the test above: `pane_not_found` is the one answer that means no claude process."""
    w.fake.session_survives_exit = False                             # the ended pane shows nothing: its slot is free
    w.fake.add("s2", agents=[("api", "idle")])
    w.fake.end(w.fake.sessions["s2"], w.fake.agent("s2", "api"))
    inner = w.fake.call

    def call(sname, *args, check=True, **kw):
        if args[:2] == ("pane", "process-info") and sname == "s2":
            raise herdr.HerdrError("herdr pane process-info failed: {\"error\":{\"code\":\"pane_not_found\"}}")
        return inner(sname, *args, check=check, **kw)
    monkeypatch.setattr(herdr, "call", call)
    p = w.plan("agents", {"api"})
    assert p["refusals"] == [] and [a["agent"] for a in p["move"]] == ["api"]


@pytest.mark.parametrize("what", ["sessions", "live"])
def test_a_herdr_that_does_not_answer_the_plan_refuses_in_one_line(w, monkeypatch, what):
    def boom(*a, **kw):
        raise herdr.HerdrError(f"herdr {what} failed: socket closed")
    monkeypatch.setattr(herdr if what == "sessions" else handoff, what, boom)
    p = w.plan("agents", {"api"})
    assert len(p["refusals"]) == 1 and "socket closed" in p["refusals"][0] and p["move"] == []


def test_the_plan_of_a_herdr_that_answers_has_no_such_refusal(w):
    """The control of the test above."""
    assert w.plan("agents", {"api"})["refusals"] == []


def test_an_agent_told_to_stay_for_its_ledger_entry_is_not_told_again_by_a_later_ledger_error(w, monkeypatch):
    real = migrate_ledger.add

    def add(sname, agent, to, sid, state="moving", release=None):
        if agent == "api":
            return real(sname, agent, to, "", state, release)       # ValueError: no conversation id
        if agent == "web":
            raise migrate_ledger.LedgerError("out-s1.json: disk full")
        return real(sname, agent, to, sid, state, release)
    monkeypatch.setattr(migrate_ledger, "add", add)
    w.fake.add("s1", agents=[("web-review", "idle")])
    w.e.replies["web-review"] = w.e.replies["api"]
    ok, p = run(w, ("api", "web", "web-review"))
    assert ok is True and exits(w) == [] and migrate_ledger.read("s1") == {}
    assert len([t for t in typed(w, "api") if "called off" in t or is_cancel(cfg_of(w), t, "")]) == 1
    assert is_cancel(cfg_of(w), typed(w, "api")[-1], "no conversation id")
    assert is_cancel(cfg_of(w), typed(w, "web")[-1], "out-s1.json: disk full") and len(typed(w, "web")) == 2
    assert is_cancel(cfg_of(w), typed(w, "web-review")[-1], "out-s1.json: disk full")


def test_a_ledger_entry_written_in_a_mark_that_fails_is_a_warning_and_the_agent_still_starts(w, monkeypatch):
    def mark(sname, agent, state):
        raise migrate_ledger.LedgerError("out-s1.json: not writable")
    monkeypatch.setattr(migrate_ledger, "mark", mark)
    ok, _ = run(w)
    assert ok is True and started(w) == ["api", "web"]
    assert [r for r in rows(w) if r["action"] == "migrate_warning" and "ledger not marked moved" in r["reason"]]
    assert {v["state"] for v in migrate_ledger.read("s1").values()} == {"moving"}


def test_an_exit_that_raises_keeps_that_agent_in_place_and_the_other_goes(w, monkeypatch):
    real = migrate.exit_agent

    def exit_agent(cfg, p, a, rule):
        if a["agent"] == "api":
            raise RuntimeError("boom")
        return real(cfg, p, a, rule)
    monkeypatch.setattr(migrate, "exit_agent", exit_agent)
    ok, p = run(w)
    assert ok is True and started(w) == ["web"]
    assert sorted(migrate_ledger.read("s1")) == ["web"] and p["stayed"] == {"api": "/exit refused or claude did not exit"}
    assert any("RuntimeError: boom" in r["reason"] for r in rows(w) if r["action"] == "migrate_warning")
    assert is_cancel(cfg_of(w), typed(w, "api")[-1], "/exit refused")


def test_nothing_in_the_run_takes_the_ledger_lock_around_a_ledger_call(w, monkeypatch):
    """`locked` is not reentrant (add, mark and remove take it themselves): a caller that wraps them would hang."""
    depth = [0]
    real = migrate_ledger.locked

    class Guard:
        def __init__(self, sname):
            self.inner = real(sname)

        def __enter__(self):
            assert depth[0] == 0, "migrate_ledger.locked entered while it is held"
            depth[0] += 1
            return self.inner.__enter__()

        def __exit__(self, *exc):
            depth[0] -= 1
            return self.inner.__exit__(*exc)
    monkeypatch.setattr(migrate_ledger, "locked", Guard)
    w.fake.dialog["web"] = "claude is thinking about it"             # a refused exit: remove runs too
    ok, _ = run(w)
    assert ok is True and started(w) == ["api"] and depth == [0]


def test_a_marker_that_cannot_be_written_keeps_everybody_in_place_and_takes_the_ledger_back(w, monkeypatch):
    def begin(p):
        raise OSError("disk full")
    monkeypatch.setattr(handoff_progress, "begin", begin)
    ok, p = run(w)
    assert ok is True and exits(w) == [] and migrate_ledger.read("s1") == {}
    assert is_cancel(cfg_of(w), typed(w, "api")[-1], "disk full") and is_cancel(cfg_of(w), typed(w, "web")[-1], "disk full")
    assert w.e.alarms[-1][1].startswith("hk migrate s1 -> s2: moved 0 of 2; stayed: api (")


def test_the_resume_of_a_marker_re_runs_the_read_back_of_a_blocked_agent(w):
    one_profile(w, probe=CLEARS, survives=True)
    forgetting(w, only={w.pane("web")})                              # the clear works for web only: api stays blocked
    ids = {}
    hook_prompts(w, lambda sname, agent, text: ids.update({(sname, agent): m.group(1)}) if (
        m := re.search(r"id=([0-9a-f]{6})", text)) else None)
    inner = restart.answer
    w.monkeypatch.setattr(restart, "answer", lambda cdir, sid, rx, since: rx.search(" ".join(
        f"RESUMED id={i}" for (s, _), i in ids.items() if s == "s4")) if sid is None else inner(cdir, sid, rx, since))
    ok = migrate.run(cfg_of(w), plan_of(w, ("api", "web"), dst="s4"))
    assert ok is False and started(w, "s4") == ["web"] and sorted(marker("s4")["blocked"]) == ["api"]
    assert marker("s4").get("pid") is None                            # the run ended: the marker waits for the resume
    resume(w, "s4")
    assert started(w, "s4") == ["web"] and sorted(marker("s4")["blocked"]) == ["api"]      # still shown: not started
    w.fake.by_pane("s1", w.pane("api")).pop("agent_session")         # the person cleared it
    resume(w, "s4")
    assert started(w, "s4") == ["api", "web"] and marker("s4") is None
    assert any(a[:3] == ("agent", "start", "api") and "--resume" in a for s, a in w.fake.calls if s == "s4")
    assert sorted(migrate_ledger.read("s1")) == ["api", "web"]


def test_back_home_takes_out_only_the_entries_of_agents_that_run_again_and_were_moved_to_from(w):
    """The reverse migration s2 -> s1: `a` runs in s1 again (its entry in s1's ledger says it went to s2), `b` runs
    again but its entry says it went elsewhere, `c` did not start."""
    for name, to in (("a", "s2"), ("b", "s4"), ("c", "s2"), ("d", "s2")):
        migrate_ledger.add("s1", name, to, f"sid-{name}", "moved", "0.64.0")
    p = {"from": "s2", "to": "s1", "kind": "migrate", "move": [{"agent": n} for n in "abcd"]}
    handoff_progress.begin(p)
    for name, state in (("a", "resumed"), ("b", "started"), ("c", "failed"), ("d", "started")):
        handoff_progress.mark(p, name, state)
    handoff.back_home(p)
    assert sorted(migrate_ledger.read("s1")) == ["b", "c"]
    assert any(r["action"] == "migrate_ledger" for r in rows(w))


def came_home(p, names, state="resumed"):
    handoff_progress.begin(p)
    for n in names:
        handoff_progress.mark(p, n, state)


def test_the_end_of_a_plain_handoff_back_to_the_session_a_migration_left_clears_the_entries(w):
    """`hk handoff s2 s1` after `hk migrate s1 s2`: the agents run in s1 again, so s1's ledger no longer says they moved
    (else `hk start` and the inbox hint would point at s2 for good). A plan without `kind` ends in `handoff.end`."""
    for n in ("api", "web"):
        migrate_ledger.add("s1", n, "s2", f"sid-{n}", "moved", "0.64.0")
    migrate_ledger.put_back("s1", {"api": "sid-old"})
    p = {"from": "s2", "to": "s1", "move": [{"agent": "api"}]}               # only api comes back
    came_home(p, ["api"])
    handoff.end(p, True)
    assert sorted(migrate_ledger.read("s1")) == ["web"] and migrate_ledger.read_back("s1") == {}


def test_a_to_b_to_c_to_a_clears_the_entries_of_every_session_on_the_way(w):
    migrate_ledger.add("s1", "api", "s2", "sid-api", "moved", "0.64.0")
    migrate_ledger.add("s2", "api", "s4", "sid-api", "moved", "0.64.0")
    migrate_ledger.add("s2", "web", "s4", "sid-web", "moved", "0.64.0")      # not api: stays
    p = {"from": "s4", "to": "s1", "kind": "migrate", "move": [{"agent": "api"}]}
    came_home(p, ["api"])
    handoff.back_home(p)
    assert migrate_ledger.read("s1") == {} and sorted(migrate_ledger.read("s2")) == ["web"]


def test_a_chain_that_does_not_end_at_the_session_it_came_from_is_left(w):
    """The controls: s1's entry goes to s2 and s2 has none (the agent may run in s2), and one that went elsewhere."""
    migrate_ledger.add("s1", "api", "s2", "sid-api", "moved", "0.64.0")
    migrate_ledger.add("s1", "web", "s5", "sid-web", "moved", "0.64.0")
    p = {"from": "s4", "to": "s1", "kind": "migrate", "move": [{"agent": "api"}, {"agent": "web"}]}
    came_home(p, ["api", "web"])
    handoff.back_home(p)
    assert sorted(migrate_ledger.read("s1")) == ["api", "web"]


def test_back_home_forgets_the_resume_hint_of_an_agent_that_runs_in_its_old_session_again(w):
    """The reverse migration: the agent runs in s1 again, so a note left there by an earlier `--undo` is void."""
    migrate_ledger.add("s1", "a", "s2", "sid-a", "moved", "0.64.0")
    migrate_ledger.add("s1", "b", "s2", "sid-b", "moved", "0.64.0")
    migrate_ledger.put_back("s1", {"a": "sid-old", "b": "sid-b-old", "z": "sid-z"})
    p = {"from": "s2", "to": "s1", "kind": "migrate", "move": [{"agent": n} for n in "ab"]}
    handoff_progress.begin(p)
    handoff_progress.mark(p, "a", "resumed")
    handoff_progress.mark(p, "b", "failed")                           # b did not start: its entry and its note stay
    handoff.back_home(p)
    assert sorted(migrate_ledger.read("s1")) == ["b"]
    assert migrate_ledger.read_back("s1") == {"b": "sid-b-old", "z": "sid-z"}


def test_the_way_back_of_a_migration_that_died_before_the_copy_names_the_undo(w):
    p = plan_of(w)
    handoff_progress.begin(p)                                        # no `moved`: nothing was copied
    text = handoff.way_back(p)
    assert "hk migrate --undo s1 --agents api,web" in text and "hk open" not in text and "resume" not in text
    assert "each starts with its own conversation when it is still in s1's profile, else a new one" in text
    assert "state files" not in text       # what `--undo` does


def test_the_way_back_of_a_handoff_before_the_copy_is_unchanged(w):
    """The control of the test above."""
    p = plan_of(w)
    del p["kind"]
    handoff_progress.begin(p)
    w.fake.sessions["s2"]["agents"].clear()
    assert handoff.way_back(p) == "`hk open s1` restores its layout and conversations"


def test_a_ledger_that_cannot_be_written_when_an_agent_stays_says_the_entry_still_says_moved(w, monkeypatch):
    w.fake.dialog["api"] = "claude is thinking about it"
    real = migrate_ledger.remove

    def remove(sname, agents=None):
        raise migrate_ledger.LedgerError("out-s1.json: not writable")
    monkeypatch.setattr(migrate_ledger, "remove", remove)
    ok, p = run(w)
    assert ok is True and started(w) == ["web"] and p["stayed"] == {"api": "/exit refused or claude did not exit"}
    assert is_cancel(cfg_of(w), typed(w, "api")[-1], "/exit refused")
    warn = [r["reason"] for r in rows(w) if r["action"] == "migrate_warning" and "ledger entry not removed" in r["reason"]]
    assert len(warn) == 1 and "it still says api moved to s2" in warn[0] and "hk migrate --undo s1 --agents api" in warn[0]
    monkeypatch.setattr(migrate_ledger, "remove", real)


def agent_row(w, name="api"):
    return next(a for a in plan_of(w)["move"] if a["agent"] == name)


def test_pane_state_names_what_is_left_of_a_claude_after_its_exit(w, monkeypatch):
    cfg, p = cfg_of(w), plan_of(w)
    a = agent_row(w)
    assert migrate.pane_state(cfg, p, a) == "claude"                 # alive in the foreground
    w.fake.end(w.fake.sessions["s1"], w.fake.agent("s1", "api"))
    assert migrate.pane_state(cfg, p, a) == "gone"
    ps_shows(w, monkeypatch, a["pane"])
    assert migrate.pane_state(cfg, p, a) == "ending"
    ps_shows(w, monkeypatch, "w9:p9")                                 # the control: a process of another pane
    assert migrate.pane_state(cfg, p, a) == "gone"
    ps_shows(w, monkeypatch, a["pane"])
    w.fake.sessions["s1"]["running"] = False                         # <from> is down: nothing is asked of it, ps decides
    w.fake.agent("s1", "api").pop("exited")
    assert migrate.pane_state(cfg, p, a) == "ending"
    ps_shows(w, monkeypatch)
    assert migrate.pane_state(cfg, p, a) == "gone"


def test_recheck_names_a_claude_that_runs_again_and_a_process_still_ending(w, monkeypatch):
    cfg, p = cfg_of(w), plan_of(w)
    a = agent_row(w)
    assert migrate.recheck(cfg, p, a).startswith(f"api: claude runs in s1's pane {a['pane']}")
    w.fake.end(w.fake.sessions["s1"], w.fake.agent("s1", "api"))
    assert migrate.recheck(cfg, p, a) == ""
    ps_shows(w, monkeypatch, a["pane"])
    assert "still ending" in migrate.recheck(cfg, p, a)


def test_release_blocked_copies_what_was_not_copied_and_leaves_what_was(w):
    cfg, p = cfg_of(w), plan_of(w)
    a = agent_row(w)
    trust_both(w)
    moved = {"api": ["earlier"]}
    migrate.release_blocked(cfg, p, {}, moved, a)
    assert moved == {"api": ["earlier"]} and not (w.c2 / "projects/-api").exists()      # already copied: not again
    moved, wound = {}, {}
    migrate.release_blocked(cfg, p, wound, moved, a)
    assert moved == {"api": ["projects/-api/sid-api.jsonl"]} and (w.c2 / "projects/-api/sid-api.jsonl").exists()
    assert wound == {} and trusted(w.c2) == {str(w.home / "api")}    # two profiles: copied and trusted, not resumed in place


def test_migrated_names_the_held_back_agents_else_those_nothing_was_started_for(w):
    p = plan_of(w)
    handoff_progress.begin(p)
    assert handoff.migrated(p) == "api,web"
    handoff_progress.mark(p, "api", "started")                       # api runs in s2: it is not given back
    assert handoff.migrated(p) == "web"
    handoff_progress.note("s2", blocked={"api": "its process is still ending"})
    assert handoff.migrated(p) == "api"                               # the held-back agents are the ones named
    assert handoff.migrated({**p, "blocked": {}, "move": []}) == "api"


# --- a held-back agent of one profile: the resume clears its record before it reads it back ------------------------------

def answer_in(w, to):
    """What the agents started in `to` answer: RESUMED with the ids their notice carried."""
    ids = {}
    hook_prompts(w, lambda sname, agent, text: ids.update({(sname, agent): m.group(1)}) if (
        m := re.search(r"id=([0-9a-f]{6})", text)) else None)
    inner = restart.answer
    w.monkeypatch.setattr(restart, "answer", lambda cdir, sid, rx, since: rx.search(" ".join(
        f"RESUMED id={i}" for (s, _), i in ids.items() if s == to)) if sid is None else inner(cdir, sid, rx, since))


def test_the_resume_clears_the_record_of_a_one_profile_agent_before_it_reads_it_back(w, monkeypatch):
    """A process still ending kept the agent from being cleared in the run (`move` skips it); once it is gone the resume
    must clear the name and the pane's record itself, or the read-back sees the record forever."""
    one_profile(w, probe=CLEARS, survives=True)
    seq = forgetting(w)
    answer_in(w, "s4")
    never_seen_gone(w, monkeypatch)
    ps_shows(w, monkeypatch, w.pane("api"))
    ok, p = run(w, ("api",), dst="s4")
    pane = w.pane("api")
    assert ok is False and sorted(marker("s4")["blocked"]) == ["api"]
    assert not [a for _, a in seq if a[:2] == ("pane", "forget") or a[:2] == ("agent", "rename")]     # nothing while it ends
    monkeypatch.setattr(handoff, "claude_procs", lambda sname, cdir: [])
    ok, _ = resume(w, "s4")
    calls = [(s, a) for s, a in seq]
    assert ("s1", ("agent", "rename", pane, "--clear")) in calls and ("s1", ("pane", "forget", pane)) in calls
    assert ok is True and started(w, "s4") == ["api"] and marker("s4") is None
    assert calls.index(("s1", ("pane", "forget", pane))) < next(
        i for i, (s, a) in enumerate(calls) if s == "s4" and a[:3] == ("agent", "start", "api"))      # before the start


def test_a_pane_that_cannot_be_read_back_says_so_and_not_that_it_still_shows_the_conversation(w, monkeypatch):
    one_profile(w, probe=CLEARS, survives=True)
    forgetting(w, only=set())                                         # the clear does not take: the pane still shows it
    cfg, p = cfg_of(w), plan_of(w, ("api",), dst="s4")
    a = p["move"][0]
    w.fake.end(w.fake.sessions["s1"], w.fake.agent("s1", "api"))
    shown = migrate.recheck(cfg, p, a)                                # the control: the record is read and still there
    assert "still shows its conversation (agent_session) after its claude ended" in shown
    assert "cleared" not in shown                                     # nothing was cleared: the text says only what is true
    real = herdr.call

    def call(sname, *args, **kw):
        if args[:2] == ("pane", "list"):
            raise herdr.HerdrError("herdr pane list failed: socket closed")
        return real(sname, *args, **kw)
    monkeypatch.setattr(herdr, "call", call)
    text = migrate.recheck(cfg, p, a)
    assert "cannot be read" in text and "still shows" not in text and text.startswith("api: s1's pane")


def test_every_held_back_agent_raises_one_alarm_with_the_way_back_in_it(w, monkeypatch):
    never_seen_gone(w, monkeypatch)
    ps_shows(w, monkeypatch, w.pane("api"), w.pane("web"))
    ok, p = run(w)
    assert ok is False and started(w) == []
    assert len(w.e.alarms) == 1
    text = w.e.alarms[0][1]
    assert text.startswith("hk migrate s1 -> s2: moved 0 of 2; api: ") and "web: " in text
    assert "`hk open s2` if it is not running, then `hk handoff resume s2`" in text
    assert "`hk migrate --undo s1 --agents api,web` gives the agents back" in text


def test_the_agents_that_stayed_are_in_the_summary_of_an_all_held_back_remainder(w, monkeypatch):
    w.fake.dialog["api"] = "claude is thinking about it"             # api's claude stays (and is told); web's is still ending
    never_seen_gone(w, monkeypatch)
    ps_shows(w, monkeypatch, w.pane("web"))
    ok, p = run(w)
    assert ok is False and started(w) == [] and sorted(marker()["blocked"]) == ["web"]
    assert len(w.e.alarms) == 1
    assert w.e.alarms[0][1].startswith("hk migrate s1 -> s2: moved 0 of 2; stayed: api (/exit refused or claude did not "
                                       "exit); web: ")


def test_a_resume_carries_the_mail_of_the_agents_it_started_and_not_of_the_ones_still_held(w, monkeypatch):
    never_seen_gone(w, monkeypatch)
    ps_shows(w, monkeypatch, w.pane("api"), w.pane("web"))
    for agent in ("api", "web"):
        inbox.send(f"s1/{agent}", f"for {agent}", sender="herdr-kit", system=True)
    run(w)
    assert len(inbox.pending("s1", "api")) == len(inbox.pending("s1", "web")) == 1
    ps_shows(w, monkeypatch, w.pane("api"))                           # web's process is gone, api's is not
    resume(w)
    assert started(w) == ["web"]
    assert [m["body"] for _, m in inbox.pending("s2", "web")] == ["for web"] and inbox.pending("s1", "web") == []
    assert len(inbox.pending("s1", "api")) == 1 and inbox.pending("s2", "api") == []        # api is not there yet
    ps_shows(w, monkeypatch)                                          # now it is: its mail follows it
    resume(w)
    assert [m["body"] for _, m in inbox.pending("s2", "api")] == ["for api"] and inbox.pending("s1", "api") == []


def test_the_run_names_a_pane_that_cannot_be_read_as_unreadable_not_as_uncleared(w, monkeypatch):
    one_profile(w, probe=CLEARS, survives=True)
    forgetting(w)
    inner = herdr.call

    def call(sname, *args, **kw):
        if sname == "s1" and args[:2] == ("pane", "list") and any(a == ("agent", "prompt", "api", "/exit")
                                                                    for _, a in w.fake.calls):
            raise herdr.HerdrError("herdr pane list failed: socket closed")
        return inner(sname, *args, **kw)
    monkeypatch.setattr(herdr, "call", call)
    ok, p = run(w, ("api",), dst="s4")
    assert ok is False
    assert "cannot be read" in marker("s4")["blocked"]["api"] and "still shows" not in marker("s4")["blocked"]["api"]


@pytest.mark.parametrize("kind, carried", [("migrate", {"api": 1, "web": 0, "ops": 0}), (None, {"api": 1, "web": 1, "ops": 1})])
def test_end_carries_the_mail_of_a_migrations_started_agents_only_and_a_handoffs_every_agent(w, kind, carried):
    """The control is the plain handoff, which has always carried every agent's mail."""
    p = plan_of(w, ("api", "web"))
    p["move"].append({**p["move"][0], "agent": "ops", "pane": w.pane("ops")})
    if kind is None:
        del p["kind"]
    handoff_progress.begin(p)
    handoff_progress.mark(p, "api", "started")                       # web and ops: planned
    for agent in carried:
        inbox.send(f"s1/{agent}", f"for {agent}", sender="herdr-kit", system=True)
    handoff.end(p, False)
    assert {agent: len(inbox.pending("s2", agent)) for agent in carried} == carried
