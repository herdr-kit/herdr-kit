# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""What of a command line may be printed or logged. A command line of any process can carry a token, a URL with a
secret part or an expanded environment variable, and whatever `hk` prints lands in its reader's transcript. So a
command is shown as its program, the module or script of an interpreter, and words from a closed list."""
import os
import re
import shlex

NAME = re.compile(r"[A-Za-z0-9_.+-]{1,40}:?")            # a program's base name (`postgres:` in a process title)
SCRIPT = re.compile(r"[A-Za-z0-9_.-]{1,60}")
MODULE = re.compile(r"[A-Za-z_][A-Za-z0-9_.]{0,39}")
INTERPRETER = re.compile(r"(python|ruby|perl)[0-9.]*|node|bun|deno|bash|sh|zsh")
SCRIPT_SUFFIXES = (".py", ".sh", ".bash", ".js", ".mjs", ".cjs", ".ts", ".rb", ".pl")
QUIET_FLAGS = frozenset("-I -u -B -E -s -S -O -P".split())  # interpreter switches that take no value
VERBS = frozenset("run test build vet lint check ci compose buildx install exec fmt typecheck e2e".split())
MAX_VERBS = 3


def _script(word):
    """The script's base name when `word` is a path or a file with a script suffix, else None."""
    if "://" in word or any(c.isspace() for c in word) or not ("/" in word or word.endswith(SCRIPT_SUFFIXES)):
        return None
    base = os.path.basename(word)
    return base if SCRIPT.fullmatch(base) else None


def brief(argv):
    """`argv` (a list, or one `ps` command string) as the program, what it runs, and `...` for the rest."""
    words = argv.split() if isinstance(argv, str) else [str(a) for a in argv]
    if not words:
        return "?"
    name = os.path.basename(words[0]).lstrip("-")
    shown = [name if NAME.fullmatch(name) and "://" not in words[0] else "?"]
    at, used = 1, 1
    if INTERPRETER.fullmatch(name):
        while at < len(words) and words[at] in QUIET_FLAGS:
            at += 1
        used = at
        if at + 1 < len(words) and words[at] == "-m" and MODULE.fullmatch(words[at + 1]):
            shown += ["-m", words[at + 1]]
            at = used = at + 2
        elif at < len(words) and (script := _script(words[at])):
            shown.append(script)
            at = used = at + 1
    while shown[0] != "?" and at < len(words) and words[at] in VERBS and at - used < MAX_VERBS:
        shown.append(words[at])
        at += 1
    if at < len(words):
        shown.append("...")
    return " ".join(shown)


def launch_line(args):
    """The arguments herdr-kit starts an agent with, as printed and logged: its flags and plain values as they are;
    inline content (JSON, or text with spaces such as a prompt) as `...`. A session name may have spaces."""
    out, before = [], ""
    for a in args:
        flag, eq, value = a.partition("=") if a.startswith("-") else ("", "", a)
        inline = value[:1] in ("{", "[") or any(c.isspace() for c in value)
        out.append(f"{flag}{eq}..." if inline and before not in ("-n", "--name") else a)
        before = a
    return shlex.join(out)
