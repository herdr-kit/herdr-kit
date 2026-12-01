# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""A raced two-session move in the container: `hk handoff s1 s2` with `hk open s2` fired during the start."""

import pytest


@pytest.mark.skip(reason="not runnable yet: Herdr in the container needs a stub `claude` it recognizes as an agent "
                         "(process and screen detection), and the move needs that stub to answer the prepare prompt "
                         "in a transcript and to write `RESUMED id=` from its positional argument; no such stub or "
                         "fake_herdr.py exists in tests/e2e, and the unit suite covers the move against an in-memory Herdr")
def test_a_raced_two_session_move(installed):
    """Wanted: two sessions, three agents (one work=no); `hk open s2` fired during the start -> no agent started
    twice, the sleeper has an inbox entry, the terminal-follow file is present, the run returns True."""
    installed("zsh")
