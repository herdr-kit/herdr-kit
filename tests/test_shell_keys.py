# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

from herdr_kit import config, keybindings, shell


def test_shell_init_aliases(home, write_config):
    write_config("".join(f'[[session]]\nname = "claude-{c}"\nalias = "h{c}"\n' for c in "abcd"))
    out = shell.render("zsh")
    for c in "abcd":
        assert f"h{c}() {{" in out and f"open claude-{c}" in out
    assert "hup() {" in out and "--session" in out
    assert "hk() {" in out


def test_shell_init_no_config_and_no_short_alias(home, write_config):
    assert "hk() {" in shell.render("bash")
    write_config("[shell]\nshort_alias = false\n")
    assert "hk() {" not in shell.render("bash")


def test_shell_init_reports_config_error(home, write_config):
    write_config("[defaults]\nagent = 'nope'\n")
    assert "config error" in shell.render("zsh")


def test_keybindings_block_idempotent_and_respects_existing(home, write_config, monkeypatch):
    herdr_cfg = home / ".config" / "herdr" / "config.toml"
    herdr_cfg.parent.mkdir(parents=True)
    herdr_cfg.write_text('onboarding = false\n\n[[keys.command]]\nkey = "prefix+shift+u"\ntype = "popup"\ncommand = "x"\n')
    cfg = config.load()
    assert keybindings.install(cfg, quiet=True)
    first = herdr_cfg.read_text()
    assert not keybindings.install(cfg, quiet=True)
    assert first.count(keybindings.BEGIN) == 1
    assert 'command = "herdr-kit.start-agent"' in first
    assert "herdr-kit.reconcile" not in first.split(keybindings.BEGIN)[1].split("left unbound")[1]
    assert "[ui.sidebar.spaces]" in first
    import tomllib
    tomllib.loads(first)
    write_config("[features]\nkeybindings = false\n")
    keybindings.install(config.load(), quiet=True)
    assert keybindings.BEGIN not in herdr_cfg.read_text()


def test_versions_match():
    import tomllib
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    manifest = tomllib.loads((root / "plugin" / "herdr-plugin.toml").read_text())
    assert manifest["version"] == (root / "VERSION").read_text().strip()
    assert (root / "VERSION").read_text().strip() in (root / "CHANGELOG.md").read_text()


def test_rc_install_and_remove(home, monkeypatch):
    from herdr_kit import setup
    monkeypatch.setenv("SHELL", "/bin/zsh")
    monkeypatch.delenv("ZDOTDIR", raising=False)
    rc = home / ".zshrc"
    rc.write_text("export A=1\n")
    assert setup.install_rc() == rc
    assert setup.install_rc() is None
    assert setup.rc_installed()
    assert setup.remove_rc() == [rc]
    assert rc.read_text() == "export A=1\n"
