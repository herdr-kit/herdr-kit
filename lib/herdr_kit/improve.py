# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`hk improve`: HQ's ledger of the improvements it proposes and carries out.

One append-only JSONL file, `<hq_dir>/improvements.jsonl`: an `add` event opens an item, a `close` event ends it as
done or dropped. `list` folds the events per id, open items first, and sums up the week."""
import calendar
import contextlib
import fcntl
import json
import time
from pathlib import Path

WEEK = 7 * 86400


def path(cfg):
    return Path(cfg.hq_dir) / "improvements.jsonl"


def _day(now):
    return time.strftime("%Y%m%d", time.gmtime(now))


def _iso(now):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now))


def _events(cfg):
    try:
        text = path(cfg).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return []
    out = []
    for raw in text.splitlines():
        try:
            e = json.loads(raw)
        except ValueError:
            continue
        if isinstance(e, dict) and e.get("id") and e.get("event") in ("add", "close"):
            out.append(e)
    return out


def _append(cfg, event):
    p = path(cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a+b") as f:
        f.seek(0, 2)
        lead = b""
        if f.tell():
            f.seek(-1, 2)
            lead = b"" if f.read(1) == b"\n" else b"\n"   # a hand edit left no final newline
        f.write(lead + (json.dumps(event, ensure_ascii=False) + "\n").encode("utf-8"))


@contextlib.contextmanager
def _locked(cfg):
    """Hold an exclusive lock on the ledger, so two adds never read the same count and take the same id."""
    p = path(cfg)
    p.parent.mkdir(parents=True, exist_ok=True)
    with open(p, "a") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        yield


def add(cfg, title, why, signal="", now=None):
    if not (title or "").strip():
        raise SystemExit("hk improve add: give the improvement a title")
    if not (why or "").strip():
        raise SystemExit("hk improve add: --why is required (the evidence that it is worth doing)")
    now = time.time() if now is None else now
    day = _day(now)
    with _locked(cfg):
        used = sum(1 for e in _events(cfg) if e["event"] == "add" and e["id"].startswith(day + "-"))
        ident = f"{day}-{used + 1}"
        _append(cfg, {"event": "add", "id": ident, "at": _iso(now), "title": title.strip(), "why": why.strip(),
                      "signal": (signal or "").strip()})
    return ident


def items(cfg):
    out = {}
    for e in _events(cfg):
        if e["event"] == "add" and e["id"] not in out:
            out[e["id"]] = {"id": e["id"], "status": "open", "opened": e.get("at", ""), "closed": "",
                            "title": e.get("title", ""), "why": e.get("why", ""), "signal": e.get("signal", ""),
                            "result": ""}
        elif e["event"] == "close" and e["id"] in out and out[e["id"]]["status"] == "open":
            out[e["id"]].update(status=e.get("status") or "done", closed=e.get("at", ""), result=e.get("result", ""))
    return list(out.values())


def close(cfg, ident, result, dropped=False, now=None):
    found = next((i for i in items(cfg) if i["id"] == ident), None)
    if found is None:
        raise SystemExit(f"hk improve close: no improvement {ident!r} (hk improve list)")
    if found["status"] != "open":
        raise SystemExit(f"hk improve close: {ident} is already closed ({found['status']})")
    if not (result or "").strip():
        raise SystemExit("hk improve close: --result is required (what changed, or why it was dropped)")
    now = time.time() if now is None else now
    _append(cfg, {"event": "close", "id": ident, "at": _iso(now), "result": result.strip(),
                  "status": "dropped" if dropped else "done"})


def _epoch(iso):
    try:
        return float(calendar.timegm(time.strptime(iso, "%Y-%m-%dT%H:%M:%SZ")))
    except (TypeError, ValueError):
        return 0.0


def cli(cfg, a):
    if a.action == "add":
        print(add(cfg, " ".join(a.text), a.why, signal=a.signal))
        return 0
    if a.action == "close":
        if len(a.text) != 1:
            raise SystemExit("hk improve close: name one id")
        close(cfg, a.text[0], a.result, dropped=a.dropped)
        return 0
    if a.days < 1:
        raise SystemExit("hk improve list: --days must be 1 or more")
    since = time.time() - a.days * 86400
    rows = [i for i in items(cfg) if i["status"] == "open" or _epoch(i["closed"]) >= since]
    if a.open:
        rows = [i for i in rows if i["status"] == "open"]
    rows.sort(key=lambda i: (i["status"] != "open", i["id"]))
    if a.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    for i in rows:
        tail = f" -> {i['result']}" if i["result"] else (f" (signal: {i['signal']})" if i["signal"] else "")
        print(f"{i['id']}  {i['status']:7s}  {i['title']}: {i['why']}{tail}")
    week = time.time() - WEEK
    done = sum(1 for i in items(cfg) if i["status"] == "done" and _epoch(i["closed"]) >= week)
    dropped = sum(1 for i in items(cfg) if i["status"] == "dropped" and _epoch(i["closed"]) >= week)
    opened = sum(1 for i in items(cfg) if i["status"] == "open")
    print(f"this week: {done} done, {dropped} dropped, {opened} open")
    return 0
