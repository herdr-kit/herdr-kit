# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""What a project loads at Claude Code startup, measured without writing anything: CLAUDE.md with its `@path`
imports, unscoped rules, the MEMORY.md of each profile and the MCP servers of `.mcp.json`; an estimate of how
the first call splits by source (skill, agent and command descriptions, plugins; tokens are bytes / 4)."""
import json
import re
import statistics
import sys
import time
from pathlib import Path

MAX_DEPTH = 5
CLAUDE_MD_LINES = 200
MEMORY_LINES = 200
MEMORY_BYTES = 25 * 1024
_IMPORT = re.compile(r"(?:^|(?<=\s))@(\S+)")


def slug(path: str) -> str:
    """Claude Code's project folder name: every character other than a letter or digit becomes `-`."""
    return re.sub(r"[^A-Za-z0-9]", "-", path)


def _read(path: Path) -> tuple[str, int]:
    data = path.read_bytes()
    return data.decode("utf-8", errors="replace"), len(data)


def _imports(text: str, base: Path) -> list[Path]:
    found, fenced = [], False
    for line in _lines(text):
        if line.lstrip().startswith(("```", "~~~")):
            fenced = not fenced
            continue
        if fenced:
            continue
        line = re.sub(r"`[^`]*`", "", line)
        for m in _IMPORT.finditer(line):
            raw = m.group(1).rstrip(".,;:)")
            p = Path(raw).expanduser()
            found.append(p if p.is_absolute() else base / p)
    return found


def _lines(text: str) -> list[str]:
    """Lines split on "\n" only (form feeds and U+2028 are not line breaks for Claude Code)."""
    lines = text.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return lines


def claude_md(project_dir: Path, stop: Path | None = None) -> dict:
    """Lines and bytes of what Claude Code loads: CLAUDE.md, CLAUDE.local.md and .claude/CLAUDE.md of the project,
    CLAUDE.md and CLAUDE.local.md of every ancestor directory (up to `stop`, default the filesystem root, both
    excluded) and their imports (depth 5, each real path once). The user-level file of a profile is not counted.
    Breadth-first, so a file shared by a deep and a shallow chain is expanded from its shallowest depth."""
    root = Path(project_dir).resolve()
    seen: set[Path] = set()
    files: list[dict] = []
    queue = [(root / "CLAUDE.md", 0), (root / "CLAUDE.local.md", 0), (root / ".claude" / "CLAUDE.md", 0)]
    stop = Path(stop).resolve() if stop is not None else Path(root.anchor)
    for parent in root.parents:
        if parent == stop:
            break
        queue += [(parent / "CLAUDE.md", 0), (parent / "CLAUDE.local.md", 0)]
    while queue:
        path, depth = queue.pop(0)
        try:
            real = path.resolve()
            if real in seen or not real.is_file():
                continue
            text, size = _read(real)
        except OSError:
            continue
        seen.add(real)
        files.append({"path": str(real), "lines": len(_lines(text)), "bytes": size,
                      "outside": not real.is_relative_to(root)})
        if depth < MAX_DEPTH:
            queue.extend((target, depth + 1) for target in _imports(text, real.parent))
    return {"files": files, "lines": sum(f["lines"] for f in files), "bytes": sum(f["bytes"] for f in files)}


def _has_paths(text: str) -> bool:
    lines = _lines(text.lstrip("\ufeff"))
    if not lines or lines[0].strip() != "---":
        return False
    for line in lines[1:]:
        if line.strip() == "---":
            break
        if re.match(r"paths\s*:", line):
            return True
    return False


def unscoped_rules(project_dir: Path) -> list[str]:
    """Rule files under .claude/rules whose frontmatter has no `paths:` key (loaded every session)."""
    root = Path(project_dir)
    rules = root / ".claude" / "rules"
    out = []
    for p in sorted(rules.rglob("*.md")) if rules.is_dir() else []:
        try:
            text, _ = _read(p)
        except OSError:
            continue
        if not _has_paths(text):
            out.append(p.relative_to(root).as_posix())
    return out


def memory(project_dir: Path, config_dirs: list[Path]) -> dict:
    """MEMORY.md of the project in each config dir; a session loads one profile's file, so the largest distinct
    real file counts."""
    name = slug(str(Path(project_dir).resolve()))
    seen: set[Path] = set()
    profiles: list[str] = []
    total_bytes = total_lines = loaded = 0
    truncated = False
    for cfg in config_dirs:
        f = Path(cfg) / "projects" / name / "memory" / "MEMORY.md"
        try:
            if not f.is_file():
                continue
            real = f.resolve()
            profiles.append(Path(cfg).name)
            if real in seen:
                continue
            text, size = _read(real)
        except OSError:
            continue
        seen.add(real)
        lines = len(_lines(text))
        total_bytes = max(total_bytes, size)
        total_lines = max(total_lines, lines)
        head = "".join(ln + "\n" for ln in _lines(text)[:MEMORY_LINES]).encode()
        loaded = max(loaded, min(len(head), MEMORY_BYTES))
        truncated = truncated or lines > MEMORY_LINES or size > MEMORY_BYTES
    return {"bytes": total_bytes, "lines": total_lines, "truncated": truncated, "profiles": profiles,
            "loaded_bytes": loaded}


def mcp_servers(project_dir: Path) -> int | str:
    """Number of keys of `mcpServers` in `.mcp.json` (0 when missing, "unreadable" on bad JSON)."""
    f = Path(project_dir) / ".mcp.json"
    if not f.exists():
        return 0
    try:
        servers = json.loads(f.read_bytes().decode("utf-8", errors="replace")).get("mcpServers", {})
        return len(servers) if isinstance(servers, dict) else "unreadable"
    except (OSError, ValueError, AttributeError):
        return "unreadable"


def first_contexts(dirs: list[Path], since: float) -> dict[str, list[int]]:
    """{project folder: [first-call context]} of the main transcripts modified since `since`: input + cache read +
    cache write tokens of the first line with `message.usage`. Subagent transcripts are not read."""
    out: dict[str, list[int]] = {}
    for cdir in dirs:
        root = Path(cdir) / "projects"
        if not root.is_dir():
            continue
        for folder in sorted(p for p in root.iterdir() if p.is_dir()):
            for f in sorted(folder.glob("*.jsonl")):
                try:
                    if f.stat().st_mtime < since:
                        continue
                    ctx = _first_usage(f)
                except OSError:
                    continue
                if ctx is not None:
                    out.setdefault(folder.name, []).append(ctx)
    return out


def _first_usage(f: Path) -> int | None:
    with open(f, errors="replace") as fh:
        for line in fh:
            if '"usage"' not in line:
                continue
            try:
                u = json.loads(line)["message"]["usage"]
                total = sum(int(u.get(k) or 0) for k in
                            ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens"))
                if total > 0:
                    return total
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
    return None


def _json(path: Path) -> dict:
    try:
        data = json.loads(Path(path).read_bytes().decode("utf-8", errors="replace"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _enabled(path: Path) -> dict:
    """The `enabledPlugins` map of a settings file; no other key is ever read out of it."""
    value = _json(path).get("enabledPlugins")
    return {k: v for k, v in value.items() if isinstance(v, bool)} if isinstance(value, dict) else {}


def enabled_plugins(project_dir: Path, config_dir: Path) -> list[str]:
    """Plugin ids enabled for a project: the config dir's settings.json, overridden key by key by the project's
    `.claude/settings.json` and `.claude/settings.local.json` (true enables, false disables)."""
    merged: dict[str, bool] = {}
    local = Path(project_dir) / ".claude"
    for f in (Path(config_dir) / "settings.json", local / "settings.json", local / "settings.local.json"):
        merged.update(_enabled(f))
    return sorted(k for k, v in merged.items() if v)


def _frontmatter(path: Path) -> tuple[int, bool]:
    """(bytes of the `name` and `description` values of a file's YAML frontmatter, folded and block scalars
    included; whether `disable-model-invocation` is true). (0, False) without frontmatter."""
    try:
        text, _ = _read(path)
    except OSError:
        return 0, False
    lines = _lines(text.lstrip("\ufeff"))
    if not lines or lines[0].strip() != "---":
        return 0, False
    total, key, parts, disabled = 0, None, [], False

    def flush():
        nonlocal total, disabled
        if key == "disable-model-invocation":
            disabled = " ".join(parts).strip().strip("\"'").lower() == "true"
        if key in ("name", "description"):
            value = " ".join(p for p in parts if p).strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            total += len(value.encode())

    for line in lines[1:]:
        if line.strip() == "---":
            break
        m = re.match(r"([A-Za-z_][\w-]*)\s*:\s*(.*)$", line)
        if m:
            flush()
            key, first = m.group(1), m.group(2).strip()
            parts = [] if re.fullmatch(r"[>|][+-]?\d*", first) else [first]
        elif key and (line[:1] in (" ", "\t") or not line.strip()):
            parts.append(line.strip())
    else:
        return 0, False  # no closing marker: not frontmatter
    flush()
    return total, disabled


def _installed_path(project_dir: Path, plugin_id: str, installed: dict) -> Path | None:
    entries = installed.get("plugins", {}).get(plugin_id) if isinstance(installed.get("plugins"), dict) else None
    best = None
    root = Path(project_dir).resolve()
    for e in entries if isinstance(entries, list) else []:
        if not isinstance(e, dict) or not isinstance(e.get("installPath"), str):
            continue
        if e.get("scope") == "project":
            try:
                if not (isinstance(e.get("projectPath"), str)
                        and root.is_relative_to(Path(e["projectPath"]).expanduser().resolve())):
                    continue
            except (OSError, ValueError):
                continue
        elif e.get("scope") != "user":
            continue
        if best is None or str(e.get("lastUpdated") or "") > str(best.get("lastUpdated") or ""):
            best = e
    return Path(best["installPath"]) if best else None


def _folder(base: Path) -> dict[str, tuple[int, int]]:
    """{kind: (count, bytes)} of the skills, agents and commands under `base`."""
    files = {"skills": sorted(base.glob("skills/*/SKILL.md")), "agents": sorted(base.glob("agents/*.md")),
             "commands": sorted(base.glob("commands/**/*.md"))}
    out = {}
    for kind, paths in files.items():
        read = [_frontmatter(f) for f in paths]
        if kind == "skills":  # a skill hidden from the model is not listed to it
            read = [r for r in read if not r[1]]
        out[kind] = (len(read), sum(r[0] for r in read))
    return out


def descriptions(project_dir: Path, config_dir: Path) -> dict:
    """Skill, agent and command descriptions a session loads: counts and bytes of `name` + `description`, in total
    and per source (enabled plugins by id, the user's and the project's folders as `user` and `project`)."""
    installed = _json(Path(config_dir) / "plugins" / "installed_plugins.json")
    sources: list[tuple[str, bool, dict]] = []
    for pid in enabled_plugins(project_dir, config_dir):
        path = _installed_path(project_dir, pid, installed)
        sources.append((pid, path is not None, _folder(path) if path else {}))
    for name, base in (("user", Path(config_dir)), ("project", Path(project_dir) / ".claude")):
        found = _folder(base)
        if any(c for c, _ in found.values()):
            sources.append((name, True, found))
    out = {k: {"count": 0, "bytes": 0} for k in ("skills", "agents", "commands")}
    plugins = []
    listed = isinstance(installed.get("plugins"), dict)
    for sid, ok, found in sources:
        for kind, (count, size) in found.items():
            out[kind]["count"] += count
            out[kind]["bytes"] += size
        plugins.append({"id": sid, "bytes": sum(b for _, b in found.values()), "installed": ok})
    enabled = [p for p in plugins if p["id"] not in ("user", "project")]
    out["unknown"] = bool(enabled) and not listed
    out["not_installed"] = 0 if out["unknown"] else sum(1 for p in enabled if not p["installed"])
    out["plugins"] = sorted(plugins, key=lambda p: (-p["bytes"], p["id"]))
    return out


def sources(row: dict, desc: dict) -> dict:
    """Token estimates (bytes / 4) of what a first call holds by source; `rest` is the median first call minus the
    estimates, never negative (None without a median)."""
    est = {"claude_md": row["claude_md"]["bytes"] // 4, "rules": row.get("unscoped_rules_bytes", 0) // 4,
           "memory": row["memory"].get("loaded_bytes", min(row["memory"]["bytes"], MEMORY_BYTES)) // 4}
    est.update({k: desc[k]["bytes"] // 4 for k in ("skills", "agents", "commands")})
    median = row.get("first_call_median")
    est["rest"] = None if median is None else max(0, median - sum(est.values()))
    return est


def _k(n: int) -> str:
    return f"{round(n / 1000)}k"


def _kb(n: int) -> str:
    return f"{n / 1024:.1f} KB"


def _rules_bytes(project_dir: Path, rules: list[str]) -> int:
    total = 0
    for r in rules:
        try:
            total += (Path(project_dir) / r).stat().st_size
        except OSError:
            pass
    return total


def _row(project, dirs: list[Path], contexts: dict[str, list[int]]) -> dict:
    path = Path(project.path).expanduser()
    row = {"project": project.name, "path": str(path)}
    if not path.is_dir():
        row["missing"] = True
        return row
    resolved = path.resolve()
    ctx = sorted(contexts.get(slug(str(resolved)), []))
    cm, mem = claude_md(resolved), memory(resolved, dirs)
    rules, mcp = unscoped_rules(resolved), mcp_servers(resolved)
    row.update(missing=False, first_call_median=int(statistics.median(ctx)) if ctx else None,
               first_call_n=len(ctx), claude_md=cm, unscoped_rules=rules, memory=mem, mcp=mcp,
               unscoped_rules_bytes=_rules_bytes(resolved, rules))
    cfg_dir = next((d for d in dirs if (d / "settings.json").is_file()), dirs[0] if dirs else Path("/nonexistent"))
    desc = descriptions(resolved, cfg_dir.expanduser())
    row["sources"] = sources(row, desc)
    row["source_counts"] = {k: desc[k]["count"] for k in ("skills", "agents", "commands")}
    row["plugins"] = desc["plugins"][:5]
    row["plugins_unknown"] = desc["unknown"]
    row["plugins_not_installed"] = desc["not_installed"]
    missed = []
    if cm["lines"] > CLAUDE_MD_LINES:
        missed.append(f"CLAUDE.md {cm['lines']} lines, target under {CLAUDE_MD_LINES}")
    if mem["truncated"]:
        missed.append(f"MEMORY.md {_kb(mem['bytes'])} / {mem['lines']} lines, only the first "
                      f"{MEMORY_LINES} lines / {_kb(MEMORY_BYTES)} load")
    if rules:
        missed.append(f"{len(rules)} unscoped rule file(s) load every session")
    row["missed"] = missed
    return row


def _text(row: dict) -> list[str]:
    if row.get("missing"):
        return [f"{row['project']}  missing ({row['path']})"]
    cm = row["claude_md"]
    outside = sum(1 for f in cm["files"] if f["outside"])
    first = (f"first call median {_k(row['first_call_median'])} (n={row['first_call_n']})"
             if row["first_call_n"] else "first call no data")
    mem = row["memory"]
    if mem["profiles"]:
        memory_text = f"MEMORY {_kb(mem['bytes'])}" + (" truncated" if mem["truncated"] else "")
    else:
        memory_text = "MEMORY none"
    head = (f"{row['project']}  {first}  CLAUDE.md {cm['lines']} lines / {_kb(cm['bytes'])} "
            f"({len(cm['files'])} files, {outside} outside)  rules unscoped {len(row['unscoped_rules'])}  "
            f"{memory_text}  MCP {row['mcp']}")
    lines = [head, _sources_line(row)]
    big = [p for p in row["plugins"][:3] if p["bytes"]]
    if big:
        lines.append("    largest plugins: " + ", ".join(f"{p['id'].split('@')[0]} {_k(p['bytes'] // 4)}" for p in big))
    return lines + [f"    missed: {m}" for m in row["missed"]]


def _sources_line(row: dict) -> str:
    s, n = row["sources"], row["source_counts"]
    rest = "n/a" if s["rest"] is None else _k(s["rest"])

    def part(kind):
        if row["plugins_unknown"]:
            return f"{kind} unknown"
        extra = (f" ({row['plugins_not_installed']} not installed)"
                 if kind == "skills" and row["plugins_not_installed"] else "")
        return f"{kind} {_k(s[kind])} ({n[kind]}){extra}"
    return (f"    sources ~tokens: CLAUDE.md {_k(s['claude_md'])}  rules {_k(s['rules'])}  MEMORY {_k(s['memory'])}  "
            f"{part('skills')}  {part('agents')}  {part('commands')}  rest {rest}")


def startup(cfg, days: int = 7, as_json: bool = False, dirs=None, projects=None, split=None, hidden="") -> int:
    """One row per configured project, the heaviest first call at the top. Read-only. A caller behind a pool wall
    passes `dirs` (the config dirs it may scan), `projects` (the ones it may see), `split` (rows -> [(heading, rows)])
    and `hidden` (the line that says what was left out, printed last)."""
    from . import spend
    dirs = [Path(d) for d in (spend.config_dirs(cfg) if dirs is None else dirs)]
    contexts = first_contexts(dirs, time.time() - days * 86400)
    rows = [_row(p, dirs, contexts) for p in (cfg.projects if projects is None else projects)]
    rows.sort(key=lambda r: (r.get("first_call_median") is None, -(r.get("first_call_median") or 0), r["project"]))
    if as_json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        if hidden:          # the list keeps its shape: the count goes to stderr, stdout stays valid JSON
            print(hidden, file=sys.stderr)
    else:
        for heading, group in (split(rows) if split else None) or [(None, rows)]:
            if heading:
                print(heading)
            for r in group:
                print("\n".join(_text(r)))
        if hidden:
            print(hidden)
    return 0
