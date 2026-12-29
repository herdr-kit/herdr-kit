# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""User configuration: ~/.config/herdr-kit/config.toml (override with HERDR_KIT_CONFIG).

Every field is optional; an empty or missing file is a valid config (one implicit session = the
default Herdr session, no projects). With `version = 2` the file may include shared files and is
adjusted by machine.toml; layers.py reads and merges the layers, this module validates the result.

Directory layout (XDG): the config dir holds only what a person declares and may sync between machines
(config.toml, and include files the person chose). machine.toml sits next to config.toml but is never
synced. What herdr-kit writes goes elsewhere: backups, logs and daemon state under the state dir
(~/.local/state/herdr-kit), release checkouts and exercise cases under the data dir
(~/.local/share/herdr-kit), throwaway files under the cache dir. The HQ workspace ([hq] path) defaults to
<config dir>/hq for existing installs; it is a working directory, not config, and stays out of sync.
"""
import os
import re
import shlex
import stat
import time
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

from . import i18n, layers, providers as providers_mod, usage

SCHEMA_VERSION = 2          # 2: include and machine.toml (layers.py); 1 still loads unchanged
DEFAULT_SESSION = "default"
NAME_RE = re.compile(r"^[a-z][a-z0-9_-]{0,29}$")
AGENT_RE = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
SESSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
DEFAULT_POOL = "default"
ALIAS_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]{0,31}$")
# `herdr agent start --kind` values (Herdr 0.9.3) plus "none" = plain shell panes.
MODEL_NAMES = ("opus", "sonnet", "haiku", "fable")     # or a full id starting with "claude-"
EFFORTS = ("low", "medium", "high", "xhigh", "max")
AGENT_ARG_FLAGS = {"model": "--model", "effort": "--effort"}


AGENT_KINDS = ("claude", "codex", "gemini", "opencode", "cursor", "copilot", "amp", "pi", "devin", "agy",
               "cline", "omp", "mastracode", "kimi", "kiro", "droid", "grok", "hermes", "kilo", "qodercli",
               "qwen", "letta", "maki", "muse", "none")
LAYOUTS = ("single", "split-right")
STATES = ("blocked", "done", "working", "idle")


def home():
    return Path(os.environ.get("HOME") or Path.home())


def config_dir():
    base = os.environ.get("XDG_CONFIG_HOME") or home() / ".config"
    return Path(base) / "herdr-kit"


def config_path():
    return Path(os.environ.get("HERDR_KIT_CONFIG") or config_dir() / "config.toml")


def machine_path(path=None):
    """Machine-scoped layer next to the config file: never synced, only machine-scoped keys (layers.MACHINE_KEYS)."""
    return Path(os.environ.get("HERDR_KIT_MACHINE_CONFIG") or Path(path or config_path()).parent / "machine.toml")


def _without_comments(text):
    """`text` with the `#` comments cut, quote-aware. A file with a multi-line string keeps its comments (they may be
    inside the string): more text to look at is the safe side for `lone_default_pool`. A backslash never gets here: that
    function refuses any text that holds one, so no escape needs handling."""
    if '"""' in text or "'''" in text:
        return text
    out = []
    for line in text.split("\n"):        # not splitlines(): it breaks at separators TOML does not know
        quote, i = "", 0
        while i < len(line):
            c = line[i]
            if quote:
                if c == quote:
                    quote = ""
            elif c in "\"'":
                quote = c
            elif c == "#":
                line = line[:i]
                break
            i += 1
        out.append(line)
    return "\n".join(out)


def lone_default_pool(path=None):
    """True when the config files provably allow no pool but `default`, even though they do not load: `config.toml`
    (`path` or the live one) and `machine.toml` read as plain text (a syntax error does not matter), comments cut, and
    neither holds the word `pool` or `include` (a layer another file could bring a pool through), a backslash (an
    escape could spell a word inside a quoted key) nor a line separator TOML does not treat as a newline (it would
    make the comment cut disagree with the parser). An absent file is clean (a dangling link too); one that cannot be
    read, or is not a regular file (a FIFO would hang, a device never ends), is not lone. Never raises."""
    try:
        for p in (Path(path) if path else config_path(), machine_path(path)):
            try:
                if not stat.S_ISREG(os.stat(p).st_mode):
                    return False
                text = p.read_bytes().decode()      # not read_text(): it turns a bare \r into \n
            except FileNotFoundError:
                continue
            if re.search(r"\r(?!\n)|[\x0b\x0c\x1c-\x1e\x85\u2028\u2029]", text) or "\\" in text:
                return False
            text = _without_comments(text)
            if re.search(r"\b(pool|include)\b", text):
                return False
        return True
    except Exception:       # noqa: BLE001 - unreadable, undecodable, a directory in the place: not provably lone
        return False


def cache_dir():
    base = os.environ.get("XDG_CACHE_HOME") or home() / ".cache"
    return Path(base) / "herdr-kit"


def state_dir():
    """Logs, daemon state and backups: machine-local, never synced."""
    base = os.environ.get("XDG_STATE_HOME") or home() / ".local" / "state"
    return Path(base) / "herdr-kit"


def pool_state(pool, *parts):
    """A path under the state dir for pool `pool`: `default` keeps today's paths (`state_dir()/parts`), every other pool
    has its own tree (`state_dir()/pools/<pool>/parts`). The pool name reaches a path, so it must be a safe path
    component: a name the config accepts (NAME_RE), never a separator, `.`, `..` or a newline. ValueError otherwise."""
    if pool == DEFAULT_POOL:
        return state_dir().joinpath(*parts)
    if not isinstance(pool, str) or not NAME_RE.fullmatch(pool):
        raise ValueError(f"pool {pool!r}: not a name that can be a folder (lowercase letters, digits, - and _, "
                         "starting with a letter, at most 30)")
    return state_dir().joinpath("pools", pool, *parts)


def hq_project_name(pool):
    """The name of the coordinator project of `pool`: `hq` for `default` (as before), `hq-<pool>` for any other."""
    return "hq" if pool == DEFAULT_POOL else f"hq-{pool}"


def pool_hq_dir(pool):
    """The coordinator's folder of a pool other than `default` (that one keeps `[hq] path`): a working directory kept
    under the data dir, not state, so `hk pool adopt` never moves it. The pool name reaches a path (see pool_state)."""
    if not isinstance(pool, str) or not NAME_RE.fullmatch(pool):
        raise ValueError(f"pool {pool!r}: not a name that can be a folder (lowercase letters, digits, - and _, "
                         "starting with a letter, at most 30)")
    return data_dir() / "pools" / pool / "hq"


_POOL_CONFIG = {}           # {(config path, its stat, machine layer's stat): (when, Config or None)}
POOL_CONFIG_SECONDS = 5     # how long a run keeps the config it read to tell pools (a handoff asks dozens of times)


def _stat_key(path):
    try:
        st = os.stat(path)
        return (str(path), st.st_mtime_ns, st.st_size)
    except OSError:
        return (str(path), None, None)


def pool_config_cached():
    """The config for the pool wall (`inbox.pool_config`: None when there is no config file; Refused when a config naming
    pools does not load), read again when its file changed or after POOL_CONFIG_SECONDS. One read serves everything a
    run asks of it (the pool of a session, the language of the inbox hook)."""
    from . import inbox
    key = (_stat_key(config_path()), _stat_key(machine_path()))
    hit = _POOL_CONFIG.get(key)
    if hit is None or time.monotonic() - hit[0] > POOL_CONFIG_SECONDS:
        hit = (time.monotonic(), inbox.pool_config())
        _POOL_CONFIG.clear()
        _POOL_CONFIG[key] = hit
    return hit[1]


def session_pool(session, cfg=None):
    """The pool whose state tree holds `session`'s state: `cfg`'s, else the config on disk (`pool_config_cached`).
    `default` when there is no config, when it names no pools, or when the session is not in it. A config that does not
    load but names pools or profiles raises inbox.Refused: the pool cannot be told, and state is never read from a
    guess."""
    from . import pools
    if cfg is None:
        cfg = pool_config_cached()
    return (pools.pool_of(cfg, session) if cfg is not None else None) or DEFAULT_POOL


def data_dir():
    """Data herdr-kit keeps between runs that is not a declaration (releases, exercise cases)."""
    base = os.environ.get("XDG_DATA_HOME") or home() / ".local" / "share"
    return Path(base) / "herdr-kit"


def backup_dir():
    return state_dir() / "backups"


def default_hq_dir():
    """The HQ workspace unless [hq] path says otherwise: in the state dir, outside the synced config dir and the
    install's checkout (whose CLAUDE.md HQ's agent would read). One made in the config dir before 0.10.6 stays there."""
    old = config_dir() / "hq"
    return old if old.is_dir() else state_dir() / "hq"


BACKUP_MODE = 0o600
_BACKUP_FLAGS = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)


def backup(path):
    """Copy `path` into the backup dir as <name>.bak-<YYYYmmdd-HHMMSS>; returns the copy's path.

    The copy is created exclusively (O_EXCL: an existing file or a planted symlink at that name is never
    overwritten or followed; a taken name moves on to the next suffix), with mode 0600 from the first
    moment (as strict as the original when that is stricter, never looser), and is fsynced before it is
    returned. A config may hold values that others should not read."""
    path = Path(path)
    data = path.read_bytes()
    mode = BACKUP_MODE & os.stat(path).st_mode
    dest_dir = backup_dir()
    dest_dir.mkdir(parents=True, exist_ok=True)
    stem = f"{path.name}.bak-{time.strftime('%Y%m%d-%H%M%S')}"
    for n in range(1, 10_000):
        dest = dest_dir / (stem if n == 1 else f"{stem}-{n}")
        try:
            fd = os.open(dest, _BACKUP_FLAGS, BACKUP_MODE)
        except FileExistsError:
            continue
        try:
            view = memoryview(data)
            while view:
                view = view[os.write(fd, view):]
            os.fchmod(fd, mode)
            os.fsync(fd)
        except BaseException:
            os.close(fd)
            dest.unlink(missing_ok=True)
            raise
        os.close(fd)
        _fsync_dir(dest_dir)
        return dest
    raise FileExistsError(f"no free backup name for {stem} in {dest_dir}")


def _fsync_dir(d):
    """Best effort: make the new directory entry durable (not every platform allows fsync on a dir)."""
    try:
        fd = os.open(d, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def legacy_backups():
    """Backups left directly in the config dir by older versions or by hand (never moved automatically)."""
    d = config_dir()
    return sorted(p for p in d.glob("*.bak*") if p.is_file()) if d.is_dir() else []


def expand(p):
    return str(Path(os.path.expandvars(os.path.expanduser(str(p)))))


def dir_key(p):
    """The identity of a folder for comparisons: its real path (`..` and symlinks resolved, a missing tail kept).
    Compare config dirs with this, never with expand() alone; the stored string stays as the user wrote it."""
    return os.path.realpath(expand(p))


class ConfigError(Exception):
    def __init__(self, path, errors):
        self.path, self.errors = path, errors
        super().__init__(f"{path}:\n" + "\n".join(f"  - {e}" for e in errors))


@dataclass
class Tab:
    label: str
    lazy_command: str = ""
    ports: list = field(default_factory=list)   # TCP ports its command listens on; checked before it starts
    exclusive: bool = True   # do not start it while the same project's tab runs in another session


@dataclass
class Project:
    name: str
    path: str
    agents: list            # Claude-style display names, one per Agents-tab pane
    agent: str              # agent kind or "none"
    agent_args: list
    layout: str = "single"
    tabs: list = field(default_factory=list)
    builtin: bool = False
    start_prompts: dict = field(default_factory=dict)   # display name -> prompt sent on every agent (re)start
    priorities: dict = field(default_factory=dict)   # {"command", "timeout"}: the card command (priorities.py), or {}
    roles: dict = field(default_factory=dict)        # display name -> [role, ...]: whose rows of the card an agent sees
    sessions: list = field(default_factory=lambda: ["*"])   # sessions that get this workspace ("*" = every one)
    models: dict = field(default_factory=dict)   # display name -> (model, effort), each None when unset
    model_default: tuple = (None, None)   # the project's own pair over the defaults: any display not in `models`
    coordinates: str | None = None   # the pool this built-in coordinator (hq, hq-<pool>) coordinates; None for every other project
    profile: str | None = None         # the profile this project's agents start under (pin); None = placement decides (0.63.0)
    placement_pool: str | None = None  # the pool this project may be placed in; None = any pool its sessions are in (0.63.0)

    @property
    def pane_count(self):
        return 2 if self.layout == "split-right" else 1


@dataclass
class Session:
    name: str
    alias: str = ""
    env: dict = field(default_factory=dict)
    projects: list = field(default_factory=list)   # project names, resolved
    autostart: set = field(default_factory=set)
    implicit: bool = False
    profile: str = ""   # name of its Profile; always set after load()

    @property
    def is_default(self):
        return self.name == DEFAULT_SESSION


@dataclass
class Profile:
    """A [[profile]] (or the implicit one of a session without `profile`): one account's environment, in one pool.
    Sessions to profile is N:1. `env` is stored as given (path-valued keys expanded); only CLAUDE_CONFIG_DIR is checked."""
    name: str
    pool: str = "default"
    env: dict = field(default_factory=dict)
    implicit: bool = False
    providers: tuple | None = None   # `providers` as written; None when absent (0.65.0)
    kinds: tuple = ("claude",)       # resolved by the loader: the explicit list, else claude plus the kinds whose home variable is in an env

    @property
    def cdir(self):
        """The Claude config dir. Not valid for a profile without Claude: callers check `has_claude`."""
        return self.env.get("CLAUDE_CONFIG_DIR") or "~/.claude"

    @property
    def has_claude(self):
        return "claude" in self.kinds

    def accepts(self, kind):
        """True unless the profile has an explicit `providers` list that lacks `kind` (an absent list restricts nothing)."""
        return self.providers is None or kind in self.providers

    def home(self, kind, session_env=None):
        """The folder of `kind`'s account: the session's env over the profile's env over the provider's default."""
        return providers_mod.get(kind).home({**self.env, **(session_env or {})})


@dataclass
class Pool:
    """A pool: profiles of one pool may be linked (switch, handoff, inbox); a wall stands between pools."""
    name: str
    hq: bool = False                       # runs a coordinator of its own (default: only the `default` pool)
    sees: tuple = ()                       # pools an agent of this pool may see in read-only views of names
    declared: bool = True                  # False: named only by a profile, no [[pool]] table (hk doctor lists these)


@dataclass
class Watch:
    """A [[watch]] entry: `command` runs every `every` seconds; the agent is woken when its output changes."""
    name: str
    agent: str                  # <session>/<agent>
    command: list
    every: int                  # seconds
    timeout: int = 60
    heartbeat: int = 0          # 0 = never wake without a change
    cwd: str = ""
    ignore: tuple = ()          # regexes; matching output lines do not count as a change


@dataclass
class Config:
    path: Path
    exists: bool
    tab_label: str
    agent: str
    agent_args: list
    features: dict
    notifications: dict
    update: dict
    shell: dict
    hq_dir: Path
    sessions: list
    projects: list
    profiles: list = field(default_factory=list)         # Profile: explicit [[profile]] plus one implicit per config dir
    pools: list = field(default_factory=lambda: [Pool(DEFAULT_POOL, True)])   # Pool: always holds `default`
    plugins: list = field(default_factory=list)          # wanted add-on ids (catalog or custom)
    custom_plugins: list = field(default_factory=list)   # user's own [[plugin]] items
    warnings: list = field(default_factory=list)         # layers ignored or degraded (doctor, `hk config show`)
    context: dict = field(default_factory=dict)          # [context]: records of agents' context and cache
    ci_view: dict = field(default_factory=lambda: {**CI_VIEW_DEFAULTS})   # [ci_view]: hk ci view
    compact: dict = field(default_factory=dict)          # [compact]: automatic /compact (see compact.py)
    activate: dict = field(default_factory=lambda: activate_defaults())   # [activate]: hk activate classify/exercise
    restart: dict = field(default_factory=lambda: restart_defaults())     # [restart]: hk restart prompts, prechecks
    handoff: dict = field(default_factory=lambda: handoff_defaults())     # [handoff]: hk handoff prompts (0.10.0)
    ui: dict = field(default_factory=lambda: dict(UI_DEFAULTS))          # [ui]: language of the agent prompts
    priorities: dict = field(default_factory=lambda: priorities_defaults())   # [priorities]: who sees the whole card
    doctor: dict = field(default_factory=lambda: doctor_defaults())   # [doctor]: doctor's thresholds
    lanes: dict = field(default_factory=lambda: lanes_defaults())     # [lanes]: the lane governor (lanes.py)
    release: dict = field(default_factory=lambda: dict(RELEASE_DEFAULTS))  # [release]: signature policy (release.py)
    dialogs: dict = field(default_factory=lambda: dialogs_defaults())     # [dialogs]: permission-dialog sensor
    spawn_policy: dict = field(default_factory=lambda: spawn_policy_defaults())   # [spawn_policy]: subagent model (log)
    msg_policy: dict = field(default_factory=lambda: msg_policy_defaults())   # [msg_policy]: which messages wake
    inbox: dict = field(default_factory=lambda: inbox_defaults())   # [inbox]: when the daemon prompts an idle recipient
    idle_watch: dict = field(default_factory=lambda: idle_watch_defaults())   # [idle_watch]: idle watchdog (idlewatch.py)
    repo_hygiene: dict = field(default_factory=lambda: repo_hygiene_defaults())   # [repo_hygiene]: stale PRs and branches (repohygiene.py)
    alarm_bridge: dict = field(default_factory=lambda: alarm_bridge_defaults())   # [alarm_bridge]: alarm issues and failed deploys wake (alarmbridge.py)
    hook_watch: dict = field(default_factory=lambda: hook_watch_defaults())   # [hook_watch]: hooks cancelled on timeout (hookwatch.py)
    switch: dict = field(default_factory=lambda: dict(SWITCH_DEFAULTS))  # [switch]: profile switch at the limit
    placement: dict = field(default_factory=lambda: dict(PLACEMENT_DEFAULTS))   # [placement]: where a new agent starts (0.63.0)
    hq: dict = field(default_factory=lambda: {"specialists": {}, "knowledge": []})   # [hq] specialists, knowledge
    model_default: tuple = (None, None)   # [defaults] model and effort
    watches: list = field(default_factory=list)   # [[watch]] entries (Watch)
    watch_enabled: bool = True                    # [watches] enabled
    rules: list = field(default_factory=list)     # [[rules.repo]] (rules.config.RulesRepo): rules trees
    rules_refresh_minutes: int = 15               # [rules] refresh_minutes
    all_sessions: list = field(default_factory=list)   # every configured session, also those machine.toml leaves off
    hq_listed: list = field(default_factory=list)      # (session, coordinator project, its pool): named in `projects =`, left out
    #                                                  this host: the wall is a property of the whole config

    def session(self, name):
        return next((s for s in self.sessions if s.name == name), None)

    def project(self, name):
        return next((p for p in self.projects if p.name == name), None)

    def profile(self, name):
        return next((p for p in self.profiles if p.name == name), None)

    def pool(self, name):
        return next((p for p in self.pools if p.name == name), None)

    def session_projects(self, session):
        return [p for p in self.projects if p.name in session.projects]

    def hq_projects(self):
        """The built-in coordinator projects: `hq` and, on a config with several pools, `hq-<pool>` for each other pool
        that runs one."""
        return [p for p in self.projects if p.builtin and p.coordinates is not None]

    def feature(self, name):
        return self.features.get(name)


FEATURE_DEFAULTS = {"hq": False, "notifications": True, "ci_status": "auto", "window_title": True,
                    "keybindings": True, "auto_update": True, "context": True, "migrate_same_profile": True,
                    "input_guard": True}
# state_dir: where agents' context records are read (docs/context-records.md); a writer is configured to write there.
CONTEXT_DEFAULTS = {"state_dir": "~/.local/state/herdr-kit/context", "large_tokens": 100_000, "refresh_seconds": 15}
CONTEXT_TAB = "Context"
CI_TAB = "CI"
# [ci_view] (hk ci view): off by default. dispatcher_state is {path = "..."} or {command = [...]} giving the board JSON
# (the CI view design); the gh_* keys bound the on-demand GitHub calls of the detail view.
CI_VIEW_DEFAULTS = {"enabled": False, "tab": True, "refresh_seconds": 30, "dispatcher_state": {}, "data_stale_seconds": 300,
                    "stale_status_minutes": 60,
                    "slot_wait_alarm_minutes": 20, "gh_detail_ttl_seconds": 60, "gh_min_remaining": 1000, "gh_max_calls_per_hour": 120,
                    "ghost_run_hours": 24, "gh_main_refresh_seconds": 300}
CI_VIEW_MIN_TTL = 60
# `[compact] providers` by default: Claude is always on, no other kind is. Kept as a name and not written inline in
# COMPACT_GLOBAL: tests/test_layers.py and tests/test_trust_levels.py read every quoted word between square brackets in
# this file as a config key, so a literal list holding the word `claude` there would be read as a key of that name.
CLAUDE_ONLY = ("claude",)
# [compact]: global-only keys, then keys a [[compact.rule]] may override.
COMPACT_GLOBAL = {"enabled": False, "interval": 15, "verify_minutes": 10,
                  "halt_file": "~/.local/state/herdr-kit/compact/HALT",
                  # skip_focused holds back a focused pane only while the computer is in use: no keyboard or mouse
                  # input for this many minutes means nobody watches it (0: always, as before; macOS reads it).
                  "focus_idle_minutes": 0,
                  "restart_precheck_required": [],   # agent globs hk restart refuses without a restart_precheck
                  # The kinds of agent whose provider actions are open. `claude` is always on, listed or not; a
                  # [[compact.rule]] `providers` filters the rule by kind (a rule without it is for Claude alone).
                  "providers": list(CLAUDE_ONLY)}
COMPACT_RULE = {"dry_run": True, "window_tokens": 1_000_000, "soft_threshold": "60%", "hard_threshold": "80%",
                "min_idle_seconds": 120, "cooldown_minutes": 30, "skip_focused": True, "prepare_timeout_minutes": 15,
                "exclude": False, "state_file": "", "state_max_age_minutes": 20,
                "prewarm_minutes": 10, "allow_clear": True, "busy_max_minutes": 180,
                # Agent prompts: the English catalog here; load() takes them from the [ui] language's catalog.
                "prepare_template": i18n.message("compact.prepare"),
                "resume_template": i18n.message("compact.resume"),
                # After a verified /compact: one prompt to go on from the state file (since the owner's decision of
                # 2026-10-11, on by default; continue_after_compact = false turns it off).
                "continue_after_compact": True,
                "continue_template": i18n.message("compact.continue"),
                # The growth a soft compact waits for counts from the first turn after the last compact (system
                # prompt and tools included), not from the summary size. Hard is not affected.
                "first_turn_base": False,
                "focus_template": "",
                "restart_precheck": "",     # hk restart: a shell command it runs first; exit 0 = clear
                # hk restart: minutes idle before a restart; lower it for an agent its own session cron wakes
                # more often than that (it would never be idle long enough).
                "restart_min_idle_minutes": 15,
                "size_source": "record_or_transcript"}  # no record → size from the transcript; "record": leave it
SIZE_SOURCES = ("record", "record_or_transcript")
TEMPLATE_KEYS = ("agent", "session", "project", "ctx", "state_file", "state_file_latest", "now", "id")
STATE_FILE_KEYS = TEMPLATE_KEYS + ("pool",)     # `{pool}` is for `state_file` only: the pool of the agent's session


def threshold(value, window):
    """Tokens for a threshold given as tokens (int) or "N%" of the window; None when invalid."""
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    m = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*%\s*", value) if isinstance(value, str) else None
    return int(window * float(m.group(1)) / 100) if m and 0 < float(m.group(1)) <= 100 else None


def check_compact_fields(fields, where, errors):
    """Validate [compact] / [[compact.rule]] fields that are present in `fields`."""
    from datetime import datetime
    for k in ("window_tokens", "min_idle_seconds", "cooldown_minutes", "state_max_age_minutes", "prepare_timeout_minutes",
              "prewarm_minutes", "busy_max_minutes", "restart_min_idle_minutes",
              "interval", "verify_minutes"):
        if k in fields and (not isinstance(fields[k], int) or isinstance(fields[k], bool) or fields[k] <= 0):
            errors.append(f"{where}.{k} = {fields[k]!r}: use a positive whole number")
    if "focus_idle_minutes" in fields and (not isinstance(fields["focus_idle_minutes"], int)
                                           or isinstance(fields["focus_idle_minutes"], bool)
                                           or fields["focus_idle_minutes"] < 0):
        errors.append(f"{where}.focus_idle_minutes = {fields['focus_idle_minutes']!r}: use a whole number of minutes"
                      " (0 = a focused pane always holds back)")
    for k in ("enabled", "dry_run", "skip_focused", "exclude", "allow_clear", "continue_after_compact",
              "first_turn_base"):
        if k in fields and not isinstance(fields[k], bool):
            errors.append(f"{where}.{k} = {fields[k]!r}: use true or false")
    for k in ("soft_threshold", "hard_threshold"):
        if k in fields and threshold(fields[k], 1_000_000) is None:
            errors.append(f"{where}.{k} = {fields[k]!r}: use tokens (e.g. 300000) or a share of the window (e.g. \"60%\")")
    if "size_source" in fields and fields["size_source"] not in SIZE_SOURCES:
        errors.append(f"{where}.size_source = {fields['size_source']!r}: use " + " or ".join(f'"{x}"' for x in SIZE_SOURCES))
    if "restart_precheck" in fields and not isinstance(fields["restart_precheck"], str):
        errors.append(f"{where}.restart_precheck: use a shell command (exit 0 = clear to restart)")
    if "providers" in fields:
        v = fields["providers"]
        if not (isinstance(v, list) and all(isinstance(x, str) and x in providers_mod.KINDS for x in v) and len(set(v)) == len(v)):
            label = "[compact].providers" if where == "compact" else f"{where}.providers"
            errors.append(f"{label} = {v!r}: use a list of {', '.join(providers_mod.KINDS)}")
    req = fields.get("restart_precheck_required", [])
    if not isinstance(req, list) or not all(isinstance(x, str) for x in req):
        errors.append(f"{where}.restart_precheck_required: use a list of agent names or globs")
    for k in ("state_file", "halt_file"):
        if k in fields and not isinstance(fields[k], str):
            errors.append(f"{where}.{k}: use a path (a glob for state_file)")
    sample = {k: "x" for k in TEMPLATE_KEYS} | {"now": datetime.now()}
    if "continue_template" in fields and (not isinstance(fields["continue_template"], str)
                                          or not fields["continue_template"].strip()):
        errors.append(f"{where}.continue_template: empty; write a text, or turn the step off with "
                      "continue_after_compact = false")
    for k in ("prepare_template", "resume_template", "continue_template", "focus_template", "state_file"):
        if k in fields:
            keys = STATE_FILE_KEYS if k == "state_file" else TEMPLATE_KEYS
            try:
                str(fields[k]).format(**(sample | {"pool": "x"} if k == "state_file" else sample))
            except (KeyError, IndexError, ValueError) as e:
                names = ", ".join("{" + n + "}" for n in keys)
                errors.append(f"{where}.{k}: bad placeholder ({e}); use {names}, and {{{{ }}}} for a literal brace")


def compact_defaults(lang=i18n.DEFAULT):
    """COMPACT_RULE with the agent prompts of `lang` (English when the catalog lacks one)."""
    return {**COMPACT_RULE, "prepare_template": i18n.message("compact.prepare", lang),
            "resume_template": i18n.message("compact.resume", lang),
            "continue_template": i18n.message("compact.continue", lang)}


def load_compact(raw, errors, lang=i18n.DEFAULT):
    st = dict(raw.get("compact", {}))
    rules = st.pop("rule", [])
    for d in [st] + [r for r in rules if isinstance(r, dict)]:
        if "state_request_template" in d:      # 0.6.0 name
            d.setdefault("prepare_template", d.pop("state_request_template"))
    known = set(COMPACT_GLOBAL) | set(COMPACT_RULE)
    unknown = set(st) - known
    if unknown:
        errors.append(f"[compact]: unknown key(s) {', '.join(sorted(unknown))}")
    check_compact_fields(st, "compact", errors)
    out = {**COMPACT_GLOBAL, **compact_defaults(lang), **{k: v for k, v in st.items() if k in known}, "rules": []}
    out["halt_file"] = expand(out["halt_file"])
    if isinstance(out["providers"], list):     # a value that is not a list is already in `errors`; it stays as written
        out["providers"] = list(out["providers"])
    for i, r in enumerate(rules if isinstance(rules, list) else []):
        where = f"compact.rule[{i}]"
        bad = set(r) - set(COMPACT_RULE) - {"agents", "sessions", "providers"}
        if bad:
            errors.append(f"{where}: unknown or global-only key(s) {', '.join(sorted(bad))}")
        for k in ("agents", "sessions"):
            if k in r and (not isinstance(r[k], list) or not all(isinstance(x, str) for x in r[k])):
                errors.append(f"{where}.{k}: use a list of names or globs")
        check_compact_fields(r, where, errors)
        out["rules"].append({k: v for k, v in r.items() if k in COMPACT_RULE or k in ("agents", "sessions", "providers")})
    return out


# [activate] and [restart] are top-level sections that older herdr-kit ignores. Their defaults stay defined next to
# the code that uses them (rollout.py, restart.py, prechecks.py) and are neutral: no marketplace, no plugin
# config folder, no prechecks; this module only merges and validates.
PRECHECK_STR = ("label", "dir_message", "json_list", "json_null", "item_field", "item_noun", "ok_message", "until",
                "fallback")
PRECHECK_LISTS = ("command", "dir_files", "expect_lines", "item_deny", "all")
PRECHECK_KEYS = set(PRECHECK_STR) | set(PRECHECK_LISTS) | {"timeout"}
RESTART_TEMPLATE_KEYS = TEMPLATE_KEYS + ("why", "state_section")
_HANDOFF_KEYS = TEMPLATE_KEYS + ("state_section", "from_session", "to_session")
# Placeholders per [handoff] key: {why} exists only when a handoff is cancelled, and a cancelled handoff has no
# agreed state file and asks for no answer ({id}).
HANDOFF_TEMPLATE_KEYS = {
    "prepare_template": _HANDOFF_KEYS, "resume_template": _HANDOFF_KEYS, "resume_tail_template": _HANDOFF_KEYS,
    "prepare_fresh_template": _HANDOFF_KEYS, "fresh_template": _HANDOFF_KEYS + ("transcript",),
    "cancel_template": tuple(k for k in _HANDOFF_KEYS if k not in ("state_file", "state_file_latest", "id")) + ("why",),
}


def activate_defaults():
    """Empty values mean "not set": no marketplace filter, no plugin config copied into an exercise."""
    from . import rollout     # late import: rollout -> compact -> config
    d = rollout.PLUGIN_CONFIG_DIR
    return {"marketplace": rollout.MARKETPLACE, "plugin_config_dir": expand(d) if d else ""}


def restart_defaults(lang=i18n.DEFAULT):
    from . import prechecks, restart    # late import: restart -> config
    return {**restart.defaults(lang), "prechecks": {k: dict(v) for k, v in prechecks.BUILTIN.items()}}


def handoff_defaults(lang=i18n.DEFAULT):
    from . import handoff    # late import, as for [restart]
    return handoff.defaults(lang)


# [ui]: how herdr-kit speaks. `language` picks the catalog (i18n.py, locales/) of the agent prompts. It is a
# user key: an include file cannot set it (the prompts go to running agents), nor can the machine file.
UI_DEFAULTS = {"language": i18n.DEFAULT}
LANGUAGE_WARNING = "ui.language = "      # how a missing-translation warning starts (hk doctor shows it as `language`)


def load_ui(raw, errors, warnings):
    out = dict(UI_DEFAULTS)
    st = raw.get("ui", {})
    if not isinstance(st, dict):
        errors.append("[ui]: use a table")
        return out
    unknown = set(st) - set(UI_DEFAULTS)
    if unknown:
        errors.append(f"[ui]: unknown key(s) {', '.join(sorted(unknown))}")
    if "language" in st:
        lang, langs = st["language"], i18n.available()
        if lang in langs:
            out["language"] = lang
        else:
            errors.append(f"ui.language = {lang!r}: use one of {', '.join(repr(x) for x in langs)}")
    gaps = i18n.missing(out["language"])
    if gaps:
        warnings.append(f"{LANGUAGE_WARNING}{out['language']!r}: no translation for {', '.join(gaps)}; "
                        "those messages are in English")
    return out


# [priorities] (since 0.25.0): which roles see the whole priorities card, not only their own rows. A user key: the
# card goes into every agent's context, so only the user's own file decides who sees all of it.
PRIORITIES_FULL_VIEW = ["coordinator", "hq"]
PRIORITIES_TIMEOUT = 10
PRIORITIES_TIMEOUT_MAX = 50     # seconds; the hook has to answer within Claude Code's own limit


def valid_priorities_timeout(t):
    """True for a whole number of seconds in 1..PRIORITIES_TIMEOUT_MAX (a bool is not a number)."""
    return isinstance(t, int) and not isinstance(t, bool) and 1 <= t <= PRIORITIES_TIMEOUT_MAX


def valid_role(r):
    """True for a role name: a string with something other than whitespace in it."""
    return isinstance(r, str) and bool(r.strip())



def priorities_defaults():
    return {"full_view_roles": list(PRIORITIES_FULL_VIEW)}


def load_ci_view(raw, errors, warnings):
    out = {**CI_VIEW_DEFAULTS}
    st = raw.get("ci_view", {})
    if not isinstance(st, dict):
        errors.append("[ci_view]: use a table")
        return out
    unknown = set(st) - set(out)
    if unknown:
        errors.append(f"[ci_view]: unknown key(s) {', '.join(sorted(map(str, unknown)))}")
    for k in ("enabled", "tab"):
        if k in st:
            if isinstance(st[k], bool):
                out[k] = st[k]
            else:
                errors.append(f"ci_view.{k} = {st[k]!r}: use true or false")
    for k in ("refresh_seconds", "data_stale_seconds", "stale_status_minutes", "slot_wait_alarm_minutes", "gh_detail_ttl_seconds", "gh_min_remaining",
              "gh_max_calls_per_hour", "ghost_run_hours"):
        if k in st:
            if isinstance(st[k], int) and not isinstance(st[k], bool) and st[k] > 0:
                out[k] = st[k]
            else:
                errors.append(f"ci_view.{k} = {st[k]!r}: use a positive whole number")
    if "gh_main_refresh_seconds" in st:      # 0 turns the automatic check of main off (m still asks once)
        v = st["gh_main_refresh_seconds"]
        if isinstance(v, int) and not isinstance(v, bool) and (v == 0 or v >= CI_VIEW_MIN_TTL):
            out["gh_main_refresh_seconds"] = v
        else:
            errors.append(f"ci_view.gh_main_refresh_seconds = {v!r}: use 0 (only on m) or a whole number of {CI_VIEW_MIN_TTL} seconds or more")
    if out["gh_detail_ttl_seconds"] < CI_VIEW_MIN_TTL:
        warnings.append(f"ci_view.gh_detail_ttl_seconds = {out['gh_detail_ttl_seconds']}: raised to {CI_VIEW_MIN_TTL} (the shared GitHub token)")
        out["gh_detail_ttl_seconds"] = CI_VIEW_MIN_TTL
    ds = st.get("dispatcher_state", {})
    if ds:
        if isinstance(ds, dict) and set(ds) == {"path"} and isinstance(ds["path"], str) and ds["path"]:
            out["dispatcher_state"] = {"path": expand(ds["path"])}
        elif (isinstance(ds, dict) and set(ds) == {"command"} and isinstance(ds["command"], list) and ds["command"]
              and all(isinstance(a, str) and a for a in ds["command"])):
            out["dispatcher_state"] = {"command": [expand(ds["command"][0]), *ds["command"][1:]]}
        else:
            errors.append('ci_view.dispatcher_state: use { path = "..." } or { command = ["...", ...] }')
    return out


def load_priorities(raw, errors):
    out = priorities_defaults()
    st = raw.get("priorities", {})
    if not isinstance(st, dict):
        errors.append("[priorities]: use a table")
        return out
    unknown = set(st) - set(out)
    if unknown:
        errors.append(f"[priorities]: unknown key(s) {', '.join(sorted(map(str, unknown)))}")
    if "full_view_roles" in st:
        roles = st["full_view_roles"]
        if isinstance(roles, list) and all(isinstance(r, str) and r.strip() for r in roles):
            out["full_view_roles"] = list(roles)
        else:
            errors.append("priorities.full_view_roles: use a list of non-empty strings")
    return out


# [doctor] (since 0.40.0): doctor's thresholds. A user key: what counts as a warning on this machine is your choice.
DOCTOR_MIN_FREE_GIB = 20


def doctor_defaults():
    return {"min_free_gib": DOCTOR_MIN_FREE_GIB}


def load_doctor(raw, errors):
    out = doctor_defaults()
    st = raw.get("doctor", {})
    if not isinstance(st, dict):
        errors.append("[doctor]: use a table")
        return out
    unknown = set(st) - set(out)
    if unknown:
        errors.append(f"[doctor]: unknown key(s) {', '.join(sorted(map(str, unknown)))}")
    if "min_free_gib" in st:
        n = st["min_free_gib"]
        if isinstance(n, int) and not isinstance(n, bool) and n >= 0:
            out["min_free_gib"] = n
        else:
            errors.append("doctor.min_free_gib: use a whole number of GiB, 0 or more (0: no check)")
    return out


# [lanes] (since 0.41.0): the lane governor (lanes.py). A user key: what this machine's daemon reprioritises.
def lanes_protect_default(lock_dir):
    """The owner.json of the exclusive lock in `lock_dir`: what the governor protects unless [lanes] protect says."""
    return [os.path.join(lock_dir, "heavy-lane.lock", "owner.json")]


def lanes_defaults():
    from .lanes import DEFAULT_PATTERNS
    lock_dir = str(state_dir() / "lanes")
    return {"enabled": False, "dry_run": True, "patterns": list(DEFAULT_PATTERNS),
            "protect": lanes_protect_default(lock_dir), "lock_dir": lock_dir, "held_env": [], "owner_env": [],
            "priority_prefixes": ["promote:"], "priority_yield_max_min": 45, "light_slots": 2, "light_held_env": [],
            "heavy_patterns": [], "gates": [],
            "headroom": {"swap_pct": 90, "free_pct": 20, "override_env": [], "reason_env": [], "on_block": "refuse"},
            "pressure": {"free_pct": 10, "disk_pct": 3, "disk_min_gib": 16, "volume": "", "override_env": [],
                         "reason_env": [], "on_block": "refuse"}}


ENV_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
GATE_NAMES = ("headroom", "pressure")


def _env_names(value):
    return isinstance(value, list) and all(isinstance(x, str) and ENV_NAME_RE.fullmatch(x) for x in value)


def _gate_entry(entry):
    """A built-in gate name, or {command = [argv...]} for a project's own check."""
    if isinstance(entry, str):
        return entry in GATE_NAMES
    if not isinstance(entry, dict) or set(entry) != {"command"}:
        return False
    argv = entry["command"]
    return isinstance(argv, list) and bool(argv) and all(isinstance(x, str) and x for x in argv)


def _load_gate(name, value, out, errors):
    """[lanes.headroom] / [lanes.pressure] over the defaults in `out`."""
    if not isinstance(value, dict):
        errors.append(f"[lanes.{name}]: use a table")
        return
    unknown = set(value) - set(out)
    if unknown:
        errors.append(f"[lanes.{name}]: unknown key(s) {', '.join(sorted(map(str, unknown)))}")
    for key, v in value.items():
        if key not in out:
            continue
        if key in ("override_env", "reason_env"):
            ok, message = _env_names(v), "use a list of environment variable names"
        elif key == "on_block":
            ok, message = v in ("refuse", "wait"), 'use "refuse" or "wait"'
        elif key == "volume":
            ok, message = isinstance(v, str), "use a path"
            v = os.path.expanduser(v) if ok else v
        else:
            top = None if key == "disk_min_gib" else 100
            ok = isinstance(v, int) and not isinstance(v, bool) and v >= 0 and (top is None or v <= top)
            message = "use a whole number" + (" of GiB, 0 or more" if top is None else " from 0 to 100")
        if ok:
            out[key] = list(v) if isinstance(v, list) else v
        else:
            errors.append(f"lanes.{name}.{key}: {message}")


def load_lanes(raw, errors):
    out = lanes_defaults()
    st = raw.get("lanes", {})
    if not isinstance(st, dict):
        errors.append("[lanes]: use a table")
        return out
    unknown = set(st) - set(out)
    if unknown:
        errors.append(f"[lanes]: unknown key(s) {', '.join(sorted(map(str, unknown)))}")
    for key in ("enabled", "dry_run"):
        if key in st:
            if isinstance(st[key], bool):
                out[key] = st[key]
            else:
                errors.append(f"lanes.{key}: use true or false")
    for key in ("patterns", "heavy_patterns"):
        if key not in st:
            continue
        pats = st[key]
        if not isinstance(pats, list) or not all(isinstance(x, str) and x for x in pats):
            errors.append(f"lanes.{key}: use a list of regular expressions")
            continue
        bad = []
        for x in pats:
            try:
                re.compile(x)
            except re.error:
                bad.append(x)
        if bad:
            errors.append(f"lanes.{key}: not a regular expression: {', '.join(bad)}")
        else:
            out[key] = list(pats)
    if "lock_dir" in st:
        if isinstance(st["lock_dir"], str) and st["lock_dir"]:
            out["lock_dir"] = os.path.expanduser(st["lock_dir"])
            out["protect"] = lanes_protect_default(out["lock_dir"])
        else:
            errors.append("lanes.lock_dir: use a directory path")
    for key in ("held_env", "owner_env", "light_held_env"):
        if key in st:
            names = st[key]
            if isinstance(names, list) and all(isinstance(x, str) and ENV_NAME_RE.fullmatch(x) for x in names):
                out[key] = list(names)
            else:
                errors.append(f"lanes.{key}: use a list of environment variable names")
    if "priority_prefixes" in st:
        prefixes = st["priority_prefixes"]
        if isinstance(prefixes, list) and all(isinstance(x, str) and x for x in prefixes):
            out["priority_prefixes"] = list(prefixes)
        else:
            errors.append("lanes.priority_prefixes: use a list of non-empty strings")
    for key, floor, message in (("priority_yield_max_min", 0, "use a whole number of minutes, 0 or more"),
                                ("light_slots", 1, "use a whole number, 1 or more")):
        if key in st:
            n = st[key]
            if isinstance(n, int) and not isinstance(n, bool) and n >= floor:
                out[key] = n
            else:
                errors.append(f"lanes.{key}: {message}")
    if "gates" in st:
        gates = st["gates"]
        if isinstance(gates, list) and all(_gate_entry(x) for x in gates):
            out["gates"] = list(gates)
        else:
            errors.append('lanes.gates: use a list of "headroom", "pressure" or {command = ["path", "arg"]}')
    for name in GATE_NAMES:
        if name in st:
            _load_gate(name, st[name], out[name], errors)
    if "protect" in st:
        paths = st["protect"]
        if isinstance(paths, list) and all(isinstance(x, str) and x for x in paths):
            out["protect"] = [os.path.expanduser(x) for x in paths]
        else:
            errors.append("lanes.protect: use a list of paths to owner.json files")
    return out


# [[watch]] (since 0.26.0): a script the daemon runs every N seconds. A user key: it is a command the daemon runs.
WATCH_KEYS = {"name", "agent", "command", "every", "timeout", "heartbeat", "cwd", "ignore"}
WATCH_NAME_RE = re.compile(r"[a-z0-9][a-z0-9_-]*")
WATCH_EVERY_MIN = 60
WATCH_TIMEOUT = 60          # default timeout, seconds; at most every - 1
WATCH_TIMEOUT_MIN = 1


def load_hq(hq_cfg, errors):
    """[hq] specialists (topic -> agent) and knowledge ([{name, how}]) for `hk map`; both optional."""
    out = {"specialists": {}, "knowledge": []}
    spec = hq_cfg.get("specialists", {})
    if not isinstance(spec, dict):
        errors.append("hq.specialists: use a table of topic = \"agent\"")
        spec = {}
    for topic, agent in spec.items():
        if isinstance(agent, str) and agent.strip():
            out["specialists"][topic] = agent
        else:
            errors.append(f"hq.specialists.{topic} = {agent!r}: use an agent name")
    know = hq_cfg.get("knowledge", [])
    if not isinstance(know, list):
        errors.append("hq.knowledge: use a list of { name, how }")
        know = []
    for i, k in enumerate(know):
        if (isinstance(k, dict) and all(isinstance(k.get(f), str) and k[f].strip() for f in ("name", "how"))
                and set(k) <= {"name", "how"}):
            out["knowledge"].append({"name": k["name"], "how": k["how"]})
        else:
            errors.append(f"hq.knowledge[{i}]: use {{ name = \"…\", how = \"…\" }}")
    return out


def parse_duration(v):
    """Seconds of "30s", "5m" or "6h" (a whole number and one unit); None for anything else."""
    m = re.fullmatch(r"(\d+)([smh])", v) if isinstance(v, str) else None
    return int(m.group(1)) * {"s": 1, "m": 60, "h": 3600}[m.group(2)] if m else None


def load_watches(raw, errors):
    """([Watch, ...], enabled) from [[watch]] and [watches]."""
    from . import inbox          # inbox imports config
    enabled, st = True, raw.get("watches", {})
    if not isinstance(st, dict):
        errors.append("[watches]: use a table")
    else:
        if set(st) - {"enabled"}:
            errors.append(f"[watches]: unknown key(s) {', '.join(sorted(map(str, set(st) - {'enabled'})))}")
        if "enabled" in st:
            if isinstance(st["enabled"], bool):
                enabled = st["enabled"]
            else:
                errors.append("watches.enabled: use true or false")
    items = raw.get("watch", [])
    if not isinstance(items, list):
        errors.append("watch: use [[watch]] entries")
        return [], enabled
    out, seen = [], set()
    for i, w in enumerate(items):
        if not isinstance(w, dict):
            errors.append(f"watch[{i}]: use a table")
            continue
        name = w.get("name")
        if not isinstance(name, str) or not WATCH_NAME_RE.fullmatch(name):
            errors.append(f"watch[{i}].name: use lower-case letters, digits, _ and - (starting with a letter or digit)")
            continue
        if name in seen:
            errors.append(f"watch.{name}: duplicate name")
            continue
        seen.add(name)
        where, bad = f"watch.{name}", False

        def err(msg, where=where):
            nonlocal bad
            bad = True
            errors.append(f"{where}.{msg}")
        unknown = set(w) - WATCH_KEYS
        if unknown:
            errors.append(f"{where}: unknown key(s) {', '.join(sorted(map(str, unknown)))}")
            bad = True
        agent = w.get("agent")
        try:
            if not isinstance(agent, str) or "/" not in agent:
                raise inbox.InboxError("use <session>/<agent>")
            inbox.address(agent)
        except inbox.InboxError as e:
            err(f"agent: {e}")
        cmd = w.get("command")
        if not (isinstance(cmd, list) and cmd and all(isinstance(c, str) and c for c in cmd)):
            err("command: use a non-empty list of non-empty strings (argv, no shell)")
        durations = {}
        for key, default in (("every", None), ("timeout", -1), ("heartbeat", 0)):
            if key not in w:
                if default is None:
                    err(f"{key}: required, e.g. \"5m\"")
                durations[key] = default
                continue
            durations[key] = parse_duration(w[key])
            if durations[key] is None:
                err(f"{key}: use a string like \"30s\", \"5m\" or \"6h\"")
        every, timeout, heartbeat = durations["every"], durations["timeout"], durations["heartbeat"]
        if timeout == -1:       # not given: 60 s, or just under every when that is shorter (Ruling 10)
            timeout = min(WATCH_TIMEOUT, every - 1) if every is not None else None
        elif timeout is not None and timeout < WATCH_TIMEOUT_MIN:
            err(f"timeout: at least {WATCH_TIMEOUT_MIN} s")
        if every is not None and every < WATCH_EVERY_MIN:
            err(f"every: at least {WATCH_EVERY_MIN} s")
        elif every is not None and timeout is not None and timeout >= every:
            err("timeout must be shorter than every")
        if heartbeat and every is not None and heartbeat < every:
            err("heartbeat: 0 or at least every")
        cwd = w.get("cwd", "")
        if not isinstance(cwd, str):
            err("cwd: use a string")
        ignore = w.get("ignore", [])
        if not (isinstance(ignore, list) and all(isinstance(p, str) for p in ignore)):
            err("ignore: use a list of regular expressions")
        else:
            for pat in ignore:
                try:
                    re.compile(pat)
                except re.error as e:
                    err(f"ignore: {pat!r} is not a regular expression ({e})")
        if not bad:
            out.append(Watch(name, agent, list(cmd), every, timeout, heartbeat, cwd, tuple(ignore)))
    return out, enabled


# [release]: how `hk compact install --release-file` treats signatures. repository = "" means the repository of the
# running release (release.default_repository); require_signature = false keeps unsigned archives installable.
RELEASE_DEFAULTS = {"repository": "", "require_signature": False}


def dialogs_defaults():
    """[dialogs] (since 0.10.3): off by default, so an absent section keeps the daemon from reading panes."""
    return {"watch": False, "report_to": "hq", "corpus": expand("~/.local/state/herdr-kit/dialogs.jsonl"),
            "retention_days": 30}


# [switch] (0.13.0): when the compact daemon moves a session to another Claude profile at the weekly limit
# (switch.py). Off by default; "report" logs what it would do.
SWITCH_DEFAULTS = {"enabled": False, "mode": "report", "at": 99, "target_max": 95, "min_headroom": 20,
                   "sessions": [], "candidates": [], "cooldown_minutes": 60, "max_switches_per_day": 2,
                   "probe_minutes": 3, "retries": 2, "trigger_max_age_minutes": 20}
SWITCH_PCT = ("at", "target_max", "min_headroom")
SWITCH_COUNTS = {"cooldown_minutes": 1, "max_switches_per_day": 1, "probe_minutes": 1, "retries": 0,
                 "trigger_max_age_minutes": 1}


def load_switch(raw, errors, session_names):
    out = {k: (list(v) if isinstance(v, list) else v) for k, v in SWITCH_DEFAULTS.items()}
    st = raw.get("switch", {})
    if not isinstance(st, dict):
        errors.append("[switch]: use a table")
        return out
    unknown = set(st) - set(out)
    if unknown:
        errors.append(f"[switch]: unknown key(s) {', '.join(sorted(unknown))}")
    whole = lambda v: isinstance(v, int) and not isinstance(v, bool)   # noqa: E731
    for k in sorted(set(st) & set(out)):
        v = st[k]
        if k == "enabled":
            ok = isinstance(v, bool)
            hint = "use true or false"
        elif k == "mode":
            ok = v in ("report", "act")
            hint = 'use "report" or "act"'
        elif k in SWITCH_PCT:
            ok = whole(v) and 1 <= v <= 100
            hint = "use a whole percent from 1 to 100"
        elif k in SWITCH_COUNTS:
            ok = whole(v) and v >= SWITCH_COUNTS[k]
            hint = f"use a whole number of at least {SWITCH_COUNTS[k]}"
        else:       # sessions, candidates
            ok = isinstance(v, list) and all(isinstance(x, str) and x in session_names for x in v)
            hint = "use a list of [[session]] names"
        if ok:
            out[k] = list(v) if isinstance(v, list) else v
        else:
            errors.append(f"switch.{k} = {v!r}: {hint}")
    return out


# [placement] (0.63.0): where a new agent starts when more than one session could run it. "off" keeps the choice as
# before, "report" says what it would choose and still starts as before, "act" starts where placement chooses.
PLACEMENT_MODES = ("off", "report", "act")
PLACEMENT_DEFAULTS = {"mode": "report", "history_days": 30}


def load_placement(raw, errors):
    out = dict(PLACEMENT_DEFAULTS)
    st = raw.get("placement", {})
    if not isinstance(st, dict):
        errors.append("[placement]: use a table")
        return out
    unknown = set(st) - set(out)
    if unknown:
        errors.append(f"[placement]: unknown key(s) {', '.join(sorted(map(str, unknown)))}")
    if "mode" in st:
        v = st["mode"]
        if isinstance(v, str) and v in PLACEMENT_MODES:
            out["mode"] = v
        else:
            errors.append(f"placement.mode = {v!r}: use \"off\", \"report\" or \"act\"")
    if "history_days" in st:
        v = st["history_days"]
        if isinstance(v, int) and not isinstance(v, bool) and v >= 1:
            out["history_days"] = v
        else:
            errors.append(f"placement.history_days = {v!r}: use a whole number of days, 1 or more")
    return out


def load_dialogs(raw, errors):
    out = dialogs_defaults()
    st = raw.get("dialogs", {})
    if not isinstance(st, dict):
        errors.append("[dialogs]: use a table")
        return out
    unknown = set(st) - set(out)
    if unknown:
        errors.append(f"[dialogs]: unknown key(s) {', '.join(sorted(unknown))}")
    if "watch" in st:
        if isinstance(st["watch"], bool):
            out["watch"] = st["watch"]
        else:
            errors.append(f"dialogs.watch = {st['watch']!r}: use true or false")
    if "report_to" in st:
        v = st["report_to"]
        if isinstance(v, str) and (v == "" or re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", v)):
            out["report_to"] = v
        else:
            errors.append(f"dialogs.report_to = {v!r}: use an agent name, or \"\" to only write the corpus")
    if "corpus" in st:
        v = st["corpus"]
        if isinstance(v, str) and v.strip():
            out["corpus"] = expand(v)
        else:
            errors.append("dialogs.corpus: use a non-empty path")
    if "retention_days" in st:
        v = st["retention_days"]
        if isinstance(v, int) and not isinstance(v, bool) and v >= 1:
            out["retention_days"] = v
        else:
            errors.append(f"dialogs.retention_days = {v!r}: use a whole number of days, 1 or more")
    return out


def load_release(raw, errors):
    from . import release     # late import, as for the other sections
    out = dict(RELEASE_DEFAULTS)
    st = raw.get("release", {})
    if not isinstance(st, dict):
        errors.append("[release]: use a table")
        return out
    unknown = set(st) - set(out)
    if unknown:
        errors.append(f"[release]: unknown key(s) {', '.join(sorted(unknown))}")
    if "repository" in st:
        r = st["repository"]
        if isinstance(r, str) and (r == "" or release.REPOSITORY.fullmatch(r)):
            out["repository"] = r
        else:
            errors.append(f"release.repository = {r!r}: use a GitHub owner/name, e.g. \"example/herdr-kit\"")
    if "require_signature" in st:
        v = st["require_signature"]
        if isinstance(v, bool):
            out["require_signature"] = v
        else:
            errors.append(f"release.require_signature = {v!r}: use true or false")
    return out


def load_activate(raw, errors):
    out = activate_defaults()
    st = raw.get("activate", {})
    if not isinstance(st, dict):
        errors.append("[activate]: use a table")
        return out
    unknown = set(st) - set(out)
    if unknown:
        errors.append(f"[activate]: unknown key(s) {', '.join(sorted(unknown))}")
    if "marketplace" in st:
        m = st["marketplace"]
        if isinstance(m, str) and (m == "" or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}", m)):
            out["marketplace"] = m
        else:
            errors.append(f"activate.marketplace = {m!r}: use a marketplace name (the part after @ in a plugin id), "
                          "or \"\" for every marketplace")
    if "plugin_config_dir" in st:
        d = st["plugin_config_dir"]
        if isinstance(d, str) and d.startswith("~/") and d.strip("~/"):
            out["plugin_config_dir"] = expand(d)
        elif d == "":
            out["plugin_config_dir"] = ""
        else:
            errors.append(f"activate.plugin_config_dir = {d!r}: use a folder under the home folder, "
                          "written with ~/ (e.g. \"~/.config/acme\"), or \"\" for none")
    return out


def check_precheck(name, spec, names, errors):
    where = f"restart.prechecks.{name}"
    if not re.fullmatch(r"[a-z][a-z0-9_-]{0,31}", name):
        errors.append(f"{where}: use a name of lowercase letters, digits, - and _ (max 32)")
    if not isinstance(spec, dict):
        errors.append(f"{where}: use a table")
        return
    bad = set(spec) - PRECHECK_KEYS
    if bad:
        errors.append(f"{where}: unknown key(s) {', '.join(sorted(bad))}")
    for k in PRECHECK_STR:
        if k in spec and not isinstance(spec[k], str):
            errors.append(f"{where}.{k}: use a string")
    for k in PRECHECK_LISTS:
        if k in spec and (not isinstance(spec[k], list) or not all(isinstance(x, str) for x in spec[k])):
            errors.append(f"{where}.{k}: use a list of strings")
    t = spec.get("timeout", 60)
    if not isinstance(t, int) or isinstance(t, bool) or t <= 0:
        errors.append(f"{where}.timeout = {t!r}: use a positive whole number of seconds")
    if ("all" in spec) == ("command" in spec):
        errors.append(f"{where}: set either command (an argv list) or all (names of other checks)")
    elif "command" in spec and not spec["command"]:
        errors.append(f"{where}.command: use a non-empty argv list, e.g. [\"./status.sh\", \"--json\"]")
    group = spec.get("all") if isinstance(spec.get("all"), list) else []
    for n in group:
        if n not in names:
            errors.append(f"{where}.all: unknown check {n!r}")
        elif "all" in names[n]:
            errors.append(f"{where}.all: {n!r} is itself a group; list plain checks only")
    if "expect_lines" in spec and any(k.startswith(("json_", "item_")) for k in spec):
        errors.append(f"{where}: use expect_lines or json_*/item_* keys, not both")
    if ("item_field" in spec) != ("json_list" in spec):
        errors.append(f"{where}: item_field and json_list go together")
    check_until(name, spec, names, where, errors)


def check_until(name, spec, names, where, errors):
    """`until` (a local date or date and time) and `fallback` (the check that runs from then on) go together."""
    if ("until" in spec) != ("fallback" in spec):
        errors.append(f"{where}: until and fallback go together")
        return
    if "until" not in spec or not isinstance(spec["until"], str) or not isinstance(spec["fallback"], str):
        return
    from datetime import datetime
    try:
        if datetime.fromisoformat(spec["until"]).tzinfo is not None:
            errors.append(f"{where}.until = {spec['until']!r}: use a local date or date and time without a time zone")
    except ValueError:
        errors.append(f"{where}.until = {spec['until']!r}: use a local date or date and time, e.g. \"2026-10-30\"")
    fb = spec["fallback"]
    if fb == name:
        errors.append(f"{where}.fallback: cannot be the check itself")
    elif fb not in names:
        errors.append(f"{where}.fallback: unknown check {fb!r}")
    elif isinstance(names[fb], dict) and "until" in names[fb]:
        errors.append(f"{where}.fallback: {fb!r} itself expires; fall back to a check without until")
    elif reaches(names, fb, name):
        errors.append(f"{where}.fallback: {fb!r} leads back to {name!r} (a cycle)")


def reaches(names, start, target):
    """True when `target` is reached from `start` through group members and fallbacks."""
    seen, todo = set(), [start]
    while todo:
        n = todo.pop()
        if n == target:
            return True
        if n in seen or not isinstance(names.get(n), dict):
            continue
        seen.add(n)
        spec = names[n]
        todo += [x for x in spec.get("all", []) if isinstance(x, str)] + [spec.get("fallback")] * ("fallback" in spec)
    return False


def load_restart(raw, errors, lang=i18n.DEFAULT):
    from datetime import datetime
    out = restart_defaults(lang)
    st = raw.get("restart", {})
    if not isinstance(st, dict):
        errors.append("[restart]: use a table")
        return out
    keys = set(out) - {"prechecks"}
    unknown = set(st) - keys - {"prechecks"}
    if unknown:
        errors.append(f"[restart]: unknown key(s) {', '.join(sorted(unknown))}")
    sample = {k: "x" for k in RESTART_TEMPLATE_KEYS} | {"now": datetime.now()}
    for k in sorted(keys & set(st)):
        v = st[k]
        if not isinstance(v, str) or not v.strip():
            errors.append(f"restart.{k}: use a non-empty string")
            continue
        if k.endswith("_template"):
            allowed = (("age_days",) if k == "age_reason_template"
                       else RESTART_TEMPLATE_KEYS + ("transcript",) if k == "fresh_template" else RESTART_TEMPLATE_KEYS)
            try:
                v.format(**({"age_days": "7.0"} if k == "age_reason_template"
                            else sample | {"transcript": "x"} if k == "fresh_template" else sample))
            except (KeyError, IndexError, ValueError) as e:
                names = ", ".join("{" + n + "}" for n in allowed)
                errors.append(f"restart.{k}: bad placeholder ({e}); use {names}, and {{{{ }}}} for a literal brace")
                continue
        out[k] = v
    user = st.get("prechecks", {})
    if not isinstance(user, dict):
        errors.append("[restart.prechecks]: use tables [restart.prechecks.<name>]")
        user = {}
    merged = {**out["prechecks"], **{k: v for k, v in user.items() if isinstance(v, dict)}}
    for name, spec in user.items():
        check_precheck(name, spec, merged, errors)
    out["prechecks"] = merged
    return out


def inbox_defaults():
    return {"idle_nudge_minutes": 15}


def load_inbox(raw, errors):
    """[inbox] (since 0.55.0): `idle_nudge_minutes`, how long an unread `hk inbox` message may wait in the mailbox of
    an idle agent before the daemon prompts it with the message (an idle agent takes no turn, so it never reads
    its mailbox); 0 switches it off."""
    out = inbox_defaults()
    st = raw.get("inbox", {})
    if not isinstance(st, dict):
        errors.append("[inbox]: use a table")
        return out
    unknown = set(st) - set(out)
    if unknown:
        errors.append(f"[inbox]: unknown key(s) {', '.join(sorted(unknown))}")
    if "idle_nudge_minutes" in st:
        v = st["idle_nudge_minutes"]
        if isinstance(v, int) and not isinstance(v, bool) and v >= 0:
            out["idle_nudge_minutes"] = v
        else:
            errors.append("inbox.idle_nudge_minutes: use a whole number of minutes, 0 or more (0 = off)")
    return out


IDLE_WATCH_MESSAGE = "[wake:REQUEST] WIP 0 since {since}: idle with no open PR of your own, take the next work package"
IDLE_WATCH_AGENT_KEYS = {"name", "message", "pr_branch", "pr_branch_not", "pr_authors"}
IDLE_WATCH_AUTHOR_RE = re.compile(r"(?:app/)?[A-Za-z0-9][A-Za-z0-9_-]{0,38}")    # a login, or a GitHub App


def idle_watch_defaults():
    return {"enabled": False, "idle_minutes": 20, "wakes_before_alarm": 2, "notify": "hq", "agents": []}


def load_idle_watch(raw, errors):
    """[idle_watch] (since 0.60.0): the daemon wakes a named agent that sat `idle_minutes` idle with no open PR of its own.

    Agents are named, never addressed by session or profile, so the watch survives a profile switch. `notify` is the
    agent that gets a copy of every wake and the ALARM after `wakes_before_alarm` wakes in a row that did not help
    ("" = nobody). `[[idle_watch.agent]]` has `name`, `message` (a first line `[wake:KIND] ...`; `{since}` is the clock
    time idleness began), optional `pr_branch` / `pr_branch_not`: regular expressions a head branch of an open PR
    must / must not match to count as the agent's own, and optional `pr_authors`: further authors (logins or
    `app/<name>`) whose recently updated PRs count beside those of the gh account."""
    from . import inbox          # inbox imports config
    out = idle_watch_defaults()
    st = raw.get("idle_watch", {})
    if not isinstance(st, dict):
        errors.append("[idle_watch]: use a table")
        return out
    unknown = set(st) - (set(out) - {"agents"}) - {"agent"}
    if unknown:
        errors.append(f"[idle_watch]: unknown key(s) {', '.join(sorted(map(str, unknown)))}")
    if "enabled" in st:
        if isinstance(st["enabled"], bool):
            out["enabled"] = st["enabled"]
        else:
            errors.append("idle_watch.enabled: use true or false")
    for key in ("idle_minutes", "wakes_before_alarm"):
        if key in st:
            v = st[key]
            if isinstance(v, int) and not isinstance(v, bool) and v >= 1:
                out[key] = v
            else:
                errors.append(f"idle_watch.{key}: use a whole number, 1 or more")
    if "notify" in st:
        v = st["notify"]
        if isinstance(v, str) and (v == "" or inbox.AGENT_RE.fullmatch(v)):
            out["notify"] = v
        else:
            errors.append("idle_watch.notify: use an agent name (no session or profile), or \"\" for nobody")
    items = st.get("agent", [])
    if not isinstance(items, list):
        errors.append("idle_watch.agent: use [[idle_watch.agent]] entries")
        return out
    seen = set()
    for i, a in enumerate(items):
        where = f"idle_watch.agent[{i}]"
        if not isinstance(a, dict):
            errors.append(f"{where}: use a table")
            continue
        extra = set(a) - IDLE_WATCH_AGENT_KEYS
        if extra:
            errors.append(f"{where}: unknown key(s) {', '.join(sorted(map(str, extra)))}")
        name = a.get("name")
        if not isinstance(name, str) or not inbox.AGENT_RE.fullmatch(name):
            errors.append(f"{where}.name: use an agent name (no session or profile)")
            continue
        if name in seen:
            errors.append(f"idle_watch.agent {name!r}: duplicate name")
            continue
        seen.add(name)
        where = f"idle_watch.agent {name!r}"
        entry = {"name": name, "message": IDLE_WATCH_MESSAGE, "pr_branch": "", "pr_branch_not": "", "pr_authors": []}
        if "message" in a:
            if isinstance(a["message"], str) and a["message"].strip():
                entry["message"] = a["message"].strip()
            else:
                errors.append(f"{where}.message: use a non-empty string")
        for key in ("pr_branch", "pr_branch_not"):
            if key in a:
                try:
                    if not isinstance(a[key], str):
                        raise TypeError
                    re.compile(a[key])
                    entry[key] = a[key]
                except (re.error, TypeError):
                    errors.append(f"{where}.{key}: use a regular expression")
        if "pr_authors" in a:
            v = a["pr_authors"]
            if isinstance(v, list) and all(isinstance(x, str) and IDLE_WATCH_AUTHOR_RE.fullmatch(x) for x in v):
                entry["pr_authors"] = v
            else:
                errors.append(f"{where}.pr_authors: use a list of GitHub logins (app/<name> for a GitHub App)")
        out["agents"].append(entry)
    return out


REPO_HYGIENE_OWNER_KEYS = {"repo", "agent"}
REPO_HYGIENE_ORG_RE = re.compile(r"(?!.*--)[A-Za-z0-9](?:[A-Za-z0-9_-]{0,37}[A-Za-z0-9])?")      # a GitHub name: <= 39, no "--"


def repo_hygiene_defaults():
    return {"enabled": False, "every_minutes": 120, "orgs": [], "notify": "hq", "pr_open_hours": 48,
            "red_check_hours": 24, "bot_duplicates": 2, "dedup_hours": 24, "skip_repos": [], "owners": []}


def load_repo_hygiene(raw, errors):
    """[repo_hygiene]: the daemon walks the non-archived repositories of `orgs` every `every_minutes` and reports stale
    PRs, bot duplicates, red required checks, dead branches and repositories without delete-on-merge. `notify` is the agent
    that gets a copy of every alarm ("" = nobody); `skip_repos` are fnmatch patterns on "org/repo". Each
    `[[repo_hygiene.owner]]` has `repo` (an fnmatch pattern on "org/repo") and `agent` (who is told); the first match wins."""
    from . import inbox          # inbox imports config
    out = repo_hygiene_defaults()
    st = raw.get("repo_hygiene", {})
    if not isinstance(st, dict):
        errors.append("[repo_hygiene]: use a table")
        return out
    unknown = set(st) - (set(out) - {"owners"}) - {"owner"}
    if unknown:
        errors.append(f"[repo_hygiene]: unknown key(s) {', '.join(sorted(map(str, unknown)))}")
    if "enabled" in st:
        if isinstance(st["enabled"], bool):
            out["enabled"] = st["enabled"]
        else:
            errors.append("repo_hygiene.enabled: use true or false")
    for key in ("every_minutes", "pr_open_hours", "red_check_hours", "bot_duplicates", "dedup_hours"):
        if key in st:
            v = st[key]
            if isinstance(v, int) and not isinstance(v, bool) and v >= 1:
                out[key] = v
            else:
                errors.append(f"repo_hygiene.{key}: use a whole number, 1 or more")
    if "notify" in st:
        v = st["notify"]
        if isinstance(v, str) and (v == "" or inbox.AGENT_RE.fullmatch(v)):
            out["notify"] = v
        else:
            errors.append("repo_hygiene.notify: use an agent name (no session or profile), or \"\" for nobody")
    if "orgs" in st:
        v = st["orgs"]
        if isinstance(v, list) and all(isinstance(o, str) and REPO_HYGIENE_ORG_RE.fullmatch(o) for o in v):
            out["orgs"] = list(v)
        else:
            errors.append("repo_hygiene.orgs: use a list of organisation or user names (letters, digits and hyphens, not at the start "
                          "or the end, no double hyphen, at most 39 characters; an underscore inside is accepted for "
                          "managed-user logins)")
    if "skip_repos" in st:
        v = st["skip_repos"]
        if isinstance(v, list) and all(isinstance(o, str) and o.strip() for o in v):
            out["skip_repos"] = list(v)
        else:
            errors.append("repo_hygiene.skip_repos: use a list of \"org/repo\" patterns")
    items = st.get("owner", [])
    if not isinstance(items, list):
        errors.append("repo_hygiene.owner: use [[repo_hygiene.owner]] entries")
        return out
    for i, o in enumerate(items):
        where = f"repo_hygiene.owner[{i}]"
        if not isinstance(o, dict):
            errors.append(f"{where}: use a table")
            continue
        extra = set(o) - REPO_HYGIENE_OWNER_KEYS
        if extra:
            errors.append(f"{where}: unknown key(s) {', '.join(sorted(map(str, extra)))}")
        repo, agent = o.get("repo"), o.get("agent")
        ok = True
        if not isinstance(repo, str) or not repo.strip():
            errors.append(f"{where}.repo: use an \"org/repo\" pattern")
            ok = False
        if not isinstance(agent, str) or not inbox.AGENT_RE.fullmatch(agent):
            errors.append(f"{where}.agent: use an agent name (no session or profile)")
            ok = False
        if ok:
            out["owners"].append({"repo": repo.strip(), "agent": agent})
    return out


ALARM_BRIDGE_OWNER_KEYS = {"repo", "workflow", "agent"}
ALARM_BRIDGE_PROBE_KEYS = {"name", "url", "reference_url", "agent", "equals", "same", "rising", "after"}
ALARM_BRIDGE_PROBE_NAME_RE = re.compile(r"[a-z0-9][a-z0-9-]{0,39}")
ALARM_BRIDGE_FIELD_RE = re.compile(r"[A-Za-z0-9_.-]{1,60}")
ALARM_BRIDGE_LABEL_RE = re.compile(r"[A-Za-z0-9._:-]{1,50}")
ALARM_BRIDGE_LOGIN_RE = re.compile(r"[A-Za-z0-9-]+(\[bot\])?")      # a GitHub login, or an app's "<name>[bot]"


HOOK_EVENT_RE = re.compile(r"[A-Za-z]+")


def hook_watch_defaults():
    return {"enabled": False, "events": ["PreToolUse"], "cooldown_minutes": 30, "notify": "hq"}


def load_hook_watch(raw, errors):
    """[hook_watch] (since 0.72.0): the daemon reports the hooks Claude Code cancelled on their timeout, read from the
    transcripts. A timed-out PreToolUse hook does not block, so the call runs without that check. `events` are the hook
    events that are reported (every timed-out hook is logged), `cooldown_minutes` the gap between two messages to one
    recipient, `notify` the agent that gets the alarm ("" = nobody, the desktop notification stays)."""
    from . import inbox          # inbox imports config
    out = hook_watch_defaults()
    st = raw.get("hook_watch", {})
    if not isinstance(st, dict):
        errors.append("[hook_watch]: use a table")
        return out
    unknown = set(st) - set(out)
    if unknown:
        errors.append(f"[hook_watch]: unknown key(s) {', '.join(sorted(map(str, unknown)))}")
    if "enabled" in st:
        if isinstance(st["enabled"], bool):
            out["enabled"] = st["enabled"]
        else:
            errors.append("hook_watch.enabled: use true or false")
    if "cooldown_minutes" in st:
        v = st["cooldown_minutes"]
        if isinstance(v, int) and not isinstance(v, bool) and v >= 1:
            out["cooldown_minutes"] = v
        else:
            errors.append("hook_watch.cooldown_minutes: use a whole number, 1 or more")
    if "events" in st:
        v = st["events"]
        if isinstance(v, list) and v and all(isinstance(x, str) and HOOK_EVENT_RE.fullmatch(x) for x in v):
            out["events"] = list(v)
        else:
            errors.append('hook_watch.events: use a list of hook event names, such as ["PreToolUse"]')
    if "notify" in st:
        v = st["notify"]
        if isinstance(v, str) and (v == "" or inbox.AGENT_RE.fullmatch(v)):
            out["notify"] = v
        else:
            errors.append("hook_watch.notify: use an agent name (no session or profile), or \"\" for nobody")
    return out


def alarm_bridge_defaults():
    return {"enabled": False, "every_minutes": 5, "orgs": [], "label": "agent-alert", "authors": ["github-actions[bot]"],
            "ignore_actors": ["github-actions[bot]"], "workflows": ["Prod Redeploy", "deploy-*"], "rewake_minutes": 60,
            "escalate_minutes": 120, "max_age_days": 14, "backlog_hours": 24, "reescalate_hours": 0, "notify": "hq",
            "skip_repos": [],
            "owners": [], "probes": [], "schedule": alarm_bridge_schedule_defaults()}


def alarm_bridge_schedule_defaults():
    return {"enabled": False, "every_hours": 24, "grace_hours": 6, "streak": 2, "skip": [], "jobs": []}


SCHEDULE_REASONS = ("red", "missed", "skipped")


def load_alarm_bridge_schedule(st, errors):
    """[alarm_bridge.schedule]: once every `every_hours` the bridge also reads the workflows that have a `schedule`:
    `streak` red scheduled runs, a fire `grace_hours` old without a run, or a main job skipped twice is an alarm.
    Each `[[alarm_bridge.schedule.skip]]` has `repo` (fnmatch on "org/repo") and `reasons` (none given: all of them);
    each `[[alarm_bridge.schedule.job]]` names the main job: `repo`, `workflow` (fnmatch on the file) and `job`
    (fnmatch on the job name; "-" turns the skipped reason off)."""
    out = alarm_bridge_schedule_defaults()
    name = "alarm_bridge.schedule"
    if not isinstance(st, dict):
        errors.append(f"[{name}]: use a table")
        return out
    unknown = set(st) - (set(out) - {"jobs"}) - {"job"}
    if unknown:
        errors.append(f"[{name}]: unknown key(s) {', '.join(sorted(map(str, unknown)))}")
    if "enabled" in st:
        if isinstance(st["enabled"], bool):
            out["enabled"] = st["enabled"]
        else:
            errors.append(f"{name}.enabled: use true or false")
    for key in ("every_hours", "grace_hours", "streak"):
        if key in st:
            v = st[key]
            if isinstance(v, int) and not isinstance(v, bool) and v >= 1:
                out[key] = v
            else:
                errors.append(f"{name}.{key}: use a whole number, 1 or more")
    for key, fields in (("skip", ("repo", "reasons")), ("job", ("repo", "workflow", "job"))):
        items = st.get(key, [])
        if not isinstance(items, list):
            errors.append(f"{name}.{key}: use [[{name}.{key}]] entries")
            continue
        for i, item in enumerate(items):
            where = f"{name}.{key}[{i}]"
            if not isinstance(item, dict):
                errors.append(f"{where}: use a table")
                continue
            extra = set(item) - set(fields)
            if extra:
                errors.append(f"{where}: unknown key(s) {', '.join(sorted(map(str, extra)))}")
            entry, ok = {}, True
            for part in fields:
                if part == "reasons":
                    v = item.get(part, list(SCHEDULE_REASONS))
                    if isinstance(v, list) and v and all(r in SCHEDULE_REASONS for r in v):
                        entry[part] = list(v)
                    else:
                        errors.append(f"{where}.reasons: use a list of \"red\", \"missed\" and \"skipped\"")
                        ok = False
                else:
                    v = item.get(part)
                    if isinstance(v, str) and v.strip():
                        entry[part] = v.strip()
                    else:
                        what = {"repo": "an \"org/repo\" pattern", "workflow": "a workflow file pattern",
                                "job": "a job name pattern"}[part]
                        errors.append(f"{where}.{part}: use {what}")
                        ok = False
            if ok:
                out["jobs" if key == "job" else key].append(entry)
    return out


def _probe_url(v) -> bool:
    """An https URL that names a host and carries no user, password, query or fragment: it is shown in messages, so it
    must hold no credential."""
    if not isinstance(v, str) or any(c.isspace() or ord(c) < 32 for c in v):
        return False
    try:
        u = urllib.parse.urlsplit(v)
        u.port                                  # noqa: B018 - raises on a port that is no number
    except ValueError:
        return False
    return u.scheme == "https" and bool(u.hostname) and "@" not in u.netloc and "?" not in v and "#" not in v


def load_alarm_bridge_probes(items, errors):
    """[[alarm_bridge.probe]]: each pass the bridge reads `url` (no credentials) and after `after` bad reads in a row
    (default 2) opens an alarm for `agent`. A read is bad unless it is HTTP 200 with a JSON object in which every field
    of `equals` has that value, the two number fields of every pair in `same` are equal and every field of `rising` is a
    time or null; a later time in one of those wakes an open alarm again. `reference_url` is read when
    `url` cannot be reached, to tell a machine that is offline from a service that is down."""
    from . import inbox          # inbox imports config
    if not isinstance(items, list):
        errors.append("alarm_bridge.probe: use [[alarm_bridge.probe]] entries")
        return []
    out, names = [], set()
    for i, p in enumerate(items):
        where = f"alarm_bridge.probe[{i}]"
        if not isinstance(p, dict):
            errors.append(f"{where}: use a table")
            continue
        before = len(errors)
        extra = set(p) - ALARM_BRIDGE_PROBE_KEYS
        if extra:
            errors.append(f"{where}: unknown key(s) {', '.join(sorted(map(str, extra)))}")
        name = p.get("name")
        if not isinstance(name, str) or not ALARM_BRIDGE_PROBE_NAME_RE.fullmatch(name):
            errors.append(f"{where}.name: use 1 to 40 characters of a-z, 0-9 and \"-\", not starting with \"-\"")
        elif name in names:
            errors.append(f"{where}.name: \"{name}\" is already used")
        else:
            names.add(name)
        for key in ("url", "reference_url"):
            if not _probe_url(p.get(key)):
                errors.append(f"{where}.{key}: use an https URL without user, password, query or fragment")
        agent = p.get("agent")
        if not isinstance(agent, str) or not inbox.AGENT_RE.fullmatch(agent):
            errors.append(f"{where}.agent: use an agent name (no session or profile)")
        equals = p.get("equals", {})
        if not isinstance(equals, dict) or not all(ALARM_BRIDGE_FIELD_RE.fullmatch(k) and isinstance(v, (str, int, bool))
                                                    for k, v in equals.items()):
            errors.append(f"{where}.equals: use a table of field = string, whole number or boolean")
        same = p.get("same", [])
        if not isinstance(same, list) or not all(isinstance(pair, list) and len(pair) == 2 and all(
                isinstance(f, str) and ALARM_BRIDGE_FIELD_RE.fullmatch(f) for f in pair) for pair in same):
            errors.append(f"{where}.same: use a list of pairs of field names")
        rising = p.get("rising", [])
        if not isinstance(rising, list) or not all(isinstance(f, str) and ALARM_BRIDGE_FIELD_RE.fullmatch(f)
                                                   for f in rising):
            errors.append(f"{where}.rising: use a list of field names")
        after = p.get("after", 2)
        if not isinstance(after, int) or isinstance(after, bool) or after < 1:
            errors.append(f"{where}.after: use a whole number, 1 or more")
        if len(errors) == before:
            out.append({"name": name, "url": p["url"], "reference_url": p["reference_url"], "agent": agent,
                        "equals": dict(equals), "same": [list(pair) for pair in same], "rising": list(rising),
                        "after": after})
    return out


def load_alarm_bridge(raw, errors):
    """[alarm_bridge]: every `every_minutes` the daemon reads the open issues labelled `label` and opened by one of
    `authors`, and the failed runs of `workflows` (fnmatch patterns), in the repositories of `orgs`
    (empty = `repo_hygiene.orgs`), and wakes the owner of each. An alarm without a reaction (a comment or an action by
    someone outside `ignore_actors`) is woken again every `rewake_minutes` and goes to `notify` ("" = nobody) after
    `escalate_minutes`, which must be more than `rewake_minutes`. With `reescalate_hours` above 0, an alarm still open
    that long after its reaction goes to `notify` again, and then every `reescalate_hours`. A run alarm older than
    `max_age_days` ends as stale;
    alarms older than `backlog_hours` when the bridge starts are backlog. `skip_repos` are fnmatch patterns on
    "org/repo". Each `[[alarm_bridge.owner]]` has `repo` (fnmatch on "org/repo"), an optional `workflow` (fnmatch on the
    workflow) and `agent`; the first match wins. `[[alarm_bridge.probe]]`: `load_alarm_bridge_probes`."""
    from . import inbox          # inbox imports config
    out = alarm_bridge_defaults()
    st = raw.get("alarm_bridge", {})
    if not isinstance(st, dict):
        errors.append("[alarm_bridge]: use a table")
        return out
    unknown = set(st) - (set(out) - {"owners", "probes"}) - {"owner", "probe"}
    if "schedule" in st:
        out["schedule"] = load_alarm_bridge_schedule(st["schedule"], errors)
    if unknown:
        errors.append(f"[alarm_bridge]: unknown key(s) {', '.join(sorted(map(str, unknown)))}")
    if "enabled" in st:
        if isinstance(st["enabled"], bool):
            out["enabled"] = st["enabled"]
        else:
            errors.append("alarm_bridge.enabled: use true or false")
    bad = set()
    for key, low in (("every_minutes", 1), ("rewake_minutes", 1), ("escalate_minutes", 1), ("max_age_days", 1),
                     ("backlog_hours", 0), ("reescalate_hours", 0)):
        if key in st:
            v = st[key]
            if isinstance(v, int) and not isinstance(v, bool) and v >= low:
                out[key] = v
            else:
                errors.append(f"alarm_bridge.{key}: use a whole number, {low} or more")
                bad.add(key)
    if not bad & {"rewake_minutes", "escalate_minutes"} and out["escalate_minutes"] <= out["rewake_minutes"]:
        errors.append(f"alarm_bridge.escalate_minutes: use more than rewake_minutes ({out['rewake_minutes']})")
    if "notify" in st:
        v = st["notify"]
        if isinstance(v, str) and (v == "" or inbox.AGENT_RE.fullmatch(v)):
            out["notify"] = v
        else:
            errors.append("alarm_bridge.notify: use an agent name (no session or profile), or \"\" for nobody")
    if "orgs" in st:
        v = st["orgs"]
        if isinstance(v, list) and all(isinstance(o, str) and REPO_HYGIENE_ORG_RE.fullmatch(o) for o in v):
            out["orgs"] = list(v)
        else:
            errors.append("alarm_bridge.orgs: use a list of organisation or user names (letters, digits and hyphens, not at the start "
                          "or the end, no double hyphen, at most 39 characters; an underscore inside is accepted for "
                          "managed-user logins)")
    if "label" in st:
        v = st["label"]
        if isinstance(v, str) and ALARM_BRIDGE_LABEL_RE.fullmatch(v):
            out["label"] = v
        else:
            errors.append("alarm_bridge.label: use a label name of letters, digits, \".\", \"_\", \":\" and \"-\", "
                          "1 to 50 characters")
    for key in ("authors", "ignore_actors"):
        if key in st:
            v = st[key]
            if isinstance(v, list) and all(isinstance(o, str) and ALARM_BRIDGE_LOGIN_RE.fullmatch(o) for o in v):
                out[key] = list(v)
            else:
                errors.append(f"alarm_bridge.{key}: use a list of GitHub logins (letters, digits and hyphens), "
                              f"a bot as \"<name>[bot]\"")
    for key, what in (("workflows", "workflow names or file patterns"), ("skip_repos", "\"org/repo\" patterns")):
        if key in st:
            v = st[key]
            if isinstance(v, list) and all(isinstance(o, str) and o.strip() for o in v):
                out[key] = [o.strip() for o in v]          # validated stripped, so stored stripped: " x" would never match
            else:
                errors.append(f"alarm_bridge.{key}: use a list of {what}")
    out["probes"] = load_alarm_bridge_probes(st.get("probe", []), errors)
    items = st.get("owner", [])
    if not isinstance(items, list):
        errors.append("alarm_bridge.owner: use [[alarm_bridge.owner]] entries")
        return out
    for i, o in enumerate(items):
        where = f"alarm_bridge.owner[{i}]"
        if not isinstance(o, dict):
            errors.append(f"{where}: use a table")
            continue
        extra = set(o) - ALARM_BRIDGE_OWNER_KEYS
        if extra:
            errors.append(f"{where}: unknown key(s) {', '.join(sorted(map(str, extra)))}")
        repo, workflow, agent = o.get("repo"), o.get("workflow"), o.get("agent")
        ok = True
        if not isinstance(repo, str) or not repo.strip():
            errors.append(f"{where}.repo: use an \"org/repo\" pattern")
            ok = False
        if "workflow" in o and (not isinstance(workflow, str) or not workflow.strip()):
            errors.append(f"{where}.workflow: use a workflow name or file pattern")
            ok = False
        if not isinstance(agent, str) or not inbox.AGENT_RE.fullmatch(agent):
            errors.append(f"{where}.agent: use an agent name (no session or profile)")
            ok = False
        if ok:
            out["owners"].append({"repo": repo.strip(), "workflow": workflow.strip() if workflow is not None else None,
                                  "agent": agent})
    return out


def msg_policy_defaults():
    return {"mode": "log", "enforce_senders": [], "kinds": {}, "unlimited": [], "ack_words": [], "rule_replies": [],
            "ack_max_chars": 80, "sample_text": False}


def load_msg_policy(raw, errors):
    """[msg_policy] (since 0.44.0): which cross-session messages wake their recipient. Only `"log"` (the default:
    installing the hook is the opt-in) and `"off"` in this release. Setup-specific values (people's sessions, the
    replies a setup's rules require, acknowledgement words in other languages, extra kinds) live here, not in code."""
    out = msg_policy_defaults()
    st = raw.get("msg_policy", {})
    if not isinstance(st, dict):
        errors.append("[msg_policy]: use a table")
        return out
    unknown = set(st) - set(out)
    if unknown:
        errors.append(f"[msg_policy]: unknown key(s) {', '.join(sorted(unknown))}")
    if "mode" in st:
        if st["mode"] == "enforce":
            errors.append('msg_policy.mode: "enforce" comes in a later release')
        elif st["mode"] in ("log", "off"):
            out["mode"] = st["mode"]
        else:
            errors.append('msg_policy.mode: use "log" or "off"')
    for key in ("enforce_senders", "unlimited", "ack_words", "rule_replies"):
        if key in st:
            v = st[key]
            if isinstance(v, list) and all(isinstance(n, str) and n for n in v):
                out[key] = list(v)
            else:
                errors.append(f"msg_policy.{key}: use a list of non-empty strings")
    for i, rx in enumerate(out["rule_replies"]):
        try:
            re.compile(rx)
        except re.error as e:
            errors.append(f"msg_policy.rule_replies[{i}]: {e}")
    if "kinds" in st:
        k = st["kinds"]
        if isinstance(k, dict) and all(isinstance(n, str) and re.fullmatch(r"[A-Z][A-Z0-9_]{1,23}", n)
                                       and isinstance(d, str) and d for n, d in k.items()):
            out["kinds"] = dict(k)
        else:
            errors.append("msg_policy.kinds: use a table of UPPER_CASE names to one-line descriptions")
    if "ack_max_chars" in st:
        v = st["ack_max_chars"]
        if isinstance(v, int) and not isinstance(v, bool) and v >= 1:
            out["ack_max_chars"] = v
        else:
            errors.append("msg_policy.ack_max_chars: use a whole number, 1 or more")
    if "sample_text" in st:
        if isinstance(st["sample_text"], bool):
            out["sample_text"] = st["sample_text"]
        else:
            errors.append("msg_policy.sample_text: use true or false")
    return out


def spawn_policy_defaults():
    return {"mode": "log", "default_model": "sonnet", "catalog": [], "agents": {}, "enforce_agents": [],
            "risk_model": None, "risk_zones": [], "risk_effort": None}


def load_spawn_policy(raw, errors):
    """[spawn_policy] (since 0.21.0): the subagent model policy. `mode = "log"` only logs; `"enforce"` (0.23.0) also
    refuses the spawns of the agents in `enforce_agents` that break it. `risk_model` with `risk_zones` (0.50.0): a
    brief that declares one of the zones may ask for up to that model; either key alone is an error. `risk_effort`
    (0.50.0, needs `risk_model`): the highest effort such a spawn may ask for, and it must ask for one."""
    out = spawn_policy_defaults()
    st = raw.get("spawn_policy", {})
    if not isinstance(st, dict):
        errors.append("[spawn_policy]: use a table")
        return out
    unknown = set(st) - set(out)
    if unknown:
        errors.append(f"[spawn_policy]: unknown key(s) {', '.join(sorted(unknown))}")
    if "mode" in st:
        if st["mode"] in ("log", "enforce"):
            out["mode"] = st["mode"]
        else:
            errors.append('spawn_policy.mode: use "log" or "enforce"')
    if "enforce_agents" in st:
        names = st["enforce_agents"]
        if isinstance(names, list) and all(isinstance(n, str) and n for n in names):
            out["enforce_agents"] = list(names)
        else:
            errors.append("spawn_policy.enforce_agents: use a list of agent names")
    if "default_model" in st:
        problem = _model_problem("model", st["default_model"])
        if problem:
            errors.append(f"spawn_policy.default_model: {problem}")
        else:
            out["default_model"] = st["default_model"]
    if "catalog" in st:
        cat = st["catalog"]
        if isinstance(cat, list) and all(isinstance(c, str) and c for c in cat):
            out["catalog"] = list(cat)
        else:
            errors.append("spawn_policy.catalog: use a list of agent type names")
    if "agents" in st:
        agents = st["agents"]
        if not isinstance(agents, dict):
            errors.append('spawn_policy.agents: use a table { "<agent name>" = "<model>" }')
        else:
            seen = {}
            for name, model in agents.items():
                problem = _model_problem("model", model)
                if name.casefold() in seen:     # agent names are compared without case
                    errors.append(f"spawn_policy.agents.{name}: the same agent as {seen[name.casefold()]}")
                elif problem:
                    errors.append(f"spawn_policy.agents.{name}: {problem}")
                else:
                    out["agents"][name] = model
                seen.setdefault(name.casefold(), name)
    if "risk_model" in st:
        problem = _model_problem("model", st["risk_model"])
        if problem:
            errors.append(f"spawn_policy.risk_model: {problem}")
        else:
            out["risk_model"] = st["risk_model"]
    if "risk_zones" in st:
        zones = st["risk_zones"]
        if isinstance(zones, list) and zones and all(isinstance(z, str) and re.fullmatch(r"[\w.-]+", z) for z in zones):
            out["risk_zones"] = list(zones)
        else:
            errors.append("spawn_policy.risk_zones: use a non-empty list of one-word zone names")
    if "risk_effort" in st:
        problem = _model_problem("effort", st["risk_effort"])
        if problem:
            errors.append(f"spawn_policy.risk_effort: {problem}")
        elif "risk_model" not in st:
            errors.append("spawn_policy.risk_effort: needs risk_model and risk_zones")
        else:
            out["risk_effort"] = st["risk_effort"]
    if ("risk_model" in st) != ("risk_zones" in st):
        missing = "risk_zones" if "risk_model" in st else "risk_model"
        errors.append(f"spawn_policy.{missing}: set risk_model and risk_zones together; either one alone does nothing")
    return out


def load_handoff(raw, errors, lang=i18n.DEFAULT):
    """[handoff] (since 0.10.0): the texts hk handoff sends, an absent key the catalog text of `lang`;
    `conversation` (since 0.16.0): "fresh" or "resume" in <to>; `start_batch` (since 0.30.0): agents per start batch."""
    from datetime import datetime
    out = handoff_defaults(lang)
    st = raw.get("handoff", {})
    if not isinstance(st, dict):
        errors.append("[handoff]: use a table")
        return out
    unknown = set(st) - set(out)
    if unknown:
        errors.append(f"[handoff]: unknown key(s) {', '.join(sorted(unknown))}")
    from .handoff import CONVERSATIONS
    if "conversation" in st:
        if st["conversation"] in CONVERSATIONS:
            out["conversation"] = st["conversation"]
        else:
            errors.append('handoff.conversation: use "fresh" or "resume"')
    if "start_batch" in st:
        v = st["start_batch"]
        if isinstance(v, int) and not isinstance(v, bool) and v >= 0:
            out["start_batch"] = v
        else:
            errors.append("handoff.start_batch: use a whole number from 0 (0: every agent at once)")
    for k in sorted(set(out) & set(st) - {"conversation", "start_batch"}):
        v = st[k]
        if not isinstance(v, str) or not v.strip():
            errors.append(f"handoff.{k}: use a non-empty string")
            continue
        try:
            v.format(**({n: "x" for n in HANDOFF_TEMPLATE_KEYS[k]} | {"now": datetime.now()}))
        except (KeyError, IndexError, ValueError) as e:
            names = ", ".join("{" + n + "}" for n in HANDOFF_TEMPLATE_KEYS[k])
            errors.append(f"handoff.{k}: bad placeholder ({e}); use {names}, and {{{{ }}}} for a literal brace")
            continue
        out[k] = v
    return out


def hk_binary():
    return str(Path(__file__).resolve().parents[2] / "bin" / "herdr-kit")


def daemon_child_env():
    """The environment for an `hk` child the daemon starts: the daemon's own, without the caller identity of the pane it
    may have been run from (`HERDR_ENV`, `HERDR_SESSION`, `HERDR_SOCKET_PATH`), so the pool wall sees a person, not an
    agent of that pane's pool. `HERDR_BIN_PATH` stays."""
    return {k: v for k, v in os.environ.items() if k not in ("HERDR_ENV", "HERDR_SESSION", "HERDR_SOCKET_PATH")}


def agent_name(display):
    """Herdr agent name for a display name (Herdr allows [a-z][a-z0-9_-]{0,31})."""
    return re.sub(r"[^a-z0-9_-]", "-", display.lower())[:32]


def pane_agents(project, count):
    """(herdr agent name, display name) for each Agents-tab pane, in order."""
    names = list(project.agents)
    while len(names) < count:
        names.append(f"{names[0]}-{len(names) + 1}")
    return [(agent_name(d), d) for d in names[:count]]


def slug(text):
    """Project name derived from a folder name."""
    s = re.sub(r"[^a-z0-9_-]+", "-", text.lower()).strip("-_")
    if not s or not s[0].isalpha():
        s = "p-" + s
    return s[:30].rstrip("-_") or "project"


def _model_problem(field_, value, kind="claude"):
    """Why `value` is not a valid model or effort for an agent of `kind`, or None. Claude's check is here (its adapter
    asks for it); any other kind asks its adapter (a Claude name passes there too: 0.64.0 accepted it for every kind, and
    `passed_model` drops it), and an effort that kind has no flag for is no error: it is not
    mapped, and the doctor says so."""
    if kind != "claude":
        adapter = providers_mod.get(kind)
        if field_ == "effort" and "effort" not in adapter.model_flags:
            return None if isinstance(value, str) and value else f"{field_} = {value!r}: use a non-empty string"
        return adapter.model_problem(field_, value)
    if field_ == "model":
        ok = isinstance(value, str) and (value in MODEL_NAMES or (value.startswith("claude-") and len(value) > 7))
        return None if ok else f"{field_} = {value!r}: use {', '.join(MODEL_NAMES)} or a full id starting with claude-"
    return None if value in EFFORTS else f"{field_} = {value!r}: use {', '.join(EFFORTS)}"


def passed_model(kind, model):
    """`model` as the agent of `kind` gets it: a Claude name on another kind is valid (0.64.0 accepted it there and
    ignored it) but is not that provider's name, so it is not passed (None)."""
    return providers_mod.get(kind).own_model(model) if model else model


def _model_pair(table, where, errors, kind="claude"):
    """(model, effort) set in `table` ([defaults], [hq] or [[project]]), each None when unset or invalid."""
    out = []
    for f in ("model", "effort"):
        v = table.get(f)
        problem = None if v is None else _model_problem(f, v, kind)
        if problem:
            errors.append(f"{where}.{problem}")
        out.append(None if problem else v)
    return tuple(out)


def _resolve_models(proj, where, table, fallback, agent_args, errors):
    """Fill proj.models: for each display name the per-agent `models` entry, else the project's own pair
    (`table`), else `fallback` (the defaults); model and effort each fall back on their own. The defaults are Claude's:
    a project of another kind has none (`fallback` is (None, None) for it) and names its own model."""
    kind = proj.agent
    if kind != "claude":
        fallback = (None, None)
    own = _model_pair(table, where, errors, kind)
    base = tuple(o if o is not None else f for o, f in zip(own, fallback, strict=True))
    per = table.get("models", {})
    if not isinstance(per, dict):
        errors.append(f"{where}.models: use a table {{ \"<agent display name>\" = {{ model = \"...\", effort = \"...\" }} }}")
        per = {}
    proj.model_default = base
    chosen = {}
    for disp, entry in per.items():
        if disp not in proj.agents:
            errors.append(f"{where}.models: {disp!r} is not one of agents {proj.agents}")
        elif not isinstance(entry, dict) or set(entry) - set(AGENT_ARG_FLAGS):
            errors.append(f"{where}.models.{disp}: use a table with model and/or effort")
        else:
            chosen[disp] = _model_pair(entry, f"{where}.models.{disp}", errors, kind)
    for disp in proj.agents:
        pair = chosen.get(disp, (None, None))
        proj.models[disp] = tuple(a if a is not None else b for a, b in zip(pair, base, strict=True))
    flags = providers_mod.get(kind).model_flags
    for i, field_ in enumerate(AGENT_ARG_FLAGS):
        if not any((passed_model(kind, pair[i]) if field_ == "model" else pair[i]) for pair in proj.models.values()):
            continue
        for flag in flags.get(field_, ()):
            if any(a == flag or a.startswith(flag + "=") for a in agent_args):
                errors.append(f"{where}: {field_} is set and agent_args has {flag}; use one of them")
                break


def agent_model(proj, display):
    """The model and effort arguments of the agent `display`, as its provider's adapter spells them, leaving out what
    is unset; none for a kind with no adapter."""
    model, effort = proj.models.get(display, proj.model_default)
    return providers_mod.get(proj.agent).model_args(passed_model(proj.agent, model), effort)


def placeholder_project(cfg, label):
    """The project of a workspace the config does not list: one agent, the [defaults] model and effort (Claude's: a
    default agent of another kind takes none)."""
    proj = Project(label, "", [slug(label)], cfg.agent, cfg.agent_args)
    proj.model_default = cfg.model_default if cfg.agent == "claude" else (None, None)
    return proj


def load(path=None, check_paths=True):
    """The validated config. A value of the wrong type is a ConfigError, never a crash.

    Project files (.herdr/ in a repository) can never be the reason it fails: when the config does not load
    with them, it is loaded again without any, and a warning says so."""
    try:
        return _load_checked(path, check_paths, True)
    except ConfigError as e:
        first = e
    try:
        cfg = _load_checked(path, check_paths, False)
    except ConfigError:
        raise first from None
    cfg.warnings.append("project files (all) skipped: with the .herdr/ files of your projects the config does not load "
                        f"({'; '.join(first.errors)[:300]})")
    return cfg


def _load_checked(path, check_paths, project_files):
    try:
        return _load(path, check_paths, project_files)
    except (TypeError, AttributeError, ValueError, KeyError, IndexError, RecursionError) as e:
        raise ConfigError(Path(path) if path else config_path(),
                          [f"a value is missing or has the wrong type ({type(e).__name__}: {str(e)[:200]})"]) from None


def _load(path, check_paths, project_files=True):
    path = Path(path) if path else config_path()
    exists = layers.probe(path) is None
    errors = []
    layered = (layers.read(path, machine_path(path), SCHEMA_VERSION) if project_files      # same call as before
               else layers.read(path, machine_path(path), SCHEMA_VERSION, project_files=False))
    if layered.errors:
        raise ConfigError(path, layered.errors)
    raw = layered.raw

    version = raw.get("version", SCHEMA_VERSION)
    if version > SCHEMA_VERSION:
        errors.append(f"version = {version} is newer than this herdr-kit supports ({SCHEMA_VERSION}); run `hk update`")

    d = raw.get("defaults", {})
    agent = d.get("agent", "claude")
    agent_args = list(d.get("agent_args", []))
    default_models = _model_pair(d, "defaults", errors)
    tab_label = d.get("tab_label", "Agents")
    default_autostart = list(d.get("autostart", []))
    if agent not in AGENT_KINDS:
        errors.append(f"defaults.agent = {agent!r}: use one of {', '.join(AGENT_KINDS)}")

    features = {**FEATURE_DEFAULTS, **raw.get("features", {})}
    unknown = set(raw.get("features", {})) - set(FEATURE_DEFAULTS)
    if unknown:
        errors.append(f"[features]: unknown key(s) {', '.join(sorted(unknown))}")
    for name in ("migrate_same_profile", "input_guard"):
        if not isinstance(features[name], bool):
            errors.append(f"features.{name} = {features[name]!r}: use true or false")
            features[name] = FEATURE_DEFAULTS[name]
    notifications = {"on": ["blocked", "done"], "terminal": "auto", **raw.get("notifications", {})}
    bad_states = [s for s in notifications["on"] if s not in STATES]
    if bad_states:
        errors.append(f"notifications.on: unknown state(s) {bad_states}; use {', '.join(STATES)}")
    update = {"channel": "stable", **raw.get("update", {})}
    if update["channel"] not in ("stable", "main"):
        errors.append(f"update.channel = {update['channel']!r}: use \"stable\" or \"main\"")
    shell = {"short_alias": True, **raw.get("shell", {})}
    hq_cfg = raw.get("hq", {})
    hq_dir = Path(expand(hq_cfg.get("path", default_hq_dir())))
    hq = load_hq(hq_cfg, errors)
    context = {**CONTEXT_DEFAULTS, **raw.get("context", {})}
    context["state_dir"] = expand(context["state_dir"])
    for k in ("large_tokens", "refresh_seconds"):
        if not isinstance(context[k], int) or isinstance(context[k], bool) or context[k] <= 0:
            errors.append(f"context.{k} = {context[k]!r}: use a positive whole number")
            context[k] = CONTEXT_DEFAULTS[k]

    warnings = list(layered.warnings)
    ci_view = load_ci_view(raw, errors, warnings)
    ui = load_ui(raw, errors, warnings)
    compact = load_compact(raw, errors, ui["language"])
    activate = load_activate(raw, errors)
    restart = load_restart(raw, errors, ui["language"])
    handoff = load_handoff(raw, errors, ui["language"])
    dialogs = load_dialogs(raw, errors)
    priorities = load_priorities(raw, errors)
    doctor_cfg = load_doctor(raw, errors)
    lanes_cfg = load_lanes(raw, errors)
    watches, watch_enabled = load_watches(raw, errors)
    spawn_policy = load_spawn_policy(raw, errors)
    msg_policy = load_msg_policy(raw, errors)
    inbox_cfg = load_inbox(raw, errors)
    idle_watch = load_idle_watch(raw, errors)
    repo_hygiene = load_repo_hygiene(raw, errors)
    alarm_bridge = load_alarm_bridge(raw, errors)
    hook_watch = load_hook_watch(raw, errors)
    switch = load_switch(raw, errors, {s.get("name") for s in raw.get("session", []) if isinstance(s, dict)})
    placement = load_placement(raw, errors)
    release_cfg = load_release(raw, errors)
    from .rules.config import load_rules
    rules, rules_refresh = load_rules(raw, errors)

    raw_sessions = raw.get("session", []) or [{"name": DEFAULT_SESSION, "_implicit": True}]
    profiles, assign = load_profiles(raw, raw_sessions, errors)
    pools = load_pools(raw, profiles, errors)
    projects = []
    if features["hq"]:
        for pool, run_by in hq_targets(raw_sessions, profiles, assign, pools):
            name = hq_project_name(pool)
            if not NAME_RE.fullmatch(name):
                errors.append(f"pool {pool!r}: its coordinator project would be {name!r}, longer than 30 characters; "
                              "use a shorter pool name or `hq = false`")
                continue
            hq_tabs = [Tab(CONTEXT_TAB, f"{shlex.quote(hk_binary())} context --watch", exclusive=False)
                       ] if features["context"] else []
            if ci_view["enabled"] and ci_view["tab"]:
                hq_tabs.append(Tab(CI_TAB, f"{shlex.quote(hk_binary())} ci view", exclusive=False))
            default = pool == DEFAULT_POOL
            projects.append(Project(name, str(hq_dir if default else pool_hq_dir(pool)),
                                    [hq_cfg.get("agent_name", "HQ") if default else name],
                                    hq_cfg.get("agent", agent), list(hq_cfg.get("agent_args", agent_args)),
                                    tabs=hq_tabs, builtin=True, sessions=run_by, coordinates=pool))
            _resolve_models(projects[-1], "hq", hq_cfg, default_models, projects[-1].agent_args, errors)
    hq_names = {p.name for p in projects}
    for i, p in enumerate(raw.get("project", [])):
        where = f"project[{i}]"
        name = p.get("name")
        if not name or not NAME_RE.fullmatch(name):
            errors.append(f"{where}.name = {name!r}: lowercase letters, digits, - and _, starting with a letter (max 30)")
            continue
        where = f"project {name!r}"
        if "path" not in p:
            errors.append(f"{where}: missing path")
            continue
        tabs = raw.get("defaults", {}).get("tabs", []) + p.get("tabs", [])
        if not all(isinstance(t, dict) and isinstance(t.get("label"), str) and t["label"] for t in tabs):
            errors.append(f"{where}: every tab ([[defaults.tabs]], [[project.tabs]]) needs label = \"...\"")
            continue
        proj = Project(name, expand(p["path"]), list(p.get("agents") or [name]), p.get("agent", agent),
                       list(p.get("agent_args", agent_args)), p.get("layout", "single"),
                       [Tab(t["label"], t.get("lazy_command", ""), list(t.get("ports", [])), bool(t.get("exclusive", True)))
                        for t in tabs])
        for t in proj.tabs:
            if not all(isinstance(n, int) and not isinstance(n, bool) and 0 < n < 65536 for n in t.ports):
                errors.append(f"{where} tab {t.label!r}: ports = {t.ports!r}: use TCP port numbers, e.g. [3000, 5432]")
                t.ports = []
        proj.sessions = list(p.get("sessions", ["*"]))
        load_placement_keys(p, proj, where, profiles, pools, errors)
        _resolve_models(proj, where, p, default_models, proj.agent_args, errors)
        prompts = p.get("start_prompts", {})
        if not isinstance(prompts, dict):
            errors.append(f"{where}.start_prompts: use a table {{ \"<agent display name>\" = \"<prompt>\" }}")
            prompts = {}
        for disp, text in prompts.items():
            if disp not in proj.agents:
                errors.append(f"{where}.start_prompts: {disp!r} is not one of agents {proj.agents}")
            elif not isinstance(text, str) or not text.strip():
                errors.append(f"{where}.start_prompts.{disp}: use a non-empty string")
            else:
                proj.start_prompts[disp] = text
        load_card_keys(p, proj, where, errors)
        if proj.agent not in AGENT_KINDS:
            errors.append(f"{where}.agent = {proj.agent!r}: use one of {', '.join(AGENT_KINDS)}")
        if proj.layout not in LAYOUTS:
            errors.append(f"{where}.layout = {proj.layout!r}: use {' or '.join(LAYOUTS)}")
        if check_paths and not Path(proj.path).is_dir():
            errors.append(f"{where}.path {proj.path} does not exist (fix it or `hk remove {name}`)")
        for n, disp in pane_agents(proj, max(proj.pane_count, len(proj.agents))):
            if not AGENT_RE.match(n):
                errors.append(f"{where}.agents: {disp!r} gives Herdr agent name {n!r}; start it with a letter")
        projects.append(proj)
    names = [p.name for p in projects]
    for n in sorted({n for n in names if names.count(n) > 1}):
        errors.append(f"project {n!r} is defined more than once" + (" (hq is reserved by features.hq)" if n == "hq" else
                      " (hq-<pool> is reserved for the coordinator of a pool)" if n.startswith("hq-") else ""))

    sessions, hq_listed = [], []
    session_pools = session_pool_map(raw_sessions, profiles, assign)
    walled = len(set(session_pools.values())) > 1       # sessions in more than one pool: a coordinator belongs to its pool
    for i, s in enumerate(raw_sessions):
        name = s.get("name")
        if not name or not SESSION_RE.fullmatch(name):
            errors.append(f"session[{i}].name = {name!r}: letters, digits, '.', '-' and '_'")
            continue
        where = f"session {name!r}"
        alias = s.get("alias", "")
        if alias and not ALIAS_RE.fullmatch(alias):
            errors.append(f"{where}.alias = {alias!r} is not a valid shell function name")
        sel = s.get("projects", ["*"])
        chosen = names if "*" in sel else [n for n in names if n in sel or n in hq_names]
        # A project limited to other sessions is left out of a "*" selection (not of an explicit one).
        limited = {p.name for p in projects if not {"*", name} & set(p.sessions)}
        chosen = [n for n in chosen if n in sel or n not in limited]
        if walled and name in session_pools:
            # The coordinator of another pool is never a session's project, not even when `projects` names it.
            foreign = {p.name: p.coordinates for p in projects if p.coordinates and p.coordinates != session_pools[name]}
            hq_listed += [(name, n, foreign[n]) for n in chosen if n in foreign and n in sel]
            chosen = [n for n in chosen if n not in foreign]
        for n in sel:
            if n != "*" and n not in names:
                errors.append(f"{where}.projects: unknown project {n!r}")
        auto = s.get("autostart", default_autostart)
        auto_set = set(chosen) if "*" in auto else set(auto) & set(chosen)
        for n in auto:
            if n != "*" and n not in names:
                errors.append(f"{where}.autostart: unknown project {n!r}")
        if hq_cfg.get("autostart", True):
            auto_set |= set(chosen) & hq_names
        prof = next((p for p in profiles if p.name == assign.get(name)), None)
        env = {**(prof.env if prof else {}), **expand_env(s.get("env", {}))}
        sessions.append(Session(name, alias, env, chosen, auto_set, implicit=s.get("_implicit", False),
                                profile=prof.name if prof else ""))
    snames = [s.name for s in sessions]
    here = raw.get("machine", {}).get("sessions")      # machine.toml: the sessions that live on this host
    if isinstance(here, list):
        for n in here:
            if n not in snames:
                errors.append(f"machine.sessions: unknown session {n!r}; configured: {', '.join(snames)}")
        if not any(s.name in here for s in sessions):
            errors.append("machine.sessions: leaves no session on this host")
    for p in projects:
        for n in p.sessions:
            if n != "*" and n not in snames:
                errors.append(f"project {p.name!r}.sessions: unknown session {n!r}")
    for n in sorted({n for n in snames if snames.count(n) > 1}):
        errors.append(f"session {n!r} is defined more than once")
    aliases = [s.alias for s in sessions if s.alias]
    for a in sorted({a for a in aliases if aliases.count(a) > 1}):
        errors.append(f"alias {a!r} is used by more than one session")

    from . import plugins as plugins_mod   # late import: plugins -> reconcile -> config
    custom_plugins = list(raw.get("plugin", []))
    install = list(raw.get("plugins", {}).get("install", []))
    plugins_mod.validate(custom_plugins, install, errors)

    if errors:
        raise ConfigError(path, errors)
    every = list(sessions)
    if isinstance(here, list):
        sessions = [s for s in sessions if s.name in here]
    return Config(path, exists, tab_label, agent, agent_args, features, notifications, update, shell, hq_dir,
                  sessions, projects, profiles, pools, plugins_mod.expand_install(install), custom_plugins,
                  context=context, ci_view=ci_view,
                  compact=compact, activate=activate, restart=restart, handoff=handoff, switch=switch, placement=placement, ui=ui, priorities=priorities,
                  doctor=doctor_cfg, lanes=lanes_cfg, release=release_cfg,
                  dialogs=dialogs, spawn_policy=spawn_policy, msg_policy=msg_policy, inbox=inbox_cfg, idle_watch=idle_watch,
                  repo_hygiene=repo_hygiene, alarm_bridge=alarm_bridge, hook_watch=hook_watch, warnings=warnings,
                  model_default=default_models,
                  watches=watches, watch_enabled=watch_enabled, hq=hq, rules=rules,
                  rules_refresh_minutes=rules_refresh, all_sessions=every, hq_listed=hq_listed)


def expand_env(env):
    """A session's or profile's env as panes get it: path-valued keys expanded, the rest as strings."""
    return {k: expand(v) if k.endswith(("_DIR", "_PATH", "HOME")) else str(v) for k, v in env.items()}


def load_profiles(raw, raw_sessions, errors):
    """([Profile], {session name: profile name}) from [[profile]] and the sessions.

    A session names its profile with `profile`; without it, it takes the explicit profile of its CLAUDE_CONFIG_DIR,
    else an implicit profile of that dir (keyed by its real path, shared by every session on it), named like the
    usage snapshot (usage.profile) unless another dir has the same leaf name (see name_implicit_profiles)."""
    explicit, by_dir = [], {}
    for i, p in enumerate(raw.get("profile", [])):
        if not isinstance(p, dict):
            continue
        name = p.get("name")
        if not isinstance(name, str) or not SESSION_RE.fullmatch(name):
            errors.append(f"profile[{i}].name = {name!r}: letters, digits, '.', '-' and '_'")
            continue
        where = f"profile {name!r}"
        pool = p.get("pool", DEFAULT_POOL)
        if not isinstance(pool, str) or not NAME_RE.fullmatch(pool):
            errors.append(f"{where}.pool = {pool!r}: lowercase letters, digits, - and _, starting with a letter (max 30)")
            continue
        env = p.get("env", {})
        if not isinstance(env, dict):
            errors.append(f"{where}.env: use a table {{ CLAUDE_CONFIG_DIR = \"~/.claude\" }}")
            continue
        cdir = env.get("CLAUDE_CONFIG_DIR")
        if "CLAUDE_CONFIG_DIR" in env and (not isinstance(cdir, str) or not cdir.strip()):
            errors.append(f"{where}.env.CLAUDE_CONFIG_DIR = {cdir!r}: use a folder path")
            continue
        kinds = p.get("providers")
        if "providers" in p and not (isinstance(kinds, list) and kinds and len(set(map(str, kinds))) == len(kinds)
                                     and all(isinstance(k, str) and k in providers_mod.KINDS for k in kinds)):
            errors.append(f"{where}.providers = {kinds!r}: use a list of {', '.join(providers_mod.KINDS)}")
            continue
        if kinds is not None and "claude" not in kinds and "CLAUDE_CONFIG_DIR" in env:
            errors.append(f"{where}: providers does not list claude but env has CLAUDE_CONFIG_DIR")
            continue
        if any(q.name == name for q in explicit):
            errors.append(f"profile {name!r} is defined more than once")
            continue
        prof = Profile(name, pool, expand_env(env), providers=tuple(kinds) if kinds is not None else None,
                    kinds=tuple(kinds) if kinds is not None else ("claude",))
        if not prof.has_claude:     # no Claude config dir: it can collide with no one's ~/.claude
            explicit.append(prof)
            continue
        key = dir_key(prof.cdir)
        if key in by_dir:
            errors.append(f"{where}.env.CLAUDE_CONFIG_DIR = {prof.cdir!r} is also the config dir of profile "
                          f"{by_dir[key].name!r}: one config dir is one profile")
            continue
        by_dir[key] = prof
        explicit.append(prof)
    profiles, assign, implicit, spelled = list(explicit), {}, {}, {}
    for s in raw_sessions:
        name = s.get("name") if isinstance(s, dict) else None
        if not isinstance(name, str) or not SESSION_RE.fullmatch(name):
            continue                      # the session loop reports it
        env = s.get("env", {})
        env = expand_env(env) if isinstance(env, dict) else {}
        want = s.get("profile")
        if want is not None:
            prof = next((p for p in explicit if p.name == want), None)
            if prof is None:
                errors.append(f"session {name!r}.profile: unknown profile {want!r}"
                              + (f"; configured: {', '.join(p.name for p in explicit)}" if explicit else ""))
                continue
            own = env.get("CLAUDE_CONFIG_DIR")
            if own and not prof.has_claude:
                errors.append(f"session {name!r}.env.CLAUDE_CONFIG_DIR: its profile {prof.name!r} has no Claude "
                              "config dir (providers does not list claude); change the profile, not the session")
            elif own and dir_key(own) != dir_key(prof.cdir):
                errors.append(f"session {name!r}.env.CLAUDE_CONFIG_DIR = {own!r} is not the config dir of its profile "
                              f"{prof.name!r} ({prof.cdir}); change the profile, not the session")
            assign[name] = prof
            continue
        cdir = env.get("CLAUDE_CONFIG_DIR") or "~/.claude"
        key = dir_key(cdir)
        prof = by_dir.get(key)
        if prof is None:
            if key not in implicit:
                implicit[key] = Profile("", DEFAULT_POOL, {"CLAUDE_CONFIG_DIR": env["CLAUDE_CONFIG_DIR"]}
                                        if env.get("CLAUDE_CONFIG_DIR") else {}, implicit=True)
                spelled[key] = cdir
            prof = implicit[key]
        assign[name] = prof
    name_implicit_profiles(implicit, spelled, explicit, assign, errors)
    profiles += [p for p in implicit.values() if p.name]
    resolve_kinds(profiles, raw_sessions, assign)
    assign = {n: p.name for n, p in assign.items() if p.name}
    return profiles, assign


def resolve_kinds(profiles, raw_sessions, assign):
    """Set `kinds` of every profile that has no explicit `providers` list, in place: claude plus every kind whose home
    variable is a key of the profile's env or of the env of a session assigned to it (an implicit profile has no env of
    its own; the 0.61.0 wizard writes CODEX_HOME into the session's)."""
    session_env = {}
    for s in raw_sessions:
        name = s.get("name") if isinstance(s, dict) else None
        if name in assign and isinstance(s.get("env"), dict):
            session_env.setdefault(id(assign[name]), []).append(s["env"])
    for prof in profiles:
        if prof.providers is None:
            have = set(prof.env).union(*session_env.get(id(prof), []))
            prof.kinds = ("claude", *(k for k in providers_mod.KINDS if k != "claude"
                                      and providers_mod.get(k).home_var in have))


def name_implicit_profiles(implicit, spelled, explicit, assign, errors):
    """Name the implicit profiles {dir key: Profile} in place, deterministically and without clashes.

    The name is the usage snapshot name (config dir's leaf without the dot, `claude` for ~/.claude), so an old
    config keeps it. Dirs sharing a leaf name are different accounts: ~/.claude (else the first session's) keeps
    the plain name, each other one gets `<leaf>_<parent dir name>`, with `_2`, `_3` … when that is taken too.
    A plain name an explicit [[profile]] has is an error for its sessions (give them `profile = ...`)."""
    home_key = dir_key("~/.claude")
    taken = {p.name for p in explicit}
    groups = {}
    for key in implicit:
        groups.setdefault(usage.profile(spelled[key]), []).append(key)
    rest = []
    for leaf, keys in groups.items():                          # plain names first, so no suffix takes another's
        keys.sort(key=lambda k: k != home_key)                # stable: ~/.claude first, then first-seen order
        rest += [(leaf, k) for k in keys[1:]]
        if leaf in taken:
            for n, prof in assign.items():
                if prof is implicit[keys[0]]:
                    errors.append(f"session {n!r}: its config dir {spelled[keys[0]]!r} would make the implicit profile "
                                  f"{leaf!r}, a name an explicit [[profile]] already has; give the session "
                                  "`profile = ...`")
            continue
        implicit[keys[0]].name = leaf
        taken.add(leaf)
    for leaf, key in rest:
        parent = re.sub(r"[^A-Za-z0-9_.-]", "_", os.path.basename(os.path.dirname(key)).lstrip(".")) or "root"
        name, n = f"{leaf}_{parent}", 2
        while name in taken:
            name, n = f"{leaf}_{parent}_{n}", n + 1
        implicit[key].name = name
        taken.add(name)


def session_pool_map(raw_sessions, profiles, assign):
    """{session name: pool} for the raw `[[session]]` tables whose profile is known: every configured session, whether or
    not machine.toml puts it on this host (the wall is a property of the whole config)."""
    out = {}
    for s in raw_sessions:
        name = s.get("name") if isinstance(s, dict) else None
        prof = next((p for p in profiles if p.name == assign.get(name)), None)
        if prof is not None:
            out[name] = prof.pool
    return out


def hq_targets(raw_sessions, profiles, assign, pools):
    """[(pool, sessions)] of the coordinators to make: with sessions in one pool only, the single `hq` of before, run by
    every session ("*"); with sessions in several, one for each pool that has `hq` and a session, run by its sessions.
    Counted over every configured session (`session_pool_map`), as `pools.multi` does."""
    by_pool = {}
    for name, pool in session_pool_map(raw_sessions, profiles, assign).items():
        by_pool.setdefault(pool, []).append(name)
    if len(by_pool) < 2:
        return [(DEFAULT_POOL, ["*"])]
    return [(q.name, by_pool[q.name]) for q in pools if q.hq and q.name in by_pool]


def hq_pools_of(raw):
    """The pools that get a coordinator, from a raw config dict (no validation, never raises): [] when `features.hq` is
    off. The same answer `load` builds its coordinator projects from."""
    features = raw.get("features")
    if not isinstance(features, dict) or not features.get("hq"):
        return []
    try:
        raw_sessions = raw.get("session", []) or [{"name": DEFAULT_SESSION, "_implicit": True}]
        scratch = []
        profiles, assign = load_profiles(raw, raw_sessions, scratch)
        return [pool for pool, _ in hq_targets(raw_sessions, profiles, assign, load_pools(raw, profiles, scratch))]
    except Exception:      # noqa: BLE001 - a config that cannot be read reserves the default name only (as before)
        return [DEFAULT_POOL]


def load_pools(raw, profiles, errors):
    """[Pool]: `default` first, then every [[pool]], then the pools only a profile names."""
    given = {}
    for i, p in enumerate(raw.get("pool", [])):
        if not isinstance(p, dict):
            continue
        name = p.get("name")
        if not isinstance(name, str) or not NAME_RE.fullmatch(name):
            errors.append(f"pool[{i}].name = {name!r}: lowercase letters, digits, - and _, starting with a letter (max 30)")
            continue
        where = f"pool {name!r}"
        hq, sees = p.get("hq", name == DEFAULT_POOL), p.get("sees", [])
        if name in given:
            errors.append(f"pool {name!r} is defined more than once")
        elif not isinstance(hq, bool):
            errors.append(f"{where}.hq = {hq!r}: use true or false")
        elif not isinstance(sees, list) or not all(isinstance(x, str) for x in sees):
            errors.append(f"{where}.sees: use a list of pool names")
        else:
            given[name] = Pool(name, hq, tuple(sees))
    out = [given.pop(DEFAULT_POOL, Pool(DEFAULT_POOL, True))] + list(given.values())
    for prof in profiles:
        if not any(q.name == prof.pool for q in out):
            out.append(Pool(prof.pool, False, declared=False))
    known = {q.name for q in out}
    for q in out:
        for n in q.sees:
            if n not in known:
                errors.append(f"pool {q.name!r}.sees: unknown pool {n!r}; configured: {', '.join(sorted(known))}")
    return out


def load_placement_keys(p, proj, where, profiles, pools, errors):
    """A project's `profile` (the account its agents start under) and `pool` (the pool it may be placed in), 0.63.0.
    A profile is any configured one, implicit included; a pool is any pool of the config; both must agree."""
    prof = pool = None
    for key in ("profile", "pool"):
        if key not in p:
            continue
        v = p[key]
        if not isinstance(v, str) or not v:
            errors.append(f"{where}.{key} = {v!r}: use a name (a string)")
        elif key == "profile":
            if v in {q.name for q in profiles}:
                prof = v
            else:
                errors.append(f"{where}.profile = {v!r}: no such profile; configured: "
                              + (", ".join(q.name for q in profiles) or "none"))
        elif v in {q.name for q in pools}:
            pool = v
        else:
            errors.append(f"{where}.pool = {v!r}: no such pool; configured: {', '.join(q.name for q in pools)}")
    if prof and pool:
        have = next(q.pool for q in profiles if q.name == prof)
        if have != pool:
            errors.append(f"{where}: profile {prof!r} is in pool {have!r}, not in pool {pool!r}; "
                          "pin a profile of that pool or drop one of the two keys")
            pool = None
    proj.profile, proj.placement_pool = prof, pool


def load_card_keys(p, proj, where, errors):
    """A project's `priorities = { command, timeout }` and `roles = { <agent display name> = [role, ...] }` (0.25.0)."""
    card = p.get("priorities")
    if card is not None:
        if not isinstance(card, dict):
            errors.append(f"{where}.priorities: use a table {{ command = \"...\", timeout = 10 }}")
        else:
            bad = False
            unknown = set(card) - {"command", "timeout"}
            if unknown:
                errors.append(f"{where}.priorities: unknown key(s) {', '.join(sorted(map(str, unknown)))}")
                bad = True
            cmd, timeout = card.get("command"), card.get("timeout", PRIORITIES_TIMEOUT)
            if not isinstance(cmd, str) or not cmd.strip():
                errors.append(f"{where}.priorities.command: use a non-empty string")
                bad = True
            if not valid_priorities_timeout(timeout):
                errors.append(f"{where}.priorities.timeout: use 1\u2013{PRIORITIES_TIMEOUT_MAX} seconds")
                bad = True
            if not bad:
                proj.priorities = {"command": cmd, "timeout": timeout}
    roles = p.get("roles", {})
    if not isinstance(roles, dict):
        errors.append(f"{where}.roles: use a table {{ \"<agent display name>\" = [\"<role>\", ...] }}")
        return
    for disp, names in roles.items():
        if disp not in proj.agents:
            errors.append(f"{where}.roles: {disp!r} is not one of agents {proj.agents}")
        elif not (isinstance(names, list) and names and all(valid_role(r) for r in names)):
            errors.append(f"{where}.roles.{disp}: use a non-empty list of non-empty strings")
        else:
            proj.roles[disp] = list(names)


def port_clashes(cfg):
    """{port: ["project/tab", …]} for ports declared by more than one project's tab."""
    users = {}
    for p in cfg.projects:
        for t in p.tabs:
            for n in t.ports:
                users.setdefault(n, [])
                if not any(u.startswith(p.name + "/") for u in users[n]):
                    users[n].append(f"{p.name}/{t.label}")
    return {n: u for n, u in sorted(users.items()) if len(u) > 1}


def moved_workspaces(cfg, saved):
    """[(session, project, saved cwd)] for workspaces whose saved folder is not the project's path.

    `saved`: {session name: [(label, identity_cwd)]} from each session's session.json. herdr-kit matches
    workspaces by name and never closes one, so a project whose path changed keeps the old folder."""
    out = []
    for s in cfg.sessions:
        for p in cfg.session_projects(s):
            for label, cwd in saved.get(s.name, []):
                if label == p.name and cwd and os.path.realpath(cwd) != os.path.realpath(p.path):
                    out.append((s.name, p.name, cwd))
    return out
