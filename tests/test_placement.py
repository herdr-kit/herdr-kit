# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""placement.py (v0.63.0): the pure decision, the history of a project in a profile, the candidates and the log rows."""
import json
import os
import re
import time
from types import SimpleNamespace

import pytest

from herdr_kit import compact, config, handoff, handoff_progress, herdr, placement, switch, usage

NOW = 1_800_000_000
DAY = 86400
HOUR = 3600

PROFILES = """\
[[profile]]
name = "work-a"
env = { CLAUDE_CONFIG_DIR = "~/.claude-a1" }

[[profile]]
name = "work-b"
env = { CLAUDE_CONFIG_DIR = "~/.claude-b1" }

"""
SESSIONS = """\
[[session]]
name = "sa"
profile = "work-a"

[[session]]
name = "sb"
profile = "work-b"

[[session]]
name = "sc"
profile = "work-b"

"""
TWO_POOLS = """\
[[pool]]
name = "private"

[[profile]]
name = "priv"
pool = "private"
env = { CLAUDE_CONFIG_DIR = "~/.claude-p" }

[[session]]
name = "sp"
profile = "priv"

"""


def app(extra="", agent="claude"):
    return f'[[project]]\nname = "app"\npath = "~/code/app"\nagents = ["App"]\nagent = "{agent}"\n{extra}\n'


def cfg_of(write_config, text):
    write_config(text)
    return config.load(check_paths=False)


def world(write_config, extra="", sessions=SESSIONS, pools="", project=None):
    """(cfg, the project `app`): profiles work-a, work-b of pool default; sessions sa (work-a), sb and sc (work-b)."""
    cfg = cfg_of(write_config, PROFILES + sessions + pools + (app(extra) if project is None else project))
    return cfg, cfg.project("app")


def snap(pct, age=60, resets_in=3 * DAY):
    return {"at": NOW - age, "seven_day_pct": pct, "seven_day_resets_at": str(NOW + resets_in)}


def ctx(**kw):
    base = dict(now=NOW, mode="act", caller="human", caller_session=None,
                states={"sa": True, "sb": True, "sc": True, "sp": True}, agents={}, snaps={}, history={})
    base.update(kw)
    return placement.Ctx(**base)


def rows(d):
    return {r["profile"]: r for r in d.candidates}


# --- rules 1 and 2: the flags ---------------------------------------------------------------------------------------

def test_rule_1_session_wins_over_everything(write_config):
    cfg, p = world(write_config, 'profile = "work-a"')
    d = placement.decide(cfg, p, ctx(session="sc", profile="work-a", history={"work-a": NOW - 5},
                                     snaps={"work-b": snap(10)}, agents={"sb": ["app"]}))
    assert (d.rule, d.session, d.profile, d.pool) == ("session", "sc", "work-b", "default")
    assert d.refusal is None and d.already is None and not d.quiet
    assert d.acts("off") and d.acts("report") and d.acts("act")


def test_rule_1_refuses_a_session_that_may_not_run_the_project(write_config):
    sessions = SESSIONS.replace('name = "sc"\nprofile = "work-b"', 'name = "sc"\nprofile = "work-b"\nprojects = ["other"]')
    other = '[[project]]\nname = "other"\npath = "~/code/other"\nagents = ["O"]\n'
    cfg, p = world(write_config, sessions=sessions, project=app() + other)
    d = placement.decide(cfg, p, ctx(session="sc"))
    assert d.refusal.code == "session_not_allowed" and not d.refusal.wall and "sc" in d.refusal.text
    assert d.session is None and d.rule is None
    assert placement.decide(cfg, p, ctx(session="zz")).refusal.code == "session_not_allowed"


def test_rule_1_refuses_a_session_of_another_pool_as_a_wall(write_config):
    cfg, p = world(write_config, 'pool = "default"', pools=TWO_POOLS)
    d = placement.decide(cfg, p, ctx(session="sp"))
    assert d.refusal.code == "pool_wall" and d.refusal.wall and "sp" in d.refusal.text


def test_rule_2_profile_beats_pin_and_history_and_leaves_a_cold_conversation_note(write_config):
    cfg, p = world(write_config, 'profile = "work-a"')
    d = placement.decide(cfg, p, ctx(profile="work-b", history={"work-a": NOW - 100}, snaps={"work-a": snap(5)}))
    assert (d.rule, d.profile, d.session, d.pool) == ("profile", "work-b", "sb", "default")
    assert "work-a" in d.note and "cold" in d.note
    assert d.acts("report")
    again = placement.decide(cfg, p, ctx(profile="work-a", history={"work-a": NOW - 100}))
    assert again.rule == "profile" and again.note == ""


def test_rule_2_refuses_a_profile_of_another_pool_and_one_with_no_session_for_the_project(write_config):
    cfg, p = world(write_config, 'pool = "default"', pools=TWO_POOLS)
    d = placement.decide(cfg, p, ctx(profile="priv"))
    assert d.refusal.code == "pool_wall" and d.refusal.wall
    assert "priv" in d.refusal.text and "sp" not in re.findall(r"\w+", d.refusal.text)
    assert placement.decide(cfg, p, ctx(profile="nope")).refusal.code == "unknown_profile"
    sessions = SESSIONS.replace('name = "sb"\nprofile = "work-b"', 'name = "sb"\nprofile = "work-b"\nprojects = ["other"]') \
                       .replace('name = "sc"\nprofile = "work-b"', 'name = "sd"\nprofile = "work-a"')
    other = '[[project]]\nname = "other"\npath = "~/code/other"\nagents = ["O"]\n'
    cfg, p = world(write_config, sessions=sessions, project=app() + other)
    d = placement.decide(cfg, p, ctx(profile="work-b", states={"sa": True, "sb": True, "sd": True}))
    assert d.refusal.code == "no_session" and not d.refusal.wall and "work-b" in d.refusal.text
    assert "sb" not in re.findall(r"\w+", d.refusal.text)


# --- rule 3: the pin --------------------------------------------------------------------------------------------------

def test_rule_3_pin_is_the_decision_and_acts_only_in_act(write_config):
    cfg, p = world(write_config, 'profile = "work-a"')
    d = placement.decide(cfg, p, ctx(history={"work-b": NOW - 5}, snaps={"work-b": snap(10), "work-a": snap(60)}))
    assert (d.rule, d.profile, d.session) == ("pin", "work-a", "sa")
    assert not d.acts("off") and not d.acts("report") and d.acts("act")


def test_a_pin_to_a_profile_with_no_session_here_is_refused_with_the_profile_name(write_config):
    ghost = '[[profile]]\nname = "ghost"\nenv = { CLAUDE_CONFIG_DIR = "~/.claude-g" }\n\n'
    cfg = cfg_of(write_config, PROFILES + ghost + SESSIONS + app('profile = "ghost"'))
    d = placement.decide(cfg, cfg.project("app"), ctx())
    assert d.refusal.code == "pin_no_session" and "ghost" in d.refusal.text and d.session is None


# --- rule 4: history ----------------------------------------------------------------------------------------------------

def test_rule_4_history_picks_the_newest_profile_and_the_ranking_never_replaces_it(write_config):
    cfg, p = world(write_config)
    d = placement.decide(cfg, p, ctx(history={"work-a": NOW - 1000, "work-b": NOW - 10},
                                     snaps={"work-a": snap(5), "work-b": snap(90)}))
    assert (d.rule, d.profile, d.session) == ("history", "work-b", "sb")
    only_a = placement.decide(cfg, p, ctx(history={"work-a": NOW - 1000, "work-b": None},
                                          snaps={"work-a": snap(94), "work-b": snap(1)}))
    assert (only_a.rule, only_a.profile, only_a.session) == ("history", "work-a", "sa")
    assert not d.acts("report") and d.acts("act")


def test_history_and_pin_go_to_their_profile_even_at_target_max(write_config):
    cfg, p = world(write_config)
    d = placement.decide(cfg, p, ctx(history={"work-b": NOW - 5}, snaps={"work-b": snap(97), "work-a": snap(10)}))
    assert (d.rule, d.profile) == ("history", "work-b")
    assert "at 97%" in d.note and "target_max 95%" in d.note and "at 97%" in placement.text(d, "act", NOW)
    assert all(r["dropped"] is None for r in d.candidates)
    cfg, p = world(write_config, 'profile = "work-b"')
    d = placement.decide(cfg, p, ctx(snaps={"work-b": snap(97), "work-a": snap(10)}))
    assert (d.rule, d.profile) == ("pin", "work-b") and "at 97%" in d.note


# --- rule 5: the ranking -------------------------------------------------------------------------------------------------

def test_rule_5_prefers_the_earliest_reset_among_roomy_profiles_then_the_most_headroom(write_config):
    cfg, p = world(write_config)
    d = placement.decide(cfg, p, ctx(snaps={"work-a": snap(30, resets_in=4 * DAY), "work-b": snap(50, resets_in=2 * DAY)}))
    assert (d.rule, d.profile, d.session) == ("ranking", "work-b", "sb")
    d = placement.decide(cfg, p, ctx(snaps={"work-a": snap(90), "work-b": snap(85)}))     # nobody roomy: most headroom
    assert (d.rule, d.profile) == ("ranking", "work-b")
    d = placement.decide(cfg, p, ctx(snaps={"work-a": snap(85), "work-b": snap(90)}))
    assert d.profile == "work-a"


def test_known_figures_before_unknown_and_ties_by_config_order(write_config):
    cfg, p = world(write_config)
    assert placement.decide(cfg, p, ctx(snaps={"work-a": None, "work-b": snap(50)})).profile == "work-b"
    assert placement.decide(cfg, p, ctx(snaps={"work-a": snap(40), "work-b": snap(40)})).profile == "work-a"
    assert placement.decide(cfg, p, ctx(snaps={"work-a": snap(95), "work-b": None})).profile == "work-b"


def test_min_headroom_and_target_max_edges(write_config):
    cfg, p = world(write_config)
    far = snap(40, resets_in=5 * DAY)
    d = placement.decide(cfg, p, ctx(snaps={"work-a": snap(80, resets_in=DAY), "work-b": far}))
    assert d.profile == "work-a"                                    # 20 % left with min_headroom 20 is roomy
    d = placement.decide(cfg, p, ctx(snaps={"work-a": snap(81, resets_in=DAY), "work-b": far}))
    assert d.profile == "work-b"
    d = placement.decide(cfg, p, ctx(snaps={"work-a": snap(94, resets_in=DAY), "work-b": snap(99)}))
    assert d.profile == "work-a"
    assert rows(d)["work-a"]["dropped"] is None and rows(d)["work-b"]["dropped"] == "at 99% (target_max 95%)"
    d = placement.decide(cfg, p, ctx(snaps={"work-a": snap(95, resets_in=DAY), "work-b": far}))
    assert rows(d)["work-a"]["dropped"] == "at 95% (target_max 95%)" and d.profile == "work-b"


def test_fresh_stale_reset_and_none_figures(write_config):
    cfg, p = world(write_config)
    d = placement.decide(cfg, p, ctx(snaps={"work-a": snap(50, age=7 * HOUR), "work-b": snap(70, resets_in=-10)}))
    r = rows(d)
    assert (r["work-a"]["state"], r["work-a"]["estimate"]) == ("stale", 50)       # the last measured week still counts
    assert (r["work-b"]["state"], r["work-b"]["estimate"]) == ("reset", 0)
    d = placement.decide(cfg, p, ctx(snaps={"work-a": None, "work-b": snap(10)}))
    assert (rows(d)["work-a"]["state"], rows(d)["work-a"]["estimate"]) == ("none", None)


def test_a_fresh_figure_beats_a_stale_one_on_a_tie(write_config):
    cfg, p = world(write_config)
    d = placement.decide(cfg, p, ctx(snaps={"work-a": snap(40, age=7 * HOUR, resets_in=2 * DAY),
                                            "work-b": snap(40, resets_in=2 * DAY)}))
    assert d.profile == "work-b"
    d = placement.decide(cfg, p, ctx(snaps={"work-a": snap(90, age=7 * HOUR), "work-b": snap(90)}))
    assert d.profile == "work-b"
    assert [r["profile"] for r in d.candidates] == ["work-a", "work-b"]          # the rows keep the config order


def test_every_profile_at_target_max_is_refused_and_the_text_names_session_and_profile_flags(write_config):
    cfg, p = world(write_config)
    d = placement.decide(cfg, p, ctx(snaps={"work-a": snap(96), "work-b": snap(97)}))
    assert d.refusal.code == "all_full" and not d.refusal.wall and d.session is None and d.rule is None
    assert "--session" in d.refusal.text and "--profile" in d.refusal.text and "95%" in d.refusal.text
    assert "default" in d.refusal.text


def test_rule_5_asks_for_a_probe_only_a_human_in_act_with_a_missing_or_stale_winner(write_config):
    cfg, p = world(write_config)
    stale = {"work-a": snap(10, age=7 * HOUR, resets_in=DAY), "work-b": snap(50)}
    assert placement.decide(cfg, p, ctx(snaps=stale)).probe == ["work-a"]
    assert placement.decide(cfg, p, ctx(snaps=stale, caller="agent", caller_session="sa")).probe == []
    assert placement.decide(cfg, p, ctx(snaps=stale, caller="autostart", caller_session="sa")).probe == []
    assert placement.decide(cfg, p, ctx(snaps=stale, mode="report")).probe == []
    assert placement.decide(cfg, p, ctx(snaps={"work-a": snap(10), "work-b": snap(50)})).probe == []
    unknown = placement.decide(cfg, p, ctx(snaps={"work-a": snap(96), "work-b": None}))
    assert (unknown.rule, unknown.profile, unknown.probe) == ("ranking", "work-b", ["work-b"])


# --- rule 6: the default ---------------------------------------------------------------------------------------------------

def test_rule_6_is_the_default_when_no_profile_has_a_figure(write_config):
    cfg, p = world(write_config)
    d = placement.decide(cfg, p, ctx())
    assert (d.rule, d.profile, d.session, d.probe) == ("default", "work-a", "sa", [])
    assert "no figure" in placement.text(d, "act", NOW) and "hk usage --probe" in placement.text(d, "act", NOW)
    assert placement.decide(cfg, p, ctx(caller_session="sc")).session == "sc"          # the caller's own session
    assert placement.decide(cfg, p, ctx(caller_session="zz")).session == "sa"          # not a candidate: the first
    placement.record(cfg, d, "act", now=NOW)
    assert last_row()["action"] == "placement_default"


def test_rule_6_prefers_a_running_candidate_for_a_human(write_config):
    cfg, p = world(write_config)
    mixed = {"sa": False, "sb": True, "sc": True}
    d = placement.decide(cfg, p, ctx(states=mixed))                                         # sa is first but stopped
    assert (d.rule, d.profile, d.session) == ("default", "work-b", "sb")
    d = placement.decide(cfg, p, ctx(states={"sa": False, "sb": False, "sc": True}))
    assert (d.profile, d.session) == ("work-b", "sc")
    d = placement.decide(cfg, p, ctx(states=mixed, caller_session="sa"))                    # the caller's own wins
    assert d.session == "sa"
    d = placement.decide(cfg, p, ctx(states={"sa": False, "sb": False, "sc": False}))       # none runs: the first, started
    assert (d.profile, d.session) == ("work-a", "sa")
    for who in ("agent", "autostart"):
        d = placement.decide(cfg, p, ctx(states=mixed, caller=who, caller_session="sb"))
        assert (d.profile, d.session) == ("work-b", "sb")


def test_a_skipped_pin_is_explained_when_history_wins(write_config):
    cfg, p = world(write_config, 'profile = "work-b"')
    states = {"sa": True, "sb": False, "sc": False}
    d = placement.decide(cfg, p, ctx(states=states, caller="agent", caller_session="sa", history={"work-a": NOW - 5},
                                     snaps={"work-a": snap(97)}))
    assert (d.rule, d.profile, d.session) == ("history", "work-a", "sa")
    assert "pin work-b skipped: no session runs" in d.note and "at 97%" in d.note
    d = placement.decide(cfg, p, ctx(states=states, caller="agent", caller_session="sa", history={"work-a": NOW - 5}))
    assert d.note == "pin work-b skipped: no session runs"


def test_a_provider_without_an_entry_takes_rule_6(write_config):
    cfg = cfg_of(write_config, PROFILES + SESSIONS + app(agent="codex"))
    p = cfg.project("app")
    d = placement.decide(cfg, p, ctx(snaps={"work-a": snap(80), "work-b": snap(1)}, history={"work-b": NOW - 5}))
    assert (d.rule, d.session) == ("default", "sa")
    assert set(placement.PROVIDERS) == {"claude"}


@pytest.mark.parametrize("bad", [{"at": NOW, "seven_day_pct": None}, "x", [40], {"at": NOW, "seven_day_pct": "40"},
                                 {"at": "x", "seven_day_pct": 10}, {"at": NOW, "seven_day_pct": True},
                                 {"at": NOW, "seven_day_pct": float("nan")}, 7])
def test_a_damaged_usage_snapshot_counts_as_no_figure(write_config, bad):
    cfg, p = world(write_config)
    d = placement.decide(cfg, p, ctx(snaps={"work-a": bad, "work-b": bad}))
    assert d.rule == "default" and d.refusal is None
    assert all(r["estimate"] is None and r["state"] == "none" for r in d.candidates)
    one = placement.decide(cfg, p, ctx(snaps={"work-a": bad, "work-b": snap(70)}))
    assert (one.rule, one.profile) == ("ranking", "work-b")


# --- candidates and sessions ----------------------------------------------------------------------------------------------

def test_one_candidate_session_is_no_decision(write_config):
    cfg, p = world(write_config, 'sessions = ["sa"]')
    d = placement.decide(cfg, p, ctx())
    assert d.quiet and d.rule is None and d.session is None and d.refusal is None and not placement.placeable(cfg, p)
    assert placement.decide(cfg, p, ctx(session="sa")).quiet
    solo = cfg_of(write_config, PROFILES + SESSIONS.split("[[session]]\nname = \"sb\"")[0] + app())
    assert placement.decide(solo, solo.project("app"), ctx()).quiet


def test_built_in_coordinators_and_agent_none_are_never_placed(write_config):
    cfg = cfg_of(write_config, "[features]\nhq = true\n\n" + PROFILES + SESSIONS + app(agent="none"))
    assert placement.decide(cfg, cfg.project("app"), ctx()).quiet
    hq = cfg.project("hq")
    assert hq is not None and hq.builtin and placement.decide(cfg, hq, ctx()).quiet and not placement.placeable(cfg, hq)


def test_the_candidates_are_the_projects_pool_only(write_config):
    cfg, p = world(write_config, 'pool = "default"', pools=TWO_POOLS)
    d = placement.decide(cfg, p, ctx(snaps={"work-a": snap(50), "work-b": snap(60), "priv": snap(0)},
                                     history={"priv": NOW - 1}))
    assert [r["profile"] for r in d.candidates] == ["work-a", "work-b"]
    assert (d.rule, d.profile, d.pool) == ("ranking", "work-a", "default")
    assert all("sp" not in r["sessions"] for r in d.candidates)


def test_project_pool_key_resolves_an_ambiguous_project_and_without_it_the_decision_is_refused(write_config):
    cfg, p = world(write_config, pools=TWO_POOLS)
    assert placement.project_pool(cfg, p) == (None, "pool_ambiguous") and placement.placeable(cfg, p)
    d = placement.decide(cfg, p, ctx())
    assert d.refusal.code == "pool_ambiguous" and d.pool is None and not d.quiet and not d.refusal.wall
    assert "project.pool" in d.refusal.text
    assert placement.decide(cfg, p, ctx(session="sa")).rule == "session"                      # an explicit start still works
    assert placement.decide(cfg, p, ctx(profile="work-b")).pool == "default"
    cfg, p = world(write_config, 'pool = "default"', pools=TWO_POOLS)
    assert placement.project_pool(cfg, p) == ("default", None)
    assert placement.decide(cfg, p, ctx()).refusal is None
    cfg, p = world(write_config, 'pool = "private"', pools=TWO_POOLS)
    assert [s.name for s in placement.allowed_sessions(cfg, p, "private")] == ["sp"]
    assert placement.decide(cfg, p, ctx()).quiet                                             # one session in that pool


def test_a_project_no_session_may_run_has_no_pool(write_config):
    sessions = re.sub(r'(profile = "work-\w")', r'\1\nprojects = ["other"]', SESSIONS)
    other = '[[project]]\nname = "other"\npath = "~/code/other"\nagents = ["O"]\n'
    cfg, p = world(write_config, sessions=sessions, project=app() + other)
    assert placement.project_pool(cfg, p) == (None, "no_session")
    assert not placement.placeable(cfg, p) and placement.decide(cfg, p, ctx()).quiet


def test_already_running_in_the_pool_stops_an_automatic_placement_but_not_an_explicit_one(write_config):
    cfg, p = world(write_config)
    live = {"agents": {"sb": ["app"]}}
    d = placement.decide(cfg, p, ctx(**live))
    assert d.already == "sb" and d.rule is None and d.session is None and d.refusal is None and not d.quiet
    assert placement.decide(cfg, p, ctx(session="sa", **live)).rule == "session"
    assert placement.decide(cfg, p, ctx(profile="work-a", **live)).rule == "profile"
    assert placement.decide(cfg, p, ctx(agents={"sb": ["other"]})).already is None
    cfg, p = world(write_config, 'pool = "default"', pools=TWO_POOLS)
    assert placement.decide(cfg, p, ctx(agents={"sp": ["app"]})).already is None             # another pool: not this project's
    cfg, p = world(write_config, 'profile = "work-a"')
    assert placement.decide(cfg, p, ctx(agents={"sa": ["app"]})).already == "sa"            # the pin checks it too


def test_session_of_a_profile_prefers_the_callers_own_then_the_fewest_agents_then_config_order(write_config):
    cfg, p = world(write_config)
    more = {"sb": ["x", "y"], "sc": ["x"]}
    assert placement.decide(cfg, p, ctx(profile="work-b", agents=more)).session == "sc"
    assert placement.decide(cfg, p, ctx(profile="work-b", agents={"sb": ["x"], "sc": ["x"]})).session == "sb"
    d = placement.decide(cfg, p, ctx(profile="work-b", agents=more, caller="agent", caller_session="sb"))
    assert d.session == "sb"
    d = placement.decide(cfg, p, ctx(snaps={"work-a": snap(95), "work-b": snap(10)}, agents=more))
    assert (d.rule, d.session) == ("ranking", "sc")
    assert rows(d)["work-b"]["sessions"] == ["sb", "sc"] and rows(d)["work-a"]["sessions"] == ["sa"]


def test_a_human_with_no_session_of_the_profile_running_gets_its_first_session_and_an_agent_or_autostart_drops_the_profile(
        write_config):
    cfg, p = world(write_config)
    states = {"sa": True, "sb": False, "sc": False}
    better_b = {"work-a": snap(90), "work-b": snap(10)}
    d = placement.decide(cfg, p, ctx(states=states, profile="work-b"))
    assert (d.rule, d.session) == ("profile", "sb")                                        # C4: started by a human
    d = placement.decide(cfg, p, ctx(states=states, snaps=better_b))
    assert (d.rule, d.profile, d.session) == ("ranking", "work-b", "sb")
    d = placement.decide(cfg, p, ctx(states={"sa": True, "sb": False, "sc": True}, profile="work-b"))
    assert d.session == "sc"                                                               # a session that runs is preferred
    for who in ("agent", "autostart"):
        d = placement.decide(cfg, p, ctx(states=states, snaps=better_b, caller=who, caller_session="sa"))
        assert (d.rule, d.profile, d.session) == ("ranking", "work-a", "sa")
        assert rows(d)["work-b"]["dropped"] == "no session runs" and rows(d)["work-b"]["sessions"] == []
        d = placement.decide(cfg, p, ctx(states=states, profile="work-b", caller=who, caller_session="sa"))
        assert d.refusal.code == "not_running" and "hk open sb" in d.refusal.text and d.session is None


def test_nothing_runs_for_an_agent_is_refused_naming_hk_open(write_config):
    cfg, p = world(write_config)
    off = {"sa": False, "sb": False, "sc": False}
    for who in ("agent", "autostart"):
        d = placement.decide(cfg, p, ctx(states=off, caller=who))
        assert d.refusal.code == "nothing_runs" and "hk open sa" in d.refusal.text and d.session is None
    d = placement.decide(cfg, p, ctx(states=off))                                          # a human starts the first
    assert (d.rule, d.session) == ("default", "sa")


def test_states_none_refuses_rules_2_to_6_and_leaves_rule_1(write_config):
    text = "Herdr did not say which session runs: name one with --session"
    cfg, p = world(write_config)
    for kw in ({"profile": "work-a"}, {}, {"caller": "autostart", "caller_session": "sa"}):
        d = placement.decide(cfg, p, ctx(states=None, **kw))
        assert (d.refusal.code, d.refusal.text) == ("herdr_unknown", text) and d.session is None
    assert placement.decide(cfg, p, ctx(states=None, session="sb")).rule == "session"
    cfg, p = world(write_config, 'profile = "work-a"')
    assert placement.decide(cfg, p, ctx(states=None)).refusal.code == "herdr_unknown"


def test_the_opened_session_is_a_candidate_for_autostart_even_when_it_is_not_running(write_config):
    cfg, p = world(write_config)
    off = {"sa": False, "sb": False, "sc": False}
    d = placement.decide(cfg, p, ctx(states=off, caller="autostart", caller_session="sc"))
    assert d.refusal is None and (d.rule, d.profile, d.session) == ("default", "work-b", "sc")
    assert rows(d)["work-b"]["sessions"] == ["sc"] and rows(d)["work-a"]["dropped"] == "no session runs"
    d = placement.decide(cfg, p, ctx(states=off, caller="agent", caller_session="sc"))
    assert d.refusal.code == "nothing_runs"                                                 # only autostart opens a session


def test_a_session_a_handoff_is_moving_is_not_a_candidate(write_config):
    cfg, p = world(write_config)
    d = placement.decide(cfg, p, ctx(profile="work-b", busy=frozenset({"sb"})))
    assert d.session == "sc"
    d = placement.decide(cfg, p, ctx(busy=frozenset({"sb", "sc"}), snaps={"work-a": snap(60), "work-b": snap(10)}))
    assert (d.profile, d.session) == ("work-a", "sa") and rows(d)["work-b"]["dropped"].startswith("busy: sb, sc")
    d = placement.decide(cfg, p, ctx(busy=frozenset({"sa", "sb", "sc"})))
    assert d.refusal.code == "busy" and d.session is None


def test_decide_is_pure(write_config, monkeypatch):
    cfg, p = world(write_config, 'profile = "work-a"')
    c = ctx(snaps={"work-a": snap(10), "work-b": snap(20)}, history={"work-b": NOW - 3})

    def boom(*a, **kw):
        raise AssertionError("decide read the world")
    for owner, name in ((herdr, "call"), (usage, "read"), (usage, "probe"), (os, "scandir"), (os, "stat")):
        monkeypatch.setattr(owner, name, boom)
    for kw in ({}, {"session": "sb"}, {"profile": "work-b"}):
        c = ctx(snaps={"work-a": snap(10)}, **kw)
        assert placement.decide(cfg, p, c).refusal is None
    assert placement.decide(cfg, cfg.project("app"), ctx(states=None)).refusal.code == "herdr_unknown"


# --- history -----------------------------------------------------------------------------------------------------------------

def enc(path):
    return re.sub(r"[^A-Za-z0-9]", "-", path)


def transcript(home, cdir, project_path, name="s.jsonl", size=5, mtime=NOW):
    d = home / cdir / "projects" / enc(project_path)
    d.mkdir(parents=True, exist_ok=True)
    f = d / name
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text("x" * size)
    os.utime(f, (mtime, mtime))
    return f


def hist(cdir="~/.claude-a1", path="/work/app", days=30, now=NOW):
    return placement.claude_history(SimpleNamespace(cdir=cdir), SimpleNamespace(path=path), now, days)


def test_history_picks_newest_non_empty_jsonl_within_history_days(home):
    transcript(home, ".claude-a1", "/work/app", "old.jsonl", mtime=NOW - 3 * DAY)
    transcript(home, ".claude-a1", "/work/app", "new.jsonl", mtime=NOW - DAY)
    assert hist() == NOW - DAY
    edge = home / "edge"
    transcript(edge, ".claude-a1", "/work/app", mtime=NOW - 30 * DAY)
    assert hist("~/edge/.claude-a1") == NOW - 30 * DAY                                  # exactly history_days counts
    transcript(edge, ".claude-b1", "/work/app", mtime=NOW - 30 * DAY - 1)
    assert hist("~/edge/.claude-b1") is None                                            # one second more does not
    assert hist("~/edge/.claude-b1", days=31) == NOW - 30 * DAY - 1


def test_history_ignores_empty_files_non_jsonl_and_memory(home):
    transcript(home, ".claude-a1", "/work/app", "empty.jsonl", size=0)
    transcript(home, ".claude-a1", "/work/app", "notes.txt")
    transcript(home, ".claude-a1", "/work/app", "memory/MEMORY.md")
    transcript(home, ".claude-a1", "/work/app", "dir.jsonl/inner.jsonl")
    assert hist() is None
    transcript(home, ".claude-a1", "/work/app", "real.jsonl", mtime=NOW - 5)
    assert hist() == NOW - 5


def test_history_of_a_cleaned_folder_is_no_history(home):
    assert hist() is None                                                              # no config dir at all
    (home / ".claude-a1" / "projects" / enc("/work/app")).mkdir(parents=True)
    assert hist() is None                                                              # an empty folder


def test_history_of_a_profile_of_another_pool_never_decides(write_config, home, monkeypatch):
    cfg, p = world(write_config, 'pool = "default"', pools=TWO_POOLS)
    monkeypatch.setattr(herdr, "session_states", lambda: {"sa": True, "sb": True, "sc": True, "sp": True})
    monkeypatch.setattr(herdr, "result", lambda *a, **kw: {"agents": []})
    path = os.path.expanduser(p.path)
    transcript(home, ".claude-p", path, mtime=NOW - 1)
    transcript(home, ".claude-a1", path, mtime=NOW - 100)
    c = placement.read_world(cfg, p, caller="human", caller_session=None, now=NOW)
    assert set(c.history) == {"work-a", "work-b"} and c.history["work-a"] == NOW - 100
    d = placement.decide(cfg, p, c)
    assert (d.rule, d.profile) == ("history", "work-a")


def test_history_after_a_handoff_the_newer_transcript_wins_when_mtimes_differ(write_config, home, monkeypatch):
    cfg, p = world(write_config)
    monkeypatch.setattr(herdr, "session_states", lambda: {"sa": True, "sb": True, "sc": True})
    monkeypatch.setattr(herdr, "result", lambda *a, **kw: {"agents": []})
    path = os.path.expanduser(p.path)
    transcript(home, ".claude-a1", path, mtime=NOW - 2 * DAY)          # the old copy stays in A
    transcript(home, ".claude-b1", path, mtime=NOW - HOUR)             # the copy the conversation continues in
    d = placement.decide(cfg, p, placement.read_world(cfg, p, caller="human", caller_session=None, now=NOW))
    assert (d.rule, d.profile, d.session) == ("history", "work-b", "sb")


def test_history_path_forms_spaces_symlink_trailing_slash(home):
    real = home / "real" / "my code" / "app"
    real.mkdir(parents=True)
    (home / "link").symlink_to(home / "real")
    given = str(home / "link" / "my code" / "app")
    resolved = os.path.realpath(given)
    assert resolved != given
    project = SimpleNamespace(path=given + "/")                                        # a trailing slash
    profile = SimpleNamespace(cdir="~/.claude-a1")                                      # and a `~` in the config dir
    base = home / ".claude-a1" / "projects"
    f = base / enc(given)
    f.mkdir(parents=True)
    (f / "s.jsonl").write_text("x")
    os.utime(f / "s.jsonl", (NOW - 50, NOW - 50))
    assert placement.claude_history(profile, project, NOW, 30) == NOW - 50             # as given (os.path.expanduser)
    g = base / enc(resolved)
    g.mkdir()
    (g / "s.jsonl").write_text("x")
    os.utime(g / "s.jsonl", (NOW - 10, NOW - 10))
    assert placement.claude_history(profile, project, NOW, 30) == NOW - 10             # the resolved form is newer
    os.utime(g / "s.jsonl", (NOW - 90, NOW - 90))
    assert placement.claude_history(profile, project, NOW, 30) == NOW - 50
    for d in (f, g):
        (d / "s.jsonl").unlink()
    (g / "s.jsonl").write_text("x")
    os.utime(g / "s.jsonl", (NOW - 20, NOW - 20))
    assert placement.claude_history(profile, project, NOW, 30) == NOW - 20             # only the resolved form exists
    tilde = SimpleNamespace(path="~/code/app")
    transcript(home, ".claude-a1", str(home / "code" / "app"), mtime=NOW - 7)
    assert placement.claude_history(profile, tilde, NOW, 30) == NOW - 7                # os.path.expanduser form
    assert enc("/work/my code/app") == "-work-my-code-app"


def test_history_costs_one_scandir_per_profile(write_config, home, monkeypatch):
    base = os.path.realpath(home)
    cfg, p = world(write_config, project=app().replace("~/code/app", f"{base}/code/app"))
    cfg2, p2 = world(write_config, 'pool = "default"', pools=TWO_POOLS, project=app('pool = "default"').replace("~/code/app", f"{base}/code/app"))
    monkeypatch.setattr(herdr, "session_states", lambda: {"sa": True, "sb": True, "sc": True, "sp": True})
    monkeypatch.setattr(herdr, "result", lambda *a, **kw: {"agents": []})
    seen = []
    real = os.scandir
    monkeypatch.setattr(os, "scandir", lambda path: (seen.append(str(path)), real(path))[1])
    placement.read_world(cfg2, p2, caller="human", caller_session=None, now=NOW)
    assert len(seen) == 2 and all("claude-p" not in s for s in seen)                   # work-a and work-b, not priv
    seen.clear()
    placement.read_world(cfg, p, caller="human", caller_session=None, now=NOW, mode="off")
    assert seen == []


def test_a_huge_history_days_never_overflows(write_config, home, monkeypatch):
    f = transcript(home, ".claude-a1", "/work/app", mtime=NOW - 400 * DAY)
    assert hist(days=10**22) == f.stat().st_mtime and hist(days=10**400) == NOW - 400 * DAY
    assert hist(days=36500) == NOW - 400 * DAY and hist(days="x") is None              # a damaged value reads as the default
    cfg = cfg_of(write_config, "[placement]\nhistory_days = 10000000000000000000000\n" + PROFILES + SESSIONS + app())
    p = cfg.project("app")
    assert cfg.placement["history_days"] == 10**22
    monkeypatch.setattr(herdr, "session_states", lambda: {"sa": True, "sb": True, "sc": True})
    monkeypatch.setattr(herdr, "result", lambda *a, **kw: {"agents": []})
    transcript(home, ".claude-b1", os.path.expanduser(p.path), mtime=NOW - 99 * DAY)
    c = placement.read_world(cfg, p, caller="human", caller_session=None, now=NOW)
    assert c.history["work-b"] == NOW - 99 * DAY and c.history["work-a"] is None
    assert placement.decide(cfg, p, c).rule == "history"


# --- the world, place -----------------------------------------------------------------------------------------------------------

def fake_world(monkeypatch, states, agents=None):
    calls = []
    monkeypatch.setattr(herdr, "session_states", lambda: (calls.append("states"), states)[1])

    def result(session, *args, **kw):
        calls.append((session, args))
        return {"agents": [{"name": n} for n in (agents or {}).get(session, [])]}
    monkeypatch.setattr(herdr, "result", result)
    return calls


def test_read_world_reads_what_decide_needs(write_config, home, monkeypatch):
    cfg, p = world(write_config)
    calls = fake_world(monkeypatch, {"sa": True, "sb": True, "sc": False}, {"sa": ["app", "x"], "sb": []})
    usage.write({"profile": "claude-a1", "at": NOW - 5, "seven_day_pct": 33, "seven_day_resets_at": str(NOW + DAY)})
    transcript(home, ".claude-b1", os.path.expanduser(p.path), mtime=NOW - 9)
    c = placement.read_world(cfg, p, caller="agent", caller_session="sa", now=NOW)
    assert (c.now, c.mode, c.caller, c.caller_session, c.session, c.profile) == (NOW, "report", "agent", "sa", None, None)
    assert c.states == {"sa": True, "sb": True, "sc": False} and c.busy == frozenset()
    assert c.agents == {"sa": ["app", "x"], "sb": []}                                   # running sessions only
    assert calls == ["states", ("sa", ("agent", "list")), ("sb", ("agent", "list"))]
    assert c.snaps["work-a"]["seven_day_pct"] == 33 and c.snaps["work-b"] is None
    assert c.history == {"work-a": None, "work-b": NOW - 9}
    assert placement.read_world(cfg, p, caller="human", caller_session=None, mode="act").mode == "act"


def test_read_world_reads_nothing_when_there_is_nothing_to_decide(write_config, monkeypatch):
    cfg, p = world(write_config)
    calls = fake_world(monkeypatch, {"sa": True, "sb": True, "sc": True})
    for kw in ({"mode": "off"}, {"session": "sb"}):
        c = placement.read_world(cfg, p, caller="human", caller_session=None, **kw)
        assert c.states is None and c.agents == {} and c.snaps == {} and c.history == {}
    cfg, p = world(write_config, 'sessions = ["sa"]')
    c = placement.read_world(cfg, p, caller="human", caller_session=None)
    assert c.states is None
    cfg, p = world(write_config, pools=TWO_POOLS)                                       # an ambiguous pool is refused
    assert placement.read_world(cfg, p, caller="human", caller_session=None).states is None
    assert placement.read_world(cfg, p, caller="human", caller_session=None, profile="work-b").states is not None
    assert not [c for c in calls if c != "states" and c[1] != ("agent", "list")]


def test_place_probes_once_for_a_human_in_act_and_decides_again(write_config):
    cfg, p = world(write_config)
    stale = {"work-a": snap(50, age=7 * HOUR, resets_in=DAY), "work-b": snap(60)}
    seen = []

    def probe(cdir, timeout):
        seen.append((cdir, timeout))
        return snap(10)
    c = ctx(snaps=dict(stale))
    d = placement.place(cfg, p, c, probe=probe)
    cdir = cfg.profile("work-a").cdir
    assert seen == [(cdir, 60)] and c.snaps["work-a"] == snap(10)
    assert (d.rule, d.profile, d.probe) == ("ranking", "work-a", [])
    seen.clear()

    def failing(cdir, timeout):
        seen.append(cdir)
    c = ctx(snaps=dict(stale))
    d = placement.place(cfg, p, c, probe=failing)
    assert seen == [cdir] and c.snaps["work-a"] == stale["work-a"] and d.profile == "work-a"
    seen.clear()
    for kw in ({"caller": "agent", "caller_session": "sa"}, {"caller": "autostart", "caller_session": "sa"},
               {"mode": "report"}):
        placement.place(cfg, p, ctx(snaps=dict(stale), **kw), probe=failing)
    placement.place(cfg, p, ctx(snaps={"work-a": snap(10), "work-b": snap(60)}), probe=failing)
    assert seen == []


# --- rows -------------------------------------------------------------------------------------------------------------------------

def last_row():
    return json.loads(compact.log_path().read_text().splitlines()[-1])


def test_text_in_report_says_would_start_and_in_act_says_starting(write_config):
    cfg, p = world(write_config)
    d = placement.decide(cfg, p, ctx(snaps={"work-a": snap(96), "work-b": snap(12, resets_in=40 * HOUR)}))
    report, act = placement.text(d, "report", NOW), placement.text(d, "act", NOW)
    assert report.startswith("would start app in sb (profile work-b, ranking; candidates: ")
    assert act.startswith("starting app in sb (")
    assert "work-b: 12% fresh, resets in 40 h" in report
    assert "work-a: 96% fresh, resets in 72 h (dropped: at 96% (target_max 95%))" in report
    flag = placement.decide(cfg, p, ctx(session="sc"))
    assert placement.text(flag, "report", NOW).startswith("starting app in sc (")             # a flag acts in every mode
    assert placement.text(placement.decide(cfg, p, ctx(agents={"sb": ["app"]})), "act", NOW) == "app already runs in sb"
    assert placement.text(placement.decide(cfg, p, ctx(states=None)), "act", NOW).startswith("not started: Herdr did not")


def test_record_writes_one_row_with_pool_session_project_rule_and_reason(write_config):
    cfg, p = world(write_config)
    d = placement.decide(cfg, p, ctx(snaps={"work-a": snap(96), "work-b": snap(12)}))
    placement.record(cfg, d, "act", now=NOW)
    placement.record(cfg, d, "report", now=NOW + 5, session="sa", action="placement_skipped")
    rows_ = [json.loads(x) for x in compact.log_path().read_text().splitlines()]
    assert len(rows_) == 2
    assert rows_[0] == {"at": compact.iso(NOW), "session": "sb", "pane": "", "agent": "", "action": "placement_decision",
                        "kind": "placement", "reason": placement.text(d, "act", NOW), "pool": "default",
                        "project": "app", "rule": "ranking"}
    assert rows_[1]["session"] == "sa" and rows_[1]["action"] == "placement_skipped"
    assert rows_[1]["reason"].startswith("would start app in sb")
    cfg, p = world(write_config, pools=TWO_POOLS)                                        # an ambiguous pool
    placement.record(cfg, placement.decide(cfg, p, ctx()), "act", now=NOW)
    row = last_row()
    assert row["action"] == "placement_refused" and row["pool"] is None and row["rule"] is None and row["project"] == "app"
    assert "project.pool" in row["reason"] and "pool" in row and row["session"] == ""


def test_record_writes_nothing_for_a_quiet_decision(write_config):
    cfg, p = world(write_config, 'sessions = ["sa"]')
    placement.record(cfg, placement.decide(cfg, p, ctx()), "act", now=NOW)
    cfg, p = world(write_config)
    placement.record(cfg, placement.decide(cfg, p, ctx(agents={"sb": ["app"]})), "act", now=NOW)   # already runs
    placement.record(cfg, placement.decide(cfg, p, ctx()), "off", now=NOW)
    assert not compact.log_path().exists()


# --- the switch: the spare session, sessions a handoff is moving ----------------------------------------------------------------

SWITCH_ON = "\n[switch]\nenabled = true\n"
SPARE = "the last empty session of the pool is kept for the switch"
FULL = {"sb": ["x"], "sc": ["y"]}          # sb and sc run with an agent: sa is the one session of the pool with none


def sw(write_config, extra="", sessions=SESSIONS, pools=""):
    """`world` with `[switch] enabled = true`."""
    return world(write_config, sessions=sessions, pools=pools, project=app(extra) + SWITCH_ON)


def test_with_switch_enabled_ranking_keeps_one_empty_session_spare(write_config):
    cfg, p = sw(write_config)
    snaps = {"work-a": snap(10), "work-b": snap(50)}                  # the empty session's profile is the roomy one
    d = placement.decide(cfg, p, ctx(agents=FULL, snaps=snaps))
    assert (d.rule, d.profile, d.session) == ("ranking", "work-b", "sb") and rows(d)["work-a"]["dropped"] == SPARE
    assert "work-a: 10% fresh" in placement.text(d, "act", NOW) and f"(dropped: {SPARE})" in placement.text(d, "act", NOW)
    d = placement.decide(cfg, p, ctx(agents=FULL))                    # rule 6: no figure
    assert (d.rule, d.profile, d.session) == ("default", "work-b", "sb") and rows(d)["work-a"]["dropped"] == SPARE
    # a profile with two sessions: the spare is never the pick of its profile, whatever has fewer agents
    d = placement.decide(cfg, p, ctx(agents={"sa": ["x"], "sc": ["y"]}, snaps={"work-b": snap(10), "work-a": snap(85)}))
    assert (d.profile, d.session) == ("work-b", "sc") and rows(d)["work-b"]["sessions"] == ["sc"]
    assert rows(d)["work-b"]["dropped"] is None


def test_the_spare_rule_does_not_apply_when_the_switch_is_off(write_config):
    cfg, p = world(write_config)
    d = placement.decide(cfg, p, ctx(agents=FULL, snaps={"work-a": snap(10), "work-b": snap(50)}))
    assert (d.rule, d.profile, d.session) == ("ranking", "work-a", "sa") and rows(d)["work-a"]["dropped"] is None
    d = placement.decide(cfg, p, ctx(agents={"sa": ["x"], "sc": ["y"]}, snaps={"work-b": snap(10), "work-a": snap(85)}))
    assert (d.profile, d.session) == ("work-b", "sb")


def test_the_spare_is_used_when_it_is_the_only_candidate(write_config):
    cfg, p = sw(write_config)
    d = placement.decide(cfg, p, ctx(agents=FULL, busy=frozenset({"sb", "sc"}), snaps={"work-a": snap(60)}))
    assert (d.rule, d.profile, d.session) == ("ranking", "work-a", "sa") and rows(d)["work-a"]["dropped"] is None
    d = placement.decide(cfg, p, ctx(agents=FULL, busy=frozenset({"sb", "sc"})))
    assert (d.rule, d.session) == ("default", "sa")
    # the other profile is at target_max: it is no candidate, so the spare is not "left for the switch" either
    d = placement.decide(cfg, p, ctx(agents=FULL, snaps={"work-a": snap(60), "work-b": snap(97)}))
    assert (d.rule, d.profile, d.session) == ("ranking", "work-a", "sa") and d.refusal is None
    assert rows(d)["work-b"]["dropped"].startswith("at 97%") and rows(d)["work-a"]["dropped"] is None


def test_explicit_pin_and_history_may_use_the_spare(write_config):
    cfg, p = sw(write_config, 'profile = "work-a"')
    d = placement.decide(cfg, p, ctx(agents=FULL, snaps={"work-b": snap(10)}))
    assert (d.rule, d.session) == ("pin", "sa")
    cfg, p = sw(write_config)
    d = placement.decide(cfg, p, ctx(agents=FULL, history={"work-a": NOW - 5}, snaps={"work-b": snap(10)}))
    assert (d.rule, d.session) == ("history", "sa") and rows(d)["work-a"]["dropped"] is None
    assert placement.decide(cfg, p, ctx(agents=FULL, profile="work-a")).session == "sa"
    assert placement.decide(cfg, p, ctx(agents=FULL, session="sa")).session == "sa"


def test_two_empty_sessions_leave_both_usable(write_config):
    cfg, p = sw(write_config)
    d = placement.decide(cfg, p, ctx(agents={"sb": ["x"]}, snaps={"work-a": snap(10), "work-b": snap(50)}))
    assert (d.rule, d.profile, d.session) == ("ranking", "work-a", "sa")           # sa and sc are empty: no spare
    assert all(r["dropped"] is None for r in d.candidates)
    d = placement.decide(cfg, p, ctx(agents={"sb": ["x"]}, caller="agent", caller_session="sa"))
    assert (d.rule, d.session) == ("default", "sa")


def test_a_stopped_session_counts_as_empty_for_the_spare(write_config):
    states = {"sa": False, "sb": True, "sc": True}                     # sa does not run: it is empty, and the only one
    snaps = {"work-a": snap(10), "work-b": snap(50)}
    cfg, p = sw(write_config)
    d = placement.decide(cfg, p, ctx(states=states, agents=FULL, snaps=snaps))
    assert (d.profile, d.session) == ("work-b", "sb") and rows(d)["work-a"]["dropped"] == SPARE
    cfg, p = world(write_config)                                       # switch off: a human may start sa
    d = placement.decide(cfg, p, ctx(states=states, agents=FULL, snaps=snaps))
    assert (d.profile, d.session) == ("work-a", "sa")
    cfg, p = sw(write_config)                                          # sa stopped and sc empty: two empty, none kept
    d = placement.decide(cfg, p, ctx(states=states, agents={"sb": ["x"]}, snaps=snaps))
    assert (d.profile, d.session) == ("work-a", "sa")


def test_a_session_a_handoff_is_moving_is_no_spare_for_the_switch_and_does_not_hide_the_real_one(write_config):
    cfg, p = sw(write_config)
    # sb has no agent but a handoff moves it: the switch cannot use it, so sa is still the one spare
    d = placement.decide(cfg, p, ctx(agents={"sc": ["y"]}, busy=frozenset({"sb"}),
                                     snaps={"work-a": snap(10), "work-b": snap(50)}))
    assert (d.profile, d.session) == ("work-b", "sc") and rows(d)["work-a"]["dropped"] == SPARE


def test_sessions_of_another_pool_do_not_count_for_the_spare(write_config):
    cfg, p = world(write_config, pools=TWO_POOLS, project=app('pool = "default"') + SWITCH_ON)
    d = placement.decide(cfg, p, ctx(agents=FULL, snaps={"work-a": snap(10), "work-b": snap(50)}))   # sp is empty too
    assert (d.profile, d.session) == ("work-b", "sb") and rows(d)["work-a"]["dropped"] == SPARE


def marker(sname, **kw):
    path = handoff_progress.active_path(sname)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"from": "zz", "to": sname, "pid": os.getpid(), "began": time.time(), "move": [],
                                "progress": {}, **kw}))
    return path


def test_a_session_a_handoff_is_moving_into_or_out_of_is_dropped(write_config, home, monkeypatch):
    cfg, p = world(write_config)
    fake_world(monkeypatch, {"sa": True, "sb": True, "sc": True})
    busy = lambda: placement.read_world(cfg, p, caller="human", caller_session=None, now=NOW).busy   # noqa: E731
    assert busy() == frozenset()
    pending = handoff.pending_path("sb")                                # parked into sb
    pending.parent.mkdir(parents=True, exist_ok=True)
    pending.write_text("{}")
    assert busy() == frozenset({"sb"})
    pending.unlink()
    path = marker("sc")                                                 # moving into sc
    assert busy() == frozenset({"sc"})
    path.unlink()
    path = marker("zz", **{"from": "sa", "to": "zz"})                   # moving out of sa: no marker of its own
    assert handoff_progress.load("sa") is None and busy() == frozenset({"sa"})
    c = placement.read_world(cfg, p, caller="human", caller_session=None, now=NOW)
    d = placement.decide(cfg, p, c)                                     # every rule but 1 drops it
    assert rows(d)["work-a"]["dropped"].startswith("busy: sa") and (d.profile, d.session) == ("work-b", "sb")
    cfg2, p2 = world(write_config, 'profile = "work-a"')
    d = placement.decide(cfg2, p2, placement.read_world(cfg2, p2, caller="human", caller_session=None, now=NOW))
    assert d.rule != "pin" and "pin work-a skipped: busy: sa" in d.note and d.profile == "work-b"
    cfg3, p3 = world(write_config)
    c = placement.read_world(cfg3, p3, caller="human", caller_session=None, now=NOW)
    c.history = {"work-a": NOW - 5}
    d = placement.decide(cfg3, p3, c)
    assert d.rule != "history" and d.profile == "work-b" and "history in work-a skipped: busy: sa" in d.note
    assert placement.decide(cfg3, p3, ctx(busy=frozenset({"sa"}), session="sa")).session == "sa"     # rule 1 is explicit
    path.write_text(json.dumps({"from": "sa", "to": "zz", "pid": 4_000_000, "began": time.time()}))  # its run is gone
    assert busy() == frozenset()
    path.write_text(json.dumps({"from": "sa", "to": "zz", "pid": 4_000_000, "began": time.time(), "moved": True}))
    assert busy() == frozenset({"sa"})                                  # copied: <from> is no way back


def test_placement_writes_nothing_into_the_switch_state_and_counts_no_switch(write_config, home, monkeypatch):
    cfg, p = sw(write_config)
    fake_world(monkeypatch, {"sa": True, "sb": True, "sc": True}, FULL)
    path = switch.state_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"history": [{"from": "sb", "to": "sa", "at": NOW - 60, "via": "algorithm"}]}, indent=1))
    before = path.read_bytes()
    seen = sorted(x.name for x in path.parent.iterdir())
    c = placement.read_world(cfg, p, caller="human", caller_session=None, mode="act", now=NOW)
    d = placement.place(cfg, p, c, probe=lambda *a, **k: None)
    placement.record(cfg, d, "act", now=NOW)
    assert d.session and path.read_bytes() == before and sorted(x.name for x in path.parent.iterdir()) == seen


def test_switch_still_drops_a_session_placement_filled(write_config):
    cfg, p = sw(write_config)
    sessions = [(s.name, s.profile) for s in cfg.sessions]
    figures = {"work-a": snap(10), "work-b": snap(99)}                  # sb is at its limit: the switch looks for a target
    conf = cfg.switch
    d = placement.decide(cfg, p, ctx(agents={"sb": ["x"]}, snaps={"work-a": snap(10), "work-b": snap(50)}))
    assert d.session == "sa"                                            # sa and sc empty: placement may fill sa
    before = switch.decide(conf, sessions, figures, {"sb": True}, {}, NOW)
    assert before["target"] == "sa" and {c["session"]: c["dropped"] for c in before["candidates"]}["sa"] is None
    after = switch.decide(conf, sessions, figures, {"sb": True, d.session: True}, {}, NOW)
    byname = {c["session"]: c["dropped"] for c in after["candidates"]}
    assert byname["sa"] == "running with agents" and after["target"] is None



# --- the spare through the real `read_world` (fix round 1) --------------------------------------------------------------------

OTHER = '[[project]]\nname = "other"\npath = "~/code/other"\nagents = ["O"]\n'
SC_OTHER = SESSIONS.replace('name = "sc"\nprofile = "work-b"', 'name = "sc"\nprofile = "work-b"\nprojects = ["other"]')


def restricted(write_config, switch=True, pools=""):
    """`sc` may not run `app`: allowed sessions are sa and sb. The pool still has three sessions."""
    return world(write_config, sessions=SC_OTHER, pools=pools,
                 project=app('pool = "default"' if pools else "") + OTHER + (SWITCH_ON if switch else ""))


def agent_list_calls(calls):
    return [c[0] for c in calls if c != "states" and c[1] == ("agent", "list")]


def test_read_world_gives_the_spare_the_agents_of_pool_sessions_the_project_cannot_run(write_config, monkeypatch):
    cfg, p = restricted(write_config)
    calls = fake_world(monkeypatch, {"sa": True, "sb": True, "sc": True}, FULL)
    c = placement.read_world(cfg, p, caller="human", caller_session=None, now=NOW)
    assert c.agents == {"sa": [], "sb": ["x"], "sc": ["y"]} and agent_list_calls(calls) == ["sa", "sb", "sc"]
    assert placement._spare(cfg, "default", c) == "sa"
    c.snaps = {"work-a": snap(10), "work-b": snap(50)}
    d = placement.decide(cfg, p, c)                                 # sc is no candidate but sa is still the spare
    assert (d.profile, d.session) == ("work-b", "sb") and rows(d)["work-a"]["dropped"] == SPARE


def test_read_world_counts_a_session_a_handoff_moves_outside_the_project_as_no_spare_candidate(write_config, monkeypatch):
    cfg, p = restricted(write_config)
    fake_world(monkeypatch, {"sa": True, "sb": True, "sc": True}, {"sb": ["x"]})
    pending = handoff.pending_path("sc")                           # sc is not a candidate of app, a handoff parks into it
    pending.parent.mkdir(parents=True, exist_ok=True)
    pending.write_text("{}")
    c = placement.read_world(cfg, p, caller="human", caller_session=None, now=NOW)
    assert c.busy == frozenset({"sc"}) and placement._spare(cfg, "default", c) == "sa"


def test_read_world_reads_no_agent_list_of_another_pool_nor_extra_ones_with_the_switch_off(write_config, monkeypatch):
    cfg, p = restricted(write_config, pools=TWO_POOLS)
    calls = fake_world(monkeypatch, {"sa": True, "sb": True, "sc": True, "sp": True}, FULL)
    c = placement.read_world(cfg, p, caller="human", caller_session=None, now=NOW)
    assert agent_list_calls(calls) == ["sa", "sb", "sc"] and "sp" not in c.agents
    cfg, p = restricted(write_config, switch=False, pools=TWO_POOLS)
    calls = fake_world(monkeypatch, {"sa": True, "sb": True, "sc": True, "sp": True}, FULL)
    c = placement.read_world(cfg, p, caller="human", caller_session=None, now=NOW)
    assert agent_list_calls(calls) == ["sa", "sb"] and set(c.agents) == {"sa", "sb"}
