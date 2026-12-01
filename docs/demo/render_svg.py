#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Render the transcript of docs/demo/demo.sh as a terminal window, in SVG.

    python3 docs/demo/render_svg.py > docs/demo/demo.svg      # runs `sh docs/demo/demo.sh` and draws its output
    sh docs/demo/demo.sh | python3 docs/demo/render_svg.py -  # draws a transcript read from standard input

The picture is text: one `<text xml:space="preserve">` per line of the transcript, so it can be read, searched and
diffed. Nothing in it depends on the time or the machine (no timestamp, no random id), so the same transcript always gives
the same bytes, and the width of the canvas is fixed whatever the text says. A line longer than COLS characters is wrapped
after a space (a word longer than that is cut), and each continuation is a `<tspan class="cont">` that starts with INDENT spaces:
removing the marker and the indent gives the original line back, which is what tests/test_demo_svg.py checks.
No font, image, script or link is loaded.

Standard library only."""

import subprocess
import sys
from pathlib import Path
from xml.sax.saxutils import escape

WIDTH = 900          # the canvas never depends on the text
PAD = 24
BAR = 36             # height of the title bar
FONT = 14
LINE = 20            # distance between two lines of text
COLS = 92            # the longest visual line, in characters (92 columns of a 0.6 em face are 773 px of the 852 px that remain).
                     # The break points of the long inbox line stay put only while the project name has 9 to 21 characters; a
                     # renamed export outside that range regenerates the picture: python3 docs/demo/render_svg.py > docs/demo/demo.svg
INDENT = 2           # hanging indent of a continuation line

TITLE = "A terminal session with herdr-kit: add a project, list it, send a message and read it"
DESC = ("The output of the demo script, run in a throwaway home with no Herdr and no network: hk add, hk projects, "
        "hk inbox send, hk inbox list and hk inbox read.")

SPDX = """<!--
SPDX-FileCopyrightText: 2026 Bogumił Wrona
SPDX-License-Identifier: MIT
-->"""

STYLE = """\
text{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,"DejaVu Sans Mono","Liberation Mono",monospace;font-size:14px}
.window{fill:#0d1117;stroke:#30363d}
.bar{fill:#161b22}
.name{fill:#8b949e;text-anchor:middle}
.out{fill:#c9d1d9}
.prompt{fill:#7ee787}"""


def wrap(line: str) -> list[str]:
    """The visual lines of one transcript line: the first segment is as it is, each later one starts with INDENT spaces."""
    parts: list[str] = []
    rest, room = line, COLS
    while len(rest) > room:
        cut = rest.rfind(" ", 0, room)        # a segment ends after the space at `cut`
        take = cut + 1 if cut > 0 and rest[:cut].strip() else room
        parts.append(rest[:take])
        rest, room = rest[take:], COLS - INDENT
    parts.append(rest)
    return [parts[0], *(" " * INDENT + part for part in parts[1:])]


def render(transcript: str) -> str:
    """The SVG text (ending in one newline) of a transcript."""
    wrapped = [wrap(line) for line in transcript.splitlines()]
    visual = sum(len(w) for w in wrapped)
    height = BAR + PAD + visual * LINE + PAD // 2
    out = [
        '<?xml version="1.0" encoding="UTF-8"?>',
        SPDX,
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{WIDTH}" height="{height}" viewBox="0 0 {WIDTH} {height}" '
        'role="img" aria-labelledby="title desc">',
        f'<title id="title">{escape(TITLE)}</title>',
        f'<desc id="desc">{escape(DESC)}</desc>',
        f"<style>\n{STYLE}\n</style>",
        f'<rect class="window" x="0.5" y="0.5" width="{WIDTH - 1}" height="{height - 1}" rx="10"/>',
        f'<path class="bar" d="M1 {BAR} V11 A10 10 0 0 1 11 1 H{WIDTH - 11} A10 10 0 0 1 {WIDTH - 1} 11 V{BAR} Z"/>',
        '<circle cx="22" cy="18" r="6" fill="#ff5f56"/>',
        '<circle cx="42" cy="18" r="6" fill="#ffbd2e"/>',
        '<circle cx="62" cy="18" r="6" fill="#27c93f"/>',
        f'<text class="name" x="{WIDTH // 2}" y="23">sh docs/demo/demo.sh</text>',
    ]
    y = BAR + PAD + FONT - 4
    for lines in wrapped:
        kind = "prompt" if lines[0].startswith("$ ") else "out"
        first = f"<tspan>{escape(lines[0])}</tspan>"
        more = "".join(f'<tspan class="cont" x="{PAD}" dy="{LINE}">{escape(text)}</tspan>' for text in lines[1:])
        out.append(f'<text class="{kind}" xml:space="preserve" x="{PAD}" y="{y}">{first}{more}</text>')
        y += LINE * len(lines)
    out.append("</svg>")
    return "\n".join(out) + "\n"


def demo_transcript() -> str:
    """The output of docs/demo/demo.sh, which sits next to this file."""
    script = Path(__file__).resolve().with_name("demo.sh")
    done = subprocess.run(["sh", str(script)], capture_output=True, text=True, check=False)
    if done.returncode != 0:
        sys.stderr.write(done.stderr)
        raise SystemExit(f"render_svg: {script.name} failed with exit code {done.returncode}")
    return done.stdout


def main(argv: list[str]) -> int:
    if argv not in ([], ["-"]):
        sys.stderr.write("usage: render_svg.py [-]   (no argument: run demo.sh; -: read the transcript on standard input)\n")
        return 2
    transcript = sys.stdin.read() if argv == ["-"] else demo_transcript()
    sys.stdout.write(render(transcript))
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
