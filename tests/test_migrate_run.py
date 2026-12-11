# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`migrate.run`, the detached part of `hk migrate`: the notice, who goes, what calls everything off, the holds, the
moved-out ledger written before each `/exit`, and the per-agent `/exit`.

The world is `tests/test_migrate_plan.py`'s: the in-memory Herdr, `s1` (profile `pa`) running api, web and ops, `s2`
(profile `pb`, same pool) running and empty, `s4` (profile `pa`, stopped). What each agent answers to the notice is
`world().replies`; the clock is the fake's (no test sleeps); `compact.alarm` is the world's recorder and the `ps`
check of `other_runs` is replaced in every test."""
import json
import subprocess
import time
from types import SimpleNamespace

import pytest
from test_inputbox import DRAFT
from test_migrate_plan import CONFIG, W, workspace

from herdr_kit import compact, config, handoff, handoff_progress, herdr, migrate, migrate_ledger, restart

NOTICE_MARK = "herdr-kit migrate:"
REAL_OTHER_RUNS = migrate.other_runs


@pytest.fixture(autouse=True)
def no_other_runner(monkeypatch):
    """The `ps` look for another runner is never real; `runners` is what it would find."""
    runners = []
    monkeypatch.setattr(migrate, "other_runs", lambda pid: list(runners))
    return runners


@pytest.fixture(autouse=True)
def at_the_seam(monkeypatch):
    """These tests are about the run up to the point where the agents would be started in <to>: the start itself (the
    handoff's `start_in`) is replaced, so the marker and the ledger are as the run leaves them there. The whole run is
    in `tests/test_migrate_finish.py`."""
    monkeypatch.setattr(handoff, "start_in", lambda cfg, p, dst, wound, moved, report: True)


@pytest.fixture
def w(home, write_config, monkeypatch):
    return W(home, write_config, monkeypatch)


def cfg_of(w):
    return config.load(check_paths=False)


def plan_of(w, names=("api", "web"), here=(None, None), src="s1", dst="s2"):
    p = w.plan("agents", set(names), src=src, dst=dst, here=here)
    assert p["refusals"] == [] and sorted(a["agent"] for a in p["move"]) == sorted(names)
    p["wait_minutes"] = 1
    return p


def run(w, names=("api", "web"), **kw):
    p = plan_of(w, names, **kw)
    return migrate.run(cfg_of(w), p), p


def typed(w, agent=None):
    return [t for _, a, t in w.fake.typed("s1") if agent in (None, a)]


def exits(w):
    """The agents that were sent `/exit`, by name (they exit in parallel: no order)."""
    return sorted(a for _, a, t in w.fake.typed("s1") if t == "/exit")


def cancel_text(cfg, why):
    return cfg.handoff["cancel_template"].format(from_session="s1", to_session="s2", why=why)


def is_cancel(cfg, text, why):
    """`text` is the cancel prompt and its reason contains `why`."""
    pre, post = cancel_text(cfg, "\0").split("\0")
    return text.startswith(pre) and text.endswith(post) and why in text


def hook_prompts(w, fn):
    """`fn(session, agent, text)` runs at every prompt, after the world's own recorder."""
    inner = w.fake.on_prompt

    def both(sname, agent, text):
        inner(sname, agent, text)
        fn(sname, agent, text)
    w.fake.on_prompt = both


def at_answer(w, fn):
    """`fn(agent)` runs when the answer of an agent to the notice is looked up (the first look: during the wait)."""
    inner = restart.answer
    seen = set()

    def answer(cdir, sid, rx, since):
        agent = (sid or "").removeprefix("sid-")
        if agent and agent not in seen:
            seen.add(agent)
            fn(agent)
        return inner(cdir, sid, rx, since)
    w.monkeypatch.setattr(restart, "answer", answer)


def rows(w):
    return [json.loads(x) for x in compact.log_path().read_text().splitlines()]


class Reached(Exception):
    pass


# --- dispatch ----------------------------------------------------------------------------------------------------

def test_the_run_dispatches_on_kind_and_a_plan_without_kind_is_a_handoff(w, monkeypatch):
    cfg, p = cfg_of(w), plan_of(w)
    monkeypatch.setattr(migrate, "run", lambda c, plan: "migrate.run")
    monkeypatch.setattr(handoff, "wind_down", lambda c, plan: (_ for _ in ()).throw(Reached()))
    assert handoff.run(cfg, dict(p)) == "migrate.run"
    plain = {k: v for k, v in p.items() if k != "kind"}        # every other key of a migrate plan stays: kind decides
    with pytest.raises(Reached):
        handoff.run(cfg, plain)


@pytest.mark.parametrize("kind, who", [("migrate", "hk migrate"), (None, "hk handoff")])
def test_a_plan_that_now_crosses_a_wall_is_refused_in_the_words_of_its_command(w, capsys, kind, who):
    p = plan_of(w)
    p["to"] = "s3"
    if kind is None:
        del p["kind"]
    assert handoff.run(cfg_of(w), p) is False
    assert f"{who}: s1 is in pool poola, s3 is in pool poolb" in capsys.readouterr().out
    assert w.writes() == []


def test_the_wall_is_checked_again_at_the_start_of_the_run(w):
    p = plan_of(w)
    p["to"] = "s3"                                 # the config changed since the plan: s3 is in another pool
    assert migrate.run(cfg_of(w), p) is False
    assert w.writes() == [] and w.e.alarms == []


# --- the notice, and nobody is interrupted -----------------------------------------------------------------------

def test_no_esc_is_ever_sent_to_a_working_agent(w, monkeypatch):
    monkeypatch.setattr(handoff, "INTERRUPT_SETTLE", 10_000)
    w.e.replies["api"] = ""                                         # never answers
    w.fake.agent("s1", "api")["agent_status"] = "working"
    start = time.time()
    ok, _ = run(w)
    assert ok is True
    assert not [c for c in w.fake.calls if c[1][:2] == ("agent", "send-keys")] and w.fake.keys == []
    assert time.time() - start < 600                                # INTERRUPT_SETTLE was not slept
    assert exits(w) == ["web"]                                      # api stays: no READY
    assert any(NOTICE_MARK in t for t in typed(w, "api")) and typed(w, "api")[-1] == cancel_text(
        cfg_of(w), "no READY in 1 min")


def test_hk_handoff_does_send_esc_to_the_same_working_agent(w):
    """The positive control of the test above: the handoff's own wind-down interrupts what is still working."""
    w.e.replies["api"] = ""
    w.fake.agent("s1", "api")["agent_status"] = "working"
    p = plan_of(w)
    del p["kind"]
    handoff.wind_down(cfg_of(w), p)
    assert w.fake.keys == [("s1", "api", "esc")]


@pytest.mark.parametrize("conversation, other_profile, text", [
    ("fresh", True, "A new conversation starts there"),
    ("resume", True, "This same conversation continues there"),
    ("fresh", False, "This same conversation continues there"),     # one profile always resumes in place
])
def test_the_notice_is_the_migrate_text_for_the_conversation_mode(home, write_config, monkeypatch, conversation,
                                                                    other_profile, text):
    w = W(home, write_config, monkeypatch, CONFIG + f'\n[handoff]\nconversation = "{conversation}"\n')
    w.fake.sessions["s4"]["running"] = True
    monkeypatch.setattr(migrate, "PROBE", {"survives_exit": False, "clear": None, "trigger": ""})
    dst = "s2" if other_profile else "s4"
    p = plan_of(w, ("api",), dst=dst)
    migrate.run(cfg_of(w), p)
    notice = typed(w, "api")[0]
    assert notice.startswith(NOTICE_MARK) and text in notice
    assert "cannot be deferred" not in notice and "s1 keeps running" in notice
    assert f"to session {dst}" in notice


@pytest.mark.parametrize("same, expected", [(False, 1), (True, 0)])
def test_precompact_runs_only_for_a_different_profile(home, write_config, monkeypatch, same, expected):
    w = W(home, write_config, monkeypatch, CONFIG + '\n[handoff]\nconversation = "resume"\n')
    w.fake.sessions["s4"]["running"] = True
    monkeypatch.setattr(migrate, "PROBE", {"survives_exit": False, "clear": None, "trigger": ""})
    calls = []
    monkeypatch.setattr(handoff, "precompact", lambda cfg, p: calls.append(p["to"]))
    migrate.run(cfg_of(w), plan_of(w, ("api",), dst="s4" if same else "s2"))
    assert len(calls) == expected


# --- who goes ----------------------------------------------------------------------------------------------------

def three(w):
    """api answers READY, web DEFERs, web-review is silent."""
    w.fake.add("s1", agents=[("web-review", "idle")])
    w.e.replies["web"] = "DEFER-HANDOFF id={id}"
    w.e.replies["web-review"] = ""
    return ("api", "web", "web-review")


def test_defer_and_a_missing_ready_stay_and_get_the_cancel_text(w):
    names = three(w)
    held, marker = {}, {}

    def at_exit(sname, agent, text):
        if text == "/exit":
            held.setdefault(agent, sorted(compact.holds()))
            m = handoff_progress.load("s2")
            marker.update(move=[a["agent"] for a in m["move"]], progress=sorted(m["progress"]))
    hook_prompts(w, at_exit)
    ok, p = run(w, names)
    cfg = cfg_of(w)
    assert ok is True
    assert exits(w) == ["api"]
    assert len(typed(w, "web")) == 2 and typed(w, "web")[1] == cancel_text(cfg, "DEFER")
    assert len(typed(w, "web-review")) == 2 and typed(w, "web-review")[1] == cancel_text(cfg, "no READY in 1 min")
    assert typed(w, "api")[1] == "/exit" and len(typed(w, "api")) == 2        # nothing else after the notice
    assert held["api"] == [f"s1/{w.pane('api')}@hk-handoff"]                 # the stayers' holds went at the verdict
    assert marker == {"move": ["api"], "progress": ["api"]}                  # the marker holds the going agents only
    assert p["stayed"] == {"web": "DEFER", "web-review": "no READY in 1 min"}
    assert list(migrate_ledger.read("s1")) == ["api"]
    assert "DEFER-HANDOFF ignored" not in compact.log_path().read_text()


def test_a_bad_state_file_stays(w):
    bad = w.home / "bad.md"
    bad.write_text("# nothing of the kind\n")
    w.e.replies["api"] = f"READY-FOR-HANDOFF id={{id}} state={bad}"
    ok, _ = run(w)
    assert ok is True and exits(w) == ["web"]
    assert typed(w, "api")[-1] == cancel_text(cfg_of(w), f"state file {bad} has no „Background tasks” section")


def hold_of(w, agent):
    return lambda: restart.set_hold(f"s1/{w.pane(agent)}@other", 30, "deploy")


def new_collision(w):
    return lambda: w.fake.add("s2", agents=[("web", "idle")])


VERDICTS = {
    "a foreign hold": (lambda w: hold_of(w, "api"), "api", "hold s1/w1:p1@other (deploy)"),
    "a new collision": (new_collision, "web", migrate.COLLISION.format(agent="web", src="s1", session="s2",
                                                                       status="idle", sid="sid-web")),
    "still working": (lambda w: lambda: w.fake.agent("s1", "api").update(agent_status="working"), "api",
                      "still working"),
    "background work": (lambda w: lambda: w.e.bg.update({"sid-api": [{"kind": "shell", "id": "b1"}]}), "api",
                        "background work: shell b1"),
    "its conversation changed": (lambda w: lambda: w.fake.agent("s1", "api").update(
        agent_session={"value": "sid-other"}), "api", "its conversation changed since the plan (sid-api -> sid-other)"),
    "gone": (lambda w: lambda: w.fake.sessions["s1"]["agents"].remove(w.fake.agent("s1", "api")), "api",
             "gone from s1"),
}


@pytest.mark.parametrize("case", list(VERDICTS))
def test_what_appears_during_the_wait_keeps_that_agent_in_place_and_the_other_goes(w, case):
    make, who, why = VERDICTS[case]
    do = make(w)
    at_answer(w, lambda agent: do() if agent == who else None)
    ok, _ = run(w)
    other = "web" if who == "api" else "api"
    assert ok is True and exits(w) == [other]
    assert is_cancel(cfg_of(w), typed(w, who)[-1], why) and len(typed(w, who)) == 2
    assert list(migrate_ledger.read("s1")) == [other]


def test_an_agent_that_starts_working_after_the_verdict_and_before_the_exit_stays(w, monkeypatch):
    """The verdicts are read, then the agents are told, the ledger is written and the marker too; at the last look before
    the first `/exit` an agent that got work meanwhile stays (cancel text, no ledger entry) and the other goes."""
    real = migrate.write_ledger

    def late_work(cfg, p, go, stay, keys):
        kept = real(cfg, p, go, stay, keys)
        w.fake.agent("s1", "api")["agent_status"] = "working"          # work arrives after `verdicts` found it idle
        return kept
    monkeypatch.setattr(migrate, "write_ledger", late_work)
    ok, p = run(w)
    assert ok is True and exits(w) == ["web"]
    assert is_cancel(cfg_of(w), typed(w, "api")[-1], "still working") and len(typed(w, "api")) == 2
    assert list(migrate_ledger.read("s1")) == ["web"]
    assert "api" not in [a["agent"] for a in handoff_progress.load("s2")["move"]]
    assert p["stayed"] == {"api": "still working"} and handoff_progress.load("s2")["stayed"] == p["stayed"]   # the report's


def test_an_agent_that_is_gone_at_the_last_look_stays_in_the_report_and_has_no_entry(w, monkeypatch):
    real = migrate.write_ledger

    def gone(cfg, p, go, stay, keys):
        kept = real(cfg, p, go, stay, keys)
        w.fake.sessions["s1"]["agents"].remove(w.fake.agent("s1", "api"))
        return kept
    monkeypatch.setattr(migrate, "write_ledger", gone)
    ok, p = run(w)
    assert ok is True and exits(w) == ["web"] and list(migrate_ledger.read("s1")) == ["web"]
    assert p["stayed"] == {"api": "gone from s1"} and handoff_progress.load("s2")["stayed"] == p["stayed"]


def test_a_herdr_that_does_not_answer_at_the_last_look_keeps_everybody_in_place_with_the_cancel_text(w, monkeypatch):
    """`handoff.live` raising after the ledger was written must leave neither entries nor an unannounced agent."""
    real_live, real_ledger, armed = handoff.live, migrate.write_ledger, []

    def live(cfg, sname, now):
        if armed:
            raise herdr.HerdrError("herdr agent list failed: timeout")
        return real_live(cfg, sname, now)

    def ledger(cfg, p, go, stay, keys):
        kept = real_ledger(cfg, p, go, stay, keys)
        armed.append(1)                                       # what follows is the last look
        return kept
    monkeypatch.setattr(handoff, "live", live)
    monkeypatch.setattr(migrate, "write_ledger", ledger)
    ok, p = run(w)
    assert ok is True and exits(w) == [] and migrate_ledger.read("s1") == {}
    for a in ("api", "web"):
        assert is_cancel(cfg_of(w), typed(w, a)[-1], "Herdr did not answer") and len(typed(w, a)) == 2
    assert "moved 0 of 2; stayed: api (Herdr did not answer" in w.e.alarms[-1][1]
    assert handoff_progress.load("s2") is None            # no marker was begun for nobody


def test_an_agent_whose_slot_in_to_was_taken_after_the_plan_stays_before_any_exit(w, monkeypatch):
    """The slot is read again at the last look: another agent took api's pane in s2 since the plan, so api stays (its entry
    taken out, the cancel text typed, the reason in the report) and web goes."""
    real = migrate.write_ledger

    def squatted(cfg, p, go, stay, keys):
        kept = real(cfg, p, go, stay, keys)
        workspace(w, "s2", "api", agent="squatter")
        return kept
    monkeypatch.setattr(migrate, "write_ledger", squatted)
    ok, p = run(w)
    assert ok is True and exits(w) == ["web"] and list(migrate_ledger.read("s1")) == ["web"]
    assert is_cancel(cfg_of(w), typed(w, "api")[-1], "slot occupied: w1:p1 of api in s2 holds squatter")
    assert p["stayed"] == {"api": "slot occupied: w1:p1 of api in s2 holds squatter"}


def test_a_free_slot_at_the_last_look_is_no_reason_to_stay(w, monkeypatch):
    """The control of the test above: the workspace appears, with nobody in the pane."""
    real = migrate.write_ledger

    def free(cfg, p, go, stay, keys):
        kept = real(cfg, p, go, stay, keys)
        workspace(w, "s2", "api")
        return kept
    monkeypatch.setattr(migrate, "write_ledger", free)
    ok, p = run(w)
    assert ok is True and exits(w) == ["api", "web"] and p["stayed"] == {}


def test_a_to_that_cannot_be_read_at_the_last_look_keeps_everybody_in_place(w, monkeypatch):
    real = migrate.write_ledger

    def ledger(cfg, p, go, stay, keys):
        kept = real(cfg, p, go, stay, keys)

        def unreadable(*a, **k):
            raise migrate.Unreadable("s2: Herdr did not answer `herdr workspace list` with labelled workspaces")
        monkeypatch.setattr(migrate, "slots", unreadable)
        return kept
    monkeypatch.setattr(migrate, "write_ledger", ledger)
    ok, p = run(w)
    assert ok is True and exits(w) == [] and migrate_ledger.read("s1") == {}
    for a in ("api", "web"):
        assert is_cancel(cfg_of(w), typed(w, a)[-1], "Herdr did not answer")


def _free_slots_with(w, monkeypatch, found, p):
    """`free_slots` over the two agents of plan `p` (made before this: the plan reads the slots too) with `slots`
    answering `found` (an answer or an exception to raise); returns (the agents kept, the reasons to stay)."""
    told = []
    if isinstance(found, Exception):
        def slots(*a, **k):
            raise found
    else:
        def slots(*a, **k):
            return found
    monkeypatch.setattr(migrate, "slots", slots)
    monkeypatch.setattr(migrate, "drop_entry", lambda p, a: None)
    monkeypatch.setattr(migrate, "tell_stays", lambda cfg, p, a, why, keys: told.append(a["agent"]))
    stay = {}
    kept = migrate.free_slots(cfg_of(w), p, p["move"], stay, {})
    assert told == sorted(stay, key=told.index)
    return sorted(a["agent"] for a in kept), stay


def test_free_slots_keeps_in_place_only_the_agent_whose_slot_has_a_reason(w, monkeypatch):
    free = {"workspace": "w1", "pane": "w1:p2", "state": "free", "who": None}
    taken = {"workspace": "w1", "pane": "w1:p1", "state": "occupied", "who": "squatter"}
    p = plan_of(w)
    for order in ({"api": taken, "web": free}, {"web": free, "api": taken}):
        kept, stay = _free_slots_with(w, monkeypatch, order, p)
        assert kept == ["web"] and list(stay) == ["api"] and "holds squatter" in stay["api"]


def test_free_slots_does_not_carry_the_reason_of_one_agent_over_to_the_next(w, monkeypatch):
    """No reading for web (nothing to read a reason from) is no reason: api's is not reused for it."""
    taken = {"workspace": "w1", "pane": "w1:p1", "state": "occupied", "who": "squatter"}
    kept, stay = _free_slots_with(w, monkeypatch, {"api": taken, "web": None}, plan_of(w))
    assert kept == ["web"] and list(stay) == ["api"]


def test_free_slots_with_an_unreadable_to_keeps_everybody_with_the_reason_of_the_read(w, monkeypatch):
    kept, stay = _free_slots_with(w, monkeypatch, migrate.Unreadable("s2: Herdr did not answer"), plan_of(w))
    assert kept == [] and sorted(stay) == ["api", "web"]
    assert set(stay.values()) == {"Herdr did not answer at the last look (s2: Herdr did not answer)"}


@pytest.mark.parametrize("what", ["called_off", "verdicts"])
def test_a_herdr_that_does_not_answer_before_the_verdicts_stops_the_run_and_tells_the_agents(w, monkeypatch, what):
    """A HerdrError from the checks that follow the notices must not escape: the agents were told, so they are told it is
    called off, nothing is stopped and the alarm says so."""
    def boom(*a, **k):
        raise herdr.HerdrError("herdr session list failed: timeout")
    monkeypatch.setattr(migrate, what, boom)
    ok, _ = run(w)
    assert ok is False and exits(w) == [] and migrate_ledger.read("s1") == {}
    for a in ("api", "web"):
        assert is_cancel(cfg_of(w), typed(w, a)[-1], "Herdr did not answer") and len(typed(w, a)) == 2
    assert "stopped, nothing moved: Herdr did not answer" in w.e.alarms[-1][1]


def test_an_agent_that_is_still_idle_at_the_last_look_goes_with_the_other(w, monkeypatch):
    """The control of the test above: the same hook changing nothing."""
    real = migrate.write_ledger
    monkeypatch.setattr(migrate, "write_ledger", lambda *a: real(*a))
    ok, _ = run(w)
    assert ok is True and exits(w) == ["api", "web"] and sorted(migrate_ledger.read("s1")) == ["api", "web"]


def test_a_herdr_that_stops_answering_about_the_pool_keeps_everybody_in_place(w):
    inner = w.fake.call
    broken = []

    def call(sname, *args, **kw):
        if broken and sname == "s2" and args[:2] == ("agent", "list"):
            raise herdr.HerdrError("herdr agent list failed: gone")
        return inner(sname, *args, **kw)
    w.monkeypatch.setattr(herdr, "call", call)
    at_answer(w, lambda agent: broken.append(1))
    ok, _ = run(w)
    assert ok is True and exits(w) == [] and migrate_ledger.read("s1") == {}
    for a in ("api", "web"):
        assert is_cancel(cfg_of(w), typed(w, a)[-1], "s2: Herdr did not answer `herdr agent list` (")


def test_the_callers_own_working_agent_may_go_with_a_late_ready(w):
    pane = w.pane("api")
    p = plan_of(w, here=("s1", pane))
    assert [a["caller"] for a in p["move"]] == [True, False]
    w.fake.agent("s1", "api")["agent_status"] = "working"
    restart.set_hold(f"s1/{pane}", 30, "mine")                       # its own hold, set after the plan
    assert migrate.run(cfg_of(w), p) is True
    assert exits(w) == ["api", "web"]


def test_another_agents_working_status_and_hold_are_not_ignored_like_the_callers(w):
    """The control of the test above: the same status and hold on an agent that is not the caller keep it in place."""
    p = plan_of(w)
    w.fake.agent("s1", "api")["agent_status"] = "working"
    restart.set_hold(f"s1/{w.pane('web')}", 30, "mine")
    assert migrate.run(cfg_of(w), p) is True
    assert exits(w) == []
    assert "still working" in typed(w, "api")[-1] and "hold s1/w2:p1 (mine)" in typed(w, "web")[-1]


# --- holds -------------------------------------------------------------------------------------------------------

def test_holds_are_set_on_every_selected_agent_for_the_run(w):
    seen = {}
    hook_prompts(w, lambda s, a, t: seen.update(compact.holds()) if NOTICE_MARK in t else None)
    run(w)
    assert sorted(seen) == [f"s1/{w.pane('api')}@hk-handoff", f"s1/{w.pane('web')}@hk-handoff"]
    for v in seen.values():
        assert v["until"] - v["at"] == (1 + handoff.COMPACT_MINUTES + handoff.SWITCH_MINUTES) * 60
    assert f"s1/{w.pane('ops')}@hk-handoff" not in seen               # an agent not selected never gets one
    assert compact.holds() == {}


def test_holds_are_released_in_finally_even_when_the_run_raises(w, monkeypatch):
    seen = {}

    def boom(cfg, p):
        seen.update(compact.holds())
        raise Reached()
    monkeypatch.setattr(handoff, "wind_down", boom)
    with pytest.raises(Reached):
        run(w)
    assert len(seen) == 2 and compact.holds() == {}


# --- everything called off ---------------------------------------------------------------------------------------

def abort_now(w):
    handoff.abort()


def target_down(w):
    w.fake.sessions["s2"]["running"] = False


def marker_on_target(w):
    handoff_progress.write(handoff_progress.active_path("s2"), {"from": "s4", "to": "s2", "pid": 1, "move": [],
                                                                "progress": {}})


def parked_on_from(w):
    path = handoff.pending_path("s1")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}")


def at_limit(w):
    w.monkeypatch.setattr(handoff, "usage_snapshot", lambda session: {"seven_day_pct": 96, "at": time.time()})


CALLED_OFF = {
    "abort": (abort_now, "called off (hk handoff abort)"),
    "target down": (target_down, "s2 no longer runs"),
    "marker on target": (marker_on_target, "handoff s4 → s2 in progress, 0/0 started: wait for it, or "
                                           "`hk handoff resume` or `abandon s2`"),
    "parked plan on from": (parked_on_from, "s1 has a parked handoff"),
    "limit": (at_limit, "s2 is at 96% of its weekly limit (>= 95%): no headroom there"),
}


@pytest.mark.parametrize("case", list(CALLED_OFF))
def test_called_off_for_all_nothing_stopped_and_every_notice_gets_the_cancel_text(w, case):
    happen, why = CALLED_OFF[case]
    at_answer(w, lambda agent: happen(w) if agent == "api" else None)       # during the wait
    ok, p = run(w)
    cfg = cfg_of(w)
    assert ok is False
    assert exits(w) == [] and migrate_ledger.read("s1") == {} and w.fake.stops() == []
    marker = handoff_progress.load("s2")
    assert marker is None if case != "marker on target" else marker["from"] == "s4"       # the run began none
    for a in ("api", "web"):
        assert len(typed(w, a)) == 2 and is_cancel(cfg, typed(w, a)[1], why), typed(w, a)
    assert w.e.alarms[-1][0] == "s1" and w.e.alarms[-1][1].startswith("hk migrate s1 -> s2: stopped, nothing moved: ")
    assert why in w.e.alarms[-1][1] and compact.holds() == {}


def test_an_abort_before_the_notice_sends_nothing(w):
    handoff.abort()
    ok, _ = run(w)
    assert ok is False and typed(w) == [] and w.fake.keys == []
    assert w.e.alarms[-1][1] == "hk migrate s1 -> s2: stopped, nothing moved: called off (hk handoff abort)"


def test_an_abort_before_the_run_starts_even_the_compact(w, monkeypatch):
    calls = []
    monkeypatch.setattr(handoff, "precompact", lambda cfg, p: calls.append(1))
    handoff.abort()
    assert run(w)[0] is False and calls == []


def test_an_abort_during_the_compact_sends_no_notice(w, monkeypatch):
    monkeypatch.setattr(handoff, "precompact", lambda cfg, p: handoff.abort())
    ok, _ = run(w)
    assert ok is False and typed(w) == [] and exits(w) == []


def test_an_abort_during_the_wait_gives_every_agent_the_one_cancel_text_of_the_abort(w):
    three(w)
    at_answer(w, lambda agent: handoff.abort() if agent == "api" else None)
    ok, _ = run(w, ("api", "web", "web-review"))
    assert ok is False and exits(w) == [] and migrate_ledger.read("s1") == {}
    for a in ("api", "web", "web-review"):         # the deferring and the silent one too: one text, the abort's
        assert len(typed(w, a)) == 2 and is_cancel(cfg_of(w), typed(w, a)[1], "called off (hk handoff abort)")


def test_an_abort_right_before_the_first_exit_cancels_those_that_were_to_go(w, monkeypatch):
    real = migrate.verdicts

    def verdicts(cfg, p, wound, now):
        out = real(cfg, p, wound, now)
        handoff.abort()
        return out
    monkeypatch.setattr(migrate, "verdicts", verdicts)
    ok, _ = run(w)
    assert ok is False and exits(w) == [] and migrate_ledger.read("s1") == {}
    assert all(is_cancel(cfg_of(w), typed(w, a)[-1], "called off (hk handoff abort)") for a in ("api", "web"))
    assert handoff_progress.load("s2") is None


def test_the_alarm_of_a_handoff_keeps_its_own_words(w):
    """The control of the alarm texts above: a plan without `kind` is worded as the handoff always was."""
    p = plan_of(w)
    del p["kind"]
    handoff.stopped(cfg_of(w), p, "x", ())
    assert w.e.alarms[-1] == ("s1", "hk handoff s1 -> s2: stopped, nothing moved: x")


def test_another_runner_makes_the_run_stand_down(w, no_other_runner):
    no_other_runner.append("123 python -m herdr_kit handoff --run /x.json")
    ok, _ = run(w)
    assert ok is False and w.writes() == [] and typed(w) == [] and compact.holds() == {}
    assert w.e.alarms[-1] == ("s1", "hk migrate s1 -> s2: stopped, nothing moved: another handoff or migration is "
                                    "running")
    no_other_runner.clear()
    assert run(w)[0] is True and exits(w) == ["api", "web"]


def test_other_runs_lists_the_other_runners_lines_and_never_this_one(monkeypatch):
    out = ("  PID COMMAND\n  101 /bin/zsh\n  202 python -P -m herdr_kit handoff --run /a.json\n"
           "  303 python -P -m herdr_kit handoff --run /b.json\n 3030 python -P -m herdr_kit handoff --run /c.json\n")
    fake = SimpleNamespace(run=lambda *a, **k: SimpleNamespace(stdout=out), SubprocessError=subprocess.SubprocessError)
    monkeypatch.setattr(migrate, "subprocess", fake)
    real = REAL_OTHER_RUNS
    assert real(303) == ["202 python -P -m herdr_kit handoff --run /a.json",
                         "3030 python -P -m herdr_kit handoff --run /c.json"]
    assert real(1) == ["202 python -P -m herdr_kit handoff --run /a.json",
                       "303 python -P -m herdr_kit handoff --run /b.json",
                       "3030 python -P -m herdr_kit handoff --run /c.json"]


def test_other_runs_without_ps_finds_none(monkeypatch):
    def broken(*a, **k):
        raise FileNotFoundError("ps")
    monkeypatch.setattr(migrate, "subprocess", SimpleNamespace(run=broken, SubprocessError=subprocess.SubprocessError))
    assert REAL_OTHER_RUNS(1) == []


# --- the ledger and the exit -------------------------------------------------------------------------------------

def test_the_ledger_entry_exists_before_the_exit_prompt_is_sent(w):
    seen = {}

    def at_exit(sname, agent, text):
        if text == "/exit":
            seen[agent] = (dict(migrate_ledger.read("s1").get(agent) or {}), handoff_progress.load("s2") is not None)
    hook_prompts(w, at_exit)
    ok, p = run(w)
    assert ok is True
    for agent in ("api", "web"):
        entry, marker = seen[agent]
        assert marker is True
        assert (entry["state"], entry["to"], entry["sid"], entry["release"]) == (
            "moving", "s2", f"sid-{agent}", migrate_ledger.release())
    after = migrate_ledger.read("s1")
    assert {k: v["state"] for k, v in after.items()} == {"api": "moved", "web": "moved"}
    assert w.fake.exited("s1", "api") and w.fake.exited("s1", "web")
    marker = handoff_progress.load("s2")
    assert sorted(a["agent"] for a in marker["move"]) == ["api", "web"] and marker["kind"] == "migrate"
    assert w.fake.stops() == [] and w.fake.started("s2") == []         # nothing stopped, nothing started yet


def test_an_agent_whose_entry_cannot_be_recorded_stays_before_its_exit(w, monkeypatch):
    real = migrate_ledger.add

    def add(sname, agent, *a, **k):
        if agent == "api":
            raise ValueError("no sid")
        return real(sname, agent, *a, **k)
    monkeypatch.setattr(migrate_ledger, "add", add)
    ok, _ = run(w)
    assert ok is True and exits(w) == ["web"] and list(migrate_ledger.read("s1")) == ["web"]
    assert typed(w, "api")[-1] == cancel_text(cfg_of(w), "no conversation id to record: nothing can be moved")


def test_a_ledger_that_fails_after_one_entry_takes_that_entry_out_again(w, monkeypatch):
    real = migrate_ledger.add

    def add(sname, agent, *a, **k):
        if agent == "web":
            raise migrate_ledger.LedgerError("disk")
        return real(sname, agent, *a, **k)
    monkeypatch.setattr(migrate_ledger, "add", add)
    ok, _ = run(w)
    assert ok is True and exits(w) == [] and migrate_ledger.read("s1") == {}
    assert handoff_progress.load("s2") is None
    for a in ("api", "web"):
        assert is_cancel(cfg_of(w), typed(w, a)[-1], "the moved-out ledger cannot be written: disk")


def test_a_damaged_ledger_keeps_everybody_where_they_are(w):
    path = migrate_ledger.path("s1")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{not json")
    ok, _ = run(w)
    assert ok is True and exits(w) == [] and path.read_text() == "{not json"
    assert handoff_progress.load("s2") is None
    for a in ("api", "web"):
        assert "the moved-out ledger cannot be written" in typed(w, a)[-1]
    assert w.e.alarms[-1][1].startswith("hk migrate s1 -> s2: moved 0 of 2; stayed: api (the moved-out ledger")


def test_a_ledger_entry_taken_out_meanwhile_does_not_break_the_run(w):
    hook_prompts(w, lambda s, a, t: migrate_ledger.remove("s1", ["api"]) if (a, t) == ("api", "/exit") else None)
    ok, _ = run(w)
    assert ok is True and w.fake.exited("s1", "api") and w.fake.exited("s1", "web")
    assert {k: v["state"] for k, v in migrate_ledger.read("s1").items()} == {"web": "moved"}


CHOICES = "\n 1. Exit and stop tasks\n 2. Move to background\n 3. Stay\n"
CRONS = ("Background work is running\nThe following will stop when you exit:\n  scheduled task a1\n"
         "  scheduled task b2" + CHOICES)
SUBAGENT = "Background work is running\nThe following will stop when you exit:\n  local agent: review" + CHOICES
DIALOGS = {
    "session crons alone": (CRONS, True, [("s1", "api", "enter")]),
    "a subagent": (SUBAGENT, False, [("s1", "api", "esc")]),
    "no exit and no dialog": ("claude is thinking about it", False, []),
}


@pytest.mark.parametrize("case", list(DIALOGS))
def test_one_refused_exit_stays_and_the_other_goes(w, case):
    screen, goes, keys = DIALOGS[case]
    w.fake.dialog["api"] = screen
    ok, p = run(w)
    assert ok is True and w.fake.exited("s1", "web")
    assert w.fake.keys == keys
    events = [(a[1], a[3]) for _, a in w.fake.calls if a[:2] in (("agent", "send-keys"), ("agent", "prompt"))
              and a[2] == "api"]
    at = events.index(("prompt", "/exit"))
    assert all(kind != "send-keys" for kind, _ in events[:at])                # Esc and Enter only after the /exit
    assert [k for kind, k in events[at:] if kind == "send-keys"] == [k for _, _, k in keys]
    ledger = migrate_ledger.read("s1")
    marker = handoff_progress.load("s2")
    if goes:
        assert w.fake.exited("s1", "api") and sorted(ledger) == ["api", "web"]
        assert sorted(a["agent"] for a in marker["move"]) == ["api", "web"] and typed(w, "api")[-1] == "/exit"
        return
    assert not w.fake.exited("s1", "api") and sorted(ledger) == ["web"]
    assert [a["agent"] for a in marker["move"]] == ["web"] and sorted(marker["progress"]) == ["web"]
    assert marker["stayed"] == {"api": "/exit refused or claude did not exit"}
    assert p["stayed"] == marker["stayed"]
    assert typed(w, "api")[-1] == cancel_text(cfg_of(w), "/exit refused or claude did not exit")
    if case == "a subagent":
        assert w.e.alarms[-1][1].startswith("hk migrate api: aborted at /exit, background work")


def test_migrate_exit_over_a_draft_warns_and_keeps_the_agent(w):
    p = plan_of(w, ("api",))
    [a] = p["move"]
    w.fake.input["api"] = DRAFT                         # the operator types into api's box after its READY
    cfg = cfg_of(w)
    assert migrate.exit_agent(cfg, p, a, compact.rule_for(cfg.compact, "s1", "api")) is False
    assert exits(w) == [] and not w.fake.exited("s1", "api")
    [warn] = [r["reason"] for r in rows(w) if r["action"] == "migrate_warning"]
    assert warn.startswith("/exit not sent: ") and "input box" in warn
    assert not [r for r in rows(w) if r["action"] == "migrate_exit"]


def test_every_exit_refused_ends_the_marker_and_reports_nothing_moved(w):
    w.fake.dialog["api"] = w.fake.dialog["web"] = SUBAGENT
    ok, p = run(w)
    assert ok is True and migrate_ledger.read("s1") == {} and handoff_progress.load("s2") is None
    assert w.e.alarms[-1][1].startswith("hk migrate s1 -> s2: moved 0 of 2; stayed: api (/exit refused")


def test_nothing_goes_reports_moved_0_of_m(w):
    w.e.replies["api"] = w.e.replies["web"] = ""
    ok, _ = run(w)
    assert ok is True and exits(w) == [] and migrate_ledger.read("s1") == {} and handoff_progress.load("s2") is None
    assert w.e.alarms[-1] == ("s1", "hk migrate s1 -> s2: moved 0 of 2; stayed: api (no READY in 1 min), "
                                    "web (no READY in 1 min)")
    assert [r for r in rows(w) if r["action"] == "migrate_done"][0]["reason"].startswith(
        "moved 0 of 2; stayed: api (no READY in 1 min), web (no READY in 1 min)")
    assert compact.holds() == {}


def test_migrate_log_rows_use_migrate_actions_and_kind_handoff(w):
    three(w)
    run(w, ("api", "web", "web-review"))
    got = rows(w)
    actions = [r["action"] for r in got]
    assert {"migrate_prepare", "migrate_ready", "migrate_defer", "migrate_stays", "migrate_exit"} <= set(actions)
    assert not [a for a in actions if a.startswith("handoff_")]
    assert {r["kind"] for r in got} == {"handoff"}


def test_a_handoff_logs_handoff_actions(w):
    """The control of the test above."""
    p = plan_of(w)
    del p["kind"]
    handoff.log(p, {"agent": "api", "pane": "w1:p1"}, "handoff_prepare", "x")
    assert rows(w)[-1]["action"] == "handoff_prepare" and rows(w)[-1]["kind"] == "handoff"
