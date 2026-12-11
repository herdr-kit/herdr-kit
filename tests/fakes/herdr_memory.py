# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Herdr in memory, and the two-session world the handoff and migration tests run in.

`Fake` is the class of `tests/test_handoff.py` (sessions, workspaces, panes, agents; every call recorded) and `world`
is that file's `env` fixture as a function; `tests/test_handoff.py` keeps its own copy and is not changed, so the two
must be kept in step (`tests/test_migrate_golden.py` pins that the behaviour is the same).

What this copy adds, all of it invisible to `hk handoff` (which never exits an agent by `/exit`, never reads a pane's
process list and never clears a name):

- `agent prompt <agent> /exit` ends the agent: its record stays (name, `agent_session`, status `done`) and its pane no
  longer shows a claude process in `pane process-info`. With `Fake.dialog[agent]` set to a text, `/exit` instead puts
  that text on the agent's `screen` (Claude Code's "Background work is running" question) and the agent stays up until
  `send-keys <agent> enter` (it exits) or `esc` (the dialog goes).
- `agent send-keys` is recorded in `Fake.keys` and applied (see above); `agent rename <agent|pane> --clear` takes the
  name off the record (`name` becomes None; the test accessor `Fake.agent(session, name)` still finds it by the old
  name), `agent rename <agent|pane> <name>` sets it; both are recorded in `calls`.
- `agent read` returns the agent's `screen` (a string, as the real CLI prints; "" when it has none); with
  `--format ansi` (the input-box look of `herdr.prompt`) it returns `Fake.input[agent]` instead, "" by default.
- `pane list` (with or without `--workspace`) gives every pane its agent's `agent_session`. `Fake.session_survives_exit`
  (default True: the worst case for a move) says whether the pane of an agent that was ended by `/exit` still shows it;
  such a pane has no `agent` key, as a pane with a conversation Herdr would resume on attach.
- Two knobs for what the real Herdr may do and nobody has measured (both off by default, which is the behaviour above):
  `Fake.clear_removes_session` (`agent rename <pane> --clear` also drops the pane's `agent_session`; the code issues no
  other command to release a pane, so none is modelled) and `Fake.record_vanishes_on_exit` (an ended agent's record
  leaves `agent list`; its pane keeps its `agent_session` unless `session_survives_exit` is off).
- `pane process-info` lists a claude process for a pane with a live agent and only a shell for an ended one.

`world(home, write_config, monkeypatch)` builds: two sessions `s1` (profile folder `~/.claude-one`, projects api, web,
ops) and `s2` (`~/.claude-two`, projects api, web, docs, autostart all), the projects `api`, `web` (agents Web and
Web-Review, split-right), `ops`, `docs`; `s1` runs with the agents `api` and `web` (idle, transcripts written), `s2`
is stopped; a fake clock (`time.time` and `time.sleep` of handoff, herdr, crons), `activate.rows`, `restart.answer`,
`compact.alarm`, `compact.background_tasks`, `reconcile.ensure_server` and `handoff.claude_procs` patched, a state
file, the replies the agents give."""
import json
import os
import re
from pathlib import Path

from herdr_kit import activate, compact, config, crons, handoff, herdr, reconcile, restart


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
        self.keys = []              # (session, agent, key) of every `agent send-keys`
        self.dialog = {}            # agent: the text `/exit` puts on its screen instead of ending it
        self.input = {}             # agent: the screen `agent read --format ansi` gives (its input box); "" by default
        self.session_survives_exit = True
        self.clear_removes_session = False      # `agent rename <pane> --clear` drops the pane's `agent_session` too
        self.record_vanishes_on_exit = False    # an ended agent's record leaves `agent list`; its pane keeps the session
        self.vanished = set()                   # (session, name) of the records that did

    def add(self, sname, running=True, agents=()):
        s = self.sessions.setdefault(sname, {"running": running, "workspaces": [], "agents": []})
        for name, status in agents:
            wid = f"w{len(s['workspaces']) + 1}"
            s["workspaces"].append({"id": wid, "label": name, "tabs": [{"tab_id": f"{wid}:t1", "label": "Agents"}],
                                    "panes": [{"pane_id": f"{wid}:p1", "tab_id": f"{wid}:t1", "agent": "claude"}]})
            s["agents"].append({"name": name, "agent": "claude", "pane_id": f"{wid}:p1", "workspace_id": wid,
                                "agent_status": status, "agent_session": {"value": f"sid-{name}"}})

    def agent(self, sname, name):
        """The record named `name`, or that had it before `agent rename <pane> --clear` took the name off (`was`)."""
        return next(a for a in self.sessions[sname]["agents"] if name in (a["name"], a.get("was")))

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

    def exited(self, sname, name):
        """True when the agent of `sname` was ended by `/exit` (its record is still there, or vanished with it)."""
        if (sname, name) in self.vanished:
            return True
        return bool(self.agent(sname, name).get("exited"))

    def by_pane(self, sname, pane):
        return next(a for a in self.sessions[sname]["agents"] if a["pane_id"] == pane)

    def find(self, s, ref):
        return next((a for a in s["agents"] if ref in (a.get("name"), a["pane_id"])), None)

    def end(self, s, a):
        """The agent's claude process is gone: the record stays with status `done`, the pane keeps or loses it."""
        a.update(exited=True, agent_status="done", screen="")
        for w in s["workspaces"]:
            for p in w["panes"]:
                if p["pane_id"] == a["pane_id"]:
                    p.pop("agent", None)
        if not self.session_survives_exit:
            a.pop("agent_session", None)
        if self.record_vanishes_on_exit:
            for w in s["workspaces"]:
                for p in w["panes"]:
                    if p["pane_id"] == a["pane_id"] and a.get("agent_session"):
                        p["agent_session"] = a["agent_session"]      # the pane keeps what it shows; the record is gone
            s["agents"].remove(a)
            self.vanished.add((next(n for n, v in self.sessions.items() if v is s), a["name"]))

    def call(self, sname, *args, check=True, timeout=30):
        if args[:2] == ("agent", "read") and "ansi" in args:
            return self.input.get(args[2], "")      # herdr.prompt looks at the input box first (tests/test_inputbox.py)
        self.calls.append((sname, args))
        if args[:2] == ("session", "list"):
            return {"sessions": [{"name": n, "running": v["running"], "session_dir": self.dirs.get(n, "")}
                                 for n, v in self.sessions.items()]}
        if args[:2] == ("session", "stop"):
            self.sessions[args[2]]["running"] = False
            return {}
        s = self.sessions.setdefault(sname, {"running": True, "workspaces": [], "agents": []})
        cmd, out = args[:2], {}
        if cmd == ("agent", "list"):
            out = {"agents": s["agents"]}
        elif cmd == ("agent", "get"):
            out = {"agent": next((a for a in s["agents"] if args[2] in (a["name"], a["pane_id"])), None)}
        elif cmd == ("agent", "prompt"):
            if self.on_prompt:
                self.on_prompt(sname, args[2], args[3])
            a = self.find(s, args[2])
            if a is not None and args[3].strip() == "/exit" and not a.get("exited"):
                if self.dialog.get(a["name"]):
                    a["screen"] = self.dialog[a["name"]]
                else:
                    self.end(s, a)
        elif cmd == ("agent", "send-keys"):
            self.keys.append((sname, args[2], args[3]))
            a = self.find(s, args[2])
            if a is not None and a.get("screen") and not a.get("exited"):
                if args[3] == "enter":
                    self.end(s, a)
                elif args[3] == "esc":
                    a["screen"] = ""
        elif cmd == ("agent", "rename"):
            a = self.find(s, args[2])
            if a is not None:
                if args[3] == "--clear":
                    a.setdefault("was", a["name"])
                a["name"] = None if args[3] == "--clear" else args[3]
                if args[3] == "--clear" and self.clear_removes_session:
                    a.pop("agent_session", None)
        elif cmd == ("agent", "read"):
            a = self.find(s, args[2])
            return (a or {}).get("screen", "")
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
            sids = {a["pane_id"]: a["agent_session"] for a in s["agents"] if a.get("agent_session")}
            out = {"panes": [{**p, **({"agent_session": sids[p["pane_id"]]} if p["pane_id"] in sids else {})}
                             for w in ws for p in w["panes"]]}
        elif cmd == ("pane", "process-info"):
            pane = args[args.index("--pane") + 1] if "--pane" in args else None
            a = next((a for a in s["agents"] if a["pane_id"] == pane), None)
            procs = [{"name": "zsh"}] if a is None or a.get("exited") else [
                {"name": "claude", "argv0": "claude", "argv": ["claude"], "cwd": ""}]
            out = {"process_info": {"foreground_process_group_id": 4000 + len(self.calls), "foreground_processes": procs}}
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


CONFIG = '''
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
'''


def world(home, write_config, monkeypatch):
    """The `env` of `tests/test_handoff.py` (see the module text); `.run()` plans and runs a handoff s1 -> s2."""
    for d in ("api", "web", "ops", "docs"):
        (home / d).mkdir()
    c1, c2 = home / ".claude-one", home / ".claude-two"
    write_config(CONFIG.format(c1=c1, c2=c2))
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
        return [{"session": n, "agent": a["name"] or a["pane_id"], "pane": a["pane_id"],
                 "sid": (a.get("agent_session") or {}).get("value") or "",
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
