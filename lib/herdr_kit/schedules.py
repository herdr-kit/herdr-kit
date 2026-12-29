# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Scheduled workflows: the cron lines of a workflow file, when GitHub last owed a run, and the reads that say what
ran.

GitHub reads cron expressions in UTC. Every read goes through the bridge's read-only list (`alarmbridge._ALLOWED`); an
answer of another shape is GhError. `read` is the alarm bridge's third source; its records live in the bridge's state.
"""
from __future__ import annotations

import base64
import fnmatch
import re
import time
from datetime import datetime, timedelta, timezone

from . import alarmbridge, config, repohygiene
from .repohygiene import GhError

_HEADER = re.compile(r"(\s*)(?:-\s+)?schedule\s*:\s*(?:#.*)?$")
# the unquoted value is greedy and stripped later: a lazy value before optional spaces costs the square of the line
_CRON = re.compile(r"""\s*(?:-\s+)?cron\s*:\s*(?:"([^"]*)"\s*(?:#.*)?$|'([^']*)'\s*(?:#.*)?$|([^#]*))""")
_KEY = re.compile(r"\s*(?:-\s+)?([A-Za-z_][\w-]*)\s*:")
_CRON_KEY = re.compile(r"\s*(?:-\s+)?cron\s*:")
# the flow style, on one line: `schedule: [{cron: '...'}]`
_FLOW = re.compile(r"\bschedule\s*:\s*\[")
_QUOTED = re.compile(r""""[^"]*"|'[^']*'""")
_FLOW_CRON = re.compile(r"""\bcron\s*:\s*(?:"([^"]*)"|'([^']*)')""")
_FLOW_KEY = re.compile(r"\b([A-Za-z_][\w-]*)\s*:")
_COMMENT = re.compile(r"(?<!\S)#")
_YAML = re.compile(alarmbridge._YAML)
_SHA = re.compile(r"[0-9a-f]{40}")
REASONS = config.SCHEDULE_REASONS
SKIPPED_STREAK = 2          # runs that must skip the main job (or be skipped whole) before it is an alarm
DISPATCH_LEAD = 300         # seconds a run may start before its cron fire and still be that fire's run
MAX_LINE = 1000             # characters; a longer line of a workflow file is not a cron line and is not looked at
MAX_FILE = 512 * 1024       # bytes; a larger workflow file is not read

_MONTHS = {n: i for i, n in enumerate("JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split(), 1)}
_DAYS = {n: i for i, n in enumerate("SUN MON TUE WED THU FRI SAT".split())}
SEARCH_DAYS = 370
READ_BUDGET = 20            # seconds of one pass the read may take; the next passes do the rest (`hk alarms ack` waits 30 s)


def _blocks(lines: list[str]) -> list[list[str]]:
    """The lines under every `schedule:` key, each line looked at once. A text without one is its own block."""
    out, i = [], 0
    while i < len(lines):
        head = _HEADER.match(lines[i])
        i += 1
        if not head:
            continue
        depth, block = len(head.group(1)), []
        while i < len(lines):
            body = lines[i].lstrip()
            if body and not body.startswith("#"):
                indent = len(lines[i]) - len(body)
                if indent < depth or (indent == depth and not body.startswith("-")):
                    break
                block.append(lines[i])
            i += 1
        out.append(block)
    return out or [lines]


def _uncommented(line: str) -> str:
    """The line without its comment: a `#` at its start or after a space, outside quotes."""
    comment = _COMMENT.search(_QUOTED.sub(lambda m: "_" * len(m[0]), line))
    return line[:comment.start()] if comment else line


def parse_crons(text: str) -> tuple[list[str], bool]:
    """(cron expressions, True when a `schedule` block holds a key other than `cron`)."""
    crons: list[str] = []
    other = False
    lines = [line for line in text.splitlines() if len(line) <= MAX_LINE]
    for line in map(_uncommented, lines):
        head = _FLOW.search(line)
        if not head:
            continue
        flow = line[head.end():]
        found = [next(g for g in m.groups() if g is not None).strip() for m in _FLOW_CRON.finditer(flow)]
        if found:
            crons += found
            other = other or any(m[1] != "cron" for m in _FLOW_KEY.finditer(_QUOTED.sub("", flow)))
    for block in _blocks(lines):
        found = [next(g for g in m.groups() if g is not None).strip() for m in map(_CRON.match, block) if m]
        if not found:
            continue
        crons += found
        other = other or any(m.group(1) != "cron" for m in map(_KEY.match, block) if m)
    return crons, other


def _value(token: str, names: dict[str, int]) -> int:
    if token.isdigit():
        return int(token)
    if token.upper() in names:
        return names[token.upper()]
    raise ValueError(f"cron value: {token!r}")


def _field(spec: str, lo: int, hi: int, names: dict[str, int]) -> set[int]:
    out: set[int] = set()
    for part in spec.split(","):
        base, slash, step = part.partition("/")
        if slash and (not step.isdigit() or int(step) == 0):
            raise ValueError(f"cron step: {part!r}")
        if base == "*":
            first, last = lo, hi
        elif "-" in base:
            first, last = (_value(v, names) for v in base.split("-", 1))
        else:
            first = _value(base, names)
            last = hi if slash else first
        if not lo <= first <= last <= hi:
            raise ValueError(f"cron range: {part!r}")
        out.update(range(first, last + 1, int(step) if slash else 1))
    return out


def last_fire(expr: str, at: float) -> float | None:
    """The latest UTC minute `<= at` the expression fires, within 370 days. ValueError on what it cannot read."""
    fields = expr.split()
    if len(fields) != 5:
        raise ValueError(f"cron expression: {expr!r}")
    minutes = sorted(_field(fields[0], 0, 59, {}), reverse=True)
    hours = sorted(_field(fields[1], 0, 23, {}), reverse=True)
    days = _field(fields[2], 1, 31, {})
    months = _field(fields[3], 1, 12, _MONTHS)
    weekdays = {d % 7 for d in _field(fields[4], 0, 7, _DAYS)}
    # cron: with both day fields restricted a day matches either one, otherwise both
    either = not fields[2].startswith("*") and not fields[4].startswith("*")
    now = datetime.fromtimestamp(at, timezone.utc)
    for back in range(SEARCH_DAYS + 1):
        day = now - timedelta(days=back)
        if day.month not in months:
            continue
        by_date, by_weekday = day.day in days, day.isoweekday() % 7 in weekdays
        if not (by_date or by_weekday if either else by_date and by_weekday):
            continue
        for hour in hours:
            for minute in minutes:
                fire = day.replace(hour=hour, minute=minute, second=0, microsecond=0)
                if fire <= now:
                    return fire.timestamp()
    return None


def _bad(what: str) -> GhError:
    return GhError(f"gh api {what}: unexpected answer")


def workflow_files(run, repo) -> dict[str, str]:
    """{file name: blob sha} of the YAML files in `.github/workflows` of the default branch; {} without the directory."""
    try:
        answer = run(["api", f"repos/{repo}/contents/.github/workflows"])
    except GhError as err:
        if "HTTP 404" in str(err):
            return {}
        raise
    if not isinstance(answer, list):
        raise _bad("contents")
    out = {}
    for item in answer:
        if not isinstance(item, dict) or not all(isinstance(item.get(k), str) for k in ("name", "sha", "type")):
            raise _bad("contents")
        if item["type"] != "file" or not _YAML.fullmatch(item["name"]):
            continue
        if not _SHA.fullmatch(item["sha"]):
            raise _bad("contents")
        out[item["name"]] = item["sha"]
    return out


def actions_on(run, repo) -> bool:
    """False when Actions are turned off for the repository: no run can come. True too when the account may not read the
    setting (it takes admin rights)."""
    try:
        answer = run(["api", f"repos/{repo}/actions/permissions"])
    except GhError as err:
        if "HTTP 403" in str(err) or "HTTP 404" in str(err):
            return True
        raise
    if not isinstance(answer, dict) or not isinstance(answer.get("enabled"), bool):
        raise _bad("actions/permissions")
    return answer["enabled"]


def blob_text(run, repo, sha) -> str:
    answer = run(["api", f"repos/{repo}/git/blobs/{sha}"])
    if not isinstance(answer, dict) or answer.get("encoding") != "base64" or not isinstance(answer.get("content"), str):
        raise _bad("git/blobs")
    try:
        raw = base64.b64decode(answer["content"])
    except ValueError as err:
        raise _bad("git/blobs") from err
    if len(raw) > MAX_FILE:
        raise GhError("gh api git/blobs: workflow file too large")
    return raw.decode("utf-8", errors="replace")


def workflow(run, repo, file) -> dict:
    """{"id", "state"} of the workflow of the file `file`."""
    answer = run(["api", f"repos/{repo}/actions/workflows/{file}"])
    try:
        wf_id = alarmbridge._id(answer["id"])
        state = answer["state"]
    except (KeyError, TypeError, ValueError) as err:
        raise _bad("actions/workflows") from err
    if not isinstance(state, str):
        raise _bad("actions/workflows")
    return {"id": wf_id, "state": state}


def scheduled_runs(run, repo, wf_id) -> list[dict]:
    """The newest 20 runs the schedule of the workflow `wf_id` started, in the shape of `alarmbridge.recent_runs`."""
    return alarmbridge.parse_runs(run(["api", f"repos/{repo}/actions/workflows/{wf_id}/runs?event=schedule&per_page=20"]))


def run_jobs(run, repo, run_id) -> list[dict]:
    """[{"name", "conclusion"}] of the jobs of the run; [] when it has more than one page of them (100): a main job could
    be on a page not read."""
    answer = run(["api", f"repos/{repo}/actions/runs/{run_id}/jobs?per_page=100"])
    jobs = answer.get("jobs") if isinstance(answer, dict) else None
    if not isinstance(jobs, list) or not all(isinstance(j, dict) and isinstance(j.get("name"), str) for j in jobs):
        raise _bad("actions/runs/jobs")
    if isinstance(answer.get("total_count"), int) and answer["total_count"] > len(jobs):
        return []
    return [{"name": j["name"],
             "conclusion": j["conclusion"] if isinstance(j.get("conclusion"), str) else None} for j in jobs]


# --- the three rules -------------------------------------------------------------------------------------------------

def skipped_reasons(cfg, repo) -> set[str]:
    """The reasons the `skip` entries leave out for the repository (an entry without `reasons`: all of them)."""
    out: set[str] = set()
    for entry in cfg.alarm_bridge["schedule"]["skip"]:
        if fnmatch.fnmatch(repo, entry["repo"]):
            out.update(entry.get("reasons") or REASONS)
    return out


def _job_entries(cfg, repo, file) -> list[dict]:
    return [e for e in cfg.alarm_bridge["schedule"]["jobs"]
            if fnmatch.fnmatch(repo, e["repo"]) and fnmatch.fnmatch(file, e["workflow"])]


def skipped_off(cfg, repo, file) -> bool:
    """True when an entry with `job = "-"` says this workflow is conditional on purpose."""
    return any(e["job"] == "-" for e in _job_entries(cfg, repo, file))


def _plain(name: str) -> str:
    return "".join(c for c in name.lower() if c.isalnum())


def main_jobs(cfg, repo, file, jobs) -> list[dict] | None:
    """The main jobs among `jobs`: those a `job` entry names, else those whose name holds the workflow's file name.
    None when the `skipped` reason is off for it or no job matches."""
    if skipped_off(cfg, repo, file):
        return None
    patterns = [e["job"] for e in _job_entries(cfg, repo, file)]
    if patterns:
        out = [j for j in jobs if any(fnmatch.fnmatch(j["name"], p) for p in patterns)]
    else:
        stem = _plain(file.rsplit(".", 1)[0])
        out = [j for j in jobs if stem and stem in _plain(j["name"])]
    return out or None


def _newest_first(runs) -> list[dict]:
    return sorted(runs, key=lambda r: (r["started"], r["id"]), reverse=True)


def _alarm(reason, runs, raised=None, **extra) -> dict:
    newest = runs[0] if runs else None
    return {"reason": reason, "run": newest, "run_ids": [r["id"] for r in runs],
            "raised": newest["updated"] if raised is None else raised, **extra}


def _missed_due(cfg, entry, now) -> float | None:
    """The last cron fire that is past its grace and not older than the cron lines themselves; None when there is none or
    the schedule cannot be read (an unknown key such as a time zone, or a line the parser does not understand)."""
    if entry["other_keys"] or not entry["crons"]:
        return None
    by = now - cfg.alarm_bridge["schedule"]["grace_hours"] * 3600
    try:
        fires = [last_fire(expr, by) for expr in entry["crons"]]
    except ValueError:
        return None
    due = max((f for f in fires if f is not None), default=None)
    return None if due is None or due < entry["since"] else due


def _unreadable(entry, now) -> str | None:
    """Why the schedule of a file with cron lines cannot be judged for `missed`, else None. The text never quotes the
    file."""
    if not entry["crons"]:
        return None
    if entry["other_keys"]:
        return "a schedule block holds a key other than cron: missed is not judged"
    try:
        for expr in entry["crons"]:
            last_fire(expr, now)
    except ValueError:
        return "a cron line cannot be read: missed is not judged"
    return None


def judge(cfg, repo, file, entry, state, runs, jobs_of, now, off=()) -> dict | None:
    """The alarm the scheduled runs `runs` of one workflow call for, as {"reason", "run", "run_ids", "raised"} (and
    "due" for `missed`), else None. `entry`: {"crons", "other_keys", "since"}; `state`: the workflow's state on GitHub;
    `jobs_of(run)`: the jobs of a run, read only when needed; `off`: reasons left out besides the `skip` entries."""
    if state == "disabled_manually":       # a person turned it off: nothing to tell
        return None
    off = set(off) | skipped_reasons(cfg, repo)
    done = [r for r in _newest_first(runs) if r["status"] == "completed"]
    if "red" not in off:
        streak = cfg.alarm_bridge["schedule"]["streak"]
        last = [r for r in done if r["conclusion"] == "success" or r["conclusion"] in alarmbridge.RED][:streak]
        if len(last) == streak and all(r["conclusion"] in alarmbridge.RED for r in last):
            return _alarm("red", last)
    if "missed" not in off and state in ("active", "disabled_inactivity"):
        if state == "disabled_inactivity":       # no run can come until it is enabled: only a later run ends it
            return _alarm("missed", [], raised=now, due=now)
        due = _missed_due(cfg, entry, now)
        # `created`, not `started`: a rerun of an old run moves `started`, and it is not the run of this fire
        if due is not None and not any(r["created"] >= due - DISPATCH_LEAD for r in runs):
            return _alarm("missed", [], raised=due + cfg.alarm_bridge["schedule"]["grace_hours"] * 3600, due=due)
    if "skipped" not in off and not skipped_off(cfg, repo, file):
        whole = done[:SKIPPED_STREAK]
        if len(whole) == SKIPPED_STREAK and all(r["conclusion"] == "skipped" for r in whole):
            return _alarm("skipped", whole)
        green = [r for r in done if r["conclusion"] == "success"][:SKIPPED_STREAK]
        if len(green) == SKIPPED_STREAK and all(_main_skipped(cfg, repo, file, jobs_of(r)) for r in green):
            return _alarm("skipped", green)
    return None


def _main_skipped(cfg, repo, file, jobs) -> bool:
    main = main_jobs(cfg, repo, file, jobs)
    return main is not None and all(j["conclusion"] == "skipped" for j in main)


def fixes(cfg, reason, alarm, runs, jobs_of) -> float | None:
    """When the alarm was fixed, from the runs of its workflow (scheduled and others on the default branch), else None.
    `missed`: a scheduled run since the missed fire. `red` and `skipped`: a successful scheduled or dispatched run
    started after the alarm's run, or a successful rerun, since then, of a run of the alarm (never its first attempt:
    after `skipped` turned `red` the alarm still holds the old green runs); for `skipped` its main job must have run."""
    if reason == "missed":
        since = alarm["due"] - DISPATCH_LEAD
        return min((r["created"] for r in runs if r["event"] == "schedule" and r["created"] >= since), default=None)
    good = [r for r in runs if r["status"] == "completed" and r["conclusion"] == "success"
            and (r["id"] in alarm["run_ids"] and r["attempt"] > 1 and r["updated"] > alarm["run_started"]
                 or r["event"] in ("schedule", "workflow_dispatch") and r["started"] > alarm["run_started"])]
    for r in sorted(good, key=lambda r: r["updated"]):
        if reason != "skipped" or not _main_skipped(cfg, alarm["repo"], alarm["workflow"], jobs_of(r)):
            return r["updated"]
    return None


# --- the source inside the bridge ------------------------------------------------------------------------------------

def switch_off(cfg, state, alarms, now, note) -> None:
    """The source is off: its alarms end (`alarm_dropped`, `source off`) and its state goes, so turning it on again
    starts with a baseline."""
    for key in [k for k, r in alarms.items() if r.get("kind") == "schedule"]:
        _end(cfg, alarms, key, "source off", now, note)
    state.pop("schedule", None)


def backing_off(state, now) -> bool:
    """GitHub's rate limit stopped the source and it is not to be read yet."""
    own = state.get("schedule") if isinstance(state.get("schedule"), dict) else {}
    until = own.get("backoff_until")
    return isinstance(until, (int, float)) and now < until


def back_off(state, now) -> int:
    """The source's own rate-limit backoff, so the other sources keep their pace: `alarmbridge.BACKOFF_FIRST`, twice as
    long as the last one when no clean read came between, at most `BACKOFF_MAX`. Returns the seconds."""
    if not isinstance(state.get("schedule"), dict):
        state["schedule"] = {}
    own = state["schedule"]
    last = own.get("backoff") if isinstance(own.get("backoff"), (int, float)) else 0
    seconds = min(alarmbridge.BACKOFF_MAX, max(alarmbridge.BACKOFF_FIRST, 2 * last))
    own["backoff"], own["backoff_until"] = seconds, now + seconds
    return int(seconds)


def read(cfg, state, alarms, run, listed, now, note, origins, force=False):
    """One read of the scheduled workflows of the listed repositories (`listed`: {org: {"org/repo": default branch}}),
    every `every_hours` (always and whole with `force`). A read takes at most `READ_BUDGET` seconds of a pass (at least
    one file): what it did not reach is `state["schedule"]["cycle"]` = {"repos": {repo: True, or the files done},
    "jobs": {...}} and the next passes go on from there; `at` moves when the whole read is done. Keeps `state["schedule"]` =
    {"at", "baseline": {org: time}, "files": {repo: {file: {"sha", "crons", "other_keys", "since"}}}, "owed": {repo:
    [file or "*"]}, "jobs": {"<run id>.<attempt>": [...]}} and opens, updates and ends the alarms. What the first read of
    an organisation finds is backlog; a repository ("*") or file it could not read is `owed` and stays backlog until it
    was read. A rate limit ends the read where it stands (what was read is kept) and is raised. Returns (the keys that
    could not be read, ["org/repo:file"] of the green workflows with several jobs and no recognised main job)."""
    own = state.get("schedule") if isinstance(state.get("schedule"), dict) else {}
    every = cfg.alarm_bridge["schedule"]["every_hours"] * 3600
    cycle = own.get("cycle") if isinstance(own.get("cycle"), dict) and not force else None
    recent = isinstance(own.get("at"), (int, float)) and now - own["at"] < every
    if not listed or (not force and (backing_off(state, now) or (cycle is None and recent))):
        return set(), []                 # no repository list: nothing to read, and the next pass tries again
    state["schedule"] = own
    for name in ("baseline", "files", "owed", "jobs"):
        if not isinstance(own.get(name), dict):
            own[name] = {}
    cycle = cycle or {}
    for name in ("repos", "jobs"):
        if not isinstance(cycle.get(name), dict):
            cycle[name] = {}
    end = None if force else time.monotonic() + READ_BUDGET
    pass_ = _Read(cfg, alarms, run, now, note, origins, own, state.get("repos") or {}, cycle, end)

    def pause():
        cycle["jobs"].update(pass_.jobs)
        own["cycle"] = cycle

    try:
        for org in sorted(listed):
            first = org not in own["baseline"]
            for repo, branch in sorted(listed[org].items()):
                if cycle["repos"].get(repo) is True:
                    continue
                if pass_.out_of_time() or not pass_.repo(repo, branch, first):
                    pause()
                    own.pop("backoff", None)
                    own.pop("backoff_until", None)
                    return pass_.unread, pass_.no_main
                cycle["repos"][repo] = True
            own["baseline"].setdefault(org, now)
    except alarmbridge._RateLimited:
        pause()
        raise
    own["jobs"], own["at"] = {**cycle["jobs"], **pass_.jobs}, now
    for name in ("cycle", "backoff", "backoff_until"):
        own.pop(name, None)
    return pass_.unread, pass_.no_main


def _end(cfg, alarms, key, reason, now, note) -> None:
    """The alarm of `key` is over: an open one is logged (`alarm_dropped`), an ended record just goes."""
    if alarmbridge._open(alarms[key]):
        alarmbridge.drop(alarms, key, reason, now, cfg=cfg, emit=note)
    else:
        alarmbridge._detach(alarms, key)
        alarms.pop(key, None)


def _entry(text, sha, old, first, now) -> dict:
    """What is kept of one workflow file. `since`, the moment its cron lines were first seen, moves only when they
    change; files found by the baseline read count from the start. GhError when a cron line is too long to be read: the
    schedule is unknown then, not absent."""
    if any(len(line) > MAX_LINE and _CRON_KEY.match(line) for line in text.splitlines()):
        raise GhError("workflow file: cron line too long")
    crons, other = parse_crons(text)
    since = old["since"] if old and old.get("crons") == crons else 0.0 if first and not old else now
    return {"sha": sha, "crons": crons, "other_keys": other, "since": since}


class _Read:
    """One read: what it needs, what it could not read and the jobs it has seen. `cycle` holds what earlier passes of
    this read did, `end` the `time.monotonic()` at which this pass stops (None: never)."""

    def __init__(self, cfg, alarms, run, now, note, origins, own, sources, cycle=None, end=None):
        self.cfg, self.alarms, self.run, self.now, self.note, self.origins = cfg, alarms, run, now, note, origins
        self.own, self.sources = own, sources
        self.cycle, self.end, self.did = cycle if cycle is not None else {"repos": {}, "jobs": {}}, end, False
        self.seen_jobs, self.jobs = {**own["jobs"], **self.cycle["jobs"]}, {}
        self.unread, self.no_main = set(), []

    def out_of_time(self) -> bool:
        """True when this pass has read a file and its budget is over."""
        return self.did and self.end is not None and time.monotonic() >= self.end

    def failed(self, step, err, repo, file=None):
        self.note({"at": alarmbridge.iso(self.now), "action": "alarm_bridge_failed", "step": step,
                   "error": str(err)[:300], "repo": repo, "workflow": file,
                   "pool": alarmbridge.repo_pool(self.cfg, repo, file, self.origins())})

    def repo(self, repo, branch, first) -> bool:
        """Reads the workflow files of one repository; `first`: its organisation is read for the first time. False when
        the pass ran out of time before the last file."""
        mine = [k for k, r in self.alarms.items() if r.get("kind") == "schedule" and r.get("repo") == repo]
        if skipped_reasons(self.cfg, repo) >= set(REASONS):
            for key in mine:
                _end(self.cfg, self.alarms, key, "skip entry", self.now, self.note)
            return True
        owed = set(self.own["owed"].get(repo) or [])
        first = first or "*" in owed
        known = self.own["files"].get(repo) or {}
        try:
            found = workflow_files(self.run, repo)
            if not found and (known or mine):     # a 404 also hides a repository that cannot be read: its root tells
                self.run(["api", f"repos/{repo}/contents"])
            off = bool(found) and not actions_on(self.run, repo)
        except GhError as err:
            self.failed("schedule files", err, repo)
            self.unread.update(mine)
            if first:
                self.own["owed"][repo] = sorted(owed | {"*"})
            return True
        if off:
            for key in mine:
                _end(self.cfg, self.alarms, key, "actions off", self.now, self.note)
            # marked like a workflow a person disabled: turned on again, no fire of the time it was off is expected
            self.own["files"][repo] = {f: {**e, "disabled": True} for f, e in known.items() if f in found}
            self._keep_owed(repo, set())
            return True
        entries = {}
        done = self.cycle["repos"].get(repo) if isinstance(self.cycle["repos"].get(repo), list) else []
        for file, sha in sorted(found.items()):
            key, old = f"schedule:{repo}:{file}", known.get(file)
            if file in done:
                if old:
                    entries[file] = old
                continue
            if self.out_of_time():
                self.own["files"][repo] = {**known, **entries}       # what this pass did not reach stays as it was
                self.cycle["repos"][repo] = done
                self._keep_owed(repo, owed & set(found))
                return False
            done.append(file)
            self.did = True
            backlog = first or file in owed
            try:
                entry = old if old and old.get("sha") == sha else \
                    _entry(blob_text(self.run, repo, sha), sha, old, backlog, self.now)
                if old and old.get("disabled"):
                    entry["disabled"] = True
                entries[file] = entry
                if entry["crons"]:
                    self.file(key, repo, branch, file, entry, backlog)
                elif key in self.alarms:
                    _end(self.cfg, self.alarms, key, "workflow gone", self.now, self.note)
                owed.discard(file)
            except GhError as err:
                self.failed("schedule", err, repo, file)
                self.unread.add(key)
                if backlog:
                    owed.add(file)
                if old:
                    entries.setdefault(file, old)
        for key in mine:
            if key in self.alarms and self.alarms[key]["workflow"] not in found:
                _end(self.cfg, self.alarms, key, "workflow gone", self.now, self.note)
        self.own["files"][repo] = entries
        self._keep_owed(repo, owed & set(found))
        return True

    def _keep_owed(self, repo, owed) -> None:
        if owed:
            self.own["owed"][repo] = sorted(owed)
        else:
            self.own["owed"].pop(repo, None)

    def jobs_of(self, repo):
        def read(r):
            seen = f"{r['id']}.{r['attempt']}"
            if seen not in self.jobs:
                self.jobs[seen] = self.seen_jobs[seen] if seen in self.seen_jobs else run_jobs(self.run, repo, r["id"])
            return self.jobs[seen]
        return read

    def file(self, key, repo, branch, file, entry, first):
        wf = workflow(self.run, repo, file)
        rec = self.alarms.get(key)
        if wf["state"] == "disabled_manually":      # a person turned it off
            entry["disabled"] = True
            if rec is not None:
                _end(self.cfg, self.alarms, key, "disabled", self.now, self.note)
            return
        if entry.pop("disabled", False):            # enabled again: no fire of the time it was off is expected
            entry["since"] = self.now
        off = skipped_reasons(self.cfg, repo)
        source = self.sources.get(repo) or {}       # a run source already alarms on its red runs
        if file in {w["file"] for w in source.get("workflows") or []}:
            off = off | {"red"}
        if rec is not None and alarmbridge._open(rec) and rec["reason"] in off:
            _end(self.cfg, self.alarms, key, "skip entry", self.now, self.note)
            rec = None
        if "missed" not in off:
            why = _unreadable(entry, self.now)
            if why:
                self.failed("schedule cron", why, repo, file)
        runs, jobs_of = scheduled_runs(self.run, repo, wf["id"]), self.jobs_of(repo)
        fixed = None
        if rec is not None and alarmbridge._open(rec):
            both = {r["id"]: r for r in runs}
            if alarmbridge._BRANCH.fullmatch(branch):          # a dispatch is not among the scheduled runs
                for r in alarmbridge.recent_runs(self.run, repo, wf["id"], branch):
                    both.setdefault(r["id"], r)
            fixed = fixes(self.cfg, rec["reason"], rec, list(both.values()), jobs_of)
        verdict = judge(self.cfg, repo, file, entry, wf["state"], runs, jobs_of, self.now, off=off)
        if alarmbridge._BRANCH.fullmatch(branch):          # a dispatch is not among the scheduled runs
            left = off
            while verdict is not None and verdict["reason"] != "missed" \
                    and (rec is None or not alarmbridge._open(rec) and not _held(rec, verdict)):
                probe = {"run_ids": verdict["run_ids"], "run_started": verdict["run"]["started"], "repo": repo,
                         "workflow": file}
                since = alarmbridge.recent_runs(self.run, repo, wf["id"], branch)
                if fixes(self.cfg, verdict["reason"], probe, since, jobs_of) is None:
                    break
                left = left | {verdict["reason"]}          # already fixed: another reason may still hold
                verdict = judge(self.cfg, repo, file, entry, wf["state"], runs, jobs_of, self.now, off=left)
        self.apply(key, repo, branch, file, verdict, fixed, first)
        if "skipped" not in off and not skipped_off(self.cfg, repo, file):
            green = next((r for r in _newest_first(runs)
                          if r["status"] == "completed" and r["conclusion"] == "success"), None)
            try:                                # the diagnosis holds back no verdict
                jobs = [] if green is None else jobs_of(green)      # one job: skipping it skips the whole run
            except GhError as err:
                self.failed("schedule jobs", err, repo, file)
                return
            if len(jobs) > 1 and main_jobs(self.cfg, repo, file, jobs) is None:
                self.no_main.append(f"{repo}:{file}")

    def apply(self, key, repo, branch, file, verdict, fixed, first):
        """The record of one workflow after this read: a fix, a recurrence (also under another reason: one incident,
        no new wake), a new alarm, or nothing."""
        rec = self.alarms.get(key)
        if rec is not None and rec.get("closed") == "stale":     # not reopened until it was fixed
            if verdict is None:
                _end(self.cfg, self.alarms, key, "stale", self.now, self.note)
            return
        if rec is not None and alarmbridge._open(rec):
            if fixed is not None and (verdict is None or not _after(verdict, fixed)):
                alarmbridge.mark_fixed(self.alarms, key, fixed, self.now,
                                       "run" if rec["reason"] == "missed" else "success", cfg=self.cfg, emit=self.note)
            elif verdict is not None:
                if verdict["reason"] != rec["reason"] or set(verdict["run_ids"]) - set(rec["run_ids"]):
                    rec["recurrences"] = rec.get("recurrences", 0) + 1
                    _point(rec, repo, file, verdict)
            return
        if verdict is None or (rec is not None and _held(rec, verdict)):
            return
        if rec is not None:
            alarmbridge._detach(self.alarms, key)
        rec = {"kind": "schedule", "repo": repo, "workflow": file, "branch": branch,
               "owner": alarmbridge.owner_for(self.cfg, repo, file, self.origins()), "raised": verdict["raised"],
               "opened": self.now, "woken": [], "to": [], "escalated": None, "reacted": None, "fixed": None,
               "recurrences": 0, "linked": None, "backlog": first, "blocked": {}, "run_ids": [], "refs": []}
        _point(rec, repo, file, verdict)
        self.alarms[key] = rec


def _point(rec, repo, file, verdict) -> None:
    """The record shows what the verdict found: its reason, its link and the runs it rests on."""
    run_ = verdict["run"]
    url = f"https://github.com/{repo}/actions/" + (f"runs/{run_['id']}" if run_ else f"workflows/{file}")
    rec.update(reason=verdict["reason"], title=f"{file} {verdict['reason']}", url=url, due=verdict.get("due"),
               run_id=run_["id"] if run_ else None, run_started=run_["started"] if run_ else verdict.get("due"))
    rec["run_ids"] = list(dict.fromkeys([*rec["run_ids"], *verdict["run_ids"]]))


def _after(verdict, fixed) -> bool:
    """Whether the verdict rests on something newer than the fix."""
    at = verdict["due"] if verdict["reason"] == "missed" else verdict["run"]["started"]
    return at > fixed


def _held(rec, verdict) -> bool:
    """Whether a fixed record already held what the verdict found, so it opens nothing again."""
    if verdict["reason"] == "missed":
        return rec.get("due") == verdict["due"]
    return set(verdict["run_ids"]) <= set(rec.get("run_ids") or [])


def refresh(cfg, alarms, keys, run, state, now, note) -> set[str]:
    """Before a rewake or an escalation the runs of a schedule alarm are read again: the daily read is too slow to see a
    reaction (a rerun or a dispatch after the first wake) or a fix. `keys`: the keys due; returns those to hold back
    for this pass because their runs could not be read."""
    own = state.get("schedule") if isinstance(state.get("schedule"), dict) else {}
    seen = own.get("jobs") if isinstance(own.get("jobs"), dict) else {}
    read_ = _Read(cfg, alarms, run, now, note, lambda: repohygiene.project_origins(cfg), {"jobs": seen}, {})
    held = set()
    for key in keys:
        for k in alarmbridge.group(alarms, key):
            rec = alarms[k]
            if rec.get("kind") != "schedule" or not alarmbridge._open(rec) \
                    or not alarmbridge._BRANCH.fullmatch(rec.get("branch") or ""):
                continue
            repo, file = rec["repo"], rec["workflow"]
            try:
                if not actions_on(run, repo):
                    for entry in ((own.get("files") or {}).get(repo) or {}).values():
                        entry["disabled"] = True
                    _end(cfg, alarms, k, "actions off", now, note)
                    continue
                wf = workflow(run, repo, file)
                if wf["state"] == "disabled_manually":
                    entry = ((own.get("files") or {}).get(repo) or {}).get(file)
                    if entry is not None:
                        entry["disabled"] = True
                    _end(cfg, alarms, k, "disabled", now, note)
                    continue
                runs = alarmbridge.recent_runs(run, repo, wf["id"], rec["branch"])
                fixed = fixes(cfg, rec["reason"], rec, runs, read_.jobs_of(repo))
            except GhError as err:
                read_.failed("schedule runs", err, repo, file)
                held.add(key)
                continue
            if rec.get("woken") and not rec.get("reacted"):
                hit = alarmbridge.run_reaction(runs, rec, rec["woken"][0], cfg.alarm_bridge["ignore_actors"])
                if hit:
                    alarmbridge.mark_reacted(alarms, k, *hit, now, cfg=cfg, emit=note)
            if fixed is not None:
                alarmbridge.mark_fixed(alarms, k, fixed, now, "run" if rec["reason"] == "missed" else "success",
                                       cfg=cfg, emit=note)
    return held
