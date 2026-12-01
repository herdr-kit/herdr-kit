# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

import pytest

from herdr_kit import config, keys


def test_defaults_disabled(home):
    cfg = config.load()
    assert cfg.ci_view == config.CI_VIEW_DEFAULTS
    assert cfg.ci_view["enabled"] is False and cfg.ci_view["gh_detail_ttl_seconds"] == 60
    assert (cfg.ci_view["refresh_seconds"], cfg.ci_view["stale_status_minutes"], cfg.ci_view["slot_wait_alarm_minutes"]) == (30, 60, 20)
    assert (cfg.ci_view["gh_min_remaining"], cfg.ci_view["gh_max_calls_per_hour"]) == (1000, 120)
    assert cfg.ci_view["data_stale_seconds"] == 300


def test_values_are_read(home, write_config):
    write_config('''
[ci_view]
enabled = true
refresh_seconds = 45
data_stale_seconds = 600
stale_status_minutes = 90
slot_wait_alarm_minutes = 15
gh_detail_ttl_seconds = 120
gh_min_remaining = 1500
gh_max_calls_per_hour = 60
dispatcher_state = { path = "~/board.json" }
''')
    ci = config.load().ci_view
    assert (ci["enabled"], ci["refresh_seconds"], ci["stale_status_minutes"], ci["slot_wait_alarm_minutes"]) == (True, 45, 90, 15)
    assert (ci["gh_detail_ttl_seconds"], ci["gh_min_remaining"], ci["gh_max_calls_per_hour"]) == (120, 1500, 60)
    assert ci["data_stale_seconds"] == 600
    assert ci["dispatcher_state"] == {"path": str(home / "board.json")}


def test_unknown_key_is_an_error(home, write_config):
    write_config('[ci_view]\nenabled = true\nrepos = ["a/b"]\n')
    with pytest.raises(config.ConfigError, match=r"\[ci_view\]: unknown key\(s\) repos"):
        config.load()


@pytest.mark.parametrize("line", ["refresh_seconds = 0", "refresh_seconds = true", 'gh_min_remaining = "many"', "enabled = 1",
                                  "dispatcher_state = 3", 'dispatcher_state = { path = "" }', 'dispatcher_state = { command = [] }',
                                  'dispatcher_state = { path = "a", command = ["b"] }'])
def test_bad_values_are_errors(home, write_config, line):
    write_config(f"[ci_view]\n{line}\n")
    with pytest.raises(config.ConfigError, match="ci_view"):
        config.load()


def test_ttl_below_60_is_raised_with_a_warning(home, write_config):
    write_config("[ci_view]\ngh_detail_ttl_seconds = 5\n")
    cfg = config.load()
    assert cfg.ci_view["gh_detail_ttl_seconds"] == 60
    assert any("gh_detail_ttl_seconds" in w for w in cfg.warnings)


def test_dispatcher_command_shape(home, write_config):
    write_config('[ci_view]\ndispatcher_state = { command = ["~/bin/board", "--json"] }\n')
    assert config.load().ci_view["dispatcher_state"] == {"command": [str(home / "bin" / "board"), "--json"]}


def test_tab_added_only_when_enabled_and_hq(home, write_config):
    write_config("[features]\nhq = true\n")
    assert [t.label for t in config.load().project("hq").tabs] == ["Context"]
    write_config("[features]\nhq = true\n[ci_view]\nenabled = true\n")
    tabs = config.load().project("hq").tabs
    assert [(t.label, t.exclusive) for t in tabs] == [("Context", False), ("CI", False)]
    assert tabs[1].lazy_command.endswith("ci view")
    write_config("[ci_view]\nenabled = true\n")
    assert config.load().project("hq") is None or config.load().project("hq").tabs == []


def test_tab_off_switch(home, write_config):
    write_config("[features]\nhq = true\n[ci_view]\nenabled = true\ntab = false\n")
    assert [t.label for t in config.load().project("hq").tabs] == ["Context"]


def test_every_ci_view_key_is_classified():
    for k in config.CI_VIEW_DEFAULTS:
        assert keys.classify(f"ci_view.{k}")[0] != keys.UNKNOWN, k
    assert keys.classify("ci_view.dispatcher_state.command")[0] == "executes"
    assert keys.classify("ci_view.enabled")[0] == "executes"


def test_ghost_and_main_refresh_defaults_and_values(home, write_config):
    assert (config.load().ci_view["ghost_run_hours"], config.load().ci_view["gh_main_refresh_seconds"]) == (24, 300)
    write_config("[ci_view]\nghost_run_hours = 48\ngh_main_refresh_seconds = 0\n")
    ci = config.load().ci_view
    assert (ci["ghost_run_hours"], ci["gh_main_refresh_seconds"]) == (48, 0)        # 0 turns the automatic check of main off
    write_config("[ci_view]\ngh_main_refresh_seconds = 60\n")
    assert config.load().ci_view["gh_main_refresh_seconds"] == 60                    # a minute is the floor, like the cache ttl


@pytest.mark.parametrize("line", ["ghost_run_hours = 0", "gh_main_refresh_seconds = -1", "gh_main_refresh_seconds = 59",
                                  "gh_main_refresh_seconds = true", 'gh_main_refresh_seconds = "5"'])
def test_bad_ghost_and_main_refresh_values_are_errors(home, write_config, line):
    write_config(f"[ci_view]\n{line}\n")
    with pytest.raises(config.ConfigError, match="ci_view"):
        config.load()
