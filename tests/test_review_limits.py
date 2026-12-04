# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The reviewer hands its caller's limits to every kind word for word, and a kind stops a check at a guard's refusal
instead of getting the same data another way."""
from pathlib import Path

import pytest

AGENTS = Path(__file__).resolve().parents[1] / "templates" / "agents"
KINDS = ("review-lint", "review-logic", "review-risk", "review-security", "review-tests")


def flat(name):
    return " ".join((AGENTS / f"{name}.md").read_text(encoding="utf-8").split())


def test_the_reviewer_copies_every_limit_of_its_caller_into_each_brief():
    section = flat("reviewer").split("## 3. Run the kinds")[1].split("## 4.")[0]
    assert ("Copy every prohibition and limit from your caller's brief word for word into each kind's brief, "
            "under `limits:`. They bind every kind; do not select or shorten them.") in section


@pytest.mark.parametrize("kind", KINDS)
def test_a_refusal_ends_the_check_and_the_limits_bind_the_kind(kind):
    text = flat(kind)
    assert ("A refusal by any guard, hook or permission rule ends that check: do not get the same data with another "
            "command, tool or path. Report it under `not checked:` as `not run (guard)`. The `limits:` in your brief "
            "bind you the same way.") in text
    assert "do not try another way to run it" not in text
