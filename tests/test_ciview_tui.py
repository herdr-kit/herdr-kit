# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

import dataclasses
import io
import json
import subprocess
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from herdr_kit import config
from herdr_kit.ciview import ghcache, model, sources, tui

FIX = Path(__file__).parent / "fixtures" / "ciview"
CI = {**config.CI_VIEW_DEFAULTS, "enabled": True, "gh_main_refresh_seconds": 0}      # the automatic check of main has its own tests
NOW = 1_794_045_600.0      # 2026-11-07 10:00:00 UTC


def board_data():
    d = json.loads((FIX / "board-two-cases.json").read_text())
    d["rows"][4].update(repo="o/r", run_id=42)          # PR #204: no jobs from the dispatcher, a run to ask GitHub about
    return d


class FakeFeed:
    def __init__(self, data, error=""):
        self.board, self.error, self.polls = model.load_board(data), error, 0

    def poll(self):
        self.polls += 1

    def age_seconds(self):
        return 0


class FakeCache:
    def __init__(self):
        self.job_calls, self.main_calls = [], []
        self.warning = ""

    def get_jobs(self, repo, run_id):
        self.job_calls.append((repo, run_id))
        return ghcache.CacheResult(jobs=[model.Job("fetched-job", "", "success", 3, "")], status="fetched", warning=self.warning)

    def get_main(self, repo):
        self.main_calls.append(repo)
        return ghcache.CacheResult(main=model.MainState("fff0000", "red", None, "https://example.test/r"), status="fetched")


class Clock:
    def __init__(self, t=NOW):
        self.t = t

    def __call__(self):
        return self.t


def make(data=None, **kw):
    clock = Clock()
    opened = []
    app = tui.App(CI, FakeFeed(data or board_data()), FakeCache(), clock=clock, opener=opened.append, color=False, links=False, **kw)
    return app, opened, clock


def text(app, width=120, height=24):
    return "\n".join(app.frame(width, height))


def test_keys_move_selection_and_clamp():
    app, _, _ = make()
    n = len(app.visible())
    app.key("up")
    assert app.view.selected == 0
    for _ in range(n + 3):
        app.key("down")
    assert app.view.selected == n - 1
    app.key("k")
    assert app.view.selected == n - 2


def test_o_opens_a_run_url_with_a_query_whole():
    url = "https://github.com/o/r/actions/runs/4101?pr=101"
    d = {"version": 1, "rows": [{"key": "#101 ci", "stage": "tests", "url": url}]}
    app, opened, _ = make(d)
    app.key("o")
    assert opened == [url]
    linked = tui.App(CI, FakeFeed(d), FakeCache(), color=False, links=True)
    assert f"\x1b]8;;{url}\x1b\\" in text(linked)


def test_enter_opens_detail_and_back():
    app, _, _ = make()
    app.key("enter")
    assert app.view.detail_key == app.visible()[0].key
    app.key("down")                                      # the table keys do nothing inside a detail
    assert app.view.selected == 0
    app.key("enter")
    assert app.view.detail_key is None
    app.key("enter")
    app.key("esc")
    assert app.view.detail_key is None


def test_o_opens_the_selected_rows_url():
    app, opened, _ = make()
    app.key("o")
    assert opened == [app.visible()[0].url]


def test_f_cycles_the_filter_and_space_expands_groups():
    app, _, _ = make()
    app.key("f")
    assert app.view.filter == "red"
    app.key("f")
    assert app.view.filter == "problems"
    app.key("f")
    assert app.view.filter == "waiting"
    app.key("f")
    assert app.view.filter == "all"
    app.key("enter")
    app.key("a")
    assert app.view.expanded == frozenset({"*"})
    app.key("a")
    assert app.view.expanded == frozenset()


def test_q_quits():
    assert make()[0].key("q") == "quit"


def test_detail_uses_dispatcher_jobs_without_gh():
    app, _, _ = make()
    app.view = app.view.__class__(selected=0, detail_key="PR #203", color=False, links=False)
    app.key("r")
    assert app.cache.job_calls == [] and "unit" in text(app)


def test_detail_fetches_via_cache_when_jobs_are_missing():
    app, _, _ = make()
    keys = [r.key for r in app.visible()]
    app.view = app.view.__class__(selected=keys.index("PR #204"), color=False, links=False)
    app.key("enter")                                     # detail opens: one call
    assert app.cache.job_calls == [("o/r", 42)] and "fetched-job" in text(app)
    app.key("enter")                                     # back to the table
    app.key("enter")                                     # open again: the list fetched on demand is kept
    assert len(app.cache.job_calls) == 1
    app.key("r")                                         # r inside the detail asks the cache again (it decides about freshness)
    assert len(app.cache.job_calls) == 2


def test_detail_cache_warning_is_shown():
    app, _, _ = make()
    app.cache.warning = "GitHub budget used (120 calls in the last hour)"
    keys = [r.key for r in app.visible()]
    app.view = app.view.__class__(selected=keys.index("PR #204"), color=False, links=False)
    app.key("enter")
    assert "GitHub budget used" in text(app)


def test_m_fetches_main_once_and_marks_red_main():
    data = board_data()
    data.pop("main")
    app, _, _ = make(data)
    assert "unknown" in text(app) and "m asks GitHub" in text(app)
    app.key("m")
    out = text(app)
    assert app.cache.main_calls == ["o/r"] and "RED" in out and "main is red" in out


def test_m_without_repo_says_so():
    app, _, _ = make(json.loads((FIX / "board-two-cases.json").read_text()))
    app.key("m")
    assert "no repo" in text(app)


def test_refresh_interval_and_board_never_calls_gh():
    app, _, clock = make()
    app.tick()
    app.tick()
    assert app.feed.polls == 1
    clock.t += 31
    app.tick()
    assert app.feed.polls == 2 and app.cache.job_calls == [] and app.cache.main_calls == []


def test_source_error_is_shown_in_the_header():
    app, _, _ = make()
    app.feed.error = "converter timed out after 15 s"
    assert "source: converter timed out" in app.frame(120, 24)[0]


class FakeIO:
    def __init__(self, keys):
        self.keys, self.out, self.resized = list(keys), [], True

    def size(self):
        return 100, 20

    def read_key(self, timeout):
        return self.keys.pop(0) if self.keys else "q"

    def write(self, s):
        self.out.append(s)


def test_redraw_only_when_frame_changed():
    app, _, _ = make()
    fio = FakeIO([None, None, "down", None])
    assert tui.loop(app, fio) == 0
    full = [s for s in fio.out if s.startswith("\033[2J")]
    assert len(fio.out) == 2 and len(full) == 1          # the first frame, then only the one the `down` key changed


def test_resize_forces_a_full_redraw():
    app, _, _ = make()
    fio = FakeIO([None, None])
    tui.loop(app, fio, max_ticks=1)
    fio.resized = True
    tui.loop(app, fio, max_ticks=1)
    assert sum(1 for s in fio.out if s.startswith("\033[2J")) == 2


def test_once_without_tty_has_no_escape_sequences(tmp_path):
    p = tmp_path / "board.json"
    p.write_text((FIX / "board-two-cases.json").read_text())
    out = io.StringIO()
    cfg = config.Config.__new__(config.Config)
    cfg.ci_view = {**CI, "dispatcher_state": {"path": str(p)}}
    assert tui.run(cfg, once=True, out=out, inp=io.StringIO(), clock=Clock()) == 0
    assert "\033" not in out.getvalue() and "PR #201" in out.getvalue()


def test_once_json_prints_the_board(tmp_path):
    p = tmp_path / "board.json"
    p.write_text((FIX / "board-two-cases.json").read_text())
    out = io.StringIO()
    cfg = config.Config.__new__(config.Config)
    cfg.ci_view = {**CI, "dispatcher_state": {"path": str(p)}}
    assert tui.run(cfg, as_json=True, out=out, inp=io.StringIO()) == 0
    got = json.loads(out.getvalue())
    assert got["error"] == "" and got["board"]["version"] == 1 and got["board"]["rows"][1]["key"] == "PR #201"


def test_a_missing_source_exits_1_with_a_reason(tmp_path):
    out = io.StringIO()
    cfg = config.Config.__new__(config.Config)
    cfg.ci_view = {**CI, "dispatcher_state": {"path": str(tmp_path / "nope.json")}}
    assert tui.run(cfg, once=True, out=out, inp=io.StringIO()) == 1
    assert "source: cannot read" in out.getvalue()


def test_disabled_prints_enable_hint():
    out = io.StringIO()
    cfg = config.Config.__new__(config.Config)
    cfg.ci_view = dict(config.CI_VIEW_DEFAULTS)
    assert tui.run(cfg, out=out) == 0 and "[ci_view]" in out.getvalue() and "enabled = true" in out.getvalue()


def test_open_url_only_for_http(monkeypatch):
    calls = []
    assert tui.open_url("https://example.test/x", popen=lambda argv, **kw: calls.append(argv)) is True
    assert tui.open_url("file:///etc/passwd", popen=lambda argv, **kw: calls.append(argv)) is False
    assert tui.open_url("", popen=lambda argv, **kw: calls.append(argv)) is False
    assert len(calls) == 1 and calls[0][1] == "https://example.test/x"


def test_terminal_restored_on_exception(monkeypatch):
    log = []
    monkeypatch.setattr(tui.termios, "tcgetattr", lambda fd: log.append("get") or ["saved"])
    monkeypatch.setattr(tui.termios, "tcsetattr", lambda fd, when, attrs: log.append(("set", attrs)))
    monkeypatch.setattr(tui.tty, "setcbreak", lambda fd: log.append("cbreak"))
    inp = type("I", (), {"fileno": lambda self: 0})()
    out = io.StringIO()
    with pytest.raises(RuntimeError):
        with tui.Terminal(inp, out):
            raise RuntimeError("boom")
    assert log == ["get", "cbreak", ("set", ["saved"])]
    assert out.getvalue().startswith("\033[?1049h") and out.getvalue().endswith("\033[0m\033[?25h\033[?1049l")


def test_sigterm_raises_systemexit_so_the_terminal_is_restored():
    with pytest.raises(SystemExit):
        tui.Terminal()._term()


def test_board_feed_is_the_real_one_in_run(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(sources, "read_board", lambda spec, run, timeout: seen.append(spec) or model.load_board({"version": 1, "rows": []}))
    cfg = config.Config.__new__(config.Config)
    cfg.ci_view = {**CI, "dispatcher_state": {"command": ["conv"]}}
    assert tui.run(cfg, once=True, out=io.StringIO(), inp=io.StringIO(), run_cmd=subprocess.run) == 0
    assert seen == [{"command": ["conv"]}]


# --- review of #244 -----------------------------------------------------------------------------------

def test_jobs_fetched_on_demand_are_kept_per_run_not_per_row_key():
    """Two rows with the same key but different runs must not share a job list."""
    d = board_data()
    a = {"key": "dup", "stage": "tests", "repo": "o/r", "run_id": 1}
    b = {"key": "dup", "stage": "tests", "repo": "o/r", "run_id": 2}
    d["rows"] = [a, b]
    app, _, _ = make(d)
    app.jobs["o/r", 1] = [model.Job("only-in-run-1", "", "success", 1, "")]
    jobs = {r.run_id: [j.name for j in r.jobs] for r in app.board().rows}
    assert jobs == {1: ["only-in-run-1"], 2: []}
    app.view = app.view.__class__(selected=1, color=False, links=False)
    app.key("enter")                                     # opens the second row: it asks about run 2 only
    assert app.cache.job_calls == [("o/r", 2)]
    assert {r.run_id: [j.name for j in r.jobs] for r in app.board().rows} == {1: ["only-in-run-1"], 2: ["fetched-job"]}


@pytest.mark.parametrize("refresh,data_stale,stale_after", [(30, 300, 300), (120, 300, 360), (30, 60, 90), (10, 60, 60)])
def test_frame_colours_the_age_from_the_data_stale_threshold(refresh, data_stale, stale_after):
    ci = {**CI, "refresh_seconds": refresh, "data_stale_seconds": data_stale}
    for age in (stale_after, stale_after + 1):
        d = board_data()
        d["generated_at"] = (datetime(2026, 11, 7, 10, 0, tzinfo=timezone.utc) - timedelta(seconds=age)).strftime("%Y-%m-%dT%H:%M:%SZ")
        app = tui.App(ci, FakeFeed(d), FakeCache(), clock=Clock(), color=True, links=False)
        top = app.frame(120, 24)[0]
        assert (f"\x1b[1;31mdata {age} s old" in top) is (age > stale_after)


def test_frame_cleans_the_notice():
    app, _, _ = make()
    app.gh_note = "limit\x1b]52;c;QQ==\x07 low\x9b"
    assert "\x1b" not in text(app) and "\x07" not in text(app) and "\x9b" not in text(app)


def test_json_reports_the_age_of_the_data():
    d = board_data()
    d["generated_at"] = "2026-11-07T09:50:00Z"
    out = io.StringIO()
    feed_cfg = {**CI, "dispatcher_state": {"command": ["x"]}}
    cfg = type("C", (), {"ci_view": feed_cfg})()
    run = lambda *a, **k: subprocess.CompletedProcess([], 0, json.dumps(d), "")      # noqa: E731
    tui.run(cfg, as_json=True, out=out, inp=io.StringIO(), clock=Clock(), run_cmd=run)
    assert json.loads(out.getvalue())["age_seconds"] == 600


def test_selection_follows_the_row_when_a_poll_reorders_the_table():
    app, _, clock = make()
    app.tick()
    app.view = app.view.__class__(selected=3, color=False, links=False)
    key = app.visible()[3].key
    new = board_data()
    new["rows"].append({"key": "PR #999", "stage": "tests", "red_jobs": ["boom"], "waiting_since": "2026-11-07T08:00:00Z"})

    def poll():
        app.feed.board = model.load_board(new)
    app.feed.poll = poll
    clock.t += CI["refresh_seconds"] + 1
    app.tick()
    assert app.visible()[app.view.selected].key == key


def test_detail_and_o_use_the_row_that_was_chosen_when_keys_repeat():
    d = {"version": 1, "rows": [{"key": "#1 ci", "stage": "tests", "url": "https://a.test/1"},
                                {"key": "#1 ci", "stage": "tests", "url": "https://a.test/2"}]}
    app, opened, _ = make(d)
    app.key("down")
    app.key("enter")
    app.key("o")
    assert opened == [app.visible()[1].url]


def test_json_age_is_null_when_the_board_cannot_tell_its_age():
    d = board_data()
    del d["generated_at"]
    out = io.StringIO()
    cfg = type("C", (), {"ci_view": {**CI, "dispatcher_state": {"command": ["x"]}}})()
    run = lambda *a, **k: subprocess.CompletedProcess([], 0, json.dumps(d), "")      # noqa: E731
    tui.run(cfg, as_json=True, out=out, inp=io.StringIO(), clock=Clock(), run_cmd=run)
    assert json.loads(out.getvalue())["age_seconds"] is None


# --- DX batch (v0.58.0) ------------------------------------------------------------------------------------

def jobs_data(n=30, group="matrix", url=True):
    data = board_data()
    data["rows"][1]["jobs"] = [{"name": f"job-{i:02d}", "group": group, "state": "success", "seconds": 5,
                                "url": f"https://example.test/job/{i}" if url else ""} for i in range(n)]
    return data


def open_detail(app, key="PR #201"):
    app.view = dataclasses.replace(app.view, selected=[r.key for r in app.visible()].index(key))
    app.key("enter")
    assert app.view.detail_key == key


def test_detail_cursor_moves_by_line_page_and_end_and_space_opens_the_group_under_it():
    app, _, _ = make(jobs_data())
    open_detail(app)
    assert app.view.cursor == 0
    app.key("space")                                           # the cursor is on the group header: it opens
    assert app.view.expanded == frozenset({"matrix"})
    app.key("j")
    app.key("down")
    assert app.view.cursor == 2
    app.key("k")
    assert app.view.cursor == 1
    app.frame(100, 20)
    page = app.page
    app.key("pgdn")
    assert app.view.cursor == 1 + page
    app.key("pgup")
    app.key("pgup")
    assert app.view.cursor == 0                                # clamped at the top
    app.key("end")
    assert app.view.cursor == 30                               # 1 header + 30 jobs, the last entry
    app.key("down")
    assert app.view.cursor == 30                               # clamped at the bottom
    app.key("home")
    assert app.view.cursor == 0
    app.key("space")
    assert app.view.expanded == frozenset()                    # space on the header closes it again


def test_detail_o_opens_the_job_under_the_cursor_else_the_row():
    app, opened, _ = make(jobs_data(2, group=""))
    open_detail(app)
    app.key("j")
    app.key("o")
    assert opened == ["https://example.test/job/1"]
    app.key("esc")
    app.key("o")                                               # back on the list: the row's own link
    assert opened[-1].startswith("https://example.test/pull/")


def test_cursor_line_is_in_the_frame_after_scrolling():
    app, _, _ = make(jobs_data(40, group=""))
    open_detail(app)
    for _ in range(35):
        app.key("down")
    marked = [x for x in app.frame(100, 16) if x.startswith("▶ ")]
    assert len(marked) == 1 and "job-35" in marked[0]


def test_space_after_expand_all_closes_only_the_group_under_the_cursor():
    data = board_data()
    data["rows"][1]["jobs"] = [{"name": "a1", "group": "A", "state": "success"}, {"name": "b1", "group": "B", "state": "success"}]
    app, _, _ = make(data)
    open_detail(app)
    app.key("a")
    app.key("space")
    assert app.view.expanded == frozenset({"B"})


def test_p_shows_the_pool_screen_and_esc_leaves_it():
    app, _, _ = make()
    app.key("p")
    assert app.view.pools and "p/esc back" in text(app)
    app.key("esc")
    assert not app.view.pools and "p/esc back" not in text(app)


def test_g_shows_ghost_runs():
    data = board_data()
    data["rows"].append({"key": "#9 schedule", "stage": "light", "run_id": 9, "waiting_since": "2026-10-07T09:00:00Z", "url": "https://example.test/pull/9"})
    app, _, _ = make(data)
    assert "#9 schedule" not in text(app) and "g ghosts: " in text(app) and "hidden" in text(app)
    app.key("g")
    assert "#9 schedule" in text(app) and "g ghosts: shown" in text(app)


def test_auto_main_checks_at_start_then_every_interval_and_shows_the_verdict():
    data = board_data()
    data.pop("main")
    app, _, clock = make(data)
    app.ci = {**CI, "gh_main_refresh_seconds": 300}
    app.tick()
    assert app.cache.main_calls == ["o/r"] and "main is red" in text(app)
    app.tick()
    clock.t += 299
    app.tick()
    assert app.cache.main_calls == ["o/r"]                      # the interval has not passed
    clock.t += 2
    app.tick()
    assert app.cache.main_calls == ["o/r", "o/r"] and app.cache.job_calls == []


def test_auto_main_is_off_at_zero_and_needs_a_repo_and_a_board():
    data = board_data()
    data.pop("main")
    app, _, _ = make(data)
    app.tick()
    assert app.cache.main_calls == []                           # 0 = only on m
    app.ci = {**CI, "gh_main_refresh_seconds": 300}
    app.feed.board = None
    app.tick()
    assert app.cache.main_calls == []
    no_repo = make(json.loads((FIX / "board-two-cases.json").read_text()))[0]
    no_repo.ci = {**CI, "gh_main_refresh_seconds": 300}
    no_repo.tick()
    assert no_repo.cache.main_calls == []


def test_a_board_level_repo_is_enough_for_main_when_no_row_has_one():
    data = json.loads((FIX / "board-two-cases.json").read_text())
    data["repo"] = "o/r2"
    app, _, _ = make(data)
    app.ci = {**CI, "gh_main_refresh_seconds": 300}
    app.tick()
    assert app.cache.main_calls == ["o/r2"]


class ScriptedCache(FakeCache):
    """get_main answers from a script of CacheResults; the last one repeats."""

    def __init__(self, *replies):
        super().__init__()
        self.replies = list(replies)

    def get_main(self, repo):
        self.main_calls.append(repo)
        return self.replies.pop(0) if len(self.replies) > 1 else self.replies[0]


BUSY = ghcache.CacheResult(status="error", warning="the GitHub cache is busy (another viewer is fetching): try again")
RED_MAIN = ghcache.CacheResult(main=model.MainState("fff0000", "red", None, "https://example.test/r"), status="fetched")


def no_main_app(*replies, **kw):
    data = board_data()
    data.pop("main")
    app, _, clock = make(data, **kw)
    app.cache = ScriptedCache(*replies)
    app.ci = {**CI, "gh_main_refresh_seconds": 300}
    return app, clock


def test_a_failed_main_check_is_retried_in_a_minute_and_its_note_is_cleared_by_the_success():
    app, clock = no_main_app(BUSY, RED_MAIN)
    app.tick()
    assert "GitHub cache is busy" in text(app) and len(app.cache.main_calls) == 1
    clock.t += 59
    app.tick()
    assert len(app.cache.main_calls) == 1                       # not before a minute
    clock.t += 2
    app.tick()
    assert len(app.cache.main_calls) == 2 and "main is red" in text(app) and "GitHub cache is busy" not in text(app)
    clock.t += 299
    app.tick()
    assert len(app.cache.main_calls) == 2                       # after a success the full interval applies


def test_the_main_note_does_not_hide_or_erase_the_note_of_a_job_fetch():
    app, clock = no_main_app(BUSY)
    app.tick()
    app.gh_note = "GitHub limit low (10 left, floor 1000): no calls"
    assert "GitHub limit low" in text(app)
    app.gh_note = ""
    assert "GitHub cache is busy" in text(app)


class SlowCache(FakeCache):
    def __init__(self):
        super().__init__()
        self.started, self.release = threading.Event(), threading.Event()

    def get_main(self, repo):
        self.main_calls.append(repo)
        self.started.set()
        assert self.release.wait(5)
        return RED_MAIN


def test_the_automatic_main_check_does_not_hold_the_screen():
    data = board_data()
    data.pop("main")
    app, _, clock = make(data, background=True)
    app.cache = SlowCache()
    app.ci = {**CI, "gh_main_refresh_seconds": 300}
    app.tick()                                                  # returns while GitHub is still being asked
    assert app.cache.started.wait(5) and "main is red" not in text(app)
    app.tick()
    assert app.cache.main_calls == ["o/r"]                      # one call in flight, not one per tick
    app.cache.release.set()
    app._thread.join(5)
    app.tick()
    assert "main is red" in text(app)


@pytest.mark.parametrize("flag", ["once", "as_json"])
def test_once_and_json_never_call_github(tmp_path, monkeypatch, flag):
    class Boom:
        def __init__(self, *a, **kw):
            pass

        def get_main(self, repo):
            raise AssertionError("GitHub was called")
    monkeypatch.setattr(tui, "GhCache", Boom)
    data = board_data()
    data.pop("main")
    data["repo"] = "o/r"
    p = tmp_path / "board.json"
    p.write_text(json.dumps(data))
    cfg = config.Config.__new__(config.Config)
    cfg.ci_view = {**CI, "gh_main_refresh_seconds": 300, "dispatcher_state": {"path": str(p)}}
    assert tui.run(cfg, out=io.StringIO(), inp=io.StringIO(), clock=Clock(), **{flag: True}) == 0


def test_terminal_reads_page_keys_and_ends(monkeypatch):
    import os
    term = tui.Terminal.__new__(tui.Terminal)
    term.inp = type("I", (), {"fileno": lambda self: 0})()
    monkeypatch.setattr(tui.select, "select", lambda *a: ([0], [], []))
    for raw, want in ((b"\x1b[5~", "pgup"), (b"\x1b[6~", "pgdn"), (b"\x1b[H", "home"), (b"\x1b[F", "end"), (b"\x1b[A", "up"), (b"\x1b", "esc")):
        monkeypatch.setattr(os, "read", lambda fd, n, raw=raw: raw)
        assert term.read_key(0) == want, raw


def test_o_on_the_pool_screen_opens_nothing_because_no_row_is_in_view():
    app, opened, _ = make()
    app.key("p")
    app.key("o")
    assert opened == []
    app.key("esc")
    app.key("o")
    assert len(opened) == 1


# --- LOW findings of the review of #247 -------------------------------------------------------------------

def test_the_pool_screen_does_not_promise_a_key_that_does_nothing_there():
    app, _, _ = make()
    app.key("p")
    footer = text(app).splitlines()[-1]
    assert "o open" not in footer and "esc back" in footer and footer.rstrip().endswith("q quit")


def test_a_main_check_that_raises_in_the_thread_is_a_note_not_a_lost_thread():
    class Raises(FakeCache):
        def get_main(self, repo):
            raise RuntimeError("boom")
    data = board_data()
    data.pop("main")
    app, _, clock = make(data, background=True)
    app.cache = Raises()
    app.ci = {**CI, "gh_main_refresh_seconds": 300}
    app.tick()
    first = app._thread
    first.join(5)
    app.tick()
    assert "boom" in text(app)
    clock.t += 61
    app.tick()                                                  # asked again: the viewer is not stuck on a dead thread
    assert app._thread is not first


def test_replies_that_pile_up_are_all_taken_in_order_none_is_lost():
    app, _, _ = make()
    seen = []
    app._got_main = lambda r: seen.append(r.warning)
    for w in ("first", "second"):
        app._put_reply((ghcache.CacheResult(status="error", warning=w), False))
    app._take_main()
    assert seen == ["first", "second"]
    app._take_main()
    assert seen == ["first", "second"]


def test_a_pipe_without_once_never_calls_github(tmp_path, monkeypatch):
    class Boom:
        def __init__(self, *a, **kw):
            pass

        def get_main(self, repo):
            raise AssertionError("GitHub was called")
    monkeypatch.setattr(tui, "GhCache", Boom)
    data = board_data()
    data.pop("main")
    data["repo"] = "o/r"
    p = tmp_path / "board.json"
    p.write_text(json.dumps(data))
    cfg = config.Config.__new__(config.Config)
    cfg.ci_view = {**CI, "gh_main_refresh_seconds": 300, "dispatcher_state": {"path": str(p)}}
    assert tui.run(cfg, out=io.StringIO(), inp=io.StringIO(), clock=Clock()) == 0


def test_a_warning_of_a_good_main_check_reaches_the_screen_and_a_clean_one_clears_it():
    app, _, _ = make()
    app._got_main(ghcache.CacheResult(status="fetched", warning="more than 20 workflows are missing from the newest runs: the rest are not checked"))
    assert "more than 20 workflows" in text(app)
    app._got_main(ghcache.CacheResult(status="fetched"))
    assert "more than 20 workflows" not in text(app)
