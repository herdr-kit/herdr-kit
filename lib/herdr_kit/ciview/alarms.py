# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Alarms and the urgency order of the CI view. Pure: the time is a parameter, nothing reads the clock."""

from dataclasses import dataclass, replace


@dataclass
class Thresholds:
    stale_status_minutes: int = 60
    slot_wait_alarm_minutes: int = 20
    ghost_run_hours: int = 24


@dataclass
class Alarm:
    kind: str      # slot_wait, stale_status or red_main
    key: str       # the row's key ("main" for a red main)
    text: str
    minutes: int = 0


def wait_minutes(row, now):
    """Whole minutes the row has waited; None without a start; never negative (clock skew)."""
    if row.waiting_since is None:
        return None
    return max(0, int((now - row.waiting_since).total_seconds() // 60))


def _span(minutes):
    return f"{minutes // 60} h" if minutes >= 120 else f"{minutes} min"


def compute_alarms(board, now, th):
    found = []
    if board.main is not None and board.main.verdict == "red":
        found.append(Alarm("red_main", "main", f"main is red ({board.main.sha[:7]})" if board.main.sha else "main is red"))
    for r in board.rows:
        wait = wait_minutes(r, now)
        if r.stage == "grant" and wait is not None and wait >= th.slot_wait_alarm_minutes:
            found.append(Alarm("slot_wait", r.key, f"slot wait {_span(wait)} ({r.key})", wait))
        for s in r.stale_statuses:
            if s.state != "pending" or s.since is None:
                continue
            age = max(0, int((now - s.since).total_seconds() // 60))
            if age >= th.stale_status_minutes:
                found.append(Alarm("stale_status", r.key, f"stale status {s.context} {_span(age)} ({r.key})", age))
    return found


def is_ghost(row, now, th, main=None):
    """A ghost run: a GitHub run (the row has a `run_id`) that is queued or in progress for `ghost_run_hours` or more with
    nothing to act on. A row that carries an alarm is never one: a heavy-slot wait, a pending status that stands, the sha
    of a red main, a red job. Neither is a row without a GitHub run, which is the dispatcher's own."""
    if row.run_id is None or row.red_jobs or row.stage in ("done", "grant"):
        return False
    if any(s.state == "pending" for s in row.stale_statuses) or (main is not None and main.verdict == "red" and row.sha and row.sha == main.sha):
        return False
    wait = wait_minutes(row, now)
    return wait is not None and wait >= th.ghost_run_hours * 60


def without_ghosts(board, now, th):
    """`board` without its ghost runs, and how many there were. The wait is measured at the time the board was written
    when that is earlier than `now`: a dispatcher that stopped writing does not turn its rows into ghosts by silence."""
    if board is None:
        return None, 0
    at = min(now, board.generated_at) if board.generated_at is not None else now
    keep = [r for r in board.rows if not is_ghost(r, at, th, board.main)]
    return (board, 0) if len(keep) == len(board.rows) else (replace(board, rows=keep), len(board.rows) - len(keep))


def _rank(row, alarmed, board, wait):
    if board.main is not None and board.main.verdict == "red" and row.sha and row.sha == board.main.sha:
        return 0
    if row.key in alarmed or row.red_jobs:
        return 1
    if row.stage in ("light", "grant") and wait is not None:
        return 2
    if row.stage != "done":
        return 3
    return 4


def sort_rows(board, found, now):
    """Rows by urgency: the red main row, alarmed or red rows, longest waits, running, finished. Stable."""
    alarmed = {a.key for a in found}
    keyed = []
    for i, r in enumerate(board.rows):
        wait = wait_minutes(r, now)
        keyed.append(((_rank(r, alarmed, board, wait), -(wait or 0), i), r))
    return [r for _, r in sorted(keyed, key=lambda t: t[0])]
