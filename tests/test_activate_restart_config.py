# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""[activate] and [restart]: top-level sections whose defaults are neutral.

Old configs (no [activate], no [restart]) load to neutral values: no marketplace filter, no plugin config folder,
no restart prechecks; each key, when set, changes only what it names. A config that writes the values earlier
releases had as defaults reads exactly as before (tests/test_layers.py). Since the message catalogs (i18n) the
restart prompts of before are the Polish catalog: an old config with `[ui] language = "pl"` gets them byte for
byte, without it they are English."""
import json

import pytest
from rename_stable import pinned_sha
from test_restart import EXAMPLE_PRECHECKS, env, example, flow, mise2, repo  # noqa: F401  (fixtures, flow driver)

from herdr_kit import cli, compact, config, prechecks, restart, rollout

# sha256 of the texts hk restart sent before they became [restart] keys (origin/main c33e2aa / ea4f028).
OLD = {
    "prepare_template": "255ddd91fda909fa70befb12861b5f32716eff45901e7a4f65cf139e3edd6255",   # 0.10.4: no decision id
    "resume_template": "5505796fbe52aaceee884b0fd3c0acafea94ad1a8747847cb5659c9978593cbd",
    "resume_tail_template": "75371ec29fd0e947fe0baacaa04f21584237f1f32cfc808316b443e65d7a2652",   # 0.10.4: without the note on where it was measured
    "state_section": "643d0635314b1ddc2f7cdff1d5b318243db6d48fe699947861a09c45a25c0878",
}
OLD_CONFIGS = [
    "",
    '[[session]]\nname = "s1"\n',
    '[compact]\nenabled = true\nrestart_precheck_required = ["x-*"]\n[[compact.rule]]\nagents = ["x-main"]\n'
    'restart_precheck = "true"\n',
]


def sha(text):
    """The pin, taken before any rename of the project (tests/rename_stable.py)."""
    return pinned_sha(text)


PL = '\n[ui]\nlanguage = "pl"\n'


# --- old configs give identical values ------------------------------------------------------------

@pytest.mark.parametrize("text", OLD_CONFIGS)
def test_old_configs_with_polish_load_todays_values(home, write_config, text):
    write_config(text + PL)
    cfg = config.load()
    assert cfg.activate == {"marketplace": "", "plugin_config_dir": ""}
    assert {k: sha(cfg.restart[k]) for k in OLD} == OLD
    assert cfg.restart["age_reason_template"].format(age_days="8.0") == "wersja pluginów sprzed 8.0 d"
    assert cfg.restart["prechecks"] == {}
    assert {k: sha(restart.defaults("pl")[k]) for k in OLD} == OLD       # the texts moved, unchanged


@pytest.mark.parametrize("text", OLD_CONFIGS)
def test_old_configs_without_a_language_get_english_prompts(home, write_config, text):
    write_config(text)
    cfg = config.load()
    assert {k: cfg.restart[k] for k in restart.MESSAGES} == restart.defaults("en") == restart.DEFAULTS
    assert cfg.restart["state_section"] == "Background tasks"
    assert cfg.restart["age_reason_template"].format(age_days="8.0") == "plugin version 8.0 d old"


def test_absent_config_and_dataclass_defaults_agree(home):
    cfg = config.load()
    assert cfg.activate == config.activate_defaults() and cfg.restart == config.restart_defaults()


def test_default_restart_prompts_render_as_before(env, monkeypatch):           # noqa: F811
    """With `[ui] language = "pl"` the prompts hk restart sends are filled from the pre-key texts, with the same
    values."""
    path = config.config_path()
    path.write_text(path.read_text() + PL)
    env.cfg = config.load()
    env.state.write_text("# stan\n## Zadania w tle\n- cron abc\n")
    used, fill = [], compact.fill
    monkeypatch.setattr(compact, "fill", lambda t, v: used.append((sha(t), v.get("why"))) or fill(t, v))
    ok, calls, actions, _ = flow(env, monkeypatch)
    assert ok
    shas = [u[0] for u in used]
    assert OLD["prepare_template"] in shas and OLD["resume_template"] in shas and OLD["resume_tail_template"] in shas
    assert dict(used)[OLD["prepare_template"]] == "wersja pluginów sprzed 8.0 d"
    assert calls[0][3].startswith("herdr-kit restart (wersja pluginów sprzed 8.0 d): ")
    assert calls[3][3].startswith("herdr-kit restart: nowy proces claude (--resume)")


# --- [restart] keys --------------------------------------------------------------------------------

def test_restart_prompts_and_state_section_from_config(env, monkeypatch, capsys):   # noqa: F811
    env.cfg.restart.update(prepare_template="PREP {why} id={id} section={state_section} -> {state_file}",
                           resume_template="BACK {state_file}", resume_tail_template=" | RESUMED id={id}",
                           state_section="Background jobs", age_reason_template="plugins {age_days} days old")
    env.state.write_text("# state\n## Background jobs\n- cron abc\n")
    ok, calls, actions, _ = flow(env, monkeypatch)
    assert ok, capsys.readouterr().out
    ident = calls[0][3].split("id=")[1].split()[0]
    assert calls[0][3].startswith(f"PREP plugins 8.0 days old id={ident} section=Background jobs -> ")
    assert calls[3][3].startswith("BACK ") and calls[3][3].endswith(f" | RESUMED id={ident}")


def test_custom_state_section_is_what_ready_needs(env, monkeypatch, capsys):   # noqa: F811
    env.cfg.restart["state_section"] = "Background jobs"          # the fixture's state file has the old heading
    ok, _, actions, _ = flow(env, monkeypatch)
    assert not ok and actions[-1] == "restart_stopped" and "„Background jobs”" in capsys.readouterr().out


def test_restart_section_parses_and_validates(home, write_config):
    write_config('[restart]\nprepare_template = "P {why} {id} {state_file}"\nstate_section = "Jobs"\n')
    cfg = config.load()
    assert cfg.restart["prepare_template"] == "P {why} {id} {state_file}" and cfg.restart["state_section"] == "Jobs"
    assert cfg.restart["resume_template"] == restart.DEFAULTS["resume_template"]   # the others keep their defaults
    write_config('[restart]\nprepare_template = "P {nope}"\nstate_section = ""\ncolour = 1\n')
    with pytest.raises(config.ConfigError) as e:
        config.load()
    text = str(e.value)
    assert "restart.prepare_template: bad placeholder" in text and "restart.state_section: use a non-empty" in text
    assert "[restart]: unknown key(s) colour" in text


# --- [activate] ------------------------------------------------------------------------------------

def test_activate_section_parses_and_validates(home, write_config):
    write_config('[activate]\nmarketplace = "acme"\nplugin_config_dir = "~/.config/acme"\n')
    assert config.load().activate == {"marketplace": "acme", "plugin_config_dir": str(home / ".config" / "acme")}
    write_config('[activate]\nmarketplace = "a b"\nplugin_config_dir = "/etc/x"\nx = 1\n')
    with pytest.raises(config.ConfigError) as e:
        config.load()
    text = str(e.value)
    assert "activate.marketplace" in text and "activate.plugin_config_dir" in text and "unknown key(s) x" in text


def acme(home, write_config, marketplace_line=""):
    """One session whose Claude profile has tool@acme 1.0.0 -> 1.0.1 (a blocking hook appeared) and an exercise."""
    cdir = home / ".claude"
    now = compact.time.time()
    for v, files in (("1.0.0", {"skills/s/SKILL.md": "a"}),
                     ("1.0.1", {"skills/s/SKILL.md": "b", "hooks/g.sh": "grep -q 'rm -rf' && exit 2; exit 0\n"})):
        root = cdir / "plugins" / "cache" / "acme" / "tool" / v
        for rel, text in {**files, ".claude-plugin/plugin.json": json.dumps({"version": v})}.items():
            (root / rel).parent.mkdir(parents=True, exist_ok=True)
            (root / rel).write_text(text)
    iso = compact.iso(now - 600)
    (cdir / "plugins" / "installed_plugins.json").write_text(json.dumps({"version": 2, "plugins": {
        "tool@acme": [{"scope": "user", "version": "1.0.1", "lastUpdated": iso}]}}))
    ex = home / ".config" / "herdr-kit" / "exercises"
    ex.mkdir(parents=True, exist_ok=True)
    (ex / "tool.json").write_text(json.dumps([
        {"name": "blocks rm", "hook": "hooks/g.sh", "input": {"tool_input": {"command": "rm -rf /"}}, "expect": "deny"},
        {"name": "lets ls through", "hook": "hooks/g.sh", "input": {"tool_input": {"command": "ls"}}, "expect": "allow"}]))
    write_config(marketplace_line)
    return config.load()


def test_default_marketplace_is_every_marketplace(home, write_config, capsys):
    cfg = acme(home, write_config)
    assert [(r["plugin"], r["class"]) for r in rollout.classify_cmd(cfg, as_json=True)] == [("tool@acme", "C")]
    assert rollout.exercise(cfg, "tool") is True and "tool@acme 1.0.1: passed (2/2)" in capsys.readouterr().out
    rollout.classify_cmd(cfg, days=0)
    assert "no plugin updated in the last 0 day(s)" in capsys.readouterr().out


def test_bare_name_without_a_marketplace_must_match_one_plugin(home, write_config, capsys):
    cfg = acme(home, write_config)
    assert rollout.exercise(cfg, "nope") is False
    assert "nope: not installed in any session's plugin cache" in capsys.readouterr().out
    other = home / ".claude" / "plugins" / "installed_plugins.json"
    data = json.loads(other.read_text())
    data["plugins"]["tool@other"] = data["plugins"]["tool@acme"]
    other.write_text(json.dumps(data))
    assert rollout.exercise(cfg, "tool") is False
    assert "installed from several marketplaces (tool@acme, tool@other)" in capsys.readouterr().out


def test_marketplace_from_config(home, write_config, capsys):
    cfg = acme(home, write_config, '[activate]\nmarketplace = "acme"\n')
    assert [(r["plugin"], r["class"]) for r in rollout.classify_cmd(cfg, as_json=True)] == [("tool@acme", "C")]
    assert rollout.exercise(cfg, "tool") is True and "tool@acme 1.0.1: passed (2/2)" in capsys.readouterr().out


def test_marketplace_option_overrides_config(home, write_config, capsys):
    acme(home, write_config, '[activate]\nmarketplace = "other"\n')
    cli.main(["activate", "classify", "--marketplace", "acme", "--json"])
    assert [p["plugin"] for p in json.loads(capsys.readouterr().out)["plugins"]] == ["tool@acme"]
    with pytest.raises(SystemExit) as e:
        cli.main(["activate", "exercise", "--plugin", "tool", "--marketplace", "acme"])
    assert e.value.code == 0


@pytest.mark.parametrize("configured, copied", [(None, False), ("", False), ("~/.config/acme", True)])
def test_plugin_config_dir_is_mirrored_into_the_scratch_home(tmp_path, home, configured, copied):
    where = home / ".config" / "acme"
    where.mkdir(parents=True)
    (where / "p.json").write_text('{"on": true}')
    hook = tmp_path / "root" / "hooks" / "r.sh"
    hook.parent.mkdir(parents=True)
    hook.write_text('test -f "$HOME/.config/acme/p.json" && exit 2; exit 0\n')
    got, _ = rollout.run_case(tmp_path / "root", {"hook": "hooks/r.sh", "input": {}}, "p",
                              plugin_config_dir=config.expand(configured) if configured else configured)
    assert got == ("deny" if copied else "allow")                 # exit 2 = the copy was there; none by default


# --- generic prechecks -----------------------------------------------------------------------------

def test_example_prechecks_load_through_the_config(home, write_config, repo):   # noqa: F811
    write_config(EXAMPLE_PRECHECKS.read_text())
    specs = config.load().restart["prechecks"]
    assert sorted(specs) == ["conductor", "incident", "release-gate"]
    for stdout, code in (('{"trains": [], "prodGate": null}', 0), ('{"trains": [{"id": "t", "stage": "prod"}],'
                                                                    ' "prodGate": null}', 0), ("x", 0), ("", 3)):
        repo(stdout, code)
        assert prechecks.run(specs, "conductor", repo.dir) == example("conductor", repo.dir)
    assert example("conductor", repo.dir.parent) == (False, f"{repo.dir.parent}: not a repository with a mise config")


def test_example_messages_are_the_earlier_built_in_ones(mise2):   # noqa: F811
    mise2()
    assert example("conductor", mise2.dir) == (True, "clear: 0 train(s), none in staging/prod, prodGate null")
    assert example("incident", mise2.dir) == (True, "no active incident")
    assert example("release-gate", mise2.dir) == (True, "clear: no train in staging/prod, prodGate null, no active incident")
    mise2(conductor='{"trains": [{"name": "n1", "stage": "Staging"}], "prodGate": null}')
    assert example("conductor", mise2.dir) == (False, "train n1 in Staging")
    mise2(conductor='{"trains": [{"id": "t1"}], "prodGate": null}')
    assert example("conductor", mise2.dir) == (False, 'a train without a readable stage: {"id": "t1"}')
    mise2(incident="")
    assert example("incident", mise2.dir) == (False, "incident:status: no output")


ORG = '''
[restart.prechecks.deploys]
command = ["sh", "-c", "cat {dir}/status.json"]
label = "deploy status"
json_null = "freeze"
json_list = "deploys"
item_field = "env"
item_deny = ["prod"]
item_noun = "deploy"
ok_message = "clear: {count} deploy(s)"

[restart.prechecks.oncall]
command = ["sh", "-c", "cat status.txt"]
expect_lines = ["quiet"]

[restart.prechecks.ping]
command = ["true"]

[restart.prechecks.all-clear]
all = ["deploys", "oncall"]
ok_message = "all clear"
'''


def test_another_organisation_defines_its_own_checks(home, write_config, capsys):
    write_config(ORG)
    d = home / "repo"
    d.mkdir()
    (d / "status.json").write_text('{"deploys": [{"id": "d1", "env": "dev"}], "freeze": null}')
    (d / "status.txt").write_text("quiet\n")

    def hk(*args):
        with pytest.raises(SystemExit) as e:
            cli.main(["restart-precheck", *args])
        return e.value.code, capsys.readouterr().out.strip()
    assert hk("deploys", "--dir", str(d)) == (0, "clear: 1 deploy(s)")
    assert hk("all-clear", "--dir", str(d)) == (0, "all clear")
    assert hk("ping") == (0, "ok")
    (d / "status.json").write_text('{"deploys": [{"id": "d2", "env": "PROD"}], "freeze": null}')
    assert hk("all-clear", "--dir", str(d)) == (1, "deploy d2 in PROD")
    (d / "status.json").write_text('{"deploys": [], "freeze": "release"}')
    assert hk("deploys", "--dir", str(d)) == (1, 'freeze is set: "release"')
    (d / "status.txt").write_text("paging\n")
    assert hk("oncall", "--dir", str(d)) == (1, "oncall: paging")
    assert sorted(config.load().restart["prechecks"]) == ["all-clear", "deploys", "oncall", "ping"]   # nothing built in


def test_unknown_check_and_missing_dir_fail_closed(home, write_config, capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["restart-precheck", "incident"])                 # none by default
    assert "unknown check 'incident'; known: none" in str(e.value.code)
    write_config(EXAMPLE_PRECHECKS.read_text())
    with pytest.raises(SystemExit) as e:
        cli.main(["restart-precheck", "nope"])
    assert "unknown check 'nope'" in str(e.value.code)
    with pytest.raises(SystemExit) as e:
        cli.main(["restart-precheck", "incident"])
    assert e.value.code == 1 and "incident:status: needs --dir" in capsys.readouterr().out


@pytest.mark.parametrize("table, error", [
    ('[restart.prechecks.x]\nlabel = "x"\n', "set either command"),
    ('[restart.prechecks.x]\ncommand = []\n', "non-empty argv"),
    ('[restart.prechecks.x]\ncommand = "true"\n', "x.command: use a list of strings"),
    ('[restart.prechecks.x]\nall = ["nope"]\n', "unknown check 'nope'"),
    ('[restart.prechecks.a]\ncommand = ["true"]\n[restart.prechecks.g]\nall = ["a"]\n'
     '[restart.prechecks.x]\nall = ["g"]\n', "is itself a group"),
    ('[restart.prechecks.x]\ncommand = ["true"]\nexpect_lines = ["a"]\njson_null = "b"\n', "not both"),
    ('[restart.prechecks.x]\ncommand = ["true"]\njson_list = "a"\n', "item_field and json_list go together"),
    ('[restart.prechecks.x]\ncommand = ["true"]\ntimeout = 0\n', "x.timeout"),
    ('[restart.prechecks.X]\ncommand = ["true"]\n', "lowercase"),
    ('[restart.prechecks.x]\ncommand = ["true"]\nshell = true\n', "unknown key(s) shell"),
    ('[restart.prechecks.x]\ncommand = ["true"]\nuntil = "2026-10-30"\n', "until and fallback go together"),
    ('[restart.prechecks.x]\ncommand = ["true"]\nuntil = "soon"\nfallback = "x"\n', "x.until"),
    ('[restart.prechecks.x]\ncommand = ["true"]\nuntil = "2026-10-30"\nfallback = "nope"\n', "unknown check 'nope'"),
    ('[restart.prechecks.x]\ncommand = ["true"]\nuntil = "2026-10-30"\nfallback = "x"\n', "cannot be the check itself"),
    ('[restart.prechecks.y]\ncommand = ["true"]\nuntil = "2026-10-30"\nfallback = "x"\n'
     '[restart.prechecks.x]\ncommand = ["true"]\nuntil = "2026-10-30"\nfallback = "y"\n', "itself expires"),
    ('[restart.prechecks.o]\ncommand = ["true"]\n[restart.prechecks.x]\ncommand = ["true"]\n'
     'until = "2026-10-30T00:00+02:00"\nfallback = "o"\n', "without a time zone"),
    ('[restart.prechecks.m]\ncommand = ["true"]\nuntil = "2026-10-30"\nfallback = "g"\n'
     '[restart.prechecks.g]\nall = ["m"]\n', "cycle"),
])
def test_precheck_validation(home, write_config, table, error):
    write_config(table)
    with pytest.raises(config.ConfigError) as e:
        config.load()
    assert error in str(e.value)
