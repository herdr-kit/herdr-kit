# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The pool wall over `hk switch` and `hk handoff`: a refusal before any effect, whoever calls."""
import json
from pathlib import Path

import pytest

from herdr_kit import cli, compact, config, handoff, handoff_progress, idlewatch, inbox, pools, switch, watch
from test_handoff import env  # noqa: F401  (fixture: two sessions s1, s2 and the fake Herdr)

NOW = 1_800_000_000
DAY = 86400
GOLDEN = Path(__file__).parent / "fixtures" / "handoff_plan_old_config.json"


def snap(pct):
    return {"at": NOW - 60, "seven_day_pct": pct, "seven_day_resets_at": str(NOW + 3 * DAY)}


def conf(**kw):
    return {**config.SWITCH_DEFAULTS, "enabled": True, **kw}


# --- hk switch ------------------------------------------------------------------------------------------------

def test_switch_drops_a_candidate_of_another_pool():
    sessions = [("a", "pa"), ("b", "pb"), ("c", "pc")]
    snaps = {"pa": snap(99), "pb": snap(10), "pc": snap(40)}       # b has the most headroom, but is in another pool
    pool_map = {"a": "work", "b": "private", "c": "work"}
    d = switch.decide(conf(), sessions, snaps, {"a": True}, {}, NOW, pools=pool_map)
    assert d["target"] == "c" and d["blocked"] is None
    assert {c["session"]: c["dropped"] for c in d["candidates"]}["b"] == "pool: work -> private"
    assert "dropped: pool: work -> private" in switch.line(d["candidates"][0], NOW)

    d = switch.decide(conf(), sessions[:2], snaps, {"a": True}, {}, NOW, pools=pool_map)
    assert d["target"] is None and d["blocked_code"] == "no_candidate"


def test_switch_override_into_another_pool_is_refused_and_not_probed():
    sessions = [("a", "pa"), ("b", "pb")]
    d = switch.decide(conf(), sessions, {"pa": snap(99), "pb": None}, {"a": True},
                      {"override": {"target": "b"}}, NOW, pools={"a": "work", "b": "private"})
    assert d["blocked_code"] == "override" and "pool: work -> private" in d["blocked"]
    assert d["target"] is None and d["probe"] == []


def test_switch_without_pools_or_in_one_pool_decides_as_before():
    sessions = [("a", "pa"), ("b", "pb"), ("c", "pc")]
    snaps = {"pa": snap(99), "pb": snap(10), "pc": snap(40)}
    old = switch.decide(conf(), sessions, snaps, {"a": True}, {}, NOW)
    same = switch.decide(conf(), sessions, snaps, {"a": True}, {}, NOW, pools={n: "default" for n, _ in sessions})
    assert old == same and old["target"] == "b"


# --- hk handoff -----------------------------------------------------------------------------------------------

@pytest.fixture
def walled(env, home, write_config, monkeypatch):  # noqa: F811
    """The `env` sessions s1 and s2, now in two pools; nothing may start a detached run."""
    write_config(f'''
[[profile]]
name = "one"
pool = "work"
env = {{ CLAUDE_CONFIG_DIR = "{env.c1}" }}
[[profile]]
name = "two"
pool = "private"
env = {{ CLAUDE_CONFIG_DIR = "{env.c2}" }}
[[session]]
name = "s1"
profile = "one"
projects = ["api", "web"]
autostart = []
[[session]]
name = "s2"
profile = "two"
projects = ["api", "web"]
autostart = ["*"]
[[project]]
name = "api"
path = "~/api"
[[project]]
name = "web"
path = "~/web"
agents = ["Web", "Web-Review"]
layout = "split-right"
''')
    monkeypatch.setattr(handoff, "detach", lambda *a, **k: pytest.fail("a detached run started"))
    return env


def nothing_written(e, home):
    writes = [(s, a) for s, a in e.fake.calls if a[:2] not in (("session", "list"), ("agent", "list"))]
    return writes == [] and not (home / ".local" / "state" / "herdr-kit" / "handoff").exists()


def test_handoff_plan_refuses_across_pools(walled, home):
    cfg = config.load()
    why = pools.crossing(cfg, "s1", "s2", "hk handoff")
    assert why and "work" in why and "private" in why and "profile.pool" in why
    p = handoff.plan(cfg, cfg.session("s1"), cfg.session("s2"))
    assert p["refusals"] == [why] and p["move"] == []
    assert nothing_written(walled, home) and not handoff.pending_path("s2").exists()


def test_handoff_from_a_plain_terminal_is_refused_too(walled, home, monkeypatch, capsys):
    monkeypatch.delenv("HERDR_ENV", raising=False)
    with pytest.raises(SystemExit) as e:
        cli.main(["handoff", "s1", "s2"])
    out = capsys.readouterr().out
    assert e.value.code == 1 and "s1 is in pool work, s2 is in pool private" in out
    assert nothing_written(walled, home)


def test_handoff_from_an_agent_pane_and_dry_run_are_refused_too(walled, home, monkeypatch, capsys):
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_SESSION", "s1")
    with pytest.raises(SystemExit) as e:
        cli.main(["handoff", "s1", "s2", "--dry-run"])
    cap = capsys.readouterr()          # since 0.62.2 the CLI refuses an agent first (exit 3, the caller's pool only)
    assert e.value.code == 3 and "pool work" in cap.err and "private" not in cap.err and cap.out == ""
    assert nothing_written(walled, home)


def test_switch_start_handoff_refuses_across_pools(walled, home):
    cfg = config.load()
    assert switch.start_handoff(cfg, "s1", "s2") is False
    assert nothing_written(walled, home)
    reasons = [json.loads(x)["reason"] for x in compact.log_path().read_text().splitlines()]
    assert any("pool work" in r and "pool private" in r for r in reasons)


def test_a_parked_or_running_plan_is_checked_again_across_pools(walled, home, capsys):
    """Config edited after the plan was made: `--run`, resume of a parked handoff and a crashed move all stop."""
    cfg = config.load()
    plan = {"from": "s1", "to": "s2", "move": [{"agent": "api", "project": "api", "pane": "w1:p1", "sid": "x"}],
            "refusals": [], "notes": [], "wait_minutes": 1}
    handoff.pending_path("s2").parent.mkdir(parents=True, exist_ok=True)
    handoff.pending_path("s2").write_text(json.dumps({**plan, "phase": "start"}))
    assert handoff.run(cfg, dict(plan)) is False
    assert handoff.run(cfg, {**plan, "phase": "start"}) is False
    assert handoff.resume_parked(cfg, "s2") is False
    handoff.pending_path("s2").unlink()
    handoff_progress.begin({**plan, "moved": {}})
    assert handoff.resume_parked(cfg, "s2", dry_run=True) is False
    assert capsys.readouterr().out.count("hk handoff: s1 is in pool work, s2 is in pool private") == 4
    assert [a for _, a in walled.fake.calls if a[:2] not in (("session", "list"), ("agent", "list"))] == []


def test_single_pool_config_plans_as_before(env, home):  # noqa: F811
    """Golden: the plan of an old config (no [[profile]], no [[pool]]), recorded from origin/main before this change.
    The home path is replaced by <HOME> on both sides."""
    cfg = config.load()
    p = env.plan()
    assert json.dumps(p, indent=1, sort_keys=True).replace(str(home), "<HOME>") + "\n" == GOLDEN.read_text()
    assert pools.multi(cfg) is False


# --- messages: hk inbox send, the idle watchdog and [[watch]] -----------------------------------------------------

TWO_POOLS = '''
[[profile]]
name = "one"
pool = "work"
env = {{ CLAUDE_CONFIG_DIR = "{home}/c1" }}
[[profile]]
name = "two"
pool = "private"
env = {{ CLAUDE_CONFIG_DIR = "{home}/c2" }}
[[session]]
name = "s1"
profile = "one"
projects = ["x"]
[[session]]
name = "s2"
profile = "two"
projects = ["x"]
[[session]]
name = "s3"
profile = "one"
projects = ["x"]
[[project]]
name = "x"
path = "{home}"
'''


@pytest.fixture
def mail(home, fake_herdr, write_config, monkeypatch):
    """Sessions s1 and s3 in pool work, s2 in pool private; `as_agent(session)` makes the next call that agent's pane."""
    write_config(TWO_POOLS.format(home=home))
    agents = [{"name": "alice", "pane_id": "w1:p1", "agent_status": "idle", "workspace_id": "w1"}]
    fake_herdr.set({"sessions": {n: {"running": True, "workspaces": [], "agents": agents} for n in ("s1", "s2", "s3")}})

    def as_agent(session):
        monkeypatch.setenv("HERDR_ENV", "1")
        monkeypatch.setenv("HERDR_SESSION", session)
        monkeypatch.setenv("HERDR_PANE_ID", "w1:p1")
    return as_agent


def mailbox_files(home):
    """Everything under the mailbox roots of every pool (the default one and each `pools/<pool>/inbox`)."""
    roots = [inbox.root(), *sorted((config.state_dir() / "pools").glob("*/inbox"))]
    return [p for root in roots if root.exists() for p in root.rglob("*")]


def test_inbox_send_across_pools_is_refused_and_leaves_no_file(mail, home):
    mail("s1")
    with pytest.raises(inbox.Refused) as e:
        inbox.send("s2/alice", "hello", wake=True)
    assert "that session is not in pool work (s1)" in str(e.value) and "profile.pool" in str(e.value)
    assert "s2" not in str(e.value) and "private" not in str(e.value)       # an agent is told its own pool only
    assert mailbox_files(home) == []


def test_inbox_send_within_a_pool_works(mail, home):
    mail("s1")
    msg, err = inbox.send("s3/alice", "hello", queue=True)
    assert err is None and msg["to"] == "s3/alice" and msg["from"] == "s1/alice"
    assert [m["body"] for _, m in inbox.pending("s3", "alice")] == ["hello"]
    assert inbox.send("alice", "same session")[1] is None


def test_a_bare_name_is_looked_up_only_in_the_senders_pool(mail, home, fake_herdr):
    with pytest.raises(inbox.InboxError, match=r"several sessions.*hk inbox send s1/alice, s3/alice") as e:
        inbox.send("alice", "x", as_="s3/alice")
    assert "s2" not in str(e.value) and mailbox_files(home) == []
    with pytest.raises(inbox.Refused, match="--as"):
        inbox.send("alice", "x", sender="operator")            # no sender named: nothing is looked up
    assert mailbox_files(home) == []
    state = fake_herdr.state()
    state["sessions"]["s3"]["running"] = False
    fake_herdr.set(state)
    assert inbox.send("alice", "x", as_="s3/alice")[0]["to"] == "s1/alice"


def test_plain_terminal_send_needs_as_when_there_are_pools(mail, home, capsys):
    with pytest.raises(inbox.Refused, match="--as"):
        inbox.send("s1/alice", "x", sender="operator")
    assert mailbox_files(home) == []
    with pytest.raises(SystemExit) as e:
        cli.main(["inbox", "send", "s1/alice", "--from", "operator", "x"])
    assert e.value.code == 3 and "--as" in capsys.readouterr().err
    msg, _ = inbox.send("s1/alice", "x", sender="operator", as_="s3/alice")
    assert msg["from"] == "s3/alice"                       # named: the sender is that agent, in pool work
    with pytest.raises(inbox.Refused, match="s3 is in pool work, s2 is in pool private"):
        inbox.send("s2/alice", "x", as_="s3/alice")        # --as names the sender; it does not lower the wall
    with pytest.raises(inbox.Refused, match="unknown pool for ghost"):
        inbox.send("s1/alice", "x", as_="ghost/alice")     # fail closed: a sender no profile owns
    with pytest.raises(SystemExit) as e:
        cli.main(["inbox", "send", "s2/alice", "--as", "s1/alice", "x"])
    assert e.value.code == 3
    assert [p.name for p in mailbox_files(home) if p.suffix == ".json"] and not (inbox.root() / "s2").exists()


def test_as_inside_a_pane_cannot_name_another_agent_or_lower_the_wall(mail, home):
    mail("s1")
    with pytest.raises(inbox.InboxError, match="inside a pane the sender is its agent"):
        inbox.send("s2/alice", "x", as_="s2/alice")
    with pytest.raises(inbox.Refused):
        inbox.send("s2/alice", "x", as_="s1/alice")
    assert mailbox_files(home) == []


def test_plain_terminal_send_works_with_one_pool(home, fake_herdr):
    fake_herdr.set({"sessions": {"s1": {"running": True, "workspaces": [], "agents": []}}})
    msg, _ = inbox.send("s1/bob", "x", sender="operator", queue=True)
    assert msg["from"] == "operator"
    msg, _ = inbox.send("s1/bob", "y", as_="s1/alice", queue=True)
    assert msg["from"] == "s1/alice"


IDLE = '''
[idle_watch]
enabled = true
[[idle_watch.agent]]
name = "lane"
message = "[wake:REQUEST] WIP 0 since {since}"
'''


def idle_world(tmp_path, cfg, hq_session):
    sent, alarms = [], []

    def agents():
        return {"lane": ("s1", {"name": "lane", "agent_status": "idle", "state_change_seq": 1, "cwd": "/r", "pane_id": "p"}),
                "hq": (hq_session, {"name": "hq", "agent_status": "idle", "state_change_seq": 1, "pane_id": "q"})}

    def tick(now):
        return idlewatch.tick(cfg, now, agents=agents, prs=lambda cwd: [], path=tmp_path / "idle.json",
                              send=lambda to, body, wake: sent.append((to, body, wake)),
                              alarm=lambda s, t: alarms.append(t))
    return sent, alarms, tick


def wall_lines():
    return [json.loads(x) for x in compact.log_path().read_text().splitlines() if "wall" in x]


def test_idle_watch_notify_to_another_pool_is_not_sent_and_is_logged(home, write_config, tmp_path):
    write_config(TWO_POOLS.format(home=home) + IDLE.replace('enabled = true', 'enabled = true\nwakes_before_alarm = 1'))
    cfg = config.load()
    sent, alarms, tick = idle_world(tmp_path, cfg, "s2")          # lane is in s1 (work), hq in s2 (private)
    tick(1000)
    tick(1000 + 20 * 60)
    assert sent == [("s1/lane", sent[0][1], True)]                # the agent itself is woken, HQ gets no copy
    tick(1000 + 40 * 60)                                          # the second check would alarm: HQ is not told either
    assert [s[0] for s in sent] == ["s1/lane"] and len(alarms) == 1   # the desktop alarm is not a message
    lines = wall_lines()
    assert [x["action"] for x in lines] == ["idle_watch_wall", "idle_watch_wall"]
    assert lines[0]["agent"] == "lane" and "s1 is in pool work, s2 is in pool private" in lines[0]["reason"]


def test_idle_watch_notify_within_a_pool_and_with_one_pool_is_sent_as_before(home, write_config, tmp_path):
    write_config(TWO_POOLS.format(home=home) + IDLE)
    sent, _, tick = idle_world(tmp_path, config.load(), "s3")
    tick(1000)
    tick(1000 + 20 * 60)
    assert [s[0] for s in sent] == ["s1/lane", "s3/hq"]
    write_config('[[project]]\nname = "x"\npath = "%s"\n' % home + IDLE)
    sent, _, tick = idle_world(tmp_path / "again", config.load(), "elsewhere")
    (tmp_path / "again").mkdir()
    tick(1000)
    tick(1000 + 20 * 60)
    assert [s[0] for s in sent] == ["s1/lane", "elsewhere/hq"]
    assert not compact.log_path().exists() or wall_lines() == []


def test_watch_wake_is_not_sent_when_the_pool_of_its_agent_is_unknown_and_is_logged(home, write_config):
    write_config(TWO_POOLS.format(home=home))
    sent = []

    def send(*a, **k):
        sent.append(a)
        return {"id": "m"}, None
    out = lambda *a: b"red\n"      # noqa: E731
    ghost = config.Watch(name="ci", agent="ghost/lead", command=["x"], every=60)
    assert watch.run(ghost, now=1000.0, send=send, execute=out)["action"] == "changed"
    assert sent == []
    st = watch.load_state("ci")
    assert "unknown pool for ghost" in st["wake_error"] and st["last_hash"] is None      # decided again next run
    line, = wall_lines()
    assert line["action"] == "watch_wall" and line["watch"] == "ci"
    ok = config.Watch(name="ok", agent="s1/lead", command=["x"], every=60)
    assert watch.run(ok, now=1000.0, send=send, execute=out)["action"] == "changed" and len(sent) == 1


# --- P13: an unloadable config fails closed only where it had pools -------------------------------------------

BROKEN_POOLS = '[[profile]]\nname = "w"\npool = "work"\n[[session]]\nname = "s1"\nprofile = "nope"\n'
BROKEN_OLD = '[[session]]\nname = "s1"\nenv = 7\n[[session]]\nname = "s1"\n'


@pytest.mark.parametrize("text", [BROKEN_POOLS, '[[pool]]\nname = "x"\n[[session]]\nname = "s1"\nbad bad\n',
                                  '[[ pool ]]\nname = "x"\n[[session]]\nname = "s1"\nbad bad\n',
                                  '[[session]]\nname = "s1"\nbad bad\n[["pool"]]\n'])
def test_inbox_send_is_refused_when_a_config_with_pools_does_not_load(home, write_config, fake_herdr, text, capsys):
    write_config(text)
    fake_herdr.set({"sessions": {"s1": {"running": True, "workspaces": [], "agents": [
        {"name": "alice", "pane_id": "w1:p1", "agent_status": "idle", "workspace_id": "w1"}]}}})
    with pytest.raises(inbox.Refused, match=r"config unreadable, pool wall cannot be checked \(hk doctor\)"):
        inbox.send("s1/alice", "x", sender="operator", queue=True)
    assert mailbox_files(home) == []
    with pytest.raises(SystemExit) as e:
        cli.main(["inbox", "send", "s1/alice", "--from", "operator", "x"])
    assert e.value.code == 3 and "config unreadable" in capsys.readouterr().err


# A profile without a `pool` key is in pool `default`: no pool word, so provably one pool, whatever else is wrong.
@pytest.mark.parametrize("text", [BROKEN_OLD, '[[session]]\nname = "s1"\nbad bad\n',
                                  '[[\tprofile ]]\nname = "w"\n[[session]]\nname = "s1"\nbad bad\n',
                                  '[[session]]\nname = "s1"\n  profile="x"\nbad bad\n',
                                  '[[session]]\nname = "s1"\nprofile = "z\n'])
def test_inbox_send_still_works_when_a_config_without_pools_does_not_load(home, write_config, fake_herdr, text):
    write_config(text)
    with pytest.raises((config.ConfigError, ValueError)):                 # the fixture really is a config that does not load
        config.load(check_paths=False)
    fake_herdr.set({"sessions": {"s1": {"running": True, "workspaces": [], "agents": [
        {"name": "alice", "pane_id": "w1:p1", "agent_status": "idle", "workspace_id": "w1"}]}}})
    msg, err = inbox.send("s1/alice", "x", sender="operator", queue=True)
    assert err is None and msg["to"] == "s1/alice"


def test_inbox_send_without_a_config_file_works(home, fake_herdr):
    fake_herdr.set({"sessions": {"s1": {"running": True, "workspaces": [], "agents": [
        {"name": "alice", "pane_id": "w1:p1", "agent_status": "idle", "workspace_id": "w1"}]}}})
    assert not config.config_path().exists()
    msg, err = inbox.send("s1/alice", "x", sender="operator", queue=True)
    assert err is None


def test_watch_skips_the_wake_and_logs_when_a_config_with_pools_does_not_load(home, write_config):
    write_config(BROKEN_POOLS)
    sent = []

    def send(*a, **k):
        sent.append(a)
        return {"id": "m"}, None
    w = config.Watch(name="ci", agent="s1/lead", command=["x"], every=60)
    assert watch.run(w, now=1000.0, send=send, execute=lambda *a: b"red\n")["action"] == "changed"
    assert sent == []
    assert "config unreadable" in watch.load_state("ci")["wake_error"]
    line, = wall_lines()
    assert line["action"] == "watch_wall" and line["watch"] == "ci" and "config unreadable" in line["reason"]


def test_watch_still_wakes_when_a_config_without_pools_does_not_load(home, write_config):
    write_config(BROKEN_OLD)
    with pytest.raises((config.ConfigError, ValueError)):
        config.load(check_paths=False)
    sent = []

    def send(*a, **k):
        sent.append(a)
        return {"id": "m"}, None
    w = config.Watch(name="ci", agent="s1/lead", command=["x"], every=60)
    assert watch.run(w, now=1000.0, send=send, execute=lambda *a: b"red\n")["action"] == "changed"
    assert len(sent) == 1 and (not compact.log_path().exists() or wall_lines() == [])


# --- `hk switch now` and the status path rank with pools (P10) -----------------------------------------------

SWITCH_CONFIG = '''
[switch]
enabled = true
[[profile]]
name = "pc"
pool = "work"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_c" }}
[[profile]]
name = "pb"
pool = "work"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_b" }}
[[profile]]
name = "pd"
pool = "private"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_d" }}
[[session]]
name = "c"
profile = "pc"
projects = []
[[session]]
name = "b"
profile = "pb"
projects = []
[[session]]
name = "d"
profile = "pd"
projects = []
'''


@pytest.fixture
def switch_world(home, write_config, monkeypatch):
    class World:
        snaps = {"claude_c": snap(99), "claude_b": None, "claude_d": snap(10)}   # d has the most headroom, other pool
        probed, started, probe_result = [], [], {}
    w = World()
    monkeypatch.setattr(switch, "running_sessions", lambda cfg: {"c": True})
    monkeypatch.setattr(switch, "handoff_running", lambda: False)
    monkeypatch.setattr(switch.usage, "read", lambda prof: w.snaps.get(prof))

    def probe(cdir, **kw):
        prof = switch.usage.profile(cdir)
        w.probed.append(prof)
        if prof in w.probe_result:
            w.snaps[prof] = w.probe_result[prof]
        return w.probe_result.get(prof)
    monkeypatch.setattr(switch.usage, "probe", probe)
    monkeypatch.setattr(switch, "start_handoff", lambda cfg, src, dst: w.started.append((src, dst)) or True)
    monkeypatch.setattr(switch.time, "time", lambda: NOW)
    w.write = lambda text: write_config(text.format(home=home))
    return w


def test_switch_now_without_a_target_picks_a_candidate_of_the_same_pool_and_never_probes_another(switch_world):
    switch_world.write(SWITCH_CONFIG)
    switch_world.probe_result["claude_b"] = snap(20)
    assert switch.now_(config.load(check_paths=False), None, NOW, pool="work") == 0
    assert switch_world.started == [("c", "b")]
    assert "claude_d" not in switch_world.probed


def test_switch_now_naming_a_target_of_another_pool_moves_nothing(switch_world):
    switch_world.write(SWITCH_CONFIG)
    with pytest.raises(SystemExit):
        switch.now_(config.load(check_paths=False), "d", NOW, pool="work")     # d is in another pool: not a target even when named
    assert switch_world.started == [] and switch_world.probed == []


def test_switch_status_on_an_old_config_shows_no_pool_drop(switch_world):
    switch_world.write('''
[switch]
enabled = true
[[session]]
name = "c"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_c" }}
projects = []
[[session]]
name = "d"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_d" }}
projects = []
''')
    d = switch.evaluate(config.load(check_paths=False), NOW, {})
    assert d["next"] == "d" and all(not (c.get("dropped") or "").startswith("pool:") for c in d["candidates"])
