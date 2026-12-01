# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Providers: the adapters behind which each kind of agent's home, start arguments, model flags and reads sit.

`get(kind)` is the one way in. Nothing in this package imports another herdr-kit module at import time.
"""

import functools
import re
import shutil
import subprocess

from .base import AUTH_NAME, CAPS, Adapter, Ctx, Detected, guarded_open, guarded_scan, tier  # noqa: F401
from .claude import ClaudeAdapter
from .codex import CodexAdapter
from .gemini import GeminiAdapter
from .generic import GenericAdapter

KINDS = ("claude", "codex", "gemini")     # the kinds that have a home variable

OTHERS = tuple(k for k in KINDS if k != "claude")      # the kinds a profile may list besides Claude

_ADAPTERS = {a.kind: a for a in (ClaudeAdapter(), CodexAdapter(), GeminiAdapter())}


def get(kind):
    """The adapter of `kind`; any other kind, `none` included, gets a generic one that declares `run` only (one per kind)."""
    adapter = _ADAPTERS.get(kind)
    if adapter is None:
        adapter = _ADAPTERS[kind] = GenericAdapter(kind)
    return adapter


def caps(kind):
    return get(kind).declared


def tier_of(kind):
    return tier(caps(kind))


def configured(cfg):
    """True when some profile of `cfg` has Codex or Gemini among its kinds: the condition for every provider view."""
    return any(k in ("codex", "gemini") for p in getattr(cfg, "profiles", ()) for k in (getattr(p, "kinds", None) or ()))


@functools.lru_cache(maxsize=None)
def cli_version(kind):
    """The first line `<kind> --version` prints, or None when the CLI is not on PATH or does not answer in 5 seconds."""
    exe = shutil.which(kind)
    if not exe:
        return None
    try:
        out = subprocess.run([exe, "--version"], capture_output=True, text=True, timeout=5, stdin=subprocess.DEVNULL).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    lines = out.strip().splitlines()
    return lines[0].strip() if lines else None


def enabled(cfg, kind):
    """True for Claude always, and for another kind only when `[compact] providers` lists it (the gate of every provider action)."""
    return kind == "claude" or kind in cfg.compact.get("providers", ())


def acts(cfg, kind, cap):
    """True when `kind` is enabled and its adapter declares `cap`: the one test before anything is done to a non-Claude agent."""
    return enabled(cfg, kind) and cap in get(kind).declared


def home_of(cfg, session, kind):
    """The folder of `kind`'s account for `session`: its env over its profile's env over the provider's default."""
    prof = cfg.profile(session.profile)
    return prof.home(kind, session.env) if prof is not None else get(kind).home(session.env)


def not_accepted(prof, kind):
    """Why a start of `kind` under `prof` is refused (the profile has an explicit `providers` list without `kind`), or
    None. An absent list refuses nothing, and a kind that is no agent (`none`) is never refused."""
    if prof is None or not kind or kind == "none" or prof.accepts(kind):
        return None
    return (f"profile {prof.name} lists providers [{', '.join(prof.providers)}]; "
            f'add "{kind}" to its providers in [[profile]] {prof.name}')


def profile_homes(cfg, prof, kind):
    """The folders of `kind`'s account that `prof` gives its sessions: the session's env over the profile's env over the
    provider's default, one per distinct folder (a profile with no session: its own env alone). None for a kind with no home."""
    envs = [s.env for s in getattr(cfg, "sessions", ()) if s.profile == prof.name] or [{}]
    out = []
    for env in envs:
        home = prof.home(kind, env)
        if home is not None and home not in out:
            out.append(home)
    return out


def pinned_reason(kind):
    """Why an agent of `kind` stays with its session in a handoff, or None when a handoff can move it."""
    return None if get(kind).moves_by_handoff else f"pinned: {kind} has no state-file move"


def pin_mark(cfg, kind):
    """`[pinned: tier 1]` for an agent a handoff cannot move (its adapter has no state-file move) and that does no
    more than run, only once a non-Claude provider is configured; else None, so no default output changes."""
    if kind and kind != "none" and configured(cfg) and pinned_reason(kind) and tier_of(kind) == 1:
        return "[pinned: tier 1]"
    return None


_READY_KINDS = ("HANDOFF", "RESTART", "COMPACT")

_READY_FIELDS = {       # the fields each kind requires after the id, in the order the code reads them back
    "HANDOFF": r"[ \t]+work=(?P<work>yes|no)",
    "RESTART": r"[ \t]+state=(?P<state>/\S+)",
    "COMPACT": r"[ \t]+mode=(?P<mode>clear|compact)[ \t]+state=(?P<state>/\S+)",
}


def strict_ready(text, ident, kind):
    """The match of a `READY-FOR-<KIND> id=<ident>` line in `text`, or None. After the id the fields of the kind must
    follow in order and as literal answers (HANDOFF `work=yes|no`; RESTART `state=<absolute path>`; COMPACT
    `mode=clear|compact state=<absolute path>`), and then the line ends (a trailing CR is allowed), so the line a notice
    echoes (`work=<yes|no>`, `state=<full path ...>`) and a bare line are no answer. Groups: the fields of the kind
    (HANDOFF work; RESTART state; COMPACT mode, state)."""
    if kind not in _READY_KINDS:
        raise ValueError(f"READY kind {kind!r}: use one of {', '.join(_READY_KINDS)}")
    if not ident:
        return None
    return re.search(rf"READY-FOR-{kind} id={re.escape(ident)}{_READY_FIELDS[kind]}[ \t\r]*$", text, re.M)


_GENERIC_IDS = {"handoff.prepare": "handoff.notice_generic"}     # the one Claude id whose generic twin is named otherwise


def notice(cfg, kind, base_id):
    """The text of the catalog id `base_id` (a Claude text) in the language of `cfg`, or its generic twin
    (`<base_id>_generic`) for an agent whose adapter says `generic`. A user's explicit template still wins: a call site
    applies it first, as it does for the Claude text."""
    from .. import i18n
    generic = get(kind).notice_variant() == "generic"
    return i18n.message(_GENERIC_IDS.get(base_id, base_id + "_generic") if generic else base_id, cfg.ui["language"])
