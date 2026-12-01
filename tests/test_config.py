# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

import pytest

from herdr_kit import config


def test_missing_file_is_valid_default_session(home):
    cfg = config.load()
    assert not cfg.exists
    assert [s.name for s in cfg.sessions] == ["default"]
    assert cfg.sessions[0].implicit
    assert cfg.projects == []
    assert cfg.agent == "claude"


def test_projects_sessions_and_autostart(home, write_config):
    (home / "a").mkdir()
    (home / "b").mkdir()
    write_config('''
[defaults]
agent = "codex"
autostart = ["*"]
[[session]]
name = "work"
alias = "hw"
env = { CLAUDE_CONFIG_DIR = "~/.claude-work" }
projects = ["a"]
[[session]]
name = "play"
autostart = []
[[project]]
name = "a"
path = "~/a"
agents = ["A-Main", "A-Review"]
layout = "split-right"
[[project]]
name = "b"
path = "~/b"
agent = "none"
''')
    cfg = config.load()
    work, play = cfg.sessions
    assert work.env == {"CLAUDE_CONFIG_DIR": str(home / ".claude-work")}
    assert work.projects == ["a"] and work.autostart == {"a"}
    assert play.projects == ["a", "b"] and play.autostart == set()
    a = cfg.project("a")
    assert a.agent == "codex" and a.path == str(home / "a")
    assert config.pane_agents(a, 3) == [("a-main", "A-Main"), ("a-review", "A-Review"), ("a-main-3", "A-Main-3")]
    assert cfg.project("b").agent == "none"


def test_hq_feature_adds_builtin_project_to_every_session(home, write_config):
    write_config('[features]\nhq = true\n[[session]]\nname = "x"\nprojects = []\n')
    cfg = config.load()
    assert cfg.projects[0].name == "hq" and cfg.projects[0].builtin
    assert cfg.sessions[0].projects == ["hq"]
    assert "hq" in cfg.sessions[0].autostart


@pytest.mark.parametrize("snippet, message", [
    ('[[project]]\nname = "Bad Name"\npath = "/"', "lowercase letters"),
    ('[[project]]\nname = "x"\npath = "/nonexistent-dir-xyz"', "does not exist"),
    ('[[project]]\nname = "x"\npath = "/"\n[[project]]\nname = "x"\npath = "/"', "more than once"),
    ('[defaults]\nagent = "chatgpt"', "defaults.agent"),
    ('[[session]]\nname = "s"\nautostart = ["nope"]', "unknown project"),
    ('[[session]]\nname = "a"\nalias = "h"\n[[session]]\nname = "b"\nalias = "h"', "alias 'h'"),
    ('[features]\nfoo = true', "unknown key"),
    ('version = 99', "newer"),
    ('[[project]]\nname = "x"\npath = "/"\nagents = ["9lives"]', "start it with a letter"),
])
def test_validation_errors(home, write_config, snippet, message):
    write_config(snippet)
    with pytest.raises(config.ConfigError) as e:
        config.load()
    assert message in str(e.value)


def test_invalid_toml(home, write_config):
    write_config("[defaults\n")
    with pytest.raises(config.ConfigError, match="invalid TOML"):
        config.load()


@pytest.mark.parametrize("folder, name", [("My App", "my-app"), ("dieta.io", "dieta-io"), ("2048", "p-2048"), ("API_v2", "api_v2")])
def test_slug(folder, name):
    assert config.slug(folder) == name


MODEL_BASE = '''[defaults]
model = "opus"
[[project]]
name = "x"
path = "/"
agents = ["Main", "Koord"]
'''


def test_agent_model_precedence(home, write_config):
    write_config(MODEL_BASE.replace('agents =', 'model = "sonnet"\neffort = "medium"\n'
                                    'models = { "Koord" = { effort = "low" } }\nagents ='))
    p = config.load().project("x")
    assert config.agent_model(p, "Main") == ["--model", "sonnet", "--effort", "medium"]
    assert config.agent_model(p, "Koord") == ["--model", "sonnet", "--effort", "low"]


def test_agent_model_falls_back_per_value(home, write_config):
    write_config(MODEL_BASE.replace('agents =', 'models = { "Koord" = { model = "haiku" } }\nagents ='))
    p = config.load().project("x")
    assert config.agent_model(p, "Main") == ["--model", "opus"]
    assert config.agent_model(p, "Koord") == ["--model", "haiku"]


def test_hq_model_and_effort(home, write_config):
    write_config('[features]\nhq = true\n[hq]\nmodel = "claude-opus-5-5"\neffort = "high"\n')
    assert config.agent_model(config.load().project("hq"), "HQ") == ["--model", "claude-opus-5-5", "--effort", "high"]


@pytest.mark.parametrize("extra, message", [
    ('model = "gpt"', "model = 'gpt'"),
    ('effort = "ultra"', "effort = 'ultra'"),
    ('models = { "Nope" = { model = "opus" } }', "Nope"),
    ('models = { "Main" = { model = "gpt" } }', "model = 'gpt'"),
    ('models = { "Main" = { speed = "fast" } }', "models.Main"),
    ('models = "opus"', "models"),
])
def test_agent_model_rejects_bad_values(home, write_config, extra, message):
    write_config(MODEL_BASE.replace('agents =', extra + '\nagents ='))
    with pytest.raises(config.ConfigError) as e:
        config.load()
    assert message in str(e.value)


def test_agent_model_conflicts_with_agent_args(home, write_config):
    write_config(MODEL_BASE.replace('agents =', 'model = "sonnet"\nagent_args = ["--model", "opus"]\nagents ='))
    with pytest.raises(config.ConfigError) as e:
        config.load()
    assert "--model" in str(e.value)
    write_config(MODEL_BASE.replace('agents =', 'effort = "low"\nagent_args = ["--effort=high"]\nagents ='))
    with pytest.raises(config.ConfigError) as e:
        config.load()
    assert "--effort" in str(e.value)


def test_agent_model_of_other_kinds_is_their_adapters(home, write_config):
    write_config(MODEL_BASE.replace('agents =', 'agent = "codex"\nmodel = "gpt-5"\neffort = "low"\nagents ='))
    p = config.load().project("x")
    assert config.agent_model(p, "Main") == ["-m", "gpt-5"]           # the effort is not mapped
    write_config(MODEL_BASE.replace('agents =', 'agent = "gemini"\nmodel = "g-2"\nagents ='))
    assert config.agent_model(config.load().project("x"), "Main") == ["-m", "g-2"]
    write_config(MODEL_BASE.replace('agents =', 'agent = "opencode"\nagents ='))
    assert config.agent_model(config.load().project("x"), "Main") == []   # a kind with no adapter: nothing


@pytest.mark.parametrize("kind, extra", [
    ("opencode", 'model = "sonnet"'), ("opencode", 'model = "claude-opus-4-1"'),
    ("opencode", 'models = { "Main" = { model = "opus" } }'),
    ("codex", 'model = "sonnet"'), ("codex", 'models = { "Main" = { model = "claude-sonnet-4" } }'),
    ("gemini", 'model = "haiku"')])
def test_a_claude_model_name_on_another_kind_loads_as_in_0_64_0_and_is_not_passed(home, write_config, kind, extra):
    """0.64.0 accepted a Claude name on any project and ignored it; it must not break `hk`, and a Claude name is not a
    Codex or Gemini one, so it is never passed as `-m` (HQ veto V3)."""
    write_config(MODEL_BASE.replace('agents =', f'agent = "{kind}"\n' + extra + '\nagents ='))
    assert config.agent_model(config.load().project("x"), "Main") == []


@pytest.mark.parametrize("extra", ['model = "m"', 'models = { "Main" = { model = "m" } }', 'model = "gpt-5"'])
def test_a_model_that_is_no_claude_name_on_a_kind_with_no_model_flag_is_the_0_64_0_error(home, write_config, extra):
    write_config(MODEL_BASE.replace('agents =', 'agent = "opencode"\n' + extra + '\nagents ='))
    with pytest.raises(config.ConfigError) as e:
        config.load()
    assert "use opus, sonnet, haiku, fable or a full id starting with claude-" in str(e.value)
    assert "no model flag" not in str(e.value)


def test_a_model_that_is_no_claude_name_on_codex_and_gemini_is_passed_as_dash_m(home, write_config):
    for kind, name in (("codex", "gpt-5"), ("gemini", "g-2")):
        write_config(MODEL_BASE.replace('agents =', f'agent = "{kind}"\nmodel = "{name}"\nagents ='))
        assert config.agent_model(config.load().project("x"), "Main") == ["-m", name]


def test_a_claude_model_name_with_dash_m_in_agent_args_is_no_conflict_on_codex(home, write_config):
    write_config(MODEL_BASE.replace('agents =', 'agent = "codex"\nmodel = "sonnet"\nagent_args = ["-m", "gpt-5"]\nagents ='))
    assert config.agent_model(config.load().project("x"), "Main") == []         # nothing is passed, so nothing collides


def test_project_pair_applies_to_clones_and_models_still_override(home, write_config):
    write_config('''[defaults]
effort = "medium"
[[project]]
name = "x"
path = "/"
layout = "split-right"
agents = ["X"]
model = "sonnet"
models = { "X" = { effort = "low" } }
''')
    cfg = config.load()
    p = cfg.project("x")
    assert config.agent_model(p, "X") == ["--model", "sonnet", "--effort", "low"]
    assert config.agent_model(p, "X-2") == ["--model", "sonnet", "--effort", "medium"]   # the clone: project pair + defaults
    assert config.agent_model(p, "Whatever") == ["--model", "sonnet", "--effort", "medium"]


def test_a_placeholder_project_gets_the_defaults_pair(home, write_config):
    write_config('[defaults]\nmodel = "opus"\neffort = "high"\n')
    cfg = config.load()
    p = config.placeholder_project(cfg, "Some Folder")
    assert (p.name, p.agents) == ("Some Folder", ["some-folder"])
    assert config.agent_model(p, "some-folder") == ["--model", "opus", "--effort", "high"]
    write_config("")
    assert config.agent_model(config.placeholder_project(config.load(), "Z"), "z") == []


def test_hq_specialists_and_knowledge_validation(home, write_config):
    write_config('[hq]\nspecialists = { platform = "op", legal = "grc" }\n'
                 'knowledge = [{ name = "kb", how = "hk-kb search <words>" }]\n')
    assert config.load().hq == {"specialists": {"platform": "op", "legal": "grc"},
                                "knowledge": [{"name": "kb", "how": "hk-kb search <words>"}]}
    write_config('[hq]\nspecialists = { legal = 3 }\n')
    with pytest.raises(config.ConfigError, match=r"hq\.specialists\.legal"):
        config.load()
    write_config('[hq]\nknowledge = [{ name = "kb" }]\n')
    with pytest.raises(config.ConfigError, match=r"hq\.knowledge\[0\]"):
        config.load()
    write_config('[defaults]\nagent = "claude"\n')
    assert config.load().hq == {"specialists": {}, "knowledge": []}


def test_inbox_idle_nudge_defaults_to_15_minutes_and_loads(home, write_config):
    write_config("")
    assert config.load(check_paths=False).inbox == {"idle_nudge_minutes": 15}
    write_config("[inbox]\nidle_nudge_minutes = 0\n")
    assert config.load(check_paths=False).inbox["idle_nudge_minutes"] == 0


@pytest.mark.parametrize("body", ['idle_nudge_minutes = -1', 'idle_nudge_minutes = "15"', 'idle_nudge_minutes = true',
                                  'bogus = 1'])
def test_inbox_table_rejects_bad_values(home, write_config, body):
    write_config(f"[inbox]\n{body}\n")
    with pytest.raises(config.ConfigError):
        config.load(check_paths=False)
