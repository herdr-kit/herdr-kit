# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

import json
import os
import re
import time
import tomllib
from datetime import datetime
from pathlib import Path

import pytest

from test_inputbox import DRAFT

from herdr_kit import activate, compact, config, crons, herdr, i18n, prechecks, restart

# herdr-kit ships no prechecks; this example config holds the ones earlier releases had built in.
EXAMPLE_PRECHECKS = Path(__file__).resolve().parents[1] / "docs" / "examples" / "restart-prechecks.toml"


def example(name, repo, timeout=None):
    """(ok, why) of the check `name` from docs/examples/restart-prechecks.toml, run in `repo`."""
    specs = tomllib.loads(EXAMPLE_PRECHECKS.read_text())["restart"]["prechecks"]
    return prechecks.run(specs, name, repo, timeout)


def test_launch_args_keep_flags_and_resume_this_conversation():
    argv = ["/usr/local/bin/claude", "--dangerously-skip-permissions", "-n", "Release-Bot", "--resume", "old", "-c"]
    assert restart.launch_args(argv, "sid") == ["--dangerously-skip-permissions", "-n", "Release-Bot", "--resume", "sid"]
    assert restart.launch_args(["claude", "--resume=old", "--model", "opus"], "s") == ["--model", "opus", "--resume", "s"]


OVR = ["--model", "sonnet", "--effort", "medium"]


def test_launch_args_override_replaces_model_and_effort():
    argv = ["claude", "--dangerously-skip-permissions", "--model=opus", "--effort", "high", "-n", "API", "--resume", "old"]
    assert restart.launch_args(argv, "new", OVR) == ["--dangerously-skip-permissions", "-n", "API", *OVR, "--resume", "new"]


def test_launch_args_single_flag_override_keeps_the_other_flag():
    argv = ["claude", "--model=opus", "--effort", "high", "--resume", "old"]
    assert restart.launch_args(argv, "new", ["--model", "sonnet"]) == ["--effort", "high", "--model", "sonnet", "--resume", "new"]


def test_launch_args_bare_trailing_flag_with_override():
    assert restart.launch_args(["claude", "-n", "API", "--effort"], "new", ["--effort", "low"]) == \
        ["-n", "API", "--effort", "low", "--resume", "new"]


def test_launch_args_override_on_argv_without_model():
    assert restart.launch_args(["claude", "-n", "API"], "new", OVR) == ["-n", "API", *OVR, "--resume", "new"]


def test_launch_args_override_replaces_a_name_value_flag():
    argv = ["claude", "--dangerously-skip-permissions", "--disallowedTools=Artifact", "-n", "API"]
    assert restart.launch_args(argv, "new", ["--disallowedTools=Artifact,Workflow"]) == \
        ["--dangerously-skip-permissions", "-n", "API", "--disallowedTools=Artifact,Workflow", "--resume", "new"]
    assert restart.launch_args(["claude", "-n", "API"], "new", ["--disallowedTools=Workflow"]) == \
        ["-n", "API", "--disallowedTools=Workflow", "--resume", "new"]


def test_launch_args_override_drops_every_value_of_a_variadic_flag():
    argv = ["claude", "--disallowedTools", "Artifact", "Workflow", "-n", "API"]
    assert restart.launch_args(argv, "new", ["--disallowedTools=A,B"]) == ["-n", "API", "--disallowedTools=A,B", "--resume", "new"]


@pytest.mark.parametrize("old", [["--disallowed-tools", "Artifact", "Workflow"], ["--disallowed-tools=Artifact"]])
def test_launch_args_override_drops_the_kebab_alias_of_a_flag(old):
    argv = ["claude", *old, "-n", "API"]
    assert restart.launch_args(argv, "new", ["--disallowedTools=A,B"]) == ["-n", "API", "--disallowedTools=A,B", "--resume", "new"]
    assert restart.launch_args(["claude", "--disallowedTools", "X"], "new", ["--disallowed-tools=A"]) == \
        ["--disallowed-tools=A", "--resume", "new"]


def test_launch_args_override_of_a_bare_flag_keeps_the_next_option():
    assert restart.launch_args(["claude", "--chrome", "-n", "API"], "new", ["--chrome=1"]) == \
        ["-n", "API", "--chrome=1", "--resume", "new"]


POINTER = "herdr-kit: your first prompt is in the file /s/prompts/c-a.txt. Read that file now and do what it says."
MOVED = "herdr-kit handoff: this agent moved from session a to b and starts a new conversation on purpose."


@pytest.mark.parametrize("argv", [
    ["claude", "--dangerously-skip-permissions", "-n", "A", POINTER],
    ["claude", "-n", "A", "--resume", "old", MOVED],
    ["claude", "-n", "A", "--add-dir=/r", MOVED],
])
def test_launch_args_drop_the_first_prompt_a_handoff_gave_the_old_process(argv):
    """hk handoff starts an agent with its continue prompt as the last argument (reconcile.start_agent): a restart
    must not send that old prompt again, to a resumed conversation or to a new one."""
    for fresh in (False, True):
        args = restart.launch_args(argv, "sid1", new_conversation=fresh)
        assert POINTER not in args and MOVED not in args and args[:2] in (["-n", "A"], ["--dangerously-skip-permissions", "-n"])


@pytest.mark.parametrize("argv", [["claude", "-n", "A"], ["claude", "-n", "Two Words"], ["claude", "-n", "A", "--debug"]])
def test_launch_args_keep_a_last_value_that_is_not_a_prompt(argv):
    assert restart.launch_args(argv, "sid1", new_conversation=True) == argv[1:]


@pytest.mark.parametrize("argv", [["claude", "--debug", "a prompt after a bare flag"], ["claude", "-n", "A", "oneword"]])
def test_launch_args_keep_a_prompt_the_shape_does_not_tell(argv):
    """The limit first_prompt names: herdr-kit never starts an agent this way; such a prompt is sent again."""
    assert restart.launch_args(argv, "sid1", new_conversation=True) == argv[1:]


def test_launch_args_without_override_unchanged():
    argv = ["claude", "--model", "opus", "--effort=high", "--resume", "old"]
    assert restart.launch_args(argv, "new") == ["--model", "opus", "--effort=high", "--resume", "new"]
    assert restart.launch_args(argv, "new", []) == ["--model", "opus", "--effort=high", "--resume", "new"]


def test_window():
    def at(hm):
        return datetime(2026, 10, 10, *map(int, hm.split(":"))).timestamp()
    assert restart.in_window(at("03:00")) and restart.in_window(at("05:29"))
    assert not restart.in_window(at("05:30")) and not restart.in_window(at("02:59"))


@pytest.fixture
def env(home, write_config, fake_herdr, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    cdir = home / ".claude_x"
    (cdir / "projects" / "-p").mkdir(parents=True)
    write_config(f'''
[[session]]
name = "s1"
env = {{ CLAUDE_CONFIG_DIR = "{cdir}" }}
[compact]
restart_precheck_required = ["rk-*"]
[[compact.rule]]
agents = ["rk-main"]
restart_precheck = "test -f {home}/clear"
''')
    night = datetime(2026, 10, 10, 3, 30).timestamp()
    row = {"session": "s1", "agent": "release-bot", "pane": "w1:p1", "sid": "sid1", "cdir": str(cdir), "status": "idle",
           "age_days": 8.0, "stale": ["x 1"]}
    transcript = cdir / "projects" / "-p" / "sid1.jsonl"
    state = home / "state.md"
    state.write_text("# state\n## Background tasks\n- cron abc\n")

    def iso(t):
        return datetime.fromtimestamp(t).astimezone().isoformat()

    class Env:
        cfg = config.load()
        now = night

        def rule(self, agent="release-bot"):
            return compact.rule_for(self.cfg.compact, "s1", agent)

        def write(self, entries):
            transcript.write_text("".join(json.dumps(e) + "\n" for e in entries))
    e = Env()
    e.row, e.iso, e.home, e.state = row, iso, home, state
    e.write([{"type": "user", "timestamp": iso(night - 3600), "message": {"content": "x"}}])
    return e


def test_refusals_cover_every_condition(env):
    r, cfg = env.row, env.cfg
    assert restart.refusals(cfg, r, env.rule(), env.now) == []
    busy = {**r, "status": "idle (background)"}
    assert "only an idle agent" in restart.refusals(cfg, busy, env.rule(), env.now)[0]
    young = {**r, "age_days": 2.0}
    assert "plugin age" in restart.refusals(cfg, young, env.rule(), env.now)[0]
    assert restart.refusals(cfg, young, env.rule(), env.now, reason="reload refused") == []
    day = env.now + 8 * 3600
    assert any("outside the window" in x for x in restart.refusals(cfg, r, env.rule(), day))
    assert restart.refusals(cfg, r, env.rule(), day, outside_window="monitor") == []
    env.write([{"type": "user", "timestamp": env.iso(env.now - 300), "message": {"content": "x"}}])
    assert any("idle 5 min" in x for x in restart.refusals(cfg, r, env.rule(), env.now))
    assert restart.refusals(cfg, r, env.rule(), env.now, recheck=True) == []          # idle time not rechecked


def test_rule_sets_min_idle_for_an_agent_woken_by_its_own_cron(env, write_config):
    # An agent with a 10-minute session cron is never idle for 15 minutes; its rule lowers the bar.
    cdir = env.row["cdir"]
    write_config(f'''
[[session]]
name = "s1"
env = {{ CLAUDE_CONFIG_DIR = "{cdir}" }}
[[compact.rule]]
agents = ["release-bot"]
restart_min_idle_minutes = 3
''')
    cfg = config.load()
    rule = compact.rule_for(cfg.compact, "s1", "release-bot")
    env.write([{"type": "user", "timestamp": env.iso(env.now - 300), "message": {"content": "x"}}])
    assert restart.refusals(cfg, env.row, rule, env.now) == []
    env.write([{"type": "user", "timestamp": env.iso(env.now - 120), "message": {"content": "x"}}])
    assert any("idle 2 min, needs 3" in x for x in restart.refusals(cfg, env.row, rule, env.now))
    assert any("needs 15" in x for x in restart.refusals(cfg, {**env.row, "agent": "other"},
                                                          compact.rule_for(cfg.compact, "s1", "other"), env.now))


def test_min_idle_must_be_a_positive_whole_number():
    for bad in (0, -1, 2.5, True, "5"):
        errors = []
        config.check_compact_fields({"restart_min_idle_minutes": bad}, "compact.rule[0]", errors)
        assert errors and "restart_min_idle_minutes" in errors[0]


def test_precheck_is_run_by_hk_and_required_agents_need_one(env):
    main = {**env.row, "agent": "rk-main"}
    assert any("restart_precheck exit 1" in x for x in restart.refusals(env.cfg, main, env.rule("rk-main"), env.now))
    (env.home / "clear").write_text("")
    assert restart.refusals(env.cfg, main, env.rule("rk-main"), env.now) == []
    other = {**env.row, "agent": "rk-koordynator"}                       # required, but no precheck in its rule
    assert restart.refusals(env.cfg, other, env.rule("rk-koordynator"), env.now) == [
        "restart_precheck_required, but its rule has no restart_precheck"]


def test_background_work_running_or_stale_refuses(env, monkeypatch):
    task = {"kind": "subagent", "id": "a1"}
    monkeypatch.setattr(compact, "background_tasks", lambda *a: ([task], []))
    assert restart.refusals(env.cfg, env.row, env.rule(), env.now) == ["background work: subagent a1"]
    monkeypatch.setattr(compact, "background_tasks", lambda *a: ([], [task]))      # stale counts too
    assert restart.refusals(env.cfg, env.row, env.rule(), env.now) == ["background work: subagent a1"]


def test_any_hold_refuses_but_the_restarts_own(env, monkeypatch):
    holds = {"s1/w1:p1@w0:p1": {"until": env.now + 600, "reason": "hq"},
             "s1/w1:p1@hk-restart": {"until": env.now + 600, "reason": "restart"},
             "s1/w1:p10": {"until": env.now + 600, "reason": "another pane"}}
    monkeypatch.setattr(compact, "holds", lambda: holds)
    assert restart.refusals(env.cfg, env.row, env.rule(), env.now, own_hold="s1/w1:p1@hk-restart") == [
        "hold s1/w1:p1@w0:p1 (hq)"]


LAST_WAITS = []         # the sleeps of the last flow() run


def flow(env, monkeypatch, ready="READY-FOR-RESTART id={id} state={state}", resumed=True, start_ok=True,
         exits=True, recheck=(), new_cwd="/p", new_argv=("claude", "-n", "Release-Bot", "--resume", "sid1"),
         lines=None, before=None, after=None, start_errors=(), terminal="term_1", rename_fails=False,
         after_clear_errors=(), fresh=False, screens=()):
    """Run restart() with herdr and the transcript replies faked; returns (result, herdr calls, log). With `lines`
    (the transcript_lines fixture): `before` the jobs of a CronList after the prepare prompt, `after` those of the
    CronList in the new conversation after RESUMED (None: no CronList there). `screens`: what the input-box looks
    before the prompts see, in turn (an empty box after them)."""
    clock, waited = [env.now], []
    for mod in (restart, crons):
        monkeypatch.setattr(mod.time, "time", lambda: clock[0])
        monkeypatch.setattr(mod.time, "sleep", lambda s: waited.append(s) or clock.__setitem__(0, clock[0] + s))
    for k in ("READY_MINUTES", "RESUMED_MINUTES"):
        monkeypatch.setattr(restart, k, 0)
    monkeypatch.setattr(activate, "rows", lambda cfg, now=None, only=None: [env.row])
    checks = []

    def refusals(cfg, r, rule, now, reason=None, outside_window=None, own_hold=None, recheck_=False, **kw):
        checks.append(kw.get("recheck", recheck_))
        return list(recheck) if kw.get("recheck", recheck_) else []
    monkeypatch.setattr(restart, "refusals", refusals)
    state = {"exited": False, "started": False}

    def processes(sname, pane):
        if state["started"]:
            return [{"argv": list(new_argv), "argv0": "claude", "cwd": new_cwd}]
        if state["exited"]:
            return [{"name": "zsh", "cwd": "/p"}]
        return [{"argv": ["claude", "-n", "Release-Bot"], "argv0": "claude", "cwd": "/p"}]
    monkeypatch.setattr(restart, "processes", processes)
    calls, logged, errors = [], [], list(start_errors)
    monkeypatch.setattr(compact, "log", logged.append)
    monkeypatch.setattr(compact, "alarm", lambda s, text: logged.append({"action": "ALARM", "reason": text}))
    ident, looks = {}, list(screens)

    def call(sname, *args, **kw):
        if args[:2] == ("agent", "read") and "ansi" in args:
            return looks.pop(0) if looks else ""      # herdr.prompt looks at the input box first (tests/test_inputbox.py)
        calls.append(args)
        if args[:2] == ("agent", "prompt"):
            m = re.search(r"id=([0-9a-f]{6})", args[3])
            if m:
                ident["id"] = m.group(1)
            if args[3] == "/exit" and exits:
                state["exited"] = True
            if lines and before is not None and "READY-FOR-RESTART" in args[3]:
                with open(Path(env.row["cdir"]) / "projects" / "-p" / "sid1.jsonl", "a") as fh:
                    fh.write("\n".join(lines.cronlist(clock[0] + 1, before)) + "\n")
            if lines and "RESUMED" in args[3]:
                new = Path(env.row["cdir"]) / "projects" / "-p" / "new.jsonl"
                entries = lines.said(clock[0] + 1, f"RESUMED id={ident['id']}", end=False)
                entries += (lines.cronlist(clock[0] + 2, after) if after is not None else []) + lines.said(clock[0] + 3, "ok")
                new.write_text("\n".join(entries) + "\n")
                os.utime(new, (clock[0] + 5, clock[0] + 5))
        if args[:2] == ("agent", "rename") and args[-1] == "--clear":
            if rename_fails:
                raise herdr.HerdrError('{"error":{"code":"agent_not_found"}}')
            errors[:] = list(after_clear_errors)     # the name is free again
        if args[:2] == ("pane", "get"):
            return {"result": {"pane": {"pane_id": args[2], "terminal_id": terminal}}}
        if args[:2] == ("agent", "start"):
            if not start_ok:
                raise herdr.HerdrError("timeout")
            if errors:
                raise herdr.HerdrError(errors.pop(0))
            state["started"] = True
        return ""
    monkeypatch.setattr(herdr, "call", call)

    def answer(cdir, sid, rx, since):
        text = (ready if sid else ("RESUMED id={id} state=x" if resumed else "")).format(id=ident.get("id"),
                                                                                       state=env.state)
        return rx.search(text)
    monkeypatch.setattr(restart, "answer", answer)
    ok = restart.restart(env.cfg, "release-bot", new_conversation=fresh)
    LAST_WAITS[:] = waited
    return ok, calls, [e["action"] for e in logged], checks


def test_restart_flow_prepares_rechecks_exits_starts_with_resume_and_verifies(env, monkeypatch):
    ok, calls, actions, checks = flow(env, monkeypatch)
    assert ok
    assert [c[:2] for c in calls] == [("agent", "prompt"), ("agent", "prompt"), ("agent", "start"), ("agent", "prompt")]
    assert calls[1][3] == "/exit" and calls[2][-3:] == ("Release-Bot", "--resume", "sid1")
    assert "CronList" in calls[3][3] and "/clear" not in calls[3][3]            # restart wording, not /clear
    assert actions == ["restart_prepare", "restart_crons", "restart_exit", "restarted"]
    assert checks == [False, True]                                              # checked again before /exit
    assert not compact.holds()                                                  # the restart's own hold is gone


def test_restart_passes_configured_model(env, monkeypatch, write_config):
    write_config('''
[[project]]
name = "x"
path = "/"
agents = ["Release-Bot"]
model = "sonnet"
''')
    env.cfg = config.load()
    ok, calls, *_ = flow(env, monkeypatch, new_argv=("claude", "-n", "Release-Bot", "--model", "sonnet", "--resume", "sid1"))
    start = next(c for c in calls if c[:2] == ("agent", "start"))
    assert ok
    assert start[start.index("--model") + 1] == "sonnet" and start[-2:] == ("--resume", "sid1")


@pytest.mark.parametrize("kw, why", [
    ({"ready": "DEFER-RESTART id={id} reason=deploy"}, "deferred"),
    ({"ready": ""}, "no READY"),                                               # READY timeout
    ({"ready": "READY-FOR-RESTART id={id} state=/nope.md"}, "not readable"),
    ({"recheck": ["hold s1/w1:p1@w0:p1 (hq)"]}, "changed before /exit"),       # TOCTOU
])
def test_restart_stops_before_exit(env, monkeypatch, capsys, kw, why):
    ok, calls, actions, _ = flow(env, monkeypatch, **kw)
    assert not ok and "/exit" not in [c[-1] for c in calls] and actions[-1] == "restart_stopped"
    assert why in capsys.readouterr().out


def test_restart_over_a_draft_stops_before_anything_is_typed(env, monkeypatch, capsys):
    ok, calls, actions, _ = flow(env, monkeypatch, screens=[DRAFT])
    assert not ok and [c for c in calls if c[:2] == ("agent", "prompt")] == []
    assert actions == ["restart_stopped"] and "unsent text in the input box" in capsys.readouterr().out
    assert not compact.holds()                                                  # the restart's own hold is gone


def test_restart_stops_when_a_draft_appears_before_exit(env, monkeypatch, capsys):
    ok, calls, actions, _ = flow(env, monkeypatch, screens=["", DRAFT])
    typed = [c[3] for c in calls if c[:2] == ("agent", "prompt")]
    assert not ok and len(typed) == 1 and "READY-FOR-RESTART" in typed[0] and "/exit" not in typed
    assert actions[-1] == "restart_stopped" and "unsent text in the input box before /exit" in capsys.readouterr().out
    assert not compact.holds()


def test_ready_needs_the_background_section(env, monkeypatch, capsys):
    env.state.write_text("# state without the section\n")
    ok, calls, actions, _ = flow(env, monkeypatch)
    assert not ok and actions[-1] == "restart_stopped" and "Background tasks" in capsys.readouterr().out


DIALOG = """  Background work is running
  The following will stop when you exit:

  scheduled task · Runs once in 4h · test cron
{extra}
  ❯ 1. Exit and stop tasks
    2. Move to background and exit
    3. Stay
"""


@pytest.mark.parametrize("tasks, extra, key, want, action", [
    (([], []), "", "enter", True, "restart_exit_confirmed"),                          # crons only
    (([{"kind": "subagent", "id": "a1"}], []), "", "esc", None, "restart_aborted_background"),
    (([], [{"kind": "shell", "id": "b1"}]), "", "esc", None, "restart_aborted_background"),   # stale too
    (([], []), "  shell · sleep 180", "esc", None, "restart_aborted_background"),     # listed, not in transcript
])
def test_exit_dialog_picks_exit_only_for_crons(env, monkeypatch, tasks, extra, key, want, action):
    shown = [DIALOG.format(extra=extra)]
    monkeypatch.setattr(activate, "pane_text", lambda s, a, lines=80: shown[0])
    monkeypatch.setattr(compact, "background_tasks", lambda *a: tasks)
    keys, logged = [], []
    monkeypatch.setattr(compact, "log", logged.append)
    monkeypatch.setattr(compact, "alarm", lambda s, text: logged.append({"action": "ALARM"}))
    monkeypatch.setattr(herdr, "call", lambda s, *a, **k: keys.append(a) or shown.__setitem__(0, ""))
    monkeypatch.setattr(restart, "wait_shell", lambda s, p, seconds=60: not shown[0])
    assert restart.confirm_exit(env.row, env.rule()) is want
    assert keys == [("agent", "send-keys", "release-bot", key)] and logged[0]["action"] == action
    assert (logged[-1]["action"] == "ALARM") is (want is None)


@pytest.mark.parametrize("label, said", [(None, "hk restart"), ("hk migrate", "hk migrate")])
def test_the_exit_dialog_alarm_is_worded_with_the_label_hk_restart_by_default(env, monkeypatch, label, said):
    shown = [DIALOG.format(extra="")]
    monkeypatch.setattr(activate, "pane_text", lambda s, a, lines=80: shown[0])
    monkeypatch.setattr(compact, "background_tasks", lambda *a: ([{"kind": "subagent", "id": "a1"}], []))
    monkeypatch.setattr(compact, "log", lambda row: None)
    alarms = []
    monkeypatch.setattr(compact, "alarm", lambda s, text: alarms.append(text))
    monkeypatch.setattr(herdr, "call", lambda s, *a, **k: None)
    assert restart.confirm_exit(env.row, env.rule(), **({"label": label} if label else {})) is None
    assert alarms == [f"{said} release-bot: aborted at /exit, background work: subagent a1"]


def test_resume_prompt_lists_crons_first():
    for lang, dup in (("en", "without duplicates"), ("pl", "bez duplikatów")):
        tail = restart.defaults(lang)["resume_tail_template"]
        assert "CronList" in tail and dup in tail


@pytest.mark.parametrize("kw", [
    {"exits": False},                                   # claude does not exit
    {"start_ok": False},                                # herdr agent start fails
    {"resumed": False},                                 # no RESUMED
    {"new_cwd": "/elsewhere"},                          # the new process is somewhere else
    {"new_argv": ("claude", "--resume", "sid1")},       # flags lost
])
def test_every_failure_after_exit_alarms(env, monkeypatch, kw):
    ok, calls, actions, _ = flow(env, monkeypatch, **kw)
    assert not ok and actions[-2:] == ["restart_failed", "ALARM"]


def taken(pane="w1:p1", term="term_1", status="Done"):
    """Herdr's refusal of `agent start` for a name another agent record still holds."""
    return ('{"error":{"code":"agent_name_taken","message":"agent name release-bot is already used; candidates: '
            f'terminal_id={term} pane_id={pane} workspace_id=w1 tab_id=w1:t1 cwd=/p status={status}"}},'
            '"id":"cli:agent:start"}')


def test_a_name_held_by_this_panes_ended_agent_is_waited_for_then_cleared(env, monkeypatch):
    ok, calls, actions, _ = flow(env, monkeypatch, start_errors=[taken()] * 20)
    assert ok
    renames = [c for c in calls if c[:2] == ("agent", "rename")]
    starts = [c for c in calls if c[:2] == ("agent", "start")]
    assert renames == [("agent", "rename", "w1:p1", "--clear")]
    assert len(starts) == 2 + len(restart.NAME_WAITS) and "restart_name_cleared" in actions
    assert [w for w in LAST_WAITS if w in restart.NAME_WAITS] == [5, 10, 15]


@pytest.mark.parametrize("kw", [
    {"rename_fails": True},                                  # the name cannot be taken off
    {"after_clear_errors": ["agent_pane_busy"]},             # the start after the clear fails
])
def test_a_failure_while_freeing_the_name_fails_the_restart(env, monkeypatch, kw):
    ok, calls, actions, _ = flow(env, monkeypatch, start_errors=[taken()] * 20, **kw)
    assert not ok and actions[-2:] == ["restart_failed", "ALARM"]


def holder_env(monkeypatch, pane_reply, claude=None):
    monkeypatch.setattr(restart, "claude_process", lambda s, p: claude)
    monkeypatch.setattr(herdr, "call", lambda s, *a, **k: pane_reply() if callable(pane_reply) else pane_reply)
    return {"session": "s1", "pane": "w1:p1", "agent": "release-bot"}


PANE = {"result": {"pane": {"pane_id": "w1:p1", "terminal_id": "term_1"}}}


def test_the_pane_s_own_ended_record_is_the_only_holder_cleared(monkeypatch):
    assert restart.own_ended_holder(holder_env(monkeypatch, PANE), taken())
    assert restart.own_ended_holder(holder_env(monkeypatch, PANE), taken(status="done"))


def test_two_candidates_are_never_cleared_even_when_one_has_no_status(monkeypatch):
    two = taken().replace("status=Done", "status=Done; terminal_id=term_9 pane_id=w9:p1 workspace_id=w9")
    assert not restart.own_ended_holder(holder_env(monkeypatch, PANE), two)


def test_a_claude_in_the_pane_keeps_the_name(monkeypatch):
    assert not restart.own_ended_holder(holder_env(monkeypatch, PANE, claude={"argv": ["claude"]}), taken())


def boom():
    raise herdr.HerdrError("down")


@pytest.mark.parametrize("reply", [boom, {"result": {"pane": {"pane_id": "w1:p1"}}}, "not json", None])
def test_a_pane_whose_terminal_cannot_be_read_keeps_the_name(monkeypatch, reply):
    assert not restart.own_ended_holder(holder_env(monkeypatch, reply), taken())


def test_a_name_released_while_waiting_needs_no_clear(env, monkeypatch):
    ok, calls, actions, _ = flow(env, monkeypatch, start_errors=[taken()])
    assert ok and not [c for c in calls if c[:2] == ("agent", "rename")]
    assert [c[:2] for c in calls].count(("agent", "start")) == 2 and actions[-1] == "restarted"


@pytest.mark.parametrize("holder", [
    {"pane": "w9:p1"},                  # a live agent in another pane
    {"term": "term_old"},               # another terminal than the pane's own
    {"status": "Working"},              # the record has not ended
])
def test_a_name_held_by_anything_else_is_never_cleared(env, monkeypatch, holder):
    ok, calls, actions, _ = flow(env, monkeypatch, start_errors=[taken(**holder)] * 20)
    assert not ok and not [c for c in calls if c[:2] == ("agent", "rename")]
    assert [c[:2] for c in calls].count(("agent", "start")) == 1 and actions[-2:] == ["restart_failed", "ALARM"]


def test_refuses_a_claude_started_under_another_name(env, monkeypatch, capsys):
    monkeypatch.setattr(activate, "rows", lambda cfg, now=None, only=None: [env.row])
    monkeypatch.setattr(restart, "refusals", lambda *a, **k: [])
    monkeypatch.setattr(restart, "processes", lambda s, p: [{"argv": ["/opt/claude-dev/claude"], "argv0": "claude-dev"}])
    assert restart.restart(env.cfg, "release-bot") is False
    assert "would not start again" in capsys.readouterr().out


def test_answer_reads_only_the_agents_own_text(env):
    rx = re.compile(r"READY-FOR-RESTART\s+id=abc123\s+state=\S+")
    env.write([
        {"type": "user", "timestamp": env.iso(time.time()), "message": {"content": "READY-FOR-RESTART id=abc123 state=<x>"}},
        {"type": "assistant", "timestamp": env.iso(time.time()),
         "message": {"content": [{"type": "text", "text": "ok\nREADY-FOR-RESTART id=abc123 state=/tmp/s.md"}]}}])
    assert restart.answer(env.row["cdir"], "sid1", rx, time.time() - 60).group(0).endswith("/tmp/s.md")
    env.write([{"type": "user", "timestamp": env.iso(time.time()),
                "message": {"content": "READY-FOR-RESTART id=abc123 state=/tmp/s.md"}}])
    assert restart.answer(env.row["cdir"], "sid1", rx, time.time() - 60) is None


def transcripts_with_resumed(tmp_path):
    for n, text in (("a", "nothing"), ("b", "RESUMED id=abc123")):
        f = tmp_path / "projects" / f"-{n}" / f"{n}.jsonl"
        f.parent.mkdir(parents=True)
        f.write_text(json.dumps({"type": "assistant", "timestamp": "2099-01-01T00:00:00Z",
                                 "message": {"content": [{"type": "text", "text": text}]}}) + "\n")
    return re.compile(r"RESUMED id=abc123")


@pytest.mark.parametrize("call", ["stat", "open"])
def test_answer_skips_a_transcript_that_vanishes_mid_scan(tmp_path, monkeypatch, call):
    """2026-10-28 12:54: a subagent transcript was listed by glob and gone by os.stat; the FileNotFoundError ended
    the whole start phase of a fleet handoff."""
    rx = transcripts_with_resumed(tmp_path)
    real = getattr(restart.os, call) if call == "stat" else open
    gone = str(tmp_path / "projects" / "-a" / "a.jsonl")

    def flaky(path, *a, **k):
        if str(path) == gone:
            raise FileNotFoundError(path)
        return real(path, *a, **k)
    if call == "stat":
        monkeypatch.setattr(restart.os, "stat", flaky)
    else:
        monkeypatch.setattr("builtins.open", flaky)
    assert restart.answer(str(tmp_path), None, rx, 0).group(0) == "RESUMED id=abc123"


def test_answer_skips_an_unreadable_transcript(tmp_path, monkeypatch):
    rx = transcripts_with_resumed(tmp_path)

    def denied(path, *a, **k):
        raise PermissionError(path)
    monkeypatch.setattr("builtins.open", denied)
    assert restart.answer(str(tmp_path), None, rx, 0) is None


def test_log_carries_version_and_sha(env, monkeypatch):
    logged = []
    monkeypatch.setattr(compact, "log", logged.append)
    restart.log(env.row, "restarted", "x")
    assert re.search(r"\(herdr-kit \S+ \S+\)$", logged[0]["reason"])


# restart-precheck with the example checks: fail closed on anything it cannot read


@pytest.fixture
def repo(tmp_path, monkeypatch):
    (tmp_path / "rk").mkdir()
    (tmp_path / "rk" / "mise.toml").write_text("")
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    out = tmp_path / "out"

    def mise(stdout, code=0, sleep=0):
        out.write_text(stdout)
        (bin_ / "mise").write_text(f"#!/bin/sh\nsleep {sleep}\ncat {out}\nexit {code}\n")
        (bin_ / "mise").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_}:/usr/bin:/bin")
    mise.dir = tmp_path / "rk"
    return mise


@pytest.mark.parametrize("stdout, code, ok, why", [
    ('{"trains": [], "prodGate": null}', 0, True, "clear"),
    ('{"trains": [{"id": "t1", "stage": "stage0"}], "prodGate": null}', 0, True, "clear"),
    ('{"trains": [{"id": "t1", "stage": "staging"}], "prodGate": null}', 0, False, "in staging"),
    ('{"trains": [{"id": "t1", "stage": "prod"}], "prodGate": null}', 0, False, "in prod"),
    ('{"trains": [], "prodGate": {"train": "t1"}}', 0, False, "prodGate is set"),
    ('{"trains": [{"id": "t1"}], "prodGate": null}', 0, False, "without a readable stage"),
    ('{"queue": []}', 0, False, "no trains list"),
    ("", 0, False, "not JSON"),
    ("not json", 0, False, "not JSON"),
    ('{"trains": [], "prodGate": null}', 3, False, "exit 3"),
])
def test_conductor_precheck(repo, stdout, code, ok, why):
    repo(stdout, code)
    got, text = example("conductor", repo.dir)
    assert got is ok and why in text


def test_conductor_precheck_timeout_and_wrong_dir(repo, tmp_path):
    repo('{"trains": [], "prodGate": null}', sleep=3)
    assert example("conductor", repo.dir, timeout=1) == (False, "conductor:status timed out after 1 s")
    assert example("conductor", tmp_path)[0] is False                         # not the repo


@pytest.fixture
def mise2(tmp_path, monkeypatch):
    """A fake mise answering conductor:status and incident:status separately."""
    (tmp_path / "rk").mkdir()
    (tmp_path / "rk" / "mise.toml").write_text("")
    bin_ = tmp_path / "bin2"
    bin_.mkdir()

    def set_(conductor='{"trains": [], "prodGate": null}', incident="incident-mode: no active incident", code=0):
        (tmp_path / "c.out").write_text(conductor)
        (tmp_path / "i.out").write_text(incident)
        (bin_ / "mise").write_text(f'#!/bin/sh\ncase "$2" in\n  conductor:status) cat {tmp_path}/c.out;;\n'
                                   f'  incident:status) cat {tmp_path}/i.out; exit {code};;\nesac\n')
        (bin_ / "mise").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_}:/usr/bin:/bin")
    set_.dir = tmp_path / "rk"
    return set_


@pytest.mark.parametrize("incident, code, ok", [
    ("incident-mode: no active incident", 0, True),
    ("incident-mode: ACTIVE inc-1 signal=healthz since 01:00; acts=0; exit not yet", 0, False),
    ("", 0, False),
    ("something else", 0, False),
    ("incident-mode: no active incident", 1, False),
])
def test_incident_and_group_prechecks(mise2, incident, code, ok):
    mise2(incident=incident, code=code)
    assert example("incident", mise2.dir)[0] is ok
    assert example("release-gate", mise2.dir)[0] is ok


def test_group_precheck_needs_both_clear(mise2):
    mise2(conductor='{"trains": [], "prodGate": {"train": "t"}}')
    assert example("release-gate", mise2.dir) == (False, 'prodGate is set: {"train": "t"}')


def expiring(tmp_path, own_ok, fallback_ok):
    """Specs: `tmp` (own check) until 2026-10-30, then `old`; each a command that exits 0 or 1."""
    return {"tmp": {"command": ["true" if own_ok else "false"], "ok_message": "tmp clear",
                    "until": "2026-10-30", "fallback": "old"},
            "old": {"command": ["true" if fallback_ok else "false"], "ok_message": "old clear"}}


@pytest.mark.parametrize("own_ok, fallback_ok", [(True, False), (False, True)])
def test_precheck_until_runs_itself_before_and_its_fallback_from_the_date(tmp_path, own_ok, fallback_ok):
    specs = expiring(tmp_path, own_ok, fallback_ok)
    before, at = datetime(2026, 10, 29, 23, 59), datetime(2026, 10, 30, 0, 0)
    assert prechecks.run(specs, "tmp", now=before)[0] is own_ok
    ok, why = prechecks.run(specs, "tmp", now=at)
    assert ok is fallback_ok and why.startswith("tmp expired 2026-10-30, ran old: ")


def test_precheck_until_with_a_group_fallback(mise2):
    specs = tomllib.loads(EXAMPLE_PRECHECKS.read_text())["restart"]["prechecks"]
    specs["tmp"] = {"command": ["true"], "until": "2026-10-30T12:00", "fallback": "release-gate"}
    mise2(conductor='{"trains": [], "prodGate": {"train": "t"}}')
    assert prechecks.run(specs, "tmp", mise2.dir, now=datetime(2026, 10, 30, 11, 59))[0] is True
    ok, why = prechecks.run(specs, "tmp", mise2.dir, now=datetime(2026, 10, 30, 12, 0))
    assert ok is False and "prodGate is set" in why


@pytest.fixture
def runs(tmp_path, monkeypatch):
    """A fake `gh` printing what a `gh run list --json … --jq '{runs: …}'` would."""
    bin_ = tmp_path / "bin3"
    bin_.mkdir()

    def set_(stdout, code=0):
        (tmp_path / "gh.out").write_text(stdout)
        (bin_ / "gh").write_text(f"#!/bin/sh\ncat {tmp_path}/gh.out\nexit {code}\n")
        (bin_ / "gh").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_}:/usr/bin:/bin")
    return set_


RUNS = {"command": ["gh", "run", "list", "--json", "databaseId,workflowName,status", "--jq", "{runs: .}"],
        "label": "redeploy runs", "json_list": "runs", "item_field": "status", "item_noun": "run",
        "item_deny": ["in_progress", "queued", "waiting", "pending", "requested"], "ok_message": "clear: no redeploy running"}


@pytest.mark.parametrize("stdout, code, ok, why", [
    ('{"runs": []}', 0, True, "clear"),
    ('{"runs": [{"id": 1, "status": "completed"}]}', 0, True, "clear"),
    ('{"runs": [{"id": 7, "status": "in_progress"}]}', 0, False, "run 7 in in_progress"),
    ('{"runs": [{"id": 8, "status": "waiting"}]}', 0, False, "run 8 in waiting"),
    ('{"runs": []}', 1, False, "exit 1"),
    ("HTTP 401", 0, False, "not JSON"),
])
def test_a_redeploy_runs_check_is_plain_config(runs, stdout, code, ok, why):
    runs(stdout, code)
    got, text = prechecks.run({"redeploy": RUNS}, "redeploy")
    assert got is ok and why in text


def test_a_group_member_past_its_until_runs_its_fallback(tmp_path):
    specs = {**expiring(tmp_path, True, False), "g": {"all": ["tmp"]}}
    assert prechecks.run(specs, "g", now=datetime(2026, 10, 29))[0] is True
    assert prechecks.run(specs, "g", now=datetime(2026, 10, 30))[0] is False


def test_a_fallback_cycle_refuses_instead_of_crashing(tmp_path):
    specs = {"m": {"command": ["true"], "until": "2026-10-30", "fallback": "g"}, "g": {"all": ["m"]}}
    ok, why = prechecks.run(specs, "g", now=datetime(2026, 10, 30))
    assert ok is False and "cycle" in why


HOURLY = {"cron": "7 * * * *", "prompt": "check the deploy", "recurring": True}


def test_the_crons_of_cronlist_are_named_on_resume_and_checked(env, monkeypatch, transcript_lines, capsys):
    ok, calls, actions, _ = flow(env, monkeypatch, lines=transcript_lines, before=[HOURLY], after=[HOURLY])
    assert ok and "CronList" in calls[0][3] and "READY line" in calls[0][3]
    assert '"check the deploy"' in calls[3][3] and "7 * * * *" in calls[3][3]
    assert actions[-1] == "restart_crons_ok" and "session crons 1/1" in capsys.readouterr().out


def test_a_cron_missing_after_the_resume_is_named_again_then_alarmed(env, monkeypatch, transcript_lines):
    ok, calls, actions, _ = flow(env, monkeypatch, lines=transcript_lines, before=[HOURLY], after=[])
    assert not ok
    assert "lacks these session crons" in calls[-1][3] and "check the deploy" in calls[-1][3]
    assert actions[-3:] == ["restart_crons_resend", "restart_crons_missing", "ALARM"]


def test_without_cronlist_before_exit_the_crons_are_not_checked(env, monkeypatch, transcript_lines, capsys):
    ok, calls, actions, _ = flow(env, monkeypatch, lines=transcript_lines, after=[])
    assert ok and "The session crons of the old process" not in calls[3][3]
    assert "session crons unknown" in capsys.readouterr().out


def test_configured_model_finds_a_clone_pane(write_config):
    write_config('''
[[project]]
name = "x"
path = "/"
layout = "split-right"
agents = ["Dev"]
model = "sonnet"
effort = "low"
''')
    cfg = config.load()
    assert restart.configured_model(cfg, "s1", "dev-2") == ["--model", "sonnet", "--effort", "low"]
    assert restart.configured_model(cfg, "s1", "dev") == ["--model", "sonnet", "--effort", "low"]
    assert restart.configured_model(cfg, "s1", "nobody") == []


def test_configured_args_add_the_name_value_flags_of_agent_args(write_config):
    write_config('''
[defaults]
agent_args = ["--dangerously-skip-permissions", "--disallowedTools=Artifact,Workflow"]

[[project]]
name = "x"
path = "/"
agents = ["Dev"]
model = "sonnet"

[[project]]
name = "y"
path = "/"
agents = ["Own"]
agent_args = ["--dangerously-skip-permissions"]
''')
    cfg = config.load()
    assert restart.configured_args(cfg, "s1", "dev") == ["--disallowedTools=Artifact,Workflow", "--model", "sonnet"]
    assert restart.configured_args(cfg, "s1", "own") == []
    assert restart.configured_args(cfg, "s1", "nobody") == []


def test_restart_passes_configured_agent_args_flag(env, monkeypatch, write_config):
    write_config('''
[defaults]
agent_args = ["--dangerously-skip-permissions", "--disallowedTools=Workflow"]

[[project]]
name = "x"
path = "/"
agents = ["Release-Bot"]
''')
    env.cfg = config.load()
    ok, calls, *_ = flow(env, monkeypatch, new_argv=("claude", "-n", "Release-Bot", "--disallowedTools=Workflow", "--resume", "sid1"))
    start = next(c for c in calls if c[:2] == ("agent", "start"))
    assert ok and "--disallowedTools=Workflow" in start and start[-2:] == ("--resume", "sid1")


def test_configured_args_leave_rules_and_resume_flags_to_their_owners(write_config):
    write_config('''
[defaults]
agent_args = ["--settings=/x.json", "--add-dir=/a", "--plugin-dir=/p", "--resume=z", "--session-id=s", "--disallowedTools=W"]

[[project]]
name = "x"
path = "/"
agents = ["Dev"]
''')
    assert restart.configured_args(config.load(), "s1", "dev") == ["--disallowedTools=W"]


def test_configured_args_keep_rules_flags_in_camel_case_too(write_config):
    write_config('''
[defaults]
agent_args = ["--addDir=/a", "--pluginDir=/p", "--sessionId=s", "--disallowedTools=W"]

[[project]]
name = "x"
path = "/"
agents = ["Dev"]
''')
    assert restart.configured_args(config.load(), "s1", "dev") == ["--disallowedTools=W"]


@pytest.mark.parametrize("flag", ["--chrome", "--disallowed", "--add-dir"])
def test_flag_name_leaves_other_flags_as_they_are(flag):
    assert restart.flag_name(flag + "=1") == flag


# --- --fresh: a new conversation from the state file (a model change, 2026-10-31 23:38) ----------------------------

def test_launch_args_fresh_drop_every_resume_flag():
    argv = ["claude", "-n", "A", "--resume", "old", "--model", "opus"]
    assert restart.launch_args(argv, "sid1", ("--model", "sonnet"), new_conversation=True) == ["-n", "A", "--model", "sonnet"]


def test_fresh_restart_starts_a_new_conversation_from_the_state_file(env, monkeypatch):
    transcript = Path(env.row["cdir"]) / "projects" / "-p" / "sid1.jsonl"
    ok, calls, actions, checks = flow(env, monkeypatch, fresh=True, new_argv=("claude", "-n", "Release-Bot"))
    assert ok
    assert [c[:2] for c in calls] == [("agent", "prompt"), ("agent", "prompt"), ("agent", "start"), ("agent", "prompt")]
    prepare, start, first = calls[0][3], calls[2], calls[3][3]
    assert "new conversation" in prepare and "--resume" not in prepare and "READY-FOR-RESTART" in prepare
    assert start[-2:] == ("-n", "Release-Bot") and "--resume" not in start
    assert "new conversation" in first and str(transcript) in first and str(env.state) in first
    assert "CronList" in first and "RESUMED id=" in first and "--resume may" not in first
    assert actions == ["restart_prepare", "restart_crons", "restart_exit", "restarted"]
    assert checks == [False, True]


def test_fresh_restart_fails_when_the_new_process_resumes(env, monkeypatch):
    ok, calls, actions, _ = flow(env, monkeypatch, fresh=True)       # the new argv still carries --resume sid1
    assert not ok and "ALARM" in actions


def test_fresh_dry_run_shows_the_launch_line_without_resume(env, monkeypatch, capsys):
    monkeypatch.setattr(activate, "rows", lambda cfg, now=None, only=None: [env.row])
    monkeypatch.setattr(restart, "refusals", lambda *a, **k: [])
    monkeypatch.setattr(restart, "processes",
                        lambda s, p: [{"argv": ["claude", "-n", "Release-Bot", "--resume", "sid1"], "argv0": "claude",
                                       "cwd": "/p"}])
    assert restart.restart(env.cfg, "release-bot", dry_run=True, new_conversation=True)
    out = capsys.readouterr().out
    assert "new conversation" in out and "launch: claude -n Release-Bot" in out and "--resume" not in out


def test_fresh_templates_are_restart_keys_with_the_transcript(write_config):
    write_config('''
[restart]
fresh_template = "read {state_file}; old one at {transcript}"
prepare_fresh_template = "write {state_file}; READY-FOR-RESTART id={id}"
fresh_tail_template = " RESUMED id={id}"
''')
    cfg = config.load()
    assert cfg.restart["fresh_template"] == "read {state_file}; old one at {transcript}"
    write_config('''
[restart]
prepare_fresh_template = "old one at {transcript}"
''')
    with pytest.raises(config.ConfigError, match="prepare_fresh_template: bad placeholder"):
        config.load()


def test_fresh_texts_exist_in_every_catalog_language():
    for lang in ("en", "pl"):
        d = restart.defaults(lang)
        assert {"prepare_fresh_template", "fresh_template", "fresh_tail_template"} <= set(d)
        assert "{transcript}" in d["fresh_template"] and "READY-FOR-RESTART id={id}" in d["prepare_fresh_template"]
        assert "RESUMED id={id}" in d["fresh_tail_template"]


def test_resume_reads_the_state_file_ready_named(env, monkeypatch):
    ok, calls, _, _ = flow(env, monkeypatch)
    assert ok and str(env.state) in calls[3][3]


def test_cli_fresh_passes_a_new_conversation(monkeypatch, home, write_config):
    write_config("")
    from herdr_kit import cli
    got = {}
    monkeypatch.setattr(restart, "restart", lambda cfg, agent, **kw: got.update(kw, agent=agent) or True)
    with pytest.raises(SystemExit) as e:
        cli.main(["restart", "release-bot", "--fresh", "--reason", "model change"])
    assert e.value.code == 0 and got["agent"] == "release-bot" and got["new_conversation"] is True
    with pytest.raises(SystemExit):
        cli.main(["restart", "release-bot"])
    assert got["new_conversation"] is False


def test_fresh_ignores_a_rule_s_own_resume_template(env, monkeypatch, write_config):
    """A rule's own resume_template speaks of a resumed conversation; a new one needs the fresh text."""
    write_config(f'''
[[session]]
name = "s1"
env = {{ CLAUDE_CONFIG_DIR = "{env.row['cdir']}" }}
[[compact.rule]]
agents = ["release-bot"]
resume_template = "RULE go on {{id}}"
''')
    env.cfg = config.load()
    ok, calls, _, _ = flow(env, monkeypatch, fresh=True, new_argv=("claude", "-n", "Release-Bot"))
    assert ok and "RULE go on" not in calls[3][3] and "new conversation" in calls[3][3]


def test_fresh_without_the_old_transcript_says_so(env, monkeypatch):
    (Path(env.row["cdir"]) / "projects" / "-p" / "sid1.jsonl").unlink()
    ok, calls, _, _ = flow(env, monkeypatch, fresh=True, new_argv=("claude", "-n", "Release-Bot"))
    assert ok and i18n.message("restart.no_transcript", "en") in calls[3][3]


def test_this_panes_idle_record_counts_as_ended(monkeypatch):
    # 2026-12-04: two seconds after /exit Herdr kept the name on the pane's record with status Idle, no claude in it
    assert restart.own_ended_holder(holder_env(monkeypatch, PANE), taken(status="Idle"))


def test_a_name_held_by_this_panes_idle_record_is_waited_for_then_cleared(env, monkeypatch):
    ok, calls, actions, _ = flow(env, monkeypatch, start_errors=[taken(status="Idle")] * 20)
    assert ok and "restart_name_cleared" in actions


@pytest.mark.parametrize("code", ["agent_name_not_found", "timeout"])
def test_a_restart_start_that_lost_the_name_gives_it_back(monkeypatch, code):
    """The same loss as at a handoff (2026-12-16): claude runs, the record has no name."""
    calls = []

    def call(sname, *args, **kw):
        calls.append(args)
        if args[:2] == ("agent", "start"):
            raise herdr.HerdrError(f'failed: {{"error":{{"code":"{code}"}}}}')
        unnamed = {"name": None, "agent": "claude", "pane_id": "w1:p1", "agent_status": "idle"}
        return {"result": {"agents": [unnamed]}}
    monkeypatch.setattr(restart.herdr, "call", call)
    monkeypatch.setattr(restart, "log", lambda *a: None)
    restart.start({"session": "s", "pane": "w1:p1", "agent": "web"}, ["--resume", "sid"])
    assert ("agent", "rename", "w1:p1", "web") in calls
    assert [c[:2] for c in calls].count(("agent", "start")) == 1


def test_the_launch_line_does_not_print_inline_content(env, monkeypatch, capsys):
    secret = "zq9-marker-secret"
    argv = ["claude", "--mcp-config", '{"url": "' + secret + '"}', '--settings={"k":"' + secret + '"}',
            "-n", "Release Bot", "--resume", "sid1"]
    monkeypatch.setattr(activate, "rows", lambda cfg, now=None, only=None: [env.row])
    monkeypatch.setattr(restart, "refusals", lambda *a, **k: [])
    monkeypatch.setattr(restart, "processes", lambda s, p: [{"argv": argv, "argv0": "claude", "cwd": "/p"}])
    assert restart.restart(env.cfg, "release-bot", dry_run=True)
    out = capsys.readouterr().out
    assert secret not in out
    assert "launch: claude --mcp-config ... --settings=... -n 'Release Bot'" in out and "--resume sid1" in out
