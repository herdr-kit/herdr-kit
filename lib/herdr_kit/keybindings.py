# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Managed block of herdr-kit keybindings (and the $ci sidebar row) in Herdr's config.toml."""
import os
import re
import shutil
import time
from pathlib import Path

BEGIN = "# >>> herdr-kit (managed by herdr-kit; edits inside this block are overwritten) >>>"
END = "# <<< herdr-kit <<<"
BLOCK_RE = re.compile(re.escape(BEGIN) + r".*?" + re.escape(END) + r"\n?", re.S)

KEYS = [
    ("prefix+shift+c", "start-agent", "start the configured agent in this pane"),
    ("prefix+shift+a", "new-agent-pane", "split + start the configured agent"),
    ("prefix+shift+u", "reconcile", "create missing workspaces from the herdr-kit config"),
]

SIDEBAR = '''[ui.sidebar.spaces]
row_gap = 0
rows = [
  ["state_icon", "workspace", { token = "$ci", rules = [{ equals = "✓", fg = "#98c379" }, { equals = "✗", fg = "#e06c75", bold = true }, { equals = "…", fg = "#e5c07b" }] }],
  ["branch", "git_status"],
]
'''


def herdr_config_path():
    p = os.environ.get("HERDR_CONFIG_PATH")
    if p:
        return Path(p)
    base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "herdr" / "config.toml"


def block(cfg, outside):
    lines = [BEGIN]
    for key, action, desc in KEYS:
        if re.search(rf'^\s*key\s*=\s*"{re.escape(key)}"', outside, re.M):
            lines.append(f"# {key} is already bound elsewhere in this file; herdr-kit.{action} left unbound")
            continue
        lines += ["[[keys.command]]", f'key = "{key}"', 'type = "plugin_action"',
                  f'command = "herdr-kit.{action}"', f'description = "{desc}"', ""]
    from . import plugins
    for item_id, key, entry in plugins.keybinding_entries(cfg):
        if re.search(rf'^\s*key\s*=\s*"{re.escape(key)}"', outside, re.M):
            lines.append(f"# {key} is already bound elsewhere in this file; {item_id} shortcut left unbound")
            continue
        lines += [f"# {item_id}", *entry, ""]
    if cfg.feature("ci_status") is not False and "[ui.sidebar.spaces]" not in outside:
        lines.append("# Workspace rows with the CI status of the current branch ($ci token from herdr-kit)")
        lines.append(SIDEBAR)
    lines.append(END)
    return "\n".join(lines) + "\n"


def render(cfg, text):
    outside = BLOCK_RE.sub("", text)
    if not cfg.feature("keybindings"):
        return outside
    # Keep the block last: TOML tables run until the next header, so nothing may follow it.
    return outside.rstrip("\n") + ("\n\n" if outside.strip() else "") + block(cfg, outside)


def install(cfg, quiet=False, dry=False):
    """Write the managed block; returns True when the file changed. Backs up the previous file."""
    path = herdr_config_path()
    text = path.read_text() if path.exists() else ""
    new = render(cfg, text)
    if new == text:
        return False
    if dry:
        return True
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists():
        shutil.copy(path, path.with_name(f"config.toml.bak-herdr-kit-{time.strftime('%Y%m%d%H%M%S')}"))
    path.write_text(new)
    if not quiet:
        print(f"updated keybindings in {path}")
    return True


def present():
    path = herdr_config_path()
    return path.exists() and BEGIN in path.read_text()
