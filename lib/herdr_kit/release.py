# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Release artifacts: a reproducible tarball of a tagged release, its SHA256SUMS, and safe unpacking.

`hk release build vX.Y.Z` (for maintainers; needs git) writes `herdr-kit-X.Y.Z.tar.gz` and `SHA256SUMS`
from the files tracked at the tag. Only runtime files go in (INCLUDE): no tests, no project
governance; the reference in docs/reference/ goes in. The archive is byte-for-byte reproducible: entries sorted, every mtime the tag's commit time,
uid/gid 0 without names, fixed modes, gzip header without a name or time. A `RELEASE` file inside records
the tag and commit, since an unpacked release has no .git.

`hk compact install --release-file` (no git needed) uses signature(), verify() and unpack(): the Sigstore bundle
over SHA256SUMS is checked with cosign when there is one, the checksum is checked before anything is unpacked, every
archive member must stay inside `herdr-kit-X.Y.Z/`, and an existing releases/vX.Y.Z is reused only when it holds
the same files.

Signing happens in CI only (.github/workflows/release.yml): cosign signs SHA256SUMS keyless, with a short-lived
certificate for the workflow's GitHub OIDC identity, so no private key exists anywhere. Verifying pins that
identity: the release workflow of the configured repository, run for exactly this tag.
"""
import gzip
import hashlib
import io
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import tomllib
from pathlib import Path

INCLUDE = ("VERSION", "LICENSE", "README.md", "CHANGELOG.md", "catalog.toml", "install.sh", "bin/", "lib/", "plugin/", "templates/",
           "docs/reference/")
TAG = re.compile(r"v(\d+\.\d+\.\d+)")
ARCHIVE = re.compile(r"herdr-kit-(\d+\.\d+\.\d+)\.tar\.gz")
HEX = re.compile(r"[0-9a-fA-F]{64}")
SUMS = "SHA256SUMS"
MARKER = "RELEASE"
MAX_BYTES = 64 << 20                    # unpacked size limit; a release is well under 1 MB
IGNORED = {".git", "__pycache__", ".pytest_cache", ".ruff_cache", ".managed"}
BUNDLE = f"{SUMS}.sigstore.json"        # Sigstore bundle over SHA256SUMS: signature, certificate, log proof
ISSUER = "https://token.actions.githubusercontent.com"
WORKFLOW = ".github/workflows/release.yml"
REPOSITORY = re.compile(r"[A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}")
REMOTE = re.compile(r"(?:^|[@/])github\.com[:/]+([A-Za-z0-9][A-Za-z0-9-]{0,38}/[A-Za-z0-9._-]{1,100}?)(?:\.git)?/?$")


class ReleaseError(Exception):
    pass


def archive_name(version):
    return f"herdr-kit-{version}.tar.gz"


def shipped(path):
    return any(path == p or (p.endswith("/") and path.startswith(p)) for p in INCLUDE)


def vkey(name):
    return tuple(int(x) for x in re.findall(r"\d+", name)[:3])


# --- build ----------------------------------------------------------------------------------------

def _git(repo, *args, raw=False):
    try:
        p = subprocess.run(["git", "-C", str(repo), *args], capture_output=True, timeout=120)
    except FileNotFoundError:
        raise ReleaseError("git not found; building a release needs git") from None
    if p.returncode:
        raise ReleaseError(f"git {' '.join(args)}: {p.stderr.decode(errors='replace').strip()}")
    return p.stdout if raw else p.stdout.decode().strip()


def _entry(name, mode, epoch, size=0, kind=tarfile.REGTYPE, link=""):
    ti = tarfile.TarInfo(name)
    ti.type, ti.mode, ti.size, ti.mtime, ti.linkname = kind, mode, size, epoch, link
    ti.uid = ti.gid = 0
    ti.uname = ti.gname = ""
    return ti


def archive_bytes(files, prefix, epoch):
    """Deterministic .tar.gz of {relative path: (data, git mode)} under `prefix/`."""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.PAX_FORMAT) as tar:
        for rel in sorted(files):
            data, mode = files[rel]
            name = f"{prefix}/{rel}"
            if mode == "120000":
                tar.addfile(_entry(name, 0o777, epoch, kind=tarfile.SYMTYPE, link=data.decode()))
            else:
                tar.addfile(_entry(name, 0o755 if mode == "100755" else 0o644, epoch, len(data)), io.BytesIO(data))
    out = io.BytesIO()
    with gzip.GzipFile(filename="", mode="wb", fileobj=out, compresslevel=9, mtime=0) as gz:
        gz.write(raw.getvalue())
    return out.getvalue()


def write_sums(out, entries):
    """Merge {file name: sha256} into out/SHA256SUMS (sha256sum format, sorted by name)."""
    sums = read_sums(out / SUMS)
    sums.update(entries)
    text = "".join(f"{h}  {n}\n" for n, h in sorted(sums.items()))
    tmp = out / f".{SUMS}.tmp"
    tmp.write_text(text)
    os.replace(tmp, out / SUMS)


def build(tag, out, repo):
    """Write out/herdr-kit-X.Y.Z.tar.gz for `tag` of the git checkout `repo` and add it to out/SHA256SUMS.
    Returns (archive path, sha256 hex)."""
    m = TAG.fullmatch(tag or "")
    if not m:
        raise ReleaseError("give a tag like v0.8.3")
    version = m.group(1)
    sha = _git(repo, "rev-parse", "--verify", "--quiet", f"{tag}^{{commit}}") if _has_ref(repo, tag) else ""
    if not sha:
        raise ReleaseError(f"no tag {tag} in {repo}")
    # Only a commit that went through main (pull request, review, CI) becomes a release artifact.
    if not _has_ref(repo, "origin/main"):
        raise ReleaseError(f"origin/main not found in {repo}; run git fetch origin main")
    if subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", sha, "origin/main"],
                      capture_output=True).returncode:
        raise ReleaseError(f"{tag} ({sha[:12]}) is not on origin/main")
    tagged = _git(repo, "show", f"{sha}:VERSION").strip()
    if tagged != version:
        raise ReleaseError(f"{tag}: VERSION at the tag says {tagged!r}, not {version!r}")
    epoch = int(_git(repo, "show", "-s", "--format=%ct", sha))
    files = {}
    for row in _git(repo, "ls-tree", "-r", "-z", "--full-tree", sha, raw=True).split(b"\0"):
        if not row:
            continue
        meta, path = row.decode().split("\t", 1)
        mode, kind, obj = meta.split()
        if kind == "blob" and shipped(path):
            files[path] = (_git(repo, "cat-file", "blob", obj, raw=True), mode)
    if "bin/herdr-kit" not in files:
        raise ReleaseError(f"{tag} has no bin/herdr-kit")
    repo_name = remote_repository(repo)     # recorded so this release knows whose signatures to trust next
    marker = f'tag = "{tag}"\ncommit = "{sha}"\n' + (f'repository = "{repo_name}"\n' if repo_name else "")
    files[MARKER] = (marker.encode(), "100644")
    data = archive_bytes(files, f"herdr-kit-{version}", epoch)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    path = out / archive_name(version)
    tmp = out / f".{path.name}.tmp"
    tmp.write_bytes(data)
    os.replace(tmp, path)
    digest = hashlib.sha256(data).hexdigest()
    write_sums(out, {path.name: digest})
    return path, digest


def remote_repository(repo):
    """GitHub owner/name of the checkout's origin remote, or "" (no remote, not on GitHub, no git)."""
    try:
        p = subprocess.run(["git", "-C", str(repo), "remote", "get-url", "origin"], capture_output=True, text=True,
                           timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return ""
    m = REMOTE.search(p.stdout.strip()) if p.returncode == 0 else None
    return m.group(1) if m and REPOSITORY.fullmatch(m.group(1)) else ""


def default_repository(root):
    """The repository whose releases this install trusts when [release] repository is not set: the one recorded in
    the running release (its RELEASE file), else the origin remote of the running checkout. Never taken from the
    archive being installed, since that would let an archive name its own signer."""
    recorded = info(root).get("repository", "")
    if isinstance(recorded, str) and REPOSITORY.fullmatch(recorded):
        return recorded
    return remote_repository(root)


def _has_ref(repo, ref):
    try:
        return subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", "--quiet", ref],
                              capture_output=True).returncode == 0
    except FileNotFoundError:
        raise ReleaseError("git not found; building a release needs git") from None


# --- verify and unpack ----------------------------------------------------------------------------

def read_sums(path):
    """{file name: sha256} from a SHA256SUMS file (missing file = {})."""
    try:
        text = Path(path).read_text()
    except OSError:
        return {}
    return parse_sums(text)


def parse_sums(text):
    sums = {}
    for line in text.splitlines():
        m = re.fullmatch(r"([0-9a-fA-F]{64}) [ *](.+)", line.strip())
        if m:
            sums[m.group(2)] = m.group(1).lower()
    return sums


def read_archive(path):
    """The archive's bytes, read once: checksum and unpacking both use these bytes, never the file again, so a file
    swapped after the check cannot change what is unpacked."""
    try:
        with open(path, "rb") as fh:
            data = fh.read(MAX_BYTES + 1)
    except OSError as e:
        raise ReleaseError(f"{path}: cannot read it ({e.strerror or e})") from None
    if len(data) > MAX_BYTES:
        raise ReleaseError(f"{Path(path).name}: larger than {MAX_BYTES >> 20} MB")
    return data


def version_of(path):
    m = ARCHIVE.fullmatch(Path(path).name)
    if not m:
        raise ReleaseError(f"{Path(path).name}: expected a file named herdr-kit-X.Y.Z.tar.gz")
    return m.group(1)


def verify(path, expected=None, sums=None):
    """(bytes, sha256) of the archive after checking those bytes against `expected` (hex, --sha256), against `sums`
    (the {name: sha256} whose signature was verified) or, with neither, the SHA256SUMS next to it. Every checksum
    given must match. Refuses an archive without a checksum to check against."""
    path = Path(path)
    version_of(path)
    checks = []
    if expected:
        if not HEX.fullmatch(expected):
            raise ReleaseError("--sha256: give the 64 hex digits of the archive's SHA-256")
        checks.append((expected.lower(), "--sha256"))
    if sums is not None:
        if not sums.get(path.name):
            raise ReleaseError(f"{path.name} is not listed in the signed {SUMS}; not installing")
        checks.append((sums[path.name], f"the signed {SUMS}"))
    if not checks:
        found = read_sums(path.parent / SUMS).get(path.name)
        if not found:
            raise ReleaseError(f"no checksum for {path.name}: pass --sha256 <hex> or put the release's {SUMS} next to it")
        checks.append((found, str(path.parent / SUMS)))
    data = read_archive(path)
    digest = hashlib.sha256(data).hexdigest()
    for want, source in checks:
        if digest != want:
            raise ReleaseError(f"{path.name}: SHA-256 {digest} does not match {want} from {source}; not installing")
    return data, digest


# --- signature ------------------------------------------------------------------------------------

def identity_regexp(repository, tag):
    """The certificate identity a release signature must carry, as an anchored regexp: the release workflow of
    `repository`, run for the ref of exactly this tag."""
    return "^" + re.escape(f"https://github.com/{repository}/{WORKFLOW}@refs/tags/{tag}") + "$"


def cosign_argv(cosign, bundle, blob, repository, tag):
    """argv for `cosign verify-blob`: a list, never a shell string, so paths and names pass through as they are."""
    return [str(cosign), "verify-blob", "--bundle", str(bundle),
            "--certificate-oidc-issuer", ISSUER,
            "--certificate-identity-regexp", identity_regexp(repository, tag),
            "--certificate-github-workflow-repository", repository,
            "--certificate-github-workflow-ref", f"refs/tags/{tag}",
            "--certificate-github-workflow-trigger", "push",
            str(blob)]


# Wording of cosign verify-blob when it ran and the signature, certificate or identity does not check out (cosign
# 2.x and 3.x; matched lower-case). Any other failure means cosign itself did not work: both stop the install, and only the
# message differs.
VERIFY_FAILURES = ("none of the expected identities matched", "error verifying bundle", "invalid signature",
                   "failed to verify", "verification failed", "not met in certificate", "not found in certificate",
                   "no matching signatures", "signature mismatch")


def verification_failed(output):
    """True when cosign's output says the signature does not verify, False when cosign failed for another reason."""
    low = output.lower()
    return any(m in low for m in VERIFY_FAILURES)


def signature(path, bundle=None, repository="", require=False, cosign=None):
    """Check the Sigstore bundle over the SHA256SUMS next to the archive `path`. Returns (note, sums): sums is the
    {name: sha256} of the very bytes cosign verified, or None when nothing was verified. A bundle that is there and
    does not verify is always an error; a missing bundle, cosign or repository is one only when `require`.

    cosign runs in the private temporary directory, never in the caller's: a tool manager's shim (mise, asdf) reads
    the configuration of the directory it runs in and can refuse to start there. A cosign that is on PATH but does
    not run (an error that is not one of cosign's verification failures, or no process at all) also stops the
    install whatever `require` says, with its own message: with a bundle present, a broken cosign must not turn into
    "signature not checked", or whoever can break PATH could skip the check. Without a bundle cosign is never run."""
    path = Path(path)
    tag = f"v{version_of(path)}"
    explicit = bundle is not None
    bundle = Path(bundle).expanduser() if explicit else path.parent / BUNDLE
    bundle = bundle.absolute()                # cosign runs in another directory, so every path it gets is absolute
    policy = "[release] require_signature = true"
    if not bundle.is_file():
        if explicit:
            raise ReleaseError(f"--bundle {bundle}: no such file")
        if require:
            raise ReleaseError(f"not signed: no {BUNDLE} next to {path.name} (or --bundle <path>), "
                               f"and {policy}; not installing")
        return "not signed (no bundle)", None
    exe = cosign or shutil.which("cosign")
    if not exe:
        if require:
            raise ReleaseError(f"cosign not found, and {policy}; install cosign to check the signature")
        return "signature not checked (cosign not installed)", None
    if not repository:
        if require:
            raise ReleaseError(f"no repository to check the signature against, and {policy}; "
                               'set [release] repository = "owner/name"')
        return 'signature not checked (no repository; set [release] repository = "owner/name")', None
    if not REPOSITORY.fullmatch(repository):
        raise ReleaseError(f"repository {repository!r}: use a GitHub owner/name")
    try:
        with open(path.parent / SUMS, "rb") as fh:
            blob = fh.read(1 << 20)
    except OSError:
        raise ReleaseError(f"{bundle.name} is there but {SUMS} is not next to {path.name}") from None
    # cosign checks a private copy, and the checksums come from those same bytes: a SHA256SUMS swapped after the
    # check cannot change what the archive is compared with.
    with tempfile.TemporaryDirectory(prefix="herdr-kit-verify-") as d:
        copy = Path(d) / SUMS
        copy.write_bytes(blob)
        try:
            p = subprocess.run(cosign_argv(os.path.abspath(exe), bundle, copy, repository, tag), cwd=d,
                               capture_output=True, text=True, timeout=180)
        except (OSError, subprocess.TimeoutExpired) as e:
            raise ReleaseError(f"cosign did not run ({e}); not installing") from None
    if p.returncode:
        why = (p.stderr or p.stdout).strip()
        if not verification_failed(why):
            first = next((line.strip() for line in why.splitlines() if line.strip()), f"exit {p.returncode}")
            raise ReleaseError(f"cosign did not run ({first[:300]}); not installing")
        why = why[-800:]
        raise ReleaseError(f"the signature of {SUMS} does not verify for the release workflow of {repository} at "
                           f"{tag}{': ' + why if why else ''}; not installing")
    return (f"signature OK (release workflow of {repository} at {tag})",
            parse_sums(blob.decode("utf-8", errors="replace")))


def members(data, name, version):
    """{relative path: (data, executable) or ("->", link)} of release archive bytes, refusing anything unsafe."""
    prefix = f"herdr-kit-{version}"
    files, total = {}, 0
    try:
        with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
            for ti in tar:
                parts = Path(ti.name).parts
                if ti.name.startswith("/") or ".." in parts or not parts or parts[0] != prefix:
                    raise ReleaseError(f"{name}: entry {ti.name!r} is outside {prefix}/")
                rel = "/".join(parts[1:])
                if ti.isdir():
                    continue
                if not rel:
                    raise ReleaseError(f"{name}: entry {ti.name!r} is not a file")
                if ti.issym():
                    link = Path(ti.linkname)
                    if link.is_absolute() or ".." in link.parts:
                        raise ReleaseError(f"{name}: link {ti.name!r} points outside the release")
                    files[rel] = ("->", ti.linkname)
                    continue
                if not ti.isreg():
                    raise ReleaseError(f"{name}: entry {ti.name!r} is not a regular file")
                total += ti.size
                if total > MAX_BYTES:
                    raise ReleaseError(f"{name}: larger than {MAX_BYTES >> 20} MB unpacked")
                files[rel] = (tar.extractfile(ti).read(), bool(ti.mode & 0o100))
    except (tarfile.TarError, OSError, EOFError) as e:
        raise ReleaseError(f"{name}: not a readable .tar.gz ({e})") from None
    if "bin/herdr-kit" not in files:
        raise ReleaseError(f"{name}: no bin/herdr-kit in it")
    got = files.get("VERSION", (b"",))[0]
    if not isinstance(got, bytes) or got.decode(errors="replace").strip() != version:
        raise ReleaseError(f"{name}: its VERSION file does not say {version}")
    return files


def same(target, files):
    """True when the folder holds exactly these files (a git worktree of the tag may hold more: tests, docs)."""
    for rel, (a, b) in files.items():
        p = target / rel
        if a == "->":
            if not p.is_symlink() or os.readlink(p) != b:
                return False
            continue
        if rel == MARKER and (target / ".git").exists():
            continue
        if p.is_symlink() or not p.is_file() or p.read_bytes() != a or bool(p.stat().st_mode & 0o100) != b:
            return False
    if (target / ".git").exists():
        return True
    for dirpath, dirnames, filenames in os.walk(target):
        dirnames[:] = [d for d in dirnames if d not in IGNORED]
        for f in filenames:
            rel = os.path.relpath(os.path.join(dirpath, f), target).replace(os.sep, "/")
            if f not in IGNORED and rel not in files:
                return False
    return True


def removal(target, root=None):
    """The command that removes a release folder: a git worktree goes through git, an unpacked one is deleted."""
    if (Path(target) / ".git").exists():
        return f"git -C {root} worktree remove {target}" if root else f"git worktree remove {target}"
    return f"rm -rf {target}"


def unpack(data, name, releases, version):
    """Unpack verified archive bytes (from verify()) into releases/vX.Y.Z. Returns (folder, reused). An existing
    folder is reused only when it holds the same files; otherwise nothing is overwritten."""
    files = members(data, name, version)
    target = Path(releases) / f"v{version}"
    if target.exists() or target.is_symlink():
        if target.is_dir() and not target.is_symlink() and same(target, files):
            return target, True
        raise ReleaseError(f"{target} exists and differs from {name}; not overwriting it. "
                           f"Remove it first if it is not in use: {removal(target)}")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.parent / f".unpack-{target.name}-{os.getpid()}"
    shutil.rmtree(tmp, ignore_errors=True)
    try:
        for rel, (a, b) in sorted(files.items()):
            p = tmp / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            if a == "->":
                p.symlink_to(b)
            else:
                p.write_bytes(a)
                p.chmod(0o755 if b else 0o644)
        os.rename(tmp, target)
    except OSError as e:
        shutil.rmtree(tmp, ignore_errors=True)
        raise ReleaseError(f"could not unpack into {target}: {e}") from None
    return target, False


def info(folder):
    """{"tag", "commit"} from an unpacked release's RELEASE file ({} for a git worktree or a checkout)."""
    try:
        return tomllib.loads((Path(folder) / MARKER).read_text())
    except (OSError, tomllib.TOMLDecodeError):
        return {}


# --- retention ------------------------------------------------------------------------------------

def prunable(releases, protect=(), keep=2):
    """Release folders that may be removed: older than the newest `keep`, and never one in `protect`
    (the release `current` points at, the one the installed daemon runs from)."""
    releases = Path(releases)
    try:
        found = [p for p in releases.iterdir() if p.is_dir() and not p.is_symlink() and TAG.fullmatch(p.name)]
    except OSError:
        return []
    keep_set = {p.resolve() for p in protect if p}
    newest = sorted(found, key=lambda p: vkey(p.name), reverse=True)
    return [p for p in newest[keep:] if p.resolve() not in keep_set]
