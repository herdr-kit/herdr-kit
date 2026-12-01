# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The frame of `hk ci view`: a pure function from a board to lines of text. No I/O, no clock, no terminal state.

Colour uses the 16 ANSI colours and links are OSC 8. Both can be switched off, and a state is never carried by colour
alone: every state is a symbol and a word.
"""

import re
import unicodedata
from dataclasses import dataclass, replace

from . import alarms as alarms_mod
from .model import STAGES, safe_url

ESC = "\033"
_ESCAPES = re.compile(r"\033\][^\a\033]*(?:\a|\033\\)|\033\[[0-9;]*m")
STAGE_WORDS = {"light": "light", "grant": "grant", "tests": "tests", "verdict": "verdict", "deploy": "deploy", "done": "done"}
FILTERS = ("all", "red", "problems", "waiting")
JOB_SYMBOLS = {"success": "✓", "failure": "✗", "cancelled": "✗", "timed_out": "✗", "in_progress": "…", "running": "…",
               "queued": "·", "pending": "·", "skipped": "-"}
RED_STATES = ("failure", "cancelled", "timed_out")
RUNNING_STATES = ("in_progress", "running")
QUEUED_STATES = ("queued", "pending", "waiting")


@dataclass(frozen=True)
class View:
    selected: int = 0
    detail_key: str | None = None
    cursor: int = 0            # the selected line of the detail view (a group header or a job)
    expanded: frozenset = frozenset()
    pools: bool = False        # the pool screen: who holds the heavy slots
    ghosts: bool = False       # show ghost runs too
    filter: str = "all"
    color: bool = True
    links: bool = True
    notice: str = ""
    stale_after: int = 90      # seconds of data age from which the age is shown in red


def _char_width(ch):
    if unicodedata.combining(ch) or unicodedata.category(ch) in ("Mn", "Me", "Cf"):
        return 0
    if unicodedata.east_asian_width(ch) in ("W", "F") or ord(ch) >= 0x1F300:
        return 2
    return 1


def display_width(s):
    return sum(_char_width(c) for c in _ESCAPES.sub("", s))


def clip(s, width):
    """`s` cut to `width` display columns, with an ellipsis when something was cut. Escape sequences are kept whole."""
    if width <= 0:
        return ""
    if display_width(s) <= width:
        return s
    out, used, pos = [], 0, 0
    for m in _ESCAPES.finditer(s):
        for ch in s[pos:m.start()]:
            w = _char_width(ch)
            if used + w > width - 1:
                return "".join(out) + "…" + (f"{ESC}[0m{ESC}]8;;{ESC}\\" if _ESCAPES.search(s) else "")
            out.append(ch)
            used += w
        out.append(m.group(0))
        pos = m.end()
    for ch in s[pos:]:
        w = _char_width(ch)
        if used + w > width - 1:
            break
        out.append(ch)
        used += w
    return "".join(out) + "…" + (f"{ESC}[0m{ESC}]8;;{ESC}\\" if _ESCAPES.search(s) else "")


def pad(s, width):
    return s + " " * max(0, width - display_width(s))


def link(url, text, enabled):
    if not enabled or not safe_url(url):
        return text
    return f"{ESC}]8;;{url}{ESC}\\{text}{ESC}]8;;{ESC}\\"


def paint(text, code, enabled):
    return f"{ESC}[{code}m{text}{ESC}[0m" if enabled and text else text


def stage_bar(stage, red_stage=None):
    """Five cells (light, grant, tests, verdict, deploy): done `■`, current `▶`, later `·`; a red stage shows `✗`."""
    if stage == "done":
        return "■" * len(STAGES) + " done"
    if stage not in STAGES:
        return "?" * len(STAGES) + " ?"
    at = STAGES.index(stage)
    cells = ["■" if i < at else ("✗" if red_stage == stage and i == at else "▶" if i == at else "·") for i in range(len(STAGES))]
    return "".join(cells) + " " + STAGE_WORDS[stage]


def _span(minutes):
    return f"{minutes // 60} h" if minutes >= 120 else f"{minutes} min"


def _duration(seconds):
    if seconds >= 3600:
        return f"{seconds // 3600} h {seconds % 3600 // 60} m"
    return f"{seconds // 60} m {seconds % 60:02d} s" if seconds >= 60 else f"{seconds} s"


def _verdict(main, now, color, links):
    if main is None:
        return "?  unknown (not reported yet; m asks GitHub)"
    word, sym, code = {"green": ("green", "✓", "32"), "red": ("RED", "✗", "1;31"), "running": ("running", "…", "33"),
                       "none": ("none", "–", "2")}.get(main.verdict, (main.verdict or "?", "?", "33"))
    age = f"  verdict {_span(max(0, int((now - main.verdict_at).total_seconds() // 60)))} ago" if main.verdict_at else ""
    sha = f"  {link(main.url, main.sha[:7], links)}" if main.sha else ""
    return paint(f"{sym} {word}", code, color) + sha + age


def _pool_bar(p):
    cells = max(1, min(p.heavy_limit or 1, 10))
    filled = round(cells * min(p.heavy_used, p.heavy_limit) / p.heavy_limit) if p.heavy_limit else 0
    return f"{p.name} {'▰' * filled}{'▱' * (cells - filled)} {p.heavy_used}/{p.heavy_limit}"


def data_age(board, now, read_age=0):
    """Seconds since the board was produced (`generated_at`, never younger than the last read); None when it cannot be told.

    A board without a usable `generated_at`, or one stamped in the future, cannot show its age: the age of the last
    read would stay near zero for a file nobody rewrites.
    """
    if board is None or board.generated_at is None:
        return None
    seconds = int((now - board.generated_at).total_seconds())
    return None if seconds < -60 else max(read_age, seconds)


def _wrap(label, items, width, sep="  "):
    """`label` and the items joined by two spaces, continued on further lines (indented under the first item) instead of cut."""
    lines, cur, first = [], label, True
    for item in items:
        if not first and display_width(cur) + len(sep) + display_width(item) > width:
            lines.append(cur)
            cur, first = " " * len(label), True
        cur += ("" if first else sep) + item
        first = False
    lines.append(cur)
    return lines


def _header(board, view, found, now, width, age_seconds):
    color = view.color
    stamp = now.strftime("%H:%M:%S")
    lines = []
    left = f"CI · {stamp}"
    if board is None:
        left += " · no data"
    elif age_seconds is None:
        left += " · " + paint("data age unknown", "33", color)
    elif age_seconds > view.stale_after:
        left += " · " + paint(f"data {age_seconds} s old", "1;31", color)
    else:
        left += f" · data {age_seconds} s old"
    if view.notice:
        left += " · " + paint(view.notice, "33", color)
    lines.append(left)
    if board is None:
        return lines
    counts = {s: sum(1 for r in board.runners if r.state == s) for s in ("online", "offline", "drain")}
    runners = f"RUNNERS  {counts['online']} online  {counts['offline']} offline  {counts['drain']} drain"
    pool_lines = _wrap("POOLS  ", [_pool_bar(p) for p in board.pools] or ["none"], width)
    if display_width(f"{pool_lines[-1]}    {runners}") <= width:
        pool_lines[-1] += f"    {runners}"
    else:
        pool_lines.append(runners)
    lines.extend(pool_lines)
    lines.append("MAIN   " + _verdict(board.main, now, color, view.links))
    if found:
        lines.extend(("ALARMS " if i == 0 else "       ") + paint("⚠ " + a.text, "33", color) for i, a in enumerate(found[:4]))
        if len(found) > 4:
            lines.append(f"       … and {len(found) - 4} more alarms")
    else:
        lines.append("ALARMS none")
    return lines


def _row_wait(row, now):
    wait = alarms_mod.wait_minutes(row, now)
    if wait is None:
        pending = [s for s in row.stale_statuses if s.state == "pending" and s.since is not None]
        if pending:
            wait = max(0, int((now - min(s.since for s in pending)).total_seconds() // 60))
    return wait


def _waiting_on(row):
    if row.waiting_on:
        return row.waiting_on
    pending = [s for s in row.stale_statuses if s.state == "pending"]
    return f"orphan: {pending[0].context}" if pending else ""


# name: (cap, minimum). A column is as wide as its longest text up to the cap; when the table is wider than the window the
# columns marked shrinkable give up width down to their minimum, then optional columns are dropped in a fixed order.
_COLUMN_LIMITS = {"ITEM": (40, 9), "STAGE": (13, 13), "CLASS": (30, 5), "Q": (2, 2), "WAIT": (10, 10), "WAITING ON": (50, 14),
                  "RUNNER": (30, 8), "RED": (50, 14)}
_SHRINK_ORDER = ("WAITING ON", "RUNNER", "RED", "CLASS", "ITEM")
_DROP_ORDER = ("RUNNER", "CLASS", "WAITING ON")


def _columns(rows, width, now, alarmed, view):
    names = ["ITEM", "STAGE", "CLASS", "Q", "WAIT", "WAITING ON", "RUNNER", "RED"]
    widths = {}
    for n in names:
        cap, low = _COLUMN_LIMITS[n]
        longest = max([display_width(n)] + [display_width(_cell(n, r, now, alarmed, replace(view, links=False))) for r in rows])
        widths[n] = max(low if n in ("STAGE", "Q", "WAIT") else display_width(n), min(cap, longest))

    def excess():
        return 2 + sum(widths[n] for n in names) + len(names) - 1 - width

    while True:
        for n in _SHRINK_ORDER:
            if n in names and excess() > 0:
                widths[n] -= min(excess(), widths[n] - min(widths[n], _COLUMN_LIMITS[n][1]))
        if excess() <= 0 or not any(d in names for d in _DROP_ORDER):
            break
        names.remove(next(d for d in _DROP_ORDER if d in names))
    return [(n, widths[n]) for n in names]


def _cell(name, row, now, alarmed, view):
    if name == "ITEM":
        return link(row.url, row.key, view.links)
    if name == "STAGE":
        return stage_bar(row.stage, row.stage if row.red_jobs else None)
    if name == "CLASS":
        return row.klass
    if name == "Q":
        return "" if row.queue_pos is None else str(row.queue_pos)
    if name == "WAIT":
        wait = _row_wait(row, now)
        text = "" if wait is None else _span(wait)
        return text + (" ⚠" if row.key in alarmed and text else "")
    if name == "WAITING ON":
        return _waiting_on(row)
    if name == "RUNNER":
        return row.runner or ""
    return "✗ " + ", ".join(row.red_jobs) if row.red_jobs else ""


def visible_rows(board, view, now, th):
    """The rows the table shows: urgency order, then the view's filter."""
    if board is None:
        return []
    if not view.ghosts:
        board, _ = alarms_mod.without_ghosts(board, now, th)
    found = alarms_mod.compute_alarms(board, now, th)
    return _visible(alarms_mod.sort_rows(board, found, now), view, {a.key for a in found}, board, now)


def _visible(rows, view, alarmed, board, now):
    if view.filter == "red":
        return [r for r in rows if r.red_jobs]
    if view.filter == "problems":
        return [r for r in rows if r.red_jobs or r.key in alarmed]
    if view.filter == "waiting":
        return [r for r in rows if _row_wait(r, now) is not None]
    return rows


def _table(rows, view, alarmed, now, width, room):
    if room < 2:
        return [], ""
    cols = _columns(rows, width, now, alarmed, view)
    head = "  " + " ".join(pad(n, w) for n, w in cols)
    lines = [paint(clip(head, width), "2", view.color)]
    room -= 1
    if not rows:
        return lines + ["  no PRs" + ("" if view.filter == "all" else f" match filter {view.filter!r}")], ""
    sel = max(0, min(view.selected, len(rows) - 1))
    start = max(0, min(sel - room // 2, len(rows) - room))
    for i in range(start, min(len(rows), start + room)):
        r = rows[i]
        cells = [clip(_cell(n, r, now, alarmed, view), w) for n, w in cols]
        body = " ".join(pad(c, w) for c, (_, w) in zip(cells, cols, strict=True))
        mark = "▶ " if i == sel else "  "
        line = mark + body
        if r.key in alarmed:
            line = paint(line, "33", view.color)
        elif r.red_jobs:
            line = paint(line, "31", view.color)
        lines.append(clip(line, width))
    below = len(rows) - (start + room)
    return lines, f"↓ {below} more" if below > 0 else ""


def _job_line(j, view, indent):
    sym = JOB_SYMBOLS.get(j.state, "?")
    text = f"{indent}{sym} {link(j.url, j.name, view.links)}  {j.state or '?'}" + (f"  {_duration(j.seconds)}" if j.seconds else "")
    return paint(text, "31", view.color) if j.state in RED_STATES else text


@dataclass(frozen=True)
class Entry:
    """A selectable line of the detail view: a group header (`header`) or a job."""
    text: str
    group: str = ""
    url: str = ""
    header: bool = False


def _group_state(jobs):
    """The state of a group in words: counts of finished, running, queued and red jobs, so an unfinished group does not read `0/9 ✓`."""
    ok = sum(1 for j in jobs if j.state == "success")
    red = sum(1 for j in jobs if j.state in RED_STATES)
    running = sum(1 for j in jobs if j.state in RUNNING_STATES)
    queued = sum(1 for j in jobs if j.state in QUEUED_STATES)
    text = f"{ok}/{len(jobs)} ✓"
    for n, word in ((red, "✗"), (running, "… running"), (queued, "· queued")):
        text += f"  {n} {word}" if n else ""
    total = sum(j.seconds for j in jobs)
    return text + (f"  {_duration(total)}" if total else "")


def detail_entries(row, view):
    """The selectable lines of a row's detail, in order: groups (open when red, expanded or running) with their jobs."""
    groups = {}
    for j in row.jobs:
        groups.setdefault(j.group, []).append(j)
    out = []
    for name, jobs in groups.items():
        if not name:
            out.extend(Entry(_job_line(j, view, "  "), "", j.url) for j in jobs)
            continue
        red = any(j.state in RED_STATES for j in jobs)
        open_ = red or name in view.expanded or "*" in view.expanded
        out.append(Entry(f"{'▾' if open_ else '▸'} {name}  {_group_state(jobs)}", name, "", True))
        if open_:
            out.extend(Entry(_job_line(j, view, "    "), name, j.url) for j in jobs)
    return out


def _detail(row, view, now, width, room):
    """The detail screen: a pinned head, then the entries scrolled so the cursor line stays in view. Returns lines and a hint."""
    head = [f"{link(row.url, row.key, view.links)}  {row.title}".rstrip(),
            f"stage {stage_bar(row.stage, row.stage if row.red_jobs else None)}   class {row.klass or '-'}   runner {row.runner or '-'}"]
    wait = _row_wait(row, now)
    on = _waiting_on(row)
    if wait is not None or on:
        head.append(f"waiting {_span(wait) if wait is not None else '?'}" + (f" on {on}" if on else ""))
    for st in row.stale_statuses:
        age = "?" if st.since is None else _span(max(0, int((now - st.since).total_seconds() // 60)))
        head.append(f"status {st.context}: {st.state or '?'} for {age}")
    if not row.jobs:
        head.append("no job list for this row" + (f" ({view.notice})" if view.notice else ""))
    head = [clip(x, width) for x in head][:max(0, room)]
    entries = detail_entries(row, view)
    window = max(0, room - len(head))
    if not entries or window == 0:
        return head, ""
    cur = max(0, min(view.cursor, len(entries) - 1))
    start = max(0, min(cur - window // 2, len(entries) - window))
    lines = []
    for i in range(start, min(len(entries), start + window)):
        e = entries[i]
        text = ("▶ " if i == cur else "  ") + e.text
        lines.append(clip(text, width))
    above, below = start, len(entries) - (start + window)
    hint = "  ".join(x for x in (f"↑ {above} more" if above > 0 else "", f"↓ {below} more" if below > 0 else "") if x)
    return head + lines, hint


def _pools_screen(board, rows, view, width, room):
    """Each pool with who holds its heavy slots (`holders`, row keys; linked when a row has that key)."""
    by_key = {r.key: r for r in board.rows}
    lines = []
    for p in board.pools:
        over = "  over its limit" if p.heavy_limit and p.heavy_used > p.heavy_limit else ""
        lines.append(f"{_pool_bar(p)}{over}")
        if p.holders:
            held = [(link(by_key[h].url, h, view.links) if h in by_key else h) + ("," if i < len(p.holders) - 1 else "")
                    for i, h in enumerate(p.holders)]
            lines.extend(_wrap("    held by  ", held, width, " "))
        else:
            lines.append("    holders not reported" if p.heavy_used else "    no slots in use")
    return [clip(x, width) for x in (lines or ["  no pools"])][:room]


_KEYS_DROPPED_FIRST = ("r refresh", "o open", "enter detail", "p pools", "m main", "↑↓ select")      # the order a narrow window gives them up


def _footer(view, hidden, width):
    """The key hints; in a narrow window the least needed go first, so `q quit` is never the part that is cut."""
    keys = ["↑↓ select", "enter detail", "p pools", "o open", "m main", "r refresh", "f filter: " + view.filter]
    if hidden:
        keys.append(f"g ghosts: {hidden} hidden")
    elif view.ghosts:
        keys.append("g ghosts: shown")
    keys.append("q quit")
    for drop in _KEYS_DROPPED_FIRST:
        if len("  ".join(keys)) <= width:
            break
        keys.remove(drop)
    while len("  ".join(keys)) > width and len(keys) > 1:
        keys.pop(-2)                    # then the filter and the ghost note, from the right; `q quit` stays
    return "  ".join(keys)


def render(board, view, width, height, now, th, age_seconds=0):
    """Exactly `height` lines, each at most `width` display columns."""
    hidden = 0
    if board is not None and not view.ghosts:
        board, hidden = alarms_mod.without_ghosts(board, now, th)
    found = alarms_mod.compute_alarms(board, now, th) if board is not None else []
    age_seconds = data_age(board, now, age_seconds) if board is not None else age_seconds    # of the data, not of the read
    alarmed = {a.key for a in found}
    head = [clip(x, width) for x in _header(board, view, found, now, width, age_seconds)]
    rule = "─" * width
    footer = _footer(view, hidden, width)
    body_room = max(0, height - len(head) - 2)
    body, more = [], ""
    if board is None:
        body = ["  no data yet: waiting for the first board" + (f" ({view.notice})" if view.notice else "")]
    else:
        ordered = alarms_mod.sort_rows(board, found, now)
        rows = _visible(ordered, view, alarmed, board, now)
        detail = next((r for r in ordered if r.key == view.detail_key), None) if view.detail_key else None
        if view.pools:
            body = _pools_screen(board, rows, view, width, body_room)
            footer = "p/esc back  q quit"
        elif detail is not None:
            body, more = _detail(detail, view, now, width, body_room)
            footer = "↑↓ PgUp PgDn move  space group  a all  o open  esc back  r refresh  q quit"
        else:
            body, more = _table(rows, view, alarmed, now, width, body_room)
    lines = head + [rule] + body[:body_room]
    lines += [""] * (height - 1 - len(lines))
    lines = lines[:max(0, height - 1)]
    lines.append(clip(footer + (f"   {more}" if more else ""), width))
    return [clip(x, width).rstrip() for x in lines][:height]
