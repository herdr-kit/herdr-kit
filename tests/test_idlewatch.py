# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""[idle_watch]: the daemon wakes a named agent that sat idle with no open PR of its own (config and tick)."""
import json
import os
import sys
from datetime import datetime, timezone

import pytest

from herdr_kit import config, idlewatch

PROJ = '''
[[project]]
name = "x"
path = "{home}"
'''

SECTION = '''
[idle_watch]
enabled = true
[[idle_watch.agent]]
name = "api-main"
message = "[wake:REQUEST] WIP 0 od {since} - take the next package"
'''

MIN = 60


def load(write_config, home, extra=""):
    write_config(PROJ.format(home=home) + extra)
    return config.load()


def load_error(write_config, home, extra=""):
    with pytest.raises(config.ConfigError) as e:
        load(write_config, home, extra)
    return "\n".join(e.value.errors)


def test_idle_watch_is_off_by_default(home, write_config):
    cfg = load(write_config, home)
    assert cfg.idle_watch["enabled"] is False and cfg.idle_watch["agents"] == []
    assert (cfg.idle_watch["idle_minutes"], cfg.idle_watch["wakes_before_alarm"], cfg.idle_watch["notify"]) == (20, 2, "hq")


def test_idle_watch_parses_agents_and_filters(home, write_config):
    cfg = load(write_config, home, SECTION + 'pr_branch = "^chore/"\npr_branch_not = "hygiene"\n'
               '[[idle_watch.agent]]\nname = "api-hygiene"\n')
    a, b = cfg.idle_watch["agents"]
    assert (a["name"], a["pr_branch"], a["pr_branch_not"]) == ("api-main", "^chore/", "hygiene")
    assert a["message"].startswith("[wake:REQUEST] WIP 0 od {since}")
    assert b["name"] == "api-hygiene" and b["pr_branch"] == "" and "{since}" in b["message"]


@pytest.mark.parametrize("extra, text", [
    ('[idle_watch]\nbogus = 1\n', "unknown key"),
    ('[idle_watch]\nidle_minutes = 0\n', "idle_minutes"),
    ('[idle_watch]\nwakes_before_alarm = 0\n', "wakes_before_alarm"),
    ('[idle_watch]\nnotify = 3\n', "notify"),
    ('[idle_watch]\n[[idle_watch.agent]]\nname = "sess-c/x"\n', "name"),
    ('[idle_watch]\n[[idle_watch.agent]]\nname = "a"\n[[idle_watch.agent]]\nname = "a"\n', "duplicate"),
    ('[idle_watch]\n[[idle_watch.agent]]\nname = "a"\npr_branch = "("\n', "pr_branch"),
    ('[idle_watch]\n[[idle_watch.agent]]\nname = "a"\nmessage = " "\n', "message"),
])
def test_idle_watch_config_errors(home, write_config, extra, text):
    assert text in load_error(write_config, home, extra)


def test_idle_watch_parses_further_pr_authors(home, write_config):
    cfg = load(write_config, home, SECTION + 'pr_authors = ["app/build-bot", "second_login"]\n'
               '[[idle_watch.agent]]\nname = "api-hygiene"\n')
    a, b = cfg.idle_watch["agents"]
    assert a["pr_authors"] == ["app/build-bot", "second_login"] and b["pr_authors"] == []


@pytest.mark.parametrize("value", ['"app/x"', "[1]", '[""]', '["--web"]', '["a b"]', '["@me"]', '["x/y"]'])
def test_idle_watch_refuses_a_pr_author_that_is_not_a_login(home, write_config, value):
    assert "pr_authors: use a list" in load_error(write_config, home, SECTION + f"pr_authors = {value}\n")


class World:
    """Fake agents, PRs and mailbox for one tick at a time."""

    def __init__(self, tmp_path, cfg):
        self.cfg, self.path = cfg, tmp_path / "idle-watch.json"
        self.status, self.seq, self.prs_of, self.sent, self.alarms = "idle", 1, [], [], []
        self.fail_send = False
        self.present = {"api-main", "hq"}
        self.tasks = []                  # background tasks of api-main, as background() answers

    def agents(self):
        return {n: ("sess", {"name": n, "agent_status": self.status if n != "hq" else "idle", "state_change_seq": self.seq,
                             "cwd": "/repo", "pane_id": "p"}) for n in self.present}

    def prs(self, cwd):
        return self.prs_of

    def send(self, to, body, wake):
        if self.fail_send and wake and not body.startswith("[wake:ALARM]"):
            raise RuntimeError("no mailbox")
        self.sent.append((to, body, wake))

    def tick(self, now):
        return idlewatch.tick(self.cfg, now, agents=self.agents, prs=self.prs, send=self.send,
                              alarm=lambda s, t: self.alarms.append(t), path=self.path,
                              background=lambda session, ag, now: self.tasks if ag["name"] == "api-main" else [])

    def wakes(self):
        return [s for s in self.sent if s[0] == "sess/api-main" and s[2]]


@pytest.fixture
def world(home, write_config, tmp_path):
    return World(tmp_path, load(write_config, home, SECTION))


def test_an_agent_idle_for_the_threshold_is_woken_and_hq_gets_a_copy(world):
    world.tick(1000)
    assert world.sent == []
    world.tick(1000 + 19 * MIN)
    assert world.sent == []
    world.tick(1000 + 20 * MIN)
    (to, body, wake), copy = world.sent
    assert (to, wake) == ("sess/api-main", True) and body.startswith("[wake:REQUEST] WIP 0 od ")
    assert "{since}" not in body
    assert copy[0] == "sess/hq" and copy[2] is False and "api-main" in copy[1]


def test_a_working_agent_is_left_alone(world):
    world.status = "working"
    for t in (0, 30 * MIN, 90 * MIN):
        world.tick(1000 + t)
    assert world.sent == []


def test_an_own_open_pr_means_no_wake(world):
    world.prs_of = ["chore/x"]
    world.tick(1000)
    world.tick(1000 + 25 * MIN)
    assert world.sent == []


def test_branch_filters_decide_which_prs_are_own(home, write_config, tmp_path):
    cfg = load(write_config, home, SECTION + 'pr_branch_not = "^hygiene/"\n')
    w = World(tmp_path, cfg)
    w.prs_of = ["hygiene/rows"]          # another agent's PR does not count
    w.tick(1000)
    w.tick(1000 + 20 * MIN)
    assert len(w.wakes()) == 1


def test_a_missing_gh_answer_still_wakes(world):
    world.prs = lambda cwd: None
    world.tick(1000)
    world.tick(1000 + 20 * MIN)
    assert len(world.wakes()) == 1


def test_wakes_are_spaced_and_a_second_failure_raises_the_alarm_once(world):
    t = 1000
    world.tick(t)
    for n in range(1, 3):
        t += 20 * MIN
        world.tick(t)
        assert len(world.wakes()) == n
        world.seq += 2          # the agent worked a moment and went idle again
        world.tick(t)
    t += 20 * MIN
    world.tick(t)
    assert len(world.wakes()) == 2
    alarms = [s for s in world.sent if s[1].startswith("[wake:ALARM]")]
    assert len(alarms) == 1 and alarms[0][0] == "sess/hq" and alarms[0][2] is True and world.alarms
    world.tick(t + 20 * MIN)
    world.tick(t + 40 * MIN)
    assert len([s for s in world.sent if s[1].startswith("[wake:ALARM]")]) == 1 and len(world.wakes()) == 2


def test_a_pr_ends_the_episode(world):
    world.tick(1000)
    world.tick(1000 + 20 * MIN)
    assert len(world.wakes()) == 1
    world.prs_of = ["feat/x"]
    world.seq += 2
    world.tick(1000 + 21 * MIN)
    world.tick(1000 + 41 * MIN)
    assert json.loads(world.path.read_text())["api-main"]["wakes"] == 0


def test_long_work_resets_the_failed_wake_count(world):
    world.tick(1000)
    world.tick(1000 + 20 * MIN)
    world.status = "working"
    world.tick(1000 + 21 * MIN)
    world.tick(1000 + 42 * MIN)
    assert json.loads(world.path.read_text())["api-main"]["wakes"] == 0


def test_a_new_idle_period_restarts_the_clock(world):
    world.tick(1000)
    world.seq += 2                         # worked and idle again at the next tick
    world.tick(1000 + 19 * MIN)
    world.tick(1000 + 20 * MIN)
    assert world.wakes() == []
    world.tick(1000 + 39 * MIN)
    assert len(world.wakes()) == 1


def test_a_short_observed_work_episode_keeps_the_idle_clock(world):
    world.tick(1000)
    world.status = "working"
    world.tick(1000 + 19 * MIN)            # a message made it work ...
    world.status, world.seq = "idle", world.seq + 2
    world.tick(1000 + 19 * MIN + 30)       # ... for 30 s only
    assert world.wakes() == []
    world.tick(1000 + 20 * MIN)
    assert len(world.wakes()) == 1


def test_a_work_episode_between_two_close_ticks_keeps_the_idle_clock(world):
    world.tick(1000)
    world.tick(1000 + 19 * MIN)
    world.seq += 2                         # worked and idle again inside one tick gap
    world.tick(1000 + 19 * MIN + 15)
    world.tick(1000 + 20 * MIN)
    assert len(world.wakes()) == 1


def test_a_work_episode_of_a_minute_or_more_restarts_the_clock(world):
    world.tick(1000)
    world.status = "working"
    world.tick(1000 + 19 * MIN)
    world.status, world.seq = "idle", world.seq + 2
    world.tick(1000 + 20 * MIN + 30)       # 90 s of work
    world.tick(1000 + 21 * MIN)
    assert world.wakes() == []
    world.tick(1000 + 40 * MIN + 30)
    assert len(world.wakes()) == 1


def test_a_short_episode_after_a_wake_does_not_buy_a_fresh_wait(world):
    world.tick(1000)
    world.tick(1000 + 20 * MIN)
    assert len(world.wakes()) == 1
    world.status = "working"
    world.tick(1000 + 20 * MIN + 15)       # the wake made it look, then it stopped again
    world.status, world.seq = "idle", world.seq + 2
    world.tick(1000 + 20 * MIN + 40)
    world.tick(1000 + 40 * MIN)
    assert len(world.wakes()) == 2


def test_a_failed_send_counts_as_a_failed_wake_and_never_raises(world):
    world.fail_send = True
    world.tick(1000)
    world.tick(1000 + 20 * MIN)
    assert world.wakes() == []
    assert json.loads(world.path.read_text())["api-main"]["wakes"] == 1


def test_state_survives_a_restart_of_the_daemon(world):
    world.tick(1000)
    world.tick(1000 + 10 * MIN)
    World.tick(world, 1000 + 20 * MIN)       # same state file, as after a restart
    assert len(world.wakes()) == 1


def test_an_agent_that_is_not_running_or_a_disabled_watch_does_nothing(world, home, write_config, tmp_path):
    world.present = {"hq"}
    world.tick(1000)
    world.tick(1000 + 60 * MIN)
    assert world.sent == []
    off = World(tmp_path, load(write_config, home, SECTION.replace("enabled = true", "enabled = false")))
    off.tick(1000)
    off.tick(1000 + 60 * MIN)
    assert off.sent == []


def test_no_hq_means_no_copy_but_still_a_wake(world):
    world.present = {"api-main"}
    world.tick(1000)
    world.tick(1000 + 20 * MIN)
    assert len(world.wakes()) == 1 and len(world.sent) == 1


# --- background work: an agent that waits for its own shell, Monitor or subagent is not idle -------------------------

SHELL = {"id": "bshell001", "kind": "shell"}


def test_an_agent_with_a_background_task_is_not_woken(world):
    world.tasks = [SHELL]
    for t in (0, 30 * MIN, 90 * MIN):
        world.tick(1000 + t)
    assert world.sent == [] and world.alarms == []


def test_the_idle_clock_starts_when_the_background_task_ends(world):
    world.tasks = [SHELL]
    for t in range(0, 41):
        world.tick(1000 + t * MIN)
    world.tasks = []
    world.tick(1000 + 41 * MIN)
    world.tick(1000 + 60 * MIN)
    assert world.sent == []
    world.tick(1000 + 61 * MIN)
    assert len(world.wakes()) == 1


def test_long_background_work_resets_the_failed_wake_count(world):
    for t in (0, 20, 40):
        world.tick(1000 + t * MIN)
    assert len(world.wakes()) == 2
    world.tasks = [SHELL]
    for t in range(41, 70):
        world.tick(1000 + t * MIN)
    world.tasks = []
    world.tick(1000 + 70 * MIN)
    world.tick(1000 + 90 * MIN)
    assert len(world.wakes()) == 3 and world.alarms == []


def transcript_tick(home, write_config, tmp_path, started_min_ago, written_min_ago=None):
    """One agent idle since 1000 whose transcript holds a background shell started `started_min_ago` before the
    second tick, read by the watch's own reader; returns what was sent. `written_min_ago`: the shell's output file
    exists and was last written that long before the second tick."""
    from herdr_kit import compact
    cfg = load(write_config, home, SECTION)
    session, sent, start = cfg.sessions[0], [], 100_000.0
    at = start + 20 * MIN - started_min_ago * MIN
    output = tmp_path / "tasks" / "bshell001.output"
    if written_min_ago is not None:
        output.parent.mkdir()
        output.write_text("ok\n")
        written = start + 20 * MIN - written_min_ago * MIN
        os.utime(output, (written, written))
    d = compact.claude_dir(session) / "projects" / "-x"
    d.mkdir(parents=True)
    (d / "sid-idle.jsonl").write_text(json.dumps({
        "type": "user", "timestamp": compact.iso(at), "message": {"content": [
            {"type": "tool_result", "tool_use_id": "toolu_1",
             "content": f"Command running in background with ID: bshell001. Output is being written to: {output}. "
                        "You will be notified when it completes."}]}}) + "\n")

    def agents():
        return {"api-main": (session.name, {"name": "api-main", "agent_status": "done", "state_change_seq": 1,
                                            "cwd": "/repo", "pane_id": "p", "agent_session": {"value": "sid-idle"}})}

    for now in (start, start + 20 * MIN):
        idlewatch.tick(cfg, now, agents=agents, prs=lambda cwd: [], path=tmp_path / "idle.json",
                       send=lambda to, body, wake: sent.append((to, wake)), alarm=lambda s, t: None)
    return sent


def test_a_background_shell_in_the_transcript_holds_the_wake(home, write_config, tmp_path):
    assert transcript_tick(home, write_config, tmp_path, started_min_ago=30) == []


def test_a_background_task_older_than_two_hours_no_longer_holds_the_wake(home, write_config, tmp_path):
    assert [wake for _, wake in transcript_tick(home, write_config, tmp_path, started_min_ago=141)] == [True]


def test_an_old_shell_that_still_writes_holds_the_wake(home, write_config, tmp_path):
    assert transcript_tick(home, write_config, tmp_path, started_min_ago=600, written_min_ago=1) == []


def test_an_old_shell_silent_for_over_half_an_hour_no_longer_holds_the_wake(home, write_config, tmp_path):
    sent = transcript_tick(home, write_config, tmp_path, started_min_ago=600, written_min_ago=51)
    assert [wake for _, wake in sent] == [True]


def test_a_young_shell_that_is_silent_still_holds_the_wake(home, write_config, tmp_path):
    assert transcript_tick(home, write_config, tmp_path, started_min_ago=90, written_min_ago=60) == []


def test_a_shell_that_has_written_for_over_a_day_no_longer_holds_the_wake(home, write_config, tmp_path):
    sent = transcript_tick(home, write_config, tmp_path, started_min_ago=25 * 60, written_min_ago=1)
    assert [wake for _, wake in sent] == [True]


def test_the_compact_tick_runs_the_idle_watch_but_not_in_a_dry_run(home, write_config, fake_herdr, monkeypatch):
    from herdr_kit import compact
    cfg = load(write_config, home, SECTION)
    fake_herdr.set({"sessions": {}})
    seen = []
    monkeypatch.setattr(idlewatch, "tick", lambda c, now: seen.append(now) or [])
    compact.tick(cfg, now=5000.0, send=True, watches=True)
    assert seen == [5000.0]
    compact.tick(cfg, now=6000.0, send=True, watches=False)
    assert seen == [5000.0]


def test_a_failing_idle_watch_never_stops_the_compact_tick(home, write_config, fake_herdr, monkeypatch):
    from herdr_kit import compact

    def boom(c, now):
        raise RuntimeError("gh exploded")
    cfg = load(write_config, home, SECTION)
    fake_herdr.set({"sessions": {}})
    monkeypatch.setattr(idlewatch, "tick", boom)
    assert compact.tick(cfg, now=5000.0, send=True, watches=True) == []


# --- [idle_watch] notify = "hq" from a pool other than default -----------------------------------------------------

POOLED = '''
[features]
hq = true
[[profile]]
name = "pd"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_d" }}
[[profile]]
name = "pw"
pool = "work"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_w" }}
[[pool]]
name = "work"
hq = {work_hq}
[[session]]
name = "sd"
profile = "pd"
projects = ["dapp"]
[[session]]
name = "sw"
profile = "pw"
projects = ["wapp"]
[[project]]
name = "dapp"
path = "{home}/dapp"
agents = ["Dee"]
[[project]]
name = "wapp"
path = "{home}/wapp"
agents = ["wanda"]
[idle_watch]
enabled = true
[[idle_watch.agent]]
name = "wanda"
[[idle_watch.agent]]
name = "dee"
'''


def pooled_tick(home, write_config, tmp_path, work_hq="true", where=None):
    """Both agents idle for the threshold; returns (sent, wall lines). `where` = {agent name: session}."""
    from herdr_kit import compact
    for d in ("dapp", "wapp"):
        (home / d).mkdir(exist_ok=True)
    write_config(POOLED.format(home=home, work_hq=work_hq))
    cfg = config.load()
    where = where or {"wanda": "sw", "dee": "sd", "hq": "sd", "hq-work": "sw"}
    sent = []

    def agents():
        return {n: (s, {"name": n, "agent_status": "idle", "state_change_seq": 1, "cwd": "/r", "pane_id": "p"})
                for n, s in where.items()}

    def tick(now):
        return idlewatch.tick(cfg, now, agents=agents, prs=lambda cwd: [], path=tmp_path / "idle.json",
                              send=lambda to, body, wake: sent.append((to, wake)), alarm=lambda s, t: None)
    tick(1000)
    tick(1000 + 20 * MIN)
    log = compact.log_path()
    walls = [json.loads(x) for x in log.read_text().splitlines() if "idle_watch_wall" in x] if log.exists() else []
    return sent, walls


def test_idle_watch_notifies_the_coordinator_of_the_agents_own_pool(home, write_config, tmp_path):
    sent, walls = pooled_tick(home, write_config, tmp_path)
    assert ("sw/wanda", True) in sent and ("sw/hq-work", False) in sent
    assert sorted(s[0] for s in sent) == ["sd/dee", "sd/hq", "sw/hq-work", "sw/wanda"]
    assert walls == []


def test_idle_watch_without_a_coordinator_in_the_pool_is_still_refused_and_logged(home, write_config, tmp_path):
    sent, walls = pooled_tick(home, write_config, tmp_path, work_hq="false",
                              where={"wanda": "sw", "dee": "sd", "hq": "sd"})
    assert sorted(s[0] for s in sent) == ["sd/dee", "sd/hq", "sw/wanda"]
    assert [w["agent"] for w in walls] == ["wanda"] and "pool work" in walls[0]["reason"]


def test_idle_watch_default_pool_agent_still_notifies_hq(home, write_config, tmp_path):
    sent, _ = pooled_tick(home, write_config, tmp_path)
    assert ("sd/hq", False) in sent and ("sd/dee", True) in sent


def test_single_pool_idle_watch_is_unchanged(world):
    world.tick(1000)
    world.tick(1000 + 20 * MIN)
    assert [s[0] for s in world.sent] == ["sess/api-main", "sess/hq"]


def test_idle_watch_with_a_coordinator_that_is_configured_but_not_running_sends_no_copy(home, write_config, tmp_path):
    """The pool has `hq = true`, but hq-work does not run: the copy is not sent to the default pool's HQ either (the
    pool wall), and the refusal is logged."""
    sent, walls = pooled_tick(home, write_config, tmp_path, work_hq="true",
                              where={"wanda": "sw", "dee": "sd", "hq": "sd"})
    assert sorted(s[0] for s in sent) == ["sd/dee", "sd/hq", "sw/wanda"]
    assert [w["agent"] for w in walls] == ["wanda"] and "pool work" in walls[0]["reason"]


def pooled_alarm(home, write_config, tmp_path, where):
    """wanda (pool work) is idle through a wake and the check after it: the alarm path. Returns (messages, desktop alarms,
    wall lines)."""
    from herdr_kit import compact
    for d in ("dapp", "wapp"):
        (home / d).mkdir(exist_ok=True)
    write_config(POOLED.format(home=home, work_hq="true").replace("enabled = true\n[[idle_watch.agent]]",
                                                                   "enabled = true\nwakes_before_alarm = 1\n"
                                                                   "[[idle_watch.agent]]"))
    cfg = config.load()
    sent, alarms = [], []

    def agents():
        return {n: (s, {"name": n, "agent_status": "idle", "state_change_seq": 1, "cwd": "/r", "pane_id": "p"})
                for n, s in where.items()}

    def tick(now):
        return idlewatch.tick(cfg, now, agents=agents, prs=lambda cwd: [], path=tmp_path / "idle.json",
                              send=lambda to, body, wake: sent.append((to, body, wake)),
                              alarm=lambda s, t: alarms.append((s, t)))
    tick(1000)
    tick(1000 + 20 * MIN)                                   # the wake
    sent.clear()
    tick(1000 + 40 * MIN)                                   # the second check: wakes_before_alarm reached, the alarm
    log = compact.log_path()
    walls = [json.loads(x) for x in log.read_text().splitlines() if "idle_watch_wall" in x] if log.exists() else []
    return sent, alarms, walls


def test_idle_watch_alarm_goes_to_the_coordinator_of_the_agents_own_pool(home, write_config, tmp_path):
    sent, alarms, walls = pooled_alarm(home, write_config, tmp_path,
                                       {"wanda": "sw", "dee": "sd", "hq": "sd", "hq-work": "sw"})
    wanda_alarms = [m for m in sent if "wanda" in m[1]]
    assert [(m[0], m[2]) for m in wanda_alarms] == [("sw/hq-work", True)]       # woken: the alarm is for HQ to act on
    assert wanda_alarms[0][1].startswith("[wake:ALARM] idle-watch: wanda still idle")
    assert not any(m[0] == "sd/hq" and "wanda" in m[1] for m in sent) and walls == []
    assert [a[0] for a in alarms if "wanda" in a[1]] == ["sw"]                    # the desktop alarm names wanda's session


def test_idle_watch_alarm_is_not_sent_to_another_pools_coordinator_and_is_logged(home, write_config, tmp_path):
    sent, alarms, walls = pooled_alarm(home, write_config, tmp_path, {"wanda": "sw", "dee": "sd", "hq": "sd"})
    assert not any("wanda" in m[1] for m in sent)                                 # nobody is told of wanda by message
    assert [a[0] for a in alarms if "wanda" in a[1]] == ["sw"]                    # the desktop alarm still says it
    assert [w["agent"] for w in walls] == ["wanda", "wanda"]                      # the wake's copy and the alarm
    assert all("pool work" in w["reason"] for w in walls)


NOW = 1_800_000_000


def pr(head, minutes_ago):
    return {"headRefName": head,
            "updatedAt": datetime.fromtimestamp(NOW - minutes_ago * MIN, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}


def fake_gh(tmp_path, monkeypatch, answers):
    """A `gh` on PATH: `pr list --author <a>` prints answers[a], and fails for an author that is not there."""
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    (d / "answers.json").write_text(json.dumps(answers))
    gh = d / "gh"
    gh.write_text(f"#!{sys.executable}\n"
                  "import json, pathlib, sys\n"
                  "here = pathlib.Path(__file__).parent\n"
                  "with open(here / 'calls', 'a') as f:\n"
                  "    f.write(json.dumps(sys.argv[1:]) + '\\n')\n"
                  "answers = json.loads((here / 'answers.json').read_text())\n"
                  "author = sys.argv[sys.argv.index('--author') + 1]\n"
                  "if author not in answers:\n"
                  "    sys.exit(1)\n"
                  "print(json.dumps(answers[author]))\n")
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", f"{d}{os.pathsep}{os.environ['PATH']}")
    return d


def authors_asked(bin_dir):
    calls = [json.loads(line) for line in (bin_dir / "calls").read_text().splitlines()]
    return [c[c.index("--author") + 1] for c in calls]


def test_open_prs_asks_only_for_the_gh_account_by_default(tmp_path, monkeypatch):
    d = fake_gh(tmp_path, monkeypatch, {"@me": [pr("mine", 5000)]})
    assert idlewatch.open_prs(str(tmp_path)) == ["mine"]
    assert authors_asked(d) == ["@me"]


def test_a_further_authors_pr_counts_only_while_it_is_fresh(tmp_path, monkeypatch):
    fake_gh(tmp_path, monkeypatch, {"@me": [pr("mine", 5000)],
                                    "app/bot": [pr("new", 119), pr("old", 121), {"headRefName": "undated"},
                                                {"headRefName": "garbled", "updatedAt": "soon"}]})
    assert idlewatch.open_prs(str(tmp_path), ["app/bot"], NOW) == ["mine", "new"]


@pytest.mark.parametrize("answers, expected", [
    ({"app/bot": [pr("new", 5)]}, ["new"]),
    ({"@me": [pr("mine", 5)]}, ["mine"]),
    ({}, None),
])
def test_a_query_that_fails_leaves_only_its_author_out(tmp_path, monkeypatch, answers, expected):
    fake_gh(tmp_path, monkeypatch, answers)
    assert idlewatch.open_prs(str(tmp_path), ["app/bot"], NOW) == expected


def apps_tick(home, write_config, tmp_path, extra):
    cfg = load(write_config, home, SECTION + extra)
    sent = []

    def agents():
        return {"api-main": ("sess", {"name": "api-main", "agent_status": "idle", "state_change_seq": 1,
                                      "cwd": str(tmp_path), "pane_id": "p"})}

    for now in (NOW - 20 * MIN, NOW):
        idlewatch.tick(cfg, now, agents=agents, path=tmp_path / "idle.json", background=lambda *a: [],
                       send=lambda to, body, wake: sent.append(wake), alarm=lambda s, t: None)
    return sent


@pytest.mark.parametrize("extra, woken", [
    ('', True),
    ('pr_authors = ["app/bot"]\n', False),
    ('pr_authors = ["app/bot"]\npr_branch_not = "^lane-b/"\n', True),
])
def test_a_fresh_app_pr_of_its_own_keeps_the_agent_from_being_woken(home, write_config, tmp_path, monkeypatch,
                                                                    extra, woken):
    fake_gh(tmp_path, monkeypatch, {"@me": [], "app/bot": [pr("lane-b/fix", 5)]})
    assert apps_tick(home, write_config, tmp_path, extra) == ([True] if woken else [])
