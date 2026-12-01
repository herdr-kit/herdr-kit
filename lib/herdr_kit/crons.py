# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Session crons (CronCreate) across a new claude process (`hk handoff`, `hk restart`).

Claude Code keeps session crons in the process only (CronCreate's `durable` has no effect), so herdr-kit cannot
re-create them itself: the agent must. What herdr-kit can do is know which crons there were and check that they
are back. Both come from CronList, read from the transcript, not from the agent's own notes: the agent runs
CronList before READY in the old process and again after RESUMED in the new one. Its result entry carries every
job in full (`toolUseResult.jobs`: id, cron, the whole prompt, `recurring: true`, no `recurring` for a one-shot);
the text the model sees shortens a prompt to its first line and a recurring schedule to words like "Every 2 hours
at :13" (measured 2026-10-19, Claude Code 2.1.303: tests/fixtures/crons_2.1.303.jsonl). A job id changes with a new
process, so two lists are compared by (cron, prompt, recurring), the prompt with its whitespace collapsed.

`verify` waits for an agent's CronList to show every expected cron, until its turn ends or `minutes` pass; a
cron still missing then gets one prompt naming exactly the missing ones, and a second wait."""
import glob
import json
import os
import time
from collections import Counter
from pathlib import Path

from . import compact

MINUTES = 5             # how long one wait for a complete CronList may take
INLINE_CHARS = 4000     # a longer list goes to a file, and the prompt names the file


def job(j):
    return {"id": str(j.get("id") or ""), "cron": str(j.get("cron") or "").strip(), "prompt": str(j.get("prompt") or ""),
            "recurring": bool(j.get("recurring"))}


def key(j):
    return j["cron"], " ".join(j["prompt"].split()), j["recurring"]


def transcript(cdir, sid):
    """The transcript of conversation `sid` in a Claude profile, or None."""
    paths = glob.glob(str(Path(cdir) / "projects" / "*" / f"{glob.escape(sid)}.jsonl")) if cdir and sid else []
    return paths[0] if paths else None


def _entries(path):
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            fh.seek(max(0, fh.tell() - compact.TAIL_BYTES))
            lines = fh.read().splitlines()
    except OSError:
        return
    for raw in lines:
        try:
            e = json.loads(raw)
        except ValueError:
            continue
        if isinstance(e, dict) and not e.get("isSidechain"):
            yield raw, e


def listed(path, since):
    """The jobs of the last CronList in the conversation at `path` after `since` (epoch), or None without one."""
    uses, jobs = set(), None
    for raw, e in _entries(path) if path else ():
        if b"CronList" not in raw and b'"jobs"' not in raw:
            continue
        content = (e.get("message") or {}).get("content")
        for c in content if isinstance(content, list) else []:
            if not isinstance(c, dict):
                continue
            if c.get("type") == "tool_use" and c.get("name") == "CronList":
                uses.add(c.get("id"))
            elif (c.get("type") == "tool_result" and c.get("tool_use_id") in uses and not c.get("is_error")
                  and (compact.ts_of(e.get("timestamp")) or 0) >= since):
                result = e.get("toolUseResult")
                if isinstance(result, dict) and isinstance(result.get("jobs"), list):
                    jobs = [job(j) for j in result["jobs"] if isinstance(j, dict)]
    return jobs


def found(cdir, rx, since):
    """The transcript in a Claude profile, written since `since`, in which the agent's own text matches `rx` (how
    the conversation of a new process is told apart: its RESUMED id), or None."""
    for path in glob.glob(str(Path(cdir) / "projects" / "*" / "*.jsonl")):
        try:
            if os.stat(path).st_mtime < since:
                continue
        except OSError:
            continue
        for raw, e in _entries(path):
            if e.get("type") != "assistant" or b"RESUMED" not in raw or (compact.ts_of(e.get("timestamp")) or 0) < since:
                continue
            content = (e.get("message") or {}).get("content")
            text = content if isinstance(content, str) else "\n".join(
                c.get("text", "") for c in content or [] if isinstance(c, dict) and c.get("type") == "text")
            if rx.search(text):
                return path
    return None


def missing(expected, jobs):
    """The expected jobs `jobs` lacks (each as often as it is expected)."""
    have, out = Counter(key(j) for j in jobs), []
    for j in expected:
        if have[key(j)]:
            have[key(j)] -= 1
        else:
            out.append(j)
    return out


def doubled(jobs):
    """Jobs whose (cron, prompt, recurring) is there more than once: one of each but the first."""
    seen, out = set(), []
    for j in jobs:
        if key(j) in seen:
            out.append(j)
        seen.add(key(j))
    return out


def render(jobs, path):
    """The jobs as lines for a prompt: cron, recurring and the exact prompt (a JSON string). A list longer than
    INLINE_CHARS is written to `path` (JSON) and the text names that file instead."""
    lines = "\n".join(f"- cron {j['cron']!r} recurring={str(j['recurring']).lower()} prompt="
                      f"{json.dumps(j['prompt'], ensure_ascii=False)}" for j in jobs)
    if len(lines) <= INLINE_CHARS:
        return lines
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    Path(path).write_text(json.dumps([{k: j[k] for k in ("cron", "prompt", "recurring")} for j in jobs],
                                     ensure_ascii=False, indent=1))
    return f"- the {len(jobs)} jobs in {path} (JSON: cron, prompt, recurring)"


def score(expected, jobs):
    """"present/expected" for a report, "?" when the expected crons or the new CronList are unknown."""
    if expected is None or jobs is None:
        return "?"
    return f"{len(expected) - len(missing(expected, jobs))}/{len(expected)}"


def verify(watch, send, minutes=MINUTES, poll=5):
    """Wait until each watched agent's CronList shows its expected crons. `watch`: {name: {"cdir", "path",
    "expected", "since"}}. An agent's wait ends early once its turn has ended after a CronList that still lacks
    some. One still lacking some then gets `send(name, missing)` once (False: not sent) and a second wait.
    Returns {name: the jobs of its last CronList after `since`, or None}."""
    got, pending = {name: None for name in watch}, dict(watch)
    for attempt in (1, 2):
        deadline = time.time() + minutes * 60
        while pending:
            waiting = False
            for name, w in list(pending.items()):
                jobs = listed(w["path"], w["since"])
                if jobs is None:
                    waiting = True
                    continue
                got[name] = jobs
                if not missing(w["expected"], jobs):
                    del pending[name]
                elif (compact.turn_end(w["cdir"], Path(w["path"]).stem) or 0) < w["since"]:
                    waiting = True          # its turn goes on: a CronCreate and a CronList may follow
            if not waiting or time.time() >= deadline:
                break
            time.sleep(poll)
        if not pending or attempt == 2:
            break
        for name, w in list(pending.items()):
            since = time.time()
            if send(name, missing(w["expected"], got[name] or [])):
                pending[name] = {**w, "since": since}
            else:
                del pending[name]
    return got
