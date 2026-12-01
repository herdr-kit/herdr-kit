# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT
# ruff: noqa: F811  (the `env` fixture is imported, then named as an argument)

"""Doctor rows for a provider that `[compact] providers` lists and that does nothing yet (v0.66.0): one WARN row per
capability (`compact`, `statefile`, `resume`) the adapter does not declare, with the reason the adapter gives, and a
row first when the CLI is not on PATH. No row when the key is absent or lists only Claude. Warnings only: the exit code
does not change. No test runs `codex` or `gemini`: the CLI is a stub on a hermetic PATH."""
import json

from test_providers_doctor import as_agent, env, run_hk  # noqa: F401  (the fixture)

from herdr_kit import providers
from herdr_kit.providers.codex import NEEDS_MEASUREMENT, CodexAdapter

LISTED = '[compact]\nproviders = ["claude", "codex"]\n'
CAPS = ("compact", "statefile", "resume")


def inert(by):
    return {i: c for i, c in by.items() if i.startswith("provider_inert:")}


def test_the_inert_row_names_the_missing_measurement(env, capsys):
    env.tools("codex")
    env.config(LISTED)
    _, by, _ = env.report(capsys)
    rows = inert(by)
    assert set(rows) == {f"provider_inert:codex:{c}" for c in CAPS}
    for cap in CAPS:
        row = rows[f"provider_inert:codex:{cap}"]
        assert row["state"] == "warn" and NEEDS_MEASUREMENT in row["what"] and "codex" in row["what"] and cap in row["what"]
        assert "[compact] providers" in row["fix"] and "update herdr-kit" in row["fix"]


def test_a_gemini_row_carries_the_reason_the_adapter_gives(env, capsys):
    env.tools("gemini")
    env.config('[compact]\nproviders = ["claude", "gemini"]\n')
    _, by, _ = env.report(capsys)
    assert set(inert(by)) == {"provider_inert:gemini:statefile"}       # the only capability its adapter gives a reason for
    assert "planned for 0.67.0" in by["provider_inert:gemini:statefile"]["what"]


def test_no_row_without_the_key_and_no_new_row_on_a_claude_only_config(env, capsys):
    env.tools("codex")
    env.config("")
    _, absent, _ = env.report(capsys)
    env.config('[compact]\nproviders = ["claude"]\n')
    _, only_claude, _ = env.report(capsys)
    env.config('[compact]\nproviders = []\n')
    _, empty, _ = env.report(capsys)
    assert not inert(absent) and set(absent) == set(only_claude) == set(empty)
    env.config(LISTED)                                                  # the control: listing codex adds exactly the inert rows
    _, listed, _ = env.report(capsys)
    assert set(listed) - set(absent) == {f"provider_inert:codex:{c}" for c in CAPS} and set(absent) <= set(listed)


def test_a_stub_that_declares_the_capability_has_no_row(env, capsys, monkeypatch):
    class Reads(CodexAdapter):
        declared = frozenset({"run", "compact", "statefile"})           # resume stays off

    env.tools("codex")
    env.config(LISTED)
    monkeypatch.setitem(providers._ADAPTERS, "codex", Reads())
    _, by, _ = env.report(capsys)
    assert set(inert(by)) == {"provider_inert:codex:resume"}


def test_the_exit_code_is_unchanged_by_the_new_rows(env, capsys):
    env.tools("codex")
    env.config("")
    base, _, _ = env.report(capsys)
    env.config(LISTED)
    seen, by, _ = env.report(capsys)
    assert len(inert(by)) == 3
    assert seen["warnings"] == base["warnings"] + 3
    assert (seen["problems"], seen["exit_code"], seen["level"]["id"]) == (base["problems"], base["exit_code"], base["level"]["id"])
    assert all(c["state"] == "warn" for c in inert(by).values())


TWO_POOLS = '''
[compact]
providers = ["claude", "codex"]
[[pool]]
name = "work"
[[pool]]
name = "private"
[[profile]]
name = "wa"
pool = "work"
providers = ["claude"]
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_wa" }}
[[profile]]
name = "pa"
pool = "private"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_pa", CODEX_HOME = "{home}/cx" }}
[[session]]
name = "swa"
profile = "wa"
[[session]]
name = "spa"
profile = "pa"
'''


def test_the_row_is_hidden_from_an_agent_of_another_pool(env, capsys, home, monkeypatch):
    env.tools("codex")
    env.config(TWO_POOLS)
    plain, by, _ = env.report(capsys)
    assert len(inert(by)) == 3                                          # the human view: all rows
    as_agent(monkeypatch, "swa")                                        # a pool that does not use codex
    seen = json.loads(run_hk(capsys, "doctor", "--json")[1])
    assert not inert({c["id"]: c for c in seen["checks"]})
    assert seen["hidden"] >= 3
    assert (seen["problems"], seen["warnings"], seen["exit_code"]) == (plain["problems"], plain["warnings"], plain["exit_code"])
    as_agent(monkeypatch, "spa")                                        # the control: the pool that does
    seen = json.loads(run_hk(capsys, "doctor", "--json")[1])
    assert len(inert({c["id"]: c for c in seen["checks"]})) == 3


def test_no_codex_on_path_is_named_first(env, capsys):
    env.config(LISTED)                                                  # only the claude stub is on PATH
    report, by, _ = env.report(capsys)
    assert "provider_inert:codex:path" in by and "codex is not on PATH" in by["provider_inert:codex:path"]["what"]
    ids = [c["id"] for c in report["checks"] if c["id"].startswith("provider_inert:")]
    assert ids[0] == "provider_inert:codex:path" and len(ids) == 4
    env.tools("codex")                                                  # the control: on PATH, no such row
    assert "provider_inert:codex:path" not in env.report(capsys)[1]
