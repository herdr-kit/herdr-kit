# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Per-project files: <project>/.herdr/config.toml (committed) and <project>/.herdr/config.local.toml (gitignored).

A project file describes only the project whose folder holds it. It is read for projects that are already in
your config (by their `path`), and only with `version = 2` in your file. Its top-level keys are the keys of
that project's [[project]] item. Which of them a project may set is its policy (policy.py): by default
tabs, agents, layout, start_prompts and [requires]; the user's own file may widen or narrow it per folder
with [[trust.source]]. What each key can do comes from the key registry (keys.py):

    inert   keys of the display and standard classes, applied as soon as the file is found; they run nothing
            and send nothing to agents (by default: tabs without a lazy_command, [requires], which is only
            reported by `hk doctor`)
    active  keys of a stronger class, applied only after `hk trust <project>`, for exactly the content that
            was trusted and only as far as the policy at trust time allowed (by default: agents, layout,
            start_prompts, tabs with a lazy_command)
    ignored keys the policy does not allow, with a warning in `hk doctor` (by default: the agent kind and its
            arguments, so a repository cannot swap the agent binary or add a permissions flag; the project's
            sessions), and always: the project's own name and path, and anything that is not a key of this
            project (compact, restart, add-ons, other projects and sessions, environment, trust settings).

Trust is stored in the state dir (~/.local/state/herdr-kit/trust.json), not in the config: a sha256 of the
bytes of both files, per project folder. Any change of either file (comments included) needs a new
`hk trust`. A git worktree of a trusted checkout is trusted while its files hash the same as the trusted ones.

Nothing here fails the config. Every step for a project (finding, resolving, reading, parsing, hashing,
validating) runs under one guard: whatever goes wrong (an unreadable folder, a link loop, a huge number, deep
nesting, a value of the wrong shape) makes that project's files ignored with a warning naming the file, so a
repository cannot stop herdr-kit or its daemon. Project files that conflict with the user's own config (for
example agents that drop the target of the user's start prompt, or an agent name another project uses) are
skipped as a whole, with a warning; the user's values stay. Reading never writes; only `hk trust` and
`hk untrust` write, and only the trust file.
"""
import os
import re
import stat
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from . import keys
from . import policy as policy_mod
from . import trust as trust_mod

DIR = ".herdr"
FILES = (("project", "config.toml"), ("project-local", "config.local.toml"))
FORMAT = 1                      # project file format (`version` at its top, optional)
MAX_BYTES = 32 * 1024          # read at most this much per file
MAX_DEPTH = 8                   # brackets and braces nested deeper than this are refused before parsing
MAX_SHOWN = 60                  # longest key or value echoed back in a warning

SCOPE = ("name", "path")        # where the project is: always the user's, at every trust level
TAB_KEYS = ("label", "lazy_command", "ports", "exclusive")
REQUIRE_KEYS = ("claude_plugins", "herdr_kit")
FORBIDDEN = {
    "agent": "the agent kind (which binary runs) is yours to choose; set it in your own config",
    "agent_args": "agent arguments can widen its permissions; set them in your own config",
    "model": "the model and effort change what an agent costs; set them in your own config",
    "effort": "the model and effort change what an agent costs; set them in your own config",
    "models": "the model and effort change what an agent costs; set them in your own config",
    "spawn_policy": "the subagent model policy changes what subagents cost; set it in your own config",
    "msg_policy": "the message policy decides which messages wake an agent; set it in your own config",
    "compact": "automatic compact thresholds and rules act on running agents; set them in your own config",
    "restart": "restart prompts and prechecks act on running agents and run commands; set them in your own config",
    "handoff": "handoff prompts act on running agents; set them in your own config",
    "plugin": "add-ons install code; a project may only declare them under [requires]",
    "plugins": "add-ons install code; a project may only declare them under [requires]",
    "name": "the project's name comes from your config",
    "path": "the project's folder comes from your config",
    "sessions": "which sessions get this workspace is your decision",
    "env": "environment is set per session, in your config or machine.toml",
    "session": "a project file describes only its own project",
    "project": "a project file describes only its own project",
    "defaults": "a project file describes only its own project",
    "include": "a project file describes only its own project",
    "features": "a project file cannot change herdr-kit itself",
    "hq": "a project file cannot change herdr-kit itself",
    "machine": "a project file cannot change herdr-kit itself",
    "context": "a project file cannot change herdr-kit itself",
    "update": "a project file cannot change herdr-kit itself",
    "release": "a project file cannot change herdr-kit itself",
    "notifications": "a project file cannot change herdr-kit itself",
    "shell": "a project file cannot change herdr-kit itself",
    "ui": "the language of the prompts sent to agents is your choice; set it in your own config",
    "trust": "only your own config decides what other files may set",
}


@dataclass
class ProjectFiles:
    dir: Path                                       # the project folder
    files: list = field(default_factory=list)       # [(layer label, file path, parsed dict)] present, in order
    digest: str = ""                                # sha256 of the canonical content; "" when unusable
    problems: list = field(default_factory=list)    # reasons the whole folder is ignored

    @property
    def found(self):
        return bool(self.files) or bool(self.problems)


@dataclass
class State:
    """One configured project with a .herdr/ folder, as `hk doctor` and `hk trust` report it."""
    name: str
    dir: str
    files: list
    status: str                     # trusted | inherited | untrusted | changed | invalid
    digest: str = ""
    inherited_from: str = ""
    applied: list = field(default_factory=list)     # keys applied from the project files
    held: list = field(default_factory=list)        # active keys waiting for `hk trust`
    ignored: list = field(default_factory=list)     # [(key, reason)] never applied
    requires: dict = field(default_factory=dict)
    conflicts: list = field(default_factory=list)   # why the project's layers were skipped as a whole
    policy: str = ""                                # what the files may set (policy.Policy.describe())
    trusted_policy: str = ""                        # the policy recorded by `hk trust`, when trusted
    widened: list = field(default_factory=list)     # active keys allowed only since trust: held until trusted again


def expand(p):
    return Path(os.path.expandvars(os.path.expanduser(str(p))))


def trust_path():
    return trust_mod.path()


def key(path):
    return trust_mod.key(path)


def shown(v):
    """A short, always printable rendering of a value from a project file (huge ints cannot reach repr)."""
    try:
        text = v if isinstance(v, str) else repr(v)
    except Exception:
        text = f"<{type(v).__name__}>"
    return text if len(text) <= MAX_SHOWN else text[:MAX_SHOWN - 3] + "..."


def nesting(text):
    """Deepest nesting of [ and { outside strings and comments (a cheap check before the parser recurses)."""
    depth = deepest = 0
    quote, i, n = "", 0, len(text)
    while i < n:
        c = text[i]
        if quote:
            if c == "\\" and quote == '"':
                i += 1
            elif c == quote:
                quote = ""
        elif c in "\"'":
            quote = c
        elif c == "#":
            j = text.find("\n", i)
            i = n if j < 0 else j
            continue
        elif c in "[{":
            depth += 1
            deepest = max(deepest, depth)
        elif c in "]}":
            depth = max(0, depth - 1)
        i += 1
    return deepest


parse = tomllib.loads          # module-level so tests can make the parser fail without touching config parsing


def read_file(f, real_root):
    """(parsed dict, raw bytes) of one project file; raises ValueError with the reason when unusable."""
    real = f.resolve(strict=True)
    if not real.is_relative_to(real_root):
        raise ValueError(f"resolves outside the project folder ({real})")
    # O_NONBLOCK: opening a FIFO or device must not wait; fstat decides before anything is read
    fd = os.open(real, os.O_RDONLY | os.O_NONBLOCK | getattr(os, "O_NOFOLLOW", 0))
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise ValueError("not a regular file")
        chunks, size = [], 0
        while size <= MAX_BYTES:
            chunk = os.read(fd, MAX_BYTES + 1 - size)
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
        raw = b"".join(chunks)
    finally:
        os.close(fd)
    if len(raw) > MAX_BYTES:
        raise ValueError(f"larger than {MAX_BYTES // 1024} KiB")
    text = raw.decode("utf-8")
    if nesting(text) > MAX_DEPTH:
        raise ValueError(f"nested deeper than {MAX_DEPTH} levels")
    data = parse(text)
    v = data.get("version", FORMAT)
    if not isinstance(v, int) or isinstance(v, bool) or v != FORMAT:
        raise ValueError(f"version = {shown(v)} is not a project file format this herdr-kit reads ({FORMAT})")
    return data, raw


def read(project_dir):
    """Read both files of a project folder without changing anything; never raises."""
    root = expand(project_dir)
    pf = ProjectFiles(root)
    base = root / DIR
    try:
        if not os.path.lexists(base):
            return pf
        real_root = root.resolve(strict=True)
        if base.is_dir() and not os.access(base, os.R_OK | os.X_OK):
            pf.problems.append(f"{base}: cannot read the folder (permissions)")
            return pf
    except Exception as e:
        pf.problems.append(f"{base}: cannot read ({type(e).__name__})")
        return pf
    raws = {}
    for label, name in FILES:
        f = base / name
        try:
            if not os.path.lexists(f):
                continue
            data, raw = read_file(f, real_root)
        except tomllib.TOMLDecodeError as e:
            pf.problems.append(f"{f}: invalid TOML: {shown(str(e))}")
            continue
        except ValueError as e:                 # our own reasons, also int too large for the parser
            pf.problems.append(f"{f}: {shown(str(e)) if str(e) else type(e).__name__}")
            continue
        except Exception as e:                  # link loops, permissions, recursion, ...
            pf.problems.append(f"{f}: cannot read ({type(e).__name__})")
            continue
        pf.files.append((label, f, data))
        raws[name] = raw
    if not pf.problems and pf.files:
        pf.digest = digest(raws)
    return pf


def digest(raws):
    """sha256 of the bytes of both files (a missing file counts as absent, not as empty)."""
    return trust_mod.digest_files([(name, raws.get(name)) for _, name in FILES])


# --- trust (the store itself is trust.py, shared with other layers) --------------------------------------

KIND = "projects"


def load_store():
    return trust_mod.load(KIND)


def save_store(store):
    trust_mod.save(store, KIND)


main_checkout = trust_mod.main_checkout


def status(pf, store):
    """(status, inherited from): trusted, inherited, untrusted, changed or invalid."""
    if pf.problems or not pf.digest:
        return "invalid", ""
    own = trust_mod.check(store, pf.dir, pf.digest)
    if own == "trusted":
        return own, ""
    main = main_checkout(pf.dir)
    if main is not None and trust_mod.check(store, main, pf.digest) == "trusted":
        return "inherited", str(main)
    return own, ""


def trust(pf, store, when=None, pol=None):
    """Record the files' hash and the policy they are trusted under (raising it later needs a new trust)."""
    pol = pol or policy_mod.default("project")
    return trust_mod.record(store, pf.dir, pf.digest, [f for _, f, _ in pf.files], when, {"policy": pol.record()})


def trusted_policy(pf, store, inherited=""):
    """The policy recorded with the trust that applies (the main checkout's for a worktree)."""
    return policy_mod.Policy.from_record(store.get(key(inherited or pf.dir)))


# --- validation and the layer itself ---------------------------------------------------------------------

def _str_list(v):
    return isinstance(v, list) and all(isinstance(x, str) and x for x in v)


def check_value(k, v, base_agents):
    """Problem with a key's value, or None when it can be applied safely (never a config error later)."""
    from . import config
    if k == "agents":
        if not _str_list(v) or not v:
            return "use a list of agent display names"
        bad = [d for d in v if not config.AGENT_RE.match(config.agent_name(d))]
        return f"{shown(bad[0])} gives no valid Herdr agent name; start it with a letter" if bad else None
    if k == "layout":
        return None if v in config.LAYOUTS else f"use {' or '.join(config.LAYOUTS)}"
    if k == "start_prompts":
        if not isinstance(v, dict) or not all(isinstance(t, str) and t.strip() for t in v.values()):
            return "use a table { \"<agent display name>\" = \"<prompt>\" }"
        bad = [d for d in v if d not in base_agents]
        return f"{shown(bad[0])} is not one of agents {shown(base_agents)}" if bad else None
    if k == "priorities":
        if not isinstance(v, dict):
            return "use a table { command = \"...\", timeout = 10 }"
        if set(v) - {"command", "timeout"}:
            return f"unknown key(s) {shown(', '.join(sorted(map(str, set(v) - {'command', 'timeout'}))))}"
        if not isinstance(v.get("command"), str) or not v["command"].strip():
            return "command: use a non-empty string"
        t = v.get("timeout", config.PRIORITIES_TIMEOUT)
        return None if config.valid_priorities_timeout(t) else \
            f"timeout: use 1\u2013{config.PRIORITIES_TIMEOUT_MAX} seconds"
    if k == "roles":
        if not isinstance(v, dict) or not all(isinstance(r, list) and r and all(config.valid_role(x) for x in r)
                                              for r in v.values()):
            return "use a table { \"<agent display name>\" = [\"<role>\", ...] }"
        bad = [d for d in v if d not in base_agents]
        return f"{shown(bad[0])} is not one of agents {shown(base_agents)}" if bad else None
    if k == "agent":
        return None if v in config.AGENT_KINDS else "use an agent kind, e.g. \"claude\""
    if k in ("agent_args", "sessions"):
        return None if isinstance(v, list) and all(isinstance(x, str) for x in v) else "use a list of strings"
    if k == "tabs":
        if not isinstance(v, list) or not all(isinstance(t, dict) for t in v):
            return "use [[tabs]] tables"
        for t in v:
            if not isinstance(t.get("label"), str) or not t["label"]:
                return "every tab needs a label"
            extra = set(t) - set(TAB_KEYS)
            if extra:
                return f"tab {shown(t['label'])}: unknown key(s) {shown(', '.join(sorted(map(str, extra))))}"
            if not isinstance(t.get("lazy_command", ""), str) or not isinstance(t.get("exclusive", True), bool):
                return f"tab {shown(t['label'])}: lazy_command is a string, exclusive true or false"
            ports = t.get("ports", [])
            if not isinstance(ports, list) or not all(isinstance(n, int) and not isinstance(n, bool) and 0 < n < 65536
                                                      for n in ports):
                return f"tab {shown(t['label'])}: ports = {shown(ports)}: use TCP port numbers"
        return None
    return None


def check_requires(v):
    if not isinstance(v, dict):
        return {}, [("requires", "use a table with claude_plugins and herdr_kit")]
    out, problems = {}, []
    for k, val in v.items():
        if k == "claude_plugins" and _str_list(val):
            out[k] = list(val)
        elif k == "herdr_kit" and isinstance(val, str) and len(val) <= 40 and parse_spec(val) is not None:
            out[k] = val
        elif k in REQUIRE_KEYS:
            problems.append((f"requires.{k}", "use a list of \"name@marketplace\"" if k == "claude_plugins"
                             else "use a version range such as \">=0.9\""))
        else:
            problems.append((f"requires.{shown(k)}", f"unknown (known: {', '.join(REQUIRE_KEYS)})"))
    return out, problems


def is_inert(k, v, pol=None):
    """A key runs nothing when every key its value sets is of the display or standard class (keys.py): tabs
    are inert only when no tab names a lazy_command at all (an empty one would clear the user's)."""
    return keys.inert((pol or policy_mod.default("project")).value_class(k, v)[0])


def project_key(k):
    """True for a key of a project's [[project]] item that the registry knows (and a project file may hold)."""
    p = ("project", k)
    return k not in SCOPE and (keys.lookup(p, "project") is not None
                               or any(keys.below(e.pattern, p) for e in keys.entries("project")))


def add_tabs(base, over, reserved=()):
    """Untrusted tabs: only new labels are added; a tab with the label of one of the user's, of a tab every
    project gets ([[defaults.tabs]]) or of the agents tab (`reserved`) is left out: herdr-kit finds the agents
    tab and a tab's command by label."""
    out = [dict(t) for t in base if isinstance(t, dict)]
    have = {t.get("label") for t in out} | set(reserved)
    return out + [dict(t) for t in over if t["label"] not in have], [t["label"] for t in over if t["label"] in have]


def merge_tabs(base, over):
    """Tabs merged by label: a tab with a known label updates it, a new label is added at the end."""
    out = [dict(t) for t in base if isinstance(t, dict)]
    for t in over:
        hit = next((o for o in out if o.get("label") == t["label"]), None)
        if hit is None:
            out.append(dict(t))
        else:
            hit.update(t)
    return out


def herdr_names(name, item):
    """Herdr agent names a project item gives (as config.pane_agents does), or [] when they cannot be told."""
    from . import config
    agents = item.get("agents") or [name]
    if not isinstance(agents, list) or not all(isinstance(a, str) and a for a in agents):
        return []
    count = max(2 if item.get("layout") == "split-right" else 1, len(agents))
    names = list(agents)
    while len(names) < count:
        names.append(f"{names[0]}-{len(names) + 1}")
    return [config.agent_name(d) for d in names[:count]]


def conflicts(name, item, taken):
    """What makes a merged project item invalid or clash with other projects (config.load would refuse it)."""
    from . import config
    out = []
    agents = item.get("agents") or [name]
    prompts = item.get("start_prompts") or {}
    if isinstance(prompts, dict) and isinstance(agents, list):
        out += [f"start_prompts targets {shown(d)}, which is not one of agents {shown(agents)}"
                for d in prompts if d not in agents]
    roles = item.get("roles") or {}
    if isinstance(roles, dict) and isinstance(agents, list):
        out += [f"roles targets {shown(d)}, which is not one of agents {shown(agents)}"
                for d in roles if d not in agents]
    for n in herdr_names(name, item):
        if not config.AGENT_RE.match(n):
            out.append(f"agent name {shown(n)} is not a valid Herdr agent name")
        elif n in taken:
            out.append(f"agent name {shown(n)} is already used by {taken[n]}")
    return out


def layers_for(name, project_dir, base_item, store, taken=None, pol=None, reserved=()):
    """Project layers for one configured project: ([(label, file, {"project": [item]})], State or None)."""
    taken = taken or {}
    pol = pol or policy_mod.default("project")
    pf = read(project_dir)
    if not pf.found:
        return [], None
    st, inherited = status(pf, store)
    state = State(name, str(pf.dir), [str(f) for _, f, _ in pf.files], st, pf.digest, inherited,
                  policy=pol.describe())
    if st == "invalid":
        state.ignored = [("(all)", p) for p in pf.problems]
        return [], state
    trusted = st in ("trusted", "inherited")
    then = trusted_policy(pf, store, inherited) if trusted else None
    if then is not None:
        state.trusted_policy = then.describe()
    agents = list(base_item.get("agents") or [name])
    for _, _, data in pf.files:           # the agents the start prompts are checked against
        if "agents" in data and check_value("agents", data["agents"], agents) is None \
                and pol.allows_value("agents", data["agents"]) is None:
            agents = list(data["agents"])
    out, merged = [], dict(base_item)
    tabs = base_item.get("tabs") if isinstance(base_item.get("tabs"), list) else []
    for label, f, data in pf.files:
        item = {}
        for k, v in data.items():
            key_shown = f"{label}:{shown(k)}"
            if k == "version":
                continue
            if not project_key(k):
                state.ignored.append((key_shown, FORBIDDEN.get(k, "not a project-file key")))
                continue
            refused = pol.allows_value(k, v)
            if refused:
                default = pol.origin == "default" and k in FORBIDDEN
                state.ignored.append((key_shown, FORBIDDEN[k] if default else
                                      f"not allowed at trust {pol.describe()}: {refused}"))
                continue
            if k == "requires":
                req, problems = check_requires(v)
                state.requires.update(req)
                state.ignored += [(f"{label}:{k2}", why) for k2, why in problems]
                continue
            problem = check_value(k, v, agents)
            if problem:
                state.ignored.append((key_shown, problem))
                continue
            inert = is_inert(k, v, pol)
            reviewed = trusted and then.allows_value(k, v) is None
            if trusted and not reviewed and not inert:
                state.widened.append(key_shown)
                state.held.append(key_shown)
                continue
            if reviewed or inert:
                if k == "tabs" and reviewed:
                    tabs = merge_tabs(tabs, v)
                    v = tabs
                elif k == "tabs":
                    tabs, kept = add_tabs(tabs, v, reserved)
                    v = tabs
                    state.ignored += [(f"{key_shown}[{shown(lb)}]", "same label as one of your tabs or the agents tab; yours stays "
                                       "(a trusted project file may change it)") for lb in kept]
                item[k] = v
                state.applied.append(key_shown)
            else:
                state.held.append(key_shown)
        if item:
            merged.update(item)
            out.append((label, f, {"project": [{"name": name, **item}]}))
    if out:
        before = set(conflicts(name, base_item, taken))
        state.conflicts = [c for c in conflicts(name, merged, taken) if c not in before]
        if state.conflicts:
            state.applied = []
            return [], state
    return out, state


WARNING_PREFIX = "project files: "


def warnings(state):
    """One-line warnings for the shared config warnings (`hk config show`); `hk doctor` shows the details."""
    head = f"{WARNING_PREFIX}{state.name}: {DIR}/"
    if state.status == "invalid":
        return [f"{head} ignored ({'; '.join(why for _, why in state.ignored)})"]
    out = [f"{head} changed since trust; active keys held until `hk trust {state.name}`"] \
        if state.status == "changed" else []
    if state.widened:
        out.append(f"{head} {', '.join(state.widened)} allowed since trust ({state.policy}); held until "
                   f"`hk trust {state.name}`")
    if state.conflicts:
        out.append(f"{head} skipped, your values stay: {'; '.join(state.conflicts)}")
    return out + [f"{head} {k} ignored ({why})" for k, why in state.ignored]


def collect(base, store=None, settings=None):
    """Project layers for every configured project with a .herdr/ folder, lowest first, their states and
    warnings about the trust store. `settings` is the user file's [[trust.source]] (policy.Settings). Never
    raises: a project whose files cannot be handled is ignored."""
    warns = []
    settings = settings or policy_mod.Settings()
    if store is None:
        problem = trust_mod.problem()
        if problem:
            warns.append(f"trust store ignored, no project is trusted: {problem}")
        store = load_store()
    items = base.get("project", [])
    items = [i for i in items if isinstance(i, dict) and isinstance(i.get("name"), str)
             and isinstance(i.get("path"), str)] if isinstance(items, list) else []
    taken = {}
    features = base.get("features") if isinstance(base.get("features"), dict) else {}
    hq = base.get("hq") if isinstance(base.get("hq"), dict) else {}
    if features.get("hq"):
        from . import config
        taken[config.agent_name(str(hq.get("agent_name", "HQ")))] = "the HQ workspace"
        for pool in config.hq_pools_of(base):             # the coordinator of each other pool is `hq-<pool>`
            if pool != config.DEFAULT_POOL:
                taken[config.agent_name(config.hq_project_name(pool))] = f"the HQ workspace of pool {pool}"
    for i in items:
        for n in herdr_names(i["name"], i):
            taken.setdefault(n, f"project {i['name']}")
    defaults = base.get("defaults") if isinstance(base.get("defaults"), dict) else {}
    dtabs = defaults.get("tabs") if isinstance(defaults.get("tabs"), list) else []
    reserved = {str(defaults.get("tab_label", "Agents"))} | {t["label"] for t in dtabs
                                                              if isinstance(t, dict) and isinstance(t.get("label"), str)}
    layers, states, seen = [], [], set()
    for item in items:
        name = item["name"]
        if name in seen:
            continue
        seen.add(name)
        others = {n: who for n, who in taken.items() if who != f"project {name}"}
        try:
            pol = settings.policy("project", expand(item["path"]))
            got, state = layers_for(name, item["path"], item, store, others, pol, reserved)
        except Exception as e:
            got, state = [], State(name, str(item["path"]), [], "invalid",
                                   ignored=[("(all)", f"{expand(item['path']) / DIR}: cannot be read "
                                                      f"({type(e).__name__})")])
        if got:
            merged = dict(item)
            for _, _, data in got:
                merged.update(data["project"][0])
            for n in herdr_names(name, merged):
                taken[n] = f"project {name}"
        layers += got
        if state:
            states.append(state)
    return layers, states, warns


# --- version ranges for [requires] herdr_kit -------------------------------------------------------------

SPEC_RE = re.compile(r"^\s*(>=|<=|==|>|<|=)?\s*(\d+(?:\.\d+)*)\s*$")


def vtuple(text):
    m = re.match(r"\d+(?:\.\d+)*", text.strip().lstrip("v"))
    return tuple(int(x) for x in m.group(0).split(".")) if m else None


def parse_spec(spec):
    out = []
    for part in spec.split(","):
        m = SPEC_RE.match(part)
        if not m:
            return None
        out.append((m.group(1) or ">=", tuple(int(x) for x in m.group(2).split("."))))
    return out


def satisfies(version, spec):
    have, rules = vtuple(version), parse_spec(spec)
    if have is None or rules is None:
        return None

    def cmp(a, b):
        n = max(len(a), len(b))
        a, b = a + (0,) * (n - len(a)), b + (0,) * (n - len(b))
        return (a > b) - (a < b)
    ops = {">=": lambda c: c >= 0, "<=": lambda c: c <= 0, ">": lambda c: c > 0, "<": lambda c: c < 0,
           "==": lambda c: c == 0, "=": lambda c: c == 0}
    return all(ops[op](cmp(have, want)) for op, want in rules)
