# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Every relative link of the README and of the reference pages points at a file that exists and at a heading that exists."""

import re
from pathlib import Path

import docs_text

ROOT = Path(__file__).resolve().parents[1]
_LINK = re.compile(r"\]\(([^)\s]+)\)")
_CODE_SPAN = re.compile(r"`[^`]*`")


def scan_links(root: Path, files: list[Path]) -> tuple[int, list[str]]:
    """Check each relative link of `files` (paths under `root`). Returns (how many links were checked, one message per dangling one).

    A link is dangling when its target file does not exist or when its `#slug` is not the GitHub anchor of a heading of the
    target. Fenced blocks and inline code are not scanned; links that start with `http` or `mailto:` are not checked. Only a
    Markdown target has its anchors read; any other target (the demo files) must merely exist.
    """
    checked = 0
    dangling: list[str] = []
    anchor_cache: dict[Path, set[str]] = {}

    def anchors_of(path: Path) -> set[str]:
        if path not in anchor_cache:
            anchor_cache[path] = set(docs_text.anchors(path.read_text(encoding="utf-8")))
        return anchor_cache[path]

    for file in files:
        lines = file.read_text(encoding="utf-8").splitlines()
        mask = docs_text.fence_mask(lines)
        for number, line in enumerate(lines, 1):
            if mask[number - 1]:
                continue
            for match in _LINK.finditer(_CODE_SPAN.sub("", line)):
                target = match.group(1)
                if target.startswith(("http", "mailto:")):
                    continue
                checked += 1
                where = f"{file.relative_to(root)}:{number}: ({target})"
                path_part, _hash, fragment = target.partition("#")
                destination = file if not path_part else (file.parent / path_part).resolve()
                if not destination.exists():
                    dangling.append(f"{where} no such file")
                elif fragment and (destination.suffix != ".md" or fragment not in anchors_of(destination)):
                    dangling.append(f"{where} no such heading")
    return checked, dangling


def repository_files() -> list[Path]:
    return [ROOT / "README.md", *sorted((ROOT / "docs" / "reference").glob("*.md"))]


def test_the_repository_links_resolve():
    checked, dangling = scan_links(ROOT, repository_files())
    assert checked >= 40, checked
    assert dangling == []


def test_the_scan_reports_each_kind_of_dangling_link(tmp_path):
    (tmp_path / "a.md").write_text(
        "# A\n\n## X\n\n## X\n\n"
        "[ok file](b.md) [ok anchor](b.md#top) [dup ok](#x-1) [dup base](#x) [self](#a)\n"
        "[missing file](nowhere.md) [missing anchor](b.md#nope) [missing dup](#x-2)\n"
        "[web](https://example.org/x.md) [mail](mailto:a@example.org)\n"
        "`[inline](gone.md)`\n```\n[fenced](gone.md)\n```\n"
        "[data](data.json) [data anchor](data.json#x)\n",
        encoding="utf-8",
    )
    (tmp_path / "b.md").write_text("# Top\n", encoding="utf-8")
    (tmp_path / "data.json").write_text("{}\n", encoding="utf-8")
    checked, dangling = scan_links(tmp_path, [tmp_path / "a.md"])
    assert checked == 10
    assert dangling == [
        "a.md:8: (nowhere.md) no such file",
        "a.md:8: (b.md#nope) no such heading",
        "a.md:8: (#x-2) no such heading",
        "a.md:14: (data.json#x) no such heading",
    ]


def test_the_slug_rule():
    assert docs_text.slug("Moving agents between sessions (`hk migrate`)") == "moving-agents-between-sessions-hk-migrate"
    assert docs_text.slug("What other files may set (trust levels)") == "what-other-files-may-set-trust-levels"
    assert docs_text.slug("a_b - c") == "a_b---c"
    assert docs_text.anchors("# A\n## B\n```\n## no\n```\n## B\n### B\n") == ["a", "b", "b-1", "b-2"]
