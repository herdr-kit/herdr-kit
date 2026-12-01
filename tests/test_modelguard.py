# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

import json

import pytest

from herdr_kit import config, herdr, modelguard

CONFIG = '''
[defaults]
model = "opus"
effort = "medium"

[[session]]
name = "s1"

[[project]]
name = "api"
path = "/"
agents = ["Dev", "Review"]
models = { "Review" = { model = "sonnet", effort = "high" } }
'''


@pytest.fixture
def cfg(write_config):
    write_config(CONFIG)
    return config.load()


def fleet(monkeypatch, agents):
    """Two running claude panes of s1; `agents` maps the pane to the argv of its claude process."""
    monkeypatch.setattr(herdr, "sessions", lambda: {"s1": {"running": True}})
    rows = [{"agent": "claude", "name": n, "pane_id": p, "agent_session": {"value": f"sid-{n}"}}
            for n, p in (("dev", "w1:p1"), ("review", "w1:p2"))]
    monkeypatch.setattr(herdr, "result", lambda s, *a, **k: {"agents": rows})
    return lambda s, pane: {"argv": agents[pane], "pid": 100 + len(pane)} if agents.get(pane) else None


def test_flags_read_both_spellings_and_the_last_wins():
    assert modelguard.flags(["claude", "--model", "opus", "--effort=low", "--model=sonnet"]) == \
        {"model": "sonnet", "effort": "low"}
    assert modelguard.flags(["claude", "-n", "x"]) == {"model": None, "effort": None}


def test_defaults_model_reaches_every_agent(cfg):
    assert modelguard.expected(cfg, "s1", "dev") == {"model": "opus", "effort": "medium"}
    assert modelguard.expected(cfg, "s1", "review") == {"model": "sonnet", "effort": "high"}


def test_sweep_flags_the_agent_without_model_and_the_wrong_model(cfg, monkeypatch):
    probe = fleet(monkeypatch, {"w1:p1": ["claude", "--effort", "medium"],
                                "w1:p2": ["claude", "--model", "claude-fable-5-2", "--effort", "high"]})
    rows = {r["agent"]: r for r in modelguard.sweep(cfg, probe)}
    assert "no --model" in rows["dev"]["problem"] and "profile default" in rows["dev"]["problem"]
    assert "sonnet configured" in rows["review"]["problem"] and "claude-fable-5-2" in rows["review"]["problem"]


def test_sweep_matching_flags_are_clean(cfg, monkeypatch):
    probe = fleet(monkeypatch, {"w1:p1": ["claude", "--model", "opus", "--effort", "medium"],
                                "w1:p2": ["claude", "--model=sonnet", "--effort=high"]})
    assert [r["problem"] for r in modelguard.sweep(cfg, probe)] == ["", ""]


def test_pane_without_a_claude_process_is_skipped(cfg, monkeypatch):
    probe = fleet(monkeypatch, {"w1:p1": ["claude", "--model", "opus", "--effort", "medium"]})
    assert [r["agent"] for r in modelguard.sweep(cfg, probe)] == ["dev"]


def test_note_alarms_once_per_process_and_problem(tmp_path, monkeypatch):
    monkeypatch.setattr(modelguard, "log", lambda *_a, **_k: None)
    sent = []
    row = {"session": "s1", "agent": "dev", "pid": 7, "problem": "model opus configured, the process runs x"}
    path = tmp_path / "mg.json"
    assert modelguard.note([row], lambda s, t: sent.append(t), path) == [row]
    assert modelguard.note([row], lambda s, t: sent.append(t), path) == []
    assert len(sent) == 1 and "hk restart dev --fresh" in sent[0]
    assert modelguard.note([{**row, "pid": 8}], lambda s, t: sent.append(t), path) != []      # a new process
    modelguard.note([{**row, "problem": ""}], lambda s, t: sent.append(t), path)              # fixed: forgotten
    assert json.loads(path.read_text()) == {}
    assert len(modelguard.note([row], lambda s, t: sent.append(t), path)) == 1                # and alarms again


def test_a_failing_alarm_is_not_retried(tmp_path, monkeypatch):
    monkeypatch.setattr(modelguard, "log", lambda *_a, **_k: None)
    row = {"session": "s1", "agent": "dev", "pid": 7, "problem": "p"}
    path = tmp_path / "mg.json"

    def boom(s, t):
        raise RuntimeError("no notification")
    assert modelguard.note([row], boom, path) == [row]
    assert modelguard.note([row], boom, path) == []


def test_tick_sweeps_at_most_every_five_minutes(cfg, monkeypatch, tmp_path):
    monkeypatch.setattr(modelguard, "log", lambda *_a, **_k: None)
    monkeypatch.setattr(modelguard, "root", lambda: tmp_path)
    monkeypatch.setattr(modelguard, "_last", [0.0])
    probe = fleet(monkeypatch, {"w1:p1": ["claude"], "w1:p2": ["claude", "--model", "sonnet", "--effort", "high"]})
    sent = []
    assert len(modelguard.tick(cfg, 1000.0, probe, lambda s, t: sent.append(t))) == 1
    assert modelguard.tick(cfg, 1100.0, probe, lambda s, t: sent.append(t)) == []
    assert len(sent) == 1


def test_unpinned_lists_agents_the_config_leaves_without_a_model(write_config):
    write_config(CONFIG.replace('model = "opus"\n', ""))
    assert modelguard.unpinned(config.load()) == ["api/Dev"]


def test_hk_models_exit_code_follows_the_sweep(cfg, monkeypatch, capsys):
    from herdr_kit import cli
    probe = fleet(monkeypatch, {"w1:p1": ["claude", "--effort", "medium"], "w1:p2": ["claude", "--model", "sonnet",
                                                                                      "--effort", "high"]})
    monkeypatch.setattr("herdr_kit.restart.claude_process", probe)
    with pytest.raises(SystemExit) as e:
        cli.cmd_models(None)
    assert e.value.code == 1 and "s1/dev" in capsys.readouterr().out


def test_doctor_row_names_agents_without_a_model(write_config):
    from herdr_kit import doctor
    rows = []
    write_config(CONFIG.replace('model = "opus"\n', ""))
    doctor.model_checks(config.load(), lambda state, what, hint="", id=None, unlocks=None, **k: rows.append((state, what)))
    assert "api/Dev" in rows[0][1] and rows[0][0] == doctor.WARN
    write_config(CONFIG)
    rows.clear()
    doctor.model_checks(config.load(), lambda state, what, hint="", id=None, unlocks=None, **k: rows.append((state, what)))
    assert rows[0][0] == doctor.OK


def test_an_explicit_model_the_config_does_not_name_is_flagged():
    got = {"model": "claude-fable-5-2", "effort": None}
    assert "no model configured" in modelguard.problem({"model": None, "effort": None}, got)
    assert modelguard.problem({"model": None, "effort": None}, {"model": None, "effort": None}) == ""


def test_note_forgets_agents_that_are_gone(tmp_path, monkeypatch):
    monkeypatch.setattr(modelguard, "log", lambda *_a, **_k: None)
    path = tmp_path / "mg.json"
    path.write_text(json.dumps({"s1/gone": "1:p", "s1/dev": "7:p"}))
    modelguard.note([{"session": "s1", "agent": "dev", "pid": 7, "problem": "p"}], lambda s, t: None, path)
    assert json.loads(path.read_text()) == {"s1/dev": "7:p"}


def transcript(tmp_path, sid, entries):
    d = tmp_path / "projects" / "-x"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{sid}.jsonl").write_text("\n".join(json.dumps(e) for e in entries) + "\n")


def reply(model, sidechain=False):
    return {"type": "assistant", "isSidechain": sidechain, "message": {"role": "assistant", "model": model}}


def test_live_model_is_the_newest_reply_of_the_main_conversation(tmp_path):
    transcript(tmp_path, "abc", [reply("claude-fable-5-2"), reply("claude-opus-5-5"), reply("claude-haiku-5-5", True),
                                 reply("<synthetic>"), {"type": "user", "message": {"role": "user"}}])
    assert modelguard.live_model(tmp_path, "abc") == "claude-opus-5-5"
    assert modelguard.live_model(tmp_path, "missing") is None
    assert modelguard.live_model(tmp_path, "") is None


def test_the_live_model_overrules_the_argv_in_both_directions():
    want = {"model": "opus", "effort": "medium"}
    inherited = {"model": None, "effort": "medium"}
    assert modelguard.problem(want, {**inherited, "live": "claude-opus-5-5"}) == ""       # switched in the session
    assert "runs claude-fable-5-2" in modelguard.problem(want, {**inherited, "live": "claude-fable-5-2"})
    assert "runs claude-fable-5-2" in modelguard.problem(want, {"model": "opus", "effort": "medium",
                                                                "live": "claude-fable-5-2"})
    assert modelguard.problem(want, {**inherited, "live": None}) != ""                    # no transcript: argv rule


def test_sweep_reads_the_live_model_of_each_agent(cfg, monkeypatch, tmp_path):
    probe = fleet(monkeypatch, {"w1:p1": ["claude", "--effort", "medium"],
                                "w1:p2": ["claude", "--model", "sonnet", "--effort", "high"]})
    seen = []
    live = lambda session, sid: (seen.append(sid), {"sid-dev": "claude-opus-5-5", "sid-review": "claude-sonnet-5-5"}[sid])[1]  # noqa: E731
    rows = {r["agent"]: r for r in modelguard.sweep(cfg, probe, live)}
    assert [r["problem"] for r in rows.values()] == ["", ""] and rows["dev"]["got"]["live"] == "claude-opus-5-5"
    assert sorted(seen) == ["sid-dev", "sid-review"]
