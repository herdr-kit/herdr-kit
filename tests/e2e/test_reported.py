# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Gaps reported from a real second computer, as scenarios: each was a strict xfail until its fix landed."""

from conftest import USER_PATH


def test_setup_offers_compact(machine, source):
    out = machine("zsh").install(source).stdout
    steps = [line for line in out.splitlines() if "/" not in line]   # paths name the test, so leave them out
    assert any("compact" in line.lower() for line in steps), out


def test_install_folder_needs_no_mise_trust(machine, source):
    m = machine("zsh")
    (m.home / ".zshrc").write_text('eval "$(mise activate zsh)"\n')
    m.install(source)
    p = m.run("cd ~/.local/share/herdr-kit && hk version && hk doctor", check=False,
              env={"PATH": USER_PATH})
    assert "not trusted" not in p.stdout + p.stderr


def test_hq_with_defaults_needs_no_move(installed):
    m = installed("zsh")
    cfg = m.home / ".config" / "herdr-kit" / "config.toml"
    text = cfg.read_text()
    assert "\nhq = false" in text
    cfg.write_text(text.replace("\nhq = false", "\nhq = true", 1))
    m.run("hk up")
    assert (m.home / ".local" / "state" / "herdr-kit" / "hq" / "AGENTS.md").is_file()
    doctor = m.run("hk doctor", check=False).stdout
    assert "HQ workspace (" in doctor and "move it by hand" not in doctor, doctor


def test_hq_without_herdr_finds_platform_commands(installed):
    m = installed("zsh")
    cfg = m.home / ".config" / "herdr-kit" / "config.toml"
    cfg.write_text(cfg.read_text().replace("\nhq = false", "\nhq = true", 1))
    m.run("hk up")
    commands = m.run("hk map --section commands").stdout
    assert all(name in commands for name in ("compact", "restart", "activate")), commands
    assert "operator: none" in m.run("hk map --section platform").stdout
