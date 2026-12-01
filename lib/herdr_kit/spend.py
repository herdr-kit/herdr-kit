# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Where the weekly limit goes: `hk usage --breakdown`.

Reads the Claude Code transcripts (`<config dir>/projects/**/*.jsonl`) of every profile of the config and weighs each
model call by the 5.5 list prices in dollars (input, cache write for 5 min and 1 h, cache read and output per model;
Haiku has a dearer row for prompts over 100k) — the limit's own weighting is not published, so this is a proxy.
A call is split in the transcript per content block under one message id; it counts once.

Each call is labelled by profile, project, model, agent (main or the subagent's type), what woke the main turn
(prompt, cross-session message, task notification, command) and the context size. `--save-baseline` keeps the
report (tagged with the price table; `--rebaseline` re-prices it after a change); later reports show the change of the weighted cost per day against it."""
import json
import os
import re
import time
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from . import pools, usage

# Dollars per million tokens: (input, 5 min cache write, 1 h cache write, cache read, output). An unknown model is Sonnet.
PRICE = {
    "opus": (4, 5, 8, 0.20, 20),
    "sonnet": (2, 2.50, 4, 0.10, 10),
    "fable": (10, 12.50, 20, 1.00, 50),
}
HAIKU = (0.10, 0.125, 0.20, 0.01, 0.50)
HAIKU_LONG = (0.50, 0.625, 1, 0.05, 2.50)  # prompt over 100k tokens
PRICES = "5.5"  # tag of the price table above; a baseline priced with another table is not comparable
STALE = "baseline was priced with older prices; run hk usage --rebaseline"
DIMENSIONS = ("model", "profile", "project", "agent", "spawn", "trigger", "context")


@dataclass
class Call:
    mid: str
    at: float
    profile: str
    project: str
    model: str
    agent: str
    spawn: str
    trigger: str
    context: int
    cost: float


def weight(model, u):
    """List-price cost of one call in dollars."""
    inp = u.get("input_tokens", 0) or 0
    write = u.get("cache_creation_input_tokens", 0) or 0
    write_1h = (u.get("cache_creation") or {}).get("ephemeral_1h_input_tokens", 0) or 0
    read = u.get("cache_read_input_tokens", 0) or 0
    model = model or ""
    if "haiku" in model:
        price = HAIKU_LONG if inp + write + read > 100_000 else HAIKU
    else:
        price = next((p for k, p in PRICE.items() if k in model), PRICE["sonnet"])
    p_in, p_w5, p_w1, p_read, p_out = price
    return (p_in * inp + p_w5 * (write - write_1h) + p_w1 * write_1h + p_read * read
            + p_out * (u.get("output_tokens", 0) or 0)) / 1e6


def config_dirs(cfg, sessions=None):
    """The config dirs of the profiles in use. With `sessions` (names, a caller behind a pool wall): only the dirs of
    those sessions, and never a dir a session outside them also runs under (its transcripts would hold both)."""
    if sessions is None:
        return sorted({os.path.expanduser(d) for d in usage.profiles(cfg).values()})
    own = lambda s: os.path.expanduser(s.env.get("CLAUDE_CONFIG_DIR") or "~/.claude")    # noqa: E731
    claude = lambda s: usage.has_claude(cfg, s)                                          # noqa: E731
    return sorted({own(s) for s in cfg.sessions if s.name in sessions and claude(s)}
                  - {own(s) for s in cfg.sessions if s.name not in sessions and claude(s)})


def hidden_note(hidden):
    """The `hidden` key of a JSON report, or {}."""
    return {"hidden": {"sessions": hidden}} if hidden else {}


def _project(dirname):
    """A transcript folder name (`-Users-x-projects-acme`) as a short project name (`acme`)."""
    for mark in ("-projects-", "-share-"):
        if mark in dirname:
            dirname = dirname.rsplit(mark, 1)[1]
    return dirname.lstrip("-") or "?"


MESSAGE = "Another Claude session sent a message"
FROM_NAME = re.compile(r'from-name="([^"]*)"')


class Calls(list):
    """The calls of a scan, with the count of cross-session messages that woke a turn and that arrived mid-turn, and
    one record per woken turn (`turns`: sender, receiving project, profile, start, in-window main calls and cost)."""

    def __init__(self):
        super().__init__()
        self.messages = Counter({"woke a turn": 0, "arrived mid-turn": 0})
        self.turns = []


def _text(content):
    """A user entry's text: the string, or a list's first text block; None for tool results only."""
    if isinstance(content, list):
        content = next((b.get("text") for b in content if isinstance(b, dict) and b.get("type") == "text"), None)
    return content if isinstance(content, str) else None


def _trigger(content):
    """What a user entry is: a list is classified by its first text block; tool results only (None) continue the turn."""
    content = _text(content)
    if content is None:
        return None
    s = content.lstrip()
    if s.startswith(MESSAGE):
        return "cross-session message"
    if s.startswith("<task-notification"):
        return "task notification"
    if s.startswith(("<command-", "<local-command")):
        return "command"
    return "prompt"


def _epoch(ts):
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()


def scan(dirs, since, until=None):
    """Every model call between `since` and `until` (epoch) in the transcripts of these config dirs."""
    until = time.time() if until is None else until
    seen, calls = set(), Calls()
    for cdir in dirs:
        root = Path(cdir) / "projects"
        for f in sorted(root.glob("**/*.jsonl")) if root.is_dir() else ():
            if f.stat().st_mtime < since:
                continue
            rel = f.relative_to(root).parts
            sub = "subagents" in rel
            agent = spawn = "main"
            if sub:
                try:
                    meta = json.loads(f.with_suffix(".meta.json").read_text())
                    agent = meta.get("agentType") or "subagent"
                    spawn = f"{agent} ← {meta.get('model') or 'default'}"
                except (OSError, ValueError, AttributeError):
                    agent, spawn = "subagent", "subagent ← ?"
            trigger = "subagent" if sub else "prompt"
            turn = None
            with open(f, errors="ignore") as fh:
                for line in fh:
                    if '"user"' not in line and '"usage"' not in line:
                        continue
                    try:
                        d = json.loads(line)
                    except ValueError:
                        continue
                    if d.get("type") == "user" and not sub:
                        content = (d.get("message") or {}).get("content")
                        kind = _trigger(content)
                        if kind == "cross-session message":
                            calls.messages["woke a turn"] += 1
                            name = FROM_NAME.search(_text(content))
                            turn = {"sender": name.group(1) if name else "?", "project": _project(rel[0]),
                                    "profile": usage.profile(cdir), "at": _epoch(d["timestamp"]) if d.get("timestamp")
                                    else None, "calls": 0, "cost": 0.0}
                            calls.turns.append(turn)
                        else:
                            if MESSAGE in line:
                                calls.messages["arrived mid-turn"] += 1
                            if kind:
                                turn = None
                        trigger = kind or trigger
                        continue
                    if d.get("type") != "assistant" or not d.get("timestamp"):
                        continue
                    m = d.get("message") or {}
                    mid, model = m.get("id"), m.get("model", "?")
                    if not mid or mid in seen or model == "<synthetic>":
                        continue
                    at = _epoch(d["timestamp"])
                    if not since <= at <= until:
                        continue
                    seen.add(mid)
                    u = m.get("usage") or {}
                    ctx = (u.get("input_tokens", 0) + u.get("cache_creation_input_tokens", 0)
                           + u.get("cache_read_input_tokens", 0))
                    calls.append(Call(mid, at, usage.profile(cdir), _project(rel[0]), model, agent, spawn,
                                      trigger, ctx, weight(model, u)))
                    if turn is not None:
                        turn["calls"] += 1
                        turn["cost"] += calls[-1].cost
    return calls


def messages(calls, days):
    """Turns woken by a cross-session message that have a call in the window, grouped by sender → receiving project.
    Main sessions only: a subagent the turn spawned is not counted (a lower bound)."""
    turns = [t for t in calls.turns if t["calls"]]
    total = sum(t["cost"] for t in turns)
    groups = {}
    for t in turns:
        g = groups.setdefault((t["sender"], t["project"]), {"turns": 0, "calls": 0, "cost": 0.0})
        g["turns"] += 1
        g["calls"] += t["calls"]
        g["cost"] += t["cost"]
    flows = [{"sender": s, "project": p, "turns": g["turns"], "cost": g["cost"], "per_turn": g["cost"] / g["turns"],
              "calls_per_turn": g["calls"] / g["turns"], "share": 100 * g["cost"] / total if total else 0.0}
             for (s, p), g in groups.items()]
    short = [t for t in turns if t["calls"] <= 2]
    return {"days": days, "turns": len(turns), "total": total, "per_day": total / days if days else total,
            "short_turns": {"count": len(short), "cost": sum(t["cost"] for t in short)},
            "flows": sorted(flows, key=lambda f: -f["cost"])}


def _bucket(ctx):
    k = min(ctx // 100_000, 9)
    return f"≥ {k * 100}k" if k == 9 else f"{k * 100}–{k * 100 + 100}k"


def _minute(t):
    return datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M")


def breakdown(calls, days):
    if days < 1:
        raise SystemExit("hk usage --breakdown: --days must be 1 or more")
    total = sum(c.cost for c in calls) or 1.0
    at = [c.at for c in calls]
    report = {"days": days, "calls": len(calls), "total": round(sum(c.cost for c in calls), 4),
              "per_day": sum(c.cost for c in calls) / days,
              "first": _minute(min(at)) if at else None, "last": _minute(max(at)) if at else None,
              "messages": dict(getattr(calls, "messages", {}))}
    for dim in DIMENSIONS:
        acc = Counter()
        for c in calls:
            acc[_bucket(c.context) if dim == "context" else getattr(c, dim)] += c.cost
        report[dim] = {k: round(v / total * 100, 2) for k, v in acc.most_common()}
    return report


def baseline_path():
    return usage.directory() / "baseline.json"


def save_baseline(report, path=None):
    path = Path(path or baseline_path())
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(dict(report, prices=PRICES, saved_at=int(time.time())), ensure_ascii=False, indent=1))
    tmp.replace(path)
    return path


def load_baseline(path=None):
    try:
        return json.loads(Path(path or baseline_path()).read_text())
    except (OSError, ValueError):
        return None


def stale(baseline):
    """A baseline priced with another price table than the current one (or an untagged one)."""
    return bool(baseline) and baseline.get("prices") != PRICES


def rebaseline(cfg, path=None, dirs=None):
    """Re-price the baseline's own first..last window (UTC minutes, as `breakdown` writes them) at current prices."""
    path = Path(path or baseline_path())
    old = load_baseline(path)
    if not old:
        raise SystemExit("hk usage --rebaseline: no baseline to re-price (save one with --breakdown --save-baseline)")
    try:
        since = datetime.strptime(old["first"], "%Y-%m-%dT%H:%M").replace(tzinfo=timezone.utc).timestamp()
        until = datetime.strptime(old["last"], "%Y-%m-%dT%H:%M").replace(tzinfo=timezone.utc).timestamp() + 59.999
    except (KeyError, TypeError, ValueError):
        raise SystemExit("hk usage --rebaseline: the baseline has no first/last window to re-scan") from None
    calls = scan(config_dirs(cfg) if dirs is None else dirs, since=since, until=until)
    if not calls:
        raise SystemExit("hk usage --rebaseline: the re-scan found no calls in the baseline window "
                         "(transcripts pruned?); baseline left unchanged")
    report = breakdown(calls, old.get("days") or 7)
    per_day = old.get("per_day")
    before = f"{per_day:.1f}/day" if isinstance(per_day, (int, float)) else "?"
    backup = path.with_name(f"{path.name}.bak-{datetime.now().strftime('%Y%m%dT%H%M')}")
    backup.write_bytes(path.read_bytes())
    save_baseline(report, path)
    print(f"baseline re-priced for {report['first']}..{report['last']} UTC: {before} -> "
          f"{report['per_day']:.1f}/day; old file kept as {backup}")
    return 0


def change(report, baseline):
    """Change of the weighted cost per day against the baseline, in percent; None without one."""
    if not baseline or not baseline.get("per_day") or stale(baseline):
        return None
    return (report["per_day"] / baseline["per_day"] - 1) * 100


def show_messages(cfg, days=7, as_json=False, dirs=None, hidden=0):
    """`hk usage --messages`: turns woken by a cross-session message, per sender → receiving project. A caller behind
    a pool wall passes `dirs` (the config dirs it may see) and `hidden` (how many sessions that leaves out)."""
    if days < 1:
        raise SystemExit("hk usage --messages: --days must be 1 or more")
    now = time.time()
    report = messages(scan(config_dirs(cfg) if dirs is None else dirs, since=now - days * 86400, until=now), days)
    if as_json:
        print(json.dumps({**report, **hidden_note(hidden)}, ensure_ascii=False, indent=1))
        return 0
    print(f"last {days} days: {report['turns']} woken turns, ${report['total']:.2f} list price "
          f"(${report['per_day']:.2f}/day); subagents not included")
    s = report["short_turns"]
    print(f"short turns (≤2 calls): {s['count']}, ${s['cost']:.2f}")
    for f in report["flows"][:20]:
        print(f"  {f['sender']} → {f['project']}  {f['turns']} turns  ${f['cost']:.2f}  ${f['per_turn']:.3f}/turn  "
              f"{f['calls_per_turn']:.1f} calls/turn  {f['share']:.1f}%")
    if hidden:
        print(pools.hidden_line(hidden, "session"))
    return 0


def show(cfg, days=7, as_json=False, save=False, dirs=None, hidden=0):
    """`hk usage --breakdown`. A caller behind a pool wall passes `dirs` and `hidden` (see show_messages); it also
    gets no comparison with the shared baseline, which holds the totals of every pool."""
    if days < 1:
        raise SystemExit("hk usage --breakdown: --days must be 1 or more")
    now = time.time()
    report = breakdown(scan(config_dirs(cfg) if dirs is None else dirs, since=now - days * 86400, until=now), days)
    base = None if hidden else load_baseline()
    report["change_pct"] = change(report, base)
    report["baseline_stale"] = stale(base)
    if save:
        report["baseline"] = str(save_baseline(report))
    if as_json:
        print(json.dumps({**report, **hidden_note(hidden)}, ensure_ascii=False, indent=1))
        return 0
    ch = report["change_pct"]
    print(f"last {days} days: {report['calls']} model calls, weighted cost {report['per_day']:.1f}/day (list price)"
          + ("" if ch is None else f", {ch:+.0f}% against the baseline"))
    if report["baseline_stale"]:
        print(STALE)
    if report["first"]:
        print(f"calls from {report['first']} to {report['last']} UTC")
    m = report["messages"]
    print(f"cross-session messages: {m.get('woke a turn', 0)} woke a turn, {m.get('arrived mid-turn', 0)} arrived"
          " mid-turn (those count under the trigger of the turn they joined, so the share below is a lower bound)")
    for dim in DIMENSIONS:
        print(f"\n{dim}")
        for k, v in list(report[dim].items())[:12]:
            print(f"  {v:5.1f}%  {k}")
    if save:
        print(f"\nbaseline saved: {report['baseline']}")
    if hidden:
        print(pools.hidden_line(hidden, "session"))
    return 0
