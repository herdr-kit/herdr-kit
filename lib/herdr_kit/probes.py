# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The probes of the alarm bridge (`[[alarm_bridge.probe]]`): a health URL read without credentials, and what its answer
says. The answer is another server's text, so none of it goes into a message or a log line: a problem names only fields
and values from the config, HTTP codes and the numbers of the `same` fields and of number fields of `equals`."""
import json
import math
import time
import urllib.error
import urllib.request
from datetime import datetime

from .compact import iso

TIMEOUT = 10.0               # seconds for one read
BODY_MAX = 64 * 1024         # bytes of an answer read
NUMBER_MAX = 10 ** 12        # a `same` field beyond this (or not finite) is no number
AHEAD_MAX = 5 * 60           # seconds a `rising` time may be ahead of this clock


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch(url):
    """(HTTP status, at most BODY_MAX + 1 bytes of the body), or (None, b"") when no answer came: the name, the
    connection, TLS or the time limit failed. A redirect is not followed: its status is the answer."""
    opener = urllib.request.build_opener(_NoRedirect)
    request = urllib.request.Request(url, headers={"User-Agent": "herdr-kit", "Accept": "application/json"})
    deadline = time.monotonic() + TIMEOUT
    try:
        with opener.open(request, timeout=TIMEOUT) as answer:
            body = b""
            while len(body) <= BODY_MAX:
                if time.monotonic() > deadline:
                    return None, b""
                chunk = answer.read1(BODY_MAX + 1 - len(body))
                if not chunk:
                    break
                body += chunk
            return answer.status, body
    except urllib.error.HTTPError as err:
        err.close()
        return err.code, b""
    except Exception:       # noqa: BLE001 - urllib, socket, TLS and http.client raise unrelated types
        return None, b""


def _number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and abs(v) <= NUMBER_MAX


def _mark(v) -> float | None:
    """Epoch seconds of a `rising` value: a number of seconds or an ISO 8601 time with a zone, else None."""
    if isinstance(v, str) and len(v) <= 40:
        try:
            at = datetime.fromisoformat(v)
            v = at.timestamp() if at.tzinfo else None
        except (ValueError, OverflowError):
            return None
    return float(v) if _number(v) else None


def _result(problem=None, gap=None, offline=False):
    return {"offline": offline, "problem": problem, "gap": gap}


def read(probe, get=fetch, now=None) -> dict:
    """One read of `probe`: {"offline", "problem", "gap"}. `problem` is None for a good answer. `gap` is the sum of the
    differences of the `same` pairs and of the number fields of `equals` from their values, None when one of them could
    not be read. `offline` (neither `url` nor `reference_url` could be reached) is no statement about the service. A
    probe with `rising` fields also gets "marks": {field: epoch seconds} of the ones that are not null, when the answer
    is a JSON object."""
    status, body = get(probe["url"])
    if status is None:
        if get(probe["reference_url"])[0] is None:
            return _result(offline=True)
        return _result("no connection")
    if status != 200:
        return _result(f"redirect (HTTP {status})" if 300 <= status < 400 else f"HTTP {status}")
    if len(body) > BODY_MAX:
        return _result("answer over 64 KiB")
    try:
        doc = json.loads(body)
    except (ValueError, RecursionError):
        doc = None
    if not isinstance(doc, dict):
        return _result("not a JSON object")
    problems, gap, whole = [], 0, True
    for field, want in probe["equals"].items():
        number = _number(want)
        if field not in doc:
            problems.append(f"field {field} missing")
            whole = whole and not number
        elif number and not _number(doc[field]):
            problems.append(f"field {field} is not a number")
            whole = False
        elif number and doc[field] != want:           # a count that should be 0, say: it widens the gap too
            problems.append(f"{field} {doc[field]}, not {want}")
            gap += abs(doc[field] - want)
        elif not number and (type(doc[field]) is not type(want) or doc[field] != want):
            problems.append(f"field {field} is not {want!r}")
    for pair in probe["same"]:
        bad = [f"field {f} missing" if f not in doc else f"field {f} is not a number" for f in pair
               if f not in doc or not _number(doc[f])]
        if bad:
            problems += bad
            whole = False
        elif doc[pair[0]] != doc[pair[1]]:
            problems.append(f"{pair[0]} {doc[pair[0]]}, {pair[1]} {doc[pair[1]]}")
            gap += abs(doc[pair[0]] - doc[pair[1]])
    marks = {}
    for field in probe.get("rising") or []:
        if field not in doc:
            problems.append(f"field {field} missing")
        elif doc[field] is not None:
            mark = _mark(doc[field])
            if mark is None:
                problems.append(f"field {field} is not a time")
            elif mark > (time.time() if now is None else now) + AHEAD_MAX:
                problems.append(f"field {field} is in the future")       # kept, it would hide every later one
            else:
                marks[field] = mark
    got = _result("; ".join(problems) or None, gap if whole else None)
    if probe.get("rising"):
        got["marks"] = marks
    return got


# --- the alarms -------------------------------------------------------------------------------------------------------

PREFIX = "probe:"


def is_probe(key) -> bool:
    return str(key).startswith(PREFIX)


def _emit(cfg, probe, action, now, emit, **extra):
    from . import alarmbridge as ab              # it imports this module
    emit({"at": iso(now), "action": action, "key": PREFIX + probe["name"], "agent": probe["agent"],
          "pool": ab.alarm_pools(cfg, {"owner": probe["agent"]})[0], **extra})


def _record(probe, st, got, now):
    name = probe["name"]
    return {"kind": "probe", "repo": name, "workflow": None, "owner": probe["agent"], "url": probe["url"],
            "title": got["problem"], "raised": st["first_bad"], "opened": now, "woken": [], "to": [], "escalated": None,
            "reacted": None, "fixed": None, "recurrences": 0, "linked": None, "backlog": False, "blocked": {},
            "gap": got["gap"] or 0, **({"marks": got.get("marks", {})} if probe.get("rising") else {})}


def _keep(cfg, probe, st, got, alarms, now, emit):
    """What the read `got` of `probe` does to its counts (`st`) and its alarm."""
    from . import alarmbridge as ab              # it imports this module
    key, after = PREFIX + probe["name"], probe["after"]
    if got["offline"]:                           # no statement about the service: every count starts again
        if st.get("offline") is None:
            st["offline"] = now
            _emit(cfg, probe, "alarm_probe_offline", now, emit)
        st.update(bad=0, good=0, high=0, first_bad=None, first_good=None)
        return
    if st.get("offline") is not None:
        _emit(cfg, probe, "alarm_probe_online", now, emit, seconds=max(0, now - st["offline"]))
        st["offline"] = None
    rec = alarms.get(key)
    live = rec is not None and ab._open(rec)
    if live:
        rec["owner"], rec["url"] = probe["agent"], probe["url"]
    if got["problem"] is None:
        st["good"] = st.get("good", 0) + 1
        if st["good"] == 1:
            st["first_good"] = now
        st.update(bad=0, high=0, first_bad=None)
        if live and st["good"] >= after:
            ab.mark_fixed(alarms, key, st["first_good"], now, "probe", cfg=cfg, emit=emit)
        return
    st.update(good=0, first_good=None)
    st["bad"] = st.get("bad", 0) + 1
    if st["bad"] == 1 or st.get("first_bad") is None:
        st["first_bad"] = now
    if not live:
        if st["bad"] >= after:
            if rec is not None:
                ab._detach(alarms, key)
            alarms[key] = _record(probe, st, got, now)
        return
    rec["title"] = got["problem"]
    kept, marks = rec.get("marks") or {}, got.get("marks") or {}
    later = {f: m for f, m in marks.items() if f not in kept or m > kept[f]}
    wider = got["gap"] is not None and got["gap"] > rec.get("gap", 0)
    if not (wider or later):
        st["high"] = 0
        return
    st["high"] = st.get("high", 0) + 1
    if st["high"] >= after:          # more is down than was reported, or something newer: woken as new, also after a reaction
        if later:
            rec["marks"] = {**kept, **later}
        rec.update(gap=rec.get("gap", 0) if got["gap"] is None else got["gap"], woken=[], to=[], escalated=None,
                   reacted=None, blocked={}, recurrences=rec.get("recurrences", 0) + 1)
        rec.pop("reescalated", None)
        rec.pop("recurred", None)
        st["high"] = 0


def offline(state, cfg) -> list[dict]:
    """[{"name", "agent", "since"}] of the configured probes that are offline by the state."""
    table = state.get("probes") if isinstance(state.get("probes"), dict) else {}
    return [{"name": p["name"], "agent": p["agent"], "since": table[p["name"]]["offline"]}
            for p in cfg.alarm_bridge["probes"]
            if isinstance(table.get(p["name"]), dict) and table[p["name"]].get("offline") is not None]


def apply(cfg, state, alarms, now, get, emit) -> list[dict]:
    """One read of every configured probe, applied to its counts (`state["probes"]`) and to the alarms; the alarm of a
    probe no longer configured ends (`probe removed`). Returns one {"name", "agent", "reading"} per probe, `reading`
    "ok", "offline" or the problem."""
    from . import alarmbridge as ab              # it imports this module
    configured = cfg.alarm_bridge["probes"]
    keys = {PREFIX + p["name"] for p in configured}
    for key in sorted(k for k in alarms if is_probe(k) and k not in keys):
        if ab._open(alarms[key]):
            ab.drop(alarms, key, "probe removed", now, cfg=cfg, emit=emit)
        else:
            del alarms[key]
    known = state.get("probes") if isinstance(state.get("probes"), dict) else {}
    state["probes"] = table = {}
    readings = []
    for probe in configured:
        name = probe["name"]
        st = dict(known[name]) if isinstance(known.get(name), dict) else {}
        table[name] = st
        try:
            got = read(probe, get, now)
        except Exception as err:     # noqa: BLE001 - one probe stops neither the others nor the GitHub sources
            _emit(cfg, probe, "alarm_bridge_failed", now, emit, step="probe", error=f"{type(err).__name__}: {err}"[:300])
            continue
        readings.append({"name": name, "agent": probe["agent"],
                         "reading": "offline" if got["offline"] else got["problem"] or "ok"})
        _keep(cfg, probe, st, got, alarms, now, emit)
    return readings
