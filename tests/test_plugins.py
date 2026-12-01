# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

import pytest

from herdr_kit import config, configfile, keybindings, plugins


def test_recommended_expands_and_unknown_is_rejected(home, write_config):
    write_config('[plugins]\ninstall = ["recommended"]\n')
    rec = [i for i, v in plugins.catalog().items() if v.get("recommended")]
    assert config.load().plugins == rec and rec
    write_config('[plugins]\ninstall = ["nope"]\n')
    with pytest.raises(config.ConfigError, match="unknown item 'nope'"):
        config.load()


def test_custom_plugin_item(home, write_config):
    write_config('''
[plugins]
install = ["my-tool"]
[[plugin]]
id = "my-tool"
source = "me/my-tool"
ref = "v1.0.0"
keys = [{ key = "prefix+m", action = "open" }]
''')
    cfg = config.load()
    assert [i["id"] for i in plugins.wanted(cfg)] == ["my-tool"]
    entries = plugins.keybinding_entries(cfg)
    assert entries[0][2][3] == 'command = "my-tool.open"'


def test_sync_installs_upgrades_and_respects_local(home, write_config, fake_herdr):
    write_config('[plugins]\ninstall = ["herdr-sidebar", "herdr-file-viewer"]\n')
    fake_herdr.set({"sessions": {}, "plugins": [
        {"plugin_id": "herdr-file-viewer", "source": {"kind": "github", "requested_ref": "v1.0.0"}}]})
    cfg = config.load()
    assert plugins.sync(cfg, log=lambda m: None) == 0
    installs = [c["args"] for c in fake_herdr.calls() if c["args"][:2] == ["plugin", "install"]]
    assert {a[2] for a in installs} == {"alexarthurs/herdr-sidebar/plugins/herdr-sidebar", "smarzban/herdr-file-viewer"}
    assert all("--yes" in a and "--ref" in a for a in installs)
    # now in sync: nothing to do
    before = len(fake_herdr.calls())
    plugins.sync(cfg, log=lambda m: None)
    assert not [c for c in fake_herdr.calls()[before:] if c["args"][:2] == ["plugin", "install"]]
    # newer installed version and local links are left alone
    fake_herdr.set({"sessions": {}, "plugins": [
        {"plugin_id": "herdr-sidebar", "source": {"kind": "local"}},
        {"plugin_id": "herdr-file-viewer", "source": {"kind": "github", "requested_ref": "v9.0.0"}}]})
    before = len(fake_herdr.calls())
    plugins.sync(cfg, log=lambda m: None)
    assert not [c for c in fake_herdr.calls()[before:] if c["args"][:2] == ["plugin", "install"]]


def test_shortcuts_in_managed_block(home, write_config, monkeypatch, tmp_path):
    write_config('[plugins]\ninstall = ["herdr-file-viewer", "lazygit"]\n')
    herdr_cfg = home / ".config" / "herdr" / "config.toml"
    herdr_cfg.parent.mkdir(parents=True)
    herdr_cfg.write_text('[[keys.command]]\nkey = "prefix+f"\ntype = "popup"\ncommand = "mine"\n')
    monkeypatch.setenv("PATH", str(tmp_path))      # no lazygit on PATH -> popup shortcut skipped
    keybindings.install(config.load(), quiet=True)
    text = herdr_cfg.read_text()
    assert "herdr-file-viewer.open-file-viewer-tab" in text
    assert "prefix+f is already bound elsewhere" in text
    assert "lazygit" not in text.split(keybindings.BEGIN)[1]
    (tmp_path / "lazygit").write_text("#!/bin/sh\n")
    (tmp_path / "lazygit").chmod(0o755)
    keybindings.install(config.load(), quiet=True)
    import tomllib
    assert 'type = "popup"' in herdr_cfg.read_text().split(keybindings.BEGIN)[1]
    tomllib.loads(herdr_cfg.read_text())


def test_set_plugins_edits_in_place(home, write_config):
    path = write_config(configfile.render(plugins=["herdr-sidebar"]))
    configfile.set_plugins(path, ["herdr-sidebar", "lazygit"])
    assert config.load().plugins == ["herdr-sidebar", "lazygit"]
    assert path.read_text().count("[plugins]") == 1
    path.write_text('[[project]]\nname = "x"\npath = "/"\n')
    configfile.set_plugins(path, ["lazygit"])
    assert config.load().plugins == ["lazygit"]
    assert path.read_text().index("[plugins]") < path.read_text().index("[[project]]")
