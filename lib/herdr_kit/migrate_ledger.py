# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The moved-out ledger `migrate/out-<from>.json`: the agents `hk migrate` moved out of session <from>, each with
where it went (`to`), the conversation it took (`sid`), when (`at`), the release that moved it and a state (`moving`
until its conversation is running in <to>, then `moved`). While an agent is in it, reconcile and `hk open` do not
start that agent in <from> a second time.

A ledger that cannot be read is an error, never an empty ledger: reading damage as "nothing moved out" would let
`hk open <from>` start an agent that already runs in <to>."""
import contextlib
import fcntl
import json
import os
import re
import sys
import time
from pathlib import Path

from . import config as config_mod
from . import handoff_progress as progress

STATES = ("moving", "moved")
KEYS = ("to", "sid", "at", "release", "state")
ROOT = Path(__file__).resolve().parents[2]


class LedgerError(Exception):
    """The ledger file exists and is not a ledger."""


def directory(pool=config_mod.DEFAULT_POOL):
    """The ledger folder of `pool`: today's `migrate` for `default`, `pools/<pool>/migrate` for any other (`hk pool adopt`
    moves a session's ledger and its lock from the first to the second)."""
    return config_mod.pool_state(pool, "migrate")


def path(sname):
    return directory(config_mod.session_pool(sname)) / f"out-{sname}.json"


@contextlib.contextmanager
def locked(sname):
    """The ledger's lock, held by `add`, `mark` and `remove` for each of their writes. Public, but NOT reentrant: they
    take this same flock, so `with locked(s): add(...)` deadlocks."""
    lock = path(sname).with_suffix(".lock")
    lock.parent.mkdir(parents=True, exist_ok=True)
    with open(lock, "a") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)          # `hk migrate`, its detached run and `--undo` write the same file
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def release():
    """The version of the running tree (its VERSION file), `?` when it cannot be read."""
    try:
        return (ROOT / "VERSION").read_text().strip() or "?"
    except OSError:
        return "?"


def _entry_ok(entry):
    return (isinstance(entry, dict) and all(k in entry for k in KEYS) and entry["state"] in STATES
            and isinstance(entry["to"], str) and entry["to"] and isinstance(entry["sid"], str) and entry["sid"]
            and isinstance(entry["at"], (int, float)) and not isinstance(entry["at"], bool)
            and (entry["release"] is None or isinstance(entry["release"], str)))


def read(sname):
    """{agent: {to, sid, at, release, state}} moved out of `sname`; `{}` when there is no file. LedgerError (naming the
    file) when it is not readable JSON, not an object, or has an entry that is not one."""
    p = path(sname)
    try:
        text = p.read_text()
    except FileNotFoundError:
        return {}
    except OSError as e:
        raise LedgerError(f"{p}: cannot be read ({e})") from e
    try:
        data = json.loads(text)
    except ValueError as e:
        raise LedgerError(f"{p}: not JSON ({e})") from e
    if not isinstance(data, dict):
        raise LedgerError(f"{p}: not an object of agents")
    for agent, entry in data.items():
        if not _entry_ok(entry):
            raise LedgerError(f"{p}: the entry of {agent!r} is not {{{', '.join(KEYS)}}} with a known state")
    return data


def _store(sname, data):
    if data:
        progress.write(path(sname), data)
    else:
        path(sname).unlink(missing_ok=True)


def add(sname, agent, to, sid, state="moving", release=None):
    if state not in STATES:
        raise ValueError(f"unknown ledger state {state!r}")
    with locked(sname):
        data = read(sname)
        entry = {"to": to, "sid": sid, "at": time.time(), "release": release, "state": state}
        if not _entry_ok(entry):                # never write what `read` would refuse: it would lock the ledger up
            raise ValueError(f"ledger entry of {agent!r} is not {{{', '.join(KEYS)}}} with strings for to and sid: "
                             f"{entry!r}")
        data[agent] = entry
        _store(sname, data)
        _forget_back(sname, [agent])        # it leaves again: what an earlier `--undo` noted for it is void (same lock)


def mark(sname, agent, state):
    """Flip an agent's state. KeyError for an agent not in the ledger (a concurrent `--undo` or a failed exit's
    `remove` can have taken it): callers must catch it."""
    if state not in STATES:
        raise ValueError(f"unknown ledger state {state!r}")
    with locked(sname):
        data = read(sname)
        data[agent]["state"] = state            # KeyError for an agent that is not in the ledger
        _store(sname, data)


def set_aside(sname):
    """The ledger file of `sname` moved to `<file>.bak-<time>` (under the lock; nothing is deleted): where it went, or None
    when there is no file. The way out of a file that cannot be read, which `read` never treats as empty."""
    with locked(sname):
        src = path(sname)
        if not src.exists():
            return None
        stamp, n = time.strftime("%Y%m%dT%H%M%S"), 1
        dest = src.with_name(f"{src.name}.bak-{stamp}")
        while dest.exists():
            n += 1
            dest = src.with_name(f"{src.name}.bak-{stamp}-{n}")
        os.replace(src, dest)
        return dest


def remove(sname, agents=None):
    """The entries of `agents` (all when None) taken out; their names. An emptied file is removed."""
    with locked(sname):
        data = read(sname)
        gone = [a for a in data if agents is None or a in agents]
        for a in gone:
            del data[a]
        if gone:
            _store(sname, data)
        return gone


# --- the resume hints of an `--undo` -----------------------------------------------------------------------------

def back_path(sname):
    return directory(config_mod.session_pool(sname)) / f"back-{sname}.json"


def read_back(sname):
    """{agent: sid} of the agents `hk migrate --undo` gave back to `sname` and that have not started there yet: the
    conversation each resumes. A hint, never a gate: a file that cannot be read is no hint (the agent starts a new
    conversation)."""
    try:
        data = json.loads(back_path(sname).read_text())
    except (OSError, ValueError):
        return {}
    return {a: s for a, s in data.items() if isinstance(a, str) and isinstance(s, str) and s} \
        if isinstance(data, dict) else {}


def put_back(sname, sids):
    """Remember `{agent: sid}` for the start that follows an `--undo` (merged with what is there)."""
    with locked(sname):
        data = read_back(sname)
        data.update(sids)
        progress.write(back_path(sname), data)


def _forget_back(sname, agents):
    """`drop_back` for a caller that holds the lock already (the flock is not reentrant)."""
    data = read_back(sname)
    left = {a: s for a, s in data.items() if a not in agents}
    if left != data:
        if left:
            progress.write(back_path(sname), left)
        else:
            back_path(sname).unlink(missing_ok=True)


def drop_back(sname, agents):
    """Forget the hints of `agents` (used, or void: the agent moved out again, was settled or came home); an emptied
    file is removed. A hint is never worth a failure: an unwritable folder leaves it (False)."""
    try:
        with locked(sname):
            _forget_back(sname, agents)
    except OSError:
        return False
    return True


# --- the rollback gate -------------------------------------------------------------------------------------------

def triple(text):
    """`0.64.0` or `v0.64.0` as (0, 64, 0), or None when it is not three integers (so `0.100.0` is above `0.99.0`)."""
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", text.strip()) if isinstance(text, str) else None
    return tuple(int(x) for x in m.groups()) if m else None


def _written_by(text):
    """(triple, text) of the release a file claims, or the running release when it names none that reads: a file whose
    release cannot be read is taken as written by the release that is running now (the one that can read it), never as
    old. A running release that cannot be read is above every version (nothing is installed over it)."""
    got = triple(text)
    if got is not None:
        return got, text.strip().lstrip("v")
    running = release()
    return triple(running) or (sys.maxsize,) * 3, running


def _files():
    """Every migrate marker and ledger file of the state folder and of each pool's: found on disk, not in the config (a
    config that does not load must not lift the gate). `out-*.json` is exactly a ledger: its `.bak-<time>` copies and its
    `.lock` are not matched."""
    bases = [config_mod.state_dir()]
    pools = bases[0] / "pools"
    try:
        bases += sorted(p for p in pools.iterdir() if p.is_dir())
    except OSError:
        pass
    for base in bases:
        yield from sorted((base / "handoff").glob("active-*.json"))
        yield from sorted((base / "migrate").glob("out-*.json"))


def _ledger_release(data):
    """The newest `release` of the entries of a parsed ledger (missing or unreadable ones count as the running release)."""
    entries = list(data.values()) if isinstance(data, dict) else []
    found = [_written_by(e.get("release") if isinstance(e, dict) else None) for e in entries] or [_written_by(None)]
    return max(found)


def blockers(version):
    """[(file, release)] of the files written by a release newer than `version` (a triple), sorted by file: a migrate
    marker `handoff/active-*.json` with `kind == "migrate"` (not `abandoned-*`) and every non-empty `migrate/out-*.json`,
    in `state_dir()` and in `state_dir()/pools/*/`. A file that cannot be read counts as written by the running release,
    except a marker, which counts only when its text says "migrate" (any other cannot be told from a handoff's, and an older
    release reads it as it does today)."""
    out = []
    for path in _files():
        ledger = path.name.startswith("out-")
        text = ""
        try:
            text = path.read_text()
            if not text.strip():
                continue
            data = json.loads(text)
        except (OSError, ValueError):
            if not ledger and "migrate" not in text:      # a marker that cannot be read: its kind cannot be told, but
                continue                                    # one that says "migrate" anywhere is not a handoff's
            found = _written_by(None)
        else:
            if not ledger:
                if not (isinstance(data, dict) and data.get("kind") == "migrate"):
                    continue
                found = _written_by(data.get("release"))
            elif isinstance(data, dict) and not data:
                continue
            else:
                found = _ledger_release(data)
        if found[0] > tuple(version):
            out.append((path, found[1]))
    return sorted(out, key=lambda x: str(x[0]))


def rollback_refusal(tag):
    """Why `compact.switch` must not install release `tag`, or None: a marker or ledger entry written by a newer release
    exists. Names the file and the way out."""
    target = triple(tag) or (0, 0, 0)
    found = blockers(target)
    if not found:
        return None
    path, rel = found[0]
    if path.name.startswith("active-"):
        to = path.stem[len("active-"):]
        what = f"{tag} would read it as a handoff"
        way = f"`hk migrate status`, then `hk migrate --settle|--undo <from>` or `hk handoff abandon {to}`"
    else:
        src = path.stem[len("out-"):]
        what = f"{tag} does not read it, so `hk open {src}` could start an agent that moved out a second time"
        way = f"`hk migrate status`, then `hk migrate --settle {src}` or `hk migrate --undo {src}`"
    more = f" ({len(found) - 1} more file{'s' if len(found) > 2 else ''} like it)" if len(found) > 1 else ""
    return f"hk compact install --release: {path} was written by v{rel}; {what}. {way}{more}."
