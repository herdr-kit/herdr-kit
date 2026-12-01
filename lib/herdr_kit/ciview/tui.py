# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`hk ci view`: the terminal loop around the pure renderer.

One process in one pane. It reads the board every `refresh_seconds`, redraws only when the frame changed, and calls
GitHub for the detail view of a row without jobs (on the key press), for the verdict of main (at the start, every
`gh_main_refresh_seconds` and on `m`; in the terminal that call runs in a thread, so a slow GitHub never freezes the
screen) and never for `--once` or `--json`, through the shared cache.
"""

import dataclasses
import json
import os
import select
import shutil
import signal
import subprocess
import sys
import termios
import threading
import time
import tty
from collections import deque
from datetime import datetime, timezone
from pathlib import Path

from . import alarms, render
from .ghcache import CacheResult, GhCache
from .model import MainState, clean, to_dict
from .sources import BoardFeed

GH_CACHE = "~/.local/state/herdr-kit/ci-view/gh-cache.json"
TICK = 0.2
MAIN_RETRY = 60           # seconds before a failed check of main is asked again (the cache refuses sooner anyway)
OK = ("fresh", "revalidated", "fetched")
KEYS = {"\x1b[A": "up", "\x1b[B": "down", "\x1bOA": "up", "\x1bOB": "down", "\r": "enter", "\n": "enter", "\x1b": "esc",
        " ": "space", "\x03": "q", "\x1b[5~": "pgup", "\x1b[6~": "pgdn", "\x1b[H": "home", "\x1b[F": "end", "\x1b[1~": "home",
        "\x1b[4~": "end", "\x1bOH": "home", "\x1bOF": "end"}


def thresholds(ci):
    return alarms.Thresholds(ci["stale_status_minutes"], ci["slot_wait_alarm_minutes"], ci["ghost_run_hours"])


def open_url(url, popen=subprocess.Popen):
    """Opens an http(s) link with the system opener; anything else is ignored."""
    if not (url.startswith("https://") or url.startswith("http://")):
        return False
    popen(["open" if sys.platform == "darwin" else "xdg-open", url], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return True


class App:
    """The state of the view and what a key does; no terminal here, so tests drive it directly."""

    def __init__(self, ci, feed, cache, clock=time.time, opener=open_url, color=True, links=True, background=False):
        self.ci, self.feed, self.cache, self.clock, self.opener = ci, feed, cache, clock, opener
        self.th = thresholds(ci)
        self.view = render.View(color=color, links=links)
        self.last_poll = None
        self.main = None          # the verdict of main from GitHub, fetched at the start, every gh_main_refresh_seconds and on m
        self.last_main = None
        self.page = 10            # lines of a screen, for PgUp and PgDn (set by the last frame)
        self.jobs = {}            # (repo, run id) -> jobs fetched on demand
        self.gh_note = ""         # the last warning of a job fetch
        self.main_note = ""       # the last warning of the check of main; the next success clears it
        self.background = background
        self._thread = None
        self._replies = deque()   # (result, announce) from the threads, taken on the next tick

    def now(self):
        return datetime.fromtimestamp(self.clock(), tz=timezone.utc).astimezone()

    def board(self):
        b = self.feed.board
        if b is None:
            return None
        if self.main is not None and (b.main is None or b.main.verdict == "none"):
            b = dataclasses.replace(b, main=self.main)
        rows = [dataclasses.replace(r, jobs=self.jobs[r.repo, r.run_id]) if not r.jobs and (r.repo, r.run_id) in self.jobs else r for r in b.rows]
        return dataclasses.replace(b, rows=rows)

    def visible(self):
        return render.visible_rows(self.board(), self.view, self.now(), self.th)

    def tick(self, auto_main=True):
        self._take_main()
        if self.last_poll is None or self.clock() - self.last_poll >= self.ci["refresh_seconds"]:
            self._poll()
        every = self.ci["gh_main_refresh_seconds"]
        if auto_main and every and self.feed.board is not None and (self.last_main is None or self.clock() - self.last_main >= every):
            self._check_main()

    def _repo(self):
        b = self.feed.board
        return (b.repo or next((r.repo for r in b.rows if r.repo), "")) if b else ""

    def _check_main(self, announce=False):
        """Asks the cache for the verdict of main. A fresh answer costs no call; a stale one a conditional request (a 304 is free).
        In the terminal the cache is asked in a thread; the answer is taken on the next tick."""
        repo = self._repo()
        if not repo:
            self.main_note = "no repo in the board: cannot check main" if announce else self.main_note
            return
        if self._thread is not None and self._thread.is_alive():
            return
        self.last_main = self.clock()
        if self.background:
            self._thread = threading.Thread(target=self._ask_main, args=(repo, announce), daemon=True)
            self._thread.start()
        else:
            self._got_main(self.cache.get_main(repo))

    def _ask_main(self, repo, announce):
        try:
            result = self.cache.get_main(repo)
        except Exception as e:      # a thread that dies silently leaves the viewer with no verdict and no reason
            result = CacheResult(status="error", warning=f"the check of main failed: {clean(str(e))}")
        self._put_reply((result, announce))

    def _put_reply(self, reply):
        self._replies.append(reply)

    def _take_main(self):
        while self._replies:
            self._got_main(self._replies.popleft()[0])

    def _got_main(self, r):
        self.main_note = r.warning          # also a warning of a good answer (workflows left unchecked); a clean one clears it
        if r.status not in OK:
            every = self.ci["gh_main_refresh_seconds"]
            if every:                       # a failure is asked again soon, not after a whole interval of "? unknown"
                self.last_main = self.clock() - every + min(every, MAIN_RETRY)
        if r.main is not None and r.main.verdict != "none":
            self.main = MainState(r.main.sha, r.main.verdict, r.main.verdict_at, r.main.url)

    def _poll(self):
        """Reads the board again; the selection stays on the same row when the new order moved it."""
        row = None if self.view.detail_key else self._selected()
        self.feed.poll()
        self.last_poll = self.clock()
        if row is not None:
            keys = [r.key for r in self.visible()]
            if row.key in keys:
                self.view = dataclasses.replace(self.view, selected=keys.index(row.key))

    def frame(self, width, height):
        notice = self.gh_note or self.main_note or (f"source: {self.feed.error}" if self.feed.error else "")
        self.page = max(1, height - 9)
        view = dataclasses.replace(self.view, notice=clean(notice), stale_after=max(self.ci["data_stale_seconds"], 3 * self.ci["refresh_seconds"]))
        return render.render(self.board(), view, width, height, self.now(), self.th, self.feed.age_seconds())

    def _selected(self):
        rows = self.visible()
        if self.view.detail_key:
            return next((r for r in rows if r.key == self.view.detail_key), None)
        return rows[max(0, min(self.view.selected, len(rows) - 1))] if rows else None

    def _fetch_jobs(self, row, force=False):
        if (row.jobs and not force) or not (row.repo and row.run_id):
            return
        r = self.cache.get_jobs(row.repo, row.run_id)
        self.jobs[row.repo, row.run_id] = r.jobs
        self.gh_note = r.warning

    def _entries(self):
        row = self._selected() if self.view.detail_key else None
        return (row, render.detail_entries(row, self.view)) if row is not None else (None, [])

    def _move(self, k, count):
        """Moves the selection (or, in the detail view, the cursor) by a key: one line, a page, or to an end."""
        step = {"j": 1, "down": 1, "k": -1, "up": -1, "pgdn": self.page, "pgup": -self.page}.get(k)
        if self.view.detail_key:
            _, entries = self._entries()
            count = len(entries)
            at = self.view.cursor
            to = 0 if k == "home" else count - 1 if k == "end" else at + step
            self.view = dataclasses.replace(self.view, cursor=max(0, min(max(0, count - 1), to)))
        else:
            to = 0 if k == "home" else count - 1 if k == "end" else self.view.selected + step
            self.view = dataclasses.replace(self.view, selected=max(0, min(max(0, count - 1), to)))

    def _toggle_group(self):
        row, entries = self._entries()
        if not entries:
            return
        group = entries[max(0, min(self.view.cursor, len(entries) - 1))].group
        if not group:
            return
        every = {j.group for j in row.jobs if j.group}
        opened = every if "*" in self.view.expanded else set(self.view.expanded)
        opened = opened - {group} if group in opened else opened | {group}
        self.view = dataclasses.replace(self.view, expanded=frozenset(opened))

    def key(self, k):
        """Applies a key; returns "quit" to stop, otherwise None."""
        v = self.view
        rows = self.visible()
        if k in ("q",):
            return "quit"
        if k in ("j", "k", "up", "down", "pgup", "pgdn", "home", "end"):
            self._move(k, len(rows))
        elif k == "enter":
            if v.detail_key:
                self.view = dataclasses.replace(v, detail_key=None, cursor=0)
            elif v.pools:
                pass
            elif rows:
                row = rows[max(0, min(v.selected, len(rows) - 1))]
                self.view = dataclasses.replace(v, detail_key=row.key, cursor=0)
                self.gh_note = ""
                self._fetch_jobs(row)
        elif k == "esc" and (v.detail_key or v.pools):
            self.view = dataclasses.replace(v, detail_key=None, pools=False, cursor=0)
        elif k == "p" and not v.detail_key:
            self.view = dataclasses.replace(v, pools=not v.pools)
        elif k == "space" and v.detail_key:
            self._toggle_group()
        elif k == "a" and v.detail_key:
            self.view = dataclasses.replace(v, expanded=frozenset() if v.expanded else frozenset({"*"}))
        elif k == "f" and not v.detail_key:
            self.view = dataclasses.replace(v, filter=render.FILTERS[(render.FILTERS.index(v.filter) + 1) % len(render.FILTERS)], selected=0)
        elif k == "g" and not v.detail_key:
            self.view = dataclasses.replace(v, ghosts=not v.ghosts, selected=0)
        elif k == "o" and not v.pools:
            row, entries = self._entries()
            if row is not None:
                entry = entries[max(0, min(v.cursor, len(entries) - 1))] if entries else None
                self.opener((entry.url if entry and entry.url else None) or row.url)
            else:
                row = self._selected()
                if row is not None:
                    self.opener(row.url)
        elif k == "r":
            self._poll()
            row = self._selected() if v.detail_key else None
            if row is not None:
                self._fetch_jobs(row, force=(row.repo, row.run_id) in self.jobs)
        elif k == "m":
            self._check_main(announce=True)
        return None


class Terminal:
    """The alternate screen, cbreak keys and the size of the window; restored on exit, on an exception and on SIGTERM."""

    def __init__(self, inp=None, out=None):
        self.inp, self.out = inp or sys.stdin, out or sys.stdout
        self.saved = None
        self.resized = True

    def __enter__(self):
        fd = self.inp.fileno()
        self.saved = termios.tcgetattr(fd)
        self.old = {s: signal.signal(s, h) for s, h in ((signal.SIGWINCH, self._winch), (signal.SIGTERM, self._term))}
        tty.setcbreak(fd)
        self.out.write("\033[?1049h\033[?25l")
        self.out.flush()
        return self

    def __exit__(self, *exc):
        try:
            self.out.write("\033[0m\033[?25h\033[?1049l")
            self.out.flush()
        finally:
            if self.saved is not None:
                termios.tcsetattr(self.inp.fileno(), termios.TCSADRAIN, self.saved)
            for s, h in self.old.items():
                signal.signal(s, h)
        return False

    def _winch(self, *_):
        self.resized = True

    def _term(self, *_):
        raise SystemExit(143)

    def size(self):
        c, r = shutil.get_terminal_size((120, 40))
        return max(20, c), max(5, r)

    def read_key(self, timeout):
        fd = self.inp.fileno()
        if not select.select([fd], [], [], timeout)[0]:
            return None
        data = os.read(fd, 8).decode("utf-8", "replace")
        if data.startswith("\x1b") and len(data) > 1:
            return KEYS.get(data[:4]) or KEYS.get(data[:3]) or "esc"
        return KEYS.get(data[:1], data[:1])

    def write(self, text):
        self.out.write(text)
        self.out.flush()


def draw(io, lines, last, force):
    """Writes the frame when it differs from the previous one (or on `force`); returns the lines now on screen."""
    if lines == last and not force:
        return last
    io.write(("\033[2J" if force else "") + "\033[H" + "".join(line + "\033[K\r\n" for line in lines[:-1]) + lines[-1] + "\033[K")
    return lines


def loop(app, io, max_ticks=None):
    last, n = None, 0
    while max_ticks is None or n < max_ticks:
        n += 1
        app.tick()
        width, height = io.size()
        force = io.resized
        io.resized = False
        last = draw(io, app.frame(width, height), last, force)
        k = io.read_key(TICK)
        if k and app.key(k) == "quit":
            return 0
    return 0


def run(cfg, once=False, as_json=False, out=None, inp=None, clock=time.time, run_cmd=subprocess.run):
    out, inp = out or sys.stdout, inp or sys.stdin   # resolved per call: a default bound at import time misses a redirected stream
    ci = cfg.ci_view
    if not ci["enabled"]:
        print('hk ci view is off. Enable it in config.toml:\n\n[ci_view]\nenabled = true\ndispatcher_state = { path = "~/path/to/board.json" }\n'
              "\n(the file is the board JSON, schema 1: docs/examples/board-v1.json, docs/reference/ci-and-usage.md \"CI at a glance\")", file=out)
        return 0
    feed = BoardFeed(ci["dispatcher_state"], run=run_cmd, clock=clock)
    cache = GhCache(Path(GH_CACHE).expanduser(), clock=clock, ttl=ci["gh_detail_ttl_seconds"], min_remaining=ci["gh_min_remaining"],
                    max_per_hour=ci["gh_max_calls_per_hour"])
    tty_out = out.isatty() and inp.isatty()
    app = App(ci, feed, cache, clock=clock, color=bool(tty_out), links=bool(tty_out), background=bool(tty_out) and not (once or as_json))
    app.tick(auto_main=bool(tty_out) and not (once or as_json))      # a pipe prints one frame, like --once: no GitHub
    if as_json:
        age = render.data_age(feed.board, app.now(), feed.age_seconds())
        print(json.dumps({"error": feed.error, "age_seconds": age, "board": to_dict(feed.board) if feed.board else None}, indent=2), file=out)
        return 0 if feed.board else 1
    if once or not tty_out:
        width, height = shutil.get_terminal_size((120, 40))
        print("\n".join(app.frame(width, height)), file=out)
        return 0 if feed.board else 1
    with Terminal(inp, out) as term:
        return loop(app, term)
