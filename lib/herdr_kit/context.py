# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`hk context`: context size, prompt-cache state and the cost of asking each agent right now.

The numbers come from per-session context records in `[context] state_dir`, one `<claude session id>.json` per
conversation, written by any program that follows docs/context-records.md (the public interface; one writer is
context-steward-plugin, a Claude Code plugin). herdr-kit joins them to Herdr agents through `agent_session.value`.
Format (schema 1; unknown fields are ignored):

    {"schema": 1, "session_id": "…", "updated_at": "…Z", "model": "…", "context_tokens": 182000,
     "cache": {"ttl_seconds": 3600, "last_request_at": "…Z", "expires_at": "…Z"},
     "recache_tokens_if_cold": 180000,
     "cost": {"next_prompt_warm_usd": 0.12, "next_prompt_cold_usd": 1.35, "session_total_usd": 14.3,
              "prices_per_mtok": {"input": 5, "cache_write_5m": 6.25, "cache_write_1h": 10, "cache_read": 0.5}}}

Warm or cold is decided here from `cache.expires_at`, because a cache goes cold without a new record.

A compact (auto or `/compact`) shows up in a record only if its writer says so in the optional `compact` field
({"trigger": auto|manual|plugin, "at", "pre_tokens", "post_tokens"}, valid when `at` is after `cache.last_request_at`). Otherwise the
Claude Code transcript (`<claude config dir>/projects/*/<session id>.jsonl`) is read from its end: a
`compact_boundary` newer than the record and than the last main-thread turn means the conversation was
compacted since, and the row shows its `postTokens` on a cold cache; a transcript written long after the record
marks the record `stale`. This is display only: the compact daemon sizes agents with its own reading
(compact.ctx_and_source).
"""
import glob
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from . import herdr

SCHEMA = 1


def parse_time(value):
    try:
        t = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return t if t.tzinfo else t.replace(tzinfo=timezone.utc)


def read_record(state_dir, session_id):
    """The record for a Claude session id: dict, None (no file) or {"_error": reason}."""
    if not session_id or "/" in session_id or session_id.startswith("."):
        return None
    path = Path(state_dir) / f"{session_id}.json"
    try:
        rec = json.loads(path.read_text())
    except FileNotFoundError:
        return None
    except (OSError, ValueError) as e:
        return {"_error": f"unreadable record ({e.__class__.__name__})"}
    if not isinstance(rec, dict):
        return {"_error": "record is not a JSON object"}
    if isinstance(rec.get("schema"), int) and rec["schema"] > SCHEMA:
        return {"_error": f"record schema {rec['schema']} is newer than herdr-kit reads ({SCHEMA}); run `hk update`"}
    return rec


def ended(rec):
    """True when the record's conversation ended. A writer may mark `ended_at` on /clear and then keep writing
    the same record for the cleared conversation, so a newer `updated_at` means it lives on."""
    end = parse_time(rec.get("ended_at")) if isinstance(rec, dict) else None
    upd = parse_time(rec.get("updated_at"))
    return end is not None and (upd is None or upd <= end)


def pane_index(state_dir):
    """{(herdr session, pane): newest live record} from the records' `herdr` field.

    After `/clear` Herdr reports the new conversation's id, while a writer may keep writing the record under
    the id the process started with; the pane still ties them together."""
    best = {}
    for path in Path(state_dir).glob("*.json"):
        try:
            rec = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        h = rec.get("herdr") if isinstance(rec, dict) else None
        if not isinstance(h, dict) or ended(rec) or not h.get("session") or not h.get("pane"):
            continue
        key = (h["session"], h["pane"])
        if key not in best or _updated(rec) > _updated(best[key]):
            best[key] = rec
    return best


def _updated(rec):
    t = parse_time(rec.get("updated_at"))
    return t.timestamp() if t else float("-inf")


PANE_RECORD_MAX_AGE = 6 * 3600     # seconds; an older live record of a pane does not replace the id's record


def find_record(state_dir, session_id, session, pane, index=None, now=None):
    """The record of an agent: by its Claude session id, else by its Herdr session and pane.

    A nested `claude -p` run in the pane fires Herdr's SessionStart hook too, so Herdr may report that run's id.
    Its record has ended or names no pane (or another one); a live record of this pane then wins, marked with
    `_instead_of` (see conversation_id), unless it was last updated more than PANE_RECORD_MAX_AGE before `now`
    (epoch seconds) or has no readable `updated_at`. The two records' times are not compared: right after the
    nested run ends, the pane's record can be older than the nested one while its turn goes on."""
    rec = read_record(state_dir, session_id)
    if rec is not None and "_error" in rec:
        return rec
    index = pane_index(state_dir) if index is None else index
    live = index.get((session, pane))
    if rec is None:
        return live
    h = rec.get("herdr")
    mine = isinstance(h, dict) and (h.get("session"), h.get("pane")) == (session, pane)
    now = time.time() if now is None else now
    if live is not None and (ended(rec) or not mine) and live.get("session_id") != session_id and \
            now - _updated(live) <= PANE_RECORD_MAX_AGE:
        return {**live, "_instead_of": session_id}
    return rec


def valid_id(value):
    return isinstance(value, str) and bool(value) and "/" not in value and not value.startswith(".")


def conversation_id(rec, session_id, claude_dirs=()):
    """The Claude session id of the agent's conversation (its transcript), for a record from find_record.

    Candidates: the record's optional `conversation_id` (the conversation it describes now: its `session_id` at
    start, the new id after /clear) and the id Herdr reports, unless the record replaced it (`_instead_of`: it
    is a nested run's id). Of two different candidates, the one whose transcript (transcript_path in
    `claude_dirs`) was written last wins, and one with a transcript beats one without: right after /clear Herdr
    already reports the new id while the writer's `conversation_id` may lag a turn. A tie, or no transcript
    for either, falls back to `conversation_id`. Without `conversation_id`: the record's `session_id` when it
    replaced a nested run's record (after a /clear that transcript is no longer written, see compact.decide),
    else Herdr's id."""
    if not isinstance(rec, dict) or "_error" in rec:
        return session_id
    cid = rec["conversation_id"] if valid_id(rec.get("conversation_id")) else None
    herdr_id = session_id if valid_id(session_id) and not rec.get("_instead_of") else None
    if cid and herdr_id and cid != herdr_id:
        t_cid, t_herdr = _transcript_mtime(cid, claude_dirs), _transcript_mtime(herdr_id, claude_dirs)
        return herdr_id if t_herdr is not None and (t_cid is None or t_herdr > t_cid) else cid
    if cid:
        return cid
    if rec.get("_instead_of") and valid_id(rec.get("session_id")):
        return rec["session_id"]
    return session_id


def _transcript_mtime(sid, claude_dirs):
    path = transcript_path(sid, claude_dirs)
    try:
        return os.stat(path).st_mtime if path else None
    except OSError:
        return None


PLUGIN = "context-steward-plugin"      # one records writer, named as an example in hints
DOC = "docs/context-records.md"           # the record format: what any writer must write


def records_hint(state_dir):
    """Why no agent can have a record, or None when the state dir holds records."""
    d = Path(state_dir)
    if not d.is_dir():
        return (f"{d} does not exist: no context records yet; have a records writer ({DOC} in the herdr-kit "
                f"folder; for example {PLUGIN} in Claude Code) write into [context] state_dir, then restart the agents")
    if not any(d.glob("*.json")):
        return f"no records yet in {d}: a records writer ({DOC}) writes one after each agent's next turn"
    return None


def num(v):
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


TAIL_START = 256 << 10      # bytes read from the end of a transcript first; doubled while nothing is found
TAIL_MAX = 32 << 20         # never more than this (transcripts reach tens of MB)
_TAILS = {}                 # (path, start, limit) -> ((size, mtime), result): the Context tab rereads every 15 s
STALE_SECONDS = 600         # a transcript written this long after the record's updated_at makes the record stale


def transcript_path(sid, claude_dirs=()):
    """The transcript of a Claude session id: in the given config dirs, else in any ~/.claude* dir, or None."""
    if not sid or "/" in sid or sid.startswith("."):
        return None
    name = glob.escape(sid) + ".jsonl"
    for d in claude_dirs:
        found = glob.glob(str(Path(d) / "projects" / "*" / name))
        if found:
            return found[0]
    found = glob.glob(str(Path.home() / ".claude*" / "projects" / "*" / name))
    return found[0] if found else None


def _tail_event(line):
    """("boundary", entry) or ("turn", entry) for a compact boundary or a main-thread assistant turn with usage."""
    boundary = b'"compact_boundary"' in line
    if not boundary and (b'"usage"' not in line or b'"assistant"' not in line):
        return None
    try:
        e = json.loads(line)
    except ValueError:
        return None
    if not isinstance(e, dict):
        return None
    if boundary and e.get("type") == "system" and e.get("subtype") == "compact_boundary":
        return "boundary", e
    if e.get("type") == "assistant" and not e.get("isSidechain") and (e.get("message") or {}).get("usage"):
        return "turn", e
    return None


def transcript_tail(path, start=None, limit=None):
    """What the end of a transcript says: {"mtime": epoch, "boundary": {trigger, at, pre, post} or None}.

    `boundary` is set only when the newest of (compact boundary, main-thread assistant turn with usage) is a
    boundary, i.e. nothing has sized the context since that compact. Reads from the end, doubling the window
    from `start` up to `limit` bytes until one of the two is found; None when the file cannot be read."""
    start, limit = start or TAIL_START, limit or TAIL_MAX
    try:
        st = os.stat(path)
    except OSError:
        return None
    key, stamp = (str(path), start, limit), (st.st_size, st.st_mtime_ns)
    cached = _TAILS.get(key)
    if cached and cached[0] == stamp:
        return _copy(cached[1])         # unchanged since the last read: one stat, no open
    try:
        fh = open(path, "rb")
    except OSError:
        return None
    out = _read_tail(fh, st, start, limit)
    _TAILS[key] = (stamp, out)
    return _copy(out)


def _copy(tail):
    return {**tail, "boundary": dict(tail["boundary"]) if tail["boundary"] else None}


def _read_tail(fh, st, start, limit):
    out = {"mtime": st.st_mtime, "boundary": None}
    window = start
    with fh:
        while True:
            off = max(0, st.st_size - window)
            fh.seek(off)
            lines = fh.read(st.st_size - off).split(b"\n")
            if off:
                lines = lines[1:]       # starts mid-line
            for line in reversed(lines):
                ev = _tail_event(line)
                if ev is None:
                    continue
                kind, e = ev
                if kind == "boundary":
                    meta = e.get("compactMetadata") if isinstance(e.get("compactMetadata"), dict) else {}
                    out["boundary"] = {"trigger": meta.get("trigger"), "at": e.get("timestamp"),
                                       "pre": num(meta.get("preTokens")), "post": num(meta.get("postTokens"))}
                return out
            if off == 0 or window >= limit:
                return out
            window = min(window * 2, limit)


def evaluate(rec, now, large_tokens, tail=None):
    """Fields derived from a record at time `now` (aware datetime), corrected by a transcript tail
    (transcript_tail()) when the conversation was compacted after the record was written."""
    out = {"model": None, "context_tokens": None, "recache_tokens": None, "cache": None, "expires_in_min": None,
           "cost_now_usd": None, "cost_warm_usd": None, "cost_cold_usd": None, "updated_at": None,
           "cold_large": False, "stale": False, "last_compact": None, "note": ""}
    if rec is None:
        out["note"] = "no record"
        return out
    if "_error" in rec:
        out["note"] = rec["_error"]
        return out
    cache = rec.get("cache") if isinstance(rec.get("cache"), dict) else {}
    cost = rec.get("cost") if isinstance(rec.get("cost"), dict) else {}
    prices = cost.get("prices_per_mtok") if isinstance(cost.get("prices_per_mtok"), dict) else {}
    ctx = num(rec.get("context_tokens"))
    recache = num(rec.get("recache_tokens_if_cold"))
    recache = ctx if recache is None else recache
    out.update(model=rec.get("model"), context_tokens=ctx, recache_tokens=recache, updated_at=rec.get("updated_at"))

    warm = num(cost.get("next_prompt_warm_usd"))
    if warm is None and ctx is not None and num(prices.get("cache_read")) is not None:
        warm = ctx * prices["cache_read"] / 1e6
    cold = num(cost.get("next_prompt_cold_usd"))
    ttl = num(cache.get("ttl_seconds")) or 300
    write = next((num(prices.get(f)) for f in ("cache_write_1h" if ttl >= 3600 else "cache_write_5m", "cache_write")
                  if num(prices.get(f)) is not None), None)
    if cold is None and recache is not None and write is not None:
        cold = recache * write / 1e6
    out.update(cost_warm_usd=warm, cost_cold_usd=cold)

    expires = parse_time(cache.get("expires_at"))
    if expires is not None:
        left = (expires - now).total_seconds()
        out["cache"] = "warm" if left > 0 else "cold"
        out["expires_in_min"] = int(left // 60) if left > 0 else -int(-left // 60)
        out["cost_now_usd"] = warm if left > 0 else cold
    out["cold_large"] = out["cache"] == "cold" and (recache or 0) >= large_tokens
    b = record_compact(rec)
    if b:
        after_compact(out, b, prices, write, ctx, recache, large_tokens)
    elif tail:
        upd = parse_time(rec.get("updated_at"))
        b = tail.get("boundary")
        at = parse_time(b.get("at")) if b else None
        if at is not None and (upd is None or at > upd):
            after_compact(out, {**b, "source": "transcript"}, prices, write, ctx, recache, large_tokens)
        else:
            # No compact since the record. A transcript written long after the record: the writer stopped.
            mtime = tail.get("mtime")
            out["stale"] = bool(mtime and upd and mtime - upd.timestamp() > STALE_SECONDS)
    return out


def record_compact(rec):
    """The record's own `compact` field as a boundary ({trigger, at, pre, post, source}) when it is valid: `at` after
    the record's last usage, `cache.last_request_at` (a record without it cannot say, so the field is not used)."""
    c = rec.get("compact") if isinstance(rec, dict) else None
    at = parse_time(c.get("at")) if isinstance(c, dict) else None
    if at is None:
        return None
    cache = rec.get("cache") if isinstance(rec.get("cache"), dict) else {}
    used = parse_time(cache.get("last_request_at"))
    if used is None or at <= used:
        return None
    return {"trigger": c.get("trigger"), "at": c.get("at"), "pre": num(c.get("pre_tokens")),
            "post": num(c.get("post_tokens")), "source": "record"}


def after_compact(out, b, prices, write, ctx, recache, large_tokens):
    """Correct `out` for a compact after the last sized turn (from the record's `compact` or the transcript)."""
    # post_tokens / postTokens is used as is, the figure the record's writer also puts into context_tokens: no
    # overhead (system prompt, tools) is guessed on top, here or in the transcript fallback; the daemon reads the
    # same postTokens. The compacted prompt has not been cached by any turn yet: cold.
    post = b["post"]
    out["last_compact"] = {"trigger": b.get("trigger"), "at": b.get("at"), "pre": b.get("pre"), "post": post,
                           "source": b.get("source")}
    out.update(context_tokens=post, recache_tokens=post, cache="cold", expires_in_min=None)
    warm = post * prices["cache_read"] / 1e6 if post is not None and num(prices.get("cache_read")) is not None else None
    cold = None
    if post is not None and write is not None:
        cold = post * write / 1e6
    elif post is not None and num(out["cost_cold_usd"]) is not None and (recache or ctx):
        cold = out["cost_cold_usd"] * post / (recache or ctx)     # no prices: scale the record's cold cost
    out.update(cost_warm_usd=warm, cost_cold_usd=cold, cost_now_usd=cold)
    out["cold_large"] = (post or 0) >= large_tokens
    if post is None:
        out["note"] = "compacted; size unknown until the next turn"


def compact_text(c):
    """COMPACT column text of a compact seen in the transcript: `auto 14:05 319k→42k` (local time)."""
    t = parse_time(c.get("at"))
    when = t.astimezone().strftime("%H:%M") if t else "?"
    return f"{c.get('trigger') or 'compact'} {when} {k(c.get('pre'))}→{k(c.get('post'))}"


def collect(cfg, sessions, now=None):
    """Rows for every agent of the given running sessions, joined with their records."""
    now = now or datetime.now(timezone.utc)
    state_dir, large = cfg.context["state_dir"], cfg.context["large_tokens"]
    rows, index = [], None
    running = herdr.sessions()
    from . import compact, providers
    from .providers import views
    others = providers.configured(cfg)          # only then does an agent of another provider get a row of its own kind
    for s in sessions:
        if not running.get(s.name, {}).get("running"):
            continue
        labels = {w["workspace_id"]: w["label"]
                  for w in herdr.result(s.name, "workspace", "list", check=False).get("workspaces", [])}
        for ag in herdr.result(s.name, "agent", "list", check=False).get("agents", []):
            sid = (ag.get("agent_session") or {}).get("value") or ""
            row = {"session": s.name, "agent": ag.get("name") or ag.get("pane_id"), "pane_id": ag.get("pane_id"),
                   "project": labels.get(ag.get("workspace_id"), ""), "status": ag.get("agent_status", "unknown"),
                   "session_id": sid or None}
            kind = ag.get("agent")
            if others and views.is_other(kind):
                row.update(evaluate(None, now, large))
                row.update(views.context_fields(cfg, s, kind, sid))
                rows.append(row)
                continue
            if index is None:
                index = pane_index(state_dir)
            rec = find_record(state_dir, sid, s.name, ag.get("pane_id"), index, now.timestamp())
            sid = conversation_id(rec, sid, [compact.claude_dir(s)])
            row["session_id"] = sid or None
            tail = None
            if isinstance(rec, dict) and "_error" not in rec and not record_compact(rec):
                path = transcript_path(sid or rec.get("session_id"), [compact.claude_dir(s)])
                tail = transcript_tail(path) if path else None
            row.update(evaluate(rec, now, large, tail))
            rows.append(row)
    coordinators = {p.name for p in cfg.hq_projects()} | {"hq"}      # `hq` and every `hq-<pool>` come first
    rows.sort(key=lambda r: (r["session"], r["project"] not in coordinators, r["project"], r["agent"] or ""))
    data = compact.read_state() if cfg.compact.get("enabled") else None
    for r in rows:
        if data is not None:
            r["compact"] = "—" if "window_tokens" in r else compact.column(cfg, r, data)   # the daemon sizes Claude agents only
        elif r["last_compact"]:
            r["compact"] = compact_text(r["last_compact"])
    return rows


def k(tokens):
    if tokens is None:
        return "—"
    return f"{tokens / 1e6:.1f}M" if tokens >= 1e6 else f"{round(tokens / 1000)}k"


def usd(v):
    return "?" if v is None else f"${v:.2f}"


def size_text(r):
    """CONTEXT column: `182k`, or `182k/258k` for a row that knows its window (another provider's agent)."""
    if r.get("window_tokens") and r["context_tokens"] is not None:
        return f"{k(r['context_tokens'])}/{k(r['window_tokens'])}"
    return k(r["context_tokens"])


def cache_text(r):
    if r["cache"] is None:
        return "—", "—"
    m = r["expires_in_min"]
    if m is None:
        return r["cache"], "—"
    return r["cache"], (f"{m} min" if m >= 0 else f"{-m} min ago")


def render(rows, large_tokens, show_session, hint=None):
    compact = any("compact" in r for r in rows)
    head = (["SESSION"] if show_session else []) + ["AGENT", "PROJECT", "STATE", "CONTEXT", "CACHE", "EXPIRES",
                                                    "ASK NOW"] + (["COMPACT"] if compact else []) + [""]
    table = [head]
    for r in rows:
        cache, exp = cache_text(r)
        cost = usd(r["cost_now_usd"]) if r["cache"] else ("—" if r["note"] or "window_tokens" in r else "?")
        flag = "⚠ cold+large" if r["cold_large"] else r["note"]
        if r.get("stale"):
            flag = "⚠ stale record" + (f"; {flag}" if flag else "")
        table.append(([r["session"]] if show_session else []) + [
            r["agent"] or "", r["project"], r["status"], size_text(r), cache, exp, cost]
            + ([r.get("compact", "—")] if compact else []) + [flag])
    widths = [max(len(str(row[i])) for row in table) for i in range(len(head))]
    right = {head.index(c) for c in ("CONTEXT", "EXPIRES", "ASK NOW")}
    lines = ["  ".join(str(c).rjust(w) if i in right else str(c).ljust(w)
                       for i, (c, w) in enumerate(zip(row, widths, strict=True))).rstrip() for row in table]
    cold = [r for r in rows if r["cold_large"]]
    total = sum(r["cost_now_usd"] or 0 for r in rows)
    lines.append("")
    lines.append(f"{len(rows)} agent(s); asking all now ≈ {usd(total)}"
                 + (f"; {len(cold)} cold with ≥ {k(large_tokens)} context: read their state/HANDOFF first" if cold else ""))
    if hint and all(r["note"] == "no record" for r in rows):
        lines.append(hint)
    return "\n".join(lines)


def run(cfg, sessions, as_json=False, watch=False, all_sessions=False, split=None, hidden=0):
    """Print the table of `sessions`. Behind a pool wall the caller passes `split` (rows -> [(heading, rows)], one
    table per group) and `hidden` (how many sessions it left out: counted in the JSON and named on a last line)."""
    from . import pools
    show_session = len(sessions) > 1
    while True:
        rows = collect(cfg, sessions)
        if as_json:
            print(json.dumps({"generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                              "large_tokens": cfg.context["large_tokens"], "state_dir": cfg.context["state_dir"],
                              "records_hint": records_hint(cfg.context["state_dir"]), "agents": rows,
                              **({"hidden": {"sessions": hidden}} if hidden else {})}, indent=2))
            return
        hint = records_hint(cfg.context["state_dir"])
        text = "\n\n".join((f"{h}\n" if h else "") + render(g, cfg.context["large_tokens"], show_session, hint=hint)
                           for h, g in ((split(rows) if split else None) or [(None, rows)]))
        if hidden:
            text += "\n" + pools.hidden_line(hidden, "session")
        if not watch:
            print(text)
            return
        stamp = time.strftime("%H:%M:%S")
        where = "all sessions" if all_sessions else ", ".join(s.name for s in sessions)
        sys.stdout.write("\033[H\033[2J" + f"Context · {where} · {stamp} · every {cfg.context['refresh_seconds']} s"
                         " (ctrl+c stops)\n\n" + text + "\n")
        sys.stdout.flush()
        try:
            time.sleep(cfg.context["refresh_seconds"])
        except KeyboardInterrupt:
            return
