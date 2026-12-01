# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT
# ruff: noqa: F811  (the `env` fixture is imported, then named as an argument)

"""The daemon walks an agent only when `providers.acts` opens `compact` for its kind (0.66.2)."""
import subprocess
import sys
from pathlib import Path

import pytest
from fakes.compact_env import T0, env  # noqa: F401  (the fixture)
from test_providers0660_golden import prompt_calls, run

from herdr_kit import providers


@pytest.fixture
def codex_declares_compact(monkeypatch):
    # patch the class: a patch on the instance is restored as an instance attribute and shadows later class patches
    monkeypatch.setattr(type(providers.get("codex")), "declared", frozenset({"run", "compact"}))


def with_codex_agent(env, **compact_keys):
    cfg = env.config(**compact_keys)
    env.agent(status="idle", ctx=350_000)
    state = env.fake.state()
    state["sessions"]["s1"]["agents"].append({"name": "sandbox", "agent": "codex", "pane_id": "w1:p2", "workspace_id": "w1",
                                              "agent_status": "idle", "state_change_seq": 1, "focused": False,
                                              "agent_session": {"value": "sid-codex"}})
    env.fake.set(state)
    return cfg


def walked(rows):
    return {r["agent"] for r in rows if isinstance(r, dict) and "agent" in r}


def test_an_unlisted_kind_that_declares_compact_is_not_walked(env, home, codex_declares_compact):
    cfg = with_codex_agent(env)                                                  # `[compact] providers` absent
    assert providers.enabled(cfg, "codex") is False and providers.caps("codex") >= {"compact"}
    rows = run(cfg, T0) + run(cfg, T0 + 61)
    assert rows and walked(rows) == {"reviewer"}                                # positive control: the Claude agent has rows
    assert {c[1][2] for c in prompt_calls(env)} == {"reviewer"}                 # no prompt reaches the Codex pane


def test_a_listed_kind_that_declares_compact_is_walked(env, home, codex_declares_compact):
    cfg = with_codex_agent(env, providers=["claude", "codex"])
    rows = run(cfg, T0) + run(cfg, T0 + 61)
    assert walked(rows) == {"reviewer", "sandbox"}


def test_the_claude_rows_are_what_0_66_1_gave():
    tests = Path(__file__).parent
    done = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                           str(tests / "test_providers0660_golden.py")], capture_output=True, text=True, cwd=tests.parent)
    assert done.returncode == 0, done.stdout[-2000:]
