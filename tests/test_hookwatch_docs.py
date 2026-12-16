# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The hook timeout watch is documented where its users look."""
from pathlib import Path

from herdr_kit import config

ROOT = Path(__file__).resolve().parents[1]
LOG_ACTIONS = ("hook_timeout", "hook_load", "hook_alarm", "hook_alarm_blocked", "hook_alarm_wall", "hook_watch_error")


def section():
    text = (ROOT / "docs" / "reference" / "watches-and-watchdogs.md").read_text(encoding="utf-8")
    start = text.index("## Hook timeouts")
    nxt = text.find("\n## ", start + 1)
    return text[start:nxt if nxt > 0 else None]


def test_the_reference_page_names_every_key_and_log_action():
    text = section()
    for key in config.hook_watch_defaults():
        assert f"{key} = " in text, key
    for action in LOG_ACTIONS:
        assert f"`{action}`" in text, action
    for needle in ("[wake:ALARM]", "hook-watch.json", "load-history.ndjson", "baseline", "pool wall", "no tool input"):
        assert needle in text, needle
