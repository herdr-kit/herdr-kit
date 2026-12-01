# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT
"""The guard's reading of quotes and pipes against the real shells (review of v0.48.0).

For every command the guard lets through, bash and zsh run it with each command name shadowed by a function that only
writes down the words it got. The words per pipeline segment must be the guard's, or the guard checked one command
while the shell would run another. Nothing real runs: every name in the command is a function.
A command with a name outside [A-Za-z0-9_-]+ (a path such as ./x, a name with a dot) is left out of the corpus: a
shell function cannot shadow every such name the same way in both shells.
"""
import re
import shutil
import subprocess

import pytest

from herdr_kit import agentguard
from test_agentguard import ALLOWED_STRICT

SEP = "\x1f"
END = "\x1e"   # ends a record; one printf per record, so the processes of a pipeline do not interleave
NAME = re.compile(r"[A-Za-z0-9_-]+")

QUOTED = [
    'grep -rn "a\\|b" lib --include="*.py"',
    "git grep -n ':!docs/notes' HEAD",
    'grep -n "### heading" README.md',
    "grep -oE '.{60}status' f",
    'grep -nE "^\\s*[a-z]+:" f',
    "grep 'a;b' f",
    'grep "a;b&c<d>e" f',
    "grep -n 'x|y' f | head -5",
    "cat f | grep 'a|b' | grep -c \"c|d\"",
    "grep -n 'a\\' f",
    'grep -n "a\\b\\.c" f',
    "grep -n 'it'\"'\"'s' f",
    'grep -n "a"\'b\'c f',
    "grep -n '' f",
    'grep -n "" f',
    "grep -n '\"' f",
    "grep -n \"'\" f",
    "grep -n 'a  b' f",
    "find lib -name \"*.py\"",
    "grep -n '#x' f 2>&1 | head",
]


def corpus():
    out = []
    for cmd in ALLOWED_STRICT + QUOTED:
        if agentguard.check_bash(cmd) is not None:
            continue
        segs = agentguard.pipeline(cmd)
        if all(NAME.fullmatch(s[0]) for s in segs):
            out.append((cmd, segs))
    return out


CASES = corpus()


def shell_words(shell, cmd, segs, tmp_path):
    rec = tmp_path / "rec"
    rec.write_text("")
    funcs = "".join(f'{n}() {{ builtin printf "%s{SEP}" {n} "$@" "{END}" >> "$REC"; }}\n'
                    for n in sorted({s[0] for s in segs}))
    argv = [shell, "-f", "-c", funcs + cmd] if shell.endswith("zsh") else [shell, "--norc", "--noprofile", "-c", funcs + cmd]
    subprocess.run(argv, cwd=tmp_path, env={"REC": str(rec), "PATH": "/usr/bin:/bin"}, capture_output=True, timeout=10)
    return sorted(r.split(SEP)[:-1] for r in rec.read_text().split(END + SEP)[:-1])


@pytest.mark.parametrize("shell", ["bash", "zsh"])
@pytest.mark.parametrize("cmd,segs", CASES, ids=[c for c, _ in CASES])
def test_the_shell_reads_an_allowed_command_as_the_guard_does(shell, cmd, segs, tmp_path):
    path = shutil.which(shell)
    if not path:
        pytest.skip(f"{shell} is not installed")
    assert shell_words(path, cmd, segs, tmp_path) == sorted(segs), cmd


def test_the_corpus_holds_the_quoted_cases():
    """A quoted case the guard started to refuse would drop out of the differential test unseen."""
    kept = {c for c, _ in CASES}
    assert set(QUOTED) <= kept, set(QUOTED) - kept
