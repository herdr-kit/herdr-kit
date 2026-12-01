# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

from herdr_kit import config, configfile


def test_render_roundtrip(home, write_config):
    (home / "app").mkdir()
    text = configfile.render("claude", ["--x"], ["app"], {"hq": True},
                             [{"name": "team-a", "alias": "ha", "env": {"CLAUDE_CONFIG_DIR": str(home / ".claude_a")}}],
                             [{"name": "app", "path": str(home / "app"), "agents": ["App"], "tabs": [("Dev", "npm run dev")]}])
    write_config(text)
    cfg = config.load()
    assert cfg.agent_args == ["--x"]
    assert cfg.feature("hq") is True
    assert cfg.sessions[0].alias == "ha"
    assert cfg.sessions[0].env["CLAUDE_CONFIG_DIR"] == str(home / ".claude_a")
    assert cfg.project("app").tabs[0].lazy_command == "npm run dev"
    assert 'path = "~/app"' in text


def test_empty_render_is_valid(home, write_config):
    write_config(configfile.render())
    cfg = config.load()
    assert cfg.sessions[0].name == "default" and cfg.projects == []


def test_append_and_remove_project(home, write_config):
    for d in ("one", "two", "three"):
        (home / d).mkdir()
    path = write_config(configfile.render())
    for d in ("one", "two", "three"):
        configfile.append_project(path, name=d, path=str(home / d), tabs=[("Dev", "make dev")] if d == "two" else ())
    assert [p.name for p in config.load().projects] == ["one", "two", "three"]
    assert configfile.remove_project(path, "two")
    assert not configfile.remove_project(path, "two")
    cfg = config.load()
    assert [p.name for p in cfg.projects] == ["one", "three"]
    assert "make dev" not in path.read_text()
