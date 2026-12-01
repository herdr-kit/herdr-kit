# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The Claude adapter: it delegates to the code that has always done the work and moves none of it. Every import of
those modules is inside the method: they import `config`, and `config` imports `providers`."""

from .base import CAPS, Adapter


class ClaudeAdapter(Adapter):
    kind = "claude"
    home_var = "CLAUDE_CONFIG_DIR"
    default_home = "~/.claude"
    process = "claude"
    declared = frozenset(CAPS)
    moves_by_handoff = pins_agent_args = has_rules = can_probe = usage_snapshots = True
    model_flags = {"model": ("--model",), "effort": ("--effort",)}

    def start_args(self, proj, display):
        from .. import config
        return [*proj.agent_args, *config.agent_model(proj, display), "-n", display]   # `-n`: the session name in Claude Code's UI and /resume

    def model_args(self, model, effort):
        return [*(["--model", model] if model else []), *(["--effort", effort] if effort else [])]

    def model_problem(self, field, value):
        from .. import config
        return config._model_problem(field, value)

    def own_model(self, model):
        return model

    def notice_variant(self):
        return "claude"

    def account(self, session):
        from .. import hooks
        return hooks.claude_account(session)

    def context(self, home, sid):
        from .. import compact
        return compact.transcript_ctx(home, sid)

    def usage(self, home, now, pool=None):
        from .. import usage
        return usage.read(usage.profile(home))

    def live_model(self, home, sid):
        from .. import modelguard
        return modelguard.live_model(home, sid)
