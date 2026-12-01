# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`features.migrate_same_profile`: the one-off switch for `hk migrate` between two sessions of one Claude profile.

The world is `tests/test_migrate_copy.py`'s (`s1` and `s4` share profile `pa`, `s2` runs `pb`). The switch is read at
the plan and again at the start of the run, so turning it off between the two still stops the run before anything is
stopped."""
import pytest
from test_migrate_copy import NOT, cfg_of, marker, migrate_to, one_profile
from test_migrate_plan import CONFIG, W
from test_migrate_run import plan_of, typed

from herdr_kit import compact, config, handoff, keys, migrate, migrate_ledger

OFF = "[features]\nmigrate_same_profile = false\n"
TEXT = "s1 and s4 share one Claude profile: [features] migrate_same_profile is false"


@pytest.fixture(autouse=True)
def no_other_runner(monkeypatch):
    monkeypatch.setattr(migrate, "other_runs", lambda pid: [])


@pytest.fixture(autouse=True)
def at_the_seam(monkeypatch):
    monkeypatch.setattr(handoff, "start_in", lambda cfg, p, dst, wound, moved, report: True)


@pytest.fixture
def w(home, write_config, monkeypatch):
    return W(home, write_config, monkeypatch)


@pytest.fixture
def off(home, write_config, monkeypatch):
    return W(home, write_config, monkeypatch, config_text=OFF + CONFIG)


def sessions(cfg, dst="s4"):
    return cfg.session("s1"), cfg.session(dst)


def nothing_stopped(w, to="s4"):
    assert w.writes() == [] and typed(w) == [] and compact.holds() == {}
    assert marker(to) is None and migrate_ledger.read("s1") == {}


def test_the_default_is_on_and_a_same_profile_plan_has_no_refusal(w):
    one_profile(w, probe=NOT)
    cfg = cfg_of()
    assert cfg.feature("migrate_same_profile") is True and config.FEATURE_DEFAULTS["migrate_same_profile"] is True
    assert migrate.same_profile_refusal(cfg, *sessions(cfg)) is None
    assert w.plan("agents", {"api"}, dst="s4")["refusals"] == []
    ok, _ = migrate_to(w, ("api",), dst="s4")                                   # the control: the run still ends ok
    assert ok is True


def test_off_refuses_the_plan_with_the_key_named(off):
    one_profile(off, probe=NOT)
    cfg = cfg_of()
    assert migrate.SAME_PROFILE_OFF.format(src="s1", dst="s4") == TEXT
    assert migrate.same_profile_refusal(cfg, *sessions(cfg)) == TEXT
    assert off.plan("agents", {"api"}, dst="s4")["refusals"] == [TEXT]
    nothing_stopped(off)


def test_the_missing_probe_result_is_named_before_the_switch(off, monkeypatch):
    one_profile(off, probe=NOT)
    monkeypatch.setattr(migrate, "PROBE", None)
    cfg = cfg_of()
    assert migrate.same_profile_refusal(cfg, *sessions(cfg)) == migrate.SHARED.format(src="s1", dst="s4")


def test_off_stops_a_run_started_before_the_switch_was_turned_off(w, write_config):
    one_profile(w, probe=NOT)
    p = plan_of(w, ("api",), dst="s4")                                           # planned while the switch was on
    assert p["refusals"] == []
    write_config(OFF + CONFIG.format(c1=w.c1, c2=w.c2, c3=w.c3))
    assert cfg_of().feature("migrate_same_profile") is False
    assert migrate.run(cfg_of(), p) is False
    nothing_stopped(w)
    assert any(TEXT in text for _, text in w.e.alarms)


def test_off_does_not_touch_a_move_between_two_profiles(off):
    cfg = cfg_of()
    assert migrate.same_profile_refusal(cfg, *sessions(cfg, "s2")) is None
    ok, _ = migrate_to(off, ("api",), dst="s2")
    assert ok is True


@pytest.mark.parametrize("value", ['"no"', "0", "1"])
def test_a_non_bool_is_a_config_error(home, write_config, value):
    write_config(f"[features]\nmigrate_same_profile = {value}\n")
    with pytest.raises(config.ConfigError) as e:
        config.load()
    assert f"features.migrate_same_profile = {eval(value)!r}: use true or false" in str(e.value)


def test_the_key_is_classified():
    assert keys.classify("features.migrate_same_profile")[0] == "executes"
