# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

import json
import subprocess
from pathlib import Path

import pytest

from herdr_kit.ciview import sources

FIX = Path(__file__).parent / "fixtures" / "ciview"
GOOD = (FIX / "board-v1.json").read_text()


class Run:
    """A fake subprocess.run: records argv, never lets `gh` through."""

    def __init__(self, stdout=GOOD, code=0, raises=None):
        self.stdout, self.code, self.raises, self.calls = stdout, code, raises, []

    def __call__(self, argv, **kw):
        assert argv[0] != "gh", "the board refresh must never call gh"
        self.calls.append((argv, kw))
        if self.raises:
            raise self.raises
        return subprocess.CompletedProcess(argv, self.code, self.stdout, "boom" if self.code else "")


def test_reads_file(tmp_path):
    p = tmp_path / "board.json"
    p.write_text(GOOD)
    assert len(sources.read_board({"path": str(p)}).rows) == 3


def test_reads_command_output():
    run = Run()
    b = sources.read_board({"command": ["converter", "--now"]}, run=run, timeout=7)
    assert len(b.rows) == 3
    argv, kw = run.calls[0]
    assert argv == ["converter", "--now"] and kw["timeout"] == 7 and not kw.get("shell")


def test_missing_file(tmp_path):
    with pytest.raises(sources.SourceError, match="board.json"):
        sources.read_board({"path": str(tmp_path / "board.json")})


def test_malformed_json(tmp_path):
    p = tmp_path / "board.json"
    p.write_text("{not json")
    with pytest.raises(sources.SourceError, match="JSON"):
        sources.read_board({"path": str(p)})


def test_command_failure_and_timeout():
    with pytest.raises(sources.SourceError, match="exit 3"):
        sources.read_board({"command": ["c"]}, run=Run(code=3))
    with pytest.raises(sources.SourceError, match="timed out"):
        sources.read_board({"command": ["c"]}, run=Run(raises=subprocess.TimeoutExpired(["c"], 15)))
    with pytest.raises(sources.SourceError, match="not found"):
        sources.read_board({"command": ["c"]}, run=Run(raises=FileNotFoundError()))


def test_schema_version_mismatch_message():
    with pytest.raises(sources.SourceError, match="version 2"):
        sources.read_board({"command": ["c"]}, run=Run(stdout=json.dumps({"version": 2})))


def test_no_source_configured():
    with pytest.raises(sources.SourceError, match="dispatcher_state"):
        sources.read_board({})


def test_feed_keeps_last_good_on_failure(tmp_path):
    p = tmp_path / "board.json"
    p.write_text(GOOD)
    now = [1000.0]
    feed = sources.BoardFeed({"path": str(p)}, clock=lambda: now[0])
    assert feed.board is None and feed.age_seconds() == 0
    feed.poll()
    assert len(feed.board.rows) == 3 and feed.error == ""
    p.write_text("{broken")
    now[0] = 1090.0
    feed.poll()
    assert len(feed.board.rows) == 3 and "JSON" in feed.error and feed.age_seconds() == 90
    p.write_text(GOOD)
    now[0] = 1100.0
    feed.poll()
    assert feed.error == "" and feed.age_seconds() == 0


def test_board_refresh_never_calls_gh():
    run = Run()
    feed = sources.BoardFeed({"command": ["converter"]}, run=run)
    for _ in range(3):
        feed.poll()
    assert len(run.calls) == 3


def test_command_stderr_is_cleaned_in_the_reason():
    from herdr_kit.ciview import sources
    bad = subprocess.CompletedProcess([], 2, "", "boom\x1b]52;c;QQ==\x07\x1b[2J")
    with pytest.raises(sources.SourceError) as e:
        sources.read_board({"command": ["x"]}, run=lambda *a, **k: bad)
    assert "\x1b" not in str(e.value) and "\x07" not in str(e.value)


def run_returning(exc):
    def run(*a, **k):
        raise exc
    return run


def test_command_output_that_is_not_text_is_a_reason_not_a_crash():
    from herdr_kit.ciview import sources
    with pytest.raises(sources.SourceError) as e:
        sources.read_board({"command": ["x"]}, run=run_returning(UnicodeDecodeError("utf-8", b"\xff", 0, 1, "bad")))
    assert "text" in str(e.value)


@pytest.mark.parametrize("raw", [b"\xff\xfe{", b'{"version": 1, "generated_at": "9999-12-31T23:59:59-05:00"}'])
def test_extreme_input_is_read_or_refused_with_a_reason(tmp_path, raw):
    from herdr_kit.ciview import sources
    p = tmp_path / "b.json"
    p.write_bytes(raw)
    try:
        b = sources.read_board({"path": str(p)})
    except sources.SourceError as e:
        assert str(e)
    else:
        assert b.generated_at is None            # an unrepresentable time reads as missing


def test_a_huge_integer_is_a_reason_not_a_crash(tmp_path):
    from herdr_kit.ciview import sources
    p = tmp_path / "b.json"
    p.write_text('{"version": 1, "rows": [{"key": "a", "queue_pos": ' + "9" * 5000 + "}]}")
    with pytest.raises(sources.SourceError) as e:
        sources.read_board({"path": str(p)})
    assert "not valid JSON" in str(e.value)


def test_the_path_in_an_error_is_cleaned(tmp_path):
    from herdr_kit.ciview import sources
    bad = tmp_path / "evil\x1b]52;c;QQ==\x07\x9b.json"
    with pytest.raises(sources.SourceError) as e:
        sources.read_board({"path": str(bad)})
    assert "\x1b" not in str(e.value) and "\x07" not in str(e.value) and "\x9b" not in str(e.value)
    bad.write_text("{nope")
    with pytest.raises(sources.SourceError) as e:
        sources.read_board({"path": str(bad)})
    assert "\x1b" not in str(e.value) and "\x07" not in str(e.value) and "\x9b" not in str(e.value)
