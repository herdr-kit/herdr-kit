# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The alarm bridge's state file: next to the compact directory, 0600, atomic, under an flock."""
import time
from types import SimpleNamespace

from herdr_kit import alarmbridge


def test_state_lives_next_to_the_compact_directory(home):
    assert alarmbridge.state_path() == home / ".local" / "state" / "herdr-kit" / "alarm-bridge.json"


def test_state_round_trip_is_0600(home):
    p = alarmbridge.state_path()
    doc = {"last_run": 1.5, "alarms": {"issue:acme/widgets#3": {"owner": "agent-a"}}, "repos": ["acme/widgets"],
           "skipped": []}
    alarmbridge.save_state(p, doc)
    assert alarmbridge.load_state(p) == doc
    assert p.stat().st_mode & 0o777 == 0o600
    alarmbridge.save_state(p, {**doc, "last_run": 2.0})                     # a replace keeps the mode
    assert alarmbridge.load_state(p)["last_run"] == 2.0 and p.stat().st_mode & 0o777 == 0o600
    assert [f.name for f in p.parent.iterdir() if f.name.endswith(".tmp")] == []


def test_a_bad_state_file_loads_empty(home, tmp_path):
    p = tmp_path / "alarm-bridge.json"
    assert alarmbridge.load_state(p) == {}                                  # missing
    p.write_text("{not json")
    assert alarmbridge.load_state(p) == {}
    p.write_text("[1, 2]")
    assert alarmbridge.load_state(p) == {}


def test_locked_refuses_a_second_holder(tmp_path):
    p = tmp_path / "alarm-bridge.json"
    with alarmbridge.locked(p) as a:
        t = time.monotonic()
        with alarmbridge.locked(p, wait=0.3) as b:
            assert b is False
        assert time.monotonic() - t >= 0.2                                  # it waited before giving up
        assert a is True
    assert (tmp_path / "alarm-bridge.json.lock").exists()
    with alarmbridge.locked(p) as c:                                        # released on exit
        assert c is True


def test_orgs_fall_back_to_repo_hygiene():
    cfg = SimpleNamespace(alarm_bridge={"orgs": []}, repo_hygiene={"orgs": ["acme"]})
    assert alarmbridge.orgs_of(cfg) == ["acme"]
    cfg = SimpleNamespace(alarm_bridge={"orgs": ["acme-labs"]}, repo_hygiene={"orgs": ["acme"]})
    assert alarmbridge.orgs_of(cfg) == ["acme-labs"]
