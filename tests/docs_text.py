# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The reference manual as text, for the tests that check what the documentation says.

The manual lives in `docs/reference/`, one page per topic. A page starts with a short header (title and a pointer to the index),
then a marker line, then the text that was moved from the old README byte for byte. `manual()` is the text of all pages after
their markers, in the order of `ORDER`, so a test that asserts "the documentation says X" reads one string, whichever page holds X.
`EXTRA` names the pages that came later (the proofs page): they have the same header and marker but are not part of that text.
"""

from pathlib import Path

REFERENCE = Path(__file__).resolve().parents[1] / "docs" / "reference"
MARK = "<!-- manual:begin -->"

# The pages in reading order: the order of the old README's sections.
ORDER = [
    "install.md",
    "quick-start-and-levels.md",
    "commands.md",
    "configuration.md",
    "trust-levels.md",
    "profiles-and-pools.md",
    "placement.md",
    "migrate.md",
    "providers.md",
    "hq.md",
    "compact.md",
    "agent-operations.md",
    "ci-and-usage.md",
    "messaging-and-handoff.md",
    "priorities-and-approver.md",
    "watches-and-watchdogs.md",
    "subagent-and-message-policy.md",
    "agent-catalog.md",
    "review-and-judge.md",
    "languages-and-plugins.md",
    "sync-and-updates.md",
    "privacy-and-troubleshooting.md",
    "development.md",
]

# Pages of the reference that are not part of the old manual: `manual()` does not read them, so a test that pins a sentence of
# the old README reads the same text as before. The index and the completeness tests list them.
EXTRA = ["proofs.md"]


def body(name: str) -> str:
    """The text of `docs/reference/<name>` after its marker line (the marker line itself is not part of it)."""
    text = (REFERENCE / name).read_text(encoding="utf-8")
    lines = text.splitlines(keepends=True)
    marks = [i for i, line in enumerate(lines) if line.rstrip("\r\n") == MARK]
    if len(marks) != 1:
        raise ValueError(f"{name}: expected exactly one {MARK!r} line, found {len(marks)}")
    return "".join(lines[marks[0] + 1 :])


def manual() -> str:
    """The text of every reference page, in reading order."""
    return "".join(body(name) for name in ORDER)


def fence_mask(lines: list[str]) -> list[bool]:
    """For each line: True when it is inside a fenced code block or is a fence line itself.

    A fence opens with three or more backticks or tildes (up to three spaces of indent) and closes with the same character,
    at least as many, and nothing else on the line.
    """
    mask: list[bool] = []
    fence = ""
    for line in lines:
        stripped = line.rstrip("\r\n")
        indent = len(stripped) - len(stripped.lstrip(" "))
        rest = stripped.lstrip(" ")
        if not fence:
            if indent <= 3 and rest[:3] in ("```", "~~~"):
                char = rest[0]
                run = len(rest) - len(rest.lstrip(char))
                fence = char * run
                mask.append(True)
            else:
                mask.append(False)
            continue
        mask.append(True)
        if indent <= 3 and rest.startswith(fence[0] * len(fence)) and not rest.rstrip().strip(fence[0]):
            fence = ""
    return mask


def _level(line: str) -> int:
    stripped = line.rstrip("\r\n")
    hashes = len(stripped) - len(stripped.lstrip("#"))
    if 1 <= hashes <= 6 and stripped[hashes : hashes + 1] == " ":
        return hashes
    return 0


def section(text: str, heading: str) -> str:
    """The section of `text` that starts at the exact line `heading` (outside fences) and runs up to the line before the next
    heading of the same or a higher level (outside fences), or to the end of the text. Raises ValueError when the heading
    is not there."""
    lines = text.splitlines(keepends=True)
    mask = fence_mask(lines)
    level = _level(heading)
    if not level:
        raise ValueError(f"not a heading line: {heading!r}")
    start = next((i for i, line in enumerate(lines) if not mask[i] and line.rstrip("\r\n") == heading), None)
    if start is None:
        raise ValueError(f"heading not found outside a fence: {heading!r}")
    end = len(lines)
    for i in range(start + 1, len(lines)):
        if not mask[i] and 0 < _level(lines[i]) <= level:
            end = i
            break
    return "".join(lines[start:end])


def headings(text: str, levels: range = range(2, 5)) -> list[tuple[int, str]]:
    """The ATX headings of `text` outside fenced blocks, as (level, text) in order, for the given levels."""
    lines = text.splitlines()
    mask = fence_mask(lines)
    found = []
    for i, line in enumerate(lines):
        level = _level(line)
        if not mask[i] and level in levels:
            found.append((level, line[level + 1 :].strip()))
    return found


def slug(heading: str) -> str:
    """The GitHub anchor of a heading text: lowercase, everything but letters, digits, spaces, `-` and `_` dropped, spaces to `-`."""
    kept = "".join(c for c in heading.lower() if c.isalnum() or c in " -_")
    return kept.replace(" ", "-")


def anchors(text: str) -> list[str]:
    """The anchors GitHub gives the headings of `text` (any level, outside fences); a repeated slug gets `-1`, `-2`, ..."""
    seen: dict[str, int] = {}
    result = []
    for _depth, heading in headings(text, range(1, 7)):
        base = slug(heading)
        n = seen.get(base, 0)
        seen[base] = n + 1
        result.append(base if n == 0 else f"{base}-{n}")
    return result
