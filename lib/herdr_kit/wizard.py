# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`herdr-kit init`: interactive first-time setup. Every question has a default (Enter accepts it);
`--yes` takes all defaults without asking."""
import json
import platform
import re
import shutil
import sys
from pathlib import Path

from . import configfile, keybindings, setup
from .config import AGENT_KINDS, NAME_RE, SESSION_RE, backup, config_path, slug

KNOWN_AGENTS = [k for k in AGENT_KINDS if k != "none"]
BOLD, DIM, GREEN, YELLOW, RESET = ("\033[1m", "\033[2m", "\033[32m", "\033[33m", "\033[0m") if sys.stdout.isatty() else ("",) * 5


class Prompter:
    def __init__(self, assume_yes):
        self.yes = assume_yes or not sys.stdin.isatty()

    def ask(self, question, default=""):
        if self.yes:
            return default
        hint = f" [{default}]" if default else ""
        try:
            ans = input(f"{BOLD}?{RESET} {question}{DIM}{hint}{RESET} ").strip()
        except EOFError:
            ans = ""
        return ans or default

    def confirm(self, question, default=True):
        ans = self.ask(question + (" (Y/n)" if default else " (y/N)"), "").lower()
        return default if not ans else ans.startswith("y")

    def choose_many(self, question, items, default="all"):
        """items: list of labels; answer like '1,3-5', 'all' or 'none'. Returns chosen indexes."""
        for i, label in enumerate(items, 1):
            print(f"  {DIM}{i:3}{RESET} {label}")
        ans = self.ask(question + " (e.g. 1,3-5 / all / none)", default).lower()
        if ans in ("all", "*"):
            return list(range(len(items)))
        if ans in ("none", "no", "-", ""):
            return []
        picked = set()
        for part in re.split(r"[,\s]+", ans):
            m = re.fullmatch(r"(\d+)(?:-(\d+))?", part)
            if m:
                a, b = int(m.group(1)), int(m.group(2) or m.group(1))
                picked.update(i - 1 for i in range(a, b + 1) if 1 <= i <= len(items))
        return sorted(picked)


def say(msg=""):
    print(msg)


def detect_agents():
    return [k for k in KNOWN_AGENTS if shutil.which(k)]


def claude_profiles():
    """Claude Code config dirs: ~/.claude plus ~/.claude[-_]<name> that look like real profiles."""
    home = Path.home()
    found = []
    for d in sorted(home.glob(".claude*")):
        if not d.is_dir() or not re.fullmatch(r"\.claude([-_][A-Za-z0-9]+)?", d.name):
            continue
        if (d / "settings.json").exists() or (d / ".claude.json").exists() or (d / "projects").is_dir():
            found.append(d)
    return found


def codex_homes():
    """Codex home folders: ~/.codex plus ~/.codex[-_]<name> that hold a config, a login or sessions."""
    found = []
    for d in sorted(Path.home().glob(".codex*")):
        if not d.is_dir() or not re.fullmatch(r"\.codex([-_][A-Za-z0-9]+)?", d.name):
            continue
        if any((d / n).exists() for n in ("config.toml", "auth.json", "sessions")):
            found.append(d)
    return found


def home_suffix(d):
    """A Claude folder and a Codex folder with the same suffix after the dash or underscore belong together; the plain
    folders share the empty suffix."""
    return re.sub(r"^\.(claude|codex)[-_]?", "", d.name).lower()


def claude_account(d):
    for f in (d / ".claude.json", (Path.home() / ".claude.json") if d.name == ".claude" else None):
        try:
            if f and f.exists():
                return (json.loads(f.read_text()).get("oauthAccount") or {}).get("emailAddress") or ""
        except (OSError, ValueError):
            pass
    return ""


def scan_repos(root, depth=2):
    root = Path(root).expanduser()
    out = []

    def walk(d, level):
        if (d / ".git").exists():
            out.append(d)
            return
        if level >= depth:
            return
        try:
            children = sorted(c for c in d.iterdir() if c.is_dir() and not c.name.startswith("."))
        except OSError:
            return
        for c in children:
            walk(c, level + 1)

    if root.is_dir():
        walk(root, 0)
    return out


def guess_code_root():
    for name in ("projects", "code", "src", "dev", "repos", "git", "workspace", "Developer"):
        if (Path.home() / name).is_dir():
            return f"~/{name}"
    return "~"


def run(assume_yes=False, force=False):
    p = Prompter(assume_yes)
    path = config_path()
    say(f"{BOLD}herdr-kit setup{RESET}  (Enter accepts the [default]; you can change everything later with `hk config`)\n")
    if path.exists() and not force:
        if not p.confirm(f"{path} already exists. Keep it and only re-run the machine setup?", True):
            if not p.confirm("Overwrite it with a new config (a backup is kept)?", False):
                return 1
            kept = backup(path)   # into the state dir, so the config dir stays syncable
            path.unlink()
            say(f"  backup: {kept}")
        else:
            return machine_setup(p)

    # 1. Agent
    agents = detect_agents()
    default_agent = "claude" if "claude" in agents else (agents[0] if agents else "none")
    say(f"{BOLD}1. Coding agent{RESET}")
    say(f"   Found: {', '.join(agents) if agents else 'none'}. Herdr also supports: {', '.join(k for k in KNOWN_AGENTS if k not in agents)[:120]}…")
    agent = p.ask("Which agent should start in project panes? (\"none\" = plain terminals)", default_agent)
    while agent not in AGENT_KINDS:
        agent = p.ask(f"Unknown agent {agent!r}. Pick one of: {', '.join(AGENT_KINDS)}", default_agent)
    agent_args = []
    if agent == "claude" and p.confirm("Start Claude Code with --dangerously-skip-permissions (no permission prompts)?", False):
        agent_args = ["--dangerously-skip-permissions"]

    # 2. Sessions
    sessions, named = [], []
    if agent == "claude":
        profiles = claude_profiles()
        if len(profiles) > 1:
            say(f"\n{BOLD}2. Claude Code profiles{RESET} — found {len(profiles)} config folders:")
            labels = [f"{configfile.tilde(d)}  {claude_account(d)}" for d in profiles]
            if p.confirm("Give each profile its own Herdr session (separate accounts side by side)?", True):
                for i in p.choose_many("Which profiles?", labels, "all"):
                    d = profiles[i]
                    suffix = re.sub(r"^\.claude[-_]?", "", d.name) or "main"
                    name = p.ask(f"Session name for {configfile.tilde(d)}", f"claude-{suffix}".lower())
                    alias = p.ask(f"Shell command to open {name!r} (empty = none)", "h" + suffix[0].lower())
                    env = {} if d.name == ".claude" else {"CLAUDE_CONFIG_DIR": str(d)}
                    sessions.append({"name": name, "alias": alias, "env": env, "home": d})
        if len(sessions) > 1:
            named = offer_profiles(p, sessions)
    pool_names = list(dict.fromkeys(x["pool"] for x in named if x["pool"]))
    for sess in sessions:
        sess.pop("home", None)
    if not sessions:
        say(f"\n{BOLD}2. Session{RESET}: herdr-kit will manage your default Herdr session (open it with `hk open` or `herdr`).")

    # 3. Projects
    say(f"\n{BOLD}3. Projects{RESET} (optional) — each project gets its own workspace{'' if agent == 'none' else ' with an agent'}.")
    projects = []
    if p.confirm("Scan a folder for git repositories to add?", not p.yes):
        root = p.ask("Folder to scan", guess_code_root())
        repos = scan_repos(root)
        if repos:
            for i in p.choose_many("Add which repositories?", [configfile.tilde(r) for r in repos], "none"):
                taken = {x["name"] for x in projects}
                name = slug(repos[i].name)
                while name in taken:
                    name = name[:27] + "-" + str(len(taken))
                projects.append({"name": name, "path": str(repos[i])})
        else:
            say(f"   no git repositories found under {root}")
    if not projects:
        say(f"   {DIM}No projects yet. Add them any time: `hk add ~/path/to/repo`.{RESET}")
    autostart = []
    if projects and agent != "none" and p.confirm("Start agents in all projects whenever a session starts?", False):
        autostart = ["*"]

    # 4. Features
    say(f"\n{BOLD}4. Extras{RESET}")
    features = {
        "hq": agent != "none" and p.confirm("Add an HQ coordinator workspace (one agent that delegates tasks to project agents)?", False),
        "notifications": p.confirm("Desktop notifications when an agent in a background session is blocked or done?", True),
        "ci_status": "auto",
        "window_title": True,
        "keybindings": p.confirm("Add Herdr shortcuts (ctrl+b shift+c start agent, shift+a split+agent, shift+u sync)?", True),
        "auto_update": p.confirm("Keep herdr-kit updated automatically?", True),
    }
    compact = None
    if agent == "claude" and p.confirm("Compact or clear an agent's context when it grows long (a background service)?",
                                       True):
        compact = {"dry_run": not p.confirm("Let it act now? (No = a dry run first: it only logs what it would do)",
                                            False)}
    # 5. Add-ons
    from . import plugins as plugins_mod
    cat = plugins_mod.catalog()
    ids = list(cat)
    say(f"\n{BOLD}5. Recommended Herdr add-ons{RESET} (installed from GitHub; change later with `hk plugins`)")
    labels = [f"{i:20} {cat[i].get('description', '')}" for i in ids]
    default = ",".join(str(n + 1) for n, i in enumerate(ids) if cat[i].get("recommended")) or "none"
    chosen = [ids[n] for n in p.choose_many("Which ones?", labels, default)]
    text = configfile.render(agent, agent_args, autostart, features, sessions, projects, chosen, compact, named, pool_names)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    say(f"\n{GREEN}✓{RESET} wrote {path}")
    return machine_setup(p)


def valid_answer(p, question, default, pattern, what):
    """Ask until the answer fits `pattern` (the same rule the config loader applies)."""
    ans = p.ask(question, default)
    while not pattern.fullmatch(ans):
        ans = p.ask(f"{question} ({ans!r} is not valid: {what})", default)
    return ans


def offer_profiles(p, sessions):
    """With several accounts, offer to name them as profiles and group them into pools. Returns the profile dicts for
    `configfile.render` and points each session at its profile (the account's environment moves into the profile);
    nothing at all when declined (the default, and the answer of `--yes`)."""
    if not p.yes:                   # --yes and a non-interactive run take the default (no), without a word about it
        say(f"   {DIM}Profiles name these accounts; pools group them. Accounts of one pool may share work (switch,"
            f" handoff, inbox); a wall stands between pools. One pool = how herdr-kit works without profiles.{RESET}")
    if not p.confirm("Name these accounts as profiles and group them into pools?", False):
        return []
    homes = codex_homes()
    count = {}
    for c in homes:
        count[home_suffix(c)] = count.get(home_suffix(c), 0) + 1
    ambiguous = [c for c in homes if count[home_suffix(c)] > 1]      # two folders, one suffix: no silent pick
    codex = {home_suffix(c): c for c in homes if c not in ambiguous}
    profiles, taken, paired = [], set(), set()
    name_rule = "letters, digits, '.', '-' and '_'"
    for sess in sessions:
        d = sess["home"]
        default = home_suffix(d) or "main"
        while default in taken:
            default += "-2"
        question = f"Profile name for {configfile.tilde(d)}"
        name = valid_answer(p, question, default, SESSION_RE, name_rule)
        while name in taken:
            name = valid_answer(p, f"{question} (already used)", default, SESSION_RE, name_rule)
        taken.add(name)
        pool = valid_answer(p, f"Pool of profile {name!r}", "default", NAME_RE,
                            "lowercase letters, digits, - and _, starting with a letter")
        env = dict(sess["env"])
        c = codex.get(home_suffix(d))
        if c and c not in paired and p.confirm(f"Also give {name!r} the Codex home {configfile.tilde(c)} (CODEX_HOME)?",
                                               True):
            env["CODEX_HOME"] = str(c)
            paired.add(c)
        profiles.append({"name": name, "pool": None if pool == "default" else pool,
                         "env": {k: configfile.tilde(v) for k, v in env.items()}})
        sess["profile"] = name
        sess["env"] = {}
    left = [c for c in homes if c not in paired]
    if left:
        say(f"   {DIM}Left alone (no single Codex folder of the same name as a Claude folder): "
            f"{', '.join(configfile.tilde(c) for c in left)}. A Codex home is only linked to a profile that has a "
            f"Claude folder.{RESET}")
    return profiles


def compact_setup(cfg):
    """Install the compact service when [compact] is on and none is installed. One that is installed stays as it is:
    it may run from a released tag (`hk compact install --release`). Returns the lines to show."""
    from . import compact
    if not cfg.compact["enabled"]:
        return [f"  {DIM}compact: off; to compact and clear long agent sessions: enabled = true under [compact]"
                f" (`hk config`), then `hk compact install`{RESET}"]
    mode = "dry run: it only logs what it would do; dry_run = false lets it act" if cfg.compact["dry_run"] else "acting"
    manager = compact.service_supported()
    if not manager:
        return [f"  {YELLOW}!{RESET} compact: no service manager here; run `hk compact run` in a terminal that stays open"]
    state = compact.service_state()
    if state == "missing":
        try:
            compact.install()
        except SystemExit as e:
            return [f"  {YELLOW}!{RESET} compact service ({manager}) not installed: {e}; retry with `hk compact install`"]
        state = "installed"
    return [f"  {GREEN}✓{RESET} compact service ({manager}): {state} ({mode})"]


def write_hook(rc):
    """`setup.install_rc()`; a failure to write (a read-only rc file, say) is a warning, so that `init` goes on with its
    later steps. True when it did not fail."""
    try:
        setup.install_rc()
    except OSError as e:
        say(f"  {YELLOW}!{RESET} shell hook: could not write {rc} ({e}); fix that and run `herdr-kit init` again")
        return False
    return True


def shell_hook(p, cfg):
    """Add the shell hook when the rc file has none; offer to point one that names another herdr-kit folder at this
    one (the block holds an absolute path, so it does not follow an install from a new folder by itself)."""
    path, _ = setup.rc_file()
    rc = configfile.tilde(path)
    if not setup.rc_installed():
        if p.confirm(f"Add herdr-kit to {rc} (commands `hk`{', session shortcuts' if any(s.alias for s in cfg.sessions) else ''})?", True):
            if write_hook(rc):
                say(f"  {GREEN}✓{RESET} added to {rc} (backup kept) — open a new terminal to use `hk`")
        return
    named = setup.rc_stale()
    if named is None:
        say(f"  {GREEN}✓{RESET} shell hook in {rc}")
        return
    other, here = configfile.tilde(named), configfile.tilde(setup.ROOT)
    if p.confirm(f"The shell hook in {rc} points at {other}. Point it at this folder ({here})?", True):
        if write_hook(rc):
            say(f"  {GREEN}✓{RESET} shell hook in {rc} now points at {here} (backup kept) — open a new terminal to use it")
    else:
        say(f"  {YELLOW}!{RESET} shell hook in {rc} left as it is: it still points at {other}")


def machine_setup(p):
    """Plugin link, keybindings, shell hook, agent integrations (idempotent)."""
    from .config import ConfigError, load
    try:
        cfg = load(check_paths=False)
    except ConfigError as e:
        say(f"{YELLOW}!{RESET} {e}")
        return 1
    say(f"\n{BOLD}Machine setup{RESET}")
    try:
        setup.ensure_plugin_linked(quiet=True)
        want, why = setup.plugin_target()
        say(f"  {GREEN}✓{RESET} Herdr plugin herdr-kit linked to {want} ({why})")
    except Exception as e:  # noqa: BLE001
        say(f"  {YELLOW}!{RESET} could not link the Herdr plugin: {e}")
    if cfg.plugins:
        from . import plugins as plugins_mod
        failed = plugins_mod.sync(cfg, log=lambda m: say("  " + m))
        say(f"  {GREEN if not failed else YELLOW}{'✓' if not failed else '!'}{RESET} add-ons: {', '.join(cfg.plugins)}"
            + ("" if not failed else " (some failed: retry with `hk plugins sync`)"))
    if cfg.feature("keybindings") or keybindings.present():
        changed = keybindings.install(cfg, quiet=True)
        say(f"  {GREEN}✓{RESET} shortcuts in {keybindings.herdr_config_path()}{' (updated, backup kept)' if changed else ''}")
    shell_hook(p, cfg)
    for kind, env in setup.integration_targets(cfg):
        if not shutil.which(kind) and kind != "claude":
            continue
        var = setup.HOME_VARS.get(kind)
        where = f" ({configfile.tilde(env[var])})" if var and env.get(var) else ""
        if kind == "claude" and not Path(env.get("CLAUDE_CONFIG_DIR") or Path.home() / ".claude").is_dir():
            say(f"  {DIM}tip: start Claude Code once{where}, then run `hk doctor --fix` to add Herdr's integration{RESET}")
            continue
        state = setup.integration_state(kind, env)
        if state == "current":
            say(f"  {GREEN}✓{RESET} Herdr {kind} integration{where}")
        elif state and p.confirm(f"Install Herdr's {kind} integration{where} (agent state + resume after restart)?", True):
            r = setup.install_integration(kind, env)
            say(f"  {GREEN if r.returncode == 0 else YELLOW}{'✓' if r.returncode == 0 else '!'}{RESET} {kind} integration{where}"
                + ("" if r.returncode == 0 else f": {r.stderr.strip()[:200]}"))
    for line in compact_setup(cfg):
        say(line)
    if platform.system() == "Darwin" and cfg.feature("notifications") and not shutil.which("terminal-notifier"):
        say(f"  {DIM}tip: `brew install terminal-notifier` makes notifications clickable (jump to the agent){RESET}")
    if cfg.feature("ci_status") and not shutil.which("gh"):
        say(f"  {DIM}tip: install the GitHub CLI (`gh`) to see CI status per workspace{RESET}")
    first = next((s for s in cfg.sessions if s.alias), None)
    say(f"\n{BOLD}Next steps{RESET}")
    say("  open a new terminal, then:")
    rows = [(first.alias if first else "hk open", f"open your Herdr session ({cfg.sessions[0].name})"),
            ("hk add ~/path/repo", "add a project"), ("hk doctor", "check the setup"), ("hk config", "edit the config")]
    for cmd, what in rows:
        say(f"    {cmd:22}{what}")
    say(f"  inside Herdr: ctrl+b shift+c starts {cfg.agent if cfg.agent != 'none' else 'an agent'} in the current pane")
    return 0
