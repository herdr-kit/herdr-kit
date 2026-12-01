# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Weekly usage per Claude profile, from Claude Code's status line input (`rate_limits`).

`bin/hk-statusline [command [args]]` is the status line command: it writes `<profile>.json` (the config dir's name
without its leading dot) to $HERDR_KIT_USAGE_DIR or ~/.local/state/herdr-kit/usage, then runs the status line
command it wraps with the same input and shows its line. A failure to record never breaks the line. The wrapper runs
this file as a script on every refresh, so it uses the standard library only (no herdr_kit import).

`usage.probe` asks a profile nobody uses: one minimal `claude -p` with that profile's config dir, outside Herdr (no
HERDR_* variable, no session kept), whose stream-json output carries a `rate_limit_event`; it writes the same
snapshot (`hk usage --probe`, `hk switch` for a target without data).

`hk usage` shows every profile of the config with its state: fresh, stale (older than STALE_HOURS: the profile is
not in use), reset (the week it measured is over: 0% since), none. hk handoff reads the same snapshots."""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

STALE_HOURS = 6


def directory():
    d = os.environ.get("HERDR_KIT_USAGE_DIR")
    return Path(os.path.expanduser(d)) if d else Path(os.environ.get("HOME") or Path.home()) / ".local/state/herdr-kit/usage"


def profile(cdir):
    """Snapshot name of a Claude profile: its config dir's name without the leading dot (none: claude)."""
    return Path(os.path.expanduser(cdir or "~/.claude")).name.lstrip(".")


def _pct(v):
    return int(float(v)) if v not in (None, "") else None


def record(data, cdir, now=None):
    """Write the snapshot of profile `cdir` from a status line input; returns its path, or None without a weekly
    figure. Written whole by a rename."""
    limits = data.get("rate_limits") if isinstance(data, dict) else None
    week = (limits or {}).get("seven_day") or {}
    if week.get("used_percentage") is None:
        return None
    hours = limits.get("five_hour") or {}
    name = profile(cdir)
    snap = {"profile": name, "at": int(time.time() if now is None else now),
            "seven_day_pct": _pct(week["used_percentage"]), "seven_day_resets_at": str(week.get("resets_at") or ""),
            "five_hour_pct": _pct(hours.get("used_percentage")), "five_hour_resets_at": str(hours.get("resets_at") or "")}
    return write(snap)


def write(snap):
    """Write a snapshot whole by a rename; its path."""
    name = snap["profile"]
    d = directory()
    d.mkdir(parents=True, exist_ok=True)
    f, tmp = d / f"{name}.json", d / f".{name}.{os.getpid()}"
    try:
        tmp.write_text(json.dumps(snap) + "\n")
        os.replace(tmp, f)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return f


PROBE_PROMPT = "Reply with the single word ok."
PROBE_MODEL = "haiku"


def from_event(info, cdir, now):
    """A snapshot from a stream-json `rate_limit_info` (utilization 0..1), or None without a weekly figure."""
    windows = (info or {}).get("unifiedWindows") or {}
    week, hours = windows.get("seven_day") or {}, windows.get("five_hour") or {}
    if week.get("utilization") is None:
        return None
    pct = lambda w: int(float(w["utilization"]) * 100) if w.get("utilization") is not None else None   # noqa: E731
    return {"profile": profile(cdir), "at": int(now), "seven_day_pct": pct(week),
            "seven_day_resets_at": str(week.get("resetsAt") or ""), "five_hour_pct": pct(hours),
            "five_hour_resets_at": str(hours.get("resetsAt") or "")}


def probe(cdir, timeout=180, run=subprocess.run, now=None):
    """Ask profile `cdir` for its limits with one minimal request; write and return the snapshot, or None (no event,
    a failed or timed-out run). Outside Herdr: no HERDR_* variable reaches it, and no session is kept."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("HERDR_")}
    env["CLAUDE_CONFIG_DIR"] = os.path.expanduser(cdir) if cdir else os.path.expanduser("~/.claude")
    argv = ["claude", "-p", PROBE_PROMPT, "--output-format", "stream-json", "--verbose", "--model", PROBE_MODEL,
            "--no-session-persistence"]
    try:
        r = run(argv, env=env, cwd=os.path.expanduser("~"), stdin=subprocess.DEVNULL, capture_output=True, text=True,
                timeout=timeout)
    except (OSError, subprocess.SubprocessError):
        return None
    if r.returncode != 0:
        return None
    for line in reversed((r.stdout or "").splitlines()):
        try:
            d = json.loads(line)
        except ValueError:
            continue
        if isinstance(d, dict) and d.get("type") == "rate_limit_event":
            snap = from_event(d.get("rate_limit_info"), cdir, time.time() if now is None else now)
            if snap:
                write(snap)
                return snap
    return None


def read(name):
    try:
        return json.loads((directory() / f"{name}.json").read_text())
    except (OSError, ValueError):
        return None


def epoch(value):
    """A reset time as epoch seconds, or None when it is missing or not a number."""
    try:
        return float(value) if value not in (None, "") else None
    except (TypeError, ValueError):
        return None


def status(snap, now):
    """(state, weekly %) of a snapshot: reset (its week is over: 0), stale, fresh, or none."""
    if not snap:
        return "none", None
    resets = epoch(snap.get("seven_day_resets_at"))
    if resets and resets <= now:
        return "reset", 0
    return ("stale" if now - snap.get("at", 0) > STALE_HOURS * 3600 else "fresh"), snap.get("seven_day_pct")


def five_hour(snap, now):
    """The 5-hour %, 0 once its window reset, None without a figure."""
    if not snap or snap.get("five_hour_pct") is None:
        return None
    resets = epoch(snap.get("five_hour_resets_at"))
    return 0 if resets and resets <= now else snap["five_hour_pct"]


def has_claude(cfg, session):
    """False when the session's profile lists providers without Claude: it has no config dir and no Claude figures.
    Standard library only and no import of config (this file also runs as a script); a stand-in without profiles has Claude."""
    lookup = getattr(cfg, "profile", None)
    return getattr(lookup(getattr(session, "profile", "")) if lookup else None, "has_claude", True)


def rows(cfg, now=None, sessions=None):
    """One row per Claude profile of the config's sessions; with `sessions` (names), of those sessions only, and a
    row lists only those."""
    now = time.time() if now is None else now
    by = {}
    for s in cfg.sessions:
        if sessions is not None and s.name not in sessions:
            continue
        if not has_claude(cfg, s):          # a profile without Claude has no config dir to read
            continue
        by.setdefault(profile(s.env.get("CLAUDE_CONFIG_DIR")), []).append(s.name)
    out = []
    for name, names in by.items():
        snap = read(name)
        state, pct = status(snap, now)
        out.append({"profile": name, "sessions": names, "state": state, "seven_day_pct": pct,
                    "seven_day_resets_at": (snap or {}).get("seven_day_resets_at") or None,
                    "five_hour_pct": five_hour(snap, now), "at": (snap or {}).get("at")})
    return out


def _ago(seconds):
    seconds = int(seconds)
    return f"{seconds // 86400}d{seconds % 86400 // 3600}h" if seconds >= 86400 else f"{seconds // 3600}h{seconds % 3600 // 60:02d}m"


def profiles(cfg, sessions=None):
    """{profile: config dir} of the config's sessions (of `sessions`, names, only)."""
    return {profile(s.env.get("CLAUDE_CONFIG_DIR")): s.env.get("CLAUDE_CONFIG_DIR") or "~/.claude"
            for s in cfg.sessions if (sessions is None or s.name in sessions)
            and has_claude(cfg, s)}


def probe_profiles(cfg, names, now=None, sessions=None):
    """Probe the named profiles, or (no names) every profile whose state is none or stale. Returns the probed.
    `sessions` limits it to the profiles of those sessions."""
    now = time.time() if now is None else now
    known = profiles(cfg, sessions)
    if names:
        unknown = [n for n in names if n not in known]
        if unknown:
            from .providers import views     # inside the function: this file also runs as a script
            other = views.probeless(cfg, unknown, sessions)
            missing = [n for n in unknown if n not in other]
            if missing:
                raise SystemExit(f"hk usage --probe: not a profile of the config: {', '.join(missing)}")
            raise SystemExit("hk usage --probe: " + "; ".join(f"no probe for {other[n]} ({n})" for n in unknown))
    else:
        names = [n for n in known if status(read(n), now)[0] in ("none", "stale")]
    for n in names:
        print(f"probing {n} …", flush=True)
        if probe(known[n]) is None:
            print(f"  {n}: no figure (claude did not report its limits)", flush=True)
    return names


def show(cfg, as_json=False, probe_names=None, sessions=None, split=None, hidden=""):
    """The table. A caller behind a pool wall (hk usage, which knows pools; this file does not) passes `sessions`
    (the names it may see: only their profiles are probed and listed), `split` (rows -> [(heading, rows)]) and
    `hidden` (the line that says what was left out, printed last)."""
    if probe_names is not None:
        probe_profiles(cfg, probe_names, sessions=sessions)
    now = time.time()
    from .providers import views     # inside the function: this file also runs as a script
    out = views.usage_rows(cfg, now, sessions)
    if as_json:
        print(json.dumps(out, indent=2))
        if hidden:          # the list keeps its shape: the count goes to stderr, stdout stays valid JSON
            print(hidden, file=sys.stderr)
        return 0
    kinds = any("provider" in r for r in out)       # a non-Claude provider is configured: a PROVIDER column
    print(f"{'profile':<12} " + (f"{'provider':<8} " if kinds else "")
          + f"{'week':>5} {'resets in':>10} {'5h':>5} {'measured':>9}  {'state':<6} sessions")
    for heading, group in (split(out) if split else None) or [(None, out)]:
        if heading:
            print(heading)
        for r in group:
            week = "-" if r["seven_day_pct"] is None else f"{r['seven_day_pct']}%"
            resets = epoch(r["seven_day_resets_at"])
            left = _ago(resets - now) if resets and r["state"] != "reset" else "-"
            h5 = "-" if r["five_hour_pct"] is None else f"{r['five_hour_pct']}%"
            ago = _ago(now - r["at"]) + " ago" if r["at"] else "-"
            print(f"{r['profile']:<12} " + (f"{r['provider']:<8} " if kinds else "")
                  + f"{week:>5} {left:>10} {h5:>5} {ago:>9}  {r['state']:<6} {', '.join(r['sessions'])}")
    if hidden:
        print(hidden)
    return 0


def without_shims(path):
    """PATH without mise shim directories. The status line runs on every refresh in each pane's directory, and a
    tool reached through a shim loads that project's mise env every time (2026-10-21: `jq` through a shim started an
    `op` recursion that took the user to the process limit)."""
    return ":".join(p for p in path.split(":") if not p.rstrip("/").endswith("/mise/shims"))


def statusline(argv, stdin=None, stdout=None):
    """The wrapper: record, then run `argv` (if any) with the same input; its exit code. The streams default to
    the process's own, looked up here (a process without fd 0 can still import this module)."""
    stdin = stdin or sys.stdin.buffer
    stdout = stdout or sys.stdout.buffer
    raw = stdin.read()
    try:
        record(json.loads(raw), os.environ.get("CLAUDE_CONFIG_DIR"))
    except Exception:       # never break the status line: no snapshot this refresh
        pass
    if not argv:
        return 0
    try:
        env = {**os.environ, "PATH": without_shims(os.environ.get("PATH", ""))}
        r = subprocess.run(argv, input=raw, stdout=subprocess.PIPE, timeout=10, env=env)
    except (OSError, subprocess.SubprocessError):
        return 0
    stdout.write(r.stdout)
    stdout.flush()
    return r.returncode


if __name__ == "__main__":
    sys.exit(statusline(sys.argv[1:]))
