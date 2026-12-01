# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The rows `hk usage`, `hk context` and `hk models` add for a provider other than Claude.

Every function here answers only when a non-Claude provider is configured (`providers.configured`): an install without
one prints exactly what 0.64.0 printed. A read is made only when the adapter's capability for it is on (`probe`), and it
is the adapter's own read, so a figure it cannot give is a dash, never an estimate.

`usage.py` runs as a script (`bin/hk-statusline`) and keeps the standard library only: this module is imported inside
the functions that need it, never at the top of `usage.py`. The other herdr-kit modules are imported inside the
functions too (the rule of the package: nothing here needs them when it is imported)."""

import time
from datetime import datetime, timezone

from . import OTHERS, configured, get, home_of


def is_other(kind):
    """True for an agent of a kind other than Claude (a Herdr agent with no kind is not: it is read as Claude)."""
    return bool(kind) and get(kind) is not get("claude")


def caps_of(kind, home):
    """The capabilities of `kind` that are on for `home` right now."""
    return get(kind).probe(home).caps


def other_rows(cfg, sessions=None):
    """[(profile, kind, its sessions)] for every non-Claude kind of a profile that has a session in `sessions` (names;
    default all): the rows `usage_rows` adds."""
    out = []
    for prof in cfg.profiles:
        for kind in (k for k in prof.kinds if k in OTHERS):
            mine = [s for s in cfg.sessions if s.profile == prof.name and (sessions is None or s.name in sessions)]
            if mine:
                out.append((prof, kind, mine))
    return out


def usage_rows(cfg, now=None, sessions=None):
    """`usage.rows`, then (only with a non-Claude provider configured) one row per (profile, non-Claude kind) of the
    sessions in `sessions` (names; default all). Every row has a `provider` key; a profile's row is named after the
    profile, a Claude row after its config dir, as before."""
    from .. import usage
    now = time.time() if now is None else now
    rows = usage.rows(cfg, now, sessions)
    if not configured(cfg):
        return rows
    out = [{"profile": r["profile"], "provider": "claude", **{k: v for k, v in r.items() if k != "profile"}} for r in rows]
    for prof, kind, mine in other_rows(cfg, sessions):
        home = home_of(cfg, mine[0], kind)
        snap = get(kind).usage(home, now, prof.pool) if "usage" in caps_of(kind, home) else None
        state, pct = usage.status(snap, now)
        out.append({"profile": prof.name, "provider": kind, "sessions": [s.name for s in mine], "state": state,
                    "seven_day_pct": pct, "seven_day_resets_at": (snap or {}).get("seven_day_resets_at") or None,
                    "five_hour_pct": usage.five_hour(snap, now), "at": (snap or {}).get("at")})
    return out


def probeless(cfg, names, sessions=None):
    """{name: kind} of the `names` that are the profile of a non-Claude row of `usage_rows` (and no Claude one): there is
    nothing to probe for them. Empty without a configured non-Claude provider."""
    if not configured(cfg):
        return {}
    kinds = {}
    for prof, kind, _ in other_rows(cfg, sessions):
        kinds.setdefault(prof.name, kind)
    return {n: kinds[n] for n in names if n in kinds}


def iso(epoch):
    """An epoch as the `…Z` text of a context record, or None."""
    if epoch is None:
        return None
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def context_fields(cfg, session, kind, sid):
    """The fields of a `hk context` row of an agent of `kind` (not Claude) that replace `evaluate(None, ...)`'s:
    `context_tokens`, `model`, `window_tokens`, `updated_at` from the adapter, or `note` = "n/a (<kind>)" when the
    adapter cannot read a context. `cache` is left alone: a provider's cache state is not known."""
    home = home_of(cfg, session, kind)
    caps = caps_of(kind, home)
    if "context" not in caps:
        return {"window_tokens": None, "note": f"n/a ({kind})"}
    adapter = get(kind)
    ctx = adapter.context(home, sid) if sid else None
    model = adapter.live_model(home, sid) if sid and "model" in caps else None
    return {"context_tokens": getattr(ctx, "tokens", None), "model": model, "window_tokens": getattr(ctx, "window", None),
            "updated_at": iso(getattr(ctx, "at", None)), "note": "" if ctx is not None else "no figure"}


def live_model(cfg, session, kind, sid):
    """The live model of an agent of `kind`, or None (no capability, no conversation, no figure)."""
    home = home_of(cfg, session, kind)
    if not sid or "model" not in caps_of(kind, home):
        return None
    return get(kind).live_model(home, sid)
