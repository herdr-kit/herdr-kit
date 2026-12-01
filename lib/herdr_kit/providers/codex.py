# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The Codex adapter. Its reads wait for a measured conversation format: `FORMAT` is None until one is, and while it is
None the adapter declares `run` only (a capability that cannot be shown is off). Nothing moves a Codex agent in this
release, so it declares no `statefile` and is tier 1."""

from .base import Adapter

NEEDS_MEASUREMENT = "needs a measurement on a logged-in Codex (not available)"
FORMAT = None     # the measured rollout format; set only from a spike of the installed CLI


def declared_for(fmt):
    """The capabilities Codex declares for a measured format `fmt` (None: none measured, so `run` only)."""
    return frozenset({"run"}) if fmt is None else frozenset({"run", "context", "usage", "model"})


class CodexAdapter(Adapter):
    kind = "codex"
    home_var = "CODEX_HOME"
    default_home = "~/.codex"
    process = "codex"
    declared = declared_for(FORMAT)
    model_flags = {"model": ("-m", "--model")}
    off_reasons = {c: NEEDS_MEASUREMENT for c in ("compact", "statefile", "resume")}

    def resume_argv(self, proj, display, sid):
        """`codex resume <sid> [-m <model>] [agent_args]`, the form `codex resume --help` shows; the model is the one
        the project's own `models` give this agent, as the start line takes it. None without a session id (cannot resume)."""
        if not sid:
            return None
        from .. import config
        return ["resume", sid, *config.agent_model(proj, display), *proj.agent_args]

    def model_args(self, model, effort):
        return ["-m", model] if model else []
