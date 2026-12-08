# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""repo-hygiene tick: interval, batching, dedup, sending and the blind line (no real gh, no real inbox)."""
import json

import pytest

from herdr_kit import compact, config, repohygiene as rh

NOW = 1_800_000_000.0
H = 3600.0


def make_cfg(**kw):
    cfg = config.Config.__new__(config.Config)
    cfg.repo_hygiene = {**config.repo_hygiene_defaults(), "enabled": True, "orgs": ["acme"],
                        "owners": [{"repo": "acme/*", "agent": "agent-a"}], "notify": "agent-hq", **kw}
    cfg.projects = []
    cfg.sessions = []
    cfg.pools = []
    cfg.profiles = []
    return cfg


def stale(n, age=100):
    return rh.Pr(n, "work", "alice", False, NOW - age * H, False, f"b{n}")


class World:
    """repos: {"acme/widgets": [Pr, ...] | GhError}; runner and collector are fakes, send records."""

    def __init__(self, tmp_path, monkeypatch, repos, agents=("agent-a", "agent-hq")):
        self.repos, self.sent, self.runs, self.fail_to, self.dom = dict(repos), [], [], set(), True
        self.path = tmp_path / "repo-hygiene.json"
        self.present = set(agents)
        monkeypatch.setattr(rh, "collect", self.collect)
        monkeypatch.setattr(rh, "list_repos", lambda run, org, skip: [
            {"name": f.split("/")[1], "defaultBranchRef": {"name": "main"}, "deleteBranchOnMerge": True}
            for f in self.repos if f.startswith(org + "/")])
        monkeypatch.setattr(compact, "log", lambda entry: None)
        monkeypatch.setattr(rh, "log", lambda entry: None)

    def collect(self, run, full, default, dom, now):
        got = self.repos[full]
        if isinstance(got, Exception):
            raise got
        return rh.Repo(full, "main", self.dom, open_prs=list(got), branches=[rh.Branch("main", False, now)])

    def run(self, args):
        self.runs.append(args)
        return []

    def send(self, to, body, wake):
        if to in self.fail_to:
            raise RuntimeError("down")
        self.sent.append((to, body, wake))

    def agents(self):
        return {n: ("sess", {"name": n}) for n in self.present}

    def tick(self, cfg, now=NOW, **kw):
        return rh.tick(cfg, now, run=self.run, send=self.send, agents=self.agents, path=self.path, **kw)

    def state(self):
        return json.loads(self.path.read_text())


def test_disabled_or_empty_orgs_makes_no_gh_call(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"acme/widgets": [stale(1)]})
    calls = []
    monkeypatch.setattr(rh, "list_repos", lambda *a: calls.append(a) or [])
    assert w.tick(make_cfg(enabled=False))["repos"] == 0
    assert w.tick(make_cfg(orgs=[]))["repos"] == 0
    assert calls == [] and w.runs == [] and w.sent == [] and not w.path.exists()


def test_the_interval_gate(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"acme/widgets": [stale(1)]})
    cfg = make_cfg(every_minutes=60, dedup_hours=1)
    assert w.tick(cfg)["repos"] == 1
    assert w.tick(cfg, NOW + 59 * 60)["repos"] == 0           # gated: nothing is read
    assert w.tick(cfg, NOW + 60 * 60)["repos"] == 1


def test_one_owner_with_two_repos_gets_one_message_with_two_blocks_and_hq_gets_a_copy(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"acme/widgets": [stale(1)], "acme/gadgets": [stale(2)]})
    res = w.tick(make_cfg())
    assert len(w.sent) == 2
    (to_owner, body, wake), (to_hq, copy, hq_wake) = w.sent
    assert (to_owner, wake) == ("sess/agent-a", True) and (to_hq, hq_wake) == ("sess/agent-hq", False)
    assert body.startswith("[wake:ALARM] repo-hygiene:")
    assert "acme/widgets" in body and "acme/gadgets" in body and "#1" in body and "#2" in body
    assert copy == body.replace("[wake:ALARM] ", "", 1) and copy.startswith("repo-hygiene:")
    assert res["sent"][0]["to"] == "sess/agent-a" and res["sent"][0]["kinds"] == ["stale-pr"] and res["sent"][0]["items"] == 2


def test_more_than_ten_items_are_cut_with_n_more(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"acme/widgets": [stale(n) for n in range(1, 16)]})
    w.tick(make_cfg())
    body = w.sent[0][1]
    assert "#10" in body and "#11" not in body and "+5 more" in body


def test_dedup(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"acme/widgets": [stale(1)]})
    cfg = make_cfg(every_minutes=1)
    w.tick(cfg)
    assert len(w.sent) == 2
    w.tick(cfg, NOW + 23 * H)
    assert len(w.sent) == 2                                    # inside 24 h: nothing
    w.tick(cfg, NOW + 25 * H)
    assert len(w.sent) == 4                                    # after 24 h: again
    assert "stale-pr|acme/widgets" in w.state()["sent"]


def test_a_cleared_condition_is_dropped_and_alarms_again_when_it_returns(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"acme/widgets": [stale(1)]})
    cfg = make_cfg(every_minutes=1)
    w.tick(cfg)
    w.repos["acme/widgets"] = []
    w.tick(cfg, NOW + 2 * 60)
    assert w.state()["sent"] == {}
    w.repos["acme/widgets"] = [stale(1)]
    w.tick(cfg, NOW + 4 * 60)
    assert len(w.sent) == 4


def test_a_repo_that_cannot_be_read_keeps_its_dedup_keys(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"acme/widgets": [stale(1)]})
    cfg = make_cfg(every_minutes=1)
    w.tick(cfg)
    w.repos["acme/widgets"] = rh.GhError("404")
    w.tick(cfg, NOW + 2 * 60)
    assert "stale-pr|acme/widgets" in w.state()["sent"]


def test_a_send_that_raises_is_not_recorded(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"acme/widgets": [stale(1)]})
    w.fail_to = {"sess/agent-a"}
    cfg = make_cfg(every_minutes=1)
    res = w.tick(cfg)
    assert res["sent"] == [] and w.state()["sent"] == {} and w.sent == []
    w.fail_to = set()
    w.tick(cfg, NOW + 2 * 60)
    assert len(w.sent) == 2


def test_a_failing_hq_copy_does_not_undo_the_alarm(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"acme/widgets": [stale(1)]})
    w.fail_to = {"sess/agent-hq"}
    w.tick(make_cfg())
    assert [s[0] for s in w.sent] == ["sess/agent-a"] and "stale-pr|acme/widgets" in w.state()["sent"]


def test_an_owner_that_is_not_running_goes_to_the_digest_without_a_wake(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"acme/widgets": [stale(1)]}, agents=("agent-hq",))
    res = w.tick(make_cfg())
    (to, body, wake), = w.sent
    assert to == "sess/agent-hq" and wake is False and not body.startswith("[wake:")
    assert body.startswith("repo-hygiene digest: 1 repositories without a running owner; archive each one or assign it "
                           "an owner")
    assert "(owner not running: agent-a)" in body and "#1" in body
    assert res["sent"][0]["digest"] is True and res["sent"][0]["kinds"] == ["digest"]
    assert "stale-pr|acme/widgets" not in w.state()["sent"] and w.state()["digest"] == NOW


def test_no_owner_goes_to_the_digest(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"acme/widgets": [stale(1)]})
    w.tick(make_cfg(owners=[]))
    (to, body, wake), = w.sent
    assert to == "sess/agent-hq" and wake is False and "(no owner)" in body


def test_the_digest_goes_once_per_dedup_period(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"acme/widgets": [stale(1)]}, agents=("agent-hq",))
    cfg = make_cfg()
    w.tick(cfg)
    w.repos["acme/gadgets"] = [stale(2)]
    w.tick(cfg, NOW + 2 * H, force=True)
    assert len(w.sent) == 1
    w.tick(cfg, NOW + 24 * H)
    assert len(w.sent) == 2
    body = w.sent[1][1]
    assert body.startswith("repo-hygiene digest: 2 repositories") and "acme/gadgets" in body and "acme/widgets" in body
    assert body.index("acme/gadgets") < body.index("acme/widgets")


def test_a_pass_that_sees_no_running_agent_keeps_the_dedup_keys(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"acme/widgets": [stale(1)]})
    w.tick(make_cfg())
    assert [s[0] for s in w.sent] == ["sess/agent-a", "sess/agent-hq"]
    w.present = set()                     # one failed agent listing: everybody looks absent
    w.tick(make_cfg(), NOW + 1, force=True)
    w.present = {"agent-a", "agent-hq"}
    w.tick(make_cfg(), NOW + 2, force=True)
    assert len(w.sent) == 2 and "stale-pr|acme/widgets" in w.state()["sent"]      # no second wake inside dedup_hours


def test_one_pass_wakes_a_running_owner_and_digests_an_absent_one(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"acme/widgets": [stale(1)], "beta/gadgets": [stale(2)]})
    monkeypatch.setattr(rh, "list_repos", lambda run, org, skip: [
        {"name": f.split("/")[1], "defaultBranchRef": {"name": "main"}, "deleteBranchOnMerge": True}
        for f in w.repos if f.startswith(org + "/")])
    res = w.tick(make_cfg(orgs=["acme", "beta"], owners=[{"repo": "acme/*", "agent": "agent-a"},
                                                         {"repo": "beta/*", "agent": "agent-b"}]))
    by_to = {(s[0], s[2]): s[1] for s in w.sent}
    assert by_to[("sess/agent-a", True)].startswith("[wake:ALARM]") and "beta/gadgets" not in by_to[("sess/agent-a", True)]
    digest = [m for m in res["sent"] if m.get("digest")]
    assert len(digest) == 1 and "beta/gadgets" in digest[0]["text"] and "acme/widgets" not in digest[0]["text"]
    assert "stale-pr|acme/widgets" in w.state()["sent"] and "stale-pr|beta/gadgets" not in w.state()["sent"]


def test_a_digest_longer_than_the_cap_is_cut(tmp_path, monkeypatch):
    repos = {f"acme/r{n:03d}": [stale(n)] for n in range(rh.MAX_MESSAGE_LINES + 3)}
    w = World(tmp_path, monkeypatch, repos, agents=("agent-hq",))
    w.tick(make_cfg())
    (to, body, wake), = w.sent
    lines = body.splitlines()
    assert lines[0].startswith(f"repo-hygiene digest: {rh.MAX_MESSAGE_LINES + 3} repositories")
    assert len(lines) == 1 + rh.MAX_MESSAGE_LINES + 1 and lines[-1].startswith("- +3 more line(s)")
    assert len(w.tick(make_cfg(), NOW + 1, dry_run=True)["sent"][0]["text"].splitlines()) == 1 + rh.MAX_MESSAGE_LINES + 3


def test_a_digest_of_no_owner_nobody_can_receive_lists_none(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"acme/widgets": [stale(1)]}, agents=())
    assert w.tick(make_cfg(owners=[]))["undelivered"] == [None]


def test_an_owner_that_comes_back_gets_its_alarm_at_once(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"acme/widgets": [stale(1)]}, agents=("agent-hq",))
    w.tick(make_cfg())
    w.present.add("agent-a")
    w.tick(make_cfg(), NOW + 1, force=True)
    to, body, wake = w.sent[1]
    assert to == "sess/agent-a" and wake is True and body.startswith("[wake:ALARM]")


def test_no_delete_on_merge_is_dropped_without_a_running_owner(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"acme/widgets": [stale(1)]}, agents=("agent-hq",))
    w.dom = False
    w.tick(make_cfg())
    assert w.sent and not any("automatic branch deletion" in s[1] for s in w.sent)
    w.present.add("agent-a")
    w.tick(make_cfg(), NOW + 1, force=True)
    assert any(s[0] == "sess/agent-a" and "automatic branch deletion" in s[1] for s in w.sent)


def test_a_repo_with_only_no_delete_on_merge_and_no_running_owner_sends_nothing(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"acme/widgets": []}, agents=("agent-hq",))
    w.dom = False
    res = w.tick(make_cfg())
    assert w.sent == [] and res["sent"] == [] and "digest" not in w.state()


def test_a_digest_nobody_can_receive_is_undelivered_and_retried(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"acme/widgets": [stale(1)]}, agents=())
    res = w.tick(make_cfg())
    assert res["undelivered"] == ["agent-a"] and w.sent == [] and "digest" not in w.state()
    w.present.add("agent-hq")
    w.tick(make_cfg(), NOW + 1, force=True)
    (to, body, wake), = w.sent
    assert to == "sess/agent-hq" and body.startswith("repo-hygiene digest:")


def test_a_digest_send_that_raises_is_tried_again(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"acme/widgets": [stale(1)]}, agents=("agent-hq",))
    w.fail_to = {"sess/agent-hq"}
    res = w.tick(make_cfg())
    assert res["sent"] == [] and "digest" not in w.state()
    w.fail_to = set()
    w.tick(make_cfg(), NOW + 1, force=True)
    assert len(w.sent) == 1 and w.state()["digest"] == NOW + 1


def test_a_dry_run_shows_the_digest_even_inside_the_period(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"acme/widgets": [stale(1)]}, agents=("agent-hq",))
    w.path.write_text(json.dumps({"digest": NOW - 1}))
    res = w.tick(make_cfg(), dry_run=True)
    (entry,) = res["sent"]
    assert entry["digest"] is True and entry["to"] == "sess/agent-hq" and w.sent == []
    assert json.loads(w.path.read_text()) == {"digest": NOW - 1}


def test_hq_as_owner_gets_one_message_not_two(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"acme/widgets": [stale(1)]})
    w.tick(make_cfg(owners=[{"repo": "acme/*", "agent": "agent-hq"}]))
    assert [s[0] for s in w.sent] == ["sess/agent-hq"]


def test_an_empty_notify_sends_no_copy(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"acme/widgets": [stale(1)]})
    w.tick(make_cfg(notify=""))
    assert [s[0] for s in w.sent] == ["sess/agent-a"]


def test_a_failed_repo_is_counted_and_the_others_go_on(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"acme/widgets": rh.GhError("404"), "acme/gadgets": [stale(2)], "acme/gizmos": []})
    res = w.tick(make_cfg())
    assert (res["repos"], res["failed"]) == (3, 1) and res["skipped"] == ["acme/widgets"]
    assert any("acme/gadgets" in s[1] for s in w.sent) and not any("blind" in s[1] for s in w.sent)
    assert w.state()["failed"] == 1


def test_more_than_half_failed_sends_one_blind_line_per_dedup_period(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"acme/a": rh.GhError("x"), "acme/b": rh.GhError("x"), "acme/c": []})
    cfg = make_cfg(every_minutes=1)
    w.tick(cfg)
    (to, body, wake), = w.sent
    assert to == "sess/agent-hq" and body.startswith("repo-hygiene: blind") and "2 of 3" in body and wake is False
    w.tick(cfg, NOW + 2 * 60)
    assert len(w.sent) == 1
    w.tick(cfg, NOW + 25 * H)
    assert len(w.sent) == 2
    assert w.state()["last_ok"] is None               # never a good run


def test_an_org_that_cannot_be_listed_counts_as_a_failure(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {})
    def boom(run, org, skip):
        raise rh.GhError("no access")
    monkeypatch.setattr(rh, "list_repos", boom)
    res = w.tick(make_cfg())
    assert (res["repos"], res["failed"]) == (1, 1) and res["skipped"] == ["acme"]


def test_dry_run_returns_the_would_send_list_and_writes_nothing(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"acme/widgets": [stale(1)]})
    res = w.tick(make_cfg(enabled=False), dry_run=True)
    assert w.sent == [] and not w.path.exists()
    assert res["sent"][0]["to"] == "sess/agent-a" and "#1" in res["sent"][0]["text"]


def test_dry_run_ignores_the_interval_gate(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"acme/widgets": [stale(1)]})
    cfg = make_cfg()
    w.tick(cfg)
    assert w.tick(cfg, NOW + 60, dry_run=True)["repos"] == 1


def hold_lock(path):
    import fcntl
    fd = open(str(path) + ".lock", "a+")
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return fd


def test_a_tick_while_another_pass_holds_the_lock_is_busy_and_does_nothing(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"acme/widgets": [stale(1)]})
    held = hold_lock(w.path)
    try:
        res = w.tick(make_cfg())
        assert res["busy"] is True and res["sent"] == [] and res["repos"] == 0
        assert w.runs == [] and w.sent == [] and not w.path.exists()
        res = w.tick(make_cfg(), force=True)
        assert res.get("busy") is True and w.sent == [] and not w.path.exists()
    finally:
        held.close()
    assert "busy" not in w.tick(make_cfg())                          # the holder is gone: the pass runs
    assert len(w.sent) == 2


def test_the_lock_is_released_after_a_normal_tick_and_after_a_failing_one(tmp_path, monkeypatch):
    import fcntl
    w = World(tmp_path, monkeypatch, {"acme/widgets": [stale(1)]})
    w.tick(make_cfg())
    held = hold_lock(w.path)                                          # raises BlockingIOError when the tick kept it
    fcntl.flock(held, fcntl.LOCK_UN)
    held.close()

    def boom(*a, **kw):
        raise RuntimeError("boom")

    monkeypatch.setattr(rh, "_read_repos", boom)
    with pytest.raises(RuntimeError):
        w.tick(make_cfg(), force=True)
    hold_lock(w.path).close()


def test_a_dry_run_takes_no_lock(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"acme/widgets": [stale(1)]})
    held = hold_lock(w.path)
    try:
        res = w.tick(make_cfg(), dry_run=True)
        assert "busy" not in res and res["repos"] == 1 and res["sent"]
    finally:
        held.close()


def test_owners_with_nobody_to_receive_are_listed_and_not_recorded(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"acme/widgets": [stale(1)]}, agents=())
    res = w.tick(make_cfg())
    assert res["undelivered"] == ["agent-a"] and res["sent"] == [] and w.sent == [] and w.state()["sent"] == {}
    assert w.tick(make_cfg(), NOW + 1, force=True)["undelivered"] == ["agent-a"]
    assert World(tmp_path, monkeypatch, {}).tick(make_cfg(), NOW + 2, force=True)["undelivered"] == []


def test_a_dry_run_lists_the_copy_to_notify_too(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"acme/widgets": [stale(1)]})
    res = w.tick(make_cfg(), dry_run=True)
    assert [m["to"] for m in res["sent"]] == ["sess/agent-a", "sess/agent-hq"] and w.sent == []
    assert res["sent"][1]["copy"] is True and not res["sent"][1]["text"].startswith("[wake:ALARM]")


def test_a_wall_check_that_raises_skips_the_copy_and_the_state_is_still_written(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"acme/widgets": [stale(1)]})
    rows = []
    monkeypatch.setattr(rh, "log", lambda row: rows.append(row))

    def boom(cfg, a, b, what):
        raise RuntimeError("pools broke")

    monkeypatch.setattr(rh.pools_mod, "crossing", boom)
    cfg = make_cfg(every_minutes=1)
    w.tick(cfg)
    assert [s[0] for s in w.sent] == ["sess/agent-a"]                       # the owner's message went, the copy did not
    assert "stale-pr|acme/widgets" in w.state()["sent"]                     # and the state was written: no resend loop
    failed = [r for r in rows if r["action"] == "repo_hygiene_send_failed"]
    assert failed and failed[0]["to"] == "sess/agent-hq" and "pools broke" in failed[0]["error"]
    w.tick(cfg, NOW + 2 * 60)
    assert len(w.sent) == 1


def many_repos(n):
    return {f"acme/r{i:03d}": [stale(i + 1)] for i in range(n)}


def test_a_message_is_cut_at_the_line_cap_and_the_rest_goes_in_the_next_pass(tmp_path, monkeypatch):
    assert rh.MAX_MESSAGE_LINES == 60
    w = World(tmp_path, monkeypatch, many_repos(70))
    cfg = make_cfg(every_minutes=1)
    w.tick(cfg)
    body = w.sent[0][1]
    lines = body.split("\n")
    assert lines[0].startswith("[wake:ALARM] repo-hygiene: 70 alarm line(s)")
    assert len(lines) == 1 + 60 + 1 and lines[-1] == "- +10 more line(s); run hk repo-hygiene run --dry-run for the full list"
    assert all(line.startswith("- acme/r") for line in lines[1:-1])
    assert w.sent[1][1] == body.replace("[wake:ALARM] ", "", 1)               # the copy has the same cut
    assert len(w.state()["sent"]) == 60                                      # only what was shown is recorded
    w.tick(cfg, NOW + 2 * 60)
    rest = w.sent[2][1].split("\n")
    assert len(rest) == 1 + 10 and "more line(s)" not in w.sent[2][1] and {x.split(":")[0] for x in rest[1:]} == {
        f"- acme/r{i:03d}" for i in range(60, 70)}
    assert len(w.state()["sent"]) == 70


def test_a_message_of_exactly_the_cap_is_not_cut(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, many_repos(60))
    w.tick(make_cfg())
    assert len(w.sent[0][1].split("\n")) == 61 and "more line(s)" not in w.sent[0][1]


def test_a_dry_run_shows_every_line(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, many_repos(70))
    text = w.tick(make_cfg(), dry_run=True)["sent"][0]["text"]
    assert len(text.split("\n")) == 71 and "more line(s)" not in text


def test_the_state_keeps_the_orphan_count_per_repo(tmp_path, monkeypatch):
    w = World(tmp_path, monkeypatch, {"acme/widgets": []})
    monkeypatch.setattr(rh, "collect", lambda run, full, d, o, now: rh.Repo(full, "main", True, branches=[
        rh.Branch("main", False, now), rh.Branch("old", False, now - 40 * 24 * H)]))
    w.tick(make_cfg())
    assert w.state()["orphans"] == {"acme/widgets": 1}


def test_the_default_state_path_is_next_to_the_compact_log(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert rh.state_path() == compact.root() / "repo-hygiene.json"


def test_the_daemon_runs_the_tick_and_logs_its_failure():
    assert "repo_hygiene_error" in compact.TICK_ERRORS
    text = open(compact.__file__, encoding="utf-8").read()
    assert "repohygiene.tick_background(cfg, now)" in text


def test_background_tick_runs_once_at_a_time_and_logs_a_failure(monkeypatch):
    import threading
    cfg = make_cfg(enabled=True, orgs=["acme"])
    gate, started, logged, calls = threading.Event(), threading.Event(), [], []

    def slow(cfg_, now=None, **kw):
        calls.append(1)
        started.set()
        gate.wait(5)

    monkeypatch.setattr(rh, "tick", slow)
    monkeypatch.setattr(rh, "_worker", [None])
    assert rh.tick_background(cfg) is True
    assert started.wait(5)
    assert rh.tick_background(cfg) is False                  # one pass is still running: no second one
    gate.set()
    rh._worker[0].join(5)
    assert calls == [1]

    def boom(cfg_, now=None, **kw):
        raise RuntimeError("gh gone")

    monkeypatch.setattr(rh, "tick", boom)
    monkeypatch.setattr(rh, "log", lambda row: logged.append(row))
    assert rh.tick_background(cfg) is True
    rh._worker[0].join(5)
    assert logged and logged[0]["action"] == "repo_hygiene_error" and "gh gone" in logged[0]["error"]


def test_background_tick_does_nothing_while_off_or_without_orgs(monkeypatch):
    monkeypatch.setattr(rh, "_worker", [None])
    assert rh.tick_background(make_cfg(enabled=False, orgs=["acme"])) is False
    assert rh.tick_background(make_cfg(enabled=True, orgs=[])) is False


@pytest.mark.parametrize("bad", [None, "x"])
def test_load_state_ignores_garbage(tmp_path, bad):
    p = tmp_path / "s.json"
    if bad:
        p.write_text(bad)
    assert rh.load_state(p) == {}
