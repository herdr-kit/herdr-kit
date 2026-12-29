# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT
# ruff: noqa: F811  (the `env` fixture is imported, then named as an argument)

"""`[compact] providers`, the `providers` filter of a `[[compact.rule]]`, and `providers.enabled` / `acts` / `home_of`
(v0.66.0). The key and the filter are validated and ready; nothing in the daemon walks a non-Claude agent in this release."""
import dataclasses
import json
from types import SimpleNamespace

import pytest
from fakes.compact_env import T0, env  # noqa: F401  (the fixture)
from fakes.golden_tools import normalise
from test_layers import V1_FIXTURES, V1_SHAPES, cfgdir, english, load_v1_shape, portable, with_default_changes  # noqa: F401
from test_providers0660_golden import GOLDENS, prompt_calls, run

from herdr_kit import compact, config, keys, providers


def compact_of(**raw):
    errors = []
    st = config.load_compact({"compact": raw}, errors)
    return st, errors


# --- the key ----------------------------------------------------------------------------------------------------

FIELDS = {
    config.Config: ["path", "exists", "tab_label", "agent", "agent_args", "features", "notifications", "update", "shell",
                    "hq_dir", "sessions", "projects", "profiles", "pools", "plugins", "custom_plugins", "warnings", "context",
                    "ci_view", "compact", "activate", "restart", "handoff", "ui", "priorities", "doctor", "lanes", "release",
                    "dialogs", "spawn_policy", "msg_policy", "inbox", "idle_watch", "repo_hygiene", "alarm_bridge", "hook_watch", "switch", "placement", "hq",
                    "model_default", "watches", "watch_enabled", "rules", "rules_refresh_minutes", "all_sessions", "hq_listed"],
    config.Project: ["name", "path", "agents", "agent", "agent_args", "layout", "tabs", "builtin", "start_prompts", "priorities",
                     "roles", "sessions", "models", "model_default", "coordinates", "profile", "placement_pool"],
    config.Profile: ["name", "pool", "env", "implicit", "providers", "kinds"],
}


@pytest.mark.parametrize("name", sorted(V1_SHAPES))
def test_providers_defaults_to_claude_and_old_config_loads_the_same(cfgdir, write_config, home, name):
    got = portable(load_v1_shape(cfgdir, write_config, V1_SHAPES[name], config.load), home)
    assert got["compact"]["providers"] == ["claude"]
    want = english(with_default_changes(json.loads(V1_FIXTURES.read_text())[name]["effective"]["compact"]))
    # every other compact value is what the old release gave (the other keys added since are test_layers' ADDED_KEYS)
    for k in want:
        assert got["compact"][k] == want[k], k
    added = {"continue_after_compact", "continue_template", "first_turn_base", "focus_idle_minutes",
             "restart_min_idle_minutes", "providers"}
    assert set(got["compact"]) - set(want) == added - set(want)


def test_the_golden_compact_section_gains_only_providers(home, write_config):
    write_config('[compact]\nenabled = true\nsoft_threshold = 300000\n'
                 '[[compact.rule]]\nagents = ["reviewer"]\nsoft_threshold = 200000\nallow_clear = false\n')
    cfg = config.load(check_paths=False)
    old = {k: v for k, v in cfg.compact.items() if k != "providers"}
    assert cfg.compact["providers"] == ["claude"] and cfg.compact["rules"] == [
        {"agents": ["reviewer"], "soft_threshold": 200000, "allow_clear": False}]
    assert set(cfg.compact) - set(old) == {"providers"}
    assert {k: normalise(v, home) for k, v in cfg.compact.items() if k in GOLDENS["compact:section"]} == GOLDENS["compact:section"]
    for cls, names in FIELDS.items():
        assert [f.name for f in dataclasses.fields(cls)] == names, cls.__name__


def test_the_default_list_is_not_shared_between_loads():
    st, _ = compact_of()
    st["providers"].append("codex")
    assert compact_of()[0]["providers"] == ["claude"] and config.COMPACT_GLOBAL["providers"] == ["claude"]


@pytest.mark.parametrize("value", ["codex", ["gpt"], ["codex", "codex"], [1]])
def test_providers_errors(value):
    st, errors = compact_of(providers=value)
    assert errors == [f"[compact].providers = {value!r}: use a list of claude, codex, gemini"]


@pytest.mark.parametrize("value", [[], ["claude"], ["codex"], ["claude", "codex", "gemini"], ["gemini", "claude"]])
def test_providers_valid(value):
    st, errors = compact_of(providers=value)
    assert errors == [] and st["providers"] == value       # as written: `claude` is always on, listed or not


def test_a_rule_providers_error_names_the_rule():
    st, errors = compact_of(rule=[{"agents": ["*"], "providers": ["gpt"]}, {"providers": ["codex"]}])
    assert errors == ["compact.rule[0].providers = ['gpt']: use a list of claude, codex, gemini"]


def test_the_key_is_not_a_rule_setting():
    """`providers` filters a rule, it is no setting a rule changes: the effective rule has no such key."""
    st, errors = compact_of(rule=[{"providers": ["codex"], "soft_threshold": 500000}])
    assert errors == [] and "providers" not in compact.rule_for(st, "s1", "reviewer", kind="codex")


# --- the rule filter --------------------------------------------------------------------------------------------

def test_a_rule_without_providers_is_claude_only():
    st, errors = compact_of(rule=[{"agents": ["*"], "soft_threshold": 500000}])
    assert errors == []
    assert compact.rule_for(st, "s1", "reviewer", kind="claude")["soft"] == 500000          # positive control
    assert compact.rule_for(st, "s1", "reviewer", kind="codex")["soft"] == config.threshold("60%", 1_000_000)
    assert compact.rule_for(st, "s1", "reviewer", kind="gemini")["soft_threshold"] == "60%"


def test_a_rule_with_providers_codex_reaches_codex_only():
    st, errors = compact_of(rule=[{"agents": ["*"], "providers": ["codex"], "soft_threshold": 500000}])
    assert errors == []
    assert compact.rule_for(st, "s1", "reviewer", kind="codex")["soft"] == 500000
    assert compact.rule_for(st, "s1", "reviewer", kind="claude")["soft"] == 600000          # not Claude: it is not listed
    assert compact.rule_for(st, "s1", "reviewer", kind="gemini")["soft"] == 600000


def test_a_rule_with_both_providers_reaches_both_in_order():
    st, _ = compact_of(rule=[{"soft_threshold": 400000}, {"providers": ["claude", "codex"], "soft_threshold": 500000,
                                                         "allow_clear": False}])
    claude, codex = (compact.rule_for(st, "s1", "reviewer", kind=k) for k in ("claude", "codex"))
    assert claude["soft"] == 500000 and claude["allow_clear"] is False       # both rules apply to Claude, the later wins
    assert codex["soft"] == 500000 and codex["allow_clear"] is False and not st["rules"][0].get("providers")


def test_rule_for_default_kind_is_claude_so_old_calls_are_unchanged():
    st, _ = compact_of(rule=[{"agents": ["rev*"], "soft_threshold": 500000}, {"sessions": ["s9"], "allow_clear": False},
                             {"providers": ["codex"], "min_idle_seconds": 9}])
    assert compact.rule_for(st, "s1", "reviewer") == compact.rule_for(st, "s1", "reviewer", kind="claude")
    assert compact.rule_for(st, "s1", "reviewer")["soft"] == 500000 and compact.rule_for(st, "s1", "reviewer")["min_idle_seconds"] == 120
    assert compact.rule_for(st, "s9", "api-main")["allow_clear"] is False and compact.rule_for(st, "s1", "api-main")["allow_clear"]


# --- enabled, acts, home_of -------------------------------------------------------------------------------------

def cfg_with(*kinds):
    return SimpleNamespace(compact={"providers": list(kinds)})


def test_enabled_and_acts(monkeypatch):
    for cfg in (cfg_with(), cfg_with("claude"), cfg_with("codex")):
        assert providers.enabled(cfg, "claude") is True                    # always on, listed or not
    assert providers.enabled(cfg_with(), "codex") is False and providers.enabled(cfg_with("claude"), "codex") is False
    assert providers.enabled(cfg_with("codex"), "codex") is True and providers.enabled(cfg_with("codex"), "gemini") is False
    assert providers.enabled(SimpleNamespace(compact={}), "codex") is False and providers.enabled(SimpleNamespace(compact={}), "claude")
    # `acts` also needs the capability the adapter declares; the real Codex adapter declares `run` only
    assert providers.acts(cfg_with("codex"), "codex", "run") is True
    assert providers.acts(cfg_with("codex"), "codex", "compact") is False
    assert providers.acts(cfg_with("claude"), "codex", "run") is False
    # patch the class: a patch on the instance is restored as an instance attribute and shadows later class patches
    monkeypatch.setattr(type(providers.get("codex")), "declared", frozenset({"run", "compact"}))
    assert providers.acts(cfg_with("codex"), "codex", "compact") is True        # listed and declared
    assert providers.acts(cfg_with(), "codex", "compact") is False              # declared but not listed
    assert providers.acts(cfg_with("codex"), "gemini", "compact") is False      # listed kind is another one
    assert providers.acts(cfg_with(), "claude", "compact") is True              # Claude declares it


def test_a_listed_codex_agent_is_still_not_walked(env, home):
    cfg = env.config(providers=["claude", "codex"])
    assert cfg.compact["providers"] == ["claude", "codex"]
    env.agent(status="idle", ctx=350_000)
    state = env.fake.state()
    state["sessions"]["s1"]["agents"].append({"name": "sandbox", "agent": "codex", "pane_id": "w1:p2", "workspace_id": "w1",
                                              "agent_status": "idle", "state_change_seq": 1, "focused": False,
                                              "agent_session": {"value": "sid-codex"}})
    env.fake.set(state)
    rows = [run(cfg, T0), run(cfg, T0 + 61)]
    assert {"rows": normalise(rows, home), "prompts": normalise(prompt_calls(env), home)} == GOLDENS["compact:codex-not-walked"]
    assert {c[1][2] for c in prompt_calls(env)} == {"reviewer"}                  # positive control: the Claude agent is asked


def test_a_codex_rule_with_the_daemon_changes_nothing_for_codex(env, home):
    """A rule for Codex (a low threshold) next to `providers = ["claude", "codex"]`: the daemon still walks no Codex agent,
    types nothing into its pane, and the rule does not reach the Claude agent (its rows are the golden's)."""
    cfg = env.config(providers=["claude", "codex"],
                     extra='[[compact.rule]]\nagents = ["*"]\nproviders = ["codex"]\nsoft_threshold = 100000')
    assert cfg.compact["providers"] == ["claude", "codex"]
    assert cfg.compact["rules"] == [{"agents": ["*"], "providers": ["codex"], "soft_threshold": 100000}]
    env.agent(status="idle", ctx=350_000)
    state = env.fake.state()
    state["sessions"]["s1"]["agents"].append({"name": "sandbox", "agent": "codex", "pane_id": "w1:p2", "workspace_id": "w1",
                                              "agent_status": "idle", "state_change_seq": 1, "focused": False,
                                              "agent_session": {"value": "sid-codex"}})
    env.fake.set(state)
    rows = [run(cfg, T0), run(cfg, T0 + 61)]
    assert {"rows": normalise(rows, home), "prompts": normalise(prompt_calls(env), home)} == GOLDENS["compact:codex-not-walked"]
    assert {c[1][2] for c in prompt_calls(env)} == {"reviewer"}                 # no prompt reaches the Codex pane (sandbox)
    assert [r["agent"] for tick in rows for r in tick] == ["reviewer", "reviewer"]


def with_codex_agent(env):
    state = env.fake.state()
    state["sessions"]["s1"]["agents"].append({"name": "sandbox", "agent": "codex", "pane_id": "w1:p2", "workspace_id": "w1",
                                              "agent_status": "idle", "state_change_seq": 1, "focused": False,
                                              "agent_session": {"value": "sid-codex"}})
    env.fake.set(state)


CODEX_RULE = '[[compact.rule]]\nagents = ["*"]\nproviders = ["codex"]\nsoft_threshold = 100000'
CLAUDE_RULE = CODEX_RULE.replace('["codex"]', '["claude"]')


def test_a_codex_rule_does_not_reach_a_claude_agent_below_the_default_soft_limit(env, home):
    """The Claude agent sits at 200k: above the Codex rule's soft limit (100k), below the daemon's (300k). It stays
    unprompted while the rule names only Codex; the same rule scoped to Claude does prompt it (the control)."""
    cfg = env.config(providers=["claude", "codex"], extra=CODEX_RULE)
    env.agent(status="idle", ctx=200_000)
    with_codex_agent(env)
    rows = [run(cfg, T0), run(cfg, T0 + 61)]
    assert prompt_calls(env) == []                                          # neither the Claude agent nor the Codex pane
    assert [(r["agent"], r["action"]) for tick in rows for r in tick] == [("reviewer", "none")] * 2
    # control: the same low soft limit, scoped to Claude, does reach the Claude agent at 200k
    cfg = env.config(providers=["claude", "codex"], extra=CLAUDE_RULE)
    env.agent(status="idle", ctx=200_000)
    with_codex_agent(env)
    rows = [run(cfg, T0), run(cfg, T0 + 61)]
    assert {c[1][2] for c in prompt_calls(env)} == {"reviewer"}               # the Claude agent is asked ...
    assert "sandbox" not in {c[1][2] for c in prompt_calls(env)}               # ... and the Codex pane is not
    assert any(r["action"] == "prepare" for tick in rows for r in tick)


HOMES = '''
[[profile]]
name = "work"
env = { CLAUDE_CONFIG_DIR = "/home/user/.claude-work", CODEX_HOME = "/home/user/.codex-work" }
[[session]]
name = "s-profile"
profile = "work"
[[session]]
name = "s-own"
profile = "work"
env = { CODEX_HOME = "/home/user/.codex-s-own" }
[[session]]
name = "s-bare"
env = { CLAUDE_CONFIG_DIR = "/home/user/.claude-bare" }
[[project]]
name = "sandbox"
path = "/home/user/sandbox"
agent = "codex"
'''


def test_home_of_follows_session_env_over_profile_env_over_default(home, write_config):
    write_config(HOMES)
    cfg = config.load(check_paths=False)
    by = {s.name: s for s in cfg.sessions}
    assert str(providers.home_of(cfg, by["s-own"], "codex")) == "/home/user/.codex-s-own"        # the session's env
    assert str(providers.home_of(cfg, by["s-profile"], "codex")) == "/home/user/.codex-work"     # the profile's env
    assert providers.home_of(cfg, by["s-bare"], "codex") == home / ".codex"                      # the provider's default
    assert str(providers.home_of(cfg, by["s-own"], "claude")) == "/home/user/.claude-work"       # another kind, same rule
    assert providers.home_of(cfg, by["s-bare"], "none") is None                                  # a kind with no home
    nobody = SimpleNamespace(profile=lambda name: None)
    assert str(providers.home_of(nobody, by["s-own"], "codex")) == "/home/user/.codex-s-own"     # no profile: session env
    bare = SimpleNamespace(profile="gone", env={})
    assert providers.home_of(nobody, bare, "codex") == home / ".codex"                           # no profile, no env: the default


# --- classes ----------------------------------------------------------------------------------------------------

def test_key_classes():
    assert keys.classify("compact.providers")[0] == "daemon"
    assert keys.classify("compact.rule.providers")[0] == "daemon"
    assert keys.classify("compact.enabled")[0] == "daemon"       # positive control: the section's class
