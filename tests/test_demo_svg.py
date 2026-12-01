# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""docs/demo/demo.svg is the demo transcript drawn as a terminal window by docs/demo/render_svg.py: the committed file is exactly
what the renderer makes of the real output of docs/demo/demo.sh, the text in it is the transcript (nothing added, nothing lost),
and the picture loads nothing and runs nothing."""

import importlib.util
import re
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from test_readme_landing import demo_output, text as readme_text

ROOT = Path(__file__).resolve().parents[1]
RENDERER = ROOT / "docs" / "demo" / "render_svg.py"
SVG = ROOT / "docs" / "demo" / "demo.svg"
NS = {"s": "http://www.w3.org/2000/svg"}


def load_renderer():
    spec = importlib.util.spec_from_file_location("render_svg_under_test", RENDERER)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


R = load_renderer()


@pytest.fixture(scope="module")
def transcript(tmp_path_factory) -> str:
    """The real output of the demo script, the way the README test runs it (a PATH of symlinks to the few tools it needs)."""
    return demo_output(tmp_path_factory.mktemp("svg-demo"))


def rebuilt(svg: str) -> str:
    """The transcript that an SVG of the renderer holds: the text of each `<text>` of the lines, with every continuation joined to
    the line it continues (its hanging indent removed). Read with an XML parser, not with the renderer's own code."""
    root = ET.fromstring(svg)
    lines = []
    for node in root.findall("s:text", NS):
        if node.get("class") not in ("out", "prompt"):
            continue
        pieces = list(node)
        assert pieces, "a text line without a tspan"
        assert pieces[0].get("class") is None, "the first tspan of a line is not a continuation"
        line = pieces[0].text or ""
        for piece in pieces[1:]:
            assert piece.get("class") == "cont", "a later tspan is not marked as a continuation"
            assert (piece.text or "").startswith(" " * R.INDENT)
            line += (piece.text or "")[R.INDENT:]
        lines.append(line)
    return "".join(line + "\n" for line in lines)


def forbidden(svg: str) -> list[str]:
    """What a picture must not hold: a script, a link, a URL other than the SVG namespace, an external resource."""
    found = []
    if re.search(r"<\s*script", svg, re.I):
        found.append("script")
    if re.search(r"\bhref\s*=", svg, re.I):
        found.append("href")
    urls = [u for u in re.findall(r"https?://[^\s\"'<>)]*", svg) if u != "http://www.w3.org/2000/svg"]
    if urls:
        found.append(f"url {urls}")
    if re.search(r"\bon[a-z]+\s*=", svg, re.I):
        found.append("event handler")
    if re.search(r"<\s*(image|foreignObject|use|a)\b|@import|url\(", svg, re.I):
        found.append("external resource")
    return found


# --- the committed file is the renderer's output ---------------------------------------------------------------------------

def test_the_committed_svg_is_what_the_renderer_makes_of_the_real_demo_output(transcript):
    assert SVG.read_text(encoding="utf-8") == R.render(transcript)


def test_the_renderer_run_as_a_command_gives_the_same_bytes_from_stdin_and_from_the_demo(transcript):
    run = [sys.executable, "-B", str(RENDERER)]
    piped = subprocess.run([*run, "-"], input=transcript, capture_output=True, text=True, timeout=120, check=False)
    assert piped.returncode == 0 and piped.stderr == "", piped.stderr
    assert piped.stdout == SVG.read_text(encoding="utf-8")
    ran = subprocess.run(run, capture_output=True, text=True, timeout=120, check=False)       # runs sh docs/demo/demo.sh itself
    assert ran.returncode == 0 and ran.stderr == "", ran.stderr
    assert ran.stdout == piped.stdout
    bad = subprocess.run([*run, "--nope"], capture_output=True, text=True, timeout=60, check=False)
    assert bad.returncode == 2 and "usage" in bad.stderr


def test_the_text_in_the_picture_is_the_demo_output(transcript):
    assert rebuilt(SVG.read_text(encoding="utf-8")) == transcript
    # the long line of the demo is wrapped, so the check covers a continuation
    assert 'class="cont"' in SVG.read_text(encoding="utf-8")


def test_a_changed_character_changes_the_picture_and_the_checks_report_it(transcript):
    changed = transcript.replace("PR 12 merged", "PR 13 merged", 1)
    assert changed != transcript
    svg = SVG.read_text(encoding="utf-8")
    assert R.render(changed) != svg                           # the equality check above would fail
    assert rebuilt(R.render(changed)) == changed != rebuilt(svg)   # and so would the text check, on the committed picture
    assert rebuilt(svg.replace("PR 12", "PR 13")) != transcript


def test_the_same_transcript_gives_the_same_bytes_and_a_fixed_width(transcript):
    assert R.render(transcript) == R.render(transcript)
    widths = {re.search(r' width="(\d+)"', R.render(t)).group(1) for t in (transcript, "x\n", "y" * 5000 + "\n", "")}
    assert widths == {str(R.WIDTH)}


# --- the shape of the picture -----------------------------------------------------------------------------------------------

def test_the_picture_is_a_dark_terminal_window_with_a_title_and_a_description():
    svg = SVG.read_text(encoding="utf-8")
    root = ET.fromstring(svg)
    assert root.tag == "{http://www.w3.org/2000/svg}svg" and root.get("width") == str(R.WIDTH)
    assert root.findall("s:title", NS)[0].text and root.findall("s:desc", NS)[0].text
    assert root.get("role") == "img" and root.get("aria-labelledby") == "title desc"
    assert len(root.findall("s:circle", NS)) == 3                          # the three dots of the title bar
    assert root.findall("s:rect", NS) and root.findall("s:path", NS)       # the window and its bar
    assert "monospace" in svg and "#0d1117" in svg                         # a monospace face on a dark window
    assert svg.count('xml:space="preserve"') == len(rebuilt(svg).splitlines())
    assert svg.startswith('<?xml version="1.0" encoding="UTF-8"?>\n<!--\nSPDX-FileCopyrightText: 2026 ')
    assert "License-Identifier: MIT" in svg.split("-->", 1)[0]       # (the full tag is not spelled here: reuse would read it)
    assert svg.endswith("</svg>\n") and "\t" not in svg


def test_prompt_lines_have_their_own_class_and_the_others_do_not(transcript):
    root = ET.fromstring(R.render(transcript))
    kinds = {"".join(n.itertext()): n.get("class") for n in root.findall("s:text", NS) if n.get("class") in ("out", "prompt")}
    typed = [line for line in transcript.splitlines() if line.startswith("$ ")]
    assert len(typed) == 5
    assert all(kinds[line] == "prompt" for line in typed)
    assert all(kind == "out" for line, kind in kinds.items() if not line.startswith("$ "))


def test_markup_characters_are_escaped(transcript):
    svg = R.render('$ a "q" & <b>\n')
    assert "&amp;" in svg and "&lt;b&gt;" in svg and "<b>" not in svg
    assert rebuilt(svg) == '$ a "q" & <b>\n'
    assert "<id>" not in R.render(transcript) and "&lt;id&gt;" in R.render(transcript)


@pytest.mark.parametrize("line", [
    "short",
    "",
    "  indented " + "word " * 60,
    "a " * 120,
    "x" * 350,                                  # no space to break at: cut at the column
    ("y" * 150) + " tail",
    "z" * 99 + " " + "w" * 99,
    "end with spaces" + " " * 130,
])
def test_a_wrapped_line_is_rebuilt_exactly_and_no_visual_line_is_longer_than_the_column(line):
    parts = R.wrap(line)
    assert all(len(p) <= R.COLS for p in parts), [len(p) for p in parts]
    assert parts[0] == line[:len(parts[0])]
    assert "".join([parts[0], *(p[R.INDENT:] for p in parts[1:])]) == line
    assert all(p.startswith(" " * R.INDENT) for p in parts[1:])
    assert rebuilt(R.render(line + "\n")) == line + "\n"


def test_a_line_that_fits_is_not_wrapped_and_a_long_one_is():
    assert R.wrap("a" * R.COLS) == ["a" * R.COLS]
    assert len(R.wrap("a" * (R.COLS + 1))) == 2
    assert 'class="cont"' not in R.render("a" * R.COLS + "\n") and 'class="cont"' in R.render("a" * (R.COLS + 1) + "\n")


# --- nothing is loaded or run -----------------------------------------------------------------------------------------------

def test_the_picture_loads_nothing_and_runs_nothing(transcript):
    assert forbidden(SVG.read_text(encoding="utf-8")) == []
    assert forbidden(R.render(transcript)) == []
    # positive controls: each kind of thing is seen
    base = SVG.read_text(encoding="utf-8")
    assert forbidden(base.replace("</svg>", "<script>1</script></svg>")) == ["script"]
    assert forbidden(base.replace("</svg>", '<a href="x"><text>y</text></a></svg>')) == ["href", "external resource"]
    assert forbidden(base.replace("</svg>", '<image xlink:href="https://example.org/a.png"/></svg>')) == [
        "href", "url ['https://example.org/a.png']", "external resource"]
    assert forbidden(base.replace("<rect", '<rect onload="x()"', 1)) == ["event handler"]
    assert forbidden(base.replace("</style>", "@import 'x';</style>")) == ["external resource"]


def test_the_renderer_uses_only_the_standard_library_and_a_license_header():
    source = RENDERER.read_text(encoding="utf-8")
    assert "License-Identifier: MIT" in source.split('"""', 1)[0]
    imports = set(re.findall(r"^(?:from|import) ([a-z_]+)", source, re.M))
    assert imports <= {"subprocess", "sys", "pathlib", "xml"}, imports


# --- the README shows the picture -------------------------------------------------------------------------------------------

def test_the_readme_shows_the_picture_with_alt_text_and_keeps_the_text_form_below_it():
    lines = readme_text().splitlines()
    image = [n for n, line in enumerate(lines) if "docs/demo/demo.svg" in line]
    assert len(image) == 1, image
    m = re.fullmatch(r"!\[([^\]]{20,})\]\(docs/demo/demo\.svg\)", lines[image[0]])
    assert m, lines[image[0]]
    assert "terminal" in m.group(1).lower()
    summary = lines.index("<details><summary>The same output as text</summary>")
    begin, end = lines.index("<!-- demo:begin -->"), lines.index("<!-- demo:end -->")
    closing = lines.index("</details>")
    assert image[0] < summary < begin < end < closing
    assert (ROOT / "docs" / "demo" / "demo.svg").is_file()
