# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The tickets of the lane lock: waiters of one lane class take it in the order they arrived.

Each waiter writes a ticket under `<lock_dir>` and tries the lock only when its ticket is at the front; the lock's own
`mkdir` stays the only thing that grants. Nothing here may stall the lane: the ticket of a dead process is removed, the
ticket of a process that stopped touching it is skipped, and a queue that cannot be worked with leaves the waiter
polling the lock as it did without one.

A ticket is judged stale by what the reader itself watched (its monotonic clock), never by comparing the file's time
with the wall clock: after the machine sleeps every ticket looks old at once.
"""
import json
import os
import re
import time
from typing import NamedTuple

from . import lane_lock

QUEUE_DIRS = {"heavy": "heavy-lane.queue", "light": "heavy-lane.light.queue"}
STALE_S = 120.0
QUIET_S = 6.0        # three polls: how long a waiter at its deadline watches the ones ahead of it
IDLE_S = 30.0        # a lane left free this long is tried out of turn: waiters may disagree about the order
SINCE_MAX = 1e11     # a ticket dated later than this (year 5138) is not a ticket
TICKET_RE = re.compile(r"(\d{15})-(\d{1,10})\.json")


class Ticket(NamedTuple):
    name: str
    pid: int
    owner: str
    since: float
    mtime_ns: int


def queue_dir(lock_dir, lane):
    return os.path.join(lock_dir, QUEUE_DIRS[lane])


def ticket_name(since, pid):
    return f"{int(since * 1000):015d}-{pid}.json"


def read_tickets(folder):
    """The tickets in `folder` whose process is alive, unordered; the others are removed. Files with another name are
    left alone. Empty when the folder cannot be read."""
    try:
        names = os.listdir(folder)
    except OSError:
        return []
    out = []
    for name in names:
        match = TICKET_RE.fullmatch(name)
        if not match or int(match.group(1)) / 1000 >= SINCE_MAX:
            continue
        path = os.path.join(folder, name)
        pid = int(match.group(2))
        if not lane_lock.pid_alive(pid):
            _remove(path)
            continue
        try:
            mtime_ns = os.stat(path).st_mtime_ns
        except OSError:
            continue
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            data = None      # being written, or unreadable: the name still says who and since when
        owner = data.get("owner") if isinstance(data, dict) else None
        out.append(Ticket(name, pid, owner if isinstance(owner, str) else "?", int(match.group(1)) / 1000, mtime_ns))
    return out


def order_key(prefixes, max_min, now):
    """The sort key of the order in which tickets take the lane: a priority label first, but never ahead of a ticket
    that has waited `max_min` minutes; `max_min` 0 is arrival order."""
    def key(t):
        if max_min <= 0:
            return (0, t.name)
        first = lane_lock.is_priority(t.owner, prefixes) or now - t.since >= max_min * 60
        return (0 if first else 1, t.name)
    return key


def _drop_if_reused(folder, ticket):
    """True, and the ticket removed, when its pid now belongs to a process that started after the ticket was written."""
    if lane_lock.holder_alive({"pid": ticket.pid, "since": lane_lock.iso_now(lambda: ticket.since)}):
        return False
    _remove(os.path.join(folder, ticket.name))
    return True


def status_lines(lock_dir, prefixes, max_min, clock=time.time):
    """One line per waiter, each queue in the order it takes its lane."""
    now = clock()
    lines = []
    for lane in QUEUE_DIRS:
        folder = queue_dir(lock_dir, lane)
        waiting = sorted((t for t in read_tickets(folder) if not _drop_if_reused(folder, t)),
                         key=order_key(prefixes, max_min, now))
        lines += [f"queue {lane} #{n}: '{t.owner}' (pid {t.pid}, waiting {max(0, now - t.since) / 60:.0f} min)"
                  for n, t in enumerate(waiting, 1)]
    return lines


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


class Queue:
    """One waiter's place in the queue of its lane class."""

    def __init__(self, lock_dir, lane="heavy", *, pid, owner, cwd, argv, clock=time.time, monotonic=time.monotonic,
                 stale_s=STALE_S, err=None):
        self.folder = queue_dir(lock_dir, lane)
        self.pid, self.owner, self.cwd, self.argv = pid, owner, cwd, list(argv)
        self.clock, self.monotonic, self.stale_s, self.err = clock, monotonic, stale_s, err
        self.since = clock()
        self.name = ticket_name(self.since, pid)
        self.path = os.path.join(self.folder, self.name)
        self.joined = False
        self._seen = {}      # name -> (mtime_ns, when this reader first saw that value, pid checked since it is stale)

    def _write(self):
        os.makedirs(self.folder, exist_ok=True)
        lane_lock.write_json_atomic(self.path, {"pid": self.pid, "owner": self.owner, "cwd": self.cwd,
                                                "argv": self.argv, "since": lane_lock.iso_now(lambda: self.since)})

    def join(self):
        """Write the ticket; False, never an exception, when the queue cannot be written."""
        try:
            self._write()
        except OSError as e:
            lane_lock._say(self.err, f"queue {self.folder} is not usable ({e.strerror or e}) — waiting without a place")
            return False
        self.joined = True
        return True

    def beat(self):
        """Touch the ticket (a waiter that stops doing this is skipped); a ticket somebody removed is written again."""
        if not self.joined:
            return
        try:
            os.utime(self.path)
        except FileNotFoundError:
            try:
                self._write()
            except OSError:
                pass
        except OSError:
            pass

    def tickets(self):
        return read_tickets(self.folder) if self.joined else []

    def _stale(self, ticket):
        """True for a ticket that does not count: its pid was reused (checked at first sight, so that a short-lived
        reader sees it too), or nobody has touched it for `stale_s` of this reader's running time."""
        if ticket.name == self.name:
            return False
        seen = self._seen.get(ticket.name)
        if seen is None and _drop_if_reused(self.folder, ticket):
            return True
        if seen is None or seen[0] != ticket.mtime_ns:
            self._seen[ticket.name] = (ticket.mtime_ns, self.monotonic(), False)
            return False
        if self.monotonic() - seen[1] < self.stale_s:
            return False
        if not seen[2]:       # once more: the pid may have been reused since the first look
            self._seen[ticket.name] = (seen[0], seen[1], True)
            _drop_if_reused(self.folder, ticket)
        return True

    def _ahead(self, prefixes, max_min):
        waiting = self.ordered(prefixes, max_min)
        place = next((n for n, t in enumerate(waiting) if t.name == self.name), 0)
        return waiting[:place]

    def quiet_ahead(self, prefixes, max_min, seconds, sleep):
        """True when no waiter ahead touches its ticket, and none arrives there, during `seconds` of watching: a waiter
        that is about to give up may then try the lock, because nobody ahead of it is polling."""
        before = {(t.name, t.mtime_ns) for t in self._ahead(prefixes, max_min)}
        sleep(seconds)
        self.beat()
        return all((t.name, t.mtime_ns) in before for t in self._ahead(prefixes, max_min))

    def ordered(self, prefixes, max_min, tickets=None):
        """The tickets in the order they take the lane (`order_key`), the stale ones left out. `tickets`: the read to
        order, for a caller that also asks who is in it."""
        return sorted((t for t in (self.tickets() if tickets is None else tickets) if not self._stale(t)),
                      key=order_key(prefixes, max_min, self.clock()))

    def position(self, prefixes, max_min):
        """1-based place of this waiter, 0 when it has none."""
        for n, ticket in enumerate(self.ordered(prefixes, max_min), 1):
            if ticket.name == self.name:
                return n
        return 0

    def leave(self):
        if self.joined:
            _remove(self.path)
            self.joined = False
