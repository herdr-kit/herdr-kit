# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Herdr plugin hooks (`herdr-kit _hook <name>`), run by plugin/hook.sh inside a Herdr session.

Hooks act only in sessions listed in the config (or the default session when none are listed)."""
import fcntl
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import config as config_mod, herdr, providers
from .config import pane_agents
from .reconcile import ROOT, env_args, reconcile, start_agent

SHELLS = {"zsh", "-zsh", "bash", "-bash", "fish", "-fish", "sh", "-sh", "nu", ""}
HK = str(ROOT / "bin" / "herdr-kit")


def event():
    return (json.loads(os.environ.get("HERDR_PLUGIN_EVENT_JSON") or "null") or {}).get("data", {})


def context():
    return json.loads(os.environ.get("HERDR_PLUGIN_CONTEXT_JSON") or "null") or {}


def state_dir():
    d = Path(os.environ.get("HERDR_PLUGIN_STATE_DIR") or config_mod.cache_dir() / "state")
    d.mkdir(parents=True, exist_ok=True)
    return d


def plugin_state_dir():
    """The state dir Herdr gives this plugin's hooks, also from a process outside Herdr (hk handoff runs detached):
    $HERDR_PLUGIN_STATE_DIR, else Herdr's default $XDG_STATE_HOME/herdr/plugins/herdr-kit."""
    if os.environ.get("HERDR_PLUGIN_STATE_DIR"):
        return state_dir()
    base = os.environ.get("XDG_STATE_HOME") or config_mod.home() / ".local" / "state"
    d = Path(base) / "herdr" / "plugins" / "herdr-kit"
    d.mkdir(parents=True, exist_ok=True)
    return d


def toast(sname, msg):
    print(msg)
    herdr.call(sname, "notification", "show", "herdr-kit", "--body", msg, check=False)


def managed(check_paths=False):
    """(config, session) for the calling session, or (None, None) when it is not managed."""
    sname = herdr.current_session()
    if not sname:
        return None, None
    try:
        cfg = config_mod.load(check_paths=check_paths)
    except config_mod.ConfigError as e:
        toast(sname, f"herdr-kit config error: {e.errors[0]}")
        return None, None
    return cfg, cfg.session(sname)


def foreground(sname, pane):
    info = herdr.result(sname, "pane", "process-info", "--pane", pane, check=False)
    procs = (info.get("process_info") or {}).get("foreground_processes") or [{}]
    return procs[0].get("name", "")


# --- actions ---------------------------------------------------------------------------------------

def start_here(split=False):
    """Start the configured agent in the focused pane (or a new split of it)."""
    cfg, session = managed()
    sname = herdr.current_session() or config_mod.DEFAULT_SESSION
    if session is None:
        return toast(sname, f"Session {sname!r} is not in the herdr-kit config (hk config)")
    pane = context().get("focused_pane_id") or os.environ.get("HERDR_PANE_ID")
    if not pane:
        return toast(sname, "No focused pane")
    ws = pane.split(":")[0]
    if split:
        layout = herdr.result(sname, "pane", "layout", "--pane", pane)["layout"]["panes"]
        rect = next(p["rect"] for p in layout if p["pane_id"] == pane)
        direction = "right" if rect["width"] >= 2.2 * rect["height"] else "down"
        info = herdr.result(sname, "pane", "get", pane)["pane"]
        pane = herdr.result(sname, "pane", "split", pane, "--direction", direction,
                            "--cwd", info.get("foreground_cwd") or info.get("cwd") or str(Path.home()),
                            *env_args(session), "--focus")["pane"]["pane_id"]
        time.sleep(0.5)
    info = herdr.result(sname, "pane", "get", pane)["pane"]
    if info.get("agent"):
        return toast(sname, f"Pane {pane} already hosts an agent")
    if info.get("agent_session"):
        return toast(sname, f"Pane {pane} has a conversation waiting to be resumed by Herdr")

    label = herdr.result(sname, "workspace", "get", ws)["workspace"]["label"]
    proj = cfg.project(label)
    if proj is None:
        proj = config_mod.placeholder_project(cfg, label)
    if proj.agent == "none":
        return toast(sname, f"No agent configured for {label} (agent = \"none\")")
    taken = {a.get("name") for a in herdr.result(sname, "agent", "list")["agents"]}
    free = [(n, d) for n, d in pane_agents(proj, len(proj.agents) + 8) if n not in taken]
    if not free:
        return toast(sname, f"No free agent name for {label}")
    name, display = free[0]
    try:
        start_agent(sname, proj, pane, name, display, cfg=cfg)
    except herdr.HerdrError as e:
        toast(sname, f"{proj.agent} start failed ({name}): {str(e)[:200]}")
        sys.exit(1)
    toast(sname, f"{proj.agent} '{display}' ({name}) started in {pane}")


def reconcile_here():
    cfg, session = managed(check_paths=True)
    sname = herdr.current_session() or config_mod.DEFAULT_SESSION
    if session is None:
        return toast(sname, f"Session {sname!r} is not in the herdr-kit config")
    try:
        n = reconcile(cfg, session)
        toast(sname, f"herdr-kit: {n} workspace(s) created")
    except Exception as e:  # noqa: BLE001 — surface any failure as a toast
        toast(sname, f"herdr-kit reconcile failed: {e}")
        sys.exit(1)


def startup():
    """Server start: recreate missing workspaces/tabs (Herdr resumes agents itself), CI tokens, update check."""
    cfg, session = managed()
    if session is None:
        return
    try:
        reconcile(cfg, session, no_start=True)
    except Exception as e:  # noqa: BLE001
        print(f"reconcile failed: {e}", file=sys.stderr)
    ci(all_workspaces=True)
    if cfg.feature("auto_update"):
        subprocess.Popen([HK, "update", "--auto"], stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, start_new_session=True)


# --- lazy tabs -------------------------------------------------------------------------------------

def running_elsewhere(sname, project, label):
    """Name of another running session where this project's tab already runs a command."""
    for other, s in herdr.sessions().items():
        if other == sname or not s.get("running"):
            continue
        ws = next((w["workspace_id"] for w in herdr.result(other, "workspace", "list", check=False).get("workspaces", [])
                   if w["label"] == project), None)
        if not ws:
            continue
        for p in herdr.result(other, "pane", "list", "--workspace", ws, check=False).get("panes", []):
            if p.get("label") == label and foreground(other, p["pane_id"]) not in SHELLS:
                return other
    return None


def port_holders(cfg, ports):
    """[(port, "<process> (pid N, <project or cwd>)")] for the given TCP ports something listens on."""
    if not ports or not shutil.which("lsof"):
        return []
    held = []
    for port in ports:
        out = subprocess.run(["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-Fpc"],
                             capture_output=True, text=True, timeout=10).stdout.split()
        pid = next((f[1:] for f in out if f.startswith("p")), None)
        if not pid:
            continue
        name = next((f[1:] for f in out if f.startswith("c")), "?")
        cwd = next((f[1:] for f in subprocess.run(["lsof", "-a", "-p", pid, "-d", "cwd", "-Fn"], capture_output=True,
                                                  text=True, timeout=10).stdout.split() if f.startswith("n")), "")
        roots = [(os.path.realpath(p.path), p) for p in cfg.projects]   # project paths may be symlinks
        owner = max(((r, p) for r, p in roots if cwd == r or cwd.startswith(r.rstrip("/") + "/")),
                    key=lambda rp: len(rp[0]), default=(None, None))[1]
        held.append((port, f"{name} (pid {pid}, {'project ' + owner.name if owner else cwd or 'unknown cwd'})"))
    return held


def lazy_tab():
    """tab.focused / workspace.focused: run a tab's lazy_command the first time the tab is shown."""
    cfg, session = managed()
    if session is None:
        return
    sname = session.name
    data = event()
    tab = data.get("tab_id")
    if not tab:
        ws = data.get("workspace_id")
        if not ws:
            return
        tab = herdr.result(sname, "workspace", "get", ws)["workspace"].get("active_tab_id")
    if not tab:
        return
    label = herdr.result(sname, "tab", "get", tab)["tab"].get("label", "")
    if label == cfg.tab_label:
        return
    ws = tab.split(":")[0]
    proj = cfg.project(herdr.result(sname, "workspace", "get", ws)["workspace"].get("label", ""))
    tab_cfg = next((t for t in reversed(proj.tabs) if t.label == label and t.lazy_command), None) if proj else None
    if not tab_cfg:
        return
    cmd = tab_cfg.lazy_command
    locks = state_dir() / "lazy-locks"
    locks.mkdir(exist_ok=True)
    for p in herdr.result(sname, "pane", "list", "--workspace", ws)["panes"]:
        if p["tab_id"] != tab or p.get("label") != label or p.get("agent"):
            continue
        lock = locks / f"{sname}-{p['pane_id'].replace(':', '_')}"
        try:
            lock.mkdir()
        except FileExistsError:
            if time.time() - lock.stat().st_mtime < 5:
                continue           # the other focus event of the same tab switch is handling it
            os.utime(lock)
        if foreground(sname, p["pane_id"]) not in SHELLS:
            continue
        other = running_elsewhere(sname, proj.name, label) if tab_cfg.exclusive else None
        if other:
            msg = f"[{label}] {proj.name}: {cmd!r} already runs in session {other}; not starting a second copy (ports)."
            herdr.call(sname, "pane", "run", p["pane_id"], f"echo {shlex.quote(msg)}")
            print(f"skipped {proj.name}/{label}: running in {other}")
            continue
        held = port_holders(cfg, tab_cfg.ports)
        if held:
            taken = "; ".join(f"port {n} is taken by {who}" for n, who in held)
            msg = f"[{label}] {proj.name}: {taken}. Not starting {cmd!r}; free the port, then open this tab again."
            herdr.call(sname, "pane", "run", p["pane_id"], f"echo {shlex.quote(msg)}")
            print(f"skipped {proj.name}/{label}: {taken}")
            continue
        herdr.call(sname, "pane", "run", p["pane_id"], cmd)
        print(f"started {cmd!r} in {p['pane_id']}")


# --- start prompts --------------------------------------------------------------------------------

def agent_process(sname, pane):
    """Identity of the agent process in a pane: its foreground process group (the agent's pid)."""
    info = herdr.result(sname, "pane", "process-info", "--pane", pane, check=False).get("process_info") or {}
    pgid = info.get("foreground_process_group_id")
    return str(pgid) if pgid else ""


def workspace_label(sname, pane, workspace=None, **kw):
    """Label of the workspace a pane is in (the project's name), or ''."""
    ws = herdr.result(sname, "workspace", "get", workspace or pane.split(":")[0], check=False, **kw).get("workspace") or {}
    return ws.get("label", "")


def cache_hook(name, text=""):
    """Tell plugin/hook.sh something it can answer without Python (hook-cache/<name>; the shell ignores it once the
    config is newer)."""
    d = state_dir() / "hook-cache"
    d.mkdir(exist_ok=True)
    tmp = d / f".{name}.{os.getpid()}"
    tmp.write_text(text)
    tmp.replace(d / name)


def start_prompt():
    """pane.agent_detected / pane.agent_status_changed: send the project's start prompt to an agent once per
    agent process (its first start and every resume after a server restart), only while it is idle or done."""
    cfg, session = managed()
    if session is None:
        return
    data = event()
    pane = data.get("pane_id")
    if not pane:
        return
    agent = herdr.result(session.name, "agent", "get", pane, check=False).get("agent") or {}
    send_start(cfg, session.name, pane, agent, workspace=data.get("workspace_id"), say=print)


def send_start(cfg, sname, pane, agent=None, workspace=None, say=None):
    """Send the project's start prompt to the agent in `pane` (`agent`: its Herdr record, read when not given) once
    per agent process, only while it is idle or done; `say` prints what happened. "sent"; "done" when this process
    already had it; "held" when unsent text in the input box held it back (owed: the agent's next idle event or the
    daemon sends it, see owed_starts); "none" when there is no start prompt to send now."""
    if agent is None:
        agent = herdr.result(sname, "agent", "get", pane, check=False).get("agent") or {}
    name = agent.get("name")
    if not name or agent.get("agent_status") not in ("idle", "done"):
        return "none"
    if name not in {n for p in cfg.projects if p.start_prompts for n, d in
                    pane_agents(p, max(p.pane_count, len(p.agents))) if p.start_prompts.get(d)}:
        if not any(p.start_prompts for p in cfg.projects):
            cache_hook(f"start-prompt-none-{sname}-{pane.replace(':', '_')}")      # plugin/hook.sh skips this pane
        return "none"   # no project gives this agent a start prompt: no further Herdr call
    label = workspace_label(sname, pane, workspace or agent.get("workspace_id"))
    if not label:
        return "none"   # Herdr did not answer: nothing known about this pane, nothing cached
    proj = cfg.project(label)
    if proj is None or not proj.start_prompts:
        cache_hook(f"start-prompt-none-{sname}-{pane.replace(':', '_')}")
        return "none"
    names = dict(pane_agents(proj, max(proj.pane_count, len(proj.agents))))
    text = proj.start_prompts.get(names.get(name, ""))
    if not text:
        return "none"
    proc = agent_process(sname, pane) or agent.get("terminal_id") or ""
    if not proc:
        return "none"
    from . import handoff_progress
    if name in handoff_progress.plan_agents(handoff_progress.load(sname) or {}):
        return "none"   # a handoff starts it with its own first prompt (2026-10-28)
    try:
        if not started(sname, name, proc, lambda: herdr.prompt(sname, name, text), directory=plugin_state_dir(),
                       pane=pane):
            return "done"
    except herdr.InputHeld as err:      # not recorded as started: owed (start-prompts-held.json)
        if say:
            say(f"start prompt not sent to {name}: {err}")
        return "held"
    if say:
        say(f"start prompt -> {name} (process {proc}): {text}")
    return "sent"


def _read(path):
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def started(sname, name, proc, send=None, directory=None, pane=None):
    """Record that the agent process `proc` got its start prompt (after `send()`, when given); False when it already
    had it. A send held back by unsent text in the input box (herdr.InputHeld, raised again) leaves the prompt owed
    to this process in start-prompts-held.json; the start that goes, or the process that already had it, settles it."""
    key, d = f"{sname}/{name}", directory or state_dir()
    path, held_path = d / "start-prompts.json", d / "start-prompts-held.json"
    with open(d / "start-prompts.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)    # both events of one start race for the same agent
        sent, owed = _read(path), _read(held_path)
        if sent.get(key, {}).get("process") == proc:
            if owed.pop(key, None) is not None:
                held_path.write_text(json.dumps(owed))
            return False
        if send:
            try:
                send()
            except herdr.InputHeld:
                if owed.get(key, {}).get("process") != proc:
                    owed[key] = {"pane": pane, "process": proc, "at": time.time()}
                    held_path.write_text(json.dumps(owed))
                raise
        sent[key] = {"process": proc, "at": time.time()}
        path.write_text(json.dumps(sent))
        if owed.pop(key, None) is not None:
            held_path.write_text(json.dumps(owed))
    return True


def owed_starts(sname, directory=None):
    """{agent name: {"pane", "process", "at"}} of the start prompts unsent text in the input box held back in
    session `sname` (the daemon sends them once the box is empty)."""
    d = directory or plugin_state_dir()
    with open(d / "start-prompts.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_SH)
        owed = _read(d / "start-prompts-held.json")
    return {k.split("/", 1)[1]: v for k, v in owed.items() if k.startswith(f"{sname}/")}


def forget_start(sname, name, directory=None):
    """Drop an owed start prompt: its process or its agent is gone, or its project no longer gives it one."""
    d = directory or plugin_state_dir()
    held_path = d / "start-prompts-held.json"
    with open(d / "start-prompts.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        owed = _read(held_path)
        if owed.pop(f"{sname}/{name}", None) is not None:
            held_path.write_text(json.dumps(owed))


def remember_start_prompt(sname, name, pane):
    """An agent hk handoff started with its own first prompt: the start-prompt hook leaves its process alone."""
    proc = agent_process(sname, pane)
    if proc:
        started(sname, name, proc, directory=plugin_state_dir())


# --- CI status token -------------------------------------------------------------------------------

def _run(cmd, cwd):
    return subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=30)


def ci_value(path):
    branch = _run(["git", "branch", "--show-current"], path).stdout.strip()
    if not branch:
        return ""
    r = _run(["gh", "run", "list", "--branch", branch, "--limit", "10", "--json", "status,conclusion,event"], path)
    if r.returncode:
        return ""
    runs = json.loads(r.stdout or "[]")
    runs = [x for x in runs if x.get("event") in ("push", "pull_request")] or runs
    if not runs:
        return ""
    if runs[0]["status"] != "completed":
        return "…"
    return {"success": "✓", "skipped": "✓", "neutral": "✓"}.get(runs[0].get("conclusion"), "✗")


def ci(all_workspaces=False):
    """`$ci` workspace token: latest GitHub Actions result of the workspace's current branch."""
    cfg, session = managed()
    if session is None or cfg.feature("ci_status") is False or not shutil.which("gh"):
        return
    sname = session.name
    paths = {p.name: p.path for p in cfg.projects}

    def report(ws_id, label):
        path = paths.get(label)
        if not path or not Path(path, ".git").exists():
            return
        stamp = state_dir() / f"ci-{sname}-{ws_id.replace(':', '_')}"
        if not all_workspaces and stamp.exists() and time.time() - stamp.stat().st_mtime < 120:
            return
        stamp.touch()
        val = ci_value(path)
        args = ["workspace", "report-metadata", ws_id, "--source", "herdr-kit-ci", "--seq", str(int(time.time() * 1000))]
        args += ["--token", f"ci={val}", "--ttl-ms", str(6 * 3600 * 1000)] if val else ["--clear-token", "ci"]
        herdr.call(sname, *args, check=False)
        print(f"{label}: {val or '-'}")

    if all_workspaces:
        for w in herdr.result(sname, "workspace", "list")["workspaces"]:
            report(w["workspace_id"], w["label"])
    else:
        data = event()
        ws = data.get("workspace_id") or (data.get("tab_id") or "").split(":")[0]
        if ws:
            report(ws, herdr.result(sname, "workspace", "get", ws)["workspace"]["label"])


# --- window title ----------------------------------------------------------------------------------

def claude_account(session):
    cdir = session.env.get("CLAUDE_CONFIG_DIR")
    f = Path(cdir) / ".claude.json" if cdir else Path.home() / ".claude.json"
    try:
        return (json.loads(f.read_text()).get("oauthAccount") or {}).get("emailAddress") or ""
    except (OSError, ValueError):
        return ""


def window_title():
    """Outer terminal title "<session> (<account>): <workspace>" (Herdr's ui.window_title has no session token)."""
    import socket
    cfg, session = managed()
    sock_path = os.environ.get("HERDR_SOCKET_PATH", "")
    if session is None or not cfg.feature("window_title") or not sock_path:
        return
    data, ctx = event(), context()
    ws = data.get("workspace_id") or (data.get("tab_id") or "").split(":")[0] or ctx.get("workspace_id")
    label = ""
    if ws:
        label = herdr.result(session.name, "workspace", "get", ws, check=False).get("workspace", {}).get("label", "")
    account = providers.get(cfg.agent).account(session)
    title = session.name + (f" ({account})" if account else "") + (f": {label}" if label else "")
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(3)
        s.connect(sock_path)
        s.sendall((json.dumps({"id": "herdr-kit-title", "method": "client.window_title.set",
                               "params": {"title": title}}) + "\n").encode())
        reply = s.makefile().readline()
    print(title, "->", reply.strip())


# --- notifications ---------------------------------------------------------------------------------

def attached(sname):
    """True when a client (not the server) is attached to the session."""
    attach = re.compile(rf"(^|\s|/)herdr(\s+--session\s+{re.escape(sname)}|\s+session\s+attach\s+{re.escape(sname)})(\s|$)")
    ps = subprocess.run(["ps", "-axo", "command="], capture_output=True, text=True).stdout.splitlines()
    return any(attach.search(line) and " server" not in line for line in ps) or (
        sname == config_mod.DEFAULT_SESSION and any(re.fullmatch(r"\s*(\S*/)?herdr\s*", line) for line in ps))


def osa(script):
    return subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=10)


def q(v):  # AppleScript string literal
    return '"' + str(v).replace("\\", "\\\\").replace('"', '\\"') + '"'


def use_ghostty(cfg):
    term = cfg.notifications.get("terminal", "auto")
    return platform.system() == "Darwin" and (term == "ghostty" or (term == "auto" and Path("/Applications/Ghostty.app").exists()))


def click(sname, pane):
    """Notification click: focus the agent's pane and bring up the terminal showing its session."""
    show(sname, lambda: herdr.call(sname, "agent", "focus", pane, check=False, timeout=5))


def focus_workspace(workspace, tab=None, sname=None):
    """`hk focus`: focus a project's workspace (and one of its tabs) and bring up the terminal showing it."""
    def find(name):
        ws = next((w for w in herdr.result(name, "workspace", "list", check=False).get("workspaces", [])
                   if w["label"] == workspace), None)
        return ws["workspace_id"] if ws else None

    if sname is None:
        running = [n for n, s in herdr.sessions().items() if s.get("running") and find(n)]
        if not running:
            sys.exit(f"no running session has a workspace {workspace!r}")
        sname = next((n for n in running if attached(n)), running[0])
    ws_id = find(sname)
    if not ws_id:
        sys.exit(f"session {sname!r} has no workspace {workspace!r}")
    tab_id = None
    if tab:
        tab_id = next((t["tab_id"] for t in herdr.result(sname, "tab", "list", "--workspace", ws_id)["tabs"]
                       if t["label"] == tab), None)
        if not tab_id:
            sys.exit(f"workspace {workspace!r} in {sname} has no tab {tab!r}")

    def focus():
        herdr.call(sname, "workspace", "focus", ws_id, check=False, timeout=5)
        if tab_id:
            herdr.call(sname, "tab", "focus", tab_id, check=False, timeout=5)
    show(sname, focus)
    print(f"{sname}: {workspace}" + (f" / {tab}" if tab else ""))


def show(sname, focus):
    """Run `focus` in the session, then raise the terminal attached to it (or open one and focus again)."""
    focus()
    try:
        cfg = config_mod.load(check_paths=False)
    except config_mod.ConfigError:
        return
    if not use_ghostty(cfg):
        return
    if attached(sname):
        # Raise the Ghostty window showing this session (window title starts with the session name).
        osa(f'''tell application "Ghostty"
  activate
  repeat with w in windows
    if name of w starts with {q(sname)} then
      activate window w
      exit repeat
    end if
  end repeat
end tell''')
        return
    cmd = shlex.join([HK, "open", sname])
    if osa(f'''tell application "Ghostty"
  activate
  set cfg to new surface configuration
  set initial input of cfg to {q(cmd + chr(10))}
  new window with configuration cfg
end tell''').returncode:
        subprocess.run(["open", "-a", "Ghostty"])
        return
    for _ in range(15):     # `hk open` reconciles before attaching; focus again once the client is up
        time.sleep(1)
        if attached(sname):
            focus()
            return


def notify():
    """pane.agent_status_changed: desktop notification for sessions you are NOT attached to
    (the attached one is notified by Herdr itself)."""
    cfg, session = managed()
    if session is None:
        return
    cache_hook("notify-on", " ".join(cfg.notifications["on"]) if cfg.feature("notifications") else "")
    if not cfg.feature("notifications"):
        return
    sname = session.name
    data = event()
    status, pane = data.get("agent_status"), data.get("pane_id")
    if not status or not pane or status not in cfg.notifications["on"] or attached(sname):
        return
    seen_file = state_dir() / "notify-seen.json"
    try:
        seen = json.loads(seen_file.read_text())
    except (OSError, ValueError):
        seen = {}
    key = f"{sname}/{pane}"
    if seen.get(key, {}).get("status") == status and time.time() - seen[key].get("at", 0) < 60:
        return
    seen[key] = {"status": status, "at": time.time()}
    seen_file.write_text(json.dumps(seen))

    agent = herdr.result(sname, "agent", "get", pane, check=False).get("agent") or {}
    name = agent.get("name") or agent.get("terminal_title_stripped") or pane
    ws = (herdr.result(sname, "workspace", "get", data.get("workspace_id", ""), check=False).get("workspace") or {}).get("label", "")
    text = {"blocked": "needs your decision", "done": "finished"}.get(status, status)
    title = f"{sname} · {ws}" if ws else sname
    message = f"{name} {text}"
    notifier = shutil.which("terminal-notifier") or next(
        (p for p in ("/opt/homebrew/bin/terminal-notifier", "/usr/local/bin/terminal-notifier") if os.access(p, os.X_OK)), None)
    if platform.system() == "Darwin" and notifier:
        on_click = shlex.join([HK, "_click", sname, pane])
        r = subprocess.run([notifier, "-title", title, "-message", message, "-sound", "Glass", "-group", key,
                            "-execute", f"HERDR_BIN_PATH={shlex.quote(herdr.binary())} {on_click}"],
                           capture_output=True, text=True, timeout=10)
    elif platform.system() == "Darwin":
        r = osa(f'display notification {q(message)} with title {q(title)} sound name "Glass"')
    elif shutil.which("notify-send"):
        r = subprocess.run(["notify-send", "-a", "herdr-kit", title, message], capture_output=True, text=True, timeout=10)
    else:
        return
    if r.returncode:
        sys.exit(f"notify: {r.stderr.strip()}")
    print(f"notified: {title}: {message}")


HOOKS = {
    "start-agent": lambda: start_here(False),
    "new-agent-pane": lambda: start_here(True),
    "reconcile": reconcile_here,
    "startup": startup,
    "lazy-tab": lazy_tab,
    "ci": lambda: ci(False),
    "ci-all": lambda: ci(True),
    "window-title": window_title,
    "notify": notify,
    "start-prompt": start_prompt,
}


def run(name):
    if name not in HOOKS:
        sys.exit(f"unknown hook {name!r}")
    HOOKS[name]()
