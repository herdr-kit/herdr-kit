# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Bring Herdr sessions in line with the config: start servers, create missing workspaces and tabs,
start agents. It closes one thing only: the CI tab of the HQ workspace when `[ci_view]` no longer asks for it."""
import contextlib
import fcntl
import os
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import herdr, providers
from .config import CI_TAB, cache_dir, pane_agents, state_dir

ROOT = Path(__file__).resolve().parents[2]
PLUGIN_PANE_LABELS = {"Sidebar", "Source Control"}   # panes docked by herdr-sidebar
LOCK_WAIT_SECONDS = 120
# Herdr types a start into the pane's shell; before the shell shows its prompt the terminal is in canonical mode and
# refuses a line over 1024 bytes (agent_start_input_failed). A longer line puts the first prompt in a file.
TYPED_LINE_MAX = 960


class ReconcileBusy(RuntimeError):
    """Another reconcile of the same session held its lock longer than LOCK_WAIT_SECONDS."""


def log(msg):
    print(msg, flush=True)


# oh-my-zsh asks y/n before its update in a new shell, and the answer key is the first letter of the command that
# `herdr agent start` types into the pane; the agent then never starts. Bash and other shells ignore it.
SHELL_ENV = {"DISABLE_AUTO_UPDATE": "true"}


def shell_env(session):
    """The environment of the session's server and panes: SHELL_ENV, then the session's own env."""
    return {**SHELL_ENV, **session.env}


def env_args(session):
    return [a for k, v in shell_env(session).items() for a in ("--env", f"{k}={v}")]


def ensure_server(session, dry=False):
    s = herdr.sessions().get(session.name)
    if s and s["running"]:
        return True
    if dry:
        return False
    extra = f" ({', '.join(session.env)})" if session.env else ""          # the names only: a value may be a credential
    log(f"[{session.name}] starting server{extra}")
    logs = cache_dir() / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    env = {**herdr.base_env(), **shell_env(session)}
    with open(logs / f"{session.name}.log", "ab") as fh:
        subprocess.Popen([herdr.binary(), *herdr.session_args(session.name), "server"], env=env, cwd=str(Path.home()),
                         stdin=subprocess.DEVNULL, stdout=fh, stderr=fh, start_new_session=True)
    for _ in range(80):
        time.sleep(0.25)
        s = herdr.sessions().get(session.name)
        if s and s["running"]:
            from . import compact
            try:
                compact.note_low_server(session.name)
            except Exception:       # noqa: BLE001 - a check on the way: never the start's failure
                pass
            return True
    sys.exit(f"[{session.name}] server did not start, see {logs / (session.name + '.log')}")


@contextlib.contextmanager
def session_lock(sname):
    """Exclusive per-session lock: the plugin's startup hook and `hk up` (or `hk handoff`) may reconcile one fresh
    server at the same time, and both would create every workspace. A second caller waits, then sees the first
    caller's workspaces. On release how long this caller waited for the lock and held it is appended to
    `reconcile-<session>.times` next to the lock, so LOCK_WAIT_SECONDS can be tuned from what reconciles really take;
    the terminal (and the startup hook's output) gets the line only after a wait of more than a second."""
    path = state_dir() / "locks" / f"reconcile-{sname}.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "a") as fh:
        asked = time.monotonic()
        deadline = asked + LOCK_WAIT_SECONDS
        while True:
            try:
                fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except BlockingIOError:
                if time.monotonic() >= deadline:
                    raise ReconcileBusy(f"[{sname}] another reconcile of this session still runs after "
                                        f"{LOCK_WAIT_SECONDS:g} s (lock {path}); try again later") from None
                time.sleep(0.1)
        got = time.monotonic()
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)
            held, waited = time.monotonic() - got, got - asked
            try:                                                # tuning data only; never fails a reconcile
                with open(path.with_suffix(".times"), "a") as times:
                    times.write(f"{time.strftime('%Y-%m-%dT%H:%M:%S%z')} held {held:.1f} s waited {waited:.1f} s\n")
            except OSError:
                pass
            if waited > 1:
                log(f"[{sname}] debug: reconcile lock held {held:.1f} s (waited {waited:.1f} s)")


def ensure_hq_dir(cfg):
    """Create the HQ coordinator folder from the template; never overwrite the user's copy. With several pools, one for
    each pool's coordinator that a session of this host runs (the default one always, as before)."""
    dirs = [cfg.hq_dir] + [Path(p.path) for p in cfg.hq_projects()
                           if p.name != "hq" and any(p.name in s.projects for s in cfg.sessions)]
    for d in dirs:
        d.mkdir(parents=True, exist_ok=True)
        for name in ("AGENTS.md", "CLAUDE.md"):
            if not (d / name).exists():
                shutil.copy(ROOT / "templates" / "hq" / name, d / name)


def agents_tab_panes(sname, ws_id, tab_label):
    tabs = herdr.result(sname, "tab", "list", "--workspace", ws_id)["tabs"]
    tab = next((t for t in tabs if t["label"] == tab_label), tabs[0])
    panes = herdr.result(sname, "pane", "list", "--workspace", ws_id)["panes"]
    panes = [p for p in panes if p["tab_id"] == tab["tab_id"] and p.get("label") not in PLUGIN_PANE_LABELS]
    return sorted(panes, key=lambda p: int(p["pane_id"].rsplit(":p", 1)[1]))


def create_workspace(cfg, session, proj, dry):
    log(f"[{session.name}] + workspace {proj.name} ({proj.layout})")
    if dry:
        return
    r = herdr.result(session.name, "workspace", "create", "--cwd", proj.path, "--label", proj.name,
                     *env_args(session), "--no-focus")
    herdr.call(session.name, "tab", "rename", r["tab"]["tab_id"], cfg.tab_label)
    if proj.layout == "split-right":
        herdr.call(session.name, "pane", "split", r["root_pane"]["pane_id"], "--direction", "right",
                   "--cwd", proj.path, *env_args(session), "--no-focus")


def ensure_panes(cfg, session, proj, ws_id, dry):
    """Split the Agents tab of an existing workspace until it has the panes the layout asks for (split-right: two).

    create_workspace splits a new workspace; this covers one made before the project got its layout, or its second
    agent. Panes are only added, never closed."""
    if ws_id is None or proj.layout != "split-right":
        return
    panes = agents_tab_panes(session.name, ws_id, cfg.tab_label)
    if not panes:
        log(f"[{session.name}] ! {proj.name}: no pane in the {cfg.tab_label} tab to split")
        return
    for _ in range(proj.pane_count - len(panes)):
        log(f"[{session.name}] + pane {proj.name} ({proj.layout})")
        if dry:
            return
        herdr.call(session.name, "pane", "split", panes[-1]["pane_id"], "--direction", "right",
                   "--cwd", proj.path, *env_args(session), "--no-focus")


def retire_ci_tab(session, proj, ws_id, dry):
    """Close the HQ workspace's CI tab when `[ci_view]` no longer asks for it (enabled = false, tab = false).

    Only a tab this module made is touched: labelled CI, every pane in it labelled CI too (ensure_tabs labels the root
    pane like the tab). Anything else a person put in a tab of that name stays.
    """
    if not proj.builtin or proj.coordinates is None or ws_id is None or any(t.label == CI_TAB for t in proj.tabs):
        return
    try:
        # one tab per pass, listed again each time: closing a tab can renumber the ids of the others
        for _ in range(len(herdr.result(session.name, "tab", "list", "--workspace", ws_id)["tabs"])):
            tabs = herdr.result(session.name, "tab", "list", "--workspace", ws_id)["tabs"]
            stale = [t for t in tabs if t.get("label") == CI_TAB]
            if not stale or len(stale) == len(tabs):      # nothing to close, or it would be the last tab of the workspace
                return
            panes = herdr.result(session.name, "pane", "list", "--workspace", ws_id)["panes"]
            closable = []
            for t in stale:
                mine = [p for p in panes if p.get("tab_id") == t.get("tab_id") and p.get("label") not in PLUGIN_PANE_LABELS]
                if mine and all(p.get("label") == CI_TAB for p in mine):
                    closable.append(t)
            if not closable:
                return
            log(f"[{session.name}] - tab {proj.name}/{CI_TAB} ([ci_view] is off)")
            if dry:
                return
            herdr.call(session.name, "tab", "close", closable[0]["tab_id"])
    except (herdr.HerdrError, KeyError, TypeError) as e:     # housekeeping: a failure here never stops the reconcile
        log(f"! tab {proj.name}/{CI_TAB} not closed: {e}")


def ensure_tabs(session, proj, ws_id, dry):
    """Create missing extra tabs; their root pane is labelled like the tab (the lazy-tab hook uses it)."""
    retire_ci_tab(session, proj, ws_id, dry)
    if not proj.tabs:
        return
    have = set() if ws_id is None else {
        t["label"] for t in herdr.result(session.name, "tab", "list", "--workspace", ws_id)["tabs"]}
    for t in proj.tabs:
        if t.label in have:
            continue
        log(f"[{session.name}] + tab {proj.name}/{t.label}")
        if dry or ws_id is None:
            continue
        r = herdr.result(session.name, "tab", "create", "--workspace", ws_id, "--label", t.label, "--cwd", proj.path,
                         *env_args(session), "--no-focus")
        herdr.call(session.name, "pane", "rename", r["root_pane"]["pane_id"], t.label)


def agent_command(proj, display):
    """Arguments after `--` for `herdr agent start`, as the adapter of the project's kind spells them."""
    return providers.get(proj.agent).start_args(proj, display)


def _rules_flags(cfg, proj, sname):
    if cfg is None or not providers.get(proj.agent).has_rules or not getattr(cfg, "rules", None):
        return []
    try:
        from . import compact
        from .rules import launch
        session = cfg.session(sname)
        return launch.flags_for(cfg, proj.path, compact.claude_dir(session) if session else None)
    except Exception as e:     # noqa: BLE001 - a start goes on without the flags; the log says so
        log(f"! rules flags for {proj.name}: {e}")
        return []


def one_line(text):
    """`text` with its line breaks, tabs and other control characters as single spaces: Herdr refuses an agent
    argument with a newline ("cannot be encoded safely for the target shell"), and none may reach a shell."""
    return " ".join(re.sub(r"[\x00-\x1f\x7f]", " ", text).split())


def prompt_arg(sname, name, kind, args, prompt, lang=None):
    """The last start argument for `prompt`: the prompt itself on one line, or, when the line Herdr would type
    (`kind`, `args`, the prompt) exceeds TYPED_LINE_MAX bytes, a short pointer to a file that holds it."""
    from . import compact, i18n
    text = one_line(prompt)
    if len(shlex.join([kind, *args, text]).encode()) <= TYPED_LINE_MAX:
        return text
    path = compact.root() / "prompts" / f"{sname}-{name}.txt"
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)        # it tells an agent what to do: its owner's alone, created 0600
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return i18n.message("start.prompt_file", lang or i18n.DEFAULT).replace("{path}", str(path))


def start_agent(sname, proj, pane_id, name, display, extra=(), cfg=None, prompt=None):
    """`extra`: arguments after the project's command (hk handoff: `--resume <conversation>`); with `cfg`, a managed
    repository's session also gets the flags that load its rules tree (rules.launch); `prompt`: the agent's first
    prompt, its last argument (on one line, or a pointer to a file when the line would be too long: prompt_arg), so
    it is part of the start and never typed into the TUI. A start that
    failed with the name lost (LOST_NAME) gives the running agent its name back (claim_lost_start). One that timed out
    with no agent in the pane (the typed command was lost, e.g. to a shell prompt) is tried once more; with an agent
    there it is not, since the command would be typed into the agent's input."""
    command = [*agent_command(proj, display), *_rules_flags(cfg, proj, sname), *extra]
    if prompt:
        lang = cfg.ui["language"] if cfg is not None else None
        command.append(prompt_arg(sname, name, proj.agent, command, prompt, lang))
    args = ("agent", "start", name, "--kind", proj.agent, "--pane", pane_id, "--timeout", "90000", "--", *command)
    for attempt in (1, 2):
        try:
            herdr.call(sname, *args, timeout=120)
            return
        except herdr.HerdrError as e:
            if not lost_the_name(str(e)):
                raise
            status, agents = claim_lost_start(sname, pane_id, name, proj.agent, str(e))
            why = "lost the name" if NAME_GONE in str(e) else "timed out"
            if status == "blocked":
                raise herdr.HerdrError(f"{e}; agent_not_ready: blocked during startup ({name} in {pane_id})") from None
            if status is not None:
                log(f"[{sname}] ! {name}: the start {why}, but the agent runs in {pane_id}: named it {name}")
                return
            if NAME_GONE in str(e) or attempt == 2 or agent_in_pane(sname, pane_id, name, agents):
                raise
            log(f"[{sname}] ! {name}: no agent in {pane_id} after the start timed out; starting it once more")


def agent_list(sname):
    """Herdr's agents of `sname`, or None when Herdr cannot say."""
    try:
        r = herdr.call(sname, "agent", "list")
    except herdr.HerdrError:
        return None
    agents = r.get("result", {}).get("agents") if isinstance(r, dict) and isinstance(r.get("result"), dict) else None
    return agents if isinstance(agents, list) else None


NAME_GONE = '"agent_name_not_found"'      # Herdr's start: the named agent "no longer owns the target terminal"
LOST_NAME = ('"timeout"', "timed out", NAME_GONE)
NAME_GONE_WAITS = (2, 5, 10)        # seconds between readings while the pane does not show the agent yet


def lost_the_name(error):
    """True when this failed `agent start` may have left the agent running without its name."""
    return any(code in error for code in LOST_NAME)


def claim_lost_start(sname, pane_id, name, kind, error):
    """(status, agents) after a failed `agent start`: claim_slow_start on one reading of the agent list, which is
    returned too (the caller's second question is about the same reading). A lost name comes back at once, so the
    agent may not be listed yet: the list is read again after each of NAME_GONE_WAITS while the pane shows none."""
    agents = agent_list(sname)
    if NAME_GONE in error:
        for wait in NAME_GONE_WAITS:
            if agents is None or agent_in_pane(sname, pane_id, name, agents):
                break
            time.sleep(wait)
            agents = agent_list(sname)
    return claim_slow_start(sname, pane_id, name, kind, agents), agents


def claim_slow_start(sname, pane_id, name, kind, agents):
    """After a start that timed out or lost the name: Herdr drops the new agent's name, but the agent may run on (a
    slow start under load). The one unnamed `kind` agent in `pane_id` of `agents` gets `name` back; its status, or
    None when there is no such single agent, Herdr cannot say or the rename fails (nothing is renamed then)."""
    here = [a for a in agents or [] if isinstance(a, dict) and a.get("pane_id") == pane_id]
    if len(here) != 1 or here[0].get("name") or here[0].get("agent") != kind:
        return None
    try:
        herdr.call(sname, "agent", "rename", pane_id, name)
    except herdr.HerdrError:
        return None
    return here[0].get("agent_status") or "unknown"


def agent_in_pane(sname, pane_id, name, agents=False):
    """True unless Herdr's agent list (`agents`, read here when not given) says neither the agent nor the pane has
    one: not knowing counts as yes."""
    if agents is False:
        agents = agent_list(sname)
    if agents is None:
        return True
    return any(a.get("name") == name or a.get("pane_id") == pane_id for a in agents if isinstance(a, dict))


def start_agents(cfg, session, ws_id, proj, dry, only=None, extra=None, prompts=None, skip=frozenset(), away=None):
    """Start the project's agents (only those named in `only`, when given; `extra`: {name: [args]} after the
    command; `prompts`: {name: first prompt}; `skip`: names a running handoff starts, never started here; `away`:
    {name: text} of the agents `hk migrate` moved out of the session, never started here, the text says where they
    are); returns
    {name: (outcome, detail)}:
    started, present, pending (Herdr resumes a saved conversation on attach) or failed (Herdr's error)."""
    if proj.agent == "none":
        return {}
    if not dry and getattr(cfg, "rules", None):
        try:      # the agents start with the rules in force; a failure shows in hk rules status and doctor
            from .rules import daemon
            daemon.before_start(cfg, proj.path)
        except Exception:     # noqa: BLE001, S110 - never stop a start for the rules tree
            pass
    live = {a.get("name") for a in herdr.result(session.name, "agent", "list")["agents"]}
    panes = agents_tab_panes(session.name, ws_id, cfg.tab_label)
    out = {}
    for pane, (name, display) in zip(panes, pane_agents(proj, len(panes)), strict=True):
        if only is not None and name not in only:
            continue
        if name in skip:
            log(f"[{session.name}] = {name}: started only by the handoff")
            continue
        if name in (away or {}):
            log(f"[{session.name}] = {name}: {away[name]}")
            continue
        if pane.get("agent") or name in live:
            log(f"[{session.name}] = {name}: agent already present in {pane['pane_id']}")
            out[name] = ("present", pane["pane_id"])
            continue
        if pane.get("agent_session"):
            log(f"[{session.name}] = {name}: conversation pending resume in {pane['pane_id']} (Herdr resumes it on attach)")
            out[name] = ("pending", pane["pane_id"])
            continue
        if why := providers.not_accepted(cfg.profile(session.profile), proj.agent):
            log(f"[{session.name}] ! {proj.name}/{name}: {why}")
            continue
        log(f"[{session.name}] > {proj.agent} {display} as {name} in {pane['pane_id']}")
        if dry:
            continue
        try:
            start_agent(session.name, proj, pane["pane_id"], name, display, (extra or {}).get(name, ()), cfg=cfg,
                        prompt=(prompts or {}).get(name))
            out[name] = ("started", pane["pane_id"])
        except herdr.HerdrError as e:
            log(f"[{session.name}] ! {name}: {e}")
            out[name] = ("failed", str(e))
    return out


def moving(sname, force=False):
    """The agents a running handoff into `sname` starts itself (nothing else may: 2026-10-28), said once; with
    `force`, none, and the override is logged."""
    from . import compact, handoff_progress
    m = handoff_progress.load(sname)
    if m is None:
        return frozenset()
    if force:
        log(f"[{sname}] {handoff_progress.summary(m)}; --force: its agents may start here too")
        compact.log({"at": compact.iso(time.time()), "session": sname, "action": "handoff_override", "kind": "handoff",
                     "reason": f"--force during {handoff_progress.summary(m)}"})
        return frozenset()
    hint = (f"; its run is gone: finish it with `hk handoff resume {sname}`" if handoff_progress.stale(m) else "")
    log(f"[{sname}] {handoff_progress.summary(m)}; agents start only from the handoff{hint}")
    return frozenset(handoff_progress.plan_agents(m))


def moved_out(sname, force=False):
    """The agents `hk migrate` moved out of `sname`, {agent: the line that says where they are}; with `force` none, and
    the override is logged. None when the ledger cannot be read: nothing may start in the session then (it may name an
    agent that runs elsewhere, and a second instance would write its conversation), and it is said once; `--force` is
    no way past it, `hk migrate --undo|--settle <session> --force` sets the file aside. An absent ledger is no entry, no
    line and no Herdr call."""
    from . import compact, migrate_ledger
    try:
        entries = migrate_ledger.read(sname)
    except migrate_ledger.LedgerError as err:
        log(f"[{sname}] {err}: the moved-out ledger cannot be read, so no agent is started in {sname}; `hk migrate "
            f"--undo {sname} --force` (or `--settle`) sets the file aside and ends every entry in it")
        return None
    if entries and force:
        names = ", ".join(sorted(entries))
        log(f"[{sname}] moved out by hk migrate: {names}; --force: they may start here too")
        compact.log({"at": compact.iso(time.time()), "session": sname, "action": "migrate_override", "kind": "handoff",
                     "reason": f"--force during the moved-out ledger of {sname} ({names})"})
        return {}
    return {agent: f"{agent} moved to {e['to']} by hk migrate: `hk open {e['to']}`, then `hk migrate --settle {sname} "
                   f"--agents {agent}`, or `hk migrate --undo {sname} --agents {agent}`" for agent, e in entries.items()}


def back_resume(session):
    """{agent: ["--resume", sid]} for the agents `hk migrate --undo` gave back to `session` whose conversation is still in
    the session's Claude profile (a migration copies it, or in one profile leaves it in place, so it is there unless
    somebody deleted it)."""
    from . import compact, crons, migrate_ledger
    cdir = compact.claude_dir(session)
    return {a: ["--resume", sid] for a, sid in migrate_ledger.read_back(session.name).items()
            if crons.transcript(cdir, sid)}


def settle_back(session, started, extra):
    """The resume hints of the agents this start dealt with are used up; one whose conversation was gone is said, and its
    agent started a new one."""
    from . import compact, migrate_ledger
    hints = migrate_ledger.read_back(session.name)
    done = [a for a in hints if started.get(a, ("failed",))[0] in ("started", "present", "pending")]
    for a in done:
        if a not in extra and started[a][0] == "started":
            log(f"[{session.name}] = {a}: its conversation {hints[a]} is not in {compact.claude_dir(session)} (hk migrate "
                f"--undo gave it back): a new conversation")
    if done:
        migrate_ledger.drop_back(session.name, done)


def reconcile(cfg, session, start=(), start_all=False, dry=False, no_start=False, autostart=True, force=False):
    """`start`: projects whose agents start too; with autostart=False only those (`hk start`), not the
    session's autostart list. `force`: also the agents of a handoff moving into the session (logged)."""
    if cfg.feature("hq") and not dry:
        ensure_hq_dir(cfg)
    running = ensure_server(session, dry)
    if dry and not running:
        log(f"[{session.name}] not running: on start Herdr restores its saved layout, then herdr-kit adds what is missing")
        return 0
    if dry:
        return _reconcile(cfg, session, start, start_all, dry, no_start, autostart, running, force)
    # The lock is taken after the server runs: the server's own startup hook reconciles too and must not wait
    # for a caller that is waiting for the server.
    with session_lock(session.name):
        return _reconcile(cfg, session, start, start_all, dry, no_start, autostart, running, force)


def placement_gate(cfg, session, proj, dry):
    """`placement.gate` for a project the session starts only because its autostart lists it: the text that says it is
    not started here, or None. An error of placement never blocks a start: it is logged and the start goes on."""
    from . import compact, placement
    try:
        return placement.gate(cfg, session, proj, dry)
    except Exception as e:      # noqa: BLE001 - placement is an optimisation; the start worked before it
        if not dry:         # a dry run writes nothing
            try:
                compact.log({"at": compact.iso(time.time()), "session": session.name, "pane": "", "agent": "",
                             "action": "placement_error", "kind": "placement", "reason": f"{type(e).__name__}: {e}",
                             "pool": None, "project": proj.name, "rule": None})
            except OSError:
                pass
        return None


def _reconcile(cfg, session, start, start_all, dry, no_start, autostart, running, force=False):
    projects = cfg.session_projects(session)
    existing = {w["label"]: w for w in herdr.result(session.name, "workspace", "list")["workspaces"]} if running else {}
    created = 0
    for proj in projects:
        if proj.name not in existing:
            create_workspace(cfg, session, proj, dry)
            created += 1
    if created and not dry:
        existing = {w["label"]: w for w in herdr.result(session.name, "workspace", "list")["workspaces"]}
    for proj in projects:
        ws = existing.get(proj.name)
        ensure_tabs(session, proj, ws["workspace_id"] if ws else None, dry)
        ensure_panes(cfg, session, proj, ws["workspace_id"] if ws else None, dry)
    want = set() if no_start else (session.autostart if autostart else set()) | set(start)
    if not no_start and (want or start_all):
        from . import handoff
        if handoff.pending_path(session.name).exists():
            # Its agents' conversations wait in this profile: a plain start would open fresh ones beside them.
            log(f"[{session.name}] a parked handoff waits here: no agent started; start them with "
                f"`hk handoff resume {session.name}`")
            want, start_all = set(), False
    away = {}
    if not no_start and (want or start_all):
        away = moved_out(session.name, force)
        if away is None:            # an unreadable ledger: the session starts nothing
            away, want, start_all = {}, set(), False
    skip = moving(session.name, force) if not no_start and (want or start_all) else frozenset()
    resume = back_resume(session) if not dry and not no_start and (want or start_all) else {}
    started = {}
    for proj in projects:
        if ((start_all and not no_start) or proj.name in want) and proj.name in existing:
            if (not start_all and autostart and proj.name in session.autostart and proj.name not in start
                    and (said := placement_gate(cfg, session, proj, dry))):
                log(f"[{session.name}] = {proj.name}: {said}")
                continue
            started.update(start_agents(cfg, session, existing[proj.name]["workspace_id"], proj, dry, skip=skip,
                                        away=away, extra=resume))
    if started:
        settle_back(session, started, resume)
    log(f"[{session.name}] ok: {len(projects)} project(s), {created} workspace(s) {'to create' if dry else 'created'}")
    return created
