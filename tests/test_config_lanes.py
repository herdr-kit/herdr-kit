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
