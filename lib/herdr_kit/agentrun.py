# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`hk agents run <dir> <command> [args]`: runs a project command (lint, tests) in the project's directory for a
catalog agent. A subagent starts in its caller's directory, and its guard refuses `cd` and `&&`; the guard
(`--run-wrapper`) has already checked the directory (a trusted repository or a linked work tree of one) and the
command (one of `run_commands`). This only changes directory and replaces itself with the command, which keeps its
exit code and output."""
import os
import sys

PREFIX = "hk agents run: "


def _refuse(text):
    print(PREFIX + text, file=sys.stderr)
    return 2


def _drop_own_lib():
    """The launcher puts this release's lib first on PYTHONPATH; the project's tests must not import it."""
    own = os.path.realpath(os.path.join(os.path.dirname(__file__), ".."))
    parts = os.environ.get("PYTHONPATH", "").split(os.pathsep)
    if parts and parts[0] and os.path.realpath(parts[0]) == own:
        rest = os.pathsep.join(parts[1:])
        if rest:
            os.environ["PYTHONPATH"] = rest
        else:
            os.environ.pop("PYTHONPATH")


def run(argv):
    if len(argv) < 2:
        return _refuse("give a directory and a command after the directory")
    d, command = argv[0], argv[1:]
    if not os.path.isabs(d):
        return _refuse(f"{d!r}: give an absolute directory")
    try:
        os.chdir(d)
    except OSError as e:
        return _refuse(f"cannot enter {d}: {e.strerror}")
    _drop_own_lib()
    sys.stdout.flush()
    try:
        os.execvp(command[0], command)
    except OSError as e:
        return _refuse(f"cannot run {command[0]!r}: {e.strerror}")
