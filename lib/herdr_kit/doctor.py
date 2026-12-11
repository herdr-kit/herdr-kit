# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`herdr-kit doctor`: check the installation, say what each component unlocks and how to fix it.

Every check ends in one of four states:

    ✓ ok         present and working
    - optional   not set up; herdr-kit works without it (the line says what it would unlock)
    ! warning    set up or wanted, but degraded (e.g. no git: `hk update` and release installs stop working)
    ✗ problem    a required part is missing: the core (level P1, Herdr workspaces) does not work

Exit code: 1 when any check is a problem (✗), else 0. Warnings and optional components never fail.

Levels (cumulative; P4 and P5 are only hinted at, they cannot be detected yet):
    P0 preview            Python 3.11+, doctor runs
    P1 workspaces         Herdr, valid config, the herdr-kit Herdr plugin linked
    P2 solo with compact  [compact] enabled and its background service running
    P3 context records    a writer puts records into [context] state_dir (docs/context-records.md)
    P4 team               shared team config (not detectable yet)
    P5 operator / HQ      HQ workspace and operator rules (signals only)
"""
import contextlib
import json
import os
import platform
import plistlib
import re
import shutil
import string
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

from . import agentcatalog, config as config_mod, herdr, keybindings, pools as pools_mod, providers, setup, update
from .reconcile import ROOT

MIN_HERDR = (0, 9, 3)
OK, OPTIONAL, WARN, FAIL = "✓", "-", "!", "✗"
STATE_NAMES = {OK: "ok", OPTIONAL: "optional", WARN: "warn", FAIL: "fail"}
LEVELS = {"P0": "preview", "P1": "workspaces", "P2": "solo with compact", "P3": "context records",
          "P4": "team", "P5": "operator / HQ"}
UNLOCKS = {
    "python": "herdr-kit itself",
    "herdr": "workspaces, sessions and agents (P1)",
    "config": "your sessions and projects (P1)",
    "herdr_plugin": "events, start prompts, shortcuts and CI status inside Herdr (P1)",
    "git": "hk update, auto-update and hk compact install --release",
    "hk_command": "`hk` in shells that did not read the rc file, such as an agent's",
    "git_checkout": "hk update, auto-update and hk compact install --release",
    "compact": "automatic /compact and /clear of long agent sessions (P2)",
    "context_records": "context size and prompt-cache state per agent (hk context); the compact daemon sizes"
                       " agents from them (P3)",
    "hq": "a coordinator workspace with the Context tab (P5)",
    "gh": "CI status of each workspace in the sidebar",
    "notifier": "clickable desktop notifications",
    "project_files": "a project's own tabs, agents and start prompts from its .herdr/ folder",
    "input_guard": "prompts that wait while you are typing in the agent's input box",
}
RECORDS_FIX = ("have a context-records writer write into [context] state_dir (format: docs/context-records.md in "
               "the herdr-kit folder), for example context-steward-plugin in Claude Code: "
               "/plugin install context-steward-plugin@<marketplace>; then restart the agents")
RECORDS_DAYS = 7


def git_checkout():
    return (ROOT / ".git").exists()


def session_records(state_dir, sessions, now=None):
    """{configured session name: records written in the last RECORDS_DAYS days that name it in `herdr`}."""
    counts = {s: 0 for s in sessions}
    since = (now or time.time()) - RECORDS_DAYS * 86400
    for path in Path(state_dir).glob("*.json"):
        try:
            if path.stat().st_mtime < since:
                continue
            rec = json.loads(path.read_text())
        except (OSError, ValueError):
            continue
        h = rec.get("herdr") if isinstance(rec, dict) else None
        if isinstance(h, dict) and h.get("session") in counts:
            counts[h["session"]] += 1
    return counts


def level(by_id, cfg):
    """(level id, what the next level still needs, higher-level components already present, P5 signals)."""
    def ok(*ids):
        return all(by_id.get(i, {}).get("state") == "ok" for i in ids)
    steps = [("P1", ("python", "herdr", "config", "herdr_plugin")), ("P2", ("compact",)), ("P3", ("context_records",))]
    reached, missing, stop = "P0", [], len(steps)
    for n, (lvl, ids) in enumerate(steps):
        if not ok(*ids):
            missing, stop = [(lvl, i) for i in ids if not ok(i)], n
            break
        reached = lvl
    ahead = [i for _, ids in steps[stop + 1:] for i in ids if ok(i)]
    signals = []
    if cfg is not None:
        if cfg.feature("hq"):
            signals.append("HQ workspace configured")
        rules = [cfg.compact] + [r for r in cfg.compact.get("rules", []) if isinstance(r, dict)]
        if cfg.compact.get("restart_precheck_required") or any(r.get("restart_precheck") for r in rules):
            signals.append("operator rules (restart prechecks) configured")
    return reached, missing, ahead, signals


def pools_of(cfg, sessions=(), profiles=(), projects=(), dirs=()):
    """The pools a doctor row names, for `check(..., pools=)`: the pools of the sessions, of the profiles, of the projects
    (those of the sessions that run them; none when no session does: unknown), and of the Claude config folders `dirs` (a
    folder some session uses; unknown when none does). An unknown pool is None, which no agent sees."""
    out = [pools_mod.pool_of(cfg, s) for s in sessions]
    out += [cfg.profile(n).pool if cfg.profile(n) else None for n in profiles]
    for name in projects:
        proj = next((p for p in cfg.projects if p.name == name), None)
        out += (pools_mod.project_pools(cfg, proj) if proj else []) or [None]
    for d in dirs:
        want = os.path.expanduser(d)
        out += [pools_mod.pool_of(cfg, s.name) for s in cfg.sessions
                if os.path.expanduser(s.env.get("CLAUDE_CONFIG_DIR") or "~/.claude") == want] or [None]
    return list(dict.fromkeys(out))


def agent_pools(cfg, name):
    """The pools of the projects that declare an agent called `name` (any case); [None] when none does."""
    out = []
    for proj in cfg.projects:
        shown = {d.lower() for _, d in config_mod.pane_agents(proj, max(proj.pane_count, len(proj.agents)))}
        if name.lower() in shown or name.lower() in {a.lower() for a in proj.agents}:
            out += pools_mod.project_pools(cfg, proj) or ([proj.coordinates] if proj.coordinates else [])
    return list(dict.fromkeys(out)) or [None]


def in_view(check, pools):
    """True when the caller of `check` sees every pool of `pools` (always, for a check that hides nothing): the rows that
    build one line out of several things (agents, pools) leave out those the caller does not see."""
    seen = getattr(check, "sees", None)
    return seen is None or all(seen(p) for p in pools)


def errors_in_view(cfg, errors, sees):
    """The config errors a caller may read: those that name no project, session, profile, watch or pool of a pool it does
    not see (whole names, matched as words; an error that names nothing stays). The match is by name only: a pool,
    project or session called like a word of the message (a pool called `default`) hides every error that contains that
    word, so an error of the caller's own pool can be hidden too (over-hiding, never a leak)."""
    owned = {}
    for p in cfg.projects:
        if not p.builtin:
            owned.setdefault(p.name, []).extend(pools_of(cfg, projects=[p.name]))
    for s in cfg.sessions:
        owned.setdefault(s.name, []).append(pools_mod.pool_of(cfg, s.name))
    for pr in cfg.profiles:
        owned.setdefault(pr.name, []).append(pr.pool)
    for w in cfg.watches:
        owned.setdefault(w.name, []).append(pools_mod.pool_of(cfg, w.agent.partition("/")[0]))
    for q in cfg.pools:
        owned.setdefault(q.name, []).append(q.name)
    foreign = [n for n, ps in owned.items() if n and not all(sees(p) for p in ps)]
    return [e for e in errors
            if not any(re.search(rf"(?<![\w-]){re.escape(n)}(?![\w-])", e) for n in foreign)]


def rules_repo_pools(cfg, repo):
    """The pools whose sessions run a project in the rules repository `repo` (the computation of `hk rules status`);
    [None] when none does (None: one pool, a row about the host)."""
    from .rules.config import repo_for
    if not pools_mod.multi(cfg):
        return None             # one pool: nothing is hidden, and no repository need be looked up
    out = [pools_mod.pool_of(cfg, s.name) for s in cfg.sessions for p in cfg.session_projects(s)
           if not p.builtin and (r := repo_for(cfg, p.path)) is not None and r.name == repo]
    return list(dict.fromkeys(out)) or [None]


def pooled(check, pools):
    """`check` with the pools of one source of rows fixed (for a module that does not know pools)."""
    def tagged(*args, **kw):
        return check(*args, **{"pools": pools, **kw})
    return tagged


def run(fix=False, as_json=False, who=None):
    """Print the report (or JSON with `as_json`); return 1 when the core is broken, else 0. `who` (a pools.Caller; None
    shows everything, as the daemon and the tests do) is the caller whose pool wall hides rows of another pool."""
    out = sys.stdout
    with contextlib.redirect_stdout(sys.stderr) if as_json else contextlib.nullcontext():
        report = collect(fix, None if as_json else out, who)
    if as_json:
        out.write(json.dumps(report, indent=2) + "\n")
    return report["exit_code"]


def collect(fix, out, who=None):
    """Run every check; print it to `out` and return the report. A row names the pools it speaks of (`pools=`; None: a
    row about the host). On a config with more than one pool, an agent (`who`) is shown a row only when it sees every
    pool the row names, because naming the other pool is the leak; the rows left out are counted in a last line and
    in the JSON, and still count in the problems, the level and the exit code (hiding is a view, not a fix)."""
    results, withheld = [], []
    cfg = view = None       # `view`: the config read without checking paths, to tell whose a config error is
    say = (lambda line="": print(line, file=out)) if out else (lambda line="": None)

    def walled():
        known = cfg or view
        return who is not None and who.kind != "human" and known is not None and pools_mod.multi(known)

    def sees(pool):
        return not walled() or (pool is not None and pools_mod.sees(cfg or view, who, pool))

    def check(state, what, hint="", id=None, unlocks=None, pools=None):
        unlocks = unlocks if unlocks is not None else UNLOCKS.get(id, "")
        row = {"id": id, "state": STATE_NAMES[state], "what": what, "unlocks": unlocks,
               "fix": hint if state != OK else ""}
        if pools is not None and not all(sees(p) for p in (pools or [None])):
            withheld.append(row)
            return
        results.append(row)
        lines = [f"  {state} {what}"]
        if state != OK and unlocks and state != FAIL:
            lines.append(f"      unlocks: {unlocks}")
        if hint and state != OK:
            lines.append(f"      → {hint}")
        say("\n".join(lines))
    check.sees = sees

    if update.is_managed():
        kind = "managed install, auto-update"
    elif (ROOT / "RELEASE").exists():
        kind = "release archive"
    else:
        kind = "development checkout"
    say(f"herdr-kit {update.version()} ({update.describe()}) at {ROOT} — {kind}")
    say("\nCore (needed for P1, workspaces)")
    check(OK if sys.version_info >= (3, 11) else FAIL, f"python {platform.python_version()}",
          "herdr-kit needs Python 3.11+ (brew install python / apt install python3.11 / mise use -g python@3.12)",
          id="python")
    v = herdr.version()
    if v is None:
        check(FAIL, "herdr not found", "curl -fsSL https://herdr.dev/install.sh | sh", id="herdr")
    else:
        check(OK if v >= MIN_HERDR else FAIL, f"herdr {'.'.join(map(str, v))}",
              f"herdr-kit needs Herdr {'.'.join(map(str, MIN_HERDR))}+: herdr update", id="herdr")

    try:
        cfg = config_mod.load()
        check(OK, f"config {config_mod.config_path()}" + ("" if cfg.exists else " (not created yet: defaults)"),
              id="config")
        if not cfg.exists:
            check(WARN, "no config file", "herdr-kit init", id="config_file", unlocks="")
        from .projectfiles import WARNING_PREFIX
        for w in cfg.warnings:
            if not w.startswith((WARNING_PREFIX, config_mod.LANGUAGE_WARNING)):   # project files: under project_checks
                check(WARN, w, "hk config migrate --dry-run", id="config_layers", unlocks="")
        lang = cfg.ui["language"]
        gaps = [w for w in cfg.warnings if w.startswith(config_mod.LANGUAGE_WARNING)]
        check(WARN if gaps else OK, gaps[0] if gaps else f"language {lang}: agent prompts from locales/{lang}.toml",
              f"add the missing messages to lib/herdr_kit/locales/{lang}.toml (docs/i18n.md)", id="language",
              unlocks="")
    except config_mod.ConfigError as e:
        errors, shown_path = e.errors, f" {e.path}"
        if who is not None and who.kind != "human" and not config_mod.lone_default_pool():
            try:
                view = config_mod.load(check_paths=False)
            except Exception:       # noqa: BLE001 - nothing says whose an error is: show none of them
                shown_path = ""     # the path of an included file could name a profile of another pool
                n = len(errors)
                errors = [f"the config cannot be read ({n} error{'s' if n != 1 else ''}); the details are not shown to a "
                          "pane inside a pool, run hk doctor in a plain terminal"]
            else:
                if walled():
                    shown_path = ""     # as above; behind no wall (one pool) the path is shown, as in 0.62.1
                    kept = errors_in_view(view, errors, sees)
                    errors = kept + ([pools_mod.hidden_line(len(errors) - len(kept), "config error")]
                                     if len(kept) < len(errors) else [])
        check(FAIL, f"config{shown_path}", "\n        ".join(errors), id="config")
        cfg = None

    if v is not None:
        if cfg is not None and cfg.feature("input_guard") is False:
            check(OPTIONAL, "input box not checked ([features] input_guard = false)", id="input_guard")
        elif herdr.reads_ansi():
            check(OK, "input box checked before every prompt", id="input_guard")
        else:
            check(WARN, "herdr cannot read a pane with its colours: prompts are typed without looking at the input box",
                  "herdr update", id="input_guard")
        want, why = setup.plugin_target()
        st = setup.plugin_status()
        if st != "linked" and fix:
            setup.ensure_plugin_linked()
            st = setup.plugin_status()
        check(OK if st == "linked" else FAIL,
              f"Herdr plugin herdr-kit: {st}" + (f" to {want} ({why})" if st == "linked" else
                                                 f"; expected {want} ({why})"),
              "herdr-kit doctor --fix", id="herdr_plugin")
    if cfg and cfg.feature("keybindings"):
        if not keybindings.present() and fix:
            keybindings.install(cfg)
        check(OK if keybindings.present() else WARN, f"shortcuts block in {keybindings.herdr_config_path()}",
              "herdr-kit doctor --fix", id="keybindings")
    rc, _ = setup.rc_file()
    unwritten = None
    if fix and not setup.rc_installed():
        try:
            setup.install_rc()
        except OSError as e:
            unwritten = e
    stale = setup.rc_stale()
    if unwritten is not None:
        check(WARN, f"shell hook in {rc}: could not write it ({unwritten})",
              "make the file writable, then herdr-kit doctor --fix", id="shell_hook")
    elif stale is not None:
        # Not repointed by --fix: running doctor from a second copy must not move a person's `hk` there.
        check(WARN, f"shell hook in {rc} points at {configfile_tilde(stale)}, not at this herdr-kit",
              "herdr-kit init  (it asks before it points the hook here)", id="shell_hook")
    else:
        check(OK if setup.rc_installed() else WARN, f"shell hook in {rc}", "herdr-kit doctor --fix  (or re-run install.sh)",
              id="shell_hook")
    if cfg is None or cfg.shell.get("short_alias", True):
        state, found = setup.hk_command_state()
        if state in ("missing", "stale") and fix:
            with contextlib.suppress(OSError):
                setup.link_hk_command()
            state, found = setup.hk_command_state()
        if state == "ours":
            check(OK, f"`hk` command: {found}", id="hk_command")
        elif state == "other":
            check(WARN, f"`hk` on PATH is another program: {found}; `hk` is herdr-kit only in a shell that read the rc "
                  "file", "set [shell] short_alias = false and use herdr-kit, or rename one of the two", id="hk_command")
        elif state == "stale":
            check(WARN, f"`hk` command {found} runs another copy of herdr-kit: {os.readlink(found)}",
                  setup.hk_link_hint(), id="hk_command")
        else:
            check(WARN, "no `hk` command: `hk` works only in a shell that read the rc file (not always in an agent's "
                  "shell)", setup.hk_link_hint(),
                  id="hk_command")

    if cfg:
        kinds = sorted(({p.agent for p in cfg.projects} | {cfg.agent}) - {"none"})
        for k in kinds:
            check(OK if shutil.which(k) else WARN, f"agent `{k}` on PATH", f"install {k} or set agent = \"none\"",
                  id=f"agent:{k}")
        if v is not None:
            for kind, env in setup.integration_targets(cfg):
                if not shutil.which(kind):
                    continue
                state = setup.integration_state(kind, env)
                var = setup.HOME_VARS.get(kind)
                where = f" ({env[var]})" if var and env.get(var) else ""
                if state not in (None, "current") and fix:
                    setup.install_integration(kind, env)
                    state = setup.integration_state(kind, env)
                check(OK if state in (None, "current") else WARN, f"Herdr {kind} integration{where}: {state or 'n/a'}",
                      f"{var + '=' + env[var] + ' ' if where else ''}"
                      f"herdr integration install {kind}",
                      id=f"integration:{kind}:{env[var]}" if where else f"integration:{kind}",     # one id per home
                      pools=list(dict.fromkeys(pools_mod.pool_of(cfg, s.name) for s in cfg.sessions
                                               if (s.env.get(var) or None) == (env.get(var) or None)))
                      if var else None)
        from . import plugins
        if cfg.plugins:
            if fix:
                plugins.sync(cfg)
            inst = plugins.installed()
            for item in plugins.wanted(cfg):
                st, detail = plugins.state(item, inst)
                hint = {"missing": f"hk plugins sync  (installs {item.get('source', '')})",
                        "outdated": "hk plugins sync",
                        "needs-tool": f"install {detail} (e.g. brew install {detail})"}.get(st, "")
                check(OK if st in ("ok", "local") else WARN,
                      f"add-on {item['id']}: {st}{' ' + detail if detail and st != 'needs-tool' else ''}", hint,
                      id=f"addon:{item['id']}")
        project_checks(cfg, check)
        for port, users in config_mod.port_clashes(cfg).items():
            check(WARN, f"port {port} is declared by {', '.join(users)}",
                  "only one of them can run at a time; give one of the projects another port", id=f"port:{port}",
                  pools=pools_of(cfg, projects=users))
        if v is not None:
            for sname, proj, cwd in config_mod.moved_workspaces(cfg, herdr.saved_workspaces()):
                check(WARN, f"{sname}: workspace {proj} is still in {cwd}",
                      f"close it in Herdr (its agent's conversation stays in that folder), then hk up {sname}",
                      id=f"moved:{sname}:{proj}", pools=pools_of(cfg, sessions=[sname]))
            for name, where in agents_in_two_sessions(cfg).items():
                check(WARN, f"agent {name} is live in {', '.join(where)}",
                      "both write one compact state file (named after the agent); stop it in one of them "
                      "(hk handoff moves every agent of a session; hk migrate moves chosen agents)", id=f"agent_twice:{name}", unlocks="",
                      pools=pools_of(cfg, sessions=where))
        for sname, agent, legacy, current in newer_legacy_state(cfg):
            check(WARN, f"compact state of {agent} in {sname}: {legacy} is newer than {current}",
                  "the earlier name wins {state_file_latest}, so the agent resumes from it: rename it to "
                  f"{current} if it holds the current state, else remove it", id=f"state_legacy:{sname}/{agent}",
                  unlocks="", pools=pools_of(cfg, sessions=[sname]))

    say("\nComponents (optional; each unlocks more)")
    if shutil.which("git"):
        check(OK, "git", id="git")
    else:
        check(WARN, "git not found", "install git (brew install git / apt install git)", id="git")
    if git_checkout():
        check(OK, f"git checkout {ROOT}", id="git_checkout")
    else:
        check(WARN, f"{ROOT} is not a git checkout",
              "reinstall with install.sh (it clones herdr-kit with git), or update by installing a newer release "
              "archive (docs/reference/install.md: Install from a release archive)", id="git_checkout")
    mise_checks(check)
    agentcatalog.doctor_check(check)
    from . import reviewscope
    reviewscope.doctor_check(check)
    from . import inbox
    inbox.doctor_check(check, cfg)

    if cfg:
        compact_checks(cfg, fix, check)
        switch_checks(cfg, check)
        placement_checks(cfg, check)
        migrate_checks(cfg, check)
        provider_checks(cfg, check)
        pools_checks(cfg, check)
        records_checks(cfg, check)
        from . import spawnpolicy, usage
        for d in sorted({os.path.expanduser(d) for d in usage.profiles(cfg).values()}):
            spawnpolicy.doctor_check(cfg.spawn_policy, [d], pooled(check, pools_of(cfg, dirs=[d])))
        from . import idlewatch, priorities, watch
        priorities.doctor_check(cfg, check)
        watch.doctor_check(cfg, check)
        idlewatch.doctor_check(cfg, check)
        from . import repohygiene
        repohygiene.doctor_check(cfg, check)
        from . import cronwarn
        cronwarn.doctor_check(cfg, check)
        disk_check(cfg, check)
        from . import lanes
        lanes.doctor_check(cfg, check)
        lanes.lock_doctor_check(cfg, check)
        try:
            from .rules import daemon as rules_daemon
            rules_daemon.doctor_check(cfg, check)
        except Exception as err:    # noqa: BLE001 - doctor goes on with its other checks
            check(WARN, f"rules: check failed ({err})", "hk rules status", id="rules_tree")
        if cfg.feature("hq"):
            more = [p for p in cfg.hq_projects() if p.name != "hq" and sees(p.coordinates)]
            check(OK, f"HQ workspace ({cfg.hq_dir})" + "".join(f"; {p.name} ({p.path})" for p in more), id="hq")
        else:
            check(OPTIONAL, "HQ workspace: off", "hk config: set hq = true under [features], then hk up", id="hq")
        sync_checks(cfg, check)
        ci = cfg.feature("ci_status")
        if shutil.which("gh"):
            check(OK, "gh (GitHub CLI) for CI status", id="gh")
        elif ci is True:
            check(WARN, "gh (GitHub CLI) for CI status", "brew install gh && gh auth login", id="gh")
        else:
            check(OPTIONAL, "gh (GitHub CLI) not found" + ("" if ci else " (ci_status = false)"),
                  "brew install gh && gh auth login", id="gh")
        tool = {"Darwin": ("terminal-notifier", "brew install terminal-notifier"),
                "Linux": ("notify-send", "install libnotify-bin (Debian/Ubuntu) or libnotify")}.get(platform.system())
        if tool:
            name, hint = tool
            if shutil.which(name):
                check(OK, f"{name} for notifications", id="notifier")
            else:
                check(WARN if cfg.feature("notifications") else OPTIONAL, f"{name} for notifications", hint,
                      id="notifier")

    update_line = update.update(check_only=True) if update.is_managed() and shutil.which("git") else None
    if update_line:
        say("  " + update_line)

    everything = results + withheld            # the level, the counts and the exit code use every row
    by_id = {r["id"]: r for r in everything if r["id"]}
    reached, missing, ahead, signals = level(by_id, cfg)
    say(f"\nLevel: {reached} {LEVELS[reached]}")
    if missing:
        nxt = missing[0][0]
        need = "; ".join(f"{by_id[i]['what']}" + (f" → {by_id[i]['fix']}" if by_id[i]["fix"] else "")
                         for _, i in missing if i in by_id)
        say(f"  next: {nxt} {LEVELS[nxt]} needs: {need or 'see above'}")
    if ahead:
        say(f"  also present: {', '.join(by_id[i]['what'] for i in ahead)}")
    say("  P4 team: not detectable yet")
    say(f"  P5 signals: {', '.join(signals) if signals else 'none'}")

    bad = sum(r["state"] == "fail" for r in everything)
    warns = sum(r["state"] == "warn" for r in everything)
    opts = sum(r["state"] == "optional" for r in everything)
    summary = "all good" if not bad and not warns else f"{bad} problem(s), {warns} warning(s)"
    say(f"\n{summary}" + (f"; {opts} optional component(s) not set up" if opts else ""))
    if withheld:
        say(pools_mod.hidden_line(len(withheld), "doctor row"))
    return {"version": update.version(), "describe": update.describe(), "root": str(ROOT),
            "managed": update.is_managed(), "checks": results, "update": update_line,
            "level": {"id": reached, "name": LEVELS[reached],
                      "next": {"id": missing[0][0], "name": LEVELS[missing[0][0]], "needs": [i for _, i in missing]}
                      if missing else None,
                      "also_present": ahead, "p5_signals": signals},
            "problems": bad, "warnings": warns, "optional": opts, "exit_code": 1 if bad else 0,
            **({"hidden": len(withheld)} if withheld else {})}


def agents_in_two_sessions(cfg):
    """{agent name: [sessions]} for names live in more than one running configured session whose compact state
    file is the same: a `[[compact.rule]]` that gives each session its own state_file leaves nothing to stop."""
    from . import compact
    running = herdr.sessions()
    where = {}
    for s in cfg.sessions:
        if running.get(s.name, {}).get("running"):
            for ag in herdr.result(s.name, "agent", "list", check=False).get("agents", []):
                if ag.get("name"):
                    values = {"agent": ag["name"], "session": s.name, "project": "", "id": ""}
                    state, _ = compact.state_paths(compact.rule_for(cfg.compact, s.name, ag["name"]), values,
                                                   compact.pool_for(cfg, s.name))
                    where.setdefault((ag["name"], state), []).append(s.name)
    return {n: ss for (n, _), ss in sorted(where.items()) if len(ss) > 1}


def newer_legacy_state(cfg):
    """[(session, agent, legacy path, current path)] for agents on the default state file whose earlier
    `{session}-{agent}.md` (before 0.10.0) is newer than `{agent}.md`: compact.state_paths would pick the old name."""
    import glob
    from . import compact
    out = []
    for s in cfg.sessions:
        if compact.pool_for(cfg, s.name) != config_mod.DEFAULT_POOL:
            continue            # a pool's own tree never had the pre-0.10.0 names
        named = config_mod.expand(compact.fill(compact.LEGACY_STATE, {"session": s.name, "agent": "{agent}"}))
        prefix, suffix = named.split("{agent}", 1)
        for legacy in sorted(glob.glob(glob.escape(prefix) + "*" + glob.escape(suffix))):
            agent = legacy[len(prefix):len(legacy) - len(suffix)]
            if not agent or compact.rule_for(cfg.compact, s.name, agent)["state_file"]:
                continue
            current = config_mod.expand(compact.fill(compact.DEFAULT_STATE, {"session": s.name, "agent": agent}))
            try:
                if os.stat(legacy).st_mtime > os.stat(current).st_mtime:
                    out.append((s.name, agent, legacy, current))
            except OSError:
                continue            # no {agent}.md: the legacy file is the only state, nothing to choose between
    return out


MISE_FILES = (".mise.toml", "mise.toml", ".mise.local.toml")


def disk_check(cfg, check):
    """WARN when the home disk has less free space than `[doctor] min_free_gib` (0: no check)."""
    limit = cfg.doctor["min_free_gib"]
    if not limit:
        return
    try:
        free = shutil.disk_usage(Path.home()).free / 2**30
    except OSError as err:
        check(WARN, f"disk: free space unknown ({err})", "", id="disk", unlocks="")
        return
    if free < limit:
        check(WARN, f"disk: {free:.1f} GiB free, below {limit} GiB",
              "free space (docker volume prune, docker builder prune, old worktrees), or lower [doctor] min_free_gib",
              id="disk", unlocks="")
    else:
        check(OK, f"disk: {free:.1f} GiB free", id="disk")


def mise_dirs():
    """herdr-kit folders that may hold a mise config: this install and the current release the daemon runs from."""
    out = []
    for d in (ROOT, config_mod.data_dir() / "releases" / "current"):
        try:
            d = Path(d).resolve()
        except OSError:
            continue
        if d not in out and any((d / f).is_file() for f in MISE_FILES):
            out.append(d)
    return out


def mise_untrusted(directory):
    """Config files of `directory` that `mise trust --show` reports as not trusted ([] when mise is absent or fails).
    Read-only: herdr-kit never runs `mise trust` itself."""
    mise = shutil.which("mise")
    if not mise:
        return []
    try:
        p = subprocess.run([mise, "trust", "--show"], cwd=directory, capture_output=True, text=True, timeout=10,
                           env={**os.environ, "MISE_QUIET": "0"})
    except (OSError, subprocess.SubprocessError):
        return []
    bad = []
    for line in (p.stdout + p.stderr).splitlines():
        path, sep, state = line.strip().rpartition(": ")
        if not sep or state.strip() == "trusted":
            continue
        try:
            same = Path(os.path.expanduser(path)).resolve() == Path(directory).resolve()
        except OSError:
            same = False
        if same:
            bad.append(f"{path}: {state.strip()}")
    return bad


def mise_checks(check):
    for d in mise_dirs():
        bad = mise_untrusted(d)
        if bad:
            check(WARN, f"mise config in {d} not trusted ({'; '.join(bad)}): mise skips its [env] and tools there",
                  f"the owner reviews {d}/.mise.toml and runs `mise trust` in {d} (herdr-kit never trusts it)",
                  id="mise_trust", unlocks="")


def compact_checks(cfg, fix, check):
    from . import compact
    system = platform.system()
    if not cfg.compact["enabled"]:
        check(OPTIONAL, "compact: off ([compact] enabled = false)",
              "hk config: set enabled = true under [compact] (starts in dry_run), then hk compact install", id="compact")
        return
    focus_idle_check(cfg, check)
    manager = compact.service_supported()
    if not manager:
        check(WARN, f"compact service: not supported yet on {system}"
              + (" without systemd --user" if system == "Linux" else ""),
              "run `hk compact run` in a terminal that stays open", id="compact")
        return
    st = compact.service_state()
    if st != "running" and fix:
        compact.install()
        st = compact.service_state()
    check(OK if st == "running" else WARN, f"compact service ({manager}): {st}", "herdr-kit compact install",
          id="compact")
    labels = compact.daemon_labels() if system == "Darwin" else []
    if len(labels) > 1:
        states = ", ".join(f"{label} {compact.label_state(label)}" for label in labels)
        check(WARN, f"compact service: two daemons installed ({states}); only one can run (the daemon lock)",
              f"hk compact install (or install --release <tag>): keeps {compact.LABEL} and removes the others,"
              " with a backup of each plist", id="compact_labels", unlocks="")
    elif labels and labels[0] != compact.LABEL:
        check(WARN, f"compact service: installed under an earlier label ({labels[0]})",
              f"hk compact install (or install --release <tag>) moves it to {compact.LABEL}", id="compact_labels",
              unlocks="")
    problem = compact.watchdog_problem(cfg)
    check(WARN if problem else OK, f"compact daemon: {problem or 'ticking and acting'}",
          "hk compact log; ~/.cache/herdr-kit/logs/compact.log; hk config (fix the error)", id="compact_daemon",
          unlocks="")
    server_priority_checks(cfg, check)
    model_checks(cfg, check)


def model_checks(cfg, check):
    """A claude agent the config leaves without a model takes the profile default at every start; one row naming them.
    The running processes are the model guard's job (`hk models`)."""
    from . import modelguard
    loose = [n for n in modelguard.unpinned(cfg) if in_view(check, pools_of(cfg, projects=[n.split("/")[0]]))]
    check(WARN if loose else OK,
          f"model: {len(loose)} claude agent(s) without a configured model ({', '.join(loose[:6])}"
          f"{'…' if len(loose) > 6 else ''}); they take the profile default" if loose
          else "model: every claude agent has a configured model",
          "set model in [defaults] or on the project (opus, sonnet, haiku or fable; fable only on purpose)",
          id="models", unlocks="")


def server_priority_checks(cfg, check):
    """A Herdr server in the launchd background role lags every pane in it: one row per running session (a WARN
    when its PRI cannot be read), and one for a daemon plist that would start servers in that role. Reports only,
    never alarms."""
    from . import compact
    if platform.system() != "Darwin":
        return
    try:
        kind = plistlib.loads(compact.plist_path().read_bytes()).get("ProcessType", "")
    except Exception:                   # noqa: BLE001 - missing or damaged: the compact row covers the service
        kind = None
    if kind is not None:
        check(OK if kind == "Interactive" else WARN, f"compact daemon plist: ProcessType {kind or '(none)'}",
              "hk compact install --release <tag>", id="compact_plist", unlocks="")
    for name, running in sorted((herdr.session_states() or {}).items()):
        if not running:
            continue
        found = herdr.server_priority(name, socket=herdr.session_socket(name))
        where = pools_of(cfg, sessions=[name])
        if not found:
            check(WARN, f"Herdr server {name}: PRI not read",
                  f"no process '{' '.join(['herdr', *herdr.session_args(name), 'server'])}' matched; "
                  "see ps -axo pid,pri,args | grep herdr",
                  id="server_priority", unlocks="", pools=where)
            continue
        low = found[1] <= herdr.SERVER_LOW_PRI
        check(WARN if low else OK, f"Herdr server {name}: PRI {found[1]}",
              compact.LOW_SERVER_TEXT.format(s=name, n=found[1]), id="server_priority", unlocks="", pools=where)


def switch_checks(cfg, check):
    """[switch] (hk switch): nothing while off; else its mode and override, the daemon that runs it, and a usage
    figure that stopped for a running session's profile (the status line wrapper, bin/hk-statusline)."""
    from . import switch, usage
    conf = cfg.switch
    if not conf["enabled"]:
        return
    used = [pool for pool in switch.active_pools(cfg) if in_view(check, [pool])]    # an agent reads its own pools only
    overs = [(pool, (switch.load_state(pool).get("override") or {}).get("target")) for pool in used]
    over = ", ".join(f"{t}" if len(used) == 1 else f"{t} ({pool})" for pool, t in overs if t)
    check(OK, f"switch: on, mode {conf['mode']}" + (f", next target {over}" if over else ""), id="switch")
    if not cfg.compact["enabled"]:
        check(WARN, "switch: on, but the compact daemon that runs it is off ([compact] enabled = false)",
              "turn [compact] on and hk compact install, or set [switch] enabled = false", id="switch_daemon",
              unlocks="")
    profiles = {p for _, p in switch.sessions_of(cfg)}
    if len(profiles) < 2:
        check(WARN, "switch: only one Claude profile in the config, nothing to switch to",
              "give sessions their own CLAUDE_CONFIG_DIR, or set [switch] enabled = false", id="switch_profiles",
              unlocks="")
    now = time.time()
    try:
        running = switch.running_sessions(cfg)
    except Exception:       # no Herdr: nothing runs
        running = {}
    for name, prof in switch.sessions_of(cfg):
        snap = usage.read(prof)
        if running.get(name) and (not snap or now - snap.get("at", 0) > 3600):
            age = f"{int((now - snap['at']) // 3600)} h old" if snap else "missing"
            check(WARN, f"switch: the usage figure of {prof} (session {name} runs) is {age}",
                  "make bin/hk-statusline the statusLine command (hk usage); without it the limit is not seen",
                  id="switch_usage", unlocks="", pools=pools_of(cfg, sessions=[name]))


def placement_checks(cfg, check):
    """[placement] (the placement design): two warnings, read only, nothing at all with
    `mode = "off"`. `placement_no_usage`: a pool with two profiles that have a session on this host and not one weekly
    figure among them (placement then takes what `hk start` takes today). `placement_pool_ambiguous`: a project whose
    allowed sessions span pools and that names no `project.pool`, so an automatic placement of it is refused. Each row
    names the pools it speaks of, so an agent sees only its own pool's rows."""
    from . import placement, pools as pools_mod
    if cfg.placement["mode"] == "off":
        return
    for pool in cfg.pools:
        profiles = [p for p in cfg.profiles if p.pool == pool.name and p.has_claude        # a Codex-only profile has no Claude figure
                    and any(s.profile == p.name for s in cfg.sessions)]
        if len(profiles) >= 2 and not any(placement.has_figure(p) for p in profiles):
            check(WARN, f"placement: pool {pool.name} has {len(profiles)} profiles ({', '.join(p.name for p in profiles)}) "
                  "and no usage figure for any of them, so a new project starts where `hk start` starts it today",
                  "turn on measuring: put hk-statusline as the Claude status line or run hk usage --probe",
                  id="placement_no_usage", unlocks="", pools=[pool.name])
    for p in cfg.projects:
        if placement.placeable(cfg, p) and placement.project_pool(cfg, p)[1] == "pool_ambiguous":
            where = sorted({pools_mod.pool_of(cfg, s.name) for s in cfg.sessions if p.name in s.projects} - {None})
            check(WARN, f"placement: project {p.name} may run in sessions of pools {', '.join(where)} and names no pool, "
                  "so it is not placed automatically",
                  f'set pool = "<pool>" on the [[project]] {p.name} (project.pool), or list the sessions of one pool only',
                  id="placement_pool_ambiguous", unlocks="", pools=where)


def migrate_checks(cfg, check):
    """The moved-out ledger of `hk migrate` (the migration design), read only: nothing at
    all without a ledger file. `migrate_ledger_pending` (WARN): an agent that moved and runs nowhere. `migrate_held_back`
    (WARN): an agent a kept migration holds back (its process was still ending). `migrate_ledger_open` (optional): an entry
    over a day old whose agent runs in <to>, to settle. `migrate_ghost_pane` (WARN): a pane of <from> still shows the
    conversation of a moved agent, so restarting <from> would run it twice. `migrate_ledger_damaged` (WARN): a ledger that
    cannot be read (nothing starts in its session). Each row names the pools of <from> and <to>."""
    from . import handoff_progress, migrate
    try:
        found = migrate.ledger_rows(cfg, time.time())
        entries = [r for r in found if r["kind"] == "entry"]
        running = migrate.running_sessions() if entries else None
        for r in found:
            if r["kind"] == "error":
                check(WARN, r["error"] + f" (the moved-out ledger of {r['from']})",
                      f"hk migrate --undo {r['from']} --force (or --settle) sets the file aside as "
                      f"{Path(r['file']).name}.bak-<time>; then check hk status for an agent that runs twice",
                      id=f"migrate_ledger_damaged:{r['from']}", unlocks="", pools=pools_of(cfg, sessions=[r["from"]]))
        for r in entries:
            src, agent, to = r["from"], r["agent"], r["to"]
            tag, pools = f"{src}/{agent}", pools_of(cfg, sessions=[src, to])
            try:
                marker = handoff_progress.load(to)
                mine = bool(marker and handoff_progress.is_migrate(marker) and marker.get("from") == src)
                if mine and not handoff_progress.stale(marker):
                    continue                    # its run is still going: the entry is between the exit and the start
                age = migrate.age_text(r["age"])
                try:
                    entry = migrate_ledger_entry(src, agent) if r["where"] != "from" else None
                except KeyError:
                    continue                # the entry went meanwhile (a second `--undo`): nothing to say about it
                held = (marker.get("blocked") or {}).get(agent) if mine and isinstance(marker.get("blocked"), dict) else None
                if r["where"] != "from" and migrate.ghost(running, src, agent, entry):
                    check(WARN, f"{agent} moved {src} -> {to} but a pane of {src} still shows its conversation (agent_session)",
                          f"restarting {src} would start {agent} a second time: move it back first "
                          f"(hk migrate {to} {src} --agents {agent}), or hk migrate --undo {src} --agents {agent} if it "
                          "runs nowhere", id=f"migrate_ghost_pane:{tag}", unlocks="", pools=pools)
                if held is not None:
                    check(WARN, f"{agent} is held back in the migration {src} -> {to}: {held}",
                          f"hk handoff resume {to} once its process is gone, or hk migrate --undo {src} --agents {agent}",
                          id=f"migrate_held_back:{tag}", unlocks="", pools=pools)
                elif r["where"] == "nowhere":
                    check(WARN, f"{agent} {'moved' if r['state'] == 'moved' else 'was being moved'} {src} -> {to} {age} ago "
                          "and runs nowhere",
                          f"hk open {to} (its autostart or `hk start` starts it there), or hk migrate --undo {src} "
                          f"--agents {agent}", id=f"migrate_ledger_pending:{tag}", unlocks="", pools=pools)
                elif r["where"] == "to" and r["age"] > 86400:
                    check(OPTIONAL, f"{agent} moved {src} -> {to} {age} ago and runs in {to}",
                          f"hk migrate --settle {src} --agents {agent}", id=f"migrate_ledger_open:{tag}", unlocks="",
                          pools=pools)
            except Exception as err:        # noqa: BLE001 - one entry's failure leaves the other rows
                check(WARN, f"migrate: check of {tag} failed ({err})", "hk migrate status",
                      id=f"migrate_ledger_check:{tag}", unlocks="", pools=pools)
    except Exception as err:    # noqa: BLE001 - doctor goes on with its other checks
        check(WARN, f"migrate: check failed ({err})", "hk migrate status", id="migrate_ledger_check", unlocks="")


CREDENTIAL_KEY = re.compile(r"TOKEN|SECRET|PASSWORD|PASSWD|CREDENTIAL|APIKEY|_KEY$", re.I)
SHARED_NAMES = ("config.toml", "skills", "memories")    # what two accounts of one provider must not share across a wall
CREDENTIAL_FIX = ("log in inside the provider's own home with its login command, or use a secret mechanism that is not "
                  "the config (a secret manager, or the environment of the shell that starts hk); then remove the key "
                  "from the config")


def provider_checks(cfg, check):
    """Rows for the providers behind the agents (the providers design), all WARN and
    none on a config with no Codex or Gemini in it, except where a project's own kind is the cause. `provider_missing_home`:
    an agent of a kind its session's profile excludes with an explicit `providers` list. `provider_cli_missing`: a kind a
    profile lists or detects whose CLI is not on PATH (a kind a project runs has its `agent:<kind>` row). `provider_shared_home`:
    two profiles of different pools whose home of one kind, or its config.toml, skills or memories, are one real path
    (paths only, no file is read). `profile_env_credential`: an env key that looks like a credential, by name only.
    `model_unmapped`: an effort set for an agent whose provider has no flag for it. `provider_inert:*`: a kind
    `[compact] providers` lists that does nothing yet, and why (`provider_inert_checks`)."""
    for s in cfg.sessions:
        prof = cfg.profile(s.profile)
        for proj in cfg.session_projects(s):
            if proj.agent != "none" and prof is not None and not prof.accepts(proj.agent):
                check(WARN, f"{s.name}/{proj.name}: runs {proj.agent}, but profile {prof.name} lists providers "
                      f"[{', '.join(prof.providers)}], so {proj.agent} has no home there and `hk start` refuses it",
                      f'add "{proj.agent}" to its providers in [[profile]] {prof.name}',
                      id=f"provider_missing_home:{s.name}/{proj.name}", unlocks="", pools=pools_of(cfg, sessions=[s.name]))
    provider_inert_checks(cfg, check)
    if not providers.configured(cfg):
        return
    for proj in cfg.projects:
        if proj.agent == "none":
            continue
        for disp, (model, effort) in proj.models.items():
            if model and config_mod.passed_model(proj.agent, model) is None:
                check(WARN, f"{proj.name}/{config_mod.agent_name(disp)}: model {model!r} is a Claude model name, not "
                      f"passed to {proj.agent}",
                      (f"name a {proj.agent} model, or remove the model of this project (Claude names are not {proj.agent}'s)"
                       if "model" in providers.get(proj.agent).model_flags else
                       f"remove the model of this project: herdr-kit passes no model to {proj.agent} (use agent_args)"),
                      id=f"model_unmapped:{proj.name}/{config_mod.agent_name(disp)}:model", unlocks="", pools=pools_of(cfg, projects=[proj.name]))
            if effort and proj.agent in ("codex", "gemini") and "effort" not in providers.get(proj.agent).model_flags:
                check(WARN, f"{proj.name}/{config_mod.agent_name(disp)}: effort {effort!r} is set, but herdr-kit has no "
                      f"effort flag for {proj.agent}; it is not passed",
                      "remove the effort of this project (set the model only), or pass the provider's own setting in agent_args",
                      id=f"model_unmapped:{proj.name}/{config_mod.agent_name(disp)}", unlocks="", pools=pools_of(cfg, projects=[proj.name]))
    used = {p.agent for p in cfg.projects} | {cfg.agent}
    for kind in providers.OTHERS:
        names = [p.name for p in cfg.profiles if kind in p.kinds]
        if names and kind not in used and not shutil.which(kind):
            check(WARN, f"{kind} is listed by profile {', '.join(names)} but is not on PATH", f"install {kind}",
                  id=f"provider_cli_missing:{kind}", unlocks="", pools=pools_of(cfg, profiles=names))
    for a, b, kind, real in provider_shared_homes(cfg):
        check(WARN, f"profiles {a} and {b} (different pools) share one {kind} home: {real}",
              f"give each profile its own {providers.get(kind).home_var} (a folder per account), or move them into one pool",
              id=f"provider_shared_home:{a}:{b}:{kind}", unlocks="", pools=pools_of(cfg, profiles=[a, b]))
    homes = {providers.get(k).home_var for k in providers.KINDS}
    for where, pool_names, env in ([(f"profile {p.name}", pools_of(cfg, profiles=[p.name]), p.env) for p in cfg.profiles]
                                   + [(f"session {s.name}", pools_of(cfg, sessions=[s.name]), own_env(cfg, s)) for s in cfg.sessions]):
        for key in sorted(k for k in env if k not in homes and CREDENTIAL_KEY.search(k)):
            check(WARN, f"{where}: env {key} looks like a credential (its value is never shown)", CREDENTIAL_FIX,
                  id=f"profile_env_credential:{where.replace(' ', '.')}:{key}", unlocks="", pools=pool_names)


INERT_CAPS = ("compact", "statefile", "resume")      # what a listed provider is expected to do beyond running
INERT_FIX = "remove {kind} from [compact] providers, or update herdr-kit once the measurement exists"


def provider_inert_checks(cfg, check):
    """`provider_inert:<kind>:<capability>`: a kind `[compact] providers` lists (Claude aside) whose adapter does not
    declare `compact`, `statefile` or `resume`, with the reason the adapter gives (a capability with no reason gets no
    row), and `provider_inert:<kind>:path` first when its CLI is not on PATH. WARN only; none when the key is absent or
    lists only Claude. The row names the pools of the profiles and projects that run the kind (none: shown to all)."""
    for kind in cfg.compact.get("providers", ()):
        if kind not in providers.OTHERS:
            continue
        adapter = providers.get(kind)
        rows = [(cap, adapter.off_reasons[cap]) for cap in INERT_CAPS
                if cap not in adapter.declared and cap in adapter.off_reasons]
        names = [p.name for p in cfg.profiles if kind in p.kinds]
        projs = [p.name for p in cfg.projects if p.agent == kind]
        pools = pools_of(cfg, profiles=names, projects=projs) if names or projs else None
        if not shutil.which(kind):
            check(WARN, f"[compact] providers lists {kind}, but {kind} is not on PATH", f"install {kind}, or "
                  + INERT_FIX.format(kind=kind), id=f"provider_inert:{kind}:path", unlocks="", pools=pools)
        for cap, why in rows:
            check(WARN, f"[compact] providers lists {kind}, but its {cap} is off: {why}", INERT_FIX.format(kind=kind),
                  id=f"provider_inert:{kind}:{cap}", unlocks="", pools=pools)


def own_env(cfg, session):
    """The env of `session` without what it only has from its profile (the loader merges the profile's env into it): the
    rows of a key the profile owns are the profile's."""
    prof = cfg.profile(session.profile)
    return {k: v for k, v in session.env.items() if prof is None or prof.env.get(k) != v}


def provider_shared_homes(cfg):
    """[(profile a, profile b, kind, real path)] for two profiles of different pools whose home of a non-Claude kind, or
    its config.toml, skills or memories, resolve to one real path. Names and paths only; no file is opened."""
    seen, out = {}, []
    for prof in cfg.profiles:
        for kind in (k for k in prof.kinds if k in providers.OTHERS):
            for home in providers.profile_homes(cfg, prof, kind):
                paths = {os.path.realpath(home)}
                for name in SHARED_NAMES:
                    with contextlib.suppress(OSError, RuntimeError):     # absent, or a symlink loop
                        paths.add(str((home / name).resolve(strict=True)))
                for real in sorted(paths):
                    for other in seen.get((kind, real), []):
                        if other.pool != prof.pool and not any(o[:3] == (other.name, prof.name, kind) for o in out):
                            out.append((other.name, prof.name, kind, real))
                    if prof not in seen.setdefault((kind, real), []):
                        seen[(kind, real)].append(prof)
    return out


def migrate_ledger_entry(src, agent):
    """The ledger entry of `agent` moved out of `src` (read again: `ledger_rows` keeps no conversation id)."""
    from . import migrate_ledger
    return migrate_ledger.read(src)[agent]


def pool_dirs_differ(cfg):
    """True when at least two profiles are in different pools (only then can a file be shared across a wall)."""
    return len({p.pool for p in cfg.profiles}) > 1


def pool_files(cfg):
    """[(profile a, profile b, real path)] for the files of two profiles of different pools that are one file."""
    if not pool_dirs_differ(cfg):
        return []
    seen, out = {}, []
    for prof in cfg.profiles:
        if not prof.has_claude:
            continue
        base = Path(os.path.expanduser(prof.cdir))
        for name in ("settings.json", "CLAUDE.md", "projects"):
            try:
                real = (base / name).resolve(strict=True)
            except (OSError, RuntimeError):         # absent, or a symlink loop (RuntimeError before Python 3.13)
                continue
            for other in seen.get(real, []):
                if other.pool != prof.pool and (other.name, prof.name, real) not in out:
                    out.append((other.name, prof.name, real))
            seen.setdefault(real, []).append(prof)
    return out


def pool_candidate_gaps(cfg):
    """[(source, candidate, project, why)]: a [switch] candidate (same pool, other profile: the ones `switch` keeps)
    that cannot take the source's agents. Mirrors what handoff.plan() does that a config can predict: a project the
    target session is not allowed in (its `sessions`) is refused, an agent of a provider other than Claude is pinned
    (it stops with the source)."""
    from . import pools as pools_mod
    conf = cfg.switch
    names = [s.name for s in cfg.sessions]
    scope = [n for n in conf["sessions"] if n in names] or names
    cands = [n for n in conf["candidates"] if n in names] or names
    out = []
    for src in scope:
        s = cfg.session(src)
        for dst in cands:
            t = cfg.session(dst)
            if dst == src or t.profile == s.profile or pools_mod.pool_of(cfg, dst) != pools_mod.pool_of(cfg, src):
                continue
            allowed = {p.name for p in cfg.session_projects(t)}
            for p in cfg.session_projects(s):
                if p.agent == "none":
                    continue
                if not providers.get(p.agent).moves_by_handoff:
                    out.append((src, dst, p.name, f"runs {p.agent}: pinned (stops with its session)"))
                elif p.name not in allowed:
                    out.append((src, dst, p.name, f"not allowed in {dst} (its sessions list)"))
    return out


GAPS_SHOWN = 5


def pool_candidate_text(gaps, shown=GAPS_SHOWN):
    """One line for the gaps: one entry per (target, project, reason) naming the sources, the first `shown` entries,
    then "and N more"."""
    groups = {}
    for src, dst, project, why in gaps:
        sources = groups.setdefault((dst, project, why), [])
        if src not in sources:
            sources.append(src)
    entries = [f"{dst} cannot take project {project} ({why}) if {', '.join(srcs)} "
               f"{'reaches' if len(srcs) == 1 else 'reach'} its limit"
               for (dst, project, why), srcs in groups.items()]
    text = "; ".join(entries[:shown])
    return text + (f"; and {len(entries) - shown} more" if len(entries) > shown else "")


def top_dir(path):
    """The first folder of `path` under the state dir, or None when it is not under it."""
    try:
        return path.relative_to(config_mod.state_dir()).parts[0]
    except (ValueError, IndexError):
        return None


def pool_state_left(cfg):
    """[(profile, pool, what)] for each profile of a pool other than `default` whose sessions' state is still in the
    old (global) place: the mailboxes, handoff files and agent state files `hk pool adopt` would move. Never raises."""
    from . import pooladopt
    try:
        found = pooladopt.unadopted(cfg)
    except Exception:       # noqa: BLE001 - a doctor question: never the doctor's failure
        return []
    out = []
    for prof, moves in found.items():
        top = [top_dir(m.src) for m in moves]       # None: a path outside the state dir (an inbox folder override)
        kinds = [(k, top.count(k)) for k in ("inbox", "handoff", "compact")]
        what = ", ".join(f"{n} {k}" for k, n in kinds if n)
        out.append((prof, cfg.profile(prof).pool, what or f"{len(moves)} item(s)"))
    return out


def shared_memory_entries():
    """{entry path as written: its table} from the shared-memory plugin's config (`shared-memory.json` in a folder of the
    user's config dir, e.g. `~/.config/<vendor>/`), every such file in one dict; {} when there is none or none can be
    read."""
    base = Path(os.environ.get("XDG_CONFIG_HOME") or config_mod.home() / ".config")
    out = {}
    for f in sorted(base.glob("*/shared-memory.json")):
        try:
            projects = json.loads(f.read_text()).get("projects")
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(projects, dict):
            out.update({k: v if isinstance(v, dict) else {} for k, v in projects.items()})
    return out


def hq_memory_overlaps(cfg, entries=None):
    """[text] for each place where one shared-memory entry holds the memory of the coordinators of more than one pool: an
    entry that covers the folders of two (a parent folder), or two entries that name the same `canonical` memory folder.
    One entry per pool's HQ keeps the memories apart; the link only ever joins the profiles of one pool."""
    hqs = cfg.hq_projects()
    if len({p.coordinates for p in hqs}) < 2:
        return []
    real = lambda x: os.path.realpath(os.path.expanduser(str(x)))    # noqa: E731
    paths = {p.name: real(p.path) for p in hqs}
    pool_of = {p.name: p.coordinates for p in hqs}
    entries = shared_memory_entries() if entries is None else entries
    covers, by_canon = {}, {}
    for key, table in entries.items():
        k = real(key)
        hit = [n for n, path in paths.items() if path == k or path.startswith(k.rstrip("/") + "/")]
        if hit:
            covers[key] = hit
            if table.get("canonical"):
                by_canon.setdefault(real(table["canonical"]), []).append(key)
    out = []
    for key, hit in covers.items():
        if len({pool_of[n] for n in hit}) > 1:
            out.append(f"entry {key} covers {', '.join(hit)}")
    for canon, keys in by_canon.items():
        hit = sorted({n for key in keys for n in covers[key]}, key=list(paths).index)
        if len(keys) > 1 and len({pool_of[n] for n in hit}) > 1:
            out.append(f"entries {', '.join(keys)} share the memory folder {canon} ({', '.join(hit)})")
    return out


def unfilled_here(tmpl):
    """True when the template has a placeholder only a running restart or compact knows (`{id}`, `{ctx}`, also with a
    conversion or format: `{id:>4}`): filled with "" here, two agents would look like one file. A template the format
    parser cannot read is left to the fill (which skips it)."""
    try:
        names = {re.split(r"[.\[]", field)[0] for _, field, _, _ in string.Formatter().parse(tmpl) if field}
    except ValueError:
        return False
    return bool(names & {"id", "ctx"})


def shared_state_rules(cfg):
    """[(where, state_file template, [pools])] of the compact rules whose own `state_file` gives agents of more than one
    pool the same file: the template has no `{pool}` and its fill for two agents of different pools is one path.
    `where` names the rule (`[compact]` or `[[compact.rule]] #n`), never an agent of another pool."""
    from . import compact
    paths = {}
    for s in cfg.all_sessions or cfg.sessions:
        pool = pools_mod.pool_of(cfg, s.name)
        for proj in cfg.session_projects(s):
            for display in proj.agents:
                name = config_mod.agent_name(display)
                tmpl = compact.rule_for(cfg.compact, s.name, name)["state_file"]
                if tmpl and "{pool}" not in tmpl and not unfilled_here(tmpl):
                    values = {"agent": name, "session": s.name, "project": proj.name, "ctx": "", "id": "",
                              "now": datetime.now()}
                    try:
                        path = config_mod.expand(tmpl.format(**values))
                    except (KeyError, IndexError, ValueError):
                        continue        # a template that cannot be filled here ({state_file}...): nothing to compare
                    paths.setdefault((tmpl, path), set()).add(pool)
    out = {}
    for (tmpl, _), where in sorted(paths.items()):
        if len(where) > 1:
            out.setdefault(tmpl, set()).update(where)
    rules = cfg.compact["rules"]
    named = []
    for tmpl, where in out.items():
        nums = [n for n, r in enumerate(rules, 1) if r.get("state_file") == tmpl]
        label = ("[[compact.rule]] " + ", ".join(f"#{n}" for n in nums)) if nums else "[compact]"
        named.append((label, tmpl, sorted(w for w in where if w)))
    return named


def pools_checks(cfg, check):
    """Pools (the pool design): four warnings that make the wall visible;
    read only. Nothing at all for an old config (no [[profile]], no [[pool]]) or a single pool."""
    from . import pools as pools_mod
    shared = pool_files(cfg)
    if shared:
        check(WARN, "pools: " + "; ".join(f"profiles {a} and {b} share {path}" for a, b, path in shared)
              + " (different pools, one file: herdr-kit cannot wall it off)",
              "give each profile its own settings.json, CLAUDE.md and projects folder (copy, do not symlink)",
              id="pool_shared_files", unlocks="", pools=pools_of(cfg, profiles=[n for a, b, _ in shared for n in (a, b)]))
    if cfg.switch["enabled"]:
        gaps = pool_candidate_gaps(cfg)
        if gaps:
            check(WARN, "switch: " + pool_candidate_text(gaps),
                  "add the target to the project's sessions, or give the target session its own agents; "
                  "a non-Claude agent stays and stops with its session, or take the target out of [switch] candidates",
                  id="pool_candidates", unlocks="",
                  pools=pools_of(cfg, sessions=[n for src, dst, _, _ in gaps for n in (src, dst)]))
    left = pool_state_left(cfg)
    if left:
        check(WARN, "pools: state of " + "; ".join(f"profile {prof} (pool {pool}) is still in the old place: {what}"
                                                   for prof, pool, what in left)
              + " (the daemon does not read it there)",
              "; ".join(f"hk pool adopt {prof}" for prof, _, _ in left) + " prints the plan; add --apply to back up and "
              "move (nothing is deleted)", id="pool_state_unadopted", unlocks="", pools=[pool for _, pool, _ in left])
    off = [q.name for q in cfg.pools if q.hq and q.name != config_mod.DEFAULT_POOL and q.declared]
    if off and not cfg.feature("hq"):
        check(WARN, f"pools: {', '.join(off)} ha{'s' if len(off) == 1 else 've'} hq = true, but no coordinator runs "
              "([features] hq is off)", "set hq = true under [features], then hk up", id="pool_hq_off", unlocks="",
              pools=off)
    if cfg.feature("hq") and pools_mod.multi(cfg):
        every = cfg.all_sessions or cfg.sessions
        bare = [q.name for q in cfg.pools if not q.hq and any(
            (cfg.profile(s.profile).pool if cfg.profile(s.profile) else None) == q.name for s in every)]
        if bare:
            check(WARN, f"pools: {', '.join(bare)} run{'s' if len(bare) == 1 else ''} sessions but no coordinator "
                  "([[pool]] hq = true to add one)", "add hq = true to the [[pool]] table of each, then hk up "
                  "(without it the pool's agents have no HQ)", id="pool_hq_missing", unlocks="", pools=bare)
    shared_hq = hq_memory_overlaps(cfg)
    if shared_hq:
        check(WARN, "pools: shared memory joins the coordinators of different pools: " + "; ".join(shared_hq),
              "give each pool's HQ folder its own entry in the shared-memory config (the link is for the profiles "
              "of one pool); memory common to all pools belongs in the repos (hk rules)", id="pool_hq_memory",
              unlocks="", pools=list(dict.fromkeys(p.coordinates for p in cfg.hq_projects())))
    if not pools_mod.multi(cfg):
        return
    if cfg.hq_listed:
        check(WARN, "pools: " + "; ".join(f"session {s} lists {n}, the coordinator of pool {pool}"
                                          for s, n, pool in cfg.hq_listed) + " (left out: a coordinator belongs to its pool)",
              "take the coordinator out of the session's projects = [...]; the HQ of the session's own pool is added by itself",
              id="pool_hq_listed", unlocks="",
              pools=list(dict.fromkeys(q for s, _, pool in cfg.hq_listed for q in (pools_mod.pool_of(cfg, s), pool))))
    for where, tmpl, named in shared_state_rules(cfg):
        check(WARN, f"pools: {where} state_file = {tmpl!r} is one file for agents of different pools "
              "(herdr-kit cannot wall it off)",
              "add {pool} to the state_file template (for example ~/state/{pool}/{agent}.md), or leave state_file out",
              id="pool_state_shared", unlocks="", pools=named)
    spans, spanned = [], []
    for p in cfg.projects:
        if p.builtin or p.placement_pool:       # `project.pool` is the project's pool of its own
            continue
        where = sorted({pools_mod.pool_of(cfg, s.name) for s in cfg.sessions if p.name in s.projects} - {None})
        if len(where) > 1:
            spans.append(f"project {p.name} ({', '.join(where)})")
            spanned += where
    if spans:
        check(WARN, "pools: " + "; ".join(spans) + " allowed in sessions of more than one pool "
              "(a project has no pool of its own unless `project.pool` names one)",
              "list only the sessions of one pool in the project's sessions = [...], or name its pool with project.pool",
              id="pool_project_sessions",
              unlocks="", pools=list(dict.fromkeys(spanned)))
    loose = [p.name for p in cfg.pools if not p.declared]
    if loose:
        check(WARN, f"pools: {', '.join(loose)} named only by a profile, with no [[pool]] table",
              "add [[pool]] name = \"<pool>\" for each, or fix a typo in the profile's pool = (a typo creates a "
              "pool of its own and makes the wall stricter)", id="pool_undeclared", unlocks="", pools=loose)


def focus_idle_check(cfg, check):
    """[compact] focus_idle_minutes needs a keyboard and mouse idle reading (macOS); without it a focused pane in an
    attached session always holds its agent back."""
    from . import compact
    minutes = cfg.compact.get("focus_idle_minutes", 0)
    if not minutes:
        return
    if compact.input_idle_seconds() is None:
        check(WARN, f"compact: focus_idle_minutes = {minutes}, but this system gives no keyboard or mouse idle reading;"
              " a focused pane in an attached session always holds its agent back",
              "move the focus off the pane when leaving, or set skip_focused = false", id="compact_focus_idle", unlocks="")
    else:
        check(OK, f"compact: a focused pane holds back only with input in the last {minutes} min",
              id="compact_focus_idle", unlocks="")


def config_dir_extras(cfg):
    """Non-config items in the config dir, as short notes; [] when it holds config only. Read only:
    nothing is moved, backups are never deleted."""
    d = config_mod.config_dir()
    notes = []
    old = config_mod.legacy_backups()
    if old:
        notes.append(f"{len(old)} old backup(s) in the config dir; can be moved by hand to {config_mod.backup_dir()}")
    if (d / "exercises").is_dir() and any((d / "exercises").iterdir()):
        notes.append(f"exercise cases in {d / 'exercises'} (still read); new ones go to "
                     f"{config_mod.data_dir() / 'exercises'}")
    hq = Path(cfg.hq_dir)
    if hq.is_dir() and (hq == d or d in hq.parents):
        notes.append(f"the HQ workspace {hq} is inside the config dir; exclude it from sync"
                     " (or set [hq] path elsewhere and move it by hand while HQ is stopped)")
    return notes


def sync_checks(cfg, check):
    """Is the config dir syncable (config only)? Optional: herdr-kit works the same either way."""
    notes = config_dir_extras(cfg)
    what = f"config dir {config_mod.config_dir()}"
    if not notes:
        check(OK, f"{what}: config only (syncable)", id="config_dir")
    else:
        check(OPTIONAL, f"{what}: also holds state; sync config.toml only", "; ".join(notes), id="config_dir",
              unlocks="syncing the config dir as a whole between machines")


def records_checks(cfg, check):
    """Context records: optional unless compact is on (the daemon cannot size agents without them)."""
    from . import context
    missing_state = WARN if cfg.compact["enabled"] else OPTIONAL
    if not cfg.feature("context"):
        check(OPTIONAL, "context records: off (features.context = false)",
              "hk config: set context = true under [features]", id="context_records")
        return
    state_dir = cfg.context["state_dir"]
    hint = context.records_hint(state_dir)
    if hint:
        check(missing_state, f"context records: {hint.split(': ', 1)[0]}", RECORDS_FIX, id="context_records")
        return
    counts = session_records(state_dir, [s.name for s in cfg.sessions])
    check(OK, f"context records in {state_dir}", id="context_records")
    if any(counts.values()):
        for s in cfg.sessions:
            if counts[s.name]:
                continue
            where = f" (CLAUDE_CONFIG_DIR={s.env['CLAUDE_CONFIG_DIR']})" if s.env.get("CLAUDE_CONFIG_DIR") else ""
            check(missing_state, f"context records: none from session {s.name} in {RECORDS_DAYS} days (not running?)",
                  f"enable the records writer (for example context-steward-plugin) in that session's Claude Code "
                  f"profile{where}, then restart its agents",
                  id=f"context_records:{s.name}", unlocks=UNLOCKS["context_records"],
                  pools=pools_of(cfg, sessions=[s.name]))


def configfile_tilde(p):
    from .configfile import tilde
    return tilde(p)


def project_checks(cfg, check):
    """Projects that bring their own .herdr/ files: trust state, ignored keys, required extensions (report only)."""
    from . import layers, projectfiles, update
    got = layers.read(cfg.path, config_mod.machine_path(cfg.path), config_mod.SCHEMA_VERSION)
    if got.errors:
        return
    for src in got.sources:          # include files: what they may set and what they set
        check(OK, f"include {configfile_tilde(src.file)}: trust {src.policy.describe()}; sets "
                  f"{', '.join(src.keys) or 'nothing'}", id=f"source:{src.file}")
    for e in got.trust.unused():
        check(WARN, f"trust.source[{e.index}] ({e.path}) matches no include file or project folder",
              "fix its path or remove it from your config", id=f"trust_source:{e.index}", unlocks="")
    if not got.projects:
        found = [p.name for p in cfg.projects if not p.builtin and (Path(p.path) / projectfiles.DIR).is_dir()
                 and in_view(check, pools_of(cfg, projects=[p.name]))]
        if found and got.raw.get("version", 1) < layers.LAYER_VERSION:
            check(OPTIONAL, f"project files: {', '.join(found)} bring .herdr/ files; they are read with version = 2",
                  "hk config migrate (see Layers in docs/reference/configuration.md)", id="project_files")
        return
    for st in got.projects:
        row = pooled(check, pools_of(cfg, projects=[st.name]))       # names the project: its pools
        cmd = f"hk trust {st.name}"
        where = f"project {st.name}: .herdr/"
        if st.status == "invalid":
            row(WARN, f"{where} ignored: {'; '.join(why for _, why in st.ignored)}",
                  "fix the file in the project (herdr-kit applies nothing from it until then)",
                  id=f"project_files:{st.name}", unlocks="")
            continue
        level = f"; trust {st.policy}"
        if st.status == "trusted":
            row(OK, f"{where} trusted ({len(st.applied)} key(s) applied){level}", id=f"project_files:{st.name}")
        elif st.status == "inherited":
            row(OK, f"{where} trusted through its main checkout {st.inherited_from} (same content){level}",
                  id=f"project_files:{st.name}")
        elif st.status == "changed":
            row(WARN, f"{where} changed since trust; held until trusted again: {', '.join(st.held) or 'nothing'}",
                  f"review the files, then {cmd}  (hk trust --dry-run {st.name} shows what it applies)",
                  id=f"project_files:{st.name}", unlocks="")
        else:
            row(OK if not st.held else OPTIONAL,
                  f"{where} untrusted" + (f"; held until trusted: {', '.join(st.held)}" if st.held
                                          else " (only inert keys; nothing to trust)") + level,
                  f"review the files, then {cmd}  (hk trust --dry-run {st.name} shows what it applies)",
                  id=f"project_files:{st.name}")
        if st.widened:
            row(WARN, f"{where} {', '.join(st.widened)} allowed since it was trusted (then: {st.trusted_policy}); "
                        "held until trusted again",
                  f"review the files, then {cmd}  (hk trust --dry-run {st.name} shows what it applies)",
                  id=f"project_files:{st.name}:widened", unlocks="")
        for c in st.conflicts:
            row(WARN, f"{where} skipped (your values stay): {c}",
                  "change the project file or your config so they agree", id=f"project_files:{st.name}:conflict",
                  unlocks="")
        for k, why in st.ignored:
            row(WARN, f"{where} {k} ignored: {why}", "remove it from the project file or set it in your own config",
                  id=f"project_files:{st.name}:{k}", unlocks="")
        spec = st.requires.get("herdr_kit")
        if spec:
            ok = projectfiles.satisfies(update.version(), spec)
            row(OK if ok else WARN, f"project {st.name} requires herdr-kit {spec} (this is {update.version()})",
                  "hk update", id=f"requires:{st.name}:herdr_kit", unlocks="")
        for plugin in st.requires.get("claude_plugins", []):
            row(OPTIONAL, f"project {st.name} expects Claude Code plugin {plugin} (report only; herdr-kit does "
                  "not check or install plugins)",
                  f"if you agree, install it yourself in Claude Code: /plugin install {plugin}",
                  id=f"requires:{st.name}:{plugin}", unlocks="")
