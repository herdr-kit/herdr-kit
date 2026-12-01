# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT
"""The model guard: a running Claude agent runs the model and effort the config names for it.

A claude agent started without `--model` takes the profile's default model (`model` in settings.json, shared by every
profile), so a changed default moves a whole fleet at the next handoff. The config is the one place that names the
model: `sweep` compares the `--model`/`--effort` of each agent's claude process with it, `note` logs and alarms once per
process and problem, `unpinned` lists the agents the config leaves without a model."""

import glob
import json
import os
import time
from pathlib import Path

from . import compact, config as config_mod, herdr, providers, restart
from .compact import iso, log, root, write_atomic

SWEEP_SECONDS = 300
_last = [0.0]


def flags(argv):
    """{"model": value or None, "effort": value or None} of a claude argv (`--x V` and `--x=V`, the last one wins)."""
    out = {"model": None, "effort": None}
    args = list(argv or [])
    for i, a in enumerate(args):
        for key in out:
            if a == f"--{key}" and i + 1 < len(args):
                out[key] = args[i + 1]
            elif a.startswith(f"--{key}="):
                out[key] = a.split("=", 1)[1]
    return out


def live_model(cdir, sid):
    """The model of the newest reply of the main conversation (not a subagent's) in the transcript of session `sid`
    under the profile `cdir`, or None."""
    if not sid:
        return None
    best = None
    for path in glob.glob(str(Path(cdir) / "projects" / "*" / f"{glob.escape(sid)}.jsonl")):
        try:
            with open(path, "rb") as fh:
                fh.seek(0, os.SEEK_END)
                fh.seek(max(0, fh.tell() - compact.TAIL_BYTES))
                lines = fh.read().splitlines()
        except OSError:
            continue
        for raw in reversed(lines):
            if b'"model"' not in raw:
                continue
            try:
                e = json.loads(raw)
            except ValueError:
                continue
            model = (e.get("message") or {}).get("model") if e.get("type") == "assistant" else None
            if model and model != "<synthetic>" and not e.get("isSidechain"):
                best = model
                break
    return best


def same(want, got):
    """Whether the model `got` (an alias or a full id) is the one `want` names: `opus` is `claude-opus-5-5`."""
    if want == got:
        return True
    parts = str(got).lower().split("[")[0].split("-")
    return str(want).lower().split("[")[0] in parts


def expected(cfg, session, agent):
    """The configured {"model", "effort"} of the agent `agent` in `session` (None for what the config leaves unset)."""
    return flags(restart.configured_model(cfg, session, agent))


def problem(want, got):
    """Why the running flags differ from the configured ones, or "" when they match.
    A configured value that is missing from the process is the inherited default; one that differs is a wrong one.
    The model of the live conversation (`got["live"]`), when known, is the one that counts."""
    why = []
    live = got.get("live")
    if want["model"] is None and (live or got["model"]) is not None:
        why.append(f"no model configured, the process runs {live or got['model']}")
    for key in ("model", "effort"):
        have = (live or got[key]) if key == "model" else got[key]
        if want[key] is None or (same(want[key], have) if key == "model" and have else have == want[key]):
            continue
        if have is None:
            why.append(f"{key} {want[key]} configured, the process has no --{key} (it takes the profile default)")
        else:
            why.append(f"{key} {want[key]} configured, the process runs {have}")
    return "; ".join(why)


def sweep(cfg, probe=None, live=None, sessions=None):
    """One row per running claude agent: session, agent, pid, want, got, problem. `probe(session, pane)` is the
    pane's claude process ({argv, pid}) or None, restart.claude_process by default; `live(session, sid)` the model
    of its conversation, from the transcript by default. `sessions` limits the sweep (default: every session)."""
    probe = probe or restart.claude_process
    live = live or (lambda s, sid: live_model(compact.claude_dir(s), sid))
    rows = []
    running = herdr.sessions()
    for s in cfg.sessions if sessions is None else sessions:
        if not running.get(s.name, {}).get("running"):
            continue
        for ag in herdr.result(s.name, "agent", "list", check=False).get("agents", []):
            if ag.get("agent") != "claude" or not ag.get("pane_id") or not ag.get("name"):
                continue
            proc = probe(s.name, ag["pane_id"])
            if not proc:
                continue
            want, got = expected(cfg, s.name, ag["name"]), flags(proc.get("argv"))
            got["live"] = live(s, (ag.get("agent_session") or {}).get("value") or "")
            rows.append({"session": s.name, "agent": ag["name"], "pid": proc.get("pid"), "want": want, "got": got,
                         "problem": problem(want, got)})
    return rows


def provider_rows(cfg, sessions=None):
    """One row per running agent of a kind other than Claude, only when a non-Claude provider is configured: its live
    pair (the model the adapter reads from the conversation, else `-`), no want and no problem. The guard is Claude's:
    these rows never make `hk models` fail and the sweep (`sweep`, `tick`) never sees them."""
    if not providers.configured(cfg):
        return []
    from .providers import views
    rows = []
    running = herdr.sessions()
    for s in cfg.sessions if sessions is None else sessions:
        if not running.get(s.name, {}).get("running"):
            continue
        for ag in herdr.result(s.name, "agent", "list", check=False).get("agents", []):
            kind, name = ag.get("agent"), ag.get("name") or ag.get("pane_id")
            if not views.is_other(kind) or not name:
                continue
            live = views.live_model(cfg, s, kind, (ag.get("agent_session") or {}).get("value") or "")
            rows.append({"session": s.name, "agent": name, "provider": kind, "pid": None,
                         "want": {"model": None, "effort": None}, "got": {"model": live, "effort": None, "live": live},
                         "problem": None})
    return rows


def unpinned(cfg):
    """(session, agent) of every claude agent the config leaves without a model: it would take the profile default."""
    out = []
    for proj in cfg.projects:
        if proj.agent != "claude":
            continue
        for _, display in config_mod.pane_agents(proj, max(proj.pane_count, len(proj.agents))):
            model = proj.models.get(display, proj.model_default)[0]
            if not model:
                out.append(f"{proj.name}/{display}")
    return out


def note(rows, alarm=compact.alarm, path=None):
    """Log every problem row; alarm once per (session, agent, pid, problem), kept in model-guard.json. Returns the rows
    that raised a new alarm."""
    path = path or root() / "model-guard.json"
    try:
        seen = json.loads(path.read_text())
        seen = seen if isinstance(seen, dict) else {}
    except (OSError, ValueError):
        seen = {}
    fresh = []
    live = {f"{r['session']}/{r['agent']}" for r in rows}
    seen = {k: v for k, v in seen.items() if k in live}     # an agent that is gone is forgotten
    for r in rows:
        key = f"{r['session']}/{r['agent']}"
        sig = f"{r['pid']}:{r['problem']}"
        if not r["problem"]:
            seen.pop(key, None)
            continue
        log({"at": iso(time.time()), "session": r["session"], "agent": r["agent"], "action": "model_drift",
             "pid": r["pid"], "reason": r["problem"]})
        if seen.get(key) != sig:
            seen[key] = sig
            fresh.append(r)
    write_atomic(path, json.dumps(seen))   # before the alarms: a failing alarm is not retried forever
    for r in fresh:
        try:
            alarm(r["session"], f"{r['agent']}: {r['problem']}. hk models; hk restart {r['agent']} --fresh")
        except Exception:                  # noqa: BLE001 - the log entry and the returned rows still say it
            pass
    return fresh


def tick(cfg, now=None, probe=None, alarm=compact.alarm):
    """The compact tick's guard: a sweep at most every SWEEP_SECONDS. Returns the new alarms."""
    now = time.time() if now is None else now
    if now - _last[0] < SWEEP_SECONDS:
        return []
    _last[0] = now
    return note(sweep(cfg, probe), alarm)


def render(rows):
    lines = []
    for r in rows:
        w, g = r["want"], r["got"]
        lines.append(f"{r['session']}/{r['agent']:<22} want {w['model'] or '-'} {w['effort'] or '-'}"
                     f"  has {g.get('live') or g['model'] or ('-' if r.get('provider') else 'default')} {g['effort'] or '-'}"
                     + (f"  [{r['provider']}]" if r.get("provider") else "")
                     + (f"   ! {r['problem']}" if r["problem"] else ""))
    return "\n".join(lines)
