# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""[[profile]] and [[pool]]: named profiles, the implicit profile of an old config, and the pool a profile is in
(the pool design, "The model")."""
import pytest

from herdr_kit import config, keys


def errors_of():
    with pytest.raises(config.ConfigError) as e:
        config.load(check_paths=False)
    return "\n".join(e.value.errors)


@pytest.fixture
def cfgdir(home, monkeypatch):
    monkeypatch.delenv("HERDR_KIT_MACHINE_CONFIG", raising=False)
    d = home / ".config" / "herdr-kit"
    d.mkdir(parents=True, exist_ok=True)
    return d


def test_old_config_gets_implicit_profiles(home, write_config):
    write_config('''
[[session]]
name = "a"
env = { CLAUDE_CONFIG_DIR = "~/.claude-a1" }
[[session]]
name = "b"
env = { CLAUDE_CONFIG_DIR = "~/.claude-b1" }
''')
    cfg = config.load(check_paths=False)
    assert [p.name for p in cfg.profiles] == ["claude-a1", "claude-b1"]
    assert all(p.implicit and p.pool == "default" for p in cfg.profiles)
    assert cfg.session("a").env == {"CLAUDE_CONFIG_DIR": str(home / ".claude-a1")}
    assert cfg.session("a").profile == "claude-a1" and cfg.session("b").profile == "claude-b1"
    assert [p.name for p in cfg.pools] == ["default"]
    assert cfg.profile("claude-a1").cdir == str(home / ".claude-a1")


def test_no_session_at_all_has_the_default_profile(home, write_config):
    write_config("")
    cfg = config.load(check_paths=False)
    assert [p.name for p in cfg.profiles] == ["claude"]
    assert cfg.profiles[0].cdir == "~/.claude" and cfg.sessions[0].profile == "claude"


def test_sessions_on_one_config_dir_share_one_implicit_profile(home, write_config):
    write_config('''
[[session]]
name = "sess-c"
env = { CLAUDE_CONFIG_DIR = "~/.claude-c1" }
[[session]]
name = "sandbox"
env = { CLAUDE_CONFIG_DIR = "~/.claude-c1" }
''')
    cfg = config.load(check_paths=False)
    assert [p.name for p in cfg.profiles] == ["claude-c1"]
    assert cfg.session("sess-c").profile == cfg.session("sandbox").profile == "claude-c1"


def test_explicit_profile_env_is_laid_under_session_env(home, write_config):
    write_config('''
[[profile]]
name = "work"
env = { CLAUDE_CONFIG_DIR = "~/.cw", FOO = "1" }
[[session]]
name = "s"
profile = "work"
env = { FOO = "2" }
''')
    cfg = config.load(check_paths=False)
    assert cfg.session("s").profile == "work"
    assert cfg.session("s").env == {"CLAUDE_CONFIG_DIR": str(home / ".cw"), "FOO": "2"}
    p = cfg.profile("work")
    assert not p.implicit and p.pool == "default" and p.cdir == str(home / ".cw")
    assert [x.name for x in cfg.profiles] == ["work"]


def test_session_without_profile_takes_the_explicit_profile_of_its_config_dir(home, write_config):
    write_config('''
[[profile]]
name = "work"
pool = "work"
env = { CLAUDE_CONFIG_DIR = "~/.cw" }
[[session]]
name = "s"
env = { CLAUDE_CONFIG_DIR = "~/.cw" }
''')
    cfg = config.load(check_paths=False)
    assert cfg.session("s").profile == "work"
    assert [p.name for p in cfg.profiles] == ["work"]


def test_profile_cdir_defaults_to_claude_home(home, write_config):
    write_config('[[profile]]\nname = "plain"\n[[session]]\nname = "s"\nprofile = "plain"\n')
    cfg = config.load(check_paths=False)
    assert cfg.profile("plain").cdir == "~/.claude"


def test_unknown_profile_is_an_error(home, write_config):
    write_config('[[session]]\nname = "s"\nprofile = "nope"\n')
    assert "session 's'.profile: unknown profile 'nope'" in errors_of()


def test_two_profiles_of_different_pools_on_one_dir_is_an_error(home, write_config):
    write_config('''
[[profile]]
name = "a"
pool = "one"
env = { CLAUDE_CONFIG_DIR = "~/.c" }
[[profile]]
name = "b"
pool = "two"
env = { CLAUDE_CONFIG_DIR = "~/.c" }
''')
    assert "env.CLAUDE_CONFIG_DIR" in errors_of() and "one config dir is one profile" in errors_of()


def test_two_profiles_of_one_pool_on_one_dir_is_an_error_too(home, write_config):
    write_config('''
[[profile]]
name = "a"
env = { CLAUDE_CONFIG_DIR = "~/.c" }
[[profile]]
name = "b"
env = { CLAUDE_CONFIG_DIR = "~/.c" }
''')
    assert "env.CLAUDE_CONFIG_DIR" in errors_of() and "one config dir is one profile" in errors_of()


def test_pool_sees_must_name_a_known_pool(home, write_config):
    write_config('[[pool]]\nname = "work"\nsees = ["ghost"]\n')
    assert "pool 'work'.sees: unknown pool 'ghost'" in errors_of()


def test_pool_sees_may_name_a_pool_made_by_a_profile(home, write_config):
    write_config('[[profile]]\nname = "p"\npool = "private"\n[[pool]]\nname = "work"\nsees = ["private", "default"]\n')
    cfg = config.load(check_paths=False)
    assert cfg.pool("work").sees == ("private", "default")


@pytest.mark.parametrize("text, message", [
    ('[[profile]]\nname = "bad name"\n', "profile[0].name = 'bad name'"),
    ('[[profile]]\nenv = {}\n', "profile[0].name = None"),
    ('[[profile]]\nname = "ok"\npool = "Bad"\n', "profile 'ok'.pool = 'Bad'"),
    ('[[pool]]\nname = "Bad"\n', "pool[0].name = 'Bad'"),
    ('[[pool]]\nname = "ok"\nhq = "yes"\n', "pool 'ok'.hq"),
    ('[[pool]]\nname = "ok"\nsees = "default"\n', "pool 'ok'.sees"),
    ('[[profile]]\nname = "ok"\nenv = { CLAUDE_CONFIG_DIR = 3 }\n', "profile 'ok'.env.CLAUDE_CONFIG_DIR"),
    ('[[profile]]\nname = "ok"\n[[profile]]\nname = "ok"\n', "profile 'ok' is defined more than once"),
    ('[[pool]]\nname = "ok"\n[[pool]]\nname = "ok"\n', "pool 'ok' is defined more than once"),
])
def test_profile_and_pool_names_are_validated(home, write_config, text, message):
    write_config(text)
    assert message in errors_of()


def test_profile_env_keeps_keys_of_other_providers_unvalidated(home, write_config):
    write_config('[[profile]]\nname = "cx"\nenv = { CODEX_HOME = "~/.cx" }\n[[session]]\nname = "s"\nprofile = "cx"\n')
    cfg = config.load(check_paths=False)
    assert cfg.profile("cx").env == {"CODEX_HOME": str(home / ".cx")}
    assert cfg.session("s").env == {"CODEX_HOME": str(home / ".cx")}


def test_pool_defaults(home, write_config):
    write_config('[[profile]]\nname = "p"\npool = "private"\n')
    cfg = config.load(check_paths=False)
    assert cfg.pool("default").hq is True and cfg.pool("default").sees == ()
    assert cfg.pool("private").hq is False and cfg.pool("private").sees == ()
    assert [p.name for p in cfg.pools] == ["default", "private"]
    assert cfg.pool("nope") is None and cfg.profile("nope") is None


def test_pool_table_sets_hq_and_sees(home, write_config):
    write_config('[[pool]]\nname = "work"\nhq = true\nsees = ["default"]\n[[pool]]\nname = "default"\nhq = false\n')
    cfg = config.load(check_paths=False)
    assert cfg.pool("work").hq is True and cfg.pool("work").sees == ("default",)
    assert cfg.pool("default").hq is False


def test_new_keys_are_classified():
    for k in ("profile", "profile.name", "profile.pool", "profile.env", "profile.providers", "pool", "pool.name", "pool.hq", "pool.sees"):
        assert keys.classify(k)[0] == "permissions", k
    assert keys.classify("profile.env.CLAUDE_CONFIG_DIR")[0] == "permissions"


def test_machine_file_may_set_profile_env(cfgdir, write_config, home):
    write_config('version = 2\n[[profile]]\nname = "work"\n[[session]]\nname = "s"\nprofile = "work"\n')
    (cfgdir / "machine.toml").write_text('[[profile]]\nname = "work"\nenv = { CLAUDE_CONFIG_DIR = "~/.cw" }\n')
    cfg = config.load(check_paths=False)
    assert cfg.profile("work").cdir == str(home / ".cw")
    assert cfg.session("s").env == {"CLAUDE_CONFIG_DIR": str(home / ".cw")}


def test_include_may_not_set_profile_env(cfgdir, write_config):
    (cfgdir / "team.toml").write_text('[[profile]]\nname = "work"\nenv = { CLAUDE_CONFIG_DIR = "~/.cw" }\n')
    write_config('version = 2\ninclude = ["team.toml"]\n[[profile]]\nname = "work"\n')
    assert "sets profile[work].env.CLAUDE_CONFIG_DIR: an include may set only" in errors_of()


def test_example_work_and_private_loads_and_raises_no_pool_warning(home):
    """docs/examples/work-and-private.toml: two pools, a profile each, sessions pointing at them."""
    from pathlib import Path

    from herdr_kit import doctor, pools
    example = Path(__file__).resolve().parents[1] / "docs" / "examples" / "work-and-private.toml"
    assert example.read_text().startswith("# SPDX-FileCopyrightText: 2026 Bogumił Wrona\n# SPDX-License-Identifier: MIT\n")
    d = home / ".config" / "herdr-kit"
    d.mkdir(parents=True)
    (d / "config.toml").write_text(example.read_text())
    cfg = config.load(check_paths=False)
    assert [(p.name, p.hq, p.declared) for p in cfg.pools] == [("default", True, True), ("work", True, True),
                                                               ("private", True, True)]
    assert [(p.name, p.pool, p.cdir) for p in cfg.profiles] == [("acme", "work", str(home / ".claude-work")),
                                                                ("home", "private", str(home / ".claude-private"))]
    assert [(s.name, s.profile, pools.pool_of(cfg, s.name)) for s in cfg.sessions] == [
        ("work", "acme", "work"), ("private", "home", "private")]
    assert pools.crossing(cfg, "work", "private", "handoff")
    found = []
    doctor.pools_checks(cfg, lambda state, what, hint="", id=None, unlocks=None, **k: found.append((state, id, what)))
    assert found == []


# P1: a differently spelled config dir is the same dir (the wall is keyed on the real path)

def _spellings(home):
    """Spellings of ~/.claude-w: plain, trailing slash, with `..`, through a symlink."""
    (home / ".claude-w").mkdir()
    (home / "q").mkdir()
    (home / "link_w").symlink_to(home / ".claude-w")
    return {"slash": "~/.claude-w/", "dotdot": "~/q/../.claude-w", "symlink": "~/link_w"}


@pytest.mark.parametrize("spelling", ["slash", "dotdot", "symlink"])
def test_session_on_another_spelling_of_a_profiles_dir_gets_that_profile(home, write_config, spelling):
    spell = _spellings(home)[spelling]
    write_config(f'''
[[profile]]
name = "work"
pool = "work"
env = {{ CLAUDE_CONFIG_DIR = "~/.claude-w" }}
[[session]]
name = "s"
env = {{ CLAUDE_CONFIG_DIR = "{spell}" }}
''')
    cfg = config.load(check_paths=False)
    assert cfg.session("s").profile == "work"
    assert [p.name for p in cfg.profiles] == ["work"]


@pytest.mark.parametrize("spelling", ["slash", "dotdot", "symlink"])
def test_two_profiles_of_two_pools_on_two_spellings_of_one_dir_is_an_error(home, write_config, spelling):
    spell = _spellings(home)[spelling]
    write_config(f'''
[[profile]]
name = "a"
pool = "one"
env = {{ CLAUDE_CONFIG_DIR = "~/.claude-w" }}
[[profile]]
name = "b"
pool = "two"
env = {{ CLAUDE_CONFIG_DIR = "{spell}" }}
''')
    assert "one config dir is one profile" in errors_of()


@pytest.mark.parametrize("spelling", ["slash", "dotdot", "symlink"])
def test_session_env_may_spell_its_profiles_dir_differently(home, write_config, spelling):
    spell = _spellings(home)[spelling]
    write_config(f'''
[[profile]]
name = "work"
env = {{ CLAUDE_CONFIG_DIR = "~/.claude-w" }}
[[session]]
name = "s"
profile = "work"
env = {{ CLAUDE_CONFIG_DIR = "{spell}" }}
''')
    assert config.load(check_paths=False).session("s").profile == "work"


def test_session_env_on_another_dir_than_its_profile_is_still_an_error(home, write_config):
    (home / ".claude-w").mkdir()
    write_config('''
[[profile]]
name = "work"
env = { CLAUDE_CONFIG_DIR = "~/.claude-w" }
[[session]]
name = "s"
profile = "work"
env = { CLAUDE_CONFIG_DIR = "~/.claude-other" }
''')
    assert "is not the config dir of its profile" in errors_of()


def test_two_config_dirs_with_one_leaf_name_are_two_implicit_profiles(home, write_config):
    """MED1: a session on /Volumes/work/.claude and one with no env are two accounts, never one profile `claude`."""
    other = home / "Volumes" / "work" / ".claude"
    write_config(f'''
[[session]]
name = "a"
env = {{ CLAUDE_CONFIG_DIR = "{other}" }}
[[session]]
name = "b"
''')
    cfg = config.load(check_paths=False)
    pa, pb = cfg.session("a").profile, cfg.session("b").profile
    assert pa != pb and pb == "claude" and pa == "claude_work"
    assert [p.name for p in cfg.profiles] == [pa, pb]
    assert cfg.profile(pa).cdir == str(other) and cfg.profile(pb).cdir == "~/.claude"
    assert cfg.session("b").env == {}


def test_the_home_claude_dir_keeps_the_plain_name_whatever_the_order(home, write_config):
    write_config('''
[[session]]
name = "b"
env = { CLAUDE_CONFIG_DIR = "~/work/.claude" }
[[session]]
name = "a"
env = { CLAUDE_CONFIG_DIR = "~/.claude" }
''')
    cfg = config.load(check_paths=False)
    assert cfg.session("a").profile == "claude" and cfg.session("b").profile == "claude_work"


def test_same_leaf_in_two_non_home_dirs_gets_distinct_stable_names(home, write_config):
    write_config('''
[[session]]
name = "a"
env = { CLAUDE_CONFIG_DIR = "~/x/work/.claude" }
[[session]]
name = "b"
env = { CLAUDE_CONFIG_DIR = "~/y/work/.claude" }
[[session]]
name = "c"
env = { CLAUDE_CONFIG_DIR = "~/z/work/.claude" }
''')
    cfg = config.load(check_paths=False)
    names = [p.name for p in cfg.profiles]
    assert len(set(names)) == 3 and names[0] == "claude"
    assert names[1:] == ["claude_work", "claude_work_2"]
    again = [p.name for p in config.load(check_paths=False).profiles]
    assert again == names


def test_one_config_dir_in_any_spelling_is_one_implicit_profile(home, write_config):
    real = home / "real" / ".claude"
    real.mkdir(parents=True)
    (home / "link").symlink_to(home / "real")
    write_config(f'''
[[session]]
name = "a"
env = {{ CLAUDE_CONFIG_DIR = "{real}" }}
[[session]]
name = "b"
env = {{ CLAUDE_CONFIG_DIR = "{home}/link/.claude" }}
[[session]]
name = "c"
env = {{ CLAUDE_CONFIG_DIR = "{home}/real/../real/.claude" }}
''')
    cfg = config.load(check_paths=False)
    assert len(cfg.profiles) == 1
    assert cfg.session("a").profile == cfg.session("b").profile == cfg.session("c").profile == "claude"


def test_an_implicit_name_an_explicit_profile_has_is_never_reused(home, write_config):
    write_config('''
[[profile]]
name = "claude_work"
env = { CLAUDE_CONFIG_DIR = "~/q/.claude" }
[[session]]
name = "a"
env = { CLAUDE_CONFIG_DIR = "~/work/.claude" }
[[session]]
name = "b"
''')
    cfg = config.load(check_paths=False)
    assert cfg.session("b").profile == "claude"
    assert cfg.session("a").profile == "claude_work_2"


def test_a_suffixed_implicit_name_never_takes_another_dirs_plain_name(home, write_config):
    write_config('''
[[session]]
name = "a"
env = { CLAUDE_CONFIG_DIR = "~/work/.claude" }
[[session]]
name = "b"
[[session]]
name = "c"
env = { CLAUDE_CONFIG_DIR = "~/claude_work" }
''')
    cfg = config.load(check_paths=False)
    got = {s.name: s.profile for s in cfg.sessions}
    assert got == {"a": "claude_work_2", "b": "claude", "c": "claude_work"}
