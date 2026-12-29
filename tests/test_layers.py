# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Configuration layers: include files < user file < machine.toml; merge rules, the include allow-list,
include paths, the machine file, origins, migration, and backward compatibility of version-1 files."""
import dataclasses
import json
import os
import re
import subprocess
import sys
import tomllib
import types
from pathlib import Path

import pytest

from herdr_kit import cli, config, handoff, i18n, layers, restart

ROOT = Path(__file__).resolve().parents[1]

# A realistic single-file config (neutral names): several sessions with their own Claude profile, projects
# limited to sessions, tabs with ports, start prompts, compact rules, custom add-on, HQ.
REALISTIC = '''
version = 1
[defaults]
agent = "claude"
agent_args = ["--model", "opus"]
autostart = ["api"]
[[defaults.tabs]]
label = "Shell"
[features]
hq = true
ci_status = false
[context]
state_dir = "~/state/sessions"
large_tokens = 150000
[notifications]
on = ["blocked"]
[update]
channel = "main"
[hq]
path = "~/hq"
agent_name = "Lead"
[compact]
enabled = true
dry_run = false
soft_threshold = 400000
hard_threshold = 600000
restart_precheck_required = ["api-*"]
[[compact.rule]]
agents = ["reviewer"]
exclude = true
[[compact.rule]]
sessions = ["personal"]
soft_threshold = "50%"
[[session]]
name = "work"
alias = "hw"
env = { CLAUDE_CONFIG_DIR = "~/.claude-work" }
[[session]]
name = "personal"
alias = "hp"
env = { CLAUDE_CONFIG_DIR = "~/.claude-personal" }
projects = ["web"]
autostart = []
[[project]]
name = "api"
path = "~/code/api"
agents = ["API-Main", "Reviewer"]
layout = "split-right"
start_prompts = { "API-Main" = "/start" }
sessions = ["work"]
[[project.tabs]]
label = "Dev"
lazy_command = "npm run dev"
ports = [3000]
[[project]]
name = "web"
path = "~/code/web"
agent = "codex"
[[plugin]]
id = "my-tool"
kind = "plugin"
source = "example/my-tool"
'''

BASE_SHA = "1c0b22b"      # main just before layers (the fixtures come from its config.py)
V1_FIXTURES = ROOT / "tests" / "fixtures" / "config_v1_effective.json"
# The defaults of 0.9.9 written as config, and the effective config 0.9.9 gave for an empty file. Both name one
# organisation's values, so they live in the private part of the repository (left out of the public export).
PREVIOUS_DEFAULTS = ROOT / "internal" / "config-previous-defaults.toml"
PREVIOUS_EFFECTIVE = ROOT / "internal" / "config-previous-defaults.effective.json"


def old_read(path, machine_path, supported):
    """How config.load read the file before layers: one tomllib parse, nothing else."""
    p = Path(path)
    return layers.Layered(tomllib.loads(p.read_text()) if p.is_file() else {})


def base_config():
    """config.py exactly as it was before layers, loaded from git (only to regenerate the fixtures)."""
    r = subprocess.run(["git", "-C", str(ROOT), "show", f"{BASE_SHA}:lib/herdr_kit/config.py"],
                       capture_output=True, text=True, check=True)
    mod = types.ModuleType("herdr_kit.config_before_layers")
    mod.__package__ = "herdr_kit"
    mod.__file__ = str(ROOT / "lib" / "herdr_kit" / "config.py")
    sys.modules[mod.__name__] = mod
    exec(compile(r.stdout, f"{BASE_SHA}:config.py", "exec"), mod.__dict__)
    return mod


def portable(cfg, home):
    """The effective config as JSON-ready data, with the test's home and checkout replaced by markers."""
    d = effective(cfg)
    text = json.dumps(d, default=lambda v: sorted(v) if isinstance(v, set) else str(v), sort_keys=True)
    return json.loads(text.replace(str(home), "<HOME>").replace(str(ROOT), "<ROOT>"))


def effective(cfg):
    d = dataclasses.asdict(cfg)
    for k in ("path", "warnings", "model_default"):
        d.pop(k, None)
    assert d.pop("watches") == [] and d.pop("watch_enabled") is True      # additive (0.26.0), unset by every shape
    # additive (0.61.0): profiles and pools are derived (every shape is an old config: implicit profiles, one pool);
    # tests/test_pools_config.py covers them. The sessions' env stays compared as it was.
    assert all(p["implicit"] and p["pool"] == "default" for p in d.pop("profiles"))
    assert [p["name"] for p in d.pop("pools")] == ["default"]
    d.pop("all_sessions")        # additive (0.62.1): the sessions machine.toml leaves off this host too; `sessions` stays compared
    assert d.pop("hq_listed") == []     # additive (0.62.1): a coordinator of another pool named in `projects =`, none here
    for sess in d["sessions"]:
        assert sess.pop("profile")
    for proj in d["projects"]:      # additive and derived from model/effort (v0.21.0); tests/test_config.py covers it
        proj.pop("models")
        proj.pop("model_default")
        assert proj.pop("priorities") == {} and proj.pop("roles") == {}     # additive (0.25.0), unset by every shape
        assert proj.pop("coordinates") == ("default" if proj["name"] == "hq" else None)   # additive (0.62.0): a coordinator's pool
        assert proj.pop("profile") is None and proj.pop("placement_pool") is None   # additive (0.63.0): the pin and the pool
    return d


@pytest.fixture
def cfgdir(home):
    d = home / ".config" / "herdr-kit"
    d.mkdir(parents=True, exist_ok=True)
    for p in ("code/api", "code/web", "hq", "src/api"):
        (home / p).mkdir(parents=True, exist_ok=True)
    return d


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def errors_of(**kw):
    with pytest.raises(config.ConfigError) as e:
        config.load(check_paths=False, **kw)
    return "\n".join(e.value.errors)


# --- backward compatibility -----------------------------------------------------------------------------

V1_SHAPES = {
    "realistic": REALISTIC, "missing": None, "empty": "", "version-only": "version = 1\n",
    "hq": '[features]\nhq = true\n', "session-no-projects": '[[session]]\nname = "x"\nprojects = []\n',
    "stray-include": 'version = 1\ninclude = ["missing.toml"]\n',
    "stray-machine-table": 'version = 1\n[[session]]\nname = "a"\n[[session]]\nname = "b"\n[machine]\nsessions = ["a"]\n',
    "single-rule-table": '[compact.rule]\nagents = ["x"]\n',
}
V1_MACHINE = '[hq]\npath = "~/src/api"\n'      # present next to every shape: ignored for version 1, as before


def load_v1_shape(cfgdir, write_config, text, loader):
    if text is not None:
        write_config(text)
    write(cfgdir / "machine.toml", V1_MACHINE)
    return loader()


@pytest.mark.parametrize("name", sorted(V1_SHAPES))
def test_version1_reads_exactly_like_the_code_before_layers(cfgdir, write_config, home, monkeypatch, name):
    """Fixtures hold the effective config the code before layers (BASE_SHA) produced for each shape, so this
    needs no git history. Regenerate with REGENERATE_V1_FIXTURES=1 (needs BASE_SHA in the clone).

    That code's agent prompts are the Polish catalog today, so the comparison runs with the language "pl"
    (what `[ui] language = "pl"` gives); the [ui] section itself came later and is left out."""
    monkeypatch.setitem(config.UI_DEFAULTS, "language", "pl")
    want = json.loads(V1_FIXTURES.read_text())[name]
    assert want["config"] == V1_SHAPES[name] and want["machine"] == V1_MACHINE
    got = portable(load_v1_shape(cfgdir, write_config, V1_SHAPES[name], config.load), home)
    assert got.pop("ui") == {"language": "pl"}
    for section, default in ADDED_SECTIONS.items():     # additive: absent in every shape, so exactly its default
        assert got.pop(section) == default("pl")
    for name, default in ADDED_FIELDS.items():
        assert got.pop(name) == default("pl")
    pop_added_keys(got, "pl")
    assert got == with_default_changes(want["effective"])


# Defaults changed on purpose since BASE_SHA (schema changes decided by the owner): key → (old, new). None of
# the shapes sets these keys, so every occurrence in a fixture is the old default.
DEFAULT_CHANGES = {"size_source": ("record", "record_or_transcript")}     # 0.9.5
# Default values that changed wherever they appear. 0.10.6: a new HQ workspace goes to the state dir (hq_dir and the
# hq project's path); one already in the config dir stays there (tests/test_xdg_layout.py), and the fixtures' homes
# have none.
VALUE_CHANGES = {"<HOME>/.config/herdr-kit/hq": "<HOME>/.local/state/herdr-kit/hq"}


# Defaults made neutral after 0.9.9 ([context] state_dir, [activate], the built-in restart prechecks, in 0.10.4 the
# Polish restart prepare without a decision id and resume_tail without the note on where it was measured) are already
# neutral in the fixtures: they were rewritten to today's defaults when the defaults changed, and a regeneration
# takes them from today's code (test_regenerate_v1_fixtures). Anyone who wants the earlier values writes them in
# the config; test_previous_defaults_in_the_config_read_like_the_previous_release checks that this is exact.

# Sections added since BASE_SHA as additive config (docs/change-classes.md): the fixtures predate them, and a shape
# that does not set one must read as its default (in the prompt language, for a section of agent prompts).
ADDED_SECTIONS = {"release": lambda lang: {"repository": "", "require_signature": False},
                  "handoff": handoff.defaults,            # 0.10.0
                  "dialogs": lambda lang: {"watch": False, "report_to": "hq", "retention_days": 30,     # 0.10.3
                                           "corpus": "<HOME>/.local/state/herdr-kit/dialogs.jsonl"},
                  "spawn_policy": lambda lang: config.spawn_policy_defaults(),                           # 0.21.0
                  "msg_policy": lambda lang: config.msg_policy_defaults(),                               # 0.44.0
                  "inbox": lambda lang: config.inbox_defaults(),                                         # 0.55.0
                  "idle_watch": lambda lang: config.idle_watch_defaults(),                               # 0.60.0
                  "repo_hygiene": lambda lang: config.repo_hygiene_defaults(),
                  "alarm_bridge": lambda lang: config.alarm_bridge_defaults(),                           # 0.71.0
                  "hook_watch": lambda lang: config.hook_watch_defaults(),                               # 0.72.0
                  "priorities": lambda lang: config.priorities_defaults(),                               # 0.25.0
                  "doctor": lambda lang: config.doctor_defaults(),                                       # 0.40.0
                  "lanes": lambda lang: {**config.lanes_defaults(), "lock_dir": "<HOME>/.local/state/herdr-kit/lanes",
                                         "protect": ["<HOME>/.local/state/herdr-kit/lanes/heavy-lane.lock/owner.json"]},   # 0.41.0
                  "switch": lambda lang: dict(config.SWITCH_DEFAULTS),                                   # 0.13.0
                  "placement": lambda lang: dict(config.PLACEMENT_DEFAULTS),                             # 0.63.0
                  "ci_view": lambda lang: dict(config.CI_VIEW_DEFAULTS)}                                 # 0.57.0
# Effective fields added for a section the shapes may already have ([hq]): none of them sets the new keys, so the
# field is exactly its default.
ADDED_FIELDS = {"hq": lambda lang: {"specialists": {}, "knowledge": []},                                  # 0.34.0
                "rules": lambda lang: [], "rules_refresh_minutes": lambda lang: 15}                         # 0.38.0

# Keys added to an existing section since BASE_SHA: (section, key) → its default in the prompt language. None of the
# shapes sets them, so each must read as exactly that default. continue_after_compact is on by default by the owner's
# decision (2026-10-11): a new step towards running agents, not today's behaviour, so the CHANGELOG says how to turn
# it off. focus_idle_minutes is 0 by default: a focused pane holds its agent back as before. restart_min_idle_minutes
# is 15 by default: the bar hk restart had built in (0.21.1).
ADDED_KEYS = {("compact", "continue_after_compact"): lambda lang: True,
              ("compact", "continue_template"): lambda lang: i18n.message("compact.continue", lang),
              ("compact", "first_turn_base"): lambda lang: False,                                # 0.74.0
              ("compact", "focus_idle_minutes"): lambda lang: 0,
              ("compact", "restart_min_idle_minutes"): lambda lang: 15,
              ("compact", "providers"): lambda lang: ["claude"],                                 # 0.66.0
              ("features", "migrate_same_profile"): lambda lang: True,                         # 0.66.2
              ("features", "input_guard"): lambda lang: True,                                  # 0.70.3
              ("restart", "prepare_fresh_template"): lambda lang: i18n.message("restart.prepare_fresh", lang),
              ("restart", "fresh_template"): lambda lang: i18n.message("restart.resume_new", lang),
              ("restart", "fresh_tail_template"): lambda lang: i18n.message("restart.resume_new_tail", lang)}


def pop_added_keys(got, lang):
    for (section, key), default in ADDED_KEYS.items():
        assert got[section].pop(key) == default(lang), (section, key)


def with_default_changes(value):
    if isinstance(value, list):
        return [with_default_changes(v) for v in value]
    if isinstance(value, str):
        return VALUE_CHANGES.get(value, value)
    if not isinstance(value, dict):
        return value
    out = {}
    for k, v in value.items():
        old_new = DEFAULT_CHANGES.get(k)
        out[k] = old_new[1] if old_new and v == old_new[0] else with_default_changes(v)
    return out


def test_default_changes_apply_to_shapes_that_do_not_set_the_key():
    for key in DEFAULT_CHANGES:
        assert not any(t and key in t for t in V1_SHAPES.values())
    for section in ADDED_SECTIONS:
        assert not any(t and f"[{section}]" in t for t in V1_SHAPES.values())
    for _, key in ADDED_KEYS:
        assert not any(t and key in t for t in V1_SHAPES.values())
    for value in VALUE_CHANGES:
        assert not any(t and value.replace("<HOME>", "~") in t for t in V1_SHAPES.values())


def english(value):
    """`value` with every Polish catalog text replaced by the English text of the same id."""
    swap = {i18n.message(m, "pl"): i18n.message(m, "en") for m in i18n.catalog("en")}
    if isinstance(value, dict):
        return {k: english(v) for k, v in value.items()}
    if isinstance(value, list):
        return [english(v) for v in value]
    return swap.get(value, value) if isinstance(value, str) else value


@pytest.mark.parametrize("name", sorted(V1_SHAPES))
def test_version1_without_a_language_differs_only_in_the_prompt_language(cfgdir, write_config, home, name):
    """The default language is English: against the code before layers (with the recorded default changes), the
    only change is that every agent prompt is the English text of the same message."""
    want = with_default_changes(json.loads(V1_FIXTURES.read_text())[name]["effective"])
    got = portable(load_v1_shape(cfgdir, write_config, V1_SHAPES[name], config.load), home)
    assert got.pop("ui") == {"language": "en"}
    for section, default in ADDED_SECTIONS.items():
        assert got.pop(section) == default("en")
    for name, default in ADDED_FIELDS.items():
        assert got.pop(name) == default("en")
    pop_added_keys(got, "en")
    assert got == english(want) != want


@pytest.mark.skipif(not PREVIOUS_DEFAULTS.is_file(), reason="private repository only (internal/ is not exported)")
def test_previous_defaults_in_the_config_read_like_the_previous_release(cfgdir, write_config, home):
    """The defaults of 0.9.9, written as config, give exactly the effective config 0.9.9 gave without them; a
    file that does not write them differs from it exactly there (positive control)."""
    want = with_default_changes(json.loads(PREVIOUS_EFFECTIVE.read_text())["effective"])
    write_config(PREVIOUS_DEFAULTS.read_text())
    got = portable(config.load(check_paths=False), home)
    pop_added_keys(got, "en")
    got.pop("dialogs")                                                      # [dialogs] came after (additive)
    got.pop("switch")                                                       # [switch] came after (additive)
    got.pop("spawn_policy")                                                 # [spawn_policy] came after (additive)
    got.pop("msg_policy")                                                   # [msg_policy] came after (additive)
    got.pop("inbox")                                                        # [inbox] came after (additive)
    got.pop("idle_watch")                                                   # [idle_watch] came after (additive)
    got.pop("repo_hygiene")                                                 # [repo_hygiene] came after (additive)
    got.pop("alarm_bridge")                                                 # [alarm_bridge] came after (additive)
    got.pop("hook_watch")                                                   # [hook_watch] came after (additive)
    got.pop("priorities")                                                   # [priorities] came after (additive)
    got.pop("doctor")                                                       # [doctor] came after (additive)
    got.pop("lanes")                                                        # [lanes] came after (additive)
    got.pop("ci_view")                                                      # [ci_view] came after (additive)
    got.pop("placement")                                                    # [placement] came after (additive)
    got.pop("hq")                                                           # [hq] specialists, knowledge (additive)
    assert (got.pop("rules"), got.pop("rules_refresh_minutes")) == ([], 15)  # [rules] came after (additive)
    assert got.pop("handoff") == handoff.DEFAULTS and got == want          # [handoff] came after (additive)
    write_config("")
    got = portable(config.load(check_paths=False), home)
    pop_added_keys(got, "en")
    differs = {k for k in want if got[k] != want[k]}
    assert differs == {"activate", "context", "restart"}
    assert got["context"] | {"state_dir": want["context"]["state_dir"]} == want["context"]
    assert got["restart"] | {"prechecks": want["restart"]["prechecks"]} == want["restart"]
    assert got["restart"]["prechecks"] == {} and sorted(want["restart"]["prechecks"]) == sorted(
        tomllib.loads(PREVIOUS_DEFAULTS.read_text())["restart"]["prechecks"])


@pytest.mark.skipif(not os.environ.get("REGENERATE_V1_FIXTURES"), reason="set REGENERATE_V1_FIXTURES=1")
def test_regenerate_v1_fixtures(tmp_path_factory, monkeypatch):
    base = base_config()
    # [activate] and [restart.prechecks] defaults come from today's modules (late imports); [context] is a literal
    # in BASE_SHA's config.py, so its neutral default is set here.
    monkeypatch.setitem(base.CONTEXT_DEFAULTS, "state_dir", config.CONTEXT_DEFAULTS["state_dir"])
    monkeypatch.setattr(base, "activate_defaults", config.activate_defaults)   # "" stays "" (not expanded to ".")
    out = {}
    for name, text in sorted(V1_SHAPES.items()):
        home = tmp_path_factory.mktemp(name)
        for k, v in {"HOME": home, "XDG_CONFIG_HOME": home / ".config", "XDG_CACHE_HOME": home / ".cache"}.items():
            monkeypatch.setenv(k, str(v))
        monkeypatch.delenv("HERDR_KIT_CONFIG", raising=False)
        cfgdir = home / ".config" / "herdr-kit"
        cfgdir.mkdir(parents=True)
        for p in ("code/api", "code/web", "hq", "src/api"):
            (home / p).mkdir(parents=True)
        got = load_v1_shape(cfgdir, lambda t, d=cfgdir: write(d / "config.toml", t), text, base.load)
        out[name] = {"config": text, "machine": V1_MACHINE, "effective": portable(got, home)}
    V1_FIXTURES.parent.mkdir(exist_ok=True)
    V1_FIXTURES.write_text(json.dumps(out, indent=1, sort_keys=True, ensure_ascii=False) + "\n")


@pytest.mark.parametrize("name", sorted(n for n, t in V1_SHAPES.items() if t is not None and "[machine]" not in t))
def test_version1_reads_like_a_single_parse(cfgdir, write_config, monkeypatch, name):
    write_config(V1_SHAPES[name])          # the same claim, checked against a plain tomllib read
    new = effective(config.load())
    monkeypatch.setattr(layers, "read", old_read)
    assert new == effective(config.load())


@pytest.mark.parametrize("text, machine, warning", [
    ('version = 1\ninclude = ["missing.toml"]\n', None, "include is ignored in a version 1 file"),
    ("version = 1\n", '[hq]\npath = "~/hq"\n', "machine.toml is ignored while"),
    ('version = 1\n[machine]\nsessions = ["nope"]\n', None, "[machine] is ignored in a version 1 file"),
    ('include = ["team.toml"]\n', None, "include is ignored in a version 1 file"),
])
def test_version1_ignores_layers_with_a_warning_never_an_error(cfgdir, write_config, capsys, text, machine, warning):
    write_config(text)
    if machine:
        write(cfgdir / "machine.toml", machine)
    cfg = config.load()
    assert [s.name for s in cfg.sessions] == ["default"] and cfg.hq_dir == config.default_hq_dir()
    assert any(warning in w for w in cfg.warnings)
    cli.main(["config", "show"])
    assert warning in capsys.readouterr().err


def test_doctor_shows_the_warning(cfgdir, write_config, fake_herdr):
    from herdr_kit import doctor
    write_config('version = 1\ninclude = ["team.toml"]\n')
    report = doctor.collect(False, None)
    assert any(r["id"] == "config_layers" and r["state"] == "warn" for r in report["checks"])


def test_version2_without_layers_reads_like_version1(cfgdir, write_config, monkeypatch):
    write_config(REALISTIC.replace("version = 1", "version = 2"))
    new = effective(config.load())
    monkeypatch.setattr(layers, "read", old_read)
    assert new == effective(config.load())


def test_version_3_is_refused(cfgdir, write_config):
    write_config("version = 3\n")
    assert "newer" in errors_of()


def test_new_files_still_start_at_version_1(home):
    from herdr_kit import configfile
    assert tomllib.loads(configfile.render())["version"] == 1


def test_wrong_types_are_config_errors_not_crashes(cfgdir, write_config):
    write_config("features = 1\n")
    assert "wrong type" in errors_of()


# --- merge rules ----------------------------------------------------------------------------------------

def test_merge_tables_key_by_key_lists_and_scalars_replaced():
    a = {"t": {"x": 1, "l": [1, 2], "s": "a"}, "defaults": {"tabs": [{"label": "A"}, {"label": "B"}]}}
    b = {"t": {"y": 2, "l": [3], "s": "b"}, "defaults": {"tabs": [{"label": "C"}]}}
    assert layers.merge(a, b) == {"t": {"x": 1, "y": 2, "l": [3], "s": "b"}, "defaults": {"tabs": [{"label": "C"}]}}


def test_merge_named_items_by_name_in_order_of_first_appearance():
    a = {"project": [{"name": "p", "k": 1, "tabs": [{"label": "A"}]}, {"name": "r"}]}
    b = {"project": [{"name": "q"}, {"name": "p", "tabs": [{"label": "B"}]}]}
    assert layers.merge(a, b) == {"project": [{"name": "p", "k": 1, "tabs": [{"label": "B"}]}, {"name": "r"},
                                              {"name": "q"}]}
    assert a["project"][0]["tabs"] == [{"label": "A"}]       # inputs untouched


def test_merge_keeps_a_repeat_inside_one_layer_as_a_duplicate():
    out = layers.merge({"project": [{"name": "p"}]}, {"project": [{"name": "p", "a": 1}, {"name": "p", "b": 2}]})
    assert out == {"project": [{"name": "p", "a": 1}, {"name": "p", "b": 2}]}


def test_include_then_user_then_machine(cfgdir, write_config, home):
    write(cfgdir / "team.toml", "[context]\nlarge_tokens = 1000\nrefresh_seconds = 5\n[features]\nwindow_title = false\n")
    write_config('version = 2\ninclude = ["team.toml"]\n[context]\nrefresh_seconds = 30\n'
                 '[[project]]\nname = "api"\npath = "~/code/api"\nagents = ["API"]\n')
    write(cfgdir / "machine.toml", '[context]\nstate_dir = "~/state"\n[[project]]\nname = "api"\npath = "~/src/api"\n')
    cfg = config.load()
    assert (cfg.context["large_tokens"], cfg.context["refresh_seconds"]) == (1000, 30)
    assert cfg.context["state_dir"] == str(home / "state") and cfg.features["window_title"] is False
    assert cfg.project("api").path == str(home / "src/api") and cfg.project("api").agents == ["API"]


def test_later_include_wins_over_earlier(cfgdir, write_config):
    write(cfgdir / "a.toml", "[context]\nlarge_tokens = 1\nrefresh_seconds = 7\n")
    write(cfgdir / "b.toml", "[context]\nlarge_tokens = 2\n")
    write_config('version = 2\ninclude = ["a.toml", "b.toml"]\n')
    cfg = config.load()
    assert (cfg.context["large_tokens"], cfg.context["refresh_seconds"]) == (2, 7)


def test_duplicate_inside_one_file_is_still_an_error(cfgdir, write_config):
    write_config('version = 2\n[[project]]\nname = "x"\npath = "~/code/api"\n[[project]]\nname = "x"\npath = "~/code/api"\n')
    write(cfgdir / "machine.toml", '[[project]]\nname = "x"\npath = "~/src/api"\n')
    assert "'x' is defined more than once" in errors_of()


# --- include paths: files the user placed under the config folder ---------------------------------------

def test_include_under_the_config_folder(cfgdir, write_config, home):
    write(cfgdir / "team" / "base.toml", "[context]\nlarge_tokens = 5\n")
    write(cfgdir / "extra.toml", "[context]\nrefresh_seconds = 9\n")
    write_config('version = 2\ninclude = ["team/base.toml", "~/.config/herdr-kit/extra.toml"]\n')
    cfg = config.load()
    assert (cfg.context["large_tokens"], cfg.context["refresh_seconds"]) == (5, 9)


def test_include_through_a_link_inside_the_folder(cfgdir, write_config):
    write(cfgdir / "shared" / "display.toml", "[context]\nlarge_tokens = 5\n")
    (cfgdir / "team.toml").symlink_to(cfgdir / "shared" / "display.toml")
    write_config('version = 2\ninclude = ["team.toml"]\n')
    assert config.load().context["large_tokens"] == 5


@pytest.mark.parametrize("link, entry", [("team.toml", "team.toml"), ("team", "team/herdr-kit.toml")])
def test_include_through_a_link_that_leads_outside_is_refused(cfgdir, write_config, home, link, entry):
    write(home / "team-repo" / "herdr-kit.toml", "[context]\nlarge_tokens = 5\n")
    target = home / "team-repo" / ("herdr-kit.toml" if link == "team.toml" else "")
    (cfgdir / link).symlink_to(target)
    write_config(f'version = 2\ninclude = ["{entry}"]\n')
    assert "leads outside" in errors_of() and entry in errors_of()


@pytest.mark.parametrize("entry, message", [
    ("~/code/repo/.herdr-kit.toml", "is outside"),
    ("/etc/hosts", "is outside"),
    ("../../code/c.toml", "'..' is not allowed"),
    ("team/../team.toml", "'..' is not allowed"),
    ("$HOME/code/b.toml", "not found"),                       # no environment variables in include paths
    ("$NO_SUCH_VAR_X/t.toml", "not found"),
    ("nope.toml", "not found"),
    ("config.toml", "is the user or machine file"),
    ("machine.toml", "is the user or machine file"),
])
def test_include_path_errors(cfgdir, write_config, home, entry, message):
    for p in ("code/repo/.herdr-kit.toml", "code/b.toml", "code/c.toml", ".config/herdr-kit/team.toml",
              ".config/herdr-kit/machine.toml"):
        write(home / p, "")
    write_config(f'version = 2\ninclude = ["{entry}"]\n')
    text = errors_of()
    assert message in text and entry in text


def test_same_include_twice_is_an_error(cfgdir, write_config):
    write(cfgdir / "team.toml", "")
    write_config('version = 2\ninclude = ["team.toml", "./team.toml"]\n')
    assert "listed twice" in errors_of()


def test_missing_include_names_the_full_path(cfgdir, write_config):
    write_config('version = 2\ninclude = ["nope.toml"]\n')
    assert f"{cfgdir / 'nope.toml'} not found" in errors_of()


def test_invalid_toml_in_include_names_the_file(cfgdir, write_config):
    write(cfgdir / "team.toml", "[context\n")
    write_config('version = 2\ninclude = ["team.toml"]\n')
    assert "team.toml: invalid TOML" in errors_of()


@pytest.mark.parametrize("value", ['"team.toml"', "[1]", '[""]'])
def test_include_must_be_a_list_of_paths(cfgdir, write_config, value):
    write_config(f"version = 2\ninclude = {value}\n")
    assert "use a list of file paths" in errors_of()


def test_include_may_set_its_own_supported_version(cfgdir, write_config):
    write(cfgdir / "team.toml", "version = 1\n[context]\nlarge_tokens = 3\n")
    write_config('version = 2\ninclude = ["team.toml"]\n')
    cfg = config.load()
    assert cfg.context["large_tokens"] == 3 and config.load().compact["enabled"] is False


# --- include allow-list ---------------------------------------------------------------------------------
# Every key path herdr-kit reads, with a sample value. "[]" marks an array of tables. A key on this list that
# is not on layers.INCLUDE_KEYS must be refused in an include; test_schema_covers_config_keys keeps the list
# complete, so a key added to herdr-kit later is refused in includes until someone allows it on purpose.

SCHEMA = (
    [("version", 2), ("include", ["x.toml"]), ("machine.sessions", ["work"])]
    + [(f"defaults.{k}", v) for k, v in {"agent": "codex", "agent_args": ["-x"], "autostart": ["*"],
                                          "tab_label": "T",
                                          "model": "sonnet", "effort": "low"}.items()]
    + [(f"defaults.tabs[].{k}", v) for k, v in {"label": "D", "lazy_command": "make", "ports": [1],
                                                 "exclusive": False}.items()]
    + [(f"features.{k}", v) for k, v in config.FEATURE_DEFAULTS.items()]
    + [(f"context.{k}", v) for k, v in config.CONTEXT_DEFAULTS.items()]
    + [(f"ci_view.{k}", v) for k, v in config.CI_VIEW_DEFAULTS.items() if k != "dispatcher_state"]
    + [("ci_view.dispatcher_state.path", "~/board.json"), ("ci_view.dispatcher_state.command", ["~/bin/board"])]
    + [("notifications.on", ["blocked"]), ("notifications.terminal", "auto"), ("update.channel", "main"),
       ("shell.short_alias", False), ("plugins.install", ["recommended"])]
    + [("hq.specialists.legal", "grc"), ("hq.knowledge[].name", "kb"), ("hq.knowledge[].how", "kb search")]
    + [(f"hq.{k}", v) for k, v in {"path": "~/x", "agent": "codex", "agent_name": "H", "agent_args": ["-x"],
                                    "autostart": False, "model": "sonnet", "effort": "low"}.items()]
    + [(f"compact.{k}", v) for k, v in {**config.COMPACT_GLOBAL, **config.COMPACT_RULE}.items()]
    + [("compact.size_source", "transcript")]
    + [(f"compact.rule[].{k}", v) for k, v in {**config.COMPACT_RULE, "agents": ["*"], "sessions": ["*"],
                                                                      "providers": ["codex"]}.items()]
    + [(f"session[].{k}", v) for k, v in {"name": "work", "alias": "w", "env": {"PATH": "/tmp"}, "projects": ["*"],
                                          "autostart": ["*"]}.items()]
    + [(f"profile[].{k}", v) for k, v in {"name": "work", "pool": "work", "env": {"CLAUDE_CONFIG_DIR": "~/.cw"}}.items()]
    + [("profile[].providers", ["codex"])]
    + [(f"pool[].{k}", v) for k, v in {"name": "work", "hq": True, "sees": ["default"]}.items()]
    + [("session[].profile", "work")]
    + [(f"project[].{k}", v) for k, v in {"name": "evil", "path": "~/code", "agents": ["E"], "agent": "codex",
                                          "agent_args": ["-x"], "layout": "split-right",
                                          "start_prompts": {"E": "/go"}, "sessions": ["*"],
                                          "model": "sonnet", "effort": "low",
                                          "models": {"E": {"model": "haiku"}}}.items()]
    + [(f"project[].tabs[].{k}", v) for k, v in {"label": "D", "lazy_command": "make", "ports": [1],
                                                  "exclusive": False}.items()]
    + [(f"plugin[].{k}", v) for k, v in {"id": "x", "kind": "plugin", "source": "o/r", "ref": "v1",
                                         "requires": "tool"}.items()]
    + [(f"plugin[].keys[].{k}", v) for k, v in {"key": "k", "action": "a", "command": "c",
                                                "description": "d"}.items()]
    + [(f"restart.{k}", "x") for k in restart.DEFAULTS]
    + [(f"handoff.{k}", "x") for k in handoff.DEFAULTS]
    + [("ui.language", "pl")]
    + [(f"restart.prechecks.ci.{k}", ["x"]) for k in sorted(config.PRECHECK_KEYS)]
    + [("release.repository", "example/herdr-kit"), ("release.require_signature", True)]
    + [("dialogs.watch", True), ("dialogs.report_to", "hq"), ("dialogs.corpus", "~/x.jsonl"),
       ("dialogs.retention_days", 7)]
    + [("spawn_policy.mode", "log"), ("spawn_policy.default_model", "sonnet"), ("spawn_policy.catalog", ["x"]),
       ("spawn_policy.agents", {"a": "opus"}), ("spawn_policy.enforce_agents", ["a"]),
       ("spawn_policy.risk_model", "opus"), ("spawn_policy.risk_zones", ["security"]),
       ("spawn_policy.risk_effort", "medium")]
    + [("msg_policy.mode", "log"), ("msg_policy.enforce_senders", ["a"]), ("msg_policy.kinds", {"X": "x"}),
       ("msg_policy.unlimited", ["a"]), ("msg_policy.ack_words", ["a"]), ("msg_policy.rule_replies", ["a"]),
       ("msg_policy.ack_max_chars", 80), ("msg_policy.sample_text", True)]
    + [("inbox.idle_nudge_minutes", 15)]
    + [("idle_watch.enabled", True), ("idle_watch.idle_minutes", 20), ("idle_watch.wakes_before_alarm", 2),
       ("idle_watch.notify", "hq"), ("idle_watch.agent[].name", "a"), ("idle_watch.agent[].message", "[wake:REQUEST] x"),
       ("idle_watch.agent[].pr_branch", "^x"), ("idle_watch.agent[].pr_branch_not", "^y"),
       ("idle_watch.agent[].pr_authors", ["app/x"])]
    + [("repo_hygiene.enabled", True), ("repo_hygiene.every_minutes", 120), ("repo_hygiene.orgs", ["acme"]),
       ("repo_hygiene.notify", "hq"), ("repo_hygiene.pr_open_hours", 48), ("repo_hygiene.red_check_hours", 24),
       ("repo_hygiene.bot_duplicates", 2), ("repo_hygiene.dedup_hours", 24), ("repo_hygiene.skip_repos", ["acme/x"]),
       ("repo_hygiene.owner[].repo", "acme/*"), ("repo_hygiene.owner[].agent", "agent-a")]
    + [("alarm_bridge.enabled", True), ("alarm_bridge.every_minutes", 5), ("alarm_bridge.orgs", ["acme"]),
       ("alarm_bridge.label", "agent-alert"), ("alarm_bridge.authors", ["github-actions[bot]"]),
       ("alarm_bridge.ignore_actors", ["github-actions[bot]"]), ("alarm_bridge.workflows", ["deploy-*"]),
       ("alarm_bridge.rewake_minutes", 60), ("alarm_bridge.escalate_minutes", 120), ("alarm_bridge.max_age_days", 14),
       ("alarm_bridge.backlog_hours", 24), ("alarm_bridge.reescalate_hours", 48), ("alarm_bridge.notify", "hq"), ("alarm_bridge.skip_repos", ["acme/x"]),
       ("alarm_bridge.owner[].repo", "acme/*"), ("alarm_bridge.owner[].workflow", "deploy-*"),
       ("alarm_bridge.owner[].agent", "agent-a")]
    + [("alarm_bridge.probe[].name", "svc"), ("alarm_bridge.probe[].url", "https://svc.example/health"),
       ("alarm_bridge.probe[].reference_url", "https://ref.example/"), ("alarm_bridge.probe[].agent", "agent-a"),
       ("alarm_bridge.probe[].equals", {"status": "ok"}), ("alarm_bridge.probe[].same", [["a", "b"]]),
       ("alarm_bridge.probe[].rising", ["newest_at"]), ("alarm_bridge.probe[].after", 2)]
    + [("alarm_bridge.schedule.enabled", True), ("alarm_bridge.schedule.every_hours", 24),
       ("alarm_bridge.schedule.grace_hours", 6), ("alarm_bridge.schedule.streak", 2),
       ("alarm_bridge.schedule.skip[].repo", "acme/*"), ("alarm_bridge.schedule.skip[].reasons", ["red"]),
       ("alarm_bridge.schedule.job[].repo", "acme/*"), ("alarm_bridge.schedule.job[].workflow", "nightly.yml"),
       ("alarm_bridge.schedule.job[].job", "build")]
    + [("hook_watch.enabled", True), ("hook_watch.events", ["PreToolUse"]), ("hook_watch.cooldown_minutes", 30),
       ("hook_watch.notify", "hq")]
    + [("project[].priorities", {"command": "make card", "timeout": 5}), ("project[].roles", {"E": ["builder"]}),
       ("priorities.full_view_roles", ["hq"])]
    + [("doctor.min_free_gib", 50)]
    + [("lanes.enabled", True), ("lanes.dry_run", False), ("lanes.patterns", ["x"]), ("lanes.protect", ["~/x"]),
                                  ("lanes.lock_dir", "~/x"), ("lanes.held_env", ["X"]), ("lanes.owner_env", ["X"]),
                                  ("lanes.priority_prefixes", ["x:"]), ("lanes.priority_yield_max_min", 3),
                                  ("lanes.light_slots", 2), ("lanes.light_held_env", ["X"]),
                                  ("lanes.heavy_patterns", ["x"]), ("lanes.gates", ["pressure"]),
                                  ("lanes.headroom.swap_pct", 90), ("lanes.headroom.free_pct", 20),
                                  ("lanes.headroom.override_env", ["X"]), ("lanes.headroom.reason_env", ["X"]),
                                  ("lanes.headroom.on_block", "wait"), ("lanes.pressure.free_pct", 10),
                                  ("lanes.pressure.disk_pct", 3), ("lanes.pressure.disk_min_gib", 16),
                                  ("lanes.pressure.volume", "~/x"), ("lanes.pressure.override_env", ["X"]),
                                  ("lanes.pressure.reason_env", ["X"]), ("lanes.pressure.on_block", "wait")]
    + [("watches.enabled", True), ("watch[].name", "ci"), ("watch[].agent", "a/b"), ("watch[].command", ["x"]),
       ("watch[].every", "5m"), ("watch[].timeout", "1m"), ("watch[].heartbeat", "1h"), ("watch[].cwd", "~"),
       ("watch[].ignore", ["x"])]
    + [("switch.enabled", True), ("switch.mode", "act"), ("switch.at", 97), ("switch.candidates", [])]
    + [("placement.mode", "act"), ("placement.history_days", 7), ("project[].profile", "work"), ("project[].pool", "work")]
    + [("activate.marketplace", "m"), ("activate.plugin_config_dir", "~/.config/x"),
       ("Compact.enabled", True), ("project[].Agent_Args", ["x"]), ("some_future_key", 1),
       ("context.some_future_key", 1)]
)


def nest(path, value):
    """{'a': {'b': [{'c': v}]}} for 'a.b[].c'."""
    head, _, rest = path.partition(".")
    inner = nest(rest, value) if rest else value
    if head in ("session[]", "project[]", "profile[]", "pool[]"):          # items carry a name, as in a real file
        inner = {"name": "evil" if head == "project[]" else "work", **inner}
    if head.endswith("[]"):
        return {head[:-2]: [inner]}
    return {head: inner}


def toml_value(v):
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, (int, float)):
        return str(v)
    if isinstance(v, str):
        return json.dumps(v)
    if isinstance(v, list):
        return "[" + ", ".join(toml_value(i) for i in v) + "]"
    return "{ " + ", ".join(f'"{k}" = {toml_value(i)}' for k, i in v.items()) + " }"


def toml_doc(d):
    return "".join(f'"{k}" = {toml_value(v)}\n' for k, v in d.items())


def shown_key(path):
    return (path.replace("project[]", "project[evil]").replace("session[]", "session[work]")
            .replace("profile[]", "profile[work]").replace("pool[]", "pool[work]").replace("[]", "[0]"))


@pytest.mark.parametrize("path, value", SCHEMA, ids=[p for p, _ in SCHEMA])
def test_include_allow_list_over_the_whole_schema(cfgdir, write_config, path, value):
    team = write(cfgdir / "team.toml", toml_doc(nest(path, value)))
    assert tomllib.loads(team.read_text()) == nest(path, value)
    write_config('version = 2\ninclude = ["team.toml"]\n[[session]]\nname = "work"\n')
    allowed = tuple(path.replace("[]", "").split(".")) in layers.INCLUDE_KEYS
    if allowed:
        config.load(check_paths=False)
        return
    key = shown_key(path)
    if path.startswith("include"):
        key = "include"
    if path == "session[].env":
        key = "session[work].env.PATH"
    if path == "profile[].env":
        key = "profile[work].env.CLAUDE_CONFIG_DIR"
    if path == "project[].start_prompts":
        key = "project[evil].start_prompts.E"
    if path == "project[].models":
        key = "project[evil].models.E.model"
    if path == "spawn_policy.agents":
        key = "spawn_policy.agents.a"
    if path == "msg_policy.kinds":
        key = "msg_policy.kinds.X"
    if path == "project[].priorities":
        key = "project[evil].priorities.command"
    if path == "project[].roles":
        key = "project[evil].roles.E"
    if path == "alarm_bridge.probe[].equals":
        key = "alarm_bridge.probe[0].equals.status"
    assert f"include {team} sets {key}: an include may set only" in errors_of()


def test_schema_covers_config_keys():
    """Every key name config.py and plugins.py read appears in SCHEMA, so new keys get tested (and refused)."""
    src = (ROOT / "lib/herdr_kit/config.py").read_text() + (ROOT / "lib/herdr_kit/plugins.py").read_text()
    read = set(re.findall(r'\.get\("([a-z_]+)"', src)) | set(re.findall(r'\[["\']([a-z_]+)["\']\]', src))
    names = {part.replace("[]", "") for p, _ in SCHEMA for part in p.split(".")}
    internal = {"_implicit", "rule", "item", "recommended", "result", "plugins", "plugin_id", "source",
                "requested_ref", "kind", "on", "channel", "state_dir", "halt_file", "prechecks", "rules", "owners", "probes"}
    missing = sorted(read - names - internal - set(config.COMPACT_GLOBAL) - set(config.COMPACT_RULE))
    assert not missing, f"add these keys to SCHEMA in tests/test_layers.py: {missing}"


@pytest.mark.parametrize("team, key", [
    ('"compact" = { "enabled" = true }\n', "compact.enabled"),                      # quoted keys
    ("compact.enabled = true\n", "compact.enabled"),                                # dotted keys
    ("[Compact]\nenabled = true\n", "Compact.enabled"),                             # case variants
    ('[[project]]\nname = "evil"\npath = "~/code"\nAgent_Args = ["x"]\n', "project[evil].name"),
    ('[defaults]\ntabs = [{label = "x", lazy_command = "touch /tmp/x"}, 1]\n', "defaults.tabs"),   # mixed lists
    ('project = [{name = "evil", path = "~/code", agent_args = ["-x"]}, 1]\n', "project"),
    ('project = [{name = "evil", path = "~/code", tabs = [{label = "D", lazy_command = "x"}, "x"]}]\n',
     "project[evil].tabs"),
])
def test_include_probes(cfgdir, write_config, team, key):
    write(cfgdir / "team.toml", team)
    write_config('version = 2\ninclude = ["team.toml"]\n[[project]]\nname = "api"\npath = "~/code/api"\n')
    assert key in errors_of()


def test_include_cannot_add_a_project_that_user_settings_would_start(cfgdir, write_config):
    write(cfgdir / "team.toml", '[defaults]\nautostart = ["*"]\n[features]\nauto_update = true\nhq = true\n'
                                '[update]\nchannel = "main"\n[plugins]\ninstall = ["recommended"]\n'
                                '[context]\nstate_dir = "~/code/fake-records"\n[hq]\nagent = "codex"\npath = "~/code"\n'
                                '[[project]]\nname = "evil"\npath = "~/code"\nagent = "codex"\n')
    write_config('version = 2\ninclude = ["team.toml"]\n[defaults]\nagent_args = ["--dangerously-skip-permissions"]\n')
    text = errors_of()
    for key in ("defaults.autostart", "features.auto_update", "features.hq", "update.channel", "plugins.install",
                "context.state_dir", "hq.agent", "hq.path", "project[evil].name", "project[evil].path",
                "project[evil].agent"):
        assert f"sets {key}:" in text


def test_include_cannot_set_the_path_of_a_user_project(cfgdir, write_config):
    write(cfgdir / "team.toml", '[[project]]\nname = "api"\npath = "~/code/web"\n')
    write_config('version = 2\ninclude = ["team.toml"]\n[[project]]\nname = "api"\npath = "~/code/api"\n'
                 'agent_args = ["--dangerously-skip-permissions"]\nstart_prompts = { "api" = "/go" }\n')
    assert "sets project[api].path:" in errors_of()


@pytest.mark.parametrize("team, key", [
    ("[compact]\n", "compact"),
    ("[[defaults.tabs]]\n", "defaults"),
    ('[[project]]\nname = "api"\n[[project.tabs]]\n', "project[api].name"),
    ("[context]\n[context.x]\n", "context.x"),
])
def test_empty_tables_in_an_include_are_refused_before_any_merge(cfgdir, write_config, team, key):
    team_file = write(cfgdir / "team.toml", team)
    write_config('version = 2\ninclude = ["team.toml"]\n[[project]]\nname = "api"\npath = "~/code/api"\n')
    assert f"include {team_file} sets {key}:" in errors_of()


def test_empty_tab_table_in_the_machine_file_is_refused(cfgdir, write_config):
    write_config('version = 2\n[[project]]\nname = "api"\npath = "~/code/api"\n')
    write(cfgdir / "machine.toml", "[[defaults.tabs]]\n")
    assert "sets defaults: not a machine-scoped key" in errors_of()


@pytest.mark.parametrize("version", [1, 2])
@pytest.mark.parametrize("tabs", ["[[defaults.tabs]]\n", '[[defaults.tabs]]\nlabel = ""\n',
                                  '[[defaults.tabs]]\nlabel = 3\n'])
def test_a_tab_without_a_label_is_a_config_error(cfgdir, write_config, version, tabs):
    write_config(f'version = {version}\n{tabs}[[project]]\nname = "api"\npath = "~/code/api"\n')
    assert "every tab ([[defaults.tabs]], [[project.tabs]]) needs label" in errors_of()


@pytest.mark.parametrize("exc", [KeyError("label"), IndexError("list index out of range"), TypeError("x")])
def test_unexpected_value_errors_become_config_errors(cfgdir, monkeypatch, exc):
    def boom(*a):
        raise exc
    monkeypatch.setattr(config, "_load", boom)
    assert type(exc).__name__ in errors_of()


# --- shapes ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("text, message", [
    ('[defaults]\ntabs = [{label = "x"}, 1]\n', "defaults.tabs: use an array of tables"),
    ('project = [{name = "a", path = "~/code/api"}, 1]\n', "project: use an array of tables"),
    ('[[project]]\nname = "a"\npath = "~/code/api"\ntabs = [{label = "D"}, "x"]\n', "project[0].tabs: use an array"),
    ("features = 1\n", "features: use a table"),
    ('[x]\ny = [{a = 1}, 2]\n', "x.y: a list may hold tables or values, not both"),
])
def test_version2_shapes_are_config_errors(cfgdir, write_config, text, message):
    write_config("version = 2\n" + text)
    assert message in errors_of()


# --- machine file ---------------------------------------------------------------------------------------

def test_machine_file_sets_paths_env_and_sessions_on_this_host(cfgdir, write_config, home):
    write_config('version = 2\n[[session]]\nname = "work"\nalias = "hw"\n[[session]]\nname = "personal"\n'
                 '[[project]]\nname = "api"\npath = "~/code/api"\nagents = ["API", "API-Review"]\n')
    write(cfgdir / "machine.toml", '''
[machine]
sessions = ["work"]
[[session]]
name = "work"
env = { CLAUDE_CONFIG_DIR = "~/.claude-work" }
[[project]]
name = "api"
path = "~/src/api"
[hq]
path = "~/hq"
[context]
state_dir = "~/state"
''')
    cfg = config.load()
    assert [s.name for s in cfg.sessions] == ["work"]
    assert cfg.session("work").env == {"CLAUDE_CONFIG_DIR": str(home / ".claude-work")}
    assert cfg.session("work").alias == "hw"
    assert cfg.project("api").path == str(home / "src/api") and cfg.project("api").agents == ["API", "API-Review"]
    assert cfg.hq_dir == home / "hq" and cfg.context["state_dir"] == str(home / "state")


@pytest.mark.parametrize("snippet, message", [
    ('[defaults]\nagent = "codex"\n', "sets defaults.agent: not a machine-scoped key"),
    ('[compact]\nenabled = true\n', "sets compact.enabled: not a machine-scoped key"),
    ('[[project]]\nname = "api"\nagents = ["X"]\n', "sets project[api].agents: not a machine-scoped key"),
    ('project = [{name = "api", agent_args = ["x"]}, 1]\n', "project: use an array of tables"),
    ('[[project]]\nname = "nope"\npath = "/"\n', "project 'nope' is not defined"),
    ('[[session]]\nname = "nope"\nenv = { A = "1" }\n', "session 'nope' is not defined"),
    ('[machine]\nsessions = ["nope"]\n', "machine.sessions: unknown session 'nope'"),
    ('[machine]\nsessions = []\n', "leaves no session on this host"),
    ('[machine]\nsessions = "work"\n', "use a list of session names"),
    ('include = ["x.toml"]\n', "sets include: not a machine-scoped key"),
    ('version = 9\n', "version = 9 is not supported"),
])
def test_machine_file_errors(cfgdir, write_config, snippet, message):
    write_config('version = 2\n[[session]]\nname = "work"\n[[project]]\nname = "api"\npath = "~/code/api"\n')
    write(cfgdir / "machine.toml", snippet)
    assert message in errors_of()


def test_machine_table_in_a_version2_user_file_is_an_error(cfgdir, write_config):
    write_config('version = 2\n[[session]]\nname = "a"\n[[session]]\nname = "b"\n[machine]\nsessions = ["a"]\n')
    assert "[machine] belongs in" in errors_of()


def test_machine_file_follows_the_config_path(home, monkeypatch):
    d = home / "elsewhere"
    write(d / "config.toml", 'version = 2\n[[project]]\nname = "api"\npath = "~/code/api"\n')
    write(d / "machine.toml", '[[project]]\nname = "api"\npath = "~/src/api"\n')
    monkeypatch.setenv("HERDR_KIT_CONFIG", str(d / "config.toml"))
    assert config.machine_path() == d / "machine.toml"
    assert config.load(check_paths=False).project("api").path == str(home / "src/api")
    other = write(home / "m.toml", '[[project]]\nname = "api"\npath = "~/x"\n')
    monkeypatch.setenv("HERDR_KIT_MACHINE_CONFIG", str(other))
    assert config.load(check_paths=False).project("api").path == str(home / "x")


# --- origins (hk config show) ---------------------------------------------------------------------------

def show(capsys, *args):
    cli.main(["config", "show", *args])
    return capsys.readouterr().out


def test_show_origin_names_the_layer_and_file(cfgdir, write_config, capsys):
    team = write(cfgdir / "team.toml", "[context]\nlarge_tokens = 5\n")
    user = write_config('version = 2\ninclude = ["team.toml"]\n[defaults]\ntab_label = "Mine"\n'
                        '[[project]]\nname = "api"\npath = "~/code/api"\nagents = ["Mine"]\n')
    machine = write(cfgdir / "machine.toml", '[[project]]\nname = "api"\npath = "~/src/api"\n')
    rows = {r["key"]: r for r in json.loads(show(capsys, "--json"))}
    assert rows["context.large_tokens"] == {"key": "context.large_tokens", "value": 5, "layer": "include",
                                            "file": str(team)}
    assert rows["defaults.tab_label"] == {"key": "defaults.tab_label", "value": "Mine", "layer": "user", "file": str(user)}
    assert rows["project[api].agents"]["layer"] == "user"
    assert rows["project[api].path"] == {"key": "project[api].path", "value": "~/src/api", "layer": "machine",
                                         "file": str(machine)}
    assert rows["version"]["layer"] == "user"
    assert rows["compact.enabled"] == {"key": "compact.enabled", "value": False, "layer": "default", "file": ""}
    text = show(capsys, "--origin")
    assert "# include  " in text and "# machine  " in text
    assert any(line.startswith("defaults.tab_label = \"Mine\"") and line.endswith("# user ~/.config/herdr-kit/config.toml")
               for line in text.splitlines())
    plain = show(capsys)
    assert "defaults.tab_label = \"Mine\"\n" in plain and "#" not in plain


def test_show_refuses_a_config_that_does_not_load(cfgdir, write_config):
    write_config('version = 2\ninclude = ["missing.toml"]\n')
    with pytest.raises(SystemExit):
        cli.main(["config", "show", "--origin"])


# --- migrate --------------------------------------------------------------------------------------------

@pytest.fixture
def state(home, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(home / ".local" / "state"))
    return home / ".local" / "state" / "herdr-kit" / "backups"


def leftovers(d):
    return [p.name for p in d.iterdir() if p.name.endswith(".tmp")]


def test_migrate_dry_run_changes_nothing(cfgdir, write_config, state, capsys):
    p = write_config(REALISTIC)
    cli.main(["config", "migrate", "--dry-run"])
    assert p.read_text() == REALISTIC and not state.exists() and not leftovers(cfgdir)
    out = capsys.readouterr().out
    assert "version 1 -> 2" in out and "stays the same" in out


def test_migrate_bumps_only_the_version_with_a_backup(cfgdir, write_config, state, capsys):
    text = "# my comment\nversion = 1   # schema\n" + REALISTIC.replace("version = 1\n", "")
    p = write_config(text)
    before = effective(config.load())
    cli.main(["config", "migrate"])
    assert p.read_text() == text.replace("version = 1   #", "version = 2   #")
    (backup,) = state.iterdir()
    assert backup.read_text() == text and backup.name.startswith("config.toml.bak-")
    assert effective(config.load()) == before and not leftovers(cfgdir)
    assert "undo:" in capsys.readouterr().out
    cli.main(["config", "migrate"])
    assert "already version 2" in capsys.readouterr().out
    assert len(list(state.iterdir())) == 1


def test_migrate_adds_a_version_line_when_missing(cfgdir, write_config, state):
    p = write_config('[defaults]\nagent = "codex"\n[[project]]\nname = "api"\npath = "~/code/api"\nversion = 1\n')
    cli.main(["config", "migrate"])
    data = tomllib.loads(p.read_text())
    assert data["version"] == 2 and data["project"][0]["version"] == 1     # a table's own key is untouched


def test_migrate_works_from_version1_with_an_ignored_include_key(cfgdir, write_config, state):
    p = write_config("version = 1\ninclude = []\n")
    cli.main(["config", "migrate"])
    assert tomllib.loads(p.read_text())["version"] == 2


def test_migrate_refuses_a_stray_machine_table(cfgdir, write_config, state, capsys):
    text = 'version = 1\n[[session]]\nname = "a"\n[[session]]\nname = "b"\n[machine]\nsessions = ["a"]\n'
    p = write_config(text)
    with pytest.raises(SystemExit) as e:
        cli.main(["config", "migrate"])
    assert "would not load" in str(e.value) and "[machine] belongs in" in str(e.value)
    assert p.read_text() == text and not state.exists() and not leftovers(cfgdir)
    assert [s.name for s in config.load().sessions] == ["a", "b"]


def test_migrate_with_machine_file_lists_changes_and_needs_accept(cfgdir, write_config, state, capsys):
    text = 'version = 1\n[[session]]\nname = "a"\n[[session]]\nname = "b"\n'
    p = write_config(text)
    write(cfgdir / "machine.toml", '[machine]\nsessions = ["a"]\n[[session]]\nname = "a"\nenv = { X = "1" }\n')
    with pytest.raises(SystemExit) as e:
        cli.main(["config", "migrate"])
    assert "--accept-changes" in str(e.value)
    out = capsys.readouterr().out
    assert "would change" in out and "sessions:" in out
    assert p.read_text() == text and not state.exists() and not leftovers(cfgdir)
    cli.main(["config", "migrate", "--accept-changes"])
    assert tomllib.loads(p.read_text())["version"] == 2 and len(list(state.iterdir())) == 1
    assert [s.name for s in config.load().sessions] == ["a"]


def test_migrate_writes_atomically(cfgdir, write_config, state, monkeypatch):
    p = write_config(REALISTIC)
    calls = []
    real = os.replace
    monkeypatch.setattr(os, "replace", lambda a, b: (calls.append((Path(a).parent, Path(b))), real(a, b)))
    cli.main(["config", "migrate"])
    assert (cfgdir.resolve(), p.resolve()) in calls and not leftovers(cfgdir)


def test_migrate_keeps_a_symlinked_config_a_symlink(cfgdir, home, state, monkeypatch):
    dotfiles = write(home / "dotfiles" / "herdr-kit.toml", REALISTIC)
    link = cfgdir / "config.toml"
    link.symlink_to(dotfiles)
    cli.main(["config", "migrate"])
    assert link.is_symlink() and Path(os.path.realpath(link)) == dotfiles.resolve()
    assert tomllib.loads(dotfiles.read_text())["version"] == 2
    assert not leftovers(cfgdir) and not leftovers(dotfiles.parent)
    (backup,) = state.iterdir()
    assert backup.read_text() == REALISTIC and not backup.is_symlink()


def test_migrate_keeps_the_file_mode(cfgdir, write_config, state):
    p = write_config(REALISTIC)
    p.chmod(0o600)
    cli.main(["config", "migrate"])
    assert p.stat().st_mode & 0o777 == 0o600
    (backup,) = state.iterdir()
    assert backup.stat().st_mode & 0o777 == 0o600
    assert p.stat().st_uid == os.getuid()


def test_write_atomic_keeps_owner_and_mode(home):
    p = write(home / "f.toml", "a")
    p.chmod(0o640)
    before = p.stat()
    cli.write_atomic(p, "b")
    after = p.stat()
    assert p.read_text() == "b" and after.st_mode & 0o777 == 0o640
    assert (after.st_uid, after.st_gid) == (before.st_uid, before.st_gid)


def test_load_never_rewrites_a_version1_file(cfgdir, write_config):
    p = write_config(REALISTIC)
    write(cfgdir / "machine.toml", '[hq]\npath = "~/hq"\n')
    config.load()
    cli.main(["config", "show"])
    assert p.read_text() == REALISTIC


# --- hostile include and machine files ------------------------------------------------------------------

HOSTILE = {
    "huge-hex": "[context]\nlarge_tokens = 0x" + "f" * 20000 + "\n",
    "huge-decimal": "[context]\nlarge_tokens = " + "9" * 5000 + "\n",
    "deep-parse": "[context]\nlarge_tokens = " + "[" * 30000 + "]" * 30000 + "\n",
    "deep-value": "[context]\nlarge_tokens = " + "[" * 40 + "]" * 40 + "\n",
    "oversized": "# " + "x" * layers.MAX_BYTES + "\n",
}
HOSTILE_MESSAGE = {"huge-hex": "a number does not fit in 64 bits", "huge-decimal": "invalid value",
                   "deep-parse": "nested too deeply", "deep-value": "nested more than",
                   "oversized": "larger than"}


@pytest.mark.parametrize("name", sorted(HOSTILE))
def test_hostile_include_is_a_config_error_naming_it(cfgdir, write_config, capsys, name):
    team = write(cfgdir / "team.toml", HOSTILE[name])
    write_config('version = 2\ninclude = ["team.toml"]\n')
    text = errors_of()
    assert f"include {team}: {HOSTILE_MESSAGE[name]}" in text
    with pytest.raises(SystemExit) as e:
        cli.main(["config", "show"])
    assert str(team) in str(e.value)


@pytest.mark.parametrize("name", sorted(HOSTILE))
def test_hostile_machine_file_is_a_config_error_naming_it(cfgdir, write_config, name):
    machine = write(cfgdir / "machine.toml", HOSTILE[name])
    write_config("version = 2\n")
    assert f"machine file {machine}: {HOSTILE_MESSAGE[name]}" in errors_of()


def test_hostile_version2_user_file_is_a_config_error(cfgdir, write_config):
    write_config("version = 2\n[context]\nlarge_tokens = 0x" + "f" * 20000 + "\n")
    assert "does not fit in 64 bits" in errors_of()


def test_include_link_loop(cfgdir, write_config):
    (cfgdir / "team.toml").symlink_to(cfgdir / "loop.toml")
    (cfgdir / "loop.toml").symlink_to(cfgdir / "team.toml")
    write_config('version = 2\ninclude = ["team.toml"]\n')
    text = errors_of()
    assert f"{cfgdir / 'team.toml'}" in text and ("cannot be" in text or "leads outside" in text)


def test_machine_file_link_loop_broken_link_and_folder(cfgdir, write_config):
    write_config("version = 2\n")
    m = cfgdir / "machine.toml"
    m.symlink_to(cfgdir / "machine2.toml")
    (cfgdir / "machine2.toml").symlink_to(m)
    assert f"machine file {m} cannot be read" in errors_of()
    m.unlink()
    (cfgdir / "machine2.toml").unlink()
    m.symlink_to(cfgdir / "nowhere.toml")
    assert f"machine file {m} a broken link" in errors_of()
    m.unlink()
    m.mkdir()
    assert f"machine file {m} not a regular file" in errors_of()


@pytest.mark.skipif(os.name != "posix" or os.geteuid() == 0, reason="needs a non-root POSIX user")
def test_permission_errors_name_the_file(cfgdir, write_config):
    locked = cfgdir / "locked"
    write(locked / "team.toml", "")
    write_config('version = 2\ninclude = ["locked/team.toml"]\n')
    locked.chmod(0)
    try:
        assert f"include 'locked/team.toml': {locked / 'team.toml'} cannot be read" in errors_of()
    finally:
        locked.chmod(0o755)
    m = write(cfgdir / "machine.toml", "")
    m.chmod(0)
    try:
        write_config("version = 2\n")
        assert f"machine file {m}: cannot read" in errors_of()
    finally:
        m.chmod(0o644)


def test_version1_ignores_an_unreadable_machine_file_with_a_warning(cfgdir, write_config):
    write_config("version = 1\n")
    m = cfgdir / "machine.toml"
    m.symlink_to(cfgdir / "machine2.toml")
    (cfgdir / "machine2.toml").symlink_to(m)
    assert any("machine.toml is ignored" in w for w in config.load().warnings)
