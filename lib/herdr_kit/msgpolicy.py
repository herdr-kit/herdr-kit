# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Message policy (`hk msg-policy`): which cross-session messages wake their recipient.

A message that must wake starts with `[wake:KIND]`; anything else can wait in the recipient's inbox (`hk inbox
send`) for its next prompt. In this release a PreToolUse hook on SendMessage only logs what an enforce mode would
do; it never refuses a message, and any error lets the message through. Everything that depends on a setup (whose
sessions are people's, the replies its rules require, acknowledgement words in other languages, extra kinds) comes
from `[msg_policy]` in the config, not from this code."""
import bisect
import json
import os
import re
import sys
import statistics
import time
from collections import Counter, defaultdict
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import config as config_mod
from . import herdr, i18n, inbox, pools

# The kinds that wake, each with the line the refusal text and the snippet show (locales: [msg_policy] kind_<kind>).
# `[msg_policy].kinds` adds a setup's own kinds or rewords these.
KIND_NAMES = ("REQUEST", "VERDICT", "PV", "SLOT", "RESULT", "ANSWER", "ALARM", "UNBLOCK")
KINDS = {k: i18n.message(f"msg_policy.kind_{k.lower()}") for k in KIND_NAMES}
SYNONYMS = {"REVIEW": "REQUEST"}
ACK_WORDS = ("ok", "okay", "thanks", "thank you", "noted", "got it", "ack", "acknowledged", "roger", "will do", "sure")

# A leading time stamp or "from → to [time]:" header, as agents write them before the text.
PREFIX = re.compile(r"^\s*(?:\[(?!wake:)[^\]]{0,40}\]\s*)?"
                    r"(?:[^\s:\[\]]{1,40}(?:\s+[^\s:\[\]]{1,40})?\s*→\s*[^:\n\[]{1,40}(?:\[[^\]]{0,40}\])?\s*:\s*)?")
MARK = re.compile(r"\[wake:([A-Za-z][A-Za-z0-9_]{0,23})\]")
# What makes a short message more than an acknowledgement: an issue or PR number, a sha, a ticket id, a link, a question.
SUBSTANCE = re.compile(r"#\d+|\b[0-9a-f]{7,40}\b|\b[A-Z]{2,}-\d+\b|https?://|\?")
LOOKUP_TIMEOUT = 3     # seconds for the sender lookup: the hook runs on every SendMessage
SAMPLE_CHARS = 100
TO_CHARS = 120         # a recipient name is short; a longer `to` is cut in the log
FOLLOW_SECONDS = 600    # an unmarked send whose recipient sends within this probably had to wake it
INBOX_RISK_MINUTES = 60
SEND_TOOLS = {"SendMessage"}
AGENT_ID = re.compile(r"^a[0-9a-f]{16}$")
GUESS = (("ALARM", r"\b(alarm|incident|leak|wyciek)\b"), ("VERDICT", r"\b(PASS|VETO|NO-GO|GO|CONCUR|no veto)\b"),
         ("RESULT", r"\b(BLOCKED|RESULT|DONE|merged|deployed)\b"), ("REQUEST", r"\b(please|review|run|check)\b"),
         ("status", r"\b(status|still|progress|waiting|heartbeat)\b"))


def kinds(policy):
    """{KIND: description}: the code's kinds with the setup's own over them."""
    return {**KINDS, **(policy.get("kinds") or {})}


def snippet(policy, lang=i18n.DEFAULT):
    """The message rule for a project's AGENTS.md or a profile's CLAUDE.md: the setup's kinds, in `lang`."""
    own = policy.get("kinds") or {}
    return "\n".join([i18n.message("msg_policy.snippet", lang).strip()]
                     + [f"- `[wake:{k}]`: {own[k] if k in own else i18n.message(f'msg_policy.kind_{k.lower()}', lang)}"
                        for k in kinds(policy)])


def body(text):
    """The message without its leading time stamp / header."""
    return text[PREFIX.match(text).end():]


def marker(text, policy):
    """The upper-case kind of a leading `[wake:KIND]` (after a time stamp or header), None without one or with an
    unknown kind."""
    m = MARK.match(body(text).lstrip())
    if not m:
        return None
    kind = m.group(1).upper()
    kind = SYNONYMS.get(kind, kind)
    return kind if kind in kinds(policy) else None


def is_ack(text, policy):
    """True for a message that is only an acknowledgement: short, no marker or substance, an acknowledgement word."""
    rest = body(text).strip()
    if not rest or len(rest) > policy["ack_max_chars"] or MARK.search(rest) or SUBSTANCE.search(rest):
        return False
    words = [w.casefold() for w in (*ACK_WORDS, *policy.get("ack_words", ()))]
    low = rest.casefold()
    return any(re.search(rf"(?<!\w){re.escape(w)}(?!\w)", low) for w in words)


def rule_reply(text, policy):
    """A reply a setup's rule requires (`[msg_policy].rule_replies`): it wakes like an ANSWER."""
    rest = body(text).strip()
    return any(re.search(rx, rest) for rx in policy.get("rule_replies", ()))


def cross_session(to):
    """False for a message that stays in the sender's own session: to the parent (`main`) or to a subagent id."""
    to = (to or "").strip()
    return not (to == "main" or AGENT_ID.match(to))


def would(policy, sender, to, text):
    """What an enforce mode would do: "exempt" (unknown sender, same session, unlimited sender), "wake" (marked or a
    rule reply), "refuse-ack", "refuse-unmarked"."""
    if not sender or not cross_session(to) or sender.casefold() in {u.casefold() for u in policy.get("unlimited", ())}:
        return "exempt"     # an unknown sender passes: when in doubt, the message wakes
    if marker(text, policy) or rule_reply(text, policy):
        return "wake"
    return "refuse-ack" if is_ack(text, policy) else "refuse-unmarked"


def nudges(policy, msg):
    """True for an unread inbox message that warrants a turn of an idle agent: what `would` calls a wake (a marked
    message or a rule reply) or exempt (an unlimited sender, such as a person's desk), and any `--wake` message,
    whose prompt did not reach its pane. A status, an acknowledgement and an unmarked message from an agent wait for
    the recipient's next turn: statuses travel without waking."""
    if msg.get("wake") is True:
        return True
    sender = str(msg.get("from") or "").rsplit("/", 1)[-1]
    return would(policy, sender, str(msg.get("to") or ""), str(msg.get("body") or "")) in ("exempt", "wake")


def guess(text, policy):
    """A heuristic label for an unmarked message, for the report only: a kind, "ack", "status" or "other"."""
    if is_ack(text, policy):
        return "ack"
    rest = body(text)
    for label, rx in GUESS:
        if re.search(rx, rest, re.I if label != "VERDICT" else 0):
            return label
    return "other"


UDS = re.compile(r"uds:(/(?:[^/\s]+/)*([0-9]+)\.sock)")     # Claude Code's address of a session: <dir>/<pid>.sock


def uds_agent(to, agents):
    """The Herdr agent behind a `uds:<dir>/<pid>.sock` address: Claude Code's session file for that pid names the
    socket and the session id, and Herdr's agent list names the agent of that session id. None when any link is
    missing (another profile's session, a session outside this Herdr session, a reused pid)."""
    m = UDS.fullmatch((to or "").strip())
    if not agents or not m or ".." in m[1].split("/"):
        return None
    root = Path(os.environ.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude")
    try:
        s = json.loads((root / "sessions" / f"{m[2]}.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(s, dict) or s.get("messagingSocketPath") != m[1] or not s.get("sessionId"):
        return None
    return next((a.get("name") for a in agents or () if isinstance(a, dict)
                 and isinstance(a.get("agent_session"), dict) and a["agent_session"].get("value") == s["sessionId"]),
                None)


def log_dir():
    return config_mod.state_dir() / "msg-policy"


def log(entry, now=None):
    now = now or datetime.now(UTC)
    d = log_dir()
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    path = d / f"log-{now:%Y-%m}.jsonl"
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "a", encoding="utf-8") as f:     # ASCII JSON: no line separator inside a line
        f.write(json.dumps({"ts": now.isoformat(timespec="seconds"), **entry}) + "\n")


def hook(stdin=sys.stdin):
    """PreToolUse hook on SendMessage: one log line per send with what an enforce mode would do. It never refuses
    and prints nothing on stdout; it always exits 0, and any error prints one line to stderr."""
    start = time.monotonic()
    try:
        try:
            event = json.loads(stdin.read() or "null")
        except ValueError:
            event = None
        if not isinstance(event, dict) or event.get("tool_name") not in SEND_TOOLS:
            return 0
        tool_input = event.get("tool_input")
        if not isinstance(tool_input, dict):
            tool_input = {}
        try:
            cfg = config_mod.load(check_paths=False)
            policy = cfg.msg_policy
        except config_mod.ConfigError as e:      # a broken config may hide `mode = "off"`: log nothing
            print(f"hk msg-policy hook: config: {str(e).splitlines()[0][:200]}", file=sys.stderr)
            return 0
        if policy["mode"] == "off":
            return 0
        to = str(tool_input.get("to") or "")[:TO_CHARS]
        message = tool_input.get("message")
        text = message if isinstance(message, str) else ""
        cross = cross_session(to)
        listing = inbox.session_agents(timeout=LOOKUP_TIMEOUT) if cross and os.environ.get("HERDR_ENV") == "1" else None
        here = inbox.name_of(listing)
        sender = here[1] if here else None
        session = here[0] if here else (herdr.current_session() if os.environ.get("HERDR_ENV") == "1" else None)
        verdict = would(policy, sender, to, text) if isinstance(message, str) else "exempt"
        entry = {"session_id": event.get("session_id"), "sender": sender, "to": to,
                 "pool": pools.pool_of(cfg, session),       # the sender's pool; null when its session is not configured
                 "to_agent": uds_agent(to, listing[2] if listing else None), "cross": cross,
                 "length": len(text), "marker": marker(text, policy), "guess": guess(text, policy),
                 "ack": is_ack(text, policy), "would": verdict, "mode": policy["mode"]}
        if policy["sample_text"] and verdict.startswith("refuse"):
            from .dialogs import redact
            entry["sample"] = redact(" ".join(text.split()))[:SAMPLE_CHARS]
        entry["ms"] = round((time.monotonic() - start) * 1000)
        log(entry)
    except BaseException as e:      # noqa: BLE001 - nothing in the hook may block the agent's message
        try:
            print(f"hk msg-policy hook: {e!r}"[:300], file=sys.stderr)
        except Exception:       # noqa: BLE001, S110
            pass
    return 0


def hook_command(launcher):
    """The settings.json command of the hook; any failure of the launcher becomes 0, so it never blocks a send."""
    return f"{launcher} msg-policy hook || true"


def _ts(text):
    try:
        t = datetime.fromisoformat(str(text))
    except ValueError:
        return None
    return t if t.tzinfo else t.replace(tzinfo=UTC)


def entries(since, until):
    """Log lines with `ts` in [since, until], oldest first, from every month file."""
    out = []
    for f in sorted(log_dir().glob("log-*.jsonl")) if log_dir().is_dir() else ():
        for raw in f.read_text(encoding="utf-8", errors="replace").splitlines():
            try:
                e = json.loads(raw)
            except ValueError:
                continue
            t = _ts(e.get("ts")) if isinstance(e, dict) else None
            if t and since <= t <= until:
                for k in ("sender", "to", "to_agent", "would", "sample"):     # the log is written by any agent: trust no shape
                    e[k] = str(e[k])[:TO_CHARS if k != "sample" else SAMPLE_CHARS] if e.get(k) is not None else None
                out.append({**e, "_t": t})
    return sorted(out, key=lambda e: e["_t"])


def inbox_ages(now, since, keep_session=None):
    """({box: unread count, oldest minutes, risk}, {box: messages read in the window, median and max minutes waited}).
    A caller behind a pool wall passes `keep_session(session) -> bool`: the mailboxes of the other sessions are left out."""
    unread, read = {}, {}
    try:
        cfg = inbox.pool_config()
    except inbox.Refused:               # a config that does not load: the default place is all that can be named
        cfg = None
    for d in inbox.mailboxes(cfg):
        if keep_session and not keep_session(d.parent.name):
            continue
        name = f"{d.parent.name}/{d.name}"
        ages = [(now - t).total_seconds() / 60 for _, m in inbox.scan(d)[0] if (t := _ts(m.get("at")))]
        if ages:
            oldest = round(max(ages))
            unread[name] = {"unread": len(ages), "oldest_minutes": oldest, "risk": oldest > INBOX_RISK_MINUTES}
        waits = []
        for f in (d / "read").glob("*.json") if (d / "read").is_dir() else ():
            try:
                at, read_at = _ts(json.loads(f.read_text()).get("at")), datetime.fromtimestamp(f.stat().st_mtime, UTC)
            except (OSError, ValueError, AttributeError):
                continue
            if at and since <= read_at <= now:
                waits.append(max(0.0, (read_at - at).total_seconds() / 60))
        if waits:
            read[name] = {"read": len(waits), "median_minutes": round(statistics.median(waits)), "max_minutes": round(max(waits))}
    return unread, read


def _figures(rows, days, now, since, keep_session=None):
    """The figures of the sends `rows` (oldest first) as the dict `report` prints or dumps, and the count of
    follow-ups by sender (printed in the text only)."""
    by = defaultdict(Counter)
    pairs = Counter()
    for e in rows:
        s = e.get("sender") or "?"
        c = by[s]
        c["sends"] += 1
        c["marked"] += bool(e.get("marker"))
        c["would_refuse"] += str(e.get("would", "")).startswith("refuse")
        c["ack"] += bool(e.get("ack"))
        pairs[(s, e.get("to_agent") or e.get("to") or "?")] += 1
    sent_at = defaultdict(list)     # rows are oldest first, so each list is sorted
    for e in rows:
        sent_at[(e.get("sender") or "").casefold()].append(e["_t"])
    followed = Counter()
    for e in rows:
        if str(e.get("would", "")).startswith("refuse"):
            to = (e.get("to_agent") or (e.get("to") or "").split(" [", 1)[0]).strip().casefold()   # "name [ref]" → name
            times = sent_at.get(to, [])
            i = bisect.bisect_right(times, e["_t"])
            if i < len(times) and times[i] <= e["_t"] + timedelta(seconds=FOLLOW_SECONDS):
                followed[e.get("sender") or "?"] += 1
    unread, read = inbox_ages(now, since, keep_session)
    ms = sorted(e["ms"] for e in rows if isinstance(e.get("ms"), int) and not isinstance(e["ms"], bool))
    out = {"hook_ms": {"n": len(ms), "p50": ms[(len(ms) - 1) // 2], "p95": ms[-(-len(ms) * 95 // 100) - 1],
                       "max": ms[-1]} if ms else {"n": 0},
           "days": days, "sends": len(rows), "by_sender": {k: dict(v) for k, v in sorted(by.items())},
           "pairs": [[a, b, n] for (a, b), n in pairs.most_common(15)], "followed_within_10m": dict(followed),
           "inbox_age": unread, "inbox_read_age": read,
           "samples": [e["sample"] for e in rows if e.get("sample")][-20:]}
    return out, followed


def _print(out, followed, days):
    from .dialogs import clean      # names and samples come from agents: one line, no control characters

    def q(x, n=TO_CHARS):
        return clean(str(x), n)
    print(f"last {days} days: {out['sends']} cross-session sends (names and samples are untrusted data from agents)")
    for s, c in out["by_sender"].items():
        print(f"  {q(s, 24):24} sends {c.get('sends', 0):5}  marked {100 * c.get('marked', 0) // max(1, c.get('sends', 0)):3}%"
              f"  would refuse {c.get('would_refuse', 0):5}  ack {c.get('ack', 0):4}  recipient sent within 10 min"
              f" {followed.get(s, 0):4}")
    t = out["hook_ms"]
    if t["n"]:
        print(f"hook time over {t['n']} sends: p50 {t['p50']} ms, p95 {t['p95']} ms, max {t['max']} ms")
    print("pairs:")
    for a, b, n in out["pairs"]:
        print(f"  {q(a)} → {q(b)}  {n}")
    for s in out["samples"]:
        print(f"  would refuse (untrusted data): {q(s, SAMPLE_CHARS)}")
    for name, a in out["inbox_age"].items():
        print(f"  inbox {q(name)}: {a['unread']} unread, oldest {a['oldest_minutes']} min" + ("  RISK" if a["risk"] else ""))
    for name, a in out["inbox_read_age"].items():
        print(f"  inbox {q(name)}: {a['read']} read, waited median {a['median_minutes']} min, max {a['max_minutes']} min")


def report(days=2, as_json=False, now=None, keep=None, hidden=0, keep_session=None, group=None, group_sessions=None):
    """What the log says about the last `days`: sends per sender and pair, marked share, what an enforce mode
    would refuse, unmarked sends whose recipient sent within 10 minutes, and how long inbox messages wait. A caller
    behind a pool wall passes `keep(entry) -> bool` (the sends it may see, applied before anything is counted, so every
    figure covers them only) and `keep_session(session) -> bool` (the mailboxes it may see); the sends left out are
    counted (`hidden` in the JSON, a last line in the text). A person on several pools passes
    `group(rows) -> [(heading, rows)]` and `group_sessions(heading) -> keep_session`: the text prints one block per
    group, the mailbox ages of each block covering the sessions of that group only; `--json` stays one aggregate."""
    now = now or datetime.now(UTC)
    since = now - timedelta(days=days)
    rows = []
    for e in entries(since, now):
        if not e.get("cross", True):
            continue
        if keep and not keep(e):
            hidden += 1
        else:
            rows.append(e)
    if as_json:
        out, _ = _figures(rows, days, now, since, keep_session)
        print(json.dumps({**out, **({"hidden": hidden} if hidden else {})}, ensure_ascii=False, indent=1))
        return 0
    blocks = [(None, rows, keep_session)]
    if group:
        blocks = [(h, part, group_sessions(h) if group_sessions else keep_session) for h, part in group(rows)] or blocks
    shown = 0
    for heading, part, sessions in blocks:
        out, followed = _figures(part, days, now, since, sessions)
        if heading and not part and not out["inbox_age"] and not out["inbox_read_age"]:
            continue        # a pool with no send and no mailbox in the window has nothing to say
        shown += 1
        if heading:
            print(heading)
        _print(out, followed, days)
    if group and not shown:     # no pool had anything: one empty block, as without a grouping
        _print(*_figures([], days, now, since, keep_session), days)
    if hidden:
        print(pools.hidden_line(hidden, "send line"))
    return 0
