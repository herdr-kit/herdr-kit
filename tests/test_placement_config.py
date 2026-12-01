# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""[placement], project.profile and project.pool (v0.63.0): additive config keys. A config without them reads exactly
as it did in 0.62.2 (the goldens in test_placement_golden.py and the V1 shapes in test_layers.py hold the rest)."""
import pytest

from herdr_kit import config

SESSIONS = """\
[[session]]
name = "sa"
[session.env]
CLAUDE_CONFIG_DIR = "~/.claude-a1"

[[session]]
name = "sb"
[session.env]
CLAUDE_CONFIG_DIR = "~/.claude-b1"
"""

PROJECTS = '[[project]]\nname = "api"\npath = "~/code/api"\nagents = ["API"]\n'

POOLED = """\
[[pool]]
name = "work"

[[profile]]
name = "w"
pool = "work"
[profile.env]
CLAUDE_CONFIG_DIR = "~/.claude-w"

[[session]]
name = "sw"
profile = "w"

[[session]]
name = "sa"
[session.env]
CLAUDE_CONFIG_DIR = "~/.claude-a1"
"""


def project_with(extra):
    return f'[[project]]\nname = "x"\npath = "~/code/api"\n{extra}'


def errors_of():
    with pytest.raises(config.ConfigError) as e:
        config.load(check_paths=False)
    return "\n".join(e.value.errors)


def test_absent_keys_give_the_0_62_2_config(write_config):
    write_config(SESSIONS + PROJECTS + "[switch]\nenabled = false\n")
    cfg = config.load(check_paths=False)
    assert cfg.placement == {"mode": "report", "history_days": 30} == config.PLACEMENT_DEFAULTS
    assert cfg.placement is not config.PLACEMENT_DEFAULTS
    assert all(p.profile is None and p.placement_pool is None for p in cfg.projects)


def test_placement_table_is_read(write_config):
    write_config(SESSIONS + PROJECTS + '[placement]\nmode = "act"\nhistory_days = 7\n')
    assert config.load(check_paths=False).placement == {"mode": "act", "history_days": 7}
    write_config(SESSIONS + PROJECTS + '[placement]\nmode = "off"\n')
    assert config.load(check_paths=False).placement == {"mode": "off", "history_days": 30}


@pytest.mark.parametrize("body, named", [
    ('[placement]\nmode = "now"\n', "placement.mode"),
    ("[placement]\nmode = 1\n", "placement.mode"),
    ("[placement]\nhistory_days = 0\n", "placement.history_days"),
    ("[placement]\nhistory_days = 1.5\n", "placement.history_days"),
    ("[placement]\nhistory_days = true\n", "placement.history_days"),
    ("[placement]\nbogus = 1\n", "[placement]"),
    ("placement = 3\n", "[placement]"),
])
def test_bad_mode_bad_history_days_and_unknown_key_are_config_errors(write_config, body, named):
    # `placement = 3` is a top-level key, so it goes before the first table
    write_config((body if body.startswith("placement =") else "") + SESSIONS + PROJECTS
                 + ("" if body.startswith("placement =") else body))
    text = errors_of()
    assert named in text, text


def test_bad_mode_message_names_the_fix(write_config):
    write_config(SESSIONS + PROJECTS + '[placement]\nmode = "now"\n')
    assert "placement.mode = 'now': use \"off\", \"report\" or \"act\"" in errors_of()


def test_project_profile_must_name_a_profile_and_may_name_an_implicit_one(write_config):
    write_config(SESSIONS + project_with('profile = "nope"\n'))
    text = errors_of()
    assert "project 'x'.profile = 'nope'" in text and "claude-a1" in text and "claude-b1" in text, text
    write_config(SESSIONS + project_with('profile = "claude-b1"\n'))
    cfg = config.load(check_paths=False)
    assert cfg.project("x").profile == "claude-b1" and cfg.project("x").placement_pool is None


def test_project_pool_must_name_a_pool_and_agree_with_the_pinned_profile(write_config):
    write_config(POOLED + project_with('pool = "nope"\n'))
    text = errors_of()
    assert "project 'x'.pool = 'nope'" in text and "work" in text and "default" in text, text
    write_config(POOLED + project_with('profile = "w"\npool = "default"\n'))
    text = errors_of()
    assert "project 'x'" in text and "'w'" in text and "'work'" in text and "'default'" in text, text
    write_config(POOLED + project_with('profile = "w"\npool = "work"\n'))
    cfg = config.load(check_paths=False)
    assert cfg.project("x").placement_pool == "work" and cfg.project("x").profile == "w"
    write_config(POOLED + project_with('pool = "work"\n'))
    cfg = config.load(check_paths=False)
    assert cfg.project("x").placement_pool == "work" and cfg.project("x").profile is None


@pytest.mark.parametrize("line", ["profile = 3\n", "profile = true\n", "pool = 3\n", 'pool = ["work"]\n', 'profile = ""\n'])
def test_profile_and_pool_must_be_strings(write_config, line):
    write_config(POOLED + project_with(line))
    key = line.split(" ")[0]
    assert f"project 'x'.{key}" in errors_of()


def test_built_in_coordinators_have_no_pin_and_no_placement_pool(write_config):
    write_config("[features]\nhq = true\n" + POOLED + PROJECTS)
    cfg = config.load(check_paths=False)
    coordinators = [p for p in cfg.projects if p.builtin]
    assert coordinators and all(p.profile is None and p.placement_pool is None for p in coordinators)
