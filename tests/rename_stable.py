# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Pins by hash that survive `scripts/public_tree.py rename` of an exported tree.

A test that pins the SHA-256 of a text which names the project or its command (a prompt that says `hk compact`)
would fail in a renamed copy: the engine renames the name and the command inside the text, so the bytes differ by
design. `as_before_rename` maps the two names back to the ones the pin was taken with, so `sha256(as_before_rename(text))`
equals the pinned digest in the private tree (where the mapping is the identity) and in a renamed one.

NAME and COMMAND are the two lines the rename engine rewrites (it renames them like any other text); the values
the pins were taken with are built from parts, so the engine and its leftover check do not rewrite those."""

import hashlib
import re

NAME = "herdr-kit"
COMMAND = "hk"

PINNED_NAME = "her" + "dr-kit"
PINNED_COMMAND = "h" + "k"



def as_before_rename(text, name=NAME, command=COMMAND):
    """The text with this tree's project name and command put back to the ones a pinned digest was taken with.

    The name anywhere, the command as a whole word: the same two rules the engine applies (scripts/public_tree.py),
    read the other way round."""
    names = re.compile(r"(?P<name>" + re.escape(name) + r")|\b(?P<command>" + re.escape(command) + r")(?![A-Za-z0-9_])")
    return names.sub(lambda m: PINNED_NAME if m.group("name") else PINNED_COMMAND, text)


def pinned_sha(text):
    """SHA-256 of the text as it was before any rename: compare it with a digest taken in the private repository."""
    return hashlib.sha256(as_before_rename(text).encode()).hexdigest()
