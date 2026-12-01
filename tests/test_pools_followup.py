# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Focused tests of the 0.62.1 follow-up tasks: the wall for the log-reading commands, adopt, the verdict items."""
import io
import json
import time
from datetime import UTC, datetime

import pytest

from herdr_kit import cli, compact, config, doctor, inbox, msgpolicy, pools

TWO_POOLS = '''
[[profile]]
name = "pw"
pool = "work"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_w" }}
[[profile]]
name = "pp"
pool = "private"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_p" }}
[[pool]]
name = "work"
[[pool]]
name = "private"
[[session]]
name = "sw"
profile = "pw"
projects = ["projw"]
[[session]]
name = "sp"
profile = "pp"
projects = ["projp"]
[[project]]
name = "projw"
path = "{home}/projw"
agents = ["Wanda"]
[[project]]
name = "projp"
path = "{home}/projp"
agents = ["Pia"]
'''

ONE_POOL = '''
[[session]]
name = "sw"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_w" }}
projects = ["projw"]
[[project]]
name = "projw"
path = "{home}/projw"
agents = ["Wanda"]
'''


def run(argv, capsys):
    try:
        code = cli.main(argv)
    except SystemExit as e:
        code = e.code
    cap = capsys.readouterr()
    return (code if isinstance(code, int) else (1 if code else 0)), cap.out, cap.err


def as_agent(monkeypatch, session):
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_SESSION", session)


def now():
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def entry(session, agent, action, **extra):
    return {"at": now(), "session": session, "pane": "p1", "agent": agent, "action": action,
            "reason": f"fixture {action} of {agent or 'the daemon'}", **extra}


@pytest.fixture
def two(home, write_config, monkeypatch):
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    write_config(TWO_POOLS.format(home=home))
    yield home
    monkeypatch.undo()
    time.tzset()


@pytest.fixture
def logged(two):
    """Compact log: sw/Wanda verified, sp/Pia cleared, a daemon line naming nobody, a restart line of sp/Pia."""
    compact.log(entry("sw", "Wanda", "verified", ctx_before=300000, ctx_after=40000, kind="compact"))
    compact.log(entry("sp", "Pia", "cleared", ctx_before=400000, ctx_after=0, kind="compact"))
    compact.log({"at": now(), "action": "halted", "reason": "HALT file"})
    compact.log(entry("sp", "Pia", "restarted", kind="restart"))
    return two


# --- Task 4: shared helpers -----------------------------------------------------------------------------------------

def test_logged_pool_reads_the_field_then_the_session_then_the_fallback(two):
    cfg = config.load(check_paths=False)
    assert pools.logged_pool(cfg, {"pool": "private", "session": "sw"}) == "private"      # the field wins
    assert pools.logged_pool(cfg, {"pool": None, "session": "sw"}) is None                # explicit null: unknown
    assert pools.logged_pool(cfg, {"session": "sp"}) == "private"                         # through the session
    assert pools.logged_pool(cfg, {"session": "ghost"}) is None                           # not a configured session
    assert pools.logged_pool(cfg, {"action": "halted"}) == config.DEFAULT_POOL            # no session: the fallback
    assert pools.logged_pool(cfg, {"action": "halted"}, fallback="work") == "work"


def test_unknown_refusal_only_for_an_unknown_caller_on_several_pools(two, monkeypatch):
    cfg = config.load(check_paths=False)
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_SESSION", "ghost")
    who = pools.caller(cfg)
    assert pools.unknown_refusal(cfg, who, "hk x") == (
        "hk x: unknown pool for ghost (session not in the config, or its Herdr socket is missing or is not a Unix socket); "
        "with more than one pool an agent needs a "
        "configured profile (profile.pool)")
    monkeypatch.setenv("HERDR_SESSION", "sw")
    assert pools.unknown_refusal(cfg, pools.caller(cfg), "hk x") is None
    monkeypatch.delenv("HERDR_ENV")
    assert pools.unknown_refusal(cfg, pools.caller(cfg), "hk x") is None


def test_log_rows_hides_other_pools_but_keeps_lines_that_name_nobody(two, monkeypatch):
    cfg = config.load(check_paths=False)
    rows = [{"session": "sw"}, {"session": "sp"}, {"action": "halted"}]
    as_agent(monkeypatch, "sw")
    shown, hidden = pools.log_rows(cfg, pools.caller(cfg), rows, always=lambda r: not r.get("session"))
    assert shown == [rows[0], rows[2]] and hidden == 1


def test_compact_log_for_an_agent_shows_its_pool_only(logged, monkeypatch, capsys):
    as_agent(monkeypatch, "sw")
    code, out, err = run(["compact", "log"], capsys)
    assert code == 0 and err == ""
    assert "Wanda" in out and "halted" in out and "Pia" not in out
    assert out.splitlines()[-1] == "2 log lines of another pool hidden"
    code, out, _ = run(["compact", "log", "-n", "1"], capsys)         # counts after the filter, not before
    assert "halted" in out and "Wanda" not in out


def test_compact_log_for_a_human_is_grouped_by_pool(logged, capsys):
    code, out, err = run(["compact", "log"], capsys)
    assert code == 0 and err == ""
    lines = out.splitlines()
    assert "halted" in lines[0] and not lines[0].startswith("[")      # daemon lines first, ungrouped
    i, j = lines.index("[pool work]"), lines.index("[pool private]")
    assert i < j and "Wanda" in lines[i + 1] and "Pia" in "".join(lines[j:])
    assert "hidden" not in out


def test_compact_report_for_an_agent_counts_its_pool_only(logged, monkeypatch, capsys):
    as_agent(monkeypatch, "sw")
    code, out, _ = run(["compact", "report", "--json"], capsys)
    data = json.loads(out)
    assert list(data["agents"]) == ["sw/Wanda"] and data["hidden"] == 2
    code, out, _ = run(["compact", "report"], capsys)
    assert "Pia" not in out and out.splitlines()[-1] == "2 log lines of another pool hidden"
    monkeypatch.delenv("HERDR_ENV")
    code, out, _ = run(["compact", "report", "--json"], capsys)
    data = json.loads(out)
    assert sorted(data["agents"]) == ["sp/Pia", "sw/Wanda"] and "hidden" not in data


def test_compact_report_json_has_no_hidden_key_when_nothing_was_left_out(two, monkeypatch, capsys):
    compact.log(entry("sw", "Wanda", "verified", ctx_before=300000, ctx_after=40000))
    as_agent(monkeypatch, "sw")
    _, out, _ = run(["compact", "report", "--json"], capsys)
    assert "hidden" not in json.loads(out)


@pytest.mark.parametrize("argv", [["compact", "log"], ["compact", "report"], ["compact", "report", "--json"]])
def test_compact_log_and_report_refuse_an_unknown_caller_with_exit_3(logged, monkeypatch, capsys, argv):
    as_agent(monkeypatch, "ghost")
    code, out, err = run(argv, capsys)
    assert code == 3 and out == ""
    assert err.strip() == ("hk compact: unknown pool for ghost (session not in the config, or its Herdr socket is missing or is not a Unix socket); "
                           "with more than one pool "
                           "an agent needs a configured profile (profile.pool)")


def test_compact_log_follow_filters_too(logged, monkeypatch, capsys):
    as_agent(monkeypatch, "sw")
    polls = []

    def sleep(_):
        if polls:
            raise KeyboardInterrupt
        polls.append(1)
        compact.log(entry("sp", "Pia", "deferred", reason="private-pool line appended while following"))
        compact.log(entry("sw", "Wanda", "deferred", reason="own pool, appended while following"))
    monkeypatch.setattr(compact.time, "sleep", sleep)
    cfg = config.load(check_paths=False)
    who = pools.caller(cfg)
    with pytest.raises(KeyboardInterrupt):
        compact.tail(20, True, keep=lambda e: bool(pools.log_rows(cfg, who, [e or {"pool": None}])[0]))
    out = capsys.readouterr().out
    assert "own pool, appended" in out and "private-pool" not in out and "Pia" not in out


def test_a_single_pool_reads_the_log_as_before(home, write_config, monkeypatch, capsys):
    write_config(ONE_POOL.format(home=home))
    compact.log(entry("sw", "Wanda", "verified", ctx_before=300000, ctx_after=40000))
    compact.log(entry("elsewhere", "Zed", "cleared", ctx_before=400000, ctx_after=0))
    compact.log({"at": now(), "action": "halted", "reason": "HALT file"})
    outs = {}
    for who in ("human", "agent", "unknown"):
        monkeypatch.delenv("HERDR_ENV", raising=False)
        if who != "human":
            as_agent(monkeypatch, "sw" if who == "agent" else "ghost")
        code, out, err = run(["compact", "log"], capsys)
        assert code == 0 and err == "" and "hidden" not in out and "[pool" not in out
        assert "Wanda" in out and "Zed" in out and "halted" in out
        outs[who] = out
        code, rep, err = run(["compact", "report", "--json"], capsys)
        assert code == 0 and "hidden" not in json.loads(rep)
    assert outs["human"] == outs["agent"] == outs["unknown"]


# --- Task 5: compact once | reset | hold | release --------------------------------------------------------------------

def seed_state(*keys_agents):
    with compact.state() as data:
        for key, agent in keys_agents:
            data[key] = {"agent": agent, "failed": {"why": "x"}, "inflight": {"id": "i"}, "live": 1, "dry": 1,
                         "continue": 1, "last": {"at": now()}}


def test_hold_and_release_stay_inside_the_callers_session(two, monkeypatch, capsys):
    from herdr_kit import herdr
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_SESSION", "sw")
    monkeypatch.delenv("HERDR_SOCKET_PATH", raising=False)
    monkeypatch.setenv("HERDR_PANE_ID", "p1")
    asked = []

    def result(session, *a, **k):
        asked.append(session)
        if session == "sw":
            return {}
        return {"agent": {"pane_id": "p2"}} if a[:3] == ("agent", "get", "Pia") else {}
    monkeypatch.setattr(herdr, "result", result)
    for action in ("hold", "release"):
        with pytest.raises(SystemExit) as e:
            compact.hold("30m", "x", release=action == "release", agent="Pia")
        assert str(e.value) == "hk compact hold: no agent 'Pia' in session sw"
    assert set(asked) == {"sw"}
    assert not compact.holds_path().exists() or compact.holds() == {}


def test_compact_reset_by_an_agent_touches_its_pool_only(two, monkeypatch, capsys):
    def failed():
        return {k: bool(e.get("failed")) for k, e in compact.read_state().items() if isinstance(e, dict)}
    seed_state(("sw/p1", "Wanda"), ("sp/p2", "Pia"))
    as_agent(monkeypatch, "sw")
    code, out, err = run(["compact", "reset", "Pia"], capsys)
    assert (code, out.strip()) == (0, "reset 0 agent(s)") and "Pia" not in out + err
    assert failed() == {"sw/p1": True, "sp/p2": True}
    code, out, err = run(["compact", "reset", "sp/p2"], capsys)
    assert (code, out.strip()) == (0, "reset 0 agent(s)") and failed() == {"sw/p1": True, "sp/p2": True}
    code, out, err = run(["compact", "reset", "all"], capsys)
    assert (code, out.strip()) == (0, "reset 1 agent(s)")
    assert failed() == {"sw/p1": False, "sp/p2": True}
    assert not {"inflight", "live", "dry", "continue"} & set(compact.read_state()["sw/p1"])
    seed_state(("sw/p1", "Wanda"))
    monkeypatch.delenv("HERDR_ENV")
    code, out, err = run(["compact", "reset", "all"], capsys)
    assert (code, out.strip()) == (0, "reset 2 agent(s)") and failed() == {"sw/p1": False, "sp/p2": False}


def test_compact_reset_refuses_an_unknown_caller(two, monkeypatch, capsys):
    seed_state(("sw/p1", "Wanda"))
    as_agent(monkeypatch, "ghost")
    code, out, err = run(["compact", "reset", "all"], capsys)
    assert code == 3 and out == "" and "unknown pool for ghost" in err
    assert compact.read_state()["sw/p1"].get("failed")


def test_compact_once_is_refused_for_an_agent_on_a_multi_pool_config(two, monkeypatch, capsys):
    calls = []
    monkeypatch.setattr(compact, "once", lambda *a, **k: calls.append(1))
    for session in ("sw", "ghost"):
        as_agent(monkeypatch, session)
        code, out, err = run(["compact", "once", "--dry-run"], capsys)
        assert code == 3 and out == "" and err.strip()
    as_agent(monkeypatch, "sw")
    _, _, err = run(["compact", "once"], capsys)
    assert "every pool" in err and "plain terminal" in err and "profile.pool" in err      # names the config key
    assert calls == []
    monkeypatch.delenv("HERDR_ENV")
    code, out, err = run(["compact", "once", "--dry-run"], capsys)
    assert code == 0 and calls == [1]


def test_compact_once_runs_for_an_agent_of_a_single_pool(home, write_config, monkeypatch, capsys):
    write_config(ONE_POOL.format(home=home))
    calls = []
    monkeypatch.setattr(compact, "once", lambda *a, **k: calls.append(1))
    for who in ("agent", "unknown", "human"):
        monkeypatch.delenv("HERDR_ENV", raising=False)
        if who != "human":
            as_agent(monkeypatch, "sw" if who == "agent" else "ghost")
        code, out, err = run(["compact", "once", "--dry-run"], capsys)
        assert code == 0 and err == ""
    assert calls == [1, 1, 1]


# --- Task 6: hk spawn-policy report ---------------------------------------------------------------------------------

def spawn_line(agent, pool=..., **extra):
    row = {"ts": now(), "agent": agent, "subagent_type": "general-purpose", "asked": "opus", "action": "set",
           "mode": "log", "refused": False, **extra}
    if pool is not ...:
        row["pool"] = pool
    return row


@pytest.fixture
def spawned(two):
    """Wanda (pool work), Pia (pool private), and an old line of Dee without the `pool` field (counts as default);
    Pia's line is a risk-zone declaration, Wanda's too."""
    d = two / ".local" / "state" / "herdr-kit" / "spawn-policy"
    d.mkdir(parents=True)
    rows = [spawn_line("Wanda", "work", risk_zone="auth", risk_reason="tokens"),
            spawn_line("Wanda", "work", refused=True, action="refused"),
            spawn_line("Pia", "private", risk_zone="payments", risk_reason="cards"),
            spawn_line("Dee")]
    (d / f"log-{datetime.now(UTC):%Y-%m}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    return two


def test_spawn_policy_report_for_an_agent_counts_its_pool_only(spawned, monkeypatch, capsys):
    as_agent(monkeypatch, "sw")
    code, out, _ = run(["spawn-policy", "report", "--json"], capsys)
    data = json.loads(out)
    assert code == 0 and data["hidden"] == 2
    assert data["total"] == 2 and data["would_change"] == 2 and data["refused"] == 1
    assert {r["agent"] for r in data["rows"]} == {"Wanda"}
    assert [z["agent"] for z in data["risk"]] == ["Wanda"]
    code, out, _ = run(["spawn-policy", "report"], capsys)
    assert "Pia" not in out and "Dee" not in out and "payments" not in out
    assert out.splitlines()[-1] == "2 spawn lines of another pool hidden"


def test_spawn_policy_report_json_has_no_hidden_key_when_nothing_was_left_out(two, monkeypatch, capsys):
    d = two / ".local" / "state" / "herdr-kit" / "spawn-policy"
    d.mkdir(parents=True)
    (d / f"log-{datetime.now(UTC):%Y-%m}.jsonl").write_text(json.dumps(spawn_line("Wanda", "work")) + "\n")
    as_agent(monkeypatch, "sw")
    _, out, _ = run(["spawn-policy", "report", "--json"], capsys)
    assert "hidden" not in json.loads(out)


def test_spawn_policy_report_old_lines_count_as_default(spawned, write_config, monkeypatch, capsys):
    write_config(TWO_POOLS.format(home=spawned) + '[[profile]]\nname = "pd"\nenv = { CLAUDE_CONFIG_DIR = "%s/.claude_d" }\n'
                 '[[session]]\nname = "sd"\nprofile = "pd"\n' % spawned)
    as_agent(monkeypatch, "sd")
    _, out, _ = run(["spawn-policy", "report", "--json"], capsys)
    data = json.loads(out)
    assert {r["agent"] for r in data["rows"]} == {"Dee"} and data["hidden"] == 3


def test_spawn_policy_report_for_a_human_is_grouped_by_pool(spawned, capsys):
    code, out, _ = run(["spawn-policy", "report"], capsys)
    assert code == 0
    assert out.index("[pool default]") < out.index("Dee") < out.index("[pool work]") < out.index("Wanda")
    assert out.index("Wanda") < out.index("[pool private]") < out.index("Pia")      # an old line counts as default
    assert "hidden" not in out
    _, out, _ = run(["spawn-policy", "report", "--json"], capsys)
    data = json.loads(out)
    assert data["total"] == 4 and "hidden" not in data


def test_spawn_policy_report_refuses_an_unknown_caller_with_exit_3(spawned, monkeypatch, capsys):
    as_agent(monkeypatch, "ghost")
    code, out, err = run(["spawn-policy", "report"], capsys)
    assert code == 3 and out == ""
    assert err.strip() == ("hk spawn-policy report: unknown pool for ghost (session not in the config, or its Herdr socket is missing or is not a Unix "
                           "socket); with more than one pool an agent needs a configured profile (profile.pool)")


def test_single_pool_spawn_policy_report_is_unchanged(home, write_config, monkeypatch, capsys):
    write_config(ONE_POOL.format(home=home))
    d = home / ".local" / "state" / "herdr-kit" / "spawn-policy"
    d.mkdir(parents=True)
    rows = [spawn_line("lead"), spawn_line("lead", "default")]
    (d / f"log-{datetime.now(UTC):%Y-%m}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    want = "    2  lead  general-purpose  asked opus  -> set\nwould change: 2 of 2 spawns in the last 7 days\n"
    for who in ("human", "agent", "unknown"):
        monkeypatch.delenv("HERDR_ENV", raising=False)
        if who != "human":
            as_agent(monkeypatch, "sw" if who == "agent" else "ghost")
        assert run(["spawn-policy", "report"], capsys) == (0, want, "")


# --- Task 7: hk msg-policy report -----------------------------------------------------------------------------------

def msg_line(sender, to, pool=..., minutes=60, **extra):
    from datetime import timedelta
    ts = datetime.now(UTC) - timedelta(minutes=minutes)
    row = {"ts": ts.isoformat(timespec="seconds"), "sender": sender, "to": to, "to_agent": to, "cross": True,
           "length": 10, "marker": None, "guess": "other", "ack": False, "would": "refuse-unmarked", "mode": "log",
           "ms": 7, **extra}
    if pool is not ...:
        row["pool"] = pool
    return row


def write_msg_lines(home, rows):
    d = home / ".local" / "state" / "herdr-kit" / "msg-policy"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"log-{datetime.now(UTC):%Y-%m}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))


@pytest.fixture
def sent(two):
    """Wanda (work) sends twice, Pia (private) sends and sends to Wanda (logged with the sender's pool), an old line of
    Dee without the `pool` field (default); hook times 5, 7, 900 and 40 ms; a mailbox in each pool with one unread
    message."""
    write_msg_lines(two, [msg_line("Wanda", "Pia", "work", ms=5), msg_line("Wanda", "Pia", "work", ms=7),
                          msg_line("Pia", "Pia2", "private", ms=900), msg_line("Pia", "Wanda", "private", ms=40),
                          msg_line("Dee", "Bob")])
    for session, agent in (("sw", "wanda"), ("sp", "pia")):
        d = inbox.box(session, agent, config.session_pool(session))
        d.mkdir(parents=True)
        (d / "1.json").write_text(json.dumps({"id": "1", "at": datetime.now(UTC).isoformat(), "from": "x", "body": "b"}))
    return two


def test_msg_policy_hook_writes_the_pool_of_the_sender(home, write_config, monkeypatch):
    write_config(TWO_POOLS.format(home=home))
    monkeypatch.setenv("HERDR_ENV", "1")
    agents = [{"name": "wanda", "pane_id": "p1", "agent_session": {"kind": "id", "value": "S"}}]
    monkeypatch.setattr(inbox, "session_agents", lambda timeout=30: ("sw", "p1", agents))
    msgpolicy.hook(io.StringIO(json.dumps({"tool_name": "SendMessage", "tool_input": {"to": "sp/pia", "message": "hi"}})))
    monkeypatch.setattr(inbox, "session_agents", lambda timeout=30: ("sp", "p1", agents))
    msgpolicy.hook(io.StringIO(json.dumps({"tool_name": "SendMessage", "tool_input": {"to": "sw/pia", "message": "hi"}})))
    monkeypatch.setattr(inbox, "session_agents", lambda timeout=30: ("ghost", "p1", agents))
    msgpolicy.hook(io.StringIO(json.dumps({"tool_name": "SendMessage", "tool_input": {"to": "sw/pia", "message": "hi"}})))
    lines = [json.loads(x) for f in sorted((home / ".local" / "state" / "herdr-kit" / "msg-policy").glob("log-*.jsonl"))
             for x in f.read_text().splitlines()]
    assert [x["pool"] for x in lines] == ["work", "private", None]        # a session that is not configured: null


def test_msg_policy_hook_writes_default_for_a_single_default_pool(home, write_config, monkeypatch):
    write_config(ONE_POOL.format(home=home))
    monkeypatch.setenv("HERDR_ENV", "1")
    agents = [{"name": "wanda", "pane_id": "p1", "agent_session": {"kind": "id", "value": "S"}}]
    monkeypatch.setattr(inbox, "session_agents", lambda timeout=30: ("sw", "p1", agents))
    msgpolicy.hook(io.StringIO(json.dumps({"tool_name": "SendMessage", "tool_input": {"to": "sp/pia", "message": "hi"}})))
    (f,) = (home / ".local" / "state" / "herdr-kit" / "msg-policy").glob("log-*.jsonl")
    assert json.loads(f.read_text())["pool"] == "default"


def test_msg_policy_report_for_an_agent_counts_its_pool_only(sent, monkeypatch, capsys):
    as_agent(monkeypatch, "sw")
    code, out, _ = run(["msg-policy", "report", "--json"], capsys)
    data = json.loads(out)
    assert code == 0 and data["hidden"] == 3 and data["sends"] == 2
    assert list(data["by_sender"]) == ["Wanda"] and data["by_sender"]["Wanda"]["sends"] == 2
    assert data["pairs"] == [["Wanda", "Pia", 2]]       # Pia -> Wanda is logged with Pia's pool: hidden from work
    assert data["hook_ms"] == {"n": 2, "p50": 5, "p95": 7, "max": 7}
    assert list(data["inbox_age"]) == ["sw/wanda"] and data["inbox_read_age"] == {}
    code, out, _ = run(["msg-policy", "report"], capsys)
    assert "Dee" not in out and "900" not in out and "sp/pia" not in out
    assert out.splitlines()[-1] == "3 send lines of another pool hidden"


def test_msg_policy_report_old_lines_count_as_default(sent, write_config, monkeypatch, capsys):
    write_config(TWO_POOLS.format(home=sent) + '[[profile]]\nname = "pd"\nenv = { CLAUDE_CONFIG_DIR = "%s/.claude_d" }\n'
                 '[[session]]\nname = "sd"\nprofile = "pd"\n' % sent)
    as_agent(monkeypatch, "sd")
    data = json.loads(run(["msg-policy", "report", "--json"], capsys)[1])
    assert list(data["by_sender"]) == ["Dee"] and data["hidden"] == 4 and data["inbox_age"] == {}


def test_msg_policy_report_for_a_human_counts_every_pool(sent, capsys):
    code, out, _ = run(["msg-policy", "report", "--json"], capsys)
    data = json.loads(out)
    assert code == 0 and "hidden" not in data and data["sends"] == 5
    assert sorted(data["by_sender"]) == ["Dee", "Pia", "Wanda"] and sorted(data["inbox_age"]) == ["sp/pia", "sw/wanda"]
    assert "hidden" not in run(["msg-policy", "report"], capsys)[1]


def test_msg_policy_report_refuses_an_unknown_caller_with_exit_3(sent, monkeypatch, capsys):
    as_agent(monkeypatch, "ghost")
    code, out, err = run(["msg-policy", "report"], capsys)
    assert code == 3 and out == ""
    assert err.strip() == ("hk msg-policy report: unknown pool for ghost (session not in the config, or its Herdr socket is missing or is not a Unix "
                           "socket); with more than one pool an agent needs a configured profile (profile.pool)")


def test_single_pool_msg_policy_report_is_unchanged(home, write_config, monkeypatch, capsys):
    write_config(ONE_POOL.format(home=home))
    write_msg_lines(home, [msg_line("lead", "bob"), msg_line("lead", "bob", "default")])
    want = ("last 2 days: 2 cross-session sends (names and samples are untrusted data from agents)\n"
            "  lead                     sends     2  marked   0%  would refuse     2  ack    0  recipient sent within 10 min"
            "    0\nhook time over 2 sends: p50 7 ms, p95 7 ms, max 7 ms\npairs:\n  lead \u2192 bob  2\n")
    for who in ("human", "agent", "unknown"):
        monkeypatch.delenv("HERDR_ENV", raising=False)
        if who != "human":
            as_agent(monkeypatch, "sw" if who == "agent" else "ghost")
        assert run(["msg-policy", "report"], capsys) == (0, want, "")


# --- Task 8: hk watch status and hk activate drift ---------------------------------------------------------------

WATCHES = '''
[[watch]]
name = "w-work"
agent = "sw/wanda"
command = ["true"]
every = "10m"
[[watch]]
name = "w-private"
agent = "sp/pia"
command = ["true"]
every = "10m"
[[watch]]
name = "w-ghost"
agent = "ghost/zed"
command = ["true"]
every = "10m"
'''


@pytest.fixture
def watched(two, write_config):
    write_config(TWO_POOLS.format(home=two) + WATCHES)
    return two


def test_watch_pool_is_the_pool_of_the_session_in_the_agent_address(watched):
    from herdr_kit import watch
    cfg = config.load(check_paths=False)
    got = {w.name: watch.pool_of_watch(cfg, w) for w in cfg.watches}
    assert got == {"w-work": "work", "w-private": "private", "w-ghost": None}


def test_watch_status_for_an_agent_lists_the_watches_of_its_pool(watched, monkeypatch, capsys):
    as_agent(monkeypatch, "sw")
    code, out, err = run(["watch", "status"], capsys)
    lines = out.splitlines()
    assert code == 0 and err == ""
    assert len(lines) == 2 and lines[0].startswith("w-work  sw/wanda  last run never")
    assert lines[1] == "2 watches of another pool hidden"
    code, out, _ = run(["watch", "status", "--json"], capsys)
    data = json.loads(out)
    assert code == 0 and data["enabled"] is True and data["hidden"] == 2
    assert [w["name"] for w in data["watches"]] == ["w-work"]


def test_watch_status_for_an_agent_sees_a_pool_it_may_see(watched, write_config, monkeypatch, capsys):
    write_config(TWO_POOLS.format(home=watched).replace('name = "work"\n[[pool]]', 'name = "work"\nsees = ["private"]\n[[pool]]')
                 + WATCHES)
    as_agent(monkeypatch, "sw")
    data = json.loads(run(["watch", "status", "--json"], capsys)[1])
    assert [w["name"] for w in data["watches"]] == ["w-work", "w-private"] and data["hidden"] == 1


def test_watch_status_for_a_human_is_grouped_by_pool(watched, capsys):
    code, out, _ = run(["watch", "status"], capsys)
    assert code == 0
    assert out.splitlines()[0] == "[pool work]" and "[pool private]" in out and "[no pool]" in out
    assert out.index("w-work") < out.index("w-private") < out.index("w-ghost") and "hidden" not in out
    data = json.loads(run(["watch", "status", "--json"], capsys)[1])
    assert "hidden" not in data and [w["name"] for w in data["watches"]] == ["w-work", "w-private", "w-ghost"]


def test_watch_status_refuses_an_unknown_caller_with_exit_3(watched, monkeypatch, capsys):
    as_agent(monkeypatch, "ghost")
    code, out, err = run(["watch", "status"], capsys)
    assert code == 3 and out == ""
    assert err.strip() == ("hk watch status: unknown pool for ghost (session not in the config, or its Herdr socket is missing or is not a Unix socket); "
                           "with more than one "
                           "pool an agent needs a configured profile (profile.pool)")


def test_single_pool_watch_status_is_unchanged(home, write_config, monkeypatch, capsys):
    write_config(ONE_POOL.format(home=home) + WATCHES.replace("sp/pia", "sw/pia").replace("ghost/zed", "sw/zed"))
    want = ("w-work  sw/wanda  last run never  -  ok  next now\nw-private  sw/pia  last run never  -  ok  next now\n"
            "w-ghost  sw/zed  last run never  -  ok  next now\n")
    for who in ("human", "agent", "unknown"):
        monkeypatch.delenv("HERDR_ENV", raising=False)
        if who != "human":
            as_agent(monkeypatch, "sw" if who == "agent" else "ghost")
        assert run(["watch", "status"], capsys) == (0, want, "")


def fake_rows(monkeypatch, *sessions):
    from herdr_kit import activate
    monkeypatch.setattr(activate, "rows", lambda cfg, now=None: [
        {"session": s, "agent": f"agent-{s}", "pane": f"{s}:p1", "sid": "", "cdir": "", "status": "idle", "seq": 1,
         "focused": False, "loaded_at": "10:00", "stale": ["plug 1.0"], "age": [], "age_days": 1.0, "purge_in": None,
         "restart_step": None, "hold": None, "behind": []} for s in sessions])


def orphan_in(home, profile_dir, plugin):
    d = home / profile_dir / "plugins" / "cache" / "mk" / plugin / "0.9"
    d.mkdir(parents=True)
    (d / ".orphaned_at").write_text(str(int((time.time() - 12 * 86400) * 1000)))     # 2 days to its purge


@pytest.fixture
def drifted(two, monkeypatch):
    fake_rows(monkeypatch, "sw", "sp")
    orphan_in(two, ".claude_w", "plug-work")
    orphan_in(two, ".claude_p", "plug-private")
    return two


def test_activate_drift_for_an_agent_shows_its_pools_rows_and_cache_lines(drifted, monkeypatch, capsys):
    as_agent(monkeypatch, "sw")
    code, out, err = run(["activate", "drift"], capsys)
    assert code == 0 and err == ""
    assert "agent-sw" in out and "plug-work 0.9" in out
    assert "agent-sp" not in out and "plug-private" not in out and ".claude_p" not in out
    assert out.splitlines()[-1] == "1 agent of another pool hidden"
    code, out, err = run(["activate", "drift", "--json"], capsys)
    rows = json.loads(out)
    assert code == 0 and isinstance(rows, list) and [r["session"] for r in rows] == ["sw"]
    assert err.strip() == "1 agent of another pool hidden"


def test_activate_drift_json_prints_nothing_extra_when_nothing_is_hidden(drifted, monkeypatch, capsys):
    fake_rows(monkeypatch, "sw")
    as_agent(monkeypatch, "sw")
    code, out, err = run(["activate", "drift", "--json"], capsys)
    assert code == 0 and err == "" and [r["session"] for r in json.loads(out)] == ["sw"]


def test_activate_drift_for_a_human_is_grouped_by_pool(drifted, capsys):
    code, out, _ = run(["activate", "drift"], capsys)
    assert code == 0 and "hidden" not in out
    assert out.index("[pool work]") < out.index("agent-sw") < out.index("[pool private]") < out.index("agent-sp")
    assert "plug-work 0.9" in out and "plug-private 0.9" in out
    rows = json.loads(run(["activate", "drift", "--json"], capsys)[1])
    assert [r["session"] for r in rows] == ["sw", "sp"]


def test_activate_drift_refuses_an_unknown_caller_with_exit_3(drifted, monkeypatch, capsys):
    as_agent(monkeypatch, "ghost")
    code, out, err = run(["activate", "drift"], capsys)
    assert code == 3 and out == ""
    assert err.strip() == ("hk activate drift: unknown pool for ghost (session not in the config, or its Herdr socket is missing or is not a Unix socket); "
                           "with more than one "
                           "pool an agent needs a configured profile (profile.pool)")


def test_single_pool_activate_drift_is_unchanged(home, write_config, monkeypatch, capsys):
    write_config(ONE_POOL.format(home=home))
    fake_rows(monkeypatch, "sw")
    orphan_in(home, ".claude_w", "plug-work")
    want = "sw         agent-sw               idle     loaded 10:00  1 stale: plug 1.0 (oldest 1.0 d)\n"
    for who in ("human", "agent", "unknown"):
        monkeypatch.delenv("HERDR_ENV", raising=False)
        if who != "human":
            as_agent(monkeypatch, "sw" if who == "agent" else "ghost")
        code, out, err = run(["activate", "drift"], capsys)
        assert code == 0 and err == "" and out.startswith(want)
        assert out[len(want):].startswith("! plug-work 0.9: Claude Code deletes this old version in ")
        assert out.count("\n") == 2


# --- Task 14: unknown callers exit 3 everywhere; pick_pool names no pool ----------------------------------------------

def test_rules_refresh_without_a_name_by_an_unknown_caller_exits_3(two, monkeypatch, capsys):
    as_agent(monkeypatch, "ghost")
    code, out, err = run(["rules", "refresh"], capsys)
    assert code == 3 and out == ""
    assert err.strip() == ("hk rules refresh: unknown pool for ghost (session not in the config, or its Herdr socket is missing or is not a Unix socket); "
                           "with more than one "
                           "pool an agent needs a configured profile (profile.pool)")


def test_switch_without_pool_by_an_unknown_caller_exits_3(two, monkeypatch, capsys):
    as_agent(monkeypatch, "ghost")
    for argv in (["switch", "status"], ["switch", "off"], ["switch", "on"]):
        code, out, err = run(argv, capsys)
        assert code == 3 and out == "", argv
        assert err.strip() == ("hk switch: unknown pool for ghost (session not in the config, or its Herdr socket is missing or is not a Unix socket); "
                               "with more than one "
                               "pool an agent needs a configured profile (profile.pool)"), argv


def test_pick_pool_does_not_name_other_pools_to_an_agent(two, monkeypatch, capsys):
    as_agent(monkeypatch, "sw")
    errs = []
    for pool in ("nosuch", "private"):
        code, out, err = run(["switch", "status", "--pool", pool], capsys)
        assert code == 3 and out == ""
        assert err.strip() == (f"hk switch: pools are walls: an agent of pool work does not switch pool {pool} "
                               "(profile.pool)")
        errs.append(err.strip().replace(pool, "<name>"))
    assert errs[0] == errs[1]
    for other in ("private", "default", "pools with sessions"):
        assert other not in errs[0]
    assert errs[0].endswith("(profile.pool)")
    # a human who names a pool without sessions still gets the list of the pools that have some
    monkeypatch.delenv("HERDR_ENV")
    monkeypatch.delenv("HERDR_SESSION")
    with pytest.raises(SystemExit) as e:
        cli.main(["switch", "status", "--pool", "nosuch"])
    assert "pools with sessions: work, private" in str(e.value)


def test_pick_pool_on_a_single_pool_keeps_the_old_wording_for_an_agent(home, write_config, monkeypatch, capsys):
    """One pool is no wall: an agent naming another pool gets the old "has no session" line (exit 1), not the exit-3
    "pools are walls" refusal that belongs to a multi-pool config."""
    write_config(ONE_POOL.format(home=home))
    as_agent(monkeypatch, "sw")
    with pytest.raises(SystemExit) as e:
        cli.main(["switch", "status", "--pool", "nosuch"])
    assert str(e.value) == "hk switch: pool 'nosuch' has no session (pools with sessions: default)"
    assert capsys.readouterr().err == ""


def test_spawn_policy_report_for_a_human_with_an_empty_log_prints_the_totals(two, capsys):
    code, out, _ = run(["spawn-policy", "report"], capsys)
    assert code == 0 and out == "would change: 0 of 0 spawns in the last 7 days\n"


# ---- Task 15: the coordinator per pool ----

# Every use of the word `hq_dir` in lib/, as {file: count}, with the verdict for each: a new use fails this test until
# someone classifies it. `Config.hq_dir` is the DEFAULT pool's HQ folder; another pool's folder is `pool_hq_dir`.
HQ_DIR_USES = {
    "cli.py": (2, "store_cfg: routes `hk process` and `hk improve` to the caller's pool folder (pools.store_dir)"),
    "config.py": (8, "definition, the default-pool HQ project path, pool_hq_dir/default_hq_dir: no data view"),
    "doctor.py": (2, "the HQ workspace line and the config-dir sync note: both name only the default HQ folder; the "
                     "pool HQ folders are checked through hq_memory_overlaps"),
    "improve.py": (2, "improvements.jsonl in the folder it is given: reached only through cli.store_cfg"),
    "pools.py": (4, "store_dir: the one place that picks a pool's folder"),
    "processes.py": (2, "processes/ in the folder it is given: reached only through cli.store_cfg"),
    "reconcile.py": (3, "ensure_hq_dir: creates the default HQ folder and the coordinator projects' folders: a folder, "
                        "not a data view"),
}


def test_every_use_of_hq_dir_is_accounted_for():
    import re
    from pathlib import Path
    found = {}
    for p in sorted((Path(config.__file__).parent).rglob("*.py")):
        n = len(re.findall(r"hq_dir", p.read_text()))
        if n:
            found[str(p.relative_to(Path(config.__file__).parent))] = n
    assert found == {k: v[0] for k, v in HQ_DIR_USES.items()}, "classify the new use of hq_dir (see HQ_DIR_USES)"
    # the readers of the record folders are reached from the CLI through store_cfg and nowhere else
    root = Path(config.__file__).parent
    for p in root.rglob("*.py"):
        if p.name in ("improve.py", "processes.py"):
            continue
        text = p.read_text()
        for mod in ("improve", "processes"):
            for m in re.finditer(rf"\b{mod}\.cli\(([^\n]*)", text):
                assert m.group(1).startswith("store_cfg("), (p.name, mod)


def test_running_agents_resolves_a_name_first_session_wins(home, write_config, fake_herdr, monkeypatch):
    """Accounted for, not changed: a name in two sessions resolves to the first one (a lost notice at worst, never a
    read of another pool's data)."""
    from herdr_kit import herdr, idlewatch
    write_config(TWO_POOLS.format(home=home))
    cfg = config.load(check_paths=False)
    monkeypatch.setattr(herdr, "sessions", lambda: {"sw": {"running": True}, "sp": {"running": True}})
    monkeypatch.setattr(herdr, "result", lambda s, *a, **k: {"agents": [{"name": "Twin", "from": s}]})
    got = idlewatch.running_agents(cfg)
    assert list(got) == ["Twin"] and got["Twin"][0] == "sw"


# ---- Task 16: rules status: cost, JSON hidden count, wording, session ids ----

RULES_TOML = '''
[[rules.repo]]
name = "wrepo"
path = "{home}/wrepo"
[[rules.repo]]
name = "prepo"
path = "{home}/prepo"
'''


def _rows(old_wrepo=("sess-1", "sess-2")):
    return [{"repo": n, "path": f"/{n}", "current": None, "base": None, "built_at": None, "overlays": [],
             "skipped": [], "notes": [], "error": None, "text_from": "merged", "guards_from": "merged",
             "sessions_on_old": list(old)} for n, old in (("wrepo", old_wrepo), ("prepo", ["sess-9"]))]


def rules_world(home, write_config, monkeypatch, text=TWO_POOLS):
    """`text` plus two rules repositories: `wrepo` run by projw, `prepo` by projp (every git question is stubbed)."""
    from types import SimpleNamespace

    from herdr_kit.rules import config as rules_config
    from herdr_kit.rules import refresh
    write_config(text.format(home=home) + RULES_TOML.format(home=home))
    where = {str(home / "projw"): "wrepo", str(home / "projp"): "prepo"}
    monkeypatch.setattr(rules_config, "repo_for",
                        lambda c, path: SimpleNamespace(name=where[str(path)]) if str(path) in where else None)
    monkeypatch.setattr(refresh, "status", lambda c: _rows())


def test_rules_status_resolves_each_project_path_once(home, write_config, monkeypatch, capsys):
    from herdr_kit.rules import config as rules_config
    sessions = "".join(f'[[session]]\nname = "{n}"\nprofile = "{p}"\nprojects = ["p0", "p1", "p2", "p3"]\n'
                       for n, p in (("sa", "pw"), ("sb", "pw"), ("sc", "pp")))
    projects = "".join(f'[[project]]\nname = "p{i}"\npath = "{home}/p{i}"\nagents = ["A{i}"]\n' for i in range(4))
    repos = "".join(f'[[rules.repo]]\nname = "r{i}"\npath = "{home}/r{i}"\n' for i in range(3))
    head = TWO_POOLS.split("[[session]]")[0].format(home=home)
    write_config(head + sessions + projects + repos)
    for i in range(4):
        (home / f"p{i}").mkdir()
    for i in range(3):
        (home / f"r{i}").mkdir()
    calls = []

    def common(path):               # project p<i> belongs to repository r<i> (p3 to none)
        calls.append(str(path))
        return "/c/" + str(path).rsplit("/", 1)[-1].replace("p", "r")
    monkeypatch.setattr(rules_config, "_common_dir", common)
    from herdr_kit.rules import refresh
    monkeypatch.setattr(refresh, "status", lambda c: [dict(_rows()[0], repo=f"r{i}") for i in range(3)])
    as_agent(monkeypatch, "sa")
    code, out, _ = run(["rules", "status"], capsys)
    assert code == 0 and "r0" in out and "r1" in out and "r2" in out
    assert len(calls) <= 4 + 3, calls                       # one per distinct project path plus one per repository


def test_rules_status_json_carries_the_hidden_count_like_quality_report(home, write_config, monkeypatch, capsys):
    rules_world(home, write_config, monkeypatch)
    as_agent(monkeypatch, "sw")
    code, out, _ = run(["rules", "status", "--json"], capsys)
    j = json.loads(out)
    assert code == 0 and isinstance(j, dict) and j["hidden"] == 1 and [r["repo"] for r in j["repos"]] == ["wrepo"]
    # nothing hidden (the agent's pool sees the other): the bare list, as today
    rules_world(home, write_config, monkeypatch, TWO_POOLS.replace('name = "work"', 'name = "work"\nsees = ["private"]'))
    j = json.loads(run(["rules", "status", "--json"], capsys)[1])
    assert isinstance(j, list) and [r["repo"] for r in j] == ["wrepo", "prepo"]
    # a human on the same config: the bare list
    monkeypatch.delenv("HERDR_ENV")
    rules_world(home, write_config, monkeypatch)
    j = json.loads(run(["rules", "status", "--json"], capsys)[1])
    assert isinstance(j, list) and [r["repo"] for r in j] == ["wrepo", "prepo"]
    # a single pool: the bare list for an agent too
    as_agent(monkeypatch, "sw")
    rules_world(home, write_config, monkeypatch, ONE_POOL)
    j = json.loads(run(["rules", "status", "--json"], capsys)[1])
    assert isinstance(j, list) and [r["repo"] for r in j] == ["wrepo", "prepo"]       # one pool: nothing is a wall


def test_every_view_uses_the_hidden_line_wording(home, write_config, monkeypatch, capsys):
    assert pools.hidden_line(2, "pool") == "2 other pools hidden"
    assert pools.hidden_line(1, "pool") == "1 other pool hidden"
    assert pools.hidden_line(0, "pool") == ""
    rules_world(home, write_config, monkeypatch)
    as_agent(monkeypatch, "sw")
    assert run(["pool", "list"], capsys)[1].splitlines()[-1] == "2 other pools hidden"   # private, and the implicit default
    assert run(["profile", "list"], capsys)[1].splitlines()[-1] == "1 profile of another pool hidden"
    assert run(["rules", "status"], capsys)[1].splitlines()[-1] == "1 rules repo of another pool hidden"
    assert run(["quality", "report"], capsys)[1].splitlines()[-1] == "1 project of another pool hidden"


def test_rules_status_shows_an_agent_no_session_ids_of_other_profiles(home, write_config, monkeypatch, capsys):
    rules_world(home, write_config, monkeypatch)
    as_agent(monkeypatch, "sw")
    out = run(["rules", "status"], capsys)[1]
    assert "sessions on an older generation: 2" in out and "sess-" not in out
    j = json.loads(run(["rules", "status", "--json"], capsys)[1])["repos"][0]
    assert "sess-" not in json.dumps(j) and j["sessions_on_old_count"] == 2 and "sessions_on_old" not in j
    monkeypatch.delenv("HERDR_ENV")                                          # a human: the ids, as before
    out = run(["rules", "status"], capsys)[1]
    assert "sessions on an older generation: sess-1, sess-2" in out
    assert json.loads(run(["rules", "status", "--json"], capsys)[1])[0]["sessions_on_old"] == ["sess-1", "sess-2"]
    rules_world(home, write_config, monkeypatch, ONE_POOL)                  # one pool: the ids too, for an agent
    as_agent(monkeypatch, "sw")
    assert "sessions on an older generation: sess-1, sess-2" in run(["rules", "status"], capsys)[1]


# --- Task 17: hidden counters in every JSON view; the reason `dropped: other pool` ---------------------------------------

def mailbox(home, monkeypatch, session, agent):
    """An empty mailbox of `session`/`agent` in the pool state of the session (each pool has its own inbox folder)."""
    monkeypatch.delenv("HERDR_KIT_INBOX_DIR", raising=False)
    cfg = config.load(check_paths=False)
    (inbox.root(pools.pool_of(cfg, session)) / session / agent).mkdir(parents=True)


@pytest.fixture
def json_world(two, monkeypatch, fake_herdr):
    mailbox(two, monkeypatch, "sw", "Wanda")
    mailbox(two, monkeypatch, "sp", "Pia")
    compact.log({"at": now(), "session": "sw", "pane": "", "agent": "", "action": "switch_off", "kind": "switch",
                 "reason": "fixture switch of sw"})
    compact.log({"at": now(), "session": "sp", "pane": "", "agent": "", "action": "switch_off", "kind": "switch",
                 "reason": "fixture switch of sp"})
    return two


# (argv, shape of the JSON, the line that names what was left out; "list": the line goes to stderr and stdout keeps
# its shape, "dict": the key `hidden` is in the document and stderr stays empty, "has": the view already counts it)
JSON_VIEWS = [
    (["usage", "--json"], "list", "1 session of another pool hidden"),
    (["inbox", "list", "--json"], "list", "1 mailbox of another pool hidden"),
    (["audit", "startup", "--json"], "list", "1 project of another pool hidden"),
    (["switch", "report", "--json"], "list", "1 row of another pool hidden"),
    (["profile", "list", "--json"], "list", "1 profile of another pool hidden"),
    (["pool", "list", "--json"], "list", "2 other pools hidden"),
    (["usage", "--breakdown", "--json"], "has", {"sessions": 1}),
    (["usage", "--messages", "--json"], "has", {"sessions": 1}),
    (["quality", "report", "--json"], "has", {"projects": 1}),
    (["map", "--json"], "has", None),
]


@pytest.mark.parametrize("argv,shape,want", JSON_VIEWS, ids=lambda v: " ".join(v) if isinstance(v, list) else None)
def test_hidden_counts_in_json_are_present_only_when_something_is_hidden(json_world, monkeypatch, capsys, argv, shape,
                                                                         want):
    as_agent(monkeypatch, "sw")
    code, out, err = run(argv, capsys)
    assert code == 0, err
    doc = json.loads(out)                                   # stdout stays valid JSON in every case
    if shape == "list":
        assert isinstance(doc, list)                        # the shape is kept: a script that reads the list still can
        assert err.strip() == want
    else:
        assert isinstance(doc, dict) and err == ""
        assert (doc["hidden"] == want) if want is not None else bool(doc["hidden"])
    # a human sees everything: no count, nothing on stderr
    monkeypatch.delenv("HERDR_ENV")
    monkeypatch.delenv("HERDR_SESSION")
    code, out, err = run(argv, capsys)
    assert code == 0 and err == "" and "hidden" not in (json.loads(out) if shape != "list" else {})


@pytest.mark.parametrize("argv", [v[0] for v in JSON_VIEWS if v[1] == "list"], ids=" ".join)
def test_single_pool_json_views_print_nothing_on_stderr(home, write_config, monkeypatch, capsys, fake_herdr, argv):
    write_config(ONE_POOL.format(home=home))
    as_agent(monkeypatch, "sw")
    code, out, err = run(argv, capsys)
    assert code == 0 and err == "" and isinstance(json.loads(out), list)


def test_switch_status_names_a_candidate_of_another_pool_for_a_human(json_world, monkeypatch, capsys):
    code, out, err = run(["switch", "status"], capsys)
    assert code == 0 and err == ""
    work, private = out.split("[pool private]")
    assert work.startswith("[pool work]")
    assert work.endswith("    sw: none\n    sp: none (dropped: other pool)\n")
    assert private.endswith("    sp: none\n    sw: none (dropped: other pool)\n")
    # the other pool never decides for this one: the next target is still its own
    assert "next target: sw (algorithm)" in work and "next target: sp (algorithm)" in private
    doc = json.loads(run(["switch", "status", "--json"], capsys)[1])
    assert [(c["session"], c["dropped"]) for c in doc["work"]["decision"]["candidates"]] == [
        ("sw", None), ("sp", "other pool")]
    # an agent sees none of it (the wall)
    as_agent(monkeypatch, "sw")
    code, out, err = run(["switch", "status"], capsys)
    assert code == 0 and "other pool" not in out and "sp" not in out and "private" not in out
    doc = json.loads(run(["switch", "status", "--json"], capsys)[1])
    assert [c["session"] for c in doc["decision"]["candidates"]] == ["sw"]
    # a human who names one pool sees the other pool's sessions as dropped, too
    monkeypatch.delenv("HERDR_ENV")
    monkeypatch.delenv("HERDR_SESSION")
    out = run(["switch", "status", "--pool", "work"], capsys)[1]
    assert "    sp: none (dropped: other pool)" in out


def test_switch_status_of_a_single_pool_has_no_other_pool_rows(home, write_config, monkeypatch, capsys, fake_herdr):
    write_config(ONE_POOL.format(home=home) + '[[session]]\nname = "sx"\nenv = {{ CLAUDE_CONFIG_DIR = "{h}/.claude_x" }}\n'
                 .format(h=home))
    for who in ("human", "agent"):
        monkeypatch.delenv("HERDR_ENV", raising=False)
        if who == "agent":
            as_agent(monkeypatch, "sw")
        code, out, err = run(["switch", "status"], capsys)
        assert code == 0 and err == "" and "other pool" not in out and "    sx: none\n" in out


# --- Task 19: names matched in full, {pool} in state_file, one config read in the hook, README -------------------------

def config_error(text, write_config):
    write_config(text)
    with pytest.raises(config.ConfigError) as e:
        config.load(check_paths=False)
    return str(e.value)


def test_a_session_alias_with_a_trailing_newline_is_refused(home, write_config):
    assert "alias" in config_error('[[session]]\nname = "sw"\nalias = "h\\n"\n', write_config)


def test_a_name_with_a_trailing_newline_does_not_match():
    assert config.NAME_RE.match("work\n")                       # the reason for fullmatch: `$` matches before a newline
    assert not config.NAME_RE.fullmatch("work\n")
    with pytest.raises(ValueError):
        config.pool_state("work\n")                             # the pin: the state path already refuses it


@pytest.mark.parametrize("text, key", [
    ('[[pool]]\nname = "work\\n"\n', "pool[0].name"),
    ('[[profile]]\nname = "pw"\npool = "work\\n"\n', "profile 'pw'.pool"),
    ('[[project]]\nname = "proj\\n"\npath = "/x"\n', "project[0].name"),
    ('[[session]]\nname = "sw\\n"\n', "session[0].name"),
    ('[[profile]]\nname = "pw\\n"\n', "profile[0].name"),
])
def test_names_with_a_newline_are_refused_in_the_config(home, write_config, text, key):
    assert key in config_error(text, write_config)


@pytest.mark.parametrize("argv, message", [
    (["profile", "add", "x", "--pool", "work\n"], "invalid pool name"),
    (["add", "{home}", "--name", "proj\n"], "invalid project name"),
    (["profile", "add", "pw\n"], "invalid profile name"),
])
def test_cli_names_with_a_newline_are_refused(home, write_config, argv, message):
    write_config(ONE_POOL.format(home=home))
    with pytest.raises(SystemExit) as e:
        cli.main([a.format(home=home) for a in argv])
    assert message in str(e.value.code)


def rule_with(state_file):
    return {"state_file": state_file}


def test_state_file_template_may_name_the_pool(home):
    values = {"agent": "wanda", "session": "sw", "project": "projw", "id": ""}
    got = compact.state_paths(rule_with("~/s/{pool}/{agent}.md"), values, "work")[0]
    assert got == f"{home}/s/work/wanda.md"
    assert compact.state_paths(rule_with("~/s/{pool}/{agent}.md"), values)[0] == f"{home}/s/default/wanda.md"
    assert compact.state_paths(rule_with("~/s/{agent}.md"), values, "work")[0] == f"{home}/s/wanda.md"


def test_state_file_template_with_pool_passes_the_config_check(home, write_config):
    write_config('[compact]\nenabled = true\n[[compact.rule]]\nstate_file = "~/s/{pool}/{agent}.md"\n'
                 '[[compact.rule]]\nprepare_template = "{pool}"\n')
    with pytest.raises(config.ConfigError) as e:                # {pool} is for state_file only
        config.load(check_paths=False)
    assert "rule[1].prepare_template" in str(e.value) and "rule[0]" not in str(e.value)
    write_config('[compact]\nenabled = true\n[[compact.rule]]\nstate_file = "~/s/{pool}/{agent}.md"\n')
    assert config.load(check_paths=False).compact["rules"][0]["state_file"] == "~/s/{pool}/{agent}.md"


def doctor_rows(cfg):
    rows = []

    def check(state, what, hint="", id=None, **kw):
        rows.append((id, state, what, kw.get("pools")))
    doctor.pools_checks(cfg, check)
    return {r[0]: r for r in rows}


def test_doctor_warns_when_two_pools_share_one_state_file(two, write_config, home):
    write_config(TWO_POOLS.format(home=home) + '[compact]\nenabled = true\n[[compact.rule]]\nagents = ["*"]\n'
                 'state_file = "~/s/state.md"\n')
    got = doctor_rows(config.load(check_paths=False))["pool_state_shared"]
    assert got[1] == doctor.WARN and "state_file" in got[2] and "~/s/state.md" in got[2]
    assert "Pia" not in got[2] and "Wanda" not in got[2] and "sp" not in got[2]       # names the rule, not the others
    assert sorted(got[3]) == ["private", "work"]


@pytest.mark.parametrize("template", ["~/s/{pool}/{agent}.md", "~/s/{agent}.md"])
def test_doctor_is_quiet_when_the_state_files_differ(two, write_config, home, template):
    write_config(TWO_POOLS.format(home=home) + '[compact]\nenabled = true\n[[compact.rule]]\nagents = ["*"]\n'
                 f'state_file = "{template}"\n')                 # {agent}: Wanda and Pia never meet
    assert "pool_state_shared" not in doctor_rows(config.load(check_paths=False))


def test_doctor_does_not_mistake_a_now_template_for_a_shared_file(two, write_config, home):
    write_config(TWO_POOLS.format(home=home) + '[compact]\nenabled = true\n[[compact.rule]]\nagents = ["*"]\n'
                 'state_file = "~/s/{agent}-{now:%Y%m%d}.md"\n')
    assert "pool_state_shared" not in doctor_rows(config.load(check_paths=False))
    write_config(TWO_POOLS.format(home=home) + '[compact]\nenabled = true\n[[compact.rule]]\nagents = ["*"]\n'
                 'state_file = "~/s/{now:%Y%m%d}.md"\n')                     # one file a day for both pools
    assert doctor_rows(config.load(check_paths=False))["pool_state_shared"][1] == doctor.WARN


def test_doctor_skips_a_template_it_cannot_fill(two, write_config, home):
    write_config(TWO_POOLS.format(home=home) + '[compact]\nenabled = true\n[[compact.rule]]\nagents = ["*"]\n'
                 'state_file = "~/s/{state_file_latest}"\n')
    assert "pool_state_shared" not in doctor_rows(config.load(check_paths=False))


@pytest.mark.parametrize("name", ["{id}", "{ctx}", "{id:>4}", "{ctx!s}"])
def test_doctor_skips_a_template_with_an_id_or_ctx_placeholder(two, write_config, home, name):
    """`{id}` and `{ctx}` are known only when a restart or compact runs: filled with "" here, two agents would look like
    one file."""
    write_config(TWO_POOLS.format(home=home) + '[compact]\nenabled = true\n[[compact.rule]]\nagents = ["*"]\n'
                 f'state_file = "~/s/{name}.md"\n')
    assert "pool_state_shared" not in doctor_rows(config.load(check_paths=False))


def test_doctor_names_every_rule_with_the_shared_template(two, write_config, home):
    write_config(TWO_POOLS.format(home=home) + '[compact]\nenabled = true\n[[compact.rule]]\nagents = ["wanda"]\n'
                 'state_file = "~/s/state.md"\n[[compact.rule]]\nagents = ["pia"]\nstate_file = "~/s/state.md"\n')
    assert "#1, #2" in doctor_rows(config.load(check_paths=False))["pool_state_shared"][2]


def test_doctor_is_quiet_about_a_shared_state_file_in_one_pool(home, write_config):
    write_config(ONE_POOL.format(home=home) + '[compact]\nenabled = true\n[[compact.rule]]\nstate_file = "~/s/state.md"\n')
    assert "pool_state_shared" not in doctor_rows(config.load(check_paths=False))


def test_inbox_hook_reads_the_config_once(two, monkeypatch, capsys, fake_herdr):
    fake_herdr.set({"sessions": {"sw": {"running": True, "workspaces": [], "agents": [
        {"name": "wanda", "pane_id": "p1"}]}}})
    as_agent(monkeypatch, "sw")
    monkeypatch.setenv("HERDR_PANE_ID", "p1")
    config._POOL_CONFIG.clear()
    calls = []
    real = config.load
    monkeypatch.setattr(config, "load", lambda *a, **k: calls.append(1) or real(*a, **k))
    assert inbox.hook(io.StringIO(json.dumps({"session_id": "sid-1", "prompt": "hi"}))) == 0
    capsys.readouterr()
    assert len(calls) == 1


def test_inbox_language_is_english_when_the_config_does_not_load(home, write_config):
    config._POOL_CONFIG.clear()
    write_config("this is [not toml")
    assert inbox.language() == inbox.i18n.DEFAULT


def test_readme_inbox_list_mentions_sees():
    from docs_text import manual
    text = manual()
    sentence = next(s for s in text.split("\n\n") if "`hk inbox list` shows an agent" in s)
    assert "`[[pool]] sees`" in sentence and "own pool" in sentence
    assert "names and counts" in sentence and "never the messages" in sentence
    assert "whatever `pool.sees`" not in sentence


# --- Task 20: status_pools, switch per pool, session_pool fail-closed, inbox send across pools --------------------------

FOUR = '''
[[profile]]
name = "pw"
pool = "work"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_w" }}
[[profile]]
name = "pw2"
pool = "work"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_w2" }}
[[profile]]
name = "pp"
pool = "private"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_p" }}
[[profile]]
name = "pp2"
pool = "private"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_p2" }}
[[pool]]
name = "work"
[[pool]]
name = "private"
[[session]]
name = "sw"
profile = "pw"
projects = ["projw"]
[[session]]
name = "sw2"
profile = "pw2"
projects = ["projw"]
[[session]]
name = "sp"
profile = "pp"
projects = ["projp"]
[[session]]
name = "sp2"
profile = "pp2"
projects = ["projp"]
[[project]]
name = "projw"
path = "{home}/projw"
agents = ["Wanda"]
[[project]]
name = "projp"
path = "{home}/projp"
agents = ["Pia"]
'''


@pytest.fixture
def four(home, write_config):
    write_config(FOUR.format(home=home))
    return config.load(check_paths=False)


def test_status_pools_for_a_human_with_several_pools_is_every_pool(four):
    from herdr_kit import switch
    assert switch.status_pools(four) is None                    # None: every pool, one block after the other
    assert switch.status_pools(four, "private") == "private"    # a person may ask for any one pool


def test_status_pools_for_an_agent_is_its_own(four, monkeypatch):
    from herdr_kit import switch
    as_agent(monkeypatch, "sp2")
    assert switch.status_pools(four) == "private"
    assert switch.status_pools(four, "private") == "private"


def test_status_pools_of_a_single_pool_is_the_one(home, write_config, monkeypatch):
    from herdr_kit import switch
    write_config(ONE_POOL.format(home=home))
    one = config.load(check_paths=False)
    assert switch.status_pools(one) == "default"                # a person on one pool: that pool, not "every pool"
    as_agent(monkeypatch, "sw")
    assert switch.status_pools(one) == "default"


def test_status_pools_with_an_explicit_pool_of_another_pool_is_refused_for_an_agent(four, monkeypatch, capsys):
    from herdr_kit import switch
    as_agent(monkeypatch, "sw")
    with pytest.raises(SystemExit) as e:
        switch.status_pools(four, "private")
    assert e.value.code == 3 and "pools are walls" in capsys.readouterr().err


@pytest.fixture
def switching(four, monkeypatch):
    """The switch's world: all four sessions run with agents, every profile at 50% (fresh); `started` records handoffs."""
    from herdr_kit import switch
    now = time.time()
    snap = {"at": now - 60, "seven_day_pct": 50, "seven_day_resets_at": str(now + 86400)}
    monkeypatch.setattr(switch.usage, "read", lambda prof: dict(snap))
    monkeypatch.setattr(switch, "running_sessions", lambda cfg: {"sw": True, "sp": True})
    monkeypatch.setattr(switch, "handoff_running", lambda: False)
    started = []
    monkeypatch.setattr(switch, "start_handoff", lambda cfg, src, dst: started.append((src, dst)) or True)
    return started


def switch_states(home):
    from herdr_kit import switch
    return {p: switch.state_path(p).exists() for p in ("default", "work", "private")}


def test_switch_target_by_an_agent_is_its_pools_and_nobody_elses(four, switching, monkeypatch, capsys, home):
    from herdr_kit import switch
    as_agent(monkeypatch, "sw")
    assert run(["switch", "target", "sw2"], capsys)[0] == 0
    assert switch.load_state("work")["override"]["target"] == "sw2"
    assert switch_states(home) == {"default": False, "work": True, "private": False}
    assert (config.state_dir() / "pools" / "work" / "switch" / "state.json").exists()
    code, out, err = run(["switch", "target", "sp2"], capsys)     # sp2 is not a session of its pool
    assert code == 1 and out == "" and switch_states(home) == {"default": False, "work": True, "private": False}


def test_switch_on_off_target_now_by_an_agent_naming_another_pool_exit_3(four, switching, monkeypatch, capsys, home):
    as_agent(monkeypatch, "sw")
    for argv in (["on"], ["off"], ["target", "sp2"], ["now"]):
        code, out, err = run(["switch", *argv, "--pool", "private"], capsys)
        assert code == 3 and out == "" and "pools are walls" in err, argv
    assert switch_states(home) == {"default": False, "work": False, "private": False} and switching == []


def test_switch_now_by_an_agent_moves_its_pool_only(four, switching, monkeypatch, capsys, home):
    as_agent(monkeypatch, "sp")
    assert run(["switch", "now"], capsys)[0] == 0
    assert switching == [("sp", "sp2")]                           # the recorder never sees a session of `work`
    assert switch_states(home) == {"default": False, "work": False, "private": True}


def test_a_human_must_name_the_pool_for_on_off_target_now_and_may_skip_it_for_status(four, switching, capsys, home):
    for argv in (["on"], ["off"], ["target", "sw2"], ["now"]):
        with pytest.raises(SystemExit) as e:                    # exit 1, the text on stderr (SystemExit carries it)
            cli.main(["switch", *argv])
        assert "more than one pool has sessions (work, private)" in str(e.value) and "--pool" in str(e.value), argv
    assert switching == [] and switch_states(home) == {"default": False, "work": False, "private": False}
    assert run(["switch", "status"], capsys)[0] == 0
    assert run(["switch", "now", "--pool", "work"], capsys)[0] == 0 and switching == [("sw", "sw2")]


def reload_config(write_config, text):
    write_config(text)
    config._POOL_CONFIG.clear()


@pytest.mark.parametrize("text", ['[[pool]]\nname = "x"\n[[session]]\nname = "sw"\nbad bad\n',
                                  '[[pool]]\nname = "x"\n[[session]]\nname = "sw"\nprofile = "nope"\n'])
def test_session_pool_refuses_when_a_config_naming_pools_does_not_load(home, write_config, text):
    reload_config(write_config, text)
    with pytest.raises(inbox.Refused):
        config.session_pool("sw")                                # not a guess: nothing is read from `default`
    with pytest.raises(inbox.Refused):
        inbox.box("sw", "wanda")


@pytest.mark.parametrize("text", ['[[session]]\nname = "sw"\nbad bad\n',
                                  '[[profile]]\nname = "w"\n[[session]]\nname = "sw"\nprofile = "nope"\n'])
def test_session_pool_is_default_when_a_config_naming_no_pools_does_not_load(home, write_config, text):
    reload_config(write_config, text)
    assert config.session_pool("sw") == config.DEFAULT_POOL
    assert inbox.box("sw", "wanda") == inbox.root() / "sw" / "wanda"


def test_session_pool_is_default_for_a_session_not_in_a_good_config(home, write_config):
    reload_config(write_config, ONE_POOL.format(home=home))
    assert config.session_pool("ghost") == config.DEFAULT_POOL
    reload_config(write_config, FOUR.format(home=home))
    assert config.session_pool("sp2") == "private"
    # the code answers `default` for a stranger also on several pools: its mailbox is in the old place, and the callers
    # that act for a person refuse an unknown agent before they ask (`pools.unknown_refusal`)
    assert config.session_pool("ghost") == config.DEFAULT_POOL
    assert inbox.box("ghost", "x") == inbox.root() / "ghost" / "x"


def test_a_send_to_a_session_the_config_does_not_know_is_refused_and_writes_no_file(four, monkeypatch, capsys, fake_herdr):
    """`inbox.box` answers `default` for an unknown session; what makes that safe is that `send` refuses the recipient
    before anything is written (`pools.crossing`: unknown pool on a multi-pool config)."""
    fake_herdr.set({"sessions": {n: {"running": True, "workspaces": [], "agents": [{"name": "wanda", "pane_id": "p1"}]}
                                 for n in ("sw", "ghost")}})
    as_agent(monkeypatch, "sw")
    monkeypatch.setenv("HERDR_PANE_ID", "p1")
    roots = lambda: [p for r in (inbox.root(), *sorted((config.state_dir() / "pools").glob("*/inbox")))   # noqa: E731
                     if r.exists() for p in r.rglob("*")]
    with pytest.raises(inbox.Refused, match=r"that session is not in pool work \(sw\)"):      # an agent: its own pool only
        inbox.send("ghost/wanda", "hi")
    assert roots() == []
    code, out, err = run(["inbox", "send", "ghost/wanda", "hi"], capsys)
    assert code == 3 and out == "" and "that session is not in pool work (sw)" in err and "ghost" not in err
    assert roots() == []
    monkeypatch.delenv("HERDR_ENV")                                   # from a plain terminal naming a sender of the config
    with pytest.raises(inbox.Refused, match="unknown pool for ghost"):
        inbox.send("ghost/wanda", "hi", as_="sw/wanda")
    assert roots() == []


def test_a_send_to_another_pool_by_an_agent_writes_no_file_and_exits_3(four, monkeypatch, capsys, fake_herdr, home):
    fake_herdr.set({"sessions": {n: {"running": True, "workspaces": [], "agents": [
        {"name": "wanda" if n.startswith("sw") else "pia", "pane_id": "p1"}]} for n in ("sw", "sw2", "sp", "sp2")}})
    as_agent(monkeypatch, "sw")
    monkeypatch.setenv("HERDR_PANE_ID", "p1")
    with pytest.raises(inbox.Refused):
        inbox.send("sp/pia", "hello")
    code, out, err = run(["inbox", "send", "sp/pia", "hello"], capsys)
    assert code == 3 and out == "" and "pool work" in err and "private" not in err and "sp" not in err
    roots = [inbox.root(), *sorted((config.state_dir() / "pools").glob("*/inbox"))]
    assert [p for r in roots if r.exists() for p in r.rglob("*")] == []


def test_a_human_without_as_on_several_pools_is_refused_with_the_as_message(four, capsys, fake_herdr):
    fake_herdr.set({"sessions": {"sw": {"running": True, "workspaces": [], "agents": [{"name": "wanda", "pane_id": "p1"}]}}})
    code, out, err = run(["inbox", "send", "sw/wanda", "--from", "operator", "hi"], capsys)
    assert code == 3 and "--as <session>/<agent>" in err



# --- Task 20 (routed from the reviews): the compact wall, the follow loop, msg-policy, idle watch ------------------------

SEES = TWO_POOLS.replace('[[pool]]\nname = "work"', '[[pool]]\nname = "work"\nsees = ["private"]')


def test_compact_reset_by_an_agent_does_not_widen_with_sees(home, write_config, monkeypatch, capsys):
    """`sees` widens what an agent may read, never what it may act on: reset stays inside the agent's own pool."""
    write_config(SEES.format(home=home))
    seed_state(("sw/p1", "Wanda"), ("sp/p2", "Pia"))
    as_agent(monkeypatch, "sw")
    code, out, err = run(["compact", "reset", "all"], capsys)
    assert (code, out.strip()) == (0, "reset 1 agent(s)")
    assert {k: bool(e.get("failed")) for k, e in compact.read_state().items()} == {"sw/p1": False, "sp/p2": True}
    code, out, err = run(["compact", "log"], capsys)               # the same config does let it read the other pool's log
    assert code == 0 and "hidden" not in out


def raw_log(*lines):
    with open(compact.log_path(), "a") as f:
        f.writelines(line + "\n" for line in lines)


def test_compact_log_shows_an_agent_no_line_that_is_not_json(logged, monkeypatch, capsys):
    raw_log("this is not json but names Pia of the private pool", '{"torn": ')
    as_agent(monkeypatch, "sw")
    code, out, err = run(["compact", "log"], capsys)
    assert code == 0 and "not json" not in out and "torn" not in out and "Pia" not in out
    assert out.splitlines()[-1] == "4 log lines of another pool hidden"       # sp's two lines and the two broken ones
    monkeypatch.delenv("HERDR_ENV")
    assert "not json" in run(["compact", "log"], capsys)[1]                  # a person still reads everything


def test_a_daemon_line_with_an_explicit_null_pool_is_not_a_line_that_names_nobody(logged, monkeypatch, capsys):
    """An old line carries no `pool` field and no session: the daemon's, shown to every agent. A line that says
    `"pool": null` was written by code that did not know the pool: it is hidden from an agent (fail closed)."""
    compact.log({"at": now(), "action": "halted", "reason": "pool unknown to the writer", "pool": None})
    as_agent(monkeypatch, "sw")
    out = run(["compact", "log"], capsys)[1]
    assert "HALT file" in out and "pool unknown to the writer" not in out
    assert out.splitlines()[-1] == "3 log lines of another pool hidden"


def test_compact_log_follow_through_the_command_filters_too(logged, monkeypatch, capsys):
    as_agent(monkeypatch, "sw")
    polls = []

    def sleep(_):
        if polls:
            raise KeyboardInterrupt
        polls.append(1)
        compact.log(entry("sp", "Pia", "deferred", reason="private-pool line appended while following"))
        raw_log("a line that is not json, appended while following")
        compact.log(entry("sw", "Wanda", "deferred", reason="own pool, appended while following"))
    monkeypatch.setattr(compact.time, "sleep", sleep)
    code, out, err = run(["compact", "log", "-f"], capsys)               # the command: its wall, not a hand-built keep
    assert code == 0 and err == ""
    assert "own pool, appended" in out and "private-pool" not in out and "Pia" not in out and "not json" not in out
    monkeypatch.delenv("HERDR_ENV")
    polls.clear()
    out = run(["compact", "log", "-f"], capsys)[1]
    assert "private-pool line appended" in out and "own pool, appended" in out


def test_msg_policy_report_samples_and_follow_ups_are_counted_inside_the_pool(two, monkeypatch, capsys):
    """Wanda (work) wrote to Pia, and Pia (private) wrote right back: an agent of work sees neither Pia's reply nor the
    sample text of a send of the private pool; a person sees both."""
    write_msg_lines(two, [msg_line("Wanda", "Pia", "work", minutes=60, sample="work sample text"),
                          msg_line("Pia", "Wanda", "private", minutes=58, sample="private sample text"),
                          msg_line("Pia", "Pia2", "private", minutes=50, sample="second private sample")])
    as_agent(monkeypatch, "sw")
    data = json.loads(run(["msg-policy", "report", "--json"], capsys)[1])
    assert data["samples"] == ["work sample text"] and data["followed_within_10m"] == {} and data["hidden"] == 2
    out = run(["msg-policy", "report"], capsys)[1]
    assert "work sample text" in out and "private sample" not in out
    monkeypatch.delenv("HERDR_ENV")
    data = json.loads(run(["msg-policy", "report", "--json"], capsys)[1])
    assert data["samples"] == ["work sample text", "private sample text", "second private sample"]
    assert data["followed_within_10m"] == {"Wanda": 1}


def test_switch_status_rows_of_other_pools_never_move_the_decision(four, monkeypatch, capsys):
    """The other pool has the best target (sp2 at 0%) and a session at its limit (sp at 99%): a person sees those rows,
    `dropped: other pool`, and neither the trigger nor the next target of a pool ever comes from the other pool."""
    from herdr_kit import switch
    t = time.time()
    shot = lambda pct: {"at": t - 60, "seven_day_pct": pct, "seven_day_resets_at": str(t + 86400)}      # noqa: E731
    snaps = {"claude_w": shot(40), "claude_w2": shot(60), "claude_p": shot(99), "claude_p2": shot(0)}
    monkeypatch.setattr(switch.usage, "read", lambda prof: snaps.get(prof))
    monkeypatch.setattr(switch, "running_sessions", lambda cfg: {"sw": True, "sp": True})
    monkeypatch.setattr(switch, "handoff_running", lambda: False)
    doc = json.loads(run(["switch", "status", "--json"], capsys)[1])
    work, private = doc["work"]["decision"], doc["private"]["decision"]
    assert work["trigger"] is None and work["next"] == "sw2" and work["target"] is None      # sp2 (0%) is never chosen
    assert private["trigger"]["session"] == "sp" and private["target"] == "sp2" == private["next"]
    assert [(c["session"], c["dropped"]) for c in work["candidates"] if c["dropped"]] == [
        ("sp", "other pool"), ("sp2", "other pool")]
    assert [c["session"] for c in private["candidates"] if c["dropped"] == "other pool"] == ["sw", "sw2"]
    as_agent(monkeypatch, "sw")                                  # an agent of work: its own decision, the same one
    own = json.loads(run(["switch", "status", "--json"], capsys)[1])["decision"]
    assert [own[k] for k in ("trigger", "target", "next", "via", "blocked")] == [
        work[k] for k in ("trigger", "target", "next", "via", "blocked")]
    assert [c["session"] for c in own["candidates"]] == ["sw2"] == [c["session"] for c in work["candidates"]
                                                                    if not c["dropped"]]       # sw is the source
    as_agent(monkeypatch, "sp")
    own = json.loads(run(["switch", "status", "--json"], capsys)[1])["decision"]
    assert own["trigger"] == private["trigger"] and own["target"] == "sp2"


def test_map_profile_row_names_a_visible_pool_for_a_config_dir_shared_by_two_pools(two, monkeypatch):
    """A config dir that sessions of two pools run under is shown to an agent of either pool (the row is visible when any of
    its pools is) and its `pool` is the first pool the caller sees, never a hidden one (as the project rows do)."""
    from herdr_kit import map as setup_map
    cfg = config.load(check_paths=False)
    shared = str(two / ".claude_w")
    monkeypatch.setattr(setup_map, "_dir_pools", lambda c: {shared: ["private", "work"]})   # first in config order: private
    monkeypatch.setattr(setup_map.spend, "config_dirs", lambda c: [shared])
    as_agent(monkeypatch, "sw")
    rows, hidden = setup_map._profiles(cfg, pools.caller(cfg))
    assert [(r["dir"], r["pool"]) for r in rows] == [(shared, "work")] and hidden == 0
    as_agent(monkeypatch, "sp")
    assert setup_map._profiles(cfg, pools.caller(cfg))[0][0]["pool"] == "private"
    monkeypatch.delenv("HERDR_ENV")
    assert setup_map._profiles(cfg, pools.caller(cfg))[0][0]["pool"] == "private"       # a person: the first one


def test_unknown_refusal_names_both_causes_and_a_missing_socket_gets_it(two, tmp_path, monkeypatch, capsys):
    """A pane whose Herdr socket file is gone (a server restart) is as unknown as one of no configured session: the text
    says so, since "not a configured session" would send the person to the config for nothing."""
    sock = tmp_path / "sessions" / "sw" / "herdr.sock"                       # a configured session, its socket missing
    as_agent(monkeypatch, "sw")
    monkeypatch.setenv("HERDR_SOCKET_PATH", str(sock))
    code, out, err = run(["watch", "status"], capsys)
    assert code == 3 and out == ""
    assert err.strip() == ("hk watch status: unknown pool for sw (session not in the config, or its Herdr socket is "
                           "missing or is not a Unix socket); with more than one pool an agent needs a configured profile "
                           "(profile.pool)")
