# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

import json
import os
import re
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import pytest

from herdr_kit.ciview import alarms, model, render

FIX = Path(__file__).parent / "fixtures" / "ciview"
NOW = datetime(2026, 11, 7, 10, 0, tzinfo=timezone.utc)
TH = alarms.Thresholds()
PLAIN = render.View(color=False, links=False)


def two_cases():
    return model.load_board(json.loads((FIX / "board-two-cases.json").read_text()))


def board(rows, main=None, **extra):
    d = {"version": 1, "rows": rows, **extra}
    if main:
        d["main"] = main
    return model.load_board(d)


def frame(b, view=PLAIN, width=120, height=22, age=10):
    return render.render(b, view, width, height, NOW, TH, age_seconds=age)


@pytest.mark.parametrize("width,height", [(80, 16), (120, 20), (200, 20)])
def test_frame_matches_snapshot(width, height):
    got = "\n".join(frame(two_cases(), width=width, height=height)) + "\n"
    snap = FIX / f"frame-{width}.txt"
    if os.environ.get("UPDATE_SNAPSHOTS"):
        snap.write_text(got)
    assert got == snap.read_text()


def test_case_slot_wait_is_marked():
    line = next(x for x in frame(two_cases()) if "PR #201" in x and "heavy slot" in x)
    assert "28 min ⚠" in line and "class-x" in line and line.lstrip("▶ ").startswith("PR #201")


def test_case_orphan_status_is_marked():
    line = next(x for x in frame(two_cases()) if x.lstrip("▶ ").startswith("PR #202"))
    assert "5 h ⚠" in line and "orphan: ci-heavy-grant" in line
    assert "class-y/first" in line          # the class is shown verbatim


def test_empty_board_says_no_prs():
    out = "\n".join(frame(board([])))
    assert "no PRs" in out and "ALARMS none" in out


def test_none_board_says_no_data():
    out = "\n".join(frame(None))
    assert "no data" in out and "POOLS" not in out


def test_unknown_stage_and_verdict_show_question_marks():
    out = "\n".join(frame(board([{"key": "PR #1", "stage": "weird"}], main={"sha": "abc", "verdict": "odd"})))
    assert "????? ?" in out and "odd" in out


def test_exactly_height_lines_and_width_bound():
    rows = [{"key": f"PR #{i}", "stage": "tests", "class": "クラス", "title": "日本語🙂" * 5, "runner": "ランナー"} for i in range(30)]
    for width in (60, 80, 120):
        out = frame(board(rows), width=width, height=12)
        assert len(out) == 12
        assert all(render.display_width(x) <= width for x in out)


def test_scroll_shows_more_marker_and_keeps_selection_visible():
    rows = [{"key": f"PR #{i}", "stage": "tests"} for i in range(30)]
    first = frame(board(rows), render.View(color=False, links=False, selected=0), height=12)
    assert any(re.search(r"↓ \d+ more", x) for x in first)
    last = frame(board(rows), render.View(color=False, links=False, selected=29), height=12)
    assert any(x.startswith("▶ PR #") for x in last)
    assert not any("more" in x for x in last)


def long_board():
    return board([{"key": "#2953", "workflow": "Infra CI", "stage": "grant", "class": "other-pr (isolation)", "waiting_since": "2026-11-07T09:30:00Z",
                   "waiting_on": "heavy slot runner-host", "runner": "ci-runner-runner-host-01", "red_jobs": ["bats-shard-3"]},
                  {"key": "#2954", "workflow": "codeql", "stage": "tests", "class": "light", "waiting_since": "2026-11-07T09:55:00Z",
                   "waiting_on": "schedule-watchdog", "runner": "ci-runner-linux-02"}])


def test_columns_fit_their_content_and_the_waiting_on_column_gets_no_empty_room():
    lines = frame(long_board(), width=200)
    body = "\n".join(lines)
    for text in ("#2953 Infra CI", "other-pr (isolation)", "ci-runner-runner-host-01", "heavy slot runner-host", "schedule-watchdog", "#2954 codeql"):
        assert text in body, text
    assert "…" not in body
    head = next(x for x in lines if x.lstrip().startswith("ITEM"))
    assert head.index("RUNNER") - head.index("WAITING ON") < len("WAITING ON") + 25      # not 60 columns of nothing


def test_narrow_shrinks_flexible_columns_then_drops_runner_then_class_then_wait_detail():
    b = long_board()
    head = lambda w: next(x for x in frame(b, width=w) if x.lstrip().startswith("ITEM"))  # noqa: E731
    assert "RUNNER" in head(200) and "CLASS" in head(200)
    widths = (110, 80, 70, 60)
    narrow = [head(w) for w in widths]
    assert all(render.display_width(h) <= w for h, w in zip(narrow, widths, strict=True))
    assert "RUNNER" in narrow[0] and "RUNNER" not in narrow[1] and "CLASS" in narrow[1]
    assert "CLASS" not in narrow[2] and "WAITING ON" in narrow[2]
    assert "WAITING ON" not in narrow[3] and "WAIT" in narrow[3]
    assert next(x for x in frame(b, width=110) if x.lstrip("▶ ").startswith("#2953 Infra CI"))      # the item name is the last to be cut


def test_stale_data_banner():
    assert "data 120 s old" in frame(two_cases(), age=120)[0]
    colored = frame(two_cases(), render.View(links=False), age=120)[0]
    assert "\033[1;31mdata 120 s old" in colored


def test_detail_collapses_groups_but_expands_red():
    out = "\n".join(frame(two_cases(), replace(PLAIN, detail_key="PR #203"), height=20))
    assert "▾ bats" in out and "bats-shard-3" in out and "✗" in out
    assert "▸ e2e  1/2 ✓" in out and "e2e-1" not in out
    out = "\n".join(frame(two_cases(), replace(PLAIN, detail_key="PR #203", expanded=frozenset({"e2e"})), height=20))
    assert "e2e-1" in out


def test_detail_without_jobs_says_so():
    out = "\n".join(frame(two_cases(), replace(PLAIN, detail_key="PR #204", notice="GitHub budget used")))
    assert "no job list" in out and "GitHub budget used" in out


def test_osc8_only_when_links_enabled():
    linked = "\n".join(frame(two_cases(), render.View(color=False, links=True)))
    assert "\033]8;;https://example.test/pull/201\033\\PR #201\033]8;;\033\\" in linked
    assert "\033]8;;" not in "\n".join(frame(two_cases(), PLAIN))


def test_no_escape_sequences_when_color_and_links_off():
    assert "\033" not in "\n".join(frame(two_cases(), PLAIN)) and "\033" not in "\n".join(frame(two_cases(), replace(PLAIN, detail_key="PR #203")))


def test_state_is_never_colour_only():
    plain = [re.sub(r"\033\[[0-9;]*m", "", x).rstrip() for x in frame(two_cases(), render.View(links=False))]
    assert plain == frame(two_cases(), PLAIN)


def test_filter_red_and_waiting():
    red = "\n".join(frame(two_cases(), replace(PLAIN, filter="red")))
    assert "PR #203" in red and "PR #204" not in red
    waiting = "\n".join(frame(two_cases(), replace(PLAIN, filter="waiting")))
    assert "PR #201" in waiting and "PR #203" not in waiting
    assert "no PRs match filter" in "\n".join(frame(board([{"key": "PR #1", "stage": "tests"}]), replace(PLAIN, filter="red")))


def test_filter_red_is_only_rows_with_red_jobs_and_problems_adds_alarms():
    b = board([{"key": "PR #1", "stage": "grant", "waiting_since": "2026-11-07T09:00:00Z"},      # slot-wait alarm, nothing red
               {"key": "PR #2", "stage": "tests", "red_jobs": ["bats"]},
               {"key": "PR #3", "stage": "tests"}])
    def keys(f):
        return {r.key for r in render.visible_rows(b, replace(PLAIN, filter=f), NOW, TH)}

    assert keys("red") == {"PR #2"}
    assert keys("problems") == {"PR #1", "PR #2"}
    assert keys("all") == {"PR #1", "PR #2", "PR #3"}
    only_wait = board([{"key": "PR #1", "stage": "grant", "waiting_since": "2026-11-07T09:00:00Z"}])
    assert "no PRs match filter 'red'" in "\n".join(frame(only_wait, replace(PLAIN, filter="red")))


def test_clip_and_width_helpers():
    assert render.display_width("日本") == 4 and render.display_width("é") == 1
    assert render.display_width("\033[31mred\033[0m") == 3
    assert render.clip("abcdef", 4) == "abc…" and render.clip("abc", 4) == "abc" and render.clip("日本語", 5) == "日本…"
    cut = render.clip(render.link("https://x.test", "abcdef", True), 4)
    assert cut.endswith("\033]8;;\033\\") and render.display_width(cut) == 4


def test_stage_bar():
    assert render.stage_bar("tests") == "■■▶·· tests"
    assert render.stage_bar("tests", "tests") == "■■✗·· tests"
    assert render.stage_bar("done") == "■■■■■ done"
    assert render.stage_bar("light") == "▶···· light"


# --- hostile text (review of #244) ------------------------------------------------------------------------

HOSTILE = "x\x1b[2Jy\x1b]52;c;QQ==\x07z\x9b31m‮reversed\r\nnext"


def hostile_board():
    row = {"key": "PR #1" + HOSTILE, "stage": "tests", "title": HOSTILE, "class": HOSTILE, "sha": HOSTILE, "runner": HOSTILE,
           "url": "https://example.test/pull/1\x1b]52;c;QQ==\x07", "waiting_on": HOSTILE, "red_jobs": [HOSTILE],
           "stale_statuses": [{"context": HOSTILE, "state": "pending", "since": "2026-11-07T05:00:00Z"}],
           "jobs": [{"name": HOSTILE, "group": HOSTILE, "state": HOSTILE, "seconds": 3, "url": "javascript:alert(1)"}]}
    return board([row], main={"sha": HOSTILE, "verdict": HOSTILE, "url": "https://ok.test/m\x07"},
                 pools=[{"name": HOSTILE, "heavy_used": 1, "heavy_limit": 2}],
                 runners=[{"name": HOSTILE, "pool": HOSTILE, "state": "online"}])


@pytest.mark.parametrize("view", [PLAIN, render.View(color=True, links=True)])
@pytest.mark.parametrize("detail", [False, True])
def test_no_escape_from_the_board_reaches_the_frame(view, detail):
    b = hostile_board()
    v = replace(view, detail_key=b.rows[0].key) if detail else view
    text = "\n".join(frame(b, v, width=200, height=30))
    stripped = render._ESCAPES.sub("", text)
    assert not re.search(r"[\x00-\x08\x0b-\x1f\x7f-\x9f‪-‮⁦-⁩]", stripped), repr(stripped)
    if not view.links:
        assert "\x1b" not in text
    else:
        assert "javascript" not in text and "QQ==\x07" not in text


def test_only_http_urls_become_links():
    b = board([{"key": "a", "stage": "tests", "url": u} for u in ("ftp://x", "file:///etc/passwd", "https://a.test/p", "http://a.test/p q")])
    assert [r.url for r in b.rows] == ["", "", "https://a.test/p", ""]


def test_age_comes_from_generated_at_not_from_the_read():
    b = board([{"key": "a", "stage": "tests"}], generated_at="2026-11-07T09:50:00Z")   # 10 min before NOW
    top = frame(b, render.View(color=False, links=False, stale_after=90), age=2)[0]
    assert "data 600 s old" in top
    fresh = board([{"key": "a", "stage": "tests"}], generated_at="2026-11-07T09:59:50Z")
    assert "data 10 s old" in frame(fresh, age=2)[0]


def test_stale_threshold_follows_the_refresh_interval():
    b = board([{"key": "a", "stage": "tests"}], generated_at="2026-11-07T09:57:00Z")   # 180 s old
    def coloured(stale_after):
        return "\x1b[1;31mdata 180 s old" in frame(b, render.View(color=True, links=False, stale_after=stale_after))[0]

    assert coloured(90) and not coloured(600)


@pytest.mark.parametrize("generated_at", [None, "not a time", "2026-11-07T11:00:00Z", "9999-12-31T23:59:59-05:00"])
def test_a_board_without_a_usable_time_says_its_age_is_unknown(generated_at):
    extra = {} if generated_at is None else {"generated_at": generated_at}
    top = frame(board([{"key": "a", "stage": "tests"}], **extra), age=0)[0]
    assert "data age unknown" in top and "0 s old" not in top


def test_item_column_fits_the_longest_key_up_to_a_limit():
    b = board([{"key": "#2961 infra", "stage": "tests"}, {"key": "#2961 ci", "stage": "tests"},
               {"key": "#" + "9" * 40, "stage": "tests"}])
    lines = frame(b, width=120)
    assert any(x.lstrip("▶ ").startswith("#2961 infra ") for x in lines)
    assert not any("#" + "9" * 40 in x for x in lines)           # a runaway key is cut, not allowed to push the table out
    assert any("…" in x for x in lines)


# --- DX batch (v0.58.0) ------------------------------------------------------------------------------------

def test_pools_line_wraps_instead_of_being_cut():
    pools = [{"name": f"api-pool-{i}", "heavy_used": i, "heavy_limit": 6} for i in range(7)]
    for width in (60, 80, 120):
        lines = frame(board([], pools=pools), width=width, height=20)
        pool_lines = [x for x in lines if x.startswith(("POOLS", "       api"))]
        text = "\n".join(lines)
        assert "…" not in text.split("MAIN")[0]
        assert all(f"api-pool-{i} " in text for i in range(7))
        assert all(render.display_width(x) <= width for x in lines) and len(pool_lines) >= 2
        assert "RUNNERS" in text
    one = frame(board([], pools=pools[:1]), width=120)[1]
    assert one.startswith("POOLS  api-pool-0") and "RUNNERS" in one          # a short list stays on one line


def jobs_board(n=30, states=None):
    jobs = [{"name": f"job-{i:02d}", "group": "matrix", "state": (states or {}).get(i, "success"), "seconds": 60} for i in range(n)]
    return board([{"key": "PR #7", "stage": "tests", "jobs": jobs}])


def test_group_that_is_not_finished_says_what_it_is_doing():
    states = ["in_progress", "in_progress", "queued", "queued", "queued", "queued"]
    jobs = [{"name": f"j{i}", "group": "e2e", "state": s, "seconds": 0} for i, s in enumerate(states)]
    out = "\n".join(frame(board([{"key": "PR #7", "stage": "tests", "jobs": jobs}]), replace(PLAIN, detail_key="PR #7"), height=20))
    assert "0/6 ✓  2 … running  4 · queued" in out and "0 s" not in out
    queued = [{"name": "q", "group": "g", "state": "queued"}, {"name": "q2", "group": "g", "state": "queued"}]
    assert "0/2 ✓  2 · queued" in "\n".join(frame(board([{"key": "PR #7", "stage": "tests", "jobs": queued}]), replace(PLAIN, detail_key="PR #7")))
    done = "\n".join(frame(jobs_board(3), replace(PLAIN, detail_key="PR #7")))
    assert "3/3 ✓  3 m 00 s" in done


def test_detail_cursor_scrolls_and_stays_visible():
    b = jobs_board(30)
    view = replace(PLAIN, detail_key="PR #7", expanded=frozenset({"*"}))
    top = frame(b, view, height=14)
    assert any(x.startswith("▶ ▾ matrix") for x in top) and any(re.search(r"↓ \d+ more", x) for x in top) and not any(re.search(r"↑ \d+ more", x) for x in top)
    for cursor in (1, 15, 30):                       # entry 0 is the header, 1..30 are the jobs
        out = frame(b, replace(view, cursor=cursor), height=14)
        assert len(out) == 14
        marked = [x for x in out if x.startswith("▶ ")]
        assert len(marked) == 1 and (f"job-{cursor - 1:02d}" in marked[0])
        assert any(x.startswith("PR #7") for x in out) and all(render.display_width(x) <= 120 for x in out)    # the head stays pinned
    last = frame(b, replace(view, cursor=30), height=14)
    assert any(re.search(r"↑ \d+ more", x) for x in last) and not any(re.search(r"↓ \d+ more", x) for x in last)


def test_detail_cursor_is_clamped():
    out = frame(jobs_board(3), replace(PLAIN, detail_key="PR #7", expanded=frozenset({"*"}), cursor=99), height=14)
    assert any(x.startswith("▶ ") and "job-02" in x for x in out)


def test_detail_entries_follow_what_is_open():
    row = jobs_board(3).rows[0]
    closed = render.detail_entries(row, PLAIN)
    assert [e.header for e in closed] == [True] and closed[0].group == "matrix"
    opened = render.detail_entries(row, replace(PLAIN, expanded=frozenset({"matrix"})))
    assert [e.header for e in opened] == [True, False, False, False] and opened[1].group == "matrix"
    red = render.detail_entries(jobs_board(3, {1: "failure"}).rows[0], PLAIN)
    assert len(red) == 4                              # a red group is always open


def test_ghost_runs_are_left_off_the_list_and_out_of_the_alarms():
    b = board([{"key": "#1 schedule", "stage": "light", "run_id": 1, "waiting_since": "2026-10-07T09:00:00Z"},        # 746 h
               {"key": "#2 slow", "stage": "light", "run_id": 2, "waiting_since": "2026-11-06T11:00:00Z"},          # 23 h: still real
               {"key": "#3 red", "stage": "tests", "run_id": 3, "waiting_since": "2026-10-07T09:00:00Z", "red_jobs": ["x"]},   # red is never a ghost
               {"key": "#4 now", "stage": "tests", "run_id": 4}])
    out = "\n".join(frame(b, height=20))
    assert "#1 schedule" not in out and "g ghosts: 1 hidden" in out
    assert all(k in out for k in ("#2 slow", "#3 red", "#4 now"))
    shown = "\n".join(frame(b, replace(PLAIN, ghosts=True), height=20))
    assert "#1 schedule" in shown and "g ghosts: shown" in shown
    assert {r.key for r in render.visible_rows(b, PLAIN, NOW, TH)} == {"#2 slow", "#3 red", "#4 now"}
    assert alarms.is_ghost(b.rows[1], NOW, alarms.Thresholds(ghost_run_hours=22)) and not alarms.is_ghost(b.rows[1], NOW, TH)


def test_a_row_that_carries_an_alarm_is_never_a_ghost():
    """A heavy-slot wait, an orphaned pending status and the sha of a red main are what the alarms are for: they stay in the
    list and in ALARMS however long they have stood. So does a row with no GitHub run (the dispatcher's own)."""
    old = "2026-10-07T09:00:00Z"
    b = board([{"key": "#1 slot", "stage": "grant", "run_id": 1, "waiting_since": old},
               {"key": "#2 orphan", "stage": "light", "run_id": 2, "waiting_since": old,
                "stale_statuses": [{"context": "c", "state": "pending", "since": "2026-10-20T09:00:00Z"}]},
               {"key": "#3 main", "stage": "light", "run_id": 3, "sha": "abcdef0123", "waiting_since": old},
               {"key": "#4 dispatcher", "stage": "light", "waiting_since": old}],
              main={"sha": "abcdef0123", "verdict": "red"})
    assert not any(alarms.is_ghost(r, NOW, TH, b.main) for r in b.rows)
    out = "\n".join(frame(b, height=24))
    assert all(k in out for k in ("#1 slot", "#2 orphan", "#3 main", "#4 dispatcher")) and "ghosts" not in out
    assert "slot wait" in out and "stale status" in out and "main is red" in out


def test_the_ghost_age_is_exactly_the_configured_hours():
    def row(since):
        return board([{"key": "r", "stage": "light", "run_id": 1, "waiting_since": since}]).rows[0]
    assert not alarms.is_ghost(row("2026-11-06T10:01:00Z"), NOW, TH)       # 23 h 59 min
    assert alarms.is_ghost(row("2026-11-06T10:00:00Z"), NOW, TH)           # 24 h


def test_a_dead_dispatcher_does_not_age_its_rows_into_ghosts():
    """The wait is measured at the time the board was written: a board that stopped updating hides nothing new."""
    b = board([{"key": "#1 young", "stage": "light", "run_id": 1, "waiting_since": "2026-11-06T00:00:00Z"},      # 10 h old when written
               {"key": "#2 old", "stage": "light", "run_id": 2, "waiting_since": "2026-11-04T10:00:00Z"}],      # 48 h old when written
              generated_at="2026-11-06T10:00:00Z")
    assert {r.key for r in render.visible_rows(b, PLAIN, NOW, TH)} == {"#1 young"}
    assert "g ghosts: 1 hidden" in "\n".join(frame(b, height=20))


def test_no_ghost_note_when_there_are_none():
    assert "ghosts" not in "\n".join(frame(two_cases()))


def test_pool_screen_lists_the_holders():
    b = board([{"key": "#2939", "stage": "tests", "url": "https://example.test/p/2939"}],
              pools=[{"name": "heavy", "heavy_used": 7, "heavy_limit": 6, "holders": ["#2939", "#2942", "#2950"]},
                     {"name": "light", "heavy_used": 0, "heavy_limit": 4}, {"name": "x", "heavy_used": 1, "heavy_limit": 2}])
    out = "\n".join(frame(b, replace(PLAIN, pools=True), height=20))
    assert "heavy ▰▰▰▰▰▰ 7/6  over its limit" in out and "held by  #2939, #2942, #2950" in out
    assert "no slots in use" in out and "holders not reported" in out
    linked = "\n".join(frame(b, render.View(color=False, links=True, pools=True), height=20))
    assert "\033]8;;https://example.test/p/2939\033\\#2939\033]8;;\033\\" in linked


@pytest.mark.parametrize("width", [40, 60, 80, 100, 120])
def test_the_footer_always_ends_with_quit_and_is_never_cut(width):
    last = frame(two_cases(), width=width, height=16)[-1]
    assert last.rstrip().endswith("q quit") and "…" not in last
