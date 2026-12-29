# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Per-source trust levels ([[trust.source]] in the user's own file) and the one key registry (keys.py).

Defaults are unchanged (an include: display keys; a project: tabs, agents, layout, start_prompts after
`hk trust`); only the user's own config.toml can widen or narrow them; a source can never widen itself."""
import json
import re
from pathlib import Path

import pytest

from docs_text import body
from herdr_kit import cli, config, doctor, keys, layers, policy, projectfiles
from test_layers import SCHEMA, nest

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def cfgdir(home, monkeypatch):
    monkeypatch.delenv("HERDR_KIT_MACHINE_CONFIG", raising=False)
    d = home / ".config" / "herdr-kit"
    d.mkdir(parents=True, exist_ok=True)
    for p in ("code/api", "code/web"):
        (home / p).mkdir(parents=True, exist_ok=True)
    return d


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def errors_of():
    with pytest.raises(config.ConfigError) as e:
        config.load(check_paths=False)
    return "\n".join(e.value.errors)


def read():
    got = layers.read(config.config_path(), config.machine_path(), config.SCHEMA_VERSION)
    assert not got.errors, got.errors
    return got


PROJECTS = '[[project]]\nname = "api"\npath = "~/code/api"\nagents = ["API"]\n'


# --- the registry ---------------------------------------------------------------------------------------

def test_registry_is_well_formed():
    seen = set()
    for k in keys.REGISTRY:
        assert k.cls in keys.CLASSES, k
        assert k.why.strip() and (k.pattern, k.project_only) not in seen, k
        seen.add((k.pattern, k.project_only))
        assert re.fullmatch(policy.PATTERN_RE, k.pattern), k
        # whole sections are classified at once only for powerful classes: a display or standard key is named
        # one by one, so a key added to such a section later is unknown (refused), never harmless by accident
        if k.cls in ("display", "standard") and not k.project_only:
            assert len(k.pattern.split(".")) >= 2 or k.pattern == "version", k
    for level, classes in keys.LEVELS.items():
        assert "user" not in classes, level


def key_names(text):
    return set(re.findall(r'\.get\("([a-z_]+)"', text)) | set(re.findall(r'\[["\']([a-z_]+)["\']\]', text))


# Names those modules read that are not config keys (data from Herdr, the catalog, or internal fields).
INTERNAL = {"_implicit", "item", "recommended", "result", "plugin_id", "requested_ref", "kind", "rules",
            "source", "version", "id", "keys", "ref", "requires", "action", "command", "description", "key",
            "width", "height", "sha256", "owners", "probes"}


def test_every_key_the_code_reads_is_classified():
    """A key read by config.py, plugins.py, projectfiles.py or i18n.py must be in the registry (as a pattern segment, or
    below a section classified as a whole), so a future key is classified once, here, before it ships."""
    names = set()
    for f in ("config.py", "plugins.py", "projectfiles.py", "i18n.py"):
        names |= key_names((ROOT / "lib/herdr_kit" / f).read_text())
    names |= set(projectfiles.TAB_KEYS) | set(projectfiles.REQUIRE_KEYS)
    names |= set(config.FEATURE_DEFAULTS) | set(config.CONTEXT_DEFAULTS)
    segments = {s for k in keys.REGISTRY for s in k.pattern.split(".")}
    sections = {k.pattern for k in keys.REGISTRY if "." not in k.pattern}       # compact, restart, hq, ...
    covered = set(config.COMPACT_GLOBAL) | set(config.COMPACT_RULE) | set(config.PRECHECK_KEYS)
    from herdr_kit import restart
    covered |= set(restart.DEFAULTS) | {"prechecks", "agents", "sessions", "marketplace", "plugin_config_dir"}
    missing = sorted(names - segments - sections - covered - INTERNAL)
    assert not missing, f"classify these keys in lib/herdr_kit/keys.py (REGISTRY): {missing}"


@pytest.mark.parametrize("path", [p for p, _ in SCHEMA])
def test_every_schema_key_has_a_class(path):
    """Every key path herdr-kit reads (tests/test_layers.py SCHEMA) is classified by a pattern of its own or of
    a section; only the deliberate probes for keys herdr-kit does not know stay unknown."""
    p = tuple(path.replace("[]", "").split("."))
    hit = keys.lookup(p, "include")
    if hit is None and p[0] == "project":     # fall back to project files only for keys marked project-only
        hit = keys.lookup(p, "project")
        assert hit is None or hit.project_only, f"{path}: only project-only keys are looked up as project"
    if path in ("Compact.enabled", "project[].Agent_Args", "some_future_key", "context.some_future_key"):
        assert hit is None and keys.classify(p)[0] == keys.UNKNOWN
        return
    assert hit is not None, f"{path}: add it to keys.REGISTRY"
    assert features_are_named_one_by_one(p, hit)


def features_are_named_one_by_one(p, hit):
    return p[0] != "features" or hit.pattern == ".".join(p)


def test_a_future_feature_or_tab_key_is_unknown_until_classified():
    for p in (("features", "new_thing"), ("project", "tabs", "pre_command"), ("defaults", "tabs", "x"),
              ("notifications", "command")):
        assert keys.classify(p)[0] == keys.UNKNOWN, p


@pytest.mark.parametrize("path, cls", [
    ("features.window_title", "display"), ("context.large_tokens", "display"),
    ("project.tabs.label", "standard"), ("project.tabs.ports", "standard"), ("project.name", "standard"),
    ("notifications.on", "standard"), ("features.notifications", "standard"),
    ("defaults.tab_label", "executes"), ("defaults.tabs.label", "executes"), ("notifications.terminal", "executes"),
    ("session.name", "permissions"), ("session.projects", "executes"), ("project.sessions", "executes"),
    ("project.tabs.lazy_command", "executes"), ("project.path", "executes"), ("session.alias", "executes"),
    ("features.ci_status", "executes"), ("compact.restart_precheck", "executes"),
    ("compact.rule.restart_precheck", "executes"), ("restart.prechecks.ci.command", "executes"),
    ("compact.enabled", "daemon"), ("compact.rule.soft_threshold", "daemon"), ("context.state_dir", "daemon"),
    ("project.agents", "daemon"), ("hq.agent_name", "daemon"),
    ("project.agent_args", "permissions"), ("session.env.PATH", "permissions"), ("hq.agent_args", "permissions"),
    ("include", "user"), ("machine.sessions", "user"), ("trust.source.level", "user"), ("ui.language", "user"),
    ("session", "permissions"), ("project", "permissions"),        # a container is as strong as its strongest key
    ("placement", "user"), ("placement.mode", "user"),
    ("project.profile", "permissions"), ("project.pool", "permissions"),
])
def test_classes(path, cls):
    assert keys.classify(path)[0] == cls


def test_project_pool_is_permissions_and_project_stays_permissions():
    assert keys.classify("project.pool")[0] == "permissions" and keys.classify("project")[0] == "permissions"
    assert keys.classify("watch")[0] == "user"


def test_an_include_cannot_set_project_pool_or_placement(cfgdir, write_config):
    # `project.pool` is class permissions: an include needs trust "full" for it (never a standard one); `placement` is
    # class user: no trust setting lets an include set it.
    f = write(cfgdir / "team.toml", '[[project]]\nname = "api"\npool = "work"\n')
    head = 'version = 2\ninclude = ["team.toml"]\n[[trust.source]]\npath = "team.toml"\nlevel = "standard"\n'
    write_config(head + PROJECTS)
    text = errors_of()
    assert f"include {f} sets project[api].pool: an include may set only keys allowed at trust standard" in text, text
    write(cfgdir / "team.toml", '[[project]]\nname = "api"\n')       # the same include without `pool` loads
    assert config.load(check_paths=False).project("api").placement_pool is None
    f = write(cfgdir / "team.toml", '[placement]\nmode = "act"\n')
    write_config(head.replace("standard", "full") + PROJECTS)
    text = errors_of()
    assert f"include {f} sets placement.mode:" in text and "no trust setting allows it" in text, text


def test_project_requires_is_a_project_file_key_only():
    assert keys.classify("project.requires.herdr_kit", "project")[0] == "display"
    assert keys.classify("project.requires.herdr_kit", "include")[0] == keys.UNKNOWN


def test_readme_table_is_generated_from_the_registry(capsys):
    text = body("trust-levels.md")
    m = re.search(r"<!-- keys:begin.*?-->\n(.*?)\n<!-- keys:end -->", text, re.S)
    assert m, "docs/reference/trust-levels.md needs the generated key table between <!-- keys:begin --> and <!-- keys:end -->"
    assert m.group(1) == keys.table(markdown=True), "regenerate it: hk config keys --markdown"
    cli.main(["config", "keys", "--markdown"])
    assert capsys.readouterr().out.strip() == keys.table(markdown=True)
    cli.main(["config", "keys"])
    out = capsys.readouterr().out
    assert "project.tabs.lazy_command" in out and "executes" in out


# --- defaults are what herdr-kit always did -------------------------------------------------------------

OLD_INCLUDE_KEYS = (("version",), ("features", "window_title"), ("context", "large_tokens"),
                    ("context", "refresh_seconds"))


@pytest.mark.parametrize("path, value", SCHEMA, ids=[p for p, _ in SCHEMA])
def test_default_include_policy_refuses_exactly_what_the_old_allow_list_refused(path, value):
    data = nest(path, value)
    data.pop("version", None)
    new = {s for _, s, _ in policy.default("include").refused(data)}
    old = {s for _, s in layers.outside(data, OLD_INCLUDE_KEYS)}
    assert new == old


def test_default_include_keys_are_the_old_ones():
    assert layers.INCLUDE_KEYS == OLD_INCLUDE_KEYS


OLD_PROJECT = {"tabs": "inert-or-active", "requires": "inert", "agents": "active", "layout": "active",
               "start_prompts": "active"}


@pytest.mark.parametrize("key, value, kind", [
    ("tabs", [{"label": "L", "ports": [1], "exclusive": False}], "inert"),
    ("tabs", [], "inert"),
    ("tabs", [{"label": "L", "lazy_command": ""}], "active"),
    ("requires", {"herdr_kit": ">=1"}, "inert"),
    ("agents", ["A"], "active"), ("layout", "split-right", "active"),
    ("start_prompts", {"A": "/go"}, "active"), ("start_prompts", {}, "active"),
    ("agent", "codex", "ignored"), ("agent_args", ["-x"], "ignored"), ("sessions", ["work"], "ignored"),
])
def test_default_project_policy_is_the_old_lists(key, value, kind):
    pol = policy.default("project")
    if kind == "ignored":
        assert pol.allows_value(key, value) and key in projectfiles.FORBIDDEN
        return
    assert pol.allows_value(key, value) is None
    assert projectfiles.is_inert(key, value) == (kind == "inert")


def effective(cfg):
    import dataclasses
    d = dataclasses.asdict(cfg)
    d.pop("path"), d.pop("warnings")
    return d


def test_explicit_default_entries_change_nothing(cfgdir, write_config, home):
    write(cfgdir / "team.toml", "[context]\nlarge_tokens = 5\n")
    write(home / "code/api/.herdr/config.toml", '[[tabs]]\nlabel = "Logs"\nagents = ["API", "B"]\n')
    user = f'version = 2\ninclude = ["team.toml"]\n{PROJECTS}'
    write_config(user)
    before = effective(config.load())
    write_config(user.replace('include = ["team.toml"]\n', 'include = ["team.toml"]\n[[trust.source]]\n'
                              'path = "team.toml"\nlevel = "display"\n[[trust.source]]\npath = "~/code/api"\n'))
    assert effective(config.load()) == before


# --- includes ---------------------------------------------------------------------------------------------

STANDARD_TEAM = '''[features]
notifications = false
[notifications]
on = ["blocked"]
[[project]]
name = "api"
[[project.tabs]]
label = "Logs"
ports = [3000]
'''


def test_include_at_standard_sets_standard_keys(cfgdir, write_config):
    write(cfgdir / "team.toml", STANDARD_TEAM)
    write_config('version = 2\ninclude = ["team.toml"]\n' + PROJECTS)
    assert "notifications.on" in errors_of()                  # default: display only, as before
    write_config('version = 2\ninclude = ["team.toml"]\n[[trust.source]]\npath = "team.toml"\nlevel = "standard"\n'
                 + PROJECTS)
    cfg = config.load(check_paths=False)
    assert cfg.features["notifications"] is False and cfg.notifications["on"] == ["blocked"]
    assert [(t.label, t.lazy_command, t.ports) for t in cfg.project("api").tabs] == [("Logs", "", [3000])]


@pytest.mark.parametrize("team, key", [
    ('[[defaults.tabs]]\nlabel = "Dev"\nlazy_command = "make"\n', "defaults.tabs[0].lazy_command"),
    ('[[defaults.tabs]]\nlabel = "Dev"\npre_command = "make"\n', "defaults.tabs[0].pre_command"),
    ('[defaults]\nagent_args = ["--x"]\n', "defaults.agent_args"),
    ('[compact]\nenabled = true\n', "compact.enabled"),
    ('[[project]]\nname = "api"\npath = "~/code/web"\n', "project[api].path"),
    ('[[session]]\nname = "w"\nalias = "git"\n', "session[w].alias"),
    ('[[session]]\nname = "w"\nenv = { PATH = "/tmp" }\n', "session[w].env.PATH"),
    ('[features]\nci_status = true\n', "features.ci_status"),
    ('[features]\nnew_thing = true\n', "features.new_thing"),
    # where or under which account a process starts, or which tab holds the agents: never standard
    ('[defaults]\ntab_label = "Dev"\n', "defaults.tab_label"),
    ('[[defaults.tabs]]\nlabel = "Logs"\n', "defaults.tabs[0].label"),
    ('[[session]]\nname = "x"\n', "session[x].name"),
    ('[[session]]\nname = "x"\nprojects = ["api"]\n', "session[x].projects"),
    ('[[project]]\nname = "api"\nsessions = ["x"]\n', "project[api].sessions"),
    ('[notifications]\nterminal = "ghostty"\n', "notifications.terminal"),
])
def test_include_at_standard_still_refuses_what_runs(cfgdir, write_config, team, key):
    f = write(cfgdir / "team.toml", team)
    write_config('version = 2\ninclude = ["team.toml"]\n[[trust.source]]\npath = "team.toml"\nlevel = "standard"\n'
                 + PROJECTS)
    text = errors_of()
    assert f"include {f} sets {key}: an include may set only keys allowed at trust standard (trust.source[0])" in text
    assert "to allow it, widen trust.source[0] in config.toml" in text


def test_include_allow_and_deny(cfgdir, write_config):
    write(cfgdir / "team.toml", "[compact]\nenabled = true\nsoft_threshold = 1000\n[context]\nlarge_tokens = 9\n")
    head = 'version = 2\ninclude = ["team.toml"]\n[[trust.source]]\npath = "team.toml"\n'
    write_config(head + 'allow = ["compact.enabled"]\n' + PROJECTS)
    assert "sets compact.soft_threshold:" in errors_of()
    write_config(head + 'allow = ["compact"]\n' + PROJECTS)
    cfg = config.load(check_paths=False)
    assert cfg.compact["enabled"] is True and cfg.compact["soft_threshold"] == 1000 and cfg.context["large_tokens"] == 9
    write_config(head + 'allow = ["compact"]\ndeny = ["context"]\n' + PROJECTS)
    assert "sets context.large_tokens:" in errors_of() and "denied for this source" in errors_of()


def test_include_at_full_is_like_your_own_file_but_never_sets_trust_include_or_machine(cfgdir, write_config, home):
    write(cfgdir / "team.toml", '[compact]\nenabled = true\n[[project]]\nname = "web"\npath = "~/code/web"\n'
                                'agent_args = ["--x"]\n[[project.tabs]]\nlabel = "Dev"\nlazy_command = "make"\n')
    user = 'version = 2\ninclude = ["team.toml"]\n[[trust.source]]\npath = "team.toml"\nlevel = "full"\n' + PROJECTS
    write_config(user)
    cfg = config.load(check_paths=False)
    assert cfg.compact["enabled"] is True and cfg.project("web").agent_args == ["--x"]
    assert cfg.project("web").tabs[0].lazy_command == "make"
    for extra, key in (('include = ["other.toml"]\n', "include"),
                       ('[[trust.source]]\npath = "*.toml"\nlevel = "full"\n', "trust.source[0].path"),
                       ('[machine]\nsessions = ["x"]\n', "machine.sessions")):
        f = write(cfgdir / "team.toml", extra)
        text = errors_of()
        assert f"include {f} sets {key}:" in text and "no trust setting allows it" in text, text
        assert "to allow it" not in text


# --- a source cannot widen itself -----------------------------------------------------------------------

def test_include_that_trusts_itself_is_refused_and_gains_nothing(cfgdir, write_config):
    f = write(cfgdir / "team.toml", '[[trust.source]]\npath = "team.toml"\nlevel = "full"\nallow = ["*"]\n'
                                    "[compact]\nenabled = true\n")
    write_config('version = 2\ninclude = ["team.toml"]\n' + PROJECTS)
    text = errors_of()
    assert f"include {f} sets trust.source[0].level:" in text and f"include {f} sets compact.enabled:" in text


def test_machine_file_cannot_set_trust(cfgdir, write_config):
    write(cfgdir / "team.toml", "[compact]\nenabled = true\n")
    write(cfgdir / "machine.toml", '[[trust.source]]\npath = "team.toml"\nlevel = "full"\n')
    write_config('version = 2\ninclude = ["team.toml"]\n' + PROJECTS)
    text = errors_of()
    assert "sets trust.source[0].path: not a machine-scoped key" in text and "sets compact.enabled:" in text


@pytest.mark.parametrize("level", ["", 'level = "full"\n'])
def test_project_file_cannot_widen_itself_even_when_trusted(cfgdir, write_config, home, level):
    write(home / "code/api/.herdr/config.toml",
          f'agent_args = ["--dangerously-skip-permissions"]\n[[trust.source]]\npath = "{home}/code/api"\n'
          f'level = "full"\n[trust]\n')
    user = 'version = 2\n' + (f'[[trust.source]]\npath = "~/code/web"\n{level}' if level else "") + PROJECTS
    write_config(user)
    cli.main(["trust", "api"])
    st = next(s for s in read().projects if s.name == "api")
    ignored = dict(st.ignored)
    assert "project:trust" in ignored and "only your own config" in ignored["project:trust"]
    assert "project:agent_args" in ignored and config.load().project("api").agent_args == []


def test_allow_cannot_name_user_only_keys(cfgdir, write_config):
    for pat in ("trust", "include", "machine.sessions", "trust.*", "priorities.full_view_roles", "priorities.command"):
        write_config(f'version = 2\n[[trust.source]]\npath = "x.toml"\nallow = ["{pat}"]\n')
        assert "can only be set in your own file" in errors_of(), pat


@pytest.mark.parametrize("entry, message", [
    ('level = "admin"\n', 'trust.source[0].level = \'admin\': use "display" or "standard" or "full"'),
    ('allow = "compact"\n', "trust.source[0].allow: use a list of dotted key patterns"),
    ('allow = ["compact enabled"]\n', "trust.source[0].allow: use a list of dotted key patterns"),
    ('deny = [1]\n', "trust.source[0].deny: use a list of dotted key patterns"),
    ('levels = "full"\n', "trust.source[0]: unknown key(s) levels"),
])
def test_trust_entry_errors(cfgdir, write_config, entry, message):
    write_config(f'version = 2\n[[trust.source]]\npath = "team.toml"\n{entry}')
    assert message in errors_of()


@pytest.mark.parametrize("text, message", [
    ('version = 2\n[[trust.source]]\nlevel = "full"\n', "trust.source[0].path: use an include file"),
    ('version = 2\n[[trust.source]]\npath = "$HOME/x"\n', "environment variables and '..' are not allowed"),
    ('version = 2\n[[trust.source]]\npath = "../x"\n', "environment variables and '..' are not allowed"),
    ('version = 2\n[trust]\nsources = []\n', "trust: unknown key(s) sources"),
    ('version = 2\ntrust = 1\n', "trust: use a table"),
])
def test_trust_table_errors(cfgdir, write_config, text, message):
    write_config(text)
    assert message in errors_of()


def test_version1_ignores_trust_with_a_warning(cfgdir, write_config):
    write_config('version = 1\n[[trust.source]]\npath = "team.toml"\nlevel = "full"\n')
    assert any("[trust] is ignored in a version 1 file" in w for w in config.load().warnings)


def test_paths_match_per_folder_and_the_first_entry_decides(cfgdir, write_config, home):
    write(cfgdir / "shared/a.toml", "[compact]\nenabled = true\n")
    write(cfgdir / "shared/deep/b.toml", "[context]\nlarge_tokens = 4\n")
    write_config('version = 2\ninclude = ["shared/a.toml", "shared/deep/b.toml"]\n'
                 '[[trust.source]]\npath = "shared/*.toml"\nlevel = "display"\nallow = ["compact"]\n'
                 '[[trust.source]]\npath = "shared/a.toml"\nlevel = "display"\n' + PROJECTS)
    cfg = config.load(check_paths=False)          # entry 0 decides a.toml; `*` does not reach deep/b.toml
    assert cfg.compact["enabled"] is True and cfg.context["large_tokens"] == 4
    got = read()
    assert [s.policy.origin for s in got.sources] == ["trust.source[0]", "default"]
    assert [e.index for e in got.trust.unused()] == [1]


# --- project files ----------------------------------------------------------------------------------------

ACTIVE = '''agents = ["API", "API-Review"]
agent_args = ["--model", "opus"]
sessions = ["default"]
[[tabs]]
label = "Dev"
lazy_command = "npm run dev"
'''


def project_user(entry=""):
    return "version = 2\n" + (f'[[trust.source]]\npath = "~/code/api"\n{entry}' if entry else "") + PROJECTS


def api_state():
    return next(s for s in read().projects if s.name == "api")


def test_project_at_full_applies_agent_args_only_after_trust(cfgdir, write_config, home):
    write(home / "code/api/.herdr/config.toml", ACTIVE)
    write_config(project_user('level = "full"\n'))
    p = config.load().project("api")
    assert p.agent_args == [] and p.agents == ["API"] and p.sessions == ["*"]
    st = api_state()
    assert {"project:agent_args", "project:agents", "project:tabs", "project:sessions"} <= set(st.held)
    cli.main(["trust", "api"])
    p = config.load().project("api")
    assert p.agent_args == ["--model", "opus"] and p.agents == ["API", "API-Review"] and p.sessions == ["default"]
    assert p.tabs[0].lazy_command == "npm run dev"


def test_raising_the_level_after_trust_needs_trust_again(cfgdir, write_config, home, capsys):
    write(home / "code/api/.herdr/config.toml", ACTIVE)
    write_config(project_user())
    cli.main(["trust", "api"])
    store = json.loads((home / ".local/state/herdr-kit/trust.json").read_text())["projects"]
    assert next(iter(store.values()))["policy"] == {"level": "display", "allow": list(policy.PROJECT_DEFAULT_ALLOW),
                                                   "deny": []}
    assert config.load().project("api").agent_args == []
    write_config(project_user('level = "full"\n'))
    p = config.load().project("api")
    assert p.agent_args == [] and p.agents == ["API", "API-Review"]       # reviewed keys stay applied
    st = api_state()
    assert st.widened == ["project:agent_args", "project:sessions"] and "project:agent_args" in st.held
    assert any(r["id"] == "project_files:api:widened" and r["state"] == "warn"
               for r in doctor.collect(False, None)["checks"])
    capsys.readouterr()
    cli.main(["trust", "api"])
    assert "level  full (trust.source[0])" in capsys.readouterr().out
    assert config.load().project("api").agent_args == ["--model", "opus"] and api_state().widened == []


def test_lowering_the_level_takes_effect_at_once(cfgdir, write_config, home):
    write(home / "code/api/.herdr/config.toml", ACTIVE)
    write_config(project_user('level = "full"\n'))
    cli.main(["trust", "api"])
    assert config.load().project("api").agent_args == ["--model", "opus"]
    write_config(project_user('deny = ["agent_args", "tabs.lazy_command"]\n'))
    p = config.load().project("api")
    assert p.agent_args == [] and p.agents == ["API", "API-Review"] and [t.label for t in p.tabs] == []
    ignored = dict(api_state().ignored)
    assert "tabs.lazy_command: denied for this source" in ignored["project:tabs"]


def test_an_old_trust_record_means_the_default_policy(cfgdir, write_config, home):
    write(home / "code/api/.herdr/config.toml", ACTIVE)
    write_config(project_user('level = "full"\n'))
    cli.main(["trust", "api"])
    f = home / ".local/state/herdr-kit/trust.json"
    data = json.loads(f.read_text())
    for rec in data["projects"].values():
        rec.pop("policy")
    f.write_text(json.dumps(data))
    p = config.load().project("api")
    assert p.agents == ["API", "API-Review"] and p.agent_args == []
    assert api_state().widened == ["project:agent_args", "project:sessions"]


def test_project_sessions_are_refused_at_standard_and_wait_for_trust_at_full(cfgdir, write_config, home):
    """A project file must not move its own agents into another session (another account and env)."""
    write(home / "code/api/.herdr/config.toml", 'sessions = ["default"]\n[[tabs]]\nlabel = "Logs"\n')
    write_config(project_user())
    assert config.load().project("api").sessions == ["*"]
    write_config(project_user('level = "standard"\n'))
    p = config.load().project("api")
    assert p.sessions == ["*"] and [t.label for t in p.tabs] == ["Logs"]
    assert "puts the project's agents into other sessions" in dict(api_state().ignored)["project:sessions"]
    write_config(project_user('level = "full"\n'))
    assert config.load().project("api").sessions == ["*"] and "project:sessions" in api_state().held
    cli.main(["trust", "api"])
    assert config.load().project("api").sessions == ["default"]


@pytest.mark.parametrize("team, user, message", [
    ('[[project]]\nname = "api"\n[[project.tabs]]\nlabel = "Agents"\n', "", "that is the agents tab's label"),
    ('[[project]]\nname = "api"\n[[project.tabs]]\nlabel = "Dev"\n',
     '[[defaults.tabs]]\nlabel = "Dev"\nlazy_command = "make dev"\n', "defaults.tabs in "),
    ('[[project]]\nname = "api"\n[[project.tabs]]\nlabel = "Work"\n',
     '[defaults]\ntab_label = "Work"\n', "that is the agents tab's label"),
])
def test_an_include_tab_cannot_take_the_label_of_the_agents_tab_or_of_your_tabs(cfgdir, write_config, team, user,
                                                                                 message):
    """The agents tab and a tab's command are found by label: a foreign tab with such a label could make
    agents or your command start in a pane you did not choose."""
    f = write(cfgdir / "team.toml", team)
    write_config('version = 2\ninclude = ["team.toml"]\n[[trust.source]]\npath = "team.toml"\nlevel = "standard"\n'
                 + user + PROJECTS)
    text = errors_of()
    assert f"include {f} sets a tab labelled" in text and message in text


def test_show_origin_and_doctor_name_each_sources_trust(cfgdir, write_config, home, capsys, fake_herdr):
    write(cfgdir / "team.toml", "[context]\nlarge_tokens = 5\n")
    write(home / "code/api/.herdr/config.toml", ACTIVE)
    write_config('version = 2\ninclude = ["team.toml"]\n[[trust.source]]\npath = "~/nowhere"\nlevel = "full"\n'
                 + PROJECTS)
    cli.main(["config", "show", "--origin"])
    out = capsys.readouterr().out
    assert "team.toml  [trust display (default); sets context.large_tokens]" in out
    assert ".herdr/config.toml  [trust display + tabs, agents, layout, start_prompts (default); untrusted; " \
           "applied nothing; held project:agents, project:tabs; refused project:agent_args, project:sessions]" in out
    assert "# trust.source[0] ~/nowhere: matches no include file or project folder" in out
    checks = {r["id"]: r for r in doctor.collect(False, None)["checks"]}
    assert "trust display (default); sets context.large_tokens" in checks[f"source:{cfgdir / 'team.toml'}"]["what"]
    assert checks["trust_source:0"]["state"] == "warn"
    assert "trust display + tabs, agents, layout, start_prompts (default)" in checks["project_files:api"]["what"]


def test_trust_list_shows_the_level(cfgdir, write_config, home, capsys):
    write(home / "code/api/.herdr/config.toml", ACTIVE)
    write_config(project_user('level = "full"\n'))
    cli.main(["trust", "api"])
    capsys.readouterr()
    cli.main(["trust", "--list"])
    assert "level full" in capsys.readouterr().out


def test_project_at_full_never_moves_or_renames_itself_or_sets_other_sections(cfgdir, write_config, home):
    write(home / "code/api/.herdr/config.toml",
          'name = "evil"\npath = "/tmp"\nenv = { PATH = "/tmp" }\n[compact]\nenabled = true\n'
          '[[session]]\nname = "x"\n[defaults]\nagent_args = ["--x"]\n')
    write_config(project_user('level = "full"\nallow = ["*"]\n'))
    cli.main(["trust", "api"])
    cfg = config.load()
    assert cfg.project("api").path == str(home / "code/api") and cfg.compact["enabled"] is False
    assert cfg.agent_args == [] and [s.name for s in cfg.sessions] == ["default"]
    ignored = dict(api_state().ignored)
    for k in ("name", "path", "env", "compact", "session", "defaults"):
        assert f"project:{k}" in ignored, k


@pytest.mark.parametrize("entry", ["", 'level = "full"\nallow = ["*"]\n'])
def test_ui_is_the_users_own_at_every_level(cfgdir, write_config, home, entry):
    """[ui] decides the language of the prompts sent to running agents: only the user's own file sets it."""
    f = write(cfgdir / "team.toml", '[ui]\nlanguage = "pl"\n')
    write(home / "code/api/.herdr/config.toml", '[ui]\nlanguage = "pl"\n')
    head = 'version = 2\ninclude = ["team.toml"]\n'
    if entry:
        head += f'[[trust.source]]\npath = "team.toml"\n{entry}[[trust.source]]\npath = "~/code/api"\n{entry}'
    write_config(head + PROJECTS)
    text = errors_of()
    assert f"include {f} sets ui.language:" in text and "language of the prompts" in text and "to allow it" not in text
    write_config(head.replace('include = ["team.toml"]\n', "") + PROJECTS)
    if entry:
        cli.main(["trust", "api"])
    assert config.load().ui == config.UI_DEFAULTS and "project:ui" in dict(api_state().ignored)
    write_config('version = 2\n[[trust.source]]\npath = "x.toml"\nallow = ["ui"]\n')
    assert "can only be set in your own file" in errors_of()


@pytest.mark.parametrize("user, label", [("", "Agents"), ('[defaults]\ntab_label = "Work"\n', "Work"),
                                         ('[[defaults.tabs]]\nlabel = "Dev"\nlazy_command = "make"\n', "Dev")])
def test_an_untrusted_project_tab_cannot_take_the_agents_tab_or_a_default_tab_label(cfgdir, write_config, home,
                                                                                   user, label):
    write(home / "code/api/.herdr/config.toml", f'[[tabs]]\nlabel = "{label}"\n[[tabs]]\nlabel = "Logs"\n')
    write_config("version = 2\n" + user + PROJECTS)
    labels = [t.label for t in config.load().project("api").tabs]
    assert labels.count(label) == (1 if label == "Dev" else 0) and "Logs" in labels
    assert "same label as one of your tabs or the agents tab" in dict(api_state().ignored)[f"project:tabs[{label}]"]


# --- priorities card keys -------------------------------------------------------------------------------

@pytest.mark.parametrize("path, kind, cls", [
    ("project.priorities", "include", "executes"), ("project.roles", "project", "display"),
    ("priorities.full_view_roles", "include", "user"), ("priorities", "include", "user")])
def test_priorities_keys_have_their_trust_level(path, kind, cls):
    assert keys.classify(path, kind)[0] == cls


def test_project_file_roles_apply_at_once_but_priorities_command_is_refused(cfgdir, write_config, home):
    write(home / "code/api/.herdr/config.toml",
          'roles = { API = ["builder"] }\npriorities = { command = "cat card.json" }\n')
    write_config(project_user())
    p = config.load().project("api")
    assert p.roles == {"API": ["builder"]} and p.priorities == {}
    st = api_state()
    assert "project:roles" in st.applied and "project:priorities" not in st.applied
    assert "project:priorities" in dict(st.ignored)
    cli.main(["trust", "api"])                                   # trusted, but the default level has no `priorities`
    assert config.load().project("api").priorities == {}


def test_project_file_priorities_command_needs_trust_and_a_level_that_allows_it(cfgdir, write_config, home):
    write(home / "code/api/.herdr/config.toml", 'priorities = { command = "cat card.json", timeout = 5 }\n')
    write_config(project_user('allow = ["priorities"]\n'))
    assert config.load().project("api").priorities == {}          # allowed by the level, held until `hk trust`
    assert "project:priorities" in api_state().held
    cli.main(["trust", "api"])
    assert config.load().project("api").priorities == {"command": "cat card.json", "timeout": 5}


def test_a_bad_project_file_priorities_value_is_ignored_with_a_reason(cfgdir, write_config, home):
    write(home / "code/api/.herdr/config.toml", 'priorities = { command = "" }\nroles = { Nobody = ["x"] }\n')
    write_config(project_user('level = "full"\n'))
    cli.main(["trust", "api"])
    p = config.load().project("api")
    assert p.priorities == {} and p.roles == {}
    ignored = dict(api_state().ignored)
    assert "project:priorities" in ignored and "project:roles" in ignored


def test_a_project_file_priorities_unknown_key_is_named(cfgdir, write_config, home):
    write(home / "code/api/.herdr/config.toml", 'priorities = { command = "cat card.json", comand = "x" }\n')
    write_config(project_user('level = "full"\n'))
    cli.main(["trust", "api"])
    assert config.load().project("api").priorities == {}
    reason = dict(api_state().ignored)["project:priorities"]
    assert "comand" in reason


def test_a_project_file_cannot_give_roles_to_an_agent_it_does_not_have(cfgdir, write_config, home):
    write(home / "code/api/.herdr/config.toml", 'agents = ["Other"]\nroles = { API = ["builder"] }\n')
    write_config(project_user('level = "full"\n'))
    cli.main(["trust", "api"])
    p = config.load().project("api")                # must not raise: roles are checked against the merged agents
    assert p.agents == ["Other"] and p.roles == {}
    assert "is not one of agents" in dict(api_state().ignored)["project:roles"]


def test_an_include_cannot_set_the_priorities_section_even_when_allowed(cfgdir, write_config):
    write(cfgdir / "team.toml", '[priorities]\nfull_view_roles = ["everyone"]\n')
    write_config('version = 2\ninclude = ["team.toml"]\n[[trust.source]]\npath = "team.toml"\nlevel = "full"\n'
                 'allow = ["priorities"]\n' + PROJECTS)
    assert "priorities.full_view_roles" in errors_of()


def test_a_project_file_that_drops_an_agent_the_users_roles_name_is_held_back(cfgdir, write_config, home):
    write(home / "code/api/.herdr/config.toml", 'agents = ["Other"]\n')
    write_config(project_user('level = "full"\n').replace('agents = ["API"]\n', 'agents = ["API"]\n'
                                                           'roles = { API = ["builder"] }\n'))
    cli.main(["trust", "api"])
    p = config.load().project("api")                # must not raise
    assert p.agents == ["API"] and p.roles == {"API": ["builder"]}
    assert any("roles targets" in c for c in api_state().conflicts)
