# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

import json
import time
from datetime import datetime, timezone

import pytest

from herdr_kit import rollout


def plugin(cdir, version, files, manifest=None):
    root = cdir / "plugins" / "cache" / "acme" / "p" / version
    for rel, text in files.items():
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(text)
    (root / ".claude-plugin").mkdir(parents=True, exist_ok=True)
    (root / ".claude-plugin" / "plugin.json").write_text(json.dumps({"version": version, **(manifest or {})}))
    return root


BASE = {"skills/s/SKILL.md": "a", "hooks/hooks.json": "{}", "hooks/note.mjs": "console.log(1)",
        "hooks/guard.mjs": "process.exit(main())\nfunction main(){ return 2 }", "lib/util.mjs": "x"}


@pytest.mark.parametrize("change, cls", [
    ({"skills/s/SKILL.md": "b", "README.md": "new"}, "A"),
    ({"hooks/note.mjs": "console.log(2)"}, "B"),
    ({"hooks/guard.mjs": "process.exit(main())\nfunction main(){ return 2 } // rule 9"}, "C"),
    ({"lib/util.mjs": "y"}, "C"),                        # a library a blocking hook may use
    ({".mcp.json": "{}"}, "normal"),
])
def test_classify_by_impact_not_semver(tmp_path, change, cls):
    plugin(tmp_path, "1.0.0", BASE)
    plugin(tmp_path, "1.0.1", {**BASE, **change})
    assert rollout.classify(tmp_path, "p@acme", "1.0.1")["class"] == cls


def test_classify_without_a_previous_version_or_on_a_major_bump(tmp_path):
    plugin(tmp_path, "2.0.0", BASE)
    r = rollout.classify(tmp_path, "p@acme", "2.0.0")
    assert r["class"] == "C" and r["old"] is None
    plugin(tmp_path, "1.9.0", BASE)
    assert rollout.classify(tmp_path, "p@acme", "2.0.0")["class"] == "normal"
    plugin(tmp_path, "1.10.0", BASE)                      # versions compare numerically
    assert rollout.previous(tmp_path, "p@acme", "2.0.0") == "1.10.0"


def test_hook_decision():
    assert rollout.decision("", 2) == "deny"
    assert rollout.decision('{"hookSpecificOutput": {"permissionDecision": "deny"}}', 0) == "deny"
    assert rollout.decision('{"decision": "block"}', 0) == "deny"
    assert rollout.decision('{"hookSpecificOutput": {"updatedInput": {}}}', 0) == "allow"
    assert rollout.decision("not json", 0) == "allow"


def test_run_case_writes_files_and_feeds_the_payload(tmp_path):
    root = plugin(tmp_path, "1.0.0", {"hooks/g.sh": 'test -f .claude/opt.json && grep -q pkill && exit 2; exit 0'})
    case = {"hook": "hooks/g.sh", "input": {"tool_input": {"command": "pkill x"}}}
    assert rollout.run_case(root, case)[0] == "allow"                     # not opted in
    assert rollout.run_case(root, {**case, "files": {".claude/opt.json": {}}})[0] == "deny"


def test_events_count_tool_calls_and_hook_errors_since(tmp_path):
    d = tmp_path / "projects" / "-x"
    d.mkdir(parents=True)
    now = time.time()

    def at(t):
        return datetime.fromtimestamp(t).astimezone().isoformat()
    lines = [
        {"type": "assistant", "timestamp": at(now - 7200), "message": {"content": [{"type": "tool_use"}]}},
        {"type": "assistant", "timestamp": at(now - 60), "message": {"content": [{"type": "tool_use"}] * 2}},
        {"type": "assistant", "timestamp": at(now - 60), "isSidechain": True,
         "message": {"content": [{"type": "tool_use"}]}},
        {"type": "user", "timestamp": at(now - 50), "message": {"content": [
            {"type": "tool_result", "is_error": True, "content": "PreToolUse:Bash hook error: BLOCKED by g"},
            {"type": "tool_result", "is_error": True, "content": "exit 1"},
            {"type": "tool_result", "is_error": True,
             "content": "Exit code 3\nteam-b     operator tool calls  8  hook errors/blocks   0  working\n"
                        "class C, ring 01: ALARM (team-b/operator: 1 hook errors/blocks)"}]}},
    ]
    (d / "sid.jsonl").write_text("\n".join(json.dumps(e) for e in lines) + "\n")
    assert rollout.events(tmp_path, "sid", now - 3600) == (2, 1, 0)


def test_herdr_kit_refusals_are_not_a_soaked_plugins_blocks(tmp_path):
    text = "PreToolUse:Agent hook error: permissionDecision deny: hk spawn-policy: Spawn x again with model"
    assert rollout.error_owners(text, tmp_path) == {"herdr-kit"}
    assert rollout.error_owners("BLOCKED by hk agents guard: `cd` is not allowed", tmp_path) == {"herdr-kit"}


def test_events_put_other_plugins_hook_errors_aside(tmp_path):
    """2026-10-11: a soak of context-steward said ALARM for secret-leak-guard and inline-script-guard blocks. An
    error a plugin path or a hook file name ties to a plugin not under soak is counted aside; one that names
    nothing still counts, so an unknown error cannot hide."""
    d = tmp_path / "projects" / "-x"
    d.mkdir(parents=True)
    hooks = tmp_path / "plugins" / "cache" / "acme" / "agentic-roles-plugin" / "1.9.0" / "hooks"
    hooks.mkdir(parents=True)
    (hooks / "inline-script-guard.mjs").write_text("")
    now = time.time()
    at = datetime.fromtimestamp(now - 60).astimezone().isoformat()
    cache = "/cfg/plugins/cache/acme"

    def err(text):
        return {"type": "tool_result", "is_error": True, "content": text}
    line = {"type": "user", "timestamp": at, "message": {"content": [
        err(f'PreToolUse:Bash hook error: [sh "{cache}/secret-leak-guard-plugin/2.1.2/lib/launch.sh"]: BLOCKED by x'),
        err("PreToolUse:Bash hook error: inline-script-guard: `bash -c` holds a script"),
        err(f'Stop hook error: [node "{cache}/context-steward-plugin/1.3.1/bin/cli.mjs"]: failed'),
        err("PreToolUse:Bash hook error: BLOCKED by something unknown"),
        err(f'Stop hook error: [sh "{cache}/wrapper-plugin/1.0/run.sh"] at {cache}/context-steward-plugin/1.3.1/x.mjs')]}}
    (d / "sid.jsonl").write_text(json.dumps(line) + "\n")
    soaked = {"context-steward-plugin"}
    assert rollout.events(tmp_path, "sid", now - 3600, soaked) == (0, 3, 2)   # any path under soak counts
    assert rollout.events(tmp_path, "sid", now - 3600) == (0, 5, 0)          # nothing named: every error counts


def test_parse_since():
    now = datetime(2026, 10, 10, 1, 0).timestamp()
    assert datetime.fromtimestamp(rollout.parse_since("00:46", now)).strftime("%d %H:%M") == "10 00:46"
    assert datetime.fromtimestamp(rollout.parse_since("23:10", now)).strftime("%d %H:%M") == "09 23:10"
    with pytest.raises(SystemExit):
        rollout.parse_since("soon", now)


def test_parse_since_reads_an_iso_time_without_a_zone_as_local_like_hh_mm(monkeypatch):
    monkeypatch.setenv("TZ", "Europe/Warsaw")      # not UTC, or a naive time read as UTC would pass too
    time.tzset()
    try:
        utc = datetime(2026, 10, 22, 20, 29, 18, tzinfo=timezone.utc).timestamp()
        assert rollout.parse_since("2026-10-22T22:29:18") == utc
        assert rollout.parse_since("2026-10-22 22:29:18") == utc
        assert rollout.parse_since("2026-10-22T20:29:18Z") == utc
        assert rollout.parse_since("2026-10-22T22:29:18+02:00") == utc
    finally:
        monkeypatch.undo()
        time.tzset()


def test_soak_text_per_class():
    assert "synthetic exercise" in rollout.soak_text("C") and "≥30 tool calls" in rollout.soak_text("C")
    assert rollout.soak_text("A").startswith("rings 0+1 ≥15 min;")
    assert "owner" in rollout.soak_text("normal")


WRITER = 'mkdir -p "$HOME/.local/state/acme" && echo line >> "$HOME/.local/state/acme/x.ndjson"; exit 0'


def test_exercise_writes_nothing_to_the_real_home(tmp_path, home):
    """Positive control: the hook does write to $HOME/.local/state; it must land in the scratch home."""
    (home / ".config" / "acme").mkdir(parents=True)
    (home / ".config" / "acme" / "p.json").write_text('{"on": true}')
    root = plugin(tmp_path, "1.0.0", {"hooks/w.sh": WRITER + "\n"})
    scratch = tmp_path / "scratch"
    got, _ = rollout.run_case(root, {"hook": "hooks/w.sh", "input": {}, "requires": ["~/.config/acme/p.json"]},
                              "p-plugin", scratch, plugin_config_dir=str(home / ".config" / "acme"))
    assert got == "allow"
    assert (scratch / "home" / ".local" / "state" / "acme" / "x.ndjson").read_text() == "line\n"
    assert not (home / ".local" / "state" / "acme" / "x.ndjson").exists()


def test_exercise_cannot_evaluate_instead_of_a_false_pass_or_block(tmp_path, home):
    root = plugin(tmp_path, "1.0.0", {"hooks/w.sh": "exit 0\n", "hooks/loud.sh": "echo broken >&2; exit 0\n",
                                      "hooks/crash.sh": "exit 3\n"})
    missing = rollout.run_case(root, {"hook": "hooks/w.sh", "input": {}, "requires": ["~/.config/acme/p.json"]}, "p")
    assert missing == ("cannot-evaluate", "missing ~/.config/acme/p.json (not in the scratch home or work dir)")
    assert rollout.run_case(root, {"hook": "hooks/loud.sh", "input": {}}, "p")[0] == "cannot-evaluate"
    assert rollout.run_case(root, {"hook": "hooks/crash.sh", "input": {}}, "p")[0] == "error"


@pytest.mark.parametrize("change, manifest, cls", [
    ({"hooks/hooks.json": '{"PreToolUse": [{"matcher": "Write"}]}'}, None, "C"),   # an existing guard on a new matcher
    ({}, {"hooks": {"PreToolUse": []}}, "C"),                                          # plugin.json hooks key
])
def test_classify_hook_wiring_in_a_plugin_with_a_guard_is_c(tmp_path, change, manifest, cls):
    plugin(tmp_path, "1.0.0", BASE)
    plugin(tmp_path, "1.0.1", {**BASE, **change}, manifest)
    assert rollout.classify(tmp_path, "p@acme", "1.0.1")["class"] == cls


def test_classify_hook_wiring_without_a_guard_is_b(tmp_path):
    quiet = {k: v for k, v in BASE.items() if k != "hooks/guard.mjs"}
    plugin(tmp_path, "1.0.0", quiet)
    plugin(tmp_path, "1.0.1", {**quiet, "hooks/hooks.json": '{"Stop": []}'})
    assert rollout.classify(tmp_path, "p@acme", "1.0.1")["class"] == "B"


@pytest.mark.parametrize("minutes, events, alarms, want", [
    (130, 60, [], "PASS"),
    (130, 10, [], "WAIT"),
    (30, 60, [], "WAIT"),
    (24 * 60, 0, [], "INCONCLUSIVE"),            # nothing happened in 24 h: not a pass
    (24 * 60, 49, [], "INCONCLUSIVE"),
    (130, 60, ["x: 1 hook errors/blocks"], "ALARM"),
])
def test_soak_verdict_against_the_class_minimums(minutes, events, alarms, want):
    assert rollout.verdict("C", "01", minutes, events, alarms)[0] == want


def test_soak_verdict_for_class_a_and_ring_2a():
    assert rollout.verdict("A", "2a", 0, 0, [])[0] == "PASS"
    assert rollout.verdict("C", "2a", 130, 29, [])[0] == "WAIT"          # 2a needs 30 tool calls
    assert rollout.verdict("C", "2a", 119, 30, [])[0] == "WAIT"          # and 2 h
    assert rollout.verdict("C", "2a", 120, 30, [])[0] == "PASS"
    assert rollout.verdict("normal", "01", 999, 999, [])[0] == "ALARM"


def test_soak_ring_2b_closes_the_rollout_with_the_2a_minimums():
    assert rollout.verdict("C", "2b", 130, 29, [])[0] == "WAIT"          # same 30 tool calls as 2a
    assert rollout.verdict("C", "2b", 120, 30, [])[0] == "PASS"
    assert rollout.verdict("C", "2b", 120, 30, ["s/a: 1 hook errors/blocks"])[0] == "ALARM"


def test_activate_soak_accepts_ring_2b(monkeypatch, home, write_config):
    from herdr_kit import cli
    write_config('[[session]]\nname = "s1"\n')
    seen = {}
    monkeypatch.setattr(rollout, "soak", lambda cfg, since, **kw: seen.update(kw) or {"verdict": "PASS"})
    with pytest.raises(SystemExit) as e:
        cli.main(["activate", "soak", "--since", "10:00", "--class", "C", "--ring", "2b"])
    assert e.value.code == 0 and seen["ring"] == "2b"


def test_exercise_needs_a_must_block_and_a_must_pass_case(tmp_path, home, write_config, capsys):
    cdir = home / ".claude_x"
    (cdir / "plugins").mkdir(parents=True)
    write_config(f'[[session]]\nname = "s1"\nenv = {{ CLAUDE_CONFIG_DIR = "{cdir}" }}\n')
    from herdr_kit import config
    ex = home / ".config" / "herdr-kit" / "exercises"
    ex.mkdir(parents=True)
    (ex / "p.json").write_text(json.dumps([{"hook": "hooks/g.sh", "expect": "allow", "input": {}}]))
    assert rollout.exercise(config.load(), "p@acme") is False
    assert "at least one must-block" in capsys.readouterr().out


def test_missing_or_crashing_hook_is_an_error(tmp_path):
    root = plugin(tmp_path, "1.0.0", {"hooks/crash.sh": "exit 3\n"})
    assert rollout.run_case(root, {"hook": "hooks/none.sh", "input": {}}, "p")[0] == "error"
    assert rollout.run_case(root, {"hook": "hooks/crash.sh", "input": {}}, "p")[0] == "error"


@pytest.fixture
def soak_env(home, write_config, fake_herdr, monkeypatch):
    """Session s1 with agents api (pane w1:p1) and web (w1:p2) and one plugin installed 600 min ago;
    `.loaded` sets each pane's process start (None: unknown), `.install` a plugin's install time,
    `.calls(sid, minutes_ago, n)` writes tool calls to a transcript."""
    from herdr_kit import activate, config
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    cdir = home / ".claude_x"
    (cdir / "projects" / "-p").mkdir(parents=True)
    write_config(f'[[session]]\nname = "s1"\nenv = {{ CLAUDE_CONFIG_DIR = "{cdir}" }}\n')
    fake_herdr.set({"sessions": {"s1": {"running": True, "workspaces": [], "agents": [
        {"name": "api", "agent": "claude", "pane_id": "w1:p1", "agent_status": "idle",
         "agent_session": {"value": "sid-api"}},
        {"name": "web", "agent": "claude", "pane_id": "w1:p2", "agent_status": "idle",
         "agent_session": {"value": "sid-pv"}}]}}})
    now = time.time()
    loaded = {}
    monkeypatch.setattr(activate, "process_start", lambda sname, pane: loaded.get(pane))

    class Env:
        cfg = config.load()

        def __init__(self):
            self.now, self.loaded = now, loaded

        def install(self, minutes_ago, pid="guard-plugin@acme", version="2.0.0"):
            f = cdir / "plugins" / "installed_plugins.json"
            data = json.loads(f.read_text()) if f.is_file() else {"version": 2, "plugins": {}}
            at = datetime.fromtimestamp(now - minutes_ago * 60).astimezone().isoformat()
            data["plugins"][pid] = [{"scope": "user", "version": version, "lastUpdated": at}]
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_text(json.dumps(data))

        def calls(self, sid, minutes_ago, n):
            at = datetime.fromtimestamp(now - minutes_ago * 60).astimezone().isoformat()
            with open(cdir / "projects" / "-p" / f"{sid}.jsonl", "a") as fh:
                fh.write(json.dumps({"type": "assistant", "timestamp": at,
                                     "message": {"content": [{"type": "tool_use"}] * n}}) + "\n")
    env = Env()
    env.install(600, pid="base-plugin@acme")         # long before every load: the version under soak is known
    return env


def test_soak_counts_each_agent_from_when_it_loaded_the_version(soak_env, capsys):
    e = soak_env
    since = e.now - 150 * 60
    e.loaded.update({"w1:p1": e.now - 200 * 60, "w1:p2": e.now - 30 * 60})   # web loaded after since
    e.calls("sid-api", 100, 20)
    e.calls("sid-pv", 100, 100)                      # before web loaded: says nothing about the version
    e.calls("sid-pv", 10, 5)
    r = rollout.soak(e.cfg, since, cls="C", ring="2a", now=e.now)
    got = {a["agent"]: a for a in r["agents"]}
    assert got["api"]["tool_calls"] == 20 and got["api"]["from"] == rollout.activate.local(since)
    assert got["web"]["tool_calls"] == 5 and got["web"]["from"] == rollout.activate.local(e.now - 1800)
    assert r["verdict"] == "WAIT" and "5 more events" in r["why"]           # 125 calls from since would count
    assert r["minutes"] == 30                        # the latest window among agents with calls
    out = capsys.readouterr().out
    stamp = rollout.activate.local(e.now - 1800)   # the text drops the date only when it is the day of `since`
    assert f"from {stamp[11:]}" in out or f"from {stamp}" in out


def test_soak_counts_the_conversations_before_a_clear(soak_env):
    e = soak_env
    e.loaded.update({"w1:p1": e.now - 200 * 60, "w1:p2": e.now - 200 * 60})
    e.calls("sid-api-before-clear", 100, 40)
    e.calls("sid-api", 10, 20)
    with rollout.compact.state() as data:            # the daemon saw the pane's earlier conversation
        data["s1/w1:p1"] = {"sid": "sid-api", "past_sids": ["sid-api-before-clear"]}
    r = rollout.soak(e.cfg, e.now - 150 * 60, cls="C", ring="2a", now=e.now)
    assert next(a for a in r["agents"] if a["agent"] == "api")["tool_calls"] == 60
    with rollout.compact.state() as data:            # a /resume back to a listed conversation counts it once
        data["s1/w1:p1"] = {"sid": "sid-api", "past_sids": ["sid-api", "sid-api-before-clear"]}
    r = rollout.soak(e.cfg, e.now - 150 * 60, cls="C", ring="2a", now=e.now)
    assert next(a for a in r["agents"] if a["agent"] == "api")["tool_calls"] == 60


def test_soak_other_plugins_errors_are_shown_but_raise_no_alarm(soak_env, capsys):
    e = soak_env
    e.install(120, pid="context-steward-plugin@acme")
    e.loaded.update({"w1:p1": e.now - 100 * 60, "w1:p2": e.now - 100 * 60})
    e.calls("sid-api", 50, 300)
    at = datetime.fromtimestamp(e.now - 40 * 60).astimezone().isoformat()
    blocked = 'PreToolUse:Bash hook error: [sh "/c/plugins/cache/acme/secret-leak-guard-plugin/2.1.2/l.sh"]: BLOCKED'
    with open(e.cfg.sessions[0].env["CLAUDE_CONFIG_DIR"] + "/projects/-p/sid-api.jsonl", "a") as fh:
        fh.write(json.dumps({"type": "user", "timestamp": at, "message": {"content": [
            {"type": "tool_result", "is_error": True, "content": blocked}]}}) + "\n")
    r = rollout.soak(e.cfg, e.now - 90 * 60, cls="B", ring="2a", now=e.now, plugins=["context-steward-plugin"])
    api = next(a for a in r["agents"] if a["agent"] == "api")
    assert api["hook_errors_or_blocks"] == 0 and api["other_hook_errors_or_blocks"] == 1
    assert "1 hook error/block of other plugins in the window (no alarm)" in r["why"]
    assert "(+1 other plugins)" in capsys.readouterr().out


def test_soak_minutes_start_at_the_latest_window_of_agents_with_events(soak_env):
    e = soak_env
    since = e.now - 150 * 60
    e.loaded.update({"w1:p1": e.now - 200 * 60, "w1:p2": e.now - 30 * 60})
    e.calls("sid-pv", 100, 200)                      # before web loaded: not counted
    e.calls("sid-pv", 10, 99)
    r = rollout.soak(e.cfg, since, agents=["web"], cls="C", ring="2a", now=e.now)
    assert r["minutes"] == 30 and r["verdict"] == "WAIT" and "90 more min" in r["why"]
    r = rollout.soak(e.cfg, since, cls="C", ring="2a", now=e.now)          # api made no call: does not count
    assert r["minutes"] == 30 and r["verdict"] == "WAIT"
    e.calls("sid-api", 100, 1)                       # api from since with 1 call, web from load with 99
    r = rollout.soak(e.cfg, since, cls="C", ring="2a", now=e.now)
    assert r["minutes"] == 30 and r["verdict"] == "WAIT" and "90 more min" in r["why"]
    r = rollout.soak(e.cfg, since, agents=["api"], cls="C", ring="2a", now=e.now)
    assert r["minutes"] == 150


def test_soak_minutes_without_calls_start_at_the_latest_selected_window(soak_env):
    e = soak_env
    since = e.now - 150 * 60
    e.loaded.update({"w1:p1": e.now - 200 * 60, "w1:p2": e.now - 30 * 60})
    r = rollout.soak(e.cfg, since, cls="A", ring="01", now=e.now)
    assert r["minutes"] == 30 and r["verdict"] == "PASS"
    e.loaded["w1:p2"] = e.now - 10 * 60
    r = rollout.soak(e.cfg, since, cls="A", ring="01", now=e.now)
    assert r["minutes"] == 10 and r["verdict"] == "WAIT" and "5 more min" in r["why"]


def test_soak_json_carries_each_agents_window(soak_env, capsys):
    e = soak_env
    since = e.now - 150 * 60
    e.loaded["w1:p1"] = e.now - 200 * 60
    e.calls("sid-api", 100, 3)
    e.calls("sid-api", 200, 9)
    r = rollout.soak(e.cfg, since, agents=["api"], as_json=True, now=e.now)
    printed = json.loads(capsys.readouterr().out)
    assert printed == r
    a = printed["agents"][0]
    assert a["tool_calls"] == 3 and a["from"] == printed["since"] and a["on_version"] and a["note"] == ""
    assert a["loaded_at"] == rollout.activate.local(e.now - 200 * 60)


def test_soak_window_uses_a_reload_recorded_by_hk_activate(soak_env, home):
    from herdr_kit import activate
    e = soak_env
    since = e.now - 150 * 60
    e.loaded["w1:p1"] = e.now - 200 * 60
    activate.write_state({"s1/w1:p1": {"at": e.now - 20 * 60, "agent": "api"}})
    e.calls("sid-api", 60, 7)
    e.calls("sid-api", 5, 2)
    r = rollout.soak(e.cfg, since, agents=["api"], now=e.now)
    assert r["agents"][0]["tool_calls"] == 2 and r["agents"][0]["from"] == activate.local(e.now - 1200)


def test_soak_agent_that_never_loaded_the_version_counts_nothing(soak_env, capsys):
    e = soak_env
    since = e.now - 150 * 60
    e.install(140)                                   # the version under soak, installed after since
    e.loaded["w1:p1"] = e.now - 200 * 60             # api: process from before since, no reload since
    e.calls("sid-api", 100, 150)                     # calls after since, on the old version
    r = rollout.soak(e.cfg, since, agents=["api"], cls="C", ring="2a", now=e.now)
    a = r["agents"][0]
    assert a["tool_calls"] == 0 and not a["on_version"] and a["note"] == rollout.NOT_ON_VERSION
    assert a["from"] is None and a["loaded_at"] is not None
    assert r["verdict"] == "WAIT" and r["minutes"] == 0
    assert "old version" in capsys.readouterr().out
    r = rollout.soak(e.cfg, since, agents=["api"], cls="A", ring="2a", now=e.now)   # 0 min, 0 events needed
    assert r["verdict"] == "WAIT" and "no selected agent is on the version" in r["why"]


def test_soak_stale_agent_is_left_out_of_events_and_minutes(soak_env):
    e = soak_env
    since = e.now - 150 * 60
    e.install(140)
    e.loaded.update({"w1:p1": e.now - 200 * 60, "w1:p2": e.now - 130 * 60})   # web loaded after install
    e.calls("sid-api", 100, 150)
    e.calls("sid-pv", 100, 20)
    r = rollout.soak(e.cfg, since, cls="C", ring="2a", now=e.now)
    got = {a["agent"]: a for a in r["agents"]}
    assert got["api"]["tool_calls"] == 0 and got["web"]["tool_calls"] == 20 and got["web"]["on_version"]
    assert r["minutes"] == 130 and r["verdict"] == "WAIT" and "10 more events" in r["why"]


def test_soak_status_alarm_only_from_an_agent_on_the_version(soak_env, fake_herdr):
    e = soak_env
    since = e.now - 150 * 60
    e.install(140)                                   # the version under soak, installed after since
    e.loaded.update({"w1:p1": e.now - 200 * 60, "w1:p2": e.now - 130 * 60})   # api old, web on it
    e.calls("sid-pv", 100, 20)
    st = fake_herdr.state()
    agents = st["sessions"]["s1"]["agents"]
    agents[0]["agent_status"] = "blocked"            # api waits on a dialog of its own, on the old version
    fake_herdr.set(st)
    r = rollout.soak(e.cfg, since, cls="C", ring="2a", now=e.now)
    assert r["verdict"] == "WAIT" and "s1/api: status blocked on an old or unknown version (no alarm)" in r["why"]
    agents[1]["agent_status"] = "blocked"            # web runs the version under soak: that is an alarm
    fake_herdr.set(st)
    r = rollout.soak(e.cfg, since, cls="C", ring="2a", now=e.now)
    assert r["verdict"] == "ALARM" and r["why"].startswith("s1/web: status blocked;")
    assert "s1/api: status blocked on an old or unknown version (no alarm)" in r["why"]


def test_soak_stuck_agent_with_unknown_load_is_shown_without_alarm(soak_env, fake_herdr):
    e = soak_env
    e.loaded["w1:p1"] = None                         # load time unknown: not counted, but not silent either
    st = fake_herdr.state()
    st["sessions"]["s1"]["agents"][0]["agent_status"] = "error"
    fake_herdr.set(st)
    r = rollout.soak(e.cfg, e.now - 150 * 60, agents=["api"], cls="C", ring="2a", now=e.now)
    assert r["verdict"] == "WAIT" and "s1/api: status error on an old or unknown version (no alarm)" in r["why"]


def test_soak_plugin_option_names_the_version_under_soak(soak_env):
    e = soak_env
    since = e.now - 150 * 60
    e.install(300, pid="other-plugin@acme")         # installed before since: the usual case
    e.loaded["w1:p1"] = e.now - 400 * 60             # api loaded before it: stale, as drift says
    e.calls("sid-api", 100, 7)
    a = rollout.soak(e.cfg, since, agents=["api"], now=e.now)["agents"][0]
    assert a["tool_calls"] == 0 and a["note"] == rollout.NOT_ON_VERSION
    e.install(500, pid="other-plugin@acme")
    assert rollout.soak(e.cfg, since, agents=["api"], now=e.now)["agents"][0]["tool_calls"] == 7
    e.install(300, pid="other-plugin@acme")
    for name in ("other-plugin", "other-plugin@acme"):
        a = rollout.soak(e.cfg, since, agents=["api"], now=e.now, plugins=[name])["agents"][0]
        assert a["tool_calls"] == 0 and a["note"] == rollout.NOT_ON_VERSION
    e.loaded["w1:p1"] = e.now - 200 * 60             # loaded other-plugin, not guard-plugin installed later
    e.install(140)
    assert rollout.soak(e.cfg, since, agents=["api"], now=e.now)["agents"][0]["tool_calls"] == 0
    a = rollout.soak(e.cfg, since, agents=["api"], now=e.now, plugins=["other-plugin"])["agents"][0]
    assert a["tool_calls"] == 7 and a["on_version"]           # --plugin narrows the soak


def test_soak_unknown_load_time_is_not_counted(soak_env, capsys):
    e = soak_env
    since = e.now - 150 * 60
    e.calls("sid-api", 30, 400)                      # no process start, no reload: load time unknown
    r = rollout.soak(e.cfg, since, agents=["api"], cls="A", ring="2a", now=e.now)
    a = r["agents"][0]
    assert a["tool_calls"] == 0 and not a["on_version"] and a["loaded_at"] is None and a["from"] is None
    assert a["note"] == rollout.UNKNOWN_LOAD and r["verdict"] == "WAIT"
    assert rollout.UNKNOWN_LOAD in capsys.readouterr().out


def test_soak_plugin_that_matches_nothing_is_an_error(soak_env, capsys):
    e = soak_env
    e.loaded["w1:p1"] = e.now - 200 * 60
    e.calls("sid-api", 100, 200)
    with pytest.raises(SystemExit) as ex:
        rollout.soak(e.cfg, e.now - 150 * 60, plugins=["gaurd-plugin", "base-plugin"], cls="C", now=e.now)
    assert ex.value.code == 2
    err = capsys.readouterr()
    assert "--plugin gaurd-plugin: not installed in s1" in err.err and "base-plugin:" not in err.err
    assert "use --session when the plugin is installed only in some sessions" in err.err
    assert "tool calls" not in err.out                # no soak of everyone


def test_soak_does_not_count_an_agent_whose_project_record_is_behind(soak_env, home, fake_herdr):
    """A project record for the agent's folder, first in the file, decides what loads there; behind the version
    under soak, the agent runs the old version whatever its load time."""
    e = soak_env
    e.install(300)                                   # guard-plugin 2.0.0 (user), 300 min ago
    f = home / ".claude_x" / "plugins" / "installed_plugins.json"
    data = json.loads(f.read_text())
    old = home / ".claude_x" / "plugins" / "cache" / "acme" / "guard-plugin" / "1.9.0"
    old.mkdir(parents=True)
    data["plugins"]["guard-plugin@acme"].insert(0, {"scope": "project", "version": "1.9.0", "projectPath": str(home / "pv"),
                                                    "installPath": str(old), "lastUpdated": "2026-10-01T10:00:00Z"})
    f.write_text(json.dumps(data))
    state = fake_herdr.state()
    for a in state["sessions"]["s1"]["agents"]:
        a["cwd"] = str(home / ("pv" if a["name"] == "web" else "api"))
    fake_herdr.set(state)
    e.loaded.update({"w1:p1": e.now - 200 * 60, "w1:p2": e.now - 200 * 60})
    e.calls("sid-api", 100, 60)
    e.calls("sid-pv", 100, 60)
    r = rollout.soak(e.cfg, e.now - 150 * 60, plugins=["guard-plugin"], cls="C", ring="2a", now=e.now)
    got = {a["agent"]: a for a in r["agents"]}
    assert got["api"]["on_version"] and got["api"]["tool_calls"] == 60
    assert not got["web"]["on_version"] and got["web"]["tool_calls"] == 0
    assert got["web"]["note"] == rollout.OTHER_RECORD


@pytest.mark.parametrize("installed", [None, "not json", {"version": 2, "plugins": {
    "p@acme": [{"scope": "project", "version": "1", "lastUpdated": "2026-10-10T10:00:00Z"}]}}])
def test_soak_unknown_version_under_soak_counts_nobody(soak_env, home, installed):
    e = soak_env
    f = home / ".claude_x" / "plugins" / "installed_plugins.json"
    if installed is None:
        f.unlink()
    else:
        f.write_text(installed if isinstance(installed, str) else json.dumps(installed))
    e.loaded.update({"w1:p1": e.now - 200 * 60, "w1:p2": e.now - 200 * 60})
    e.calls("sid-api", 100, 200)
    e.calls("sid-pv", 100, 200)
    r = rollout.soak(e.cfg, e.now - 150 * 60, cls="C", ring="2a", now=e.now)
    assert all(a["tool_calls"] == 0 and not a["on_version"] and a["note"] == rollout.UNKNOWN_VERSION
               and a["from"] is None for a in r["agents"])
    assert r["verdict"] == "WAIT"


CODEX_ONLY = '''
[[profile]]
name = "cxonly"
providers = ["codex"]
env = {{ CODEX_HOME = "{home}/.codex_x" }}
[[session]]
name = "sc"
profile = "cxonly"
'''


def test_soak_leaves_a_session_without_claude_alone(soak_env, home, write_config, fake_herdr, capsys):
    """A session whose profile takes no Claude has no plugin cache: it neither falls back on ~/.claude nor makes
    `--plugin` fail with `not installed in sc` (final review F6)."""
    from herdr_kit import config
    e = soak_env
    e.loaded["w1:p1"] = e.now - 200 * 60
    e.calls("sid-api", 100, 200)
    e.install(100)                                   # guard-plugin, in s1 only
    base = (home / ".config" / "herdr-kit" / "config.toml").read_text()
    write_config(base + CODEX_ONLY.format(home=home))
    fake_herdr.set({"sessions": {
        "s1": {"running": True, "workspaces": [], "agents": [
            {"name": "api", "agent": "claude", "pane_id": "w1:p1", "agent_status": "idle", "agent_session": {"value": "sid-api"}}]},
        "sc": {"running": True, "workspaces": [], "agents": []}}})
    cfg = config.load()
    assert cfg.profile("cxonly").has_claude is False and cfg.profile("claude_x").has_claude is True
    r = rollout.soak(cfg, e.now - 150 * 60, plugins=["guard-plugin"], cls="C", ring="2a", now=e.now)
    assert [a["agent"] for a in r["agents"]] == ["api"]
    assert "not installed in sc" not in capsys.readouterr().err


def test_the_plugin_caches_of_a_session_without_claude_are_not_read(soak_env, home, write_config):
    """`pool_sessions` (classify, exercise) and a bare plugin name (`plugin_id`) skip it; ~/.claude holds a same-named
    plugin of another marketplace that would make the name ambiguous if it were read."""
    from herdr_kit import config
    e = soak_env
    e.install(100)
    (home / ".claude" / "plugins").mkdir(parents=True)
    (home / ".claude" / "plugins" / "installed_plugins.json").write_text(json.dumps({"version": 2, "plugins": {
        "guard-plugin@other": [{"scope": "user", "version": "1.0.0", "lastUpdated": "2026-11-01T00:00:00Z"}]}}))
    cfg = config.load()
    assert rollout.plugin_id(cfg, "guard-plugin", None, None) == "guard-plugin@acme"     # control: no Codex-only session yet
    base = (home / ".config" / "herdr-kit" / "config.toml").read_text()
    write_config(base + CODEX_ONLY.format(home=home))
    cfg = config.load()
    assert [s.name for s in cfg.sessions] == ["s1", "sc"]
    assert [s.name for s in rollout.pool_sessions(cfg)[0]] == ["s1"]
    assert rollout.plugin_id(cfg, "guard-plugin", None, None) == "guard-plugin@acme"
