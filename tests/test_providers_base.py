# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The providers package: capabilities and tiers, the generic adapter, Claude delegating, the Codex and Gemini shells,
the registry and the access guard (the providers design)."""

import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from herdr_kit import compact, config, hooks, modelguard, providers, reconcile, usage
from herdr_kit.providers import base

ROOT = Path(__file__).resolve().parents[1]


def _project(agent="claude", agent_args=(), model_default=(None, None), models=None):
    proj = config.Project("api", "/work/api", ["api"], agent, list(agent_args))
    proj.model_default = model_default
    proj.models = models or {}
    return proj


def test_tier_is_computed_from_capabilities():
    assert base.tier({"run"}) == 1
    assert base.tier({"run", "statefile"}) == 2
    assert base.tier({"run", "statefile", "context", "resume"}) == 3
    assert base.tier(set(base.CAPS)) == 3
    assert base.tier({"run", "context"}) == 1          # a read without the move is still tier 1
    assert base.tier({"run", "statefile", "context"}) == 2


@pytest.mark.parametrize("kind", ["none", "aider", "opencode", "", "Claude"])
def test_the_generic_adapter_declares_run_only_for_any_kind_including_none_and_unknown(kind):
    adapter = providers.get(kind)
    assert isinstance(adapter, providers.GenericAdapter)
    assert adapter.kind == kind and adapter.declared == frozenset({"run"})
    assert providers.caps(kind) == frozenset({"run"}) and providers.tier_of(kind) == 1
    assert adapter.moves_by_handoff is False and adapter.model_flags == {}
    assert adapter.start_args(_project(kind, ["--x"]), "api") == ["--x"]
    assert adapter.model_args("m", "high") == []
    assert adapter.home({}) is None and adapter.context(Path("/h"), "s") is None and adapter.usage(Path("/h"), 0) is None
    # a positive control for the generic reads: the Claude adapter is not generic
    assert providers.get("claude").declared != adapter.declared


@pytest.mark.parametrize("case,model_default,agent_args,expected", [
    ("plain", (None, None), [], ["-n", "api"]),
    ("model-effort", ("opus", "high"), [], ["--model", "opus", "--effort", "high", "-n", "api"]),
    ("agent-args", (None, None), ["--permission-mode=plan", "--add-dir", "../shared"],
     ["--permission-mode=plan", "--add-dir", "../shared", "-n", "api"]),
])
def test_claude_start_args_equal_the_start_command_of_today(case, model_default, agent_args, expected):
    proj = _project("claude", agent_args, model_default)
    got = providers.get("claude").start_args(proj, "api")
    assert got == reconcile.agent_command(proj, "api") == expected, case


def test_claude_delegates_and_declares_everything(monkeypatch):
    adapter = providers.get("claude")
    assert adapter.declared == frozenset(base.CAPS) and providers.tier_of("claude") == 3
    assert (adapter.kind, adapter.home_var, adapter.process, adapter.default_home) == ("claude", "CLAUDE_CONFIG_DIR", "claude", "~/.claude")
    assert adapter.moves_by_handoff and adapter.pins_agent_args and adapter.has_rules and adapter.can_probe
    assert adapter.model_flags == {"model": ("--model",), "effort": ("--effort",)}
    assert adapter.model_args("opus", "high") == ["--model", "opus", "--effort", "high"]
    assert adapter.model_args("opus", None) == ["--model", "opus"] and adapter.model_args(None, None) == []

    seen = {}
    monkeypatch.setattr(compact, "transcript_ctx", lambda cdir, sid: ("ctx", cdir, sid))
    monkeypatch.setattr(usage, "profile", lambda cdir: f"profile:{cdir}")
    monkeypatch.setattr(usage, "read", lambda name: ("usage", name))
    monkeypatch.setattr(modelguard, "live_model", lambda cdir, sid: ("model", cdir, sid))
    monkeypatch.setattr(hooks, "claude_account", lambda session: ("account", session))
    monkeypatch.setattr(config, "_model_problem", lambda f, v: seen.setdefault("problem", (f, v)) and "bad")
    assert adapter.context("/c", "s1") == ("ctx", "/c", "s1")
    assert adapter.usage("/c", 0) == ("usage", "profile:/c")
    assert adapter.live_model("/c", "s1") == ("model", "/c", "s1")
    assert adapter.account("S") == ("account", "S")
    assert adapter.model_problem("model", "gpt-5") == "bad" and seen["problem"] == ("model", "gpt-5")
    assert adapter.history(Path("/c"), "/p", 0, 7) is None       # placement keeps its own Claude entry


def test_claude_reads_agree_with_the_functions_they_delegate_to(home):
    cdir = home / ".claude"
    d = cdir / "projects" / "-work-api"
    d.mkdir(parents=True)
    (d / "sid1.jsonl").write_text('{"type":"assistant","message":{"model":"claude-opus-4"},"isSidechain":false}\n')
    got = providers.get("claude").live_model(cdir, "sid1")
    assert got == modelguard.live_model(cdir, "sid1") and got is not None       # positive control: a real answer
    assert providers.get("claude").live_model(cdir, "nope") is None


@pytest.mark.parametrize("kind,var,value,expected_set,expected_unset", [
    ("codex", "CODEX_HOME", "~/elsewhere/codex", "elsewhere/codex", ".codex"),
    ("gemini", "GEMINI_CLI_HOME", "~/elsewhere", "elsewhere/.gemini", ".gemini"),
    ("claude", "CLAUDE_CONFIG_DIR", "~/elsewhere/claude", "elsewhere/claude", ".claude"),
])
def test_home_resolution(home, kind, var, value, expected_set, expected_unset):
    adapter = providers.get(kind)
    assert adapter.home_var == var
    assert adapter.home({}) == home / expected_unset
    assert adapter.home({var: ""}) == home / expected_unset
    assert adapter.home({var: value}) == home / expected_set       # `~` is the test HOME, never the real one
    assert adapter.home({var: "$HOME/x"}) == home / "x" / (".gemini" if kind == "gemini" else "")


def test_gemini_home_is_the_variable_joined_with_dot_gemini(home):
    adapter = providers.get("gemini")
    assert adapter.home({"GEMINI_CLI_HOME": str(home / "g")}) == home / "g" / ".gemini"
    assert adapter.home({}) == home / ".gemini"
    assert adapter.default_home == "~"


def test_the_codex_and_gemini_shells_declare_run_only_and_map_dash_m():
    codex, gemini = providers.get("codex"), providers.get("gemini")
    from herdr_kit.providers import codex as codex_mod
    assert codex_mod.FORMAT is None
    for adapter, process in ((codex, "codex"), (gemini, "gemini")):
        assert adapter.declared == frozenset({"run"}) and providers.tier_of(adapter.kind) == 1
        assert adapter.process == process and adapter.model_flags == {"model": ("-m", "--model")}
        assert adapter.moves_by_handoff is False and not adapter.pins_agent_args and not adapter.has_rules and not adapter.can_probe
        assert adapter.model_args("gpt-5.2", "high") == ["-m", "gpt-5.2"] and adapter.model_args(None, None) == []
        assert adapter.start_args(_project(adapter.kind, ["--sandbox", "read-only"]), "api") == ["--sandbox", "read-only"]
    assert codex.home_var == "CODEX_HOME" and codex.default_home == "~/.codex"
    # the gate: no measured format, no read capability; with one the reads are declared (positive control), still no `statefile`
    assert codex_mod.declared_for(None) == frozenset({"run"})
    measured = codex_mod.declared_for({"measured": True})
    assert {"context", "usage", "model"} <= measured and "statefile" not in measured and base.tier(measured) == 1
    assert codex.declared == codex_mod.declared_for(codex_mod.FORMAT)


def test_model_problem_of_a_provider_with_no_effort_flag():
    codex = providers.get("codex")
    assert codex.model_problem("model", "gpt-5.2") is None
    for bad in ("", "gpt 5", "a\tb", 3, None):
        assert codex.model_problem("model", bad)             # positive control: the rule does refuse
    assert "no effort" in codex.model_problem("effort", "high")
    assert providers.get("claude").model_problem("effort", "high") is None


def test_probe_reports_the_capabilities_that_are_off_with_a_reason():
    got = providers.get("codex").probe(Path("/h"))
    assert got.caps == frozenset({"run"}) and got.state == "ok" and got.missing == ()
    assert set(got.reasons) == set(base.CAPS) - {"run"}
    assert providers.get("claude").probe(Path("/h")).reasons == {}


def test_registry_returns_the_same_adapter_and_a_generic_one_for_an_unknown_kind():
    assert providers.KINDS == ("claude", "codex", "gemini")
    for kind in providers.KINDS:
        assert providers.get(kind) is providers.get(kind) and providers.get(kind).kind == kind
        assert not isinstance(providers.get(kind), providers.GenericAdapter)
    assert providers.get("opencode") is providers.get("opencode")
    assert providers.get("opencode") is not providers.get("aider")
    assert providers.get("none").declared == frozenset({"run"})


def test_pinned_reason_text():
    assert providers.pinned_reason("codex") == "pinned: codex has no state-file move"
    assert providers.pinned_reason("gemini") == "pinned: gemini has no state-file move"
    assert providers.pinned_reason("none") == "pinned: none has no state-file move"
    assert providers.pinned_reason("claude") is None


def test_configured_is_true_only_for_a_profile_with_codex_or_gemini():
    def cfg(*kinds_per_profile):
        return SimpleNamespace(profiles=[SimpleNamespace(kinds=k) for k in kinds_per_profile])
    assert providers.configured(cfg(("claude",), ("claude", "codex"))) is True
    assert providers.configured(cfg(("gemini",))) is True
    assert providers.configured(cfg(("claude",), ("claude",))) is False
    assert providers.configured(cfg()) is False
    assert providers.configured(SimpleNamespace(profiles=[SimpleNamespace()])) is False      # a profile with no `kinds` yet


def test_cli_version_is_the_first_line_cached_and_none_for_a_missing_cli(tmp_path, monkeypatch):
    exe = tmp_path / "bin" / "fakecli"
    exe.parent.mkdir()
    exe.write_text("#!/bin/sh\necho 'fakecli 1.2.3'\necho 'second line'\n")
    exe.chmod(0o755)
    monkeypatch.setenv("PATH", str(exe.parent))
    providers.cli_version.cache_clear()
    try:
        assert providers.cli_version("fakecli") == "fakecli 1.2.3"
        exe.unlink()
        assert providers.cli_version("fakecli") == "fakecli 1.2.3"           # cached: the CLI is asked once
        assert providers.cli_version("nosuchcli") is None
        slow = exe.parent / "slowcli"
        slow.write_text("#!/bin/sh\necho never\n")
        slow.chmod(0o755)

        def timeout(*a, **kw):
            raise subprocess.TimeoutExpired("slowcli", 5)
        monkeypatch.setattr(providers.subprocess, "run", timeout)
        assert providers.cli_version("slowcli") is None                       # a CLI that does not answer in time is "unknown"
    finally:
        providers.cli_version.cache_clear()


def _home_with_files(tmp_path):
    h = tmp_path / "codex-home"
    (h / "sessions" / "2026" / "11" / "29").mkdir(parents=True)
    ok = h / "sessions" / "2026" / "11" / "29" / "rollout-x.jsonl"
    ok.write_text("{}\n")
    (h / "auth.json").write_text("{}")
    (h / "config.toml").write_text("")
    (h / "sessions" / "auth.json").write_text("{}")
    (h / "sessions" / "rollout-link.jsonl").symlink_to(h / "auth.json")
    (h / "sessions" / "token-cache.jsonl").write_text("{}")
    (h / "sessions" / "login").mkdir()
    (h / "sessions" / "login" / "a.jsonl").write_text("{}")
    return h, ok


def test_guarded_open_refuses_auth_names_and_paths_outside_the_allowed_folders(tmp_path, monkeypatch):
    h, ok = _home_with_files(tmp_path)
    audit = []
    monkeypatch.setattr(base, "AUDIT", audit)
    with base.guarded_open(ok, h, ("sessions",)) as fh:                       # positive control: the guard does let a rollout through
        assert fh.read() == b"{}\n"
    assert audit == [Path(os.path.realpath(ok))]
    del audit[:]
    for bad in (h / "auth.json", h / "sessions" / "auth.json", h / "sessions" / ".." / "auth.json", h / "sessions" / "rollout-link.jsonl",
                h / "config.toml", h / "sessions" / "token-cache.jsonl", h / "sessions" / "login" / "a.jsonl",
                h.parent / "outside.jsonl", Path("/etc/hosts")):
        with pytest.raises(PermissionError):
            base.guarded_open(bad, h, ("sessions",))
        assert audit == [], bad
    with pytest.raises(PermissionError):
        base.guarded_open(ok, h, ("sessions",), "wb")                         # no adapter writes a provider's files
    with pytest.raises(PermissionError):
        base.guarded_open(ok, h, ("archived_sessions",))                      # a folder that is not allowed
    assert audit == []
    assert "auth" in tmp_path.name and base.AUTH_NAME.search(str(h))          # the home's own path is not looked at: this one holds "auth"


def test_guarded_open_without_an_audit_list_still_guards(tmp_path, monkeypatch):
    h, ok = _home_with_files(tmp_path)
    monkeypatch.setattr(base, "AUDIT", None)
    with base.guarded_open(ok, h, ("sessions",)) as fh:
        assert fh.read()
    with pytest.raises(PermissionError):
        base.guarded_open(h / "auth.json", h, ("sessions",))


def test_guarded_scan_lists_only_an_allowed_folder(tmp_path, monkeypatch):
    h, ok = _home_with_files(tmp_path)
    audit = []
    monkeypatch.setattr(base, "AUDIT", audit)
    with base.guarded_scan(h / "sessions" / "2026", h, ("sessions",)) as it:
        assert [e.name for e in it] == ["11"]                                 # positive control
    assert audit == [Path(os.path.realpath(h / "sessions" / "2026"))]
    del audit[:]
    for bad in (h, h / "sessions" / "login", h / "sessions" / ".." , h.parent):
        with pytest.raises(PermissionError):
            base.guarded_scan(bad, h, ("sessions",))
        assert audit == [], bad


def test_importing_providers_imports_no_other_herdr_kit_module():
    def code(imports):
        return f"import sys, {imports}; print('\\n'.join(sorted(m for m in sys.modules if m.split('.')[0] == 'herdr_kit')))"
    env = {**os.environ, "PYTHONPATH": str(ROOT / "lib")}
    out = subprocess.run([sys.executable, "-c", code("herdr_kit.providers")], env=env, capture_output=True, text=True, check=True).stdout.split()
    assert out == ["herdr_kit", "herdr_kit.providers", "herdr_kit.providers.base", "herdr_kit.providers.claude",
                   "herdr_kit.providers.codex", "herdr_kit.providers.gemini", "herdr_kit.providers.generic"]
    # positive control: the same probe sees a module when one is imported
    out = subprocess.run([sys.executable, "-c", code("herdr_kit.providers, herdr_kit.config")],
                         env=env, capture_output=True, text=True, check=True).stdout.split()
    assert "herdr_kit.config" in out


def test_guard_refuses_an_allowed_entry_that_matches_everything(tmp_path):
    """An empty or `.` entry has no components, so every path would start with it; `..` leaves the home."""
    h, ok = _home_with_files(tmp_path)
    for allowed in (("",), (".",), ("..",), ("sessions", ""), ("sessions/..",), (".", "sessions")):
        for target in (ok, h / "config.toml"):
            with pytest.raises(PermissionError):
                base.guarded_open(target, h, allowed)
        with pytest.raises(PermissionError):
            base.guarded_scan(h / "sessions", h, allowed)
    with base.guarded_open(ok, h, ("sessions", "archived_sessions")) as fh:       # the control: a legit entry still opens
        assert fh.read()


def test_guard_refuses_a_dotdot_in_the_spelling_of_the_path(tmp_path):
    h, ok = _home_with_files(tmp_path)
    with pytest.raises(PermissionError):
        base.guarded_open(h / "sessions" / ".." / "config.toml", h, ("sessions",))
    with pytest.raises(PermissionError):                                          # even when it comes back into the folder
        base.guarded_open(h / "sessions" / "2026" / ".." / "2026" / "11" / "29" / "rollout-x.jsonl", h, ("sessions",))
    with base.guarded_open(ok, h, ("sessions",)) as fh:                           # the control
        assert fh.read()
