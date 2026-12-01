# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Configuration layers, lowest to highest:

  1. built-in defaults (in config.py),
  2. include files named by the user file (`include = [...]`, e.g. a team's shared file),
  3. the user file (~/.config/herdr-kit/config.toml),
  3b. project files (<project>/.herdr/config.toml, then config.local.toml) of projects in the layers above, for
     that project's keys only; inert keys at once, active keys after `hk trust` (projectfiles.py),
  4. the machine file (machine.toml next to the user file; never synced, machine-scoped keys only),
  5. command-line flags (per command, never stored).

Merge rules (deterministic, independent of file contents):
  - tables merge key by key; a scalar or a list from a later layer replaces the earlier value;
  - [[session]] and [[project]] merge item by item, keyed by `name`: an item whose name already exists is
    merged key by key into it (its nested lists such as `tabs` or `agents` are replaced as a whole), a new name
    is appended; order is the order of first appearance;
  - every other array of tables ([[defaults.tabs]], [[compact.rule]], [[plugin]]) is replaced as a whole.

Trust (policy.py, with the key registry in keys.py):
  - an include file may set only what its policy allows. By default that is the display class: keys that
    cannot start a process, change a path, name an agent or feed the compact daemon. The user's own file may
    widen or narrow it per file with [[trust.source]]; nothing else can (`trust` is a user-only key).
    Everything else, including keys added to herdr-kit later, is a config error naming the key and the file;
  - an include file must live under the user file's folder, also after following links;
  - the machine file may set only MACHINE_KEYS and only adjusts sessions and projects that already exist.

Only `version = 2` user files use layers. In a version 1 file `include` and machine.toml are ignored, as
before layers existed, with a warning. Nothing here rewrites a file.

Project files (projectfiles.py) never fail the config: what they may not set is ignored with a warning in
`hk doctor`, so a repository cannot stop herdr-kit. They are read only with `version = 2`.

This module only reads and merges; config.py validates the result.
"""
import os
import stat
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from . import keys, policy

LAYER_VERSION = 2          # first config version that may use `include` and machine.toml

NAMED_ARRAYS = {("session",), ("project",), ("profile",), ("pool",)}

# Keys whose value must be an array of tables, and keys whose value must be a table.
TABLE_ARRAYS = {("session",), ("project",), ("profile",), ("pool",), ("plugin",), ("project", "tabs"), ("defaults", "tabs"),
                ("compact", "rule"), ("plugin", "keys"), ("trust", "source"), ("watch",)}
TABLES = {("defaults",), ("features",), ("context",), ("ci_view",), ("ci_view", "dispatcher_state"), ("notifications",), ("update",), ("shell",), ("hq",),
          ("compact",), ("plugins",), ("machine",), ("restart",), ("handoff",), ("activate",), ("ui",), ("release",),
          ("dialogs",), ("spawn_policy",), ("msg_policy",), ("inbox",), ("priorities",), ("watches",), ("doctor",), ("lanes",),
          ("session", "env"), ("profile", "env"), ("project", "start_prompts"), ("project", "priorities"), ("project", "roles"), ("trust",)}

# What an include may set by default: the display class of the key registry (keys.py decides; this is a view).
INCLUDE_KEYS = keys.display_keys("include")

# Key prefixes the machine file may set. The machine file has the user file's trust (same folder, never synced).
MACHINE_KEYS = (
    ("version",),
    ("machine", "sessions"),          # Herdr sessions that live on this host; others are left out here
    ("session", "name"),
    ("session", "env"),               # e.g. CLAUDE_CONFIG_DIR per session
    ("profile", "name"),
    ("profile", "env"),               # e.g. CLAUDE_CONFIG_DIR per profile
    ("project", "name"),
    ("project", "path"),
    ("hq", "path"),
    ("context", "state_dir"),
)


@dataclass
class Layered:
    raw: dict
    origins: dict = field(default_factory=dict)    # "project[api].path" -> (layer, file)
    files: list = field(default_factory=list)      # [(layer, file)] read, lowest first
    errors: list = field(default_factory=list)
    warnings: list = field(default_factory=list)
    projects: list = field(default_factory=list)   # projectfiles.State of each project with a .herdr/ folder
    trust: policy.Settings = field(default_factory=policy.Settings)   # the user file's [[trust.source]]
    sources: list = field(default_factory=list)    # Source of each include file (project files: `projects`)


@dataclass
class Source:
    """An include file as `hk config show --origin` and `hk doctor` report it."""
    label: str
    file: str
    policy: policy.Policy
    keys: list = field(default_factory=list)       # display keys it sets


def leaves(table, path=(), shown=""):
    """Yield (key path without item indices, display key, value) for every leaf value. Items of [[session]] and
    [[project]] are shown by name (project[api].path), other array items by position (defaults.tabs[0].label).
    A list that holds any table is walked element by element, so a table hidden in a mixed list is seen."""
    for k, v in table.items():
        p, s = path + (k,), f"{shown}.{k}" if shown else k
        if isinstance(v, dict):            # an empty table sets nothing
            yield from leaves(v, p, s)
        elif isinstance(v, list) and any(isinstance(i, dict) for i in v):
            for n, item in enumerate(v):
                if not isinstance(item, dict):
                    yield p, f"{s}[{n}]", item
                    continue
                tag = item.get("name") if p in NAMED_ARRAYS and isinstance(item.get("name"), str) else n
                yield from leaves(item, p, f"{s}[{tag}]")
        else:
            yield p, s, v


def outside(table, allowed, path=(), shown=""):
    """Yield (key path, display key) for every key that is neither under an allowed key nor on the way to one.
    Every key counts, also an empty table or an empty [[array]] item, so nothing reaches the merge unchecked;
    below a key outside, each value is named (or the key itself when it holds nothing)."""
    for k, v in table.items():
        p, s = path + (k,), f"{shown}.{k}" if shown else k
        if any(p[:len(a)] == a for a in allowed):
            continue
        if not any(a[:len(p)] == p for a in allowed):
            found = [(kp, ks) for kp, ks, _ in leaves({k: v}, path, shown)]
            yield from found or [(p, s)]          # name each value set below; an empty table by itself
        elif isinstance(v, dict):
            yield from outside(v, allowed, p, s)
        elif isinstance(v, list) and v and all(isinstance(i, dict) for i in v):
            for n, item in enumerate(v):
                tag = item.get("name") if p in NAMED_ARRAYS and isinstance(item.get("name"), str) else n
                yield from outside(item, allowed, p, f"{s}[{tag}]")
        else:
            yield p, s           # a value where only a table leads to an allowed key


def check_shapes(table, where, errors, path=(), shown=""):
    """Tables where tables belong, arrays of tables where those belong, and no list mixing tables and values."""
    for k, v in table.items():
        p, s = path + (k,), f"{shown}.{k}" if shown else k
        if p in TABLES and not isinstance(v, dict):
            errors.append(f"{where}: {s}: use a table")
        elif p in TABLE_ARRAYS and not (isinstance(v, list) and all(isinstance(i, dict) for i in v)):
            errors.append(f"{where}: {s}: use an array of tables ([[{s}]])")
        elif isinstance(v, list) and any(isinstance(i, dict) for i in v) and not all(isinstance(i, dict) for i in v):
            errors.append(f"{where}: {s}: a list may hold tables or values, not both")
        elif isinstance(v, dict):
            check_shapes(v, where, errors, p, s)
        elif isinstance(v, list):
            for n, item in enumerate(v):
                if isinstance(item, dict):
                    check_shapes(item, where, errors, p, f"{s}[{n}]")


def merge(base, over, path=()):
    out = dict(base)
    for k, v in over.items():
        p = path + (k,)
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = merge(out[k], v, p)
        elif p in NAMED_ARRAYS and isinstance(v, list) and isinstance(out.get(k), list):
            out[k] = merge_named(out[k], v, p)
        else:
            out[k] = v
    return out


def merge_named(base, over, path):
    items = list(base)
    index = {i["name"]: n for n, i in enumerate(items) if isinstance(i, dict) and "name" in i}
    seen = set()
    for item in over:
        name = item.get("name") if isinstance(item, dict) else None
        if name in index and name not in seen:       # a repeat inside one layer stays a duplicate (an error)
            items[index[name]] = merge(items[index[name]], item, path)
        else:
            items.append(item)
        seen.add(name)
    return items


MAX_BYTES = 1 << 20        # include and machine files: 1 MiB
MAX_DEPTH = 32             # tables and lists inside each other
MAX_INT = 1 << 63          # integers fit in 64 bits


def probe(path):
    """None when `path` is a regular file, "missing" when nothing is there, else why it cannot be used."""
    try:
        st = os.stat(path)                      # follows links; a loop is an OSError, never a traceback
    except FileNotFoundError:
        return "a broken link" if os.path.islink(path) else "missing"
    except (OSError, ValueError) as e:
        return f"cannot be read ({getattr(e, 'strerror', None) or e})"
    return None if stat.S_ISREG(st.st_mode) else "not a regular file"


def parse(path, errors, label, limit=None):
    try:
        if limit is not None and os.stat(path).st_size > limit:
            errors.append(f"{label} {path}: larger than {limit} bytes")
            return None
        return tomllib.loads(Path(path).read_text())
    except tomllib.TOMLDecodeError as e:
        errors.append(f"invalid TOML: {e}" if label == "user" else f"{label} {path}: invalid TOML: {e}")
    except OSError as e:
        errors.append(f"{label} {path}: cannot read ({e.strerror or e})")
    except RecursionError:
        errors.append(f"{label} {path}: nested too deeply")
    except ValueError as e:                     # e.g. a number with more digits than Python converts
        errors.append(f"{label} {path}: invalid value ({str(e)[:120]})")
    return None


def check_values(data, where, errors):
    """Depth and number range, without recursion, before any recursive walk sees the data."""
    stack = [(data, 0)]
    while stack:
        v, depth = stack.pop()
        if depth > MAX_DEPTH:
            errors.append(f"{where}: nested more than {MAX_DEPTH} levels")
            return False
        if isinstance(v, dict):
            stack.extend((x, depth + 1) for x in v.values())
        elif isinstance(v, list):
            stack.extend((x, depth + 1) for x in v)
        elif isinstance(v, int) and not isinstance(v, bool) and not -MAX_INT <= v < MAX_INT:
            errors.append(f"{where}: a number does not fit in 64 bits")
            return False
    return True


def check_version(data, where, supported, errors):
    v = data.pop("version", None)
    if v is not None and (not isinstance(v, int) or isinstance(v, bool) or v > supported):
        errors.append(f"{where}: version = {v!r} is not supported by this herdr-kit (up to {supported})")


def include_path(entry, folder, errors):
    """The include file for `entry`, or None (with an error) when it is outside `folder` or not plain."""
    if not isinstance(entry, str) or not entry:
        errors.append("include: use a list of file paths, e.g. [\"team.toml\"]")
        return None
    raw = Path(os.path.expanduser(entry))           # `~` only: no environment variables
    if ".." in raw.parts:
        errors.append(f"include {entry!r}: '..' is not allowed")
        return None
    p = Path(os.path.normpath(raw if raw.is_absolute() else folder / raw))
    if folder not in p.parents:
        errors.append(f"include {entry!r}: {p} is outside {folder}; copy the shared file there")
        return None
    try:
        real, real_folder = Path(os.path.realpath(p, strict=False)), Path(os.path.realpath(folder))
    except (OSError, RuntimeError, ValueError) as e:
        errors.append(f"include {entry!r}: {p} cannot be resolved ({e})")
        return None
    if real_folder not in real.parents:           # a link (of the file or a folder) must not lead out
        errors.append(f"include {entry!r}: {p} leads outside {folder} through a link ({real}); "
                      "copy the shared file there")
        return None
    return p


def read(user_path, machine_path, supported, project_files=True):
    """Read and merge the layers. The result's raw dict is what config.load validates."""
    user_path, machine_path = Path(user_path), Path(machine_path)
    folder = Path(os.path.normpath(user_path.absolute().parent))
    errors, warnings, layers = [], [], []
    why = probe(user_path)
    if why is not None and why.startswith("cannot"):    # otherwise not a file = no config, as before
        return Layered({}, errors=[f"{user_path} {why}"])
    user = parse(user_path, errors, "user") if why is None else {}
    if user is None:
        return Layered({}, errors=errors)
    version = user.get("version", 1)
    layered_ok = isinstance(version, int) and not isinstance(version, bool) and version >= LAYER_VERSION
    includes = user.pop("include", None)

    if not layered_ok:                     # version 1: read exactly as before layers existed, and say so
        if user.get("trust") is not None:
            warnings.append(f"{user_path}: [trust] is ignored in a version 1 file (it only applies to include "
                            "and project files)")
        if user.pop("machine", None) is not None:
            warnings.append(f"{user_path}: [machine] is ignored in a version 1 file (it belongs in machine.toml)")
        if includes is not None:
            warnings.append(f"{user_path}: include is ignored in a version 1 file; `hk config migrate` "
                            f"sets version = {LAYER_VERSION}")
        if probe(machine_path) != "missing":
            warnings.append(f"{machine_path} is ignored while {user_path} is version 1; `hk config migrate` "
                            f"sets version = {LAYER_VERSION}")
        layers.append(("user", user_path, user))
        return finish(layers, user_path, errors, warnings)

    if not check_values(user, f"{user_path}", errors):          # version 2 only: version 1 reads as before
        return Layered({}, errors=errors)
    check_shapes(user, f"{user_path}", errors)
    if "machine" in user:
        errors.append(f"{user_path}: [machine] belongs in {machine_path}")
    settings = policy.parse(user.get("trust"), folder, errors)
    sources = []
    if includes is not None and not isinstance(includes, list):
        errors.append("include: use a list of file paths, e.g. [\"team.toml\"]")
        includes = []
    seen = set()
    for entry in includes or []:
        p = include_path(entry, folder, errors)
        if p is None:
            continue
        if p in seen or p in (Path(os.path.normpath(user_path.absolute())),
                              Path(os.path.normpath(machine_path.absolute()))):
            errors.append(f"include {entry!r}: {p} is listed twice or is the user or machine file")
            continue
        seen.add(p)
        why = probe(p)
        if why is not None:
            errors.append(f"include {entry!r}: {p} " + ("not found" if why == "missing" else why))
            continue
        data = parse(p, errors, "include", MAX_BYTES)
        if data is None or not check_values(data, f"include {p}", errors):
            continue
        check_shapes(data, f"include {p}", errors)
        check_version(data, f"include {p}", supported, errors)
        pol = settings.policy("include", p)
        for kp, shown, why in pol.refused(data):
            errors.append(f"include {p} sets {shown}: an include may set only {allowed_text(pol)} ({why})"
                          + ("" if keys.classify(kp)[0] == "user" else
                             (f"; to allow it, add a [[trust.source]] for {entry!r} to {user_path.name}"
                              if pol.origin == "default" else f"; to allow it, widen {pol.origin} in {user_path.name}")))
        sources.append(Source("include", str(p), pol, [s for _, s, _ in leaves(data)]))
        layers.append(("include", p, data))
    layers.append(("user", user_path, user))
    check_tab_labels(layers, sources, errors)

    machine = []
    why = probe(machine_path)
    if why not in (None, "missing"):
        errors.append(f"machine file {machine_path} {why}")
    elif why is None:
        data = parse(machine_path, errors, "machine file", MAX_BYTES)
        if data is not None and check_values(data, f"machine file {machine_path}", errors):
            check_shapes(data, f"machine file {machine_path}", errors)
            check_version(data, f"machine file {machine_path}", supported, errors)
            check_machine(data, machine_path, layers, errors)
            machine.append(("machine", machine_path, data))

    projects = []
    if not errors and project_files:
        from . import projectfiles
        base = {}
        for _, _, data in layers + machine:        # where each project lives (a project file cannot move it)
            base = merge(base, data)
        try:
            found, projects, warns = projectfiles.collect(base, settings=settings)
        except Exception as e:                     # never: collect guards each project; belt and braces
            found, projects, warns = [], [], [f"project files (all) skipped ({type(e).__name__})"]
        layers += found
        warnings += warns + [w for st in projects for w in projectfiles.warnings(st)]
    layers += machine
    got = finish(layers, user_path, errors, warnings)
    got.projects, got.trust, got.sources = projects, settings, sources
    return got


def tab_labels(data):
    """{label: where} of the tabs a layer declares (defaults.tabs and each project's tabs)."""
    out = {}
    d = data.get("defaults") if isinstance(data.get("defaults"), dict) else {}
    for t in d.get("tabs", []) if isinstance(d.get("tabs"), list) else []:
        if isinstance(t, dict) and isinstance(t.get("label"), str):
            out.setdefault(t["label"], "defaults.tabs")
    for i in data.get("project", []) if isinstance(data.get("project"), list) else []:
        tabs = i.get("tabs") if isinstance(i, dict) else None
        for t in tabs if isinstance(tabs, list) else []:
            if isinstance(t, dict) and isinstance(t.get("label"), str):
                out.setdefault(t["label"], f"project[{i.get('name')}].tabs")
    return out


def check_tab_labels(layers, sources, errors):
    """A tab from an include below level "full" may not carry the label of the agents tab or of a tab declared
    elsewhere: herdr-kit finds the agents tab, and a tab's command, by label, so a foreign tab with such a
    label could make agents or your command start in a pane you did not choose."""
    merged = {}
    for _, _, data in layers:
        merged = merge(merged, data)
    d = merged.get("defaults") if isinstance(merged.get("defaults"), dict) else {}
    agents_tab = d.get("tab_label", "Agents")
    for src, (_, p, data) in zip(sources, (x for x in layers if x[0] == "include"), strict=True):
        if src.policy.level == "full":
            continue
        others = {}
        for _, q, other in layers:
            if q != p:
                for name, where in tab_labels(other).items():
                    others.setdefault(name, f"{where} in {q}")
        for name in tab_labels(data):
            if name == agents_tab:
                errors.append(f"include {p} sets a tab labelled {name!r}: that is the agents tab's label")
            elif name in others:
                errors.append(f"include {p} sets a tab labelled {name!r}: {others[name]} has that label")


def allowed_text(pol):
    """What a policy lets an include set, for error messages (the default lists its keys, as before)."""
    if pol.level == "display" and not pol.allow:
        return ", ".join(".".join(k) for k in INCLUDE_KEYS) + (f" ({pol.origin})" if pol.origin != "default" else "")
    return f"keys allowed at trust {pol.describe()}"


def finish(layers, user_path, errors, warnings):
    raw, per_layer = {}, []
    if errors:
        return Layered(raw, errors=errors, warnings=warnings)
    for label, p, data in layers:
        raw = merge(raw, data)
        per_layer.append((label, str(p), {s for _, s, _ in leaves(data)}))
    origins = {}
    for _, shown, _ in leaves(raw):
        origins[shown] = next(((lb, f) for lb, f, keys in reversed(per_layer) if shown in keys), ("user", str(user_path)))
    files = [(lb, str(p)) for lb, p, _ in layers if lb != "user" or probe(user_path) is None]
    return Layered(raw, origins, files, errors, warnings)


def check_machine(data, path, lower, errors):
    for _, shown in outside(data, MACHINE_KEYS):
        errors.append(f"machine file {path} sets {shown}: not a machine-scoped key "
                      f"(allowed: {', '.join('.'.join(k) for k in MACHINE_KEYS)})")
    machine = data.get("machine")
    sessions = machine.get("sessions") if isinstance(machine, dict) else None
    if sessions is not None and (not isinstance(sessions, list) or not all(isinstance(s, str) for s in sessions)):
        errors.append(f"machine file {path}: machine.sessions: use a list of session names")
    for kind in ("session", "project", "profile"):
        known = {i.get("name") for _, _, d in lower for i in d.get(kind, []) if isinstance(i, dict)}
        items = data.get(kind, [])
        for item in items if isinstance(items, list) else []:
            name = item.get("name") if isinstance(item, dict) else None
            if name not in known:
                errors.append(f"machine file {path}: {kind} {name!r} is not defined in the user file "
                              "(the machine file only adjusts existing ones)")
