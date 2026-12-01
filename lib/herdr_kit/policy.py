# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Per-source trust: what an include file or a project's .herdr/ files may set.

Defaults (no `[trust]` in your file) are what herdr-kit always did:

    include file     level "display": only keys of the display class (keys.py)
    project files    level "display" plus allow = ["tabs", "agents", "layout", "start_prompts"]; keys that run
                     something (tab commands, agents, layout, start prompts) wait for `hk trust`

Only the user's own config.toml may widen or narrow that, per source:

    [[trust.source]]
    path = "team.toml"            # an include file (relative to the config folder), or a project folder;
                                  # `*`, `?` and `[...]` match within one folder name; ~ is your home
    level = "standard"            # "display" | "standard" | "full" (keys.LEVELS); default: "display"
    allow = ["defaults.tabs"]     # more keys (patterns, see keys.py); a project's are its own keys
    deny = ["notifications"]      # fewer keys; deny wins over allow and level

A project keeps its default allow list at every level (the level adds classes to it; deny takes keys away).
The first entry whose path matches decides. `trust` is a "user" class key: an include, the machine file or
a project file that sets it is refused (an include or machine file: a config error; a project file: ignored),
so no source can widen itself. Neither `allow` nor "full" ever lets a source set a "user" class key
(`include`, `machine`, `trust`, `ui`). A project file's keys that run something still need `hk trust`, at
every level, and `hk trust` records the policy it was given: a key allowed only since then is held until `hk trust` again.
"""
import os
import re
from dataclasses import dataclass, field
from fnmatch import fnmatchcase
from pathlib import Path

from . import keys

ENTRY_KEYS = ("path", "level", "allow", "deny")
PATTERN_RE = re.compile(r"^[A-Za-z0-9_*?\[\]-]+(\.[A-Za-z0-9_*?\[\]-]+)*$")
PROJECT_DEFAULT_ALLOW = ("tabs", "agents", "layout", "start_prompts")
# `priorities` is both a user section and a project key (a project's patterns are relative to its own keys, so
# allow = ["priorities"] on a project folder means project.priorities); an include still cannot set the section,
# because why_not() refuses the user class at every level.
USER_ONLY = tuple(k.pattern for k in keys.REGISTRY
                  if k.cls == "user" and "." not in k.pattern and k.pattern != "priorities")


@dataclass(frozen=True)
class Policy:
    kind: str                       # "include" or "project"
    level: str = "display"
    allow: tuple = ()               # patterns as written (a project's are relative to its own keys)
    deny: tuple = ()
    origin: str = "default"         # "default" or "trust.source[N]"

    # --- patterns in the registry's key space ------------------------------------------------------------
    def _full(self, patterns):
        return tuple(("project." + p) if self.kind == "project" else p for p in patterns)

    @property
    def allow_paths(self):
        return self._full(self.allow)

    @property
    def deny_paths(self):
        return self._full(self.deny)

    @property
    def classes(self):
        return keys.LEVELS[self.level]

    # --- decisions --------------------------------------------------------------------------------------
    def why_not(self, path):
        """None when this source may set the key at `path` (a tuple), else why not."""
        cls, why = keys.classify(path, self.kind)
        if cls == "user":
            return f"{why}; no trust setting allows it"
        if any(keys.matches(p, path) for p in self.deny_paths):
            return f"denied for this source by your [[trust.source]] ({why})"
        if any(keys.matches(p, path) for p in self.allow_paths):
            return None
        if cls in self.classes or (cls == keys.UNKNOWN and self.level == "full"):
            return None
        return why

    def allows(self, path):
        return self.why_not(path) is None

    def on_way(self, path):
        """True when something at or below `path` may be set (so a table there is worth walking into)."""
        if keys.classify(path, self.kind)[0] == "user" or any(keys.matches(p, path) for p in self.deny_paths):
            return False
        if self.allows(path) or self.level == "full":
            return True
        if any(keys.below(p, path) for p in self.allow_paths):
            return True
        return any(keys.below(k.pattern, path) and k.cls in self.classes for k in keys.entries(self.kind))

    def refused(self, table, path=(), shown=""):
        """Yield (key path, display key, why) for every key of `table` this source may not set.

        Every key counts, also an empty table or an empty [[array]] item: a table nothing below may be set
        is named as a whole (each value below it, or the table itself when it holds nothing)."""
        from .layers import NAMED_ARRAYS, leaves
        for k, v in table.items():
            p, s = path + (k,), f"{shown}.{k}" if shown else k
            if not self.on_way(p):
                why = self.why_not(p) or keys.classify(p, self.kind)[1]
                found = [(kp, ks) for kp, ks, _ in leaves({k: v}, path, shown)]
                for kp, ks in found or [(p, s)]:
                    yield kp, ks, self.why_not(kp) or why
            elif isinstance(v, dict):
                yield from self.refused(v, p, s)
            elif isinstance(v, list) and v and all(isinstance(i, dict) for i in v):
                for n, item in enumerate(v):
                    tag = item.get("name") if p in NAMED_ARRAYS and isinstance(item.get("name"), str) else n
                    yield from self.refused(item, p, f"{s}[{tag}]")
            elif not self.allows(p):
                yield p, s, self.why_not(p)

    def value_class(self, key, value):
        """The strongest class among the keys a project-file value sets (its own key's class when empty)."""
        from .layers import leaves
        base = ("project", key)
        found = [base + kp for kp, _, _ in leaves(value)] if isinstance(value, dict) else []
        if isinstance(value, list) and any(isinstance(i, dict) for i in value):
            found = [base + kp for i in value if isinstance(i, dict) for kp, _, _ in leaves(i)]
        cls = keys.classify(base, self.kind)[0] if not found else "display"
        for p in found:
            cls = keys.stronger(cls, keys.classify(p, self.kind)[0])
        return cls, found or [base]

    def allows_value(self, key, value):
        """None when this project-file key with this value may be set, else why not (names the refused key)."""
        _, paths = self.value_class(key, value)
        for p in paths:
            why = self.why_not(p)
            if why:
                return why if p == ("project", key) else f"{'.'.join(p[1:])}: {why}"
        return None

    # --- reporting --------------------------------------------------------------------------------------
    def describe(self):
        text = self.level + (" + " + ", ".join(self.allow) if self.allow and self.level != "full" else "") \
            + (" - " + ", ".join(self.deny) if self.deny else "")
        return f"{text} ({self.origin})"

    def record(self):
        """What `hk trust` stores with the hash, so a wider policy later does not apply unreviewed keys."""
        return {"level": self.level, "allow": list(self.allow), "deny": list(self.deny)}

    @classmethod
    def from_record(cls, rec, kind="project"):
        """The policy a trust record was made under; records from before levels mean the project default."""
        pol = rec.get("policy") if isinstance(rec, dict) else None
        if not isinstance(pol, dict) or pol.get("level") not in keys.LEVELS:
            return default(kind)
        strs = lambda v: tuple(x for x in v if isinstance(x, str)) if isinstance(v, list) else ()   # noqa: E731
        return cls(kind, pol["level"], strs(pol.get("allow")), strs(pol.get("deny")), "at trust time")


def default(kind):
    if kind == "project":
        return Policy("project", "display", PROJECT_DEFAULT_ALLOW)
    return Policy("include", "display")


@dataclass
class Entry:
    index: int
    path: str                       # as written
    pattern: Path                   # expanded, absolute
    level: str = ""
    allow: tuple = ()
    deny: tuple = ()
    used: list = field(default_factory=list)     # sources it decided


@dataclass
class Settings:
    entries: list = field(default_factory=list)

    def _match(self, p):
        for e in self.entries:
            if path_matches(e.pattern, p):
                return e
        return None

    def policy(self, kind, p):
        """The policy for a source of this kind at path `p` (an include file or a project folder)."""
        candidates = [Path(os.path.normpath(Path(p).absolute()))]
        try:
            real = Path(os.path.realpath(p))
            if real not in candidates:
                candidates.append(real)
        except (OSError, ValueError):
            pass
        e = next((e for c in candidates for e in [self._match(c)] if e is not None), None)
        if e is None:
            return default(kind)
        e.used.append((kind, str(p)))
        base = default(kind)
        return Policy(kind, e.level or base.level, base.allow + tuple(a for a in e.allow if a not in base.allow),
                      e.deny, f"trust.source[{e.index}]")

    def unused(self):
        return [e for e in self.entries if not e.used]


def path_matches(pattern, p):
    """Segment-wise glob match of two absolute paths: `*` never crosses a folder boundary."""
    a, b = Path(pattern).parts, Path(p).parts
    return len(a) == len(b) and all(fnmatchcase(y, x) for x, y in zip(a, b, strict=True))


def parse(trust, folder, errors):
    """Settings from the user file's `trust` table; problems are config errors (it is the user's own file)."""
    if trust is None:
        return Settings()
    if not isinstance(trust, dict):
        errors.append("trust: use [[trust.source]] tables")
        return Settings()
    extra = sorted(set(trust) - {"source"})
    if extra:
        errors.append(f"trust: unknown key(s) {', '.join(extra)} (use [[trust.source]])")
    items = trust.get("source", [])
    if not isinstance(items, list) or not all(isinstance(i, dict) for i in items):
        errors.append("trust.source: use [[trust.source]] tables")
        return Settings()
    out = Settings()
    for n, item in enumerate(items):
        where = f"trust.source[{n}]"
        bad = sorted(set(item) - set(ENTRY_KEYS))
        if bad:
            errors.append(f"{where}: unknown key(s) {', '.join(bad)} (known: {', '.join(ENTRY_KEYS)})")
        raw = item.get("path")
        if not isinstance(raw, str) or not raw.strip():
            errors.append(f"{where}.path: use an include file (e.g. \"team.toml\") or a project folder")
            continue
        if "$" in raw or ".." in Path(raw).parts:
            errors.append(f"{where}.path = {raw!r}: environment variables and '..' are not allowed")
            continue
        pat = Path(os.path.expanduser(raw))
        pat = Path(os.path.normpath(pat if pat.is_absolute() else folder / pat))
        level = item.get("level", "")
        if level and level not in keys.LEVELS:
            errors.append(f"{where}.level = {level!r}: use " + " or ".join(f'"{lv}"' for lv in keys.LEVELS))
            level = ""
        lists = {}
        for k in ("allow", "deny"):
            v = item.get(k, [])
            if not isinstance(v, list) or not all(isinstance(x, str) and PATTERN_RE.match(x) for x in v):
                errors.append(f"{where}.{k}: use a list of dotted key patterns, e.g. [\"defaults.tabs\", \"compact.rule\"]")
                v = []
            lists[k] = tuple(v)
        for x in lists["allow"]:
            top = x.split(".")[0]
            # the bare `priorities` is the project key; `priorities.<sub>` names the user section's keys
            if (any(fnmatchcase(t, top) for t in USER_ONLY) and "*" not in top) or x.startswith("priorities."):
                errors.append(f"{where}.allow: {x!r} can only be set in your own file; no source may set it")
        out.entries.append(Entry(n, raw, pat, level, lists["allow"], lists["deny"]))
    return out
