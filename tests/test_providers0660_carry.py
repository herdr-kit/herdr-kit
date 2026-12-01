# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Carry items of the 0.66.0 providers work."""
import json
import subprocess

import pytest
from test_handoff import env  # noqa: F401, F811
from test_providers_models import errors_of, load, started  # noqa: F401
from test_providers_pinned import manual

from herdr_kit import compact, config, doctor, handoff, herdr, providers, reconcile, restart

SECRET = "sk-secret"


@pytest.fixture
def failing_herdr(home, monkeypatch):
    """A `herdr` binary that exits 1 with a fixed message (its own stderr is not what is under test)."""
    script = home / "failing-herdr"
    script.write_text('#!/bin/sh\necho "refused" >&2\nexit 1\n')
    script.chmod(0o755)
    monkeypatch.setenv("HERDR_BIN_PATH", str(script))
    return script


def test_a_failing_call_hides_every_env_value(failing_herdr):
    args = ("workspace", "create", "--env", f"OPENAI_KEY={SECRET}", "--env", "A=b")
    with pytest.raises(herdr.HerdrError) as e:
        herdr.call("sandbox", *args)
    text = str(e.value)
    assert "--env OPENAI_KEY=<hidden>" in text and "--env A=<hidden>" in text
    assert SECRET not in text and "=b" not in text


def test_a_timeout_text_hides_env_values_too(home, monkeypatch):
    def timed_out(*a, **kw):
        raise subprocess.TimeoutExpired(a[0], 1)
    monkeypatch.setattr(herdr.subprocess, "run", timed_out)
    with pytest.raises(herdr.HerdrError) as e:
        herdr.call("sandbox", "workspace", "create", "--env", f"OPENAI_KEY={SECRET}")
    assert "timed out" in str(e.value)
    assert "--env OPENAI_KEY=<hidden>" in str(e.value) and SECRET not in str(e.value)


def test_other_arguments_are_shown_unchanged(failing_herdr):
    assert herdr.shown(("agent", "prompt", "reviewer", "text with spaces")) == "agent prompt reviewer text with spaces"
    with pytest.raises(herdr.HerdrError) as e:
        herdr.call("sandbox", "agent", "prompt", "reviewer", "text")
    assert str(e.value).startswith("herdr agent prompt reviewer text failed: refused")


def test_shown_keeps_the_key_and_hides_a_value_without_a_key():
    assert herdr.shown(("--env", "KEY=a=b", "--cwd", "/home/user/x")) == "--env KEY=<hidden> --cwd /home/user/x"
    assert herdr.shown(("--env", "bare-secret")) == "--env <hidden>"
    assert herdr.shown(("--env",)) == "--env"


@pytest.fixture
def echoing_herdr(home, monkeypatch):
    """A `herdr` binary that exits 1 and echoes its whole argv, as a CLI naming the offending argument may."""
    script = home / "echoing-herdr"
    script.write_text('#!/bin/sh\necho "error: unexpected argument in: $*" >&2\nexit 1\n')
    script.chmod(0o755)
    monkeypatch.setenv("HERDR_BIN_PATH", str(script))
    return script


def test_an_echoed_env_value_in_the_cli_output_is_hidden(echoing_herdr):
    with pytest.raises(herdr.HerdrError) as e:
        herdr.call("sandbox", "workspace", "create", "--env", f"OPENAI_KEY={SECRET}", "--env=B=other-secret", "--no-focus")
    text = str(e.value)
    assert SECRET not in text and "other-secret" not in text
    assert text.count("OPENAI_KEY=<hidden>") == 2 and text.count("B=<hidden>") == 2      # the args and the echo
    assert text.endswith("--env OPENAI_KEY=<hidden> --env=B=<hidden> --no-focus")


def test_a_bare_env_token_in_the_cli_output_is_hidden(echoing_herdr):
    with pytest.raises(herdr.HerdrError) as e:
        herdr.call("sandbox", "workspace", "create", "--env", "bare-secret")
    assert "bare-secret" not in str(e.value)
    assert str(e.value) == ("herdr workspace create --env <hidden> failed: "
                            "error: unexpected argument in: workspace create --env <hidden>")


def test_a_short_bare_env_token_is_not_searched_for_in_the_output(echoing_herdr):
    with pytest.raises(herdr.HerdrError) as e:         # `x` would corrupt "unexpected" and "workspace"
        herdr.call("sandbox", "workspace", "create", "--env", "x")
    assert str(e.value).startswith("herdr workspace create --env <hidden> failed: error: unexpected argument in: ")
    assert str(e.value).endswith("workspace create --env x")        # shown hides it in the args, the output keeps `x`
    assert "unexpected" in str(e.value) and "<hidden>e" not in str(e.value)


@pytest.mark.parametrize("items, hidden, shown_keys", [
    (("A=xyz", "A=xyz123"), ("xyz",), ("A=<hidden>",)),                         # one item inside the other
    (("KEY=KEY",), ("KEY=KEY",), ("KEY=<hidden>",)),                             # the value is the key's name
    (("K=a.b*c(d)",), ("a.b*c(d)",), ("K=<hidden>",)),                          # regex characters are literal
])
def test_overlapping_equal_and_special_env_values_are_hidden(echoing_herdr, items, hidden, shown_keys):
    args = ["workspace", "create"] + [x for i in items for x in ("--env", i)]
    with pytest.raises(herdr.HerdrError) as e:
        herdr.call("sandbox", *args)
    text = str(e.value)
    assert all(h not in text for h in hidden)
    assert all(k in text for k in shown_keys)
    assert text.count("<hidden>") == 2 * len(items)                              # the args and the echo, each item once


def test_the_cli_output_without_env_is_appended_unchanged(echoing_herdr):
    with pytest.raises(herdr.HerdrError) as e:
        herdr.call("sandbox", "agent", "prompt", "reviewer", "KEY=visible")
    assert str(e.value) == ("herdr agent prompt reviewer KEY=visible failed: "
                            "error: unexpected argument in: agent prompt reviewer KEY=visible")


def test_a_short_env_value_does_not_corrupt_other_words(home, monkeypatch):
    script = home / "story-herdr"
    script.write_text('#!/bin/sh\necho "true story, FLAG=true"\nexit 1\n')
    script.chmod(0o755)
    monkeypatch.setenv("HERDR_BIN_PATH", str(script))
    with pytest.raises(herdr.HerdrError) as e:
        herdr.call("sandbox", "workspace", "create", "--env", "FLAG=true", "--env", "EMPTY=")
    assert str(e.value).endswith("failed: true story, FLAG=<hidden>")        # control: the bare word `true` stays


def test_the_single_token_env_form_is_hidden_and_a_lookalike_is_not():
    assert herdr.shown(("--env=KEY=sk-secret", "--cwd", "/home/user/x")) == "--env=KEY=<hidden> --cwd /home/user/x"
    assert herdr.shown(("--env=bare-secret",)) == "--env=<hidden>"
    assert herdr.shown(("--environment=KEY=visible",)) == "--environment=KEY=visible"       # control


def test_create_workspace_failure_reaches_the_log_without_the_value(failing_herdr, capsys):
    session = config.Session(name="sandbox", env={"OPENAI_KEY": SECRET})
    proj = config.Project(name="api-main", path="/home/user/api-main", agents=["reviewer"], agent="none", agent_args=[])
    cfg = type("Cfg", (), {"tab_label": "Agents"})()
    with pytest.raises(herdr.HerdrError) as e:
        reconcile.create_workspace(cfg, session, proj, dry=False)
    # the sinks: the exception text (the hooks toast shows `str(e)[:200]`, and the first 200 characters hold the
    # arguments) and the reconcile log
    seen = str(e.value) + capsys.readouterr().out
    assert SECRET not in seen and SECRET not in str(e.value)[:200]
    assert "--env OPENAI_KEY=<hidden>" in str(e.value) and "--env DISABLE_AUTO_UPDATE=<hidden>" in str(e.value)


# --- the pre-stop re-check reads every agent as the plan does ---------------------------------------------------------

def plan_of_manual(env, monkeypatch, **kw):  # noqa: F811
    """The plan `hk handoff` itself builds (`show` gets it before any refusal), ready for `run`."""
    plans = []
    monkeypatch.setattr(handoff, "show", lambda p, src, dst: plans.append(p))
    manual(env, dry_run=True, **kw)
    plans[0]["wait_minutes"] = 1
    return plans[0]


def codex(env, name, status="idle"):  # noqa: F811
    """A Codex agent in s1 (it has no state-file move: it stays and stops with s1); its pane id."""
    env.fake.add("s1", agents=[(name, status)])
    env.fake.agent("s1", name)["agent"] = "codex"
    return env.fake.agent("s1", name)["pane_id"]


def detached(p, monkeypatch):
    """The plan as the detached run reads it: through the plan file, in a process with no HERDR_* variable."""
    monkeypatch.setattr(handoff, "caller", lambda: (None, None))
    return json.loads(json.dumps(p))


def test_an_agent_that_appeared_working_after_the_plan_refuses(env):  # noqa: F811
    p = env.plan()
    env.fake.add("s1", agents=[("release-bot", "working")])
    assert handoff.run(config.load(), p) is False
    assert env.fake.stops() == [] and env.fake.started("s2") == []
    assert ("s1/release-bot: status working: only an idle agent "
            "(it appeared after the plan and would stop with s1)") in env.alarms[-1][1]


def test_an_agent_that_appeared_with_a_hold_refuses_too(env):  # noqa: F811
    p = env.plan()
    env.fake.add("s1", agents=[("release-bot", "idle")])
    restart.set_hold("s1/%s" % env.fake.agent("s1", "release-bot")["pane_id"], 30, "reviewer")
    assert handoff.run(config.load(), p) is False and env.fake.stops() == []
    assert "s1/release-bot: hold" in env.alarms[-1][1] and "it appeared after the plan" in env.alarms[-1][1]


def test_an_agent_that_appeared_idle_stops_with_the_session_and_is_logged(env):  # noqa: F811
    p = env.plan()
    env.fake.add("s1", agents=[("release-bot", "idle")])
    assert handoff.run(config.load(), p) is True and env.fake.stops() == ["s1"]
    assert "release-bot appeared in s1 after the plan; it stops with it" in compact.log_path().read_text()


def test_the_caller_that_stays_is_not_refused_for_working(env, monkeypatch):  # noqa: F811
    pane = codex(env, "reviewer", "working")
    codex(env, "sandbox", "working")
    monkeypatch.setattr(handoff, "caller", lambda: ("s1", pane))        # the pane the user ran `hk handoff` in
    p = plan_of_manual(env, monkeypatch)
    assert p["keep_idle"] == ["reviewer", "sandbox"]
    assert p["refusals"] == ["s1/sandbox: status working: only an idle agent (it stays and would stop with s1)"]
    p = detached(p, monkeypatch)                                        # the detached run has no HERDR_PANE_ID
    cfg = config.load()
    assert handoff.recheck(cfg, p) == "s1/sandbox: status working: only an idle agent (it stays and would stop with s1)"
    p.pop("here")                                                       # the control: no caller recorded, both refuse
    assert "s1/reviewer: status working: only an idle agent" in handoff.recheck(cfg, p)


def test_the_callers_own_hold_on_a_staying_pane_passes_the_recheck(env, monkeypatch):  # noqa: F811
    pane = codex(env, "reviewer")
    monkeypatch.setattr(handoff, "caller", lambda: ("s1", pane))
    p = plan_of_manual(env, monkeypatch)
    restart.set_hold(f"s1/{pane}", 60, "handoff")
    p = detached(p, monkeypatch)
    assert handoff.recheck(config.load(), p) == ""
    p.pop("here")                                                       # the control
    assert f"s1/reviewer: hold s1/{pane} (handoff)" in handoff.recheck(config.load(), p)


def test_plan_and_recheck_use_one_conditions_call_shape(env, monkeypatch):  # noqa: F811
    pane = codex(env, "reviewer", "working")
    monkeypatch.setattr(handoff, "caller", lambda: ("s1", pane))
    seen = {"plan": {}, "recheck": {}}
    where = ["plan"]
    real = handoff.conditions

    def spy(cfg, r, now, **kw):
        seen[where[0]][r["agent"]] = kw
        return real(cfg, r, now, **kw)
    monkeypatch.setattr(handoff, "conditions", spy)
    p = plan_of_manual(env, monkeypatch)
    env.fake.add("s1", agents=[("release-bot", "idle")])
    p = detached(p, monkeypatch)
    where[0] = "recheck"
    assert handoff.recheck(config.load(), p) == ""
    mine = {"own_holds": {f"s1/{pane}"}, "working_ok": True}
    assert seen["plan"]["reviewer"] == seen["recheck"]["reviewer"] == mine                      # the caller
    assert seen["plan"]["api"] == seen["recheck"]["release-bot"] == {"own_holds": (), "working_ok": False}   # the others
    assert set(seen["recheck"]) == {"reviewer", "release-bot"}


def test_the_plan_records_the_caller_only_when_something_stays(env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(handoff, "caller", lambda: ("s1", "w1:p1"))
    assert "here" not in plan_of_manual(env, monkeypatch) and "keep_idle" not in plan_of_manual(env, monkeypatch)
    codex(env, "sandbox")                                               # the control: an agent that stays
    assert plan_of_manual(env, monkeypatch)["here"] == ["s1", "w1:p1"]


# --- a model cannot start with '-' ---------------------------------------------------------------------------------------

@pytest.mark.parametrize("kind, project", [("codex", "cx"), ("gemini", "gm")])
@pytest.mark.parametrize("bad", ["-x", "--oss"])
def test_a_model_starting_with_a_dash_is_a_config_error_for_codex_and_gemini(load, errors_of, kind, project, bad):  # noqa: F811
    assert providers.get(kind).model_problem("model", bad) == \
        f"model = {bad!r}: a model name cannot start with '-' (it would be read as an option)"
    got = errors_of(**{project: f'model = "{bad}"'})
    assert got == [f"project '{project}'.model = {bad!r}: a model name cannot start with '-' (it would be read as an option)"]
    if kind == "codex":                                                       # a per-agent model is checked the same way
        got = errors_of(cx=f'models = {{ One = {{ model = "{bad}" }} }}')
        assert got == [f"project 'cx'.models.One.model = {bad!r}: a model name cannot start with '-' (it would be read as an option)"]


def test_a_model_with_a_dash_inside_and_claudes_check_are_unchanged(load, fake_herdr, errors_of):  # noqa: F811
    cfg = load(cx='model = "gpt-5.2"')                                       # the control: a name with a dash inside loads
    assert started(fake_herdr, cfg, "cx") == ("codex", ["-m", "gpt-5.2"])
    assert started(fake_herdr, load(gm='model = "gemini-3-pro"'), "gm") == ("gemini", ["-m", "gemini-3-pro"])
    assert providers.get("codex").model_problem("model", "a-b-") is None
    got = errors_of(api='model = "-x"')                                       # Claude: its own rule and text
    assert got == [f"project 'api'.{config._model_problem('model', '-x')}"] and "start with" not in got[0]
    assert errors_of(cx='model = "gpt 5"')[0].endswith("use a non-empty name without whitespace")


UNMAPPED = ('[[session]]\nname = "s1"\nenv = {{ CODEX_HOME = "{home}/.codex_x" }}\n'
            '[[project]]\nname = "oc"\npath = "{home}/oc"\nagent = "opencode"\nmodel = "sonnet"\n'
            '[[project]]\nname = "cx"\npath = "{home}/cx"\nagent = "codex"\nmodel = "sonnet"\n')


def test_model_unmapped_advice_depends_on_the_kind_having_a_model_flag(home, write_config, fake_herdr):  # noqa: F811
    for n in ("oc", "cx"):
        (home / n).mkdir()
    write_config(UNMAPPED.format(home=home))
    cfg = config.load()
    rows = {}

    def check(state, what, hint="", id=None, **kw):
        rows[id] = (state, what, hint)
    doctor.provider_checks(cfg, check)
    assert "model" not in providers.get("opencode").model_flags and "model" in providers.get("codex").model_flags
    state, what, hint = rows["model_unmapped:oc/oc:model"]
    assert state == doctor.WARN and "'sonnet' is a Claude model name, not passed to opencode" in what
    assert hint == "remove the model of this project: herdr-kit passes no model to opencode (use agent_args)"
    state, what, hint = rows["model_unmapped:cx/cx:model"]                    # the control: Codex has a model flag
    assert hint == "name a codex model, or remove the model of this project (Claude names are not codex's)"
