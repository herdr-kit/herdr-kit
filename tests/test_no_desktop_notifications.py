# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The test suite never raises a real desktop notification: an `osascript` call made through herdr_kit.compact or
herdr_kit.hooks is answered by the conftest guard and recorded in `blocked_osascript`, so a test that reaches
`compact.alarm` without a stub of its own stays silent on a developer's Mac."""

import subprocess

import pytest
from test_rules_launch import AG, world  # noqa: F401  (the offender's scenario and its fixture)

from herdr_kit import compact, hooks
from herdr_kit.rules import launch


class _Darwin:
    """compact's `platform` as seen on a Mac, so the osascript branch runs on Linux CI too (compact module only)."""

    def __getattr__(self, name):
        import platform
        return getattr(platform, name)

    @staticmethod
    def system():
        return "Darwin"


@pytest.fixture
def real_exec(monkeypatch):
    """Spy on the lowest level: every process the suite really starts. An osascript start is a real notification."""
    started = []
    real = subprocess.Popen

    class Spy(real):
        def __init__(self, args, *a, **kw):
            started.append(list(args) if not isinstance(args, str) else [args])
            if started[-1][0] == "osascript":
                raise OSError("a real osascript was started by a test")
            super().__init__(args, *a, **kw)

    monkeypatch.setattr(subprocess, "Popen", Spy)
    return started


@pytest.fixture
def mac(monkeypatch):
    monkeypatch.setattr(compact, "platform", _Darwin())


def real_osascript(started):
    return [a for a in started if a[0] == "osascript"]


def test_alarm_on_a_mac_does_not_start_osascript(home, mac, real_exec, blocked_osascript):
    compact.alarm(None, "text")
    assert real_osascript(real_exec) == []
    assert len(blocked_osascript) == 1
    assert blocked_osascript[0][0] == "osascript" and "text" in blocked_osascript[0][-1]


def test_hooks_notification_script_does_not_start_osascript(home, real_exec, blocked_osascript):
    assert hooks.osa('display notification "x" with title "t"').returncode == 0
    assert real_osascript(real_exec) == []
    assert len(blocked_osascript) == 1


def test_guard_tick_without_a_notify_stays_silent(world, mac, real_exec, blocked_osascript):  # noqa: F811
    spawned = []
    old = ["claude", "--settings", str(world.root / "launch" / "old" / "settings.json")]
    two = [dict(AG), dict(AG, name="rev", pane_id="w1:p2")]
    kw = dict(argv_of=lambda s, p: old, spawn=spawned.append, tell=lambda *a: None)
    launch.guard_tick(world.cfg, {"one": two}, now=1000.0, **kw)
    launch.guard_tick(world.cfg, {"one": two}, now=1600.0, outcome=lambda *a: "done", **kw)
    assert launch.guards_stopped(world.cfg)
    assert real_osascript(real_exec) == []
    assert len(blocked_osascript) == 1 and "restarts for rules guards are stopped" in blocked_osascript[0][-1]


def test_other_processes_are_still_run_for_real(home):
    assert compact.subprocess.run(["echo", "hi"], capture_output=True, text=True).stdout == "hi\n"
