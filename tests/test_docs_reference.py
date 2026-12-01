# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The shape of `docs/reference/`: one page per name in `docs_text.ORDER` and `docs_text.EXTRA` (the proofs page), each with the same
header, and an index that lists every page and every heading of level 2 to 4 in them."""

import re

import docs_text
from docs_text import EXTRA, MARK, ORDER, REFERENCE

SPDX_BLOCK = "<!--\nSPDX-FileCopyrightText: 2026 Bogumił Wrona\nSPDX-License-Identifier: MIT\n-->\n"


def test_order_lists_every_page_once():
    assert len([*ORDER, *EXTRA]) == len(set([*ORDER, *EXTRA]))
    assert sorted([*ORDER, *EXTRA, "README.md"]) == sorted(p.name for p in REFERENCE.glob("*.md"))
    assert EXTRA == ["proofs.md"] and not set(EXTRA) & set(ORDER)       # the extra page is not part of the old manual's text


def test_the_proofs_page_is_not_part_of_the_manual_text():
    assert "What each claim rests on" not in docs_text.manual()
    assert docs_text.body("proofs.md") not in docs_text.manual()


def test_every_page_has_the_header_one_marker_and_a_title():
    for name in [*ORDER, *EXTRA]:
        text = (REFERENCE / name).read_text(encoding="utf-8")
        assert text.startswith(SPDX_BLOCK), name
        lines = text.splitlines()
        marks = [i for i, line in enumerate(lines) if line == MARK]
        assert len(marks) == 1, name
        titles = [i for i, line in enumerate(lines[: marks[0]]) if line.startswith("# Reference: ")]
        assert len(titles) == 1, name


def index_problems(index: str, pages: dict[str, str]) -> list[str]:
    """What the index lacks: a link to each page and, for each heading of level 2 to 4 outside fences in a page body, a link
    `[<heading text>](<page>#<slug>)` (a repeated heading gets `-1`, `-2`, as on GitHub)."""
    links = set(re.findall(r"\[((?:[^\[\]]|`[^`]*`)*)\]\(([^)\s]+)\)", index))
    problems = []
    for name, body in pages.items():
        if not any(target == name for _text, target in links):
            problems.append(f"{name}: no link to the page")
        seen: dict[str, int] = {}
        for _level, heading in docs_text.headings(body):
            base = docs_text.slug(heading)
            n = seen.get(base, 0)
            seen[base] = n + 1
            anchor = base if n == 0 else f"{base}-{n}"
            if (heading, f"{name}#{anchor}") not in links:
                problems.append(f"{name}: no index entry for {heading!r}")
    return problems


def test_the_index_lists_every_page_and_every_heading():
    index = (REFERENCE / "README.md").read_text(encoding="utf-8")
    pages = {name: docs_text.body(name) for name in [*ORDER, *EXTRA]}
    assert index_problems(index, pages) == []
    # the index lists the extra page too, after the manual's pages
    assert index.index("## [What each claim rests on](proofs.md)") > index.index("## [Development](development.md)")
    assert "[What each claim rests on](proofs.md)" in index.split("## [Install]")[0]       # the intro names the page too


def test_the_index_check_reports_a_missing_page_and_a_missing_heading():
    pages = {"a.md": "## One\n\n### Two\n\n```\n## Not a heading\n```\n\n## One\n", "b.md": "## Three\n"}
    index = "[One](a.md#one) [Two](a.md#two) [One](a.md#one-1) [Three](b.md#three) [A](a.md) [B](b.md)"
    assert index_problems(index, pages) == []  # control: a complete index is clean
    assert index_problems(index.replace("[Two](a.md#two) ", ""), pages) == ["a.md: no index entry for 'Two'"]
    assert index_problems(index.replace("[One](a.md#one-1) ", ""), pages) == ["a.md: no index entry for 'One'"]
    assert index_problems(index.replace(" [B](b.md)", ""), pages) == ["b.md: no link to the page"]
    assert index_problems(index.replace("[Three](b.md#three)", "[Three](b.md#other)"), pages) == ["b.md: no index entry for 'Three'"]


# --- pointers outside the reference: nothing names a README section that moved -----------------------------------

ROOT = REFERENCE.parents[1]
MOVED = (r"README(?:\.md)?[:,]? ?\(?\\?\"?(?:Install from a release archive|Verifying a release|Subagent model policy|review scope|"
         r"Profiles and pools|Placement|Providers|compact|CI at a glance|Layers|Restarting an agent|Configuration)")
STALE = re.compile(MOVED + r"|see Layers in the README")


def pointer_sources():
    """The files whose text points a reader at the documentation: lib, docs (not the CHANGELOG), templates and the workflows."""
    found = [*ROOT.joinpath("lib").rglob("*.py"), *ROOT.joinpath("templates").rglob("*"),
             *ROOT.joinpath(".github", "workflows").glob("*.yml")]
    found += [p for p in ROOT.joinpath("docs").rglob("*") if p.suffix in (".md", ".toml") and p.name != "CHANGELOG.md"]
    return sorted(p for p in found if p.is_file() and "superpowers" not in p.relative_to(ROOT).parts
                  and "__pycache__" not in p.parts)


def unwrapped(text):
    """The text with line breaks (and the comment marker that starts a continued line) read as one space."""
    return re.sub(r"[ \t]*\n[ \t#]*", " ", text)


def test_no_pointer_names_a_readme_section_that_moved():
    sources = pointer_sources()
    assert len(sources) > 40, len(sources)                       # not vacuous in the exported tree either
    hits = [f"{p.relative_to(ROOT)}: {m.group(0)}" for p in sources
            for m in STALE.finditer(unwrapped(p.read_text(encoding="utf-8")))]
    assert hits == []


def test_the_stale_pointer_check_matches_a_moved_section_and_not_the_folder_hint():
    for text in ("README: Providers", 'README "CI at a glance"', "README (Restarting an agent, x)", "(README: review scope)",
                 "see Layers in the README", "README,\n# Configuration"):
        assert STALE.search(unwrapped(text)), text
    assert not STALE.search("README.md in the herdr-kit folder")
    assert not STALE.search("docs/reference/providers.md")


def test_every_reference_page_a_pointer_names_exists():
    named = {m.group(0) for p in pointer_sources() for m in re.finditer(r"docs/reference/[a-z0-9-]+\.md", p.read_text(encoding="utf-8"))}
    assert named, "no pointer names a reference page"
    assert [n for n in sorted(named) if not (ROOT / n).is_file()] == []


# The install page opens with the one-line install, which works for a public and a private repository (HTTPS clone); the
# GitHub CLI command follows it for a private repository.
INSTALL_LINE = re.compile(r"^curl -fsSL https://raw\.githubusercontent\.com/[\w.<>-]+/[\w.<>-]+/main/install\.sh \| sh$", re.M)
GH_LINE = re.compile(r"^gh api repos/[\w.<>-]+/[\w.<>-]+/contents/install\.sh -H \"Accept: application/vnd\.github\.raw\" \| sh$", re.M)


def paragraph_after_first_code_block(text: str) -> str:
    """The first paragraph after the first fenced block of a page (the lines up to the next blank line)."""
    lines = text.splitlines()
    mask = docs_text.fence_mask(lines)
    end = next(n for n in range(len(lines)) if mask[n] and (n + 1 == len(lines) or not mask[n + 1]))     # the closing fence
    rest = [line for line in lines[end + 1:]]
    while rest and not rest[0].strip():
        rest.pop(0)
    para: list[str] = []
    for line in rest:
        if not line.strip():
            break
        para.append(line)
    return " ".join(para)


def test_the_install_page_gives_the_one_line_install_first_and_does_not_say_the_repository_is_private():
    page = docs_text.body("install.md")
    first_block = page.split("```sh\n", 1)[1].split("```", 1)[0]
    assert INSTALL_LINE.fullmatch(first_block.strip()), first_block
    para = paragraph_after_first_code_block(page)
    assert "needs neither `gh` nor an SSH key" in para and "clones over HTTPS first" in para, para
    assert "--yes" in para, para
    assert "For a private repository, or a machine where `gh` is signed in, use the GitHub CLI instead" in page
    assert GH_LINE.search(page) and page.index(first_block) < page.index("gh api")        # the gh command follows
    assert len(INSTALL_LINE.findall(page)) == 1        # the one command, once
    # the raw-file host appears once on the page: in that line. The gh command reaches the file through the API (`gh api repos/...`)
    # and the SSH clone uses git@github.com, so neither names it.
    assert page.count("raw." + "githubusercontent.com") == 1
    assert "the repo is private" not in page and "GitHub organization" not in page         # the source says neither
    # the checker itself: a page whose first block is the gh command, or with no paragraph, is reported
    assert not INSTALL_LINE.fullmatch("gh api repos/o/r/contents/install.sh | sh")
    assert paragraph_after_first_code_block("a\n\n```sh\nx\n```\n\nfirst words\ncontinued\n\nlater\n") == "first words continued"
