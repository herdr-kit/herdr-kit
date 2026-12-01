# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`hk pool adopt <profile>`: move the state of a profile's sessions from the old (global) place into the tree of the
profile's pool (`<state dir>/pools/<pool>/...`, config.pool_state). The state kinds that are per pool: the inbox
mailboxes of its sessions, its handoff markers and parked plan, the moved-out ledger of each session (and its lock), and
the compact state file of each of its agents.

A plan by default; `apply` backs every file up first (config.backup), writes a journal (`<state dir>/adopt/`, outside
every pool; each move lists its old path, new path, backup and the sha256 of the bytes, so the backups name their source)
and then moves file by file, marking each done in the journal. A failure rolls the finished moves back
(`undo`); a run that died is finished with `resume` or put back with `undo`, both by journal. Nothing is deleted: a move
is a rename, or, across file systems, a copy verified (size and sha256) before the source is removed. A file whose agent
name a session of another pool also uses is left where it is (copying it would put one pool's content into two), and the plan says so, as it does for the switch
state. The inbox is merged file by file: a file whose target holds the same bytes is `Identical` (nothing to move, the source stays); refused, before anything
moves, only for a real conflict (a target with other content, a folder where a file is wanted or the reverse, a link).
Nothing here follows a symbolic link."""
import contextlib
import fcntl
import hashlib
import json
import os
import re
import stat
import time
from pathlib import Path
from typing import NamedTuple

from . import compact, config as config_mod, handoff_progress, inbox, migrate_ledger


class AdoptError(ValueError):
    """A refusal: the message says why and what to do."""


class Move(NamedTuple):
    src: Path
    dst: Path


class Identical(NamedTuple):
    """A target that already holds the same bytes as the source: nothing to move, the source is kept."""
    src: Path
    dst: Path


class Plan(list):
    """The [Move] to make; `.identical` is the [Identical] that need no move. After an `apply`: `.journal` is the
    journal's path and `.left` the sources that could not be removed after a verified copy (the target is in place)."""

    def __init__(self, moves=(), identical=()):
        super().__init__(moves)
        self.identical = list(identical)
        self.journal = None
        self.left = []


class Left(NamedTuple):
    """Something adopt does not move, and why (`src` is None for state with no file to name)."""
    src: Path | None
    why: str


SHARED = "not adopted: shared by another pool's agent; the pool starts without it"
SWITCH = "not adopted: switch state is rebuilt per pool"


def agents_of(cfg, session):
    """The agent names of a session: those of its projects, and its pool's coordinator when the pool runs one."""
    names = {config_mod.agent_name(a) for p in cfg.session_projects(session) for a in p.agents}
    pool = cfg.pool(cfg.profile(session.profile).pool) if cfg.profile(session.profile) else None
    return names | ({hq_agent(cfg, pool.name)} - {None} if pool is not None and pool.hq else set())


def hq_agent(cfg, pool):
    """The Herdr agent name of the coordinator that coordinates `pool` (the project `hq_projects()` has for it), or None.
    With sessions in one pool only that is the single `hq`, whatever the pool is called."""
    p = next((q for q in cfg.hq_projects() if q.coordinates == pool), None)
    if p is None and len({cfg.profile(s.profile).pool for s in cfg.sessions if cfg.profile(s.profile)}) < 2:
        p = cfg.project("hq")
    return config_mod.agent_name(p.agents[0]) if p and p.agents else None


def old_state_dir():
    """Where the compact state files of agents are in the old (global) place."""
    return Path(config_mod.expand(compact.DEFAULT_STATE.format(agent="x"))).parent


def new_state_dir(pool):
    return Path(config_mod.expand(compact.default_state(pool).format(agent="x"))).parent


def norm(path):
    """`path` as a normalised absolute Path (no `..`, no `.`, no doubled separators), without following any link: the form
    in which adopt records paths in the journal and in which the journal is validated, so an override of the inbox
    folder that is relative or not normalised works the same way in `--apply`, `--undo` and `--resume`."""
    return Path(os.path.abspath(os.path.expanduser(path)))


def regular(path):
    """A file that is a file itself: a link is never followed, so a planted one cannot move something else."""
    return path.is_file() and not path.is_symlink()


def folder(path):
    return path.is_dir() and not path.is_symlink()


def candidates(cfg, prof):
    """([Move], [Left]) for the state of the profile's sessions found in the old place, before any check of the
    targets: the Left ones are agent files that an agent of the same name in another pool's session also uses."""
    pool = prof.pool
    try:
        config_mod.pool_state(pool)
    except ValueError as e:
        raise AdoptError(f"hk pool adopt: {e}") from None
    sessions = [s for s in cfg.sessions if s.profile == prof.name]
    others = {config_mod.agent_name(a) for s in cfg.sessions if s.profile != prof.name
              and (cfg.profile(s.profile).pool if cfg.profile(s.profile) else None) != pool
              for a in (n for p in cfg.session_projects(s) for n in p.agents)}
    others |= {hq_agent(cfg, q.name) for q in cfg.pools if q.name != pool and q.hq} - {None}
    old_inbox, new_inbox = norm(inbox.root()), norm(inbox.root(pool))
    old_hand, new_hand = norm(handoff_progress.directory()), norm(handoff_progress.directory(pool))
    old_comp, new_comp = norm(old_state_dir()), norm(new_state_dir(pool))
    old_out, new_out = norm(migrate_ledger.directory()), norm(migrate_ledger.directory(pool))
    out, left, seen = [], [], set()

    def add(src, dst):
        if src not in seen:
            seen.add(src)
            out.append(Move(src, dst))
    for s in sessions:
        if folder(old_inbox / s.name):
            for dirpath, dirnames, filenames in os.walk(old_inbox / s.name, followlinks=False):
                dirnames.sort()
                for name in sorted(filenames):
                    src = Path(dirpath) / name
                    if regular(src):
                        add(src, new_inbox / s.name / src.relative_to(old_inbox / s.name))
        names = [f"pending-{s.name}.json", f"active-{s.name}.json", f"active-{s.name}.lock",
                 f"last-from-{s.name}.json"]
        mine = handoff_progress.abandoned_glob(s.name)
        names += sorted(p.name for p in old_hand.iterdir() if mine.match(p.name)) if old_hand.is_dir() else []
        for name in names:
            if regular(old_hand / name):
                add(old_hand / name, new_hand / name)
        for name in (f"out-{s.name}.json", f"out-{s.name}.lock", f"back-{s.name}.json"):   # `hk migrate`: moved out, given back
            if regular(old_out / name):
                add(old_out / name, new_out / name)
        for agent in sorted(agents_of(cfg, s)):
            src = old_comp / f"{agent}.md"
            if not regular(src) or src in seen:
                continue
            if agent in others:
                seen.add(src)
                left.append(Left(src, SHARED))
            else:
                add(src, new_comp / f"{agent}.md")
    return out, left


def plan(cfg, profile):
    """[Move] to adopt `profile`: its sessions' state in the old place that is not in the pool's tree yet. AdoptError
    for an unknown profile, a profile of the default pool (which keeps the old paths), or a target that exists."""
    prof = cfg.profile(profile)
    if prof is None:
        raise AdoptError(f"hk pool adopt: no profile {profile!r} (profiles: "
                         f"{', '.join(p.name for p in cfg.profiles) or 'none'})")
    if prof.pool == config_mod.DEFAULT_POOL:
        raise AdoptError(f"hk pool adopt: profile {profile} is in the default pool, which keeps the old paths; "
                         f"there is nothing to adopt (set profile.pool in the config to move it to another pool first)")
    moves, identical, clash = classify(candidates(cfg, prof)[0])
    if clash:
        raise AdoptError("hk pool adopt: " + "; ".join(f"{m.dst} already exists with other content or as another kind "
                                                       f"of entry (would take {m.src})" for m in clash)
                         + "; nothing was moved. Move or remove the target by hand (it is not overwritten), then run "
                           "the command again")
    return Plan(moves, identical)


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def blocked(dst):
    """True when `dst` cannot be written as a file: a folder above it (below the state dir) is a link, or something above
    it is not a folder. Outside the state dir (an inbox override) only the parent is checked: the folders above are the
    host's own, and may be links (macOS /var)."""
    base = norm(config_mod.state_dir())
    inside = dst.is_relative_to(base)
    ancestors = [p for p in dst.parents if p != base and p.is_relative_to(base)] if inside else [dst.parent]
    return any(p.is_symlink() for p in ancestors) or any(p.exists() and not p.is_dir() for p in dst.parents)


def classify(found):
    """([Move] to make, [Identical], [Move] that conflict) for the candidate moves: a target that is absent is a move;
    a regular file with the same sha256 is Identical; anything else (other bytes, a folder, a link, a parent that is
    no folder) is a conflict."""
    moves, identical, clash = [], [], []
    for m in found:
        if blocked(m.dst):
            clash.append(m)
        elif not os.path.lexists(m.dst):
            moves.append(m)
        elif regular(m.dst) and regular(m.src) and sha256(m.src) == sha256(m.dst):
            identical.append(Identical(m.src, m.dst))
        else:
            clash.append(m)
    return moves, identical, clash


def left_behind(cfg, profile):
    """[Left] for `profile`: the agent files in the old place that another pool's agent of the same name also uses
    (not copied: the pool starts without them), then the switch state (a pool's switch starts empty). The plan prints
    them; they are never touched."""
    prof = cfg.profile(profile)
    if prof is None or prof.pool == config_mod.DEFAULT_POOL:
        return []
    return candidates(cfg, prof)[1] + [Left(None, SWITCH)]


def journal_dir():
    return config_mod.state_dir() / "adopt"


def journal_path(profile, stamp):
    """`adopt/<profile>-<stamp>.json` under the state dir: outside every pool, so no pool's tree holds it."""
    return journal_dir() / f"{profile}-{stamp}.json"


BACKUP_NOTE = ("backups: {dir}; adopt never prunes them, remove the ones you no longer need by hand once the new place "
               "works")


def lock_path():
    return journal_dir() / ".lock"


def probe_daemon():
    """(pid, fd): `pid` is the compact daemon's pid when it runs (`"?"` when its pid file says nothing usable or the lock file
    cannot be opened), else None; `fd` is a shared `flock` on `daemon.lock` that the caller must close (None when there is
    none to hold: the daemon runs, the lock file is absent or cannot be opened). The daemon holds a non-blocking `flock` on
    `daemon.lock` for its whole life (`compact.run_loop`), so a held lock means it runs; a pid file left by a killed daemon,
    whose pid another process may have reused, proves nothing. The lock file is opened read-only and never written; only the
    state folder `compact` (`compact.root()`) is created when it is absent."""
    path = compact.root() / "daemon.lock"
    try:
        fd = os.open(path, os.O_RDONLY)
    except FileNotFoundError:
        return None, None       # no lock file: no daemon ever ran here
    except OSError:
        return "?", None        # EACCES and the like: cannot tell, so fail closed
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
    except OSError:
        os.close(fd)
        try:
            return int((path.parent / "daemon.pid").read_text()) or "?", None
        except (OSError, ValueError):
            return "?", None
    return None, fd


def daemon_running():
    """The compact daemon's pid when it runs, `"?"` when that cannot be told, else None (`probe_daemon`); a point in time:
    the shared lock the probe takes is let go at once."""
    pid, fd = probe_daemon()
    if fd is not None:
        os.close(fd)            # closing the descriptor drops a lock that was taken
    return pid


@contextlib.contextmanager
def exclusive():
    """Held by every entry point that moves files (`adopt` with apply, `resume`, `undo`). A cross-filesystem move (copy,
    verify, unlink) loses bytes appended to the source in between, and the compact daemon writes these files, so it refuses
    while the daemon runs (`probe_daemon`: its lock is held; no flag lowers it); the shared lock the probe takes on
    `daemon.lock` stays held for the whole block, so a daemon that starts meanwhile (launchd KeepAlive) fails its
    non-blocking exclusive lock and is retried, and is let go on every way out. Then it takes a non-blocking `flock` on
    `adopt/.lock` (0600, created if absent), so two runs never move files at once. The locks go with their file
    descriptors: a run that dies releases them. Without a `daemon.lock` file there is nothing to hold."""
    pid, daemon_fd = probe_daemon()
    try:
        if pid:
            raise AdoptError(f"hk pool adopt: the compact daemon (pid {pid}) is running and writes the files adopt moves; stop it "
                             f"first (hk compact uninstall), run this, then install it again (hk compact install --release <tag>)")
        path = lock_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(path, os.O_RDWR | os.O_CREAT | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                raise AdoptError(f"hk pool adopt: another hk pool adopt is running (lock {path})") from None
            yield
        finally:
            os.close(fd)
    finally:
        if daemon_fd is not None:
            os.close(daemon_fd)


def write_journal(path, data):
    """Write the journal atomically (a temporary file, then os.replace), 0600, fsynced."""
    path.parent.mkdir(parents=True, exist_ok=True)
    part = path.with_name(path.name + ".part")
    fd = os.open(part, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        view = memoryview((json.dumps(data, indent=1) + "\n").encode())
        while view:
            view = view[os.write(fd, view):]
        os.fchmod(fd, 0o600)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.replace(part, path)


STATES = ("planned", "moving", "done", "undone")
SHA256 = re.compile(r"[0-9a-f]{64}")


def forward(profile, journal):
    """The two commands that go on from a journal, with the profile they need."""
    return f"`hk pool adopt {profile} --resume {journal}` or `hk pool adopt {profile} --undo {journal}`"


def old_roots():
    """[(old root, new root of `pool`)] pairs: where each kind of state is today and where `adopt` puts it for a pool."""
    return [(inbox.root, inbox.root), (handoff_progress.directory, handoff_progress.directory),
            (migrate_ledger.directory, migrate_ledger.directory), (old_state_dir, new_state_dir)]


def journal_header(path):
    """(profile, pool) a journal file claims, or None when it cannot be read as a journal object. Only these two names are
    taken from the file: it is how `hk pool adopt` tells, before anything else is read, that an agent was handed a
    journal that is not of its own profile and pool."""
    try:
        data = json.loads(Path(path).read_text())
        return data.get("profile"), data.get("pool")
    except (OSError, ValueError, AttributeError):
        return None


def read_journal(path, profile=None, pool=None):
    """The journal at `path`, validated (`validate_journal`) before anyone acts on it. `profile` is the profile the caller
    asked for, so that a refusal can name the exact command; without it the message says `<profile>`. `pool` is that
    profile's pool in the config, when the caller knows it: a journal of another pool is refused."""
    journal = Path(path)
    try:
        data = json.loads(journal.read_text())
        data["profile"], data["moves"], data["state"]
    except (OSError, ValueError, KeyError, TypeError) as e:
        raise AdoptError(f"hk pool adopt: cannot read the journal {journal}: {e}; restore the file by hand, then run "
                         f"{forward(profile or '<profile>', journal)}") from None
    validate_journal(data, journal, pool)
    return data


def validate_journal(data, journal, profile_pool=None):
    """AdoptError unless the journal is one adopt could have written: the file is directly in `journal_dir()`; `pool` is a
    pool name that has a tree and is not `default`; each move's `src` is under the old place of its kind of state and its
    `dst` is exactly the new place of that `src` (the same path below the new root of the same kind in that pool; absolute,
    normalized, no `..`, no link in the file or in any folder between the old root and the file, nor between the state dir
    and the target: an inbox override outside the state dir is walked from its own root; the old roots may be links); `pool` is the profile's pool
    (`profile_pool`) when the caller gives it; `backup`, when
    given, is under the backup dir; `sha256`, when given, is 64 hex characters; `state` is known. The journal names files
    to move, so it is a path-traversal surface: nothing is touched before this has passed, and anything doubtful refuses."""
    journal = Path(os.path.abspath(os.path.expanduser(journal)))
    profile = data["profile"] if isinstance(data.get("profile"), str) and data["profile"] else "<profile>"

    def bad(what):
        raise AdoptError(f"hk pool adopt: the journal {journal} is not used, {what}; nothing was touched. Correct that "
                         f"entry by hand (or restore the file), then run {forward(profile, journal)}")

    def path_of(value, what):
        """`value` as a normalized absolute Path, or a refusal naming `what`."""
        if not isinstance(value, str) or not value or "\0" in value:
            bad(f"{what} is not a path")
        if not os.path.isabs(value):
            bad(f"{what} {value!r} is not an absolute path")
        if ".." in value.split(os.sep):
            bad(f"{what} {value!r} contains '..'")
        return Path(os.path.normpath(value))

    if journal.parent != norm(journal_dir()):
        bad(f"it is not a file directly in {journal_dir()}")
    pool = data.get("pool")
    if not isinstance(pool, str) or pool == config_mod.DEFAULT_POOL:
        bad(f"its pool {pool!r} is not the name of a pool other than {config_mod.DEFAULT_POOL}")
    try:
        config_mod.pool_state(pool)
    except ValueError:
        bad(f"its pool {pool!r} is not a name that can be a folder")
    if profile_pool is not None and pool != profile_pool:
        bad(f"its pool {pool!r} is not the pool {profile_pool!r} that profile {profile} has in the config")
    if data["state"] not in STATES or not isinstance(data["moves"], list):
        bad(f"its state {data['state']!r} or its list of moves is not one adopt writes")
    pairs = [(norm(old()), norm(new(pool))) for old, new in old_roots()]
    backups = norm(config_mod.backup_dir())
    base = norm(config_mod.state_dir())
    for n, rec in enumerate(data["moves"], 1):
        if not isinstance(rec, dict) or "done" not in rec:
            bad(f"move {n} is not a record with src, dst and done")
        src, dst = path_of(rec.get("src"), f"move {n} src"), path_of(rec.get("dst"), f"move {n} dst")
        roots = next(((old, new) for old, new in pairs
                      if src != old and src.is_relative_to(old) and dst != new and dst.is_relative_to(new)), None)
        if roots is None:
            bad(f"move {n}: {src} is not a file in the old place of a kind of state, or {dst} is not in the same kind's "
                f"place in the tree of pool {pool}")
        want = roots[1] / src.relative_to(roots[0])
        if dst != want:
            bad(f"move {n}: {dst} is not where adopt puts {src} in the tree of pool {pool} ({want})")
        # The old place may be a link at its root. The pool's tree is walked from the state dir, as `blocked` does, so a link
        # at `pools/<pool>` is seen too; an inbox override outside the state dir is walked from its root (the host's own
        # folders above it may be links).
        for path, root in ((src, roots[0]), (dst, base if dst.is_relative_to(base) else roots[1])):
            below = root
            for part in path.relative_to(root).parts:      # every folder under the root, then the file itself
                below = below / part
                if os.path.islink(below):
                    bad(f"move {n}: {below} is a link (in the path of {path})")
        if rec.get("backup") is not None and not path_of(rec["backup"], f"move {n} backup").is_relative_to(backups):
            bad(f"move {n}: the backup {rec['backup']} is not in {backups}")
        if rec.get("sha256") is not None and not (isinstance(rec["sha256"], str) and SHA256.fullmatch(rec["sha256"])):
            bad(f"move {n}: sha256 is not 64 hex characters")


def open_journals(profile):
    """[Path] of the journals of `profile` that are not finished (planned or moving)."""
    found = []
    for p in sorted(journal_dir().glob("*.json")) if journal_dir().is_dir() else []:
        try:
            data = json.loads(p.read_text())
            if data.get("profile") == profile and data.get("state") in ("planned", "moving"):
                found.append(p)
        except (OSError, ValueError, AttributeError):
            continue
    return found


def taken(dst):
    return AdoptError(f"hk pool adopt: {dst} exists (it appeared after the plan was made); it was not overwritten")


def link_into_place(src, dst):
    """Make `dst` a second name of the file `src` without ever replacing a file: True when done; AdoptError when `dst`
    exists (the file system refuses, atomically); False when hard links are not possible here (the caller re-checks
    `dst` and renames)."""
    try:
        os.link(src, dst)
    except FileExistsError:
        raise taken(dst) from None
    except OSError:
        return False
    return True


def move_file(src, dst):
    """Move one file without overwriting anything: `dst` is made a second name of `src` (os.link; an existing `dst`
    refuses) and the source name is removed. Without hard links: a check that `dst` is absent, then a rename. When that
    fails (another file system, EXDEV, or anything else), copy to `dst.tmp`, fsync, verify size and sha256 against the
    source, put the copy in place the same way and only then remove the source. Never shutil.move: the source is not
    touched before the copy is verified. Returns True when the source could not be removed after a good move (the target
    is in place and verified; the source is left), else False."""
    src, dst = Path(src), Path(dst)
    dst.parent.mkdir(parents=True, exist_ok=True)
    if link_into_place(src, dst):
        try:
            os.unlink(src)
        except OSError:
            return True
        return False
    if os.path.lexists(dst):
        raise taken(dst)
    try:
        os.rename(src, dst)
        return False
    except OSError:
        pass
    tmp = dst.with_name(dst.name + ".tmp")
    try:
        if os.path.lexists(tmp):                    # left by a run that died: ours by name, never followed
            os.unlink(tmp)
        before = os.stat(src)
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
        try:
            with open(src, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    view = memoryview(chunk)
                    while view:
                        view = view[os.write(fd, view):]
            os.fchmod(fd, stat.S_IMODE(before.st_mode))
            os.fsync(fd)
        finally:
            os.close(fd)
        if os.stat(tmp).st_size != os.stat(src).st_size or sha256(tmp) != sha256(src):
            raise AdoptError(f"hk pool adopt: the copy of {src} did not verify (size or sha256 differs); the source was "
                             f"not touched and the copy was removed")
        os.utime(tmp, ns=(before.st_atime_ns, before.st_mtime_ns))
        if link_into_place(tmp, dst):
            os.unlink(tmp)
        elif os.path.lexists(dst):
            raise taken(dst)
        else:
            os.replace(tmp, dst)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    try:
        os.unlink(src)
    except OSError:
        return True
    return False


def moves_of(data):
    return [Move(Path(m["src"]), Path(m["dst"])) for m in data["moves"]]


def way_forward(data, journal):
    return forward(data["profile"], journal)


def same_file(a, b):
    """True when `a` and `b` are two names of one file (a hard link made by a move that has not removed its source yet)."""
    try:
        return os.path.samestat(os.lstat(a), os.lstat(b))
    except OSError:
        return False


def moved(rec, m):
    """True when the journal's record `rec` (a Move `m`) was moved: marked done, or, when the run died between the move and
    the journal write, the source gone and the target holding the recorded bytes."""
    if rec["done"]:
        return True
    return bool(rec.get("sha256")) and not os.path.lexists(m.src) and regular(m.dst) and sha256(m.dst) == rec["sha256"]


def undo(journal, force=False):
    """`_undo` under `exclusive()` (the daemon is down, no second run): see `_undo` for what it does."""
    with exclusive():
        return _undo(journal, force)


def _undo(journal, force=False):
    """Put every file the journal moved back at its old path (newest first) and mark the journal `undone`; returns the
    [Move] made (dst -> src). A journal that is `undone` already is refused; one still `planned` has moved nothing and is
    only marked `undone`. A move counts when marked done or, with the source gone, when the target holds the bytes the
    journal recorded (the run died before the flag was written). Refuses, before moving any, when an old path is taken by a
    different file (`force` never overrides that). A file whose old path holds the same bytes (a source that was left) is
    only dropped from the new place; one that is no longer in the new place (the daemon consumed it) is skipped. A move that
    died between the hard link and the removal of the source (both names are one file) loses its second name, in the pool's
    tree; the original stays. Nothing is deleted but that verified duplicate and that second name.
    A file that is gone from the old place and holds other bytes than the journal recorded cannot be vouched for: the rest
    is put back and the journal stays open with an AdoptError that names the way out;
    with `force` that file stays where it is, is listed under `kept` in the journal, and the journal is marked `undone`.
    A failure is an AdoptError that names the journal and what to run next."""
    journal = Path(journal)
    data = read_journal(journal)
    profile = data["profile"]
    if data["state"] == "undone":
        raise AdoptError(f"hk pool adopt: the journal {journal} is already undone; nothing to put back")
    done = [(i, m) for i, m in enumerate(moves_of(data)) if moved(data["moves"][i], m)]
    unvouched = [m.dst for rec, m in zip(data["moves"], moves_of(data), strict=True)       # moved, but no longer provably so
                 if not rec["done"] and not moved(rec, m) and not os.path.lexists(m.src) and os.path.lexists(m.dst)]
    busy = [m.src for _, m in done if os.path.lexists(m.dst) and os.path.lexists(m.src)
            and not (regular(m.src) and regular(m.dst) and sha256(m.src) == sha256(m.dst))]
    if busy:
        raise AdoptError("hk pool adopt: cannot undo, the old place is taken by another file: "
                         + ", ".join(str(p) for p in busy) + f"; nothing was moved (journal {journal}). To go on, move or remove the "
                         f"file at the old path by hand (nothing here overrides that), then repeat the command: "
                         f"`hk pool adopt {profile} --undo {journal}`")
    for rec, m in zip(data["moves"], moves_of(data), strict=True):
        if not rec["done"] and not moved(rec, m) and same_file(m.src, m.dst):
            try:                                    # the run died between os.link and os.unlink: one file, two names
                os.unlink(m.dst)                    # the pool's name goes, the original stays
            except OSError as e:
                raise AdoptError(f"hk pool adopt: the second name {m.dst} of {m.src} could not be removed ({e}); the journal "
                                 f"{journal} stays open: run {way_forward(data, journal)}") from None
    back = []
    for i, m in reversed(done):
        try:
            if os.path.lexists(m.dst):
                if os.path.lexists(m.src):
                    os.unlink(m.dst)                # the same bytes are still at the old path (a source that was left)
                else:
                    move_file(m.dst, m.src)
                    back.append(Move(m.dst, m.src))
            data["moves"][i]["done"] = False
            data["moves"][i].pop("source_left", None)
            write_journal(journal, data)
        except (OSError, AdoptError) as e:
            raise AdoptError(f"hk pool adopt: putting {m.dst} back to {m.src} failed ({e}); the journal {journal} stays "
                             f"open: run {way_forward(data, journal)}") from None
    if unvouched and not force:     # the source is gone and the target is not what the journal recorded: it stays, and it is said
        raise AdoptError("hk pool adopt: not put back, the old place is empty and the file in the pool holds other bytes than "
                         "the journal recorded (changed since the move, or not this run's): "
                         + ", ".join(str(p) for p in unvouched)
                         + f"; the rest is back, the journal {journal} is not marked undone. "
                         f"`hk pool adopt {profile} --undo {journal} --force-journal` closes the journal and leaves those "
                         f"files where they are; or put them back by hand and run `hk pool adopt {profile} --undo "
                         f"{journal}` again")
    data["state"] = "undone"
    if unvouched:
        data["kept"] = [str(p) for p in unvouched]
    try:
        write_journal(journal, data)
    except OSError as e:
        raise AdoptError(f"hk pool adopt: every file is back, but the journal {journal} could not be updated ({e}); "
                         f"run `hk pool adopt {profile} --undo {journal}` again") from None
    return back


def resume(journal):
    """`_resume` under `exclusive()` (the daemon is down, no second run): see `_resume` for what it does."""
    with exclusive():
        return _resume(journal)


def _resume(journal):
    """Finish an interrupted run: move what the journal does not mark done (a file already in place with the source gone
    counts as done), then mark the journal `done`. Returns the [Move] made now. A failure stops with an AdoptError and
    leaves the journal `moving`: run it again, or `undo`."""
    journal = Path(journal)
    data = read_journal(journal)
    if data["state"] not in ("planned", "moving"):
        raise AdoptError(f"hk pool adopt: the journal {journal} is {data['state']}, there is nothing to resume")
    made = []
    for rec, m in zip(data["moves"], moves_of(data), strict=True):
        if rec["done"]:
            continue
        if not os.path.lexists(m.src) and os.path.lexists(m.dst):
            # moved, but the journal was not updated before the run died: the bytes must be the recorded ones, as undo asks
            if rec.get("sha256") and not (regular(m.dst) and sha256(m.dst) == rec["sha256"]):
                raise AdoptError(f"hk pool adopt: cannot resume, {m.src} is gone and {m.dst} holds other bytes than the "
                                 f"journal recorded, so it is not this run's move (journal {journal}); put the files "
                                 f"right by hand, then run {way_forward(data, journal)}")
        elif os.path.lexists(m.dst):
            if not (regular(m.src) and regular(m.dst) and sha256(m.src) == sha256(m.dst)):
                raise AdoptError(f"hk pool adopt: cannot resume, {m.dst} exists with other content than {m.src} "
                                 f"(journal {journal}); move or remove the target by hand, then run "
                                 f"{way_forward(data, journal)}")
            if os.path.samestat(os.lstat(m.src), os.lstat(m.dst)):      # one file with two names: the run died after os.link
                try:
                    os.unlink(m.src)
                    made.append(m)
                except OSError:
                    rec["source_left"] = True
            else:
                rec["source_left"] = True
        elif not os.path.lexists(m.src):
            raise AdoptError(f"hk pool adopt: cannot resume, neither {m.src} nor {m.dst} exists (journal {journal}); restore "
                             f"the file by hand, then run {way_forward(data, journal)}")
        else:
            if rec.get("sha256") and not (regular(m.src) and sha256(m.src) == rec["sha256"]):
                raise AdoptError(f"hk pool adopt: cannot resume, {m.src} holds other bytes than the journal recorded, so "
                                 f"it is not the file this run planned to move (journal {journal}); this move was "
                                 f"not made; put the file right by hand, then run {way_forward(data, journal)}")
            try:
                if move_file(m.src, m.dst):
                    rec["source_left"] = True
            except (OSError, AdoptError) as e:
                raise AdoptError(f"hk pool adopt: moving {m.src} failed ({e}); the journal {journal} stays open: run "
                                 f"{way_forward(data, journal)}") from None
            made.append(m)
        rec["done"] = True
        write_journal(journal, data)
    data["state"] = "done"
    write_journal(journal, data)
    return made


def adopt(cfg, profile, apply=False):
    """The plan to adopt `profile` (see plan()); with `apply`, every file in it is backed up (config.backup, and the
    config file too), a journal is written, and the files are moved one by one (`move_file`). A failure rolls the
    finished moves back and raises AdoptError. Nothing is deleted. Returns the plan (`.journal` and `.left` are set
    after an apply)."""
    if not apply:
        return plan(cfg, profile)
    with exclusive():
        return _apply(cfg, profile)


def _apply(cfg, profile):
    moves = plan(cfg, profile)
    if not moves:
        return moves
    for j in open_journals(profile):
        raise AdoptError(f"hk pool adopt: an earlier run of {profile} did not finish (journal {j}); finish it with "
                         f"`hk pool adopt {profile} --resume {j}` or put it back with `hk pool adopt {profile} --undo {j}` "
                         f"(`--undo {j} --force-journal` closes it when a changed file cannot be put back)")
    if cfg.path and Path(cfg.path).is_file():
        config_mod.backup(cfg.path)
    records = [{"src": str(m.src), "dst": str(m.dst), "backup": str(config_mod.backup(m.src)), "sha256": sha256(m.src),
                "done": False} for m in moves]
    now, n = time.strftime("%Y%m%dT%H%M%S"), 1
    stamp = now
    while journal_path(profile, stamp).exists():
        n += 1
        stamp = f"{now}-{n}"
    journal = journal_path(profile, stamp)
    data = {"profile": profile, "pool": cfg.profile(profile).pool, "started": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "moves": records, "state": "moving",
            "note": BACKUP_NOTE.format(dir=config_mod.backup_dir())}
    write_journal(journal, data)
    moves.journal = journal
    for rec, m in zip(records, moves, strict=True):
        try:
            if move_file(m.src, m.dst):
                rec["source_left"] = True
                moves.left.append(m.src)
            rec["done"] = True
            write_journal(journal, data)
        except (OSError, AdoptError) as e:
            try:
                undone = _undo(journal)
            except (OSError, AdoptError) as u:
                raise AdoptError(f"hk pool adopt: moving {m.src} failed ({e}); rolling back failed too ({u}); the journal "
                                 f"{journal} stays open: run {way_forward(data, journal)}") from None
            raise AdoptError(f"hk pool adopt: moving {m.src} failed ({e}); rolled back {len(undone)} file(s), nothing "
                             f"is left in the new place; journal {journal} is undone, backups are kept in "
                             f"{config_mod.backup_dir()}") from None
    data["state"] = "done"
    try:
        write_journal(journal, data)
    except OSError as e:
        raise AdoptError(f"hk pool adopt: every file moved, but the journal {journal} could not be updated ({e}); "
                         f"run `hk pool adopt {profile} --resume {journal}` to mark it done") from None
    return moves


def unadopted(cfg):
    """{profile: [Move]} for each profile of a pool other than `default` whose state is still in the old place (what
    `hk pool adopt` would move, or refuse as a conflict). A file whose target holds the same bytes is not listed."""
    out = {}
    for prof in cfg.profiles:
        if prof.pool == config_mod.DEFAULT_POOL:
            continue
        try:
            moves = list(plan(cfg, prof.name))
        except AdoptError:
            todo, _, clash = classify(candidates(cfg, prof)[0])
            moves = todo + clash
        if moves:
            out[prof.name] = moves
    return out
