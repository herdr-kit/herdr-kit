# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The compact daemon runs the hook timeout watch: muted while compact is halted, never in `once --dry-run`, and a
failure of it never stops the tick."""

import pytest

from herdr_kit import compact, config, herdr, hookwatch


@pytest.fixture
def daemon(tmp_path, monkeypatch, home):
    monkeypatch.setattr(herdr, "sessions", lambda: {})
    halt = tmp_path / "HALT"

    def build(enabled=True):
        path = tmp_path / "config.toml"
        path.write_text(f'[compact]\nenabled = {str(enabled).lower()}\nhalt_file = "{halt}"\n'
                        f'[hook_watch]\nenabled = true\n[[project]]\nname = "x"\npath = "{home}"\n')
        return config.load(path, check_paths=False)

    calls = []
    monkeypatch.setattr(hookwatch, "tick", lambda cfg, now=None, muted=False: calls.append((now, muted)))
    return build, calls, halt


def test_the_daemon_runs_the_watch(daemon):
    build, calls, _ = daemon
    compact.tick(build(), now=1000.0)
    assert calls == [(1000.0, False)]


def test_a_halt_file_or_disabled_compact_mutes_it(daemon):
    build, calls, halt = daemon
    compact.tick(build(enabled=False), now=1000.0)
    halt.write_text("")
    compact.tick(build(), now=1100.0)
    assert [muted for _, muted in calls] == [True, True]


def test_once_dry_run_does_not_run_it(daemon):
    build, calls, _ = daemon
    compact.tick(build(), now=1000.0, send=False, watches=False)
    assert calls == []


def test_its_failure_is_logged_and_does_not_stop_the_tick(daemon, monkeypatch):
    build, _, _ = daemon

    def boom(cfg, now=None, muted=False):
        raise OSError("disk gone")

    monkeypatch.setattr(hookwatch, "tick", boom)
    assert compact.tick(build(), now=1000.0) == []
    assert "hook_watch_error" in (compact.root() / "log.ndjson").read_text()
    assert "hook_watch_error" in compact.TICK_ERRORS
