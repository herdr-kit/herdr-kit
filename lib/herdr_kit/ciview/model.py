# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The neutral board of `hk ci view` (schema version 1): what the view draws, whatever CI produced it.

A project's own dispatcher format is converted to this JSON outside the repo (a station script). Unknown stage,
state and verdict values are kept as strings: the renderer shows them as `?` instead of refusing the board.
"""

import re
import unicodedata
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone

VERSION = 1
STAGES = ("light", "grant", "tests", "verdict", "deploy")


class BoardError(Exception):
    pass


# Text that reaches the screen comes from a board a converter wrote and, for job lists, from GitHub, where a PR author
# chooses job names. A terminal obeys the control characters in it (ESC sequences redraw the screen, set the clipboard
# or answer back as key presses), so every external string passes through `clean` and every link through `safe_url`.
_BIDI = frozenset("\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\u200e\u200f\u061c")
_URL = re.compile(r"https?://[^\s\x00-\x1f\x7f-\x9f]+\Z")
_INVISIBLE = ("Cc", "Cs", "Cf", "Co")      # control, lone surrogate, format (zero width, joiners), private use


def clean(s):
    """`s` without control and format characters (C0, DEL, C1, zero width, bidirectional overrides), lone surrogates and
    private use; line breaks and tabs become spaces."""
    return "".join(" " if c in "\t\n\r\u2028\u2029" else "" if unicodedata.category(c) in _INVISIBLE or c in _BIDI else c for c in s)


def safe_url(s):
    """`s` when it is an http(s) URL with no whitespace or control characters, otherwise an empty string."""
    ok = isinstance(s, str) and len(s) <= 2048 and _URL.match(s) and not any(unicodedata.category(c) in _INVISIBLE for c in s)
    return s if ok and not _BIDI.intersection(s) else ""


@dataclass
class Pool:
    name: str
    heavy_used: int = 0
    heavy_limit: int = 0
    holders: list = field(default_factory=list)    # who holds the slots (row keys), for the pool detail


@dataclass
class Runner:
    name: str
    pool: str = ""
    state: str = ""


@dataclass
class MainState:
    sha: str = ""
    verdict: str = "none"
    verdict_at: datetime | None = None
    url: str = ""


@dataclass
class Stale:
    context: str
    state: str = ""
    since: datetime | None = None


@dataclass
class Job:
    name: str
    group: str = ""
    state: str = ""
    seconds: int = 0
    url: str = ""


@dataclass
class Row:
    key: str
    stage: str = ""
    sha: str = ""
    url: str = ""
    title: str = ""
    klass: str = ""          # the dispatcher's class, shown verbatim
    workflow: str = ""       # the workflow of the run (ci, infra, codeql…); the key carries it, so two workflows of one PR differ
    repo: str = ""           # owner/name and the run, for the on-demand job list of the detail view
    run_id: int | None = None
    queue_pos: int | None = None
    waiting_since: datetime | None = None
    waiting_on: str = ""
    runner: str | None = None
    red_jobs: list = field(default_factory=list)
    stale_statuses: list = field(default_factory=list)
    jobs: list = field(default_factory=list)


@dataclass
class Board:
    generated_at: datetime | None = None
    repo: str = ""          # owner/name, for the check of main when no row carries one
    pools: list = field(default_factory=list)
    runners: list = field(default_factory=list)
    main: MainState | None = None
    rows: list = field(default_factory=list)


def parse_ts(s):
    """UTC-aware datetime from an ISO string (`Z` or an offset), None for a missing or unreadable value."""
    if not isinstance(s, str):
        return None
    try:
        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
    except ValueError:
        return None
    try:
        return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)
    except OverflowError:
        return None


def _int(v, default=0):
    return v if isinstance(v, int) and not isinstance(v, bool) else default


def _str(v, default=""):
    return clean(v) if isinstance(v, str) else default


def _url(v):
    return safe_url(v) if isinstance(v, str) else ""


def _list(v):
    return v if isinstance(v, list) else []


def _dicts(v):
    return [x for x in _list(v) if isinstance(x, dict)]


def _job(d):
    return Job(_str(d.get("name")), _str(d.get("group")), _str(d.get("state")), _int(d.get("seconds")), _url(d.get("url")))


def _row(d):
    runner = d.get("runner")
    key, workflow = _str(d.get("key")), _str(d.get("workflow"))
    if workflow and not re.search(r"(?<![0-9a-z])" + re.escape(workflow.lower()) + r"(?![0-9a-z])", key.lower()):      # a word, not "ci" in "specific"
        key = f"{key} {workflow}"
    return Row(
        key=key, workflow=workflow, stage=_str(d.get("stage")), sha=_str(d.get("sha")), url=_url(d.get("url")),
        title=_str(d.get("title")), klass=_str(d.get("class")),
        repo=_str(d.get("repo")), run_id=d["run_id"] if isinstance(d.get("run_id"), int) and not isinstance(d.get("run_id"), bool) else None,
        queue_pos=d["queue_pos"] if isinstance(d.get("queue_pos"), int) and not isinstance(d.get("queue_pos"), bool) else None,
        waiting_since=parse_ts(d.get("waiting_since")), waiting_on=_str(d.get("waiting_on")),
        runner=clean(runner) or None if isinstance(runner, str) else None,
        red_jobs=[clean(x) for x in _list(d.get("red_jobs")) if isinstance(x, str)],
        stale_statuses=[Stale(_str(s.get("context")), _str(s.get("state")), parse_ts(s.get("since")))
                        for s in _dicts(d.get("stale_statuses"))],
        jobs=[_job(j) for j in _dicts(d.get("jobs"))])


def _unique_keys(rows):
    """Two rows with one key would make the detail view and the selection ambiguous: the later ones are told apart by
    their run id (`#2953 ·37655`), or by a number (" (2)") when they have none."""
    seen, used = {}, {r.key for r in rows}
    for r in rows:
        n = seen[r.key] = seen.get(r.key, 0) + 1
        if n > 1:
            by_run = f"{r.key} ·{r.run_id}" if r.run_id is not None else ""
            if by_run and by_run not in used:
                new = by_run
            else:
                while f"{r.key} ({n})" in used:
                    n += 1
                new = f"{r.key} ({n})"
            seen[r.key] = n
            r.key = new
            used.add(new)
    return rows


def load_board(data):
    """Board from the decoded JSON. A missing or different `version` is refused; everything else is read leniently."""
    if not isinstance(data, dict):
        raise BoardError("the board is not a JSON object")
    if data.get("version") != VERSION:
        raise BoardError(f"board version {data.get('version')!r} is not supported (this view reads version {VERSION})")
    main = data.get("main")
    return Board(
        generated_at=parse_ts(data.get("generated_at")), repo=_str(data.get("repo")),
        pools=[Pool(_str(p.get("name")), _int(p.get("heavy_used")), _int(p.get("heavy_limit")),
                  [_str(h) for h in _list(p.get("holders")) if isinstance(h, str)]) for p in _dicts(data.get("pools"))],
        runners=[Runner(_str(r.get("name")), _str(r.get("pool")), _str(r.get("state"))) for r in _dicts(data.get("runners"))],
        main=MainState(_str(main.get("sha")), _str(main.get("verdict"), "none"), parse_ts(main.get("verdict_at")), _url(main.get("url")))
        if isinstance(main, dict) else None,
        rows=_unique_keys([_row(r) for r in _dicts(data.get("rows"))]))


def to_dict(board):
    """The board as plain JSON-ready data (for `hk ci view --json`); timestamps are ISO strings."""
    def conv(v):
        if isinstance(v, datetime):
            return v.isoformat().replace("+00:00", "Z")
        if isinstance(v, dict):
            return {k: conv(x) for k, x in v.items()}
        if isinstance(v, list):
            return [conv(x) for x in v]
        return v
    return {"version": VERSION, **conv(asdict(board))}
