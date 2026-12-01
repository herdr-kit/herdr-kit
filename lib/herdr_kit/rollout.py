# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Rollout checks for a plugin release: `hk activate classify`,
`exercise` and `soak`.

- `classify`: the impact class of each recently updated plugin from the diff between the version agents
  ran before and the installed one, not from semver. A = docs, skills, agents, commands only; B = hook
  code changed, no blocking hook; C = a blocking hook (one that can deny or block) or its library changed;
  `normal` = MCP/LSP server or monitor changed, or a major version (a person decides). No previous
  version left on disk to compare counts as C. Also the quiet window: minutes since the newest install.
- `exercise`: synthetic cases for a guard (`~/.local/share/herdr-kit/exercises/<plugin>.json`, also read from
  the older `~/.config/herdr-kit/exercises/`: a list of
  {name, hook, input, expect: deny|allow, files?, requires?, env?}), run against the hook scripts of the
  installed version with HOME, XDG_* and the working directory in a scratch directory (only the user's
  `<[activate] plugin_config_dir>/<plugin>.json` copied in; `files` written to the work dir), so no real log or state is
  written. Each case must be denied or allowed as expected; a missing requirement or a hook that fails
  open is "cannot-evaluate", never a pass.
- `soak`: per agent, tool calls and hook errors or blocks in its transcript from the later of a time and
  when the agent loaded its plugins (events before that say nothing about the version under soak), the
  events a ring needs before promotion.
Read-only towards agents: nothing here types into a pane."""
import filecmp
import glob
import json
import os
import re
import subprocess
import sys
import tempfile
import time
from datetime import datetime
from pathlib import Path

from . import activate, compact, config as config_mod, herdr, pools as pools_mod, usage

# [activate] defaults (config.load merges the user's). MARKETPLACE: "" = every marketplace (classify looks at all
# user-scope plugins; a bare plugin name is matched by name across marketplaces); a name limits both to it.
# PLUGIN_CONFIG_DIR: "" = nothing copied; a folder = an exercise copies the user's <dir>/<plugin>.json into its
# scratch home.
MARKETPLACE = ""
PLUGIN_CONFIG_DIR = ""
QUIET_MINUTES = 60
SOAK = {  # class: (ring 0+1, ring 2a) as (minutes, events): the minimum soak before the next ring; 2b uses 2a's
    "A": ((15, 0), (0, 0)),
    "B": ((60, 20), (60, 0)),
    "C": ((120, 50), (120, 30)),  # 2a: 30 calls, its agents can idle for hours
}
SKIP = {".orphaned_at", "CHANGELOG.md", "README.md", "package-lock.json"}
SKIP_DIRS = {"tests", "test", "__tests__", "node_modules", ".git", "docs", "plans", ".in_use"}
CONTENT_DIRS = ("skills", "agents", "commands", "output-styles")
HOOK_DIRS = ("hooks/", "lib/", "scripts/", "bin/")
DENY = re.compile(r"permissionDecision|[\"']deny[\"']|\bdeny\(|[\"']block[\"']|BLOCKED|"
                  r"\b(?:exit|return)\s*\(?\s*2\b|exitCode\s*=\s*2\b")
INTERPRETERS = {".mjs": "node", ".js": "node", ".cjs": "node", ".py": "python3", ".sh": "sh"}


def cache_dir(cdir, pid):
    name, _, market = pid.partition("@")
    return Path(cdir) / "plugins" / "cache" / market / name


def files(root):
    out = set()
    for dirpath, dirnames, names in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for n in names:
            if n not in SKIP:
                out.add(os.path.relpath(os.path.join(dirpath, n), root))
    return out


def changed_files(old, new):
    a, b = files(old), files(new)
    return sorted((a ^ b) | {f for f in a & b if not filecmp.cmp(Path(old) / f, Path(new) / f, shallow=False)})


def manifest(root):
    try:
        return json.loads((Path(root) / ".claude-plugin" / "plugin.json").read_text())
    except (OSError, ValueError):
        return {}


def blocking(root, rel):
    try:
        text = (Path(root) / rel).read_text(errors="replace")
    except OSError:
        return False
    return bool(DENY.search(text))


def major(v):
    try:
        return int(str(v).split(".")[0])
    except ValueError:
        return None


def vkey(v):
    return tuple(int(x) if x.isdigit() else -1 for x in str(v).split("."))


def previous(cdir, pid, current):
    """The version before `current` still on disk (highest lower version folder), or None."""
    base = cache_dir(cdir, pid)
    older = [p.name for p in base.iterdir() if p.is_dir() and vkey(p.name) < vkey(current)] if base.is_dir() else []
    return max(older, key=vkey) if older else None


def classify(cdir, pid, current, old=None):
    """{"class", "old", "new", "reasons"} for one plugin update."""
    base = cache_dir(cdir, pid)
    new = base / current
    old = old or previous(cdir, pid, current)
    out = {"plugin": pid, "old": old, "new": current, "reasons": []}
    if not new.is_dir():
        return {**out, "class": "C", "reasons": ["installed version not on disk"]}
    if old is None or not (base / old).is_dir():
        return {**out, "class": "C", "reasons": ["no previous version on disk to compare"]}
    diff = changed_files(base / old, new)
    m_old, m_new = manifest(base / old), manifest(new)
    if major(old) is not None and major(current) is not None and major(current) > major(old):
        out["reasons"].append(f"major {old} → {current}")
    for key in ("mcpServers", "lspServers", "monitors"):
        if m_old.get(key) != m_new.get(key):
            out["reasons"].append(f"{key} changed in plugin.json")
    for f in diff:
        if f in (".mcp.json", ".lsp.json") or f.startswith("monitors/"):
            out["reasons"].append(f"{f} changed")
    if out["reasons"]:
        return {**out, "class": "normal", "changed": diff}
    code = [f for f in diff if not f.endswith(".md") and not f.startswith(CONTENT_DIRS)
            and f not in (".claude-plugin/plugin.json",)]
    if m_old.get("hooks") != m_new.get("hooks"):
        code.append(".claude-plugin/plugin.json (hooks)")
    if not code:
        return {**out, "class": "A", "changed": diff, "reasons": ["docs, skills, agents or commands only"]}
    hooks = [f for f in code if f.startswith(HOOK_DIRS)]
    guard = [f for f in hooks if blocking(new, f) or blocking(base / old, f)]
    has_guard = any(blocking(new, f) for f in files(new) if f.startswith(HOOK_DIRS) and not f.endswith(".json"))
    wiring = "hooks/hooks.json" in diff or m_old.get("hooks") != m_new.get("hooks")
    libs = [f for f in hooks if f.startswith("lib/")]
    if guard or (has_guard and (libs or wiring)):
        why = guard or libs or ["hook wiring (hooks.json or plugin.json hooks) in a plugin with a blocking hook"]
        return {**out, "class": "C", "changed": diff, "reasons": [f"blocking hook code: {', '.join(why[:5])}"]}
    return {**out, "class": "B", "changed": diff, "reasons": [f"hook code: {', '.join(code[:5])}"]}


def in_market(pid, market):
    """True when the plugin id is in `market`, or for every id when `market` is empty (no filter)."""
    return not market or pid.endswith("@" + market)


def updated(cdir, market, since):
    """[(plugin id, version, updated epoch)] of the marketplace's (every one's when empty) user-scope plugins updated
    after `since`."""
    return [(p, v, t) for p, v, t in activate.installed(cdir) if in_market(p, market) and t > since]


def quiet_minutes(cdir, market, now):
    times = [t for p, v, t in activate.installed(cdir) if in_market(p, market)]
    return round((now - max(times)) / 60) if times else None


def soak_text(cls):
    if cls not in SOAK:
        return "normal change: the owner decides"
    (m01, e01), (m2, e2) = SOAK[cls]
    ring01 = f"rings 0+1 ≥{m01} min" + (f" and ≥{e01} events" if e01 else "")
    ring2 = f"2a ≥{m2} min" + (f" and ≥{e2} tool calls" if e2 else "") if m2 or e2 else "2a right after"
    return ring01 + (", synthetic exercise in a sandbox session" if cls == "C" else "") + f"; {ring2}; then 2b"


def pool_sessions(cfg, who=None):
    """(sessions, hidden) of the plugin caches `who` (a pools.Caller; default: the caller) may read: an agent the sessions
    of its pool (and the pools it sees), a person and a single pool every session; `hidden` counts the others. A session
    whose profile takes no Claude has no plugin cache and is left out."""
    seen, hidden = pools_mod.visible(cfg, who or pools_mod.caller(cfg), cfg.sessions, lambda s: pools_mod.pool_of(cfg, s.name))
    return [s for s in seen if usage.has_claude(cfg, s)], hidden


def classify_cmd(cfg, market=None, days=2, as_json=False, now=None, who=None):
    """Impact class of each recently updated plugin. `who` sets what the pool wall shows: an agent reads the plugin
    caches of the sessions of its pool only, a last line (on stderr for `--json`, whose dict gets `hidden`) counts the
    sessions left out; a person sees every cache."""
    now = time.time() if now is None else now
    market = market or cfg.activate["marketplace"]
    seen, out, quiets = set(), [], []
    sessions, hidden = pool_sessions(cfg, who)
    for s in sessions:
        cdir = compact.claude_dir(s)
        key = (cdir / "plugins").resolve()
        if key in seen:
            continue
        seen.add(key)
        for pid, version, at in updated(cdir, market, now - days * 86400):
            r = classify(cdir, pid, version)
            out.append({**r, "installed": activate.local(at), "soak": soak_text(r["class"])})
        q = quiet_minutes(cdir, market, now)
        if q is not None:
            quiets.append(q)
    quiet = min(quiets, default=None)              # the newest install in any plugin cache counts
    left_out = pools_mod.hidden_line(hidden, "session")
    if as_json:
        print(json.dumps({"quiet_minutes": quiet, "plugins": out, **({"hidden": hidden} if hidden else {})}, indent=1))
        if left_out:
            print(left_out, file=sys.stderr)
        return out
    for r in out:
        print(f"{r['plugin']:<34} {str(r['old']):>8} → {r['new']:<8} class {r['class']:<6} {'; '.join(r['reasons'])}")
        print(f"{'':34} soak: {r['soak']}")
    which = f"{market} " if market else ""
    if not out:
        print(f"no {which}plugin updated in the last {days} day(s)")
    if quiet is not None:
        ok = "ok" if quiet >= QUIET_MINUTES else f"wait {QUIET_MINUTES - quiet} min"
        print(f"quiet window: {quiet} min since the newest {which}install ({ok}, needs {QUIET_MINUTES})")
    if left_out:
        print(left_out)
    return out


def exercises_dirs():
    """Where exercise cases are looked up, first match wins: the data dir (new cases go here), then the
    config dir where older installs kept them (read only; nothing is moved)."""
    return [config_mod.data_dir() / "exercises", config_mod.config_dir() / "exercises"]


def exercises_path(plugin):
    name = f"{plugin.split('@')[0]}.json"
    dirs = exercises_dirs()
    return next((d / name for d in dirs if (d / name).is_file()), dirs[0] / name)


def decision(stdout, code):
    """'deny' or 'allow' from a hook's exit code and JSON output."""
    if code == 2:
        return "deny"
    try:
        out = json.loads(stdout or "{}")
    except ValueError:
        return "allow"
    spec = out.get("hookSpecificOutput") or {}
    if spec.get("permissionDecision") == "deny" or out.get("decision") == "block":
        return "deny"
    return "allow"


CANNOT = "cannot-evaluate"
ERROR = "error"


def scratch_env(scratch, plugin_name, plugin_config_dir=None):
    """(home, work dir, env) for one case: HOME and XDG_* inside `scratch`, so a hook writes no real log or
    state; only the user's own declaration `<plugin_config_dir>/<plugin>.json` (also without `-plugin`) is
    copied in, to the same place under the scratch home."""
    home, work = Path(scratch) / "home", Path(scratch) / "work"
    work.mkdir(parents=True, exist_ok=True)
    real_dir = plugin_config_dir if plugin_config_dir is not None else PLUGIN_CONFIG_DIR
    real_dir = Path(config_mod.expand(real_dir)) if real_dir else None
    try:
        rel = real_dir.relative_to(config_mod.home()) if real_dir else None   # none set: nothing to copy
    except ValueError:
        rel = None                                 # outside HOME: nothing to mirror into the scratch home
    for name in {plugin_name, plugin_name.removesuffix("-plugin")} - {""} if rel else ():   # agentic-roles-plugin → agentic-roles.json
        real = real_dir / f"{name}.json"
        if real.is_file():
            (home / rel).mkdir(parents=True, exist_ok=True)
            (home / rel / real.name).write_text(real.read_text())
    drop = {"HOME", "CLAUDE_CONFIG_DIR", "CLAUDE_PROJECT_DIR"}
    env = {k: v for k, v in os.environ.items() if k not in drop and not k.startswith("XDG_")}
    env.update(HOME=str(home), XDG_CONFIG_HOME=str(home / ".config"), XDG_STATE_HOME=str(home / ".local" / "state"),
               XDG_CACHE_HOME=str(home / ".cache"), XDG_DATA_HOME=str(home / ".local" / "share"),
               CLAUDE_PROJECT_DIR=str(work))
    return home, work, env


def run_case(root, case, plugin_name="", scratch=None, plugin_config_dir=None):
    """(deny | allow | cannot-evaluate | error, detail), never a pass or a block by accident: cannot-evaluate
    when something the case `requires` is missing in the scratch home/work dir or the hook let the command
    through while complaining (stderr or a systemMessage: a hook that fails open); error when the script is
    missing or exits other than 0/2."""
    if scratch is None:
        with tempfile.TemporaryDirectory() as tmp:
            return run_case(root, case, plugin_name, tmp, plugin_config_dir)
    script = Path(root) / case["hook"]
    if not script.is_file():
        return ERROR, f"no hook script {case['hook']} in {root}"
    interp = INTERPRETERS.get(script.suffix)
    home, work, env = scratch_env(scratch, plugin_name, plugin_config_dir)
    for rel, content in (case.get("files") or {}).items():      # e.g. an opt-in declaration
        (work / rel).parent.mkdir(parents=True, exist_ok=True)
        (work / rel).write_text(content if isinstance(content, str) else json.dumps(content))
    for need in case.get("requires") or []:
        path = home / need[2:] if need.startswith("~/") else work / need
        if not path.exists():
            return CANNOT, f"missing {need} (not in the scratch home or work dir)"
    payload = {"session_id": "hk-exercise", "cwd": str(work), **case["input"]}
    proc = subprocess.run([interp, str(script)] if interp else [str(script)], input=json.dumps(payload),
                          capture_output=True, text=True, cwd=work, timeout=30,
                          env={**env, "CLAUDE_PLUGIN_ROOT": str(root), **case.get("env", {})})
    got = decision(proc.stdout, proc.returncode)
    detail = (proc.stdout.strip() or proc.stderr.strip())[:300]
    if proc.returncode not in (0, 2):
        return ERROR, f"exit {proc.returncode}: {proc.stderr.strip()[:300]}"
    try:
        loud = "systemMessage" in json.loads(proc.stdout or "{}")
    except ValueError:
        loud = False
    if got == "allow" and (loud or proc.stderr.strip()):
        return CANNOT, f"hook complained and let it through: {(proc.stderr.strip() or proc.stdout.strip())[:300]}"
    return got, detail


def plugin_id(cfg, plugin, market, sessions=None):
    """`name@marketplace` for `plugin`, or None (with the reason printed) when a bare name with no marketplace
    matches no installed plugin or plugins in several marketplaces. Only the plugin caches of `sessions` (default:
    every session) are looked at."""
    if "@" in plugin:
        return plugin
    if market:
        return f"{plugin}@{market}"
    ids = sorted({p for s in (cfg.sessions if sessions is None else sessions) if usage.has_claude(cfg, s)
                  for p, _, _ in activate.installed(compact.claude_dir(s)) if p.split("@")[0] == plugin})
    if len(ids) == 1:
        return ids[0]
    if not ids:
        print(f"{plugin}: not installed in any session's plugin cache (name it as name@marketplace, or set "
              "[activate] marketplace)")
    else:
        print(f"{plugin}: installed from several marketplaces ({', '.join(ids)}); name one as name@marketplace")
    return None


def plugin_roots(sessions, pid):
    """{plugin root folder: version} of `pid` in every distinct plugin cache of `sessions`."""
    roots = {}
    for s in sessions:
        cdir = compact.claude_dir(s)
        version = next((v for p, v, t in activate.installed(cdir) if p == pid), None)
        if version:
            roots.setdefault((cache_dir(cdir, pid) / str(version)).resolve(), version)
    return roots


def exercise(cfg, plugin, as_json=False, market=None, who=None):
    """Run the synthetic cases of a plugin against its installed version. Returns True when all pass. A bare
    name is taken from `market` ([activate] marketplace by default); with no marketplace set, it must match
    exactly one installed plugin id by name. `who` sets what the pool wall shows: the hook scripts run are those of the
    plugin caches of the caller's pool (an agent), or of every pool (a person); a plugin installed only in another
    pool answers like one installed nowhere, and a last line (on stderr for `--json`) counts the sessions left out."""
    sessions, hidden = pool_sessions(cfg, who)
    left_out = pools_mod.hidden_line(hidden, "session")

    def end(ok=False):
        if left_out:
            print(left_out, file=sys.stderr if as_json else sys.stdout)
        return ok
    pid = plugin_id(cfg, plugin, market or cfg.activate["marketplace"], sessions)
    if pid is None:
        return end()
    roots = plugin_roots(sessions, pid)
    if hidden and not roots:                       # nothing of this plugin in view: no word about its exercise files
        print(f"{pid}: not installed in any session's plugin cache")
        return end()
    path = exercises_path(pid)
    try:
        cases = json.loads(path.read_text())
    except (OSError, ValueError) as err:
        print(f"no exercise for {pid}: {path} ({err.__class__.__name__}); looked in "
              f"{', '.join(str(d) for d in exercises_dirs())}")
        return end()
    kinds = {c.get("expect") for c in cases}
    if not {"deny", "allow"} <= kinds:
        print(f"{pid}: the exercise needs at least one must-block (deny) and one must-pass (allow) case; has {sorted(kinds)}")
        return end()
    results = []
    if not roots:
        print(f"{pid}: not installed in any session's plugin cache")
        return end()
    for root, version in roots.items():
        for case in cases:
            try:
                got, out = run_case(root, case, pid.split("@")[0],
                                    plugin_config_dir=cfg.activate["plugin_config_dir"])
            except (OSError, subprocess.TimeoutExpired) as err:
                got, out = ERROR, str(err)[:300]
            name = case.get("name", case["hook"]) + (f" [{version}]" if len(roots) > 1 else "")
            results.append({"name": name, "expect": case["expect"], "got": got, "ok": got == case["expect"],
                            "output": out})
    version = ", ".join(sorted(set(roots.values())))
    ok = bool(results) and all(r["ok"] for r in results)
    who = who or pools_mod.caller(cfg)
    # The line names a plugin of the caller's pool: it carries the pool (an agent's own; none for a person, so that only a
    # person reads it back on several pools), and an old line without one counts as `default` (`pools.logged_pool`).
    at_pool = {"pool": who.pool if who.kind == "agent" else None} if pools_mod.multi(cfg) else {}
    compact.log({"at": compact.iso(time.time()), "action": "exercise_passed" if ok else "exercise_failed",
                 "kind": "activate", "reason": f"{pid} {version}: "
                 f"{sum(r['ok'] for r in results)}/{len(results)} cases", **at_pool})
    if as_json:
        print(json.dumps({"plugin": pid, "version": version, "ok": ok, "cases": results,
                          **({"hidden": hidden} if hidden else {})}, indent=1))
    else:
        for r in results:
            mark = "ok  " if r["ok"] else "N/A " if r["got"] == CANNOT else "ERR " if r["got"] == ERROR else "FAIL"
            extra = f" ({r['output']})" if r["got"] in (CANNOT, ERROR) else ""
            print(f"{mark} {r['name']:<40} expect {r['expect']:<5} got {r['got']}{extra}")
        cannot = sum(r["got"] == CANNOT for r in results)
        errors = sum(r["got"] == ERROR for r in results)
        verdict = "passed" if ok else "ERROR" if errors else "CANNOT EVALUATE" if cannot and \
            all(r["ok"] or r["got"] == CANNOT for r in results) else "FAILED"
        print(f"{pid} {version}: {verdict} ({sum(r['ok'] for r in results)}/{len(results)})")
    return end(ok)


def parse_since(text, now=None):
    """Epoch from 'HH:MM' (today, local; yesterday if in the future) or an ISO time (local without a zone)."""
    now = time.time() if now is None else now
    try:
        hh, mm = (int(x) for x in text.split(":"))
        t = datetime.fromtimestamp(now).replace(hour=hh, minute=mm, second=0, microsecond=0).timestamp()
        return t - 86400 if t > now else t
    except ValueError:
        try:
            return datetime.fromisoformat(text).timestamp()
        except ValueError:
            raise SystemExit(f"--since: not HH:MM or an ISO time: {text}") from None


ERRORS = ("hook error", "BLOCKED by", "permissionDecision")
# soak's own report says "hook errors/blocks"; a failed soak run in the transcript must not count as one.
OWN_REPORT = "hook errors/blocks"


PLUGIN_PATH = re.compile(r'plugins/cache/[^/"\\]+/([^/"\\]+)/')
HOOK_NAME = re.compile(r"hook error: ([A-Za-z0-9_.-]+):")


def error_owners(text, cdir):
    """The plugins a hook error or block names: every plugin cache path in it, and the plugin whose hooks folder
    has a file of the hook's name (`<name>: …` messages carry no path); "herdr-kit" for herdr-kit's own refusals.
    Empty when it names none."""
    owners = set(PLUGIN_PATH.findall(text))
    if "hk spawn-policy:" in text or "hk agents guard:" in text:     # herdr-kit's own refusals, never a plugin's
        owners.add("herdr-kit")
    if m := HOOK_NAME.search(text):
        owners |= {Path(f).parents[2].name
                   for f in glob.glob(str(Path(cdir) / "plugins" / "cache" / "*" / "*" / "*" / "hooks" /
                                          f"{glob.escape(m.group(1))}.*"))}
    return owners


def events(cdir, sid, since, soaked=None):
    """(tool calls, hook errors or blocks, other plugins' ones) in a conversation's transcript since `since`.
    With `soaked` (plugin names under soak), an error whose `error_owners` are all other plugins counts aside; one
    that names a plugin under soak anywhere, or names none, counts, so an unknown one cannot hide."""
    calls = errors = other = 0
    for path in glob.glob(str(Path(cdir) / "projects" / "*" / f"{glob.escape(sid)}.jsonl")) if sid else []:
        with open(path, "rb") as fh:
            for raw in fh:
                try:
                    e = json.loads(raw)
                except ValueError:
                    continue
                if (compact.ts_of(e.get("timestamp")) or 0) < since or e.get("isSidechain"):
                    continue
                content = (e.get("message") or {}).get("content")
                if e.get("type") == "assistant" and isinstance(content, list):
                    calls += sum(1 for c in content if isinstance(c, dict) and c.get("type") == "tool_use")
                elif e.get("type") == "user" and isinstance(content, list):
                    for c in content:
                        if isinstance(c, dict) and c.get("type") == "tool_result" and c.get("is_error"):
                            text = json.dumps(c.get("content")).replace(OWN_REPORT, "")
                            if not any(m in text for m in ERRORS):
                                continue
                            owners = error_owners(text, cdir) if soaked else set()
                            if not owners or owners & set(soaked):
                                errors += 1
                            else:
                                other += 1
    return calls, errors, other


INCONCLUSIVE_HOURS = 24
STUCK = ("stuck", "blocked", "error")


def watchdog_alarms(since):
    """Watchdog alarms in the compact log since `since`."""
    n = 0
    try:
        lines = compact.log_path().read_text().splitlines()
    except OSError:
        return 0
    for raw in lines:
        try:
            e = json.loads(raw)
        except ValueError:
            continue
        n += e.get("action") == "watchdog_alarm" and (compact.ts_of(e.get("at")) or 0) >= since
    return n


def verdict(cls, ring, minutes, events, alarms):
    """(PASS | WAIT | INCONCLUSIVE | ALARM, why) against the soak minimums for a class and ring."""
    if cls not in SOAK:
        return "ALARM", f"class {cls}: a normal change, not a soak"
    need_min, need_events = SOAK[cls][0 if ring == "01" else 1]
    if alarms:
        return "ALARM", "; ".join(alarms)
    if minutes >= need_min and events >= need_events:
        return "PASS", f"{minutes:.0f} min ≥ {need_min}, {events} events ≥ {need_events}, no alarm"
    if minutes >= INCONCLUSIVE_HOURS * 60:
        return "INCONCLUSIVE", f"{events} events < {need_events} after {INCONCLUSIVE_HOURS} h: report to the owner"
    missing = [f"{need_min - minutes:.0f} more min" if minutes < need_min else "",
               f"{need_events - events} more events" if events < need_events else ""]
    return "WAIT", ", ".join(m for m in missing if m)


UNKNOWN_LOAD = "load time unknown: not counted"
UNKNOWN_VERSION = "version under soak unknown"
NOT_ON_VERSION = "not on the version under soak"
OTHER_RECORD = "the record loaded in this folder is another version: not counted"


def under_soak(cdir, plugins=None, cwd=None):
    """[(plugin id, version, installed epoch)] the soak is about: the named `plugins` (name or
    name@marketplace), or every installed user-scope plugin, so an agent counts only when `drift` would
    call it current. A release is usually installed before the soak's `since`, so "installed after since"
    would miss it."""
    rows_ = activate.installed(cdir, cwd)
    if plugins:
        return [r for r in rows_ if r[0] in plugins or r[0].split("@")[0] in plugins]
    return rows_


def missing_plugins(soaked, plugins):
    """Names in `plugins` that match nothing installed (a typo must not soak everyone)."""
    return [n for n in plugins or [] if not any(n in (pid, pid.split("@")[0]) for pid, _, _ in soaked)]


def window(since, loaded, soaked):
    """(start, note, on version) of one agent's soak window; fails closed. Nothing under soak known (no
    readable user-scope install): not counted. Unknown load time: not counted, as `drift` calls it stale. An
    agent that loaded its plugins before a version under soak was installed still runs the old one: not
    counted. Otherwise the window opens at the later of `since` and its load time, since events before the
    load say nothing about the version."""
    if not soaked:
        return since, UNKNOWN_VERSION, False
    if loaded is None:
        return since, UNKNOWN_LOAD, False
    if loaded < max(t for _, _, t in soaked):
        return max(since, loaded), NOT_ON_VERSION, False
    return max(since, loaded), "", True


def ring_minutes(rows_, since, now):
    """Minutes the ring has soaked, conservatively: from the latest window start among agents that made tool
    calls (all selected agents when none did), so every counted agent has run the version at least that long.
    Agents not on the version under soak never count; with none on it, the ring has soaked 0 minutes."""
    on = [r for r in rows_ if r["on_version"]]
    counted = [r for r in on if r["tool_calls"]] or on
    return (now - max((r["start"] for r in counted), default=now)) / 60


def hhmm(ts, ref):
    """'HH:MM' when `ts` falls on the same day as `ref`, else the full local time."""
    full = activate.local(ts)
    return full[11:] if full[:10] == activate.local(ref)[:10] else full


def soak(cfg, since, sessions=None, agents=None, as_json=False, cls=None, ring="01", now=None, plugins=None, who=None):
    """Events per agent from max(since, the time it loaded its plugins); with a class, the verdict for the
    ring (tool calls summed over the agents, minutes from `ring_minutes`). The version under soak is
    `plugins`, or every installed user-scope plugin. An agent that loaded its plugins before it was
    installed, whose load time is unknown, or in a session with no readable install counts nothing
    (`window`); if no selected agent is on the version the verdict is never PASS. A `plugins` name that
    matches nothing installed in a selected session (every configured one without `sessions`) prints an
    error with a `--session` hint and exits 2. JSON: per agent `from` (window start, None when not on the
    version), `loaded_at` (None if unknown), `on_version` and `note`; with a class,
    the ring's `minutes`. `who` (a pools.Caller; default: the caller) sets what the pool wall shows: an agent soaks
    the sessions of its pool (and the pools it sees) only, a last line (on stderr for `--json`) counts the sessions
    left out; a person sees every session."""
    now = time.time() if now is None else now
    out = []
    state, cstate = activate.read_state(), compact.read_state()
    who = who or pools_mod.caller(cfg)
    in_view, hidden = pools_mod.visible(cfg, who, cfg.sessions, lambda s: pools_mod.pool_of(cfg, s.name))
    for s in in_view:
        if (sessions and s.name not in sessions) or not usage.has_claude(cfg, s):
            continue
        cdir = compact.claude_dir(s)
        soaked = under_soak(cdir, plugins)
        if missing := missing_plugins(soaked, plugins):
            print("\n".join(f"--plugin {n}: not installed in {s.name}" for n in missing), file=sys.stderr)
            print("use --session when the plugin is installed only in some sessions", file=sys.stderr)
            raise SystemExit(2)
        for ag in herdr.result(s.name, "agent", "list", check=False).get("agents", []):
            name = ag.get("name") or ag.get("pane_id")
            if ag.get("agent") != "claude" or (agents and name not in agents):
                continue
            loaded = activate.agent_loaded_at(s.name, cdir, ag, state, cstate)
            start, note, on = window(since, loaded, soaked)
            here = dict((p, v) for p, v, _ in under_soak(cdir, plugins, ag.get("cwd")))
            if on and any(here.get(pid) != v for pid, v, _ in soaked):
                start, note, on = max(since, loaded), OTHER_RECORD, False
            names = {pid.split("@")[0] for pid, _, _ in soaked}
            counts = [events(cdir, sid, start, names) for sid in activate.pane_sids(s.name, ag, cstate)] if on else []
            calls, errors, other = (sum(c) for c in zip(*counts, strict=True)) if counts else (0, 0, 0)
            out.append({"session": s.name, "agent": name, "status": ag.get("agent_status"), "tool_calls": calls,
                        "hook_errors_or_blocks": errors, "other_hook_errors_or_blocks": other,
                        "loaded_at": activate.local(loaded) if loaded else None, "start": start,
                        "from": activate.local(start) if on else None, "on_version": on, "note": note})
    result = {"since": activate.local(since), "agents": out}
    if cls:
        alarms = [f"{r['session']}/{r['agent']}: {r['hook_errors_or_blocks']} hook errors/blocks"
                  for r in out if r["hook_errors_or_blocks"]]
        # A stuck agent on an old version waits on something of its own: no alarm for the version under soak.
        alarms += [f"{r['session']}/{r['agent']}: status {r['status']}" for r in out
                   if r["status"] in STUCK and r["on_version"]]
        if n := watchdog_alarms(since):
            alarms.append(f"{n} watchdog alarm(s)")
        if not out:
            alarms.append("no agent matched: nothing measured")
        minutes = ring_minutes(out, since, now)
        v, why = verdict(cls, ring, minutes, sum(r["tool_calls"] for r in out), alarms)
        if out and not any(r["on_version"] for r in out) and v != "ALARM":
            v, why = "WAIT", "no selected agent is on the version under soak"
        # Shown, not an alarm: an agent whose version is old or unknown can still be stuck on the new one.
        why += "".join(f"; {r['session']}/{r['agent']}: status {r['status']} on an old or unknown version (no alarm)"
                       for r in out if r["status"] in STUCK and not r["on_version"])
        if n := sum(r["other_hook_errors_or_blocks"] for r in out):
            # Information only: another plugin's block can still be a side effect of the version under soak.
            many = "s" if n > 1 else ""
            why += f"; {n} hook error{many}/block{many} of other plugins in the window (no alarm)"
        result.update(verdict=v, why=why, cls=cls, ring=ring, minutes=round(minutes))
    starts = [r.pop("start") for r in out]
    left_out = pools_mod.hidden_line(hidden, "session")
    if as_json:
        print(json.dumps(result, indent=1))
        if left_out:
            print(left_out, file=sys.stderr)
    else:
        print(f"since {result['since']} (each agent counts from the later of this and its plugin load)")
        for r, start in zip(out, starts, strict=True):
            note = f"  ({r['note']})" if r["note"] else ""
            start_ = f"from {hhmm(start, since)}" if r["on_version"] else "old version"
            print(f"{r['session']:<10} {r['agent']:<22} {start_:<16} "
                  f"tool calls {r['tool_calls']:>5}  hook errors/blocks {r['hook_errors_or_blocks']:>3}  "
                  f"{r['status']}{note}"
                  f"{'  (+%d other plugins)' % r['other_hook_errors_or_blocks'] if r['other_hook_errors_or_blocks'] else ''}")
        if cls:
            print(f"class {cls}, ring {ring}: {result['verdict']} ({result['why']})")
        if left_out:
            print(left_out)
    return result
