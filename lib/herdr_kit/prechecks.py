# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Checks `hk restart` runs before it touches an agent (a compact rule's `restart_precheck`), as
`hk restart-precheck <name> …`. Each exits 0 only when it could read a clear state; anything it cannot
read or understand fails closed (exit 1 with the reason).

A check is data: a command (argv) run in `--dir`, and how its output is read. herdr-kit ships the mechanism and
no checks: `[restart.prechecks.<name>]` in the config defines them (keys in `config.PRECHECK_KEYS`, described in
docs/reference/agent-operations.md; a worked example is docs/examples/restart-prechecks.toml). `BUILTIN` stays as the extension point
for checks every install would want, and is empty."""
import json
import subprocess
from datetime import datetime
from pathlib import Path

TIMEOUT = 60

BUILTIN = {}


def message(template, **values):
    try:
        return template.format(**values)
    except (KeyError, IndexError, ValueError):
        return template


def read_json(spec, label, stdout):
    """(ok, why) for a JSON object: `json_null` present and null, every item of the `json_list` list with a
    string `item_field` not in `item_deny` (case-insensitive)."""
    try:
        data = json.loads(stdout)
    except ValueError:
        return False, f"{label}: output is not JSON"
    lst, null = spec.get("json_list"), spec.get("json_null")
    if not isinstance(data, dict) or (lst and not isinstance(data.get(lst), list)) or (null and null not in data):
        what = " or ".join(x for x in (lst and f"{lst} list", null and f"{null} field") if x) or "JSON object"
        return False, f"{label}: no {what}"
    if null and data[null] is not None:
        return False, f"{null} is set: {json.dumps(data[null])[:200]}"
    items = data.get(lst) or [] if lst else []
    field, noun = spec.get("item_field"), spec.get("item_noun", "item")
    deny = {d.lower() for d in spec.get("item_deny", [])}
    for t in items:
        value = t.get(field) if isinstance(t, dict) else None
        if not isinstance(value, str):
            return False, f"a {noun} without a readable {field}: {json.dumps(t)[:200]}"
        if value.lower() in deny:
            return False, f"{noun} {t.get('id', t.get('name', '?'))} in {value}"
    return True, message(spec.get("ok_message", "clear"), count=len(items))


def run_one(spec, name, repo, timeout):
    label = spec.get("label", name)
    root = Path(repo).expanduser() if repo else None
    files = spec.get("dir_files")
    if files and root is None:
        return False, f"{label}: needs --dir"
    if root is not None and (not root.is_dir() or (files and not any((root / f).is_file() for f in files))):
        why = spec.get("dir_message") or ("not a folder" if not root.is_dir() else f"none of {', '.join(files)} in it")
        return False, f"{root}: {why}"
    argv = [a.replace("{dir}", str(root)) if root else a for a in spec["command"]]
    try:
        p = subprocess.run(argv, cwd=root, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, f"{label} timed out after {timeout} s"
    except OSError as err:
        return False, f"{label} did not run: {err}"
    if p.returncode != 0:
        return False, f"{label} exit {p.returncode}: {p.stderr.strip()[-200:]}"
    if "expect_lines" in spec:
        lines = [ln.strip() for ln in p.stdout.splitlines() if ln.strip()]
        if lines == spec["expect_lines"]:
            return True, message(spec.get("ok_message", "clear"))
        return False, f"{label}: {' | '.join(lines)[:200] or 'no output'}"
    if "json_list" in spec or "json_null" in spec:
        return read_json(spec, label, p.stdout)
    if "ok_message" in spec:
        return True, message(spec["ok_message"])
    return True, (p.stdout.strip().splitlines() or ["ok"])[-1][:200]


def expired(spec, now=None):
    """True when the check has an `until` (local date or date and time) and `now` is at or past it."""
    if "until" not in spec:
        return False
    until, now = datetime.fromisoformat(spec["until"]), now or datetime.now()
    if until.tzinfo is not None:      # the config refuses a zone; compare safely all the same
        now = now.astimezone()
    return now >= until


def run(specs, name, repo=None, timeout=None, now=None, path=()):
    """(ok, why) for the check `name` in `specs` (the config's [restart.prechecks], over BUILTIN). A check past
    its `until` runs its `fallback` instead, so a temporary check cannot outlive its date. A check reached again
    through fallbacks and groups is a cycle and refuses."""
    if name in path:
        return False, f"precheck cycle: {' -> '.join(path + (name,))}"
    path += (name,)
    spec = specs[name]
    if expired(spec, now):
        ok, why = run(specs, spec["fallback"], repo, timeout, now, path)
        return ok, f"{name} expired {spec['until']}, ran {spec['fallback']}: {why}"
    t = timeout or spec.get("timeout", TIMEOUT)
    if "all" in spec:
        for part in spec["all"]:
            ok, why = run(specs, part, repo, timeout, now, path)
            if not ok:
                return False, why
        return True, message(spec.get("ok_message", "clear"))
    return run_one(spec, name, repo, t)

