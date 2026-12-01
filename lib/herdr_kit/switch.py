# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`hk switch`: the compact daemon moves a Herdr session to another Claude profile when the profile's weekly usage
reaches `[switch] at`, with an override (`hk switch target`) and an off switch (`[switch] enabled`, `hk switch off`,
`hk compact halt`).

The decision (`decide`) is a pure function of the config, the state file, the usage snapshots (usage.py) and
Herdr's running sessions:
- trigger: a running session in `sessions` whose profile's figure is fresh (within trigger_max_age_minutes) and at
  `at` % or more; a figure that stopped (a profile cut off by its limit renders no status line) never triggers;
- target: the override first (refused when it shares the source's profile, runs with agents, or is at target_max);
  else the candidates (every other session, or `candidates`), known before unknown, the earliest weekly reset among
  those with min_headroom % left, else the most headroom; ties by the candidates' order. A target without a fresh
  figure is probed first (usage.probe) by the caller;
- blocked: off in the config or by `hk switch off`, a handoff running, the cooldown after a switch from the same
  source, or max_switches_per_day in the last 24 h. A blocked decision still names its target (hk switch status)."""
import fcntl
import json
import os
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime

from . import compact, config as config_mod, herdr, pools as pools_mod, providers, usage

DAY = 86400
EVERY = 60                  # the daemon step runs at most this often (seconds)
RETRY_SECONDS = 600         # a refused handoff is tried again after this long
PARK_SECONDS = 3600         # after `retries` refusals, the source is left alone this long (with an alarm)
PROBE_FAILED_SECONDS = 1800  # a candidate whose probe gave no figure is skipped this long
ALARM_AGAIN_SECONDS = 3600  # a standing blocked decision is notified again after this long
PROBE_TIMEOUT = 60          # a probe in the daemon loop (the watchdog calls a daemon silent for 300 s stale)
HANDOFF_NEEDLE = "herdr_kit handoff --run"   # in the argv of a detached handoff (handoff.detach)


def _off(conf, state, now, handoff_running, halted=False):
    """(code, text) of what stops new switches, or None. The code is stable while the text counts down."""
    if not conf["enabled"]:
        return "disabled", "[switch] enabled = false"
    if halted:
        return "halt", "hk compact halt (the HALT file)"
    off = state.get("off") or {}
    if off.get("until") is None and off:
        return "off", f"hk switch off ({off.get('reason') or 'no reason given'})"
    if off.get("until") and off["until"] > now:
        left = int(off["until"] - now) // 60
        return "off", f"hk switch off for {left} min more ({off.get('reason') or 'no reason given'})"
    if handoff_running:
        return "handoff", "a handoff is running"
    return None


def _limits(conf, state, now, source):
    history = [h for h in state.get("history", []) if now - h.get("at", 0) < DAY]
    recent = [h for h in history if h.get("from") == source and now - h["at"] < conf["cooldown_minutes"] * 60]
    if recent:
        left = int(conf["cooldown_minutes"] * 60 - (now - recent[-1]["at"])) // 60
        return "cooldown", f"cooldown after the switch from {source} ({left} min more)"
    if len(history) >= conf["max_switches_per_day"]:
        return "cap", (f"{len(history)} switches in the last 24 h (max_switches_per_day "
                       f"{conf['max_switches_per_day']}): an alarm instead of a move")
    return None


def _trigger(conf, sessions, snaps, running, now):
    """(trigger or None, why not, the source to rank candidates against)."""
    scope = [n for n in conf["sessions"] if n in dict(sessions)] or [n for n, _ in sessions]
    best, why, source = None, [], None
    for name, prof in sessions:
        if name not in scope or not running.get(name):
            continue
        s = snaps.get(prof)
        state, pct = usage.status(s, now)
        if source is None or (pct or 0) > (source[2] or 0):
            source = (name, prof, pct)
        if pct is None or state == "reset":
            why.append(f"{name}: no figure")
            continue
        age = int(now - s.get("at", 0))
        if pct < conf["at"]:
            why.append(f"{name}: {pct}%, below {conf['at']}%")
        elif age > conf["trigger_max_age_minutes"] * 60:
            why.append(f"{name}: {pct}% measured {age // 60} min ago, too old to trigger")
        elif best is None or pct > best["pct"]:
            best = {"session": name, "profile": prof, "pct": pct, "age": age}
    if best:
        return best, "", (best["session"], best["profile"])
    return None, "; ".join(why) or "no running session in [switch] sessions", source and source[:2]


def figure_row(name, profile, snap, now):
    """The row of one candidate: `session` is its label (a session name for the switch, a profile name for
    placement), `profile` the profile whose snapshot `snap` is, `dropped` None until a rule drops it."""
    state, est = usage.status(snap, now)
    resets = usage.epoch((snap or {}).get("seven_day_resets_at")) if state != "reset" else None
    return {"session": name, "profile": profile, "state": state, "estimate": est, "resets_at": resets,
            "dropped": None}


def _candidates(conf, sessions, snaps, running, now, source, failed, pools=None, kind="claude"):
    profiles = dict(sessions)
    probes = providers.get(kind).can_probe
    names = [n for n in conf["candidates"] if n in profiles] or [n for n, _ in sessions]   # host-filtered: skip
    out = []
    for name in names:
        if source and name == source[0]:
            continue
        prof = profiles[name]
        row = figure_row(name, prof, snaps.get(prof), now)
        est = row["estimate"]
        why = None
        mine, theirs = (pools.get(name), pools.get(source[0])) if pools is not None and source else (0, 0)
        if mine is None or theirs is None or mine != theirs:      # an unresolved pool is refused, like a different one
            why = f"pool: {pools.get(source[0]) or '(none)'} -> {pools.get(name) or '(none)'}"
        elif not probes and row["state"] in ("none", "stale"):    # a guess is never ranked: no probe exists to ask for one
            why = f"no figure from {kind}"
        elif source and prof == source[1]:
            why = f"same profile as the source ({prof})"
        elif running.get(name):
            why = "running with agents"
        elif est is not None and est >= conf["target_max"]:
            why = f"at {est}% (target_max {conf['target_max']}%)"
        elif est is None and now - failed.get(name, 0) < PROBE_FAILED_SECONDS:
            why = "its probe gave no figure (claude did not report its limits)"
        out.append({**row, "dropped": why})
    return out


def _other_pool_rows(conf, others, snaps, now):
    """Rows for the sessions of other pools, for a person's view only: they are never ranked, never chosen and never
    counted by the decision (it is made from the pool's own sessions), they only say that they were left out."""
    names = [n for n, _ in others if n in conf["candidates"]] if conf["candidates"] else [n for n, _ in others]
    out = []
    for name, prof in others:
        if name in names:
            out.append({**figure_row(name, prof, snaps.get(prof), now), "dropped": "other pool"})
    return out


def rank(conf, cands):
    """The best of the rows that are not dropped: known figures before unknown; among those with `min_headroom` %
    left the earliest weekly reset, else the most headroom; ties by the rows' order. None when all are dropped."""
    ok = [c for c in cands if not c["dropped"]]
    known = [c for c in ok if c["estimate"] is not None]
    roomy = [c for c in known if 100 - c["estimate"] >= conf["min_headroom"]]
    if roomy:
        return min(roomy, key=lambda c: (c["resets_at"] or float("inf"), cands.index(c)))
    if known:
        return min(known, key=lambda c: (c["estimate"], cands.index(c)))
    return ok[0] if ok else None


def decide(conf, sessions, snaps, running, state, now=None, handoff_running=False, halted=False, pools=None,
           others=None, kind="claude"):
    """See the module doc. `sessions`: [(name, profile)] in config order; `snaps`: {profile: snapshot or None};
    `running`: {session: runs with agents} for running sessions; `state`: the state file; `halted`: hk compact halt.
    `pools`: {session: pool} (None: no wall); a candidate in another pool than the source is dropped. `others`:
    [(name, profile)] of the sessions of other pools, listed last as `dropped: other pool` for a person's view; they
    take no part in the decision. `kind`: the provider whose figures `snaps` hold (Claude's: today's decision); a
    candidate of a kind that cannot be probed and has no fresh figure is dropped, never ranked.
    `blocked` is the reason in words, `blocked_code` a stable word for it (it does not count down)."""
    now = time.time() if now is None else now
    trigger, why, source = _trigger(conf, sessions, snaps, running, now)
    cands = _candidates(conf, sessions, snaps, running, now, source, state.get("probe_failed") or {}, pools, kind)
    out = {"trigger": trigger, "why": why, "source": source[0] if source else None, "target": None, "next": None,
           "via": None, "candidates": cands, "blocked": None, "blocked_code": None, "probe": []}
    override = (state.get("override") or {}).get("target")
    chosen, refused = None, None
    if override:
        c = next((x for x in cands if x["session"] == override), None)
        if c is None:
            refused = "override", f"override {override}: not a candidate (it is the source or not in [switch] candidates)"
        elif c["dropped"]:
            refused = "override", f"override {override} refused: {c['dropped']}"
        else:
            chosen, out["via"] = c, "override"
    else:
        chosen = rank(conf, cands)
        out["via"] = "algorithm" if chosen else None
    out["next"] = chosen["session"] if chosen else None
    off = _off(conf, state, now, handoff_running, halted)
    if trigger:
        out["target"] = out["next"]
        out["probe"] = [chosen["session"]] if chosen and chosen["state"] in ("none", "stale") else []
        block = (off or _limits(conf, state, now, trigger["session"]) or refused
                 or (None if chosen else ("no_candidate", "no candidate: every other session is dropped")))
    else:
        block = off or refused
    if block:
        out["blocked_code"], out["blocked"] = block
    if others:
        out["candidates"] = cands + _other_pool_rows(conf, others, snaps, now)
    return out


# --- state ----------------------------------------------------------------------------------------------------

def state_path(pool=config_mod.DEFAULT_POOL):
    """The state file of a pool's switch: its own tree for a pool other than `default` (one pool is one fleet: its
    own `off`, override, cooldown and daily cap)."""
    return config_mod.pool_state(pool, "switch", "state.json")


def load_state(pool=config_mod.DEFAULT_POOL):
    try:
        return json.loads(state_path(pool).read_text())
    except (OSError, ValueError):
        return {}


@contextmanager
def state(pool=config_mod.DEFAULT_POOL):
    """The pool's state file, locked for the duration and written back whole by a rename."""
    p = state_path(pool)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p.parent / "state.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        d = load_state(pool)
        yield d
        tmp = p.with_name(f"state.json.tmp-{os.getpid()}")
        tmp.write_text(json.dumps(d, indent=1))
        os.replace(tmp, p)


# --- the world ------------------------------------------------------------------------------------------------

def sessions_of(cfg, pool=None, kind="claude"):
    """[(session, profile)] in config order; with `pool`, those of that pool only. For Claude the profile is its usage
    name (the config dir's), for another `kind` the config profile's name, and only a session whose profile has `kind`
    among its kinds and accepts it is listed."""
    if providers.get(kind).usage_snapshots:
        return [(s.name, usage.profile(s.env.get("CLAUDE_CONFIG_DIR"))) for s in cfg.sessions
                if (pool is None or pools_mod.pool_of(cfg, s.name) == pool)
                and usage.has_claude(cfg, s)]       # the Claude list is what it was before providers
    out = []
    for s in cfg.sessions:
        prof = cfg.profile(s.profile)
        if (prof is not None and kind in prof.kinds and prof.accepts(kind)
                and (pool is None or pools_mod.pool_of(cfg, s.name) == pool)):
            out.append((s.name, prof.name))
    return out


def snaps_of(cfg, sessions, kind, now, pool=None):
    """{profile: snapshot or None} for `sessions` ([(session, profile)] of `sessions_of`). Claude: `usage.read`; another
    kind: its adapter's `usage` of the session's account folder, None while that capability is off (not declared by
    the adapter, or the kind not listed in `[compact] providers`)."""
    adapter = providers.get(kind)
    if adapter.usage_snapshots:
        return {prof: usage.read(prof) for _, prof in sessions}
    on = providers.acts(cfg, kind, "usage")
    out = {}
    for name, prof in sessions:
        if prof not in out:
            out[prof] = adapter.usage(providers.home_of(cfg, cfg.session(name), kind), now, pool) if on else None
    return out


def active_pools(cfg):
    """The pools that have a session, in the config's pool order: each is decided and kept apart from the others.
    `default` alone for an old config. [`default`] when no session resolves."""
    have = {pools_mod.pool_of(cfg, s.name) for s in cfg.sessions}
    return [p.name for p in cfg.pools if p.name in have] or [config_mod.DEFAULT_POOL]


def pick_pool(cfg, requested=None):
    """The pool a `hk switch` command acts on: `--pool`; else the only pool with sessions; else the caller's own (an
    agent); a human with several pools has to say. An agent acts on its own pool only (the wall holds for commands as
    for views), and the refusal names the pool it asked for and no other, so it does not tell an agent which pools
    exist. A refusal of the wall is exit 3 with one stderr line; any other reason is a SystemExit with the text."""
    used, who = active_pools(cfg), pools_mod.caller(cfg)
    if why := pools_mod.unknown_refusal(cfg, who, "hk switch"):       # no pool of its own: it may not pick one
        print(why, file=sys.stderr)
        raise SystemExit(3)
    if requested and who.kind == "agent" and who.pool != requested and pools_mod.multi(cfg):
        print(f"hk switch: pools are walls: an agent of pool {who.pool} does not switch pool {requested} (profile.pool)",
              file=sys.stderr)
        raise SystemExit(3)
    if requested and requested not in used:
        raise SystemExit(f"hk switch: pool {requested!r} has no session (pools with sessions: {', '.join(used)})")
    if requested:
        return requested
    if len(used) == 1:
        return used[0]
    if who.kind == "agent":
        return who.pool
    raise SystemExit(f"hk switch: more than one pool has sessions ({', '.join(used)}); name one with --pool <pool>")


def running_sessions(cfg):
    """{session: runs with agents} for every running session of the config."""
    running = herdr.sessions()
    out = {}
    for s in cfg.sessions:
        if running.get(s.name, {}).get("running"):
            out[s.name] = bool(herdr.result(s.name, "agent", "list", check=False).get("agents"))
    return out


def handoff_running():
    """True while a detached `hk handoff --run` lives."""
    try:
        out = subprocess.run(["ps", "-axo", "command"], capture_output=True, text=True, timeout=15).stdout
    except (OSError, subprocess.SubprocessError):
        return False
    return any(HANDOFF_NEEDLE in line for line in out.splitlines())


def start_handoff(cfg, src, dst):
    """Start `hk handoff <src> <dst>`; True when it went ahead. When every refusal is of one agent (a project <dst>
    does not have, an agent with no folder) and each such agent, and every pinned one (an agent whose adapter has no
    state-file move: a non-Claude one), is idle with no hold and no background work, the other agents move and those
    stay to stop with <src>, with an alarm: a session at its weekly limit would otherwise keep all of them waiting
    for the reset. Any other refusal moves nothing and is logged with its reasons; an agent that stays is never cut
    while it works, is held or has background work: the handoff checks that again with its own plan and right
    before `down <src>` (`keep_idle`)."""
    from . import handoff
    s, t = cfg.session(src), cfg.session(dst)
    p = handoff.plan(cfg, s, t)
    refused = {**(p.get("refused") or {}), **(p.get("pinned") or {})}
    whole = [w for w in p["refusals"] if not any(w.startswith(f"{src}/{n}: ") for n in refused)]
    busy = [f"{src}/{n}: {w}" for n in sorted(refused) for w in (p.get("conditions") or {}).get(n, ())]
    movable = {a["agent"] for a in p["move"]} - set(refused)
    if busy:
        log("switch_refused", src, f"{src} -> {dst}: {'; '.join(p['refusals'] + busy)} (an agent that cannot move "
                                   "would stop with the session)")
        return False
    if refused and not whole and movable:
        left = "; ".join(f"{src}/{n}: {', '.join(why)}" for n, why in sorted(refused.items()))
        log("switch_partial", src, f"{src} -> {dst}: moving {', '.join(sorted(movable))}; staying: {left}")
        notify(cfg, src, f"hk switch: {src} -> {dst} without {', '.join(sorted(refused))}, which stops with {src} "
                         f"({left})")
        return handoff.handoff(cfg, s, t, agents=movable, keep_idle=True, via="switch")
    if p["refusals"]:
        log("switch_refused", src, f"{src} -> {dst}: {'; '.join(p['refusals'])}")
        return False
    return handoff.handoff(cfg, s, t, via="switch")


def _count_refusal(conf, data, src, now):
    """A handoff of `src` that did not move anything counts as a refusal: the next try waits RETRY_SECONDS, and past
    `retries` refusals the source is parked for PARK_SECONDS. Returns the count, {"n", "at"}; 0 once parked."""
    tries = (data.get("attempts") or {}).get(src) or {"n": 0, "at": 0}
    tries = {"n": tries["n"] + 1, "at": now}
    data.setdefault("attempts", {})[src] = tries
    if tries["n"] > conf["retries"]:
        data.setdefault("parked", {})[src] = now + PARK_SECONDS
        data["attempts"].pop(src, None)
    return tries


def _say_refusal(cfg, src, dst, tries, verb):
    """Log (and, when the source was parked, alarm) what `_count_refusal` decided; `verb` is what the handoff did."""
    if tries["n"] > cfg.switch["retries"]:
        log("switch_alarm", src, f"hk handoff {src} {dst} {verb} {tries['n']} times; parked for 1 h")
        notify(cfg, src, f"hk switch: hk handoff {src} -> {dst} {verb} {tries['n']} times; parked for 1 h")
    else:
        log("switch_skipped", src, f"hk handoff {src} {dst} {verb}; retry in {RETRY_SECONDS // 60} min")


FORGET_WINDOW = 600         # a switch's history entry is written this long before its handoff's run begins, at most


def forget(cfg, src, dst, started):
    """The handoff of a switch src -> dst (its run began at `started`) stopped before it moved anything: its history
    entry is taken out, so neither the cooldown nor the daily cap counts a move that did not happen, and it counts as
    a refusal instead (retry after RETRY_SECONDS, parked with an alarm past `retries`), so a cause that stays does not
    start a handoff at every step. The entry is the newest of that pair made within FORGET_WINDOW seconds before the
    run began; nothing else changes. True when one went."""
    pool = pools_mod.pool_of(cfg, src) or config_mod.DEFAULT_POOL
    if not state_path(pool).exists():
        return False
    now = time.time()
    with state(pool) as data:
        for h in reversed(data.get("history") or []):
            if h.get("from") == src and h.get("to") == dst and started - FORGET_WINDOW <= h.get("at", 0) <= started + 60:
                data["history"].remove(h)
                tries = _count_refusal(cfg.switch, data, src, now)
                break
        else:
            return False
    _say_refusal(cfg, src, dst, tries, "stopped")
    return True


def settled(cfg, src):
    """A handoff from `src` passed its checks and goes on to move the agents: the refusals counted against `src` (by
    the step that was refused and by `forget`) end here, not when the handoff starts, which a later stop may undo."""
    pool = pools_mod.pool_of(cfg, src) or config_mod.DEFAULT_POOL
    if not state_path(pool).exists():
        return
    with state(pool) as data:
        (data.get("attempts") or {}).pop(src, None)


def halted(cfg):
    from pathlib import Path
    return Path(cfg.compact["halt_file"]).exists()


def evaluate(cfg, now, data, pool=None, show_others=False, kind="claude"):
    """The decision for `pool`, made from its own sessions and `kind`'s figures. `show_others` (a person's view, never
    an agent's) lists the sessions of the other pools last, each `dropped: other pool`."""
    sessions = sessions_of(cfg, pool, kind)
    others = [x for x in sessions_of(cfg, None, kind) if x not in sessions] if show_others and pool is not None else None
    snaps = snaps_of(cfg, sessions + (others or []), kind, now, pool)
    pool_map = {name: pools_mod.pool_of(cfg, name) for name, _ in sessions}
    return decide(cfg.switch, sessions, snaps, running_sessions(cfg), data, now, handoff_running(), halted(cfg),
                  pool_map, others, kind)


# --- texts and log --------------------------------------------------------------------------------------------

def line(c, now):
    if c["estimate"] is None:
        text = f"{c['session']}: {c['state']}"
    else:
        left = f", resets in {int((c['resets_at'] - now) // 3600)} h" if c["resets_at"] else ""
        text = f"{c['session']}: {c['estimate']}% {c['state']}{left}"
    return text + (f" (dropped: {c['dropped']})" if c["dropped"] else "")


def describe(d, now):
    t = d["trigger"]
    head = (f"{t['session']} at {t['pct']}% measured {t['age'] // 60} min ago" if t else f"no trigger ({d['why']})")
    return f"{head}; candidates: " + "; ".join(line(c, now) for c in d["candidates"])


def log(action, session, reason):
    from . import restart
    compact.log({"at": compact.iso(time.time()), "session": session or "", "pane": "", "agent": "",
                 "action": action, "kind": "switch", "reason": f"{reason} ({restart.build()})"})


def notify(cfg, session, text):
    compact.alarm(session if session in {s.name for s in cfg.sessions} else None, text)


# --- the daemon step -------------------------------------------------------------------------------------------

def _before_start():
    """Between the decision and the start (a test hook: an `hk switch off` landing here must win)."""


def tick(cfg, now=None):
    """One daemon step: each pool with sessions is stepped on its own (its own state, its own trigger and candidates).
    Returns the decision of the first pool that has one (the only pool's, on an install with one)."""
    now = time.time() if now is None else now
    if not cfg.switch["enabled"]:
        return None
    out = None
    for pool in active_pools(cfg):
        d = tick_pool(cfg, pool, now)
        out = out if out is not None else d
    return out


def tick_pool(cfg, pool, now):
    """One step of one pool (at most once per EVERY seconds): decide, log a changed decision, notify, and in act mode
    start the handoff. The state is locked only to read and write it: a probe (up to minutes) and the start of a
    handoff run outside the lock, and `off` is read again right before the start. A target without a fresh figure
    is probed and the move waits for the next step, which decides again with that figure."""
    conf = cfg.switch
    with state(pool) as data:
        if now - data.get("checked_at", 0) < EVERY:
            return None
        data["checked_at"] = now
        d = evaluate(cfg, now, data, pool)
        if not d["trigger"]:
            data.pop("last_key", None)
            return d
        src, dst = d["trigger"]["session"], d["target"]
        parked = (data.get("parked") or {}).get(src, 0)
        if parked > now and not d["blocked"]:
            d["blocked_code"], d["blocked"] = "parked", (f"parked after {conf['retries'] + 1} refused handoffs, "
                                                         f"until {_hm(parked)}")
        key = f"{conf['mode']}|{src}>{dst}|{d['blocked_code']}"
        changed = key != data.get("last_key")
        data["last_key"] = key
        if d["blocked"]:
            if changed:
                log("switch_skipped", src, f"not moving {src}: {d['blocked']}; {describe(d, now)}")
            if changed or now - data.get("alarm_at", 0) >= ALARM_AGAIN_SECONDS:
                data["alarm_at"] = now
                notify(cfg, src, f"hk switch: {src} at its limit, not moving: {d['blocked']}")
            return d
        probe_target = d["probe"][0] if d["probe"] else None
        if not probe_target:
            if conf["mode"] == "report":
                if changed:
                    text = f"would move {src} -> {dst} ({d['via']}; {describe(d, now)})"
                    log("switch_decision", src, text)
                    notify(cfg, src, f"hk switch (report): {text}")
                return d
            tries = (data.get("attempts") or {}).get(src) or {"n": 0, "at": 0}
            if tries["n"] and now - tries["at"] < RETRY_SECONDS:
                return d
    if probe_target:
        snap = usage.probe(cfg.session(probe_target).env.get("CLAUDE_CONFIG_DIR"), timeout=PROBE_TIMEOUT)
        with state(pool) as data:
            if snap is None:
                data.setdefault("probe_failed", {})[probe_target] = now
            data["checked_at"] = 0          # decide again at the next step, with the figure
        log("switch_probe", probe_target,
            f"probe of {probe_target}: " + (f"{snap['seven_day_pct']}%" if snap else "no figure"))
        return d
    _before_start()
    with state(pool) as data:
        off = _off(conf, data, now, False, halted(cfg))
    if off:
        log("switch_skipped", src, f"not moving {src}: {off[1]} (set while deciding)")
        return d
    log("switch_decision", src, f"moving {src} -> {dst} ({d['via']}; {describe(d, now)})")
    ok = start_handoff(cfg, src, dst)
    with state(pool) as data:
        if ok:
            data.setdefault("history", []).append({"from": src, "to": dst, "at": now, "via": d["via"]})
            data["history"] = [h for h in data["history"] if now - h["at"] < 7 * DAY]
            if d["via"] == "override" and not (data.get("override") or {}).get("keep"):
                data.pop("override", None)
        else:
            tries = _count_refusal(conf, data, src, now)
    if ok:
        log("switch_started", src, f"hk handoff {src} {dst} started")
        notify(cfg, src, f"hk switch: moved {src} -> {dst} ({d['via']}; {describe(d, now)})")
    else:
        _say_refusal(cfg, src, dst, tries, "refused")
    return d


def safe_tick(cfg, now=None):
    """tick for the daemon loop: an error is logged, never raised."""
    try:
        return tick(cfg, now)
    except (Exception, SystemExit) as err:      # one bad step must not stop the daemon
        try:
            log("switch_error", "", f"{type(err).__name__}: {err}")
        except OSError:
            pass
        return None


def _hm(ts):
    return datetime.fromtimestamp(ts).strftime("%H:%M")


# --- CLI ------------------------------------------------------------------------------------------------------

def duration(text):
    units = {"m": 60, "h": 3600, "d": DAY}
    try:
        n, u = int(text[:-1]), text[-1]
        if n > 0 and u in units:
            return n * units[u]
    except (ValueError, IndexError):
        pass
    raise SystemExit(f"hk switch off --for {text!r}: use minutes, hours or days, e.g. 30m, 2h, 1d")


def cmd(cfg, a):
    now = time.time()
    if a.action in ("report", "status", None):
        pool = None if a.action == "report" else status_pools(cfg, getattr(a, "pool", None))
    else:
        pool = pick_pool(cfg, getattr(a, "pool", None))
    names = [s.name for s in cfg.sessions if pool is None or pools_mod.pool_of(cfg, s.name) == pool]
    if a.action == "on":
        with state(pool) as data:
            data.pop("off", None)
        log("switch_on", "", "hk switch on")
        print("hk switch: on" + ("" if cfg.switch["enabled"] else " (but [switch] enabled = false in the config)"))
        return 0
    if a.action == "off":
        with state(pool) as data:
            data["off"] = {"until": now + duration(a.for_) if a.for_ else None, "reason": a.reason or "", "at": now}
            if data["off"]["until"] is None:
                del data["off"]["until"]
        log("switch_off", "", f"hk switch off{' for ' + a.for_ if a.for_ else ''} ({a.reason or 'no reason given'})")
        print(f"hk switch: off{' for ' + a.for_ if a.for_ else ' until hk switch on'}")
        return 0
    if a.action == "target":
        with state(pool) as data:
            if a.clear:
                data.pop("override", None)
                print("hk switch: override cleared")
                return 0
            if a.session not in names:
                raise SystemExit(f"hk switch target: {a.session!r} is not a [[session]]"
                                 f"{' of pool ' + pool if pools_mod.multi(cfg) else ''} ({', '.join(names)})")
            data["override"] = {"target": a.session, "keep": a.keep, "at": now}
        log("switch_override", "", f"target {a.session}{' (kept)' if a.keep else ' (once)'}")
        print(f"hk switch: next target {a.session}" + (" for every switch until cleared" if a.keep else " (once)"))
        return 0
    if a.action == "now":
        return now_(cfg, a.session, now, pool)
    if a.action == "report":
        return report(cfg, a.n, a.json)
    return status(cfg, now, a.json, pool)


def report(cfg, n, as_json=False):
    """The last `n` switch rows of the log, through the pool wall: a row is a session's, so an agent sees the rows of
    its own pool (and the pools its pool sees) and one line says how many it did not; a human sees every row, grouped
    by pool when there is more than one. One pool prints what it always did."""
    p = compact.log_path()
    rows = [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []
    who = pools_mod.caller(cfg)
    rows, hidden = pools_mod.visible(cfg, who, [r for r in rows if r.get("kind") == "switch"],
                                     lambda r: pools_mod.pool_of(cfg, r.get("session")))
    rows = rows[-n:]
    if as_json:
        print(json.dumps(rows, indent=2))
        if hidden:          # the list keeps its shape: the count goes to stderr, stdout stays valid JSON
            print(pools_mod.hidden_line(hidden, "row"), file=sys.stderr)
        return 0
    for heading, group in pools_mod.groups(cfg, who, rows, lambda r: pools_mod.pool_of(cfg, r.get("session"))):
        if heading:
            print(heading)
        for r in group:
            print(f"{r['at']} {r['action']:<16} {r['session']:<10} {r['reason']}")
    if hidden:
        print(pools_mod.hidden_line(hidden, "row"))
    return 0


def status_pools(cfg, requested=None):
    """The pool a status is shown for: as pick_pool, but a human with several pools and no `--pool` gets every pool
    (None, shown one after the other under a heading)."""
    if requested is None and len(active_pools(cfg)) > 1 and pools_mod.caller(cfg).kind == "human":
        return None
    return pick_pool(cfg, requested)


def status(cfg, now, as_json=False, pool=None):
    """The status of `pool`; None: of each pool with sessions (several: one block per pool, headed)."""
    if pool is None and len(used := active_pools(cfg)) > 1:
        if as_json:
            print(json.dumps({p: _status(cfg, now, p) for p in used}, indent=2))
            return 0
        for p in used:
            print(f"[pool {p}]")
            _print_status(cfg, now, _status(cfg, now, p))
        return 0
    out = _status(cfg, now, pool or active_pools(cfg)[0])
    if as_json:
        print(json.dumps(out, indent=2))
        return 0
    _print_status(cfg, now, out)
    return 0


def _status(cfg, now, pool):
    data = load_state(pool)
    d = evaluate(cfg, now, data, pool, show_others=pools_mod.caller(cfg).kind == "human")
    return {"enabled": cfg.switch["enabled"], "mode": cfg.switch["mode"], "off": data.get("off"),
           "override": data.get("override"), "last": (data.get("history") or [None])[-1], "decision": d}


def _print_status(cfg, now, out):
    d = out["decision"]
    print(f"hk switch: {'on' if out['enabled'] else 'off ([switch] enabled = false)'}, mode {out['mode']}")
    if d["blocked"]:
        print(f"  blocked: {d['blocked']}")
    if out["override"]:
        print(f"  override: {out['override']['target']} ({'kept' if out['override'].get('keep') else 'once'})")
    if out["last"]:
        print(f"  last switch: {out['last']['from']} -> {out['last']['to']} at {_hm(out['last']['at'])}")
    t = d["trigger"]
    print("  trigger: " + (f"{t['session']} at {t['pct']}% ({t['age'] // 60} min ago)" if t else f"none ({d['why']})"))
    print(f"  next target: {d['next'] or 'none'}" + (f" ({d['via']})" if d["next"] else ""))
    for c in d["candidates"]:
        print("    " + line(c, now))


def now_(cfg, target, now, pool=None):
    """`hk switch now [<target>]`: a move by hand, now (no trigger needed; [switch] enabled not needed), within one
    pool (`pool`, else as pick_pool). The state is locked only to read and write it; the probe and the start run
    outside the lock."""
    pool = pool or pick_pool(cfg)
    if target and pools_mod.pool_of(cfg, target) not in (None, pool):
        raise SystemExit(f"hk switch now: {target} is in pool {pools_mod.pool_of(cfg, target)}, not in {pool}; "
                         "pools are walls, change profile.pool in the config to move a profile")
    data = load_state(pool)
    off = _off({**cfg.switch, "enabled": True}, data, now, handoff_running(), halted(cfg))
    if off:
        raise SystemExit(f"hk switch now: not moving: {off[1]}")
    sessions = sessions_of(cfg, pool)
    pool_map = {name: pools_mod.pool_of(cfg, name) for name, _ in sessions}     # as evaluate: the wall applies here too
    d = decide(cfg.switch, sessions, {p: usage.read(p) for _, p in sessions},
               running_sessions(cfg), {**data, "override": {"target": target}} if target else data, now,
               pools=pool_map)
    src, dst = d["source"], d["next"]
    if not src or not dst:
        raise SystemExit(f"hk switch now: nothing to move ({d['blocked'] or d['why'] or 'no target'})")
    c = next(x for x in d["candidates"] if x["session"] == dst)
    if c["state"] in ("none", "stale"):
        snap = usage.probe(cfg.session(dst).env.get("CLAUDE_CONFIG_DIR"))
        if snap is None:
            print(f"hk switch now: warning: {dst} is a target without a figure (its probe got none); moving anyway")
        elif snap["seven_day_pct"] >= cfg.switch["target_max"]:
            raise SystemExit(f"hk switch now: {dst} is at {snap['seven_day_pct']}% (target_max)")
    with state(pool) as data:
        off = _off({**cfg.switch, "enabled": True}, data, now, False, halted(cfg))
    if off:
        raise SystemExit(f"hk switch now: not moving: {off[1]}")
    log("switch_decision", src, f"hk switch now: {src} -> {dst}; {describe(d, now)}")
    if not start_handoff(cfg, src, dst):
        raise SystemExit(f"hk switch now: hk handoff {src} {dst} refused (see above)")
    with state(pool) as data:
        data.setdefault("history", []).append({"from": src, "to": dst, "at": now, "via": "now"})
        if not target and d["via"] == "override" and not (data.get("override") or {}).get("keep"):
            data.pop("override", None)
    log("switch_started", src, f"hk handoff {src} {dst} started (hk switch now)")
    return 0
