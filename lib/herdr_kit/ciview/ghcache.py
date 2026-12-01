# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The only place the CI view talks to GitHub, and only when a detail view needs a job list the board did not carry.

One cache file is shared by every viewer of the user, under a lock. A fresh entry makes no call. A stale one is
revalidated with If-None-Match (a 304 costs nothing against the GitHub limit and is not counted here). Nothing is
called when the last known remaining count is below `min_remaining`, nor after `max_per_hour` calls in the last hour.
"""

import fcntl
import json
import os
import re
import shutil
import subprocess
import tempfile
import time
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path

from .model import Job, MainState, clean, parse_ts, safe_url

HOUR = 3600
MIN_TTL = 60
JOBS_ENDPOINT = "repos/{repo}/actions/runs/{run_id}/jobs?per_page=100"
BACKOFF_DEFAULT = 60        # a 403 or 429 with no usable header
BACKOFF_MAX = HOUR
LOCK_WAIT = 1               # seconds a viewer waits for the cache lock before it gives up for this key press
REPO = re.compile(r"(?!\.{1,2}/)[A-Za-z0-9_.-]+/(?!\.{1,2}\Z)[A-Za-z0-9_.-]+\Z")
RUNS_QUERY = "branch=main&status=completed&exclude_pull_requests=true"
MAIN_ENDPOINT = "repos/{repo}/actions/runs?" + RUNS_QUERY + "&per_page=100"
WORKFLOWS_ENDPOINT = "repos/{repo}/actions/workflows?per_page=100"
WORKFLOW_ENDPOINT = "repos/{repo}/actions/workflows/{workflow}/runs?" + RUNS_QUERY + "&per_page=10"
MAX_EXTRA_WORKFLOWS = 20    # workflows asked for one by one when the newest runs did not show them


class CacheBusy(Exception):
    """Another viewer holds the cache lock (it is waiting for GitHub); this key press makes no call."""


@dataclass
class CacheResult:
    jobs: list = field(default_factory=list)
    main: MainState | None = None       # for get_main
    runs: list = field(default_factory=list)            # the completed runs on main of a window or of one workflow
    workflows: list | None = None                       # the ids of the active workflows; None: not known
    age_seconds: int = 0
    status: str = ""     # fresh, revalidated, fetched, cached, blocked_low_remaining, blocked_ceiling, no_gh, error
    warning: str = ""


def _number(v):
    return isinstance(v, (int, float)) and not isinstance(v, bool) and v == v and abs(v) < 1e15


def _count(v):
    return isinstance(v, int) and not isinstance(v, bool) and 0 <= v < 10 ** 15


def _entry_ok(e):
    return isinstance(e, dict) and _number(e.get("fetched_at")) and "payload" in e and isinstance(e.get("etag", ""), str)


def _group(name):
    for sep in (" (", " / "):
        if sep in name:
            return name.split(sep, 1)[0]
    return ""


def _job(raw):
    done = raw.get("status") == "completed"
    started, finished = parse_ts(raw.get("started_at")), parse_ts(raw.get("completed_at"))
    seconds = int((finished - started).total_seconds()) if done and started and finished else 0
    name = clean(str(raw.get("name") or ""))
    state = clean(str((raw.get("conclusion") if done else raw.get("status")) or ""))
    return Job(name, _group(name), state, max(0, seconds), safe_url(raw.get("html_url")))


def _digits(s):
    """A plain ASCII number that fits an epoch or a count; thousands of digits would make int() raise."""
    return s.isascii() and s.isdigit() and len(s) <= 15


def _pause(headers, now):
    """Seconds to stay away after a 403 or 429: Retry-After, else until X-RateLimit-Reset when none is left, else a minute."""
    ra = headers.get("retry-after", "")
    if _digits(ra):
        return min(BACKOFF_MAX, max(BACKOFF_DEFAULT, int(ra)))
    if headers.get("x-ratelimit-remaining") == "0" and _digits(headers.get("x-ratelimit-reset", "")):
        return min(BACKOFF_MAX, max(BACKOFF_DEFAULT, int(headers["x-ratelimit-reset"]) - now))
    return BACKOFF_DEFAULT


def _parse_http(text):
    """(status code, lowercased headers, body) of `gh api -i` output; code 0 when it is not an HTTP response."""
    head, _, body = text.replace("\r\n", "\n").partition("\n\n")
    lines = head.split("\n")
    parts = lines[0].split()
    if len(parts) < 2 or not parts[0].startswith("HTTP/") or not parts[1].isdigit():
        return 0, {}, text
    headers = {}
    for ln in lines[1:]:
        k, _, v = ln.partition(":")
        headers[k.strip().lower()] = v.strip()
    return int(parts[1]), headers, body


class GhCache:
    def __init__(self, path, run=subprocess.run, clock=time.time, ttl=MIN_TTL, min_remaining=1000, max_per_hour=120, gh=None):
        self.path = Path(path)
        self.run, self.clock = run, clock
        self.ttl = max(MIN_TTL, ttl)
        self.min_remaining, self.max_per_hour = min_remaining, max_per_hour
        self.gh = gh if gh is not None else shutil.which("gh")
        self.lock_wait = LOCK_WAIT

    @contextmanager
    def _locked(self):
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.path.parent, 0o700)
        with os.fdopen(os.open(str(self.path) + ".lock", os.O_WRONLY | os.O_CREAT | os.O_NOFOLLOW, 0o600), "w") as lock:
            deadline = time.monotonic() + self.lock_wait
            while True:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    if time.monotonic() >= deadline:
                        raise CacheBusy from None
                    time.sleep(0.05)
            try:
                yield
            finally:
                fcntl.flock(lock, fcntl.LOCK_UN)

    def _load(self):
        try:
            data = json.loads(self.path.read_text())
        except (OSError, ValueError):
            data = {}
        if not isinstance(data, dict):
            data = {}
        # the file is on disk, so every field is checked: a value of the wrong type is replaced, never trusted
        entries = data.get("entries")
        calls = data.get("calls")
        data["entries"] = {k: v for k, v in entries.items() if _entry_ok(v)} if isinstance(entries, dict) else {}
        data["calls"] = [t for t in calls if _number(t)] if isinstance(calls, list) else []
        data["remaining"] = data.get("remaining") if _count(data.get("remaining")) else None
        # epoch seconds at which GitHub restores the limit
        data["remaining_reset"] = data.get("remaining_reset") if _number(data.get("remaining_reset")) else None
        # epoch seconds: after a 403 or 429 nothing is called before it
        data["blocked_until"] = data.get("blocked_until") if _number(data.get("blocked_until")) else 0
        # endpoint -> epoch seconds of its last failed call: nobody asks again before the ttl has passed
        failed = data.get("failed")
        now = self.clock()
        # a mark older than the ttl no longer holds anybody back (and one from the future is a clock that went back): dropped
        data["failed"] = {k: v for k, v in failed.items() if isinstance(k, str) and _number(v) and 0 <= now - v < self.ttl} if isinstance(failed, dict) else {}
        return data

    def _save(self, data):
        fd, tmp = tempfile.mkstemp(dir=self.path.parent, prefix=".gh-cache-")
        with os.fdopen(fd, "w") as f:
            json.dump(data, f)
        os.replace(tmp, self.path)

    def _gh(self, argv, timeout=20):
        try:
            return self.run([self.gh, *argv], capture_output=True, text=True, timeout=timeout)
        except (subprocess.TimeoutExpired, OSError, ValueError):      # ValueError: output that is not text
            return None

    def get_jobs(self, repo, run_id):
        if not REPO.match(str(repo)) or not isinstance(run_id, int) or isinstance(run_id, bool):
            return CacheResult(status="error", warning="not a repository and run id GitHub could be asked about")
        return self._locked_get(JOBS_ENDPOINT.format(repo=repo, run_id=run_id), _jobs_payload, _jobs_result)

    def get_main(self, repo):
        """The verdict of main (the dispatcher does not track completed runs): the newest runs, the list of active workflows
        and, for an active workflow the newest runs do not show, its own latest runs. Every call is cached and charged alone."""
        if not REPO.match(str(repo)):
            return CacheResult(status="error", warning="not a repository GitHub could be asked about")
        window = self._locked_get(MAIN_ENDPOINT.format(repo=repo), _runs_payload, _runs_result)
        listed = self._locked_get(WORKFLOWS_ENDPOINT.format(repo=repo), _workflows_payload, _workflows_result)
        steps, runs, warning = [window, listed], list(window.runs), ""
        active = listed.workflows if listed.status in _GOOD or listed.workflows is not None else None
        if active is not None:
            shown = {r["workflow"] for r in runs if _decisive(r)}
            missing = [w for w in active if w not in shown]
            if len(missing) > MAX_EXTRA_WORKFLOWS:
                warning = f"more than {MAX_EXTRA_WORKFLOWS} workflows are missing from the newest runs: the rest are not checked"
            for w in missing[:MAX_EXTRA_WORKFLOWS]:
                step = self._locked_get(WORKFLOW_ENDPOINT.format(repo=repo, workflow=w), _runs_payload, _runs_result)
                steps.append(step)
                runs += step.runs       # a failed step answers from the cache: its runs and every later step still count
        elif window.runs:
            warning = "the workflow list is not available: the verdict comes from the newest runs only"
        main = _main_result(_decide(runs, set(active) if active is not None else None)).main
        bad = next((x for x in steps if x.status not in _GOOD), None)
        if main.verdict == "green" and any(x.status not in _GOOD and not x.runs and x.workflows is None for x in steps):
            main = MainState("", "none", None, "")      # a step with nothing cached could be hiding a red: no green from a part
        return CacheResult(main=main, age_seconds=max(x.age_seconds for x in steps), status=bad.status if bad else window.status,
                           warning=" ".join(x for x in (bad.warning if bad else "", warning) if x))

    def _locked_get(self, endpoint, to_payload, to_result):
        try:
            with self._locked():
                data = self._load()
                result = self._get(data, endpoint, to_payload, to_result)
                self._save(data)
                return result
        except CacheBusy:
            return CacheResult(status="error", warning="the GitHub cache is busy (another viewer is fetching): try again")
        except OSError as e:
            return CacheResult(status="error", warning=f"the GitHub cache cannot be used: {clean(str(e.strerror or e))}")

    def _get(self, data, endpoint, to_payload, to_result):
        now = self.clock()
        entry = data["entries"].get(endpoint)
        cached = to_result(entry["payload"]) if entry else CacheResult()
        age = int(now - entry["fetched_at"]) if entry else 0

        def done(status, warning="", age_seconds=None):
            return replace(cached, age_seconds=age if age_seconds is None else age_seconds, status=status, warning=warning)

        if entry and 0 <= age < self.ttl:      # a negative age is a clock that went back or a tampered file: not fresh
            return done("fresh")
        if not self.gh:
            return done("no_gh", "gh is not installed: nothing fetched")
        failed = data["failed"].get(endpoint)
        if failed is not None and 0 <= now - failed < self.ttl:       # a viewer's failure is every viewer's: one retry per ttl
            return done("error", "the last GitHub call for this failed recently: not asking again yet")
        data["calls"] = [t for t in data["calls"] if now - t < HOUR]
        if now < data["blocked_until"]:
            return done("blocked_backoff", f"GitHub asked for a pause: no calls for another {int(data['blocked_until'] - now)} s")
        if data["remaining"] is not None and data["remaining"] < self.min_remaining and not data["remaining_reset"]:
            data["remaining_reset"] = now + HOUR          # GitHub gave no reset time: look again in an hour
        reset = data["remaining_reset"]
        if data["remaining"] is not None and data["remaining"] < self.min_remaining and reset and now >= reset:
            data["remaining"], data["remaining_reset"] = None, None      # the limit was restored: ask again
        if data["remaining"] is None:
            r = self._gh(["api", "rate_limit"])
            try:
                data["remaining"] = int(json.loads(r.stdout)["resources"]["core"]["remaining"]) if r and not r.returncode else None
                data["remaining_reset"] = int(json.loads(r.stdout)["resources"]["core"]["reset"]) if data["remaining"] is not None else None
            except (ValueError, KeyError, TypeError, AttributeError):
                data["remaining_reset"] = None
        if data["remaining"] is None:
            data["blocked_until"] = now + BACKOFF_DEFAULT      # do not probe again on every key press
            return done("blocked_unknown_remaining", "GitHub limit unknown (the check failed): no calls")
        if data["remaining"] < self.min_remaining:
            return done("blocked_low_remaining", f"GitHub limit low ({data['remaining']} left, floor {self.min_remaining}): no calls")
        if len(data["calls"]) >= self.max_per_hour:
            return done("blocked_ceiling", f"GitHub budget used ({self.max_per_hour} calls in the last hour)")
        argv = ["api", "-i", endpoint] + (["-H", f"If-None-Match: {entry['etag']}"] if entry and entry.get("etag") else [])
        data["calls"].append(now)          # every attempt is charged: a failure or a timeout still went to GitHub
        r = self._gh(argv)

        def failure(warning):
            data["failed"][endpoint] = now
            return done("error", warning)

        if r is None:
            return failure("GitHub call failed or timed out")
        code, headers, body = _parse_http(r.stdout or "")
        if _digits(headers.get("x-ratelimit-remaining", "")):
            data["remaining"] = int(headers["x-ratelimit-remaining"])
        if _digits(headers.get("x-ratelimit-reset", "")):
            data["remaining_reset"] = int(headers["x-ratelimit-reset"])
        if code == 304 and entry:
            data["calls"].pop()            # a 304 costs nothing against the GitHub limit
            entry["fetched_at"] = now
            return done("revalidated", age_seconds=0)
        if code in (403, 429):
            data["blocked_until"] = now + _pause(headers, now)
            return done("error", f"GitHub answered {code}: pausing for {int(data['blocked_until'] - now)} s")
        if code != 200:
            return failure(f"GitHub answered {code or 'nothing readable'}")
        try:
            payload = to_payload(json.loads(body))
        except (ValueError, AttributeError, TypeError):
            return failure("GitHub answered with something that is not JSON")
        data["failed"].pop(endpoint, None)
        data["entries"][endpoint] = {"etag": headers.get("etag", ""), "fetched_at": now, "payload": payload}
        fresh = to_result(payload)
        fresh.status, fresh.age_seconds = "fetched", 0
        return fresh


def _jobs_payload(body):
    return [j.__dict__ for j in (_job(j) for j in (body.get("jobs") or []) if isinstance(j, dict))]


def _num(v):
    return v if isinstance(v, int) and not isinstance(v, bool) and v >= 0 else 0


def _text(v):
    return clean(v) if isinstance(v, str) else ""


def _jobs_result(payload):
    """Jobs from a cached payload; the cache is a file on disk, so every field is checked and cleaned again."""
    jobs = [j for j in payload if isinstance(j, dict)] if isinstance(payload, list) else []
    return CacheResult(jobs=[Job(_text(j.get("name")), _text(j.get("group")), _text(j.get("state")), _num(j.get("seconds")),
                                 safe_url(j.get("url"))) for j in jobs])


_VERDICTS = {"success": "green", "failure": "red", "timed_out": "red", "startup_failure": "red"}
_GOOD = ("fresh", "revalidated", "fetched")
_MAIN_EVENTS = ("push", "schedule", "workflow_dispatch", "repository_dispatch", "workflow_run")   # what a pull request or a comment cannot cause


def _from_fork(raw):
    """A run whose code is not this repository's (a workflow_run caused by a fork's pull request has head_branch main too)."""
    head, base = raw.get("head_repository"), raw.get("repository")
    names = [x.get("full_name") if isinstance(x, dict) else None for x in (head, base)]
    return all(isinstance(n, str) for n in names) and names[0].lower() != names[1].lower()


def _runs_payload(body):
    """The completed runs of a response, newest first, reduced to what the verdict needs."""
    out = []
    for r in (body.get("workflow_runs") or []):
        if not isinstance(r, dict):
            continue
        wf = r.get("workflow_id", r.get("name"))
        out.append({"workflow": wf if isinstance(wf, (int, str)) and not isinstance(wf, bool) else "",
                    "conclusion": r.get("conclusion") if isinstance(r.get("conclusion"), str) else "",
                    "sha": r.get("head_sha"), "at": r.get("updated_at"), "url": r.get("html_url"),
                    "event": r.get("event"), "fork": _from_fork(r)})
    return out


def _runs_result(payload):
    """Runs from a cached payload; the cache is a file on disk, so a run of the wrong shape is dropped."""
    runs = [r for r in payload if isinstance(r, dict) and isinstance(r.get("workflow"), (int, str))] if isinstance(payload, list) else []
    return CacheResult(runs=runs)


def _workflows_payload(body):
    return [w["id"] for w in (body.get("workflows") or [])
            if isinstance(w, dict) and w.get("state") == "active" and isinstance(w.get("id"), int) and not isinstance(w.get("id"), bool)]


def _workflows_result(payload):
    return CacheResult(workflows=[w for w in payload if isinstance(w, int) and not isinstance(w, bool)] if isinstance(payload, list) else None)


def _decisive(run):
    conclusion = run.get("conclusion")
    return isinstance(conclusion, str) and conclusion in _VERDICTS and run.get("event") in _MAIN_EVENTS and run.get("fork") is not True


def _decide(runs, active=None):
    """The verdict of main: red when the latest run of ANY active workflow is red (a green one cannot mask it), green when every
    workflow's latest run is green. Cancelled, skipped and other non-verdicts are passed over, so the run before them speaks;
    a run of a pull request is not a run of main even when its branch is called main. The sha and link are those of the run
    that decided. `active` None: every workflow in the runs counts."""
    seen, decided = set(), None
    for r in runs:
        wf = r.get("workflow")
        if not _decisive(r) or wf in seen or (active is not None and wf not in active):
            continue
        verdict = _VERDICTS[r["conclusion"]]
        seen.add(wf)
        if decided is None or (verdict == "red" and decided[0] != "red"):
            decided = (verdict, r)
    if decided is None:
        return {"sha": "", "verdict": "none", "verdict_at": None, "url": ""}
    verdict, r = decided
    return {"sha": clean(str(r.get("sha") or "")), "verdict": verdict, "verdict_at": r.get("at"), "url": safe_url(r.get("url"))}


def _main_payload(body):
    return _decide(_runs_payload(body))


def _main_result(payload):
    p = payload if isinstance(payload, dict) else {}
    return CacheResult(main=MainState(_text(p.get("sha")), _text(p.get("verdict")) or "none", parse_ts(p.get("verdict_at")),
                                      safe_url(p.get("url"))))
