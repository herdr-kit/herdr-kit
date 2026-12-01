# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The adapter seams of v0.66.0: `answers`, `resume_argv`, `notice_variant`, `off_reasons` and the strict READY reader.
Every default says "unknown"; no caller exists in this release."""
import os
import subprocess
import sys
from pathlib import Path

import pytest

from herdr_kit import config, providers
from herdr_kit.providers import base, codex

ROOT = Path(__file__).resolve().parents[1]
ADAPTERS = [providers.get(k) for k in ("claude", "codex", "gemini")] + [providers.get("sandbox-kind")]


# --- the strict READY reader (Review Focus 1) ---------------------------------------------------------------------------

def test_strict_ready_refuses_the_echoed_notice_and_takes_a_real_answer():
    echoed = "Reply with the line\nREADY-FOR-HANDOFF id=hk-1 work=<yes|no>\nwhen you are done."
    assert providers.strict_ready(echoed, "hk-1", "HANDOFF") is None
    real = providers.strict_ready("done.\nREADY-FOR-HANDOFF id=hk-1 work=yes\n", "hk-1", "HANDOFF")
    assert real is not None and real.group("work") == "yes"
    assert providers.strict_ready("READY-FOR-HANDOFF id=hk-1 work=no  ", "hk-1", "HANDOFF").group("work") == "no"
    # a state file is an absolute path, never a placeholder or a relative one
    ok = providers.strict_ready("READY-FOR-RESTART id=r7 state=/home/user/notes/state.md", "r7", "RESTART")
    assert ok is not None and ok.group("state") == "/home/user/notes/state.md"
    assert providers.strict_ready("READY-FOR-RESTART id=r7 state=relative.md", "r7", "RESTART") is None
    assert providers.strict_ready("READY-FOR-RESTART id=r7 state=<full path of the state file>", "r7", "RESTART") is None
    mode = providers.strict_ready("READY-FOR-COMPACT id=c1 mode=compact state=/home/user/notes/state.md", "c1", "COMPACT")
    assert mode is not None and mode.group("mode") == "compact"
    assert providers.strict_ready("READY-FOR-COMPACT id=c1 mode=<clear|compact> state=/x", "c1", "COMPACT") is None
    assert providers.strict_ready("READY-FOR-COMPACT id=c1 mode=maybe state=/x", "c1", "COMPACT") is None
    # the wrong id (also one that only starts like the right one), the wrong kind, trailing words, no text at all
    assert providers.strict_ready("READY-FOR-HANDOFF id=hk-2 work=yes", "hk-1", "HANDOFF") is None
    assert providers.strict_ready("READY-FOR-HANDOFF id=hk-10 work=yes", "hk-1", "HANDOFF") is None
    assert providers.strict_ready("READY-FOR-RESTART id=hk-1 work=yes", "hk-1", "HANDOFF") is None
    assert providers.strict_ready("READY-FOR-HANDOFF id=hk-1 work=yes and more", "hk-1", "HANDOFF") is None
    assert providers.strict_ready("", "hk-1", "HANDOFF") is None
    assert providers.strict_ready("READY-FOR-HANDOFF id= work=yes", "", "HANDOFF") is None
    with pytest.raises(ValueError):
        providers.strict_ready("READY-FOR-NOTHING id=x", "x", "NOTHING")


def test_strict_ready_requires_the_fields_of_its_kind():
    # positive controls: the full line of each kind matches
    assert providers.strict_ready("READY-FOR-HANDOFF id=hk-1 work=yes", "hk-1", "HANDOFF") is not None
    assert providers.strict_ready("READY-FOR-RESTART id=hk-1 state=/x", "hk-1", "RESTART") is not None
    assert providers.strict_ready("READY-FOR-COMPACT id=hk-1 mode=clear state=/x", "hk-1", "COMPACT") is not None
    # a bare line, or one with a field missing, is no answer
    assert providers.strict_ready("READY-FOR-HANDOFF id=hk-1", "hk-1", "HANDOFF") is None
    assert providers.strict_ready("READY-FOR-RESTART id=hk-1", "hk-1", "RESTART") is None
    assert providers.strict_ready("READY-FOR-COMPACT id=hk-1", "hk-1", "COMPACT") is None
    assert providers.strict_ready("READY-FOR-COMPACT id=hk-1 mode=clear", "hk-1", "COMPACT") is None
    assert providers.strict_ready("READY-FOR-COMPACT id=hk-1 state=/x", "hk-1", "COMPACT") is None
    # a field of another kind does not stand in for the required one
    assert providers.strict_ready("READY-FOR-HANDOFF id=hk-1 state=/x", "hk-1", "HANDOFF") is None
    assert providers.strict_ready("READY-FOR-RESTART id=hk-1 work=yes", "hk-1", "RESTART") is None


def test_strict_ready_tolerates_crlf_and_enforces_field_order():
    assert providers.strict_ready("READY-FOR-HANDOFF id=hk-1 work=yes\r\n", "hk-1", "HANDOFF").group("work") == "yes"
    assert providers.strict_ready("done\r\nREADY-FOR-RESTART id=hk-1 state=/x\r\nmore", "hk-1", "RESTART").group("state") == "/x"
    both = providers.strict_ready("READY-FOR-COMPACT id=hk-1 mode=compact state=/x", "hk-1", "COMPACT")
    assert both is not None and (both.group("mode"), both.group("state")) == ("compact", "/x")
    assert providers.strict_ready("READY-FOR-COMPACT id=hk-1 state=/x mode=clear", "hk-1", "COMPACT") is None


def test_strict_ready_finds_the_real_answer_after_an_echoed_notice_and_rejects_a_lowercase_kind():
    text = ("Reply with:\nREADY-FOR-HANDOFF id=hk-1 work=<yes|no>\n(work=yes when ...)\n"
            "---\nstate written.\nREADY-FOR-HANDOFF id=hk-1 work=no\n")
    assert providers.strict_ready(text, "hk-1", "HANDOFF").group("work") == "no"
    assert providers.strict_ready(text.split("---")[0], "hk-1", "HANDOFF") is None            # the echo alone: no answer
    with pytest.raises(ValueError):
        providers.strict_ready("READY-FOR-HANDOFF id=hk-1 work=yes", "hk-1", "handoff")
    assert providers.strict_ready("READY-FOR-HANDOFF id=hk-1 work=yes", "hk-1", "HANDOFF") is not None      # positive control


# --- answers ------------------------------------------------------------------------------------------------------------

def test_answers_default_is_none_and_no_adapter_reads_a_rollout(tmp_path, monkeypatch):
    home = tmp_path / "home"
    (home / "sessions").mkdir(parents=True)
    (home / "sessions" / "rollout-1.jsonl").write_text('{"type": "message"}\n')
    audit = []
    monkeypatch.setattr(base, "AUDIT", audit)
    assert codex.FORMAT is None
    for adapter in ADAPTERS:
        assert adapter.answers(home, "sid-1", 0.0) is None, adapter.kind
        assert adapter.answers(home, None, 0.0) is None, adapter.kind
    assert audit == []
    with base.guarded_open(home / "sessions" / "rollout-1.jsonl", home, ("sessions",)):      # positive control: the audit sees a read
        pass
    assert audit == [Path(os.path.realpath(home / "sessions" / "rollout-1.jsonl"))]


def test_a_kind_with_no_adapter_has_no_resume_and_no_answers(tmp_path):
    proj = config.Project("sandbox", "/home/user/sandbox", ["reviewer"], "sandbox-kind", ["--sandbox", "read-only"])
    adapter = providers.get("sandbox-kind")
    assert isinstance(adapter, providers.GenericAdapter)
    assert adapter.resume_argv(proj, "reviewer", "sid-1") is None
    assert adapter.answers(tmp_path, "sid-1", 0.0) is None
    assert adapter.off_reasons == {}
    for kind in ("claude", "gemini"):                        # no adapter overrides the seam in this release
        assert providers.get(kind).resume_argv(proj, "reviewer", "sid-1") is None


# --- resume_argv --------------------------------------------------------------------------------------------------------

def test_codex_resume_argv_is_the_form_the_help_shows():
    proj = config.Project("sandbox", "/home/user/sandbox", ["reviewer", "api-main"], "codex", ["--sandbox", "read-only"])
    proj.models = {"reviewer": ("m1", None)}
    adapter = providers.get("codex")
    assert adapter.resume_argv(proj, "reviewer", "sid-1") == ["resume", "sid-1", "-m", "m1", "--sandbox", "read-only"]
    assert adapter.resume_argv(proj, "api-main", "sid-2") == ["resume", "sid-2", "--sandbox", "read-only"]      # no model: no -m
    proj.model_default = ("m2", None)                                                                         # the project's own pair
    assert adapter.resume_argv(proj, "api-main", "sid-2") == ["resume", "sid-2", "-m", "m2", "--sandbox", "read-only"]
    assert adapter.resume_argv(proj, "reviewer", "sid-1")[:4] == ["resume", "sid-1", "-m", "m1"]               # a pair of its own wins
    assert adapter.resume_argv(proj, "reviewer", None) is None                                                # no session id: cannot resume
    assert adapter.resume_argv(proj, "reviewer", "") is None
    # the same model arguments as the start line takes
    assert adapter.start_args(proj, "reviewer") == ["-m", "m1", "--sandbox", "read-only"]


def test_gemini_has_no_resume_argv():
    """Gemini starts with `-m` but cannot resume: no adapter gives it a resume line, with or without a session id."""
    proj = config.Project("tool", "/home/user/tool", ["scout"], "gemini", ["--sandbox"])
    proj.models = {"scout": ("g1", None)}
    adapter = providers.get("gemini")
    assert adapter.start_args(proj, "scout") == ["-m", "g1", "--sandbox"]                 # positive control: it starts
    assert adapter.resume_argv(proj, "scout", "sid") is None
    assert adapter.resume_argv(proj, "scout", "") is None and adapter.resume_argv(proj, "scout", None) is None


# --- notice_variant and off_reasons --------------------------------------------------------------------------------------

def test_notice_variant_by_adapter():
    assert providers.get("claude").notice_variant() == "claude"
    for kind in ("codex", "gemini", "sandbox-kind", "none"):
        assert providers.get(kind).notice_variant() == "generic", kind


def test_codex_declares_nothing_beyond_run_and_says_why():
    adapter = providers.get("codex")
    assert adapter.declared == frozenset({"run"}) and providers.tier_of("codex") == 1
    why = "needs a measurement on a logged-in Codex (not available)"
    assert codex.NEEDS_MEASUREMENT == why
    assert adapter.off_reasons == {"compact": why, "statefile": why, "resume": why}
    assert not set(adapter.off_reasons) & adapter.declared                  # a reason only for what is off
    assert providers.get("gemini").off_reasons == {"statefile": "planned for 0.67.0"}
    assert not set(providers.get("gemini").off_reasons) & providers.get("gemini").declared
    assert providers.get("claude").off_reasons == {} and providers.get("sandbox-kind").off_reasons == {}
    assert base.Adapter.off_reasons == {}


def test_importing_providers_imports_no_other_herdr_kit_module():
    def code(imports):
        return f"import sys, {imports}; print('\\n'.join(sorted(m for m in sys.modules if m.split('.')[0] == 'herdr_kit')))"
    env = {**os.environ, "PYTHONPATH": str(ROOT / "lib")}
    out = subprocess.run([sys.executable, "-c", code("herdr_kit.providers")], env=env, capture_output=True, text=True, check=True).stdout.split()
    assert out == ["herdr_kit", "herdr_kit.providers", "herdr_kit.providers.base", "herdr_kit.providers.claude",
                   "herdr_kit.providers.codex", "herdr_kit.providers.gemini", "herdr_kit.providers.generic"]
    out = subprocess.run([sys.executable, "-c", code("herdr_kit.providers, herdr_kit.config")],
                         env=env, capture_output=True, text=True, check=True).stdout.split()      # positive control
    assert "herdr_kit.config" in out
