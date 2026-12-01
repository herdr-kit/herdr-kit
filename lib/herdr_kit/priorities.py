# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Priorities card model: parse and validate the card, pick the rows of one agent, render them for a prompt.

The card is a JSON file written by the project's own tooling: `version`, `source`, `generated_at` and `rows`, each
row with `id`, `rank`, `title`, `status`, `owner` and optionally `due` and `evidence`. This module only reads
values and builds text. Everything a row carries is data from another author, so it is cleaned before it reaches
a prompt. Around the model, `run_command` runs the project's card command and `card_for`, `save` and `last` keep
the last card of each agent in the state dir.
"""
import json
import os
import re
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import config as config_mod, herdr, i18n, runner

VERSION = 1
FIELD_MAX = 200             # cap of source, generated_at, full_command and a reason: the frame always fits
MAX_OUTPUT = 65536          # bytes of stdout the card command may print
FULL_COMMAND = "hk priorities show --full"
HOOK_COMMAND = "~/.local/share/herdr-kit/releases/current/bin/herdr-kit priorities hook || true"   # as in docs/reference/priorities-and-approver.md
MAX_CHARS = 2000            # the whole rendered card
FIRST = 10                  # rows every agent sees, whoever owns them
REQUIRED = ("id", "title", "status", "owner")
OPTIONAL = ("due", "evidence")
# C0/C1 controls except tab (newline included: a field is one line), bidi marks, embeddings and isolates,
# zero-width characters, line and paragraph separators, BOM, lone surrogates (they cannot be encoded)
CONTROLS = re.compile(
    r"[\x00-\x08\x0a-\x1f\x7f-\x9f\u061c\u200b-\u200f\u2028\u2029\u202a-\u202e\u2066-\u2069\ufeff\ud800-\udfff]")


class CardError(Exception):
    """The card cannot be used; the message is the reason."""


class CardDataError(CardError):
    """The reason carries text from the card command's output (a version, an id): the author's words, not ours."""


def clean(text):
    """`text` with controls and bidi characters shown as U+FFFD."""
    return CONTROLS.sub("\ufffd", str(text))


def clip(text):
    """`text` cleaned and cut to FIELD_MAX characters."""
    return clean(text)[:FIELD_MAX]


def parse(text):
    """The validated card from its JSON text, or CardError(reason)."""
    try:
        card = json.loads(text)
    except ValueError as err:
        raise CardDataError(f"not JSON: {err}") from err
    if not isinstance(card, dict):
        raise CardDataError("card is not an object")
    version = card.get("version")
    if type(version) is not int or version != VERSION:
        raise CardDataError(f"unknown card version {clip(version)}")
    for key in ("source", "generated_at"):
        if not isinstance(card.get(key), str):
            raise CardDataError(f"{key} missing or not a string")
    rows = card.get("rows")
    if not isinstance(rows, list):
        raise CardDataError("rows missing or not a list")
    if not rows:
        raise CardDataError("rows empty")
    ranks = set()
    for i, row in enumerate(rows):
        if not isinstance(row, dict):
            raise CardDataError(f"row {i} is not an object")
        for key in REQUIRED:
            if not isinstance(row.get(key), str):
                raise CardDataError(f"row {i}: {key} missing or not a string")
        for key in OPTIONAL:
            if key in row and not isinstance(row[key], str):
                raise CardDataError(f"row {i}: {key} is not a string")
        rank = row.get("rank")
        if not isinstance(rank, int) or isinstance(rank, bool):
            raise CardDataError(f"row {i}: rank missing or not an integer")
        if rank in ranks:
            raise CardDataError(f"rank {rank} twice")
        ranks.add(rank)
        if row["status"] != "open":
            raise CardDataError(f"row not open: {clip(row['id'])}")
    if ranks != set(range(1, len(rows) + 1)):
        raise CardDataError("rank must be 1..n")
    return card


def select(card, agent, roles, full_view, aliases=()):
    """(mine, others): the agent's rows in rank order, and the rest of the first ten.

    A row is mine when its owner is the agent's name or one of its roles. With `full_view` the first ten rows are
    all returned as `mine`.
    """
    rows = sorted(card["rows"], key=lambda r: r["rank"])
    first = rows[:FIRST]
    if full_view:
        return first, []
    names = {agent, *aliases, *roles}
    mine = [r for r in rows if r["owner"] in names]
    return mine, [r for r in first if r["owner"] not in names]


def _line(row, lang):
    fields = {k: clean(row.get(k, "")) for k in ("id", "title", "due", "status", "owner")}
    return i18n.message("priorities.row" if "due" in row else "priorities.row_undated", lang).format(
        rank=row["rank"], **fields)


def _text(card, mine, others, left, full_command, lang, title="yours"):
    def msg(key, **kw):
        return i18n.message(f"priorities.{key}", lang).format(**kw)

    lines = [msg("header", source=clip(card["source"]), generated_at=clip(card["generated_at"])),
             msg(title)] + ([_line(r, lang) for r in mine] or [msg("none")])
    if others:
        lines += [msg("others")] + [_line(r, lang) for r in others]
    lines.append(msg("marker"))
    if left:
        lines.append(msg("left_out", count=left, full_command=clip(full_command)))
    return "\n".join(lines)


def render(card, agent, roles, full_view, full_command, lang, aliases=()):
    """The card as prompt text of at most MAX_CHARS: whole rows are dropped from the end until it fits. With `full_view`
    the rows are titled as the first ten, not as the agent's own."""
    mine, others = select(card, agent, roles, full_view, aliases)
    total = len(mine) + len(others)
    while True:
        text = _text(card, mine, others, total - len(mine) - len(others), full_command, lang,
                     "first" if full_view else "yours")
        if len(text) <= MAX_CHARS or not (mine or others):
            return text[:MAX_CHARS]
        if others:
            others = others[:-1]
        else:
            mine = mine[:-1]


def render_full(card, agent, roles, lang, aliases=()):
    """The whole card with no row limit and no length limit: the agent's rows first, then every other row."""
    rows = sorted(card["rows"], key=lambda r: r["rank"])
    names = {agent, *aliases, *roles}
    mine = [r for r in rows if r["owner"] in names]
    return _text(card, mine, [r for r in rows if r["owner"] not in names], 0, FULL_COMMAND, lang)


def unavailable(reason, lang, reported=False):
    """The prompt text that says the card could not be used. A `reported` reason came from the card command's
    output, so it is labelled as data."""
    label = i18n.message("priorities.reported", lang) if reported else ""
    return i18n.message("priorities.unavailable", lang).format(reason=clip(reason) + label)[:MAX_CHARS]


def display_name(proj, agent):
    """The configured display name of a Herdr agent name (`app-lead` -> `App-Lead`); the name itself when unknown."""
    agents = getattr(proj, "agents", None)
    if not agents:
        return agent
    names = dict(config_mod.pane_agents(proj, max(getattr(proj, "pane_count", 0), len(agents))))
    return names.get(agent, agent)


def roles_of(proj, agent):
    """The roles the project's `roles` table gives an agent. The table is keyed by display name; a Herdr name is
    mapped to it first. The agent's own names are not roles: `select` matches them separately."""
    if proj is None:
        return []
    return list(proj.roles.get(display_name(proj, agent), proj.roles.get(agent, [])))


def full_view(cfg, roles):
    """True when one of the roles is in `[priorities].full_view_roles`: the agent sees the first rows of every owner."""
    return any(r in cfg.priorities["full_view_roles"] for r in roles)


def run_command(proj, agent, roles, session):
    """The card command's stdout for one agent; CardError(reason) on timeout, failure, too much or non-UTF-8 output.

    The command runs through `sh -c` in the project's path, in its own process group so a timeout kills what the
    shell started too. Output is read up to MAX_OUTPUT bytes; stderr is discarded.
    """
    env = {**os.environ, "HK_AGENT": agent, "HK_ROLES": ",".join(roles), "HK_PROJECT": proj.name,
           "HK_SESSION": session}
    try:
        raw = runner.run_bounded(["/bin/sh", "-c", proj.priorities["command"]], proj.path, env,
                                 proj.priorities.get("timeout", 10), MAX_OUTPUT)
    except runner.RunError as err:
        raise CardError(str(err)) from err
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError as err:
        raise CardError("output is not UTF-8") from err


def card_for(cfg, proj, session, agent, lang):
    """(text, record) for one agent: the rendered card, or the unavailable text. Never raises.

    The record is what `save` keeps; the hook adds `source_event`, `session_id` and `transcript_path`.
    """
    ok, reason, reported = True, "", False
    try:
        if not (proj is not None and proj.priorities.get("command")):
            raise CardError("no card command")
        state_path(session, agent)      # refuse names that cannot be saved, before the command runs
        roles = roles_of(proj, agent)
        card = parse(run_command(proj, agent, roles, session))
        text = render(card, agent, roles, full_view(cfg, roles), FULL_COMMAND, lang, [display_name(proj, agent)])
    except Exception as err:    # the card never blocks a start
        ok, reason, reported = False, clip(str(err) or type(err).__name__), isinstance(err, CardDataError)
        text = unavailable(reason, lang, reported)
    record = {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "source_event": "",
              "session_id": "", "transcript_path": "", "ok": ok, "reason": reason, "card": text}
    return text, record


def state_path(session, agent):
    """Where the last card of one agent is kept; ValueError for a name that could leave the directory."""
    for name in (session, agent):
        if not name or "/" in name or name.startswith(".") or "\0" in name:
            raise ValueError(f"bad name for a saved card: {name!r}")
    return config_mod.state_dir() / "priorities" / session / f"{agent}.json"


def save(session, agent, record):
    """Write the record atomically (temp file in the same directory, then rename), directories 0700, file 0600."""
    path = state_path(session, agent)
    base = config_mod.state_dir()
    for d in (base / "priorities", path.parent):
        d.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(d, 0o700)      # mkdir leaves an existing directory as it was
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{agent}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(record, f, ensure_ascii=False)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def last(session, agent):
    """The saved record of one agent, or None when there is none or it cannot be read."""
    try:
        record = json.loads(state_path(session, agent).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return record if isinstance(record, dict) else None


def _hook_event(stdin):
    try:
        event = json.loads(stdin.read() or "null")
    except ValueError:
        return {}
    return event if isinstance(event, dict) else {}


def _locate(cfg, session, agent, pane=None):
    """The project of an agent: its pane's workspace label is the project's name. None when it has no pane. A
    workspace lookup that Herdr refuses raises HerdrError: a pane in a project with a card must not go silent."""
    if pane is None:
        agents = herdr.result(session, "agent", "list", check=False, timeout=3).get("agents", [])
        pane = next((a.get("pane_id") for a in agents if a.get("name") == agent), None)
    if not pane:
        return None
    ws = herdr.result(session, "workspace", "get", pane.split(":")[0], timeout=3).get("workspace") or {}
    return cfg.project(ws.get("label", ""))


def _emit(text, record, event, session, agent):
    """Print the SessionStart answer (text that cannot be encoded is made encodable, never dropped) and keep the
    record. When the record cannot be kept, the older record of this agent is removed: `hk status` must not show a
    stale card as the current one."""
    record.update(source_event=str(event.get("source") or ""), session_id=str(event.get("session_id") or ""),
                  transcript_path=str(event.get("transcript_path") or ""))
    out = json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": text}},
                     ensure_ascii=False)
    print(out.encode("utf-8", "replace").decode("utf-8"), flush=True)
    try:        # the card is already out: a state directory that cannot be written costs only the record
        save(session, agent, record)
    except Exception as err:    # noqa: BLE001
        print(f"hk priorities hook: card not saved: {err}".replace("\n", " "), file=sys.stderr)
        try:
            state_path(session, agent).unlink(missing_ok=True)
        except (OSError, ValueError):
            pass


def _unavailable_record(reason, text):
    return {"at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "source_event": "", "session_id": "",
            "transcript_path": "", "ok": False, "reason": reason, "card": text}


def hook(stdin=None):
    """Claude Code SessionStart hook: the project's priorities card goes into the agent's context, whatever the
    source (startup, resume, clear, compact). Prints nothing outside Herdr, for a project without a card or a
    workspace without a project. When Herdr does not answer in time, the agent sees the unavailable line instead
    of silence. Never fails the start: any error is one line on stderr, rc 0."""
    from . import inbox
    try:
        event = _hook_event(stdin or sys.stdin)
        here = inbox.whoami(timeout=3)
        if here is None and not (os.environ.get("HERDR_ENV") == "1" and os.environ.get("HERDR_PANE_ID")):
            return 0
        try:
            cfg = config_mod.load(check_paths=False)
        except Exception as err:    # noqa: BLE001 - a config that does not load may hide a card: say so
            if here is None:
                raise
            reason = clip(f"config did not load: {err}")
            text = unavailable(reason, "en")
            _emit(text, _unavailable_record(reason, text), event, *here)
            return 0
        if not any(p.priorities.get("command") for p in cfg.projects):
            return 0    # no project has a card, so a slow Herdr has nothing to report
        lang = cfg.ui["language"]
        if here is None:
            # inside Herdr, but it did not name this agent in time: no agent, so no record to keep
            reason = "Herdr did not name this agent in time"
            print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart",
                                                     "additionalContext": unavailable(reason, lang)}},
                             ensure_ascii=False).encode("utf-8", "replace").decode("utf-8"), flush=True)
            return 0
        session, agent = here
        try:
            proj = _locate(cfg, session, agent, os.environ.get("HERDR_PANE_ID"))
        except Exception as err:    # noqa: BLE001 - Herdr slow or failing: say so, and keep the record
            reason = clip(f"project lookup failed: {err}")
            text = unavailable(reason, lang)
            _emit(text, _unavailable_record(reason, text), event, session, agent)
            return 0
        if proj is None or not proj.priorities.get("command"):
            return 0
        text, record = card_for(cfg, proj, session, agent, lang)
        _emit(text, record, event, session, agent)
    except Exception as err:    # noqa: BLE001 — a hook error must not block the agent's start
        print(f"hk priorities hook: {err}", file=sys.stderr)
    return 0


def show(target=None, full=False):
    """Print the card of `session/agent` (default: the calling pane's agent), run live and not saved. `full` lists
    every row. Exits with a message when there is no card to show."""
    from . import inbox
    if target:
        session, _, agent = target.partition("/")
        if not session or not agent:
            sys.exit("hk priorities show: target is <session>/<agent>")
    else:
        here = inbox.whoami(timeout=3)
        if here is None:
            sys.exit("hk priorities show: not inside a Herdr agent pane; name it as <session>/<agent>")
        session, agent = here
    cfg = config_mod.load(check_paths=False)
    if target:      # the card is made by running the project's command: an agent names its own pool's agents only
        from . import pools
        who = pools.caller(cfg)
        why = None if who.kind == "human" else pools.crossing(cfg, who.session, session, "hk priorities show")
        if why:
            print(f"hk priorities show: {why}", file=sys.stderr)
            return 3
    try:
        proj = _locate(cfg, session, agent)
    except herdr.HerdrError as err:
        sys.exit(f"hk priorities show: project lookup failed: {err}")
    if proj is None or not proj.priorities.get("command"):
        sys.exit(f"hk priorities show: no priorities card for {session}/{agent}")
    lang = cfg.ui["language"]
    try:
        state_path(session, agent)
        roles = roles_of(proj, agent)
        card = parse(run_command(proj, agent, roles, session))
        alias = [display_name(proj, agent)]
        text = (render_full(card, agent, roles, lang, alias) if full
                else render(card, agent, roles, full_view(cfg, roles), FULL_COMMAND, lang, alias))
    except Exception as err:    # noqa: BLE001
        print(unavailable(str(err) or type(err).__name__, lang, isinstance(err, CardDataError)))
        return 1
    print(text)
    return 0


MARKER = re.compile(r"[\s`*_]*ROW\s+(\S+)")
ROW_TAIL_BYTES = 1 << 20    # how much of the transcript's end `row_marker` reads
ROW_ID = re.compile(r"^#\d+ (\S+) ", re.M)     # the id of a rendered row: `#<rank> <id> <title> ...`


def row_marker(transcript_path, since):
    """The id of the first `ROW <id>` (or `none`) that starts a line of an assistant message written after `since`
    (epoch seconds; a line, because another instruction may claim the first one, like a compact's `RESUMED`), read
    from the tail of the transcript; None when there is none or the file cannot be read."""
    from . import compact
    try:
        with open(transcript_path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - ROW_TAIL_BYTES))
            lines = fh.read().splitlines()
        for line in lines:
            if b"ROW" not in line:
                continue
            try:
                e = json.loads(line)
                t = compact.ts_of(e.get("timestamp"))
            except (ValueError, AttributeError):
                continue
            if e.get("type") != "assistant" or t is None or t <= since:
                continue
            content = (e.get("message") or {}).get("content")
            text = content if isinstance(content, str) else "\n".join(
                c.get("text", "") for c in content or [] if isinstance(c, dict) and c.get("type") == "text")
            m = next(filter(None, map(MARKER.match, text.splitlines())), None)
            if m:
                # an id followed by sentence punctuation or a closing backtick ("ROW ga-1.") is still that id
                return m.group(1).rstrip(".,;:!)`*_")
    except Exception:   # noqa: BLE001 — a marker that cannot be read is no marker
        return None
    return None


def status_note(session, agent):
    """What `hk status` adds to an agent's line: the row it named, whether that row was on its card, or why there is
    no card. "" without a saved record. Never raises."""
    try:
        rec = last(session, agent)
        if not rec:
            return ""
        if not rec.get("ok"):
            return f"card unavailable: {rec.get('reason') or 'unknown'}"
        since = datetime.fromisoformat(str(rec["at"])).timestamp()
        marker = row_marker(str(rec.get("transcript_path") or ""), since)
        if marker is None:
            return "no row marker"
        if marker == "none":
            return "row none"
        if marker not in ROW_ID.findall(str(rec.get("card") or "")):
            return f"off card ({clean(marker)})"
        return f"row {clean(marker)}"
    except Exception:   # noqa: BLE001
        return ""


def _hook_runs(settings):
    """Whether one settings file has a SessionStart hook that runs `priorities hook`; only the `hooks` key is read."""
    try:
        hooks = json.loads(Path(settings).read_text(encoding="utf-8")).get("hooks") or {}
        return any("priorities hook" in str(h.get("command", ""))
                   for m in hooks.get("SessionStart", []) for h in m.get("hooks", []))
    except (OSError, ValueError, AttributeError, TypeError):
        return False


def doctor_check(cfg, check):
    """Warn for each Claude profile where no settings file runs `priorities hook` on SessionStart (when a project has
    a card), and for each agent whose last saved card (within 24 h) was unavailable. Never raises: any error is one
    WARN line."""
    from .doctor import WARN
    try:
        _doctor_check(cfg, check)
    except Exception as err:    # noqa: BLE001 - doctor must go on with its other checks
        check(WARN, f"priorities: check failed ({clip(str(err) or type(err).__name__)})",
              "hk priorities show", id="priorities_check")


def _doctor_check(cfg, check):
    from . import spawnpolicy, usage
    from .doctor import WARN, pools_of
    if not any(p.priorities.get("command") for p in cfg.projects):
        return
    for d in sorted({os.path.expanduser(d) for d in usage.profiles(cfg).values()}):
        if not any(_hook_runs(Path(d) / name) for name in spawnpolicy.SETTINGS):
            check(WARN, f"priorities: the Claude profile {d} runs no SessionStart hook with `priorities hook`, so its "
                        "agents get no card", f"add a SessionStart hook with the command: {HOOK_COMMAND}",
                  id="priorities_hook", pools=pools_of(cfg, dirs=[d]))
    cutoff = datetime.now(timezone.utc) - timedelta(hours=24)
    for path in sorted((config_mod.state_dir() / "priorities").glob("*/*.json")):
        try:
            rec = json.loads(path.read_text(encoding="utf-8"))
            at = datetime.fromisoformat(str(rec["at"]))
            if rec.get("ok") is not False or at < cutoff:
                continue
            who = f"{path.parent.name}/{path.stem}"
            check(WARN, f"priorities card: {who} has no card ({rec.get('reason') or 'unknown'})",
                  f"hk priorities show {who}", id=f"priorities:{who}",
                  pools=pools_of(cfg, sessions=[path.parent.name]))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            continue
