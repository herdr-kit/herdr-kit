# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

import json

import pytest

from herdr_kit import cli, config
from herdr_kit import map as setup_map


def _profile(home, broken=False, gone=False):
    prof = home / ".claude-x"
    plugin = home / "plugcache" / "p1"
    (plugin / "skills" / "s1").mkdir(parents=True)
    (plugin / "skills" / "s1" / "SKILL.md").write_text("---\nname: s1\ndescription: does s1 things\n---\nbody\n")
    (plugin / "agents").mkdir()
    (plugin / "agents" / "a1.md").write_text("---\nname: a1\ndescription: \"agent one\"\n---\n")
    (prof / "agents").mkdir(parents=True)
    (prof / "agents" / "judge.md").write_text("---\nname: \"judge\"\ndescription: \"judges\"\n---\n")
    (prof / "settings.json").write_text(json.dumps({"enabledPlugins": {"p1@m": True, "off@m": False}}))
    (prof / "plugins").mkdir()
    rec = {"plugins": {"p1@m": [{"scope": "user", "installPath": str(plugin if not gone else home / "nope"),
                                 "lastUpdated": "2026-10-27"}]}}
    (prof / "plugins" / "installed_plugins.json").write_text("{broken" if broken else json.dumps(rec))
    return prof


CONFIG = '''
[features]
hq = true
[[session]]
name = "s"
env = { CLAUDE_CONFIG_DIR = "~/.claude-x" }
[[project]]
name = "api"
path = "~/api"
agents = ["Api"]
'''


@pytest.fixture
def cfg(home, write_config):
    (home / "api").mkdir()
    _profile(home)
    write_config(CONFIG)
    return config.load()


def test_map_lists_projects_profiles_skills_and_agent_types(cfg, home):
    m = setup_map.build(cfg)
    api = next(p for p in m["projects"] if p["name"] == "api")
    assert api["path"] == str(home / "api") and api["agents"] == ["Api"] and api["sessions"]
    prof = next(p for p in m["profiles"] if p["dir"] == str(home / ".claude-x"))
    plugin = next(p for p in prof["plugins"] if p["id"] == "p1@m")
    assert plugin["installed"] is True
    assert {"name": "s1", "description": "does s1 things"} in plugin["skills"]
    assert {"name": "a1", "description": "agent one"} in plugin["agents"]
    assert {"name": "judge", "description": "judges"} in prof["agents"]
    assert all(p["id"] != "off@m" for p in prof["plugins"])


@pytest.mark.parametrize("broken, gone", [(True, False), (False, True)])
def test_map_survives_missing_and_broken_plugin_records(home, write_config, broken, gone):
    (home / "api").mkdir()
    _profile(home, broken=broken, gone=gone)
    write_config(CONFIG)
    m = setup_map.build(config.load())
    prof = next(p for p in m["profiles"] if p["dir"] == str(home / ".claude-x"))
    assert next(p for p in prof["plugins"] if p["id"] == "p1@m")["installed"] is False


def test_frontmatter_values_folded_quoted_and_missing(tmp_path):
    f = tmp_path / "a.md"
    f.write_text("---\nname: 'x'\ndescription: >\n  two\n  lines\n---\n")
    assert setup_map.frontmatter(f) == {"name": "x", "description": "two lines"}
    f.write_text("no frontmatter here\n")
    assert setup_map.frontmatter(f) == {}


def test_map_commands_come_from_the_parser(cfg):
    cmds = setup_map.build(cfg, parser=cli.build_parser())["commands"]
    names = {c["name"]: c["help"] for c in cmds}
    assert "usage" in names and "map" in names and names["map"]
    assert not any(n.startswith("_") for n in names)


def test_map_platform_without_and_with_operator(cfg, write_config):
    assert setup_map.build(cfg)["platform"] == {"operator": None, "rule": "self", "herdr_sessions": None}
    write_config(CONFIG.replace("[features]", '[hq]\nspecialists = { platform = "op" }\n[features]'))
    assert setup_map.build(config.load())["platform"] == {"operator": "op", "rule": "delegate", "herdr_sessions": None}


def test_map_text_sections(cfg, capsys):
    assert setup_map.show(cfg, section="specialists") == 0
    out = capsys.readouterr().out
    assert "specialists" in out and "projects" not in out
    with pytest.raises(SystemExit, match="hk map: unknown section"):
        setup_map.show(cfg, section="nope")
    setup_map.show(cfg, as_json=True)
    assert set(json.loads(capsys.readouterr().out)) == {"projects", "profiles", "catalog", "commands",
                                                        "specialists", "knowledge", "platform"}
    setup_map.show(cfg, section="platform")
    assert "operator: none — run platform actions yourself with hk" in capsys.readouterr().out


def test_cli_map_runs(cfg, capsys):
    assert cli.main(["map", "--section", "commands"]) == 0
    assert "usage" in capsys.readouterr().out


def test_items_without_frontmatter_fall_back_to_file_and_folder_names(tmp_path):
    (tmp_path / "skills" / "bare").mkdir(parents=True)
    (tmp_path / "skills" / "bare" / "SKILL.md").write_text("# no frontmatter\n")
    (tmp_path / "agents").mkdir()
    (tmp_path / "agents" / "plain.md").write_text("---\ndescription: unclosed\n")
    found = setup_map._folder(tmp_path)
    assert found["skills"] == [{"name": "bare", "description": ""}]
    assert found["agents"] == [{"name": "plain", "description": ""}]


def test_map_text_says_not_installed_and_survives_a_missing_record_file(home, write_config, capsys):
    (home / "api").mkdir()
    prof = _profile(home, gone=True)
    write_config(CONFIG)
    setup_map.show(config.load(), section="profiles")
    assert "(not installed)" in capsys.readouterr().out
    (prof / "plugins" / "installed_plugins.json").unlink()
    assert setup_map.show(config.load(), section="profiles") == 0
    assert "p1@m (not installed)" in capsys.readouterr().out


def test_project_plugins_are_looked_up_in_every_profile(home, write_config):
    (home / "api" / ".claude").mkdir(parents=True)
    (home / "api" / ".claude" / "settings.json").write_text(json.dumps({"enabledPlugins": {"proj@m": True}}))
    (home / ".claude-a1").mkdir()                       # sorts first, has no record of the plugin
    prof = _profile(home)
    plugin = home / "plugcache" / "proj"
    plugin.mkdir(parents=True)
    rec = json.loads((prof / "plugins" / "installed_plugins.json").read_text())
    rec["plugins"]["proj@m"] = [{"scope": "user", "installPath": str(plugin), "lastUpdated": "2026-10-27"}]
    (prof / "plugins" / "installed_plugins.json").write_text(json.dumps(rec))
    write_config(CONFIG + '[[session]]\nname = "t"\nenv = { CLAUDE_CONFIG_DIR = "~/.claude-a1" }\n')
    api = next(p for p in setup_map.build(config.load())["projects"] if p["name"] == "api")
    assert [(p["id"], p["installed"]) for p in api["plugins"]] == [("proj@m", True)]


def test_map_platform_names_the_running_herdr_sessions(cfg, fake_herdr, capsys):
    fake_herdr.set({"sessions": {"s1": {"running": True, "workspaces": [], "agents": []},
                                 "s2": {"running": False, "workspaces": [], "agents": []}}})
    m = setup_map.build(cfg)["platform"]["herdr_sessions"]
    assert "s1" in m["running"] and m["stopped"] == ["s2"]
    setup_map.show(cfg, section="platform")
    out = capsys.readouterr().out
    assert "Herdr sessions running: " in out and "s1" in out and "stopped: s2" in out


def test_map_platform_without_herdr(cfg, capsys):
    assert setup_map.build(cfg)["platform"]["herdr_sessions"] is None
    setup_map.show(cfg, section="platform")
    assert "Herdr sessions: unknown" in capsys.readouterr().out


def test_map_asks_herdr_only_for_the_platform_section(cfg, fake_herdr, capsys):
    fake_herdr.set({"sessions": {"s2": {"running": False, "workspaces": [], "agents": []}}})
    setup_map.show(cfg, section="projects")
    assert not [c for c in fake_herdr.calls() if c["args"][:2] == ["session", "list"]]
    capsys.readouterr()
    setup_map.show(cfg, section="platform", as_json=True)
    assert json.loads(capsys.readouterr().out)["platform"]["herdr_sessions"]["stopped"] == ["s2"]
