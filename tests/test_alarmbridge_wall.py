# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""alarm-bridge and the pool wall of `hk compact log` and `hk alarms report`: every line the bridge writes names a pool
(the alarm's, the repository owner's, or None for a line of an organisation or of the whole pass), so an agent of one
pool reads no repository, issue key or owner of another (no real gh, no real inbox)."""
import json
import re

from test_alarmbridge_react import RWorld, touch
from test_alarmbridge_runs import WORKFLOWS, wrun
from test_alarmbridge_tick import NOW, issue, make_cfg

from herdr_kit import alarmbridge as ab, cli, config, pools, repohygiene as rh

M = 60.0
SECRET = ("acme/widgets", "acme/tools", "acme/docs", "agent-a")      # pool p1's repositories and owner
ORG_WIDE = {("alarm_baseline", None), ("alarm_search_incomplete", None), ("alarm_bridge_failed", "repos"),
            ("alarm_bridge_failed", "search"), ("alarm_bridge_failed", "agents"), ("alarm_bridge_failed", "pass")}


def two_pools():
    """agent-a (acme/*: widgets, tools, docs) runs in s1 of pool p1; agent-b (acme/gadgets) in s2 of pool p2."""
    cfg = make_cfg(notify="", owners=[{"repo": "acme/gadgets", "agent": "agent-b"}])
    cfg.profiles = [config.Profile("p1", pool="p1"), config.Profile("p2", pool="p2")]
    cfg.sessions = [config.Session("s1", projects=["w"], profile="p1"), config.Session("s2", projects=["g"], profile="p2")]
    cfg.projects = [config.Project("w", "/nonexistent/w", ["agent-a"], "claude", []),
                    config.Project("g", "/nonexistent/g", ["agent-b"], "claude", [])]
    return cfg


class WallWorld(RWorld):
    """RWorld that can also fail the search, a timeline or a workflow list, and report a search as incomplete."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.fail_search = self.incomplete = False
        self.fail_timeline, self.fail_workflows = set(), set()

    def run(self, args):
        line = " ".join(args)
        if (self.fail_search and line.startswith("api search/issues")) or line.endswith("--paginate") and any(
                f"/issues/{n}/timeline" in line for n in self.fail_timeline) or any(
                line.startswith(f"api repos/{r}/actions/workflows?") for r in self.fail_workflows):
            ab.check_read_only(args)
            raise rh.GhError("gh api: exit 1")
        answer = super().run(args)
        if self.incomplete and line.startswith("api search/issues"):
            answer = {**answer, "incomplete_results": True}
        return answer


def lines_of_every_kind(tmp_path, monkeypatch):
    """The log lines of a run of passes that writes each kind of bridge line, for both pools' repositories."""
    w = WallWorld(tmp_path, monkeypatch, [issue(7), issue(9, login="alice"), issue(5, repo="acme/gadgets")],
                  repos=("widgets", "gadgets", "tools", "docs"), present=("agent-b",), state=False)
    w.sessions = {"agent-a": "s1", "agent-b": "s2"}
    w.branches = {"tools": "bad~branch"}                                  # step `branch`
    w.fail_workflows = {"acme/docs"}                                      # step `workflows`
    w.workflows = {"acme/widgets": list(WORKFLOWS), "acme/gadgets": list(WORKFLOWS)}
    w.fail_runs = {("acme/widgets", 11)}                                  # step `runs`
    w.runs = {("acme/gadgets", 11): [wrun(500, NOW - 3600)]}             # a run alarm of p2
    cfg = two_pools()
    w.tick(cfg)                    # baseline, skipped #9, #7 blocked (agent-a is not running), #5 and the run woken
    w.present.add("agent-a")

    def answer(to, body, wake):
        if to == "s1/agent-a":
            raise OSError("mailbox full")
        return {"id": "m"}, None
    w.answer = answer
    w.incomplete = True
    w.fail_timeline = {7}
    touch(w, 7, NOW + 4 * M)
    w.tick(cfg, NOW + 5 * M)       # send failed, timeline failed, search incomplete
    w.incomplete = False
    w.issues = [i for i in w.issues if i["number"] != 7]
    w.fail_issue = {7}

    def no_agents():
        raise RuntimeError("herdr gone")
    w.agents = no_agents
    w.tick(cfg, NOW + 10 * M)      # issue read failed (left the search), agents failed
    del w.agents
    w.fail_list = True
    w.tick(cfg, NOW + 15 * M)      # repo list failed
    w.fail_list, w.fail_search = False, True
    w.tick(cfg, NOW + 20 * M)      # search failed
    w.fail_search = False
    w.answer = lambda to, body, wake: ({"id": "m"}, "wake failed")
    w.tick(cfg, NOW + 25 * M)      # #7 woken, its wake left to the mailbox
    cfg.alarm_bridge["orgs"] = ["other"]
    w.tick(cfg, NOW + 30 * M)      # every alarm of acme dropped: org removed
    cfg.alarm_bridge["orgs"] = ["acme"]
    monkeypatch.setattr(ab, "_worker", [None])
    monkeypatch.setattr(ab, "tick", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("acme/widgets broke the pass")))
    assert ab.tick_background(cfg)
    ab._worker[0].join(5)          # step `pass`
    return w, cfg


def kind(e):
    return e["action"], e.get("step")


def names_secret(e):
    text = json.dumps(e)
    return any(re.search(rf"{re.escape(s)}\b", text) for s in SECRET)


def test_every_bridge_line_names_a_pool_and_none_crosses_the_wall(tmp_path, monkeypatch):
    w, cfg = lines_of_every_kind(tmp_path, monkeypatch)
    kinds = {kind(e) for e in w.logs}
    for k in ("branch", "workflows", "runs", "send", "timeline", "issue", "repos", "search", "agents", "pass"):
        assert ("alarm_bridge_failed", k) in kinds, k
    for k in ("alarm_skipped", "alarm_baseline", "alarm_search_incomplete", "alarm_woken", "alarm_wake_blocked",
              "alarm_dropped"):
        assert (k, None) in kinds, k
    assert [e for e in w.logs if "pool" not in e] == []
    agent_b = pools.Caller("agent", "s2", "p2")
    keep_b, _ = cli.compact_log_wall(cfg, agent_b)
    seen_b = [e for e in w.logs if keep_b(e)]
    assert [e for e in seen_b if names_secret(e)] == []
    assert [e for e in seen_b if kind(e) in ORG_WIDE] == []          # an org's or a pass's line: a person's only
    assert {e["key"] for e in seen_b if e["action"] == "alarm_woken"} == {
        "issue:acme/gadgets#5", "run:acme/gadgets:prod-redeploy.yml:main"}       # positive control: its own lines
    keep_a, _ = cli.compact_log_wall(cfg, pools.Caller("agent", "s1", "p1"))
    seen_a = [e for e in w.logs if keep_a(e)]
    assert [e for e in seen_a if "gadgets" in json.dumps(e) or "agent-b" in json.dumps(e)] == []
    assert any(names_secret(e) for e in seen_a) and not [e for e in seen_a if kind(e) in ORG_WIDE]
    assert cli.compact_log_wall(cfg, pools.Caller("human", None, None))[0] is None      # a person sees every line

    log = tmp_path / "compact.log"
    log.write_text("".join(json.dumps(e) + "\n" for e in w.logs))
    doc = ab.report(cfg, days=7, now=NOW + 60 * M, log=log, who=agent_b, path=w.path)
    assert set(doc["owners"]) == {"agent-b"} and doc["alarms"] == 2 and doc["hidden"] >= 1
    assert not any(s in json.dumps(doc) for s in SECRET)
