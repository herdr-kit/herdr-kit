# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Self-update from git: channel "stable" follows the newest v* tag, "main" follows origin/main.

Auto-updates (`herdr-kit update --auto`, started in the background by shell-init and the plugin's
startup hook) run at most once a day, only for managed installs (cloned by install.sh, marked by a
`.managed` file) whose working tree is clean."""
import os
import re
import shutil
import subprocess
import time

from . import config as config_mod
from .reconcile import ROOT

CHECK_EVERY = 24 * 3600
# Files for working on herdr-kit that an install leaves out (git sparse-checkout, as install.sh sets it): the
# repository's mise config loads developer tooling, and mise asks the user to trust it in the install folder.
SPARSE = ("/*", "!/.mise.toml")


def git(*args, check=True):
    try:
        p = subprocess.run(["git", "-C", str(ROOT), *args], capture_output=True, text=True, timeout=120)
    except FileNotFoundError:
        if check:
            raise RuntimeError("git not found; install git") from None
        return ""
    if check and p.returncode:
        raise RuntimeError(f"git {' '.join(args)}: {p.stderr.strip()}")
    return p.stdout.strip()


def version():
    try:
        return (ROOT / "VERSION").read_text().strip()
    except OSError:
        return "0.0.0"


def describe():
    return git("describe", "--tags", "--always", "--dirty", check=False) or version()


def is_managed():
    return (ROOT / ".managed").exists()


def leave_out_dev_files():
    """Set the install's sparse-checkout to SPARSE, for installs made before install.sh did; a no-op once set.
    Patterns the user set are theirs: left as they are, and logged."""
    current = git("sparse-checkout", "list", check=False).split()   # empty when the worktree is not sparse
    if current == list(SPARSE):
        return
    if current:
        log(f"own sparse-checkout patterns ({' '.join(current)}) left as they are; developer files stay in place")
        return
    try:
        git("sparse-checkout", "set", "--no-cone", *SPARSE)
        log("left out developer files: " + " ".join(SPARSE[1:]))
    except RuntimeError as e:
        log(f"could not leave out developer files: {e}")


def vkey(tag):
    return tuple(int(x) for x in re.findall(r"\d+", tag)[:3])


def stamp_file():
    return config_mod.cache_dir() / "last-update-check"


def notice_file():
    return config_mod.cache_dir() / "update-notice"


def due():
    try:
        return time.time() - stamp_file().stat().st_mtime > CHECK_EVERY
    except OSError:
        return True


def log(msg):
    d = config_mod.cache_dir()
    d.mkdir(parents=True, exist_ok=True)
    with open(d / "update.log", "a") as fh:
        fh.write(time.strftime("%Y-%m-%d %H:%M:%S ") + msg + "\n")


def target(channel):
    """(ref to check out, label) for the channel, after fetching."""
    if channel == "main":
        git("fetch", "--quiet", "origin", "main")
        return git("rev-parse", "origin/main"), "main@" + git("rev-parse", "--short", "origin/main")
    git("fetch", "--quiet", "--tags", "--force", "origin")
    tags = [t for t in git("tag", "-l", "v*").split() if re.fullmatch(r"v\d+\.\d+\.\d+", t)]
    if not tags:
        return None, None
    best = max(tags, key=vkey)
    return git("rev-list", "-n1", best), best


ARCHIVE_HINT = "docs/reference/install.md: Install from a release archive"


def not_git_message():
    """What to do instead of `hk update` when herdr-kit is not a git checkout (an unpacked release archive or a copy)."""
    if (ROOT / "RELEASE").exists():
        return (f"herdr-kit {version()} in {ROOT} was installed from a release archive and does not update itself; "
                f"download a newer herdr-kit-X.Y.Z.tar.gz with its SHA256SUMS and install it the same way "
                f"(daemon: hk compact install --release-file <archive>; {ARCHIVE_HINT})")
    return (f"{ROOT} is not a git checkout; reinstall with install.sh, or install a release archive "
            f"({ARCHIVE_HINT})")


def update(auto=False, check_only=False, channel=None):
    """Returns a one-line status message."""
    try:
        cfg = config_mod.load(check_paths=False)
        channel = channel or cfg.update["channel"]
        enabled = cfg.feature("auto_update")
    except config_mod.ConfigError:
        channel, enabled = channel or "stable", True
    if auto and (not enabled or not is_managed() or not due()):
        return "skipped"
    if not (ROOT / ".git").exists():
        return not_git_message()
    if not auto and not shutil.which("git"):
        return f"update failed: git not found; install git, or switch to release archives ({ARCHIVE_HINT})"
    lock = config_mod.cache_dir() / "update.lock"
    config_mod.cache_dir().mkdir(parents=True, exist_ok=True)
    try:
        lock.mkdir()
    except FileExistsError:
        if time.time() - lock.stat().st_mtime < 600:
            return "another update is running"
    try:
        stamp_file().touch()
        if is_managed():
            leave_out_dev_files()
        ref, label = target(channel)
        if ref is None:
            return f"no releases on channel {channel!r} yet"
        head = git("rev-parse", "HEAD")
        if ref == head:
            return f"herdr-kit {version()} is up to date ({channel})"
        if channel == "stable" and vkey(label) <= vkey("v" + version()):
            return f"herdr-kit {version()} is up to date ({channel})"
        if check_only:
            return f"update available: {version()} -> {label} (run: herdr-kit update)"
        if not is_managed() and not auto:
            return (f"{ROOT} is a development checkout; update it with git (available: {label})")
        if git("status", "--porcelain", "--untracked-files=no"):
            log(f"skip {label}: local changes in {ROOT}")
            return f"local changes in {ROOT}; not updating to {label}"
        old = version()
        git("checkout", "--quiet", "--detach", ref)
        new = version()
        log(f"updated {old} -> {new} ({label})")
        # Run post-update steps with the NEW code.
        subprocess.run([str(ROOT / "bin" / "herdr-kit"), "_post-update", old], timeout=120)
        notice_file().write_text(f"herdr-kit updated {old} -> {new}. Changes: {ROOT / 'CHANGELOG.md'}\n")
        return f"updated herdr-kit {old} -> {new}"
    except (RuntimeError, subprocess.TimeoutExpired, OSError) as e:
        log(f"error: {e}")
        return f"update failed: {e}"
    finally:
        try:
            lock.rmdir()
        except OSError:
            pass


def post_update(old_version):
    """Steps after new code is checked out: plugin link, keybindings, reload running sessions."""
    from . import herdr, keybindings, setup
    try:
        cfg = config_mod.load(check_paths=False)
    except config_mod.ConfigError as e:
        log(f"post-update: config error {e}")
        return
    setup.ensure_plugin_linked(quiet=True)
    from . import plugins
    plugins.sync(cfg, log=log)
    if cfg.feature("keybindings"):
        keybindings.install(cfg, quiet=True)
    running = herdr.sessions()
    for s in cfg.sessions:
        if running.get(s.name, {}).get("running"):
            herdr.call(s.name, "server", "reload-config", check=False)
    log(f"post-update from {old_version} done")


def pop_notice():
    f = notice_file()
    try:
        text = f.read_text().strip()
        f.unlink()
        return text
    except OSError:
        return ""


def auto_env_ok():
    return os.environ.get("HERDR_KIT_NO_AUTO_UPDATE") != "1"
