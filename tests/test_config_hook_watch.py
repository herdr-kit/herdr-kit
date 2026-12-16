# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""[hook_watch]: the daemon reports hooks that were cancelled on timeout (config table)."""
from pathlib import Path

import pytest

from herdr_kit import config

DEFAULTS = {"enabled": False, "events": ["PreToolUse"], "cooldown_minutes": 30, "notify": "hq"}


def load(table):
    errors = []
    return config.load_hook_watch({"hook_watch": table} if table is not None else {}, errors), errors


def test_defaults_without_the_table():
    assert load(None) == (DEFAULTS, [])
    assert config.hook_watch_defaults() == DEFAULTS


def test_every_key_is_read():
    table = {"enabled": True, "events": ["PreToolUse", "UserPromptSubmit"], "cooldown_minutes": 10, "notify": ""}
    assert load(table) == (table, [])


@pytest.mark.parametrize("key, value", [("enabled", "yes"), ("cooldown_minutes", 0), ("cooldown_minutes", True),
                                        ("events", "PreToolUse"), ("events", ["a b"]), ("events", []),
                                        ("notify", "s/hq"), ("notify", 3)])
def test_a_wrong_value_is_one_error_and_keeps_the_default(key, value):
    out, errors = load({key: value})
    assert len(errors) == 1 and f"hook_watch.{key}" in errors[0]
    assert out[key] == DEFAULTS[key]


def test_an_unknown_key_and_a_wrong_table_are_errors():
    assert "unknown key(s) every" in load({"every": 1})[1][0]
    assert load([1])[1] == ["[hook_watch]: use a table"]


def test_the_loaded_config_carries_the_table(tmp_path, home):
    path = tmp_path / "config.toml"
    path.write_text(f'[hook_watch]\nenabled = true\nnotify = "ops"\n[[project]]\nname = "x"\npath = "{home}"\n')
    cfg = config.load(path, check_paths=False)
    assert cfg.hook_watch == {**DEFAULTS, "enabled": True, "notify": "ops"}


def test_every_key_has_a_trust_level():
    table = (Path(__file__).resolve().parents[1] / "docs" / "reference" / "trust-levels.md").read_text(encoding="utf-8")
    for key in ("hook_watch", *(f"hook_watch.{k}" for k in DEFAULTS)):
        assert f"| `{key}` | user | never |" in table, key
