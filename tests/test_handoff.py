# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`hk handoff <from> <to>`: plan and refusals in the foreground, then the detached run (v2, 2026-10-14: a notice
nothing an agent answers can stop, the conversation copied to <to> and resumed there, only <from>'s agents started
in <to>, a blocked start reported, every failure after down alarmed)."""
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from herdr_kit import (activate, cli, compact, config, crons, handoff, handoff_progress, herdr, i18n, inbox, reconcile,
                       restart, switch)


def resume_args(args):
    """The two arguments before the start prompt (or the last two without one): `--resume <sid>` when resumed."""
    return list(args[-3:-1] if given(args) else args[-2:])


def given(args):
    """The prompt an `agent start` passes as its last argument (claude's positional prompt), or None; a pointer to a
    prompt file (reconcile.prompt_arg) is read the way the agent would read it."""
    if " " not in args[-1]:
        return None
    m = re.search(r"(/\S+/prompts/\S+\.txt)", args[-1])
    return Path(m.group(1)).read_text() if m else args[-1]


class Fake:
    """Herdr in memory: sessions, workspaces, panes, agents; every call recorded."""

    def __init__(self):
        self.sessions = {}
        self.calls = []
        self.blocked = set()
        self.busy = {}              # agent: how many more starts fail with agent_pane_busy
        self.on_prompt = None
        self.on_start = None
        self.raises = {}            # agent: the exception its start raises
        self.long_line = {}         # agent: how many more starts fail with agent_start_input_failed
        self.dirs = {}
        self.input = {}             # (session, agent): the screens `agent read --format ansi` gives, one per read, the
        #                             last one repeating; "" (an unrecognised screen: nothing held) without an entry

    def add(self, sname, running=True, agents=()):
        s = self.sessions.setdefault(sname, {"running": running, "workspaces": [], "agents": []})
        for name, status in agents:
            wid = f"w{len(s['workspaces']) + 1}"
            s["workspaces"].append({"id": wid, "label": name, "tabs": [{"tab_id": f"{wid}:t1", "label": "Agents"}],
                                    "panes": [{"pane_id": f"{wid}:p1", "tab_id": f"{wid}:t1", "agent": "claude"}]})
            s["agents"].append({"name": name, "agent": "claude", "pane_id": f"{wid}:p1", "workspace_id": wid,
                                "agent_status": status, "agent_session": {"value": f"sid-{name}"}})

    def agent(self, sname, name):
        return next(a for a in self.sessions[sname]["agents"] if a["name"] == name)

    def started(self, sname):
        return [a[2] for s, a in self.calls if s == sname and a[:2] == ("agent", "start")]

    def prompts(self, sname=None):
        """Every prompt an agent got, in call order: typed (`agent prompt`) or its start argument (`agent start`)."""
        return [(s, a[2], a[3] if a[1] == "prompt" else given(a)) for s, a in self.calls if sname in (None, s)
                and (a[:2] == ("agent", "prompt") or a[:2] == ("agent", "start") and given(a))]

    def typed(self, sname=None):
        return [(s, a[2], a[3]) for s, a in self.calls if a[:2] == ("agent", "prompt") and sname in (None, s)]

    def stops(self):
        return [a[2] for _, a in self.calls if a[:2] == ("session", "stop")]

    def call(self, sname, *args, check=True, timeout=30):
        self.calls.append((sname, args))
        if args[:2] == ("session", "list"):
            return {"sessions": [{"name": n, "running": v["running"], "session_dir": self.dirs.get(n, "")}
                                 for n, v in self.sessions.items()]}
        if args[:2] == ("session", "stop"):
            self.sessions[args[2]]["running"] = False
            return {}
        if args[:2] == ("agent", "read") and "ansi" in args:       # herdr.prompt looks at the input box first
            screens = self.input.get((sname, args[2])) or [""]
            return screens.pop(0) if len(screens) > 1 else screens[0]
        s = self.sessions.setdefault(sname, {"running": True, "workspaces": [], "agents": []})
        cmd, out = args[:2], {}
        if cmd == ("agent", "list"):
            out = {"agents": s["agents"]}
        elif cmd == ("agent", "get"):
            out = {"agent": next((a for a in s["agents"] if args[2] in (a["name"], a["pane_id"])), None)}
        elif cmd == ("agent", "prompt"):
            if self.on_prompt:
                self.on_prompt(sname, args[2], args[3])
        elif cmd == ("workspace", "list"):
            out = {"workspaces": [{"workspace_id": w["id"], "label": w["label"]} for w in s["workspaces"]]}
        elif cmd == ("workspace", "create"):
            wid = f"w{len(s['workspaces']) + 1}"
            s["workspaces"].append({"id": wid, "label": args[args.index("--label") + 1],
                                    "tabs": [{"tab_id": f"{wid}:t1", "label": "1"}],
                                    "panes": [{"pane_id": f"{wid}:p1", "tab_id": f"{wid}:t1"}]})
            out = {"tab": {"tab_id": f"{wid}:t1"}, "root_pane": {"pane_id": f"{wid}:p1"}}
        elif cmd == ("tab", "rename"):
            for w in s["workspaces"]:
                for t in w["tabs"]:
                    if t["tab_id"] == args[2]:
                        t["label"] = args[3]
        elif cmd == ("pane", "split"):
            w = next(w for w in s["workspaces"] if w["id"] == args[2].split(":")[0])
            w["panes"].append({"pane_id": f"{w['id']}:p{len(w['panes']) + 1}", "tab_id": w["panes"][0]["tab_id"]})
        elif cmd == ("tab", "list"):
            out = {"tabs": next(w for w in s["workspaces"] if w["id"] == args[args.index("--workspace") + 1])["tabs"]}
        elif cmd == ("pane", "list"):
            ws = [w for w in s["workspaces"] if "--workspace" not in args or w["id"] == args[args.index("--workspace") + 1]]
            out = {"panes": [p for w in ws for p in w["panes"]]}
        elif cmd == ("pane", "process-info"):
            out = {"process_info": {"foreground_process_group_id": 4000 + len(self.calls)}}
        elif cmd == ("agent", "start"):
            if self.on_start:
                self.on_start(sname, args)
            if self.on_prompt and given(args):
                self.on_prompt(sname, args[2], given(args))
            if args[2] in self.raises:
                raise self.raises[args[2]]
            if args[2] in self.blocked:
                raise herdr.HerdrError(f"herdr agent start {args[2]} failed: agent_not_ready: blocked during startup")
            if self.long_line.get(args[2]):
                self.long_line[args[2]] -= 1
                raise herdr.HerdrError(f"herdr agent start {args[2]} failed: {{\"error\":{{\"code\":"
                                       f"\"agent_start_input_failed\",\"message\":\"input contains a 1195-byte line\"}}}}")
            if self.busy.get(args[2]):
                self.busy[args[2]] -= 1
                raise herdr.HerdrError(f"herdr agent start {args[2]} failed: agent_pane_busy: not an available shell")
            pane = args[args.index("--pane") + 1]
            s["agents"].append({"name": args[2], "agent": "claude", "pane_id": pane, "workspace_id": pane.split(":")[0],
                                "agent_status": "idle", "agent_session": {"value": f"new-{args[2]}"}})
            for w in s["workspaces"]:
                for p in w["panes"]:
                    if p["pane_id"] == pane:
                        p["agent"] = "claude"
        return {"result": out}


@pytest.fixture
def env(home, write_config, monkeypatch):
    for d in ("api", "web", "ops", "docs"):
        (home / d).mkdir()
    c1, c2 = home / ".claude-one", home / ".claude-two"
    write_config(f'''
[[session]]
name = "s1"
env = {{ CLAUDE_CONFIG_DIR = "{c1}" }}
projects = ["api", "web", "ops"]
autostart = []
[[session]]
name = "s2"
env = {{ CLAUDE_CONFIG_DIR = "{c2}" }}
projects = ["api", "web", "docs"]
autostart = ["*"]
[[project]]
name = "api"
path = "~/api"
[[project]]
name = "web"
path = "~/web"
agents = ["Web", "Web-Review"]
layout = "split-right"
[[project]]
name = "ops"
path = "~/ops"
[[project]]
name = "docs"
path = "~/docs"
''')
    fake = Fake()
    fake.add("s1", agents=[("api", "idle"), ("web", "idle")])
    fake.add("s2", running=False)
    monkeypatch.setattr(herdr, "call", fake.call)
    clock = [1_800_000_000.0]
    for mod in (handoff, herdr, crons):
        monkeypatch.setattr(mod.time, "time", lambda: clock[0])
        monkeypatch.setattr(mod.time, "sleep", lambda s: clock.__setitem__(0, clock[0] + s))
    monkeypatch.setattr(restart, "build", lambda: "herdr-kit 0.0.0 abc")
    monkeypatch.setattr(handoff, "claude_procs", lambda sname, cdir: [])

    def transcript(agent, lines=("{}",), cdir=None):
        f = (cdir or c1) / "projects" / f"-{agent}" / f"sid-{agent}.jsonl"
        f.parent.mkdir(parents=True, exist_ok=True)
        f.write_text("\n".join(lines) + "\n")
        return f
    for name in ("api", "web"):
        transcript(name)

    def rows(cfg, now=None):
        return [{"session": n, "agent": a["name"], "pane": a["pane_id"], "sid": a["agent_session"]["value"],
                 "cdir": str(c1 if n == "s1" else c2), "status": a["agent_status"]}
                for n, s in fake.sessions.items() if s["running"] for a in s["agents"]]
    monkeypatch.setattr(activate, "rows", rows)
    bg = {}
    monkeypatch.setattr(compact, "background_tasks", lambda cdir, sid, now, m: (bg.get(sid, []), []))

    def ensure_server(session, dry=False):
        fake.sessions[session.name]["running"] = True
        return True
    monkeypatch.setattr(reconcile, "ensure_server", ensure_server)
    alarms = []
    monkeypatch.setattr(compact, "alarm", lambda s, text: alarms.append((s, text)))
    c2.mkdir(exist_ok=True)
    (c2 / "settings.json").write_text(json.dumps({"hooks": {"UserPromptSubmit": [{"hooks": [
        {"type": "command", "command": "/x/bin/herdr-kit inbox hook || true"}]}]}}))
    state = home / "state.md"
    state.write_text("# state\n## Background tasks\n- cron abc every hour\n")
    os.utime(state, (clock[0] + 10, clock[0] + 10))           # written after the prepare prompt
    # What each agent answers to the prepare prompt ({id}, {state} filled in); RESUMED from these agents in <to>.
    replies = {"api": "READY-FOR-HANDOFF id={id} state={state}", "web": "READY-FOR-HANDOFF id={id} state={state}"}
    resumed = {"api", "web"}
    idents, read_in, holds_at_prompt, bg_after_ready = {}, [], [], {}

    def on_prompt(sname, agent, text):
        m = re.search(r"id=([0-9a-f]{6})", text)
        if m:
            idents[(sname, agent)] = m.group(1)
        holds_at_prompt.append(sorted(compact.holds()))
    fake.on_prompt = on_prompt

    def answer(cdir, sid, rx, since):
        if sid:
            agent = sid.removeprefix("sid-")
            text = replies.get(agent, "").format(id=idents.get(("s1", agent)), state=state)
            m = rx.search(text)
            if m and agent in bg_after_ready:
                bg[sid] = bg_after_ready[agent]
            return m
        read_in.append(cdir)
        return rx.search(" ".join(f"RESUMED id={idents.get(('s2', a))}" for a in resumed))
    monkeypatch.setattr(restart, "answer", answer)

    class Env:
        pass
    e = Env()
    e.fake, e.clock, e.bg, e.alarms, e.state, e.replies, e.resumed = fake, clock, bg, alarms, state, replies, resumed
    e.read_in, e.holds_at_prompt, e.bg_after_ready, e.c1, e.c2 = read_in, holds_at_prompt, bg_after_ready, c1, c2
    e.transcript = transcript
    e.cfg = lambda: config.load()

    def plan(**kw):
        cfg = config.load()
        p = handoff.plan(cfg, cfg.session("s1"), cfg.session("s2"), **kw)
        p["wait_minutes"] = 1
        return p
    e.plan = plan

    def run(**kw):
        p = plan(**kw)
        assert p["refusals"] == []
        return handoff.run(config.load(), p)
    e.run = run

    def actions():
        path = compact.log_path()
        return [x["action"] for x in map(json.loads, path.read_text().splitlines())] if path.exists() else []
    e.actions = actions
    return e


def no_crons(at):
    """A CronList with no job at epoch `at`, as Claude Code writes it."""
    from datetime import datetime, timezone
    ts = datetime.fromtimestamp(at, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return [json.dumps({"type": "assistant", "timestamp": ts, "message": {"role": "assistant", "content": [
                {"type": "tool_use", "id": "toolu_none", "name": "CronList", "input": {}}]}}),
            json.dumps({"type": "user", "timestamp": ts, "message": {"role": "user", "content": [
                {"tool_use_id": "toolu_none", "type": "tool_result", "content": "(jobs)"}]}, "toolUseResult": {"jobs": []}})]


# --- plan and refusals (foreground) ------------------------------------------------------------------------

def test_plan_moves_every_live_agent(env):
    p = env.plan()
    assert [(a["agent"], a["project"], a["pane"]) for a in p["move"]] == [("api", "api", "w1:p1"), ("web", "web", "w2:p1")]
    assert p["left"] == [] and p["refusals"] == []


def test_dry_run_prints_the_plan_and_changes_nothing(env, capsys, monkeypatch):
    monkeypatch.setattr(handoff.subprocess, "Popen", lambda *a, **k: pytest.fail("detached run started"))
    with pytest.raises(SystemExit) as e:
        cli.main(["handoff", "s1", "s2", "--dry-run"])
    out = capsys.readouterr().out
    assert e.value.code == 0 and "move  api" in out and "move  web" in out and "dry run" in out
    assert env.fake.prompts() == [] and env.fake.stops() == [] and not compact.holds()


@pytest.mark.parametrize("setup, why", [
    (lambda e: e.fake.add("s2", agents=[("docs", "idle")]) or e.fake.sessions["s2"].update(running=True),
     "s2 runs with agents (docs)"),
    (lambda e: e.fake.add("s1", agents=[("ops", "idle")]), "s1/ops: project ops is not in s2"),
    (lambda e: e.fake.sessions["s1"].update(running=False), "s1 is not running"),
])
def test_refusals_are_named_and_nothing_runs(env, capsys, monkeypatch, setup, why):
    monkeypatch.setattr(handoff.subprocess, "Popen", lambda *a, **k: pytest.fail("detached run started"))
    setup(env)
    assert why in "\n".join(env.plan()["refusals"])
    with pytest.raises(SystemExit) as e:
        cli.main(["handoff", "s1", "s2"])
    assert e.value.code == 1 and why in capsys.readouterr().out
    assert env.fake.prompts() == [] and env.fake.stops() == []


def test_an_agent_whose_project_folder_is_gone_is_refused_before_anything_stops(env, home, capsys):
    """api-autoscale, 2026-11-02 11:40: a cleanup removed the worktree it runs from, and `hk handoff --dry-run`
    planned its move all the same. Its start in <to> would have failed after <from> was already down."""
    (home / "api").rmdir()
    cfg = config.load(check_paths=False)
    plan = handoff.plan(cfg, cfg.session("s1"), cfg.session("s2"))
    assert list(plan["refused"]) == ["api"] and str(home / "api") in plan["refused"]["api"][0]
    with pytest.raises(SystemExit) as e:
        cli.main(["handoff", "s1", "s2"])
    assert e.value.code == 1 and f"s1/api: project folder {home / 'api'} is gone" in capsys.readouterr().out
    assert env.fake.prompts() == [] and env.fake.stops() == []


def test_a_gone_project_folder_does_not_stop_the_move_of_the_others(env, home, capsys):
    (home / "api").rmdir()
    with pytest.raises(SystemExit) as e:
        cli.main(["handoff", "s1", "s2", "--agents", "web", "--dry-run"])
    assert e.value.code == 0 and "move  web" in capsys.readouterr().out


@pytest.mark.parametrize("setup, note", [
    (lambda e: e.fake.agent("s1", "web").update(agent_status="working"), "s1/web: status working"),
    (lambda e: restart.set_hold("s1/w2:p1", 30, "deploy"), "s1/web: hold s1/w2:p1 (deploy)"),
    (lambda e: restart.set_hold("s1/w2:p1@w9:p1", 30, "hq"), "s1/web: hold s1/w2:p1@w9:p1 (hq)"),   # HQ's lease
    (lambda e: e.bg.update({"sid-api": [{"kind": "subagent", "id": "a1"}]}), "s1/api: background work: subagent a1"),
])
def test_status_holds_and_background_work_are_notes_not_refusals(env, capsys, monkeypatch, setup, note):
    """A busy, held or background-working agent is a note in the plan, never a refusal: the handoff goes on."""
    started = []
    monkeypatch.setattr(handoff.subprocess, "Popen", lambda args, **kw: started.append(args))
    setup(env)
    p = env.plan()
    assert p["refusals"] == [] and note in "\n".join(p["notes"])
    agent, why = note.split(": ", 1)
    assert any(c.startswith(why) for c in p["conditions"][agent.split("/")[1]])   # hk switch reads them per agent
    with pytest.raises(SystemExit) as e:
        cli.main(["handoff", "s1", "s2"])
    out = capsys.readouterr().out
    assert e.value.code == 0 and f"note  {note}" in out and len(started) == 1


def test_background_work_raises_an_alarm_before_the_move(env, capsys, monkeypatch):
    """Subagents and background shells die with the claude process; the move goes on, but the owner hears it
    before, not from the report (2026-10-13 and 2026-10-22: lost only in the plan's notes)."""
    alarms = []
    monkeypatch.setattr(handoff.subprocess, "Popen", lambda args, **kw: alarms.append("detached"))
    monkeypatch.setattr(handoff.compact, "alarm", lambda sname, text: alarms.append((sname, text)))
    env.bg.update({"sid-api": [{"kind": "subagent", "id": "a1"}]})
    with pytest.raises(SystemExit):
        cli.main(["handoff", "s1", "s2"])
    (sname, text), detached = alarms
    assert sname == "s1" and detached == "detached"
    assert "background work stops with the move" in text and "s1/api: background work: subagent a1" in text
    assert "WARNING" in capsys.readouterr().out


def test_no_alarm_without_background_work(env, monkeypatch):
    monkeypatch.setattr(handoff.subprocess, "Popen", lambda args, **kw: None)
    monkeypatch.setattr(handoff.compact, "alarm", lambda *a: pytest.fail("alarm"))
    env.fake.agent("s1", "web").update(agent_status="working")
    with pytest.raises(SystemExit):
        cli.main(["handoff", "s1", "s2"])


def test_unknown_session_is_refused(env, capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["handoff", "s1", "nope", "--dry-run"])
    assert "unknown session 'nope'" in str(e.value.code)


def test_the_caller_may_be_working(env, monkeypatch):
    """The agent that runs hk handoff is working (this very command); no note for it."""
    env.fake.agent("s1", "api").update(agent_status="working")
    assert any("s1/api: status working" in x for x in env.plan()["notes"])
    assert env.plan(here=("s1", "w1:p1"))["notes"] == [] and env.plan(here=("s1", "w1:p1"))["refusals"] == []
    assert env.plan(here=("s1", "w1:p1"))["move"][0]["caller"] is True


def test_agents_subset_notes_the_agents_left_behind(env):
    p = env.plan(agents={"api"})
    assert [a["agent"] for a in p["move"]] == ["api"] and [a["agent"] for a in p["left"]] == ["web"]
    env.fake.agent("s1", "web").update(agent_status="working")       # it would die with s1
    p = env.plan(agents={"api"})
    assert p["refusals"] == [] and "s1/web: status working: only an idle agent" in p["notes"]
    assert "--agents: not live in s1: nope" in env.plan(agents={"api", "nope"})["refusals"]


def test_keep_idle_refuses_while_an_agent_left_behind_is_busy(env, capsys):
    """hk switch moves part of a session only while the agents that stay are idle; its own plan is older than the
    handoff's, so the handoff checks them again (an agent that stays stops with <from>)."""
    env.fake.agent("s1", "web").update(agent_status="working")
    cfg = config.load()
    assert handoff.handoff(cfg, cfg.session("s1"), cfg.session("s2"), agents={"api"}, keep_idle=True) is False
    assert "s1/web: status working: only an idle agent (it stays and would stop with s1)" in capsys.readouterr().out


def test_keep_idle_rechecks_the_agents_left_behind_before_down(env):
    p = env.plan(agents={"api"})
    p["keep_idle"] = ["web"]
    env.fake.agent("s1", "web").update(agent_status="working")
    assert handoff.run(config.load(), p) is False
    assert env.fake.stops() == [] and env.fake.started("s2") == []
    assert env.actions()[-1] == "handoff_stopped" and "s1/web: status working" in env.alarms[-1][1]


def test_an_agent_left_behind_that_is_gone_is_logged(env):
    p = env.plan(agents={"api"})
    p["keep_idle"] = ["web"]
    s1 = env.fake.sessions["s1"]
    s1["agents"] = [a for a in s1["agents"] if a["name"] != "web"]
    assert handoff.run(config.load(), p) is True
    assert "web gone from s1 before the move" in compact.log_path().read_text()


def test_without_keep_idle_an_agent_left_behind_stops_with_from(env):
    p = env.plan(agents={"api"})
    env.fake.agent("s1", "web").update(agent_status="working")
    assert handoff.run(config.load(), p) is True and env.fake.stops() == ["s1"]


def test_detaches_without_the_pane_context(env, monkeypatch, capsys):
    started = []
    monkeypatch.setattr(handoff.subprocess, "Popen", lambda args, **kw: started.append((args, kw)))
    for k, v in {"HERDR_ENV": "1", "HERDR_PANE_ID": "w1:p1", "HERDR_SOCKET_PATH": "/x/sessions/s1/herdr.sock",
                 "HERDR_KIT_CONFIG": str(config.config_path())}.items():
        monkeypatch.setenv(k, v)
    env.fake.agent("s1", "api").update(agent_status="working")       # the caller, running this command
    with pytest.raises(SystemExit) as e:
        cli.main(["handoff", "s1", "s2", "--wait-minutes", "3"])
    assert e.value.code == 0
    (args, kw), = started
    assert args[-3:-1] == ["handoff", "--run"] and kw["start_new_session"] is True
    assert args[1:4] == ["-P", "-m", "herdr_kit"]     # never imports from the current directory, like bin/herdr-kit
    assert not {"HERDR_ENV", "HERDR_PANE_ID", "HERDR_SOCKET_PATH"} & set(kw["env"])
    assert kw["env"]["HERDR_KIT_CONFIG"] == str(config.config_path())
    p = json.loads(open(args[-1]).read())
    assert p["wait_minutes"] == 3 and [a["agent"] for a in p["move"]] == ["api", "web"] and p["move"][0]["caller"]
    log = kw["stdout"].name
    assert log.endswith(".log") and "/herdr-kit/handoff/" in log and log in capsys.readouterr().out
    assert env.fake.prompts() == []                                 # the detached run sends them, not this one


# --- the detached run: nothing an agent answers stops it --------------------------------------------------------

CANCEL = "herdr-kit handoff s1 -> s2 was called off"


@pytest.mark.parametrize("change, warning", [
    (lambda e: e.replies.update(web="DEFER-HANDOFF id={id} reason=deploy"), "DEFER-HANDOFF ignored"),
    (lambda e: e.replies.update(web="still thinking"), "no READY within 1 min"),
    (lambda e: e.replies.update(web="READY-FOR-HANDOFF id={id} state=/nope.md"), "state file /nope.md not readable"),
    (lambda e: e.state.write_text("# state without the section\n"), "Background tasks"),
    (lambda e: e.bg_after_ready.update(api=[{"kind": "shell", "id": "b1"}]), None),
    (lambda e: e.fake.add("s1", agents=[("ops", "idle")]), "ops appeared in s1"),
    (lambda e: restart.set_hold("s1/w2:p1@w9:p1", 30, "hq"), None),
    (lambda e: os.utime(e.state, (e.clock[0] - 3600, e.clock[0] - 3600)), "not written since the prepare prompt"),
])
def test_an_agents_slip_does_not_stop_the_move(env, change, warning):
    p = env.plan()
    change(env)
    assert handoff.run(config.load(), p) is True
    assert env.fake.stops() == ["s1"] and sorted(env.fake.started("s2")) == ["api", "web"]
    assert not [t for _, _, t in env.fake.prompts() if t.startswith(CANCEL)]
    log = compact.log_path().read_text()
    assert warning is None or warning in log
    assert not [k for k in compact.holds() if k.endswith("@" + handoff.HOLDER)]


def test_the_notice_offers_no_way_out(env):
    env.run()
    notice = [t for s, _, t in env.fake.prompts("s1")]
    assert len(notice) == 2 and all("DEFER" not in t and "READY-FOR-HANDOFF id=" in t for t in notice)
    assert all("cannot be deferred" in t and "irreversible" in t for t in notice)


def test_a_working_agent_is_interrupted_at_the_deadline(env, capsys):
    env.fake.agent("s1", "web").update(agent_status="working")
    env.replies.update(web="")
    env.transcript("web", [json.dumps({"type": "assistant", "message": {"content": [
        {"type": "tool_use", "name": "Bash", "input": {"command": "tofu apply plan.out\necho done"}}]}})])
    assert env.run() is True
    keys = [a for s, a in env.fake.calls if s == "s1" and a[:2] == ("agent", "send-keys")]
    assert keys == [("agent", "send-keys", "web", "esc")]
    texts = {a: t for _, a, t in env.fake.prompts("s2")}
    assert "interrupted by the move (last tool: Bash: tofu apply plan.out)" in texts["web"]
    assert "interrupted" not in texts["api"]
    assert "handoff_interrupted" in env.actions()
    assert re.search(r"web\s+interrupted\s+yes\s+yes", capsys.readouterr().out)


@pytest.mark.parametrize("change, why", [
    (lambda e: e.fake.add("s2", agents=[("docs", "idle")]) or e.fake.sessions["s2"].update(running=True),
     "s2 runs with agents (docs)"),
    (lambda e: e.fake.sessions["s2"].update(running=True, workspaces=[
        {"id": "w1", "label": "api", "tabs": [], "panes": [{"pane_id": "w1:p1", "agent_session": {"value": "old"}}]}]),
     "s2 has panes with conversations pending resume (w1:p1)"),
])
def test_to_occupied_meanwhile_stops_before_down(env, change, why):
    p = env.plan()
    change(env)
    assert handoff.run(config.load(), p) is False
    assert env.fake.stops() == [] and env.fake.started("s2") == []
    assert sorted(a for _, a, t in env.fake.prompts("s1") if t.startswith(CANCEL)) == ["api", "web"]
    assert not [k for k in compact.holds() if k.endswith("@" + handoff.HOLDER)]
    assert env.actions()[-1] == "handoff_stopped" and why in env.alarms[-1][1]


def usage(home, profile, pct, age=0, clock=1_800_000_000.0, resets_in=None):
    d = home / ".local" / "state" / "herdr-kit" / "usage"
    d.mkdir(parents=True, exist_ok=True)
    snap = {"profile": profile, "at": clock - age, "seven_day_pct": pct}
    if resets_in is not None:
        snap["seven_day_resets_at"] = str(clock + resets_in)
    (d / f"{profile}.json").write_text(json.dumps(snap))


def test_to_without_weekly_headroom_stops_before_down(env, home):
    usage(home, "claude-two", 96)
    assert env.run() is False
    assert env.fake.stops() == [] and "s2 is at 96% of its weekly limit" in env.alarms[-1][1]
    assert sorted(a for _, a, t in env.fake.prompts("s1") if t.startswith(CANCEL)) == ["api", "web"]


def test_a_weekly_figure_from_before_the_reset_is_zero_and_does_not_refuse(env, home):
    usage(home, "claude-two", 97, age=3600, resets_in=-60)     # fresh enough, but its week is over: hk usage says 0%
    assert env.run() is True
    assert env.fake.stops() == ["s1"] and "no headroom" not in " ".join(t for _, t in env.alarms)


def test_a_run_that_passes_the_checks_settles_the_refusals_of_the_switch(env):
    with switch.state() as data:
        data["attempts"] = {"s1": {"n": 2, "at": 1_800_000_000.0}}
    assert env.run() is True
    assert "s1" not in switch.load_state()["attempts"]


def test_a_run_that_stops_keeps_the_refusals_of_the_switch(env, home):
    usage(home, "claude-two", 97, resets_in=3600)
    with switch.state() as data:
        data["attempts"] = {"s1": {"n": 2, "at": 1_800_000_000.0}}
    assert env.run() is False
    assert switch.load_state()["attempts"]["s1"]["n"] == 2


def test_a_weekly_figure_before_a_reset_still_ahead_refuses(env, home):
    usage(home, "claude-two", 97, age=3600, resets_in=3600)
    assert env.run() is False
    assert env.fake.stops() == [] and "s2 is at 97% of its weekly limit" in env.alarms[-1][1]


@pytest.mark.parametrize("pct, age, warning", [(94, 0, None), (99, 7 * 3600, "older than 6 h"),
                                               (None, 0, "no weekly usage snapshot")])
def test_the_weekly_limit_check_warns_and_goes_on(env, home, pct, age, warning):
    if pct is not None:
        usage(home, "claude-two", pct, age)
    assert env.run() is True
    assert warning is None or warning in compact.log_path().read_text()


def test_abort_before_down_calls_it_off(env, monkeypatch):
    p = env.plan()
    real = handoff.wind_down

    def then_abort(cfg, p):
        out = real(cfg, p)
        handoff.abort()
        return out
    monkeypatch.setattr(handoff, "wind_down", then_abort)
    assert handoff.run(config.load(), p) is False
    assert env.fake.stops() == [] and "called off (hk handoff abort)" in env.alarms[-1][1]
    assert sorted(a for _, a, t in env.fake.prompts("s1") if t.startswith(CANCEL)) == ["api", "web"]


def test_an_abort_from_before_this_run_does_not_count(env):
    handoff.abort()
    env.clock[0] += 60
    assert env.run() is True


def test_abort_cli(env, capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["handoff", "abort"])
    assert e.value.code == 0 and "abort requested" in capsys.readouterr().out and handoff.abort_path().exists()


def test_every_agent_is_held_while_it_prepares(env):
    env.run()
    assert env.holds_at_prompt[1] == ["s1/w1:p1@hk-handoff", "s1/w2:p1@hk-handoff"]
    assert not compact.holds()


# --- the switch ---------------------------------------------------------------------------------------------

def test_switch_starts_only_the_agents_of_from_and_resumes_them(env):
    resume_mode(env)                                   # [handoff] conversation = "resume"
    assert env.run() is True
    assert env.fake.stops() == ["s1"]
    assert sorted(env.fake.started("s2")) == ["api", "web"]       # not docs (s2's autostart), not web-review
    starts = [a for s, a in env.fake.calls if s == "s2" and a[:2] == ("agent", "start")]
    assert all(a[a.index("--kind") + 1] == "claude" for a in starts)
    assert {a[2]: resume_args(a) for a in starts} == {"api": ["--resume", "sid-api"], "web": ["--resume", "sid-web"]}
    resumes = env.fake.prompts("s2")
    assert sorted(a for _, a, _ in resumes) == ["api", "web"]
    for _, _, text in resumes:
        assert "same conversation" in text and "ListAgents" in text and "CronList" in text and "/clear" not in text
        assert re.search(r"RESUMED id=[0-9a-f]{6}$", text)
    assert set(env.read_in) == {str(env.c2)}                                  # RESUMED read in <to>'s profile
    acts = env.actions()
    assert acts[:4] == ["handoff_prepare", "handoff_prepare", "handoff_ready", "handoff_ready"]
    assert "handoff_down" in acts and "handoff_up" in acts and acts.count("handoff_resumed") == 2
    assert acts.count("handoff_copied") == 2
    assert acts[-1] == "handoff_done" and env.alarms[-1] == ("s2", "hk handoff s1 -> s2: every agent resumed")
    entry = json.loads(compact.log_path().read_text().splitlines()[-1])
    assert entry["kind"] == "handoff" and entry["reason"].endswith("(herdr-kit 0.0.0 abc)")


def test_handoff_end_notes_target_priority(env, monkeypatch, capsys):
    # the 05:00 handoff ran from the daemon and left <to>'s server, and every pane in it, at PRI 4
    resume_mode(env)
    monkeypatch.setattr(handoff.herdr, "server_priority", lambda name, **kw: (99, 4) if name == "s2" else None)
    assert env.run() is True
    low = [json.loads(x) for x in compact.log_path().read_text().splitlines()
           if '"server_low_priority"' in x]
    assert [(e["session"], e["pid"], e["pri"]) for e in low] == [("s2", 99, 4)]
    text = compact.LOW_SERVER_TEXT.format(s="s2", n=4)
    assert ("s2", text) in env.alarms
    assert text in capsys.readouterr().out
    assert env.actions()[-1] == "handoff_done"


def test_the_conversation_is_copied_and_an_older_copy_kept(env):
    src = env.transcript("api", ['{"n": 1}'])
    (src.parent / "sid-api" / "subagents").mkdir(parents=True)
    (src.parent / "sid-api" / "subagents" / "a.jsonl").write_text("sub")
    (env.c1 / "tasks" / "sid-api").mkdir(parents=True)
    (env.c1 / "tasks" / "sid-api" / "1.json").write_text("task")
    old = env.c2 / "projects" / "-api" / "sid-api.jsonl"
    old.parent.mkdir(parents=True)
    old.write_text("older copy")
    assert env.run() is True
    assert old.read_text() == '{"n": 1}\n'
    assert [x.read_text() for x in old.parent.glob("sid-api.jsonl.bak-*")] == ["older copy"]
    assert (old.parent / "sid-api" / "subagents" / "a.jsonl").read_text() == "sub"
    assert (env.c2 / "tasks" / "sid-api" / "1.json").read_text() == "task"


def test_no_transcript_starts_fresh_from_the_state_file(env, capsys):
    resume_mode(env)                                   # [handoff] conversation = "resume"
    (env.c1 / "projects" / "-web" / "sid-web.jsonl").unlink()
    assert env.run() is True
    starts = {a[2]: a for s, a in env.fake.calls if s == "s2" and a[:2] == ("agent", "start")}
    assert "--resume" not in starts["web"] and "--resume" in starts["api"]
    texts = {a: t for _, a, t in env.fake.prompts("s2")}
    assert "starts without its earlier conversation" in texts["web"] and str(env.state) in texts["web"]
    assert "handoff_fallback" in env.actions()


def test_the_copy_waits_for_the_claude_processes_of_from(env, monkeypatch):
    seen = []

    def procs(sname, cdir):
        seen.append((sname, cdir))
        return [(42, "w1:p1")] if len(seen) < 3 else []
    monkeypatch.setattr(handoff, "claude_procs", procs)
    assert env.run() is True
    assert seen == [("s1", str(env.c1))] * 3 and "still alive" not in compact.log_path().read_text()


def test_a_process_alive_after_down_starts_fresh_without_a_copy(env, monkeypatch):
    resume_mode(env)                                   # [handoff] conversation = "resume"
    monkeypatch.setattr(handoff, "EXIT_SECONDS", 0)
    monkeypatch.setattr(handoff, "claude_procs", lambda sname, cdir: [(42, "w1:p1")])
    assert env.run() is True
    starts = {a[2]: a for s, a in env.fake.calls if s == "s2" and a[:2] == ("agent", "start")}
    assert "--resume" not in starts["api"] and "--resume" in starts["web"]      # api runs in w1:p1
    assert "still alive" in compact.log_path().read_text()


def test_precompact_only_for_an_idle_agent_with_a_warm_large_context(env, home, monkeypatch):
    resume_mode(env)                                   # [handoff] conversation = "resume"
    rec = {"schema": 1, "context_tokens": 700_000, "cache": {"expires_at": "2030-01-01T00:00:00Z"}}
    d = config.load().context["state_dir"]
    os.makedirs(d, exist_ok=True)
    (Path(d) / "sid-api.json").write_text(json.dumps(rec))
    (Path(d) / "sid-web.json").write_text(json.dumps({**rec, "context_tokens": 5_000}))
    monkeypatch.setattr(compact, "compact_proof", lambda cdir, sid, since: (700_000, 20_000))
    assert env.run() is True
    compacts = [(a, t) for _, a, t in env.fake.prompts("s1") if t.startswith("/compact")]
    assert [a for a, _ in compacts] == ["api"] and "session cron" in compacts[0][1]
    assert "handoff_compacted" in env.actions()


def test_a_rules_own_resume_template_wins(env, write_config):
    resume_mode(env)                                   # [handoff] conversation = "resume"
    path = config.config_path()
    path.write_text(path.read_text() + '[compact]\n[[compact.rule]]\nagents = ["api"]\n'
                                       'resume_template = "MINE {state_file} in {session}."\n')
    env.run()
    texts = {a: t for _, a, t in env.fake.prompts("s2")}
    assert texts["api"].startswith(f"MINE {env.state} in s2.") and "RESUMED id=" in texts["api"]
    assert "conversation moved with you and is complete" in texts["api"]      # the rule's text names its state file
    assert "is complete" not in texts["web"]
    assert texts["web"].startswith("herdr-kit handoff: this agent was moved from session s1 to s2")


def test_a_blocked_start_waits_for_the_owner_and_the_others_resume(env, capsys):
    resume_mode(env)                                   # [handoff] conversation = "resume"
    env.fake.blocked.add("web")
    assert env.run() is False
    assert sorted(a for _, a, _ in env.fake.prompts("s2")) == ["api", "web"] and env.fake.typed("s2") == []
    out = capsys.readouterr().out
    assert re.search(r"web\s+yes\s+blocked\s+waiting for the owner", out)
    assert re.search(r"api\s+yes\s+yes\s+yes", out)
    assert "handoff_blocked" in env.actions() and "handoff_resumed" in env.actions()
    assert "web waiting for the owner" in env.alarms[-1][1] and env.fake.stops() == ["s1"]   # s2 keeps running
    assert re.search(r"resume prompt for web.*\n.*herdr-kit handoff: this agent was moved from session s1 to s2", out)


PARTIAL = ("do not `hk open s1`", "for each agent not resumed, send its resume prompt from", "`hk handoff s2 s1`")


def test_the_summary_after_a_partial_result_never_suggests_opening_from(env):
    """`hk open <from>` after some agents started in <to> would run them twice."""
    env.fake.blocked.add("web")
    env.resumed.discard("api")
    p = env.plan()
    p["log"] = "/logs/h.log"
    assert handoff.run(config.load(), p) is False
    s, text = env.alarms[-1]
    assert s == "s2" and text.startswith("hk handoff s1 -> s2: web waiting for the owner; api: no RESUMED")
    assert "/logs/h.log" in text and all(x in text for x in PARTIAL)
    assert "`hk open s1` restores" not in text


def test_an_unexpected_error_after_agents_started_does_not_suggest_opening_from(env, monkeypatch):
    def broken(*a, **k):
        raise KeyError("resume")
    monkeypatch.setattr(handoff, "collect", broken)
    assert handoff.run(config.load(), env.plan()) is False
    assert sorted(env.fake.started("s2")) == ["api", "web"]
    text = env.alarms[-1][1]
    assert "KeyError" in text and "`hk handoff resume s2` finishes the move" in text
    assert "`hk open s1` restores" not in text


def test_no_resumed_is_sent_once_more_then_reported(env):
    env.resumed.discard("web")
    assert env.run() is False
    assert sorted(a for _, a, _ in env.fake.prompts("s2")) == ["api", "web", "web"]
    assert "handoff_resend" in env.actions()
    assert "web: no RESUMED" in env.alarms[-1][1] and env.fake.stops() == ["s1"]


def busy_reconcile(monkeypatch, times):
    """reconcile.reconcile raises ReconcileBusy the first `times` calls (the fresh server's startup hook holds the
    lock), then runs as usual; returns the list of calls."""
    real, calls = reconcile.reconcile, []

    def fake(cfg, session, **kw):
        calls.append(session.name)
        if len(calls) <= times:
            raise reconcile.ReconcileBusy(f"[{session.name}] another reconcile of this session still runs after 120 s")
        return real(cfg, session, **kw)
    monkeypatch.setattr(reconcile, "reconcile", fake)
    return calls


def test_one_busy_reconcile_lock_is_waited_out(env, monkeypatch, capsys):
    calls = busy_reconcile(monkeypatch, 1)
    assert env.run() is True
    assert calls == ["s2", "s2"] and sorted(env.fake.started("s2")) == ["api", "web"]
    acts = env.actions()
    assert "handoff_wait" in acts and acts.index("handoff_wait") < acts.index("handoff_up")
    assert acts[-1] == "handoff_done"
    out = capsys.readouterr().out
    assert "reconcile lock of s2 busy after" in out and "trying once more" in out


def test_a_reconcile_lock_busy_twice_ends_with_the_alarm(env, monkeypatch):
    calls = busy_reconcile(monkeypatch, 2)
    assert env.run() is False
    assert calls == ["s2", "s2"] and env.fake.started("s2") == []
    assert env.actions().count("handoff_wait") == 1 and env.actions()[-1] == "handoff_failed"
    text = env.alarms[-1][1]
    assert "hk up s2 failed" in text and "another reconcile" in text and "2 tries" in text
    assert "`hk handoff resume s2` finishes the move" in text and "`hk open s1` restores" not in text


def test_failure_after_down_alarms_and_never_stops_to(env, monkeypatch):
    def broken(session, dry=False):
        raise SystemExit("[s2] server did not start")
    monkeypatch.setattr(reconcile, "ensure_server", broken)
    assert env.run() is False
    assert env.fake.stops() == ["s1"] and env.fake.started("s2") == []
    assert env.actions()[-1] == "handoff_failed" and "hk up s2 failed" in env.alarms[-1][1]
    assert "`hk handoff resume s2` finishes the move" in env.alarms[-1][1]    # the conversations are copied
    assert not compact.holds()


def test_from_that_does_not_stop_starts_nothing(env, monkeypatch):
    monkeypatch.setattr(herdr, "stop", lambda name, wait=60: False)
    assert env.run() is False
    assert env.fake.started("s2") == [] and "s1 still running" in env.alarms[-1][1]
    assert handoff_progress.load("s2") is None             # <from> runs on: nothing holds <to>


def test_run_file_reads_the_plan(env, tmp_path):
    p = env.plan()
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(p))
    with pytest.raises(SystemExit) as e:
        cli.main(["handoff", "--run", str(path)])
    assert e.value.code == 0 and env.fake.stops() == ["s1"]


# --- the caller's own hold and <to>'s saved layout -----------------------------------------------------------

def test_the_callers_own_hold_is_not_even_a_note(env):
    """An operator holds itself before multi-step work; that hold is not noted for its own handoff. Anyone else's
    hold on the caller (an HQ lease) is a note; none stops the move."""
    restart.set_hold("s1/w1:p1", 60, "handoff")
    here = ("s1", "w1:p1")
    assert env.plan(here=here)["notes"] == [] and env.plan(here=here)["refusals"] == []
    assert "s1/api: hold s1/w1:p1 (handoff)" in env.plan()["notes"]
    restart.set_hold("s1/w1:p1@w9:p1", 30, "hq")
    assert "s1/api: hold s1/w1:p1@w9:p1 (hq)" in env.plan(here=here)["notes"]


def test_the_callers_own_hold_passes_the_recheck(env):
    restart.set_hold("s1/w1:p1", 60, "handoff")
    p = env.plan(here=("s1", "w1:p1"))
    assert handoff.run(config.load(), p) is True and env.fake.stops() == ["s1"]


def saved_layout(env, home):
    d = home / "herdr" / "sessions" / "s2"
    (d / "session-snapshots").mkdir(parents=True)
    (d / "session.json").write_text('{"workspaces": []}')
    (d / "session-history.json").write_text("{}")
    (d / "herdr-server.log").write_text("log")
    env.fake.dirs["s2"] = str(d)
    return d


def test_a_saved_layout_of_to_is_moved_aside_before_up(env, home, monkeypatch):
    """Herdr would restore <to>'s old conversations into the panes; the run moves the saved layout aside first
    (nothing is deleted) so every agent starts fresh."""
    d = saved_layout(env, home)
    p = env.plan()
    assert p["layout"] == str(d)
    seen = []
    up = reconcile.ensure_server
    monkeypatch.setattr(reconcile, "ensure_server", lambda s, dry=False: seen.append(sorted(x.name for x in d.iterdir()))
                        or up(s, dry))
    assert handoff.run(config.load(), p) is True
    bak = [x for x in d.iterdir() if x.name.startswith("bak-")]
    assert len(bak) == 1 and sorted(x.name for x in bak[0].iterdir()) == ["session-history.json", "session-snapshots",
                                                                         "session.json"]
    assert seen[0] == [bak[0].name, "herdr-server.log"]                     # moved before <to> came up
    assert "handoff_layout" in env.actions()


def test_keep_layout_and_a_stop_before_down_leave_the_layout(env, home):
    d = saved_layout(env, home)
    assert env.plan(keep_layout=True)["layout"] is None
    handoff.abort()
    assert handoff.run(config.load(), {**env.plan(), "started": env.clock[0]}) is False
    assert sorted(x.name for x in d.iterdir()) == ["herdr-server.log", "session-history.json", "session-snapshots",
                                                   "session.json"]


def test_a_running_to_keeps_its_layout(env, home):
    saved_layout(env, home)
    env.fake.sessions["s2"]["running"] = True
    assert env.plan()["layout"] is None


def test_the_plan_names_the_layout_move(env, home, capsys, monkeypatch):
    d = saved_layout(env, home)
    with pytest.raises(SystemExit):
        cli.main(["handoff", "s1", "s2", "--dry-run"])
    assert f"saved layout of s2 in {d} is moved aside to bak-<time>/" in capsys.readouterr().out
    with pytest.raises(SystemExit):
        cli.main(["handoff", "s1", "s2", "--dry-run", "--keep-layout"])
    assert "moved aside" not in capsys.readouterr().out


# --- review: cancel notice, failures after down, pending panes in <to>, a partial layout move -----------------

def test_a_handoff_called_off_tells_every_agent_that_got_the_notice(env, home):
    usage(home, "claude-two", 99)
    assert handoff.run(config.load(), env.plan()) is False
    cancels = [(a, t) for _, a, t in env.fake.prompts("s1") if t.startswith(CANCEL)]
    assert sorted(a for a, _ in cancels) == ["api", "web"]
    assert all("weekly limit" in t and "nothing was stopped" in t for _, t in cancels)


def test_an_unexpected_error_after_down_alarms(env, monkeypatch):
    def broken(*a, **k):
        raise KeyError("workspaces")
    monkeypatch.setattr(reconcile, "start_agents", broken)
    assert handoff.run(config.load(), env.plan()) is False
    assert env.fake.stops() == ["s1"] and env.actions()[-1] == "handoff_failed"
    assert "KeyError" in env.alarms[-1][1] and "hk open s1" in env.alarms[-1][1]


def test_every_alarm_after_down_names_the_way_back(env, monkeypatch):
    monkeypatch.setattr(herdr, "stop", lambda name, wait=60: False)
    handoff.run(config.load(), env.plan())
    assert "hk open s1" in env.alarms[-1][1]


def test_to_with_conversations_pending_resume_is_refused(env):
    env.fake.sessions["s2"]["running"] = True
    env.fake.sessions["s2"]["workspaces"].append(
        {"id": "w1", "label": "api", "tabs": [], "panes": [{"pane_id": "w1:p1", "agent_session": {"value": "old"}}]})
    assert "s2 has panes with conversations pending resume (w1:p1)" in "\n".join(env.plan()["refusals"])


def test_a_partial_layout_move_names_what_moved(env, home, monkeypatch):
    saved_layout(env, home)
    real, calls = handoff.shutil.move, []

    def move(src, dst):
        calls.append(src)
        if len(calls) == 2:
            raise OSError("disk full")
        return real(src, dst)
    monkeypatch.setattr(handoff.shutil, "move", move)
    assert handoff.run(config.load(), env.plan()) is False and env.fake.stops() == []
    why = env.alarms[-1][1]
    assert "partly moved" in why and "session.json" in why and "disk full" in why


def test_a_custom_cancel_template_gets_every_placeholder_it_may_use(env):
    path = config.config_path()
    path.write_text(path.read_text() + '[handoff]\ncancel_template = "C {agent} {session} {project} {why} {from_session}"\n')
    env.fake.add("s2", agents=[("docs", "idle")])
    p = env.plan()
    env.fake.sessions["s2"]["running"] = True
    assert handoff.run(config.load(), p) is False
    texts = sorted(t for _, _, t in env.fake.prompts("s1") if t.startswith("C "))
    assert texts == ["C api s1 api s2 runs with agents (docs); it must be stopped or have none s1",
                     "C web s1 web s2 runs with agents (docs); it must be stopped or have none s1"]


# --- after the first real handoff (2026-10-14): trust, a busy pane, the pane's own session ----------------------

def profile(cdir, projects, **rest):
    f = Path(cdir) / ".claude.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({**rest, "projects": projects}))
    return f


def test_trust_of_from_is_copied_to_to_before_the_agents_start(env, home):
    """A profile that never opened a project asks whether to trust its folder, and the agent stops there."""
    api, web = str(home / "api"), str(home / "web")
    profile(env.c1, {api: {"hasTrustDialogAccepted": True}, web: {"hasTrustDialogAccepted": True}})
    dst = profile(env.c2, {api: {"hasTrustDialogAccepted": False, "lastCost": 5}}, numStartups=7)
    assert env.run() is True
    out = json.loads(dst.read_text())
    assert out["numStartups"] == 7 and out["projects"][api] == {"hasTrustDialogAccepted": True, "lastCost": 5}
    assert out["projects"][web] == {"hasTrustDialogAccepted": True}
    assert [json.loads(b.read_text())["projects"][api]["hasTrustDialogAccepted"]
            for b in env.c2.glob(".claude.json.bak-*")] == [False]
    acts = env.actions()
    assert acts.index("handoff_trust") < acts.index("handoff_started")


def a_claude_saves_while_we_wait(monkeypatch, f, **saved):
    """A live Claude Code holds `<f>.lock` (a directory, proper-lockfile) and, on the first wait, saves and lets go."""
    lock = f.with_name(f"{f.name}.lock")
    lock.mkdir()

    def sleep(_):
        if lock.exists():
            f.write_text(json.dumps({**json.loads(f.read_text()), **saved}))
            lock.rmdir()
    monkeypatch.setattr(handoff.time, "sleep", sleep)
    return lock


def test_trust_waits_for_the_lock_of_a_live_claude_and_keeps_what_it_saved(tmp_path, monkeypatch):
    """Claude Code saves `.claude.json` often and whole, under `.claude.json.lock`, re-reading it there (2.1.309,
    saveConfigWithLock). A write outside that lock either loses its save or is lost to it."""
    src = profile(tmp_path / "from", {"/api": {"hasTrustDialogAccepted": True}})
    dst = profile(tmp_path / "to", {}, numStartups=7)
    lock = a_claude_saves_while_we_wait(monkeypatch, dst, numStartups=8)
    assert handoff.copy_trust(src.parent, dst.parent, ["/api"], "s") == ["/api"]
    out = json.loads(dst.read_text())
    assert out["numStartups"] == 8 and out["projects"]["/api"] == {"hasTrustDialogAccepted": True}
    assert json.loads((dst.parent / ".claude.json.bak-s").read_text())["numStartups"] == 8
    assert not lock.exists()


def test_a_lock_nobody_renews_is_taken_over(tmp_path):
    """A killed Claude leaves the directory behind (~/.claude-d1, 2026-11-02 06:54); a live one renews it every 5 s."""
    src = profile(tmp_path / "from", {"/api": {"hasTrustDialogAccepted": True}})
    dst = profile(tmp_path / "to", {})
    lock = dst.with_name(".claude.json.lock")
    lock.mkdir()
    os.utime(lock, (1000, 1000))
    assert handoff.copy_trust(src.parent, dst.parent, ["/api"], "s") == ["/api"]
    assert not lock.exists()


def test_a_lock_that_stays_live_leaves_the_profile_alone_and_says_so(tmp_path, monkeypatch):
    src = profile(tmp_path / "from", {"/api": {"hasTrustDialogAccepted": True}})
    dst = profile(tmp_path / "to", {})
    before = dst.read_text()
    lock = dst.with_name(".claude.json.lock")
    lock.mkdir()
    monkeypatch.setattr(handoff, "PROFILE_LOCK_WAIT", 0)
    with pytest.raises(OSError, match="lock"):
        handoff.copy_trust(src.parent, dst.parent, ["/api"], "s")
    assert dst.read_text() == before and lock.is_dir()


def test_parallel_writes_to_one_profile_all_land(tmp_path):
    """A handoff starts its agents in parallel, and each start writes the same profile."""
    paths = [f"/p{i}" for i in range(16)]
    src = profile(tmp_path / "from", {x: {"hasTrustDialogAccepted": True} for x in paths})
    dst = profile(tmp_path / "to", {})
    with ThreadPoolExecutor(16) as pool:
        list(pool.map(lambda x: handoff.copy_trust(src.parent, dst.parent, [x], "s"), paths))
    assert sorted(json.loads(dst.read_text())["projects"]) == sorted(paths)


def test_a_profile_not_there_yet_is_not_created_when_nothing_is_trusted(tmp_path):
    src = profile(tmp_path / "from", {})
    assert handoff.copy_trust(src.parent, tmp_path / "to", ["/api"], "s") == []
    assert not (tmp_path / "to").exists()


def test_a_folder_an_agent_ran_in_is_trusted_in_to_even_when_from_does_not_record_it(env, home):
    """Claude Code may leave a folder untrusted in <from>'s file while its agent runs there past the dialog (seen with api and
    web, 2026-10-14 and 10-15): the running agent is the evidence, so <to> does not stop it on the dialog."""
    profile(env.c1, {str(home / "api"): {"hasTrustDialogAccepted": False}})
    dst = profile(env.c2, {})
    assert env.run() is True
    projects = json.loads(dst.read_text())["projects"]
    assert projects[str(home / "api")] == {"hasTrustDialogAccepted": True}
    assert projects[str(home / "web")] == {"hasTrustDialogAccepted": True}
    assert "handoff_trust" in env.actions()


def test_a_folder_of_an_agent_blocked_in_from_is_not_trusted_in_to(env, home):
    env.fake.agent("s1", "api")["agent_status"] = "blocked"
    profile(env.c1, {str(home / "api"): {"hasTrustDialogAccepted": False}})
    dst = profile(env.c2, {})
    env.run()
    projects = json.loads(dst.read_text())["projects"]
    assert str(home / "api") not in projects and projects[str(home / "web")] == {"hasTrustDialogAccepted": True}


def ran_trust(env, home, agents):
    """trust() for hand-made moved agents (project, cwd, status); the folders it trusts in <to>."""
    profile(env.c1, {})
    cfg = config.load()
    p = {"from": "s1", "to": "s2", "move": [{"agent": f"a{i}", "cdir": str(env.c1), "project": proj, "cwd": cwd,
                                             "status": status} for i, (proj, cwd, status) in enumerate(agents)]}
    handoff.trust(cfg, p, cfg.session("s1"), cfg.session("s2"), "t")
    f = env.c2 / ".claude.json"
    return {k for k, v in json.loads(f.read_text())["projects"].items() if v.get("hasTrustDialogAccepted")} \
        if f.exists() else set()


def test_ran_trust_covers_the_project_path_and_a_cwd_inside_it(env, home):
    (home / "api" / "sub").mkdir()
    assert ran_trust(env, home, [("api", str(home / "api" / "sub"), "idle")]) == {str(home / "api"),
                                                                                  str(home / "api" / "sub")}


def test_ran_trust_skips_a_cwd_outside_the_project(env, home):
    (home / "elsewhere").mkdir()
    assert ran_trust(env, home, [("api", str(home / "elsewhere"), "working")]) == {str(home / "api")}


def test_ran_trust_skips_a_symlink_out_of_the_project(env, home):
    (home / "outside").mkdir()
    (home / "api" / "link").symlink_to(home / "outside")
    assert ran_trust(env, home, [("api", str(home / "api" / "link"), "done")]) == {str(home / "api")}


def test_ran_trust_skips_an_agent_without_a_project(env, home):
    (home / "loose").mkdir()
    assert ran_trust(env, home, [(None, str(home / "loose"), "idle")]) == set()


@pytest.mark.parametrize("status", ["unknown", "dead", "blocked", "shell", ""])
def test_ran_trust_needs_a_status_past_startup(env, home, status):
    assert ran_trust(env, home, [("api", str(home / "api"), status)]) == set()


def test_without_a_profile_file_in_to_one_is_written(env, home):
    profile(env.c1, {str(home / "api"): {"hasTrustDialogAccepted": True}})
    assert env.run() is True
    assert json.loads((env.c2 / ".claude.json").read_text())["projects"] == {
        str(home / "api"): {"hasTrustDialogAccepted": True}, str(home / "web"): {"hasTrustDialogAccepted": True}}


def test_a_busy_pane_is_tried_again(env, monkeypatch):
    """A fresh pane whose shell is still starting is not yet an available shell."""
    env.fake.busy["web"] = 2
    assert env.run() is True
    assert env.fake.started("s2").count("web") == 3 and "handoff_resumed" in env.actions()


def test_a_pane_busy_until_the_deadline_is_reported(env, capsys):
    """2026-10-30 05:00: seven agents were still agent_pane_busy after 3 tries in 15 s while every agent started."""
    env.fake.busy["web"] = 999
    assert env.run() is False
    tries = env.fake.started("s2").count("web")
    assert tries == 1 + len(handoff.retry_waits()) and sum(handoff.retry_waits()) >= handoff.PANE_WAIT_SECONDS
    assert tries <= 12          # each try re-reads Herdr's agents and panes: a backoff, not one try every 5 s
    assert re.search(r"web\s+yes\s+no\s+.*agent_pane_busy", capsys.readouterr().out)


def test_a_start_line_refused_before_the_shell_prompt_is_tried_again(env):
    """Herdr: "the terminal is in canonical mode with a 1024-byte limit; wait for the shell prompt and retry"."""
    env.fake.long_line["web"] = 2
    assert env.run() is True
    assert env.fake.started("s2").count("web") == 3 and "handoff_resumed" in env.actions()


def test_another_start_error_is_not_tried_again(env):
    env.fake.raises["web"] = herdr.HerdrError("herdr agent start web failed: agent_kind_unknown: no such kind")
    assert env.run() is False
    assert env.fake.started("s2").count("web") == 1


def test_a_failed_start_logs_herdrs_error_code_after_a_long_command(env):
    """2026-10-30 05:00: handoff_failed kept the first 200 characters, the command, and lost Herdr's error code."""
    command = "herdr agent start web --kind claude --pane w1:p1 -- " + "--flag " * 60
    env.fake.raises["web"] = herdr.HerdrError(f"{command} failed: {{\"error\":{{\"code\":\"agent_kind_unknown\","
                                              f"\"message\":\"no such kind\"}}}}")
    assert env.run() is False
    reasons = [e["reason"] for e in map(json.loads, compact.log_path().read_text().splitlines())
               if e.get("action") == "handoff_failed" and e.get("agent") == "web"]
    assert reasons and reasons[0].startswith("not started: agent_kind_unknown: herdr agent start web")


def claude_process(cdir, pid, sid, kind="interactive"):
    f = Path(cdir) / "sessions" / f"{pid}.json"
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_text(json.dumps({"pid": pid, "sessionId": sid, "kind": kind}))


def test_the_sid_is_the_one_of_the_panes_own_claude_process(env, monkeypatch):
    """Herdr keeps the session a nested `claude -p` in the pane reported last; the pane's interactive claude
    process knows the conversation that runs there."""
    claude_process(env.c1, 42, "real-api")
    claude_process(env.c1, 43, "sid-api", kind="print")
    monkeypatch.setattr(handoff, "claude_procs", lambda sname, cdir: [(42, "w1:p1"), (43, "w1:p1")])
    p = env.plan()
    assert {a["agent"]: a["sid"] for a in p["move"]} == {"api": "real-api", "web": "sid-web"}
    assert any("api" in n and "real-api" in n and "sid-api" in n for n in p["notes"])


def test_two_interactive_processes_in_a_pane_keep_herdrs_session(env, monkeypatch):
    claude_process(env.c1, 42, "one")
    claude_process(env.c1, 43, "two")
    monkeypatch.setattr(handoff, "claude_procs", lambda sname, cdir: [(42, "w1:p1"), (43, "w1:p1")])
    assert {a["agent"]: a["sid"] for a in env.plan()["move"]}["api"] == "sid-api"


def test_the_resume_prompt_asks_for_cronlist_first(env):
    """--resume brings session crons back: re-creating every one doubled HQ's cron (2026-10-14)."""
    assert env.run() is True
    for _, _, text in env.fake.prompts("s2"):
        assert text.index("CronList") < text.index("CronCreate") and "only the" in text and "missing" in text


def test_the_trusted_profile_file_is_never_readable_by_others(env, home, monkeypatch):
    """.claude.json holds account metadata: the temp file is created 0600, not chmod-ed after it was written."""
    profile(env.c1, {str(home / "api"): {"hasTrustDialogAccepted": True}})
    modes = []
    real = handoff.os.replace

    def replace(src, dst):
        if Path(dst).name == ".claude.json":
            modes.append(os.stat(src).st_mode & 0o777)
        return real(src, dst)
    monkeypatch.setattr(handoff.os, "replace", replace)
    monkeypatch.setattr(Path, "chmod", lambda self, mode: pytest.fail("chmod after the write"))
    old = os.umask(0o022)
    try:
        assert env.run() is True
    finally:
        os.umask(old)
    assert modes == [0o600] and (os.stat(env.c2 / ".claude.json").st_mode & 0o777) == 0o600


@pytest.mark.parametrize("broken", ["src", "dst"])
def test_an_unreadable_profile_file_is_a_warning_in_the_log(env, home, broken):
    """A later "blocked during startup" then has its cause in the log."""
    profile(env.c1, {str(home / "api"): {"hasTrustDialogAccepted": True}})
    profile(env.c2, {})
    (env.c1 if broken == "src" else env.c2).joinpath(".claude.json").write_text("{not json")
    assert env.run() is True
    text = compact.log_path().read_text()
    assert "folder trust not copied" in text and ".claude.json" in text


def test_a_failed_write_leaves_no_temp_file(env, home, monkeypatch):
    profile(env.c1, {str(home / "api"): {"hasTrustDialogAccepted": True}})
    profile(env.c2, {})

    real = handoff.os.replace

    def full(src, dst):
        if Path(dst).name != ".claude.json":
            return real(src, dst)
        raise OSError("No space left on device")
    monkeypatch.setattr(handoff.os, "replace", full)
    assert env.run() is True
    assert not list(env.c2.glob(".claude.json.tmp-*")) and "No space left" in compact.log_path().read_text()


# --- --no-start and `hk handoff resume` (a machine restart between the two) ------------------------------------

def parked(env):
    p = env.plan()
    p["no_start"] = True
    assert handoff.run(config.load(), p) is True
    return p


def test_no_start_stops_from_copies_and_starts_nothing(env, home):
    profile(env.c1, {})
    parked(env)
    assert env.fake.stops() == ["s1"] and env.fake.started("s2") == [] and env.fake.prompts("s2") == []
    assert not env.fake.sessions["s2"]["running"]
    assert (env.c2 / "projects" / "-api" / "sid-api.jsonl").exists()
    assert json.loads((env.c2 / ".claude.json").read_text())["projects"][str(home / "api")]["hasTrustDialogAccepted"]
    pending = json.loads(handoff.pending_path("s2").read_text())
    assert pending["phase"] == "start" and set(pending["moved"]) == {"api", "web"}
    assert env.actions()[-1] == "handoff_parked"
    assert "hk handoff resume s2" in env.alarms[-1][1] and "not `hk open s2`" in env.alarms[-1][1]


def test_a_parked_move_leaves_no_active_marker(env):
    """The parked plan holds <to>; a dead run's marker would make `hk open s1` follow into a <to> nothing started."""
    parked(env)
    assert handoff_progress.load("s2") is None and handoff.pending_path("s2").exists()


def test_resume_starts_the_parked_agents_with_their_conversations(env, capsys):
    resume_mode(env)                                   # [handoff] conversation = "resume"
    parked(env)
    env.fake.calls.clear()
    assert handoff.run_file(config.load(), handoff.pending_path("s2")) is True
    starts = [a for s, a in env.fake.calls if s == "s2" and a[:2] == ("agent", "start")]
    assert {a[2]: resume_args(a) for a in starts} == {"api": ["--resume", "sid-api"], "web": ["--resume", "sid-web"]}
    assert sorted(a for _, a, _ in env.fake.prompts("s2")) == ["api", "web"] and env.fake.prompts("s1") == []
    assert not handoff.pending_path("s2").exists()
    assert env.alarms[-1] == ("s2", "hk handoff s1 -> s2: every agent resumed")
    assert re.search(r"api\s+yes\s+yes\s+yes", capsys.readouterr().out)


def test_resume_into_an_occupied_to_starts_nothing_and_keeps_the_pending_file(env):
    parked(env)
    env.fake.add("s2", agents=[("docs", "idle")])
    env.fake.sessions["s2"]["running"] = True
    env.fake.calls.clear()
    assert handoff.run_file(config.load(), handoff.pending_path("s2")) is False
    assert env.fake.started("s2") == [] and handoff.pending_path("s2").exists()
    assert "s2 runs with agents (docs)" in env.alarms[-1][1]


def test_resume_cli_detaches_the_pending_run(env, capsys, monkeypatch):
    parked(env)
    ran = []
    monkeypatch.setattr(handoff, "detach", lambda plan, log: ran.append((plan, log)))
    with pytest.raises(SystemExit) as e:
        cli.main(["handoff", "resume", "s2"])
    assert e.value.code == 0 and ran and Path(ran[0][0]) == handoff.pending_path("s2")
    assert "api" in capsys.readouterr().out
    with pytest.raises(SystemExit) as e:
        cli.main(["handoff", "resume", "s1"])
    assert e.value.code != 0


def test_a_new_handoff_into_a_session_with_a_parked_one_is_refused(env):
    parked(env)
    env.fake.add("s1", agents=[("api", "idle")])
    env.fake.sessions["s1"]["running"] = True
    assert any("parked handoff" in r for r in env.plan()["refusals"])


def test_up_of_a_session_with_a_parked_handoff_starts_no_agent(env, capsys):
    parked(env)
    cfg = config.load()
    reconcile.reconcile(cfg, cfg.session("s2"))           # s2 autostarts "*"
    assert env.fake.started("s2") == []
    assert "hk handoff resume s2" in capsys.readouterr().out


def test_no_start_cli_flag_reaches_the_plan(env, monkeypatch, capsys):
    seen = []
    monkeypatch.setattr(handoff, "detach", lambda plan, log: seen.append(json.loads(Path(plan).read_text())))
    with pytest.raises(SystemExit):
        cli.main(["handoff", "s1", "s2", "--no-start"])
    assert seen[0]["no_start"] is True and "nothing starts in s2" in capsys.readouterr().out


def test_a_plan_carries_via_only_when_a_switch_started_it_and_the_detached_run_reads_it(env, monkeypatch):
    """`stopped` forgets a switch's history entry only for a handoff the switch started: the marker rides in the plan
    file to `hk handoff --run`; a manual handoff's plan has no such key."""
    seen, ran = [], []
    monkeypatch.setattr(handoff, "detach", lambda plan, log: seen.append((Path(plan), json.loads(Path(plan).read_text()))))
    cfg = config.load()
    s1, s2 = cfg.session("s1"), cfg.session("s2")
    assert handoff.handoff(cfg, s1, s2)
    (_, manual), = seen
    assert "via" not in manual
    assert handoff.handoff(cfg, s1, s2, via="switch")        # the same second: the same plan file, overwritten
    path, switched = seen[1]
    assert switched["via"] == "switch"
    monkeypatch.setattr(handoff, "run", lambda cfg, p: ran.append(p) or True)
    handoff.run_file(cfg, str(path))
    assert ran[0]["via"] == "switch"


# --- an abort names the /compact already sent; a dialog closed later still gets the resume prompt ----------

def test_an_abort_after_precompact_names_the_agents_already_compacted(env, monkeypatch):
    p = env.plan()

    def compacted(cfg, p):
        p["compacted"] = ["api"]
    monkeypatch.setattr(handoff, "precompact", compacted)
    real = handoff.wind_down

    def then_abort(cfg, p):
        out = real(cfg, p)
        handoff.abort()
        return out
    monkeypatch.setattr(handoff, "wind_down", then_abort)
    assert handoff.run(config.load(), p) is False
    assert "/compact already done: api" in env.alarms[-1][1]


def test_a_blocked_agent_gets_its_resume_prompt_once_the_dialog_is_closed(env, monkeypatch):
    env.fake.blocked.add("web")
    real = env.fake.call

    def call(sname, *args, **kw):
        out = real(sname, *args, **kw)
        if sname == "s2" and args[:2] == ("agent", "get") and args[2] == "web" and env.clock[0] > dialog_closed[0]:
            if not any(a["name"] == "web" for a in env.fake.sessions["s2"]["agents"]):
                env.fake.sessions["s2"]["agents"].append({"name": "web", "agent": "claude", "pane_id": "w2:p1",
                                                          "agent_status": "idle", "agent_session": {"value": "sid-web"}})
            out = {"result": {"agent": env.fake.agent("s2", "web")}}
        return out
    dialog_closed = [env.clock[0] + 10_000]
    monkeypatch.setattr(herdr, "call", call)
    orig_wait = handoff.wait_dialogs

    def wait(*a, **kw):
        dialog_closed[0] = env.clock[0] + 60          # the owner answers a minute after the starts
        return orig_wait(*a, **kw)
    monkeypatch.setattr(handoff, "wait_dialogs", wait)
    assert env.run() is True
    assert sorted(a for _, a, _ in env.fake.prompts("s2")) == ["api", "web"]      # web's went with its start
    assert env.fake.typed("s2") == []
    assert "handoff_blocked" in env.actions() and env.actions().count("handoff_resumed") == 2


# --- a new conversation in <to> (2026-10-17) ---------------------------------------------------------------
# Resumed on another profile, every conversation is read again on a cold cache: 7 resumes on 2026-10-16 wrote
# 1.18 M tokens to the cache (claude_a 81 -> 87 % of the week), a new conversation 13-53 k. So by default each
# agent starts a new conversation from its state file; the old one is still copied, to resume by hand.

def resume_mode(env):
    path = config.config_path()
    path.write_text(path.read_text() + '[handoff]\nconversation = "resume"\n')


def starts(env):
    return {a[2]: a for s, a in env.fake.calls if s == "s2" and a[:2] == ("agent", "start")}


def test_by_default_each_agent_starts_a_new_conversation_from_its_state_file(env):
    assert env.run() is True
    assert all("--resume" not in a for a in starts(env).values()) and len(starts(env)) == 2
    assert env.actions().count("handoff_copied") == 2                  # still copied, to resume by hand
    texts = {a: t for _, a, t in env.fake.prompts("s2")}
    copied = env.c2 / "projects" / "-api" / "sid-api.jsonl"
    assert str(env.state) in texts["api"] and str(copied) in texts["api"] and "new conversation" in texts["api"]
    assert "same conversation" not in texts["api"] and "is complete" not in texts["api"]
    assert "CronList" in texts["api"] and re.search(r"RESUMED id=[0-9a-f]{6}$", texts["api"])
    assert env.actions().count("handoff_resumed") == 2


def test_the_notice_says_a_new_conversation_starts_from_the_state_file(env):
    env.run()
    notices = [t for _, _, t in env.fake.prompts("s1") if "READY-FOR-HANDOFF" in t]
    assert len(notices) == 2
    for t in notices:
        assert "new conversation" in t and "First step after the move" in t and "full history" not in t


def test_a_state_file_not_written_after_the_notice_resumes_the_conversation(env):
    os.utime(env.state, (env.clock[0] - 3600, env.clock[0] - 3600))
    assert env.run() is True
    assert {n: resume_args(a) for n, a in starts(env).items()} == {"api": ["--resume", "sid-api"],
                                                                  "web": ["--resume", "sid-web"]}
    assert "state file not confirmed: the conversation is resumed" in compact.log_path().read_text()


def test_an_agent_without_ready_resumes_its_conversation(env):
    env.replies["web"] = ""
    assert env.run() is True
    assert "--resume" not in starts(env)["api"] and resume_args(starts(env)["web"]) == ["--resume", "sid-web"]
    texts = {a: t for _, a, t in env.fake.prompts("s2")}
    assert "same conversation" in texts["web"] and "new conversation" in texts["api"]


def test_no_precompact_when_conversations_start_new(env, monkeypatch):
    rec = {"schema": 1, "context_tokens": 700_000, "cache": {"expires_at": "2030-01-01T00:00:00Z"}}
    d = config.load().context["state_dir"]
    os.makedirs(d, exist_ok=True)
    (Path(d) / "sid-api.json").write_text(json.dumps(rec))
    monkeypatch.setattr(compact, "compact_proof", lambda cdir, sid, since: (700_000, 20_000))
    assert env.run() is True
    assert not [t for _, _, t in env.fake.prompts("s1") if t.startswith("/compact")]


def test_conversation_resume_keeps_resuming(env):
    resume_mode(env)
    assert env.run() is True
    assert {n: resume_args(a) for n, a in starts(env).items()} == {"api": ["--resume", "sid-api"],
                                                                  "web": ["--resume", "sid-web"]}
    notices = [t for _, _, t in env.fake.prompts("s1") if "READY-FOR-HANDOFF" in t]
    assert all("full history" in t for t in notices)


def test_a_parked_plan_of_an_older_version_resumes(env):
    p = parked(env)
    pending = json.loads(handoff.pending_path("s2").read_text())
    for w in pending["wound"].values():
        w.pop("fresh_ok", None)                                    # 0.15.0 did not record it
    handoff.pending_path("s2").write_text(json.dumps(pending))
    env.fake.calls.clear()
    assert handoff.run_file(config.load(), handoff.pending_path("s2")) is True
    assert all(resume_args(a)[0] == "--resume" for a in starts(env).values()) and p


def test_resume_dry_run_names_a_new_conversation(env, capsys):
    parked(env)
    capsys.readouterr()
    assert handoff.resume_parked(config.load(), "s2", dry_run=True) is True
    out = capsys.readouterr().out
    assert "new conversation from its state file" in out and "--resume" not in out


def test_the_weekly_usage_of_to_is_logged_before_and_after(env, monkeypatch):
    snaps = iter([{"seven_day_pct": 10, "at": env.clock[0]}, {"seven_day_pct": 11, "at": env.clock[0]}])
    monkeypatch.setattr(handoff, "usage_snapshot", lambda session: next(snaps, None))
    monkeypatch.setattr(handoff, "limit_reached", lambda cfg, p, dst: "")
    assert env.run() is True
    reasons = [x["reason"] for x in map(json.loads, compact.log_path().read_text().splitlines())
               if x["action"] == "handoff_usage"]
    assert reasons[0].startswith("s2 at 10% of its weekly limit before the start")
    assert reasons[1].startswith("s2 at 11% of its weekly limit after the start (+1 pp")


def test_a_state_file_without_a_first_step_is_a_warning_only(env):
    assert env.run() is True                                     # the fixture's state file has no such section
    assert all("--resume" not in a for a in starts(env).values())
    assert compact.log_path().read_text().count('has no section \\"First step after the move\\"') == 2


def test_a_state_file_with_a_first_step_gives_no_warning(env):
    env.state.write_text(env.state.read_text() + "## First step after the move\n- run the tests\n")
    os.utime(env.state, (env.clock[0] + 10, env.clock[0] + 10))
    assert env.run() is True and "has no section" not in compact.log_path().read_text()


def test_a_resumed_fallback_logs_the_context_it_reads_again(env):
    d = config.load().context["state_dir"]
    os.makedirs(d, exist_ok=True)
    (Path(d) / "sid-web.json").write_text(json.dumps({"schema": 1, "context_tokens": 340_000}))
    env.replies["web"] = ""
    assert env.run() is True
    assert "the conversation is resumed (340k of context on a cold cache)" in compact.log_path().read_text()


def test_a_first_step_heading_in_another_catalog_language_counts(env):
    env.state.write_text(env.state.read_text() + "## Pierwszy krok po przejściu\n- testy\n")
    os.utime(env.state, (env.clock[0] + 10, env.clock[0] + 10))
    assert env.run() is True and "has no section" not in compact.log_path().read_text()


# --- session crons: CronList in <from> named in the resume prompt and checked in <to> ----------------------

HOURLY = {"cron": "7 * * * *", "prompt": "check the deploy", "recurring": True}
REMIND = {"cron": "30 14 20 10 *", "prompt": "remind:\n{owner} reviews", "recurring": False}


def with_crons(env, lines, before, after, resend=None):
    """api's CronList in <from> shows `before`; after RESUMED in <to> its CronList shows `after`, and `resend` once
    the missing crons are named (None: no CronList then)."""
    env.transcript("api", lines.cronlist(env.clock[0] + 1, before))
    to = env.c2 / "projects" / "-api" / "new-api.jsonl"
    plain = env.fake.on_prompt

    def on_prompt(sname, agent, text):
        plain(sname, agent, text)
        if sname != "s2" or agent != "api":
            return
        now = env.clock[0]
        if "RESUMED" in text:
            to.parent.mkdir(parents=True, exist_ok=True)
            to.write_text("\n".join(lines.said(now + 1, f"RESUMED id={env_ident(text)}", end=False)
                                    + lines.cronlist(now + 2, after) + lines.said(now + 3, "ok")) + "\n")
        elif "lacks these session crons" in text and resend is not None:
            with open(to, "a") as fh:
                fh.write("\n".join(lines.cronlist(now + 2, resend) + lines.said(now + 3, "ok")) + "\n")
        os.utime(to, (now + 5, now + 5))
    env.fake.on_prompt = on_prompt
    return to


def env_ident(text):
    return re.search(r"RESUMED id=\{?([0-9a-f]{6})", text).group(1)


def test_the_notice_asks_for_cronlist_before_ready(env):
    assert env.run() is True
    for _, _, text in env.fake.prompts("s1"):
        if "READY-FOR-HANDOFF" in text:
            assert "CronList" in text and text.index("READY-FOR-HANDOFF") < text.index("Before the READY line")


def test_crons_of_from_are_named_and_found_back_in_to(env, transcript_lines, capsys):
    with_crons(env, transcript_lines, [HOURLY, REMIND], [HOURLY, REMIND])
    assert env.run() is True
    text = next(t for s, a, t in env.fake.prompts("s2") if a == "api")
    assert '"check the deploy"' in text and '"remind:\\n{owner} reviews"' in text and "recurring=false" in text
    assert "The session crons" not in next(t for s, a, t in env.fake.prompts("s2") if a == "web")   # no CronList
    acts = env.actions()
    assert "handoff_crons" in acts and "handoff_crons_ok" in acts and "handoff_crons_resend" not in acts
    assert re.search(r"^api\s+yes\s+yes\s+yes\s+2/2\s", capsys.readouterr().out, re.M)


def test_a_missing_cron_is_named_once_more_and_then_found(env, transcript_lines):
    with_crons(env, transcript_lines, [HOURLY, REMIND], [HOURLY], resend=[HOURLY, REMIND])
    assert env.run() is True
    named = [t for s, a, t in env.fake.prompts("s2") if "lacks these session crons" in t]
    assert len(named) == 1 and "remind" in named[0] and "check the deploy" not in named[0]
    assert "handoff_crons_resend" in env.actions() and "handoff_crons_ok" in env.actions()


def test_a_cron_still_missing_is_a_problem_in_the_alarm(env, transcript_lines):
    with_crons(env, transcript_lines, [HOURLY, REMIND], [REMIND])
    assert env.run() is False
    assert "handoff_crons_missing" in env.actions()
    assert "api: 1 session cron(s) missing" in env.alarms[-1][1]


def test_a_doubled_cron_is_a_warning(env, transcript_lines):
    with_crons(env, transcript_lines, [HOURLY], [HOURLY, HOURLY])
    assert env.run() is True
    log = compact.log_path().read_text()
    assert "session cron(s) doubled" in log


# --- start_batch (0.30.0, ignored since 0.39.0), watches follow the agent ------------------------------------

def handoff_key(env, line):
    path = config.config_path()
    path.write_text(path.read_text() + f"[handoff]\n{line}\n")


@pytest.mark.parametrize("value", ["-1", '"4"', "true", "2.5"])
def test_start_batch_must_be_a_whole_number_from_0(env, value):
    handoff_key(env, f"start_batch = {value}")
    with pytest.raises(config.ConfigError, match="handoff.start_batch"):
        config.load()


WATCHES = '''
[[watch]]
name = "api-gate"
agent = "s1/api"
command = ["/bin/true"]
every = "5m"
[[watch]]
name = "ops-gate"
agent = "s1/ops"
command = ["/bin/true"]
every = "5m"
'''


def test_a_watch_pinned_to_from_follows_its_agent_to_to(env):
    path = config.config_path()
    path.write_text(path.read_text() + WATCHES)
    assert env.run() is True
    text = path.read_text()
    assert 'agent = "s2/api"' in text and 'agent = "s1/api"' not in text
    assert 'agent = "s1/ops"' in text                                  # ops did not move
    assert [w.agent for w in config.load().watches] == ["s2/api", "s1/ops"]
    backups = list(path.parent.glob("config.toml.bak-*"))
    assert len(backups) == 1 and 'agent = "s1/api"' in backups[0].read_text()
    assert "handoff_watch" in env.actions()


def test_no_pinned_watch_leaves_the_config_alone(env):
    path = config.config_path()
    before = path.read_text()
    assert env.run() is True
    assert path.read_text() == before and not list(path.parent.glob("config.toml.bak-*"))


def test_only_the_agent_line_of_a_watch_is_rewritten(env):
    path = config.config_path()
    path.write_text(path.read_text() + '[handoff]\nfresh_template = """Read your state file.\nagent = "s1/api"\n"""\n'
                    + WATCHES)
    assert env.run() is True
    text = path.read_text()
    assert 'Read your state file.\nagent = "s1/api"\n"""' in text          # a template line stays as written
    assert [w.agent for w in config.load().watches] == ["s2/api", "s1/ops"]


# --- one parallel start; prompted workers, sleeping idlers (2026-10-28) -------------------------------------

def quiet(env, *agents):
    """`agents` answer READY with work=no after a CronList with no job, and the state file lists no background
    task."""
    for a in agents:
        env.replies[a] = "READY-FOR-HANDOFF id={id} state={state} work=no"
        env.transcript(a, no_crons(env.clock[0] + 1))
    env.state.write_text("# state\n## Background tasks\n- none\n")
    os.utime(env.state, (env.clock[0] + 10, env.clock[0] + 10))


def test_every_agent_starts_without_waiting_for_another(env):
    import threading
    release, web_started = threading.Event(), threading.Event()

    def on_start(sname, args):
        if sname != "s2":
            return
        if args[2] == "api":
            assert release.wait(5), "api's start was never released"
        else:
            web_started.set()
            release.set()                               # web started while api's start was still blocked
    env.fake.on_start = on_start
    assert env.run() is True
    assert web_started.is_set() and sorted(env.fake.started("s2")) == ["api", "web"]


def test_a_working_agent_gets_its_prompt_as_its_start_argument(env):
    assert env.run() is True
    args = starts(env)["api"]
    assert "RESUMED id=" in given(args) and "\n" not in given(args)
    assert len(args[-1].encode()) < reconcile.TYPED_LINE_MAX       # a long prompt reaches the agent through a file
    assert not [a for _, a, _ in env.fake.typed("s2") if a == "api"]
    assert handoff_progress.load("s2") is None                        # the move is over: the marker is gone


def test_an_idle_agent_without_work_sleeps_with_its_text_in_the_inbox(env, monkeypatch):
    quiet(env, "web")
    progress, real = [], handoff_progress.mark

    def mark(p, agent, state, why=""):
        progress.append((agent, state))
        real(p, agent, state, why)
    monkeypatch.setattr(handoff_progress, "mark", mark)
    assert env.run() is True
    web = starts(env)["web"]
    assert given(web) is None and not [a for _, a, _ in env.fake.typed("s2") if a == "web"]
    msgs = inbox.pending("s2", "web")
    assert len(msgs) == 1 and str(env.state) in msgs[0][1]["body"] and "RESUMED" not in msgs[0][1]["body"]
    assert msgs[0][1]["from"] == "herdr-kit"
    assert ("web", "asleep") in progress and ("api", "prompted") in progress
    assert inbox.pending("s2", "api") == []


@pytest.mark.parametrize("fact", ["working", "crons", "hold", "background"])
def test_facts_override_work_no(env, fact):
    quiet(env, "web")
    a, w = {"agent": "web", "pane": "w2:p1"}, {"work": "no", "state": str(env.state), "crons": [], "holds": []}
    if fact == "working":
        w["status"] = "working"
    elif fact == "crons":
        w["crons"] = [{"id": "c1", "cron": "0 * * * *", "prompt": "x"}]
    elif fact == "hold":
        w["holds"] = ["s1/w2:p1@hq"]
    else:
        env.state.write_text("# state\n## Background tasks\n- Monitor on CI run 123\n")
    assert handoff.has_work(a, w, {}, set()) is True
    assert handoff.has_work(a, {"work": "no"}, {}, set()) is False


def test_work_missing_counts_as_yes():
    assert handoff.has_work({"agent": "x", "pane": "p"}, {}, {}, set()) is True
    assert handoff.has_work({"agent": "x", "pane": "p"}, {"work": "no"}, {}, set()) is False
    assert handoff.has_work({"agent": "x", "pane": "p"}, {"work": "no"}, {"x": {"status": "working"}}, set()) is True
    assert handoff.has_work({"agent": "x", "pane": "p"}, {"work": "no"}, {}, {"s1/p@hq"}) is True


def test_a_start_prompt_becomes_plain_words_for_a_sleeper(env):
    path = config.config_path()
    path.write_text(path.read_text().replace('agents = ["Web", "Web-Review"]',
                                             'agents = ["Web", "Web-Review"]\nstart_prompts = { "Web" = "/web-start" }'))
    quiet(env, "web")
    assert env.run() is True
    body = inbox.pending("s2", "web")[0][1]["body"]
    assert body.startswith(i18n.message("handoff.wake_skill", "en").format(skill="web-start"))
    assert "/web-start" not in body
    assert i18n.message("handoff.wake_skill", "pl").format(skill="web-start") == "Uruchom skill web-start."


def test_one_agents_exception_does_not_stop_the_others(env):
    env.fake.raises["api"] = RuntimeError("boom")
    assert env.run() is False
    assert "web" in env.fake.started("s2")
    assert "api" in env.alarms[-1][1] and "RuntimeError" in env.alarms[-1][1]
    assert "handoff_failed" in env.actions()


def test_a_plain_session_in_a_plan_pane_is_prompted_not_started(env, monkeypatch):
    real = reconcile.start_agents

    def present(cfg, session, ws_id, proj, dry, only=None, **kw):
        if only == {"web"}:
            env.fake.sessions["s2"]["agents"].append({"name": "web", "agent": "claude", "pane_id": "w2:p1",
                                                      "agent_status": "idle", "agent_session": {"value": "x"}})
            return {"web": ("present", "w2:p1")}
        return real(cfg, session, ws_id, proj, dry, only=only, **kw)
    monkeypatch.setattr(reconcile, "start_agents", present)
    assert env.run() is True
    assert "web" not in env.fake.started("s2")
    assert [a for _, a, _ in env.fake.typed("s2") if a == "web"] == ["web"]


def test_the_start_prompt_hook_will_not_type_into_a_handoff_started_agent(env, home, monkeypatch):
    path = config.config_path()
    path.write_text(path.read_text().replace('name = "api"\npath = "~/api"\n',
                                             'name = "api"\npath = "~/api"\nstart_prompts = { api = "/start" }\n'))
    monkeypatch.delenv("HERDR_PLUGIN_STATE_DIR", raising=False)          # the run is detached from Herdr's plugin
    assert env.run() is True
    sent = json.loads((home / ".local/state/herdr/plugins/herdr-kit/start-prompts.json").read_text())
    assert set(sent) == {"s2/api"} and sent["s2/api"]["process"]


def test_watches_follow_before_any_start(env):
    path = config.config_path()
    path.write_text(path.read_text() + WATCHES)
    env.fake.raises.update(api=RuntimeError("x"), web=RuntimeError("y"))
    assert env.run() is False
    assert 'agent = "s2/api"' in path.read_text()


def test_the_active_marker_exists_before_from_stops(env, monkeypatch):
    seen, real = [], env.fake.call

    def spy(sname, *args, **kw):
        if args[:2] == ("session", "stop"):
            seen.append(handoff_progress.load("s2"))
        return real(sname, *args, **kw)
    monkeypatch.setattr(herdr, "call", spy)
    assert env.run() is True
    assert seen and seen[0] and set(seen[0]["progress"]) == {"api", "web"}
    assert json.loads(handoff_progress.last_path("s1").read_text())["to"] == "s2"


# --- RESUMED is collected after the move, never gating it (2026-10-28) -----------------------------------------

def late(env, monkeypatch, minutes, agents=("api", "web")):
    """RESUMED from `agents` in <to> only `minutes` after the first look for it."""
    real, first = restart.answer, []

    def answer(cdir, sid, rx, since):
        if sid is None:
            first.append(env.clock[0]) if not first else None
            if env.clock[0] - first[0] < minutes * 60 and any(f"id={env.fake_ident(a)}" in rx.pattern for a in agents):
                return None
        return real(cdir, sid, rx, since)
    monkeypatch.setattr(restart, "answer", answer)


@pytest.fixture
def idents(env):
    def ident(agent):
        texts = [t for _, a, t in env.fake.prompts("s2") if a == agent]
        return env_ident(texts[-1]) if texts else "------"
    env.fake_ident = ident
    return env


def test_the_move_is_reported_done_when_every_process_runs(env, monkeypatch):
    quiet(env, "web")
    seen = []
    monkeypatch.setattr(compact, "alarm", lambda s, text: seen.append((text, "handoff_resumed" in env.actions())))
    assert env.run() is True
    done = [(text, after) for text, after in seen if "prompted" in text]
    assert done == [("hk handoff s1 -> s2: all 2 run; 1 prompted, 1 asleep", False)]


def test_a_late_resumed_is_still_recorded(idents, monkeypatch):
    late(idents, monkeypatch, 9)
    assert idents.run() is True
    assert idents.actions().count("handoff_resumed") == 2 and "handoff_resend" not in idents.actions()
    assert idents.fake.typed("s2") == []


def test_no_resumed_at_15_min_resends_once_and_at_30_min_reports_with_the_command(env):
    env.resumed.discard("web")
    p = env.plan()
    p["log"] = str(compact.log_path().with_name("h.log"))
    began = env.clock[0]
    assert handoff.run(config.load(), p) is False
    assert [a for _, a, _ in env.fake.typed("s2")] == ["web"]                       # once, typed
    assert env.clock[0] - began >= handoff.GIVE_UP_MINUTES * 60
    text = env.alarms[-1][1]
    assert "web: no RESUMED within 30 min" in text and "herdr agent prompt web" in text and "HERDR_SESSION=s2" in text
    prompt = re.search(r'"\$\(cat (\S+)\)"', text).group(1)
    assert "RESUMED id=" in Path(prompt).read_text() and prompt.startswith(str(Path(p["log"]).parent))


def test_a_read_inbox_entry_marks_the_sleeper_woken(env, monkeypatch):
    quiet(env, "web")
    progress, mark = [], handoff_progress.mark
    monkeypatch.setattr(handoff_progress, "mark", lambda p, a, s, why="": (progress.append((a, s)), mark(p, a, s, why)))
    real = restart.answer

    def answer(cdir, sid, rx, since):
        for path, _ in inbox.pending("s2", "web"):          # the first prompt web gets attaches its inbox entry
            inbox.claim(path)
        return real(cdir, sid, rx, since)
    monkeypatch.setattr(restart, "answer", answer)
    assert env.run() is True
    assert ("web", "asleep") in progress and ("web", "woken") in progress


# --- hk handoff resume finishes a crashed move (2026-10-28) ------------------------------------------------------

def dead_pid():
    import subprocess
    proc = subprocess.Popen(["true"])
    proc.wait()
    return proc.pid


def crashed(env, progress, running=("api",), pid=None):
    """A move s1 -> s2 whose run died: s1 down, s2 up with `running` agents, the marker with `progress`."""
    p = env.plan()
    env.fake.sessions["s1"]["running"] = False
    env.fake.sessions.pop("s2")
    env.fake.add("s2", agents=[(n, "idle") for n in running])
    p["log"] = str(compact.log_path().with_name("crash.log"))
    handoff_progress.begin(p)
    m = handoff_progress.load("s2")
    m["pid"] = pid or dead_pid()
    m["progress"].update({n: {"state": s, "why": "", "at": 0} for n, s in progress.items()})
    m["wound"] = {n: {"ready": "yes", "state": str(env.state), "fresh_ok": True, "crons": None} for n in ("api", "web")}
    m["moved"] = {"api": None, "web": None}
    handoff_progress.write(handoff_progress.active_path("s2"), m)
    env.fake.calls.clear()
    return p


def test_resume_after_a_crash_starts_only_the_missing(env):
    crashed(env, {"api": "prompted", "web": "planned"})
    assert handoff.finish_crashed(env.cfg(), "s2") is True
    assert env.fake.started("s2") == ["web"] and env.fake.typed("s2") == []
    assert handoff_progress.load("s2") is None and json.loads(handoff_progress.last_path("s1").read_text())["to"] == "s2"


def test_resume_after_a_crash_prompts_a_plain_session_once(env):
    crashed(env, {"api": "resumed", "web": "started"}, running=("api", "web"))
    assert handoff.finish_crashed(env.cfg(), "s2") is True
    assert env.fake.started("s2") == [] and [a for _, a, _ in env.fake.typed("s2")] == ["web"]


def test_resume_refuses_while_the_handoff_process_lives(env, capsys):
    crashed(env, {"api": "prompted", "web": "planned"}, pid=os.getppid())
    assert handoff.finish_crashed(env.cfg(), "s2") is False
    assert env.fake.started("s2") == [] and "still lives" in capsys.readouterr().out
    assert handoff_progress.load("s2") is not None


def test_resume_dry_run_lists_what_it_would_do(env, capsys):
    crashed(env, {"api": "prompted", "web": "planned"})
    assert handoff.finish_crashed(env.cfg(), "s2", dry_run=True) is True
    out = capsys.readouterr().out
    assert re.search(r"start\s+web", out) and re.search(r"api\s.*prompted: untouched", out)
    assert env.fake.started("s2") == [] and handoff_progress.load("s2") is not None


def test_resume_cli_finishes_a_crashed_move_detached(env, monkeypatch, capsys):
    crashed(env, {"api": "prompted", "web": "planned"})
    ran = []
    monkeypatch.setattr(handoff, "detach", lambda plan, log: ran.append(plan))
    with pytest.raises(SystemExit) as e:
        cli.main(["handoff", "resume", "s2"])
    assert e.value.code == 0 and Path(ran[0]) == handoff_progress.active_path("s2")
    assert handoff.run_file(env.cfg(), ran[0]) is True and env.fake.started("s2") == ["web"]


def test_a_crashed_resumed_parked_move_is_finished_not_started_again(env):
    """A parked move resumed (unpark) whose run died: its marker still says phase=start; resume must finish it from
    the progress, never reset every agent to planned and start the running ones twice (review 2026-10-28)."""
    crashed(env, {"api": "prompted", "web": "planned"})
    m = handoff_progress.load("s2")
    m["phase"] = "start"
    handoff_progress.write(handoff_progress.active_path("s2"), m)
    assert handoff.run_file(env.cfg(), handoff_progress.active_path("s2")) is True
    assert env.fake.started("s2") == ["web"] and env.fake.typed("s2") == []


def test_an_agent_killed_between_its_start_and_its_mark_is_not_prompted_again(env):
    """The process exists with its prompt as soon as `agent start` returns: `starting` is marked before it, and a
    running `starting` agent is left alone by resume."""
    crashed(env, {"api": "starting", "web": "planned"})
    assert handoff.finish_crashed(env.cfg(), "s2") is True
    assert env.fake.started("s2") == ["web"] and env.fake.typed("s2") == []


def test_starting_is_marked_before_the_start_call(env, monkeypatch):
    seen = []

    def on_start(sname, args):
        if sname == "s2":
            seen.append((args[2], handoff_progress.load("s2")["progress"][args[2]]["state"]))
    env.fake.on_start = on_start
    assert env.run() is True
    assert sorted(seen) == [("api", "starting"), ("web", "starting")]


def test_a_move_that_died_before_its_copy_is_not_finished_in_to(env, capsys):
    """No `moved` in the marker: the run died between stopping <from> and copying; starting fresh agents in <to>
    could run them twice. Resume refuses and names the way back."""
    crashed(env, {"api": "planned", "web": "planned"}, running=())
    m = handoff_progress.load("s2")
    del m["moved"]
    handoff_progress.write(handoff_progress.active_path("s2"), m)
    assert handoff.finish_crashed(env.cfg(), "s2") is False
    out = capsys.readouterr().out
    assert env.fake.started("s2") == [] and "hk open s1" in out
    assert handoff_progress.load("s2") is None


def test_a_start_that_timed_out_with_the_agent_up_counts_as_started(env):
    """22 starts at once can time out while the agent is up: its prompt went with the start, so it is started (and
    waited for), never failed and prompted again by a resume."""
    def on_start(sname, args):
        if sname == "s2" and args[2] == "api":   # the agent comes up, then the start call times out
            pane = args[args.index("--pane") + 1]
            env.fake.sessions["s2"]["agents"].append({"name": "api", "agent": "claude", "pane_id": pane,
                                                      "workspace_id": pane.split(":")[0], "agent_status": "idle",
                                                      "agent_session": {"value": "new-api"}})
    env.fake.on_start = on_start
    env.fake.raises["api"] = herdr.HerdrError('herdr agent start api failed: "timeout"')
    assert env.run() is True
    assert env.fake.typed("s2") == []                # its prompt went with the start: never typed again


def test_a_failing_cost_never_fails_the_move(env, monkeypatch):
    from herdr_kit import spend

    def boom(*a, **k):
        raise FileNotFoundError("a transcript vanished")
    monkeypatch.setattr(spend, "scan", boom)
    assert env.run() is True
    assert handoff_progress.load("s2") is None


def test_without_the_inbox_hook_in_to_nobody_sleeps(env):
    quiet(env, "web")
    (env.c2 / "settings.json").write_text("{}")
    assert env.run() is True
    assert sorted(a for _, a, _ in env.fake.prompts("s2")) == ["api", "web"]
    assert inbox.pending("s2", "web") == []


def test_with_skill_names_a_slash_skill_even_when_the_text_has_its_word(monkeypatch):
    cfg = type("C", (), {"ui": {"language": "en"}})()
    monkeypatch.setattr(handoff, "start_prompt_of", lambda cfg, a: "/start")
    out = handoff.with_skill(cfg, {}, "Read the state file and start with its first step.")
    assert out.startswith("Run the skill start.")
    assert handoff.with_skill(cfg, {}, "First run /start, then continue.").startswith("First run")


def test_with_skill_puts_a_prose_start_prompt_first_as_it_is(monkeypatch):
    cfg = type("C", (), {"ui": {"language": "en"}})()
    monkeypatch.setattr(handoff, "start_prompt_of", lambda cfg, a: "Read README.md first.")
    assert handoff.with_skill(cfg, {}, "Continue.") == "Read README.md first. Continue."


# --- what the move cost (Task 10) --------------------------------------------------------------------------------

def call(at, mid, out=1_000_000):
    """One Sonnet call of `out` output tokens ($10 at list price per million) at epoch `at`."""
    from datetime import datetime, timezone
    ts = datetime.fromtimestamp(at, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    return json.dumps({"type": "assistant", "timestamp": ts, "message": {
        "id": mid, "model": "claude-sonnet-5-5", "role": "assistant", "content": [{"type": "text", "text": "x"}],
        "usage": {"input_tokens": 0, "output_tokens": out}}})


def spent(env, monkeypatch, offsets, minutes=1):
    """{agent: [(seconds after the first look for RESUMED, id, output tokens)]} written to <to>'s transcripts when
    that look comes; RESUMED is seen `minutes` later."""
    real, done = restart.answer, []

    def answer(cdir, sid, rx, since):
        if sid is None and not done:
            done.append(1)
            now = env.clock[0]
            for agent, calls in offsets.items():
                f = env.transcript(agent, [call(now + s, mid, out) for s, mid, out in calls], cdir=env.c2)
                os.utime(f, (now + 9999, now + 9999))
            env.clock[0] += minutes * 60
        return real(cdir, sid, rx, since)
    monkeypatch.setattr(restart, "answer", answer)


def costs(env):
    return [json.loads(x) for x in compact.log_path().read_text().splitlines() if '"handoff_cost"' in x]


def test_cost_counts_only_turns_up_to_resumed(env, monkeypatch):
    spent(env, monkeypatch, {"api": [(10, "m1", 1_000_000), (20, "m2", 1_000_000), (900, "m3", 1_000_000)],
                             "web": [(10, "m4", 500_000)]})
    assert env.run() is True                                    # m3 comes 15 min after RESUMED: not counted
    (line,) = costs(env)
    assert "$25.00" in line["reason"] and "3 calls" in line["reason"] and "estimate" in line["reason"]
    assert env.alarms[-1][1].endswith(line["reason"].split(" {")[0])


def test_a_sleeper_is_counted_only_when_woken(env, monkeypatch):
    quiet(env, "web")
    spent(env, monkeypatch, {"web": [(10, "w1", 1_000_000)], "api": [(10, "a1", 100_000)]})
    monkeypatch.setattr(handoff.inbox, "pending", lambda *a: True)      # never read: no turn, no cost
    assert env.run() is True
    (line,) = costs(env)
    assert "$1.00" in line["reason"] and "1 calls" in line["reason"]


def test_a_woken_sleeper_counts_its_first_turn(env, monkeypatch):
    quiet(env, "web")
    spent(env, monkeypatch, {"web": [(10, "w1", 1_000_000), (3600, "w2", 1_000_000)]})
    monkeypatch.setattr(handoff.inbox, "pending", lambda *a: False)
    assert env.run() is True
    (line,) = costs(env)
    assert "$10.00" in line["reason"] and "1 calls" in line["reason"]


def test_no_measured_call_adds_nothing_to_the_alarm(env):
    assert env.run() is True
    assert costs(env) == [] and env.alarms[-1][1] == "hk handoff s1 -> s2: every agent resumed"


# --- HQ review of 8ac3c1c (2026-10-28 16:41) --------------------------------------------------------------------

def test_a_failed_start_keeps_the_marker_so_resume_finishes_and_open_starts_no_bare_session(env, capsys):
    """HIGH 1: a start that fails (handled, no exception out of the run) left `finish(failed)` to delete the marker;
    `hk open <to>` then autostarted bare sessions in the empty panes (the 2026-10-28 incident)."""
    env.fake.raises["web"] = herdr.HerdrError("herdr agent start web failed: boom")
    assert env.run() is False
    m = handoff_progress.load("s2")
    assert m is not None and m["progress"]["web"]["state"] == "failed"
    assert "hk handoff resume s2" in env.alarms[-1][1]
    m["pid"] = dead_pid()                                   # the run is over
    handoff_progress.write(handoff_progress.active_path("s2"), m)
    env.fake.calls.clear()
    cfg = config.load()
    reconcile.reconcile(cfg, cfg.session("s2"))             # hk open s2: s2 autostarts "*"
    assert not {"api", "web"} & set(env.fake.started("s2"))  # the plan's agents wait for the resume
    del env.fake.raises["web"]
    env.fake.calls.clear()
    assert handoff.finish_crashed(env.cfg(), "s2") is True
    assert env.fake.started("s2") == ["web"] and handoff_progress.load("s2") is None


def test_a_move_where_every_agent_runs_but_one_never_resumed_ends_its_marker(env):
    """Every process runs: nothing is left for a resume to start, so the marker goes (a kept one would hold <to>)."""
    env.resumed.discard("web")
    assert env.run() is False
    assert handoff_progress.load("s2") is None


def test_resume_starts_a_done_agent_whose_process_is_gone(env):
    """After a reboot the agents marked prompted/asleep/woken/resumed have no process: resume starts them."""
    crashed(env, {"api": "prompted", "web": "woken"}, running=())
    assert handoff.finish_crashed(env.cfg(), "s2") is True
    assert sorted(env.fake.started("s2")) == ["api", "web"]


def test_a_second_resume_starts_nothing(env, capsys):
    crashed(env, {"api": "prompted", "web": "planned"})
    assert handoff.finish_crashed(env.cfg(), "s2") is True
    env.fake.calls.clear()
    assert handoff.finish_crashed(env.cfg(), "s2") is False
    assert env.fake.started("s2") == [] and env.fake.typed("s2") == []


def test_resume_refuses_a_marker_another_resume_took_meanwhile(env, monkeypatch, capsys):
    """The stale check and the claim are one step under the lock: a second resume that saw the marker stale a
    moment earlier does not start the agents again."""
    crashed(env, {"api": "prompted", "web": "planned"})
    real = handoff_progress.take

    def raced(sname):
        handoff_progress.note(sname, pid=os.getppid())       # another resume claimed it first
        return real(sname)
    monkeypatch.setattr(handoff_progress, "take", raced)
    assert handoff.finish_crashed(env.cfg(), "s2") is False
    assert env.fake.started("s2") == [] and "still lives" in capsys.readouterr().out


def test_a_failed_up_after_the_copy_names_resume_not_open_from(env, monkeypatch):
    """The conversations are copied and the marker kept: `hk open s1` would run them in s1 while a later resume runs
    them in s2."""
    busy_reconcile(monkeypatch, 99)
    assert env.run() is False
    text = env.alarms[-1][1]
    assert "hk handoff resume s2" in text and "`hk open s1` restores" not in text
    assert handoff_progress.load("s2") is not None


def test_a_failing_start_prompt_memo_never_fails_a_started_agent(env, monkeypatch):
    from herdr_kit import hooks
    monkeypatch.setattr(handoff, "start_prompt_of", lambda cfg, a: "/start")

    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(hooks, "remember_start_prompt", boom)
    assert env.run() is True
    assert "handoff_warning" in env.actions()


def test_resumed_is_looked_for_from_before_the_start_call(env, monkeypatch):
    """A start that takes long (22 at once, up to its timeout) may see the agent answer RESUMED before it returns."""
    at_start, since = [], []

    def on_start(sname, args):
        if sname == "s2":
            at_start.append(env.clock[0])
            env.clock[0] += 60
    env.fake.on_start = on_start
    real = restart.answer

    def answer(cdir, sid, rx, s):
        if sid is None:
            since.append(s)
        return real(cdir, sid, rx, s)
    monkeypatch.setattr(restart, "answer", answer)
    assert env.run() is True
    assert since and max(since) <= max(at_start)


def test_unknown_crons_count_as_work():
    """No CronList seen before READY (crons None): the agent may have session crons, so it is prompted."""
    a = {"agent": "x", "pane": "p"}
    assert handoff.has_work(a, {"work": "no", "crons": None}, {}, set()) is True
    assert handoff.has_work(a, {"work": "no", "crons": []}, {}, set()) is False


def test_mail_left_in_from_moves_to_to_and_counts_as_work(env):
    quiet(env, "web")
    inbox.send("s1/web", "review PR 12 please", sender="hq", system=True)
    assert env.run() is True
    assert inbox.pending("s1", "web") == []
    assert [m["body"] for _, m in inbox.pending("s2", "web")] == ["review PR 12 please"]
    assert "web" in [a for _, a, _ in env.fake.prompts("s2")]


def test_a_sleepers_wake_text_is_not_put_twice_in_its_inbox(env):
    quiet(env, "web")
    p = crashed(env, {"api": "prompted", "web": "planned"})
    m = handoff_progress.load("s2")
    m["wound"]["web"].update(work="no", crons=[])
    handoff_progress.write(handoff_progress.active_path("s2"), m)
    a = next(x for x in p["move"] if x["agent"] == "web")
    inbox.send("s2/web", handoff.wake_text(env.cfg(), m, a, m["wound"], m["moved"]), sender="herdr-kit", system=True)
    assert handoff.finish_crashed(env.cfg(), "s2") is True
    assert len(inbox.pending("s2", "web")) == 1


def test_a_start_batch_set_in_the_config_is_logged_as_ignored(env):
    handoff_key(env, "start_batch = 3")
    assert env.run() is True
    lines = [json.loads(x) for x in compact.log_path().read_text().splitlines()]
    assert any(x["action"] == "handoff_warning" and "start_batch = 3 is ignored" in x["reason"] for x in lines)


def test_hk_open_of_to_raced_into_the_start_starts_no_plan_agent_twice(env, monkeypatch):
    """The 12:53 race with the real code on both sides (HQ review: the container e2e is not runnable): `hk open s2`
    (cli, real reconcile, attach stubbed) fired from another thread while the move's starts run. No plan agent starts
    twice; the session's other agents may start."""
    import threading
    monkeypatch.delenv("HERDR_ENV", raising=False)
    monkeypatch.setattr(herdr, "binary", lambda: "herdr")
    monkeypatch.setattr(cli.subprocess, "run", lambda *a, **k: type("R", (), {"returncode": 0})())
    monkeypatch.setattr(cli.subprocess, "Popen", lambda *a, **k: None)
    monkeypatch.setattr(cli.signal, "signal", lambda *a: None)      # the attach runs off the main thread here
    opened, outcome = threading.Event(), []

    def hk_open():
        try:
            cli.main(["open", "s2"])
        except SystemExit as e:
            outcome.append(e.code)
        finally:
            opened.set()

    def on_start(sname, args):
        if sname == "s2" and args[2] == "api" and not outcome and not opened.is_set():
            threading.Thread(target=hk_open, daemon=True).start()
            assert opened.wait(10), "hk open never returned"
    env.fake.on_start = on_start
    assert env.run() is True
    assert outcome == [0]
    started = env.fake.started("s2")
    assert started.count("api") == 1 and started.count("web") == 1


# --- HQ notes on 091cdfb (2026-10-28 16:58), v0.39.1 -------------------------------------------------------------

def test_a_second_resume_after_a_failed_one_starts_the_rest(env):
    """N1 and the LOW on the second-resume test: a resume that fails keeps the marker with no live run, so the next
    resume takes it (before, it kept the dead run's pid, and the test only reached "no marker")."""
    crashed(env, {"api": "prompted", "web": "planned"})
    env.fake.raises["web"] = herdr.HerdrError("herdr agent start web failed: boom")
    assert handoff.finish_crashed(env.cfg(), "s2") is False
    m = handoff_progress.load("s2")
    assert m is not None and "pid" not in m
    del env.fake.raises["web"]
    env.fake.calls.clear()
    assert handoff.finish_crashed(env.cfg(), "s2") is True
    assert env.fake.started("s2") == ["web"] and handoff_progress.load("s2") is None


def test_abandon_drops_a_kept_marker(env, capsys):
    env.fake.raises["web"] = herdr.HerdrError("herdr agent start web failed: boom")
    assert env.run() is False
    assert handoff.abandon(env.cfg(), "s2") is True
    assert handoff_progress.load("s2") is None
    assert "abandoned" in capsys.readouterr().out
    assert handoff.abandon(env.cfg(), "s2") is False


def test_cli_handoff_abandon(env):
    env.fake.raises["web"] = herdr.HerdrError("herdr agent start web failed: boom")
    assert env.run() is False
    with pytest.raises(SystemExit) as e:
        cli.main(["handoff", "abandon", "s2"])
    assert e.value.code == 0 and handoff_progress.load("s2") is None
    with pytest.raises(SystemExit) as e:
        cli.main(["handoff", "abandon", "s2"])
    assert e.value.code == 1


def test_mail_that_cannot_be_moved_is_left_and_logged(env, monkeypatch):
    quiet(env, "web")
    inbox.send("s1/web", "review PR 12 please", sender="hq", system=True)

    real = os.replace

    def denied(src, dst):
        if "inbox" in str(dst):
            raise PermissionError(13, "Permission denied")
        return real(src, dst)
    monkeypatch.setattr(handoff.os, "replace", denied)
    assert env.run() is True
    assert len(inbox.pending("s1", "web")) == 1 and "handoff_warning" in env.actions()


def test_mail_that_reaches_from_during_the_move_goes_on_to_to(env):
    """The LOW on mail after the carry: an entry sent to <from> after its agent's start was left there unread."""
    real = env.fake.on_start

    def on_start(sname, args):
        if real:
            real(sname, args)
        if sname == "s2" and not inbox.pending("s1", "web"):
            inbox.send("s1/web", "late note", sender="hq", system=True)
    env.fake.on_start = on_start
    assert env.run() is True
    assert inbox.pending("s1", "web") == []
    assert "late note" in [m["body"] for _, m in inbox.pending("s2", "web")]


# --- a draft in the input box holds a prompt back (0.70.3) --------------------------------------------------------

DRAFT = "\n".join(["─" * 40, "❯\xa0half a sente", "─" * 40])


def reads(env, sname, agent):
    """How many times the input box of `agent` in `sname` was looked at."""
    return sum(1 for s, a in env.fake.calls if s == sname and a[:3] == ("agent", "read", agent) and "ansi" in a)


def rows(action):
    return [x for x in map(json.loads, compact.log_path().read_text().splitlines()) if x["action"] == action]


def test_a_notice_held_by_a_draft_is_sent_once_the_box_is_empty(env):
    env.fake.input[("s1", "web")] = [DRAFT, DRAFT, ""]
    os.utime(env.state, (env.clock[0] + 60, env.clock[0] + 60))     # written after the notice that went late
    assert env.run() is True
    assert [a for _, a, _ in env.fake.typed("s1")].count("web") == 1 and reads(env, "s1", "web") == 3
    assert [r["agent"] for r in rows("handoff_prepare")] == ["api", "web"]
    assert [r["agent"] for r in rows("handoff_ready")] == ["api", "web"]
    warned = [r["reason"] for r in rows("handoff_warning") if r["agent"] == "web"]
    assert not [w for w in warned if w.startswith("notice not sent") or "not written since the prepare prompt" in w]


def test_notice_held_to_the_deadline_warns_once_and_alarms(env):
    env.fake.input[("s1", "web")] = [DRAFT]
    assert env.run() is True                               # no READY: it moves as it is
    assert [a for _, a, _ in env.fake.typed("s1")] == ["api"] and sorted(env.fake.started("s2")) == ["api", "web"]
    held = [r["reason"] for r in rows("handoff_warning") if r["agent"] == "web"]
    assert len(held) == 1 and held[0].startswith("notice not sent: unsent text in the input box for 1 min")
    alarms = [t for s, t in env.alarms if "unsent text" in t]
    assert len(alarms) == 1 and "web" in alarms[0] and [s for s, t in env.alarms if "unsent text" in t] == ["s1"]
    assert [r["agent"] for r in rows("handoff_prepare")] == ["api"]


def test_no_notice_is_typed_after_the_deadline(env, monkeypatch):
    """A poll that ends past the deadline types no held notice: nobody waits for its READY any more."""
    env.fake.input[("s1", "web")] = [DRAFT, ""]
    monkeypatch.setattr(handoff.time, "sleep", lambda s: env.clock.__setitem__(0, env.clock[0] + 120))
    assert env.run() is True                               # no READY: it moves as it is
    assert [a for _, a, _ in env.fake.typed("s1")] == ["api"]
    held = [r["reason"] for r in rows("handoff_warning") if r["agent"] == "web"]
    assert len(held) == 1 and held[0].startswith("notice not sent: unsent text in the input box")


def test_a_resend_held_by_a_draft_is_tried_again(env):
    env.resumed.discard("web")
    env.fake.input[("s2", "web")] = [DRAFT, ""]
    assert env.run() is False                              # still no RESUMED from web
    assert [a for _, a, _ in env.fake.typed("s2")] == ["web"] and reads(env, "s2", "web") == 2
    assert len(rows("handoff_resend")) == 1


def test_a_present_agent_with_a_draft_does_not_break_the_run(env, monkeypatch):
    real = reconcile.start_agents

    def present(cfg, session, ws_id, proj, dry, only=None, **kw):
        if only == {"web"}:
            env.fake.sessions["s2"]["agents"].append({"name": "web", "agent": "claude", "pane_id": "w2:p1",
                                                      "agent_status": "idle", "agent_session": {"value": "x"}})
            return {"web": ("present", "w2:p1")}
        return real(cfg, session, ws_id, proj, dry, only=only, **kw)
    monkeypatch.setattr(reconcile, "start_agents", present)
    env.fake.input[("s2", "web")] = [DRAFT, ""]
    assert env.run() is True
    assert env.fake.started("s2") == ["api"] and "handoff_failed" not in env.actions()
    held = [r["reason"] for r in rows("handoff_warning") if r["agent"] == "web" and "unsent text" in r["reason"]]
    assert len(held) == 1 and held[0].startswith(
        f"resume prompt held: unsent text in the input box; typed again at {handoff.RESEND_MINUTES} min")
    assert [a for _, a, _ in env.fake.typed("s2")] == ["web"] and len(rows("handoff_resend")) == 1


def test_finish_crashed_names_a_held_prompt(env):
    crashed(env, {"api": "resumed", "web": "started"}, running=("api", "web"))
    env.fake.input[("s2", "web")] = [DRAFT]
    assert handoff.finish_crashed(env.cfg(), "s2") is False
    assert env.fake.typed("s2") == []
    text = env.alarms[-1][1]
    assert "web: resume prompt held: unsent text in the input box" in text and "InputHeld" not in text
