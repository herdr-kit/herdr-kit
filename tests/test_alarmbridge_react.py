# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""alarm-bridge reaction and follow-up: an issue timeline or a rerun/dispatch as the reaction, a closed issue as its
fix, recurrences, the rewake and the one escalation, each recorded only when delivered (no real gh, no real inbox)."""
import re

import pytest
from test_alarmbridge_runs import RUN_KEY, WORKFLOWS, run_url, set_runs, wrun
from test_alarmbridge_tick import NOW, World, issue, make_cfg, ts, walled_cfg

from herdr_kit import alarmbridge as ab, repohygiene as rh

H = 3600.0
M = 60.0
DAY = 86400.0
ISSUE_KEY = "issue:acme/widgets#7"


class RWorld(World):
    """World with an issue timeline (`timelines`: {n: [event]}) and an issue read (`states`: {n: issue}); `fail_issue`
    holds the numbers whose read fails."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.timelines, self.states, self.fail_issue = {}, {}, set()
        self.issue_error = "gh api: exit 1"

    def run(self, args):
        line = " ".join(args)
        m = re.fullmatch(r"api repos/acme/widgets/issues/(\d+)(/timeline\?per_page=100 --paginate)?", line)
        if not m:
            return super().run(args)
        ab.check_read_only(args)
        self.calls.append(line)
        n = int(m.group(1))
        if m.group(2):
            return list(self.timelines.get(n, []))
        if n in self.fail_issue:
            raise rh.GhError(self.issue_error)
        return self.states[n]


def rworld(tmp_path, monkeypatch, issues=(), runs=(), present=("agent-a", "agent-hq"), **kw):
    w = RWorld(tmp_path, monkeypatch, list(issues), repos=("widgets",), present=present, **kw)
    w.workflows = {"acme/widgets": list(WORKFLOWS)}
    w.runs = {("acme/widgets", 11): list(runs)}
    return w


def woken(tmp_path, monkeypatch, cfg=None, **kw):
    """Issue #7 (opened an hour ago) woken at NOW."""
    w = rworld(tmp_path, monkeypatch, [issue(7)], **kw)
    cfg = cfg or make_cfg()
    w.tick(cfg)
    assert len(w.sent) == 1 and w.rec(ISSUE_KEY)["woken"] == [NOW]
    return w, cfg


def ev(event, who, at, user=False, assoc="MEMBER", source="acme/other", author=None):
    """A timeline event as GitHub serves it: a comment carries the commenter's `author_association`, a cross-reference
    the repository, the author (`author`, the one who made the reference by default) and the `author_association` of
    its source issue (a trusted one by default)."""
    e = {"event": event, ("user" if user else "actor"): {"login": who}, "created_at": ts(at)}
    if event == "commented" and assoc:
        e["author_association"] = assoc
    if event == "cross-referenced":
        e["source"] = {"type": "issue", "issue": {"number": 3, "repository": {"full_name": source},
                                                   "user": {"login": author or who},
                                                   **({"author_association": assoc} if assoc else {})}}
    return e


def touch(w, n, at):
    for it in w.issues:
        if it["number"] == n:
            it["updated_at"] = ts(at)


def closed(at, by="alice", labels=("agent-alert",)):
    return {"state": "closed", "closed_at": ts(at), "closed_by": {"login": by}, "labels": [{"name": x} for x in labels]}


def opened(labels=("agent-alert",)):
    return {"state": "open", "closed_at": None, "closed_by": None, "labels": [{"name": x} for x in labels]}


def timeline_calls(w):
    return [c for c in w.calls if c.endswith("--paginate")]


def issue_calls(w):
    return [c for c in w.calls if re.fullmatch(r"api repos/acme/widgets/issues/\d+", c)]


def to_agent(w, name):
    return [s for s in w.sent if s[0].endswith("/" + name)]


def test_a_comment_stops_the_rewake(tmp_path, monkeypatch):
    w, cfg = woken(tmp_path, monkeypatch)
    w.timelines[7] = [ev("commented", "alice", NOW + 10 * M)]
    touch(w, 7, NOW + 10 * M)
    w.tick(cfg, NOW + 15 * M)
    assert w.rec(ISSUE_KEY)["reacted"] == {"at": NOW + 10 * M, "how": "commented", "by": "alice"}
    (line,) = w.actions("alarm_reacted")
    assert (line["key"], line["how"], line["by"], line["agent"], line["pool"]) == (
        ISSUE_KEY, "commented", "alice", "agent-a", "default")
    assert line["seconds"] == NOW + 10 * M - (NOW - H) and "backlog" not in line
    w.tick(cfg, NOW + 61 * M)
    assert len(w.sent) == 1 and w.actions("alarm_rewoken") == []


@pytest.mark.parametrize("event,who,counts", [
    *[(e, who, True) for e in ("commented", "assigned", "labeled", "cross-referenced", "closed")
      for who in ("alice", "acme-agent[bot]", "app/acme-agent")],
    *[(e, "alice", False) for e in ("unlabeled", "subscribed", "mentioned")]])
def test_issue_events_that_count(tmp_path, monkeypatch, event, who, counts):
    assert ab.REACTION_EVENTS == {"commented", "assigned", "labeled", "cross-referenced", "closed"}
    w, cfg = woken(tmp_path, monkeypatch)
    w.timelines[7] = [ev(event, who, NOW + 10 * M)]
    touch(w, 7, NOW + 10 * M)
    w.tick(cfg, NOW + 15 * M)
    rec = w.rec(ISSUE_KEY)
    if counts:
        assert rec["reacted"] == {"at": NOW + 10 * M, "how": event, "by": ab.actor(who)}
        assert len(w.actions("alarm_reacted")) == 1
    else:
        assert rec["reacted"] is None and w.actions("alarm_reacted") == []
    assert rec["fixed"] == (NOW + 10 * M if event == "closed" else None)


def test_bot_comment_is_a_recurrence_not_a_reaction(tmp_path, monkeypatch):
    w, cfg = woken(tmp_path, monkeypatch)
    w.timelines[7] = [ev("commented", "github-actions[bot]", NOW + 5 * M),
                      ev("commented", "app/github-actions", NOW + 6 * M, user=True)]
    touch(w, 7, NOW + 6 * M)
    w.tick(cfg, NOW + 10 * M)
    rec = w.rec(ISSUE_KEY)
    assert rec["recurrences"] == 2 and rec["reacted"] is None and len(w.sent) == 1
    w.timelines[7].append(ev("commented", "github-actions[bot]", NOW + 12 * M))
    touch(w, 7, NOW + 12 * M)
    w.tick(cfg, NOW + 15 * M)                                       # what was read before is not counted again
    assert w.rec(ISSUE_KEY)["recurrences"] == 3 and w.actions("alarm_reacted") == [] and len(w.sent) == 1


def test_activity_before_the_first_wake_is_not_a_reaction(tmp_path, monkeypatch):
    w, cfg = woken(tmp_path, monkeypatch)
    w.timelines[7] = [ev("commented", "alice", NOW - 30 * M), ev("labeled", "alice", NOW - 20 * M),
                      ev("commented", "github-actions[bot]", NOW + 5 * M)]
    touch(w, 7, NOW + 5 * M)
    w.tick(cfg, NOW + 10 * M)
    assert w.rec(ISSUE_KEY)["reacted"] is None and w.actions("alarm_reacted") == []

    (tmp_path / "x").mkdir()                                       # read while the wake was blocked, woken later
    w2 = rworld(tmp_path / "x", monkeypatch, [issue(7)], present=())
    w2.tick(cfg)
    w2.timelines[7] = [ev("commented", "alice", NOW + 2 * M)]
    touch(w2, 7, NOW + 2 * M)
    w2.tick(cfg, NOW + 5 * M)
    assert len(timeline_calls(w2)) == 1 and w2.sent == []
    w2.present = {"agent-a"}
    w2.tick(cfg, NOW + 10 * M)
    w2.timelines[7].append(ev("commented", "github-actions[bot]", NOW + 12 * M))
    touch(w2, 7, NOW + 12 * M)
    w2.tick(cfg, NOW + 15 * M)
    assert w2.rec(ISSUE_KEY)["woken"] == [NOW + 10 * M] and w2.rec(ISSUE_KEY)["reacted"] is None


def test_the_timeline_is_read_only_when_updated_changes(tmp_path, monkeypatch):
    w = rworld(tmp_path, monkeypatch, [issue(7)])
    cfg = make_cfg()
    w.tick(cfg)
    assert timeline_calls(w) == []
    touch(w, 7, NOW + M)
    w.tick(cfg, NOW + 5 * M)
    w.tick(cfg, NOW + 10 * M)
    assert timeline_calls(w) == ["api repos/acme/widgets/issues/7/timeline?per_page=100 --paginate"]


def test_no_reaction_rewake_then_escalation_then_silence(tmp_path, monkeypatch):
    w, cfg = woken(tmp_path, monkeypatch)
    res = w.tick(cfg, NOW + 60 * M)
    assert len(w.sent) == 2
    to, text, wake = w.sent[1]
    assert (to, wake) == ("sess/agent-a", True) and text.startswith("[wake:ALARM] again: 1 alarm(s): acme/widgets #7")
    assert res["sent"][0]["mode"] == "again" and res["sent"][0]["keys"] == [ISSUE_KEY]
    rec = w.rec(ISSUE_KEY)
    assert rec["woken"] == [NOW, NOW + 60 * M] and rec["to"] == ["sess/agent-a", "sess/agent-a"]
    w.tick(cfg, NOW + 90 * M)
    assert len(w.sent) == 2
    res = w.tick(cfg, NOW + 120 * M)
    assert len(w.sent) == 3
    to, text, wake = w.sent[2]
    assert to == "sess/agent-hq" and wake is True
    assert text.startswith("[wake:ALARM] escalation: 1 alarm(s) without a reaction for 120 min: acme/widgets #7")
    (line,) = [x for x in text.splitlines() if ISSUE_KEY in x and x.startswith("- ")]
    assert "owner agent-a" in line and "not running" not in line and "another pool" not in line
    assert res["sent"] == [{"to": "sess/agent-hq", "keys": [ISSUE_KEY], "mode": "escalation", "text": text}]
    rec = w.rec(ISSUE_KEY)
    assert rec["escalated"] == NOW + 120 * M and rec["woken"] == [NOW, NOW + 60 * M]
    w.tick(cfg, NOW + 180 * M)
    w.tick(cfg, NOW + 300 * M)
    assert len(w.sent) == 3
    (rewoken,) = w.actions("alarm_rewoken")
    assert (rewoken["key"], rewoken["to"], rewoken["agent"]) == (ISSUE_KEY, "sess/agent-a", "agent-a")
    (escalated,) = w.actions("alarm_escalated")
    assert (escalated["key"], escalated["to"], escalated["pool"]) == (ISSUE_KEY, "sess/agent-hq", "default")


def test_the_rewake_goes_to_whoever_runs_now(tmp_path, monkeypatch):
    w, cfg = woken(tmp_path, monkeypatch, make_cfg(escalate_minutes=300))
    w.present = {"agent-hq"}
    w.tick(cfg, NOW + 60 * M)
    to, text, _ = w.sent[1]
    assert to == "sess/agent-hq" and text.startswith("[wake:ALARM] again: ") and "owner agent-a not running" in text
    w.present = {"agent-a", "agent-hq"}
    w.tick(cfg, NOW + 120 * M)
    to, text, _ = w.sent[2]
    assert to == "sess/agent-a" and "owner agent-a" not in text
    assert w.rec(ISSUE_KEY)["to"] == ["sess/agent-a", "sess/agent-hq", "sess/agent-a"]


def blocked_escalation(tmp_path, monkeypatch, reason):
    """Woken at NOW and rewoken at NOW+60 by agent-a, with the escalation to come blocked for `reason`."""
    cfg = walled_cfg() if reason == "wall" else make_cfg(notify="" if reason == "no notify" else "agent-hq")
    w = rworld(tmp_path, monkeypatch, [issue(7)], present=("agent-a",) if reason == "notify not running" else
               ("agent-a", "agent-hq"))
    w.sessions = {"agent-a": "s1", "agent-hq": "s2"} if reason == "wall" else {}
    w.good = w.answer

    def answer(to, body, wake):
        if to.endswith("/agent-hq") and reason.startswith("send"):
            if reason == "send raises":
                raise RuntimeError("inbox down")
            return None, "x"
        return w.good(to, body, wake)
    w.answer = answer
    w.tick(cfg)
    w.tick(cfg, NOW + 60 * M)
    assert len(to_agent(w, "agent-a")) == 2
    return w, cfg


def unblock(w, cfg, reason):
    if reason == "wall":
        w.sessions["agent-hq"] = "s1"
    elif reason == "no notify":
        cfg.alarm_bridge["notify"] = "agent-hq"
    elif reason == "notify not running":
        w.present.add("agent-hq")
    else:
        w.answer = w.good


@pytest.mark.parametrize("reason", ["wall", "no notify", "notify not running", "send none", "send raises"])
@pytest.mark.parametrize("then", ["removed", "reaction"])
def test_a_blocked_escalation_is_retried_not_recorded(tmp_path, monkeypatch, reason, then):
    """Until an escalation is delivered the incident keeps its rewakes, at their cadence from the last wake, to whoever
    the wake rule picks; the escalation is tried again every pass and never recorded while it is blocked."""
    w, cfg = blocked_escalation(tmp_path, monkeypatch, reason)
    key = "send failed" if reason.startswith("send") else reason
    for minutes in (120, 125, 130, 180):
        res = w.tick(cfg, NOW + minutes * M)
        assert {"key": ISSUE_KEY, "reason": key, "what": "escalation", "agent": "agent-a"} in res["blocked"]
    rec = w.rec(ISSUE_KEY)
    assert rec["escalated"] is None and key in rec["blocked"]["escalation"]
    assert rec["woken"] == [NOW, NOW + 60 * M, NOW + 120 * M, NOW + 180 * M]          # the rewakes go on at 60 min
    (line,) = w.actions("alarm_escalation_blocked")
    assert (line["key"], line["reason"], line["agent"]) == (ISSUE_KEY, key, "agent-a")
    owner = to_agent(w, "agent-a")
    assert len(owner) == 4 and all(text.startswith("[wake:ALARM] again: 1 alarm(s): ") for _, text, _ in owner[1:])
    assert len(w.actions("alarm_rewoken")) == 3 and w.actions("alarm_escalated") == []
    if reason.startswith("send"):
        at = [e["at"] for e in w.actions("alarm_bridge_failed")]
        assert at == [ab.iso(NOW + m * M) for m in (120, 180)]                    # one line an hour
        assert [e["step"] for e in w.actions("alarm_bridge_failed")] == ["send"] * 2
    unblock(w, cfg, reason)
    if then == "removed":
        w.tick(cfg, NOW + 185 * M)
        assert to_agent(w, "agent-hq")[-1][1].startswith("[wake:ALARM] escalation: 1 alarm(s) without a reaction")
        rec = w.rec(ISSUE_KEY)
        assert rec["escalated"] == NOW + 185 * M and rec["blocked"] == {} and len(w.actions("alarm_escalated")) == 1
        sent = len(w.sent)
        w.tick(cfg, NOW + 250 * M)                     # a rewake would be due at 240: a delivered escalation ends them
        assert len(w.sent) == sent
    else:
        w.timelines[7] = [ev("commented", "alice", NOW + 181 * M)]
        touch(w, 7, NOW + 181 * M)
        sent = len(w.sent)
        w.tick(cfg, NOW + 185 * M)
        w.tick(cfg, NOW + 250 * M)
        assert len(w.sent) == sent and w.rec(ISSUE_KEY)["escalated"] is None and w.actions("alarm_escalated") == []
        assert w.rec(ISSUE_KEY)["reacted"]["how"] == "commented"


def test_an_escalation_in_the_mailbox_is_recorded(tmp_path, monkeypatch):
    w, cfg = woken(tmp_path, monkeypatch)
    w.tick(cfg, NOW + 60 * M)
    w.answer = lambda to, body, wake: ({"id": "m"}, "x")
    w.tick(cfg, NOW + 120 * M)
    assert w.rec(ISSUE_KEY)["escalated"] == NOW + 120 * M and len(w.actions("alarm_escalated")) == 1
    (failed,) = w.actions("alarm_bridge_failed")
    assert failed["delivered"] == "mailbox" and failed["to"] == "sess/agent-hq"
    w.tick(cfg, NOW + 125 * M)
    assert len(w.sent) == 3


def test_a_blocked_rewake_is_not_recorded(tmp_path, monkeypatch):
    w, cfg = woken(tmp_path, monkeypatch)
    w.present = set()
    res = w.tick(cfg, NOW + 60 * M)
    assert len(w.sent) == 1 and res["blocked"] == [{"key": ISSUE_KEY, "reason": "nobody running", "what": "wake",
                                                   "agent": "agent-a"}]
    assert w.rec(ISSUE_KEY)["woken"] == [NOW] and w.actions("alarm_rewoken") == []
    (line,) = w.actions("alarm_wake_blocked")
    assert line["reason"] == "nobody running"
    w.present = {"agent-a", "agent-hq"}
    w.tick(cfg, NOW + 65 * M)
    to, text, _ = w.sent[1]
    assert to == "sess/agent-a" and text.startswith("[wake:ALARM] again: ")
    rec = w.rec(ISSUE_KEY)
    assert rec["woken"] == [NOW, NOW + 65 * M] and rec["blocked"] == {} and len(w.actions("alarm_rewoken")) == 1


@pytest.mark.parametrize("by,reacts", [("alice", True), ("github-actions[bot]", False), ("app/github-actions", False)])
def test_a_closed_issue_is_fixed(tmp_path, monkeypatch, by, reacts):
    w, cfg = woken(tmp_path, monkeypatch)
    w.issues = []
    w.states[7] = closed(NOW + 30 * M, by=by)
    w.tick(cfg, NOW + 35 * M)
    assert w.rec(ISSUE_KEY)["fixed"] == NOW + 30 * M
    (fixed,) = w.actions("alarm_fixed")
    assert (fixed["key"], fixed["how"], fixed["seconds"]) == (ISSUE_KEY, "closed", NOW + 30 * M - (NOW - H))
    if reacts:
        (line,) = w.actions("alarm_reacted")
        assert (line["how"], line["by"], line["seconds"]) == ("closed", "alice", NOW + 30 * M - (NOW - H))
    else:
        assert w.actions("alarm_reacted") == [] and w.rec(ISSUE_KEY)["reacted"] is None
    w.tick(cfg, NOW + 90 * M)
    assert len(w.sent) == 1 and len(issue_calls(w)) == 1 and len(w.actions("alarm_fixed")) == 1


def test_open_with_the_label_stays(tmp_path, monkeypatch):
    w, cfg = woken(tmp_path, monkeypatch)
    before = w.rec(ISSUE_KEY)
    w.issues = []
    w.states[7] = opened(labels=("bug", "Agent-Alert"))
    w.tick(cfg, NOW + 5 * M)
    assert w.rec(ISSUE_KEY) == before and len(issue_calls(w)) == 1
    assert w.actions("alarm_dropped") == [] and w.actions("alarm_fixed") == []


def test_open_without_the_label_ends_the_alarm(tmp_path, monkeypatch):
    w, cfg = woken(tmp_path, monkeypatch)
    w.issues = []
    w.states[7] = opened(labels=("bug",))
    w.tick(cfg, NOW + 5 * M)
    assert ISSUE_KEY not in w.state()["alarms"]
    (line,) = w.actions("alarm_dropped")
    assert (line["key"], line["reason"]) == (ISSUE_KEY, "unlabelled") and w.actions("alarm_fixed") == []


@pytest.mark.parametrize("error", [
    "gh api repos/acme/widgets/issues/7: exit 1: gh: Not Found (HTTP 404)",
    "gh api repos/acme/widgets/issues/7: exit 1: gh: This issue was deleted (HTTP 410)"])
def test_a_deleted_or_transferred_issue_ends_the_alarm(tmp_path, monkeypatch, error):
    w, cfg = woken(tmp_path, monkeypatch)
    w.issues = []
    w.fail_issue, w.issue_error = {7}, error
    res = w.tick(cfg, NOW + 5 * M)
    assert ISSUE_KEY not in w.state()["alarms"] and res["failed"] == []
    (line,) = w.actions("alarm_dropped")
    assert (line["key"], line["reason"], line["agent"]) == (ISSUE_KEY, "issue gone", "agent-a")
    assert w.actions("alarm_bridge_failed") == [] and w.actions("alarm_fixed") == []
    w.tick(cfg, NOW + 10 * M)
    assert len(issue_calls(w)) == 1                                         # it is not read again


@pytest.mark.parametrize("error", [
    "gh api repos/acme/widgets/issues/7: exit 1: gh: Server Error (HTTP 500)",
    "gh api repos/acme/widgets/issues/7: exit 1: gh: Resource not accessible by integration (HTTP 403)",
    "gh api repos/acme/widgets/issues/7: exit 1: HTTP 4041 Not Found"])
def test_another_error_keeps_the_alarm_as_before(tmp_path, monkeypatch, error):
    w, cfg = woken(tmp_path, monkeypatch)
    w.issues = []
    w.fail_issue, w.issue_error = {7}, error
    res = w.tick(cfg, NOW + 5 * M)
    assert ISSUE_KEY in w.state()["alarms"] and res["failed"] and w.actions("alarm_dropped") == []


def test_a_failed_issue_read_keeps_the_alarm(tmp_path, monkeypatch):
    w, cfg = woken(tmp_path, monkeypatch)
    before = w.rec(ISSUE_KEY)
    w.issues = []
    w.fail_issue = {7}
    res = w.tick(cfg, NOW + 5 * M)
    assert w.rec(ISSUE_KEY) == before and res["failed"]
    (failed,) = w.actions("alarm_bridge_failed")
    assert failed["step"] == "issue" and failed["key"] == ISSUE_KEY
    w.fail_issue = set()
    w.states[7] = closed(NOW + 7 * M)
    w.tick(cfg, NOW + 10 * M)
    assert len(issue_calls(w)) == 2 and w.rec(ISSUE_KEY)["fixed"] == NOW + 7 * M


@pytest.mark.parametrize("how", ["raise", "incomplete_results", "truncated"])
def test_an_incomplete_search_closes_nothing(tmp_path, monkeypatch, how):
    w, cfg = woken(tmp_path, monkeypatch)
    before = w.rec(ISSUE_KEY)
    w.issues = []
    w.states[7] = closed(NOW + M)
    real = w.run

    def run(args):
        got = real(args)
        if "search/issues" not in args[1]:
            return got
        if how == "raise":
            raise rh.GhError("gh api: exit 1")
        return {**got, "incomplete_results": True} if how == "incomplete_results" else {**got, "total_count": 500}
    w.run = run
    w.tick(cfg, NOW + 5 * M)
    assert issue_calls(w) == [] and w.rec(ISSUE_KEY) == before
    assert w.actions("alarm_fixed") == [] and w.actions("alarm_dropped") == []


def test_a_reopened_issue_is_a_new_alarm(tmp_path, monkeypatch):
    w, cfg = woken(tmp_path, monkeypatch)
    w.issues = []
    w.states[7] = closed(NOW + 30 * M)
    w.tick(cfg, NOW + 35 * M)
    assert w.rec(ISSUE_KEY)["fixed"] == NOW + 30 * M
    w.issues = [issue(7, updated=ts(NOW + 40 * M))]
    w.tick(cfg, NOW + 45 * M)
    rec = w.rec(ISSUE_KEY)
    assert rec["fixed"] is None and rec["reacted"] is None and rec["woken"] == [NOW + 45 * M] and len(w.sent) == 2
    w.timelines[7] = [ev("closed", "alice", NOW + 30 * M), ev("reopened", "alice", NOW + 40 * M),
                      ev("commented", "github-actions[bot]", NOW + 50 * M)]
    touch(w, 7, NOW + 50 * M)
    w.tick(cfg, NOW + 55 * M)                         # the close of the old alarm is neither a fix nor a reaction of this one
    rec = w.rec(ISSUE_KEY)
    assert rec["fixed"] is None and rec["reacted"] is None and rec["recurrences"] == 1
    assert len(w.actions("alarm_fixed")) == 1 and len(w.actions("alarm_reacted")) == 1


def test_push_run_after_the_wake_is_not_a_reaction_but_fixes(tmp_path, monkeypatch):
    w = rworld(tmp_path, monkeypatch, runs=[wrun(501, NOW - H)])
    cfg = make_cfg()
    w.tick(cfg)
    set_runs(w, wrun(502, NOW + M, NOW + 10 * M, conclusion="success", event="push", login="alice"), wrun(501, NOW - H))
    w.tick(cfg, NOW + 15 * M)
    rec = w.rec(RUN_KEY)
    assert rec["fixed"] == NOW + 10 * M and rec["reacted"] is None and w.actions("alarm_reacted") == []


def test_rerun_in_progress_is_a_reaction(tmp_path, monkeypatch):
    w = rworld(tmp_path, monkeypatch, runs=[wrun(501, NOW - H), wrun(500, NOW - 2 * H, conclusion="success")])
    cfg = make_cfg()
    w.tick(cfg)
    set_runs(w, wrun(501, NOW + 2 * M, status="in_progress", attempt=2, login="alice"),
             wrun(500, NOW - 2 * H, conclusion="success"))
    w.tick(cfg, NOW + 5 * M)
    rec = w.rec(RUN_KEY)
    assert rec["reacted"] == {"at": NOW + 2 * M, "how": "rerun", "by": "alice"} and rec["fixed"] is None
    (line,) = w.actions("alarm_reacted")
    assert line["seconds"] >= 0 and line["how"] == "rerun"


@pytest.mark.parametrize("login,trigger,counts", [("alice", None, True), ("acme-agent[bot]", None, True),
                                                  ("github-actions[bot]", None, False), ("alice", "", True),
                                                  ("alice", "github-actions[bot]", False)])
def test_dispatch_rules(tmp_path, monkeypatch, login, trigger, counts):
    w = rworld(tmp_path, monkeypatch, runs=[wrun(501, NOW - H)])
    cfg = make_cfg()
    w.tick(cfg)
    set_runs(w, wrun(502, NOW + 2 * M, status="in_progress", event="workflow_dispatch", login=login, trigger=trigger),
             wrun(499, NOW - 3 * H, event="workflow_dispatch", conclusion="failure", login="alice"),
             wrun(501, NOW - H))
    w.tick(cfg, NOW + 5 * M)
    want = {"at": NOW + 2 * M, "how": "dispatch", "by": ab.actor(trigger or login)} if counts else None
    assert w.rec(RUN_KEY)["reacted"] == want


def test_comment_on_the_linked_issue_reacts_for_both(tmp_path, monkeypatch):
    w = rworld(tmp_path, monkeypatch, [issue(7, body=run_url(501))], runs=[wrun(501, NOW - H)])
    cfg = make_cfg()
    w.tick(cfg)
    assert len(w.sent) == 1 and w.rec(ISSUE_KEY)["linked"] == RUN_KEY
    w.timelines[7] = [ev("commented", "alice", NOW + 10 * M)]
    touch(w, 7, NOW + 10 * M)
    w.tick(cfg, NOW + 15 * M)
    want = {"at": NOW + 10 * M, "how": "commented", "by": "alice"}
    assert w.rec(ISSUE_KEY)["reacted"] == want and w.rec(RUN_KEY)["reacted"] == want
    (line,) = w.actions("alarm_reacted")
    assert line["key"] == RUN_KEY and line["seconds"] == NOW + 10 * M - (NOW - H)
    w.tick(cfg, NOW + 60 * M)
    w.tick(cfg, NOW + 125 * M)
    assert len(w.sent) == 1


def test_pair_is_fixed_only_when_both_members_are(tmp_path, monkeypatch):
    w = rworld(tmp_path, monkeypatch, [issue(7, body=run_url(501))], runs=[wrun(501, NOW - H)])
    cfg = make_cfg()
    w.tick(cfg)
    set_runs(w, wrun(502, NOW + M, NOW + 5 * M, conclusion="success"), wrun(501, NOW - H))
    w.tick(cfg, NOW + 10 * M)
    assert w.rec(RUN_KEY)["fixed"] == NOW + 5 * M and w.rec(ISSUE_KEY)["fixed"] is None
    (member,) = w.actions("alarm_member_fixed")
    assert (member["key"], member["how"]) == (RUN_KEY, "success") and w.actions("alarm_fixed") == []
    res = w.tick(cfg, NOW + 60 * M)                    # the still-open issue keeps the incident's rewake
    to, text, _ = w.sent[1]
    assert to == "sess/agent-a" and text.startswith("[wake:ALARM] again: ")
    assert res["sent"][0]["keys"] == [ISSUE_KEY] and "https://github.com/acme/widgets/issues/7" in text
    assert w.rec(ISSUE_KEY)["woken"] == [NOW, NOW + 60 * M] == w.rec(RUN_KEY)["woken"]
    assert [e["key"] for e in w.actions("alarm_rewoken")] == [ISSUE_KEY]
    w.issues = []
    w.states[7] = closed(NOW + 70 * M, by="github-actions[bot]")
    w.tick(cfg, NOW + 75 * M)
    (fixed,) = w.actions("alarm_fixed")
    assert (fixed["key"], fixed["how"], fixed["seconds"]) == (RUN_KEY, "closed", NOW + 70 * M - (NOW - H))
    assert "stale" not in fixed
    w.tick(cfg, NOW + 200 * M)
    assert len(w.sent) == 2


def test_a_pair_with_its_run_fixed_escalates_for_its_open_issue(tmp_path, monkeypatch):
    w = rworld(tmp_path, monkeypatch, [issue(7, body=run_url(501))], runs=[wrun(501, NOW - H)])
    cfg = make_cfg()
    w.tick(cfg)
    set_runs(w, wrun(502, NOW + M, NOW + 5 * M, conclusion="success"), wrun(501, NOW - H))
    w.tick(cfg, NOW + 10 * M)
    assert w.rec(RUN_KEY)["fixed"] == NOW + 5 * M and w.rec(ISSUE_KEY)["fixed"] is None
    w.tick(cfg, NOW + 60 * M)
    res = w.tick(cfg, NOW + 120 * M)                   # the issue stays open: the incident escalates through it
    assert [(m["to"], m["keys"], m["mode"]) for m in res["sent"]] == [("sess/agent-hq", [ISSUE_KEY], "escalation")]
    (escalated,) = w.actions("alarm_escalated")
    assert (escalated["key"], escalated["to"]) == (ISSUE_KEY, "sess/agent-hq")
    assert w.rec(ISSUE_KEY)["escalated"] == NOW + 120 * M == w.rec(RUN_KEY)["escalated"]
    assert len(w.sent) == 3 and w.actions("alarm_fixed") == []
    w.tick(cfg, NOW + 200 * M)
    assert len(w.sent) == 3


def test_a_reaction_after_a_stale_member_is_logged_as_stale(tmp_path, monkeypatch):
    t0 = NOW - 15 * DAY
    w = rworld(tmp_path, monkeypatch, [issue(7, age_h=15 * 24 + 1, body=run_url(501))], runs=[wrun(501, t0 - H)])
    ab.save_state(w.path, {"last_run": 0, "alarms": {}, "baseline": {"acme": {"done": t0 - DAY, "count": 0,
                                                                                "backlog": 0}}})
    cfg = make_cfg()
    w.tick(cfg, t0)
    w.tick(cfg, NOW)
    assert w.rec(RUN_KEY)["closed"] == "stale" and w.rec(ISSUE_KEY)["stale_member"] == RUN_KEY
    w.timelines[7] = [ev("commented", "alice", NOW + M)]
    touch(w, 7, NOW + M)
    w.tick(cfg, NOW + 5 * M)
    (line,) = w.actions("alarm_reacted")
    assert line["key"] == ISSUE_KEY and line["stale"] is True and "backlog" not in line


@pytest.mark.parametrize("reason", ["send failed", "wall"])
def test_a_blocked_escalation_is_logged_after_a_blocked_rewake_for_the_same_reason(tmp_path, monkeypatch, reason):
    cfg = walled_cfg() if reason == "wall" else make_cfg()
    w = rworld(tmp_path, monkeypatch, [issue(7)])
    w.sessions = {"agent-a": "s1", "agent-hq": "s2"} if reason == "wall" else {}
    w.tick(cfg)
    assert len(w.sent) == 1
    if reason == "wall":
        w.present = {"agent-hq"}                       # the owner stopped; notify runs behind the wall
    else:
        w.answer = lambda to, body, wake: (None, "x")
    w.tick(cfg, NOW + 60 * M)
    w.tick(cfg, NOW + 120 * M)
    w.tick(cfg, NOW + 125 * M)
    (wake,) = w.actions("alarm_wake_blocked")
    (esc,) = w.actions("alarm_escalation_blocked")
    assert (wake["reason"], esc["reason"]) == (reason, reason)
    rec = w.rec(ISSUE_KEY)
    assert rec["blocked"] == {"wake": {reason: NOW + 60 * M}, "escalation": {reason: NOW + 120 * M}}
    assert rec["escalated"] is None and rec["woken"] == [NOW]


def test_a_mixed_message_marks_each_rewoken_alarm(tmp_path, monkeypatch):
    w, cfg = woken(tmp_path, monkeypatch)
    w.issues.append(issue(8, age_h=-50 / 60))           # opened after the first wake of #7
    res = w.tick(cfg, NOW + 60 * M)
    (msg,) = res["sent"]
    assert msg["mode"] == "new" and sorted(msg["keys"]) == [ISSUE_KEY, "issue:acme/widgets#8"]
    text = w.sent[1][1]
    assert text.startswith("[wake:ALARM] 2 alarm(s): ")
    (seven,) = [x for x in text.splitlines() if ISSUE_KEY + "," in x]
    (eight,) = [x for x in text.splitlines() if "key issue:acme/widgets#8" in x]
    assert seven.startswith("- again: acme/widgets #7") and eight.startswith("- acme/widgets #8")
    assert [e["key"] for e in w.actions("alarm_rewoken")] == [ISSUE_KEY]


def test_a_pair_whose_run_went_stale_is_fixed_as_stale(tmp_path, monkeypatch):
    t0 = NOW - 15 * DAY
    w = rworld(tmp_path, monkeypatch, [issue(7, age_h=15 * 24 + 1, body=run_url(501))], runs=[wrun(501, t0 - H)])
    ab.save_state(w.path, {"last_run": 0, "alarms": {}, "baseline": {"acme": {"done": t0 - DAY, "count": 0,
                                                                                "backlog": 0}}})
    cfg = make_cfg()
    w.tick(cfg, t0)
    assert w.rec(ISSUE_KEY)["linked"] == RUN_KEY
    w.tick(cfg, NOW)
    assert w.rec(RUN_KEY)["closed"] == "stale" and w.rec(ISSUE_KEY)["linked"] is None
    w.issues = []
    w.states[7] = closed(NOW + M)
    w.tick(cfg, NOW + 5 * M)
    (fixed,) = w.actions("alarm_fixed")
    assert fixed["key"] == ISSUE_KEY and fixed["stale"] is True


def test_a_reaction_survives_the_link(tmp_path, monkeypatch):
    w = rworld(tmp_path, monkeypatch, runs=[wrun(501, NOW - H)])
    cfg = make_cfg()
    w.tick(cfg)                                                    # the run alarm, woken first
    w.issues = [issue(7, body=run_url(502))]
    w.tick(cfg, NOW + 5 * M)                                       # its issue names a run still going: apart, woken
    assert w.rec(ISSUE_KEY)["linked"] is None and len(w.sent) == 2
    w.timelines[7] = [ev("commented", "alice", NOW + 7 * M)]
    touch(w, 7, NOW + 7 * M)
    w.tick(cfg, NOW + 10 * M)
    assert w.rec(ISSUE_KEY)["reacted"]["by"] == "alice"
    set_runs(w, wrun(502, NOW + 8 * M), wrun(501, NOW - H))
    w.tick(cfg, NOW + 15 * M)                                      # the run fails again: the pair joins under the run
    assert w.rec(ISSUE_KEY)["linked"] == RUN_KEY
    assert w.rec(RUN_KEY)["reacted"]["by"] == "alice" == w.rec(ISSUE_KEY)["reacted"]["by"]
    w.tick(cfg, NOW + 70 * M)
    w.tick(cfg, NOW + 130 * M)
    assert len(w.sent) == 2


def test_backlog_alarms_get_no_rewake_or_escalation(tmp_path, monkeypatch):
    w = rworld(tmp_path, monkeypatch, [issue(7, age_h=30)], state=False)
    cfg = make_cfg()
    w.tick(cfg)
    assert len(w.sent) == 1 and w.rec(ISSUE_KEY)["backlog"] is True
    for minutes in (60, 125, 300):
        w.tick(cfg, NOW + minutes * M)
    assert len(w.sent) == 1 and w.actions("alarm_rewoken") == [] and w.actions("alarm_escalated") == []


def test_read_timeline_and_issue_shapes():
    def run(args):
        if args[1].endswith("/timeline?per_page=100"):
            return [{"event": "commented", "user": {"login": "app/acme-agent"}, "created_at": ts(NOW)},
                    {"event": "committed", "author": {"date": ts(NOW)}},
                    {"event": "labeled", "actor": {"login": "alice"}, "created_at": ts(NOW + 1)}]
        return {"state": "closed", "closed_at": ts(NOW), "closed_by": {"login": "app/github-actions"},
                "labels": [{"name": "agent-alert"}]}
    assert ab.read_timeline(run, "acme/widgets", 7) == [
        {"event": "commented", "actor": "acme-agent[bot]", "at": NOW, "trusted": False},
        {"event": "labeled", "actor": "alice", "at": NOW + 1, "trusted": True}]
    assert ab.read_issue(run, "acme/widgets", 7) == {"state": "closed", "closed_at": NOW,
                                                    "closed_by": "github-actions[bot]", "labels": ["agent-alert"]}
    with pytest.raises(rh.GhError):
        ab.read_timeline(lambda args: {"message": "Not Found"}, "acme/widgets", 7)
    with pytest.raises(rh.GhError):
        ab.read_issue(lambda args: [], "acme/widgets", 7)
    assert ab.timeline_reaction([{"event": "commented", "actor": "app/github-actions", "at": NOW + 5, "trusted": True}],
                                NOW, ["github-actions[bot]"]) is None
    assert ab.timeline_reaction([{"event": "assigned", "actor": "app/acme-agent", "at": NOW + 5, "trusted": True}], NOW,
                                ["github-actions[bot]"]) == (NOW + 5, "assigned", "acme-agent[bot]")


STRANGERS = ["NONE", "CONTRIBUTOR", "FIRST_TIMER", "FIRST_TIME_CONTRIBUTOR", "MANNEQUIN", None]
TRUSTED = ["OWNER", "MEMBER", "COLLABORATOR"]


def react_to(tmp_path, monkeypatch, event):
    w, cfg = woken(tmp_path, monkeypatch)
    w.timelines[7] = [event]
    touch(w, 7, NOW + 10 * M)
    w.tick(cfg, NOW + 15 * M)
    return w, cfg


@pytest.mark.parametrize("assoc", STRANGERS)
def test_a_stranger_comment_is_no_reaction(tmp_path, monkeypatch, assoc):
    w, cfg = react_to(tmp_path, monkeypatch, ev("commented", "mallory", NOW + 10 * M, assoc=assoc))
    assert w.rec(ISSUE_KEY)["reacted"] is None and w.actions("alarm_reacted") == []
    w.tick(cfg, NOW + 61 * M)                                       # the alarm is still woken again
    assert len(w.actions("alarm_rewoken")) == 1


@pytest.mark.parametrize("assoc", TRUSTED)
def test_a_collaborator_comment_is_a_reaction(tmp_path, monkeypatch, assoc):
    w, _ = react_to(tmp_path, monkeypatch, ev("commented", "alice", NOW + 10 * M, assoc=assoc))
    assert w.rec(ISSUE_KEY)["reacted"] == {"at": NOW + 10 * M, "how": "commented", "by": "alice"}


def test_a_stranger_comment_before_a_collaborator_one_does_not_hide_it(tmp_path, monkeypatch):
    w, cfg = react_to(tmp_path, monkeypatch, ev("commented", "mallory", NOW + 5 * M, assoc="NONE"))
    w.timelines[7].append(ev("commented", "alice", NOW + 8 * M))
    touch(w, 7, NOW + 9 * M)
    w.tick(cfg, NOW + 20 * M)
    assert w.rec(ISSUE_KEY)["reacted"] == {"at": NOW + 8 * M, "how": "commented", "by": "alice"}


@pytest.mark.parametrize("assoc,source,counts", [
    ("MEMBER", "acme/other", True), ("OWNER", "ACME/Other", True), ("COLLABORATOR", "acme/other", True),
    ("NONE", "acme/other", False), ("CONTRIBUTOR", "acme/other", False), (None, "acme/other", False),
    ("MEMBER", "evil/other", False), ("MEMBER", "acmefoo/other", False), ("OWNER", "evil/acme", False)])
def test_a_cross_reference_counts_only_from_the_same_organisation(tmp_path, monkeypatch, assoc, source, counts):
    w, _ = react_to(tmp_path, monkeypatch, ev("cross-referenced", "bob", NOW + 10 * M, assoc=assoc, source=source))
    assert (w.rec(ISSUE_KEY)["reacted"] is not None) is counts


@pytest.mark.parametrize("who,author,counts", [
    ("mallory", "alice", False),            # a stranger mentions the alarm in an issue a member wrote
    ("alice", "alice", True), ("Alice", "alice", True), ("alice", "ALICE", True),
    ("acme-agent[bot]", "app/acme-agent", True), ("alice", None, False), (None, "alice", False)])
def test_a_cross_reference_counts_only_from_the_author_of_its_source_issue(tmp_path, monkeypatch, who, author, counts):
    e = ev("cross-referenced", who or "x", NOW + 10 * M, author=author or "x")
    if who is None:
        del e["actor"]
    if author is None:
        del e["source"]["issue"]["user"]
    w, _ = react_to(tmp_path, monkeypatch, e)
    assert (w.rec(ISSUE_KEY)["reacted"] is not None) is counts


def test_a_cross_reference_names_its_repository_by_url_or_not_at_all(tmp_path, monkeypatch):
    by_url = ev("cross-referenced", "bob", NOW + 10 * M)
    issue_ = by_url["source"]["issue"]
    issue_["repository_url"] = "https://api.github.com/repos/acme/other"
    del issue_["repository"]
    w, _ = react_to(tmp_path, monkeypatch, by_url)
    assert w.rec(ISSUE_KEY)["reacted"]["how"] == "cross-referenced"


@pytest.mark.parametrize("source", [
    {}, {"type": "issue"}, {"issue": {"author_association": "OWNER"}},
    {"issue": {"repository_url": "https://api.github.com/repos/evil/x", "author_association": "OWNER"}},
    {"issue": {"repository": "acme/other", "author_association": "OWNER"}}])
def test_a_cross_reference_without_a_usable_source_is_no_reaction(tmp_path, monkeypatch, source):
    bare = ev("cross-referenced", "bob", NOW + 10 * M)
    bare["source"] = source
    w, _ = react_to(tmp_path, monkeypatch, bare)
    assert w.rec(ISSUE_KEY)["reacted"] is None


@pytest.mark.parametrize("event", ["assigned", "labeled", "closed"])
def test_the_other_events_need_write_access_and_count(tmp_path, monkeypatch, event):
    w, _ = react_to(tmp_path, monkeypatch, ev(event, "mallory", NOW + 10 * M, assoc=None))
    assert w.rec(ISSUE_KEY)["reacted"]["how"] == event


def test_a_comment_of_an_ignored_actor_is_a_recurrence_whatever_its_association(tmp_path, monkeypatch):
    w, _ = react_to(tmp_path, monkeypatch, ev("commented", "github-actions[bot]", NOW + 10 * M, assoc=None))
    assert w.rec(ISSUE_KEY)["recurrences"] == 1 and w.rec(ISSUE_KEY)["reacted"] is None


def test_read_timeline_marks_who_may_react():
    events = [ev("commented", "a", NOW), ev("commented", "b", NOW + 1, assoc="NONE"),
              ev("commented", "c", NOW + 2, assoc=None),
              ev("cross-referenced", "d", NOW + 3), ev("cross-referenced", "e", NOW + 4, source="evil/x"),
              ev("assigned", "f", NOW + 5)]
    got = ab.read_timeline(lambda args: events, "acme/widgets", 7)
    assert [e["trusted"] for e in got] == [True, False, False, True, False, True]


@pytest.mark.parametrize("configured,who", [("Bot", "bot"), ("Bot", "BOT"), ("bot", "Bot"), ("acme-agent[bot]", "Acme-Agent[bot]"),
                                            ("app/Acme-Agent", "acme-agent[bot]")])
def test_ignore_actors_match_a_timeline_actor_in_any_case(tmp_path, monkeypatch, configured, who):
    w, cfg = woken(tmp_path, monkeypatch, cfg=make_cfg(ignore_actors=[configured]))
    w.timelines[7] = [ev("commented", who, NOW + 10 * M, assoc=None), ev("labeled", who, NOW + 11 * M)]
    touch(w, 7, NOW + 12 * M)
    w.tick(cfg, NOW + 15 * M)
    assert w.rec(ISSUE_KEY)["reacted"] is None and w.rec(ISSUE_KEY)["recurrences"] == 1


@pytest.mark.parametrize("configured,login", [("Alice", "alice"), ("alice", "ALICE")])
def test_authors_match_the_issue_author_in_any_case(tmp_path, monkeypatch, configured, login):
    w = rworld(tmp_path, monkeypatch, [issue(7, login=login)])
    w.tick(make_cfg(authors=[configured]))
    assert len(w.sent) == 1 and w.actions("alarm_skipped") == []


@pytest.mark.parametrize("configured,login", [("Bot", "bot"), ("bot", "BOT")])
def test_ignore_actors_match_a_run_actor_in_any_case(tmp_path, monkeypatch, configured, login):
    cfg = make_cfg(ignore_actors=[configured])
    w = rworld(tmp_path, monkeypatch, runs=[wrun(501, NOW - H)])
    w.tick(cfg)
    assert w.rec(RUN_KEY)["woken"] == [NOW]
    set_runs(w, wrun(501, NOW + 10 * M, attempt=2, login=login))          # a rerun by the ignored actor
    w.tick(cfg, NOW + 15 * M)
    assert w.rec(RUN_KEY)["reacted"] is None
