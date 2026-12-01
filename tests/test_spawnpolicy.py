# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`hk spawn-policy hook`: logs what a subagent-model policy would do; in enforce mode it denies the listed agents'
spawns that break it, and never rewrites one."""
import io
import json

import pytest

from herdr_kit import agentcatalog, cli, config, herdr, spawnpolicy

@pytest.fixture(autouse=True)
def _isolated(home):
    """Never touch the real ~/.config/herdr-kit or its state."""


POLICY = {"mode": "log", "default_model": "sonnet", "catalog": [], "agents": {}, "enforce_agents": [],
          "risk_model": None, "risk_zones": [], "risk_effort": None}


def event(tool="Agent", **tool_input):
    return json.dumps({"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input,
                       "session_id": "s", "cwd": "/w"})


def lines(home):
    out = []
    for f in sorted((home / ".local/state/herdr-kit/spawn-policy").glob("log-*.jsonl")):
        out += [json.loads(x) for x in f.read_text().splitlines()]
    return out


def test_decide_sets_policy_model_for_uncatalogued():
    d = spawnpolicy.decide(POLICY, None, {"subagent_type": "general-purpose", "model": "opus"})
    assert d["action"] == "set" and d["policy"] == "sonnet" and d["asked"] == "opus"


def test_decide_keeps_matching_model():
    assert spawnpolicy.decide(POLICY, None, {"model": "sonnet"})["action"] == "keep"


def test_decide_unset_model_counts_as_set_and_type_defaults():
    d = spawnpolicy.decide(POLICY, None, {})
    assert d["action"] == "set" and d["subagent_type"] == "general-purpose" and d["asked"] is None


def test_decide_strips_model_for_catalog_type():
    pol = {**POLICY, "catalog": ["reviewer"]}
    d = spawnpolicy.decide(pol, None, {"subagent_type": "reviewer", "model": "opus"})
    assert d["action"] == "strip" and d["policy"] is None
    assert spawnpolicy.decide(pol, None, {"subagent_type": "reviewer"})["action"] == "keep"


def test_decide_per_agent_default():
    pol = {**POLICY, "agents": {"boss": "opus"}}
    assert spawnpolicy.decide(pol, "boss", {"model": "opus"})["action"] == "keep"
    assert spawnpolicy.decide(pol, "other", {"model": "opus"})["action"] == "set"


def test_hook_logs_one_line_and_prints_nothing(home, monkeypatch, capsys):
    monkeypatch.delenv("HERDR_ENV", raising=False)
    stdin = io.StringIO(event(subagent_type="general-purpose", model="opus", description="Review x"))
    assert spawnpolicy.hook(stdin) == 0
    assert capsys.readouterr().out == ""
    (line,) = lines(home)
    assert line["action"] == "set" and line["policy"] == "sonnet" and line["asked"] == "opus"
    assert line["session_id"] == "s" and line["cwd"] == "/w" and line["description"] == "Review x"
    assert line["mode"] == "log" and line["ts"].endswith("+00:00")


def test_hook_logs_the_tool_use_id(home, monkeypatch):
    monkeypatch.delenv("HERDR_ENV", raising=False)
    with_id = json.loads(event(description="x"))
    with_id["tool_use_id"] = "toolu_X"
    spawnpolicy.hook(io.StringIO(json.dumps(with_id)))
    spawnpolicy.hook(io.StringIO(event(description="y")))
    assert [line["tool_use_id"] for line in lines(home)] == ["toolu_X", None]


def test_hook_ignores_other_tools(home):
    assert spawnpolicy.hook(io.StringIO(event("Bash", command="ls"))) == 0
    assert lines(home) == []


def test_hook_logs_a_tool_input_without_model(home, monkeypatch):
    monkeypatch.delenv("HERDR_ENV", raising=False)
    spawnpolicy.hook(io.StringIO(event()))
    (line,) = lines(home)
    assert line["asked"] is None and line["subagent_type"] == "general-purpose"


@pytest.mark.parametrize("text", ["not json", "", "[1]", "null"])
def test_hook_survives_bad_input(home, text):
    assert spawnpolicy.hook(io.StringIO(text)) == 0
    assert lines(home) == []


def test_hook_outside_herdr_does_not_call_herdr(home, monkeypatch):
    monkeypatch.delenv("HERDR_ENV", raising=False)

    def boom(*a, **k):
        raise AssertionError("herdr called")
    monkeypatch.setattr(herdr, "result", boom)
    spawnpolicy.hook(io.StringIO(event(model="opus")))
    assert lines(home)[0]["agent"] is None


def test_hook_in_a_pane_records_the_agent(home, fake_herdr, monkeypatch):
    fake_herdr.set({"sessions": {"s1": {"running": True, "workspaces": [], "agents": [
        {"name": "alice", "pane_id": "w1:p1", "agent_status": "idle", "workspace_id": "w1"}]}}})
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_SESSION", "s1")
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p1")
    spawnpolicy.hook(io.StringIO(event(model="opus")))
    assert lines(home)[0]["agent"] == "alice"


def test_hook_error_goes_to_stderr_and_exits_zero(home, monkeypatch, capsys):
    monkeypatch.setattr(spawnpolicy, "log", lambda *a, **k: 1 / 0)
    assert spawnpolicy.hook(io.StringIO(event(model="opus"))) == 0
    cap = capsys.readouterr()
    assert cap.out == "" and cap.err.startswith("hk spawn-policy hook:")


def test_defaults_when_the_table_is_absent(home, write_config):
    write_config("version = 2\n")
    assert config.load(check_paths=False).spawn_policy == POLICY


def test_policy_is_read_from_config(home, write_config):
    write_config('version = 2\n[spawn_policy]\ndefault_model = "haiku"\ncatalog = ["reviewer"]\n'
                 '[spawn_policy.agents]\nboss = "opus"\n')
    sp = config.load(check_paths=False).spawn_policy
    assert sp == {"mode": "log", "default_model": "haiku", "catalog": ["reviewer"], "agents": {"boss": "opus"},
                  "enforce_agents": [], "risk_model": None, "risk_zones": [], "risk_effort": None}


def test_enforce_mode_is_accepted(home, write_config):
    write_config('version = 2\n[spawn_policy]\nmode = "enforce"\nenforce_agents = ["kb", "pulse"]\n')
    sp = config.load(check_paths=False).spawn_policy
    assert sp["mode"] == "enforce" and sp["enforce_agents"] == ["kb", "pulse"]


@pytest.mark.parametrize("value", ['"kb"', "[1]", '[""]', '["kb", 2]'])
def test_enforce_agents_must_be_a_list_of_names(home, write_config, value):
    write_config(f'version = 2\n[spawn_policy]\nenforce_agents = {value}\n')
    with pytest.raises(config.ConfigError) as e:
        config.load(check_paths=False)
    assert "spawn_policy.enforce_agents: use a list of agent names" in str(e.value)


def test_an_unknown_mode_is_refused(home, write_config):
    write_config('version = 2\n[spawn_policy]\nmode = "block"\n')
    with pytest.raises(config.ConfigError) as e:
        config.load(check_paths=False)
    assert 'spawn_policy.mode: use "log" or "enforce"' in str(e.value)


def test_bad_values_are_refused(home, write_config):
    write_config('version = 2\n[spawn_policy]\ndefault_model = "gpt"\ncatalog = "x"\nbogus = 1\n'
                 '[spawn_policy.agents]\nboss = "nope"\n')
    with pytest.raises(config.ConfigError) as e:
        config.load(check_paths=False)
    text = str(e.value)
    assert "default_model" in text and "catalog" in text and "bogus" in text and "agents.boss" in text


def test_config_error_still_logs_with_defaults(home, write_config, monkeypatch, capsys):
    monkeypatch.delenv("HERDR_ENV", raising=False)
    write_config('version = 2\n[spawn_policy]\nmode = "block"\n')
    assert spawnpolicy.hook(io.StringIO(event(model="opus"))) == 0
    cap = capsys.readouterr()
    assert cap.out == "" and cap.err.startswith("hk spawn-policy hook:")
    (line,) = lines(home)
    assert line["config_error"] is True and line["policy"] == "sonnet" and line["action"] == "set"


def test_no_config_error_field_on_a_healthy_line(home, monkeypatch):
    monkeypatch.delenv("HERDR_ENV", raising=False)
    spawnpolicy.hook(io.StringIO(event(model="opus")))
    assert "config_error" not in lines(home)[0]


def test_whoami_timeout_leaves_agent_null_and_writes_the_line(home, monkeypatch):
    seen = {}

    def slow(session, *args, **kw):
        seen.update(kw)
        raise herdr.HerdrError("timed out")
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_SESSION", "s1")
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p1")
    monkeypatch.setattr(herdr, "result", slow)
    assert spawnpolicy.hook(io.StringIO(event(model="opus"))) == 0
    assert lines(home)[0]["agent"] is None and seen["timeout"] == 3


def test_cli_entry_prints_nothing_to_stdout(home, monkeypatch, capsys):
    from herdr_kit import cli
    monkeypatch.delenv("HERDR_ENV", raising=False)
    monkeypatch.setattr("sys.stdin", io.StringIO(event(model="opus")))
    assert cli.main(["spawn-policy", "hook"]) == 0
    assert capsys.readouterr().out == ""
    assert len(lines(home)) == 1


def put(home, name, rows):
    d = home / ".local/state/herdr-kit/spawn-policy"
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text("".join((r if isinstance(r, str) else json.dumps(r)) + "\n" for r in rows))


def row(ts, action="set", agent="lead", kind="general-purpose", asked="opus", **extra):
    return {"ts": ts, "agent": agent, "subagent_type": kind, "asked": asked, "action": action, **extra}


def freeze(monkeypatch, iso):
    from datetime import datetime
    now = datetime.fromisoformat(iso)
    monkeypatch.setattr(spawnpolicy, "_now", lambda: now)


def test_report_counts_by_agent_type_and_action(home, monkeypatch, capsys):
    freeze(monkeypatch, "2026-10-24T12:00:00+00:00")
    put(home, "log-2026-10.jsonl", [row("2026-10-23T10:00:00+00:00"), row("2026-10-23T11:00:00+00:00"),
                                    row("2026-10-23T12:00:00+00:00", action="keep")])
    assert spawnpolicy.report(days=7, as_json=True) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["total"] == 3 and out["would_change"] == 2 and out["config_error"] == 0
    assert out["rows"][0] == {"agent": "lead", "subagent_type": "general-purpose", "asked": "opus",
                              "action": "set", "count": 2}


def test_report_window_spans_months_and_skips_junk(home, monkeypatch, capsys):
    freeze(monkeypatch, "2026-11-02T12:00:00+00:00")
    put(home, "log-2026-10.jsonl", [row("2026-10-31T10:00:00+00:00", action="strip", agent=None, asked=None),
                                    row("2026-10-20T10:00:00+00:00"), "not json", {"no": "ts"}])
    put(home, "log-2026-11.jsonl", [row("2026-11-01T10:00:00+00:00", action="keep", asked=None)])
    assert spawnpolicy.report(days=3, as_json=True) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["total"] == 2 and out["would_change"] == 1
    assert {(r["agent"], r["asked"]) for r in out["rows"]} == {("-", "default"), ("lead", "default")}


def test_report_without_logs_is_empty_not_an_error(home, monkeypatch, capsys):
    assert spawnpolicy.report(days=7) == 0
    assert "would change: 0 of 0 spawns" in capsys.readouterr().out


def test_report_counts_config_error_lines(home, monkeypatch, capsys):
    freeze(monkeypatch, "2026-10-24T12:00:00+00:00")
    put(home, "log-2026-10.jsonl", [row("2026-10-23T10:00:00+00:00", config_error=True),
                                    row("2026-10-23T11:00:00+00:00")])
    spawnpolicy.report(days=7)
    text = capsys.readouterr().out
    assert "would change: 2 of 2 spawns" in text and "(1 logged with a config error, default policy)" in text
    spawnpolicy.report(days=7, as_json=True)
    assert json.loads(capsys.readouterr().out)["config_error"] == 1


def test_report_rejects_days_below_one(home):
    with pytest.raises(SystemExit, match="--days must be 1 or more"):
        spawnpolicy.report(days=0)


def test_report_cli(home, monkeypatch, capsys):
    from herdr_kit import cli
    assert cli.main(["spawn-policy", "report", "--days", "3", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["total"] == 0


def test_decide_keeps_a_fork_whatever_the_policy_says():
    for asked in (None, "opus", "sonnet"):
        d = spawnpolicy.decide(POLICY, None, {"subagent_type": "fork", "model": asked})
        assert d["action"] == "keep" and d["policy"] is None and d["asked"] == asked


def _catalog(text):
    p = agentcatalog.path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)


def _run(monkeypatch, capsys, **tool_input):
    monkeypatch.delenv("HERDR_ENV", raising=False)
    assert spawnpolicy.hook(io.StringIO(event(**tool_input))) == 0
    return capsys.readouterr()


def test_catalog_agent_spawn_is_strip(home, monkeypatch, capsys):
    _catalog('[[agent]]\nname = "review-logic"\ndescription = "d"\nprompt = "p.md"\nmodel = "opus"\n')
    (agentcatalog.path().parent / "agents").mkdir()
    (agentcatalog.path().parent / "agents" / "p.md").write_text("body\n")
    out = _run(monkeypatch, capsys, subagent_type="review-logic", model="opus")
    assert out.out == "" and out.err == ""
    (line,) = lines(home)
    assert line["action"] == "strip" and line["policy"] is None


def test_broken_catalog_still_logs(home, monkeypatch, capsys):
    _catalog("this is [not toml")
    out = _run(monkeypatch, capsys, subagent_type="general-purpose", model="opus")
    assert out.out == ""
    assert len(out.err.strip().splitlines()) == 1 and "hk spawn-policy hook: agent catalog:" in out.err
    (line,) = lines(home)
    assert line["action"] == "set"


def test_unexpected_catalog_exception_is_swallowed(home, monkeypatch, capsys):
    def boom():
        raise OSError("disk gone")
    monkeypatch.setattr(agentcatalog, "load", boom)
    out = _run(monkeypatch, capsys, model="opus")
    assert out.err.strip() == "hk spawn-policy hook: agent catalog: disk gone"
    assert len(lines(home)) == 1


def test_no_catalog_behaves_as_before(home, monkeypatch, capsys):
    out = _run(monkeypatch, capsys, subagent_type="review-logic", model="sonnet")
    assert out.out == "" and out.err == ""
    assert lines(home)[0]["action"] == "keep"
    out = _run(monkeypatch, capsys, subagent_type="review-logic", model="opus")
    assert out.err == "" and lines(home)[1]["action"] == "set"
    assert spawnpolicy.catalog_names() == []


def test_catalog_names_only_agents_that_set_a_model(home):
    (agentcatalog.path().parent / "agents").mkdir(parents=True)
    (agentcatalog.path().parent / "agents" / "p.md").write_text("body\n")
    _catalog('[[agent]]\nname = "with-model"\ndescription = "d"\nprompt = "p.md"\nmodel = "opus"\n'
             '[[agent]]\nname = "no-model"\ndescription = "d"\nprompt = "p.md"\n')
    assert spawnpolicy.catalog_names() == ["with-model"]


@pytest.mark.parametrize("name", ["general-purpose", "Explore", "Plan", "statusline-setup", "claude-code-guide"])
def test_load_refuses_builtin_subagent_names(home, name):
    (agentcatalog.path().parent / "agents").mkdir(parents=True)
    (agentcatalog.path().parent / "agents" / "p.md").write_text("body\n")
    _catalog(f'[[agent]]\nname = "{name}"\ndescription = "d"\nprompt = "p.md"\n')
    with pytest.raises(agentcatalog.CatalogError) as e:
        agentcatalog.load()
    assert any("built-in" in x and name in x for x in e.value.errors)


# --- effort counts like model (HQ veto LOW-4) -------------------------------------------------------------------

def test_decide_strips_effort_for_a_catalog_type_that_sets_effort():
    pol = {**POLICY, "catalog": ["review-lint"], "catalog_effort": ["review-lint"]}
    d = spawnpolicy.decide(pol, None, {"subagent_type": "review-lint", "effort": "high"})
    assert d["action"] == "strip-effort" and d["asked_effort"] == "high" and d["effort_action"] == "strip"
    d = spawnpolicy.decide(pol, None, {"subagent_type": "review-lint"})
    assert d["action"] == "keep" and d["effort_action"] == "keep"


def test_decide_effort_only_catalog_type_keeps_the_model_policy():
    pol = {**POLICY, "catalog_effort": ["tuned"]}
    d = spawnpolicy.decide(pol, None, {"subagent_type": "tuned", "model": "sonnet", "effort": "low"})
    assert d["action"] == "strip-effort" and d["effort_action"] == "strip" and d["policy"] == "sonnet"
    d = spawnpolicy.decide(pol, None, {"subagent_type": "tuned", "model": "opus", "effort": "low"})
    assert d["action"] == "set" and d["effort_action"] == "strip"


def test_decide_effort_of_an_uncatalogued_type_is_kept():
    d = spawnpolicy.decide(POLICY, None, {"subagent_type": "general-purpose", "model": "sonnet", "effort": "high"})
    assert d["action"] == "keep" and d["effort_action"] == "keep" and d["asked_effort"] == "high"


def test_hook_logs_effort_strip_for_a_catalog_agent_that_sets_effort(home, monkeypatch, capsys):
    (agentcatalog.path().parent / "agents").mkdir(parents=True)
    (agentcatalog.path().parent / "agents" / "p.md").write_text("body\n")
    _catalog('[[agent]]\nname = "tuned"\ndescription = "d"\nprompt = "p.md"\neffort = "low"\n')
    out = _run(monkeypatch, capsys, subagent_type="tuned", model="sonnet", effort="high")
    assert out.out == "" and out.err == ""
    (line,) = lines(home)
    assert line["action"] == "strip-effort" and line["asked_effort"] == "high" and line["effort_action"] == "strip"
    assert spawnpolicy.catalog_names() == []
    assert spawnpolicy.catalog_sets() == ([], ["tuned"])


def test_decide_model_and_effort_both_stripped_is_strip():
    pol = {**POLICY, "catalog": ["k"], "catalog_effort": ["k"]}
    d = spawnpolicy.decide(pol, None, {"subagent_type": "k", "model": "opus", "effort": "high"})
    assert d["action"] == "strip" and d["effort_action"] == "strip"


def test_report_counts_strip_effort_as_a_change(home, monkeypatch, capsys):
    freeze(monkeypatch, "2026-10-24T12:00:00+00:00")
    put(home, "log-2026-10.jsonl", [row("2026-10-24T10:00:00+00:00", action="strip-effort"),
                                    row("2026-10-24T10:00:00+00:00", action="keep")])
    spawnpolicy.report(7, as_json=True)
    out = json.loads(capsys.readouterr().out)
    assert out["would_change"] == 1 and out["total"] == 2


# --- refusal(): the decision as one instruction (plan 3, Task 1) -----------------------------------------------

def _pol(**kw):
    return {**POLICY, "catalog_effort": [], **kw}


def _refused(policy, agent, **tool_input):
    return spawnpolicy.refusal(policy, agent, tool_input)


def test_refusal_allows_fork():
    assert _refused(_pol(), "kb", subagent_type="fork", model="opus") is None


def test_refusal_catalog_type_without_params_passes():
    assert _refused(_pol(catalog=["reviewer"], catalog_effort=["reviewer"]), "kb", subagent_type="reviewer") is None


def test_refusal_catalog_type_with_model():
    assert _refused(_pol(catalog=["reviewer"]), "kb", subagent_type="reviewer", model="opus") == (
        "reviewer sets its own model: spawn it again without the model parameter.")


def test_refusal_catalog_type_with_effort():
    assert _refused(_pol(catalog_effort=["reviewer"]), "kb", subagent_type="reviewer", effort="high",
                    model="sonnet") == (
        "reviewer sets its own effort: spawn it again without the effort parameter.")


def test_refusal_catalog_type_with_both():
    pol = _pol(catalog=["reviewer"], catalog_effort=["reviewer"])
    assert _refused(pol, "kb", subagent_type="reviewer", model="opus", effort="high") == (
        "reviewer sets its own model and effort: spawn it again without the model and effort parameters.")


def test_refusal_unset_model_names_the_policy_model():
    assert _refused(_pol(), "kb", subagent_type="general-purpose") == (
        'Spawn general-purpose again with model: "sonnet" (the subagent model policy for kb); without it the '
        "subagent may run on a larger model.")
    assert _refused(_pol(), None, description="x") == (
        'Spawn general-purpose again with model: "sonnet" (the subagent model policy for this agent); without it the '
        "subagent may run on a larger model.")


def test_refusal_cheaper_model_passes():
    assert _refused(_pol(), "kb", subagent_type="general-purpose", model="haiku") is None


def test_refusal_same_model_passes():
    assert _refused(_pol(agents={"kb": "opus"}), "kb", model="opus") is None


def test_refusal_more_expensive_is_refused():
    want = 'Spawn general-purpose again with model: "sonnet" (the subagent model policy for kb).'
    assert _refused(_pol(), "kb", model="opus") == want
    assert _refused(_pol(catalog=["reviewer"]), "kb", model="opus") == want
    assert _refused(_pol(catalog=["reviewer"]), "kb", model="opus", description="Review the diff") == want
    seen = _pol(catalog=["reviewer"], reviewer_visible=True)
    assert _refused(seen, "kb", model="opus", description="Review the diff") == (
        want + " For a code review spawn reviewer, which sets its own model.")
    assert _refused(seen, "kb", model="opus", prompt="Zrób recenzję zmian").endswith("sets its own model.")
    assert _refused(_pol(), "kb", model="fable") == want


def test_refusal_full_id_ranks_as_family():
    assert _refused(_pol(), "kb", model="claude-opus-5-5")
    assert _refused(_pol(), "kb", model="claude-haiku-5-5") is None
    assert _refused(_pol(default_model="claude-opus-5-5"), "kb", model="opus") is None


def test_refusal_unknown_id_passes():
    assert _refused(_pol(), "kb", model="claude-x") is None
    assert _refused(_pol(default_model="claude-x"), "kb", model="opus") is None


def test_refusal_texts_suggest_no_workaround():
    cat = _pol(catalog=["reviewer"], catalog_effort=["reviewer"], reviewer_visible=True)
    texts = [spawnpolicy.refusal(p, a, ti) for p, a, ti in (
        (cat, "kb", {"subagent_type": "reviewer", "model": "opus"}),
        (cat, "kb", {"subagent_type": "reviewer", "effort": "high"}),
        (cat, "kb", {"subagent_type": "reviewer", "model": "opus", "effort": "high"}),
        (cat, "kb", {}), (cat, None, {}), (cat, "kb", {"model": "opus", "prompt": "review it"}),
        (_pol(), "kb", {"model": "fable"}),
        (_pol(catalog_effort=["tuned"]), "kb", {"subagent_type": "tuned", "effort": "low"}))]
    assert all(texts) and len(set(texts)) == len(texts)
    for text in texts:
        assert not any(w in text.lower() for w in ("another", "different", "rename", "name:")), text


# --- mode = "enforce" (plan 3, Task 2) -------------------------------------------------------------------------

ENFORCE = 'version = 2\n[spawn_policy]\nmode = "{mode}"\nenforce_agents = ["kb"]\n'


def _as_agent(monkeypatch, name):
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setattr(spawnpolicy.inbox, "whoami", lambda timeout=None: ("s1", name))


def test_hook_refuses_for_an_enforced_agent(home, write_config, monkeypatch, capsys):
    write_config(ENFORCE.format(mode="enforce"))
    _as_agent(monkeypatch, "kb")
    assert spawnpolicy.hook(io.StringIO(event(subagent_type="general-purpose", model="opus"))) == 0
    cap = capsys.readouterr()
    assert cap.err == ""
    assert json.loads(cap.out) == {"hookSpecificOutput": {
        "hookEventName": "PreToolUse", "permissionDecision": "deny",
        "permissionDecisionReason": 'hk spawn-policy: Spawn general-purpose again with model: "sonnet" (the subagent '
                                    "model policy for kb)."}}
    (line,) = lines(home)
    assert line["action"] == "refused" and line["refused"] is True and line["mode"] == "enforce"


def test_hook_allows_a_spawn_the_policy_accepts(home, write_config, monkeypatch, capsys):
    write_config(ENFORCE.format(mode="enforce"))
    _as_agent(monkeypatch, "kb")
    assert spawnpolicy.hook(io.StringIO(event(subagent_type="general-purpose", model="sonnet"))) == 0
    assert capsys.readouterr().err == ""
    assert lines(home)[0]["refused"] is False


def test_hook_does_not_refuse_other_agents(home, write_config, monkeypatch, capsys):
    write_config(ENFORCE.format(mode="enforce"))
    _as_agent(monkeypatch, "app")
    assert spawnpolicy.hook(io.StringIO(event(model="opus"))) == 0
    (line,) = lines(home)
    assert line["action"] == "set" and line["refused"] is False


def test_hook_outside_herdr_is_never_refused(home, write_config, monkeypatch):
    write_config(ENFORCE.format(mode="enforce"))
    monkeypatch.delenv("HERDR_ENV", raising=False)
    assert spawnpolicy.hook(io.StringIO(event(model="opus"))) == 0


def test_hook_log_mode_never_refuses(home, write_config, monkeypatch):
    write_config(ENFORCE.format(mode="log"))
    _as_agent(monkeypatch, "kb")
    assert spawnpolicy.hook(io.StringIO(event(model="opus"))) == 0
    assert lines(home)[0]["refused"] is False


def test_hook_error_still_exits_zero_in_enforce(home, write_config, monkeypatch, capsys):
    write_config(ENFORCE.format(mode="enforce"))
    _as_agent(monkeypatch, "kb")

    def boom(*a):
        raise RuntimeError("x")
    monkeypatch.setattr(spawnpolicy, "refusal", boom)
    assert spawnpolicy.hook(io.StringIO(event(model="opus"))) == 0
    assert capsys.readouterr().err.count("\n") == 1


def test_hook_config_error_never_refuses(home, write_config, monkeypatch, capsys):
    write_config(ENFORCE.format(mode="enforce"))
    _as_agent(monkeypatch, "kb")
    spawnpolicy.hook(io.StringIO(event(model="opus")))
    assert "deny" in capsys.readouterr().out       # positive control: the same spawn is refused with a good config
    write_config('version = 2\n[spawn_policy]\nmode = "enforce"\nenforce_agents = "kb"\n')
    assert spawnpolicy.hook(io.StringIO(event(model="opus"))) == 0
    assert capsys.readouterr().out == ""
    assert lines(home)[-1]["config_error"] is True and lines(home)[-1]["refused"] is False


def test_report_counts_refused(home, write_config, monkeypatch, capsys):
    write_config(ENFORCE.format(mode="enforce"))
    _as_agent(monkeypatch, "kb")
    spawnpolicy.hook(io.StringIO(event(model="opus")))
    spawnpolicy.hook(io.StringIO(event(model="sonnet")))
    capsys.readouterr()
    spawnpolicy.report(days=1, as_json=True)
    data = json.loads(capsys.readouterr().out)
    assert data["refused"] == 1 and data["total"] == 2
    spawnpolicy.report(days=1)
    assert "refused: 1" in capsys.readouterr().out


# --- the hook command and doctor (plan 3, Task 3) --------------------------------------------------------------

@pytest.mark.parametrize("rc", [0, 1, 2, 127])
def test_hook_command_never_blocks_on_a_launcher_failure(tmp_path, rc):
    import subprocess
    stub = tmp_path / "hk"
    stub.write_text(f"#!/bin/sh\nexit {rc}\n")
    stub.chmod(0o755)
    r = subprocess.run(["/bin/sh", "-c", spawnpolicy.hook_command(str(stub))], capture_output=True, timeout=10)
    assert r.returncode == 0


def test_hook_command_with_the_real_launcher_and_a_usage_error_exits_0():
    import subprocess
    from pathlib import Path
    launcher = Path(__file__).resolve().parents[1] / "bin" / "herdr-kit"
    bad = subprocess.run([str(launcher), "spawn-policy", "no-such-action"], capture_output=True, timeout=30)
    assert bad.returncode == 2      # argparse: the exit an older hook command passed through as a refusal
    cmd = spawnpolicy.hook_command(str(launcher)).replace("spawn-policy hook", "spawn-policy no-such-action")
    r = subprocess.run(["/bin/sh", "-c", cmd], capture_output=True, timeout=30)
    assert r.returncode == 0 and r.stdout == b""
    old = f"{launcher} spawn-policy no-such-action; rc=$?; [ $rc -eq 2 ] && exit 2; exit 0"     # the 0.23.0 command
    assert subprocess.run(["/bin/sh", "-c", old], capture_output=True, timeout=30).returncode == 2


def _profile(tmp_path, name, command):
    d = tmp_path / name
    d.mkdir()
    hooks = {"PreToolUse": [{"matcher": "Agent", "hooks": [{"type": "command", "command": command}]}]}
    (d / "settings.json").write_text(json.dumps({"env": {"X": "secret"}, "hooks": hooks}))
    return d


def _doctor(policy, dirs):
    seen = []
    spawnpolicy.doctor_check(policy, dirs, lambda *a, **k: seen.append(a))
    return seen


def test_doctor_is_quiet_in_log_mode_and_with_a_blocking_hook(tmp_path):
    good = _profile(tmp_path, "p1", spawnpolicy.hook_command("/x/herdr-kit"))
    assert _doctor(POLICY, [tmp_path / "missing"]) == []
    assert _doctor({**POLICY, "mode": "enforce"}, [good]) == []


def test_doctor_warns_for_each_profile_without_the_hook(tmp_path):
    from herdr_kit.doctor import WARN
    good = _profile(tmp_path, "p1", spawnpolicy.hook_command("/x/herdr-kit"))
    d = tmp_path / "p2"
    d.mkdir()
    (d / "settings.json").write_text("{not json")
    (line,) = _doctor({**POLICY, "mode": "enforce"}, [good, d])
    assert line[0] == WARN and line[1] == (f"spawn policy: enforce is on but the Claude profile {d} runs no "
                                           "`spawn-policy hook`, so its agents' spawns are not refused")


def test_doctor_reads_settings_local_json(tmp_path):
    d = tmp_path / "p1"
    d.mkdir()
    hooks = {"PreToolUse": [{"matcher": "Agent", "hooks": [{"type": "command", "command": "/x spawn-policy hook"}]}]}
    hooks["PreToolUse"][0]["hooks"][0]["command"] += " || true"
    (d / "settings.local.json").write_text(json.dumps({"hooks": hooks}))
    assert _doctor({**POLICY, "mode": "enforce"}, [d]) == []


def test_doctor_warns_when_the_only_hook_is_async(tmp_path):
    from herdr_kit.doctor import WARN
    d = tmp_path / "p1"
    d.mkdir()
    hooks = {"PreToolUse": [{"matcher": "Agent", "hooks": [{"type": "command", "async": True,
                                                            "command": "/x spawn-policy hook || true"}]}]}
    (d / "settings.json").write_text(json.dumps({"env": {"X": "secret"}, "hooks": hooks}))
    (line,) = _doctor({**POLICY, "mode": "enforce"}, [d])
    assert line[0] == WARN and "is async, which cannot refuse a spawn" in line[1] and "secret" not in repr(line)


# --- review of #156 ---------------------------------------------------------------------------------------------

def test_cli_hook_prints_the_deny_and_exits_0(home, write_config, monkeypatch, capsys):
    from herdr_kit import cli
    write_config(ENFORCE.format(mode="enforce"))
    _as_agent(monkeypatch, "kb")
    monkeypatch.setattr("sys.stdin", io.StringIO(event(subagent_type="general-purpose", model="opus")))
    assert cli.main(["spawn-policy", "hook"]) == 0
    out = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
    assert out["permissionDecision"] == "deny" and "updatedInput" not in out
    assert out["permissionDecisionReason"].startswith("hk spawn-policy: Spawn general-purpose again")


def test_cli_hook_exits_0_on_an_allowed_spawn(home, write_config, monkeypatch):
    from herdr_kit import cli
    write_config(ENFORCE.format(mode="enforce"))
    _as_agent(monkeypatch, "kb")
    monkeypatch.setattr("sys.stdin", io.StringIO(event(subagent_type="general-purpose", model="sonnet")))
    assert cli.main(["spawn-policy", "hook"]) == 0


def test_hook_unreadable_catalog_never_refuses(home, write_config, monkeypatch, capsys):
    write_config(ENFORCE.format(mode="enforce"))
    _as_agent(monkeypatch, "kb")

    def boom():
        raise OSError("disk gone")
    monkeypatch.setattr(agentcatalog, "load", boom)
    assert spawnpolicy.hook(io.StringIO(event(subagent_type="reviewer"))) == 0
    assert capsys.readouterr().err == "hk spawn-policy hook: agent catalog: disk gone\n"
    (line,) = lines(home)
    assert line["refused"] is False and line["catalog_error"] is True


def test_refusal_effort_only_catalog_type_keeps_the_model_policy():
    pol = _pol(catalog_effort=["tuned"])
    assert _refused(pol, "kb", subagent_type="tuned", model="sonnet") is None
    assert _refused(pol, "kb", subagent_type="tuned", model="opus") == (
        'Spawn tuned again with model: "sonnet" (the subagent model policy for kb).')
    assert _refused(pol, "kb", subagent_type="tuned").startswith('Spawn tuned again with model: "sonnet"')
    assert _refused(pol, "kb", subagent_type="tuned", model="sonnet", effort="low") == (
        "tuned sets its own effort: spawn it again without the effort parameter.")


def test_hook_refusal_error_still_logs(home, write_config, monkeypatch, capsys):
    write_config(ENFORCE.format(mode="enforce"))
    _as_agent(monkeypatch, "kb")

    def boom(*a):
        raise RuntimeError("x")
    monkeypatch.setattr(spawnpolicy, "refusal", boom)
    assert spawnpolicy.hook(io.StringIO(event(model="opus"))) == 0
    (line,) = lines(home)
    assert line["refused"] is False


def test_hook_enforces_the_task_tool_name(home, write_config, monkeypatch, capsys):
    write_config(ENFORCE.format(mode="enforce"))
    _as_agent(monkeypatch, "kb")
    spawnpolicy.hook(io.StringIO(event(tool="Task", model="opus")))
    assert "deny" in capsys.readouterr().out


def test_hook_matches_enforce_agents_without_case(home, write_config, monkeypatch, capsys):
    write_config(ENFORCE.format(mode="enforce"))
    _as_agent(monkeypatch, "KB")
    spawnpolicy.hook(io.StringIO(event(model="opus")))
    assert "deny" in capsys.readouterr().out


def test_refusal_effort_and_model_in_one_instruction():
    assert _refused(_pol(catalog_effort=["tuned"]), "kb", subagent_type="tuned", model="opus", effort="low") == (
        'tuned sets its own effort: spawn it again without the effort parameter and with model: "sonnet" (the '
        "subagent model policy for kb).")


def test_refusal_agent_model_ignores_case():
    pol = _pol(agents={"kb": "haiku"})
    assert _refused(pol, "KB", model="sonnet") == (
        'Spawn general-purpose again with model: "haiku" (the subagent model policy for KB).')


def test_doctor_warns_for_the_0_23_0_command(tmp_path):
    from herdr_kit.doctor import WARN
    d = _profile(tmp_path, "p1", "/x/herdr-kit spawn-policy hook; rc=$?; [ $rc -eq 2 ] && exit 2; exit 0")
    (line,) = _doctor({**POLICY, "mode": "enforce"}, [d])
    assert line[0] == WARN and "does not end in `|| true`" in line[1]
    bare = _profile(tmp_path, "p2", "/x/herdr-kit spawn-policy hook")
    assert len(_doctor(POLICY, [bare])) == 1        # in log mode too: a usage error would still refuse


def test_doctor_counts_a_catch_all_or_task_matcher(tmp_path):
    for matcher in ("*", "Agent|Task"):
        d = tmp_path / matcher.replace("*", "star").replace("|", "_")
        d.mkdir()
        hooks = {"PreToolUse": [{"matcher": matcher, "hooks": [{"type": "command",
                                                                 "command": "/x spawn-policy hook || true"}]}]}
        (d / "settings.json").write_text(json.dumps({"hooks": hooks}))
        assert _doctor({**POLICY, "mode": "enforce"}, [d]) == [], matcher


def test_hook_hints_reviewer_only_where_it_is_defined(home, write_config, monkeypatch, capsys, tmp_path):
    write_config('version = 2\n[spawn_policy]\nmode = "enforce"\nenforce_agents = ["kb"]\ncatalog = ["reviewer"]\n')
    _as_agent(monkeypatch, "kb")
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "profile"))
    proj = tmp_path / "proj"

    def deny(cwd):
        e = json.loads(event(model="opus", description="review the diff"))
        spawnpolicy.hook(io.StringIO(json.dumps({**e, "cwd": str(cwd)})))
        return json.loads(capsys.readouterr().out)["hookSpecificOutput"]["permissionDecisionReason"]
    assert "spawn reviewer" not in deny(proj)
    (proj / ".claude" / "agents").mkdir(parents=True)
    (proj / ".claude" / "agents" / "reviewer.md").write_text("x")
    assert deny(proj).endswith("For a code review spawn reviewer, which sets its own model.")


def test_hook_refuses_even_when_the_log_cannot_be_written(home, write_config, monkeypatch, capsys):
    write_config(ENFORCE.format(mode="enforce"))
    _as_agent(monkeypatch, "kb")

    def full(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(spawnpolicy, "log", full)
    assert spawnpolicy.hook(io.StringIO(event(model="opus"))) == 0
    cap = capsys.readouterr()
    assert "deny" in cap.out and cap.err == "hk spawn-policy hook: log: disk full\n"


@pytest.mark.parametrize("matcher,counted", [("", True), ("*", True), (".*", True), ("Task", True),
                                             ("Agent|Task", True), ("^Ag", True), ("Ag", False),
                                             ("Bash", False), ("[", False)])
def test_doctor_matcher_is_a_regex_over_the_tool_name(matcher, counted):
    assert spawnpolicy._matches_agent(matcher) is counted


def test_enforce_agents_match_case_both_ways(home, write_config, monkeypatch, capsys):
    write_config('version = 2\n[spawn_policy]\nmode = "enforce"\nenforce_agents = ["KB"]\n')
    _as_agent(monkeypatch, "kb")
    spawnpolicy.hook(io.StringIO(event(model="opus")))
    assert "deny" in capsys.readouterr().out


def test_agents_that_differ_only_in_case_are_a_config_error(home, write_config):
    write_config('version = 2\n[spawn_policy.agents]\nkb = "haiku"\nKB = "opus"\n')
    with pytest.raises(config.ConfigError) as e:
        config.load(check_paths=False)
    assert "spawn_policy.agents.KB: the same agent as kb" in str(e.value)


def test_cli_help_says_enforce_refuses(capsys):
    from herdr_kit import cli
    with pytest.raises(SystemExit):
        cli.main(["--help"])
    assert "in enforce mode, refuses" in " ".join(capsys.readouterr().out.split())


# --- review of #158 ---------------------------------------------------------------------------------------------

def test_reviewer_visible_error_still_refuses(home, write_config, monkeypatch, capsys):
    write_config('version = 2\n[spawn_policy]\nmode = "enforce"\nenforce_agents = ["kb"]\ncatalog = ["reviewer"]\n')
    _as_agent(monkeypatch, "kb")

    real = spawnpolicy.Path.is_file

    def denied(self):
        if self.name == "reviewer.md":
            raise PermissionError("no access")
        return real(self)
    monkeypatch.setattr(spawnpolicy.Path, "is_file", denied)
    spawnpolicy.hook(io.StringIO(event(model="opus", description="review it")))
    out = json.loads(capsys.readouterr().out)["hookSpecificOutput"]
    assert out["permissionDecision"] == "deny" and "spawn reviewer" not in out["permissionDecisionReason"]


def test_reviewer_visible_in_the_profile_and_in_a_parent(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "profile"))
    proj = tmp_path / "proj"
    (proj / "sub").mkdir(parents=True)
    (proj / ".git").mkdir()
    assert spawnpolicy.reviewer_visible(str(proj / "sub")) is False
    (proj / ".claude" / "agents").mkdir(parents=True)
    (proj / ".claude" / "agents" / "reviewer.md").write_text("x")
    assert spawnpolicy.reviewer_visible(str(proj / "sub")) is True
    (tmp_path / "profile" / "agents").mkdir(parents=True)
    (tmp_path / "profile" / "agents" / "reviewer.md").write_text("x")
    assert spawnpolicy.reviewer_visible(None) is True


def test_reviewer_md_without_reviewer_in_the_catalog_gives_no_hint(home, write_config, monkeypatch, capsys, tmp_path):
    write_config(ENFORCE.format(mode="enforce"))
    _as_agent(monkeypatch, "kb")
    (tmp_path / ".claude" / "agents").mkdir(parents=True)
    (tmp_path / ".claude" / "agents" / "reviewer.md").write_text("x")
    e = json.loads(event(model="opus", description="review it"))
    spawnpolicy.hook(io.StringIO(json.dumps({**e, "cwd": str(tmp_path)})))
    assert "spawn reviewer" not in capsys.readouterr().out


@pytest.mark.parametrize("command,warn", [("/x spawn-policy hook || true", False), ("/x spawn-policy hook ||true", False),
                                          ("/x spawn-policy hook || :", False), ("/x spawn-policy hook || exit 0", False),
                                          ("/x spawn-policy hook || true;", False),
                                          ("/x spawn-policy hook; exit 2 || true", True),
                                          ("/x spawn-policy hook", True)])
def test_doctor_tail_that_swallows_failures(tmp_path, command, warn):
    d = _profile(tmp_path, "p1", command)
    assert bool(_doctor(POLICY, [d])) is warn, command


def test_doctor_mixed_hooks_across_settings_files(tmp_path):
    d = _profile(tmp_path, "p1", "/x spawn-policy hook || true")
    hooks = {"PreToolUse": [{"matcher": "Agent", "hooks": [{"type": "command", "command": "/x spawn-policy hook"}]}]}
    (d / "settings.local.json").write_text(json.dumps({"hooks": hooks}))
    (line,) = _doctor(POLICY, [d])
    assert "does not end in `|| true`" in line[1]


def test_review_hint_matches_przeglad():
    seen = _pol(catalog=["reviewer"], reviewer_visible=True)
    assert _refused(seen, "kb", model="opus", prompt="Przeglad zmian").endswith("sets its own model.")


def test_refusal_without_model_names_reviewer_for_a_review():
    seen = _pol(catalog=["reviewer"], reviewer_visible=True)
    text = _refused(seen, "kb", description="Review the diff")
    assert text.startswith('Spawn general-purpose again with model: "sonnet"')
    assert text.endswith(" For a code review spawn reviewer, which sets its own model.")
    assert "spawn reviewer" not in _refused(seen, "kb", description="Write the parser")


def test_shipped_judge_keeps_its_own_model():
    """The shipped judge sets its own model: a caller cannot downgrade it."""
    _catalog((agentcatalog.TEMPLATES.parent / "agents.toml.example").read_text())
    models, efforts, err = spawnpolicy.catalog_read()
    assert not err and "judge" in models and "judge" in efforts
    policy = {"mode": "enforce", "enforce_agents": ["x"], "default_model": "sonnet",
              "catalog": models, "catalog_effort": efforts, "agents": {}}
    assert spawnpolicy.refusal(policy, "x", {"subagent_type": "judge"}) is None
    text = spawnpolicy.refusal(policy, "x", {"subagent_type": "judge", "model": "sonnet"})
    assert text.startswith("judge sets its own model")
    assert spawnpolicy.decide(policy, "x", {"subagent_type": "judge", "model": "sonnet"})["action"] == "strip"


# --- outcomes: what each subagent run cost and whether it held ---------------------------------------------------

T0 = spawnpolicy.datetime(2026, 10, 27, 12, 0, tzinfo=spawnpolicy.UTC)
USAGE = {"input_tokens": 1000, "cache_creation_input_tokens": 2000, "cache_read_input_tokens": 30000,
         "output_tokens": 500}


def _iso(at):
    return at.isoformat().replace("+00:00", "Z")


def run(cdir, parent, aid, *, type_="Explore", desc="look around", tid=None, start=T0, texts=("done",),
        model="claude-sonnet-5-5", meta=True):
    d = cdir / "projects" / "-w" / parent / "subagents"
    d.mkdir(parents=True, exist_ok=True)
    out = [{"type": "user", "timestamp": _iso(start), "isSidechain": True, "message": {"role": "user", "content": "brief"}}]
    for i, text in enumerate(texts):
        out.append({"type": "assistant", "timestamp": _iso(start + spawnpolicy.timedelta(seconds=10 * (i + 1))),
                    "message": {"id": f"{aid}-m{i}", "model": model, "usage": USAGE,
                                "content": [{"type": "text", "text": text}]}})
    (d / f"agent-{aid}.jsonl").write_text("".join(json.dumps(x) + "\n" for x in out))
    if meta is True:
        meta = json.dumps({"agentType": type_, "description": desc, **({"toolUseId": tid} if tid else {})})
    if meta is not None:
        (d / f"agent-{aid}.meta.json").write_text(meta)


def logged(at, *, session="p1", type_="Explore", desc="look around", tid=None, agent="hq", asked="sonnet",
           effort=None):
    spawnpolicy.log({"session_id": session, "tool_use_id": tid, "agent": agent, "subagent_type": type_,
                     "description": desc, "asked": asked, "asked_effort": effort, "action": "keep"}, now=at)


@pytest.fixture
def prof(home, monkeypatch):
    cdir = home / ".claude"
    monkeypatch.setattr(spawnpolicy.spend, "config_dirs", lambda cfg: [str(cdir)])
    monkeypatch.setattr(spawnpolicy, "_now", lambda: T0 + spawnpolicy.timedelta(hours=1))
    return cdir


def outcomes_json(capsys, **kw):
    capsys.readouterr()
    assert spawnpolicy.outcomes(None, as_json=True, **kw) == 0
    return json.loads(capsys.readouterr().out)


def test_outcomes_joins_by_tool_use_id_and_prices_the_run(prof, capsys):
    run(prof, "p1", "a1", tid="toolu_1", texts=("working", "done"))
    logged(T0, tid="toolu_1", desc="other words", effort="low")
    out = outcomes_json(capsys)
    (g,) = out["groups"]
    assert (g["agent"], g["type"], g["model"], g["effort"], g["runs"]) == ("hq", "Explore", "claude-sonnet-5-5", "low", 1)
    assert g["cost"] == pytest.approx(2 * spawnpolicy.spend.weight("claude-sonnet-5-5", USAGE))
    assert g["outcomes"] == {"ok": 1, "verdict": 0, "blocked": 0, "empty": 0, "redo": 0} and out["unjoined"] == 0


def test_outcome_classes(prof):
    assert spawnpolicy.outcome("BLOCKED: no access") == "blocked"
    assert spawnpolicy.outcome("VERDICT: GO\nNEED-MORE: x") == "verdict"
    assert spawnpolicy.outcome("  NO-GO because") == "verdict"
    assert spawnpolicy.outcome("NO-GO\nBLOCKED: no access") == "blocked"
    assert spawnpolicy.outcome("") == "empty" and spawnpolicy.outcome(" \n") == "empty"
    assert spawnpolicy.outcome("done") == "ok"
    run(prof, "p1", "a1", texts=())
    (r,) = spawnpolicy.runs([str(prof)], (T0 - spawnpolicy.timedelta(days=1)).timestamp(), None)
    assert (r["outcome"], r["calls"], r["cost"], r["model"]) == ("empty", 0, 0, "?")


@pytest.mark.parametrize("later, desc, redo", [(10, "look around", True), (40, "look around", False),
                                                 (10, "something else", False)])
def test_redo_is_a_same_type_same_description_rerun_within_30_minutes(prof, later, desc, redo):
    run(prof, "p1", "a1", desc="Look Around")
    run(prof, "p1", "a2", desc=desc, start=T0 + spawnpolicy.timedelta(minutes=later))
    rows = {r["description"]: r for r in spawnpolicy.runs([str(prof)], (T0 - spawnpolicy.timedelta(days=1)).timestamp(), None)}
    first = rows["Look Around"]
    assert (first["outcome"] == "redo") is redo


def test_fallback_join_claims_each_line_once(prof, capsys):
    run(prof, "p1", "a1", start=T0)
    run(prof, "p1", "a2", start=T0 + spawnpolicy.timedelta(seconds=60))
    logged(T0, agent="hq")
    logged(T0 + spawnpolicy.timedelta(seconds=60), agent="other")
    out = outcomes_json(capsys)
    assert out["unjoined"] == 0
    assert sorted(g["agent"] for g in out["groups"]) == ["hq", "other"]



def test_fallback_join_gives_a_later_run_the_next_line_when_the_nearest_is_claimed(prof, capsys):
    run(prof, "p1", "a1", start=T0)
    run(prof, "p1", "a2", start=T0 + spawnpolicy.timedelta(seconds=20))
    logged(T0, agent="hq")
    logged(T0 + spawnpolicy.timedelta(seconds=60), agent="other")
    out = outcomes_json(capsys)
    assert out["unjoined"] == 0
    assert sorted(g["agent"] for g in out["groups"]) == ["hq", "other"]


def _append(cdir, parent, aid, *messages):
    f = cdir / "projects" / "-w" / parent / "subagents" / f"agent-{aid}.jsonl"
    with open(f, "a") as fh:
        for i, (model, content) in enumerate(messages):
            fh.write(json.dumps({"type": "assistant", "timestamp": _iso(T0 + spawnpolicy.timedelta(minutes=5, seconds=i)),
                                 "message": {"id": f"{aid}-x{i}", "model": model, "usage": USAGE,
                                             "content": content}}) + "\n")


def test_a_run_that_ends_mid_tool_or_on_an_error_or_with_empty_text_is_empty(prof):
    tool = [{"type": "tool_use", "id": "t", "name": "Bash", "input": {}}]
    run(prof, "p1", "a1", texts=("working on it",))
    _append(prof, "p1", "a1", ("claude-sonnet-5-5", tool))
    run(prof, "p1", "a2", desc="b", texts=("working on it",))
    _append(prof, "p1", "a2", ("<synthetic>", [{"type": "text", "text": "API Error: 500"}]))
    run(prof, "p1", "a3", desc="c", texts=("work", ""))
    run(prof, "p1", "a4", desc="d", texts=("working",))
    _append(prof, "p1", "a4", ("claude-sonnet-5-5", tool), ("claude-sonnet-5-5", [{"type": "text", "text": "done"}]))
    rows = {r["description"]: r["outcome"]
            for r in spawnpolicy.runs([str(prof)], (T0 - spawnpolicy.timedelta(days=1)).timestamp(), None)}
    assert rows == {"look around": "empty", "b": "empty", "c": "empty", "d": "ok"}


def test_runs_without_a_description_are_never_a_redo(prof):
    run(prof, "p1", "a1", meta=None)
    run(prof, "p1", "a2", meta="{", start=T0 + spawnpolicy.timedelta(minutes=5))
    rows = spawnpolicy.runs([str(prof)], (T0 - spawnpolicy.timedelta(days=1)).timestamp(), None)
    assert [r["outcome"] for r in rows] == ["ok", "ok"]

def test_outcomes_survive_missing_and_broken_meta(prof, capsys):
    run(prof, "p1", "a1", meta=None)
    run(prof, "p1", "a2", meta="{")
    out = outcomes_json(capsys)
    assert out["runs"] == 2 and {g["type"] for g in out["groups"]} == {"subagent"}
    assert {g["agent"] for g in out["groups"]} == {"-"}


@pytest.mark.parametrize("days", ["0", "-3"])
def test_outcomes_days_must_be_positive(prof, days):
    with pytest.raises(SystemExit, match="--days"):
        cli.main(["spawn-policy", "outcomes", "--days", days])


def test_outcomes_agent_filter(prof, capsys):
    run(prof, "p1", "a1", tid="t1")
    run(prof, "p1", "a2", tid="t2", type_="Plan", desc="plan it")
    logged(T0, tid="t1", agent="hq")
    logged(T0, tid="t2", agent="api", type_="Plan", desc="plan it")
    out = outcomes_json(capsys, agent="hq")
    assert [g["agent"] for g in out["groups"]] == ["hq"] and out["runs"] == 1


def test_outcomes_text_and_cli(prof, capsys):
    run(prof, "p1", "a1", tid="t1", texts=("BLOCKED: x",))
    logged(T0, tid="t1")
    from herdr_kit import cli
    assert cli.main(["spawn-policy", "outcomes", "--days", "3"]) == 0
    out = capsys.readouterr().out
    assert "hq  Explore  claude-sonnet-5-5" in out and "blocked 100%" in out


def test_a_judges_no_go_is_a_verdict_that_counts_as_held(prof, capsys):
    run(prof, "p1", "a1", tid="t1", type_="judge", desc="concur", texts=("NO-GO: the plan has no rollback",))
    run(prof, "p1", "a2", tid="t2", type_="judge", desc="concur 2", texts=("GO",))
    logged(T0, tid="t1", type_="judge", desc="concur")
    logged(T0, tid="t2", type_="judge", desc="concur 2")
    (g,) = outcomes_json(capsys)["groups"]
    assert g["outcomes"]["verdict"] == 1 and g["outcomes"]["ok"] == 1 and g["ok_share"] == 1.0
    assert spawnpolicy.outcomes(None) == 0
    assert capsys.readouterr().out.rstrip().endswith("2 subagent runs in the last 7 days, 0 without a spawn-log line")


# --- risk zone: a declared brief may ask for up to risk_model (the spawn risk-zone rule) ---------------

RISK = (ENFORCE.format(mode="enforce")
        + 'risk_model = "opus"\nrisk_zones = ["security", "data-migration"]\n')
BRIEF = "Implement the token check.\nrisk-zone: security tokens cross tenants\nEnd with RESULT."


def _hook(monkeypatch, capsys, **tool_input):
    _as_agent(monkeypatch, "kb")
    assert spawnpolicy.hook(io.StringIO(event(**tool_input))) == 0
    out = capsys.readouterr().out
    return json.loads(out)["hookSpecificOutput"]["permissionDecisionReason"] if out else None


def test_a_risk_zone_brief_may_ask_for_the_risk_model(home, write_config, monkeypatch, capsys):
    write_config(RISK)
    assert _hook(monkeypatch, capsys, subagent_type="general-purpose", model="opus", prompt=BRIEF) is None
    (line,) = lines(home)
    assert line["refused"] is False and line["action"] == "keep" and line["policy"] == "opus"
    assert line["risk_zone"] == "security" and line["risk_reason"] == "tokens cross tenants"


def test_the_zone_may_be_declared_in_the_description_and_without_case(home, write_config, monkeypatch, capsys):
    write_config(RISK)
    assert _hook(monkeypatch, capsys, model="opus", description="risk-zone: Data-Migration v3 schema",
                 prompt="x") is None


def test_a_cheaper_model_in_a_zone_still_passes(home, write_config, monkeypatch, capsys):
    write_config(RISK)
    assert _hook(monkeypatch, capsys, model="sonnet", prompt=BRIEF) is None


def test_no_model_above_the_risk_model(home, write_config, monkeypatch, capsys):
    write_config(RISK)
    why = _hook(monkeypatch, capsys, model="fable", prompt=BRIEF)
    assert 'model: "opus"' in why


def test_an_unset_model_in_a_zone_is_refused_naming_the_risk_model(home, write_config, monkeypatch, capsys):
    write_config(RISK)
    assert 'model: "opus"' in _hook(monkeypatch, capsys, prompt=BRIEF)


def test_an_unknown_zone_gives_no_exception_and_names_the_zones(home, write_config, monkeypatch, capsys):
    write_config(RISK)
    why = _hook(monkeypatch, capsys, model="opus", prompt="risk-zone: performance hot loop")
    assert 'model: "sonnet"' in why and "security, data-migration" in why
    (line,) = lines(home)
    assert line["risk_zone"] is None


def test_a_zone_word_inside_a_line_is_not_a_declaration(home, write_config, monkeypatch, capsys):
    write_config(RISK)
    assert 'model: "sonnet"' in _hook(monkeypatch, capsys, model="opus", prompt="see risk-zone: security in docs")


def test_without_risk_model_a_zone_changes_nothing(home, write_config, monkeypatch, capsys):
    write_config(ENFORCE.format(mode="enforce"))
    why = _hook(monkeypatch, capsys, model="opus", prompt=BRIEF)
    assert 'model: "sonnet"' in why and "risk-zone" not in why


def test_a_catalog_type_in_a_zone_is_stripped_as_before():
    policy = {**POLICY, "catalog": ["reviewer"], "risk_model": "opus", "risk_zones": ["security"]}
    d = spawnpolicy.decide(policy, "kb", {"subagent_type": "reviewer", "model": "opus", "prompt": BRIEF})
    assert d["action"] == "strip"


def test_a_risk_model_cheaper_than_the_agents_policy_does_not_lower_it():
    policy = {**POLICY, "agents": {"kb": "opus"}, "risk_model": "sonnet", "risk_zones": ["security"]}
    assert spawnpolicy.decide(policy, "kb", {"model": "opus", "prompt": BRIEF})["action"] == "keep"


@pytest.mark.parametrize("keys,error", [
    ('risk_model = "opus"\n', "risk_zones"),
    ('risk_zones = ["security"]\n', "risk_model"),
    ('risk_model = "opus"\nrisk_zones = []\n', "risk_zones"),
    ('risk_model = "opus"\nrisk_zones = ["two words"]\n', "risk_zones"),
    ('risk_model = "gpt"\nrisk_zones = ["security"]\n', "risk_model"),
])
def test_risk_keys_alone_or_malformed_are_a_config_error(home, write_config, keys, error):
    write_config('version = 2\n[spawn_policy]\n' + keys)
    with pytest.raises(config.ConfigError) as e:
        config.load(check_paths=False)
    assert f"spawn_policy.{error}" in str(e.value)


RISK_EFFORT = RISK + 'risk_effort = "medium"\n'


@pytest.mark.parametrize("effort", ["low", "medium"])
def test_the_zone_exception_with_an_effort_up_to_risk_effort_passes(home, write_config, monkeypatch, capsys, effort):
    write_config(RISK_EFFORT)
    assert _hook(monkeypatch, capsys, model="opus", effort=effort, prompt=BRIEF) is None
    assert lines(home)[0]["asked_effort"] == effort


@pytest.mark.parametrize("effort", [None, "high", "max"])
def test_the_zone_exception_without_or_above_risk_effort_is_refused(home, write_config, monkeypatch, capsys, effort):
    """An unset effort is the parent's, which may be high (2026-11-01 11:33: Opus in the zone runs on medium)."""
    write_config(RISK_EFFORT)
    extra = {"effort": effort} if effort else {}
    why = _hook(monkeypatch, capsys, model="opus", prompt=BRIEF, **extra)
    assert 'model: "opus"' in why and 'effort: "medium"' in why


def test_risk_effort_leaves_a_spawn_on_the_policy_model_alone(home, write_config, monkeypatch, capsys):
    write_config(RISK_EFFORT)
    assert _hook(monkeypatch, capsys, model="sonnet", effort="high", prompt=BRIEF) is None


def test_a_risk_model_ask_without_a_declaration_names_the_marker(home, write_config, monkeypatch, capsys):
    """A brief that says its zone in prose (2026-11-02 01:51 api-main: "RISK ZONE (security/auth: ...)") is
    refused like any other, and the refusal says how to declare the zone."""
    write_config(RISK_EFFORT)
    why = _hook(monkeypatch, capsys, model="opus", effort="medium",
                prompt="Task class: code, RISK ZONE (security/auth: OAuth). Opus, effort medium.")
    assert 'Spawn general-purpose again with model: "sonnet"' in why
    assert "`risk-zone: <zone> <reason>`" in why and "security, data-migration" in why
    assert 'up to opus with effort: "medium"' in why


def test_no_marker_hint_above_the_risk_model_or_without_a_model(home, write_config, monkeypatch, capsys):
    write_config(RISK_EFFORT)
    assert "risk-zone" not in _hook(monkeypatch, capsys, model="fable", prompt="x")
    assert "risk-zone" not in _hook(monkeypatch, capsys, prompt="x")


@pytest.mark.parametrize("keys,error", [
    ('risk_effort = "medium"\n', "risk_effort"),
    ('risk_model = "opus"\nrisk_zones = ["security"]\nrisk_effort = "huge"\n', "risk_effort"),
])
def test_risk_effort_without_risk_model_or_malformed_is_a_config_error(home, write_config, keys, error):
    write_config('version = 2\n[spawn_policy]\n' + keys)
    with pytest.raises(config.ConfigError) as e:
        config.load(check_paths=False)
    assert f"spawn_policy.{error}" in str(e.value)


# --- risk-zone audit: who declared a zone, why, and what the runs cost --------------------------------------------

def test_report_lists_the_risk_zone_declarations(home, monkeypatch, capsys):
    freeze(monkeypatch, "2026-11-01T12:00:00+00:00")
    zone = {"risk_zone": "auth", "risk_reason": "token refresh"}
    put(home, "log-2026-11.jsonl", [row("2026-11-01T10:00:00+00:00", action="keep", agent="main", **zone),
                                    row("2026-11-01T10:30:00+00:00", action="keep", agent="main", **zone),
                                    row("2026-11-01T11:00:00+00:00", action="refused", agent="main",
                                        risk_zone=None, risk_reason=None),
                                    row("2026-11-01T11:30:00+00:00", action="keep")])
    assert spawnpolicy.report(days=7, as_json=True) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["risk"] == [{"agent": "main", "risk_zone": "auth", "risk_reason": "token refresh", "asked": "opus",
                            "action": "keep", "count": 2}]
    assert out["rows"][0]["count"] == 2          # the rows keep their shape
    assert spawnpolicy.report(days=7) == 0
    assert "risk zone: 2  main  auth  asked opus  -> keep  (token refresh)" in capsys.readouterr().out


def test_report_without_risk_zones_has_an_empty_list_and_no_line(home, monkeypatch, capsys):
    freeze(monkeypatch, "2026-11-01T12:00:00+00:00")
    put(home, "log-2026-11.jsonl", [row("2026-11-01T10:00:00+00:00")])
    assert spawnpolicy.report(days=7, as_json=True) == 0
    assert json.loads(capsys.readouterr().out)["risk"] == []
    assert spawnpolicy.report(days=7) == 0
    assert "risk zone" not in capsys.readouterr().out


def test_outcomes_group_runs_by_risk_zone(prof, capsys):
    run(prof, "p1", "a1", tid="toolu_1", model="claude-opus-5-5")
    run(prof, "p1", "a2", tid="toolu_2", desc="other", start=T0 + spawnpolicy.timedelta(minutes=1))
    spawnpolicy.log({"session_id": "p1", "tool_use_id": "toolu_1", "agent": "main", "subagent_type": "Explore",
                     "description": "look around", "asked": "opus", "asked_effort": "medium", "action": "keep",
                     "risk_zone": "auth", "risk_reason": "token refresh"}, now=T0)
    logged(T0, tid="toolu_2", desc="other", agent="main")
    out = outcomes_json(capsys)
    zones = {g["model"]: g["risk_zone"] for g in out["groups"]}
    assert zones == {"claude-opus-5-5": "auth", "claude-sonnet-5-5": None}
    capsys.readouterr()
    assert spawnpolicy.outcomes(None) == 0
    text = capsys.readouterr().out
    assert "risk-zone auth" in text and text.count("risk-zone") == 1


# --- the pool of the calling agent (0.62.1, Task 6) -------------------------------------------------------------

WORK_PRIVATE = '''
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
[[session]]
name = "sp"
profile = "pp"
'''


def test_hook_writes_the_pool_of_the_calling_agent(home, write_config, monkeypatch):
    write_config(WORK_PRIVATE.format(home=home))
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setattr(spawnpolicy.inbox, "whoami", lambda timeout=None: ("sw", "Wanda"))
    spawnpolicy.hook(io.StringIO(event(model="opus")))
    assert lines(home)[-1]["pool"] == "work"
    monkeypatch.setattr(spawnpolicy.inbox, "whoami", lambda timeout=None: ("sp", "Pia"))
    spawnpolicy.hook(io.StringIO(event(model="opus")))
    assert lines(home)[-1]["pool"] == "private"
    monkeypatch.setattr(spawnpolicy.inbox, "whoami", lambda timeout=None: ("ghost", "Gus"))
    spawnpolicy.hook(io.StringIO(event(model="opus")))
    assert "pool" in lines(home)[-1] and lines(home)[-1]["pool"] is None       # not a configured session
    write_config('version = 2\n[spawn_policy]\nmode = "log"\nenforce_agents = "kb"\n')       # an unreadable config
    monkeypatch.setattr(spawnpolicy.inbox, "whoami", lambda timeout=None: ("sw", "Wanda"))
    spawnpolicy.hook(io.StringIO(event(model="opus")))
    assert "pool" in lines(home)[-1] and lines(home)[-1]["pool"] is None


def test_hook_writes_default_for_a_single_default_pool(home, write_config, monkeypatch):
    write_config('[[session]]\nname = "sw"\nenv = { CLAUDE_CONFIG_DIR = "%s/.claude_w" }\n' % home)
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setattr(spawnpolicy.inbox, "whoami", lambda timeout=None: ("sw", "Wanda"))
    spawnpolicy.hook(io.StringIO(event(model="opus")))
    assert lines(home)[-1]["pool"] == "default"
