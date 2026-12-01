# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Subagent model policy (`hk spawn-policy hook`).

A Claude Code PreToolUse hook on the Agent tool. It decides what a model policy would do with the model a
subagent asked for and appends that to a log. With `mode = "enforce"` it also refuses (a deny decision with one
instruction, exit 0) a spawn of an agent in `enforce_agents` that breaks the policy. It never rewrites a spawn, and its own
failure never blocks one: that exits 0."""
import json
import os
import re
import sys
from collections import Counter
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import agentcatalog
from . import config as config_mod
from . import inbox, pools
from . import spend

DEFAULT_TYPE = "general-purpose"
LOOKUP_TIMEOUT = 3     # seconds for the agent-name lookup: the hook runs on every Agent call
AGENT_TOOLS = {"Agent", "Task"}     # Task: the tool's older name
REVIEW = re.compile(r"\breview|recenz|przegl", re.I)     # English and Polish
SWALLOWS = re.compile(r"\|\|\s*(true|:|exit 0)\s*;?\s*$")     # the command's tail that turns any failure into 0
RISK_LINE = re.compile(r"^\s*risk-zone:\s*(\S+)[ \t]*(.*?)\s*$", re.M | re.I)     # a line of its own in the brief


def decide(policy, agent, tool_input):
    """What the policy would do with one Agent call: keep the model as asked, set the policy's, or strip it (the
    agent type's own definition sets the model). Effort counts the same way: a caller's `effort` for a type whose
    definition sets one (`catalog_effort`) is stripped; `action` is "strip-effort" when only the effort would
    go."""
    kind = tool_input.get("subagent_type") or DEFAULT_TYPE
    asked, asked_effort = tool_input.get("model"), tool_input.get("effort")
    if kind == "fork":      # a fork inherits the parent's model and shares its cache: never retargeted
        return {"subagent_type": kind, "asked": asked, "policy": None, "action": "keep",
                "asked_effort": asked_effort, "effort_action": "keep"}
    effort_action = "strip" if asked_effort and kind in policy.get("catalog_effort", []) else "keep"
    if kind in policy.get("catalog", []):
        want, action = None, "strip" if asked else "keep"
    else:
        want = _want(policy, agent, tool_input)
        # An unset model also counts as "set": the environment's default may differ from the policy.
        action = "keep" if asked == want else "set"
    if action == "keep" and effort_action == "strip":
        action = "strip-effort"
    return {"subagent_type": kind, "asked": asked, "policy": want, "action": action, "asked_effort": asked_effort,
            "effort_action": effort_action}


MODEL_RANK = {"haiku": 1, "sonnet": 2, "opus": 3, "fable": 4}


def rank(model):
    """How expensive a model is, by family: an alias or a full id `claude-<family>-...`; None when unknown."""
    if not isinstance(model, str):
        return None
    if model in MODEL_RANK:
        return MODEL_RANK[model]
    family = model.split("-")[1] if model.startswith("claude-") and model.count("-") >= 2 else None
    return MODEL_RANK.get(family)


def refusal(policy, agent, tool_input):
    """The instruction for a spawn the policy refuses, or None to allow it. It names the correct spawn and nothing
    else: a catalog type without the parameters its definition sets, or the policy model for any other type (both
    at once for a type whose definition sets only an effort). A cheaper model than the policy's passes; an unset
    one does not (the subagent may run on a larger model: a story spawn becomes context-steward's opus `story`)."""
    kind = tool_input.get("subagent_type") or DEFAULT_TYPE
    if kind == "fork":
        return None
    extra = [p for p, key in (("model", "catalog"), ("effort", "catalog_effort"))
             if tool_input.get(p) and kind in policy.get(key, [])]
    want = _want(policy, agent, tool_input)
    who = agent or "this agent"
    asked = tool_input.get("model")
    a, w = rank(asked) if asked else None, rank(want)
    model_wrong = kind not in policy.get("catalog", []) and (not asked or (a is not None and w is not None and a > w))
    effort_wrong = not model_wrong and not extra and _effort_over(policy, agent, tool_input)
    if effort_wrong:
        return (f'Spawn {kind} again with model: "{asked}" and effort: "{policy["risk_effort"]}" (the risk-zone '
                f"limit; without an effort the subagent runs on this session's).")
    if extra:
        what = " and ".join(extra)
        params = "parameters" if len(extra) > 1 else "parameter"
        text = f"{kind} sets its own {what}: spawn it again without the {what} {params}"
        if model_wrong:
            text += f' and with model: "{want}" (the subagent model policy for {who})'
        return text + "."
    if not model_wrong:
        return None
    if not asked:
        text = (f'Spawn {kind} again with model: "{want}" (the subagent model policy for {who}); without it the '
                "subagent may run on a larger model.")
    else:
        text = f'Spawn {kind} again with model: "{want}" (the subagent model policy for {who}).'
    if policy.get("risk_model") and not risk_zone(policy, tool_input)[0]:
        if RISK_LINE.search(_brief(tool_input)):
            text += (f" A line `risk-zone: <zone> <reason>` allows up to {policy['risk_model']} only for a zone "
                     f"of: {', '.join(policy['risk_zones'])}.")
        elif asked and a is not None and a <= rank(policy["risk_model"]):    # a zone said in prose is no declaration
            effort = f' with effort: "{policy["risk_effort"]}"' if policy.get("risk_effort") else ""
            text += (f" In a risk zone ({', '.join(policy['risk_zones'])}) a line of its own "
                     f"`risk-zone: <zone> <reason>` in the prompt or the description allows up to "
                     f"{policy['risk_model']}{effort}.")
    about = f"{tool_input.get('description') or ''} {tool_input.get('prompt') or ''}"
    if policy.get("reviewer_visible") and kind != "reviewer" and REVIEW.search(about):
        text += " For a code review spawn reviewer, which sets its own model."
    return text


def reviewer_visible(cwd):
    """Whether the calling session can spawn `reviewer`: its definition is in the project's `.claude/agents` (the
    session's working directory or a parent up to the project root) or in the profile's `agents` folder. The catalog
    may render it for one target only, so a hint to spawn it elsewhere would name a spawn that does not exist.
    Any error (an unreadable folder) means False: the hint is optional, the refusal is not."""
    try:
        profile = Path(os.path.expanduser(os.environ.get("CLAUDE_CONFIG_DIR") or "~/.claude"))
        places = [profile / "agents"]
        if cwd:     # the session's directory up to its project root (the first one with .git)
            for d in [Path(cwd), *Path(cwd).parents]:
                places.append(d / ".claude" / "agents")
                if (d / ".git").exists():
                    break
        return any((p / "reviewer.md").is_file() for p in places)
    except Exception:      # noqa: BLE001
        return False


def _brief(tool_input):
    return f"{tool_input.get('description') or ''}\n{tool_input.get('prompt') or ''}"


def risk_zone(policy, tool_input):
    """(zone, reason) of the first `risk-zone:` line of the brief whose zone is in `risk_zones` (without case), or
    (None, None). Off without `risk_model`."""
    if not policy.get("risk_model"):
        return None, None
    zones = {z.casefold(): z for z in policy.get("risk_zones", [])}
    for m in RISK_LINE.finditer(_brief(tool_input)):
        if m.group(1).casefold() in zones:
            return zones[m.group(1).casefold()], m.group(2)[:120]
    return None, None


def _want(policy, agent, tool_input):
    """The policy model for this spawn: the agent's, raised to `risk_model` for a brief in a risk zone (never
    lowered)."""
    want = _agent_model(policy, agent)
    if risk_zone(policy, tool_input)[0]:
        r, w = rank(policy["risk_model"]), rank(want)
        if r is not None and (w is None or r > w):
            return policy["risk_model"]
    return want


EFFORT_RANK = {e: i for i, e in enumerate(config_mod.EFFORTS)}


def _effort_over(policy, agent, tool_input):
    """Whether a spawn that uses the risk-zone exception (a model above the agent's policy model) asks for no effort
    or one above `risk_effort`. An unset effort is the parent's, which may be higher."""
    limit = policy.get("risk_effort")
    if not limit or not risk_zone(policy, tool_input)[0]:
        return False
    a, base = rank(tool_input.get("model")), rank(_agent_model(policy, agent))
    if a is None or base is None or a <= base:
        return False
    asked = tool_input.get("effort")
    return asked not in EFFORT_RANK or EFFORT_RANK[asked] > EFFORT_RANK[limit]


def _agent_model(policy, agent):
    """The policy model for an agent: its `[spawn_policy.agents]` entry (names compared without case), else the
    default."""
    by_name = {k.casefold(): v for k, v in policy.get("agents", {}).items()}
    return by_name.get((agent or "").casefold(), policy.get("default_model"))


def catalog_sets():
    """(names of the catalog agents whose definition sets a model, names of those that set an effort); ([], [])
    when there is no catalog or it cannot be read (one stderr line)."""
    return catalog_read()[:2]


def catalog_read():
    """catalog_sets() plus whether the catalog could not be read: an unreadable catalog must not refuse a spawn
    that its definitions would allow."""
    try:
        cat = agentcatalog.load()
        if not cat:
            return [], [], False
        return [n for n, a in cat.agents.items() if a.model], [n for n, a in cat.agents.items() if a.effort], False
    except agentcatalog.CatalogError as e:
        reason = e.errors[0] if e.errors else str(e)
    except Exception as e:      # noqa: BLE001 — the catalog must never make the hook fail
        reason = str(e)
    print(f"hk spawn-policy hook: agent catalog: {reason}", file=sys.stderr)
    return [], [], True


def catalog_names():
    """Names of the catalog agents whose definition sets a model (see catalog_sets)."""
    return catalog_sets()[0]


def log_dir():
    return config_mod.state_dir() / "spawn-policy"


def log(entry, now=None):
    now = now or datetime.now(UTC)
    d = log_dir()
    d.mkdir(parents=True, exist_ok=True)
    with open(d / f"log-{now:%Y-%m}.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"ts": now.isoformat(timespec="seconds"), **entry}, ensure_ascii=False) + "\n")


def hook(stdin=sys.stdin):
    """PreToolUse hook: one log line per Agent call; a deny decision on stdout for a refused spawn. Always exits 0;
    any error prints one line to stderr."""
    refused = None
    try:
        try:
            event = json.loads(stdin.read() or "null")
        except ValueError:
            event = None
        if not isinstance(event, dict) or event.get("tool_name") not in AGENT_TOOLS:
            return 0
        tool_input = event.get("tool_input")
        if not isinstance(tool_input, dict):
            tool_input = {}
        here = inbox.whoami(timeout=LOOKUP_TIMEOUT) if os.environ.get("HERDR_ENV") == "1" else None
        agent = here[1] if here else None
        extra = {}
        pool = None         # the pool of the calling agent's session; null when the config or the session is unknown
        try:
            cfg = config_mod.load(check_paths=False)
            policy = cfg.spawn_policy
            pool = pools.pool_of(cfg, here[0]) if here else None
        except config_mod.ConfigError as e:
            print(f"hk spawn-policy hook: {e}", file=sys.stderr)
            policy, extra = config_mod.spawn_policy_defaults(), {"config_error": True}
        models, efforts, catalog_error = catalog_read()
        if catalog_error:
            extra["catalog_error"] = True
        policy = {**policy, "catalog": [*policy["catalog"], *models], "catalog_effort": efforts}
        d = decide(policy, agent, tool_input)
        if policy["mode"] == "enforce" and (agent or "").casefold() in {n.casefold() for n in policy["enforce_agents"]} and not extra:
            try:
                visible = "reviewer" in policy["catalog"] and reviewer_visible(event.get("cwd"))
                refused = refusal({**policy, "reviewer_visible": visible}, agent, tool_input)
            except Exception as e:      # noqa: BLE001 — a refusal error allows the spawn and still logs it
                print(f"hk spawn-policy hook: {e}", file=sys.stderr)
                extra["refusal_error"] = True
        try:        # a log that cannot be written must not drop the refusal
            log({"session_id": event.get("session_id"), "tool_use_id": event.get("tool_use_id"), "cwd": event.get("cwd"),
                 "agent": agent, "pool": pool,
                 "subagent_type": d["subagent_type"], "description": str(tool_input.get("description") or "")[:120],
                 "asked": d["asked"], "policy": d["policy"], "action": "refused" if refused else d["action"],
                 "asked_effort": d["asked_effort"], "effort_action": d["effort_action"], "mode": policy["mode"],
                 "refused": bool(refused), **_risk_fields(policy, tool_input), **extra})
        except Exception as e:      # noqa: BLE001 — the decision is already made; only its record is lost
            print(f"hk spawn-policy hook: log: {e}", file=sys.stderr)
    except Exception as e:      # noqa: BLE001 — a hook error must not block the agent's tool call
        print(f"hk spawn-policy hook: {e}", file=sys.stderr)
        return 0
    if refused:
        # A refusal is exit 0 with a deny decision: any exit 2 of a broken launcher (a usage error, an old
        # Python) would block every spawn, and the hook command's `|| true` turns every failure into 0.
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                                 "permissionDecisionReason": f"hk spawn-policy: {refused}"}}))
    return 0


def _risk_fields(policy, tool_input):
    """The log's risk_zone and risk_reason, only when the policy has a risk model."""
    if not policy.get("risk_model"):
        return {}
    zone, reason = risk_zone(policy, tool_input)
    return {"risk_zone": zone, "risk_reason": reason}


def hook_command(launcher):
    """The settings.json command of the hook. A refusal is a deny decision on stdout with exit 0, so any failure of
    the launcher (1, 2, 127) becomes 0 and a broken install never blocks a spawn."""
    return f"{launcher} spawn-policy hook || true"


SETTINGS = ("settings.json", "settings.local.json")


def _matches_agent(matcher):
    """Whether a hook matcher sends Agent (or Task) calls to the hook: empty and `*` match every tool, any other
    value is a regular expression over the tool name."""
    m = str(matcher or "")
    if m in ("", "*"):
        return True
    if re.fullmatch(r"[A-Za-z0-9_|]+", m):      # Claude Code: plain names match exactly
        return bool(AGENT_TOOLS & set(m.split("|")))
    try:
        return any(re.search(m, name) for name in AGENT_TOOLS)
    except re.error:
        return False


def _hooks(settings):
    """The PreToolUse hooks on Agent in one settings file that run `spawn-policy hook`; only the `hooks` key is
    read (the file also holds env)."""
    try:
        hooks = json.loads(Path(settings).read_text(encoding="utf-8")).get("hooks") or {}
        return [h for m in hooks.get("PreToolUse", []) if _matches_agent(m.get("matcher"))
                for h in m.get("hooks", []) if "spawn-policy hook" in str(h.get("command", ""))]
    except (OSError, ValueError, AttributeError, TypeError):
        return []


def doctor_check(policy, dirs, check):
    """Warn for a hook command that does not end in `|| true`: a launcher that exits 2 (a usage error) would refuse
    every spawn, in any mode. With mode enforce also warn for each Claude profile that runs no blocking
    `spawn-policy hook` (none in its settings.json or settings.local.json, or only an `async` one, which cannot
    deny). A plugin's hooks.json is not read."""
    from .doctor import WARN
    for d in dirs:
        hooks = [h for name in SETTINGS for h in _hooks(Path(d) / name)]
        if any(not SWALLOWS.search(str(h.get("command", ""))) or "exit 2" in str(h.get("command", ""))
               for h in hooks if not h.get("async")):
            check(WARN, f"spawn policy: the hook command in {d} does not end in `|| true`, so a launcher that exits 2 "
                        "(a usage error) would refuse every spawn", f"set the command to: {hook_command('<launcher>')}",
                  id="spawn_policy")
        if policy.get("mode") != "enforce":
            continue
        if not hooks:
            check(WARN, f"spawn policy: enforce is on but the Claude profile {d} runs no `spawn-policy hook`, so its "
                        "agents' spawns are not refused", "docs/reference/subagent-and-message-policy.md", id="spawn_policy")
        elif all(h.get("async") for h in hooks):
            check(WARN, f"spawn policy: enforce is on but the hook in {d} is async, which cannot refuse a spawn",
                  f"set the command to: {hook_command('<launcher>')} without \"async\"", id="spawn_policy")


def _now():
    return datetime.now(UTC)


def _read(since, until):
    """Log lines with `since <= ts <= until`, from the month files that can overlap. Missing files and bad lines
    are skipped."""
    month, last = since.replace(day=1), until.replace(day=1)
    while month <= last:
        try:
            text = (log_dir() / f"log-{month:%Y-%m}.jsonl").read_text(encoding="utf-8")
        except OSError:
            text = ""
        for raw in text.splitlines():
            try:
                entry = json.loads(raw)
                ts = datetime.fromisoformat(entry["ts"])
                if ts.tzinfo is None:
                    ts = ts.replace(tzinfo=UTC)
                if isinstance(entry, dict) and since <= ts <= until:
                    yield entry
            except (ValueError, KeyError, TypeError):
                continue
        month = (month + timedelta(days=32)).replace(day=1)


def _figures(entries):
    """The counts of `entries`: (rows, risk-zone rows, total, would_change, bad_config, refused)."""
    counts, risk, total, changes, bad_config, refused = Counter(), Counter(), 0, 0, 0, 0
    for e in entries:
        total += 1
        refused += e.get("refused") is True
        changes += e.get("action") in ("set", "strip", "strip-effort", "refused")
        bad_config += e.get("config_error") is True
        counts[(e.get("agent") or "-", e.get("subagent_type"), e.get("asked") or "default", e.get("action"))] += 1
        if e.get("risk_zone"):
            risk[(e.get("agent") or "-", e["risk_zone"], e.get("risk_reason") or "", e.get("asked") or "default",
                  e.get("action"))] += 1
    rows = [{"agent": a, "subagent_type": t, "asked": m, "action": act, "count": n}
            for (a, t, m, act), n in sorted(counts.items(), key=lambda kv: (-kv[1], tuple(map(str, kv[0]))))]
    zones = [{"agent": a, "risk_zone": z, "risk_reason": why, "asked": m, "action": act, "count": n}
             for (a, z, why, m, act), n in sorted(risk.items(), key=lambda kv: (-kv[1], tuple(map(str, kv[0]))))]
    return rows, zones, total, changes, bad_config, refused


def report(days=7, as_json=False, keep=None, hidden=0, group=None):
    """Count the logged spawns of the last `days` by agent, type, model asked and action, and list the risk-zone
    declarations by agent, zone and reason (the coordinator audits them). A caller behind a pool wall passes
    `keep(entry) -> bool` (the lines it may see, applied before anything is counted, so the totals cover them only); the
    lines left out are counted (`hidden` in the JSON, a last line in the text). A person on several pools passes
    `group(entries) -> [(heading, entries)]`: the text prints one block per pool."""
    if days < 1:
        raise SystemExit("hk spawn-policy report: --days must be 1 or more")
    until = _now()
    entries = []
    for e in _read(until - timedelta(days=days), until):
        if keep and not keep(e):
            hidden += 1
        else:
            entries.append(e)
    if as_json:
        rows, zones, total, changes, bad_config, refused = _figures(entries)
        print(json.dumps({"days": days, "total": total, "would_change": changes, "config_error": bad_config,
                          "refused": refused, "rows": rows, "risk": zones, **({"hidden": hidden} if hidden else {})},
                         ensure_ascii=False, indent=2))
        return 0
    for heading, part in (group(entries) if group else None) or [(None, entries)]:     # no lines: one empty block
        if heading:
            print(heading)
        rows, zones, total, changes, bad_config, refused = _figures(part)
        for r in rows:
            print(f"{r['count']:5d}  {r['agent']}  {r['subagent_type']}  asked {r['asked']}  -> {r['action']}")
        note = f" ({bad_config} logged with a config error, default policy)" if bad_config else ""
        print(f"would change: {changes} of {total} spawns in the last {days} days{note}")
        if refused:
            print(f"refused: {refused}")
        for z in zones:
            print(f"risk zone: {z['count']}  {z['agent']}  {z['risk_zone']}  asked {z['asked']}  -> {z['action']}  "
                  f"({z['risk_reason']})")
    if hidden:
        print(pools.hidden_line(hidden, "spawn line"))
    return 0


# --- outcomes: what each subagent run cost and whether it held (HQ reads it before it picks a model) -------------

STOPPED = re.compile(r"^\s*BLOCKED\b", re.M)
VERDICT = re.compile(r"^\s*(NEED-MORE|NO-GO)\b", re.M)     # a judge's or reviewer's answer, not a failure
REDO_WINDOW = 30 * 60       # seconds: the same type and brief again within this is a redo
JOIN_WINDOW = 300           # seconds between a log line and the run's first line, for a join without tool_use_id
OUTCOMES = ("ok", "verdict", "blocked", "empty", "redo")


def outcome(last_text):
    """`blocked` when a line starts with BLOCKED; `verdict` when one starts with NEED-MORE or NO-GO; `empty` for no
    text; `ok` otherwise."""
    if STOPPED.search(last_text or ""):
        return "blocked"
    if VERDICT.search(last_text or ""):
        return "verdict"
    return "ok" if (last_text or "").strip() else "empty"


def _epoch(ts):
    return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()


def _run(f):
    """One subagent transcript: its meta, first line time, model, calls, cost and last assistant text."""
    try:
        meta = json.loads(f.with_suffix(".meta.json").read_text(encoding="utf-8"))
        meta = meta if isinstance(meta, dict) else {}
    except (OSError, ValueError):
        meta = {}
    start, model, calls, cost, last, seen = None, None, 0, 0.0, "", set()
    with open(f, encoding="utf-8", errors="ignore") as fh:
        for line in fh:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if not isinstance(d, dict):
                continue
            if start is None and d.get("timestamp"):
                try:
                    start = _epoch(d["timestamp"])
                except ValueError:
                    pass
            m = d.get("message") if d.get("type") == "assistant" else None
            if not isinstance(m, dict):
                continue
            if m.get("model") == "<synthetic>":
                last = ""                               # an API error ended the turn, not an answer
                continue
            content = [c for c in m.get("content") or [] if isinstance(c, dict)]
            text = "\n".join(c.get("text", "") for c in content if c.get("type") == "text")
            if any(c.get("type") == "tool_use" for c in content):
                last = ""                               # a run killed here has no answer, whatever it said before
            elif content and all(c.get("type") == "text" for c in content):
                last = text
            if m.get("id") and m["id"] not in seen:
                seen.add(m["id"])
                model = model or m.get("model")
                calls += 1
                cost += spend.weight(m.get("model"), m.get("usage") or {})
    return {"parent": f.parent.parent.name, "type": meta.get("agentType") or "subagent",
            "description": str(meta.get("description") or ""), "tool_use_id": meta.get("toolUseId"),
            "model": model or "?", "calls": calls, "cost": cost, "start": start or f.stat().st_mtime,
            "last_text": last, "outcome": outcome(last)}


def runs(dirs, since, until):
    """Every subagent run whose transcript changed since `since` (epoch), oldest first; a run followed by the same
    type and brief in the same parent session within REDO_WINDOW is a `redo`."""
    until = _now().timestamp() if until is None else until
    out = []
    for cdir in dirs:
        root = Path(cdir) / "projects"
        for f in sorted(root.glob("*/*/subagents/agent-*.jsonl")) if root.is_dir() else ():
            try:
                if f.stat().st_mtime < since:
                    continue
                r = _run(f)
            except OSError:
                continue
            if since <= r["start"] <= until:
                out.append(r)
    out.sort(key=lambda r: r["start"])
    for i, r in enumerate(out):
        if not r["description"].strip():
            continue                                    # no brief to compare: two runs are not known to be one task
        key = (r["parent"], r["type"], r["description"].casefold())
        if any((n["parent"], n["type"], n["description"].casefold()) == key and 0 < n["start"] - r["start"] <= REDO_WINDOW
               for n in out[i + 1:]):
            r["outcome"] = "redo"
    return out


def _join(rows, lines):
    """Attach each run's log line: by tool_use_id, else the nearest unclaimed line of the same parent session, type
    and description within JOIN_WINDOW. Returns the number of runs left without a line."""
    by_id = {e["tool_use_id"]: e for e in lines if e.get("tool_use_id")}
    claimed, unjoined = set(), 0
    for r in rows:
        line = by_id.get(r["tool_use_id"]) if r["tool_use_id"] else None
        if line is None:
            near = [(abs(datetime.fromisoformat(e["ts"]).timestamp() - r["start"]), i) for i, e in enumerate(lines)
                    if i not in claimed and not e.get("tool_use_id") and e.get("session_id") == r["parent"]
                    and e.get("subagent_type") == r["type"]
                    and str(e.get("description") or "")[:120] == r["description"][:120]]
            near = [x for x in near if x[0] <= JOIN_WINDOW]
            if near:
                i = min(near)[1]
                claimed.add(i)
                line = lines[i]
        if line is None:
            unjoined += 1
            line = {}
        r["agent"] = line.get("agent") or "-"
        r["asked"] = line.get("asked") or "default"
        r["effort"] = line.get("asked_effort") or "default"
        r["risk_zone"] = line.get("risk_zone") or None
    return unjoined


def outcomes(cfg, days=7, agent=None, as_json=False, dirs=None, hidden=0):
    """Subagent runs of the last `days` grouped by (agent, type, model, effort, risk zone): runs, cost and how they
    ended. A caller behind a pool wall passes `dirs` (the config dirs it may scan) and `hidden` (how many sessions
    that leaves out: a `hidden` key in the JSON, a last line in the text)."""
    if days < 1:
        raise SystemExit("hk spawn-policy outcomes: --days must be 1 or more")
    until = _now()
    since = until - timedelta(days=days)
    rows = runs(spend.config_dirs(cfg) if dirs is None else dirs, since.timestamp(), until.timestamp())
    lines = list(_read(since - timedelta(seconds=JOIN_WINDOW), until))
    unjoined = _join(rows, lines)
    if agent is not None:
        rows = [r for r in rows if r["agent"].casefold() == agent.casefold()]
    groups = {}
    for r in rows:
        g = groups.setdefault((r["agent"], r["type"], r["model"], r["effort"], r["risk_zone"]),
                              {"agent": r["agent"], "type": r["type"], "model": r["model"], "effort": r["effort"],
                               "risk_zone": r["risk_zone"], "runs": 0, "cost": 0.0,
                               "outcomes": dict.fromkeys(OUTCOMES, 0)})
        g["runs"] += 1
        g["cost"] += r["cost"]
        g["outcomes"][r["outcome"]] += 1
    out = sorted(groups.values(), key=lambda g: (-g["cost"], g["agent"], g["type"], g["model"]))
    for g in out:
        g["cost"] = round(g["cost"], 4)
        g["cost_per_run"] = round(g["cost"] / g["runs"], 4)
        g["ok_share"] = round((g["outcomes"]["ok"] + g["outcomes"]["verdict"]) / g["runs"], 3)    # a verdict held
    if as_json:
        print(json.dumps({"days": days, "runs": len(rows), "unjoined": unjoined, "groups": out,
                          **spend.hidden_note(hidden)}, ensure_ascii=False, indent=2))
        return 0
    for g in out:
        shares = " ".join(f"{k} {round(100 * v / g['runs'])}%" for k, v in g["outcomes"].items() if v)
        zone = f"  risk-zone {g['risk_zone']}" if g["risk_zone"] else ""
        print(f"{g['runs']:4d}  {g['agent']}  {g['type']}  {g['model']}  effort {g['effort']}{zone}  "
              f"${g['cost']:.2f} (${g['cost_per_run']:.2f}/run)  {shares}")
    print(f"{len(rows)} subagent runs in the last {days} days, {unjoined} without a spawn-log line")
    if hidden:
        print(pools.hidden_line(hidden, "session"))
    return 0
