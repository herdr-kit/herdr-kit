# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""File inbox for messages between agents (`hk inbox`): a message that does not need an answer now waits in a file
and is read at the recipient's next turn instead of waking it.

Every message from another session wakes its recipient, which then reads its whole context again; statuses,
"merged at …" lines and acknowledgements need no turn of their own. `hk inbox send` writes the message to the
recipient's mailbox; the recipient gets it with its next prompt (`hk inbox hook`, a Claude Code UserPromptSubmit
hook) or asks for it (`hk inbox read`). `--wake` is for a message the recipient must act on now (a review request,
a verdict, an order from a person): it is also typed into the recipient's pane, queued by Claude Code while the
agent works. An idle agent takes no turn and so never reads its mailbox: the compact daemon prompts it with the
messages that warrant a turn (`msgpolicy.nudges`: marked, or from a person) once they waited `[inbox]
idle_nudge_minutes`; statuses and acknowledgements keep waiting for its next turn.

Layout: `$HERDR_KIT_INBOX_DIR` or `~/.local/state/herdr-kit/inbox`, one folder per `<session>/<agent>` (Herdr
session and agent names). A message is `<id>.json`, written to a temporary file and renamed, so a reader never sees
half a message. Reading moves the file to `read/` (rename: of two readers only one gets it); nothing is deleted.
"""
import json
import os
import re
import secrets
import sys
import time
import unicodedata
from datetime import datetime
from pathlib import Path

from . import config as config_mod, herdr, i18n, pools as pools_mod

AGENT_RE = re.compile(r"[a-z][a-z0-9_-]{0,31}")          # Herdr agent names (config.agent_name)
SESSION_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
HOOK_MAX = 9 * 1024         # UTF-16 units of messages with one prompt, under Claude Code's 10 000 cap on a hook's
                            # context; the rest waits for `hk inbox read` or the next one. send() takes only a
                            # message that fits alone (entry_max()); a longer text belongs in a file
COUNT_MAX = 10**6 - 1       # the longest count entry_max() reserves room for in the header and the notes
SENDER_MAX = 64             # characters of --from outside a pane: it is printed in every message's frame
SENDER_PUNCT = " _.-@+:()"  # besides letters and digits; no marks, slash look-alikes, bidi or zero-width
INVISIBLE = set("\u115f\u1160\u3164\uffa0")   # Hangul fillers: letters that show nothing
BREAKS = re.compile(r"\r\n?|[\v\f\x1c-\x1e\x85\u2028\u2029]")    # line ends besides \n (str.splitlines())
CONTROLS = re.compile(r"[\x00-\x08\x0e-\x1f\x7f-\x84\x86-\x9f\u202a-\u202e\u2066-\u2069]")  # shown as U+FFFD: no
                            # escape sequence reaches a terminal, no bidi override or isolate reorders a line
QUOTE = "> "                # starts every body line: only frames, the header and the notes start at column 0


class InboxError(ValueError):
    pass


class Refused(Exception):
    """A pool wall refusal (`hk inbox send` exits with 3): the reason names both pools and the config key."""


def root(pool=config_mod.DEFAULT_POOL):
    """The folder of the mailboxes of `pool`: `$HERDR_KIT_INBOX_DIR` or `<state dir>/inbox` for `default` (today's
    place), `<state dir>/pools/<pool>/inbox` for any other pool (next to the override, as `pools/<pool>/<its name>`,
    when one is set). ValueError for a pool name that is not a safe folder name."""
    d = os.environ.get("HERDR_KIT_INBOX_DIR")
    if not d:
        return config_mod.pool_state(pool, "inbox")
    base = Path(d)
    if pool == config_mod.DEFAULT_POOL:
        return base
    return base.parent / config_mod.pool_state(pool, base.name).relative_to(config_mod.state_dir())


def box(session, agent, pool=None):
    """The mailbox of `session`/`agent`, in the tree of the session's pool (`pool`, or the config's answer for the
    session; `default` for one it does not name)."""
    return root(config_mod.session_pool(session) if pool is None else pool) / session / agent


def mailboxes(cfg=None):
    """Every mailbox folder of every pool, in pool order: the `default` place first, then each pool of the config
    (a view lists them all and filters by the caller's wall; the mailbox of a session of a pool that is still in the
    old place is listed there). Sorted within a pool."""
    names = [config_mod.DEFAULT_POOL] + [p.name for p in (cfg.pools if cfg is not None else ())
                                         if p.name != config_mod.DEFAULT_POOL]
    out = []
    for pool in names:
        base = root(pool)
        out += sorted(d for d in base.glob("*/*") if d.is_dir()) if base.is_dir() else []
    return out


def address(text, session=None):
    """(session, agent) of `agent` (in `session`, the caller's) or `session/agent`."""
    sname, _, agent = text.rpartition("/")
    sname = sname or session
    if not sname:
        raise InboxError(f"{text!r}: outside a Herdr pane give the session too (<session>/<agent>)")
    if not SESSION_RE.fullmatch(sname) or not AGENT_RE.fullmatch(agent):
        low = agent.lower()
        hint = f"; agent names are lower case: did you mean {low!r}?" if low != agent and AGENT_RE.fullmatch(low) else ""
        raise InboxError(f"{text!r} is not <agent> or <session>/<agent> (Herdr names: a-z, 0-9, _ and -){hint}")
    return sname, agent


def session_agents(timeout=30):
    """(session, pane, agents) of the calling Herdr pane's session, or None outside one (or when Herdr does not
    answer within `timeout` seconds)."""
    sname, pane = herdr.current_session(), os.environ.get("HERDR_PANE_ID")
    if os.environ.get("HERDR_ENV") != "1" or not sname or not pane:
        return None
    try:
        agents = herdr.result(sname, "agent", "list", check=False, timeout=timeout).get("agents", [])
    except (herdr.HerdrError, OSError):
        return None
    return sname, pane, agents


def name_of(listing):
    """(session, agent) of the pane in a `session_agents` result, or None when Herdr does not name its agent."""
    if not listing:
        return None
    sname, pane, agents = listing
    name = next((a.get("name") for a in agents if a.get("pane_id") == pane), None)
    return (sname, name) if name else None


def whoami(timeout=30):
    """(session, agent) of the calling Herdr pane, or None outside one (or when Herdr does not name its agent,
    or does not answer within `timeout` seconds)."""
    return name_of(session_agents(timeout))


def me(explicit=None):
    here = whoami()
    if explicit:
        return address(explicit, here[0] if here else None)
    if here is None:
        raise InboxError("not inside a Herdr agent pane; name the mailbox with --as <session>/<agent>")
    return here


def pool_config():
    """The config for the pool wall. None when there is no config file (a single pool: nothing to compare). A config
    that does not load raises Refused unless its files provably allow no pool but `default` (`config.lone_default_pool`,
    which also reads machine.toml and looks for an `include`): the wall cannot be checked, so the action is refused,
    not allowed. An old config without pools never had a wall and keeps working: None."""
    try:
        return config_mod.load(check_paths=False)
    except Exception:       # noqa: BLE001 - a question asked on the way: decided below, never a traceback
        if config_mod.lone_default_pool():
            return None
        raise Refused("config unreadable, pool wall cannot be checked (hk doctor)") from None


def wall(cfg, here, src, recipient):
    """Refusal text when a message to session `recipient` would cross a pool, else None. The sender is the caller:
    its Herdr pane, or the agent HERDR_SESSION names; in a plain terminal the one `--as` (or `--from <session>/<agent>`)
    names, and with more than one pool it must be named. `--as` only says who sends: it never lowers the wall."""
    who = pools_mod.caller(cfg)
    ssession = here[0] if here else who.session if who.kind != "human" else src[0] if src else None
    if ssession is None and who.kind == "human":
        if not pools_mod.multi(cfg):
            return None
        return ("hk inbox send: with more than one pool a message from a plain terminal must say who sends: "
                "--as <session>/<agent>; it is compared with the recipient's pool "
                "(pools are walls, change profile.pool in the config to move a profile)")
    return pools_mod.caller_crossing(cfg, who, ssession, recipient, "hk inbox send")


def now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def configured_sessions():
    """Names of the sessions the config declares, on this host or another: one Herdr does not have yet is made later.
    Empty when the config cannot be read."""
    try:
        cfg = config_mod.load(check_paths=False)
    except Exception:       # noqa: BLE001 - a question asked on the way: never the caller's failure
        return set()
    return {s.name for s in cfg.all_sessions}


def coordinator(sname):
    """Herdr name of the coordinator the config gives session `sname`: the one of `features.hq`, under the name it has
    there, or a project's own agent `hq`. None when the config declares neither, or cannot be read."""
    try:
        cfg = config_mod.load(check_paths=False)
    except Exception:       # noqa: BLE001 - a question asked on the way: never the caller's failure
        return None
    here = [p for p in cfg.projects if "*" in p.sessions or sname in p.sessions]
    built = next((p for p in here if p.builtin and p.coordinates is not None), None)
    if built is not None:
        return config_mod.agent_name(built.agents[0])
    return "hq" if any(config_mod.agent_name(a) == "hq" for p in here for a in p.agents) else None


def hq_hint(sname, agent, known, here):
    """HQ's address, for a refused send that has `hq` in its address, in any letter case, when the config declares a
    coordinator; else nothing. `here`: the sender's (session, agent) inside a Herdr pane."""
    if "hq" not in (sname.lower(), agent.lower()):
        return ""
    if here and known.get(here[0]) and (own := coordinator(here[0])):
        return f"HQ reads {here[0]}/{own}: hk inbox send {here[0]}/{own}. Otherwise "
    running = ", ".join(f"{n}/{c}" for n, up in sorted(known.items()) if up and (c := coordinator(n)))
    return f"HQ reads <session>/hq of a running session: {running}. Otherwise " if running else ""


def stopped(sname, agent="", here=None):
    """Why a message to Herdr session `sname` would wait in a mailbox nobody reads, or None: Herdr knows the session and
    its server is not running, or neither Herdr nor the config has a session of that name (a mistyped address; `agent`
    and `here` are for `hq_hint`). Nothing is refused when Herdr cannot list its sessions."""
    known = herdr.session_states()
    if not known:
        return None
    if sname not in known:
        if sname in configured_sessions():
            return None
        return (f"no session {sname} in Herdr or the config (Herdr sessions: {', '.join(sorted(known))}), so nobody "
                f"would read the message; {hq_hint(sname, agent, known, here)}check the address with `hk inbox list`, "
                "or --queue to leave the message for a session made later")
    if known[sname]:
        return None
    running = ", ".join(sorted(n for n, up in known.items() if up)) or "none"
    return (f"Herdr session {sname} is not running (running: {running}), so nobody reads its mailboxes; "
            "check the address with `hk inbox list`, or --queue to leave the message for when it starts")


def configured_agents():
    """Herdr names of the agents the config declares (a project's agents, the coordinator of `features.hq` among them):
    they are not running now, but they start, and a message left for them is read then. Empty when the config cannot be
    read."""
    try:
        cfg = config_mod.load(check_paths=False)
    except Exception:       # noqa: BLE001 - a question asked on the way: never the caller's failure
        return set()
    return {config_mod.agent_name(a) for p in cfg.projects for a in p.agents}


def running_agents(sname, timeout=5):
    """Names of the agents Herdr session `sname` lists, or None when it does not answer or lists none (so nothing is
    refused on a guess)."""
    try:
        agents = herdr.result(sname, "agent", "list", check=False, timeout=timeout).get("agents", [])
    except (herdr.HerdrError, OSError):
        return None
    names = {a["name"] for a in agents if isinstance(a, dict) and isinstance(a.get("name"), str)}
    return names or None


def moved_out(sname, agent):
    """The ledger entry of `hk migrate` for `agent` of `sname` (where it went), or None: no entry, or a ledger that cannot
    be read (a question asked on the way: never the sender's failure)."""
    from . import migrate_ledger
    try:
        return migrate_ledger.read(sname).get(agent)
    except Exception:       # noqa: BLE001 - a damaged ledger or a config that names pools it cannot place
        return None


def clearing(sname, agent):
    """Whether the daemon's /clear of `agent` is in flight. Herdr drops the pane's name with the ended conversation and
    the daemon gives it back at its next tick: until then the agent is there but cannot be addressed."""
    from . import compact
    return any(key.startswith(f"{sname}/") and isinstance(e, dict) and e.get("agent") == agent
               and (e.get("inflight") or {}).get("kind") == "clear" for key, e in compact.read_state().items())


def unknown_agent(sname, agent):
    """Why a message to `agent` would wait in a mailbox nobody reads, or None: the session is running and lists
    agents, and `agent` is neither one of them nor declared in the config; or `hk migrate` moved it out of the session
    (it runs in another one, which the second line names; a message is never forwarded, it goes to the address it
    names)."""
    names = running_agents(sname)
    if names is None or (agent not in names and clearing(sname, agent)):
        return None
    entry = moved_out(sname, agent)
    if (entry is None or entry["state"] != "moved") and (agent in names or agent in configured_agents()):
        return None             # a `moving` entry: the agent may still run here
    if entry:
        was = "moved" if entry["state"] == "moved" else "was being moved"     # a `moving` entry: the exit may not have come
        return (f"{agent} {was} out of {sname} to {entry['to']} by hk migrate, so nobody in {sname} would read the "
                f"message: hk inbox send {entry['to']}/{agent}")
    return (f"no agent {agent} in Herdr session {sname} (running: {', '.join(sorted(names))}), so nobody would read "
            f"the message; check the address, or --queue to leave it for an agent that starts later")


def find(to, cfg, here, src):
    """(session, agent) for a bare agent name from outside a Herdr pane: the one running session that lists the agent,
    among those the config declares (all of them when the config declares none or does not load). A session behind a
    pool wall is neither looked at nor named. Raises InboxError when no session or several hold the agent, since a
    mailbox belongs to a session and none is guessed."""
    agent = address(to, "any")[1]                    # the name's own checks, and their hint
    address_form = f"give <session>/{agent}"
    running = sorted(n for n, up in (herdr.session_states() or {}).items() if up)
    if not running:
        raise InboxError(f"{to!r}: Herdr does not say which sessions run, so nobody can be looked up; {address_form}")
    declared = {s.name for s in cfg.all_sessions if not s.implicit} if cfg is not None else set()
    running = [n for n in running if not declared or n in declared]
    if cfg is not None and running:
        walls = {n: wall(cfg, here, src, n) for n in running}
        running = [n for n in running if not walls[n]]
        if not running:
            raise Refused(next(iter(walls.values())))
    listed = {n: running_agents(n) for n in running}
    found = [n for n in running if agent in (listed[n] or ())]
    if len(found) == 1:
        return found[0], agent
    if found:
        raise InboxError(f"{agent} runs in several sessions, so say which: hk inbox send "
                         f"{', '.join(f'{n}/{agent}' for n in found)}")
    silent = ", ".join(n for n in running if listed[n] is None)
    raise InboxError(f"no running session has an agent {agent}{f' (no agent list from: {silent})' if silent else ''}; "
                     f"{address_form} with --queue to leave the message for when it runs there")


def send(to, body, sender=None, wake=False, lang=i18n.DEFAULT, system=False, queue=False, as_=None, cfg=None):
    """Write a message to `to`'s mailbox (`<session>/<agent>`; a bare `<agent>` is one of the caller's session in a
    pane, and outside one is looked up, see `find`); with `wake` also prompt the recipient. Returns (message, error or None):
    a failed wake leaves the message unread, so the recipient still gets it at its next turn. A wake that finds unsent
    text in the recipient's input box types nothing and is not an error: the message gets `held`, is marked for the
    daemon (`held()`), and goes with the next prompt typed there or once the box is empty. `system`: a message
    from herdr-kit itself (the daemon's watches): the calling pane, if any, is not the sender, so `whoami` is not asked
    and the pane-sender rule does not apply; `sender` is a plain name. A send to a Herdr session whose server is not
    running, or to a session neither Herdr nor the config has, is refused unless `queue` (or `system`): its mailbox
    has no reader.
    A message that would cross a pool wall raises Refused before anything is written (`system` messages are herdr-kit's
    own: their senders, idlewatch and watch, check the wall for the agent they speak for). `as_`: the sender
    <session>/<agent> from a plain terminal; inside a pane it must be the pane's agent, like `sender`."""
    if system and sender and "/" in sender:
        raise InboxError(f"--from {sender!r}: a system sender is a plain name, not session/agent")
    here = None if system else whoami()
    if here and sender and address(sender, here[0]) != here:
        raise InboxError(f"--from {sender!r}: inside a pane the sender is its agent, {here[0]}/{here[1]}")
    if here and as_ and address(as_, here[0]) != here:
        raise InboxError(f"--as {as_!r}: inside a pane the sender is its agent, {here[0]}/{here[1]}")
    src = here or (address(as_, None) if as_ and not system else None) \
        or (address(sender, None) if sender and "/" in sender else None)
    if src is None and not sender:
        raise InboxError("not inside a Herdr agent pane; say who sends with --from <name>")
    if src is None and (not sender.strip() or len(sender) > SENDER_MAX
                        or unicodedata.normalize("NFKC", sender) != sender or INVISIBLE & set(sender)
                        or any(c not in SENDER_PUNCT and unicodedata.category(c)[0] not in "LN" for c in sender)):
        raise InboxError(f"--from {sender!r}: a name of at most {SENDER_MAX} characters: letters, digits and "
                         f"{SENDER_PUNCT.strip()!r} or a space")
    # a bare name from outside a pane names no session: looked up below. In a pane it means the pane's own session,
    # also when Herdr does not answer: never looked up elsewhere then
    look_up = not system and "/" not in to and os.environ.get("HERDR_ENV") != "1"
    if not look_up:
        sname, agent = address(to, here[0] if here else None)
    try:
        cfg = cfg or pool_config()
    except Refused as e:
        if not system:
            raise
        raise InboxError(str(e)) from None      # herdr-kit's own message: the callers of a system send catch InboxError
    if look_up:
        sname, agent = find(to, cfg, here, src)
    if not system and cfg is not None and (why := wall(cfg, here, src, sname)):
        raise Refused(why)
    if not body.strip():
        raise InboxError("empty message")
    if not (system or queue) and (why := stopped(sname, agent, here) or unknown_agent(sname, agent)):
        raise InboxError(why)
    msg = {"id": f"{time.time_ns()}-{secrets.token_hex(3)}", "at": now_iso(),
           "from": f"{src[0]}/{src[1]}" if src else sender, "pane": here is not None, "to": f"{sname}/{agent}",
           "wake": wake, "body": body}
    size, most = units(entry(msg)), entry_max()
    if size > most:
        raise InboxError(f"message too long for a prompt ({size} of {most} UTF-16 units with its frame and a "
                         f"{QUOTE!r} before every line); write it to a file and send its path")
    d = box(sname, agent, config_mod.session_pool(sname, cfg))
    d.mkdir(parents=True, exist_ok=True)
    tmp = d / f".{msg['id']}.tmp"
    tmp.write_text(json.dumps(msg, ensure_ascii=False))
    path = d / f"{msg['id']}.json"
    os.rename(tmp, path)
    if not wake:
        return msg, None
    text = render([msg], lang, header="inbox.wake")
    try:
        herdr.prompt(sname, agent, text, timeout=15)
    except herdr.InputHeld:
        path.with_suffix(HELD).touch()
        msg["held"] = True
        return msg, None
    except (herdr.HerdrError, OSError) as e:
        # only "no such agent": any other failure (a timeout too) may have typed the text, and owing it would repeat it
        if "agent_not_found" not in str(e) or not clearing(sname, agent):
            return msg, str(e)
        path.with_suffix(HELD).touch()      # owed like a wake that found unsent text: the daemon types it after the /clear
        msg["held"] = msg["clearing"] = True
        return msg, None
    claim(path)
    return msg, None


def orphans():
    """[{mailbox, folder, unread, oldest_unread}] unread messages nobody reads (a mistyped address, an agent or a session
    that was removed): in the mailbox of an agent that a running Herdr session does not have and the config does not
    declare, or in any mailbox of a session neither Herdr nor the config has."""
    known, out = herdr.session_states(), []
    if not known:
        return out
    declared, sessions, listed = configured_agents(), configured_sessions(), {}
    for d in mailboxes(pool_config()):
        sname, agent = d.parent.name, d.name
        if sname in known or sname in sessions:
            if not known.get(sname):        # stopped, or not made yet: its agents read when it starts
                continue
            if sname not in listed:
                listed[sname] = running_agents(sname)
            if listed[sname] is None or agent in listed[sname] or agent in declared:
                continue
        unread = scan(d)[0]
        if unread:
            out.append({"mailbox": f"{sname}/{agent}", "folder": d, "unread": len(unread),
                        "oldest_unread": unread[0][1].get("at")})
    return out


def _how_to_read(o):
    """`hk inbox read --as` where that reaches the orphan's folder, else the folder itself: a session that is gone no
    longer leads to the pool its mailbox is in."""
    sname, _, agent = o["mailbox"].partition("/")
    try:
        reached = box(sname, agent) == o["folder"]
    except Exception:       # noqa: BLE001 - a hint: the folder is always right
        reached = False
    return f"hk inbox read --as {o['mailbox']}" if reached else f"read the files in {o['folder']}"


def doctor_check(check, cfg=None):
    """One warn line per mailbox that holds unread messages and has no agent; never raises. `cfg` gives the pool of
    the mailbox's session (the pool wall of `hk doctor`)."""
    from .doctor import WARN, pools_of
    try:
        found = orphans()
    except Exception:       # noqa: BLE001 - a doctor question: never the doctor's failure
        return
    for o in found:
        check(WARN, f"inbox: {o['unread']} unread in a mailbox with no agent: {o['mailbox']} "
                    f"(oldest {o['oldest_unread']})",
              f"{_how_to_read(o)}, then pass what matters to the right agent",
              id=f"inbox_orphan:{o['mailbox']}",
              pools=pools_of(cfg, sessions=[o["mailbox"].partition("/")[0]]) if cfg is not None else None)


def pending(sname, agent, pool=None):
    """[(path, message)] unread, oldest first, in the mailbox of the session's pool (`pool` says which when the caller
    knows it). A file that is not a message is left where it is."""
    return scan(box(sname, agent, pool))[0]


HELD = ".held"     # next to a message whose wake found unsent text: a file of its own, so no reader's claim races it


def held(sname, agent, pool=None):
    """[(path, message)] unread messages whose wake is still owed, oldest first; marks of read messages are removed."""
    d = box(sname, agent, pool)
    marks = {p.stem: p for p in d.glob("*" + HELD)} if d.is_dir() else {}
    if not marks:
        return []
    items = [(p, m) for p, m in scan(d)[0] if p.stem in marks]
    for stem in set(marks) - {p.stem for p, _ in items}:
        marks[stem].unlink(missing_ok=True)
    return items


def release(items):
    """Give up the owed wake of `items`: they wait like any other message."""
    for p, _ in items:
        p.with_suffix(HELD).unlink(missing_ok=True)


def scan(d):
    """([(path, message)] unread in `d`, oldest first; how many files are left alone: not a message, or no prompt
    can carry it). A file another reader took meanwhile counts as neither."""
    out, bad = [], 0
    for p in sorted(d.glob("*.json")) if d.is_dir() else ():
        try:
            m = json.loads(p.read_text())
        except FileNotFoundError:
            continue
        except (OSError, ValueError):
            bad += 1
            continue
        if isinstance(m, dict) and isinstance(m.get("body"), str) and printable(m):
            out.append((p, m))
        else:
            bad += 1
    return out, bad


def claim(path):
    """Move a message to `read/`, stamped with the read time; False when another reader took it first."""
    dest = path.parent / "read"
    dest.mkdir(exist_ok=True)
    try:
        os.rename(path, dest / path.name)
    except FileNotFoundError:
        return False
    try:        # the file's time becomes the read time (`at` inside keeps the send time): `hk msg-policy report`
        os.utime(dest / path.name)
    except OSError:
        pass
    return True


def printable(m):
    """False for a message no prompt can carry (a lone surrogate from a hand-written file): it stays in its file."""
    try:
        entry(m).encode("utf-16-le")
    except (UnicodeError, TypeError, AttributeError):
        return False
    return True


def entry(m):
    """A message with its frame. Every line end becomes \\n and every body line starts with QUOTE, so no body line
    reads as a frame, the header or a note, whatever it starts with. `hk inbox read --json` shows the body as sent."""
    body = CONTROLS.sub("\ufffd", BREAKS.sub("\n", m["body"]))
    body = "\n".join(QUOTE + ln for ln in body.split("\n"))
    mark = " (sent outside a pane)" if m.get("pane") is False else ""
    return f"--- from {field(m, 'from')}{mark} · {field(m, 'at')} · id {field(m, 'id')} ---\n{body}"


def field(m, key):
    """A frame field on one line, shown like the body: a hand-written file is not checked as `hk inbox send` is."""
    return line(m.get(key, "?"))


def line(value):
    """`value` on one line with no control, bidi override or isolate character: safe to print to a terminal."""
    return CONTROLS.sub("\ufffd", re.sub(r"[\t\n]", " ", BREAKS.sub(" ", str(value))))


def units(text):
    """Length in UTF-16 code units, as Claude Code counts a hook's context (an emoji is two)."""
    return len(text.encode("utf-16-le")) // 2


def room(limit, lang, count):
    """UTF-16 units of `limit` left for messages beside the header and both notes, with `count` in each."""
    return limit - sum(units(i18n.message(k, lang).format(count=count)) + 1
                       for k in ("inbox.delivered", "inbox.too_big", "inbox.more"))


def entry_max():
    """The longest entry() send() takes: one that fits alone in every language's prompt, so take() delivers it."""
    return min(room(HOOK_MAX, lang, COUNT_MAX) for lang in i18n.available()) - 1


def render(msgs, lang=i18n.DEFAULT, header="inbox.delivered", more=0, too_big=0):
    parts = [i18n.message(header, lang).format(count=len(msgs))] + [entry(m) for m in msgs]
    if too_big:
        parts.append(i18n.message("inbox.too_big", lang).format(count=too_big))
    if more:
        parts.append(i18n.message("inbox.more", lang).format(count=more))
    return "\n".join(parts)


def take(sname, agent, limit=None, lang=i18n.DEFAULT, pool=None):
    """Claim the unread messages, oldest first; returns (messages, left, big). With `limit`, render(messages, lang,
    more=left, too_big=big) stays within `limit` UTF-16 units: a message that would not fit even alone stays unread
    (`big`; `hk inbox read` gets it) and the first one that no longer fits ends the claim (`left`: those after it)."""
    items, got, big = pending(sname, agent, pool), [], 0
    budget = left = None
    if limit is not None:       # the header and both notes, at their longest counts
        budget = left = room(limit, lang, len(items))
    for i, (p, m) in enumerate(items):
        size = units(entry(m)) + 1
        if budget is not None and size > budget:
            big += 1
            continue
        if left is not None and size > left:
            return got, len(items) - i, big
        if claim(p):
            got.append(m)
            left = left - size if left is not None else None
    return got, 0, big


FUTURE_SECONDS = 120        # a send time further ahead than this is a wrong clock, not a message from the future


def waited_minutes(path, m, now):
    """How long the message has waited. The send time `at` counts when it is readable, has a zone and is not in
    the future; otherwise the file's time does (a hand-written file, a wrong clock), so a bad `at` neither makes a
    message due at once nor hides it for good."""
    at = None
    try:
        at = datetime.fromisoformat(m["at"])
    except (KeyError, TypeError, ValueError):
        pass
    if at is None or at.tzinfo is None or (at - now).total_seconds() > FUTURE_SECONDS:
        try:
            at = datetime.fromtimestamp(path.stat().st_mtime, now.tzinfo)
        except OSError:
            return 0
    return max(0.0, (now - at).total_seconds() / 60)


def due(sname, agent, minutes, now, policy, pool=None):
    """[(path, message)] a nudge may deliver to sname/agent: the unread messages that warrant a turn of an idle agent
    (`msgpolicy.nudges`: a marked or rule-reply message, or one from a person; not a status or an acknowledgement),
    oldest first, once the oldest of them has waited `minutes` (0 = never)."""
    from . import msgpolicy
    if minutes <= 0:
        return []
    items = [(p, m) for p, m in pending(sname, agent, pool) if msgpolicy.nudges(policy, m)]
    if not items or waited_minutes(*items[0], now) < minutes:
        return []
    return items


def fit(items, lang=i18n.DEFAULT):
    """(chosen, left, big) like take(): the messages, oldest first, that one prompt carries; a message that does not
    fit even alone is `big` (`hk inbox read` gets it) and the first that no longer fits ends the list (`left`)."""
    chosen, big = [], 0
    alone = left = room(HOOK_MAX, lang, len(items))
    for i, (p, m) in enumerate(items):
        size = units(entry(m)) + 1
        if size > alone:
            big += 1
        elif size > left:
            return chosen, len(items) - i, big
        else:
            chosen.append((p, m))
            left -= size
    return chosen, 0, big


def unclaim(path, mtime=None):
    """Put a claimed message back among the unread ones (the prompt that was to carry it did not go in), with the
    file time it had: that is what the waiting time falls back to. False when it could not be moved back."""
    try:
        os.rename(path.parent / "read" / path.name, path)
    except OSError:
        return False
    if mtime is not None:
        try:
            os.utime(path, (mtime, mtime))
        except OSError:
            pass
    return True


def nudge(sname, agent, items, lang=i18n.DEFAULT):
    """Prompt sname/agent with the `items` that fit one prompt. The input box is checked first: unsent text in it
    raises herdr.InputHeld before any message is touched. The messages are then filed as read before the prompt goes
    in, so the agent's own inbox hook cannot deliver them a second time, and put back when the prompt fails. Returns
    (messages delivered, error or None); the error names the messages that could not be put back."""
    chosen, left, big = fit(items, lang)
    if not chosen:
        return 0, None
    herdr.guard_input(sname, agent, timeout=15)
    times = {}
    for p, _ in chosen:
        try:
            times[p] = p.stat().st_mtime
        except OSError:
            pass
    got = [(p, m) for p, m in chosen if claim(p)]
    if not got:
        return 0, None
    text = render([m for _, m in got], lang, header="inbox.wake", more=left, too_big=big)
    try:
        herdr.prompt(sname, agent, text, timeout=15, guarded=True)
    except (herdr.HerdrError, OSError) as e:
        stuck = [p.name for p, _ in got if not unclaim(p, times.get(p))]
        if stuck:       # short enough that the names survive a log line's cut
            return 0, f"{str(e)[:200]}; left in read/: {', '.join(stuck)}"
        return 0, str(e)
    return len(got), None


def language():
    """The UI language of the config. Read through the pool wall's cached config, so the inbox hook (which also asks
    for the session's pool) reads the file once. English when there is no config or it does not load."""
    try:
        cfg = config_mod.pool_config_cached()
        return cfg.ui["language"] if cfg is not None else i18n.DEFAULT
    except Exception:       # a broken config must not cost the agent its messages: English then
        return i18n.DEFAULT


def read_wall(cfg, sname):
    """Refusal text when the caller may not read a mailbox of session `sname`, else None. Content never crosses a pool
    (a pool's `sees` widens names, not mailboxes): an agent reads its own pool's mailboxes only. A human in a plain
    terminal reads any mailbox it names (per recipient)."""
    who = pools_mod.caller(cfg)
    if who.kind == "human":
        return None
    return pools_mod.caller_crossing(cfg, who, who.session, sname, "hk inbox read")


def read(who=None, peek=False, as_json=False):
    sname, agent = me(who)
    if who:         # `--as` names a mailbox: an agent may not name another pool's
        cfg = pool_config()
        why = cfg and read_wall(cfg, sname)
        if why:
            raise Refused(why)
    msgs = [m for _, m in pending(sname, agent)] if peek else take(sname, agent)[0]
    if as_json:
        print(json.dumps(msgs, ensure_ascii=False, indent=2))
    elif msgs:
        print(render(msgs, language()))
    else:
        print(f"no messages for {sname}/{agent}")
    return 0


def listing(as_json=False):
    """The mailboxes with their counts (never a message body). Behind a pool wall an agent lists the mailboxes of the
    pools it sees, a human all of them, grouped by pool; the one line that says how many were left out comes last."""
    rows, cfg, hidden, who = [], pool_config(), 0, None
    base = root()
    dirs = mailboxes(cfg)
    if cfg is not None:
        who = pools_mod.caller(cfg)
        dirs, hidden = pools_mod.visible(cfg, who, dirs, lambda d: pools_mod.pool_of(cfg, d.parent.name))
    for d in dirs:
        unread, bad = scan(d)
        oldest = unread[0][1].get("at") if unread else None
        done = len(list((d / "read").glob("*.json"))) if (d / "read").is_dir() else 0
        rows.append({"mailbox": f"{d.parent.name}/{d.name}", "unread": len(unread), "oldest_unread": oldest,
                     "read": done, "unreadable": bad})
    if as_json:
        print(json.dumps(rows, indent=2))
        if hidden:          # the list keeps its shape: the count goes to stderr, stdout stays valid JSON
            print(pools_mod.hidden_line(hidden, "mailbox"), file=sys.stderr)
        return 0
    if not rows:
        print(f"no mailboxes in {line(base)}")
        groups = []
    elif cfg is None:
        groups = [(None, rows)]
    else:
        groups = pools_mod.groups(cfg, who, rows, lambda r: pools_mod.pool_of(cfg, r["mailbox"].partition("/")[0]))
    for heading, group in groups:
        if heading:
            print(heading)
        for r in group:
            oldest = f"  oldest {line(r['oldest_unread'])}" if r["oldest_unread"] else ""
            bad = f"   {r['unreadable']} unreadable" if r["unreadable"] else ""
            print(f"{line(r['mailbox']):32} {r['unread']:4} unread{oldest}   {r['read']} read{bad}")
    if hidden:
        print(pools_mod.hidden_line(hidden, "mailbox"))
    return 0


def interactive(event):
    """False when the hook runs in a non-interactive `claude -p` started inside the pane: its hooks run with
    CLAUDE_CODE_ENTRYPOINT=sdk-cli (an interactive session: cli; measured on Claude Code 2.1.303, where such a run
    leaves no session record), or its own session record (`<profile>/sessions/<pid>.json`) says so. That run would
    take the pane agent's messages. Only cli (or no entrypoint at all) counts as interactive; then unknown: True."""
    if os.environ.get("CLAUDE_CODE_ENTRYPOINT", "cli") != "cli":
        return False
    sid = event.get("session_id") if isinstance(event, dict) else None
    cdir = Path(os.environ.get("CLAUDE_CONFIG_DIR") or config_mod.home() / ".claude") / "sessions"
    if not sid or not cdir.is_dir():
        return True
    for p in cdir.glob("*.json"):
        try:
            d = json.loads(p.read_text())
        except (OSError, ValueError):
            continue
        if isinstance(d, dict) and d.get("sessionId") == sid:
            return d.get("kind", "interactive") == "interactive"
    return True


def hook(stdin=sys.stdin):
    """Claude Code UserPromptSubmit hook: unread messages go into the agent's context with its prompt. Never fails
    the prompt: any error prints nothing and exits 0."""
    try:
        try:
            event = json.loads(stdin.read() or "null")
        except ValueError:
            event = None
        here = whoami()
        if here is None or not interactive(event):
            return 0
        lang = language()
        msgs, left, big = take(*here, limit=HOOK_MAX, lang=lang)
        if not msgs and not big:
            return 0
        text = render(msgs, lang, more=left, too_big=big)
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "UserPromptSubmit", "additionalContext": text}},
                         ensure_ascii=False))
    except Exception as e:      # noqa: BLE001 — a hook error must not block the agent's prompt
        print(f"hk inbox hook: {e}", file=sys.stderr)
    return 0
