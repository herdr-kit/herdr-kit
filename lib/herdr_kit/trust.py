# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Trust store: which local files the user has reviewed and allowed to do more than inert things.

State, not config (like direnv's allow list): ~/.local/state/herdr-kit/trust.json, never synced, mode 0600.
Each entry binds a resolved path to a sha256 of the canonical content that was reviewed; any change of the
content needs a new trust. Entries are grouped by kind ("projects" for .herdr/ folders; other layers, such
as include files, can use their own kind with the same functions):

    {"version": 1, "projects": {"/abs/path": {"sha256": "...", "trusted_at": "...", "files": [...],
                                              "policy": {"level": "display", "allow": [...], "deny": [...]}}}}

"policy" is what the source was allowed to set when it was trusted (policy.py); an entry without it was made
before trust levels existed and means the default policy.

Only `record`/`forget` followed by `save` write; `load`, `check` and `digest` never do. An unreadable or
malformed store reads as empty (nothing trusted: fail closed), and so does a store that is a symbolic link,
not a regular file, not owned by the user or writable by group or others (`problem` says why). `save` writes
a new file opened with O_EXCL | O_NOFOLLOW and mode 0600, then renames it over the store.
"""
import hashlib
import json
import os
import re
import secrets
import stat
from datetime import datetime
from pathlib import Path

FORMAT = 1


def path():
    from . import config
    return config.state_dir() / "trust.json"


def key(p):
    return str(Path(p).resolve())


def digest_files(named):
    """sha256 over [(name, bytes or None)]: each entry framed by its name and length, None = file absent."""
    h = hashlib.sha256()
    for name, raw in named:
        h.update(f"{name}\0{-1 if raw is None else len(raw)}\0".encode())
        h.update(raw or b"")
    return h.hexdigest()


def problem(store_path=None):
    """Why the store must not be trusted (a string), or "" when it is fine or absent."""
    p = Path(store_path or path())
    try:
        st = os.lstat(p)
    except FileNotFoundError:
        return ""
    except OSError as e:
        return f"{p}: cannot read ({e.strerror})"
    if stat.S_ISLNK(st.st_mode):
        return f"{p} is a symbolic link"
    if not stat.S_ISREG(st.st_mode):
        return f"{p} is not a regular file"
    if hasattr(os, "getuid") and st.st_uid != os.getuid():
        return f"{p} is not owned by you"
    if st.st_mode & 0o022:
        return f"{p} is writable by group or others (chmod 600 it, then hk trust again)"
    return ""


def _read(store_path):
    if problem(store_path):
        return {}
    try:
        fd = os.open(store_path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
        with os.fdopen(fd) as fh:
            data = json.loads(fh.read(4 * 1024 * 1024))
    except (OSError, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def load(kind="projects", store_path=None):
    """{resolved path: entry} of one kind; entries without a sha256 are dropped."""
    items = _read(store_path or path()).get(kind)
    if not isinstance(items, dict):
        return {}
    return {k: v for k, v in items.items() if isinstance(v, dict) and isinstance(v.get("sha256"), str)}


def save(entries, kind="projects", store_path=None):
    """Replace the entries of one kind, keep the other kinds; atomic, 0600, never through a link."""
    store_path = Path(store_path or path())
    why = problem(store_path)
    if why:
        raise OSError(f"refusing to write the trust store: {why}; remove it, then hk trust again")
    data = _read(store_path)
    data = {k: v for k, v in data.items() if k != "version" and isinstance(v, dict)}
    data[kind] = entries
    store_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = store_path.with_name(f".{store_path.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        with os.fdopen(fd, "w") as fh:
            fh.write(json.dumps({"version": FORMAT, **data}, indent=2, sort_keys=True) + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, store_path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def record(entries, p, sha256, files=(), when=None, extra=None):
    """Trust `p` for content with this hash; `extra` adds fields such as the policy it was trusted under."""
    entries[key(p)] = {**(extra or {}), "sha256": sha256, "files": [str(f) for f in files],
                       "trusted_at": (when or datetime.now().astimezone()).isoformat(timespec="seconds")}
    return entries


def forget(entries, p):
    return entries.pop(key(p), None) is not None


def check(entries, p, sha256):
    """"trusted" when the path's entry has this hash, "changed" when it has another, else "untrusted"."""
    rec = entries.get(key(p))
    if not rec:
        return "untrusted"
    return "trusted" if sha256 and rec["sha256"] == sha256 else "changed"


def main_checkout(p):
    """The main checkout of a git worktree, read from its .git file (no git process); None otherwise.

    Git keeps a back-pointer: <main>/.git/worktrees/<n>/gitdir names the worktree's .git file. Both directions
    must agree, and the worktree's gitdir must be <common>/worktrees/<n> of that repository (resolved), so a
    folder cannot claim a trusted checkout with its own .git file or a gitdir folder of its own making."""
    try:
        dotgit = Path(p) / ".git"
        if not dotgit.is_file() or dotgit.stat().st_size > 4096:
            return None
        m = re.match(r"gitdir:\s*(.+)", dotgit.read_text().strip())
        if not m:
            return None
        gitdir = Path(m.group(1).strip())
        gitdir = gitdir if gitdir.is_absolute() else Path(p) / gitdir
        back = (gitdir / "gitdir").read_text().strip()
        back = Path(back) if Path(back).is_absolute() else gitdir / back
        if back.resolve() != dotgit.resolve():
            return None
        common = gitdir / "commondir"
        common_dir = ((gitdir / common.read_text().strip()) if common.is_file() else gitdir.parent.parent).resolve()
        if gitdir.resolve().parent != common_dir / "worktrees":     # git keeps it at <common>/worktrees/<name>
            return None
    except Exception:
        return None
    return common_dir.parent if common_dir.name == ".git" else None
