# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Where the CI view gets its board: the dispatcher's state, as the neutral board JSON, from a file or from a command.

Reading the board never touches GitHub; everything GitHub-derived is already in it (see ghcache.py for the on-demand rest).
"""

import json
import subprocess
import time
from pathlib import Path

from .model import BoardError, clean, load_board


class SourceError(Exception):
    pass


def read_board(spec, run=subprocess.run, timeout=15):
    """Board from `{"path": ...}` or `{"command": [...]}`. Any failure is a SourceError with a one-line reason."""
    if spec.get("path"):
        path = Path(spec["path"]).expanduser()
        try:
            text = path.read_text()
        except OSError as e:
            raise SourceError(f"cannot read {clean(str(path))}: {clean(str(e.strerror or e))}") from e
        except ValueError as e:      # UnicodeDecodeError: a torn or binary file
            raise SourceError(f"{clean(str(path))} is not readable text") from e
        where = clean(str(path))
    elif spec.get("command"):
        argv = [str(a) for a in spec["command"]]
        try:
            r = run(argv, capture_output=True, text=True, timeout=timeout)
        except subprocess.TimeoutExpired as e:
            raise SourceError(f"{clean(argv[0])} timed out after {timeout} s") from e
        except UnicodeDecodeError as e:
            raise SourceError(f"{clean(argv[0])} printed something that is not text") from e
        except OSError as e:
            raise SourceError(f"{clean(argv[0])} not found or not runnable: {clean(str(e.strerror or e))}") from e
        if r.returncode:
            raise SourceError(f"{clean(argv[0])} failed (exit {r.returncode}): {clean((r.stderr or '').strip())[:120]}")
        text, where = r.stdout, clean(argv[0])
    else:
        raise SourceError("no board source: set [ci_view].dispatcher_state to {path = ...} or {command = [...]}")
    try:
        return load_board(json.loads(text))
    except json.JSONDecodeError as e:
        raise SourceError(f"{where} is not valid JSON: {clean(e.msg)}") from e
    except ValueError as e:      # a number with thousands of digits
        raise SourceError(f"{where} is not valid JSON: {clean(str(e))[:80]}") from e
    except (BoardError, RecursionError, OverflowError) as e:
        raise SourceError(clean(str(e)) or "the board could not be read") from e


class BoardFeed:
    """The last good board and the reason the latest poll failed, if it did. A failed poll never empties the board."""

    def __init__(self, spec, run=subprocess.run, clock=time.time, timeout=15):
        self.spec, self.run, self.clock, self.timeout = spec, run, clock, timeout
        self.board, self.fetched_at, self.error = None, None, ""

    def poll(self):
        try:
            self.board = read_board(self.spec, run=self.run, timeout=self.timeout)
            self.fetched_at, self.error = self.clock(), ""
        except SourceError as e:
            self.error = str(e)

    def age_seconds(self):
        return 0 if self.fetched_at is None else max(0, int(self.clock() - self.fetched_at))
