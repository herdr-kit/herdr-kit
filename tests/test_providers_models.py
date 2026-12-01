# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`model` and `effort` per provider, and the start arguments of an agent asked of its adapter (v0.65.0).

A Codex or Gemini project names its own model (a plain string); the `[defaults]` model and effort, which are Claude's,
never reach it. The Claude paths are pinned by `tests/test_providers_golden.py`; here only what changed is."""

import pytest

from herdr_kit import config, providers, reconcile, restart

CONFIG = '''
{top}
[[session]]
name = "s1"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_one" }}
projects = ["*"]
[[project]]
name = "api"
path = "{home}/api"
agents = ["Dev", "Rev"]
{api}
[[project]]
name = "cx"
path = "{home}/cx"
agent = "codex"
agents = ["One", "Two"]
{cx}
[[project]]
name = "gm"
path = "{home}/gm"
agent = "gemini"
{gm}
'''


@pytest.fixture
def load(home, write_config, fake_herdr):
    def go(top="", api="", cx="", gm=""):
        for n in ("api", "cx", "gm", ".claude_one"):
            (home / n).mkdir(exist_ok=True)
        write_config(CONFIG.format(home=home, top=top, api=api, cx=cx, gm=gm))
        return config.load()
    return go


@pytest.fixture
def errors_of(load):
    def go(**kw):
        with pytest.raises(config.ConfigError) as e:
            load(**kw)
        return e.value.errors
    return go


def started(fake_herdr, cfg, project, display_index=0):
    """The arguments after `--` of the `herdr agent start` call for one agent of `project`."""
    fake_herdr.set({"sessions": {"s1": {"running": True, "workspaces": [], "agents": []}}})
    proj = cfg.project(project)
    name, display = config.pane_agents(proj, len(proj.agents))[display_index]
    reconcile.start_agent("s1", proj, "w1:p1", name, display, cfg=cfg)
    call = [c["args"] for c in fake_herdr.calls() if c["args"][:2] == ["agent", "start"]][-1]
    return call[call.index("--kind") + 1], call[call.index("--") + 1:]


def test_a_codex_project_model_becomes_dash_m(load, fake_herdr):
    cfg = load(cx='model = "gpt-5.2"\nagent_args = ["--sandbox", "read-only"]')
    assert started(fake_herdr, cfg, "cx") == ("codex", ["-m", "gpt-5.2", "--sandbox", "read-only"])
    # the positive control of the order and of the absence: no model, no -m
    cfg = load(cx='agent_args = ["--sandbox", "read-only"]')
    assert started(fake_herdr, cfg, "cx") == ("codex", ["--sandbox", "read-only"])


def test_defaults_model_and_effort_never_reach_a_codex_or_gemini_project(load, fake_herdr):
    cfg = load(top='[defaults]\nmodel = "opus"\neffort = "high"', cx='agent_args = ["--sandbox", "read-only"]')
    assert started(fake_herdr, cfg, "cx")[1] == ["--sandbox", "read-only"]
    assert started(fake_herdr, cfg, "gm")[1] == []
    assert cfg.project("cx").model_default == (None, None) and cfg.project("gm").model_default == (None, None)
    # the control: the same defaults do reach the Claude project
    assert started(fake_herdr, cfg, "api")[1] == ["--model", "opus", "--effort", "high", "-n", "Dev"]


def test_a_claude_name_is_not_validated_for_codex_and_a_codex_name_is_not_a_claude_name(load, errors_of):
    cfg = load(cx='model = "opus"')                       # a Claude name stays valid at load (0.64.0), and is not passed
    assert cfg.project("cx").model_default == ("opus", None) and config.agent_model(cfg.project("cx"), "One") == []
    got = errors_of(cx='model = "gpt 5"')
    assert len(got) == 1 and got[0].startswith("project 'cx'.model = 'gpt 5'") and "whitespace" in got[0]
    assert errors_of(cx='model = ""')                                                  # empty is refused
    assert errors_of(cx='model = 5')                                                   # so is a non-string
    # the control: a Codex name on a Claude project is the unchanged Claude error
    assert errors_of(api='model = "gpt-5"') == [
        "project 'api'.model = 'gpt-5': use opus, sonnet, haiku, fable or a full id starting with claude-"]


def test_effort_on_codex_is_accepted_by_the_config_and_not_mapped(load, fake_herdr, errors_of):
    cfg = load(cx='model = "gpt-5.2"\neffort = "high"\nagent_args = ["--sandbox", "read-only"]')
    assert cfg.project("cx").model_default == ("gpt-5.2", "high")       # kept, for the doctor row of the unmapped effort
    assert started(fake_herdr, cfg, "cx")[1] == ["-m", "gpt-5.2", "--sandbox", "read-only"]      # no -c, no --effort
    assert load(cx='effort = "turbo"').project("cx").model_default == (None, "turbo")           # never a config error
    # the control: the same word is a config error on a Claude project
    assert errors_of(api='effort = "turbo"') == ["project 'api'.effort = 'turbo': use low, medium, high, xhigh, max"]


@pytest.mark.parametrize("args", [["-m", "x"], ["--model", "x"], ["--model=x"], ["-m=x"]])
def test_model_and_dash_m_in_agent_args_conflict_for_codex(load, errors_of, args):
    flag = "-m" if args[0].startswith("-m") else "--model"
    got = errors_of(cx=f'model = "gpt-5"\nagent_args = {args!r}'.replace("'", '"'))
    assert got == [f"project 'cx': model is set and agent_args has {flag}; use one of them"]


def test_model_and_dash_m_conflict_controls(load, errors_of):
    load(cx='model = "gpt-5"\nagent_args = ["--sandbox", "read-only"]')           # other arguments: fine
    load(cx='agent_args = ["-m", "gpt-5"]')                                       # no model set: fine
    # a per-agent model counts as set
    got = errors_of(cx='models = { One = { model = "gpt-5" } }\nagent_args = ["-m", "gpt-4"]')
    assert got == ["project 'cx': model is set and agent_args has -m; use one of them"]
    # effort has no flag for Codex: nothing to conflict with
    load(cx='effort = "high"\nagent_args = ["--effort", "high"]')
    # Claude: unchanged text
    assert errors_of(api='model = "opus"\nagent_args = ["--model=sonnet"]') == [
        "project 'api': model is set and agent_args has --model; use one of them"]


def test_per_agent_models_of_a_codex_project(load, fake_herdr, errors_of):
    cfg = load(cx='model = "gpt-5"\nmodels = { Two = { model = "gpt-5.2" } }')
    assert started(fake_herdr, cfg, "cx", 0)[1] == ["-m", "gpt-5"]
    assert started(fake_herdr, cfg, "cx", 1)[1] == ["-m", "gpt-5.2"]
    assert errors_of(cx='models = { Nobody = { model = "gpt-5" } }')
    got = errors_of(cx='models = { One = { model = "gpt 5" } }')
    assert got and got[0].startswith("project 'cx'.models.One.model = 'gpt 5'")


def test_gemini_gets_dash_m_and_no_effort(load, fake_herdr):
    cfg = load(gm='model = "gemini-3-pro"\neffort = "high"\nagent_args = ["--yolo"]')
    assert started(fake_herdr, cfg, "gm") == ("gemini", ["-m", "gemini-3-pro", "--yolo"])
    assert config.agent_model(cfg.project("gm"), "gm") == ["-m", "gemini-3-pro"]


def test_agent_model_asks_the_adapter_of_the_kind(load):
    cfg = load(api='model = "opus"\neffort = "low"', cx='model = "gpt-5"')
    assert config.agent_model(cfg.project("api"), "Dev") == ["--model", "opus", "--effort", "low"]
    assert config.agent_model(cfg.project("cx"), "One") == ["-m", "gpt-5"]
    other = config.Project("o", "/x", ["o"], "opencode", [])
    other.model_default = ("m", "high")
    assert config.agent_model(other, "o") == []                      # a kind with no adapter: nothing


def test_claude_start_args_are_byte_for_byte(load, monkeypatch):
    cfg = load(api='model = "opus"')
    proj = cfg.project("api")
    calls = []
    with monkeypatch.context() as m:
        m.setattr(type(providers.get("claude")), "start_args", lambda self, p, d: calls.append((p.name, d)) or ["sentinel"])
        assert reconcile.agent_command(proj, "Dev") == ["sentinel"] and calls == [("api", "Dev")]
    assert reconcile.agent_command(proj, "Dev") == ["--model", "opus", "-n", "Dev"]      # the control: the real method


def test_rules_flags_ask_has_rules_not_the_string(load, monkeypatch):
    cfg = load()
    cfg.rules = {"x": 1}
    seen = []
    from herdr_kit.rules import launch
    monkeypatch.setattr(launch, "flags_for", lambda *a, **k: seen.append(1) or ["--rules"])
    monkeypatch.setattr(type(providers.get("codex")), "has_rules", True)
    assert reconcile._rules_flags(cfg, cfg.project("cx"), "s1") == ["--rules"]             # the flag, not the name, decides
    monkeypatch.setattr(type(providers.get("claude")), "has_rules", False)
    assert reconcile._rules_flags(cfg, cfg.project("api"), "s1") == []
    assert len(seen) == 1


def test_restart_pins_flags_by_the_adapter_not_the_string(load, monkeypatch):
    cfg = load(api='model = "opus"\nagent_args = ["--permission-mode=plan"]',
               cx='model = "gpt-5"\nagent_args = ["--sandbox=read-only"]')
    assert restart.configured_args(cfg, "s1", "dev") == ["--permission-mode=plan", "--model", "opus"]
    # Codex pins no agent_args but its model is a configured argument like any other
    assert restart.configured_args(cfg, "s1", "one") == ["-m", "gpt-5"]
    monkeypatch.setattr(type(providers.get("claude")), "pins_agent_args", False)
    assert restart.configured_args(cfg, "s1", "dev") == ["--model", "opus"]                # only the model flags
    monkeypatch.setattr(type(providers.get("codex")), "pins_agent_args", True)
    assert restart.configured_args(cfg, "s1", "one") == ["--sandbox=read-only", "-m", "gpt-5"]   # the flag, not the name


def test_a_placeholder_project_of_a_non_claude_default_agent_takes_no_defaults_model(home, write_config):
    base = '[defaults]\nagent = "{agent}"\nmodel = "opus"\neffort = "high"\n'
    write_config(base.format(agent="codex"))
    cfg = config.load()
    proj = config.placeholder_project(cfg, "Some Folder")
    assert cfg.model_default == ("opus", "high")                       # the defaults are loaded, they are Claude's
    assert proj.model_default == (None, None) and proj.agent == "codex"
    assert providers.get("codex").start_args(proj, "some-folder") == [] and config.agent_model(proj, "some-folder") == []
    # the positive control: a Claude placeholder still gets them
    write_config(base.format(agent="claude"))
    proj = config.placeholder_project(config.load(), "Some Folder")
    assert proj.model_default == ("opus", "high")
    assert config.agent_model(proj, "some-folder") == ["--model", "opus", "--effort", "high"]
