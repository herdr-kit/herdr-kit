# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The Gemini adapter: its folder, its model flag and `run`. A first prompt (`-i`) and the state-file move come later."""

from .base import Adapter


class GeminiAdapter(Adapter):
    kind = "gemini"
    home_var = "GEMINI_CLI_HOME"
    default_home = "~"          # Gemini keeps its state in `.gemini` under the folder the variable names
    process = "gemini"
    declared = frozenset({"run"})
    model_flags = {"model": ("-m", "--model")}
    off_reasons = {"statefile": "planned for 0.67.0"}

    def home(self, env):
        return super().home(env) / ".gemini"

    def model_args(self, model, effort):
        return ["-m", model] if model else []
