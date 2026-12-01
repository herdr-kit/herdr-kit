# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The rules tree of a repository: its agent files and guards at `origin/<default>`, plus the agent files of the
accepted PRs, in `<state>/rules/<repo>/<generation>/`, with `current` a symlink flipped by one rename.

Built by git plumbing only (`ls-tree`, `cat-file`, `diff --raw`): nothing is checked out, so no hook, filter,
fsmonitor or diff driver of the repository runs, and no worktree is registered in it. Only the configured paths
reach the tree; a symlink or a submodule under them never does (a CLAUDE.md pointing at a secret file would load
it without a Read). A PR's overlay is applied whole or not at all: each file it changes must still be what it was
at the PR's merge base, otherwise the PR is skipped with the file or the earlier PR it conflicts with.

The files are read-only once built, and their digests are kept outside the tree, in the generation's manifest,
so `verify` finds a change made by anything running as the same user."""
import hashlib
import json
import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .. import config

SYMLINK, SUBMODULE = "120000", "160000"


@dataclass(frozen=True)
class Overlay:
    pr: int
    sha: str
    files: tuple     # the PR's files as the forge lists them (informational; the diff decides)
    guards: bool


@dataclass(frozen=True)
class Skipped:
    pr: int
    sha: str
    reason: str


def rules_root(repo):
    return config.state_dir() / "rules" / repo.name


def _pattern(glob):
    out, i = "", 0
    while i < len(glob):
        if glob.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif glob.startswith("**", i):
            out, i = out + ".*", i + 2
        elif glob[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif glob[i] == "?":
            out, i = out + "[^/]", i + 1
        else:
            out, i = out + re.escape(glob[i]), i + 1
    return re.compile(out)


def matcher(globs, ignore_case=False):
    pats = [re.compile(_pattern(g).pattern, re.IGNORECASE if ignore_case else 0) for g in globs]
    return lambda path: any(p.fullmatch(path) for p in pats)


SETTINGS = (".claude/settings.json", ".claude/settings.local.json")


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield k
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


def settings_text(texts):
    """Every string of the merged settings files, case-folded, or None when one cannot be read (then no PR file
    may enter)."""
    out = []
    for t in texts:
        try:
            out += list(_strings(json.loads(t)))
        except ValueError:
            return None
    return "\n".join(out).casefold()


def _env():
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0")
    return env


def _git(repo, *args, data=False):
    r = subprocess.run(["git", "-C", str(repo.path), "-c", "core.hooksPath=/dev/null", "-c", "core.fsmonitor=false",
                        *args], capture_output=True, env=_env(), timeout=60)
    if r.returncode != 0:
        return None
    return r.stdout if data else r.stdout.decode("utf-8", "surrogateescape")


def _ls_tree(repo, rev):
    """{path: (mode, blob)} of every file at `rev`."""
    out = _git(repo, "ls-tree", "-r", "-z", "--full-tree", rev)
    if out is None:
        raise ValueError(f"cannot read {rev}")
    files = {}
    for entry in filter(None, out.split("\0")):
        meta, path = entry.split("\t", 1)
        mode, _kind, obj = meta.split()
        files[path] = (mode, obj)
    return files


def _changes(repo, a, b):
    """[(path, new mode, new blob or None)] between two commits, renames as delete plus add."""
    out = _git(repo, "diff", "--raw", "-z", "--no-renames", "--no-ext-diff", "--no-textconv", a, b)
    if out is None:
        raise ValueError(f"cannot diff {a[:7]}..{b[:7]}")
    parts, res = out.split("\0"), []
    for meta, path in zip(parts[0::2], parts[1::2], strict=False):      # the output ends with a NUL
        if not meta.startswith(":"):
            continue
        _om, nm, _ob, nb, status = meta[1:].split()
        res.append((path, nm, None if status == "D" else nb))
    return res


def _blob(repo, obj):
    data = _git(repo, "cat-file", "blob", obj, data=True)
    if data is None:
        raise ValueError(f"cannot read blob {obj[:7]}")
    return data


def safe_path(path):
    """A relative path without empty, `.` or `..` components (git refuses such trees; a forged object need not)."""
    return bool(path) and not path.startswith("/") and all(p not in ("", ".", "..") for p in path.split("/"))


def _generation_dir(root, base, now):
    root.mkdir(parents=True, exist_ok=True)
    stamp = now.strftime("%Y%m%dT%H%M%S")
    return Path(tempfile.mkdtemp(prefix=f"{stamp}-{base[:7]}-", dir=root))


def build(repo, base, overlays, now):
    """A new generation (not yet `current`) from `base` and the accepted `overlays`, in order; returns its path."""
    # Guard paths match in any case (APFS folds .claude/Agents onto .claude/agents) and win over a text pattern
    # (`**/CLAUDE.md` also matches .claude/agents/CLAUDE.md); the scripts the merged hooks run are guards too.
    in_text, in_guard = matcher(repo.overlay_paths()), matcher(repo.guard_paths, ignore_case=True)
    in_listed = matcher(repo.tree_paths())

    def in_tree(path):
        return in_listed(path) or in_guard(path)

    def in_overlay(path):
        return in_text(path) and not in_guard(path)
    files, skipped, folded = {}, [], {}         # path -> (blob, mode); casefold -> path
    for path, (mode, obj) in sorted(_ls_tree(repo, base).items()):
        if not in_tree(path):
            continue
        if not safe_path(path):
            skipped.append(Skipped(0, base, f"unsafe path {path!r}"))
            continue
        if path.casefold() in folded:     # one file on a case-insensitive disk: no spelling can be trusted
            raise ValueError(f"{path} differs only in case from {folded[path.casefold()]} at {base[:7]}")
        folded[path.casefold()] = path
        if mode in (SYMLINK, SUBMODULE):
            skipped.append(Skipped(0, base, f"{'symlink' if mode == SYMLINK else 'submodule'} {path}"))
            continue
        files[path] = (obj, mode)
    # A PR brings only Markdown, and never a file the merged settings name in any form: a hook runs scripts
    # (and the files next to them) that no pattern can tell from text, so nothing a hook could run comes from a PR.
    named = settings_text(_blob(repo, files[p][0]).decode("utf-8", "replace") for p in files
                          if p.casefold() in SETTINGS)
    owner, applied = {}, []                     # path -> PR that last wrote it
    for ov in overlays:
        if _git(repo, "cat-file", "-e", f"{ov.sha}^{{commit}}") is None:
            skipped.append(Skipped(ov.pr, ov.sha, "sha not fetched"))
            continue
        mb = (_git(repo, "merge-base", base, ov.sha) or "").strip()
        if not mb:
            skipped.append(Skipped(ov.pr, ov.sha, "no merge base"))
            continue
        old = _ls_tree(repo, mb)
        every = _changes(repo, mb, ov.sha)
        changes = [c for c in every if in_overlay(c[0])]
        reason = None
        beyond = sorted(c[0] for c in every if in_tree(c[0]) and not in_overlay(c[0]))
        case = next((c[0] for c in every if c[2] is not None and in_tree(c[0])
                     and folded.get(c[0].casefold(), c[0]) != c[0]), None)
        text = [c[0] for c in every if in_overlay(c[0])]
        not_md = [p for p in text if not p.casefold().endswith(".md")]
        in_settings = [p for p in text if named is None or os.path.basename(p).casefold() in named]
        if not_md:
            skipped.append(Skipped(ov.pr, ov.sha, f"only Markdown enters from a PR: {', '.join(not_md)}"))
            continue
        if in_settings:
            skipped.append(Skipped(ov.pr, ov.sha, f"named in the merged settings (merged only): "
                                                  f"{', '.join(in_settings)}"))
            continue
        if case:
            skipped.append(Skipped(ov.pr, ov.sha, f"{case} differs only in case from {folded[case.casefold()]}"))
            continue
        unsafe = [c[0] for c in every if not safe_path(c[0])]
        if unsafe:
            skipped.append(Skipped(ov.pr, ov.sha, f"unsafe path {unsafe[0]!r}"))
            continue
        if beyond:          # whole or nothing: a rename from a rule into a guard would otherwise lose the rule
            skipped.append(Skipped(ov.pr, ov.sha, f"changes guards (merged only): {', '.join(beyond)}"))
            continue
        for path, mode, obj in changes:
            if obj is not None and mode in (SYMLINK, SUBMODULE):
                reason = f"{'symlink' if mode == SYMLINK else 'submodule'} {path}"
                break
            was = old.get(path, (None, None))[1]
            if files.get(path, (None,))[0] != was:
                reason = f"conflicts with #{owner[path]}" if path in owner else f"conflicts in {path}"
                break
        if reason:
            skipped.append(Skipped(ov.pr, ov.sha, reason))
            continue
        for path, mode, obj in changes:
            if obj is None:
                files.pop(path, None)
            else:
                files[path] = (obj, mode)
            owner[path] = ov.pr
        applied.append({"pr": ov.pr, "sha": ov.sha, "files": sorted(c[0] for c in changes)})
    root = rules_root(repo)
    gen = _generation_dir(root, base, now)
    digests = {}
    for path, (obj, mode) in sorted(files.items()):
        data = _blob(repo, obj)
        dest = gen / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        os.chmod(dest, 0o555 if mode == "100755" else 0o444)
        digests[path] = hashlib.sha256(data).hexdigest()
    for d, _subdirs, _files in os.walk(gen, topdown=False):
        os.chmod(d, 0o555)
    man = {"base": base, "overlays": applied, "skipped": [s.__dict__ for s in skipped], "digests": digests,
           "built_at": now.isoformat()}
    (root / "manifests").mkdir(exist_ok=True)
    (root / "manifests" / f"{gen.name}.json").write_text(json.dumps(man, indent=1) + "\n")
    return gen


def manifest(gen):
    return json.loads((gen.parent / "manifests" / f"{gen.name}.json").read_text())


def flip(repo, gen):
    """Make `gen` the current generation in one rename; the old one stays until it is archived."""
    root = rules_root(repo)
    tmp = root / f".current-{os.getpid()}"
    if tmp.is_symlink():
        tmp.unlink()
    os.symlink(gen.name, tmp)
    os.replace(tmp, root / "current")


def current(repo):
    link = rules_root(repo) / "current"
    if not link.is_symlink():
        return None
    gen = link.parent / os.readlink(link)
    return gen if gen.is_dir() else None


def verify(repo):
    """Files of the current generation that differ from its manifest (changed, added or removed), sorted."""
    gen = current(repo)
    if gen is None:
        return []
    want = manifest(gen)["digests"]
    have = {}
    for d, _subdirs, names in os.walk(gen):
        for n in names:
            p = Path(d) / n
            have[p.relative_to(gen).as_posix()] = hashlib.sha256(p.read_bytes()).hexdigest()
    return sorted(p for p in set(want) | set(have) if want.get(p) != have.get(p))
