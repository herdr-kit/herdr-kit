# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The three tools of a literal-golden test module (`tests/test_providers_golden.py`).

`normalise(value, home)` turns what changes between runs into a marker, `same(name, actual)` is the one comparison (a
capture run replaces it by a recorder), and `inline_prompts` makes an agent's first prompt independent of the length
of the tmp dir: `reconcile.prompt_arg` types the prompt inline or, past `TYPED_LINE_MAX` bytes, through a file whose
path holds the tmp dir, so a golden captured in one tmp dir would fail in a shorter or a longer one
(`tests/test_migrate_golden.py` solves it with a fixed length; here no golden depends on any path length)."""
import re

import pytest

# The module under test registers its literals here (`golden_tools.GOLDENS = GOLDENS`); a capture run does not need them.
GOLDENS = {}


def same(name, actual):
    """The one comparison; a capture run replaces it by a recorder."""
    assert actual == GOLDENS[name], name


@pytest.fixture
def inline_prompts(monkeypatch):
    """A first prompt is always typed inline (never through a file whose path holds the tmp dir), in the capture and in
    the test."""
    from herdr_kit import reconcile
    monkeypatch.setattr(reconcile, "TYPED_LINE_MAX", 10 ** 9)


def normalise(value, home):
    """`<HOME>` for the tmp dir (also as its resolved path), `<STAMP>`, `<TIME>` and `<ID>` for what changes between
    runs, in a string or inside nested lists, tuples and dicts."""
    homes = sorted({str(home), str(home.resolve())}, key=len, reverse=True)
    if isinstance(value, str):
        for h in homes:
            value = value.replace(h, "<HOME>")
        value = re.sub(r"\d{8}T\d{6}", "<STAMP>", value)
        value = re.sub(r"\b\d\d:\d\d:\d\d\b", "<TIME>", value)
        return re.sub(r"\bid[= ][0-9a-f]{6}\b", lambda m: m.group()[:3] + "<ID>", value)
    if isinstance(value, (list, tuple)):
        return [normalise(v, home) for v in value]
    if isinstance(value, dict):
        return {k: normalise(v, home) for k, v in value.items()}
    return value
