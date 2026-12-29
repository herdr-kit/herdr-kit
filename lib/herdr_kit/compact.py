# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`hk compact`: runs `/compact` in Claude agents of every managed Herdr session at a moment convenient
for the agent, from the context sizes in context records (docs/context-records.md); an agent without a
record is sized from its transcript instead (`size_source = "record_or_transcript"`, the default since
0.9.5; `"record"` leaves it alone).

Per agent and tick: the rule for it (`[compact]` + matching `[[compact.rule]]`, later rules win), its
phase from `context_tokens` (soft ≥ soft_threshold, hard ≥ hard_threshold) and whether now is
convenient: idle or done for ≥ min_idle_seconds, never working or blocked (a permission prompt: typed
text would answer it), not the focused pane of an attached session. Soft first asks for a fresh state
file (once per cooldown), compacts when the file is fresh and only on a warm cache; hard compacts at
the first convenient moment, and an agent that keeps working at hard gets the request queued while it
works and is compacted at its first short idle (HARD_MIN_IDLE). A compact is proven by a `compact_boundary` entry in the session's
transcript; without one within verify_minutes the agent gets an alarm and is not touched again until
its context changes by 20 % or `hk compact reset`. After a proven /compact the agent gets one continuation prompt
(`continue_template`) at its first idle moment, so it goes on from its state file (`continue_after_compact = false`
turns that off). One compact in flight at a time, at most one per agent per cooldown; a HALT file or
`enabled = false` stops every act.
"""
import fcntl
import fnmatch
import glob
import json
import os
import platform
import plistlib
import re
import resource
import shlex
import shutil
import statistics
import subprocess
import sys
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from . import config as config_mod, context, dialogs, herdr, i18n, pools as pools_mod, providers
from .lane_lock import open_private_append

IDLE = ("idle", "done")
HARD_MIN_IDLE = 10      # seconds of idle enough to act once the agent was asked to prepare (hard and soft)
HARD_IDLE_SECONDS = 120  # at hard an idle agent is asked after this, not the soft min_idle (2026-10-18)
SETTLE = 5              # seconds after a proof, and of idle, before the prompt that follows a /compact
CONTINUE_GRACE = 30     # seconds after a proof in which a working status is the compact turn finishing
CONTINUE_DEFERRED_MAX = 24 * 3600   # a continuation deferred by other prompts waits at most this long for idle
LABEL = "io.github.herdr-kit.compact"
WATCHDOG_LABEL = LABEL + ".watchdog"
# Earlier releases installed the same two launchd agents under another reverse-DNS prefix. A LaunchAgents plist whose
# Label ends in LABEL_SUFFIX (or LABEL_SUFFIX + ".watchdog") is this daemon or its watchdog under any prefix: `install`
# moves such an agent to LABEL, doctor and the watchdog report two daemons, the status reads either.
LABEL_SUFFIX = ".herdr-kit.compact"
# How much of a transcript's end a reader of recent entries reads. A record that can be any age (a /reload-plugins,
# a background task's start) is read from the whole file: `lines_from_end`, `scan_tasks`.
TAIL_BYTES = 8 << 20
# Named after the agent only, so an agent moved to another session (hk handoff) finds its state. Before 0.10.0 the
# name had the session in it; state_file_latest still finds a file of that name.
DEFAULT_STATE = "~/.local/state/herdr-kit/compact/state/{agent}.md"
LEGACY_STATE = "~/.local/state/herdr-kit/compact/state/{session}-{agent}.md"
MAX_DEFERS, MAX_DEFER_MINUTES, MAX_HOLD_MINUTES = 2, 45, 60
WATCHDOG_SILENT_SECONDS, WATCHDOG_FAILING_SECONDS, WATCHDOG_INTERVAL = 300, 300, 600
DONE = ("completed", "failed", "killed", "stopped", "error", "cancelled", "canceled", "timeout", "expired")
STARTED = re.compile(r"Command running in background with ID: (\w+)|Async agent launched.*?agentId: (\w+)"
                     r"|Monitor started \(task (\w+), expires in (\d+)m", re.S)
STARTED_BY = {"shell": ("Bash",), "subagent": ("Agent", "Task"), "monitor": ("Monitor",)}
NOTE = re.compile(r"<task-notification>(.*?)</task-notification>", re.S)
SHELL_OUTPUT = re.compile(r"Output is being written to: (\S+\.output)")
_tasks_cache = {}


def root():
    base = os.environ.get("XDG_STATE_HOME") or config_mod.home() / ".local" / "state"
    d = Path(base) / "herdr-kit" / "compact"
    d.mkdir(parents=True, exist_ok=True)
    return d


def log_path():
    return root() / "log.ndjson"


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z")


def ts_of(value):
    t = context.parse_time(value)
    return t.timestamp() if t else None


def log(entry):
    with open_private_append(log_path()) as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        fh.write(json.dumps(entry, ensure_ascii=False) + "\n")


# The log lines that name nobody: the daemon's own, shown to every agent whatever its pool (the pool wall,
# `daemon_line`). The `watchdog_*` lines are daemon-wide too, except that an old one (0.62.1 and earlier, no `pool`)
# whose reason names a project folder that is gone or quotes the daemon's error is not (`OLD_WATCHDOG_NAMING`): it
# counts as the pool `default`'s; a new one is logged with the project's pool instead. Every other line without a
# `session` or a `pool` is an old line: it belongs to the pool `default` (`pools.logged_pool`).
DAEMON_WIDE = frozenset({"halted", "resumed", "watchdog_alarm", "watchdog_ok", "proc_alarm", "proc_ok",
                         "service_installed", "service_label_retired", "lane_error", "model_guard_error"})
# Error lines of a tick step: with a subject key they name a watch, a rules repository or an agent (and carry the pool
# since 0.62.2); without one the whole step failed and the line is the daemon's own.
SUBJECT_KEYS = ("watch", "repo", "agent")
TICK_ERRORS = frozenset({"watch_error", "rules_error", "idle_watch_error", "repo_hygiene_error", "alarm_bridge_failed",
                         "hook_watch_error"})


# The reasons of an old watchdog line (0.62.1 and earlier wrote no `pool` on them) that quote a project name, a path or
# the daemon's error text: not the daemon's own, they belong to a person (`default`'s lines for an agent).
OLD_WATCHDOG_NAMING = ("project folder gone", "compact daemon not acting")


def daemon_line(e):
    """True for a log line that is the daemon's own (shown to every agent behind the pool wall): no `session`, no
    `pool`, and either an action of `DAEMON_WIDE` or a whole-step error with no subject. An old `watchdog_*` line
    without a `pool` whose reason names projects or quotes an error (`OLD_WATCHDOG_NAMING`) is not."""
    if e.get("session") or "pool" in e:
        return False
    action = e.get("action")
    if not isinstance(action, str):         # a damaged line (a list is not hashable): nobody's, so not the daemon's
        return False
    if action in ("watchdog_alarm", "watchdog_ok"):
        reason = str(e.get("reason") or "").removeprefix("recovered from: ")
        if reason.startswith(OLD_WATCHDOG_NAMING):
            return False
    return action in DAEMON_WIDE or (action in TICK_ERRORS and not any(k in e for k in SUBJECT_KEYS))


def rules_repo_pool(cfg, repo):
    """The pool of a `[[rules.repo]]` (by name) when exactly one pool runs a project in that repository, else None
    (no pool runs one, or several do). Runs on an error only (it asks git about every project path once)."""
    from .rules import config as rules_config
    pools, of_path = set(), {}
    with rules_config.cached_common_dirs():
        for s in cfg.sessions:
            for p in cfg.session_projects(s):
                if p.builtin:
                    continue
                if p.path not in of_path:
                    of_path[p.path] = rules_config.repo_for(cfg, p.path)
                if of_path[p.path] is not None and of_path[p.path].name == repo:
                    pools.add(pools_mod.pool_of(cfg, s.name))
    return next(iter(pools)) if len(pools) == 1 else None


def watchdog_fields(cfg, kind):
    """The extra fields of a watchdog line about `kind` (`watchdog_check`): the lines that name projects carry their
    pool (the one pool that runs them all, else None: a person only); a `not_acting` text is the daemon's error text,
    which may name anything, so it is a person's too. The others name nobody and add nothing."""
    if kind.startswith("project_gone:"):
        names = set(kind.partition(":")[2].split(","))
        pools = {pool for p in cfg.projects if p.name in names for pool in pools_mod.project_pools(cfg, p)}
        return {"pool": next(iter(pools)) if len(pools) == 1 else None}
    if kind == "not_acting":
        return {"pool": None}
    return {}


@contextmanager
def state():
    """The steward's state {key: entry}, locked for the duration and written back atomically."""
    with open(root() / "state.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        path = root() / "state.json"
        try:
            data = json.loads(path.read_text())
        except (OSError, ValueError):
            data = {}
        yield data
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=1))
        tmp.replace(path)


def read_state():
    try:
        return json.loads((root() / "state.json").read_text())
    except (OSError, ValueError):
        return {}


def rule_for(st, session, agent, kind="claude"):
    """Effective settings for an agent: the [compact] values, then each matching rule in order. A rule matches an agent
    of `kind` when its `providers` filter lists it; a rule without one is for Claude alone (it never reached another kind)."""
    out = {k: st[k] for k in config_mod.COMPACT_RULE}
    for r in st["rules"]:
        if kind in r.get("providers", ("claude",)) and any(fnmatch.fnmatchcase(agent, g) for g in r.get("agents", ["*"])) and \
                any(fnmatch.fnmatchcase(session, g) for g in r.get("sessions", ["*"])):
            out.update({k: v for k, v in r.items() if k in config_mod.COMPACT_RULE})
    w = out["window_tokens"]
    out["soft"] = config_mod.threshold(out["soft_threshold"], w)
    out["hard"] = config_mod.threshold(out["hard_threshold"], w)
    return out


def newest(pattern):
    """(path, mtime) of the newest file matching a glob, or (None, None)."""
    best = (None, None)
    for p in glob.glob(config_mod.expand(pattern)) if pattern else []:
        try:
            m = os.stat(p).st_mtime
        except OSError:
            continue
        if best[1] is None or m > best[1]:
            best = (p, m)
    return best


def default_state(pool=config_mod.DEFAULT_POOL):
    """The state file template of an agent of `pool`: DEFAULT_STATE for `default` (today's path, byte for byte), else
    the same file name under the pool's own tree, so two pools never share one `{agent}.md`."""
    if pool == config_mod.DEFAULT_POOL:
        return DEFAULT_STATE
    return str(config_mod.pool_state(pool, "compact", "state")) + "/{agent}.md"


def pool_for(cfg, session):
    """The pool of `session` for its state files (`default` when the config does not name it)."""
    return pools_mod.pool_of(cfg, session) or config_mod.DEFAULT_POOL


def state_paths(rule, values, pool=config_mod.DEFAULT_POOL):
    """(state_file, state_file_latest) of an agent in `pool`: the rule's state_file or default_state(pool), and the
    newest file matching it; without a state_file of the rule's own, also matching LEGACY_STATE (state written before
    0.10.0; the default pool only). State left in another pool's place is never looked at."""
    pattern = config_mod.expand(fill(rule["state_file"] or default_state(pool), {**values, "pool": pool}))
    found = [newest(pattern)]
    if not rule["state_file"] and pool == config_mod.DEFAULT_POOL:
        found.append(newest(fill(LEGACY_STATE, values)))
    latest = max(found, key=lambda f: -1 if f[1] is None else f[1])[0]
    return pattern, latest or ""


def claude_dir(session):
    return Path(session.env.get("CLAUDE_CONFIG_DIR") or config_mod.home() / ".claude")


def compact_proof(cdir, sid, since):
    """(pre, post) tokens of the first `compact_boundary` after `since` in a session's transcript, or None."""
    for path in glob.glob(str(Path(cdir) / "projects" / "*" / f"{glob.escape(sid)}.jsonl")):
        try:
            with open(path, "rb") as fh:
                fh.seek(0, os.SEEK_END)
                fh.seek(max(0, fh.tell() - TAIL_BYTES))
                lines = fh.read().splitlines()
        except OSError:
            continue
        for line in lines:
            if b'"compact_boundary"' not in line:
                continue
            try:
                e = json.loads(line)
            except ValueError:
                continue
            t = ts_of(e.get("timestamp"))
            if e.get("subtype") == "compact_boundary" and t is not None and t >= since - 5:
                meta = e.get("compactMetadata") or {}
                return meta.get("preTokens"), meta.get("postTokens")
    return None


# User entries that are nobody's prompt: the /compact command and its output, and a skill body the agent loaded
# itself. Cron prompts and messages from other sessions are meta entries too, so isMeta alone says nothing.
COMPACT_OWN = ("<command-name>", "<command-message>", "<local-command-", "Base directory for this skill")


TAG = re.compile(r"<([a-z][a-z0-9_-]*)[\s>]")


def prompt_after_compact(cdir, sid, since):
    """The kind of the first prompt after the first `compact_boundary` from `since` on, or None: a main-thread user
    entry with text that is not the compact's own (its summary, the /compact command and its output; see COMPACT_OWN)
    and not a tool result; a cron prompt or another session's message counts. The kind is "meta" or "plain" and the
    entry's first tag (`<task-notification>`) or "text", never its words: for the log, to diagnose a misreading."""
    for path in glob.glob(str(Path(cdir) / "projects" / "*" / f"{glob.escape(sid)}.jsonl")) if sid else []:
        try:
            with open(path, "rb") as fh:
                fh.seek(0, os.SEEK_END)
                fh.seek(max(0, fh.tell() - TAIL_BYTES))
                lines = fh.read().splitlines()
        except OSError:
            continue
        seen = False
        for line in lines:
            try:
                e = json.loads(line)
            except ValueError:
                continue
            if not seen:
                t = ts_of(e.get("timestamp"))
                seen = e.get("subtype") == "compact_boundary" and t is not None and t >= since - 5
                continue
            if e.get("type") != "user" or e.get("isSidechain") or e.get("isCompactSummary"):
                continue
            content = (e.get("message") or {}).get("content")
            texts = [content] if isinstance(content, str) else \
                [c.get("text", "") for c in content or [] if isinstance(c, dict) and c.get("type") == "text"]
            for t in texts:
                if t.strip() and not t.lstrip().startswith(COMPACT_OWN):
                    tag = TAG.search(t[:200])
                    return f"{'meta' if e.get('isMeta') else 'plain'} {'<' + tag.group(1) + '>' if tag else 'text'}"
    return None


def fill(template, values):
    try:
        return template.format(**values)
    except (KeyError, IndexError, ValueError):
        return template


def alarm(sname, text):
    if sname:
        herdr.call(sname, "notification", "show", "herdr-kit compact", "--body", text, check=False)
    if platform.system() == "Darwin":
        subprocess.run(["osascript", "-e", f'display notification {json.dumps(text)} with title "herdr-kit compact"'],
                       capture_output=True, timeout=10)


LOW_SERVER_TEXT = ("Herdr session {s} server runs at PRI {n} (background role); every pane in it lags. Restart the "
                   "session from a normal terminal: herdr-kit down {s}, then open it (no reboot needed).")


def note_low_server(session, probe=None):
    """The problem text when session's Herdr server runs in the background role (PRI <= herdr.SERVER_LOW_PRI), else
    "". Every low reading is logged; the alarm goes out once per server pid, kept in server-priority.json."""
    found = probe(session) if probe else herdr.server_priority(session, socket=herdr.session_socket(session))
    if not found or found[1] > herdr.SERVER_LOW_PRI:
        return ""
    pid, pri = found
    text = LOW_SERVER_TEXT.format(s=session, n=pri)
    log({"at": iso(time.time()), "session": session, "action": "server_low_priority", "pid": pid, "pri": pri,
         "starter_pri": herdr.own_priority(), "reason": text})
    path = root() / "server-priority.json"
    try:
        alarmed = json.loads(path.read_text())
        alarmed = alarmed if isinstance(alarmed, dict) else {}
    except (OSError, ValueError):
        alarmed = {}
    if alarmed.get(session) != pid:
        write_atomic(path, json.dumps({**alarmed, session: pid}))    # first: a failing alarm is not retried forever
        try:
            alarm(session, text)
        except Exception:               # noqa: BLE001 - the log entry and the returned text still say it
            pass
    return text


def resumed_proof(cdir, ident, since):
    """True when a transcript written after `since` has the `RESUMED id=<ident>` line."""
    needle = f"RESUMED id={ident}".encode()
    for path in glob.glob(str(Path(cdir) / "projects" / "*" / "*.jsonl")):
        try:
            if os.stat(path).st_mtime < since - 5:
                continue
            with open(path, "rb") as fh:
                fh.seek(0, os.SEEK_END)
                fh.seek(max(0, fh.tell() - TAIL_BYTES))
                if needle in fh.read():
                    return True
        except OSError:
            continue
    return False


def ready_marker(cdir, sid, ident, since, sname=None, pane=None):
    """(mode, state path) from `READY-FOR-COMPACT id=<ident> …` in the agent's answer after `since`,
    ("defer", (minutes, reason)) from `DEFER-COMPACT id=<ident> for=<min> reason=<word>`, or None.

    Read from the transcript (lines are not wrapped there); the pane's unwrapped output is the fallback."""
    rx = re.compile(rf"READY-FOR-COMPACT\s+id={re.escape(ident)}\s+mode=(clear|compact)\s+state=(\S+)"
                    rf"|DEFER-COMPACT\s+id={re.escape(ident)}\s+for=(\d+)\s*(?:min)?\s+reason=(\S+)")

    def found(m):
        return (m.group(1), m.group(2)) if m.group(1) else ("defer", (int(m.group(3)), m.group(4)))
    for path in glob.glob(str(Path(cdir) / "projects" / "*" / f"{glob.escape(sid)}.jsonl")) if sid else []:
        try:
            with open(path, "rb") as fh:
                fh.seek(0, os.SEEK_END)
                fh.seek(max(0, fh.tell() - TAIL_BYTES))
                lines = fh.read().splitlines()
        except OSError:
            continue
        for line in reversed(lines):
            if ident.encode() not in line:
                continue
            try:
                e = json.loads(line)
            except ValueError:
                continue
            t = ts_of(e.get("timestamp"))
            if e.get("type") != "assistant" or t is None or t < since - 5:
                continue
            content = (e.get("message") or {}).get("content")
            text = content if isinstance(content, str) else "\n".join(
                c.get("text", "") for c in content or [] if isinstance(c, dict) and c.get("type") == "text")
            m = rx.search(text)
            if m:
                return found(m)
    if sname and pane:
        out = herdr.call(sname, "agent", "read", pane, "--source", "recent-unwrapped", "--lines", "80", check=False)
        m = rx.search(out if isinstance(out, str) else json.dumps(out))
        if m:
            return found(m)
    return None


def verify(cfg, data, now):
    """Settle actions in flight. Compact: a `compact_boundary` in the transcript. Clear: the `RESUMED id=…`
    line in a new transcript. None within verify_minutes → alarm, no retry."""
    limit = cfg.compact["verify_minutes"] * 60
    for k, e in data.items():
        f = e.get("inflight") if not k.startswith("_") and isinstance(e, dict) else None
        if not f:
            continue
        kind = f.get("kind", "compact")
        base = {"session": f["session"], "pane": f["pane"], "agent": f["agent"], "claude_session": f["sid"],
                "ctx_before": f["ctx_before"], "phase": f["phase"], "dry_run": False}
        proof = None
        if kind == "compact":
            proof = compact_proof(f["claude_dir"], f["sid"], f["at"])
            reason = "compact_boundary in the transcript"
        elif f.get("resume_at"):
            if resumed_proof(f["claude_dir"], f["id"], f["resume_at"]):
                rec = context.find_record(cfg.context["state_dir"], e.get("sid"), f["session"], f["pane"], now=now) or {}
                fresh = (ts_of(rec.get("updated_at")) or 0) >= f["resume_at"]
                proof = (f["ctx_before"], context.num(rec.get("context_tokens")) if fresh else None)
            reason = f"RESUMED id={f['id']} after /clear"
        if proof:
            pre, post = proof
            e["inflight"] = None
            e["last"] = {"action": "verified" if kind == "compact" else "cleared", "at": now,
                         "ctx_before": pre or f["ctx_before"], "ctx_after": post}
            if kind == "compact" and "values" in f:
                # The continuation prompt is due (decide sends it once the agent is idle). An in-flight record
                # written before this step has no values: no prompt then.
                e["continue"] = {"at": now, "values": f["values"], "ctx_before": pre or f["ctx_before"],
                                 "ctx_after": post, "phase": f["phase"], "sent_at": f["at"],
                                 "claude_dir": f.get("claude_dir")}
            log({"at": iso(now), **base, "ctx_before": pre or f["ctx_before"], "ctx_after": post,
                 "action": e["last"]["action"], "reason": reason})
        elif now - f["at"] > limit:
            e["inflight"] = None
            e["failed"] = {"ctx": f["ctx_before"], "at": now}
            e["last"] = {"action": "alarm", "at": now, "ctx_before": f["ctx_before"], "ctx_after": None}
            what = "/compact" if kind == "compact" else ("/clear + resume" if f.get("resume_at") else "/clear (no resume sent)")
            reason = f"{what} not confirmed within {cfg.compact['verify_minutes']} min; not retrying"
            log({"at": iso(now), **base, "ctx_after": None, "action": "alarm", "reason": reason})
            alarm(f["session"], f"{f['agent']}: {reason}. hk compact reset {f['agent']}")


RECORD_LAG = 120        # seconds a transcript may run ahead of the context record before it wins
_usage_cache = {}


def transcript_ctx(cdir, sid):
    """(epoch, tokens) of the last main-thread assistant turn in a conversation's transcript: input plus
    cache read and write, the same sum the context record carries; a compact boundary after it gives its
    postTokens instead ((epoch, None) when it has none: the size after the compact is unknown); or None."""
    return transcript_usage(cdir, sid)[0]


def transcript_cache(cdir, sid):
    """Epoch at which the prompt cache of a conversation expires, from its transcript, or None when that
    cannot be told. The last main-thread turn read or wrote the cache, which then lives `ttl` seconds: 3600
    when the newest main-thread turn that wrote to the cache wrote with the 1-hour TTL
    (`usage.cache_creation.ephemeral_1h_input_tokens`), 300 when it wrote with the 5-minute one. None when
    no turn carries that split, or when a compact boundary follows the last turn (the compacted prompt is
    not cached by a turn yet)."""
    return transcript_usage(cdir, sid)[1]


def first_turn_after_compact(cdir, sid):
    """Tokens of the first main-thread turn after the last compact boundary in a transcript's tail: the real
    size the context starts from (system prompt and tools included; the boundary's postTokens is the summary
    alone). None when the tail holds no boundary or no turn after it."""
    return transcript_usage(cdir, sid)[2]


def transcript_usage(cdir, sid):
    """(transcript_ctx, transcript_cache, first_turn_after_compact) of a conversation, read once per change of
    its transcript."""
    paths = glob.glob(str(Path(cdir) / "projects" / "*" / f"{glob.escape(sid)}.jsonl")) if sid else []
    if not paths:
        return None, None, None
    try:
        st = os.stat(paths[0])
    except OSError:
        return None, None, None
    cached = _usage_cache.get(paths[0])
    if cached and cached[0] == (st.st_size, st.st_mtime):
        return cached[1]
    last, turn_at, ttl = None, None, None
    compacted, first = False, None
    with open(paths[0], "rb") as fh:
        fh.seek(0, os.SEEK_END)
        fh.seek(max(0, fh.tell() - TAIL_BYTES))
        for line in fh.read().splitlines():
            boundary = b'"compact_boundary"' in line
            if not boundary and (b'"usage"' not in line or b'"assistant"' not in line):
                continue
            try:
                e = json.loads(line)
            except ValueError:
                continue
            t = ts_of(e.get("timestamp"))
            if boundary and e.get("subtype") == "compact_boundary" and t:
                post = (e.get("compactMetadata") or {}).get("postTokens")
                last = (t, int(post) if post is not None else None)     # a compact since the last turn
                turn_at, ttl = None, None       # the TTL before a compact says nothing after it
                compacted, first = True, None
                continue
            u = (e.get("message") or {}).get("usage") or {}
            if e.get("type") == "assistant" and not e.get("isSidechain") and u and t:
                last = (t, sum(int(u.get(k) or 0) for k in
                               ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")))
                turn_at = t
                if compacted and first is None and last[1] > 0:
                    first = last[1]
                split = u.get("cache_creation")
                if isinstance(split, dict):
                    if int(split.get("ephemeral_1h_input_tokens") or 0) > 0:
                        ttl = 3600
                    elif int(split.get("ephemeral_5m_input_tokens") or 0) > 0:
                        ttl = 300
    out = (last, turn_at + ttl if turn_at is not None and ttl else None, first)
    _usage_cache[paths[0]] = ((st.st_size, st.st_mtime), out)
    return out


def transcript_mtime(cdir, sid):
    paths = glob.glob(str(Path(cdir) / "projects" / "*" / f"{glob.escape(sid)}.jsonl")) if sid else []
    try:
        return os.stat(paths[0]).st_mtime if paths else None
    except OSError:
        return None


def ctx_and_source(rec, e, tx=None, mtime=None):
    """(context size, its source for `hk compact once`). The record's size (source None), unless the
    transcript's last main-thread turn is newer than the record by more than RECORD_LAG and than any verified
    compact ("transcript": the record stopped updating, seen 2026-10-10 on one agent, record 243k two hours
    old, transcript 552k), or a verified compact is newer than the record ("verified"). "record-stale-unverified":
    the transcript (mtime) was written after the record but its tail has no main-thread size, so the record
    may be blind."""
    ctx = context.num(rec.get("context_tokens"))
    last = e.get("last") or {}
    upd = ts_of(rec.get("updated_at")) or 0
    verified = last.get("action") == "verified" and last.get("ctx_after") is not None and last["at"] > upd
    if tx and tx[0] > upd + RECORD_LAG and (not verified or tx[0] > last["at"]):
        return tx[1], "transcript"      # None after a compact of unknown size: do not act on the old record
    if verified:
        return last["ctx_after"], "verified"
    if not tx and (mtime or 0) > upd + RECORD_LAG:
        return ctx, "record-stale-unverified"
    return ctx, None


def current_ctx(rec, e, tx=None):
    """Context size, as in ctx_and_source."""
    return ctx_and_source(rec, e, tx)[0]


IOREG = "/usr/sbin/ioreg"     # by its full path: the daemon's PATH (launchd) leaves out /usr/sbin


def input_idle_seconds():
    """Seconds since the last keyboard or mouse input on this computer, or None when it cannot be read (macOS only:
    HIDIdleTime from ioreg)."""
    if platform.system() != "Darwin":
        return None
    try:
        out = subprocess.run([IOREG, "-c", "IOHIDSystem", "-d", "4"], capture_output=True, text=True,
                             timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return None
    m = re.search(r'"HIDIdleTime"\s*=\s*(\d+)', out)
    return int(m.group(1)) / 1e9 if m else None


_rules_guards_at = [0.0]


def tick(cfg, now=None, attached=None, send=True, input_idle=input_idle_seconds, watches=True):
    """One pass over every running managed session. Returns a row per Claude agent (for `hk compact once`).
    `watches=False` (only `once --dry-run`) starts no watch: the config's dry_run is true by default and says nothing."""
    from .hooks import attached as hooks_attached
    attached = attached or hooks_attached
    st = cfg.compact
    now = time.time() if now is None else now
    stopped = Path(st["halt_file"]).exists()       # HALT: the daemon types nothing at all
    halted = not st["enabled"] or stopped
    try:    # watches keep running while compact is halted: halt stops compact actions, not monitoring
        from . import watch
        if watches:       # `hk compact once --dry-run` must not start real watches
            failed = []
            watch.tick(cfg, now, failed=failed)
            for name, error in failed:
                w = next((w for w in cfg.watches if w.name == name), None)
                log({"at": iso(now), "action": "watch_error", "watch": name, "pool": watch.pool_of_watch(cfg, w) if w else None,
                     "error": error})
    except Exception as e:    # noqa: BLE001 - a watch must never stop the compact tick
        log({"at": iso(now), "action": "watch_error", "error": str(e)})
    if watches:      # the lane governor runs while halted too (not a compact action), never in `once --dry-run`
        try:
            from . import lanes
            lanes.tick(cfg, log=log, now=now)
        except Exception as e:    # noqa: BLE001 - the lane governor must never stop the compact tick
            log({"at": iso(now), "action": "lane_error", "error": str(e)[:300]})
    rules_live = bool(getattr(cfg, "rules", None)) and send and watches and not halted
    if rules_live:
        try:     # one due rules tree per tick; nothing while halted or in `once --dry-run`
            from .rules import daemon
            res = daemon.tick(cfg)
            if res and res.get("error"):
                try:
                    pool = rules_repo_pool(cfg, res["repo"])
                except Exception:     # noqa: BLE001 - no pool is the safe answer (a person's line); the line still prints
                    pool = None
                log({"at": iso(now), "action": "rules_error", "repo": res["repo"], "pool": pool,
                     "error": res["error"][:300]})
        except Exception as e:    # noqa: BLE001 - the rules tree must never stop the compact tick
            log({"at": iso(now), "action": "rules_error", "error": str(e)[:300]})
    rows = []
    running = herdr.sessions()
    with state() as data:
        verify(cfg, data, now)
        if halted != data.get("_halted", False):
            log({"at": iso(now), "action": "halted" if halted else "resumed",
                 "reason": "enabled = false" if not st["enabled"] else ("HALT file" if halted else "")})
            data["_halted"] = halted
        busy = any(isinstance(e, dict) and e.get("inflight") for k, e in data.items() if not k.startswith("_"))
        attached_cache = {}
        index = context.pane_index(cfg.context["state_dir"])
        managed = {}
        for s in cfg.sessions:
            if not running.get(s.name, {}).get("running"):
                continue
            labels = {w["workspace_id"]: w["label"]
                      for w in herdr.result(s.name, "workspace", "list", check=False).get("workspaces", [])}
            listed = herdr.result(s.name, "agent", "list", check=False).get("agents")
            agents = [ag for ag in listed or []
                      if providers.acts(cfg, ag.get("agent"), "compact") and ag.get("pane_id")]
            dialogs.observe(cfg, s.name, agents, data, now, halted, send)
            owed = {}
            if send and watches and not stopped:
                try:
                    owed = owed_starts(s.name, listed, now)
                except Exception as e:    # noqa: BLE001 - the owed start prompts must never stop the compact tick
                    log({"at": iso(now), "action": "start_prompt_error", "session": s.name, "error": str(e)[:300]})
            for ag in agents:

                def is_attached(name=s.name):
                    if name not in attached_cache:
                        attached_cache[name] = attached(name)
                    return attached_cache[name]
                row = decide(cfg, s, ag, labels.get(ag.get("workspace_id"), ""), data, now, halted, busy, is_attached, send,
                             index, input_idle)
                busy = busy or row["action"] == "compact"
                rows.append(row)
                woke = False
                if send and watches and not stopped and row["action"] not in TYPED:     # one prompt per tick
                    try:
                        woke = owed_wake(cfg, s, ag, data[f"{s.name}/{ag['pane_id']}"], now)
                    except Exception as e:    # noqa: BLE001 - the owed wake must never stop the compact tick
                        log({"at": iso(now), "action": "inbox_error", "session": s.name, "agent": row["agent"],
                             "error": str(e)[:300]})
                if send and watches and not halted and not woke:
                    try:
                        inbox_nudge(cfg, s, ag, row, data[f"{s.name}/{ag['pane_id']}"], is_attached, input_idle, now)
                    except Exception as e:    # noqa: BLE001 - the inbox nudge must never stop the compact tick
                        log({"at": iso(now), "action": "inbox_error", "session": s.name, "agent": row["agent"],
                             "error": str(e)[:300]})
                if ag.get("name") in owed and row["action"] not in TYPED:      # after the owed wake, as the hook would
                    try:
                        owed_start(cfg, s, ag, data[f"{s.name}/{ag['pane_id']}"], owed[ag["name"]],
                                   labels.get(ag.get("workspace_id"), ""), now)
                    except Exception as e:    # noqa: BLE001 - the owed start prompt must never stop the compact tick
                        log({"at": iso(now), "action": "start_prompt_error", "session": s.name, "agent": row["agent"],
                             "error": str(e)[:300]})
            if getattr(cfg, "rules", None):
                managed[s.name] = agents
    if watches and send:     # the model guard: running flags against the config (never in `once --dry-run`)
        try:
            from . import modelguard
            modelguard.tick(cfg, now)
        except Exception as e:    # noqa: BLE001 - the model guard must never stop the compact tick
            log({"at": iso(now), "action": "model_guard_error", "error": str(e)[:300]})
    if watches and send:     # hooks cancelled on timeout; halted: read and logged, nothing is sent
        try:
            from . import hookwatch
            hookwatch.tick(cfg, now, muted=halted)
        except Exception as e:    # noqa: BLE001 - the hook watch must never stop the compact tick
            log({"at": iso(now), "action": "hook_watch_error", "error": str(e)[:300]})
    if watches and send:     # the idle watchdog: named agents idle with no PR (monitoring, also while compact is halted)
        try:
            from . import idlewatch
            idlewatch.tick(cfg, now)
        except Exception as e:    # noqa: BLE001 - the idle watchdog must never stop the compact tick
            log({"at": iso(now), "action": "idle_watch_error", "error": str(e)[:300]})
        try:     # the repository hygiene watch: stale PRs and branches of the configured organisations (every_minutes)
            from . import repohygiene
            repohygiene.tick_background(cfg, now)
        except Exception as e:    # noqa: BLE001 - the hygiene watch must never stop the compact tick
            log({"at": iso(now), "action": "repo_hygiene_error", "error": str(e)[:300]})
        if not halted:      # the alarm bridge wakes agents in other sessions: a compact action, so HALT stops it
            try:     # open alarm issues and failed deploy runs wake their owner (every_minutes, a thread of its own)
                from . import alarmbridge
                alarmbridge.tick_background(cfg, now)
            except Exception as e:    # noqa: BLE001 - the alarm bridge must never stop the compact tick
                log({"at": iso(now), "action": "alarm_bridge_failed", "step": "daemon", "error": str(e)[:300], "pool": None})
    if managed and rules_live and now - _rules_guards_at[0] >= 300:
        _rules_guards_at[0] = now
        try:     # sessions on older guards: restarted when idle, told when busy
            from .rules import config as rules_config, launch as rules_launch
            mine = {}
            for sname, ags in managed.items():
                mine[sname] = [ag for ag in ags if rules_config.repo_for(cfg, ag.get("cwd") or "")]
            rules_launch.guard_tick(cfg, mine, now=now)
        except Exception as e:    # noqa: BLE001 - never stop the compact tick
            log({"at": iso(now), "action": "rules_error", "error": f"guards: {e}"[:300]})
    return rows


TYPED = ("prepare", "compact", "clear", "resume", "continue")    # row actions for which decide typed a prompt
HELD_ALARM_SECONDS = 30 * 60    # a draft left this long in a pane that waits for a daemon prompt raises one alarm
HELD_GAP_SECONDS = 10 * 60      # no held prompt for this long: the next one is a new draft


def input_held(e, base, kind, now):
    """A daemon prompt the pane did not take, because of unsent text in its input box: the state stays as it was, so
    the next tick tries again. Logged once per draft; after HELD_ALARM_SECONDS one alarm, since a forgotten draft
    would otherwise hold compaction back without a word. Returns the row's reason."""
    held = e.get("held")
    if not held or now - held["last"] > HELD_GAP_SECONDS:
        held = e["held"] = {"since": now}
        log({"at": iso(now), **base, "action": "input_held", "reason": f"{kind}: unsent text in the input box"})
    held["last"] = now
    if not held.get("alarmed") and now - held["since"] >= HELD_ALARM_SECONDS:
        held["alarmed"] = True
        alarm(base["session"], f"hk compact: {base['agent']} has had unsent text in its input box for "
                               f"{int((now - held['since']) // 60)} min; its {kind} prompt waits")
    return f"{kind} held: unsent text in the input box"


def input_sent(e):
    """A daemon prompt went in: the input box was empty, so the next draft is a new one (its own log and alarm)."""
    e.pop("held", None)


INBOX_NUDGE_TRIES = 3          # a failing prompt is tried this often for the same messages, then left to the next turn
INBOX_NUDGE_RETRY = 120        # seconds before the first retry, doubled at each


def owed_wake(cfg, s, ag, e, now):
    """A wake that found unsent text in the input box (`inbox.held`) is owed: it goes as soon as the box is empty, to
    a working agent too (as the wake would have), whatever `idle_nudge_minutes` says. The sender chose to wake this
    agent, and the wake itself checks no compact rule, so neither does this: only the HALT file stops it, not
    `enabled = false`, `dry_run` or `exclude`. It does not wait for focus either (the wake never did): the empty box
    is the operator check. It waits while a /clear or compact is in flight. A box still not empty is `input_held`
    (logged once per draft, one alarm after HELD_ALARM_SECONDS). True when the wake was tried (typed or failed): the
    tick then types no other inbox prompt into the pane. The tick does not call it after decide typed a prompt."""
    from . import inbox
    name = ag.get("name")
    if (not name or not inbox.AGENT_RE.fullmatch(name) or ag.get("agent_status") not in (*IDLE, "working")
            or e.get("inflight")):
        return False
    owed = inbox.held(s.name, name, pool=pool_for(cfg, s.name))
    if not owed:
        return False
    base = {"session": s.name, "pane": ag["pane_id"], "agent": name}
    try:
        count, error = inbox.nudge(s.name, name, owed, inbox.language())
    except herdr.InputHeld:
        input_held(e, base, "wake", now)
        return False
    if error:       # not the operator's text: the messages wait like any other from here
        inbox.release(owed)
        log({"at": iso(now), **base, "action": "inbox_nudge_failed", "reason": error[:300], "final": True})
        return True
    if count:
        input_sent(e)
        log({"at": iso(now), **base, "action": "inbox_nudge", "messages": count, "reason": "held wake"})
    return bool(count)


def forget_start(sname, name, pane, reason, now):
    """Drop an owed start prompt for good, with a log line (`start_prompt_dropped`), never silently."""
    from . import hooks
    hooks.forget_start(sname, name)
    log({"at": iso(now), "session": sname, "pane": pane, "agent": name, "action": "start_prompt_dropped",
         "reason": reason})


def owed_starts(sname, listed, now=None):
    """The start prompts of `sname` that unsent text in the input box held back (hooks.owed_starts), less those of
    agents gone from the session's `listed` agents (None: Herdr did not answer, nothing is dropped). An agent is still
    there when its pane is listed without a name: Herdr drops the name at a /clear of the daemon, and decide gives it
    back later in the same tick."""
    from . import hooks
    now = time.time() if now is None else now
    owed = hooks.owed_starts(sname)
    if listed is not None:
        here = {ag.get("name") for ag in listed}
        unnamed = {ag.get("pane_id") for ag in listed if not ag.get("name")}
        for name in [n for n in owed if n not in here and owed[n].get("pane") not in unnamed]:
            forget_start(sname, name, owed[name].get("pane"), "the agent is gone from the session", now)
            del owed[name]
    return owed


def owed_start(cfg, s, ag, e, owed, project, now):
    """A start prompt held back by unsent text in the input box goes once the box is empty, by the hook's own rules
    (hooks.send_start: once per agent process, while the agent is idle or done, never to an agent a handoff starts).
    Like owed_wake, only the HALT file stops it, not `enabled = false`, `dry_run` or `exclude`, and it waits while a
    /clear or compact is in flight. Dropped when another process is in the pane (the hook gives that one its own) or
    the project no longer gives the agent a start prompt; kept while Herdr does not say the pane's project or process.
    A box still not empty is `input_held`."""
    from . import hooks
    name, pane = ag["name"], ag["pane_id"]
    if not project:
        return      # Herdr did not say which project the pane is in: wait, nothing is dropped
    if not start_prompt_of(cfg, project, name):
        forget_start(s.name, name, pane, "the project no longer gives the agent a start prompt", now)
        return
    if owed.get("pane") != pane:
        forget_start(s.name, name, pane, "the agent is in another pane", now)
        return
    if owed.get("process") != ag.get("terminal_id"):    # owed to a pgid, not to the terminal (hook fallback)
        proc = hooks.agent_process(s.name, pane)
        if not proc:
            return  # Herdr did not say which process is in the pane: wait
        if proc != owed.get("process"):
            forget_start(s.name, name, pane, "another process is in the pane", now)
            return
    if e.get("inflight") or ag.get("agent_status") not in IDLE:
        return
    base = {"session": s.name, "pane": pane, "agent": name}
    result = hooks.send_start(cfg, s.name, pane, ag)
    if result == "held":
        input_held(e, base, "start", now)
    elif result == "sent":
        input_sent(e)
        log({"at": iso(now), **base, "action": "start_prompt", "reason": "held start prompt",
             "text": start_prompt_of(cfg, project, name)})


def inbox_nudge(cfg, s, ag, row, e, is_attached, input_idle, now):
    """An idle agent takes no turn, so a message in its mailbox that warrants one (`msgpolicy.nudges`) would wait for
    good: prompt it with those messages once the oldest has waited `[inbox] idle_nudge_minutes`. Holds back for what
    holds back every other prompt of the daemon: an excluded agent or conversation, a /clear or compact in flight,
    a focused pane in use (skip_focused), a dry run, and an agent that changed state since the listing. Messages whose
    wake is owed are owed_wake's. Unsent text in the input box uses up no try."""
    minutes = cfg.inbox["idle_nudge_minutes"]
    name = ag.get("name")
    from . import inbox
    status = ag.get("agent_status")
    if (minutes <= 0 or not name or not inbox.AGENT_RE.fullmatch(name) or row["action"] != "none" or status not in IDLE
            or e.get("inflight") or row["reason"] in ("excluded", NESTED_UNKNOWN)):
        return
    rule = rule_for(cfg.compact, s.name, name)
    if rule["exclude"] or rule["dry_run"]:
        return
    base = {"session": s.name, "pane": ag["pane_id"], "agent": name}
    if inbox.held(s.name, name, pool=pool_for(cfg, s.name)):
        return
    items = inbox.due(s.name, name, minutes, datetime.fromtimestamp(now, timezone.utc), cfg.msg_policy,
                      pool=pool_for(cfg, s.name))
    if not items:
        e.pop("inbox_nudge", None)
        return
    ids = [p.name for p, _ in items]
    tried = e.get("inbox_nudge") or {}
    if tried.get("ids") == ids and (tried["tries"] >= INBOX_NUDGE_TRIES
                                    or now - tried["at"] < INBOX_NUDGE_RETRY * 2 ** (tried["tries"] - 1)):
        return
    if focus_holds(cfg, rule, ag, is_attached, input_idle, e, base, now):
        return
    fresh = herdr.result(s.name, "agent", "get", ag["pane_id"], check=False).get("agent") or {}
    if fresh.get("agent_status") not in IDLE or fresh.get("state_change_seq") != ag.get("state_change_seq"):
        return
    try:
        count, error = inbox.nudge(s.name, name, items, inbox.language())
    except herdr.InputHeld:
        return
    if error:
        n = (tried["tries"] if tried.get("ids") == ids else 0) + 1
        e["inbox_nudge"] = {"ids": ids, "tries": n, "at": now}
        log({"at": iso(now), **base, "action": "inbox_nudge_failed", "tries": n, "reason": error[:300],
             "final": n >= INBOX_NUDGE_TRIES})
        return
    e.pop("inbox_nudge", None)
    if count:
        input_sent(e)
        log({"at": iso(now), **base, "action": "inbox_nudge", "messages": count})


def background_tasks(cdir, sid, now, max_minutes):
    """([running], [stale]) background tasks of a conversation, from its transcript: shells and subagents run
    in the background and Monitors, each until its <task-notification> with a final status, a TaskStop, or
    (Monitor) its expiry. A task running longer than max_minutes is stale and no longer counts."""
    paths = glob.glob(str(Path(cdir) / "projects" / "*" / f"{glob.escape(sid)}.jsonl")) if sid else []
    if not paths:
        return [], []
    path = paths[0]
    try:
        scan = _tasks_cache[path] = scan_tasks(path, _tasks_cache.get(path))
    except OSError:
        return [], []
    running, stale = [], []
    for t in scan.tasks.values():
        if t.get("expires") and t["expires"] <= now:
            continue
        (stale if now - t["at"] > max_minutes * 60 else running).append(t)
    return sorted(running, key=lambda t: t["at"]), stale


class TaskScan:
    """The background tasks of one transcript and how far it has been read: a transcript only grows, so the
    next read starts where this one stopped."""

    def __init__(self, ident=None):
        self.tasks, self.by_use, self.uses, self.offset, self.ident = {}, {}, {}, 0, ident

    def feed(self, raw):
        if b"tool_result" not in raw and b"task-notification" not in raw and b"tool_use" not in raw:
            return
        try:
            e = json.loads(raw)
        except ValueError:
            return
        at = ts_of(e.get("timestamp")) or 0
        # Claude Code 2.1.352 writes each message again as `api-request-blob`, without a time: read as a new call it
        # would start the task anew at time 0 (stale at once, so no guard before /clear) or bring a finished one back.
        content = None if e.get("type") == "api-request-blob" else (e.get("message") or {}).get("content")
        for c in content if isinstance(content, list) else []:
            if not isinstance(c, dict):
                continue
            if c.get("type") == "tool_use":
                self.uses[c.get("id")] = c.get("name")
            if c.get("type") == "tool_result":
                text = c.get("content")
                text = text if isinstance(text, str) else " ".join(
                    x.get("text", "") for x in text or [] if isinstance(x, dict))
                # Only the result of the call that started it, which begins with the phrase (a command's
                # output that merely contains it, e.g. a grep, does not count).
                m = STARTED.match(text.lstrip()[:2000])
                kind = None if not m else "shell" if m.group(1) else "subagent" if m.group(2) else "monitor"
                tool = self.uses.pop(c.get("tool_use_id"), None)    # one result per call: kept no longer
                if kind and not c.get("is_error") and (tool is None or tool in STARTED_BY[kind]):
                    tid = m.group(1) or m.group(2) or m.group(3)
                    out = SHELL_OUTPUT.search(text[:2000]) if kind == "shell" else None
                    self.tasks[tid] = {"id": tid, "kind": kind, "at": at, "output": out.group(1) if out else None,
                                  "expires": at + int(m.group(4)) * 60 if m.group(4) else None}
                    self.by_use[c.get("tool_use_id")] = tid
            elif c.get("type") == "tool_use" and c.get("name") == "TaskStop":
                inp = c.get("input") or {}
                self.tasks.pop(inp.get("task_id") or inp.get("shell_id") or "", None)
        for note in NOTE.findall(raw.decode("utf-8", "replace").replace("\\n", "\n")):
            status = re.search(r"<status>(\w+)</status>", note)
            if not status or status.group(1).lower() not in DONE:
                continue
            tid = re.search(r"<task-id>(\w+)</task-id>", note)
            use = re.search(r"<tool-use-id>(\w+)</tool-use-id>", note)
            for k in {tid.group(1) if tid else None, self.by_use.get(use.group(1)) if use else None} - {None}:
                self.tasks.pop(k, None)


def scan_tasks(path, scan=None):
    """The TaskScan of the transcript at `path`, read whole: a task started long ago still runs. `scan` (an
    earlier read of the same file) reads only what was written since; a file replaced or cut is read anew. A line
    the writer has not finished waits for the next read."""
    with open(path, "rb") as fh:
        st = os.fstat(fh.fileno())
        ident = (st.st_dev, st.st_ino)
        if scan is None or scan.ident != ident or st.st_size < scan.offset:
            scan = TaskScan(ident)
        fh.seek(scan.offset)
        rest = b""
        while chunk := fh.read(TAIL_BYTES):
            data = rest + chunk
            cut = data.rfind(b"\n") + 1
            for raw in data[:cut].splitlines():
                scan.feed(raw)
            scan.offset += cut
            rest = data[cut:]
    return scan


def lines_from_end(path, chunk=None):
    """The lines of the file at `path`, last first, read in `chunk`-byte pieces (TAIL_BYTES) from its end: a
    reader looking for the newest record of a kind stops at it, and one of any age is still found."""
    chunk = chunk or TAIL_BYTES
    with open(path, "rb") as fh:
        pos = fh.seek(0, os.SEEK_END)
        rest = b""
        while pos > 0:
            step = min(chunk, pos)
            pos -= step
            fh.seek(pos)
            parts = (fh.read(step) + rest).split(b"\n")
            rest = parts[0]             # the start of a line that began in an earlier piece
            for line in reversed(parts[1:]):
                if line:
                    yield line
        if rest:
            yield rest


def turn_end(cdir, sid):
    """Epoch at which the agent's last turn ended when no turn is open, else None (from its transcript).

    Herdr reports an agent as working while background subagents run, even when the model has ended
    its turn and the prompt is empty; the transcript tells the two apart."""
    paths = glob.glob(str(Path(cdir) / "projects" / "*" / f"{glob.escape(sid)}.jsonl")) if sid else []
    if not paths:
        return None
    with open(paths[0], "rb") as fh:
        fh.seek(0, os.SEEK_END)
        fh.seek(max(0, fh.tell() - TAIL_BYTES))
        lines = fh.read().splitlines()
    for raw in reversed(lines):
        try:
            e = json.loads(raw)
        except ValueError:
            continue
        if e.get("isSidechain"):
            continue                     # a subagent's own entries say nothing about the main turn
        kind = e.get("type")
        if kind == "system" and e.get("subtype") == "turn_duration":
            return ts_of(e.get("timestamp"))
        if kind == "assistant":
            m = e.get("message") or {}
            return ts_of(e.get("timestamp")) if m.get("stop_reason") == "end_turn" else None
        if kind == "user":
            return None
    return None


def holds_path():
    return root() / "holds.json"


def holds():
    try:
        return json.loads(holds_path().read_text())
    except (OSError, ValueError):
        return {}


def hold_for(key, now, phase=None):
    """The live hold of a pane (`session/pane`), or None. A pane can have its own hold (key = pane) and
    holds placed from other panes (key = pane@holder); the longest one counts. At hard only the agent's
    own hold counts, and only for MAX_HOLD_MINUTES from its first hold in a row: a hold from another
    pane (HQ renewing it task after task) or an agent renewing its own must not starve the hard phase."""
    live = {k: v for k, v in holds().items() if (k == key or k.startswith(key + "@")) and v.get("until", 0) > now}
    if phase == "hard":
        live = {k: v for k, v in live.items()
                if k == key and now - v.get("chain", v.get("at", now)) < MAX_HOLD_MINUTES * 60}
    return max(live.values(), key=lambda v: v["until"]) if live else None


def hold(duration, reason, release=False, agent=None):
    """`hk compact hold|release [agent]` from inside a Herdr pane: no compact (and no plugin reload) of that
    pane until it expires. Without an agent it is the calling pane; with one, that agent of the same
    session (HQ holds an agent while it works on a task HQ gave it)."""
    sname, pane = herdr.current_session(), os.environ.get("HERDR_PANE_ID")
    if os.environ.get("HERDR_ENV") != "1" or not sname or not pane:
        sys.exit("hk compact hold/release: run it inside a Herdr pane (the agent's own, or HQ's with an agent name)")
    if agent:
        found = herdr.result(sname, "agent", "get", agent, check=False).get("agent") or {}
        if not found.get("pane_id"):
            sys.exit(f"hk compact hold: no agent {agent!r} in session {sname}")
        pane = found["pane_id"]
    holder = os.environ.get("HERDR_PANE_ID")
    # Each holder has its own entry, so releasing one never lifts another's (an agent's own deploy hold).
    key = f"{sname}/{pane}" if holder == pane else f"{sname}/{pane}@{holder}"
    with open(root() / "state.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = {k: v for k, v in holds().items() if v.get("until", 0) > time.time()}
        if release:
            data.pop(key, None)
            print(f"compact hold released for {key}")
        else:
            m = re.fullmatch(r"(\d+)\s*(m|min|h)?", duration or "")
            if not m or not reason:
                sys.exit("usage: hk compact hold --for <minutes, e.g. 30m> --reason <word>")
            minutes = int(m.group(1)) * (60 if m.group(2) == "h" else 1)
            if not 0 < minutes <= MAX_HOLD_MINUTES:
                sys.exit(f"hk compact hold: --for must be 1–{MAX_HOLD_MINUTES} minutes")
            now = time.time()
            prev = data.get(key)
            data[key] = {"until": now + minutes * 60, "reason": reason, "at": now,
                         "chain": prev.get("chain", prev.get("at", now)) if prev else now}
            print(f"no compact for {key} until {datetime.fromtimestamp(data[key]['until']):%H:%M} ({reason})")
        holds_path().write_text(json.dumps(data))
        log({"at": iso(time.time()), "session": sname, "pane": pane, "action": "released" if release else "held",
             "reason": "" if release else f"{duration} {reason}"})


def cache_state(rec, now, prewarm_minutes, expires=None, unknown="cold"):
    """warm, cooling (expires within prewarm_minutes) or cold, from the record's `cache.expires_at` or the
    given expiry; `unknown` when there is no expiry (a record without one counts as cold)."""
    expires = ts_of((rec.get("cache") or {}).get("expires_at")) if expires is None else expires
    if expires is None:
        return unknown
    if expires <= now:
        return "cold"
    return "cooling" if expires - now <= prewarm_minutes * 60 else "warm"


NESTED_UNKNOWN = "nested run: conversation unknown"
PAST_SIDS = 20           # earlier conversations of a pane kept in its state entry


def conversation_unknown(rec, cdir, sid):
    """True when the pane's record replaced a nested run's (context.find_record) without a `conversation_id`
    and the transcript of its `session_id` was last written more than RECORD_LAG before the record: after a
    /clear the conversation goes on in a transcript under a new id, which neither Herdr (it reports the nested
    run's id) nor the record names. Idle and turn detection, the size fallback, READY markers and the compact
    proof would read the old transcript, so the daemon does nothing for that agent. A missing transcript or one
    without a readable updated_at in the record does not count."""
    if not isinstance(rec, dict) or not rec.get("_instead_of") or context.valid_id(rec.get("conversation_id")):
        return False
    mtime, upd = transcript_mtime(cdir, sid), ts_of(rec.get("updated_at"))
    return mtime is not None and upd is not None and mtime < upd - RECORD_LAG


def decide(cfg, s, ag, project, data, now, halted, busy, is_attached, send, index=None, input_idle=lambda: None):
    name = ag.get("name") or ag["pane_id"]
    pane, status = ag["pane_id"], ag.get("agent_status", "unknown")
    sid = herdr_sid = (ag.get("agent_session") or {}).get("value") or ""
    rec = context.find_record(cfg.context["state_dir"], sid, s.name, pane, index, now)
    sid = context.conversation_id(rec, sid, [claude_dir(s)])     # not a nested `claude -p` run's id (find_record)
    rule = rule_for(cfg.compact, s.name, name)
    key = f"{s.name}/{pane}"
    e = data.get(key) or {}
    if e.get("sid") != sid:
        # A new conversation starts afresh, except the one our own /clear started. The pane's earlier
        # conversations stay listed: a /reload-plugins typed in one still counts (activate.agent_loaded_at).
        past = [x for x in e.get("past_sids") or [] if x not in (sid, e.get("sid"))] + ([e["sid"]] if e.get("sid") else [])
        # The name stays remembered: right after a server restart the conversation may not be known yet.
        kept = {"named": e["named"]} if e.get("named") else {}
        e = e if (e.get("inflight") or {}).get("kind") == "clear" else kept
        e["sid"], e["past_sids"] = sid, past[-PAST_SIDS:]
    # A pane gets its agent name back in two cases, and only that very name: Herdr dropped it with the
    # conversation our /clear ended, or a server restart dropped it (a name set with `agent rename` does not
    # survive one; the pane id and the conversation do, the terminal is new).
    named, terminal = e.get("named") or {}, ag.get("terminal_id") or ""
    ids = {i for i in (sid, herdr_sid) if i}     # either one identifies the conversation
    lost = since = None
    if ag.get("name"):
        if terminal:      # without a terminal id a restart cannot be told apart, so there is nothing to remember
            e["named"] = {"name": ag["name"], "terminal": terminal, "ids": sorted(ids)}
    elif (e.get("inflight") or {}).get("kind") == "clear" and e.get("agent") not in (None, pane):
        lost, since = e["agent"], "/clear"
    elif named.get("terminal") == terminal:
        e.pop("named", None)      # no name in the same terminal: somebody took it off, so it stays off
    elif terminal and named.get("terminal") and ids & set(named["ids"]):
        lost, since = named["name"], "a Herdr server restart"
    if lost:
        # Until the rename works, the entry keeps the name, so a later tick tries again; a failure is logged once.
        rule = rule_for(cfg.compact, s.name, lost)
        allowed = since == "/clear" or not (halted or rule["exclude"])
        if send and allowed and not rule["dry_run"]:
            try:
                herdr.call(s.name, "agent", "rename", pane, lost, timeout=15)
                name = e["agent"] = lost
                e.pop("name_restore_logged", None)
                log({"at": iso(now), "session": s.name, "pane": pane, "agent": name, "claude_session": sid,
                     "action": "name_restored", "reason": f"the pane had no agent name after {since}"})
            except herdr.HerdrError as err:
                if not e.get("name_restore_logged"):
                    e["name_restore_logged"] = True
                    log({"at": iso(now), "session": s.name, "pane": pane, "agent": lost,
                         "claude_session": sid, "action": "name_restore_failed", "reason": str(err)[:300]})
    else:
        e["agent"] = name
    data[key] = e
    row = {"session": s.name, "agent": name, "pane": pane, "status": status, "ctx": None, "phase": "-",
           "dry_run": rule["dry_run"], "action": "none", "reason": ""}

    def out(action="none", reason=""):
        row.update(action=action, reason=reason)
        e["next"] = f"{action}: {reason}" if action != "none" else reason
        return row

    cdir = str(claude_dir(s))
    if conversation_unknown(rec, cdir, sid):
        row["ctx"] = context.num(rec.get("context_tokens"))
        return out(reason="excluded" if rule["exclude"] else NESTED_UNKNOWN)
    ended_at = turn_end(cdir, sid) if status == "working" else None
    if ended_at:
        status = "idle"                  # turn ended, only background work running
        row["status"] = "idle (background)"
        e["idle_since"] = min(e.get("idle_since", now), ended_at)
    if status in IDLE:
        e.setdefault("idle_since", now)
    else:
        e.pop("idle_since", None)
    if status != "blocked":
        e.pop("blocked_logged", None)
    if not ag.get("focused"):
        e.pop("focused_logged", None)
        e.pop("away_logged", None)
        e.pop("ready_wait_logged", None)
    if rule["exclude"]:
        return out(reason="excluded")

    f = e.get("inflight")
    if f and f.get("kind") == "clear" and not f.get("resume_at"):
        # Second step of a clear: the resume prompt, once the agent is idle in its new conversation.
        if status not in IDLE or now - f["at"] < 5 or (sid == f["sid"] and now - f["at"] < 60):
            return out(reason="waiting for /clear to finish")
        if halted:
            return out(reason="halted (resume prompt not sent)")
        text = fill(rule["resume_template"], {**f["values"], "now": datetime.now()})
        if send and not rule["dry_run"]:
            try:
                herdr.prompt(s.name, name, text, timeout=15)
            except herdr.InputHeld:
                return out(reason=input_held(e, {"session": s.name, "pane": pane, "agent": name}, "resume", now))
            except herdr.HerdrError as err:
                log({"at": iso(now), "session": s.name, "pane": pane, "agent": name, "action": "resume_failed",
                     "reason": str(err)[:300]})
                return out(reason=f"resume prompt failed: {err}")
            input_sent(e)
        f["resume_at"] = now
        log({"at": iso(now), "session": s.name, "pane": pane, "agent": name, "claude_session": sid,
             "ctx_before": f["ctx_before"], "ctx_after": None, "phase": f["phase"], "dry_run": rule["dry_run"],
             "action": "resume", "reason": f"after /clear; state {f['values']['state_file']}", "text": text})
        return out("resume", "after /clear")

    if f:
        return out(reason=f"{f.get('kind', 'compact')} in flight, waiting for proof")
    # size_source = "record_or_transcript": an agent without any record is sized from its transcript. A
    # record that exists always wins, and one with an error (e.g. a newer schema) still stops everything.
    tx_only = rec is None and bool(sid) and rule["size_source"] == "record_or_transcript"
    if tx_only:
        rec = {}
    elif not rec or "_error" in rec:
        return out(reason=(rec or {}).get("_error", "no record"))
    elif context.ended(rec):
        return out(reason="record ended")
    tx = transcript_ctx(cdir, sid)
    if tx_only:
        ctx, row["ctx_source"] = (tx[1] if tx else None), "transcript-only"
    else:
        ctx, row["ctx_source"] = ctx_and_source(rec, e, tx, transcript_mtime(cdir, sid) if not tx else None)
    row["ctx"] = ctx
    if e.get("continue"):
        # After a verified /compact (sized as usual above, so a compact of unknown size still gets it).
        if rule["continue_after_compact"]:
            done = continue_after_compact(cfg, s, name, pane, sid, project, e, status, now, halted, send, rule, row, out)
            if done:
                return done
        else:
            e.pop("continue")
    if ctx is None:
        if tx_only:
            return out(reason="no record; post-compact size unknown" if tx else "no record; no size in the transcript")
        unknown = row["ctx_source"] == "transcript"     # a compact boundary without postTokens
        return out(reason="post-compact size unknown" if unknown else "no context size")
    failed = e.get("failed")
    if failed and abs(ctx - failed["ctx"]) >= 0.2 * failed["ctx"]:
        e.pop("failed", None)
        failed = None
    phase = "hard" if ctx >= rule["hard"] else "soft" if ctx >= rule["soft"] else "-"
    row["phase"] = phase
    if phase == "-":
        return out()
    if failed:
        return out(reason=f"alarm earlier; hk compact reset {name}")
    last = e.get("last") or {}
    if last.get("action") in ("verified", "cleared") and last.get("ctx_after") is not None:
        # After a compact the context starts at its base (system prompt, tools); acting again before it
        # has grown would loop when the threshold sits close to that base.
        grown_from = last["ctx_after"]
        if phase == "soft" and rule["first_turn_base"] and last["action"] == "verified":
            # A verified compact's ctx_after is the summary alone: count from the first turn after it, kept
            # once seen (the transcript's tail moves on).
            if not last.get("base"):
                last["base"] = first_turn_after_compact(cdir, sid)
            grown_from = last["base"] or grown_from
        if ctx < grown_from + 0.25 * rule["soft"]:
            return out(reason=f"grown too little since the last {'compact' if last['action'] == 'verified' else 'clear'}")
    base = {"session": s.name, "pane": pane, "agent": name, "claude_session": sid, "ctx_before": ctx,
            "ctx_after": None, "phase": phase, "dry_run": rule["dry_run"]}
    if tx_only:
        base["ctx_source"] = "transcript-only"
    if status == "blocked":
        if not e.get("blocked_logged"):
            e["blocked_logged"] = True
            log({"at": iso(now), **base, "action": "skipped_blocked", "reason": "permission prompt open"})
        return out(reason="blocked (permission prompt)")
    mode = e.setdefault("dry" if rule["dry_run"] else "live", {})
    cooldown = rule["cooldown_minutes"] * 60
    timeout = rule["prepare_timeout_minutes"] * 60
    req = mode.get("request") or {}
    if status not in IDLE:
        if phase == "hard" and status == "working":
            return hard_while_working(cfg, s, ag, e, mode, base, now, rule, row, send, project, ctx, halted, busy,
                                      key, req, cooldown, timeout, out, is_attached, input_idle)
        return out(reason=status)
    if tx_only:
        # From the transcript; "unknown" when it cannot be told, which never counts as cold (see below).
        cache = cache_state(rec, now, rule["prewarm_minutes"], transcript_cache(cdir, sid), unknown="unknown")
        last_turn = tx[0] if tx else 0
    else:
        cache = cache_state(rec, now, rule["prewarm_minutes"])
        last_turn = ts_of(rec.get("updated_at")) or 0
    # Background subagents keep updating the record, so their turn end is the start of idle.
    idle_from = ended_at or max(e["idle_since"], last_turn)
    # A request open (the agent was asked): act on a short idle. At hard, an agent that keeps working idles only
    # briefly; at soft, the READY turn itself restarts idle and warms the cache, so a long min_idle (e.g. 3000 s)
    # would hold the answer until the request expires and the agent is asked again (2026-10-14).
    # Only a live request: one past cooldown + timeout is dropped below and must not shorten the idle.
    live_req = req and now - req["at"] <= cooldown + timeout
    min_idle = min(rule["min_idle_seconds"], HARD_MIN_IDLE) if live_req else rule["min_idle_seconds"]
    if phase == "hard" and not live_req:
        # The long soft wait only defers a compact the agent needs anyway: an agent whose turns last seconds is never
        # seen working, and every wake in the meantime re-reads its whole context (one agent held 505k tokens).
        min_idle = min(min_idle, HARD_IDLE_SECONDS)
    if now - idle_from < min_idle and cache != "cooling":
        return out(reason=f"idle {int(now - idle_from)} s < {min_idle} s")
    if focus_holds(cfg, rule, ag, is_attached, input_idle, e, base, now):
        focus_blocked(s, e, base, now)
        if req.get("id") and req["id"] != "failed" and e.get("ready_wait_logged") != req["id"]:
            ready = ready_marker(cdir, sid, req["id"], req["at"], s.name, pane)
            if ready and ready[0] != "defer":
                # The agent answered and waits for its compact or clear: say what stands, once per request.
                e["ready_wait_logged"] = req["id"]
                log({"at": iso(now), **base, "action": "skipped_focused",
                     "reason": f"focused pane in an attached session; READY id={req['id']} mode={ready[0]} waiting"})
        return out(reason="focused pane in an attached session")
    if now - mode.get("compact_at", -1e18) < cooldown:
        until = datetime.fromtimestamp(mode["compact_at"] + cooldown)
        return out(reason=f"cooldown until {until:%H:%M}")
    if busy:
        return out(reason="another compact in flight")
    if halted:
        return out(reason="halted")
    held = hold_for(key, now, phase)
    if held:
        return out(reason=f"held until {datetime.fromtimestamp(held['until']):%H:%M} ({held['reason']})")
    tasks, stale = background_tasks(cdir, sid, now, rule["busy_max_minutes"])
    for t in stale:
        if t["id"] not in e.setdefault("stale_tasks", []):
            e["stale_tasks"].append(t["id"])
            log({"at": iso(now), **base, "action": "background_stale",
                 "reason": f"{t['kind']} {t['id']} running > {rule['busy_max_minutes']} min; no longer counts as busy"})
    if tasks and phase != "hard":       # hard does not wait for background work (it survives /compact and /clear)
        return out(reason="background: " + ", ".join(f"{t['kind']} {t['id']}" for t in tasks[:3])
                   + (f" +{len(tasks) - 3}" if len(tasks) > 3 else ""))
    defer = mode.get("defer_until", 0)
    if defer > now:
        return out(reason=f"deferred by the agent until {datetime.fromtimestamp(defer):%H:%M}")
    pool = pool_for(cfg, s.name)
    values = {"agent": name, "session": s.name, "project": project, "ctx": context.k(ctx), "now": datetime.now(), "id": "",
              "pool": pool}
    pattern, latest = state_paths(rule, values, pool)
    values.update(state_file=pattern, state_file_latest=latest)
    if req and now - req["at"] > cooldown + timeout:
        mode.pop("request", None)        # an old, unanswered request does not stand for a fresh one
        req = {}

    def do_compact(reason):
        focus = fill(rule["focus_template"], values).strip()
        return act(s, ag, e, mode, base, now, rule, "compact", "/compact" + (f" {focus}" if focus else ""), reason, row,
                   send, cdir, values, cfg=cfg)

    if req and now - req["at"] < max(cooldown, timeout) and not rule["dry_run"]:
        ready = ready_marker(cdir, sid, req["id"], req["at"], s.name, pane)
        if ready and ready[0] == "defer":
            minutes, reason = ready[1]
            if mode.get("defers", 0) >= MAX_DEFERS:
                # The request stays open: hard compacts when it times out, soft asks again after the cooldown.
                if not req.get("refused"):
                    req["refused"] = True
                    log({"at": iso(now), **base, "action": "defer_refused",
                         "reason": f"{MAX_DEFERS} deferrals in a row already; asked for {minutes} min ({reason})"})
                ready = None
            else:
                mode.pop("request", None)
                mode["defers"] = mode.get("defers", 0) + 1
                mode["defer_until"] = now + min(minutes, MAX_DEFER_MINUTES) * 60
                log({"at": iso(now), **base, "action": "deferred",
                     "reason": f"agent: {min(minutes, MAX_DEFER_MINUTES)} min ({reason}), {mode['defers']}/{MAX_DEFERS}"})
                return out("deferred", f"until {datetime.fromtimestamp(mode['defer_until']):%H:%M} ({reason})")
        if ready:
            want, path = ready
            values.update(id=req["id"], state_file=path, state_file_latest=path)
            problem = ""
            try:
                if os.stat(path).st_mtime < req["at"] - 2:
                    problem = "state file not written after the request"
            except OSError:
                problem = "state file missing"
            if not problem and not fnmatch.fnmatchcase(os.path.realpath(path), os.path.realpath(pattern)) and \
                    not fnmatch.fnmatchcase(path, pattern):
                problem = f"state path outside {pattern}"
            mode.pop("request", None)
            # /clear kills running background subagents (measured 2026-10-09: exit 137); shells survive.
            agents = [t["id"] for t in tasks if t["kind"] == "subagent"]
            if want == "clear" and agents and not problem:
                problem = f"background subagents {', '.join(agents[:3])} would die on /clear"
            if want == "clear" and rule["allow_clear"] and not problem:
                return act(s, ag, e, mode, base, now, rule, "clear", "/clear", f"READY mode=clear, state {path}", row,
                           send, cdir, values, cfg=cfg)
            why = f"READY mode={want}" + (f" ({problem}, compacting)" if problem else "")
            if want == "clear" and not rule["allow_clear"]:
                why += " (allow_clear = false)"
            return do_compact(why)
    if req and now - req["at"] < timeout:
        if phase == "hard" and cache == "cold":
            mode.pop("request", None)
            return do_compact("hard: cache went cold before READY, compacting anyway")
        until = datetime.fromtimestamp(req["at"] + timeout)
        return out(reason=f"waiting for READY until {until:%H:%M}")
    # Past this point any open request has timed out (requests are dropped when acted on or deferred).
    if phase == "hard" and (cache == "cold" or req):
        mode.pop("request", None)
        return do_compact("hard: " + (f"no READY within {rule['prepare_timeout_minutes']} min" if req
                                      else "cache cold, no prepare turn") + ", compacting anyway")
    asked_recently = req and now - req["at"] < cooldown
    if cache == "cold":
        return out(reason="soft waits for a warm cache")
    if cache == "unknown" and phase == "soft":     # hard asks first; soft never acts on a cache it cannot see
        return out(reason="soft waits for a warm cache (cache state unknown)")
    if asked_recently:
        until = datetime.fromtimestamp(req["at"] + cooldown)
        return out(reason=f"no READY; asking again after {until:%H:%M}")
    ident = os.urandom(3).hex()
    values["id"] = ident
    text = fill(rule["prepare_template"], values)
    return act(s, ag, e, mode, base, now, rule, "prepare", text,
               f"{phase}, cache {cache}" + (" (prewarm)" if cache == "cooling" else ""), row, send, cdir, values, ident)


def start_prompt_of(cfg, project, name):
    """The project's start prompt (start_prompts) of an agent, or "" (the Herdr plugin hook sends it once per
    process; a /compact keeps the process, so the continuation prompt asks for it again)."""
    proj = cfg.project(project) if project else None
    if not proj or not proj.start_prompts:
        return ""
    names = dict(config_mod.pane_agents(proj, max(proj.pane_count, len(proj.agents))))
    return proj.start_prompts.get(names.get(name, ""), "")


def continue_after_compact(cfg, s, name, pane, sid, project, e, status, now, halted, send, rule, row, out):
    """After a verified /compact: one prompt (continue_template) to go on from the state file, once the agent is
    idle for SETTLE seconds; an agent with a start prompt is asked to run it first. Not sent while halted, logged
    once and kept in dry run (the live daemon still sends it), not retried after a failed send (an alarm), and
    dropped when the agent is not idle within verify_minutes of the proof. Other prompts after the proof (the agent
    working past CONTINUE_GRACE, or someone else's prompt in the transcript) defer it, logged once as
    `continue_deferred` with the kind of the first one: it then goes when the agent is idle again, with a line
    asking to check the state file against the work done since (a stall is worse than a stale state file), and lapses
    after CONTINUE_DEFERRED_MAX. A start prompt is named in the text, as a
    request to run it, not executed as a slash command. Returns the
    row, or None when the step is over and the agent's normal decision follows. An agent whose size cannot be read
    (no record, a record with an error) does not reach this step until it can; past verify_minutes it lapses."""
    p = e["continue"]
    entry = {"at": iso(now), "session": s.name, "pane": pane, "agent": name, "claude_session": sid,
             "ctx_before": p["ctx_before"], "ctx_after": p["ctx_after"], "phase": p["phase"], "dry_run": rule["dry_run"]}
    limit = cfg.compact["verify_minutes"]
    # Two checks on purpose: the tick that defers returns at once (the agent just got other prompts); later ticks
    # skip the detection and only wait for idle or the deferred limit.
    if not p.get("deferred"):
        first = None
        if status == "working" and now - p["at"] > CONTINUE_GRACE:
            first = "working status"     # past the compact turn: someone else's prompt keeps it busy
        elif p.get("sent_at"):
            first = prompt_after_compact(p.get("claude_dir") or claude_dir(s), sid, p["sent_at"])
        if first:
            p.update(deferred=first, deferred_at=now)
            log({**entry, "action": "continue_deferred", "reason": "other prompts after /compact", "first": first})
            return out(reason="continue after /compact: deferred until idle after other prompts")
    if p.get("deferred"):
        if now - p["deferred_at"] > CONTINUE_DEFERRED_MAX:
            e.pop("continue")
            log({**entry, "action": "continue_skipped",
                 "reason": f"not idle within {CONTINUE_DEFERRED_MAX // 3600} h after other prompts"})
            return None
    elif now - p["at"] > limit * 60:
        e.pop("continue")
        log({**entry, "action": "continue_skipped",
             "reason": f"not idle within {limit} min after /compact" + (" (halted)" if halted else "")})
        return None
    since = p.get("deferred_at", p["at"])
    if status not in IDLE or now - since < SETTLE or now - e.get("idle_since", now) < SETTLE:
        # Deliberately ahead of the usual compact decision: right after a compact the context is small.
        return out(reason="continue after /compact: waiting for idle")
    if halted:
        return out(reason="halted (continue prompt not sent)")
    values = p["values"]
    state_file = values.get("state_file_latest") or values.get("state_file", "")
    text = fill(rule["continue_template"], {**values, "now": datetime.now()})
    lang = getattr(cfg, "ui", {}).get("language", i18n.DEFAULT)
    if p.get("deferred"):
        text = i18n.message("compact.continue_deferred", lang) + text
    start = start_prompt_of(cfg, project, name)
    if start:
        text = fill(i18n.message("compact.continue_start", lang), {"start_prompt": start}) + text
    reason = f"after /compact; state {state_file}"
    if rule["dry_run"] or not send:
        if not p.get("dry_logged"):
            p["dry_logged"] = True
            log({**entry, "dry_run": True, "action": "would_continue", "reason": reason, "text": text})
        return out("would_continue", reason)
    e.pop("continue")
    try:
        herdr.prompt(s.name, name, text, timeout=15)
    except herdr.InputHeld:
        e["continue"] = p
        return out(reason=input_held(e, {"session": s.name, "pane": pane, "agent": name}, "continue", now))
    except herdr.HerdrError as err:
        log({**entry, "action": "continue_failed", "reason": str(err)[:300], "text": text})
        alarm(s.name, f"hk compact: continue prompt to {name} after /compact not sent ({err}); the agent waits idle")
        return out(reason=f"continue prompt failed: {err}")
    input_sent(e)
    log({**entry, "action": "continue", "reason": reason, "text": text})
    return out("continue", "after /compact")


def focus_holds(cfg, rule, ag, is_attached, input_idle, e, base, now):
    """True when skip_focused holds this agent back: its pane is focused in an attached session and the computer is
    in use (focus_idle_minutes; read fresh, just before the prompt would be typed). A focused pane nobody uses is
    logged once (`focus_away`) and does not hold back."""
    if not (rule["skip_focused"] and ag.get("focused") and is_attached()):
        return False
    minutes = cfg.compact.get("focus_idle_minutes", 0)
    idle = input_idle() if minutes else None
    if idle is None or idle < minutes * 60:
        e.pop("away_logged", None)
        return True
    if not e.get("away_logged"):
        e["away_logged"] = True
        log({"at": iso(now), **base, "action": "focus_away",
             "reason": f"focused pane in an attached session, no keyboard or mouse input for {int(idle // 60)} min"})
    return False


def focus_blocked(s, e, base, now):
    """Log once per focus and phase that skip_focused holds this agent back; at hard also alarm, since only moving
    the focus lets the compact or clear go (again when an agent first held back at soft grows past hard)."""
    if e.get("focused_logged") in (base["phase"], "hard"):
        return
    e["focused_logged"] = base["phase"]
    log({"at": iso(now), **base, "action": "skipped_focused", "reason": "focused pane in an attached session"})
    if base["phase"] == "hard":
        alarm(s.name, f"hk compact: {base['agent']} is past hard ({context.k(base['ctx_before'])}) and its pane is "
                      "focused; the compact or clear waits until the focus moves")


def hard_while_working(cfg, s, ag, e, mode, base, now, rule, row, send, project, ctx, halted, busy, key, req, cooldown,
                       timeout, out, is_attached, input_idle):
    """Hard threshold on an agent that keeps working: it may never idle for min_idle_seconds, so the prepare
    request goes into its pane while it works (Claude Code queues it for its next turn). The compact or
    clear itself still waits for READY (or the timeout) and a short idle moment, and never comes while the pane
    is focused in an attached session (skip_focused), so the request is not sent then either."""
    if req and now - req["at"] < cooldown + timeout:
        return out(reason="working; hard request open, acting at the next idle moment")
    if now - mode.get("compact_at", -1e18) < cooldown:
        return out(reason="working; cooldown")
    if focus_holds(cfg, rule, ag, is_attached, input_idle, e, base, now):
        focus_blocked(s, e, base, now)
        return out(reason="working; focused pane in an attached session")
    if halted or busy:
        return out(reason="working; " + ("halted" if halted else "another compact in flight"))
    held = hold_for(key, now, "hard")
    if held:
        return out(reason=f"working; held until {datetime.fromtimestamp(held['until']):%H:%M} ({held['reason']})")
    if mode.get("defer_until", 0) > now:
        return out(reason=f"working; deferred until {datetime.fromtimestamp(mode['defer_until']):%H:%M}")
    ident = os.urandom(3).hex()
    pool = pool_for(cfg, s.name)
    values = {"agent": base["agent"], "session": s.name, "project": project, "ctx": context.k(ctx),
              "now": datetime.now(), "id": ident, "pool": pool}
    pattern, latest = state_paths(rule, values, pool)
    values.update(state_file=pattern, state_file_latest=latest)
    return act(s, ag, e, mode, base, now, rule, "prepare", fill(rule["prepare_template"], values),
               "hard while working (queued)", row, send, str(claude_dir(s)), values, ident, queued=True)


def _refresh_rules(cfg, ag, now, base):
    """The rules tree of the agent's repository, refreshed; a failure is logged and never stops the compact."""
    try:
        from .rules import daemon
        res = daemon.before_reload(cfg, ag.get("foreground_cwd") or ag.get("cwd"))
        error = (res or {}).get("error")
    except Exception as err:     # noqa: BLE001 - the rules tree must never block a compact
        error = str(err) or type(err).__name__
    if error:
        log({"at": iso(now), **base, "action": "rules_error", "error": error[:300]})


def act(s, ag, e, mode, base, now, rule, action, text, reason, row, send, cdir, values=None, ident=None, queued=False,
        cfg=None):
    """Send `text` to the agent (or log it in dry run) after checking it is still idle and unchanged
    (queued: only that it is not blocked; the prompt waits in a working agent's queue). Before a compact or clear,
    the rules tree of the agent's repository is refreshed (`cfg` given), so the agent reloads the rules in force."""
    dry = rule["dry_run"]
    if not dry and send:
        if cfg is not None and action in ("compact", "clear"):
            _refresh_rules(cfg, ag, now, base)      # before the idle check: a refresh can take a while
        fresh = herdr.result(s.name, "agent", "get", ag["pane_id"], check=False).get("agent") or {}
        if queued:
            changed = fresh.get("agent_status") == "blocked"
        elif ag.get("agent_status") == "working":      # turn ended, background work only (see turn_end)
            changed = fresh.get("agent_status") != "working" or not turn_end(cdir, base["claude_session"])
        else:
            changed = fresh.get("agent_status") not in IDLE or fresh.get("state_change_seq") != ag.get("state_change_seq")
        if changed:
            row.update(action="none", reason="agent changed state just before sending")
            return row
        try:
            herdr.prompt(s.name, ag.get("name") or ag["pane_id"], text, timeout=15)
        except herdr.InputHeld:
            row.update(action="none", reason=input_held(e, base, action, now))
            return row
        except herdr.HerdrError as err:
            log({"at": iso(now), **base, "action": f"{action}_failed", "reason": str(err)[:300], "text": text})
            if action == "prepare":
                mode["request"] = {"at": now, "id": "failed"}
            else:
                mode["compact_at"] = now
            row.update(action="none", reason=f"send failed: {err}")
            return row
        input_sent(e)
    name = f"would_{action}" if dry else action
    log({"at": iso(now), **base, "action": name, "reason": reason, "text": text})
    if action == "prepare":
        mode["request"] = {"at": now, "id": ident}
    else:
        mode["compact_at"] = now
        mode.pop("defers", None)
        if not dry:
            e["inflight"] = {"kind": action, "at": now, "sid": base["claude_session"], "claude_dir": cdir, "session": s.name,
                             "pane": base["pane"], "agent": base["agent"], "ctx_before": base["ctx_before"],
                             "phase": base["phase"]}
            if values is not None:         # the resume prompt after /clear, the continue prompt after /compact
                e["inflight"]["values"] = {k: v for k, v in values.items() if k != "now"}
            if action == "clear":
                e["inflight"]["id"] = (values or {}).get("id")
    e["last"] = {"action": name, "at": now, "ctx_before": base["ctx_before"], "ctx_after": None}
    row.update(action=name, reason=reason, text=text)
    e["next"] = f"{name}: {reason}"
    return row


# --- commands -------------------------------------------------------------------------------------

def once(cfg, as_json=False, dry_run=False):
    if dry_run:
        cfg.compact["dry_run"] = True
        for r in cfg.compact["rules"]:
            r["dry_run"] = True
    rows = tick(cfg, watches=not dry_run)
    if as_json:
        print(json.dumps(rows, indent=2, ensure_ascii=False))
        return
    st = cfg.compact
    print(f"compact: {'on' if st['enabled'] else 'off'}{' (HALT)' if Path(st['halt_file']).exists() else ''}")
    for r in rows:
        mode = " dry" if r["dry_run"] else ""
        source = f" (ctx_source: {r['ctx_source']})" if r.get("ctx_source") else ""
        print(f"  {r['session']:10} {r['agent']:24} {r['status']:8} {context.k(r['ctx']):>6} {r['phase']:4}"
              f" {r['action'] + mode:22} {r['reason']}{source}")


def pid_alive():
    try:
        pid = int((root() / "daemon.pid").read_text())
        os.kill(pid, 0)
        return pid
    except (OSError, ValueError):
        return None


def heartbeat_path():
    return root() / "heartbeat.json"


def write_atomic(path, text):
    """Readers never see a half-written file: write a temp file next to it, then rename."""
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    tmp.write_text(text)
    os.replace(tmp, path)


def heartbeat(ok, error=""):
    """After every tick: when it ran, whether it acted, since when it has been failing."""
    now = time.time()
    try:
        prev = json.loads(heartbeat_path().read_text())
    except (OSError, ValueError):
        prev = {}
    since = None if ok else (prev.get("failing_since") if not prev.get("ok", True) else None) or now
    write_atomic(heartbeat_path(), json.dumps({"at": now, "ok": ok, "error": error[:300], "failing_since": since,
                                               "pid": os.getpid()}))


def watchdog_check(cfg, now=None):
    """(kind, text) of what is wrong with the daemon, or ("", "") when it ticks and acts. kind is
    two_daemons, no_heartbeat, silent, not_acting or project_gone:<names>. The daemon may be alive but not acting (a
    config error), which launchd's KeepAlive cannot see. Two daemons installed under different labels (an earlier
    release's and this one's) cannot both run (the daemon lock), so the one that runs may be the wrong release. The
    daemon loads the config without checking paths, so a project folder removed under a live agent shows only here and
    in doctor; the kind names the projects, so one more gone alarms again."""
    now = time.time() if now is None else now
    if not cfg.compact["enabled"] or Path(cfg.compact["halt_file"]).exists():
        return "", ""
    labels = daemon_labels()
    if len(labels) > 1:
        return "two_daemons", (f"two compact daemons installed ({', '.join(labels)}); only one can run: "
                               "hk compact install (or install --release <tag>) keeps the one of that release")
    try:
        hb = json.loads(heartbeat_path().read_text())
    except (OSError, ValueError):
        return "no_heartbeat", "no heartbeat: the compact daemon has not run (hk compact install)"
    silent = max(10 * cfg.compact["interval"], WATCHDOG_SILENT_SECONDS)
    if now - hb.get("at", 0) > silent:
        return "silent", f"compact daemon silent since {datetime.fromtimestamp(hb.get('at', 0)):%H:%M}"
    if not hb.get("ok", True) and now - (hb.get("failing_since") or now) > WATCHDOG_FAILING_SECONDS:
        return "not_acting", (f"compact daemon not acting since {datetime.fromtimestamp(hb['failing_since']):%H:%M}: "
                              f"{hb.get('error', '')}")
    gone = [p for p in cfg.projects if not Path(p.path).expanduser().is_dir()]
    if gone:
        return f"project_gone:{','.join(p.name for p in gone)}", (
            "project folder gone: " + ", ".join(f"{p.name} ({p.path})" for p in gone)
            + "; its agent cannot start or move: restore it or `hk remove`, see `hk doctor`")
    return "", ""


def watchdog_problem(cfg, now=None):
    return watchdog_check(cfg, now)[1]


def watchdog(cfg):
    """`hk compact watchdog` (a launchd/systemd timer every 10 min): alarm once per problem, log recovery."""
    path = root() / "watchdog.json"
    try:
        last = json.loads(path.read_text())
    except (OSError, ValueError):
        last = {}
    kind, problem = watchdog_check(cfg)
    now = time.time()
    if kind and kind != last.get("kind"):
        alarm(None, problem)
        log({"at": iso(now), "action": "watchdog_alarm", **watchdog_fields(cfg, kind), "reason": problem})
    elif not kind and last.get("kind"):
        log({"at": iso(now), "action": "watchdog_ok", **watchdog_fields(cfg, last.get("kind") or ""),
             "reason": f"recovered from: {last.get('problem', '')}"})
    write_atomic(path, json.dumps({"at": now, "kind": kind, "problem": problem}))
    print(problem or "compact daemon ok")
    return 1 if problem else 0


PROC_ALARM_SHARE = 0.8


def user_proc_count():
    """Processes of this user (`ps`, one fork: the guard alarms well before forks fail)."""
    r = subprocess.run(["ps", "-U", str(os.getuid()), "-o", "pid="], capture_output=True, text=True, timeout=10)
    return len(r.stdout.split())


def user_proc_limit():
    """The per-user process limit (macOS: kern.maxprocperuid), None when unlimited."""
    soft = resource.getrlimit(resource.RLIMIT_NPROC)[0]
    return None if soft == resource.RLIM_INFINITY else soft


def proc_guard(count=user_proc_count, limit=user_proc_limit):
    """Every daemon tick: alarm once when this user's processes pass 80% of the limit, log the recovery. At the
    limit fork fails in every pane and no agent can run a command (2026-10-21, a runaway `op` recursion). Never
    raises."""
    path = root() / "proc.json"
    try:
        lim = limit()
        if not lim:
            return
        n = count()
        try:
            was = json.loads(path.read_text()).get("high", False)
        except (OSError, ValueError):
            was = False
        high = n > PROC_ALARM_SHARE * lim
        now = time.time()
        if high and not was:
            text = f"processes {n}/{lim} (> {PROC_ALARM_SHARE:.0%} of the per-user limit): look for a runaway loop"
            alarm(None, text)
            log({"at": iso(now), "action": "proc_alarm", "reason": text})
        elif was and not high:
            log({"at": iso(now), "action": "proc_ok", "reason": f"processes {n}/{lim}"})
        if high != was:
            write_atomic(path, json.dumps({"at": now, "high": high, "count": n, "limit": lim}))
    except Exception as e:
        print(f"{iso(time.time())} proc guard failed: {e.__class__.__name__}: {e}", flush=True)


def run_loop():
    """The daemon: one tick every `interval` seconds; exits when herdr-kit's VERSION changes (launchd restarts it)."""
    from . import update
    lock = open(root() / "daemon.lock", "w")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        sys.exit("hk compact: another compact daemon is running")
    (root() / "daemon.pid").write_text(str(os.getpid()))
    started = update.version()
    print(f"{iso(time.time())} compact daemon {started} started (pid {os.getpid()})", flush=True)
    while True:
        interval = 15
        proc_guard()
        try:
            cfg = config_mod.load(check_paths=False)
            interval = cfg.compact["interval"]
            tick(cfg)
            from . import switch        # late: switch imports this module
            switch.safe_tick(cfg)       # hk switch: at most once a minute, never raises
            heartbeat(True)
        except config_mod.ConfigError as e:
            print(f"{iso(time.time())} config error, not acting: {e.errors[0]}", flush=True)
            heartbeat(False, f"config error: {e.errors[0]}")
        except Exception as e:   # one bad tick must not stop the daemon
            print(f"{iso(time.time())} tick failed: {e.__class__.__name__}: {e}", flush=True)
            heartbeat(False, f"tick failed: {e.__class__.__name__}: {e}")
        if update.version() != started:
            print(f"{iso(time.time())} herdr-kit changed to {update.version()}, exiting for a restart", flush=True)
            return
        time.sleep(interval)


def report(days=7, now=None, as_json=False, keep=None):
    """`hk compact report`: what the daemon and `hk activate` did over the last days, per agent and in
    total, from the log: compacts and clears proven, context freed, deferrals, alarms, plugin reloads,
    watchdog alarms. The numbers for checking the thresholds (how often per agent and day, whether
    agents lose the thread: alarms and failed resumes). `prep~`/`prep^` are the median and largest context
    at a live prepare request, for reviewing the thresholds. Continuation prompts after /compact: sent, deferred by
    other prompts, lapsed and failed, how the deferred ones ended and how many still wait; a deferral before the
    window whose send falls inside it counts as a plain send. `keep(entry) -> bool` (the pool wall) limits the figures to
    the lines a caller may see; the lines left out are counted, and the report says so."""
    now = time.time() if now is None else now
    since = now - days * 86400
    per, total = {}, {"plugins_reloaded": 0, "plugins_reload_failed": 0, "watchdog_alarm": 0, "held": 0}
    cont = {"sent": 0, "sent_after_deferral": 0, "deferred": 0, "lapsed": 0, "lapsed_after_deferral": 0, "failed": 0}
    waiting = set()                     # agents with a deferred continuation not yet sent or lapsed
    hidden = 0
    try:
        lines = log_path().read_text().splitlines()
    except OSError:
        lines = []
    for raw in lines:
        try:
            e = json.loads(raw)
        except ValueError:
            continue
        if not isinstance(e, dict):
            continue
        if (ts_of(e.get("at")) or 0) < since:
            continue
        if keep and not keep(e):
            hidden += 1
            continue
        a = e.get("action")
        if isinstance(a, str) and a in total:
            total[a] += 1
        who = f"{e.get('session')}/{e.get('agent')}"
        if a == "continue_deferred":
            cont["deferred"] += 1
            waiting.add(who)
        elif a in ("continue", "continue_skipped", "continue_failed"):
            kind = {"continue": "sent", "continue_skipped": "lapsed", "continue_failed": "failed"}[a]
            cont[kind] += 1
            if who in waiting and kind != "failed":
                cont[f"{kind}_after_deferral"] += 1
            waiting.discard(who)
        if a == "continue_failed":
            a = "resume_failed"         # the agent was left without its next step, as after a failed resume
        if not e.get("agent") or a not in ("verified", "cleared", "deferred", "alarm", "resume_failed", "prepare"):
            continue
        r = per.setdefault(f"{e.get('session')}/{e['agent']}", {"compacts": 0, "clears": 0, "prepares": 0,
                                                                "deferred": 0, "alarms": 0, "resume_failed": 0,
                                                                "freed": 0, "peak": 0, "at_prepare": [],
                                                                "dry_prepares": 0})
        dry = a == "prepare" and e.get("dry_run")           # dry runs apart, so prepares match prep~/prep^
        r["dry_prepares" if dry else "compacts" if a == "verified" else "clears" if a == "cleared" else
          "prepares" if a == "prepare" else "deferred" if a == "deferred" else
          "resume_failed" if a == "resume_failed" else "alarms"] += 1
        before, after = context.num(e.get("ctx_before")), context.num(e.get("ctx_after"))
        if a == "prepare" and before and not e.get("dry_run"):
            r["at_prepare"].append(before)
        if a in ("verified", "cleared") and before and after is not None:
            r["freed"] += before - after
            r["peak"] = max(r["peak"], before)
    for r in per.values():
        sizes = r.pop("at_prepare")
        r["prepare_median"] = int(statistics.median(sizes)) if sizes else 0
        r["prepare_max"] = max(sizes, default=0)
    cont["still_deferred"] = len(waiting)
    total["continuations"] = cont
    if as_json:
        print(json.dumps({"days": days, "agents": per, "total": total, **({"hidden": hidden} if hidden else {})},
                         indent=1))
        return
    print(f"last {days} day(s), from {log_path()}")
    print(f"{'agent':<34} {'compact':>7} {'clear':>5} {'per day':>7} {'freed':>7} {'peak':>6} {'prep~':>6} {'prep^':>6} {'defer':>5} {'alarm':>5} {'lost':>4}")
    for k, r in sorted(per.items(), key=lambda kv: -(kv[1]["compacts"] + kv[1]["clears"])):
        n = r["compacts"] + r["clears"]
        print(f"{k:<34} {r['compacts']:>7} {r['clears']:>5} {n / days:>7.1f} {context.k(r['freed']):>7} "
              f"{context.k(r['peak']):>6} {context.k(r['prepare_median']):>6} {context.k(r['prepare_max']):>6} "
              f"{r['deferred']:>5} {r['alarms']:>5} {r['resume_failed']:>4}")
    print(f"plugin reloads {total['plugins_reloaded']} (failed {total['plugins_reload_failed']}), "
          f"watchdog alarms {total['watchdog_alarm']}, holds {total['held']}")
    print(f"continuations: {cont['sent']} sent ({cont['sent_after_deferral']} after other prompts), "
          f"{cont['deferred']} deferred ({cont['still_deferred']} still waiting), {cont['lapsed']} lapsed "
          f"({cont['lapsed_after_deferral']} after deferral), "
          f"{cont['failed']} failed")
    if hidden:
        print(pools_mod.hidden_line(hidden, "log line"))


def parsed(line):
    """The log line as a dict, or None when it is not JSON (or not an object)."""
    try:
        e = json.loads(line)
    except ValueError:
        return None
    return e if isinstance(e, dict) else None


def tail(n=20, follow=False, keep=None, group=None):
    """`hk compact log`. `keep(entry) -> bool` (the pool wall; the entry is None for a line that is not JSON) drops the
    lines a caller may not see before the last `n` are taken, and the lines left out are counted on a last line.
    `group(lines) -> [(heading, lines)]` prints the lines under headings (a human on several pools)."""
    path = log_path()
    path.touch(mode=0o600)
    lines = path.read_text().splitlines()
    hidden = 0
    if keep:
        kept = [ln for ln in lines if keep(parsed(ln))]
        hidden, lines = len(lines) - len(kept), kept
    lines = lines[-n:]
    for heading, rows in group(lines) if group else [(None, lines)]:
        if heading:
            print(heading)
        for line in rows:
            print(format_entry(line))
    if hidden:
        print(pools_mod.hidden_line(hidden, "log line"))
    if not follow:
        return
    with open(path) as fh:
        fh.seek(0, os.SEEK_END)
        while True:
            line = fh.readline()
            if line:
                if not keep or keep(parsed(line)):
                    print(format_entry(line.rstrip("\n")), flush=True)
            else:
                time.sleep(1)


def format_entry(line):
    try:
        e = json.loads(line)
    except ValueError:
        return line
    if not isinstance(e, dict):         # JSON, but not a log entry
        return line
    t = context.parse_time(e.get("at"))
    when = t.astimezone().strftime("%m-%d %H:%M:%S") if t else "?"
    sizes = context.k(e.get("ctx_before")) + (f"→{context.k(e['ctx_after'])}" if e.get("ctx_after") is not None else "")
    who = f"{e.get('session', '')}/{e.get('agent', '')}" if e.get("agent") else ""
    return f"{when} {str(e.get('action', '')):20} {who:34} {sizes if e.get('agent') else '':>12} {e.get('reason', '')}"


def reset(cfg, agent, keep=None):
    """Clear the failure and in-flight marks of the matching state entries. `keep(key, entry)` (key `<session>/<pane>`)
    limits it to the entries a caller behind a pool wall may touch."""
    n = 0
    with state() as data:
        for key, e in data.items():
            if key.startswith("_") or not isinstance(e, dict):
                continue
            if keep and not keep(key, e):
                continue
            if agent in ("all", key, e.get("agent")):
                for f in ("failed", "inflight", "live", "dry", "continue"):
                    e.pop(f, None)
                n += 1
    print(f"reset {n} agent(s)")


def halt(on, cfg=None):
    path = Path((cfg or config_mod.load(check_paths=False)).compact["halt_file"])
    if on:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"halted {iso(time.time())}\n")
        print(f"compact halted ({path}); `hk compact resume` lifts it")
    else:
        path.unlink(missing_ok=True)
        print("compact resumed")


def summary(cfg, sessions=None):
    """One line for `hk status`, or None when the steward is off and never ran. `sessions` (names) limits the
    figures to the entries of those sessions: a view behind a pool wall names no agent of another pool."""
    st = cfg.compact
    data = read_state()
    if not st["enabled"] and not data:
        return None
    pid = pid_alive()
    parts = ["on" if st["enabled"] else "off"]
    if Path(st["halt_file"]).exists():
        parts.append("HALT")
    parts.append(f"daemon pid {pid}" if pid else "daemon not running (hk compact install)")
    entries = [e for k, e in data.items() if not k.startswith("_") and isinstance(e, dict)
               and (sessions is None or k.partition("/")[0] in sessions)]
    alarms = sum(1 for e in entries if e.get("failed"))
    last = max((e["last"] for e in entries if e.get("last")), key=lambda x: x["at"], default=None)
    if last:
        agent = next(e.get("agent", "") for e in entries if e.get("last") is last)
        when = datetime.fromtimestamp(last["at"]).strftime("%H:%M")
        size = context.k(last["ctx_before"]) + (f"→{context.k(last['ctx_after'])}" if last.get("ctx_after") is not None else "")
        parts.append(f"last {last['action']} {agent} {when} {size}".replace("  ", " "))
    if alarms:
        parts.append(f"⚠ {alarms} alarm(s): hk compact log")
    return "compact: " + " · ".join(parts)


def column(cfg, row, data):
    """COMPACT column of the Context tab: the next step and why/when, then the last result."""
    e = data.get(f"{row['session']}/{row['pane_id']}") or {}
    if e.get("sid") and e["sid"] != row.get("session_id"):
        e = {}
    parts = []
    held = hold_for(f"{row['session']}/{row['pane_id']}", time.time())
    if held:
        parts.append(f"held until {datetime.fromtimestamp(held['until']):%H:%M} ({held['reason']})")
    if e.get("failed"):
        parts.append("⚠ alarm")
    elif e.get("inflight"):
        parts.append(f"{e['inflight'].get('kind', 'compact')}: waiting for proof")
    elif e.get("next") and row.get("context_tokens") is not None:
        parts.append(e["next"])
    else:
        ctx = row.get("context_tokens")
        if ctx is not None and row.get("agent"):
            rule = rule_for(cfg.compact, row["session"], row["agent"])
            if not rule["exclude"]:
                parts.append("hard" if ctx >= rule["hard"] else "soft" if ctx >= rule["soft"] else "")
    last = e.get("last") or {}
    seen = row.get("last_compact")      # a compact in the transcript after the record (context.after_compact)
    seen_at = ts_of(seen.get("at")) if seen else None
    if seen_at and (not last or last["action"] not in ("verified", "cleared") or seen_at > last["at"]):
        # newer than the daemon's own (auto, or /compact by hand); no 6 h limit on purpose: until the next turn
        # it still describes the context as it is now
        parts.append(context.compact_text(seen))
    elif last and last["action"] in ("verified", "cleared") and time.time() - last["at"] < 6 * 3600:
        size = context.k(last["ctx_before"]) + (f"→{context.k(last['ctx_after'])}" if last.get("ctx_after") is not None else "")
        parts.append(f"{'done' if last['action'] == 'verified' else 'cleared'} {datetime.fromtimestamp(last['at']):%H:%M} {size}")
    return " · ".join(p for p in parts if p) or "—"


# --- service --------------------------------------------------------------------------------------

def launch_agents_dir():
    return config_mod.home() / "Library" / "LaunchAgents"


def plist_path():
    return launch_agents_dir() / f"{LABEL}.plist"


def plist_label(path):
    """The Label of a launchd plist, or None when it cannot be read. Other programs' plists that launchd accepts
    but Python's strict XML parser rejects (e.g. a bare `&` in a string) fall back to a plain text match."""
    try:
        data = Path(path).read_bytes()
    except OSError:
        return None
    try:
        label = plistlib.loads(data).get("Label")
    except Exception:   # noqa: BLE001 - any parse error (ExpatError is not a ValueError); never stop hk on it
        m = re.search(rb"<key>\s*Label\s*</key>\s*<string>([^<]+)</string>", data)
        label = m.group(1).decode("utf-8", "replace").strip() if m else None
    return label if isinstance(label, str) else None


def service_plists():
    """{label: plist path} of this daemon and its watchdog under every label prefix found in LaunchAgents: today's
    labels and those of earlier releases (LABEL_SUFFIX). Reads files only; never calls launchctl."""
    d = launch_agents_dir()
    out = {}
    for path in sorted(d.glob("*.plist")) if d.is_dir() else []:
        label = plist_label(path)
        if label and label.endswith((LABEL_SUFFIX, LABEL_SUFFIX + ".watchdog")) and label[:-len(LABEL_SUFFIX)]:
            out[label] = path
    return out


def daemon_labels():
    """Labels of the installed compact daemons (not watchdogs), today's first; more than one is a problem."""
    labels = [label for label in service_plists() if label.endswith(LABEL_SUFFIX)]
    return sorted(labels, key=lambda label: (label != LABEL, label))


def plist_root(path):
    """herdr-kit folder a plist runs (its `.../bin/herdr-kit`), or None."""
    try:
        m = re.search(r"(/[^<\s'\"]+)/bin/herdr-kit", Path(path).read_text())
    except OSError:
        return None
    return Path(m.group(1)) if m else None


def retire_plists(plists, reason):
    """Boot out each {label: path} agent, back its plist up to the backup folder (with a timestamp) and remove it.
    Returns [(label, path, backup)] for restore_plists."""
    domain = f"gui/{os.getuid()}"
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    done = []
    for label, path in plists.items():
        subprocess.run(["launchctl", "bootout", f"{domain}/{label}"], capture_output=True)
        backup = config_mod.backup_dir() / f"{path.name}.{stamp}"
        backup.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, backup)
        path.unlink()
        done.append((label, path, backup))
        print(f"removed launchd agent {label} ({reason}); its plist is backed up at {backup}")
        log({"at": iso(time.time()), "action": "service_label_retired", "reason": f"{label}: {reason}; backup {backup}"})
    return done


BOOTSTRAP_DELAYS = (0.5, 1, 2, 4)       # seconds before each further try of `launchctl bootstrap`


def bootstrap(domain, path):
    """`launchctl bootstrap`, tried again on a refusal: right after `bootout` launchd can answer error 5 while the
    agent it just removed is still being torn down. The last answer is returned."""
    cmd = ["launchctl", "bootstrap", domain, str(path)]
    r = subprocess.run(cmd, capture_output=True, text=True)
    for delay in BOOTSTRAP_DELAYS:
        if not r.returncode:
            break
        time.sleep(delay)
        r = subprocess.run(cmd, capture_output=True, text=True)
    return r


def restore_plists(done):
    """Undo retire_plists: put each plist back and bootstrap it again. True when launchd loaded every one."""
    domain = f"gui/{os.getuid()}"
    loaded = True
    for label, path, backup in done:
        shutil.copy2(backup, path)
        r = bootstrap(domain, path)
        if r.returncode:
            loaded = False
            print(f"put the plist of {label} back at {path}, but launchd did not load it: {r.stderr.strip()}")
        else:
            print(f"restored launchd agent {label} ({path})")
    return loaded


def undo_install(domain, path, previous, moved):
    """After the new daemon did not load: put back what ran before, and say what is there now. `previous` is the
    plist this install overwrote, `moved` what migrate_labels retired. With neither, the new plist stays, so launchd
    loads it at the next login."""
    loaded = restore_plists(moved)
    if previous is None:
        if not moved:
            return f"no daemon is loaded; the plist stays at {path}: run hk compact install again"
        path.unlink(missing_ok=True)
        return ("the earlier agents are restored" if loaded
                else "launchd did not load the earlier agents: run hk compact install again")
    path.write_bytes(previous)
    if bootstrap(domain, path).returncode or not loaded:
        return f"the previous plist is back at {path}, but launchd did not load it: run hk compact install again"
    return "the previous daemon is restored"


def migrate_labels():
    """Before installing under today's labels: retire the agents installed under an earlier release's labels, so
    the daemon never runs twice. Returns what restore_plists needs if the install then fails."""
    old = {label: path for label, path in service_plists().items() if label not in (LABEL, WATCHDOG_LABEL)}
    return retire_plists(old, f"moved to {LABEL}") if old else []


def unit_path():
    base = os.environ.get("XDG_CONFIG_HOME") or config_mod.home() / ".config"
    return Path(base) / "systemd" / "user" / "herdr-kit-compact.service"


def service_env():
    path = os.pathsep.join(dict.fromkeys([str(Path(herdr.binary()).parent), str(config_mod.home() / ".local" / "bin"),
                                          "/opt/homebrew/bin", "/usr/local/bin", "/usr/bin", "/bin"]))
    return {"PATH": path, "HOME": str(config_mod.home()), "HERDR_BIN_PATH": herdr.binary()}


def render_plist():
    """Interactive, not Background: a Herdr server the daemon starts (hk handoff) inherits the job's launchd role, and
    with Background it and every pane in it run at PRI 4 and lag. Standard or no key gives 20, a terminal 31."""
    from xml.sax.saxutils import escape
    logf = config_mod.cache_dir() / "logs" / "compact.log"
    env = "".join(f"<key>{escape(k)}</key><string>{escape(v)}</string>" for k, v in service_env().items())
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>{LABEL}</string>
<key>ProgramArguments</key><array><string>{escape(config_mod.hk_binary())}</string><string>compact</string><string>run</string></array>
<key>EnvironmentVariables</key><dict>{env}</dict>
<key>RunAtLoad</key><true/>
<key>KeepAlive</key><true/>
<key>ThrottleInterval</key><integer>30</integer>
<key>ProcessType</key><string>Interactive</string>
<key>StandardOutPath</key><string>{escape(str(logf))}</string>
<key>StandardErrorPath</key><string>{escape(str(logf))}</string>
</dict></plist>
"""


def watchdog_plist_path():
    return launch_agents_dir() / f"{WATCHDOG_LABEL}.plist"


def render_watchdog_plist():
    from xml.sax.saxutils import escape
    logf = config_mod.cache_dir() / "logs" / "compact-watchdog.log"
    env = "".join(f"<key>{escape(k)}</key><string>{escape(v)}</string>" for k, v in service_env().items())
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>Label</key><string>{WATCHDOG_LABEL}</string>
<key>ProgramArguments</key><array><string>{escape(config_mod.hk_binary())}</string><string>compact</string><string>watchdog</string></array>
<key>EnvironmentVariables</key><dict>{env}</dict>
<key>StartInterval</key><integer>{WATCHDOG_INTERVAL}</integer>
<key>ProcessType</key><string>Background</string>
<key>StandardOutPath</key><string>{escape(str(logf))}</string>
<key>StandardErrorPath</key><string>{escape(str(logf))}</string>
</dict></plist>
"""


def render_watchdog_units():
    env = "\n".join(f"Environment={shlex.quote(f'{k}={v}')}" for k, v in service_env().items())
    service = f"""[Unit]
Description=herdr-kit compact watchdog

[Service]
Type=oneshot
ExecStart={shlex.quote(config_mod.hk_binary())} compact watchdog
{env}
"""
    timer = f"""[Unit]
Description=herdr-kit compact watchdog every {WATCHDOG_INTERVAL // 60} min

[Timer]
OnBootSec=5min
OnUnitActiveSec={WATCHDOG_INTERVAL}s

[Install]
WantedBy=timers.target
"""
    return service, timer


def render_unit():
    env = "\n".join(f"Environment={shlex.quote(f'{k}={v}')}" for k, v in service_env().items())
    return f"""[Unit]
Description=herdr-kit compact daemon

[Service]
ExecStart={shlex.quote(config_mod.hk_binary())} compact run
Restart=always
RestartSec=30
{env}

[Install]
WantedBy=default.target
"""


def label_state(label):
    """"running", "loaded" (installed, not running) or "missing" of one launchd label."""
    r = subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/{label}"], capture_output=True, text=True)
    return "running" if r.returncode == 0 and "state = running" in r.stdout else "loaded" if r.returncode == 0 else "missing"


def service_supported():
    """The service manager `install` uses here ("launchd", "systemd --user"), or None where there is none."""
    if platform.system() == "Darwin":
        return "launchd"
    if platform.system() == "Linux" and shutil.which("systemctl"):
        return "systemd --user"
    return None


def service_state():
    """"running", "loaded" (installed, not running), or "missing". On macOS the daemon under today's label, else
    under an earlier release's label (until `hk compact install` moves it)."""
    if platform.system() == "Darwin":
        labels = daemon_labels()
        return label_state(labels[0]) if labels else "missing"
    if not unit_path().exists():
        return "missing"
    r = subprocess.run(["systemctl", "--user", "is-active", "herdr-kit-compact"], capture_output=True, text=True)
    return "running" if r.stdout.strip() == "active" else "loaded"


def releases_dir():
    base = os.environ.get("XDG_DATA_HOME") or config_mod.home() / ".local" / "share"
    return Path(base) / "herdr-kit" / "releases"


def service_root():
    """herdr-kit folder the installed daemon runs from (from its launchd plist / systemd unit), or None. On macOS
    the daemon under today's label, else under an earlier release's label."""
    if platform.system() == "Darwin":
        labels = daemon_labels()
        return plist_root(service_plists()[labels[0]]) if labels else None
    return plist_root(unit_path())


def verify_release(tag):
    """(folder, sha) of a released tag ready to run: on origin/main, checked out clean (created if missing)."""
    from . import update
    if not re.fullmatch(r"v\d+\.\d+\.\d+", tag or ""):
        sys.exit("hk compact install --release: give a tag like v0.8.3")
    no_git = "use --release-file herdr-kit-X.Y.Z.tar.gz (docs/reference/install.md: Install from a release archive)"
    if not shutil.which("git"):
        sys.exit(f"hk compact install --release: git not found; {no_git}")
    if not (update.ROOT / ".git").exists():
        sys.exit(f"hk compact install --release: {update.ROOT} is not a git checkout; {no_git}")
    target = releases_dir() / tag
    update.git("fetch", "--tags", "--quiet", "origin", check=False)
    sha = update.git("rev-parse", f"{tag}^{{commit}}", check=False)
    if not sha:
        sys.exit(f"hk compact install --release: no tag {tag}")
    # Only a commit that went through main (PR, review, CI) runs in production.
    if subprocess.run(["git", "-C", str(update.ROOT), "merge-base", "--is-ancestor", sha, "origin/main"],
                      capture_output=True).returncode:
        sys.exit(f"hk compact install --release: {tag} ({sha[:12]}) is not on origin/main")
    if not (target / "bin" / "herdr-kit").exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        update.git("worktree", "add", "--detach", str(target), tag)
        print(f"release {tag} checked out at {target}")
    head = subprocess.run(["git", "-C", str(target), "rev-parse", "HEAD"], capture_output=True, text=True).stdout.strip()
    dirty = subprocess.run(["git", "-C", str(target), "status", "--porcelain"], capture_output=True, text=True).stdout.strip()
    if head != sha or dirty:
        sys.exit(f"hk compact install --release: {target} is not a clean checkout of {tag} "
                 f"(HEAD {head[:12] or '?'}, tag {sha[:12]}{', modified files' if dirty else ''}); "
                 f"remove it with: " + (f"git -C {update.ROOT} worktree remove --force {target}"
                                         if (target / ".git").exists() else f"rm -rf {target}"))
    return target, sha


def install_release(tag):
    """Run the daemon (and its watchdog) from a released tag: a detached git worktree of this checkout under
    releases/<tag>, with releases/current pointing at it. A merge to main then changes nothing in production
    until `install --release` again."""
    from . import migrate_ledger
    if migrate_ledger.triple(tag) is not None:      # a tag that is no version is `verify_release`'s to refuse
        rollback_gate(tag)          # first: a refusal must not add a worktree of an older tag
    target, sha = verify_release(tag)
    switch(target, tag, sha)


def release_policy():
    """(repository, require_signature) from [release]; the repository defaults to the running release's own."""
    from . import release
    from .reconcile import ROOT
    try:
        st = config_mod.load(check_paths=False).release
    except config_mod.ConfigError as e:
        sys.exit(f"hk compact install --release-file: {e}")
    return st["repository"] or release.default_repository(ROOT), st["require_signature"]


def install_release_file(path, sha256=None, bundle=None):
    """Like install_release, from a release archive instead of git. When a Sigstore bundle sits next to it (or
    `bundle` names one) and cosign is installed, the SHA256SUMS next to it must carry the signature of the release
    workflow of the [release] repository for this tag; [release] require_signature makes a missing bundle or cosign an
    error. The archive is then checked against the signed checksums (and `sha256` when given), and unpacked into
    releases/vX.Y.Z (an existing folder only when it holds the same files)."""
    from . import release
    path = Path(path).expanduser()
    repository, require = release_policy()
    try:
        rollback_gate(f"v{release.version_of(path)}")       # first: nothing is read or unpacked for a refusal
    except release.ReleaseError:
        pass                                                # a name that is no version: the checks below say so
    try:
        note, signed = release.signature(path, bundle, repository, require)
        data, digest = release.verify(path, sha256, sums=signed)   # read once; unpacked from these bytes
        version = release.version_of(path)
        target, reused = release.unpack(data, path.name, releases_dir(), version)
    except release.ReleaseError as e:
        sys.exit(f"hk compact install --release-file: {e}")
    print(f"release v{version}: checksum OK, {note}; "
          f"{'already at' if reused else 'unpacked to'} {target} (sha256 {digest})")
    commit = release.info(target).get("commit", "?")
    switch(target, f"v{version}", f"{commit} sha256:{digest}", source=path.name)


def rollback_gate(tag):
    """Exit with the refusal when a migrate marker or a moved-out ledger entry was written by a release newer than `tag`
    (it would read the marker as a handoff and ignore the ledger), whatever the config says; `install --release` and
    `--release-file` have no flag past it. It is a guard of the installs that go through here, not a lock: a plain
    `hk compact install`, a `git checkout` of an older tag, an older archive's installer and older code never ask it."""
    from . import migrate_ledger
    if why := migrate_ledger.rollback_refusal(tag):
        sys.exit(why)


def switch(target, tag, ident, source=None):
    """Point the daemon at a release folder after the config gate; keep releases/current in step. First of all the
    rollback gate: a release older than the one that wrote a migrate marker or a moved-out ledger entry is refused (it
    would read the marker as a handoff and ignore the ledger), whatever the config says; `switch` has no flag past it.
    The installs ask it before they touch anything; it is asked again here, for every caller of `switch`. Only a release
    that has this gate asks it (see `rollback_gate`)."""
    rollback_gate(tag)
    hk = str(target / "bin" / "herdr-kit")
    # Gate: the release, through its own launcher (the interpreter the daemon will use), must load this
    # machine's config the way the daemon does (`compact status` exits 1 on a config error).
    try:
        check = subprocess.run([hk, "compact", "status"], capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        sys.exit(f"hk compact install --release: {tag}: `compact status` did not finish in 60 s; not installing")
    if check.returncode:
        sys.exit(f"hk compact install --release: {tag} does not accept the config "
                 f"{config_mod.config_path()}:\n{(check.stderr or check.stdout).strip()[-1500:]}")
    r = subprocess.run([hk, "compact", "install"], text=True)
    if r.returncode:
        sys.exit(r.returncode)
    keep_only(target)
    link = target.parent / "current"        # releases/current: a stable path to the active release (prechecks)
    tmp = link.with_name(".current.tmp")
    tmp.unlink(missing_ok=True)
    tmp.symlink_to(target.name)
    os.replace(tmp, link)
    log({"at": iso(time.time()), "action": "service_installed",
         "reason": f"release {tag} {ident} from {source + ' -> ' if source else ''}{target}"})
    print(f"compact daemon now runs {tag} from {target}; upgrade: hk compact install --release <newer tag> "
          f"(or --release-file <newer archive>); back to this checkout: hk compact install")
    link_plugin(target)
    prune_hint(target)


def link_plugin(target):
    """Point the Herdr plugin at the installed release's plugin/, so Herdr's hooks run the code the daemon runs and
    a pruned earlier release leaves no dangling link. The same target `setup.plugin_target()` names once the
    release's daemon is installed (a resolved release folder), so `hk doctor` and the post-update step keep it.
    Only with Herdr installed; a failure is a warning."""
    from . import herdr, setup
    plugin = Path(target).resolve() / "plugin"
    if herdr.version() is None:
        print(f"Herdr plugin {setup.PLUGIN_ID}: Herdr not found, not linked (later: herdr plugin link {plugin})")
        return
    try:
        changed = setup.ensure_plugin_linked(quiet=True, plugin_dir=plugin)
    except (herdr.HerdrError, OSError) as e:
        print(f"warning: Herdr plugin {setup.PLUGIN_ID} not linked to {plugin}: {e}; "
              f"the daemon is installed; link it with: herdr plugin link {plugin}")
        return
    print(f"Herdr plugin {setup.PLUGIN_ID} linked to {plugin}" if changed
          else f"Herdr plugin {setup.PLUGIN_ID}: already linked to {plugin}")


def keep_only(target):
    """After a release installed its own agents: retire every other compact agent, so the daemon of `target` is the
    only one. A release before the label change installs under its own (earlier) label and knows nothing of
    today's, so going back to it would otherwise leave today's daemon running, holding the daemon lock."""
    if platform.system() != "Darwin":
        return
    want = Path(target).resolve()
    others = {label: path for label, path in service_plists().items()
              if (plist_root(path) or Path("/")).resolve() != want}
    mine = {label for label, path in service_plists().items() if label not in others}
    if others and mine:                  # never leave no daemon: only when the target installed its own
        retire_plists(others, f"the active release is {target.name}")


def prune_hint(target):
    """Name the releases older than the last two that may go; never the active one or the daemon's. Removes nothing."""
    from . import release, update
    old = release.prunable(releases_dir(), protect=(target, service_root(), releases_dir() / "current"))
    if old:
        print("releases older than the last two (remove when you no longer need them for a rollback):")
        for p in old:
            print(f"  {release.removal(p, update.ROOT)}")


def install():
    (config_mod.cache_dir() / "logs").mkdir(parents=True, exist_ok=True)
    if platform.system() == "Darwin":
        p = plist_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        target = f"gui/{os.getuid()}"
        previous = p.read_bytes() if p.exists() else None
        moved = migrate_labels()                # an earlier release's labels: out first, so one daemon at a time
        subprocess.run(["launchctl", "bootout", f"{target}/{LABEL}"], capture_output=True)
        p.write_text(render_plist())
        r = bootstrap(target, p)
        if r.returncode:
            sys.exit(f"launchctl bootstrap failed: {r.stderr.strip()}; {undo_install(target, p, previous, moved)}")
        print(f"installed launchd agent {LABEL} ({p})")
        w = watchdog_plist_path()
        subprocess.run(["launchctl", "bootout", f"{target}/{WATCHDOG_LABEL}"], capture_output=True)
        w.write_text(render_watchdog_plist())
        r = bootstrap(target, w)
        if r.returncode:
            sys.exit(f"launchctl bootstrap (watchdog) failed: {r.stderr.strip()}")
        print(f"installed launchd agent {WATCHDOG_LABEL} ({w}), every {WATCHDOG_INTERVAL // 60} min")
    else:
        p = unit_path()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(render_unit())
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=False)
        r = subprocess.run(["systemctl", "--user", "enable", "--now", "herdr-kit-compact"], capture_output=True, text=True)
        if r.returncode:
            sys.exit(f"systemctl failed: {r.stderr.strip()}")
        print(f"installed systemd user unit herdr-kit-compact ({p})")
        service, timer = render_watchdog_units()
        p.with_name("herdr-kit-compact-watchdog.service").write_text(service)
        p.with_name("herdr-kit-compact-watchdog.timer").write_text(timer)
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=False)
        r = subprocess.run(["systemctl", "--user", "enable", "--now", "herdr-kit-compact-watchdog.timer"],
                           capture_output=True, text=True)
        if r.returncode:
            sys.exit(f"systemctl (watchdog) failed: {r.stderr.strip()}")
        print("installed systemd user timer herdr-kit-compact-watchdog")


def uninstall():
    if platform.system() == "Darwin":
        plists = {LABEL: plist_path(), WATCHDOG_LABEL: watchdog_plist_path(), **service_plists()}   # earlier labels too
        for label, path in plists.items():
            subprocess.run(["launchctl", "bootout", f"gui/{os.getuid()}/{label}"], capture_output=True)
            path.unlink(missing_ok=True)
    else:
        for unit in ("herdr-kit-compact-watchdog.timer", "herdr-kit-compact"):
            subprocess.run(["systemctl", "--user", "disable", "--now", unit], capture_output=True)
        for name in ("herdr-kit-compact.service", "herdr-kit-compact-watchdog.service", "herdr-kit-compact-watchdog.timer"):
            unit_path().with_name(name).unlink(missing_ok=True)
    print("compact service removed")
