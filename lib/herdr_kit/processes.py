# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`hk process`: written processes HQ finds before it solves a kind of problem again.

One Markdown file per process in `<hq_dir>/processes/`: a frontmatter of one-line `key: value` fields (name, when,
route, model, created, used, last_used) and the brief as the body. `find` ranks them by the words of a query;
`show` prints one and counts the use."""
import os
import re
import sys
import tempfile
import time
from pathlib import Path

from . import config as config_mod

NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
FIELDS = ("name", "when", "route", "model", "created", "used", "last_used")
WEIGHTS = (("name", 3), ("when", 2), ("body", 1))
LIMIT = 5


def folder(cfg):
    return Path(cfg.hq_dir) / "processes"


def _iso(now):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() if now is None else now))


def _one_line(value):
    return " ".join(("" if value is None else str(value)).split())


def _check(name):
    if not isinstance(name, str) or not NAME.match(name):
        raise SystemExit(f"hk process: {name!r}: name: lowercase letters, digits and - (at most 64)")


def _render(meta, body, raw=None):
    """Our fields in their order, each with the lines a person wrote under it, then the keys a person added by hand
    (`raw`, from `_parse`), kept verbatim."""
    raw = raw or {}
    head = list(raw.get("", []))                        # lines above the first key stay on top
    for k in FIELDS:
        head += [f"{k}: {_one_line(meta.get(k, ''))}".rstrip(), *raw.get(k, [])[1:]]
    head += [line for key, lines in raw.items() if key and key not in FIELDS for line in lines]
    return "---\n" + "\n".join(head) + f"\n---\n\n{body.rstrip()}\n"


def _parse(path):
    """(meta, body, raw) of a process file; ({}, text, {}) when it has no frontmatter. `raw` keeps each key's lines
    as written (a YAML list or block under a key, a line with no colon), so a rewrite does not change them."""
    text = path.read_text(encoding="utf-8", errors="replace")
    lines = text.splitlines()
    if not lines or lines[0] != "---" or "---" not in lines[1:]:
        return {}, text, {}
    end = lines.index("---", 1)
    meta, raw, key = {}, {}, ""
    for line in lines[1:end]:
        name, colon, value = line.partition(":")
        if colon and line[:1] not in (" ", "\t", "-") and name.strip():
            key = name.strip()
            meta[key] = value.strip()
            raw[key] = [line]
        else:
            raw.setdefault(key, []).append(line)       # a continuation of the key above, or a stray line
    return meta, "\n".join(lines[end + 1:]).strip() + "\n", raw


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def add(cfg, name, when, route, body, model=None, replace=False, now=None):
    _check(name)
    path = folder(cfg) / f"{name}.md"
    if path.exists():
        if not replace:
            raise SystemExit(f"hk process: {name!r} exists; rewrite it with --replace")
        config_mod.backup(path)
    meta = {"name": name, "when": when, "route": route, "model": model or "", "created": _iso(now), "used": 0,
            "last_used": ""}
    _write(path, _render(meta, body or ""))
    return path


def _all(cfg):
    d = folder(cfg)
    if not d.is_dir():
        return []
    out = []
    for f in sorted(d.glob("*.md")):
        try:
            meta, body, _ = _parse(f)
        except OSError:         # a directory, a broken link, an editor's lock file
            continue
        meta.setdefault("name", f.stem)
        out.append((meta, body))
    return out


def _row(meta, score=None):
    row = {k: meta.get(k, "") for k in ("name", "when", "route", "model")}
    row["used"] = int(meta["used"]) if str(meta.get("used", "")).isdigit() else 0
    row["last_used"] = meta.get("last_used", "")
    if score is not None:
        row["score"] = score
    return row


def find(cfg, words):
    words = [w.casefold() for w in words if w.strip()]
    hits = []
    for meta, body in _all(cfg):
        fields = {"name": meta.get("name", ""), "when": meta.get("when", ""), "body": body}
        score = sum(weight for w in words for key, weight in WEIGHTS if w in fields[key].casefold())
        if score:
            hits.append(_row(meta, score))
    return sorted(hits, key=lambda r: (-r["score"], r["name"]))[:LIMIT]


def show(cfg, name, now=None):
    _check(name)
    path = folder(cfg) / f"{name}.md"
    if not path.is_file():
        raise SystemExit(f"hk process: no process named {name!r} (hk process list)")
    meta, body, raw = _parse(path)
    meta["name"] = meta.get("name") or name     # a hand-written file keeps the name find showed for it
    meta["used"] = (int(meta["used"]) if str(meta.get("used", "")).isdigit() else 0) + 1
    meta["last_used"] = _iso(now)
    text = _render(meta, body, raw)
    _write(path, text)
    return text


def listing(cfg):
    return [_row(meta) for meta, _ in _all(cfg)]


def cli(cfg, a):
    import json
    if a.action == "add":
        if not a.when or not a.route:
            raise SystemExit("hk process add: --when and --route are required")
        if a.file:
            body = Path(a.file).read_text(encoding="utf-8")
        elif sys.stdin.isatty():
            raise SystemExit("hk process add: give the brief with --file or on stdin (a pipe), not from a terminal")
        else:
            body = sys.stdin.read()
        if not body.strip():
            raise SystemExit("hk process add: the brief is empty; give it with --file or on stdin")
        path = add(cfg, a.name, a.when, a.route, body, model=a.model, replace=a.replace)
        print(f"process written: {path}")
        return 0
    if a.action == "find":
        rows = find(cfg, [a.name, *a.words] if a.name else a.words)
        if a.json:
            print(json.dumps(rows, ensure_ascii=False, indent=2))
        elif not rows:
            print("no process matches; when you solve it, write one with hk process add")
        else:
            for r in rows:
                print(f"{r['name']} (score {r['score']}, used {r['used']}): {r['when']} -> {r['route']}")
        return 0
    if a.action == "show":
        if not a.name:
            raise SystemExit("hk process show: name a process")
        print(show(cfg, a.name), end="")
        return 0
    rows = listing(cfg)
    if a.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
    elif not rows:
        print(f"no processes yet in {folder(cfg)}")
    else:
        for r in rows:
            print(f"{r['name']} (used {r['used']}): {r['when']} -> {r['route']}")
    return 0
