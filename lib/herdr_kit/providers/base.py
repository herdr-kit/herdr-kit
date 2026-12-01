# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The adapter interface of a provider (the providers design): capabilities, the tier
computed from them, the default `Adapter` and the access guard every adapter opens its files through.

Nothing here imports another herdr-kit module at import time: `config` imports `providers`, so a module that `config`
needs must not need `config` back. Whatever an adapter needs from another module it imports inside the method.
"""

import os
import re
from pathlib import Path
from typing import NamedTuple

CAPS = ("run", "statefile", "context", "usage", "model", "compact", "resume")

# A path component that looks like a credential: no adapter opens, lists or prints such a file.
AUTH_NAME = re.compile(r"auth|token|credential|secret|keychain|oauth|login", re.I)

# Tests set this to a list to see every real path `guarded_open` and `guarded_scan` let through.
AUDIT = None


class Ctx(NamedTuple):
    """The context size of a live conversation; None in a field is "not known", never a guess."""
    at: float | None
    tokens: int | None
    window: int | None
    cache_expires_at: float | None


class Detected(NamedTuple):
    """What holds now for a home: `caps` the capabilities that are on, `state` one of ok, pending, format, no_cli,
    `reasons` why each capability that is off is off, `missing` the key paths a conversation file lacks."""
    caps: frozenset
    state: str
    reasons: dict
    missing: tuple


def tier(caps):
    """3 when the adapter moves (`statefile`), reads (`context`) and continues (`resume`) an agent, 2 when it moves one,
    else 1: a read without the move is still tier 1."""
    caps = frozenset(caps)
    if "statefile" in caps and "context" in caps and "resume" in caps:
        return 3
    return 2 if "statefile" in caps else 1


def _check_names(parts):
    for part in parts:
        if part == "..":
            raise PermissionError("refused: a path with `..` is not followed")
        if AUTH_NAME.search(part):
            raise PermissionError(f"refused: {part!r} looks like a credential")


def _guard(path, home, allowed):
    """The real path of `path` when it lies under `home/<one of allowed>/` and no component below `home` looks like
    a credential, else PermissionError. Components of `home` itself are not looked at: a temporary folder may be
    named after a test. An entry of `allowed` that is empty, `.` or holds `..` would match everything: refused."""
    if any(not Path(a).parts or ".." in Path(a).parts for a in allowed):
        raise PermissionError(f"refused: allowed folders {tuple(allowed)!r} hold an empty or `..` entry")
    real_home = Path(os.path.realpath(home))
    try:
        _check_names(Path(path).relative_to(home).parts)       # the spelling the caller used, `..` and links included
    except ValueError:
        pass
    real = Path(os.path.realpath(path))
    try:
        rel = real.relative_to(real_home)
    except ValueError:
        raise PermissionError(f"refused: {real} is outside the provider home") from None
    _check_names(rel.parts)
    if not any(rel.parts[: len(Path(a).parts)] == Path(a).parts for a in allowed):
        raise PermissionError(f"refused: {real} is not under an allowed folder of the provider home")
    return real


def guarded_open(path, home, allowed, mode="rb"):
    """Open `path` for reading only when its real path lies under `home/<one of allowed>/` and no component below `home`
    matches AUTH_NAME, else PermissionError. A mode that writes is refused too: no adapter writes a provider's files."""
    if any(c in mode for c in "wax+"):
        raise PermissionError(f"refused: mode {mode!r} writes")
    real = _guard(path, home, allowed)
    if AUDIT is not None:
        AUDIT.append(real)
    return open(real, mode)


def guarded_scan(dir, home, allowed):
    """`os.scandir` of `dir` under the same rule as `guarded_open`."""
    real = _guard(dir, home, allowed)
    if AUDIT is not None:
        AUDIT.append(real)
    return os.scandir(real)


class Adapter:
    """What herdr-kit knows about one kind of agent. The defaults are those of a kind with no adapter: it runs and
    nothing more. A subclass sets the class attributes and overrides the methods it can honour."""

    kind = ""
    home_var = ""                  # the environment variable that names the account's folder ("" = none)
    default_home = ""
    process = ""                   # the name of the agent's process in a pane
    declared = frozenset({"run"})
    moves_by_handoff = False       # a handoff can move the agent by a state file
    pins_agent_args = False        # `restart` keeps the model flags of the running agent
    has_rules = False              # herdr-kit's rules are passed to it at launch
    can_probe = False              # a `-p` probe of its limits exists
    usage_snapshots = False        # its figures are herdr-kit's own snapshot files, named after the account's folder (`usage.read`)
    model_flags = {}               # {"model": (flags...), "effort": (flags...)}: the flags a project's agent_args may not repeat
    off_reasons = {}               # capability -> why it is off, for a capability the adapter does not declare (shown by the doctor)

    def home(self, env):
        """The folder of the account: `env[home_var]` or the default, `~` and variables expanded; None for a kind with no home."""
        if not self.home_var:
            return None
        from .. import config
        return Path(config.expand(env.get(self.home_var) or self.default_home))

    def probe(self, home):
        """What holds now for `home`. The default has no files to read: its declared capabilities are on."""
        reasons = {c: f"not implemented for {self.kind}" for c in CAPS if c not in self.declared}
        return Detected(frozenset(self.declared), "ok", reasons, ())

    def start_args(self, proj, display):
        """The arguments after `--` of `herdr agent start` (Herdr builds the process itself from `--kind`): the model
        flags the project's config sets for the agent, then its own `agent_args`."""
        from .. import config
        return [*config.agent_model(proj, display), *proj.agent_args]

    def model_args(self, model, effort):
        return []

    def model_problem(self, field, value):
        """Why `value` is not a valid `model` or `effort` for this provider, or None."""
        if field == "model":
            ok = isinstance(value, str) and value != "" and not any(c.isspace() for c in value)
            if not ok:
                return f"{field} = {value!r}: use a non-empty name without whitespace"
            if value.startswith("-"):
                return f"{field} = {value!r}: a model name cannot start with '-' (it would be read as an option)"
            return None
        if "effort" not in self.model_flags:
            return f"{field} = {value!r}: {self.kind} has no effort setting"
        return None

    def own_model(self, model):
        """`model` as this provider can take it: a Claude model name is not another provider's name (0.64.0 accepted one on
        any project and ignored it), so it is None here; Claude's adapter keeps it."""
        from .. import config
        return None if model and config._model_problem("model", model) is None else model

    def account(self, session):
        return ""

    def transcript(self, home, sid):
        return None

    def context(self, home, sid):
        return None

    def usage(self, home, now, pool=None):
        return None

    def live_model(self, home, sid):
        return None

    def history(self, home, project_path, now, days):
        """The newest mtime of a conversation of `project_path` inside the window, or None."""
        return None

    def answers(self, home, sid, since):
        """The assistant texts written after `since` as [(time, text)], oldest first; `sid` None: any conversation of
        `home` written since. None means "cannot be read", [] means "read, nothing": the default is None, and no adapter
        overrides it in this release."""
        return None

    def resume_argv(self, proj, display, sid):
        """The arguments after `--` of `herdr agent start` that continue conversation `sid`, or None (cannot resume)."""
        return None

    def notice_variant(self):
        """Which texts the agent is spoken to in: "claude" (its own tools named) or "generic" (none named)."""
        return "generic"
