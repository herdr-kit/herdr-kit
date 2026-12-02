# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Machine setup steps shared by `init`, `doctor --fix` and post-update: Herdr plugin link, shell rc
hook, agent integrations."""
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

from . import herdr
from .reconcile import ROOT

PLUGIN_ID = "herdr-kit"
RC_BEGIN = "# >>> herdr-kit >>>"
RC_END = "# <<< herdr-kit <<<"
# The one rule for the shell hook block: a marker counts only as a whole line (blanks around it allowed), and a block runs
# from a begin line to the next end line with no other begin line between. Anything else in an rc file is the user's own.
_RC_BEGIN_LINE = rf"[ \t]*{re.escape(RC_BEGIN)}[ \t]*$"
RC_BLOCK = re.compile(rf"^{_RC_BEGIN_LINE}\n(?:(?!{_RC_BEGIN_LINE})[^\n]*\n)*?[ \t]*{re.escape(RC_END)}[ \t]*(?:\n|\Z)",
                      re.M)
# The command, quoted or bare, of a `$(<command> shell-init ...)` line; a commented-out line does not count.
RC_COMMAND = re.compile(r"""^[^#\n]*\$\(\s*(?:"([^"\n]+)"|([^\s"')]+))\s+shell-init\b""", re.M)


def plugin_target():
    """(plugin folder, why) the herdr-kit Herdr plugin should be linked to: the one rule behind `plugin_status`,
    `ensure_plugin_linked`, `doctor` (check and --fix), the post-update step, the wizard and `compact install
    --release`.

    Herdr's hooks should run the code the compact daemon runs. Whether the daemon runs a release is read from its
    installed service file (`compact.service_root()`: the `.../bin/herdr-kit` in the launchd plist's
    ProgramArguments or the systemd unit's ExecStart), because that is the program launchd/systemd actually start.
    The `releases/current` symlink is not used: `hk compact install` from a checkout moves the daemon back there and
    leaves `current` behind, and the `service_installed` log entry has the same gap. When that folder lies under
    `compact.releases_dir()` and still has a `plugin/` folder, the target is that release's `plugin/`, resolved:
    the plist names `releases/<tag>` (not `current`), status compares resolved paths, and a new release is then
    linked explicitly by `compact install --release` rather than through a symlink Herdr may or may not resolve.
    Otherwise (no daemon, a daemon from a checkout, a pruned release) the target is the running code's `plugin/`."""
    from . import compact
    root = compact.service_root()
    if root is not None:
        try:
            real = Path(root).resolve()
            releases = compact.releases_dir().resolve()
        except OSError:
            real = releases = None
        if real is not None and real.is_relative_to(releases) and real != releases and (real / "plugin").is_dir():
            return real / "plugin", f"the compact daemon runs release {real.name}"
    return ROOT / "plugin", f"herdr-kit runs from {ROOT}"


def plugin_status(plugin_dir=None):
    """'linked' (to `plugin_dir`, default `plugin_target()`) | 'elsewhere:<path>' | 'missing'."""
    out = herdr.call(None, "plugin", "list", check=False)
    out = out if isinstance(out, str) else ""
    m = re.search(rf"^- {re.escape(PLUGIN_ID)} .*?\[local:(.+?)\]", out, re.M)
    if not m:
        return "missing"
    want = Path(plugin_dir or plugin_target()[0]).resolve()
    return "linked" if Path(m.group(1)).resolve() == want else f"elsewhere:{m.group(1)}"


def ensure_plugin_linked(quiet=False, plugin_dir=None):
    """Link the Herdr plugin to `plugin_dir` (default `plugin_target()`); True when it changed."""
    why = ""
    if plugin_dir is None:
        plugin_dir, why = plugin_target()
    plugin_dir = Path(plugin_dir)
    st = plugin_status(plugin_dir)
    if st == "linked":
        return False
    if st.startswith("elsewhere:"):
        herdr.call(None, "plugin", "unlink", PLUGIN_ID, check=False)
    herdr.call(None, "plugin", "link", str(plugin_dir))
    if not quiet:
        print(f"linked Herdr plugin {PLUGIN_ID} -> {plugin_dir}" + (f" ({why})" if why else ""))
    return True


def rc_file(shell=None):
    shell = shell or Path(os.environ.get("SHELL", "zsh")).name
    if shell == "bash":
        return Path.home() / (".bash_profile" if os.uname().sysname == "Darwin" and not (Path.home() / ".bashrc").exists()
                              else ".bashrc"), "bash"
    return Path(os.environ.get("ZDOTDIR") or Path.home()) / ".zshrc", "zsh"


def rc_snippet(shell):
    return (f"{RC_BEGIN}\n"
            f'eval "$("{ROOT / "bin" / "herdr-kit"}" shell-init {shell})"\n'
            f"{RC_END}\n")


def rc_installed(shell=None):
    path, _ = rc_file(shell)
    return path.exists() and RC_BLOCK.search(path.read_text()) is not None


def rc_stale(shell=None):
    """The herdr-kit folder (or else the command) that the shell hook block names, when it is not this folder's
    `bin/herdr-kit`. None when there is no rc file or block, when the block names this folder (whatever its other
    lines say), and when it runs no `shell-init` at all: such a block was emptied by hand and is left alone."""
    path, _ = rc_file(shell)
    if not path.exists():
        return None
    found = [pair for block in RC_BLOCK.findall(path.read_text()) for pair in RC_COMMAND.findall(block)]
    named = [quoted or bare for quoted, bare in found]
    # As the shell reads each command: `~` stands for the home folder in a bare word only.
    read = [os.path.expandvars(quoted or os.path.expanduser(bare)) for quoted, bare in found]
    here = os.path.realpath(ROOT / "bin" / "herdr-kit")
    # A relative command is looked up on PATH by the shell, not in a folder: it never names this one.
    if not named or any(os.path.isabs(c) and os.path.realpath(c) == here for c in read):
        return None
    last = Path(named[-1])
    return str(last.parent.parent) if last.parts[-2:] == ("bin", "herdr-kit") else named[-1]


def remove_rc():
    """Remove the shell hook block from every rc file that has it; returns the changed paths."""
    pattern = re.compile(r"\n*" + RC_BLOCK.pattern, RC_BLOCK.flags)     # with the blank lines above the block
    changed = []
    for shell in ("zsh", "bash"):
        path, _ = rc_file(shell)
        if path.exists() and RC_BLOCK.search(path.read_text()):
            path.write_text(pattern.sub("\n", path.read_text()).rstrip("\n") + "\n")
            changed.append(path)
    return changed


def install_rc(shell=None, dry=False):
    """Add (or refresh) the shell hook block; returns the rc path when it changed."""
    path, shell = rc_file(shell)
    text = path.read_text() if path.exists() else ""
    snippet = rc_snippet(shell)
    if RC_BLOCK.search(text):
        new = RC_BLOCK.sub(lambda _: snippet, text)    # literally: a backslash in the folder path is not a regex escape
    else:
        new = text.rstrip("\n") + ("\n\n" if text else "") + snippet
    if new == text:
        return None
    if not dry:
        if path.exists():
            shutil.copy(path, path.with_name(f"{path.name}.bak-herdr-kit-{time.strftime('%Y%m%d%H%M%S')}"))
        path.write_text(new)
    return path


def integration_state(kind, env=None):
    """Herdr integration state for an agent kind: 'current', 'outdated', 'not installed', None (unknown)."""
    e = {**herdr.base_env(), **(env or {})}
    p = subprocess.run([herdr.binary(), "integration", "status"], env=e, capture_output=True, text=True, timeout=20)
    for line in p.stdout.splitlines():
        m = re.match(rf"^{re.escape(kind)}(?: \(experimental\))?: ([a-z ]+?)(?: \(|$)", line)
        if m:
            return m.group(1).strip()
    return None


def install_integration(kind, env=None):
    e = {**herdr.base_env(), **(env or {})}
    return subprocess.run([herdr.binary(), "integration", "install", kind], env=e, capture_output=True,
                          text=True, timeout=60)


# The environment variable that names an agent kind's home folder (one folder = one account).
HOME_VARS = {"claude": "CLAUDE_CONFIG_DIR", "codex": "CODEX_HOME"}


def integration_targets(cfg):
    """(kind, env) pairs that should have Herdr's integration installed: one per home folder the sessions carry
    (CLAUDE_CONFIG_DIR for claude, CODEX_HOME for codex), else one without an environment."""
    kinds = {p.agent for p in cfg.projects} | {cfg.agent}
    kinds.discard("none")
    out = []
    for kind in sorted(kinds):
        var = HOME_VARS.get(kind)
        if var:
            dirs = {s.env.get(var) for s in cfg.sessions}
            out += [(kind, {var: d} if d else {}) for d in sorted(dirs, key=lambda d: d or "")]
        else:
            out.append((kind, {}))
    return out
