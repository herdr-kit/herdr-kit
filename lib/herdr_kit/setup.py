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
# The one rule for the shell hook block: a marker counts only at the start of a line (blanks before it allowed), followed
# by nothing or by a blank and a note, and a block runs from a begin line to the next end line with no other begin line
# between. Anything else in an rc file is the user's own.
_RC_NOTE = r"(?:[ \t][^\n]*)?"
_RC_BEGIN_LINE = rf"[ \t]*{re.escape(RC_BEGIN)}{_RC_NOTE}$"
RC_BLOCK = re.compile(rf"^{_RC_BEGIN_LINE}\n(?:(?!{_RC_BEGIN_LINE})[^\n]*\n)*?[ \t]*{re.escape(RC_END)}{_RC_NOTE}(?:\n|\Z)",
                      re.M)
# The command word, double-quoted or bare, of a `$(<command> shell-init ...)` line; a commented-out line does not count.
RC_COMMAND = re.compile(r"""^[^#\n]*\$\(\s*(?P<word>"(?:\\.|[^"\\\n])+"|[^\s"')]+)\s+shell-init\b""", re.M)
# The names herdr-kit's own command goes by, which tell its `shell-init` lines from another tool's.
_OWN_NAMES = ("herdr-kit", "hk")
# What a backslash keeps literal between double quotes.
_ESCAPED = re.compile(r"""\\([\\$`"])""")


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


def _command_word():
    """This folder's command as one double-quoted shell word."""
    return '"' + re.sub(r"""([\\$`"])""", r"\\\1", str(ROOT / "bin" / "herdr-kit")) + '"'


def rc_snippet(shell):
    return (f"{RC_BEGIN}\n"
            f'eval "$({_command_word()} shell-init {shell})"\n'
            f"{RC_END}\n")


def _is_block(found):
    """Whether a match of RC_BLOCK is a block. With a note after a marker it is one only around a `shell-init` line, so
    that a comment which merely begins with a marker claims no lines."""
    lines = found.strip("\n").split("\n")
    noted = lines[0].strip() != RC_BEGIN or lines[-1].strip() != RC_END
    return not noted or RC_COMMAND.search(found) is not None


def _blocks(text):
    return [m[0] for m in RC_BLOCK.finditer(text) if _is_block(m[0])]


def rc_installed(shell=None):
    path, _ = rc_file(shell)
    return path.exists() and bool(_blocks(path.read_text()))


def _written(word):
    """A command word without its quotes and escapes, variables not expanded: what a message names."""
    return _ESCAPED.sub(r"\1", word[1:-1]) if word.startswith('"') else word


def _names_here(word):
    """Whether the shell takes this command word for this folder's `bin/herdr-kit`."""
    if word.startswith('"'):
        # The split puts the characters kept literal at the odd places; `$NAME` expands only in the rest.
        parts = _ESCAPED.split(word[1:-1])
        read = "".join(part if i % 2 else os.path.expandvars(part) for i, part in enumerate(parts))
    else:
        read = os.path.expandvars(os.path.expanduser(word))     # `~` stands for the home folder in a bare word only
    if os.sep not in read:
        read = shutil.which(read) or ""                         # a plain name is looked up on PATH
    # A relative path depends on the folder the shell is in: it never names this one.
    return os.path.isabs(read) and os.path.realpath(read) == os.path.realpath(ROOT / "bin" / "herdr-kit")


def _stale_words(block):
    """The command words of herdr-kit's `shell-init` lines in a block that never runs it from this folder; else nothing.
    Those lines name `herdr-kit`, `hk` or this folder; a single `shell-init` line under any other name is the hook too.
    The rest belong to other tools, and a block that runs no `shell-init` was emptied by hand: both are left alone."""
    words = [m["word"] for m in RC_COMMAND.finditer(block)]
    own = [w for w in words if Path(_written(w)).name in _OWN_NAMES or _names_here(w)]
    if not own and len(words) == 1:
        own = words
    return [] if any(_names_here(w) for w in own) else own


def _repoint(block):
    """The block with herdr-kit's commands of another folder replaced by this folder's; every other character stays."""
    stale, word = set(_stale_words(block)), _command_word()

    def point(m):
        if m["word"] not in stale:
            return m[0]
        return m[0][:m.start("word") - m.start()] + word + m[0][m.end("word") - m.start():]
    return RC_COMMAND.sub(point, block)


def rc_stale(shell=None):
    """The herdr-kit folder (or else the command) named by the last shell hook block that does not run this folder's
    `bin/herdr-kit`. None when there is no rc file or block, and when every block either names this folder (whatever
    its other lines say) or runs no `shell-init`."""
    path, _ = rc_file(shell)
    if not path.exists():
        return None
    words = [w for block in _blocks(path.read_text()) for w in _stale_words(block)]
    if not words:
        return None
    named = _written(words[-1])
    parts = Path(named).parts
    return str(Path(named).parent.parent) if len(parts) > 2 and parts[-2:] == ("bin", "herdr-kit") else named


def _rewrite(path, new):
    """Write `new` to an rc file, keeping a copy of what was there. A write that fails and leaves the file as it was
    leaves no copy behind."""
    copy = None
    if path.exists():
        name = f"{path.name}.bak-herdr-kit-{time.strftime('%Y%m%d%H%M%S')}"
        copy, n = path.with_name(name), 1
        while copy.exists():                                    # an earlier write of the same second keeps its copy
            n += 1
            copy = path.with_name(f"{name}-{n}")
        shutil.copy(path, copy)
    try:
        path.write_text(new)
    except OSError:
        if copy is not None and path.read_bytes() == copy.read_bytes():
            copy.unlink()
        raise


def remove_rc(on_error=None):
    """Remove the shell hook block from every rc file that has it; returns the changed paths. A file that cannot be
    written is passed to `on_error(path, error)` and the others are still handled; without `on_error` it raises."""
    pattern = re.compile(r"\n*" + RC_BLOCK.pattern, RC_BLOCK.flags)     # with the blank lines above the block
    changed = []
    for shell in ("zsh", "bash"):
        path, _ = rc_file(shell)
        if path.exists() and _blocks(path.read_text()):
            kept = pattern.sub(lambda m: "\n" if _is_block(m[0]) else m[0], path.read_text())
            try:
                _rewrite(path, kept.rstrip("\n") + "\n")
            except OSError as e:
                if on_error is None:
                    raise
                on_error(path, e)
                continue
            changed.append(path)
    return changed


def install_rc(shell=None, dry=False):
    """Add the shell hook block, or point one that runs another folder at this one; returns the rc path when it changed."""
    path, shell = rc_file(shell)
    text = path.read_text() if path.exists() else ""
    if _blocks(text):
        new = RC_BLOCK.sub(lambda m: _repoint(m[0]) if _is_block(m[0]) else m[0], text)
    else:
        new = text.rstrip("\n") + ("\n\n" if text else "") + rc_snippet(shell)
    if new == text:
        return None
    if not dry:
        _rewrite(path, new)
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


# --- the `hk` command ------------------------------------------------------------------------------------------
# `hk` is a shell function from the rc file, and a shell that never read the rc file has none: an agent's shell whose
# Claude Code snapshot was not taken (many sessions starting at once). A link named `hk` next to the `herdr-kit`
# command makes it a command too. It gets the target that command has, never this copy: running doctor from a second
# copy must not move a person's `hk` there.

def user_bin():
    return Path.home() / ".local" / "bin"


def is_kit_link(path):
    """Whether `path` is a link to some copy's `bin/herdr-kit`: the link the installer or doctor wrote, whichever copy it
    runs and whether that copy still exists."""
    return os.path.islink(path) and Path(os.readlink(path)).parts[-2:] == ("bin", "herdr-kit")


def kit_command():
    """The `herdr-kit` command `hk` goes next to: the user's ~/.local/bin/herdr-kit when it runs (the installer's), else
    the first on PATH. Not simply the first on PATH: the shell hook puts the copy's bin/ before ~/.local/bin, so there
    `herdr-kit` resolves to the copy, where an `hk` would work only in a shell that read the rc file."""
    mine = user_bin() / "herdr-kit"
    return str(mine) if os.path.exists(mine) else shutil.which("herdr-kit")


def hk_command_state():
    """(state, path): "ours" with the `hk` on PATH when it runs the same file as the `herdr-kit` command (this copy's
    when there is none); "stale" with ~/.local/bin/hk when it is a link to another copy of herdr-kit, or to one that is
    gone, and no other `hk` comes first; "other" with the `hk` on PATH that is another program; "missing" with None."""
    found = shutil.which("hk")
    kit = kit_command() or str(ROOT / "bin" / "herdr-kit")
    if found and os.path.realpath(found) == os.path.realpath(kit):
        return "ours", found
    mine = user_bin() / "hk"
    if is_kit_link(mine) and (not found or Path(found) == mine):
        return "stale", str(mine)
    return ("other", found) if found else ("missing", None)


def hk_link_hint():
    """How to get the `hk` command: `herdr-kit doctor --fix` where it may make the link, else the link command."""
    kit = kit_command()
    if not kit or Path(kit).parent == user_bin():
        return f"herdr-kit doctor --fix  (links hk next to herdr-kit in {user_bin()})"
    target = os.readlink(kit) if os.path.islink(kit) else kit
    return f"ln -s {target} {Path(kit).parent / 'hk'}"


def link_hk_command():
    """Create `hk` next to the `herdr-kit` command, with that command's target, when the command is in the user's
    ~/.local/bin and nothing named `hk` is there or on PATH but a link to another copy of herdr-kit (`is_kit_link`),
    which is replaced. Returns the link, or None when it is not made."""
    kit = kit_command()
    if not kit or Path(kit).parent != user_bin():
        return None
    link = Path(kit).parent / "hk"
    found = shutil.which("hk")
    if (found and Path(found) != link) or (os.path.lexists(link) and not is_kit_link(link)):
        return None
    if os.path.lexists(link):
        link.unlink()
    link.symlink_to(os.readlink(kit) if os.path.islink(kit) else kit)
    return link
