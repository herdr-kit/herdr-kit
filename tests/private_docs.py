# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Design documents that only the private repository holds: a test that reads one skips in the exported tree."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def is_private_repo(root: Path = ROOT) -> bool:
    """The export manifest exists only in the private repository; the export deletes it."""
    return (root / "public-exclude.txt").is_file()


def private_doc(rel: str, root: Path = ROOT) -> str:
    """The text of a private design document, its path built from parts. Skips in an exported tree; a missing file in the private repository is an error."""
    if not is_private_repo(root):
        pytest.skip("private design document: not part of the public tree")
    return (root / "docs" / "superpowers" / rel).read_text(encoding="utf-8")


FIRST_PUBLIC = "First public release."


def changelog_entry(text: str, heading: str, root: Path = ROOT) -> str:
    """The changelog entry that starts at `heading` (a whole line such as `## 0.64.0`) and ends before the next `## ` heading.

    The public tree can start its changelog at the first public version (the manifest's changelog policy),
    so an entry of an earlier release may be absent there, and the first public entry carries none of the text the private
    entry of the same version has. In an exported tree both cases skip the test; in the private repository an absent heading is
    a failure, never a skip."""
    m = re.search(rf"^{re.escape(heading)}[ \t]*$", text, re.M)
    if m is None:
        if is_private_repo(root):
            raise AssertionError(f"CHANGELOG.md has no entry {heading!r}")
        pytest.skip("the public CHANGELOG starts at the first public version")
    end = text.find("\n## ", m.end())
    entry = text[m.start():] if end < 0 else text[m.start():end]
    if FIRST_PUBLIC in entry and not is_private_repo(root):
        pytest.skip("the public CHANGELOG starts at the first public version")
    return entry
