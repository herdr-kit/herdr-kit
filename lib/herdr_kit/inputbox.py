# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""What the input box of a Claude Code pane holds, read from the pane's ANSI screen. `herdr agent prompt` types into
that box and presses Enter, so a prompt sent over unsent text submits both as one message."""
import re

SGR = re.compile(r"\x1b\[([0-9;]*)m")
RULE = "─" * 8             # the lines above and below the box (the upper one may end with the agent's name)
PROMPT, SHELL = "❯", "!"   # the box starts with one of these; `!` is the shell mode
# The footer of a dialog that stands where the box was, in lower case: Claude Code 2.1.341 writes the key hints of
# dialogs in lower case ("enter to confirm · esc to close"), older versions capitalise them. Matched without case.
DIALOG = ("esc to cancel", "enter to confirm", "esc to close")
DIALOG_LINES = 12
HELD = ("draft", "menu")        # states in which nothing may be typed


def _cells(line):
    """[(character, dim, inverse)] of one ANSI line."""
    out, dim, inverse, i = [], False, False, 0
    line = line.rstrip("\r")
    while i < len(line):
        m = SGR.match(line, i)
        if not m:
            out.append((line[i], dim, inverse))
            i += 1
            continue
        codes, j = [c or "0" for c in m.group(1).split(";")], 0
        while j < len(codes):
            code = codes[j]
            if code in ("38", "48"):        # a colour: `38;2;r;g;b` or `38;5;n`, whose numbers are not attributes
                j += 5 if codes[j + 1:j + 2] == ["2"] else 3
                continue
            if code in ("0", "22"):
                dim = False
            if code in ("0", "27"):
                inverse = False
            dim = dim or code == "2"
            inverse = inverse or code == "7"
            j += 1
        i = m.end()
    return out


def _rules(lines):
    return [i for i, line in enumerate(lines) if SGR.sub("", line).strip().startswith(RULE)]


def _dialog(lines):
    text = SGR.sub("", "\n".join(lines)).lower()
    return any(mark in text for mark in DIALOG)


def state(screen):
    """"empty", "draft" (unsent text, or the shell mode, where a prompt would run as a command), "menu" (a dialog
    instead of the box, or below an old one) or "unknown" (no Claude Code box: another agent, a shell, a layout this
    does not know). Dim text is a placeholder or a suggestion, not the operator's."""
    lines = screen.split("\n")
    rules = _rules(lines)
    for top, bottom in zip(reversed(rules[:-1]), reversed(rules[1:]), strict=True):
        box = [_cells(line) for line in lines[top + 1:bottom]]
        if not box or not box[0] or box[0][0][0] not in (PROMPT, SHELL):
            continue
        if _dialog(lines[bottom + 1:]):         # the box scrolled up with the transcript, a dialog stands below it
            return "menu"
        if box[0][0][0] == SHELL:
            return "draft"
        rest = box[0][1:] + [cell for line in box[1:] for cell in line]
        typed = [inverse for char, dim, inverse in rest if not dim and not char.isspace()]
        placeholder = any(dim and not char.isspace() for char, dim, _ in rest)
        if not typed or (placeholder and all(typed)):       # all inverse beside dim text: the cursor on a placeholder
            return "empty"
        return "draft"
    return "menu" if _dialog(lines[-DIALOG_LINES:]) else "unknown"


def cut(screen):
    """Whether the read may start inside a box taller than itself: one rule only, in the last DIALOG_LINES lines,
    with text above it (the bottom of a long draft). A deeper read shows the whole box."""
    lines = screen.split("\n")
    rules = _rules(lines)
    return (len(rules) == 1 and rules[0] >= len(lines) - DIALOG_LINES
            and any(SGR.sub("", line).strip() for line in lines[:rules[0]]))
