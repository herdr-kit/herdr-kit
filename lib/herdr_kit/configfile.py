# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Write and edit the config file as text (stdlib has no TOML writer; this keeps the user's comments)."""
import json
import re
from pathlib import Path

from .config import config_dir


def s(v):
    """TOML basic string (JSON escaping is a valid subset)."""
    return json.dumps(str(v), ensure_ascii=False)


def arr(values):
    return "[" + ", ".join(s(v) for v in values) + "]"


def tilde(path):
    home = str(Path.home())
    p = str(path)
    return "~" + p[len(home):] if p == home or p.startswith(home + "/") else p


def project_block(name, path, agents=None, agent=None, layout=None, tabs=()):
    lines = ["[[project]]", f"name = {s(name)}", f"path = {s(tilde(path))}"]
    if agents:
        lines.append(f"agents = {arr(agents)}")
    if agent:
        lines.append(f"agent = {s(agent)}")
    if layout and layout != "single":
        lines.append(f"layout = {s(layout)}")
    for label, cmd in tabs:
        lines += ["[[project.tabs]]", f"label = {s(label)}", f"lazy_command = {s(cmd)}"]
    return "\n".join(lines) + "\n"


def session_block(name, alias="", env=None, autostart=None, profile=None):
    lines = ["[[session]]", f"name = {s(name)}"]
    if profile:
        lines.append(f"profile = {s(profile)}")
    if alias:
        lines.append(f"alias = {s(alias)}")
    if env:
        lines.append("env = { " + ", ".join(f"{k} = {s(tilde(v))}" for k, v in env.items()) + " }")
    if autostart is not None:
        lines.append(f"autostart = {arr(autostart)}")
    return "\n".join(lines) + "\n"


def profile_block(name, pool=None, env=None):
    """A [[profile]] table; `pool` is written only when given (the default pool is the default), env as given."""
    lines = ["[[profile]]", f"name = {s(name)}"]
    if pool:
        lines.append(f"pool = {s(pool)}")
    if env:
        lines.append("env = { " + ", ".join(f"{k} = {s(v)}" for k, v in env.items()) + " }")
    return "\n".join(lines) + "\n"


def render(agent="claude", agent_args=(), autostart=(), features=None, sessions=(), projects=(), plugins=(),
           compact=None, profiles=(), pools=()):
    """Full config text. sessions/projects/profiles: lists of dicts for session_block/project_block/profile_block;
    compact: None (off, the default) or {"dry_run": bool} to turn it on. No profiles (the default) writes none;
    `pools` are names of pools that get an (otherwise empty) [[pool]] table, so `hk doctor` finds them declared."""
    features = features or {}
    out = [
        "# herdr-kit configuration. Docs: README.md and docs/reference/ in the herdr-kit folder (`herdr-kit doctor` shows where).",
        "# Every field is optional. After editing run `hk up` (or ctrl+b shift+u inside Herdr).",
        "version = 1",
        "",
        "[defaults]",
        f"agent = {s(agent)}            # claude, codex, gemini, opencode, cursor, copilot, amp … or \"none\"",
        f"agent_args = {arr(agent_args)}",
        f"autostart = {arr(autostart)}          # projects whose agent starts with the session; [\"*\"] = all",
        "",
        "[features]",
    ]
    defaults = {"hq": False, "notifications": True, "ci_status": "auto", "window_title": True,
                "keybindings": True, "auto_update": True}
    notes = {"hq": "coordinator workspace that delegates work to project agents",
             "notifications": "desktop notifications from sessions you are not attached to",
             "ci_status": "GitHub Actions status per workspace (needs `gh`); true, false or \"auto\"",
             "window_title": "terminal title: session (account): workspace",
             "keybindings": "ctrl+b shift+c / shift+a / shift+u in Herdr",
             "auto_update": "update herdr-kit automatically (once a day)"}
    for k, v in {**defaults, **features}.items():
        val = s(v) if isinstance(v, str) else str(v).lower()
        out.append(f"{k} = {val}".ljust(26) + f"# {notes.get(k, '')}")
    out.append("")
    out += ["# Herdr add-ons from herdr-kit's catalog (`hk plugins` lists them; \"recommended\" = all recommended).",
            "[plugins]",
            f"install = {arr(plugins)}",
            ""]
    if compact is not None:
        out += ["# Automatic /compact and /clear of agents whose context grew (`hk compact status`, docs/reference/compact.md).",
                "[compact]",
                "enabled = true",
                f"dry_run = {str(compact['dry_run']).lower()}".ljust(26) + "# true: only log what it would do",
                ""]
    if profiles:
        out.append("# Profiles: one account each, in a pool. Accounts of one pool may share work (switch, handoff, inbox);")
        out.append("# a wall stands between pools. A [[session]] names its profile. `hk profile list` shows them.")
        for prof in profiles:
            out.append(profile_block(**prof))
        for name in pools:
            out.append(f"[[pool]]\nname = {s(name)}\n")
    if sessions:
        out.append("# Herdr sessions managed by herdr-kit. `alias` becomes a shell command that opens the session.")
        for sess in sessions:
            out.append(session_block(**sess))
    else:
        out += ["# No [[session]] blocks: herdr-kit manages the default Herdr session (`herdr` / `hk open`).",
                "# Example of a separate session per Claude Code profile:",
                "# [[session]]",
                "# name = \"work\"",
                "# alias = \"hw\"",
                "# env = { CLAUDE_CONFIG_DIR = \"~/.claude-work\" }",
                ""]
    if projects:
        out.append("# Projects: one workspace each. Add more with `hk add <path>`.")
        for p in projects:
            out.append(project_block(**p))
    else:
        out += ["# Projects: one workspace each. Add them with `hk add <path>` or a block like:",
                "# [[project]]",
                "# name = \"my-app\"",
                "# path = \"~/code/my-app\"",
                "# [[project.tabs]]          # optional extra tab; the command starts when you first open it",
                "# label = \"Dev\"",
                "# lazy_command = \"npm run dev\"",
                ""]
    return "\n".join(out).rstrip("\n") + "\n"


def append_project(config_file, **project):
    text = config_file.read_text() if config_file.exists() else ""
    config_file.parent.mkdir(parents=True, exist_ok=True)
    config_file.write_text(text.rstrip("\n") + ("\n\n" if text.strip() else "") + project_block(**project))


def append_profile(config_file, **profile):
    """Append a [[profile]] table (the file is created when missing); the rest of the file is left as it is."""
    text = config_file.read_text() if config_file.exists() else ""
    config_file.parent.mkdir(parents=True, exist_ok=True)
    config_file.write_text(text.rstrip("\n") + ("\n\n" if text.strip() else "") + profile_block(**profile))


HEADER_RE = re.compile(r"^\s*\[")


def remove_project(path, name):
    """Remove the [[project]] block (with its [[project.tabs]]) named `name`. Returns True if found."""
    lines = path.read_text().splitlines(keepends=True)
    out, i, found = [], 0, False
    while i < len(lines):
        if lines[i].strip() == "[[project]]":
            j = i + 1
            while j < len(lines) and not (HEADER_RE.match(lines[j]) and lines[j].strip() != "[[project.tabs]]"):
                j += 1
            blk = lines[i:j]
            if any(re.match(rf'^\s*name\s*=\s*"{re.escape(name)}"\s*(#.*)?$', ln) for ln in blk):
                found = True
                while out and not out[-1].strip():
                    out.pop()
                out.append("\n")
                i = j
                continue
            out += blk
            i = j
            continue
        out.append(lines[i])
        i += 1
    if found:
        path.write_text("".join(out).strip("\n") + "\n")
    return found


def default_path():
    return config_dir() / "config.toml"


def set_plugins(config_file, ids):
    """Set `[plugins] install = [...]`, adding the table if needed."""
    text = config_file.read_text() if config_file.exists() else ""
    line = f"install = {arr(ids)}"
    m = re.search(r"^\[plugins\]\s*$", text, re.M)
    if m:
        end = re.search(r"^\s*\[", text[m.end():], re.M)
        section = text[m.end(): m.end() + end.start()] if end else text[m.end():]
        if re.search(r"^[ \t]*install[ \t]*=", section, re.M):
            section = re.sub(r"^[ \t]*install[ \t]*=.*$", line, section, count=1, flags=re.M)
        else:
            section = "\n" + line + section
        text = text[:m.end()] + section + (text[m.end() + end.start():] if end else "")
    else:
        block = f"[plugins]\n{line}\n\n"
        first = re.search(r"^\[\[", text, re.M)
        text = text[:first.start()] + block + text[first.start():] if first else text.rstrip("\n") + "\n\n" + block
    config_file.parent.mkdir(parents=True, exist_ok=True)
    config_file.write_text(text.rstrip("\n") + "\n")
