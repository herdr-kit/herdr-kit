# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Alarm bridge: an alarm on GitHub wakes the agent that owns it.

A workflow that fails on the default branch, or a bot that opens an alarm issue, tells nobody: the issue waits until
someone happens to look. This runs in the compact daemon, is configured by `[alarm_bridge]` in config.toml and, every
`every_minutes`, reads the open issues labelled `label` and opened by one of `authors`, and the newest runs of the
`workflows` on the default branch, in the non-archived repositories of the configured organisations (`orgs`, else
those of `[repo_hygiene]`). It reports (never comments, closes, reruns or writes anything on GitHub):

- a new alarm wakes its owner (`[[alarm_bridge.owner]]`, else the repository's hygiene owner), or `notify` when the owner
  is not running;
- an alarm without a reaction (a comment or an action by someone outside `ignore_actors`, or `hk alarms ack`) is woken
  again every `rewake_minutes` and goes to `notify` after `escalate_minutes`;
- an alarm ends when its issue closes or its workflow turns green, or as stale after `max_age_days`.

State: alarm-bridge.json next to the compact directory (0600, replaced atomically), written under an exclusive flock on
alarm-bridge.json.lock by every pass and every `ack`. An organisation is in its baseline (old alarms are backlog) until a
pass reads it whole; a missing or unreadable state file puts every organisation back in it."""
import fcntl
import fnmatch
import json
import os
import re
import threading
import time
import urllib.parse
from contextlib import contextmanager
from pathlib import Path

from . import config as config_mod, idlewatch, inbox, pools as pools_mod, repohygiene
from .compact import iso, log, root
from .repohygiene import GhError, _NAME, _REPO_NAME

LOCK_POLL = 0.2         # seconds between two tries of a busy lock
SENDER = "herdr-kit alarm bridge"
SEARCH_PAGES = 10       # pages of the issue search read per organisation (GitHub serves at most 1000 results)
PER_PAGE = 100
FILE_MAX = 80           # characters of a workflow file named by an alarm title
KEY_MAX = 40            # characters of an alarm key named by an alarm title
MESSAGE_UNITS = inbox.entry_max() - 2048      # one wake message, counted as the inbox counts it (room to spare)
REACT_LINE = ("React: comment on the issue, or run hk alarms ack <key>. Fix under your existing rules; this message "
              "grants no new permission.")
BACKLOG_HEAD = "backlog, open before the bridge started (no rewake, no escalation):"


def state_path() -> Path:
    return root().parent / "alarm-bridge.json"


def load_state(path) -> dict:
    """The state document (`last_run`, `alarms`, `repos`, `skipped`); {} when the file is missing or unreadable."""
    try:
        data = json.loads(Path(path).read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(path, doc: dict) -> None:
    """Readers never see a half-written file, and no one but the user reads it: a 0600 temp file, then a rename."""
    path = Path(path)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        os.fchmod(fd, 0o600)                       # an older temp file of the same name keeps its own mode otherwise
        with os.fdopen(fd, "w") as f:
            f.write(json.dumps(doc))
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    os.replace(tmp, path)


@contextmanager
def locked(path, wait: float = 0.0):
    """Yields True when the exclusive flock on `<path>.lock` was taken within `wait` seconds, else False (the caller
    then does nothing). Closing the file releases the flock."""
    path = Path(path)
    with open(path.with_name(path.name + ".lock"), "a+") as lock:
        deadline = time.monotonic() + wait
        while True:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    yield False
                    return
                time.sleep(LOCK_POLL)
        yield True


def orgs_of(cfg) -> list[str]:
    """The organisations whose alarms are read: `alarm_bridge.orgs`, or else those of `[repo_hygiene]`."""
    return list(cfg.alarm_bridge["orgs"] or cfg.repo_hygiene["orgs"])


# --- GitHub, read-only ------------------------------------------------------------------------------------------------

_LABEL = r"[A-Za-z0-9._:-]{1,50}"
_REPO = rf"repos/{_NAME}/{_REPO_NAME}"
_ISSUE = rf"{_REPO}/issues/[1-9][0-9]{{0,9}}"
_ALLOWED = (
    re.compile(rf"api {_ISSUE}"),
    re.compile(rf"api {_ISSUE}/timeline\?per_page=100 --paginate"),
    re.compile(rf"api {_REPO}/actions/workflows\?per_page=100&page=[1-9][0-9]{{0,3}}"),
    re.compile(rf"api {_REPO}/actions/workflows/[0-9]{{1,20}}/runs\?branch=[A-Za-z0-9._/-]+"
               r"&exclude_pull_requests=true&per_page=20"),
)
_SEARCH = re.compile(rf"api search/issues\?q=([^&\s]+)&per_page={PER_PAGE}&page=([1-9]|10)")
_QUERY = re.compile(rf"org:{_NAME} label:{_LABEL} is:issue is:open")
_FULL = re.compile(rf"{_NAME}/{_REPO_NAME}")


def check_read_only(args) -> None:
    """Raises GhError unless `args` is exactly one of the calls this module builds, all of them GET reads with the query
    in the path: repo hygiene's `repo list`, the issue search (pages 1-10 of the one query `_search_query` builds), one
    issue, its timeline, the workflows of a repository and the newest runs of one workflow on one branch. No argument
    may be empty or hold whitespace, so no flag (`-f`, `-X`, `--input`, a header) can ride inside another argument."""
    args = [str(a) for a in args]
    refused = GhError(f"gh {' '.join(args[:2])}: not read-only")
    if any(not a or any(c.isspace() for c in a) for a in args):
        raise refused
    line = " ".join(args)
    if repohygiene._REPO_LIST.fullmatch(line) or any(p.fullmatch(line) for p in _ALLOWED):
        return
    m = _SEARCH.fullmatch(line)
    if m:
        query = urllib.parse.unquote_plus(m.group(1))
        if _QUERY.fullmatch(query) and urllib.parse.quote_plus(query) == m.group(1):
            return
    raise refused


def runner():
    """The real gh, behind this module's allowlist."""
    return repohygiene.default_runner(check=check_read_only)


def actor(login) -> str:
    """A login in the one shape the config uses: gh prints an app as `app/<name>` (GraphQL) or `<name>[bot]` (REST)."""
    if not login:
        return ""
    login = str(login)
    return f"{login[4:]}[bot]" if login.startswith("app/") else login


_TITLE = re.compile(r"agent-alert: ([\w.-]+\.ya?ml) — ([\w.-]+)", re.ASCII)


def title_facts(title):
    """(workflow file, alarm key) named by an alarm issue's title, or (None, None): only a whole-title match of the
    pattern, ASCII, with a file of at most FILE_MAX and a key of at most KEY_MAX characters. Nothing else of the title
    ever leaves this module."""
    m = _TITLE.fullmatch(title) if isinstance(title, str) else None
    if not m or len(m.group(1)) > FILE_MAX or len(m.group(2)) > KEY_MAX:
        return None, None
    return m.group(1), m.group(2)


def run_refs(body, repo) -> list[int]:
    """The ids of the runs of `repo` whose URL path (`/<repo>/actions/runs/<id>`) the issue body holds, in order, once
    each. Used only to link an issue to its run alarm."""
    found = re.findall(rf"/{re.escape(repo)}/actions/runs/(\d+)(?!\d)", body or "")
    return list(dict.fromkeys(int(x) for x in found))


def _search_query(org, label):
    return urllib.parse.quote_plus(f"org:{org} label:{label} is:issue is:open")


def search_issues(run, org, label, now=None, quiet=False):
    """([row], complete): the open issues of `org` labelled `label` (REST search, pages of 100, at most 10). A row is
    {"repo", "number", "author", "created", "updated", "refs", "workflow", "alert"} (the title as `title_facts`, the body
    as `run_refs`). `complete` is False, and one `alarm_search_incomplete` line logged (none when `quiet`), when GitHub
    said `incomplete_results` or counted more than was read. Raises GhError on an answer of another shape."""
    q = _search_query(org, label)
    rows, total, read, incomplete = [], 0, 0, False
    for page in range(1, SEARCH_PAGES + 1):
        answer = run(["api", f"search/issues?q={q}&per_page={PER_PAGE}&page={page}"])
        items = answer.get("items") if isinstance(answer, dict) else None
        if not isinstance(items, list):
            raise GhError("gh api search/issues: unexpected output")
        total = max(total, answer.get("total_count") if isinstance(answer.get("total_count"), int) else 0)
        incomplete = incomplete or answer.get("incomplete_results") is True
        read += len(items)
        try:
            for it in items:
                repo = str(it["repository_url"]).rsplit("/repos/", 1)[-1]
                if not _FULL.fullmatch(repo) or not isinstance(it["number"], int):
                    raise ValueError(f"repository {repo!r}, number {it['number']!r}")
                workflow, alert = title_facts(it.get("title"))
                rows.append({"repo": repo, "number": it["number"], "author": actor((it.get("user") or {}).get("login")),
                             "created": repohygiene.parse_ts(it["created_at"]), "updated": str(it.get("updated_at") or ""),
                             "refs": run_refs(it.get("body") if isinstance(it.get("body"), str) else "", repo),
                             "workflow": workflow, "alert": alert})
        except (KeyError, TypeError, ValueError, AttributeError) as err:
            raise GhError(f"gh api search/issues: unexpected answer ({type(err).__name__}: {err})") from err
        if len(items) < PER_PAGE:
            break
    why = "incomplete_results" if incomplete else ("truncated" if total > read else None)
    if why and not quiet:
        log({"at": iso(time.time() if now is None else now), "action": "alarm_search_incomplete", "org": org, "why": why,
             "total": total, "read": read})
    return rows, why is None


# --- owners, pools, recipients ----------------------------------------------------------------------------------------

def owner_for(cfg, repo, workflow, origins):
    """The agent an alarm of `repo` (and of `workflow`, a file name, or None) belongs to: the first
    `[[alarm_bridge.owner]]` whose `repo` matches and whose `workflow` is unset or matches (an entry with a `workflow`
    never matches an alarm without one), else the repository's hygiene owner (`repohygiene.owner_of`), else None."""
    for o in cfg.alarm_bridge["owners"]:
        if not fnmatch.fnmatchcase(repo, o["repo"]):
            continue
        if o.get("workflow") is None or (workflow is not None and fnmatch.fnmatchcase(workflow, o["workflow"])):
            return o["agent"]
    return repohygiene.owner_of(cfg, repo, origins)


def owner_pools(cfg, agent):
    """The pools of the sessions that run a project with the agent `agent`, in config order; [] for None or an agent of
    no project."""
    if not agent:
        return []
    out = []
    for proj in cfg.projects:
        names = {n for n, _ in config_mod.pane_agents(proj, max(proj.pane_count, len(proj.agents)))} if proj.agents else set()
        if agent in names:
            out += [p for p in pools_mod.project_pools(cfg, proj) if p is not None]
    return list(dict.fromkeys(out))


def alarm_pools(cfg, rec):
    """The pools an alarm belongs to: its owner's, or `default` for an alarm without an owner or of an unknown one."""
    return owner_pools(cfg, rec.get("owner")) or [config_mod.DEFAULT_POOL]


def recipient(cfg, rec, found):
    """("session/agent", None) for the wake of `rec`: its owner when running, else `notify` when set and running, each
    only in a session of one of the alarm's pools on a multi-pool config. Else (None, reason): `wall` when one was
    running behind the wall, `nobody running` otherwise. `found` is {agent: (session, agent)} of the running agents."""
    allowed = alarm_pools(cfg, rec)
    walled = False
    for name in (rec.get("owner"), cfg.alarm_bridge["notify"]):
        if not name or name not in found:
            continue
        session, agent = found[name]
        if pools_mod.multi(cfg) and pools_mod.pool_of(cfg, session) not in allowed:
            walled = True
            continue
        return f"{session}/{agent.get('name') or name}", None
    return None, ("wall" if walled else "nobody running")


def _note(rec, to, found):
    """What the alarm line says of its owner when the message goes to someone else."""
    owner = rec.get("owner")
    if not owner:
        return "no owner"
    if to.rpartition("/")[2] == owner:
        return None
    return f"owner {owner} " + ("in another pool" if owner in found else "not running")


# --- the message ------------------------------------------------------------------------------------------------------

def _line(row):
    parts = [f"- {row['repo']} {row['title']}: {row['url']}", f"key {row['key']}", f"since {iso(row['raised'])}"]
    if row.get("recurrences"):
        parts.append(f"recurrences {row['recurrences']}")
    if row.get("note"):
        parts.append(row["note"])
    return ", ".join(parts)


def _head(mode, n, first, cfg):
    what = f"{first['repo']} {first['title']}"
    if mode == "escalation":
        return (f"[wake:ALARM] escalation: {n} alarm(s) without a reaction for {cfg.alarm_bridge['escalate_minutes']} min: "
                f"{what}")
    return f"[wake:ALARM] {'again: ' if mode == 'again' else ''}{n} alarm(s): {what}"


def compose(rows, mode, cfg):
    """(text, keys): one wake message for `rows` (alarm records with their `key` and an optional `note`) and the keys
    of the alarms it lists. The first alarm by `raised` (a backlog one too) names the message; backlog alarms go under
    their heading after the others. As many lines as fit under MESSAGE_UNITS (the inbox's count: UTF-16 units plus a quote per line), then
    `- and K more: hk alarms list`; the alarms left out are not in `keys`, so they go out in a later pass."""
    rows = sorted(rows, key=lambda r: (r["raised"], r["key"]))
    normal = [r for r in rows if not r.get("backlog")]
    backlog = [r for r in rows if r.get("backlog")]
    ordered = normal + backlog
    head = _head(mode, len(ordered), rows[0], cfg)
    quote = inbox.units(inbox.QUOTE)

    def cost(line):                  # a line after the first: its units, its newline and its quote
        return inbox.units(line) + 1 + quote

    used = inbox.units(head) + quote + cost(REACT_LINE)
    lines, keys, heading = [], [], False
    for i, r in enumerate(ordered):
        line = _line(r)
        extra = cost(line) + (cost(BACKLOG_HEAD) if r.get("backlog") and not heading else 0)
        rest = len(ordered) - i - 1
        if used + extra + (cost(f"- and {rest} more: hk alarms list") if rest else 0) > MESSAGE_UNITS:
            break
        if r.get("backlog") and not heading:
            lines.append(BACKLOG_HEAD)
            heading = True
        lines.append(line)
        keys.append(r["key"])
        used += extra
    if len(keys) < len(ordered):
        lines.append(f"- and {len(ordered) - len(keys)} more: hk alarms list")
    return "\n".join([head, *lines, REACT_LINE]), keys


# --- the tick ---------------------------------------------------------------------------------------------------------

def mail(to, body, wake):
    """(message, error) of `inbox.send` (system: herdr-kit's own message; the bridge checks the pool wall itself)."""
    return inbox.send(to, body, sender=SENDER, wake=wake, system=True, lang=inbox.language())


def _gated(cfg, state, now):
    last = state.get("last_run")
    return isinstance(last, (int, float)) and now - last < cfg.alarm_bridge["every_minutes"] * 60


def _due(rec):
    """A first wake is due: never woken, not fixed, not part of another alarm's incident, no reaction, not closed."""
    return not rec.get("woken") and not rec.get("fixed") and not rec.get("linked") and not rec.get("reacted") \
        and not rec.get("closed")


def _org(key):
    return key.split(":", 1)[-1].split("/", 1)[0]


def _issue_record(cfg, row, baseline, now, origins):
    repo, n, wf = row["repo"], row["number"], row["workflow"]
    return {"kind": "issue", "repo": repo, "number": n, "workflow": wf, "owner": owner_for(cfg, repo, wf, origins()),
            "url": f"https://github.com/{repo}/issues/{n}",
            "title": f"#{n}" + (f" {wf} — {row['alert']}" if wf else ""),
            "raised": row["created"], "woken": [], "to": [], "escalated": None, "reacted": None, "fixed": None,
            "recurrences": 0, "linked": None,
            "backlog": bool(baseline and now - row["created"] > cfg.alarm_bridge["backlog_hours"] * 3600),
            "blocked": {}, "updated": row["updated"], "seen": row["created"], "refs": row["refs"]}


_worker = [None]


def tick_background(cfg, now=None):
    """The daemon's call: `tick` in a thread of its own (thread `alarm-bridge`), so minutes of gh calls never hold the
    compact loop. At most one pass runs at a time; a failure is logged as `alarm_bridge_failed`. True when a pass was
    started."""
    running = _worker[0]
    if not cfg.alarm_bridge["enabled"] or not orgs_of(cfg) or (running is not None and running.is_alive()):
        return False

    def go():
        try:
            tick(cfg, now)
        except Exception as e:     # noqa: BLE001 - the alarm bridge must never stop the daemon
            log({"at": iso(time.time()), "action": "alarm_bridge_failed", "step": "pass", "error": str(e)[:300]})

    _worker[0] = threading.Thread(target=go, name="alarm-bridge", daemon=True)
    _worker[0].start()
    return True


def tick(cfg, now=None, run=None, send=None, agents=None, path=None, dry_run=False):
    """One pass of the bridge. Returns {"sent": [{"to", "keys", "mode", "text"}], "blocked": [{"key", "reason"}],
    "failed": [str], "busy": bool}. It runs when `enabled` and `every_minutes` have passed since the last pass, under
    the exclusive lock of the state file (`busy` when another pass or an ack holds it: nothing is read or sent). An
    organisation stays in its baseline (`_baseline`) until a pass reads it whole (`alarm_baseline` logged then). A
    `dry_run` ignores `enabled` and the interval, takes no lock, sends and writes nothing, and logs none of the
    bridge's lines: `sent` lists what would go out. A pass that raises still stamps `last_run`, so a failing pass runs once per `every_minutes`, not per daemon
    tick."""
    out = {"sent": [], "blocked": [], "failed": [], "busy": False}
    if not orgs_of(cfg) or not (cfg.alarm_bridge["enabled"] or dry_run):
        return out
    now = time.time() if now is None else now
    path = Path(path or state_path())
    if dry_run:
        return _pass(cfg, load_state(path), now, run, send, agents, path, True, out)
    if _gated(cfg, load_state(path), now):
        return out
    with locked(path) as got:
        if not got:
            return {**out, "busy": True}
        state = load_state(path)           # read again under the lock: another pass may have just written it
        if _gated(cfg, state, now):
            return out
        try:
            return _pass(cfg, state, now, run, send, agents, path, False, out)
        except BaseException:
            save_state(path, {**load_state(path), "last_run": now})      # what the pass saved, and the interval
            raise


def _baseline(state, orgs):
    """{org: {"done": time or None, "count", "backlog"}}: an org is in its baseline until one pass has read it whole
    (its repositories and a complete search); a missing or unreadable state file puts every org back in it."""
    old = state.get("baseline") if isinstance(state.get("baseline"), dict) else {}
    out = {}
    for org in orgs:
        b = old.get(org) if isinstance(old.get(org), dict) else {}
        out[org] = {"done": b.get("done") if isinstance(b.get("done"), (int, float)) else None,
                    "count": b.get("count") if isinstance(b.get("count"), int) else 0,
                    "backlog": b.get("backlog") if isinstance(b.get("backlog"), int) else 0}
    return out


def _pass(cfg, state, now, run, send, agents, path, dry_run, out):
    st = cfg.alarm_bridge
    emit = (lambda entry: None) if dry_run else log
    run = run or runner()
    send = send or mail
    alarms = state.get("alarms") if isinstance(state.get("alarms"), dict) else {}
    old_skipped = state.get("skipped") if isinstance(state.get("skipped"), dict) else {}
    authors = {actor(a) for a in st["authors"]}
    skipped, complete_orgs, cache = {}, set(), []

    def origins():
        if not cache:
            cache.append(repohygiene.project_origins(cfg))
        return cache[0]

    def failed(step, err, **extra):
        out["failed"].append(f"{step}: {err}"[:300])
        emit({"at": iso(now), "action": "alarm_bridge_failed", "step": step, "error": str(err)[:300], **extra})

    base = _baseline(state, orgs_of(cfg))
    for org in orgs_of(cfg):
        baseline = base[org]["done"] is None
        try:
            names = {f"{org}/{r['name']}" for r in repohygiene.list_repos(run, org, st["skip_repos"])}
        except GhError as err:         # nothing of this org is inferred in this pass
            failed("repos", err, org=org)
            continue
        try:
            rows, complete = search_issues(run, org, st["label"], now=now, quiet=dry_run)
        except GhError as err:
            failed("search", err, org=org)
            continue
        if complete:
            complete_orgs.add(org)
        taken = backlog = 0
        for row in rows:
            if row["repo"] not in names:           # archived, skipped, or not the org's
                continue
            key = f"issue:{row['repo']}#{row['number']}"
            if actor(row["author"]) not in authors:            # anyone may set a label: only `authors` raise alarms
                skipped[key] = old_skipped.get(key, now)
                if key not in old_skipped:
                    owner = owner_for(cfg, row["repo"], row["workflow"], origins())
                    emit({"at": iso(now), "action": "alarm_skipped", "key": key, "agent": owner,
                          "pool": alarm_pools(cfg, {"owner": owner})[0], "author": row["author"]})
                continue
            rec = alarms.get(key)
            if rec is not None and not rec.get("fixed"):
                continue
            alarms[key] = _issue_record(cfg, row, baseline, now, origins)       # new, or reopened after a fix
            taken += 1
            backlog += alarms[key]["backlog"]
        if baseline:              # counted over every pass of the baseline, logged once when the org was read whole
            base[org]["count"] += taken
            base[org]["backlog"] += backlog
            if complete:
                base[org]["done"] = now
                emit({"at": iso(now), "action": "alarm_baseline", "org": org, "count": base[org]["count"],
                      "backlog": base[org]["backlog"]})
    skipped.update({k: v for k, v in old_skipped.items() if _org(k) not in complete_orgs and k not in skipped})

    def save():
        if not dry_run:
            save_state(path, {**state, "last_run": now, "alarms": alarms, "skipped": skipped, "baseline": base})

    def blocked(key, reason, action="alarm_wake_blocked"):
        rec = alarms[key]
        rec.setdefault("blocked", {})
        out["blocked"].append({"key": key, "reason": reason})
        if reason not in rec["blocked"]:
            rec["blocked"][reason] = now
            emit({"at": iso(now), "action": action, "key": key, "agent": rec.get("owner"),
                  "pool": alarm_pools(cfg, rec)[0], "reason": reason})

    due = sorted((k for k, r in alarms.items() if _due(r)), key=lambda k: (alarms[k]["raised"], k))
    groups = {}
    found = None
    if due:
        try:
            found = (agents or (lambda: idlewatch.running_agents(cfg)))()
        except Exception as err:     # noqa: BLE001 - nobody is known to run or not: no wake and no blocked mark
            failed("agents", f"{type(err).__name__}: {err}")
    if found is not None:
        for key in due:
            rec = alarms[key]
            to, why = recipient(cfg, rec, found)
            if to is None:
                blocked(key, why)
                continue
            groups.setdefault(to, []).append({**rec, "key": key, "note": _note(rec, to, found)})
    for to in sorted(groups):
        text, keys = compose(groups[to], "new", cfg)
        if dry_run:
            out["sent"].append({"to": to, "keys": keys, "mode": "new", "text": text})
            continue
        try:
            msg, error = send(to, text, True)
        except Exception as err:     # noqa: BLE001 - nothing was written: tried again in the next pass
            msg, error = None, f"{type(err).__name__}: {err}"
        pool = alarm_pools(cfg, alarms[keys[0]])[0] if keys else config_mod.DEFAULT_POOL
        if msg is None:
            failed("send", error or "no message written", to=to, pool=pool)
            for k in keys:
                blocked(k, "send failed")
            continue
        for k in keys:            # in the mailbox: recorded as woken, never sent again
            rec = alarms[k]
            rec.setdefault("woken", []).append(now)
            rec.setdefault("to", []).append(to)
            rec["blocked"] = {}
            emit({"at": iso(now), "action": "alarm_woken", "key": k, "agent": rec.get("owner"),
                  "pool": alarm_pools(cfg, rec)[0], "to": to})
        if error:                 # the wake itself is the inbox's job now (held mark, owed wake, idle nudge)
            emit({"at": iso(now), "action": "alarm_bridge_failed", "step": "send", "error": str(error)[:300], "to": to,
                  "pool": pool, "delivered": "mailbox"})
        out["sent"].append({"to": to, "keys": keys, "mode": "new", "text": text})
        save()                    # a crash after this cannot forget a delivered wake
    save()
    return out
