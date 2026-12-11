# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Alarm bridge: an alarm on GitHub wakes the agent that owns it.

A workflow that fails on the default branch, or a bot that opens an alarm issue, tells nobody: the issue waits until
someone happens to look. This runs in the compact daemon, is configured by `[alarm_bridge]` in config.toml and, every
`every_minutes`, reads the open issues labelled `label` and opened by one of `authors`, and the newest runs of the
`workflows` on the default branch, in the non-archived repositories of the configured organisations (`orgs`, else
those of `[repo_hygiene]`). It reports (never comments, closes, reruns or writes anything on GitHub):

- a new alarm wakes its owner (`[[alarm_bridge.owner]]`, else the repository's hygiene owner), or `notify` when the owner
  is not running;
- an alarm without a reaction (a comment or an action by someone outside `ignore_actors`, or `hk alarms ack`) is woken
  again every `rewake_minutes` and goes to `notify` after `escalate_minutes`;
- an alarm ends when its issue closes or its workflow turns green, or as stale after `max_age_days`.

State: alarm-bridge.json next to the compact directory (0600, replaced atomically), written under an exclusive flock on
alarm-bridge.json.lock by every pass and every `ack`. A missing state file makes the next pass the baseline pass."""
import fcntl
import json
import os
import time
from contextlib import contextmanager
from pathlib import Path

from .compact import root

LOCK_POLL = 0.2         # seconds between two tries of a busy lock


def state_path() -> Path:
    return root().parent / "alarm-bridge.json"


def load_state(path) -> dict:
    """The state document (`last_run`, `alarms`, `repos`, `skipped`); {} when the file is missing or unreadable."""
    try:
        data = json.loads(Path(path).read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(path, doc: dict) -> None:
    """Readers never see a half-written file, and no one but the user reads it: a 0600 temp file, then a rename."""
    path = Path(path)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.fchmod(fd, 0o600)                       # an older temp file of the same name keeps its own mode otherwise
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(doc))
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    os.replace(tmp, path)


@contextmanager
def locked(path, wait: float = 0.0):
    """Yields True when the exclusive flock on `<path>.lock` was taken within `wait` seconds, else False (the caller
    then does nothing). Closing the file releases the flock."""
    path = Path(path)
    with open(path.with_name(path.name + ".lock"), "a+") as lock:
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    yield False
                    return
                time.sleep(LOCK_POLL)
        yield True


def orgs_of(cfg) -> list[str]:
    """The organisations whose alarms are read: `alarm_bridge.orgs`, or else those of `[repo_hygiene]`."""
    return list(cfg.alarm_bridge["orgs"] or cfg.repo_hygiene["orgs"])
