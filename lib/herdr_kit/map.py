# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`hk map`: what this setup offers, for HQ to read on demand instead of carrying it in context.

Projects and their agents, the Claude profiles with their enabled plugins, skills and agent types, the herdr-kit
agent catalog, the `hk` commands, the specialists and knowledge sources from `[hq]`, and who runs the platform.
It only reads; it writes nothing."""
import json
import os
import re
from pathlib import Path

from . import agentcatalog, audit, herdr, pools, providers, spend, usage

SECTIONS = ("projects", "profiles", "catalog", "commands", "specialists", "knowledge", "platform")
CUT = 100       # characters of a description in the text output


def frontmatter(path):
    """`name` and `description` from a Markdown file's YAML frontmatter (folded, block and quoted values joined
    into one line); {} without frontmatter or when the file cannot be read."""
    try:
        lines = Path(path).read_text(encoding="utf-8", errors="replace").lstrip("﻿").splitlines()
    except OSError:
        return {}
    if not lines or lines[0].strip() != "---":
        return {}
    out, key, parts = {}, None, []

    def flush():
        if key in ("name", "description"):
            value = " ".join(p for p in parts if p).strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            out[key] = value

    for line in lines[1:]:
        if line.strip() == "---":
            flush()
            return out
        m = re.match(r"([A-Za-z_][\w-]*)\s*:\s*(.*)$", line)
        if m:
            flush()
            key, first = m.group(1), m.group(2).strip()
            parts = [] if re.fullmatch(r"[>|][+-]?\d*", first) else [first]
        elif key and (line[:1] in (" ", "\t") or not line.strip()):
            parts.append(line.strip())
    return {}       # no closing marker: not frontmatter


def _items(paths, fallback):
    rows = []
    for f in paths:
        meta = frontmatter(f)
        rows.append({"name": meta.get("name") or fallback(f), "description": meta.get("description", "")})
    return sorted(rows, key=lambda r: r["name"])


def _folder(base):
    """Skills and agent types defined under `base` (a plugin, a profile folder or a project's .claude)."""
    base = Path(base)
    return {"skills": _items(base.glob("skills/*/SKILL.md"), lambda f: f.parent.name),
            "agents": _items(base.glob("agents/*.md"), lambda f: f.stem)}


def _plugins(project_dir, config_dir, skip=None):
    installed = audit._json(Path(config_dir) / "plugins" / "installed_plugins.json")
    out = []
    for pid in audit.enabled_plugins(project_dir, config_dir):
        if skip is not None and pid in skip:
            continue
        path = audit._installed_path(project_dir, pid, installed)
        found = path is not None and Path(path).is_dir()
        out.append({"id": pid, "installed": found, **(_folder(path) if found else {"skills": [], "agents": []})})
    return out


def _dir_pools(cfg):
    """{config dir: [pool, ...]} of the sessions that run under it (in the config's session order)."""
    out = {}
    for s in cfg.sessions:
        if not usage.has_claude(cfg, s):
            continue
        d = os.path.expanduser(s.env.get("CLAUDE_CONFIG_DIR") or "~/.claude")
        pool = pools.pool_of(cfg, s.name)
        if pool not in out.setdefault(d, []):
            out[d].append(pool)
    return out


def _profiles(cfg, who=None):
    """Profile rows `who` may see and how many were left out; a row names its pool on a multi-pool install."""
    by = _dir_pools(cfg)
    dirs = spend.config_dirs(cfg)
    shown, hidden = pools.visible(cfg, who, dirs, lambda d: by.get(d)) if who else (dirs, 0)
    rows = []
    for d in shown:
        rows.append({"dir": d, "plugins": _plugins(d, d), **_folder(d)})
        if pools.multi(cfg):
            rows[-1]["pool"] = next((q for q in by.get(d) or [] if not who or pools.sees(cfg, who, q)), None)   # a visible one
    return rows, hidden


def _projects(cfg, who=None, dirs=None):
    """Project rows `who` may see and how many were left out. A project belongs to the pools of the sessions that
    run it; those sessions are listed only as far as `who` sees them."""
    rows = []
    dirs = spend.config_dirs(cfg) if dirs is None else dirs
    user = {pid for d in dirs for pid in audit.enabled_plugins(d, d)}
    running = {p.name: [s.name for s in cfg.sessions if p.name in s.projects] for p in cfg.projects}
    shown, hidden = pools.visible(cfg, who, cfg.projects, lambda p: pools.project_pools(cfg, p)) \
        if who else (cfg.projects, 0)
    for p in shown:
        local = Path(p.path) / ".claude"
        extra = {}
        for d in dirs:      # the session may run under any profile: a plugin counts as installed in any of them
            for row in _plugins(p.path, d, skip=user):
                if row["id"] not in extra or row["installed"] and not extra[row["id"]]["installed"]:
                    extra[row["id"]] = row
        extra = [extra[k] for k in sorted(extra)]
        found = _folder(local)
        names = running[p.name]
        if who:
            names = pools.visible(cfg, who, names, lambda n: pools.pool_of(cfg, n))[0]
        rows.append({"name": p.name, "path": p.path, "agents": list(p.agents), "sessions": names, "plugins": extra,
                     "skills": found["skills"], "agent_types": found["agents"]})
        if providers.pin_mark(cfg, p.agent):        # only once a non-Claude provider is configured
            rows[-1]["pinned"] = "tier 1"
        if pools.multi(cfg):
            rows[-1]["pool"] = next((pools.pool_of(cfg, n) for n in names), None)      # a visible session's, never a hidden one's
    return rows, hidden


def _catalog():
    try:
        cat = agentcatalog.load()
    except agentcatalog.CatalogError:
        return []
    if cat is None:
        return []
    return [{"name": a.name, "description": a.description} for a in cat.agents.values()]


def _commands(parser):
    if parser is None:
        return []
    for action in parser._actions:     # argparse keeps subcommands in its _SubParsersAction
        if hasattr(action, "_choices_actions"):
            return [{"name": c.dest, "help": c.help or ""} for c in action._choices_actions
                    if not c.dest.startswith("_")]
    return []


def _herdr_sessions(cfg=None, who=None):
    """({"running": [...], "stopped": [...]}, hidden) of Herdr's sessions (a mailbox in a stopped one has no reader),
    or (None, 0) when Herdr cannot say. `who` sees only the sessions of the pools it may; a Herdr session the
    config does not name has no pool."""
    known = herdr.session_states()
    if known is None:
        return None, 0
    hidden = 0
    if who:
        names, hidden = pools.visible(cfg, who, list(known), lambda n: pools.pool_of(cfg, n))
        known = {n: known[n] for n in names}
    return {"running": sorted(n for n, up in known.items() if up),
            "stopped": sorted(n for n, up in known.items() if not up)}, hidden


HIDDEN_NOUN = {"projects": "project", "profiles": "profile", "sessions": "session"}      # what a section hides
HIDDEN_IN = {"projects": "projects", "profiles": "profiles", "platform": "sessions"}      # section -> what it hides


def build(cfg, parser=None, section=None, who=None):
    """The map; Herdr is asked about its sessions only for the whole map or the `platform` section. With `who` (a
    pools.Caller) the projects, profiles and sessions of pools it does not see are left out and counted in
    `hidden` (the key is absent when nothing was)."""
    operator = cfg.hq["specialists"].get("platform")
    profiles, h_profiles = _profiles(cfg, who)
    projects, h_projects = _projects(cfg, who, dirs=[p["dir"] for p in profiles] if who else None)
    hs, h_sessions = _herdr_sessions(cfg, who) if section in (None, "platform") else (None, 0)
    m = {"projects": projects, "profiles": profiles, "catalog": _catalog(),
         "commands": _commands(parser), "specialists": dict(cfg.hq["specialists"]),
         "knowledge": list(cfg.hq["knowledge"]),
         "platform": {"operator": operator, "rule": "delegate" if operator else "self", "herdr_sessions": hs}}
    hidden = {k: n for k, n in (("projects", h_projects), ("profiles", h_profiles), ("sessions", h_sessions)) if n}
    if hidden:
        m["hidden"] = hidden
    return m


def _cut(text):
    text = " ".join(str(text).split())
    return text if len(text) <= CUT else text[:CUT - 1] + "…"


def _named(rows, indent="    "):
    return [f"{indent}{r['name']}: {_cut(r['description'])}" if r["description"] else f"{indent}{r['name']}"
            for r in rows]


def _text(m, section, split=None):
    """The lines of one section; `split(rows)` groups the rows of projects and profiles under headings."""
    split = split or (lambda rows: [(None, rows)])
    out = [f"## {section}"]
    if section == "projects":
        for heading, rows in split(m["projects"]):
            out += [heading] if heading else []
            for p in rows:
                out.append(f"- {p['name']} ({p['path']}); agents {', '.join(p['agents']) or '-'}; "
                           f"sessions {', '.join(p['sessions']) or '-'}" + (f"  [pinned: {p['pinned']}]" if p.get("pinned") else ""))
                for kind in ("skills", "agent_types"):
                    if p[kind]:
                        out += [f"  project {kind.replace('_', ' ')}:"] + _named(p[kind])
                for pl in p["plugins"]:
                    out.append(f"  project plugin {pl['id']}" + ("" if pl["installed"] else " (not installed)"))
    elif section == "profiles":
        for heading, rows in split(m["profiles"]):
            out += [heading] if heading else []
            for pr in rows:
                out.append(f"- profile {pr['dir']}")
                for pl in pr["plugins"]:
                    out.append(f"  plugin {pl['id']}" + ("" if pl["installed"] else " (not installed)"))
                    for kind in ("skills", "agents"):
                        if pl[kind]:
                            out += [f"    {kind}:"] + _named(pl[kind], "      ")
                for kind in ("skills", "agents"):
                    if pr[kind]:
                        out += [f"  own {kind}:"] + _named(pr[kind])
    elif section == "catalog":
        out += _named(m["catalog"], "- ") or ["- none (no agents.toml)"]
    elif section == "commands":
        out += [f"- hk {c['name']}: {_cut(c['help'])}" for c in m["commands"]]
    elif section == "specialists":
        out += [f"- {topic}: {agent}" for topic, agent in sorted(m["specialists"].items())] or \
            ["- none ([hq] specialists in the config)"]
    elif section == "knowledge":
        out += [f"- {k['name']}: {k['how']}" for k in m["knowledge"]] or ["- none ([hq] knowledge in the config)"]
    elif section == "platform":
        op = m["platform"]["operator"]
        out.append(f"operator: {op} — ask them for platform actions" if op
                   else "operator: none — run platform actions yourself with hk")
        hs = m["platform"].get("herdr_sessions")
        out.append(f"Herdr sessions running: {', '.join(hs['running']) or 'none'}; stopped: {', '.join(hs['stopped']) or 'none'}"
                   " (address agents in a running one)" if hs else "Herdr sessions: unknown (no Herdr to ask)")
    return out


def show(cfg, section=None, as_json=False, parser=None):
    if section is not None and section not in SECTIONS:
        raise SystemExit(f"hk map: unknown section {section!r}; use one of {', '.join(SECTIONS)}")
    who = pools.caller(cfg)
    m = build(cfg, parser=parser, section=section, who=who)
    hidden = m.get("hidden", {})
    if section:
        hidden = {k: n for k, n in hidden.items() if HIDDEN_IN.get(section) == k}
    if as_json:
        out = {k: v for k, v in m.items() if k != "hidden"} if section is None else {section: m[section]}
        print(json.dumps({**out, **({"hidden": hidden} if hidden else {})}, ensure_ascii=False, indent=2))
        return 0

    def split(rows):
        return pools.groups(cfg, who, rows, lambda r: r.get("pool"))
    lines = []
    for s in [section] if section else SECTIONS:
        lines += _text(m, s, split) + [""]
    notes = [pools.hidden_line(hidden[k], HIDDEN_NOUN[k]) for k in ("projects", "profiles", "sessions") if k in hidden]
    print("\n".join(["\n".join(lines).rstrip()] + notes))
    return 0
