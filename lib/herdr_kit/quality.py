# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Quality signals (`hk quality`): notes that agents and people record when a review finds something.

A note is one JSON line in `<state>/quality/notes.jsonl`: `{"at", "project", "kind", "pr", "text"}`. The kinds are
a veto, a finding, a logic error that reached main and a correction made after a merge.
"""
import calendar
import concurrent.futures
import json
import os
import re
import subprocess
import time
from pathlib import Path

from . import config as config_mod
from . import pools

KINDS = ("veto", "finding", "logic-error", "correction")


class QualityError(Exception):
    pass


def notes_path():
    return config_mod.state_dir() / "quality" / "notes.jsonl"


def iso(epoch):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(epoch))


def _epoch(text):
    return calendar.timegm(time.strptime(text, "%Y-%m-%dT%H:%M:%SZ"))


def note(project, kind, text="", pr="", known=(), now=None):
    """Append one note and return it; QualityError for an unknown kind or a project that is not configured."""
    if kind not in KINDS:
        raise QualityError(f"unknown kind {kind!r}; kinds: {', '.join(KINDS)}")
    if project not in known:
        raise QualityError((f"unknown project {project!r}; projects: {', '.join(known)}" if known
                           else "no projects configured"))
    entry = {"at": iso(time.time() if now is None else now), "project": project, "kind": kind,
             "pr": str(pr), "text": text}
    path = notes_path()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    try:
        os.write(fd, (json.dumps(entry, ensure_ascii=False) + "\n").encode("utf-8"))   # one write: lines never mix
    finally:
        os.close(fd)
    return entry


def read_notes(since, until):
    """Notes whose `at` lies in [since, until] (epoch seconds); lines that are not notes are skipped."""
    try:
        lines = Path(notes_path()).read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    out = []
    for line in lines:
        try:
            e = json.loads(line)
            at = _epoch(e["at"]) if isinstance(e, dict) else None
        except (ValueError, KeyError, TypeError):
            continue
        if at is not None and since <= at <= until:
            out.append(e)
    return out


# A run is red only with one of these conclusions; every other result (cancelled included) counts as not red.
FAILED = ("failure", "timed_out", "startup_failure")
FIX_TITLE = re.compile(r"^(fix|revert|Revert)\b")
WORSE = ("no_ci", "follow_ups", "veto", "finding", "red_first_push")


def windows(now, weeks, days=7):
    """Rolling windows of `days` (7 by default) ending at `now`, the current one first, then `weeks` earlier ones."""
    step = days * 86400
    return [(now - step * (i + 1), now - step * i) for i in range(weeks + 1)]


def _when(text):
    try:
        return _epoch(text) if text else None
    except (ValueError, TypeError):
        return None


def first_push_red(pr, runs):
    """True when the PR's first pushed commit had a failing run, False when it passed, None without a run."""
    start, end = _when(pr.get("createdAt")), _when(pr.get("mergedAt"))
    if start is None or end is None:
        return None
    mine = []
    for r in runs:
        at = _when(r.get("createdAt"))
        if (r.get("headBranch") == pr.get("headRefName") and r.get("event") in ("pull_request", "push")
                and at is not None and start - 600 <= at <= end):
            mine.append((at, r))
    if not mine:
        return None
    sha = min(mine, key=lambda x: x[0])[1].get("headSha")
    return any(r.get("conclusion") in FAILED for _, r in mine if r.get("headSha") == sha)


def _paths(pr):
    return {f.get("path") if isinstance(f, dict) else f for f in pr.get("files") or []}


TYPICAL_SHARE = 0.3
TYPICAL_MIN_PRS = 10


def typical_paths(prs):
    """Paths touched by at least 30% of the PRs, when there are at least 10 (changelog, version file and the like)."""
    if len(prs) < TYPICAL_MIN_PRS:
        return set()
    count = {}
    for p in prs:
        for path in _paths(p):
            count[path] = count.get(path, 0) + 1
    return {path for path, n in count.items() if n >= TYPICAL_SHARE * len(prs)}


def follow_ups(prs, inside=None, hours=72):
    """Distinct merged fix or revert PRs that follow one of `inside` (default: all of `prs`) within `hours` and
    share an uncommon path with it. A fix counts once, however many PRs it follows, and never follows itself."""
    common = typical_paths(prs)
    merged = [(p, _when(p.get("mergedAt"))) for p in prs]
    merged = [(p, at) for p, at in merged if at is not None]
    ids = {id(p) for p in (prs if inside is None else inside)}
    fixes = set()
    for p, at in merged:
        if id(p) not in ids:
            continue
        paths = _paths(p) - common
        for q, qat in merged:
            if (q is not p and at < qat <= at + hours * 3600 and FIX_TITLE.match(q.get("title") or "")
                    and paths & (_paths(q) - common)):
                fixes.add(id(q))
    return len(fixes)


def signals(prs, runs, notes, window):
    """Quality counts for the PRs merged in [start, end) and the notes of that window."""
    start, end = window
    inside = [p for p in prs if (at := _when(p.get("mergedAt"))) is not None and start <= at < end]
    reds = [r for r in (first_push_red(p, runs) for p in inside) if r is not None]
    out = {"prs": len(inside),
           "red_first_push": (sum(reds) / len(reds)) if reds else None,
           "no_ci": len(inside) - len(reds),
           "follow_ups": follow_ups(prs, inside)}
    for kind in KINDS:
        out[kind] = sum(1 for n in notes if n.get("kind") == kind and (at := _when(n.get("at"))) is not None
                        and start <= at < end)
    out["few"] = out["prs"] < 3
    return out


def flags(current, previous):
    """"ACT" for a logic error or correction; "worse:<signal>" above the max of the previous windows."""
    out = []
    if current.get("logic-error", 0) > 0 or current.get("correction", 0) > 0:
        out.append("ACT")
    for key in WORSE:
        value = current.get(key)
        if value is None:
            continue
        if key == "red_first_push":
            if current.get("prs", 0) < 3:
                continue
            before = [p[key] for p in previous if p.get(key) is not None and p.get("prs", 0) >= 3]
        else:
            before = [p[key] for p in previous if p.get(key) is not None]
        if before and value > max(before):
            out.append(f"worse:{key}")
    return out


PR_LIMIT = 500
RUN_LIMIT = 1000
PR_FIELDS = "number,title,headRefName,createdAt,mergedAt,files"
RUN_FIELDS = "headBranch,headSha,createdAt,conclusion,event"
REMOTE = re.compile(r"^(?:https://github\.com/|git@github\.com:|ssh://git@github\.com/)([^/\s]+)/([^/\s]+?)(?:\.git)?/?$")


def parse_remote(url):
    """`owner/name` of a GitHub remote URL (https or ssh), else None."""
    m = REMOTE.match((url or "").strip())
    return f"{m.group(1)}/{m.group(2)}" if m else None


def repo_of(path, run=subprocess.run):
    """The GitHub repository `owner/name` of the origin of the checkout at `path`; None when there is none."""
    try:
        r = run(["git", "-C", str(path), "remote", "get-url", "origin"], capture_output=True, text=True,
                timeout=10)
    except (OSError, subprocess.SubprocessError):
        return None
    return parse_remote(r.stdout) if r.returncode == 0 else None


def _oneline(text, fallback):
    lines = [x.strip() for x in (text or "").splitlines() if x.strip()]
    return (lines[0] if lines else fallback)[:200]


def _gh(argv, run):
    """Parsed JSON list of a `gh` call, or an error text."""
    try:
        r = run(argv, capture_output=True, text=True, timeout=60)
    except subprocess.TimeoutExpired:
        return "gh timed out"
    except OSError as err:
        return _oneline(f"gh unavailable: {err}", "gh unavailable")
    if r.returncode != 0:
        return _oneline(r.stderr, f"gh failed (exit {r.returncode})")
    try:
        data = json.loads(r.stdout)
    except ValueError:
        return "gh returned data that is not JSON"
    return data if isinstance(data, list) else "gh returned data that is not a list"


def collect(repo, since, run=subprocess.run):
    """(merged PRs, workflow runs, partial) of `repo` since `since` (epoch), or the error text of the first failing
    call. Runs are listed per event (pull_request, push) so scheduled and dispatched runs do not use up the limit;
    `partial` is true when any call returned as many items as its limit."""
    day = time.strftime("%Y-%m-%d", time.gmtime(since))
    prs = _gh(["gh", "pr", "list", "--repo", repo, "--state", "merged", "--limit", str(PR_LIMIT),
               "--search", f"merged:>={day}", "--json", PR_FIELDS], run)
    if isinstance(prs, str):
        return prs
    partial = len(prs) >= PR_LIMIT
    # runs start a day before the earliest PR (or the window), so every PR's first push is inside the listing
    created = [at for at in (_when(p.get("createdAt")) for p in prs if isinstance(p, dict)) if at is not None]
    day = time.strftime("%Y-%m-%d", time.gmtime(min(created + [since]) - 86400))
    runs = []
    for event in ("pull_request", "push"):
        got = _gh(["gh", "run", "list", "--repo", repo, "--event", event, "--limit", str(RUN_LIMIT),
                   "--created", f">={day}", "--json", RUN_FIELDS], run)
        if isinstance(got, str):
            return got
        partial = partial or len(got) >= RUN_LIMIT
        runs += got
    return prs, runs, partial


def _rate(sig):
    """The first-push rate as text: digits and a percent sign, `few` below three PRs, `-` without a value."""
    if sig.get("few"):
        return "few"
    v = sig.get("red_first_push")
    return "-" if v is None else f"{round(v * 100)}%"


def _row(label, cur, prev, flag_list, partial):
    def earlier(values):
        return f" (prev {'/'.join(values)})" if values else ""
    parts = [label, f"PRs {cur['prs']}", f"red first push {_rate(cur)}" + earlier([_rate(x) for x in prev]),
             f"no CI {cur['no_ci']}",
             f"follow-ups {cur['follow_ups']}" + earlier([str(x["follow_ups"]) for x in prev]),
             f"vetoes {cur['veto']}", f"findings {cur['finding']}", f"logic errors {cur['logic-error']}",
             f"corrections {cur['correction']}"]
    if partial:
        parts.append("partial (gh limit reached)")
    parts.append("flags: " + (", ".join(flag_list) if flag_list else "-"))
    return "  ".join(parts)


def _notes_only(names, notes, window):
    """Counts of the window's notes of `names` by kind, and the flags they raise (ACT)."""
    sig = signals([], [], [n for n in notes if n.get("project") in names], window)
    return {"notes": {k: sig[k] for k in KINDS}, "flags": flags(sig, [])}


def _note_text(counts, fl):
    return (f"vetoes {counts['veto']}  findings {counts['finding']}  logic errors {counts['logic-error']}  "
            f"corrections {counts['correction']}  flags: " + (", ".join(fl) if fl else "-"))


def report(cfg, days=7, weeks=3, as_json=False, run=subprocess.run, now=None, projects=None, hidden=0):
    """Print each GitHub repository's quality signals for the latest window against the earlier ones; exit 0.
    Notes never get lost: a repository whose data failed, a project without a GitHub origin and a project without
    agents (when it has notes) still show their notes and the ACT flag. `projects` limits the report to those (a view
    behind a pool wall), `hidden` counts the ones left out (said in one last line, or in the JSON)."""
    now = time.time() if now is None else now
    ws = windows(now, weeks, days=days)
    notes = read_notes(ws[-1][0], now)
    by_repo, no_repo, no_agents = {}, [], []
    for p in (cfg.projects if projects is None else projects):
        if not p.agents or p.agent == "none":
            if any(n.get("project") == p.name for n in notes):
                no_agents.append(p.name)
            continue
        repo = repo_of(p.path, run=run)
        if repo is None:
            no_repo.append(p.name)
        else:
            by_repo.setdefault(repo, []).append(p.name)

    def one(item):
        repo, names = item
        try:
            got = collect(repo, ws[-1][0], run=run)
            if isinstance(got, str):
                return {"repo": repo, "error": got, **_notes_only(names, notes, ws[0])}
            prs, runs, partial = got
            mine = [n for n in notes if n.get("project") in names]
            sigs = [signals(prs, runs, mine, w) for w in ws]
            fl = [f for f in flags(sigs[0], sigs[1:]) if not partial or f == "ACT"]
            return {"repo": repo, "current": sigs[0], "previous": sigs[1:], "flags": fl, "partial": partial}
        except Exception as err:   # one repository's odd data must not hide the others
            return {"repo": repo, "error": _oneline(f"{type(err).__name__}: {err}", "failed"),
                    **_notes_only(names, notes, ws[0])}

    items = list(by_repo.items())
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        results = list(pool.map(one, items))
    rows = {"+".join(sorted(names)): r for (_, names), r in zip(items, results, strict=True)}
    rows = dict(sorted(rows.items()))
    loose = {name: _notes_only({name}, notes, ws[0]) for name in sorted(no_repo)}
    idle = {name: _notes_only({name}, notes, ws[0]) for name in sorted(no_agents)}
    if as_json:
        print(json.dumps({"window": [iso(ws[0][0]), iso(ws[0][1])], "projects": rows, "no_repo": loose,
                          "no_agents": idle, **({"hidden": {"projects": hidden}} if hidden else {})},
                         ensure_ascii=False, indent=2))
        return 0
    print(f"quality signals, {iso(ws[0][0])} to {iso(ws[0][1])}, against the {weeks} earlier windows")
    for label, r in rows.items():
        if "error" in r:
            print(f"{label}  no data: {r['error']}  " + _note_text(r["notes"], r["flags"]))
        else:
            print(_row(label, r["current"], r["previous"], r["flags"], r["partial"]))
    for name, r in loose.items():
        print(f"{name}  no GitHub repository  " + _note_text(r["notes"], r["flags"]))
    for name, r in idle.items():
        print(f"{name}  no agents  " + _note_text(r["notes"], r["flags"]))
    if hidden:
        print(pools.hidden_line(hidden, "project"))
    return 0
