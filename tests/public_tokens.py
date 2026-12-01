# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The one reader of the public-readiness token file.

Tests that need a token pattern ask here instead of parsing the TOML themselves. The file is
tests/public_ready_tokens.toml unless HERDR_KIT_PUBLIC_TOKENS_FULL names another one; a named file that is
missing or unreadable is an error, never a fallback to the default.
"""

import os
import re
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
ENV = "HERDR_KIT_PUBLIC_TOKENS_FULL"


def tokens_file() -> Path:
    """The token file: the one named by the environment variable when it is set (it must exist), else the tracked one."""
    named = os.environ.get(ENV)
    if named is None:
        return ROOT / "tests" / "public_ready_tokens.toml"
    path = Path(named)
    if not path.is_file():
        raise FileNotFoundError(f"{ENV} names a missing token file: {named}")
    return path


def load() -> dict:
    return tomllib.loads(tokens_file().read_text(encoding="utf-8"))


def pattern(name: str, root: Path = ROOT) -> re.Pattern:
    """The compiled pattern of token `name`.

    A token that is absent skips the test in a tree that is not the private repository (the public token file
    carries fewer tokens) and fails in the private repository, where a token that disappeared is a defect."""
    from private_docs import is_private_repo     # here, not at the top: a tree holding only the exempt files must still import this module

    spec = load().get("tokens", {}).get(name)
    if spec is None:
        if is_private_repo(root):
            raise AssertionError(f"token {name!r} is missing from {tokens_file()}")
        pytest.skip(f"token {name!r} is not part of this tree's token file")
    return re.compile(spec["pattern"])
