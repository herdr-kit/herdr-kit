# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`hk restart <agent>`: a new `claude` process in an agent's pane, resuming the same conversation (the
restart ladder that `hk activate` flags). For an agent whose loaded plugin version is old (day 7 and later), a reload
Claude Code refused, or a plugin with a monitor.

It checks every condition itself and does not rely on the `hk activate drift` flag:
- the agent is idle or done, with no background task at all (running or stale), idle for 15 minutes (the compact
  rule's `restart_min_idle_minutes`);
- no hold on its pane (its own, HQ's or anyone's);
- the night window 03:00–05:30, unless `--outside-window` names why;
- plugin day 7 or later, unless `--reason` names why;
- the claude process was started as `claude` (what `herdr agent start --kind claude` starts again);
- the compact rule's `restart_precheck` (a shell command) exits 0 within 60 s; an agent matching
  `[compact] restart_precheck_required` without one is refused.
Then: a hold on the agent for the whole restart; a prepare prompt (state file with the session crons;
READY-FOR-RESTART naming an existing state file with the background-tasks section ([restart] state_section), or DEFER-RESTART, read from
the agent's own answer in the transcript); every condition again except the idle time, right before
`/exit`; `/exit`; the shell back in the same working directory; the same launch flags (the configured --model/--effort and
the `--x=V` flags of agent_args replace the old ones) with `--resume <conversation>`; a check that the new process has the same working directory and flags; the
resume prompt (re-create the session crons, run CronList); RESUMED in a transcript of the same Claude
profile; drift. Every step is logged with herdr-kit's version and sha. `--fresh` (new_conversation): the same
checks, then a new conversation from the state file instead of `--resume` (a model or effort change). A DEFER, a missing READY or a changed
condition stops before `/exit`; every failure after `/exit` raises an alarm.

An agent of another provider that `[compact] providers` lists (Codex): `--dry-run` prints the launch line its adapter gives
(`codex resume <sid> ...`, or the start arguments with `--fresh`); a real run refuses with the reason, sends nothing to
the pane, starts nothing and sets no hold (the run waits for a measurement on a logged-in Codex)."""
import fcntl
import fnmatch
import json
import os
import re
import secrets
import shlex
import subprocess
import time
from datetime import datetime
from pathlib import Path

from . import activate, compact, config as config_mod, crons, herdr, i18n, providers, reconcile
from .procargs import launch_line

WINDOW = ("03:00", "05:30")
READY_MINUTES = 10
RESUMED_MINUTES = 5
HOLD_MINUTES = 30
PRECHECK_SECONDS = 60
RESUME_FLAGS = {"--resume", "-r", "--continue", "-c", "--session-id", "--fork-session"}
FLAGS_WITH_VALUE = {"--resume", "-r", "--session-id"}
NAME_WAITS = (5, 10, 15)    # seconds between starts while the pane's own ended agent still holds the name

# The [restart] config keys and the catalog message (i18n, locales/) each one defaults to.
MESSAGES = {"prepare_template": "restart.prepare", "resume_template": "restart.resume",
            "resume_tail_template": "restart.resume_tail", "state_section": "restart.state_section",
            "age_reason_template": "restart.age_reason", "prepare_fresh_template": "restart.prepare_fresh",
            "fresh_template": "restart.resume_new", "fresh_tail_template": "restart.resume_new_tail"}


def defaults(lang=i18n.DEFAULT):
    """The [restart] text keys in `lang` (config.load merges the user's keys over them)."""
    return {k: i18n.message(m, lang) for k, m in MESSAGES.items()}


DEFAULTS = defaults()           # English; the keys config.load knows
STATE_SECTION = DEFAULTS["state_section"]


def in_window(now, window=WINDOW):
    t = datetime.fromtimestamp(now).strftime("%H:%M")
    return window[0] <= t < window[1]


MODEL_FLAGS = {"--model", "--effort"}
# agent_args flags a restart never sets anew: the model and effort have their own keys, the rules tree its flags
# (rules.launch.RULES_FLAGS), the resume flags are the restart's own.
KEPT_FLAGS = MODEL_FLAGS | {"--settings", "--add-dir", "--plugin-dir"} | RESUME_FLAGS


def flag_name(arg):
    """The name of a `--x[=V]` argument in Claude Code's kebab form: `--disallowedTools` and `--disallowed-tools`
    are one flag."""
    return re.sub(r"(?<=[a-z0-9])([A-Z])", lambda m: "-" + m[1].lower(), arg.split("=", 1)[0])


def launch_args(argv, sid, override=(), new_conversation=False):
    """Arguments for `herdr agent start … --` from the running process's argv: the same flags, any earlier
    resume flag dropped, then `--resume <sid>` (none with `new_conversation`). With `override` (the configured --model/--effort and the
    `--x=V` flags of agent_args) every same-named flag is dropped from argv: --model/--effort with their one value,
    an agent_args flag with every value up to the next option (a variadic `--x A B` and a bare `--x` too); the
    other flags stay; a flag's camelCase and kebab spellings are one flag. `override` comes right before the resume
    flag. An argument without a leading `-` after a pinned flag counts as its value. The first prompt `hk handoff`
    gave the old process (its last argument: reconcile.start_agent) is dropped: it is text with spaces after a value
    or a `--x=V` flag, never after a bare flag that could take it as its value (`-n "Two Words"` stays)."""
    model = MODEL_FLAGS & set(override)
    if len(argv) > 2 and first_prompt(argv[-1], argv[-2]):
        argv = argv[:-1]
    pinned = {flag_name(a) for a in override if a.startswith("--") and "=" in a} - model
    args, skip, values = [], False, False
    for a in argv[1:]:
        if skip:
            skip = False
            continue
        if values:
            if not a.startswith("-"):
                continue
            values = False
        name = a.split("=", 1)[0]
        if name in RESUME_FLAGS or name in model:
            skip = (name in FLAGS_WITH_VALUE or name in model) and "=" not in a
            continue
        if flag_name(a) in pinned:
            values = "=" not in a
            continue
        args.append(a)
    return args + list(override) + ([] if new_conversation else ["--resume", sid])


def first_prompt(last, before):
    """Whether `last`, the last argument of a claude argv after `before`, is a first prompt and not a flag's value.
    A guess from the shape alone, which fits the prompts herdr-kit itself gives (POINTER and MOVED in the tests): a
    prompt with no white space, or one after a bare boolean flag (`claude --debug "<prompt>"`, read as that flag's
    value), stays in the argv."""
    return (not last.startswith("-") and any(c.isspace() for c in last)
            and not (before.startswith("-") and "=" not in before))


def configured_model(cfg, session, agent):
    """The configured --model/--effort arguments of the agent named `agent` in `session` ([] when none)."""
    return configured_args(cfg, session, agent, model_only=True)


def configured_args(cfg, session, agent, model_only=False):
    """What a restart sets from the config for the agent named `agent` in `session`: the `--x=V` flags of its
    agent_args, then its --model/--effort ([] when none). A bare flag or a `--x V` entry is not set again (it stays
    as the old process had it); the rules-tree flags (rules.launch refreshes them) and the resume flags are never
    pinned. Removing an entry from agent_args does not take the flag off a running agent: change its value instead,
    or start the agent afresh."""
    proj, display = project_of(cfg, session, agent)
    if proj is None:
        return []
    pinned = [] if model_only or not providers.get(proj.agent).pins_agent_args else \
        [a for a in proj.agent_args if a.startswith("--") and "=" in a and flag_name(a) not in KEPT_FLAGS]
    return pinned + config_mod.agent_model(proj, display)


def project_of(cfg, session, agent):
    """(project, display name) of the agent named `agent` in `session`, or (None, None). Assumes agent names are unique
    per session: the first matching project wins."""
    for proj in cfg.projects:
        if "*" not in proj.sessions and session not in proj.sessions:
            continue
        for name, display in config_mod.pane_agents(proj, max(proj.pane_count, len(proj.agents))):
            if name == agent:
                return proj, display
    return None, None


def processes(sname, pane, check=False):
    """The pane's foreground processes. With `check` a failing `pane process-info` raises HerdrError instead of reading
    as an empty pane."""
    info = herdr.result(sname, "pane", "process-info", "--pane", pane, check=check).get("process_info") or {}
    return info.get("foreground_processes") or []


def kind_process(sname, pane, kind, check=False):
    """The pane's foreground process of the adapter of `kind` ({argv, cwd, …}), or None (`check`: see `processes`)."""
    name = providers.get(kind).process
    for p in (processes(sname, pane, True) if check else processes(sname, pane)):
        argv = p.get("argv") or []
        if p.get("argv0") == name or (argv and Path(argv[0]).name == name):
            return {**p, "argv": argv or [name]}
    return None


def claude_process(sname, pane, check=False):
    """The pane's foreground claude process ({argv, cwd, …}), or None (`check`: see `processes`)."""
    return kind_process(sname, pane, "claude", check)


def shell_cwd(sname, pane):
    return next((p.get("cwd") for p in processes(sname, pane) if p.get("cwd")), None)


def idle_minutes(cdir, sid, now):
    """Minutes since the last entry in the conversation's transcript, or None."""
    last = None
    for path in compact.glob.glob(str(Path(cdir) / "projects" / "*" / f"{compact.glob.escape(sid)}.jsonl")):
        with open(path, "rb") as fh:
            fh.seek(0, 2)
            fh.seek(max(0, fh.tell() - compact.TAIL_BYTES))
            for raw in fh.read().splitlines():
                try:
                    t = compact.ts_of(json.loads(raw).get("timestamp"))
                except ValueError:
                    continue
                last = max(last or 0, t or 0) or last
    return None if last is None else (now - last) / 60


def pane_holds(session, pane, now, exclude=None):
    """Live holds on a pane from any holder (`session/pane` or `session/pane@holder`), except `exclude`."""
    base = f"{session}/{pane}"
    return {k: v for k, v in compact.holds().items()
            if (k == base or k.startswith(base + "@")) and k != exclude and v.get("until", 0) > now}


def precheck(cfg, rule, agent):
    """(ok, why) for the rule's restart_precheck: a shell command that must exit 0 within 60 s. An agent in
    `restart_precheck_required` without one fails."""
    cmd = rule.get("restart_precheck") or ""
    required = any(fnmatch.fnmatchcase(agent, g) for g in cfg.compact.get("restart_precheck_required") or [])
    if not cmd:
        return (False, "restart_precheck_required, but its rule has no restart_precheck") if required else (True, "")
    try:
        p = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=PRECHECK_SECONDS)
    except subprocess.TimeoutExpired:
        return False, f"restart_precheck timed out after {PRECHECK_SECONDS} s"
    if p.returncode != 0:
        return False, f"restart_precheck exit {p.returncode}: {(p.stdout + p.stderr).strip()[-300:]}"
    return True, (p.stdout.strip().splitlines() or ["ok"])[-1][:200]


def refusals(cfg, r, rule, now, reason=None, outside_window=None, own_hold=None, recheck=False):
    """Why this agent must not be restarted now (empty list: go). `recheck` (right before /exit) skips the idle
    time (the agent has just answered) and the age; status, background work, holds other than `own_hold`,
    window and precheck are checked again."""
    out = []
    if r["status"] not in compact.IDLE:
        out.append(f"status {r['status']}: only an idle agent with no background work")
    running, stale = compact.background_tasks(r["cdir"], r["sid"], now, rule["busy_max_minutes"])
    if running or stale:
        out.append("background work: " + ", ".join(f"{t['kind']} {t['id']}" for t in running + stale))
    if not recheck:
        idle, need = idle_minutes(r["cdir"], r["sid"], now), rule["restart_min_idle_minutes"]
        if idle is None or idle < need:
            out.append(f"idle {0 if idle is None else idle:.0f} min, needs {need}")
        if (r.get("age_days") or 0) < activate.RESTART_DAY and not reason:
            out.append(f"plugin age {r.get('age_days') or 0:.1f} d < {activate.RESTART_DAY} (--reason <why> otherwise)")
    for k, v in pane_holds(r["session"], r["pane"], now, own_hold).items():
        out.append(f"hold {k} ({v.get('reason')})")
    if not in_window(now) and not outside_window:
        out.append(f"outside the window {WINDOW[0]}–{WINDOW[1]} (--outside-window <why> for a refused reload or a monitor)")
    ok, why = precheck(cfg, rule, r["agent"])
    if not ok:
        out.append(why)
    return out


def set_hold(key, minutes, reason, release=False):
    with open(compact.root() / "state.lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        data = {k: v for k, v in compact.holds().items() if v.get("until", 0) > time.time()}
        if release:
            data.pop(key, None)
        else:
            now = time.time()
            data[key] = {"until": now + minutes * 60, "reason": reason, "at": now, "chain": now}
        compact.holds_path().write_text(json.dumps(data))


def answer(cdir, sid, rx, since):
    """The first match of `rx` in the agent's own answers (assistant text, not the prompt) after `since`; with
    no `sid`, in any conversation of that Claude profile written since (a resumed process may write a new one)."""
    name = f"{compact.glob.escape(sid)}.jsonl" if sid else "*.jsonl"
    for path in compact.glob.glob(str(Path(cdir) / "projects" / "*" / name)):
        try:        # a transcript listed by glob can be gone or unreadable by now (a finished subagent's, 2026-10-28)
            if not sid and os.stat(path).st_mtime < since:
                continue
            with open(path, "rb") as fh:
                fh.seek(0, 2)
                fh.seek(max(0, fh.tell() - compact.TAIL_BYTES))
                lines = fh.read().splitlines()
        except OSError:
            continue
        for raw in lines:
            try:
                e = json.loads(raw)
            except ValueError:
                continue
            if e.get("type") != "assistant" or e.get("isSidechain") or (compact.ts_of(e.get("timestamp")) or 0) < since:
                continue
            content = (e.get("message") or {}).get("content")
            text = content if isinstance(content, str) else "\n".join(
                c.get("text", "") for c in content or [] if isinstance(c, dict) and c.get("type") == "text")
            m = rx.search(text)
            if m:
                return m
    return None


def wait_for(cdir, sid, rx, since, minutes, poll=5):
    deadline = time.time() + minutes * 60
    while True:
        m = answer(cdir, sid, rx, since)
        if m or time.time() >= deadline:
            return m
        time.sleep(poll)


EXIT_SECONDS = 10
EXIT_DIALOG = "Exit and stop tasks"


def dialog_items(text):
    """The entries Claude Code lists under "The following will stop when you exit:"."""
    items, inside = [], False
    for ln in text.splitlines():
        t = ln.strip().lstrip("❯").strip()
        if "will stop when you exit" in t:
            inside = True
        elif inside and re.match(r"\d+\.", t):
            break
        elif inside and t:
            items.append(t)
    return items


def confirm_exit(r, rule, label="hk restart"):
    """With background work, Claude Code asks before /exit ("Background work is running": 1. Exit and stop
    tasks / 2. Move to background / 3. Stay). Only when that work is session crons alone (the transcript shows
    no running or stale subagent, shell or Monitor, and every listed item is a scheduled task) is "Exit and
    stop tasks" picked: the agent has written its crons down and answered READY. Otherwise "Stay" (Esc), an
    alarm (worded with `label`), and None. True once claude is gone, False if it did not exit."""
    text = activate.pane_text(r["session"], r["agent"], lines=30)
    if EXIT_DIALOG not in text:
        return wait_shell(r["session"], r["pane"], 60 - EXIT_SECONDS)
    running, stale = compact.background_tasks(r["cdir"], r["sid"], time.time(), rule["busy_max_minutes"])
    items = dialog_items(text)
    other = [i for i in items if not i.startswith("scheduled task")]
    if running or stale or other or not items:
        herdr.call(r["session"], "agent", "send-keys", r["agent"], "esc", timeout=15)
        what = ", ".join([f"{t['kind']} {t['id']}" for t in running + stale] + other) or "unreadable dialog"
        log(r, "restart_aborted_background", f"stayed: background work other than crons ({what})")
        compact.alarm(r["session"], f"{label} {r['agent']}: aborted at /exit, background work: {what}")
        return None
    log(r, "restart_exit_confirmed", f"Background work is running, crons only ({len(items)}): Exit and stop tasks")
    herdr.call(r["session"], "agent", "send-keys", r["agent"], "enter", timeout=15)
    return wait_shell(r["session"], r["pane"], 60 - EXIT_SECONDS)


def wait_shell(sname, pane, seconds=60):
    """True once no claude process is in the pane's foreground."""
    deadline = time.time() + seconds
    while time.time() < deadline:
        if claude_process(sname, pane) is None:
            return True
        time.sleep(2)
    return False


def state_ok(path, section=STATE_SECTION):
    """Why the state file named in READY is not usable, or ''."""
    try:
        text = Path(config_mod.expand(path)).read_text()
    except OSError:
        return f"state file {path} not readable"
    return "" if section in text else f"state file {path} has no „{section}” section"


def build():
    """herdr-kit version and git sha of the code that runs (a release worktree or the dev checkout)."""
    root = Path(__file__).resolve().parents[2]
    try:
        version = (root / "VERSION").read_text().strip()
    except OSError:
        version = "?"
    try:
        sha = subprocess.run(["git", "-C", str(root), "rev-parse", "--short=12", "HEAD"], capture_output=True,
                             text=True, timeout=5).stdout.strip() or "?"
    except (OSError, subprocess.TimeoutExpired):
        sha = "?"
    return f"herdr-kit {version} {sha}"


def log(r, action, reason):
    compact.log({"at": compact.iso(time.time()), "session": r["session"], "pane": r["pane"], "agent": r["agent"],
                 "action": action, "kind": "restart", "reason": f"{reason} ({build()})"})


def fail(r, what):
    """A failure after /exit: logged and an alarm (the pane may be left at its shell)."""
    log(r, "restart_failed", what)
    compact.alarm(r["session"], f"hk restart {r['agent']}: {what}")
    print(f"{r['session']}/{r['agent']}: FAILED after /exit: {what}")
    return False


def stop(r, what):
    log(r, "restart_stopped", what)
    print(f"{r['session']}/{r['agent']}: stopped before /exit: {what}")
    return False


def fresh(cfg, r):
    """The agent's row read again (status, background work) right now."""
    return next((x for x in activate.rows(cfg, only={r["session"]}) if x["session"] == r["session"] and x["pane"] == r["pane"]), None)


def other_agents(cfg, only=None):
    """One row per agent of a kind other than Claude (a kind with a home variable) in the running managed sessions, listed
    in `[compact] providers` or not; `only` (session names) leaves the other sessions unasked."""
    running = herdr.sessions()
    out = []
    for s in cfg.sessions:
        if not running.get(s.name, {}).get("running") or (only is not None and s.name not in only):
            continue
        for ag in herdr.result(s.name, "agent", "list", check=False).get("agents", []):
            kind = ag.get("agent")
            if kind not in providers.OTHERS or not ag.get("pane_id"):
                continue
            out.append({"session": s.name, "agent": ag.get("name") or ag["pane_id"], "pane": ag["pane_id"],
                        "sid": (ag.get("agent_session") or {}).get("value") or "", "kind": kind,
                        "home": providers.home_of(cfg, s, kind), "cdir": "", "status": ag.get("agent_status", "unknown"),
                        "cwd": ag.get("cwd")})
    return out


def provider_rows(cfg, now=None, only=None):
    """The rows of `other_agents` whose kind `[compact] providers` lists. No Herdr call while no such kind is listed."""
    if not any(providers.enabled(cfg, k) for k in providers.OTHERS):
        return []
    return [r for r in other_agents(cfg, only) if providers.enabled(cfg, r["kind"])]


def not_listed(cfg, r):
    """`restart` of an agent whose kind `[compact] providers` does not list: nothing is done, the line to add is named
    (the kinds already listed stay in it, so following it drops none)."""
    listed = list(dict.fromkeys(["claude", *cfg.compact.get("providers", ()), r["kind"]]))
    print(f"{r['session']}/{r['agent']}: not restarting:\n  - {r['kind']} is not listed in [compact] providers; add "
          f"providers = [{', '.join(json.dumps(k) for k in listed)}] to [compact] in the config")
    return False


def run_reason(kind):
    """Why `hk restart` cannot run a restart of `kind` yet."""
    return "the run " + (providers.get(kind).off_reasons.get("resume") or f"is not available for {kind}")


def restart_other(cfg, r, reason, outside_window, dry_run, new_conversation):
    """`hk restart` of a listed agent of another kind: the plan (a dry run prints it), never the run. The run needs the
    provider's exit command and a READY it can read, which wait for a measurement on a logged-in provider; this path
    sends nothing to the pane, starts nothing and sets no hold."""
    kind, label = r["kind"], f"{r['session']}/{r['agent']}"
    adapter = providers.get(kind)
    no, args, cwd = [], None, r.get("cwd")
    proc = kind_process(r["session"], r["pane"], kind)
    if not proc:
        no.append(f"no {kind} process in the pane")
    else:
        cwd = proc.get("cwd") or cwd
    proj, display = project_of(cfg, r["session"], r["agent"])
    if proj is None:
        no.append(f"no project of {r['session']} has an agent named {r['agent']!r}, so its arguments are unknown")
    elif proj.agent != kind:
        no.append(f"its project {proj.name} starts {proj.agent}, not {kind}")
    elif new_conversation:
        args = adapter.start_args(proj, display)
    elif not (args := adapter.resume_argv(proj, display, r["sid"])):
        no.append(f"no conversation id to resume (--fresh starts a new conversation) or {kind} cannot resume")
    if not dry_run:
        no.append(run_reason(kind))
    if no:
        print(f"{label}: not restarting:\n  - " + "\n  - ".join(no))
        return False
    why = reason or outside_window or "asked by hand"
    mode = "new conversation from the state file" if new_conversation else "resume"
    print(f"{label}: restart ({why}; {mode}); in {cwd}; launch: {adapter.process} {launch_line(args)}")
    print(f"dry run only: {run_reason(kind)}")
    return True


def restart(cfg, agent, session=None, reason=None, outside_window=None, dry_run=False, new_conversation=False, only=None):
    """With `new_conversation`: a new conversation from the state file instead of `--resume` (a model or effort change takes
    effect only in a new process, and a resumed conversation is read again on the new model with a cold cache).
    `only` (session names): the sessions the agent is looked for in; the pool wall passes the caller's pool."""
    now = time.time()
    scope = {} if only is None else {"only": only}
    named = lambda r: r["agent"] == agent and (not session or r["session"] == session)     # noqa: E731
    found = [r for r in activate.rows(cfg, now, **scope) if named(r)]
    found += [r for r in provider_rows(cfg, now, **scope) if named(r)]
    if not found:
        unlisted = [r for r in other_agents(cfg, **scope) if named(r)]
        if len(unlisted) == 1:
            return not_listed(cfg, unlisted[0])
    if len(found) != 1:
        raise SystemExit(f"hk restart: {len(found)} agents named {agent!r}" + ("" if session else "; add --session"))
    r = found[0]
    if "kind" in r:                 # a row of `provider_rows`; a Claude row from `activate.rows` has no kind
        return restart_other(cfg, r, reason, outside_window, dry_run, new_conversation)
    rule = compact.rule_for(cfg.compact, r["session"], agent)
    texts = cfg.restart
    why = reason or outside_window or compact.fill(texts["age_reason_template"],
                                                   {"age_days": f"{r.get('age_days') or 0:.1f}"})
    name = providers.get("claude").process
    proc = claude_process(r["session"], r["pane"])
    no = refusals(cfg, r, rule, now, reason, outside_window)
    if not proc:
        no.append("no claude process in the pane")
    elif Path(proc["argv"][0]).name != name or proc.get("argv0", name) != name:
        no.append(f"started as {proc['argv'][0]!r}, which `herdr agent start --kind claude` would not start again")
    if no:
        print(f"{r['session']}/{agent}: not restarting:\n  - " + "\n  - ".join(no))
        return False
    args = launch_args(proc["argv"], r["sid"], configured_args(cfg, r["session"], agent),
                       new_conversation=new_conversation)
    cwd = proc.get("cwd")
    try:      # the rules flags of the current generation, never the old process's (none once [rules] is gone)
        from .rules import launch as rules_launch
        args = rules_launch.refresh_flags(cfg, cwd, args, r.get("cdir"))
    except Exception as e:     # noqa: BLE001 - a rules problem is reported, the restart keeps the old flags
        print(f"{r['session']}/{agent}: rules flags not refreshed: {e}")
    ident = secrets.token_hex(3)
    pool = compact.pool_for(cfg, r["session"])
    values = {"agent": agent, "session": r["session"], "project": "", "ctx": "", "now": datetime.now(), "id": ident,
              "pool": pool,
              "state_section": texts["state_section"],
              "transcript": crons.transcript(r["cdir"], r["sid"]) or i18n.message("restart.no_transcript",
                                                                                  cfg.ui["language"])}
    default = compact.default_state(pool)
    state = config_mod.expand(compact.fill(rule["state_file"] or default, values))
    values["state_file"] = values["state_file_latest"] = state
    mode = "new conversation from the state file" if new_conversation else "resume"
    print(f"{r['session']}/{agent}: restart ({why}; {mode}); in {cwd}; launch: claude {launch_line(args)}")
    if dry_run:
        return True
    key = f"{r['session']}/{r['pane']}@hk-restart"
    set_hold(key, HOLD_MINUTES, "restart")
    try:
        sent = time.time()
        prepare = texts["prepare_fresh_template" if new_conversation else "prepare_template"]
        try:
            herdr.prompt(r["session"], agent, compact.fill(prepare, {**values, "why": why})
                         + "\n" + i18n.message("crons.list_first", cfg.ui["language"]), timeout=15)
        except herdr.InputHeld:         # the operator's draft is never typed into
            return stop(r, "unsent text in the input box: nothing typed")
        log(r, "restart_prepare", f"id {ident}; {why}; {mode}; cwd {cwd}; claude {launch_line(args)}")
        rx = re.compile(rf"READY-FOR-RESTART\s+id={ident}\s+state=(\S+)|(DEFER)-RESTART\s+id={ident}")
        m = wait_for(r["cdir"], r["sid"], rx, sent - 5, READY_MINUTES)
        if not m:
            return stop(r, f"no READY within {READY_MINUTES} min")
        if m.group(2):
            return stop(r, "deferred")
        if bad := state_ok(m.group(1), texts["state_section"]):
            return stop(r, bad)
        values["state_file"] = values["state_file_latest"] = m.group(1)     # the file READY named and state_ok read
        now_r = fresh(cfg, r)
        changed = ["agent gone"] if not now_r else refusals(cfg, now_r, rule, time.time(), reason, outside_window,
                                                            own_hold=key, recheck=True)
        if changed:
            return stop(r, "changed before /exit: " + "; ".join(changed))
        expected = crons.listed(crons.transcript(r["cdir"], r["sid"]), sent - 5)
        log(r, "restart_crons", "no CronList after the prepare prompt: session crons not checked" if expected is None
            else f"{len(expected)} session cron(s) in CronList: " + (", ".join(f"{j['id']} {j['cron']}" for j in expected)
                                                                       or "none"))
        try:
            herdr.prompt(r["session"], agent, "/exit", timeout=15)
        except herdr.InputHeld:         # prepared, but no /exit into a draft: the agent keeps running
            return stop(r, "unsent text in the input box before /exit")
        log(r, "restart_exit", f"id {ident}")
        return relaunch(cfg, r, rule, args, cwd, values, ident, expected, new_conversation)
    finally:
        set_hold(key, 0, "", release=True)


def relaunch(cfg, r, rule, args, cwd, values, ident, expected=None, new_conversation=False):
    """Everything after /exit: each failure raises an alarm. `expected`: the session crons CronList showed before
    /exit (None: unknown, not checked). `new_conversation`: the first prompt of a new conversation, not of a resumed one."""
    agent = r["agent"]
    try:
        if not wait_shell(r["session"], r["pane"], EXIT_SECONDS):
            exited = confirm_exit(r, rule)
            if exited is None:
                print(f"{r['session']}/{agent}: aborted at /exit (background work other than crons); still running")
                return False
            if not exited:
                return fail(r, "claude did not exit within 60 s after /exit")
        if cwd and shell_cwd(r["session"], r["pane"]) != cwd:
            herdr.call(r["session"], "pane", "run", r["pane"], f"cd {shlex.quote(cwd)}", timeout=15)
            time.sleep(1)
            if shell_cwd(r["session"], r["pane"]) != cwd:
                return fail(r, f"the shell is not in {cwd}; claude not started")
        start(r, args)
        proc = claude_process(r["session"], r["pane"])
        if not proc or proc.get("cwd") != cwd or proc["argv"][1:] != args:
            got = f"cwd {proc and proc.get('cwd')}, argv {proc and launch_line(proc['argv'])}"
            return fail(r, f"new process differs: {got}; expected cwd {cwd}, claude {launch_line(args)}")
        template = rule["resume_template"]
        if new_conversation:            # a rule's own resume_template speaks of a resumed conversation
            template = cfg.restart["fresh_template"]
        elif template in i18n.every("compact.resume"):     # a built-in compact resume speaks of /clear
            template = cfg.restart["resume_template"]
        tail = cfg.restart["fresh_tail_template" if new_conversation else "resume_tail_template"]
        lang = cfg.ui["language"]
        named = (i18n.message("crons.recreate", lang).replace("{crons}", crons.render(expected, crons_file(r)))
                 if expected else "")
        sent = time.time()
        herdr.prompt(r["session"], agent,
                   compact.fill(template, values) + named + compact.fill(tail, values),
                   timeout=15)
        rx = re.compile(rf"RESUMED\s+id={ident}")
        ok = wait_for(r["cdir"], None, rx, sent - 5, RESUMED_MINUTES)
    except herdr.HerdrError as err:
        return fail(r, f"herdr: {err}")
    if not ok:
        return fail(r, f"no RESUMED within {RESUMED_MINUTES} min in {r['cdir']}")
    after = fresh(cfg, r) or {}
    result = f"id {ident}; resumed in {r['cdir']}; drift {'current' if not after.get('stale') else 'stale'}"
    log(r, "restarted", result)
    lost = check_crons(cfg, r, expected, rx, sent)
    result += f"; session crons {lost}"
    print(f"{r['session']}/{agent}: {result}")
    return not lost.startswith("missing")


def start(r, args):
    """`herdr agent start` with the agent's name. After /exit, Herdr may keep the name on the pane's ended agent
    (status Done or Idle) for a while: such a start is tried again after NAME_WAITS, then the name is taken off that
    record (`herdr agent rename <pane> --clear`) and the start made once more. Only a record of this very pane
    and terminal, ended, with no claude in the pane: any other holder fails the restart, as before."""
    kind = providers.get(r.get("kind") or "claude").kind
    command = ("agent", "start", r["agent"], "--kind", kind, "--pane", r["pane"], "--timeout", "90000", "--", *args)

    def once():
        try:
            return herdr.call(r["session"], *command, timeout=120)
        except herdr.HerdrError as err:     # claude may run on without its name (reconcile.LOST_NAME)
            if not reconcile.lost_the_name(str(err)):
                raise
            status, _ = reconcile.claim_lost_start(r["session"], r["pane"], r["agent"], kind, str(err))
            if status is None or status == "blocked":
                raise
            log(r, "restart_name_restored", f"the start lost the name; {r['agent']} given back to the running agent")

    for wait in (*NAME_WAITS, None):
        try:
            return once()
        except herdr.HerdrError as err:
            if not own_ended_holder(r, str(err)):
                raise
            if wait is None:
                break
            log(r, "restart_name_wait", f"name {r['agent']} still on this pane's ended agent; again in {wait} s")
            time.sleep(wait)
    herdr.call(r["session"], "agent", "rename", r["pane"], "--clear", timeout=15)
    log(r, "restart_name_cleared", f"name {r['agent']} taken off this pane's ended agent")
    return once()


def own_ended_holder(r, detail):
    """True when `agent start` was refused because the name is held by exactly one record, and that record is
    this pane's, on the pane's current terminal, not working (status Done or Idle), with no claude process in the pane."""
    if '"agent_name_taken"' not in detail:
        return False
    if detail.count("terminal_id=") != 1:
        return False
    found = re.search(r"terminal_id=(\S+) pane_id=(\S+)\b.*?status=(\w+)", detail)
    if not found:
        return False
    term, pane, status = found.groups()
    if pane != r["pane"] or status.lower() not in compact.IDLE or claude_process(r["session"], r["pane"]):
        return False
    try:
        info = herdr.call(r["session"], "pane", "get", r["pane"], timeout=15)
    except herdr.HerdrError:
        return False
    pane_info = info.get("result", {}).get("pane") if isinstance(info, dict) else None
    return isinstance(pane_info, dict) and pane_info.get("terminal_id") == term


def crons_file(r):
    """Where a cron list too long for a prompt is written."""
    return compact.log_path().with_name(f"restart-{r['agent']}-crons.json")


def check_crons(cfg, r, expected, rx, sent):
    """The agent's CronList after RESUMED against `expected` (crons.verify; the missing ones named once more). A
    word for the report: "unknown (...)", "0/0", "3/3", or "missing 1 of 3" (logged, with an alarm)."""
    if expected is None:
        return "unknown (no CronList before /exit)"
    if not expected:
        return "0/0"
    path = crons.found(r["cdir"], rx, sent - 5)
    if not path:
        log(r, "restart_crons", f"conversation with RESUMED not found in {r['cdir']}: session crons not checked")
        return "unknown (conversation not found)"

    def send(name, missing):
        text = i18n.message("crons.missing", cfg.ui["language"]).replace("{crons}", crons.render(missing, crons_file(r)))
        try:
            herdr.prompt(r["session"], r["agent"], text, timeout=15)
        except herdr.HerdrError as err:
            log(r, "restart_crons", f"missing crons not named: {err}")
            return False
        log(r, "restart_crons_resend", f"{len(missing)} session cron(s) missing; named once more")
        return True
    jobs = crons.verify({r["agent"]: {"cdir": r["cdir"], "path": path, "expected": expected, "since": sent - 5}},
                        send)[r["agent"]]
    lost, score = crons.missing(expected, jobs or []), crons.score(expected, jobs)
    if not lost:
        log(r, "restart_crons_ok", f"{len(expected)} session cron(s) back")
        return score
    what = "; ".join(f"{j['cron']} {' '.join(j['prompt'].split())[:60]!r}" for j in lost)
    log(r, "restart_crons_missing", f"{len(lost)} of {len(expected)} session cron(s) missing: {what}")
    compact.alarm(r["session"], f"hk restart {r['agent']}: {len(lost)} session cron(s) missing after the resume: {what}")
    return f"missing {len(lost)} of {len(expected)}"
