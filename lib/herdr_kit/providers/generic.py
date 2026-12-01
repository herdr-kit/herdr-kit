# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The adapter of a kind that has none (and of `none`): Herdr runs it and reports on it, herdr-kit adds nothing."""

from .base import Adapter


class GenericAdapter(Adapter):
    declared = frozenset({"run"})

    def __init__(self, kind):
        self.kind = kind
        self.process = kind

    def model_problem(self, field, value):
        """A kind with no adapter has no model flag, so a `model` for it could only be dropped at its start: it stays what
        0.64.0 made it, a Claude name or an error (the caller has already let a Claude name through)."""
        if field == "model" and "model" not in self.model_flags:
            from .. import config
            return config._model_problem(field, value)
        return super().model_problem(field, value)
