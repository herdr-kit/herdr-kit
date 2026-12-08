# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""repo-hygiene and the pool wall: a manual `run` by an agent delivers only where the wall allows; the daemon's pass,
`status` and `--dry-run` are unchanged (no real gh, no real inbox)."""
import json

import pytest

from herdr_kit import cli, config, idlewatch, repohygiene as rh

CONFIG = '''
[[profile]]
name = "prof-a"
pool = "poola"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_a" }}
[[profile]]
name = "prof-b"
pool = "poolb"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_b" }}
[[pool]]
name = "poola"
[[pool]]
name = "poolb"
[[session]]
name = "sess-a"
profile = "prof-a"
projects = ["projaa"]
[[session]]
name = "sess-b"
profile = "prof-b"
projects = ["projbb"]
[[project]]
name = "projaa"
path = "{home}/projaa"
agents = ["Agentaa", "Hqa"]
[[project]]
name = "projbb"
path = "{home}/projbb"
agents = ["Agentbb", "Hqb"]
[repo_hygiene]
enabled = true
orgs = ["acme"]
notify = "{notify}"
[[repo_hygiene.owner]]
repo = "acme/widgets"
agent = "{owner}"
'''

RUNNING = {"agentaa": ("sess-a", {"name": "agentaa"}), "hqa": ("sess-a", {"name": "hqa"}),
           "agentbb": ("sess-b", {"name": "agentbb"}), "hqb": ("sess-b", {"name": "hqb"})}


class FakeGh:
    def __call__(self, args):
        if args[:2] == ["repo", "list"]:
            return [{"name": "widgets", "isArchived": False, "deleteBranchOnMerge": True,
                     "defaultBranchRef": {"name": "main"}}]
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
def world(home, write_config, monkeypatch):
    class World:
        def __init__(self):
            self.sent, self.log = [], []

        def config(self, owner="agentbb", notify="hqa"):
            write_config(CONFIG.format(home=home, owner=owner, notify=notify))

        def agent(self, session):
            monkeypatch.setenv("HERDR_ENV", "1")
            monkeypatch.setenv("HERDR_SESSION", session)

        def run(self, argv, capsys):
            try:
                code = cli.main(argv)
            except SystemExit as e:
                code = e.code
            cap = capsys.readouterr()
            return (code if isinstance(code, int) else (1 if code else 0)), cap.out + cap.err

        def walls(self):
            return [r for r in self.log if r["action"] == "repo_hygiene_wall"]

        def state(self):
            return json.loads(rh.state_path().read_text())

    w = World()
    monkeypatch.setattr(rh, "default_runner", lambda: FakeGh())
    monkeypatch.setattr(idlewatch, "running_agents", lambda cfg: dict(RUNNING))
    monkeypatch.setattr(rh, "mail", lambda to, body, wake: w.sent.append((to, body, wake)))
    monkeypatch.setattr(rh, "log", lambda row: w.log.append(row))
    return w


def test_a_manual_run_by_an_agent_skips_an_owner_in_another_pool_and_records_nothing(world, capsys):
    world.config(owner="agentbb", notify="hqa")
    world.agent("sess-a")
    code, out = world.run(["repo-hygiene", "run"], capsys)
    assert code == 0 and world.sent == []                               # neither the owner's message nor its copy
    (wall,) = world.walls()
    assert wall["to"] == "sess-b/agentbb" and wall["session"] == "sess-a" and "repo hygiene run" in wall["reason"]
    assert "sess-b/agentbb" in out and "pool wall" in out
    assert world.state()["sent"] == {}                                  # not recorded: the daemon delivers it later
    assert world.state()["last_run"] is None                            # and the interval gate does not hold it back


def test_the_next_daemon_pass_delivers_what_the_manual_run_skipped(world, capsys):
    world.config(owner="agentbb", notify="hqa")
    world.agent("sess-a")
    world.run(["repo-hygiene", "run"], capsys)
    assert world.sent == []
    cfg = config.load(check_paths=False)
    res = rh.tick(cfg, run=FakeGh(), agents=lambda: dict(RUNNING), path=rh.state_path())     # the daemon: force=False
    assert res["sent"][0]["to"] == "sess-b/agentbb" and [s[0] for s in world.sent][0] == "sess-b/agentbb"
    assert "stale-pr|acme/widgets" in world.state()["sent"]


def test_a_manual_run_by_an_agent_delivers_inside_its_own_pool(world, capsys):
    world.config(owner="agentaa", notify="hqa")
    world.agent("sess-a")
    code, _ = world.run(["repo-hygiene", "run"], capsys)
    assert code == 0 and [s[0] for s in world.sent] == ["sess-a/agentaa", "sess-a/hqa"] and world.walls() == []
    assert "stale-pr|acme/widgets" in world.state()["sent"]


def test_a_copy_the_callers_wall_blocks_holds_back_the_whole_message_so_nothing_is_lost(world, capsys, monkeypatch):
    world.config(owner="agentaa", notify="hqb")
    world.agent("sess-a")
    real = rh.pools_mod.crossing
    # the owner's pool and the caller's pool are the same; only the caller's wall to `notify` is made to cross
    monkeypatch.setattr(rh.pools_mod, "crossing", lambda cfg, a, b, what: "crosses" if "run" in what and b == "sess-b" else real(cfg, a, b, what))
    code, out = world.run(["repo-hygiene", "run"], capsys)
    assert code == 0 and world.sent == []                               # neither the owner's message nor its copy
    assert [w["to"] for w in world.walls()] == ["sess-b/hqb"] and "sess-b/hqb" in out
    assert world.state()["sent"] == {} and world.state()["last_run"] is None        # not recorded: nothing is lost
    monkeypatch.setattr(rh.pools_mod, "crossing", real)
    cfg = config.load(check_paths=False)
    rh.tick(cfg, run=FakeGh(), agents=lambda: dict(RUNNING), path=rh.state_path())  # the daemon's next pass
    assert [s[0] for s in world.sent] == ["sess-a/agentaa"]             # the owner gets it (the copy crosses the owner's wall)
    assert "stale-pr|acme/widgets" in world.state()["sent"]


def test_a_copy_that_crosses_the_owners_pool_is_never_sent_but_the_owner_always_gets_the_message(world):
    world.config(owner="agentaa", notify="hqb")                         # the copy goes from the owner's pool A to pool B
    cfg = config.load(check_paths=False)
    rh.tick(cfg, run=FakeGh(), agents=lambda: dict(RUNNING), path=rh.state_path())       # the daemon's pass
    assert [s[0] for s in world.sent] == ["sess-a/agentaa"]
    assert [w["to"] for w in world.walls()] == ["sess-b/hqb"] and world.walls()[0]["session"] == "sess-a"
    assert "stale-pr|acme/widgets" in world.state()["sent"]             # the owner got it: recorded


def test_a_manual_run_by_a_person_is_not_walled(world, capsys):
    world.config(owner="agentbb", notify="hqb")                         # no HERDR_ENV: a plain terminal
    code, _ = world.run(["repo-hygiene", "run"], capsys)
    assert code == 0 and world.sent[0][0] == "sess-b/agentbb" and world.walls() == []
    assert "stale-pr|acme/widgets" in world.state()["sent"]


def test_the_daemons_own_pass_checks_only_the_copy_to_notify(world):
    world.config(owner="agentbb", notify="hqa")
    cfg = config.load(check_paths=False)
    rh.tick(cfg, run=FakeGh(), agents=lambda: dict(RUNNING), path=rh.state_path())
    assert [s[0] for s in world.sent] == ["sess-b/agentbb"]            # the copy: owner's pool B to notify's pool A, walled
    assert [w["to"] for w in world.walls()] == ["sess-a/hqa"] and world.walls()[0]["session"] == "sess-b"
    assert "repo hygiene notify" in world.walls()[0]["reason"]


def test_dry_run_and_status_stay_outside_the_wall(world, capsys):
    world.config(owner="agentbb", notify="hqa")
    world.agent("sess-a")
    code, out = world.run(["repo-hygiene", "run", "--dry-run"], capsys)
    assert code == 0 and "would send to sess-b/agentbb" in out and world.sent == [] and world.walls() == []
    code, out = world.run(["repo-hygiene", "status"], capsys)
    assert code == 0 and "repo_hygiene: on" in out


def test_a_wall_check_that_raises_in_a_manual_run_sends_nothing_and_records_nothing(world, capsys, monkeypatch):
    world.config(owner="agentaa", notify="hqa")
    world.agent("sess-a")
    monkeypatch.setattr(rh.pools_mod, "crossing", lambda *a: 1 / 0)
    code, _ = world.run(["repo-hygiene", "run"], capsys)
    assert code == 0 and world.sent == [] and world.state()["sent"] == {}
    assert any(r["action"] == "repo_hygiene_send_failed" for r in world.log)


def test_the_blind_line_of_a_manual_run_is_walled_too(world, capsys):
    world.config(owner="agentaa", notify="hqb")
    world.agent("sess-a")

    class Blind(FakeGh):
        def __call__(self, args):
            raise rh.GhError("no gh")

    cfg = config.load(check_paths=False)
    res = rh.tick(cfg, run=Blind(), agents=lambda: dict(RUNNING), path=rh.state_path(), force=True, caller="sess-a")
    assert world.sent == [] and res["walled"] == ["sess-b/hqb"] and [w["to"] for w in world.walls()] == ["sess-b/hqb"]
    assert "blind" not in world.state()                                  # not recorded: the daemon says it later


def test_the_digest_of_a_manual_run_is_walled_too(world, capsys):
    world.config(owner="nobodyruns", notify="hqb")
    world.agent("sess-a")
    cfg = config.load(check_paths=False)
    res = rh.tick(cfg, run=FakeGh(), agents=lambda: dict(RUNNING), path=rh.state_path(), force=True, caller="sess-a")
    assert world.sent == [] and res["walled"] == ["sess-b/hqb"] and "digest" not in world.state()
    assert world.state().get("last_run") is None                         # walled: the daemon's pass is not held back
    rh.tick(cfg, run=FakeGh(), agents=lambda: dict(RUNNING), path=rh.state_path())       # the daemon's own pass
    (to, body, wake), = world.sent
    assert to == "sess-b/hqb" and wake is False and body.startswith("repo-hygiene digest:")


ONE_POOL = '''
[[profile]]
name = "prof-a"
pool = "poola"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_a" }}
[[pool]]
name = "poola"
[[session]]
name = "sess-a"
profile = "prof-a"
projects = ["projaa"]
[[project]]
name = "projaa"
path = "{home}/projaa"
agents = ["Agentaa", "Hqa"]
[repo_hygiene]
enabled = true
orgs = ["acme"]
notify = "hqa"
[[repo_hygiene.owner]]
repo = "acme/widgets"
agent = "agentaa"
'''


def test_with_one_pool_nothing_is_walled_even_for_an_agent(world, capsys, home, write_config):
    write_config(ONE_POOL.format(home=home))
    world.agent("sess-a")
    code, _ = world.run(["repo-hygiene", "run"], capsys)
    assert code == 0 and [s[0] for s in world.sent] == ["sess-a/agentaa", "sess-a/hqa"] and world.walls() == []


def test_a_pane_that_is_not_a_configured_session_is_refused_before_anything_is_sent(world, capsys):
    world.config(owner="agentaa", notify="hqa")
    world.agent("not-a-session")
    code, out = world.run(["repo-hygiene", "run"], capsys)
    assert code == 3 and world.sent == [] and not rh.state_path().exists()
