# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from herdr_kit.ciview import model

FIX = Path(__file__).parent / "fixtures" / "ciview"


def fixture():
    return json.loads((FIX / "board-v1.json").read_text())


def test_load_board_reads_fixture():
    b = model.load_board(fixture())
    assert [p.name for p in b.pools] == ["pool-a", "pool-b"]
    assert (b.pools[0].heavy_used, b.pools[0].heavy_limit) == (7, 7)
    assert [r.state for r in b.runners] == ["online", "offline", "drain"]
    assert b.main.verdict == "green"
    assert b.main.verdict_at == datetime(2026, 11, 7, 9, 46, tzinfo=timezone.utc)
    assert [r.key for r in b.rows] == ["PR #101", "PR #102", "PR #103"]
    assert b.rows[0].klass == "class-x"
    assert b.rows[0].waiting_since == datetime(2026, 11, 7, 9, 32, tzinfo=timezone.utc)
    assert b.rows[1].stale_statuses[0].context == "ci-heavy-grant"
    assert b.rows[2].jobs[1].state == "failure"
    assert b.rows[2].red_jobs == ["bats-shard-3"]


def test_load_board_refuses_other_version():
    data = fixture()
    data["version"] = 2
    with pytest.raises(model.BoardError, match="version"):
        model.load_board(data)
    del data["version"]
    with pytest.raises(model.BoardError, match="version"):
        model.load_board(data)


def test_unknown_stage_and_state_are_kept():
    data = fixture()
    data["rows"][0]["stage"] = "weird"
    data["main"]["verdict"] = "odd"
    b = model.load_board(data)
    assert b.rows[0].stage == "weird"
    assert b.main.verdict == "odd"


def test_missing_optional_fields_default():
    b = model.load_board({"version": 1, "rows": [{"key": "PR #1", "stage": "light"}]})
    r = b.rows[0]
    assert (r.klass, r.queue_pos, r.waiting_since, r.runner, r.red_jobs, r.stale_statuses, r.jobs) == ("", None, None, None, [], [], [])
    assert b.pools == [] and b.runners == [] and b.main is None and b.generated_at is None


def test_parse_ts():
    assert model.parse_ts("2026-11-07T10:00:00Z") == datetime(2026, 11, 7, 10, 0, tzinfo=timezone.utc)
    assert model.parse_ts("2026-11-07T11:00:00+01:00") == datetime(2026, 11, 7, 10, 0, tzinfo=timezone.utc)
    assert model.parse_ts("2026-11-07T10:00:00.250Z").microsecond == 250000
    assert model.parse_ts(None) is None
    assert model.parse_ts("not a time") is None


def test_repo_and_run_id_are_read_and_json_round_trips():
    data = {"version": 1, "main": {"sha": "abc", "verdict": "red", "verdict_at": "2026-11-07T10:00:00Z"},
            "rows": [{"key": "PR #1", "stage": "tests", "repo": "o/r", "run_id": 42, "waiting_since": "2026-11-07T09:00:00Z"}]}
    b = model.load_board(data)
    assert (b.rows[0].repo, b.rows[0].run_id) == ("o/r", 42)
    back = model.to_dict(b)
    assert back["rows"][0]["waiting_since"] == "2026-11-07T09:00:00Z" and back["main"]["verdict_at"] == "2026-11-07T10:00:00Z"
    json.dumps(back)


def test_documented_examples_load():
    """docs/examples/board-v1.json is a valid board; docs/examples/ci-view.toml is a valid [ci_view] section."""
    import tomllib
    from herdr_kit import config
    ex = FIX.parents[2] / "docs" / "examples"
    board = model.load_board(json.loads((ex / "board-v1.json").read_text()))
    assert board.rows and any(r.repo and r.run_id for r in board.rows)
    errors, warnings = [], []
    st = config.load_ci_view(tomllib.loads((ex / "ci-view.toml").read_text()), errors, warnings)
    assert not errors and st["enabled"] and st["dispatcher_state"]["command"]


@pytest.mark.parametrize("raw,expected", [("a\x1b[2Jb", "a[2Jb"), ("x\x9by", "xy"), ("l1\r\nl2\tz", "l1  l2 z"), ("r‮tl", "rtl"),
                                          ("lone\ud800", "lone"), ("café ✓ 日本", "café ✓ 日本"),
                                          ("zero\u200bwidth\u2060join", "zerowidthjoin"), ("pri\ue000vate", "private")])
def test_clean_removes_what_a_terminal_would_obey_and_keeps_text(raw, expected):
    assert model.clean(raw) == expected


@pytest.mark.parametrize("url,ok", [("https://a.test/x?y=1", True), ("http://a.test", True), ("javascript:alert(1)", False),
                                    ("https://a.test/‮", False), ("https://a.test/a b", False), ("https://a\x9b.test", False),
                                    ("https://a.test/" + "x" * 3000, False), (None, False), (5, False),
                                    ("https://a.test/\ud800", False), ("https://a.test/\u200b", False),
                                    ("https://a.test/\ue000", False)])
def test_safe_url_allows_only_plain_http_links(url, ok):
    assert (model.safe_url(url) == url) is ok


def test_rows_with_the_same_key_get_distinct_keys():
    b = model.load_board({"version": 1, "rows": [{"key": "#1 ci"}, {"key": "#1 ci"}, {"key": "#1 ci"}, {"key": "#2 ci"}]})
    keys = [r.key for r in b.rows]
    assert len(set(keys)) == 4 and keys[0] == "#1 ci" and keys[3] == "#2 ci"


# --- DX batch (v0.58.0) ------------------------------------------------------------------------------------

def test_workflow_joins_the_key_unless_the_key_names_it_already():
    b = model.load_board({"version": 1, "rows": [
        {"key": "#2953", "workflow": "Infra CI", "stage": "tests"},
        {"key": "#2954 infra", "workflow": "infra", "stage": "tests"},
        {"key": "#2955", "stage": "tests"}]})
    assert [r.key for r in b.rows] == ["#2953 Infra CI", "#2954 infra", "#2955"]
    assert b.rows[0].workflow == "Infra CI"


def test_two_rows_with_one_key_are_told_apart_by_run_id_then_by_number():
    b = model.load_board({"version": 1, "rows": [
        {"key": "#9", "stage": "tests", "run_id": 111}, {"key": "#9", "stage": "tests", "run_id": 222},
        {"key": "#8", "stage": "tests"}, {"key": "#8", "stage": "tests"}, {"key": "#8", "stage": "tests"}]})
    assert [r.key for r in b.rows] == ["#9", "#9 ·222", "#8", "#8 (2)", "#8 (3)"]
    assert len({r.key for r in b.rows}) == 5


def test_pool_holders_and_board_repo_are_read_and_cleaned():
    b = model.load_board({"version": 1, "repo": "o/r", "pools": [{"name": "p", "heavy_used": 7, "heavy_limit": 6,
                                                                    "holders": ["#1", "#2\x1b[2J", 3, "x"]}], "rows": []})
    assert b.repo == "o/r" and b.pools[0].holders == ["#1", "#2[2J", "x"]
    assert model.load_board({"version": 1, "pools": [{"name": "p"}]}).pools[0].holders == []
    assert model.to_dict(b)["pools"][0]["holders"] == ["#1", "#2[2J", "x"]


def test_the_workflow_is_found_as_a_word_not_as_a_piece_of_another_word():
    b = model.load_board({"version": 1, "rows": [
        {"key": "#1 specific", "workflow": "ci"}, {"key": "#2 CI-heavy", "workflow": "ci"}, {"key": "#3 ci", "workflow": "ci"}]})
    assert [r.key for r in b.rows] == ["#1 specific ci", "#2 CI-heavy", "#3 ci"]


def test_a_numbered_key_never_collides_with_a_key_the_board_already_has():
    b = model.load_board({"version": 1, "rows": [{"key": "#8"}, {"key": "#8"}, {"key": "#8 (2)"}, {"key": "#8"}]})
    assert len({r.key for r in b.rows}) == 4
