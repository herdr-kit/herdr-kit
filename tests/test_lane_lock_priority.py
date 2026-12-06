# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The priority marker: a waiter whose label starts with a priority prefix goes before the others."""
import json
import os

import pytest

from herdr_kit import lane_lock as ll

PREFIXES = ["promote:", "fast-lane:"]


@pytest.fixture
def lock_dir(tmp_path):
    return str(tmp_path / "lanes")


def test_is_priority_matches_prefixes():
    assert ll.is_priority("promote:x", PREFIXES) and ll.is_priority("fast-lane:y", PREFIXES)
    assert not ll.is_priority("agent:z", PREFIXES) and not ll.is_priority("", PREFIXES)
    assert not ll.is_priority("promote:x", [])


def test_marker_roundtrip_is_atomic(lock_dir):
    assert ll.register_marker(lock_dir, 123, "promote:x", clock=lambda: 0)
    assert ll.read_marker(lock_dir) == {"pid": 123, "owner": "promote:x", "at": "1970-01-01T00:00:00Z"}
    assert ll.marker_path(lock_dir).endswith("heavy-lane.promote-waiting.json")
    assert sorted(os.listdir(lock_dir)) == ["heavy-lane.promote-waiting.json"]      # no .tmp left


@pytest.mark.parametrize("content", ["garbage", "[]", '{"pid": "x"}', '{"pid": 0}', '{"pid": true}', '{"owner": "a"}'])
def test_malformed_marker_is_no_marker(lock_dir, content):
    os.makedirs(lock_dir)
    with open(ll.marker_path(lock_dir), "w") as f:
        f.write(content)
    assert ll.read_marker(lock_dir) is None


def test_missing_marker_is_no_marker(lock_dir):
    assert ll.read_marker(lock_dir) is None


def test_register_failure_is_false_not_an_exception(tmp_path):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    assert ll.register_marker(str(blocker / "lanes"), 1, "promote:x") is False


def test_clear_marker_only_when_ours(lock_dir):
    ll.register_marker(lock_dir, 5, "promote:a")
    assert ll.clear_marker(lock_dir, 6) is False and ll.read_marker(lock_dir)["pid"] == 5
    assert ll.clear_marker(lock_dir, 5) is True and ll.read_marker(lock_dir) is None
    assert ll.clear_marker(lock_dir, 5) is True        # nothing left to clear is fine


def test_a_second_registration_overwrites_and_the_first_does_not_clear_it(lock_dir):
    ll.register_marker(lock_dir, 5, "promote:a")
    ll.register_marker(lock_dir, 6, "promote:b")
    assert ll.clear_marker(lock_dir, 5) is False
    assert ll.read_marker(lock_dir)["owner"] == "promote:b"


def test_live_marker_removes_a_dead_one(lock_dir):
    ll.register_marker(lock_dir, 5, "promote:a")
    assert ll.live_marker(lock_dir, alive=lambda m: False) is None
    assert not os.path.exists(ll.marker_path(lock_dir))


def test_live_marker_judges_by_pid_and_registration_time(lock_dir):
    ll.register_marker(lock_dir, 5, "promote:a", clock=lambda: 0)
    seen = []

    def alive(owner):
        seen.append(owner)
        return True
    assert ll.live_marker(lock_dir, alive=alive)["pid"] == 5
    assert seen == [{"pid": 5, "since": "1970-01-01T00:00:00Z"}]      # a pid reused after `at` is not the waiter


def test_decide_yield_table():
    marker = {"pid": 9, "owner": "promote:a", "at": "x"}
    kw = dict(prefixes=PREFIXES, max_min=45)
    assert ll.decide_yield("promote:b", marker, None, 0, **kw)[0] == "go"        # a priority waiter never stands aside
    assert ll.decide_yield("agent:z", None, None, 0, **kw)[0] == "go"            # no marker
    assert ll.decide_yield("agent:z", marker, None, 0, prefixes=PREFIXES, max_min=0)[0] == "go"     # 0 = never yield
    verdict, text = ll.decide_yield("agent:z", marker, None, 1000, **kw)         # first look: yield
    assert verdict == "yield" and text.startswith("lane: YIELDING to 'promote:a' (pid 9)")
    assert ll.decide_yield("agent:z", marker, 1000, 1000 + 45 * 60 - 1, **kw)[0] == "yield"
    verdict, text = ll.decide_yield("agent:z", marker, 1000, 1000 + 45 * 60, **kw)
    assert verdict == "bound" and text.startswith("lane: YIELD BOUND REACHED after 45.0 min")
    assert "'promote:a' (pid 9) is still waiting" in text


def test_marker_file_is_the_documented_json(lock_dir):
    ll.register_marker(lock_dir, 77, "fast-lane:q")
    data = json.loads(open(ll.marker_path(lock_dir)).read())
    assert set(data) == {"pid", "owner", "at"} and data["pid"] == 77
