# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

import pytest

from herdr_kit import config


def load(write_config, body):
    write_config("version = 2\n" + body)
    return config.load(check_paths=False).msg_policy


def test_msg_policy_defaults_are_log_and_generic(home, write_config):
    mp = load(write_config, "")
    assert mp == {"mode": "log", "enforce_senders": [], "kinds": {}, "unlimited": [], "ack_words": [],
                  "rule_replies": [], "ack_max_chars": 80, "sample_text": False}


def test_msg_policy_setup_values_load(home, write_config):
    mp = load(write_config, '[msg_policy]\nmode = "off"\nunlimited = ["alice"]\nack_words = ["przyjęte"]\n'
                            'rule_replies = ["^accepted \\\\S+"]\nkinds = { HANDOFF = "a shift change" }\n')
    assert mp["mode"] == "off" and mp["unlimited"] == ["alice"] and mp["ack_words"] == ["przyjęte"]
    assert mp["rule_replies"] == ["^accepted \\S+"] and mp["kinds"] == {"HANDOFF": "a shift change"}


def error(write_config, body):
    write_config("version = 2\n" + body)
    with pytest.raises(config.ConfigError) as e:
        config.load(check_paths=False)
    return str(e.value)


def test_msg_policy_enforce_is_refused_in_this_release(home, write_config):
    assert 'msg_policy.mode: "enforce" comes in a later release' in error(write_config, '[msg_policy]\nmode = "enforce"\n')


def test_msg_policy_unknown_key_is_an_error(home, write_config):
    assert "[msg_policy]: unknown key(s) bogus" in error(write_config, "[msg_policy]\nbogus = 1\n")


@pytest.mark.parametrize("value", ["0", '"80"', "-5"])
def test_msg_policy_ack_max_chars_must_be_a_positive_int(home, write_config, value):
    assert "msg_policy.ack_max_chars: use a whole number, 1 or more" in error(write_config, f"[msg_policy]\nack_max_chars = {value}\n")


def test_msg_policy_bad_rule_reply_regex_is_an_error(home, write_config):
    assert "msg_policy.rule_replies" in error(write_config, '[msg_policy]\nrule_replies = ["(unclosed"]\n')


@pytest.mark.parametrize("key, value", [("unlimited", '"alice"'), ("ack_words", "[1]"), ("enforce_senders", '[""]')])
def test_msg_policy_lists_of_names(home, write_config, key, value):
    assert f"msg_policy.{key}: use a list of non-empty strings" in error(write_config, f"[msg_policy]\n{key} = {value}\n")


def test_msg_policy_kinds_is_a_table_of_upper_case_names(home, write_config):
    assert "msg_policy.kinds" in error(write_config, '[msg_policy]\nkinds = { handoff = "x" }\n')


def test_msg_policy_sample_text_is_a_bool(home, write_config):
    assert load(write_config, "[msg_policy]\nsample_text = true\n")["sample_text"] is True
    assert "msg_policy.sample_text: use true or false" in error(write_config, '[msg_policy]\nsample_text = "yes"\n')


# --- rules (pure functions) ---------------------------------------------------------------------------------------

from herdr_kit import msgpolicy  # noqa: E402


def pol(**kw):
    return {**config.msg_policy_defaults(), **kw}


@pytest.mark.parametrize("text, kind", [
    ("[wake:VERDICT] no veto #208 72fdb1c", "VERDICT"),
    ("[18:02] [wake:review] #209", "REQUEST"),
    ("Alice → Bob [18:02]: [wake:SLOT] PV #2651 GO", "SLOT"),
    ("  [wake:unblock] #247 END", "UNBLOCK"),
    ("[wake:LATER] x", None),
    ("wake:REQUEST x", None),
    ("please [wake:REQUEST] later in the text", None),
])
def test_marker(text, kind):
    assert msgpolicy.marker(text, pol()) == kind


def test_marker_knows_a_setup_kind():
    assert msgpolicy.marker("[wake:HANDOFF] shift", pol(kinds={"HANDOFF": "a shift change"})) == "HANDOFF"


def test_is_ack_english_by_default_and_setup_words_from_config():
    assert msgpolicy.is_ack("thanks", pol()) and msgpolicy.is_ack("[18:02] OK", pol())
    assert not msgpolicy.is_ack("przyjęte", pol())
    p = pol(ack_words=["przyjęte", "dzięki"])
    assert msgpolicy.is_ack("[18:02] przyjęte", p) and msgpolicy.is_ack("OK, dzięki", p)


@pytest.mark.parametrize("text", ["przyjęte #2654 a1b2c3d", "przyjęte, ale czy slot jest otwarty?", "[wake:ANSWER] ok",
                                  "przyjęte " + "x" * 90, "ok, see https://example.org/x", "noted ABC-12"])
def test_is_not_ack(text):
    assert not msgpolicy.is_ack(text, pol(ack_words=["przyjęte"]))


@pytest.mark.parametrize("to, cross", [("main", False), ("a6eb3cd973c3175ea", False), ("Bob [31ff45]", True), ("bob", True)])
def test_cross_session(to, cross):
    assert msgpolicy.cross_session(to) is cross


def test_would():
    p = pol(unlimited=["alice"], rule_replies=[r"^accepted \S+"])
    assert msgpolicy.would(p, "alice", "bob", "x") == "exempt"
    assert msgpolicy.would(p, "bob", "main", "x") == "exempt"
    assert msgpolicy.would(p, "bob", "carol", "[wake:RESULT] #222 merged") == "wake"
    assert msgpolicy.would(p, "bob", "carol", "accepted T-1") == "wake"
    assert msgpolicy.would(p, "bob", "carol", "ok") == "refuse-ack"
    assert msgpolicy.would(p, "bob", "carol", "#222 merged 5cf1a2b") == "refuse-unmarked"
    assert msgpolicy.would(p, "Alice", "bob", "x") == "exempt"


def test_guess_returns_an_allowed_label():
    allowed = set(msgpolicy.KINDS) | {"ack", "status", "other"}
    for text in ("BLOCKED: no token", "PASS #208", "please review #209", "still running", "x"):
        assert msgpolicy.guess(text, pol()) in allowed
    assert msgpolicy.guess("thanks", pol()) == "ack"


# --- hook ---------------------------------------------------------------------------------------------------------

import io  # noqa: E402
import json  # noqa: E402

from herdr_kit import inbox  # noqa: E402

TOKEN = "ghp_" + "a1B2" * 9
AGENTS = [{"name": "alice", "pane_id": "p1", "agent_session": {"kind": "id", "value": "S-A"}},
          {"name": "bob", "pane_id": "p2", "agent_session": {"kind": "id", "value": "S-B"}}]


def send(to="bob", message="#222 merged 5cf1a2b", tool="SendMessage"):
    return json.dumps({"tool_name": tool, "session_id": "s-1", "tool_input": {"to": to, "message": message}})


def logged(home):
    files = sorted((config.state_dir() / "msg-policy").glob("log-*.jsonl"))
    return [json.loads(x) for f in files for x in f.read_text().splitlines()]


@pytest.fixture
def as_alice(monkeypatch):
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setattr(inbox, "session_agents", lambda timeout=30: ("s1", "p1", AGENTS))


def test_hook_off_mode_writes_nothing(home, write_config, as_alice, capsys):
    write_config('version = 2\n[msg_policy]\nmode = "off"\n')
    assert msgpolicy.hook(io.StringIO(send())) == 0
    assert logged(home) == [] and capsys.readouterr().out == ""


def test_hook_logs_a_marked_send(home, as_alice, capsys):
    assert msgpolicy.hook(io.StringIO(send(message="[18:02] [wake:VERDICT] no veto #208 72fdb1c"))) == 0
    (line,) = logged(home)
    assert line["sender"] == "alice" and line["to"] == "bob" and line["marker"] == "VERDICT" and line["would"] == "wake"
    assert line["cross"] is True and line["length"] == len("[18:02] [wake:VERDICT] no veto #208 72fdb1c")
    assert "sample" not in line and capsys.readouterr().out == ""


def test_hook_never_logs_text_unless_sample_text_is_on(home, write_config, as_alice):
    msg = f"deploy done, token {TOKEN} #222"
    msgpolicy.hook(io.StringIO(send(message=msg)))
    assert TOKEN not in json.dumps(logged(home)) and "sample" not in logged(home)[0]
    write_config('version = 2\n[msg_policy]\nsample_text = true\n')
    msgpolicy.hook(io.StringIO(send(message=msg)))
    line = logged(home)[-1]
    assert line["would"] == "refuse-unmarked" and TOKEN not in json.dumps(line) and len(line["sample"]) <= 100


def test_hook_ignores_other_tools(home, as_alice):
    assert msgpolicy.hook(io.StringIO(send(tool="Agent"))) == 0 and logged(home) == []


def test_hook_outside_herdr_logs_without_sender(home, monkeypatch):
    monkeypatch.delenv("HERDR_ENV", raising=False)
    msgpolicy.hook(io.StringIO(send()))
    assert logged(home)[0]["sender"] is None


def test_hook_with_a_broken_config_exits_0_and_logs_nothing(home, write_config, as_alice, capsys):
    write_config('version = 2\n[msg_policy]\nmode = "enforce"\n')
    assert msgpolicy.hook(io.StringIO(send())) == 0
    cap = capsys.readouterr()
    assert cap.out == "" and cap.err.startswith("hk msg-policy hook:") and logged(home) == []


def test_hook_survives_garbage_input(home, as_alice, capsys):
    assert msgpolicy.hook(io.StringIO("not json")) == 0
    assert msgpolicy.hook(io.StringIO(json.dumps({"tool_name": "SendMessage", "tool_input": "x"}))) == 0
    assert capsys.readouterr().out == ""


def test_minimal_setup_logs_without_any_role(home, write_config, as_alice):
    write_config('version = 2\n[[session]]\nname = "s1"\n[[project]]\nname = "p"\npath = "/"\nagents = ["alice", "bob"]\n')
    msgpolicy.hook(io.StringIO(send(to="bob", message="ok")))
    (line,) = logged(home)
    assert line["would"] == "refuse-ack" and line["guess"] == "ack"


def test_hook_command_never_blocks():
    assert msgpolicy.hook_command("hk") == "hk msg-policy hook || true"


# --- report -------------------------------------------------------------------------------------------------------

import os  # noqa: E402
from datetime import UTC, datetime, timedelta  # noqa: E402

NOW = datetime(2026, 11, 1, 12, 0, tzinfo=UTC)


def put(sender, to, would, at, marker=None, ack=False):
    msgpolicy.log({"sender": sender, "to": to, "cross": True, "length": 10, "marker": marker, "guess": "other",
                   "ack": ack, "would": would, "mode": "log"}, now=at)


def rep(home, capsys, days=2):
    assert msgpolicy.report(days, as_json=True, now=NOW) == 0
    return json.loads(capsys.readouterr().out)


def test_report_counts_by_sender_and_pair_and_marked_share(home, capsys):
    put("alice", "bob", "wake", NOW - timedelta(hours=1), marker="REQUEST")
    put("alice", "bob", "refuse-unmarked", NOW - timedelta(hours=2))
    put("alice", "carol", "refuse-ack", NOW - timedelta(hours=3), ack=True)
    put("bob", "alice", "exempt", NOW - timedelta(days=3))          # outside 2 days
    r = rep(home, capsys)
    assert r["sends"] == 3 and r["by_sender"]["alice"]["sends"] == 3
    assert r["by_sender"]["alice"]["marked"] == 1 and r["by_sender"]["alice"]["would_refuse"] == 2
    assert r["by_sender"]["alice"]["ack"] == 1 and r["pairs"][0] == ["alice", "bob", 2]


def test_report_followed_within_10m_counts_an_unmarked_send_whose_recipient_sent_soon_after(home, capsys):
    put("alice", "bob", "refuse-unmarked", NOW - timedelta(minutes=30))
    put("bob", "alice", "wake", NOW - timedelta(minutes=25), marker="ANSWER")    # 5 min later: followed
    put("alice", "carol", "refuse-unmarked", NOW - timedelta(minutes=60))      # carol never sends
    assert rep(home, capsys)["followed_within_10m"] == {"alice": 1}


def test_report_reads_two_month_files(home, capsys):
    put("alice", "bob", "wake", datetime(2026, 10, 31, 23, 0, tzinfo=UTC), marker="REQUEST")
    put("alice", "bob", "wake", datetime(2026, 11, 1, 1, 0, tzinfo=UTC), marker="REQUEST")
    assert rep(home, capsys)["sends"] == 2


def message(box, name, at, read_at=None):
    d = box / "read" if read_at else box
    d.mkdir(parents=True, exist_ok=True)
    f = d / f"{name}.json"
    f.write_text(json.dumps({"id": name, "at": at.isoformat(), "from": "x", "body": "b"}))
    if read_at:
        os.utime(f, (read_at.timestamp(), read_at.timestamp()))
    return f


def test_report_inbox_age_marks_unread_entries_over_60_min(home, capsys):
    box = inbox.box("s1", "bob")
    message(box, "1", NOW - timedelta(minutes=90))
    message(box, "2", NOW - timedelta(minutes=10))
    (box / "junk.json").write_text("{not json")
    age = rep(home, capsys)["inbox_age"]["s1/bob"]
    assert age["unread"] == 2 and age["oldest_minutes"] == 90 and age["risk"] is True


def test_report_inbox_read_age_per_recipient(home, capsys):
    box = inbox.box("s1", "bob")
    message(box, "1", NOW - timedelta(minutes=50), read_at=NOW - timedelta(minutes=20))   # waited 30
    message(box, "2", NOW - timedelta(minutes=40), read_at=NOW - timedelta(minutes=30))   # waited 10
    assert rep(home, capsys)["inbox_read_age"]["s1/bob"] == {"read": 2, "median_minutes": 20, "max_minutes": 30}


def test_claim_stamps_the_read_time(home):
    box = inbox.box("s1", "bob")
    f = message(box, "1", NOW - timedelta(days=2))
    os.utime(f, (0, 0))
    assert inbox.claim(f)
    assert abs((box / "read" / "1.json").stat().st_mtime - datetime.now().timestamp()) < 60


def test_report_text_runs(home, capsys):
    put("alice", "bob", "refuse-unmarked", NOW - timedelta(hours=1))
    assert msgpolicy.report(2, now=NOW) == 0
    assert "alice" in capsys.readouterr().out


# --- review fixes -------------------------------------------------------------------------------------------------

def test_unknown_sender_and_non_text_message_are_exempt(home, monkeypatch):
    assert msgpolicy.would(pol(), None, "bob", "#222 merged") == "exempt"
    monkeypatch.delenv("HERDR_ENV", raising=False)
    msgpolicy.hook(io.StringIO(json.dumps({"tool_name": "SendMessage", "tool_input": {"to": "bob", "message": {"a": 1}}})))
    assert logged(home)[0]["would"] == "exempt" and logged(home)[0]["length"] == 0


def test_no_sender_lookup_for_a_send_inside_the_session(home, monkeypatch):
    monkeypatch.setenv("HERDR_ENV", "1")
    called = []
    monkeypatch.setattr(inbox, "session_agents", lambda timeout=30: called.append(1) or ("s1", "p1", AGENTS))
    msgpolicy.hook(io.StringIO(send(to="main")))
    assert called == [] and logged(home)[0]["would"] == "exempt"


def test_the_log_caps_to_and_is_private(home, as_alice):
    msgpolicy.hook(io.StringIO(send(to="b" * 500 + "\u2028x")))
    line = logged(home)[0]
    assert len(line["to"]) <= msgpolicy.TO_CHARS
    f = next((config.state_dir() / "msg-policy").glob("log-*.jsonl"))
    assert f.stat().st_mode & 0o777 == 0o600 and f.parent.stat().st_mode & 0o777 == 0o700
    assert "\u2028" not in f.read_text(encoding="utf-8").replace("\\u2028", "")


def test_report_labels_and_cleans_agent_text(home, capsys):
    put("alice", "bob\x1b[31m" + "[" * 3000, "refuse-unmarked", NOW - timedelta(hours=1))
    msgpolicy.log({"sender": 7, "to": None, "would": 3}, now=NOW - timedelta(hours=1))   # a malformed line
    assert msgpolicy.report(2, now=NOW) == 0
    out = capsys.readouterr().out
    assert "\x1b" not in out and "untrusted data" in out


def test_report_is_fast_on_many_sends(home, capsys):
    import time
    for i in range(3000):
        put(f"a{i % 30}", f"a{(i + 1) % 30}", "refuse-unmarked", NOW - timedelta(seconds=10 * i))
    t = time.time()
    rep(home, capsys)
    assert time.time() - t < 5


def claude_session(root, pid, session_id, sock=None):
    d = root / "sessions"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{pid}.json").write_text(json.dumps({"pid": pid, "sessionId": session_id,
                                               "messagingSocketPath": sock or f"/tmp/cc-socks/{pid}.sock"}))


def test_hook_names_the_agent_behind_a_uds_address(home, as_alice, monkeypatch, tmp_path):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / ".claude_x"))
    claude_session(tmp_path / ".claude_x", 4242, "S-B")
    msgpolicy.hook(io.StringIO(send(to="uds:/tmp/cc-socks/4242.sock")))
    (line,) = logged(home)
    assert line["to"] == "uds:/tmp/cc-socks/4242.sock" and line["to_agent"] == "bob"


def test_hook_reads_claude_sessions_from_the_default_config_dir(home, as_alice, monkeypatch, tmp_path):
    monkeypatch.delenv("CLAUDE_CONFIG_DIR", raising=False)
    claude_session(tmp_path / ".claude", 4242, "S-B")
    msgpolicy.hook(io.StringIO(send(to="uds:/tmp/cc-socks/4242.sock")))
    assert logged(home)[0]["to_agent"] == "bob"


@pytest.mark.parametrize("pid, sid, sock", [
    (4243, "S-B", None),                          # no session file for the address
    (4242, "S-B", "/tmp/cc-socks/other.sock"),    # the file names another socket: the pid was reused
    (4242, "S-X", None),                          # a session outside this Herdr session
])
def test_hook_leaves_an_unresolved_uds_address_unnamed(home, as_alice, monkeypatch, tmp_path, pid, sid, sock):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / ".claude_x"))
    claude_session(tmp_path / ".claude_x", pid, sid, sock)
    msgpolicy.hook(io.StringIO(send(to="uds:/tmp/cc-socks/4242.sock")))
    assert logged(home)[0]["to_agent"] is None


def test_uds_agent_ignores_a_broken_session_file(home, tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / ".claude_x"))
    (tmp_path / ".claude_x" / "sessions").mkdir(parents=True)
    (tmp_path / ".claude_x" / "sessions" / "4242.json").write_text("[1, 2")
    assert msgpolicy.uds_agent("uds:/tmp/cc-socks/4242.sock", AGENTS) is None
    assert msgpolicy.uds_agent("uds:/tmp/cc-socks/../x.sock", AGENTS) is None
    assert msgpolicy.uds_agent("bob", AGENTS) is None


def test_report_uses_the_named_agent_of_a_uds_address(home, capsys):
    msgpolicy.log({"sender": "alice", "to": "uds:/tmp/cc-socks/4242.sock", "to_agent": "bob", "cross": True,
                   "would": "refuse-unmarked"}, now=NOW - timedelta(minutes=30))
    put("bob", "alice", "wake", NOW - timedelta(minutes=25), marker="ANSWER")
    r = rep(home, capsys)
    assert r["followed_within_10m"] == {"alice": 1} and ["alice", "bob", 1] in r["pairs"]


def test_hook_logs_its_own_time_and_the_report_gives_p95(home, as_alice, capsys):
    msgpolicy.hook(io.StringIO(send()))
    ms = logged(home)[0]["ms"]
    assert isinstance(ms, int) and 0 <= ms < 5000
    for f in (config.state_dir() / "msg-policy").glob("log-*.jsonl"):     # stamped with the real clock, not NOW
        f.unlink()
    for i in range(1, 101):
        msgpolicy.log({"sender": "alice", "to": "bob", "cross": True, "would": "wake", "ms": i},
                      now=NOW - timedelta(minutes=i))
    capsys.readouterr()
    t = rep(home, capsys)["hook_ms"]
    assert t == {"n": 100, "p50": 50, "p95": 95, "max": 100}
    assert msgpolicy.report(2, now=NOW) == 0
    assert "hook time over 100 sends: p50 50 ms, p95 95 ms, max 100 ms" in capsys.readouterr().out


def test_report_ignores_a_hook_time_that_is_not_an_int(home, capsys):
    for ms in ("9", True, 1.5, None, [1]):
        msgpolicy.log({"sender": "alice", "to": "bob", "cross": True, "would": "wake", "ms": ms}, now=NOW)
    assert rep(home, capsys)["hook_ms"] == {"n": 0}
    msgpolicy.report(2, now=NOW)
    assert "hook time" not in capsys.readouterr().out


def test_report_caps_and_cleans_a_hostile_to_agent(home, capsys):
    msgpolicy.log({"sender": "alice", "to": "uds:/x/1.sock", "to_agent": "b" * 500 + "\u2028\x1b[2J", "cross": True,
                   "would": "wake"}, now=NOW)
    msgpolicy.log({"sender": "alice", "to": "uds:/x/2.sock", "to_agent": {"a": 1}, "cross": True, "would": "wake"},
                  now=NOW)
    pairs = rep(home, capsys)["pairs"]
    assert all(len(b) <= msgpolicy.TO_CHARS for _, b, _ in pairs) and ["alice", "{'a': 1}", 1] in pairs
    msgpolicy.report(2, now=NOW)
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\u2028" not in out


def test_uds_agent_needs_an_agent_list_and_a_well_formed_session(home, tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / ".claude_x"))
    d = tmp_path / ".claude_x" / "sessions"
    d.mkdir(parents=True)
    to = "uds:/tmp/cc-socks/4242.sock"
    for content in ("[1]", json.dumps({"messagingSocketPath": "/tmp/cc-socks/4242.sock"})):
        (d / "4242.json").write_text(content)
        assert msgpolicy.uds_agent(to, AGENTS) is None
    claude_session(tmp_path / ".claude_x", 4242, "S-B")
    assert msgpolicy.uds_agent(to, None) is None
    assert msgpolicy.uds_agent(to, ["x", {"name": "z", "agent_session": "S-B"}]) is None
    assert msgpolicy.uds_agent("  " + to + " ", AGENTS) == "bob"


# --- snippet --------------------------------------------------------------------------------------------------------

def test_snippet_lists_every_kind_with_its_marker_and_the_inbox_for_the_rest(home):
    from herdr_kit import msgpolicy
    text = msgpolicy.snippet({"kinds": {}}, "en")
    for kind, line in msgpolicy.KINDS.items():
        assert f"- `[wake:{kind}]`: {line}" in text
    assert 'hk inbox send <agent> "<text>"' in text


def test_snippet_shows_a_setups_own_kinds_and_wording(home):
    from herdr_kit import msgpolicy
    text = msgpolicy.snippet({"kinds": {"HANDOFF": "a shift change", "ALARM": "only a leak"}}, "pl")
    assert "- `[wake:HANDOFF]`: a shift change" in text and "- `[wake:ALARM]`: only a leak" in text


def test_snippet_is_in_the_configured_language(home):
    from herdr_kit import msgpolicy
    text = msgpolicy.snippet({"kinds": {}}, "pl")
    assert "budzi" in text and "- `[wake:ANSWER]`: odpowiedź na pytanie, które zadał odbiorca" in text


def test_snippet_marker_is_the_one_the_hook_reads(home):
    from herdr_kit import msgpolicy
    for kind in msgpolicy.kinds({"kinds": {}}):
        assert msgpolicy.marker(f"[wake:{kind}] please look", {"kinds": {}})


def test_cli_prints_the_snippet_in_the_configs_language(home, write_config, capsys):
    from herdr_kit import cli
    write_config('version = 2\n[ui]\nlanguage = "pl"\n[msg_policy]\nkinds = { HANDOFF = "zmiana warty" }\n')
    assert cli.main(["msg-policy", "snippet"]) in (0, None)
    out = capsys.readouterr().out
    assert "budzi" in out and "- `[wake:HANDOFF]`: zmiana warty" in out
