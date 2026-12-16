# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`[[profile]] providers`: kinds, homes and a profile without Claude (the providers design,
"Provider homes and the `providers` field"; plan Rulings 4 and 8: a list restricts only when written)."""

import dataclasses
import json
import os

import pytest

from herdr_kit import cli, config, doctor, keys, layers, map as map_mod, providers, spend, switch, usage
import test_layers
import test_placement_config


def load():
    return config.load(check_paths=False)


def errors_of():
    with pytest.raises(config.ConfigError) as e:
        load()
    return "\n".join(e.value.errors)


@pytest.fixture
def cfgdir(home, monkeypatch):
    monkeypatch.delenv("HERDR_KIT_MACHINE_CONFIG", raising=False)
    d = home / ".config" / "herdr-kit"
    d.mkdir(parents=True, exist_ok=True)
    return d


# --- kinds ----------------------------------------------------------------------------------------------------

def test_absent_providers_means_claude_plus_the_home_variables_in_the_env(write_config):
    write_config('''
[[profile]]
name = "w"
env = { CLAUDE_CONFIG_DIR = "~/.claude-w", CODEX_HOME = "~/.codex_w" }
[[profile]]
name = "plain"
env = { CLAUDE_CONFIG_DIR = "~/.claude-p" }
[[session]]
name = "sw"
profile = "w"
[[session]]
name = "sp"
profile = "plain"
[[session]]
name = "si"
env = { CLAUDE_CONFIG_DIR = "~/.claude-i", CODEX_HOME = "~/.codex_i" }
[[session]]
name = "sn"
env = { CLAUDE_CONFIG_DIR = "~/.claude-n" }
''')
    cfg = load()
    assert cfg.profile("w").providers is None and cfg.profile("w").kinds == ("claude", "codex")
    assert cfg.profile("plain").kinds == ("claude",) and cfg.profile("plain").providers is None
    # an implicit profile has no env of its own: it learns the kind from its session's env (the 0.61.0 wizard)
    assert cfg.profile("claude-i").implicit and cfg.profile("claude-i").kinds == ("claude", "codex")
    assert cfg.profile("claude-n").kinds == ("claude",)


def test_a_session_env_adds_a_kind_to_an_explicit_profile_without_a_list(write_config):
    write_config('[[profile]]\nname = "w"\n[[session]]\nname = "s"\nprofile = "w"\nenv = { CODEX_HOME = "~/.codex_s" }\n')
    assert load().profile("w").kinds == ("claude", "codex")


def test_a_stray_home_variable_adds_its_provider(write_config):
    write_config('[[profile]]\nname = "w"\nenv = { GEMINI_CLI_HOME = "~/gh" }\n[[session]]\nname = "s"\nprofile = "w"\n')
    prof = load().profile("w")
    assert prof.kinds == ("claude", "gemini") and prof.providers is None


def test_explicit_providers_are_exactly_those(write_config):
    write_config('''
[[profile]]
name = "cx"
providers = ["codex"]
env = { CODEX_HOME = "~/.codex_cx", GEMINI_CLI_HOME = "~/stray" }
[[profile]]
name = "both"
providers = ["claude", "codex"]
env = { CLAUDE_CONFIG_DIR = "~/.claude-b1" }
[[session]]
name = "scx"
profile = "cx"
[[session]]
name = "sb"
profile = "both"
''')
    cfg = load()
    cx, both = cfg.profile("cx"), cfg.profile("both")
    assert cx.providers == ("codex",) and cx.kinds == ("codex",)         # the stray gemini variable does not count
    assert cx.has_claude is False and cx.accepts("claude") is False and cx.accepts("codex") is True
    assert both.providers == ("claude", "codex") and both.kinds == ("claude", "codex")
    assert both.has_claude and both.accepts("claude") and not both.accepts("gemini")
    assert config.Profile("p").has_claude                                 # the positive control of has_claude


@pytest.mark.parametrize("agent", ["claude", "codex", "gemini", "opencode", "aider", "none"])
def test_accepts_is_true_for_every_kind_without_an_explicit_list(write_config, agent):
    write_config('[[profile]]\nname = "w"\n[[session]]\nname = "s"\nprofile = "w"\n')
    prof = load().profile("w")
    assert prof.providers is None and prof.accepts(agent) is True
    assert config.Profile("x", providers=("codex",)).accepts(agent) is (agent == "codex")      # the control: a list does restrict


# --- the loader's errors ----------------------------------------------------------------------------------------

@pytest.mark.parametrize("value, env, text", [
    ("[]", "", "profile 'x'.providers"),
    ('"codex"', "", "profile 'x'.providers"),
    ('["codex", "codex"]', "", "profile 'x'.providers"),
    ('["gpt"]', "", "profile 'x'.providers"),
    ("[1]", "", "profile 'x'.providers"),
    ('["codex"]', 'env = { CLAUDE_CONFIG_DIR = "~/.claude-x" }\n',
     "profile 'x': providers does not list claude but env has CLAUDE_CONFIG_DIR"),
])
def test_providers_errors(write_config, value, env, text):
    write_config(f'[[profile]]\nname = "x"\nproviders = {value}\n{env}')
    out = errors_of()
    assert text in out
    if "does not list" not in text:
        assert "use a list of claude, codex, gemini" in out
    assert out.count("profile 'x'") == 1                    # one error, the profile is skipped
    write_config('[[profile]]\nname = "x"\nproviders = ["codex", "gemini"]\n')
    assert load().profile("x").kinds == ("codex", "gemini")      # the control: the valid list loads


def test_a_profile_without_claude_has_no_config_dir_and_collides_with_no_one(write_config, home):
    write_config('''
[[profile]]
name = "cx"
providers = ["codex"]
[[profile]]
name = "main"
env = { CLAUDE_CONFIG_DIR = "~/.claude" }
[[session]]
name = "scx"
profile = "cx"
[[session]]
name = "sm"
profile = "main"
''')
    cfg = load()
    assert cfg.profile("cx") and cfg.profile("main").cdir == str(home / ".claude")
    assert "CLAUDE_CONFIG_DIR" not in cfg.session("scx").env           # nothing adds one
    # the control: two Claude profiles on the same dir are still refused
    write_config('[[profile]]\nname = "a"\nenv = { CLAUDE_CONFIG_DIR = "~/.c" }\n'
                 '[[profile]]\nname = "b"\nproviders = ["claude"]\nenv = { CLAUDE_CONFIG_DIR = "~/.c" }\n')
    assert "is also the config dir of profile 'a'" in errors_of()


def test_a_session_cannot_override_the_claude_dir_of_a_codex_only_profile(write_config):
    write_config('[[profile]]\nname = "cx"\nproviders = ["codex"]\n'
                 '[[session]]\nname = "s"\nprofile = "cx"\nenv = { CLAUDE_CONFIG_DIR = "~/.claude-s" }\n')
    out = errors_of()
    assert "session 's'.env.CLAUDE_CONFIG_DIR" in out and "has no Claude config dir" in out
    assert "change the profile, not the session" in out
    assert "claude-s" not in out                                       # the value of the session's env stays out of the text
    write_config('[[profile]]\nname = "cx"\nproviders = ["codex"]\n'
                 '[[session]]\nname = "s"\nprofile = "cx"\nenv = { CODEX_HOME = "~/.codex_s" }\n')
    assert load().session("s").env == {"CODEX_HOME": str(os.path.expanduser("~/.codex_s"))}     # the control


# --- homes ------------------------------------------------------------------------------------------------------

def test_home_of_a_session_is_its_env_over_the_profile_env_over_the_default(home):
    prof = config.Profile("w", env={"CODEX_HOME": str(home / ".codex_w"), "GEMINI_CLI_HOME": str(home / "gh")})
    assert prof.home("codex") == home / ".codex_w"
    assert prof.home("codex", {"CODEX_HOME": "~/x"}) == home / "x"
    assert prof.home("gemini") == home / "gh" / ".gemini"
    assert config.Profile("p").home("codex") == home / ".codex"
    assert config.Profile("p").home("claude") == home / ".claude"
    assert config.Profile("p").home("gemini") == home / ".gemini"


# --- every Claude-only site -------------------------------------------------------------------------------------

SITES = ["usage.rows", "usage.profiles", "switch.sessions_of", "spend.config_dirs", "map._dir_pools", "doctor.pool_files",
         "profile_row"]


def site(name, cfg, who):
    """True when the site has something for the session `who` (a name)."""
    s = cfg.session(who)
    own = os.path.expanduser(s.env.get("CLAUDE_CONFIG_DIR") or "~/.claude")      # the dir the session would run under
    if name == "usage.rows":
        return any(who in r["sessions"] for r in usage.rows(cfg))
    if name == "usage.profiles":
        return bool(usage.profiles(cfg, [who]))
    if name == "switch.sessions_of":
        return who in [n for n, _ in switch.sessions_of(cfg)]
    if name == "spend.config_dirs":
        return bool(spend.config_dirs(cfg, [who]))
    if name == "map._dir_pools":
        return own in map_mod._dir_pools(cfg)
    return cli._profile_row(cfg, cfg.profile(s.profile))["config_dir"] != "-"


CFG = '''
[[pool]]
name = "other"
[[profile]]
name = "cl"
env = { CLAUDE_CONFIG_DIR = "~/.claude-cl" }
[[profile]]
name = "cx"
pool = "other"
providers = ["codex"]
env = { CODEX_HOME = "~/.codex_cx" }
[[profile]]
name = "cl2"
pool = "other"
env = { CLAUDE_CONFIG_DIR = "~/.claude-cl2" }
[[session]]
name = "scl"
profile = "cl"
[[session]]
name = "scx"
profile = "cx"
[[session]]
name = "scl2"
profile = "cl2"
'''


@pytest.fixture
def two(write_config, home):
    """A Claude profile, a Codex-only one and a second Claude one in another pool; ~/.claude exists and is the file the
    codex-only profile would collide on if it were given the default config dir; both Claude dirs share settings.json."""
    write_config(CFG)
    for d in (".claude", ".claude-cl", ".claude-cl2"):
        (home / d).mkdir()
    (home / ".claude" / "settings.json").write_text("{}")
    (home / ".claude-cl" / "settings.json").symlink_to(home / ".claude" / "settings.json")
    (home / ".claude-cl2" / "settings.json").symlink_to(home / ".claude" / "settings.json")
    return load()


@pytest.mark.parametrize("name", SITES)
def test_a_profile_without_claude_is_invisible_to_every_claude_site(two, home, name):
    cfg = two
    if name == "doctor.pool_files":
        found = doctor.pool_files(cfg)
        names = {x for a, b, _ in found for x in (a, b)}
        assert "cx" not in names                                    # nothing for the profile without Claude
        assert names == {"cl", "cl2"}                               # the positive control: two Claude profiles do share one
        return
    assert site(name, cfg, "scl") is True                           # the positive control: the Claude session has its row
    assert site(name, cfg, "scl2") is True
    assert site(name, cfg, "scx") is False


def test_the_claude_only_sites_name_exactly_the_claude_sessions(two):
    cfg = two
    assert [r["sessions"] for r in usage.rows(cfg)] == [["scl"], ["scl2"]]
    assert usage.profiles(cfg) == {"claude-cl": os.path.expanduser("~/.claude-cl"),
                                   "claude-cl2": os.path.expanduser("~/.claude-cl2")}
    assert [n for n, _ in switch.sessions_of(cfg)] == ["scl", "scl2"]
    assert switch.sessions_of(cfg, "other") == [("scl2", "claude-cl2")]
    assert map_mod._dir_pools(cfg) == {os.path.expanduser("~/.claude-cl"): ["default"],
                                       os.path.expanduser("~/.claude-cl2"): ["other"]}
    assert spend.config_dirs(cfg, ["scl", "scx"]) == [os.path.expanduser("~/.claude-cl")]
    assert spend.config_dirs(cfg, ["scx"]) == []
    assert len(spend.config_dirs(cfg)) == 2
    row = cli._profile_row(cfg, cfg.profile("cx"))
    assert row["config_dir"] == "-" and row["sessions"] == ["scx"]
    assert cli._profile_row(cfg, cfg.profile("cl"))["config_dir"] == os.path.expanduser("~/.claude-cl")


def test_a_hidden_session_of_a_profile_without_claude_shares_no_config_dir(write_config, home):
    write_config('[[profile]]\nname = "cx"\nproviders = ["codex"]\n[[session]]\nname = "scx"\nprofile = "cx"\n'
                 '[[session]]\nname = "sd"\n')
    cfg = load()
    assert spend.config_dirs(cfg, ["sd"]) == [str(home / ".claude")]       # scx has no ~/.claude to share
    write_config('[[session]]\nname = "scx"\n[[session]]\nname = "sd"\n')
    assert spend.config_dirs(load(), ["sd"]) == []                          # the control: a Claude session on it does share


def test_profile_list_shows_a_dash_for_a_profile_without_claude(two, capsys):
    cli.cmd_profile(type("A", (), {"action": "list", "name": None, "json": True, "pool": None})())
    rows = {r["name"]: r for r in json.loads(capsys.readouterr().out)}
    assert rows["cx"]["config_dir"] == "-" and rows["cl"]["config_dir"].endswith(".claude-cl")


# --- keys -------------------------------------------------------------------------------------------------------

def test_the_key_is_classified_permissions_and_refused_in_an_include(cfgdir, write_config):
    assert keys.classify("profile.providers")[0] == "permissions"
    row = ("profile[].providers", ["codex"])
    assert row in test_layers.SCHEMA
    team = test_layers.write(cfgdir / "team.toml", test_layers.toml_doc(test_layers.nest(*row)))
    write_config('version = 2\ninclude = ["team.toml"]\n[[session]]\nname = "work"\n')
    assert f"include {team} sets profile[work].providers: an include may set only" in test_layers.errors_of()


def test_the_machine_file_may_not_set_providers(cfgdir, write_config):
    assert ("profile", "providers") not in layers.MACHINE_KEYS
    assert layers.MACHINE_KEYS == (
        ("version",), ("machine", "sessions"), ("session", "name"), ("session", "env"), ("profile", "name"),
        ("profile", "env"), ("project", "name"), ("project", "path"), ("hq", "path"), ("context", "state_dir"))
    write_config('version = 2\n[[profile]]\nname = "work"\n[[session]]\nname = "s"\nprofile = "work"\n')
    (cfgdir / "machine.toml").write_text('[[profile]]\nname = "work"\nproviders = ["codex"]\n')
    assert "machine file" in errors_of() and "profile[work].providers" in errors_of()


# --- the additive-key rule: a 0.64.0 config loads and reads the same ---------------------------------------------------

CONFIG_FIELDS = ["path", "exists", "tab_label", "agent", "agent_args", "features", "notifications", "update", "shell",
                 "hq_dir", "sessions", "projects", "profiles", "pools", "plugins", "custom_plugins", "warnings", "context",
                 "ci_view", "compact", "activate", "restart", "handoff", "ui", "priorities", "doctor", "lanes", "release",
                 "dialogs", "spawn_policy", "msg_policy", "inbox", "idle_watch", "repo_hygiene", "alarm_bridge", "hook_watch", "switch", "placement", "hq",
                 "model_default", "watches", "watch_enabled", "rules", "rules_refresh_minutes", "all_sessions", "hq_listed"]
PROJECT_FIELDS = ["name", "path", "agents", "agent", "agent_args", "layout", "tabs", "builtin", "start_prompts",
                  "priorities", "roles", "sessions", "models", "model_default", "coordinates", "profile", "placement_pool"]


def test_no_new_field_on_config_or_project():
    assert [f.name for f in dataclasses.fields(config.Config)] == CONFIG_FIELDS
    assert [f.name for f in dataclasses.fields(config.Project)] == PROJECT_FIELDS
    assert [f.name for f in dataclasses.fields(config.Profile)] == ["name", "pool", "env", "implicit", "providers", "kinds"]


OLD_SHAPES = {**{f"v1-{k}": v for k, v in test_layers.V1_SHAPES.items()},
              "pools-two":
              '[[pool]]\nname = "work"\n[[profile]]\nname = "w"\npool = "work"\nenv = { CLAUDE_CONFIG_DIR = "~/.claude-w" }\n'
              '[[session]]\nname = "sw"\nprofile = "w"\n[[session]]\nname = "sa"\nenv = { CLAUDE_CONFIG_DIR = "~/.claude-a1" }\n',
              "placement-pooled": test_placement_config.POOLED,
              "placement-sessions": test_placement_config.SESSIONS + test_placement_config.PROJECTS}


@pytest.mark.parametrize("name", sorted(OLD_SHAPES))
def test_a_0_64_0_config_loads_and_reads_the_same(cfgdir, write_config, home, name):
    for p in ("code/api", "code/web", "hq", "src/api"):
        (home / p).mkdir(parents=True, exist_ok=True)
    if OLD_SHAPES[name] is not None:
        write_config(OLD_SHAPES[name])
    cfg = load()
    assert cfg.profiles
    for p in cfg.profiles:
        assert p.providers is None and p.kinds == ("claude",) and p.has_claude and p.accepts("codex")
    assert providers.configured(cfg) is False


def test_the_default_install_has_no_configured_provider(write_config):
    assert providers.configured(load()) is False                          # no config file at all
    write_config('[[profile]]\nname = "cx"\nproviders = ["codex"]\n[[session]]\nname = "s"\nprofile = "cx"\n')
    assert providers.configured(load()) is True
    write_config('[[session]]\nname = "s"\nenv = { CODEX_HOME = "~/.codex" }\n')
    assert providers.configured(load()) is True                           # an implicit profile counts too
    write_config('[[session]]\nname = "s"\nenv = { CLAUDE_CONFIG_DIR = "~/.c" }\n')
    assert providers.configured(load()) is False


# --- the doctor's placement row and the migration's "same profile" ----------------------------------------------------------

def placement_rows(cfg):
    got = []
    doctor.placement_checks(cfg, lambda state, what, hint="", id=None, **k: got.append((id, what)))
    return got


def test_placement_no_usage_counts_only_profiles_with_claude(write_config):
    text = ('[[profile]]\nname = "cx"\n{cx}[[profile]]\nname = "a"\nenv = {{ CLAUDE_CONFIG_DIR = "~/.claude-a1" }}\n'
            '[[session]]\nname = "scx"\nprofile = "cx"\n[[session]]\nname = "sa"\nprofile = "a"\n')
    write_config(text.format(cx='providers = ["codex"]\n'))
    assert placement_rows(load()) == []                                 # one Claude profile is no pool of two
    write_config(text.format(cx='env = { CLAUDE_CONFIG_DIR = "~/.claude-x" }\n'))
    rows = placement_rows(load())                                       # the control: two Claude profiles, no figure
    assert [i for i, _ in rows] == ["placement_no_usage"] and "2 profiles (cx, a)" in rows[0][1]


def test_same_profile_of_profiles_without_claude_is_by_name(write_config):
    from herdr_kit import migrate
    write_config('''
[[profile]]
name = "c1"
providers = ["codex"]
[[profile]]
name = "c2"
providers = ["codex"]
[[session]]
name = "s1"
profile = "c1"
[[session]]
name = "s1b"
profile = "c1"
[[session]]
name = "s2"
profile = "c2"
[[session]]
name = "sd"
''')
    cfg = load()
    s = cfg.session
    assert migrate.same_profile(cfg, s("s1"), s("s2")) is False        # two Codex-only profiles are not one profile
    assert migrate.same_profile(cfg, s("s1"), s("s1b")) is True        # one profile is itself
    assert migrate.same_profile(cfg, s("s1"), s("sd")) is False        # nor is one the Claude profile on ~/.claude
    write_config('[[session]]\nname = "x"\n[[session]]\nname = "y"\nenv = { CLAUDE_CONFIG_DIR = "~/.claude/" }\n')
    cfg = load()
    assert migrate.same_profile(cfg, cfg.session("x"), cfg.session("y")) is True      # the control: one Claude folder
