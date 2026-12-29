# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""hk alarms list|report|ack|tick --dry-run: the operator's view of the alarm bridge, its acknowledgement, the
reaction and fix times, a pass that sends nothing, and the pool wall (no real gh, no real inbox)."""
import json
import os
import threading
import time

import pytest
from test_alarmbridge_schedules import DAILY, SWorld, srun
from test_alarmbridge_tick import World, issue

from herdr_kit import alarmbridge as ab, cli, compact, config, idlewatch, inbox, probes

M = 60.0
H = 3600.0
DAY = 86400.0
RUN = "run:acme/widgets:prod-redeploy.yml:main"

PROJ = '''
[[project]]
name = "x"
path = "{home}"
agents = ["agent-a", "agent-b", "agent-hq"]
[alarm_bridge]
enabled = {enabled}
orgs = {orgs}
notify = "agent-hq"
[[alarm_bridge.owner]]
repo = "acme/gadgets"
agent = "agent-b"
[[alarm_bridge.owner]]
repo = "acme/*"
agent = "agent-a"
'''

POOLS = '''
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
agents = ["Agentaa"]
[[project]]
name = "projbb"
path = "{home}/projbb"
agents = ["Agentbb"]
[alarm_bridge]
orgs = ["acme"]
notify = ""
[[alarm_bridge.owner]]
repo = "acme/gadgets"
agent = "agentbb"
[[alarm_bridge.owner]]
repo = "acme/*"
agent = "agentaa"
'''


def setup(write_config, home, enabled="false", orgs='["acme"]'):
    write_config(PROJ.format(home=home, enabled=enabled, orgs=orgs))
    return config.load(check_paths=False)


def run(argv, capsys):
    try:
        code = cli.main(argv)
    except SystemExit as e:
        code = e.code
    cap = capsys.readouterr()
    return (code if isinstance(code, int) else (1 if code else 0)), cap.out, cap.err


def rec(key, now, owner="agent-a", age_min=90, woken=(), **kw):
    kind, rest = key.split(":", 1)
    repo = rest.split("#")[0] if kind == "issue" else rest.split(":")[0]
    out = {"kind": kind, "repo": repo, "owner": owner, "title": key, "raised": now - age_min * M, "opened": now,
           "url": f"https://github.com/{repo}/issues/1", "woken": list(woken), "to": [], "escalated": None,
           "reacted": None, "fixed": None, "recurrences": 0, "linked": None, "backlog": False, "blocked": {}}
    if kind == "issue":
        out["number"] = int(rest.split("#")[1])
    return {**out, **kw}


def write_state(alarms):
    ab.save_state(ab.state_path(), {"last_run": time.time(), "alarms": alarms})


def logged(action=None):
    path = compact.log_path()
    lines = [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []
    return [e for e in lines if action is None or e.get("action") == action]


def test_list_shows_open_alarms(home, write_config, capsys):
    setup(write_config, home)
    now = time.time()
    write_state({
        "issue:acme/widgets#7": rec("issue:acme/widgets#7", now, woken=[now - 30 * M]),
        RUN: rec(RUN, now, age_min=200, woken=[now - 190 * M, now - 130 * M], recurrences=2,
                 blocked={"escalation": {"notify not running": now - 10 * M}}),
        "issue:acme/widgets#8": rec("issue:acme/widgets#8", now, woken=[now - 30 * M], fixed=now - 5 * M),
        "issue:acme/widgets#9": rec("issue:acme/widgets#9", now, woken=[now - 190 * M], linked=RUN),
        "run:acme/gadgets:deploy-x.yml:main": rec("run:acme/gadgets:deploy-x.yml:main", now, owner="agent-b",
                                                  woken=[now - 80 * M], closed="stale"),
        "issue:acme/gadgets#3": rec("issue:acme/gadgets#3", now, owner="agent-b", age_min=5,
                                    blocked={"wake": {"nobody running": now - 5 * M}}),
    })
    code, out, err = run(["alarms", "list", "--json"], capsys)
    assert code == 0 and err == ""
    rows = {r["key"]: r for r in json.loads(out)}
    assert sorted(rows) == ["issue:acme/gadgets#3", "issue:acme/widgets#7", RUN]
    assert rows["issue:acme/gadgets#3"]["state"] == "not delivered"
    assert rows["issue:acme/gadgets#3"]["blocked"] == ["wake: nobody running"]
    assert rows["issue:acme/widgets#7"]["state"] == "woken" and rows["issue:acme/widgets#7"]["blocked"] == []
    assert rows[RUN]["state"] == "woken again" and rows[RUN]["blocked"] == ["escalation: notify not running"]
    assert rows[RUN]["recurrences"] == 2 and rows[RUN]["owner"] == "agent-a" and 199 <= rows[RUN]["age_min"] <= 201
    code, out, err = run(["alarms", "list"], capsys)
    assert code == 0
    head, *body = out.splitlines()
    assert head.split() == ["KEY", "OWNER", "AGE", "STATE", "RECUR"]
    (line,) = [x for x in body if x.startswith("issue:acme/gadgets#3")]
    assert "agent-b" in line and "not delivered" in line and "wake: nobody running" in line
    (line,) = [x for x in body if x.startswith(RUN)]
    assert "woken again" in line and "escalation: notify not running" in line
    assert not [x for x in body if "#8" in x or "#9" in x or "deploy-x" in x]


@pytest.mark.parametrize("state,want", [({"reacted": {"at": 1.0, "how": "commented", "by": "alice"}}, "reacted"),
                                        ({"escalated": 5.0}, "escalated"), ({"backlog": True}, "backlog")])
def test_list_states(home, write_config, capsys, state, want):
    cfg = setup(write_config, home)
    now = time.time()
    write_state({"issue:acme/widgets#7": rec("issue:acme/widgets#7", now, woken=[now - 30 * M], **state)})
    (row,) = ab.rows(cfg)
    assert row["state"] == want


def test_list_shows_a_pair_through_its_open_member_when_the_root_is_fixed(home, write_config):
    cfg = setup(write_config, home)
    now = time.time()
    write_state({RUN: rec(RUN, now, woken=[now - 30 * M], fixed=now - 10 * M),
                 "issue:acme/widgets#9": rec("issue:acme/widgets#9", now, woken=[now - 30 * M], linked=RUN)})
    (row,) = ab.rows(cfg)
    assert row["key"] == "issue:acme/widgets#9" and row["state"] == "woken"


def test_ack_marks_the_group_and_logs(home, write_config, capsys):
    setup(write_config, home)
    now = time.time()
    write_state({RUN: rec(RUN, now, woken=[now - 30 * M]),
                 "issue:acme/widgets#7": rec("issue:acme/widgets#7", now, woken=[now - 30 * M], linked=RUN),
                 "issue:acme/widgets#8": rec("issue:acme/widgets#8", now, woken=[now - 30 * M], fixed=now - M)})
    code, out, _ = run(["alarms", "ack", "issue:acme/widgets#7"], capsys)
    assert code == 0 and "acked" in out
    alarms = ab.load_state(ab.state_path())["alarms"]
    for key in (RUN, "issue:acme/widgets#7"):
        assert alarms[key]["reacted"]["how"] == "ack" and alarms[key]["reacted"]["by"] == "person"
    (line,) = logged("alarm_reacted")
    assert (line["key"], line["how"], line["by"], line["agent"]) == (RUN, "ack", "person", "agent-a")
    assert 89 * M <= line["seconds"] <= 91 * M
    code, out, _ = run(["alarms", "ack", "issue:acme/widgets#7"], capsys)
    assert code == 0 and "already" in out and len(logged("alarm_reacted")) == 1
    code, out, _ = run(["alarms", "ack", "issue:acme/widgets#8"], capsys)
    assert code == 0 and "fixed" in out and len(logged("alarm_reacted")) == 1
    code, out, _ = run(["alarms", "ack", "issue:acme/widgets#99"], capsys)
    assert code == 2 and "unknown alarm issue:acme/widgets#99" in out
    code, out, _ = run(["alarms", "ack"], capsys)
    assert code == 2


def test_ack_waits_for_a_running_pass(home, write_config, capsys, monkeypatch):
    cfg = setup(write_config, home)
    now = time.time()
    write_state({"issue:acme/widgets#7": rec("issue:acme/widgets#7", now, woken=[now - 30 * M])})
    path = ab.state_path()
    taken, release = threading.Event(), threading.Event()

    def hold(seconds):
        with ab.locked(path) as got:
            assert got
            taken.set()
            release.wait(seconds)

    t = threading.Thread(target=hold, args=(0.5,))
    t.start()
    taken.wait(5)
    assert ab.ack(cfg, "issue:acme/widgets#7", "person", wait=10.0) == "acked"
    t.join()

    write_state({"issue:acme/widgets#7": rec("issue:acme/widgets#7", now, woken=[now - 30 * M])})
    taken.clear()
    t = threading.Thread(target=hold, args=(30,))
    t.start()
    taken.wait(5)
    try:
        assert ab.ack(cfg, "issue:acme/widgets#7", "person", wait=0.3) == "busy"
        monkeypatch.setattr(ab, "ACK_WAIT", 0.3)
        code, out, _ = run(["alarms", "ack", "issue:acme/widgets#7"], capsys)
        assert code == 2 and "busy" in out
    finally:
        release.set()
        t.join()
    assert ab.load_state(path)["alarms"]["issue:acme/widgets#7"]["reacted"] is None


def break_state_writes(monkeypatch):
    """Every replace of the state file fails until the returned switch is called."""
    real, broken = os.replace, [True]

    def replace(src, dst, *a, **kw):
        if broken[0] and str(dst).endswith("alarm-bridge.json"):
            raise OSError(30, "Read-only file system")
        return real(src, dst, *a, **kw)
    monkeypatch.setattr(os, "replace", replace)
    return lambda: broken.__setitem__(0, False)


def test_an_ack_after_a_failed_save_is_applied_on_the_newest_state_and_written_with_it(
        home, write_config, capsys, monkeypatch):
    setup(write_config, home)
    now = time.time()
    path, seen, fresh = ab.state_path(), "issue:acme/widgets#7", "issue:acme/widgets#9"
    write_state({seen: rec(seen, now, woken=[now - 30 * M])})
    fix = break_state_writes(monkeypatch)
    pending = {**ab.load_state(path), "last_run": now + H,   # a pass whose write failed: #9 was woken
               "alarms": {seen: rec(seen, now, woken=[now - 30 * M]), fresh: rec(fresh, now, woken=[now])}}
    assert ab._write(path, pending, now + H) is False
    assert fresh not in ab.load_state(path)["alarms"]                         # the file still has the older document
    code, out, _ = run(["alarms", "ack", fresh], capsys)                      # an alarm only the newest state knows
    assert code == 2 and "could not be written" in out and "unknown" not in out
    code, out, _ = run(["alarms", "ack", seen], capsys)
    assert code == 2 and "could not be written" in out
    assert logged("alarm_reacted") == []                                      # nothing is logged before it is on disk
    fix()
    code, out, _ = run(["alarms", "ack", fresh], capsys)                      # nothing was lost: it had reacted already
    assert code == 0 and "already" in out
    assert ab._write(path, ab.current_state(path), now + 2 * H) is True                # the next pass's save
    alarms = ab.load_state(path)["alarms"]
    assert alarms[seen]["reacted"]["how"] == "ack" and alarms[fresh]["reacted"]["how"] == "ack"


def test_an_ack_that_is_written_while_a_newer_state_is_unsaved_carries_that_state(home, write_config, monkeypatch):
    cfg = setup(write_config, home)
    now = time.time()
    path, seen, fresh = ab.state_path(), "issue:acme/widgets#7", "issue:acme/widgets#9"
    write_state({seen: rec(seen, now, woken=[now - 30 * M])})
    fix = break_state_writes(monkeypatch)
    pending = {**ab.load_state(path), "last_run": now + H,
               "alarms": {seen: rec(seen, now, woken=[now - 30 * M]), fresh: rec(fresh, now, woken=[now])}}
    assert ab._write(path, pending, now + H) is False
    fix()
    assert ab.ack(cfg, seen, "person", now=now + M) == "acked"
    alarms = ab.load_state(path)["alarms"]                                    # the file is whole, #9 kept
    assert alarms[seen]["reacted"]["how"] == "ack" and alarms[fresh]["woken"] == [now]
    assert str(path) not in ab._UNSAVED


def test_an_ack_the_cli_wrote_survives_the_retry_of_a_failed_pass(home, write_config, monkeypatch):
    setup(write_config, home)
    now = time.time()
    path, seen = ab.state_path(), "issue:acme/widgets#7"
    write_state({seen: rec(seen, now, woken=[now - 30 * M])})
    fix = break_state_writes(monkeypatch)
    pending = {**ab.load_state(path), "last_run": now + H, "alarms": {seen: rec(seen, now, woken=[now - 30 * M])}}
    assert ab._write(path, pending, now + H) is False                             # the daemon's failed pass
    fix()
    other = ab.load_state(path)                                               # `hk alarms ack` in another process
    other["alarms"][seen]["reacted"] = {"at": now + M, "how": "ack", "by": "person"}
    assert ab.save_state(path, other)
    assert ab.current_state(path)["alarms"][seen]["reacted"]["how"] == "ack"       # the retry starts from both
    assert ab._write(path, ab.current_state(path), now + 2 * H) is True
    assert ab.load_state(path)["alarms"][seen]["reacted"]["by"] == "person"


def test_report_counts_and_medians(home, write_config, capsys):
    cfg = setup(write_config, home)
    now = time.time()
    day, old = now - DAY, now - 10 * DAY

    def line(action, key, at, agent, **kw):
        return {"at": compact.iso(at), "action": action, "key": key, "agent": agent, "pool": "default", **kw}

    a, b, c, d = (f"issue:acme/widgets#{n}" for n in (1, 2, 4, 5))
    g = "issue:acme/gadgets#3"
    e, f, s = "run:acme/widgets:deploy-x.yml:main", "issue:acme/widgets#6", "issue:acme/widgets#10"
    lines = [
        line("alarm_woken", "issue:acme/widgets#0", now - 20 * DAY, "agent-a", to="s/agent-a"),
        line("alarm_reacted", "issue:acme/widgets#0", now - 20 * DAY, "agent-a", seconds=30, how="commented", by="x"),
        line("alarm_woken", d, old, "agent-a", to="s/agent-a"),
        line("alarm_woken", e, old, "agent-b", to="s/agent-b"),
        line("alarm_woken", a, day, "agent-a", to="s/agent-a"),
        line("alarm_woken", b, day, "agent-a", to="s/agent-a"),
        line("alarm_woken", g, day, "agent-b", to="s/agent-b"),
        line("alarm_reacted", a, day + 60, "agent-a", seconds=60, how="commented", by="alice"),
        line("alarm_reacted", b, day + 120, "agent-a", seconds=120, how="ack", by="agent-a"),
        line("alarm_reacted", g, day + 600, "agent-b", seconds=600, how="rerun", by="alice"),
        line("alarm_reacted", d, day, "agent-a", seconds=9000, how="commented", by="alice", backlog=True),
        line("alarm_reacted", e, day, "agent-b", seconds=50000, how="rerun", by="alice"),     # went stale later
        line("alarm_stale", e, day + 3600, "agent-b"),
        line("alarm_reacted", f, day, "agent-a", seconds=7000, how="commented", by="alice", stale=True),
        line("alarm_reacted", s, day, "agent-a", seconds=8000, how="commented", by="alice"),  # its pair went stale
        line("alarm_fixed", a, day + 3600, "agent-a", seconds=3600, how="closed"),
        line("alarm_escalated", b, day + 7200, "agent-a", to="s/agent-hq"),
        {"at": compact.iso(day), "action": "watch_error", "watch": "w"},
    ]
    compact.log_path().write_text("".join(json.dumps(x) + "\n" for x in lines) + "not json\n")
    write_state({a: rec(a, now, recurrences=2), g: rec(g, now, owner="agent-b", recurrences=1),
                 s: rec(s, now, opened=now - 2 * DAY, stale_member="run:acme/widgets:deploy-y.yml:main")})
    doc = ab.report(cfg, now=now)
    assert doc["alarms"] == 3
    assert doc["reacted"] == {"n": 3, "median_s": 120, "max_s": 600}
    assert doc["fixed"] == {"n": 1, "median_s": 3600, "max_s": 3600}
    assert (doc["escalated"], doc["recurrences"], doc["backlog"], doc["stale"]) == (1, 3, 1, 1)
    assert doc["owners"]["agent-a"]["alarms"] == 2 and doc["owners"]["agent-a"]["reacted"] == {
        "n": 2, "median_s": 90, "max_s": 120}
    assert doc["owners"]["agent-a"]["recurrences"] == 2 and doc["owners"]["agent-a"]["escalated"] == 1
    assert doc["owners"]["agent-b"]["reacted"] == {"n": 1, "median_s": 600, "max_s": 600}
    assert doc["owners"]["agent-b"]["fixed"] == {"n": 0, "median_s": None, "max_s": None}
    assert doc["owners"]["agent-b"]["stale"] == 1
    wide = ab.report(cfg, days=30, now=now)
    assert wide["alarms"] == 6 and wide["reacted"] == {"n": 4, "median_s": 90, "max_s": 600}
    code, out, _ = run(["alarms", "report", "--json"], capsys)
    assert code == 0 and json.loads(out)["alarms"] == 3
    code, out, _ = run(["alarms", "report", "--days", "30", "--json"], capsys)
    assert code == 0 and json.loads(out)["alarms"] == 6
    code, out, _ = run(["alarms", "report"], capsys)
    assert code == 0
    assert [x.split()[0] for x in out.splitlines() if x.startswith("agent-")] == ["agent-a", "agent-b"]
    assert "3 alarm(s)" in out and "OWNER" in out


def test_report_counts_the_re_escalations_only_when_there_are_some(home, write_config, capsys):
    cfg = setup(write_config, home)
    now = time.time()
    key = "issue:acme/widgets#7"

    def line(action, at, **kw):
        return {"at": compact.iso(at), "action": action, "key": key, "agent": "agent-a", "pool": "default", **kw}

    lines = [line("alarm_woken", now - 3 * DAY, to="s/agent-a")]
    compact.log_path().write_text("".join(json.dumps(x) + "\n" for x in lines))
    write_state({})
    assert "re-escalated" not in run(["alarms", "report"], capsys)[1]
    lines += [line("alarm_reescalated", now - DAY, to="s/agent-hq"), line("alarm_reescalated", now - 60, to="s/agent-hq")]
    compact.log_path().write_text("".join(json.dumps(x) + "\n" for x in lines))
    assert ab.report(cfg)["reescalated"] == 2 and ab.report(cfg)["owners"]["agent-a"]["reescalated"] == 2
    assert "0 stale, 2 re-escalated" in run(["alarms", "report"], capsys)[1]


def test_ack_says_that_notify_hears_again_when_re_escalation_is_on(home, write_config, capsys):
    write_config(PROJ.format(home=home, enabled="false", orgs='["acme"]').replace(
        "[alarm_bridge]", "[alarm_bridge]\nreescalate_hours = 48"))
    assert config.load(check_paths=False).alarm_bridge["reescalate_hours"] == 48
    now = time.time()
    write_state({"issue:acme/widgets#7": rec("issue:acme/widgets#7", now, woken=[now - 30 * M])})
    code, out, _ = run(["alarms", "ack", "issue:acme/widgets#7"], capsys)
    assert code == 0 and "while it stays open, notify hears of it again every 48 h" in out


def test_report_with_no_log_is_empty(home, write_config):
    cfg = setup(write_config, home)
    doc = ab.report(cfg)
    assert doc["alarms"] == 0 and doc["reacted"] == {"n": 0, "median_s": None, "max_s": None} and doc["owners"] == {}


@pytest.fixture
def fake_pass(home, monkeypatch):
    (home / "w").mkdir()
    w = World(home / "w", monkeypatch, [issue(7)], repos=("widgets",), state=False)
    monkeypatch.setattr(ab, "runner", lambda: w.run)
    monkeypatch.setattr(idlewatch, "running_agents", lambda cfg: {"agent-a": ("sess", {"name": "agent-a"})})
    sent = []
    monkeypatch.setattr(inbox, "send", lambda *a, **k: sent.append((a, k)) or ({"id": "m"}, None))
    w.inbox = sent
    return w


def test_tick_dry_run_prints_and_writes_nothing(home, write_config, capsys, fake_pass):
    setup(write_config, home, enabled="false")
    code, out, err = run(["alarms", "tick", "--dry-run"], capsys)
    assert code == 0 and err == ""
    assert "would send to sess/agent-a:" in out and "[wake:ALARM] 1 alarm(s): acme/widgets #7" in out
    assert "React: comment on the issue, or run hk alarms ack <key>." in out
    assert not ab.state_path().exists() and fake_pass.inbox == [] and fake_pass.logs == []
    assert not ab.state_path().with_name("alarm-bridge.json.lock").exists()
    code, out, _ = run(["alarms", "tick", "--dry-run", "--json"], capsys)
    assert code == 0 and json.loads(out)["sent"][0]["to"] == "sess/agent-a"


def test_tick_dry_run_prints_a_blocked_alarm(home, write_config, capsys, fake_pass, monkeypatch):
    setup(write_config, home)
    monkeypatch.setattr(idlewatch, "running_agents", lambda cfg: {})
    code, out, _ = run(["alarms", "tick", "--dry-run"], capsys)
    assert code == 0 and "would send" not in out
    assert "blocked issue:acme/widgets#7 (wake): nobody running" in out


def test_tick_without_dry_run_is_refused(home, write_config, capsys, fake_pass):
    setup(write_config, home, enabled="true")
    code, out, _ = run(["alarms", "tick"], capsys)
    assert code == 2 and "the daemon makes the real passes; use --dry-run" in out
    assert fake_pass.calls == [] and not ab.state_path().exists()
    setup(write_config, home, orgs="[]")
    code, out, _ = run(["alarms", "tick", "--dry-run"], capsys)
    assert code == 2 and fake_pass.calls == []


HYGIENE_ORGS = PROJ.replace("orgs = {orgs}", "").replace(
    'notify = "agent-hq"', 'notify = "agent-hq"\n[repo_hygiene]\norgs = ["acme"]')


def test_with_no_alarm_orgs_the_commands_use_the_orgs_of_repo_hygiene(home, write_config, capsys, fake_pass):
    write_config(HYGIENE_ORGS.format(home=home, enabled="false"))
    cfg = config.load(check_paths=False)
    assert cfg.alarm_bridge["orgs"] == [] and ab.orgs_of(cfg) == ["acme"]
    code, out, err = run(["alarms", "tick", "--dry-run"], capsys)             # not "alarm_bridge.orgs ... are empty"
    assert code == 0 and err == "" and "[wake:ALARM] 1 alarm(s): acme/widgets #7" in out
    assert fake_pass.calls and all("acme" in c or "repos/acme" in c for c in fake_pass.calls)
    assert not ab.state_path().exists()
    now = time.time()
    write_state({"issue:acme/widgets#7": rec("issue:acme/widgets#7", now, woken=[now - 30 * M])})
    code, out, _ = run(["alarms", "list"], capsys)
    assert code == 0 and "issue:acme/widgets#7" in out and "no open alarms" not in out


def as_agent(monkeypatch, session):
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_SESSION", session)


def test_an_agent_of_another_pool_sees_and_acks_nothing(home, write_config, capsys, monkeypatch):
    write_config(POOLS.format(home=home))
    now = time.time()
    other, mine = "issue:acme/gadgets#3", "issue:acme/widgets#7"
    write_state({other: rec(other, now, owner="agentbb", woken=[now - 30 * M]),
                 mine: rec(mine, now, owner="agentaa", woken=[now - 30 * M])})
    as_agent(monkeypatch, "sess-a")
    code, out, _ = run(["alarms", "list"], capsys)
    assert code == 0 and mine in out and other not in out and "agentbb" not in out
    assert out.splitlines()[-1] == "1 alarm of another pool hidden"
    code, out, _ = run(["alarms", "ack", other], capsys)
    assert code == 2 and f"unknown alarm {other}" in out
    assert ab.load_state(ab.state_path())["alarms"][other]["reacted"] is None and logged("alarm_reacted") == []
    code, out, _ = run(["alarms", "ack", mine], capsys)
    assert code == 0 and "acked" in out
    monkeypatch.delenv("HERDR_ENV")
    code, out, _ = run(["alarms", "list"], capsys)                  # positive control: a person sees both
    assert code == 0 and mine in out and other in out and "hidden" not in out


def test_an_unknown_caller_is_refused_on_a_multi_pool_config(home, write_config, capsys, monkeypatch):
    write_config(POOLS.format(home=home))
    as_agent(monkeypatch, "ghost")
    for argv in (["alarms", "list"], ["alarms", "report"], ["alarms", "ack", "issue:acme/widgets#7"]):
        code, out, err = run(argv, capsys)
        assert code == 3


def test_tick_dry_run_shows_an_agent_only_its_pools(home, write_config, capsys, monkeypatch):
    write_config(POOLS.format(home=home))
    (home / "w").mkdir()
    w = World(home / "w", monkeypatch, [issue(7), issue(3, repo="acme/gadgets")], state=False)
    w.fail_list = True
    monkeypatch.setattr(ab, "runner", lambda: w.run)
    monkeypatch.setattr(idlewatch, "running_agents", lambda cfg: {"agentaa": ("sess-a", {"name": "agentaa"}),
                                                                  "agentbb": ("sess-b", {"name": "agentbb"})})
    as_agent(monkeypatch, "sess-b")
    code, out, _ = run(["alarms", "tick", "--dry-run", "--json"], capsys)
    assert code == 0 and json.loads(out)["failed"] == []             # the org's failed read: a person's only
    w.fail_list = False
    code, out, _ = run(["alarms", "tick", "--dry-run", "--json"], capsys)
    doc = json.loads(out)
    assert [m["to"] for m in doc["sent"]] == ["sess-b/agentbb"] and doc["hidden"] == 1
    assert "widgets" not in out and "agentaa" not in out and "gadgets#3" in out
    now = time.time()
    write_state({"issue:acme/widgets#7": rec("issue:acme/widgets#7", now, owner="agentaa"),
                 "issue:acme/gadgets#3": rec("issue:acme/gadgets#3", now, owner="agentbb")})
    write_config(POOLS.format(home=home).replace('orgs = ["acme"]', 'orgs = ["other"]'))
    code, out, _ = run(["alarms", "tick", "--dry-run"], capsys)      # an org removed: what would end, behind the wall
    assert code == 0 and "would drop issue:acme/gadgets#3: org removed" in out and "widgets" not in out
    assert "1 alarm of another pool hidden" in out and len(ab.load_state(ab.state_path())["alarms"]) == 2
    monkeypatch.delenv("HERDR_ENV")
    code, out, _ = run(["alarms", "tick", "--dry-run"], capsys)      # positive control: a person sees both
    assert "would drop issue:acme/widgets#7: org removed" in out and "would drop issue:acme/gadgets#3" in out


def test_an_ack_that_cannot_be_written_says_so_and_logs_nothing(home, write_config, capsys, monkeypatch):
    setup(write_config, home)
    now = time.time()
    write_state({"issue:acme/widgets#7": rec("issue:acme/widgets#7", now, woken=[now - 30 * M])})
    monkeypatch.setattr(ab, "save_state", lambda path, doc: False)
    code, out, _ = run(["alarms", "ack", "issue:acme/widgets#7"], capsys)
    assert code == 2 and "could not be written" in out and "acked" not in out
    assert ab.load_state(ab.state_path())["alarms"]["issue:acme/widgets#7"]["reacted"] is None
    assert logged("alarm_reacted") == []


def test_tick_dry_run_names_an_agent_its_workflows_without_a_main_job(home, write_config, capsys, monkeypatch):
    write_config(POOLS.format(home=home))
    (home / "w").mkdir()
    w = SWorld(home / "w", monkeypatch, {f"acme/{r}": {"nightly.yml": DAILY} for r in ("widgets", "gadgets")},
               repos=("widgets", "gadgets"))
    for repo in ("acme/widgets", "acme/gadgets"):
        w.set_runs([srun(5, at=time.time() - H)], repo=repo)
    w.jobs[5] = [("lint", "success"), ("build", "success")]
    monkeypatch.setattr(ab, "runner", lambda: w.run)
    monkeypatch.setattr(idlewatch, "running_agents", lambda cfg: {})
    as_agent(monkeypatch, "sess-b")
    code, out, _ = run(["alarms", "tick", "--dry-run", "--with-schedule"], capsys)
    assert code == 0 and "workflows with no recognised main job:\n  acme/gadgets:nightly.yml\n" in out
    assert "widgets" not in out
    code, out, _ = run(["alarms", "tick", "--dry-run", "--with-schedule", "--json"], capsys)
    assert json.loads(out)["no_main_job"] == ["acme/gadgets:nightly.yml"]


def test_tick_dry_run_reads_the_schedules_of_an_off_source_only_when_asked(home, write_config, capsys, monkeypatch):
    write_config(POOLS.format(home=home))
    (home / "w").mkdir()
    w = SWorld(home / "w", monkeypatch, {"acme/widgets": {"nightly.yml": DAILY}})
    w.set_runs([srun(5, at=time.time() - H)])
    w.jobs[5] = [("lint", "success"), ("build", "success")]
    monkeypatch.setattr(ab, "runner", lambda: w.run)
    monkeypatch.setattr(idlewatch, "running_agents", lambda cfg: {})
    code, out, _ = run(["alarms", "tick", "--dry-run"], capsys)
    assert code == 0 and w.schedule_calls() == [] and "no recognised main job" not in out
    code, out, _ = run(["alarms", "tick", "--dry-run", "--with-schedule"], capsys)
    assert code == 0 and w.schedule_calls() and "acme/widgets:nightly.yml" in out


PROBE = ('[[alarm_bridge.probe]]\nname = "svc"\nurl = "https://svc.example/health"\n'
         'reference_url = "https://ref.example/"\nagent = "agent-a"\n')


def test_tick_dry_run_prints_what_each_probe_reads(home, write_config, capsys, fake_pass, monkeypatch):
    write_config(PROJ.format(home=home, enabled="false", orgs='["acme"]') + PROBE)
    monkeypatch.setattr(probes, "fetch", lambda url: (503, b""))
    code, out, err = run(["alarms", "tick", "--dry-run"], capsys)
    assert code == 0 and err == "" and "probe svc: HTTP 503" in out
    code, out, _ = run(["alarms", "tick", "--dry-run", "--json"], capsys)
    assert json.loads(out)["probes"] == [{"name": "svc", "agent": "agent-a", "reading": "HTTP 503"}]


def test_report_shows_the_time_offline(home, write_config, capsys):
    write_config(PROJ.format(home=home, enabled="false", orgs='["acme"]') + PROBE)
    now = time.time()
    line = {"key": "probe:svc", "agent": "agent-a", "pool": "default"}
    for age, action in ((3 * H, "alarm_probe_offline"), (2 * H, "alarm_probe_online"), (H, "alarm_probe_offline")):
        compact.log({"at": compact.iso(now - age), "action": action, **line})
    ab.save_state(ab.state_path(), {"alarms": {}, "probes": {"svc": {"offline": now - H}}})
    code, out, _ = run(["alarms", "report"], capsys)
    assert code == 0 and f"machine offline: 2 time(s), now since {compact.iso(now - H)} (probe svc)" in out
    code, out, _ = run(["alarms", "report", "--json"], capsys)
    doc = json.loads(out)
    assert doc["went_offline"] == 2 and list(doc["offline"]) == ["svc"]


def test_report_says_nothing_of_offline_when_there_was_none(home, write_config, capsys):
    setup(write_config, home)
    code, out, _ = run(["alarms", "report"], capsys)
    assert code == 0 and "offline" not in out
