# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""[switch]: when the daemon moves a session to another Claude profile (hk switch)."""
import pytest

from herdr_kit import config, keys

SESSIONS = '''
[[session]]
name = "one"
projects = []
[[session]]
name = "two"
projects = []
'''


def test_defaults_without_the_table(home, write_config):
    write_config(SESSIONS)
    assert config.load().switch == {
        "enabled": False, "mode": "report", "at": 99, "target_max": 95, "min_headroom": 20, "sessions": [],
        "candidates": [], "cooldown_minutes": 60, "max_switches_per_day": 2, "probe_minutes": 3, "retries": 2,
        "trigger_max_age_minutes": 20}


def test_values_are_read(home, write_config):
    write_config(SESSIONS + '[switch]\nenabled = true\nmode = "act"\nat = 97\ncandidates = ["two", "one"]\n')
    s = config.load().switch
    assert (s["enabled"], s["mode"], s["at"], s["candidates"]) == (True, "act", 97, ["two", "one"])


@pytest.mark.parametrize("line, msg", [
    ('enabled = "yes"', "switch.enabled"),
    ('mode = "auto"', "switch.mode"),
    ("at = 0", "switch.at"),
    ("target_max = 101", "switch.target_max"),
    ("min_headroom = true", "switch.min_headroom"),
    ("cooldown_minutes = 0", "switch.cooldown_minutes"),
    ("max_switches_per_day = -1", "switch.max_switches_per_day"),
    ('sessions = ["nope"]', "switch.sessions"),
    ('candidates = "two"', "switch.candidates"),
    ("color = 1", "unknown key"),
])
def test_bad_values_are_config_errors(home, write_config, line, msg):
    write_config(SESSIONS + f"[switch]\n{line}\n")
    with pytest.raises(config.ConfigError) as e:
        config.load()
    assert any(msg in x for x in e.value.errors), e.value.errors


def test_switch_is_the_users_own(home):
    """Only the user's own file may turn on a daemon action on whole sessions (not a project's .herdr/)."""
    assert keys.classify("switch")[0] == "user" and keys.classify("switch.enabled")[0] == "user"
