# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""[lanes] lock_dir, held_env, owner_env: where the heavy-lane lock lives and which variables name its holder."""
import os

from herdr_kit import config


def test_lock_dir_default_is_under_state_dir():
    got = config.load_lanes({}, [])
    assert got["lock_dir"] == str(config.state_dir() / "lanes")
    assert got["held_env"] == [] and got["owner_env"] == []


def test_protect_defaults_to_the_lock_owner_file():
    got = config.load_lanes({"lanes": {"lock_dir": "/x/lanes"}}, [])
    assert got["lock_dir"] == "/x/lanes"
    assert got["protect"] == ["/x/lanes/heavy-lane.lock/owner.json"]
    assert config.load_lanes({}, [])["protect"] == [str(config.state_dir() / "lanes" / "heavy-lane.lock" / "owner.json")]


def test_explicit_protect_wins_and_empty_stays_empty():
    assert config.load_lanes({"lanes": {"lock_dir": "/x", "protect": ["/y/owner.json"]}}, [])["protect"] == [
        "/y/owner.json"]
    assert config.load_lanes({"lanes": {"lock_dir": "/x", "protect": []}}, [])["protect"] == []


def test_lock_dir_expands_home():
    assert config.load_lanes({"lanes": {"lock_dir": "~/lk"}}, [])["lock_dir"] == os.path.expanduser("~/lk")


def test_env_name_lists():
    errors = []
    got = config.load_lanes({"lanes": {"held_env": ["A_B"], "owner_env": ["C_D", "E"]}}, errors)
    assert not errors
    assert got["held_env"] == ["A_B"] and got["owner_env"] == ["C_D", "E"]


def test_bad_env_names_are_errors():
    for key, value in (("held_env", ["bad name"]), ("owner_env", "X"), ("held_env", [""]), ("owner_env", [1])):
        errors = []
        config.load_lanes({"lanes": {key: value}}, errors)
        assert any(f"lanes.{key}" in e for e in errors), (key, value, errors)


def test_lock_dir_must_be_a_nonempty_string():
    for value in ("", 3, ["x"]):
        errors = []
        config.load_lanes({"lanes": {"lock_dir": value}}, errors)
        assert any("lanes.lock_dir" in e for e in errors), value


# --- stage 2: priority queue and light lane ---------------------------------------------------------------------

def test_stage2_defaults():
    got = config.load_lanes({}, [])
    assert got["priority_prefixes"] == ["promote:"] and got["priority_yield_max_min"] == 45
    assert got["light_slots"] == 2 and got["light_held_env"] == []


def test_stage2_values_load():
    errors = []
    got = config.load_lanes({"lanes": {"priority_prefixes": ["a:", "b:"], "priority_yield_max_min": 0,
                                       "light_slots": 3, "light_held_env": ["X_Y"]}}, errors)
    assert not errors
    assert got["priority_prefixes"] == ["a:", "b:"] and got["priority_yield_max_min"] == 0
    assert got["light_slots"] == 3 and got["light_held_env"] == ["X_Y"]


MESSAGES = {
    "priority_prefixes": "lanes.priority_prefixes: use a list of non-empty strings",
    "priority_yield_max_min": "lanes.priority_yield_max_min: use a whole number of minutes, 0 or more",
    "light_slots": "lanes.light_slots: use a whole number, 1 or more",
    "light_held_env": "lanes.light_held_env: use a list of environment variable names",
}


def test_stage2_bad_values_are_errors_naming_the_key():
    bad = [("light_slots", 0), ("light_slots", -1), ("light_slots", "2"), ("light_slots", True), ("light_slots", 1.5),
           ("priority_yield_max_min", -1), ("priority_yield_max_min", "x"), ("priority_yield_max_min", 1.5),
           ("priority_yield_max_min", True),
           ("priority_prefixes", [""]), ("priority_prefixes", "promote:"), ("priority_prefixes", [1]),
           ("light_held_env", ["1bad"]), ("light_held_env", "X")]
    for key, value in bad:
        errors = []
        got = config.load_lanes({"lanes": {key: value}}, errors)
        assert errors == [MESSAGES[key]], (key, value, errors)
        assert got[key] == config.lanes_defaults()[key]          # the default stays


def test_heavy_patterns_default_empty_and_must_compile():
    errors = []
    assert config.load_lanes({}, errors)["heavy_patterns"] == []
    assert config.load_lanes({"lanes": {"heavy_patterns": [r"sim-test( |$)"]}}, errors)["heavy_patterns"] == [
        r"sim-test( |$)"]
    assert not errors
    for value in ("x", [""], [1], ["("]):
        errors = []
        config.load_lanes({"lanes": {"heavy_patterns": value}}, errors)
        assert any(e.startswith("lanes.heavy_patterns:") for e in errors), (value, errors)
