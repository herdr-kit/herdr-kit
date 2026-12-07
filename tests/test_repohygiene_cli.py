# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""hk repo-hygiene run|status and the doctor row (no real gh, no real inbox)."""
import json

import pytest

from herdr_kit import cli, config, idlewatch, repohygiene as rh

H = 3600.0

PROJ = '''
[[project]]
name = "x"
path = "{home}"
agents = ["Agent-A"]
'''

ON = '''
[repo_hygiene]
enabled = true
orgs = ["acme"]
notify = "agent-hq"
[[repo_hygiene.owner]]
repo = "acme/*"
agent = "agent-a"
'''


def cfg_of(write_config, home, extra=""):
    write_config(PROJ.format(home=home) + extra)
    return config.load()


def run(argv, capsys):
    try:
        code = cli.main(argv)
    except SystemExit as e:
        code = e.code
    cap = capsys.readouterr()
    return (code if isinstance(code, int) else (1 if code else 0)), cap.out, cap.err


class FakeGh:
    """A gh that knows one repo with one old PR."""

    def __init__(self):
        self.calls = []

    def __call__(self, args):
        self.calls.append(list(args))
        if args[:2] == ["repo", "list"]:
            return [{"name": "widgets", "isArchived": False, "deleteBranchOnMerge": True, "defaultBranchRef": {"name": "main"}}]
        if args[:2] == ["pr", "list"]:
            if "open" in args:
                return [{"number": 9, "title": "work", "author": {"login": "alice", "is_bot": False},
                         "createdAt": "2020-01-01T00:00:00Z", "headRefName": "w", "isDraft": False}]
            return []
        if args[:2] == ["api", "graphql"]:
            q = next(a for a in args if a.startswith("query="))
            return {"data": {"repository": {"refs": {"pageInfo": {"hasNextPage": False}, "nodes": []}} if "refs(" in q
                             else {}}}
        return [{"name": "main", "protected": True}]


@pytest.fixture
def fake_gh(monkeypatch):
    gh = FakeGh()
    monkeypatch.setattr(rh, "default_runner", lambda: gh)
    monkeypatch.setattr(idlewatch, "running_agents", lambda cfg: {"agent-a": ("sess", {"name": "agent-a"}),
                                                                  "agent-hq": ("sess", {"name": "agent-hq"})})
    sent = []
    monkeypatch.setattr(rh, "mail", lambda to, body, wake: sent.append((to, body, wake)))
    gh.sent = sent
    return gh


def test_dry_run_prints_the_alarms_and_writes_no_state(home, write_config, fake_gh, capsys):
    write_config(PROJ.format(home=home) + ON.replace("enabled = true", "enabled = false"))
    code, out, _ = run(["repo-hygiene", "run", "--dry-run"], capsys)
    assert code == 0 and "acme/widgets" in out and "#9" in out and "sess/agent-a" in out
    assert fake_gh.sent == [] and not rh.state_path().exists()


def test_dry_run_json(home, write_config, fake_gh, capsys):
    write_config(PROJ.format(home=home) + ON)
    code, out, _ = run(["repo-hygiene", "run", "--dry-run", "--json"], capsys)
    doc = json.loads(out)
    assert code == 0 and doc["repos"] == 1 and doc["failed"] == 0 and doc["sent"][0]["kinds"] == ["stale-pr"]


def test_run_while_off_says_so_and_exits_2(home, write_config, fake_gh, capsys):
    write_config(PROJ.format(home=home) + ON.replace("enabled = true", "enabled = false"))
    code, out, err = run(["repo-hygiene", "run"], capsys)
    assert code == 2 and "repo_hygiene is off" in out + err
    assert fake_gh.calls == [] and fake_gh.sent == []


def test_run_sends_and_ignores_the_interval(home, write_config, fake_gh, capsys):
    write_config(PROJ.format(home=home) + ON)
    assert run(["repo-hygiene", "run"], capsys)[0] == 0
    assert [s[0] for s in fake_gh.sent] == ["sess/agent-a", "sess/agent-hq"]
    assert run(["repo-hygiene", "run"], capsys)[0] == 0               # not gated by every_minutes; dedup holds it back
    assert len(fake_gh.sent) == 2


def test_run_while_another_pass_holds_the_lock_says_so_and_sends_nothing(home, write_config, fake_gh, capsys):
    import fcntl
    write_config(PROJ.format(home=home) + ON)
    with open(str(rh.state_path()) + ".lock", "a+") as held:
        fcntl.flock(held, fcntl.LOCK_EX | fcntl.LOCK_NB)
        code, out, err = run(["repo-hygiene", "run"], capsys)
        assert code == 2 and "another repo-hygiene pass is running" in out + err
        assert fake_gh.calls == [] and fake_gh.sent == [] and not rh.state_path().exists()
        code, out, _ = run(["repo-hygiene", "run", "--json"], capsys)
        assert code == 2 and json.loads(out)["busy"] is True


def test_owners_with_nobody_to_receive_their_alarms_are_printed(home, write_config, fake_gh, monkeypatch, capsys):
    write_config(PROJ.format(home=home) + ON)
    monkeypatch.setattr(idlewatch, "running_agents", lambda cfg: {})          # neither the owner nor notify runs
    code, out, _ = run(["repo-hygiene", "run", "--dry-run"], capsys)
    assert code == 0 and "agent-a" in out and "nobody to receive" in out and "0 message(s)" in out
    code, out, _ = run(["repo-hygiene", "run", "--dry-run", "--json"], capsys)
    assert json.loads(out)["undelivered"] == ["agent-a"]
    code, out, _ = run(["repo-hygiene", "run"], capsys)
    assert "nobody to receive" in out and fake_gh.sent == [] and "stale-pr|acme/widgets" not in rh.load_state(rh.state_path()).get("sent", {})


def test_a_dry_run_says_how_many_messages_would_be_sent(home, write_config, fake_gh, capsys):
    write_config(PROJ.format(home=home) + ON)
    code, out, _ = run(["repo-hygiene", "run", "--dry-run"], capsys)
    assert "would send to sess/agent-a" in out and "would send to sess/agent-hq" in out       # the owner's and the copy
    assert "2 message(s) would be sent" in out and "nobody to receive" not in out
    assert fake_gh.sent == []


def test_a_json_result_always_has_the_undelivered_list(home, write_config, fake_gh, capsys):
    write_config(PROJ.format(home=home) + ON)
    assert json.loads(run(["repo-hygiene", "run", "--dry-run", "--json"], capsys)[1])["undelivered"] == []


def test_status_before_the_first_run(home, write_config, capsys):
    write_config(PROJ.format(home=home) + ON)
    code, out, _ = run(["repo-hygiene", "status"], capsys)
    assert code == 0 and "never" in out


def test_status_shows_the_last_run_and_the_orphan_counts(home, write_config, capsys):
    write_config(PROJ.format(home=home) + ON)
    import time
    now = time.time()
    rh.state_path().write_text(json.dumps({
        "last_run": now - 600, "last_ok": now - 600, "repos": 5, "failed": 1,
        "sent": {"stale-pr|acme/widgets": now - 3600, "red-check|acme/widgets": now - 30 * H},
        "orphans": {"acme/widgets": 3, "acme/gadgets": 4}}))
    code, out, _ = run(["repo-hygiene", "status"], capsys)
    assert code == 0 and "repos seen: 5" in out and "failed: 1" in out and "alarms in the last 24 h: 1" in out
    assert "acme/widgets" in out and "acme/gadgets" in out and "total 7" in out
    code, out, _ = run(["repo-hygiene", "status", "--json"], capsys)
    doc = json.loads(out)
    assert doc["repos"] == 5 and doc["failed"] == 1 and doc["alarms_24h"] == 1
    assert doc["orphans"] == {"acme/widgets": 3, "acme/gadgets": 4} and doc["orphans_total"] == 7


# --- doctor ---------------------------------------------------------------------------------------------------------

def doctor_rows(cfg):
    rows = []
    rh.doctor_check(cfg, lambda state, what, hint="", id=None, **kw: rows.append((state, what, id)))
    return rows


def test_doctor_has_no_row_while_off(home, write_config):
    assert doctor_rows(cfg_of(write_config, home)) == []


def test_doctor_warns_for_empty_orgs(home, write_config):
    rows = doctor_rows(cfg_of(write_config, home, "[repo_hygiene]\nenabled = true\n"))
    assert [(r[0], r[2]) for r in rows] == [("!", "repo_hygiene")] and "orgs is empty" in rows[0][1]


def test_doctor_warns_when_the_last_good_run_is_older_than_three_intervals(home, write_config):
    import time
    cfg = cfg_of(write_config, home, ON)
    cfg.repo_hygiene["every_minutes"] = 10
    rh.state_path().write_text(json.dumps({"last_run": time.time(), "last_ok": time.time() - 31 * 60}))
    assert any(r[0] == "!" and "no successful run" in r[1] for r in doctor_rows(cfg))
    rh.state_path().write_text(json.dumps({"last_run": time.time(), "last_ok": time.time() - 29 * 60}))
    assert not any(r[0] == "!" and r[2] == "repo_hygiene" for r in doctor_rows(cfg))


def test_doctor_warns_when_it_never_succeeded(home, write_config):
    import time
    cfg = cfg_of(write_config, home, ON)
    rh.state_path().write_text(json.dumps({"last_run": time.time(), "last_ok": None}))
    assert any(r[0] == "!" and "no successful run" in r[1] for r in doctor_rows(cfg))


def test_doctor_warns_for_an_owner_that_is_not_a_known_agent(home, write_config):
    cfg = cfg_of(write_config, home, ON + '[[repo_hygiene.owner]]\nrepo = "other/*"\nagent = "ghost"\n')
    rows = doctor_rows(cfg)
    assert [(r[0], r[2]) for r in rows if r[0] == "!"] == [("!", "repo_hygiene:owner:ghost")]


def test_doctor_row_is_ok_otherwise(home, write_config):
    import time
    cfg = cfg_of(write_config, home, ON)
    rh.state_path().write_text(json.dumps({"last_run": time.time(), "last_ok": time.time(), "repos": 4, "failed": 0}))
    rows = doctor_rows(cfg)
    assert [(r[0], r[2]) for r in rows] == [("✓", "repo_hygiene")]


def test_doctor_never_raises(home, write_config, monkeypatch):
    cfg = cfg_of(write_config, home, ON)
    monkeypatch.setattr(rh, "load_state", lambda p: 1 / 0)
    rows = doctor_rows(cfg)
    assert rows and rows[0][0] == "!"
