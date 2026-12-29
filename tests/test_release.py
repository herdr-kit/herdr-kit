# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Release archives: reproducible build from a tag, checksum, safe unpacking, install without git, retention."""
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

import pytest

from herdr_kit import cli, compact, release
from stripped_env import library_env

ROOT = Path(__file__).resolve().parents[1]
EPOCH = "1800000000 +0000"


def sh(*args, cwd, env=None):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True,
                          env={**os.environ, "GIT_AUTHOR_DATE": EPOCH, "GIT_COMMITTER_DATE": EPOCH, **(env or {})}
                          ).stdout.strip()


def commit_and_tag(repo, tag, on_main=True):
    sh("git", "add", "-A", cwd=repo)
    sh("git", "-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", tag, cwd=repo)
    sh("git", "tag", tag, cwd=repo)
    if on_main:
        sh("git", "update-ref", "refs/remotes/origin/main", "HEAD", cwd=repo)
    return sh("git", "rev-parse", "HEAD", cwd=repo)


def init(repo):
    sh("git", "init", "-q", "-b", "main", cwd=repo)


@pytest.fixture
def full_repo(tmp_path):
    """A copy of this repository with its files tracked, VERSION 0.1.0, tagged v0.1.0 on origin/main."""
    repo = tmp_path / "repo"
    shutil.copytree(ROOT, repo, ignore=shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache", ".ruff_cache",
                                                              ".managed", "dist", "research_notes", "reports"))
    (repo / "VERSION").write_text("0.1.0\n")
    init(repo)
    return repo, commit_and_tag(repo, "v0.1.0")


STUB = """#!/bin/sh
echo "$*" >> "$HOME/release-calls"
{status}
"""


def stub_repo(path, version="1.0.0", status="exit 0", extra=None):
    """A tiny tagged repo whose bin/herdr-kit only records its arguments (the daemon is never installed)."""
    path.mkdir(parents=True)
    (path / "bin").mkdir()
    (path / "bin" / "herdr-kit").write_text(STUB.format(status=status))
    (path / "bin" / "herdr-kit").chmod(0o755)
    (path / "VERSION").write_text(version + "\n")
    (path / "lib").mkdir()
    (path / "lib" / "x.py").write_text("X = 1\n")
    (path / "tests").mkdir()
    (path / "tests" / "test_x.py").write_text("")
    for rel, text in (extra or {}).items():
        (path / rel).parent.mkdir(parents=True, exist_ok=True)
        (path / rel).write_text(text)
    init(path)
    return commit_and_tag(path, f"v{version}")


def names(archive):
    with tarfile.open(archive, "r:gz") as tar:
        return [m.name for m in tar.getmembers()]


# --- build ----------------------------------------------------------------------------------------

def test_build_is_reproducible_and_ships_runtime_files_only(full_repo, tmp_path):
    repo, sha = full_repo
    a, digest = release.build("v0.1.0", tmp_path / "out1", repo)
    os.utime(repo / "README.md", (1, 1))                     # the work tree does not matter, the tag does
    old = os.umask(0o077)
    try:
        b, digest2 = release.build("v0.1.0", tmp_path / "out2", repo)
    finally:
        os.umask(old)
    assert a.name == "herdr-kit-0.1.0.tar.gz" and a.read_bytes() == b.read_bytes() and digest == digest2
    assert digest == hashlib.sha256(a.read_bytes()).hexdigest()
    assert (tmp_path / "out1" / "SHA256SUMS").read_text() == f"{digest}  herdr-kit-0.1.0.tar.gz\n"
    assert a.read_bytes()[4:8] == b"\0\0\0\0"                 # gzip header carries no time
    with gzip.open(a) as gz:
        assert b"herdr-kit-0.1.0.tar.gz" not in gz.read(512)

    listed = names(a)
    assert listed == sorted(listed) and all(n.startswith("herdr-kit-0.1.0/") for n in listed)
    rel = {n.split("/", 1)[1] for n in listed}
    assert {"VERSION", "LICENSE", "RELEASE", "bin/herdr-kit", "lib/herdr_kit/cli.py", "lib/herdr_kit/release.py",
            "plugin/herdr-plugin.toml", "templates/hq/AGENTS.md", "catalog.toml", "install.sh"} <= rel
    for gone in ("CLAUDE.md", "pyproject.toml", ".mise.toml", ".gitignore"):
        assert gone not in rel
    for prefix in ("tests/", "internal/", "plans/", ".github/", ".op-sa/", "scripts/"):
        assert not any(r.startswith(prefix) for r in rel), prefix
    assert not any(r.startswith("docs/") and not r.startswith("docs/reference/") for r in rel)   # of docs/ only the reference
    with tarfile.open(a, "r:gz") as tar:
        for m in tar.getmembers():
            assert (m.uid, m.gid, m.uname, m.gname, m.mtime) == (0, 0, "", "", 1800000000)
            assert m.mode in (0o644, 0o755)
        assert tar.getmember("herdr-kit-0.1.0/bin/herdr-kit").mode == 0o755
        assert tar.getmember("herdr-kit-0.1.0/VERSION").mode == 0o644
        marker = tar.extractfile("herdr-kit-0.1.0/RELEASE").read().decode()
    assert marker == f'tag = "v0.1.0"\ncommit = "{sha}"\n'


def test_the_archive_carries_the_reference_and_no_other_doc(tmp_path):
    stub_repo(tmp_path / "r", extra={"docs/reference/README.md": "# index\n", "docs/reference/placement.md": "# placement\n",
                                     "docs/change-classes.md": "# classes\n"})
    path, _ = release.build("v1.0.0", tmp_path / "out", tmp_path / "r")
    rel = {n.split("/", 1)[1] for n in names(path)}
    assert {"docs/reference/README.md", "docs/reference/placement.md"} <= rel
    assert "docs/change-classes.md" not in rel


def test_build_ships_the_locale_catalogs_and_they_parse(full_repo, tmp_path):
    """The prompts sent to agents come from lib/herdr_kit/locales; an archive without them, or with a catalog that
    does not parse, would break every compact and restart prompt of that release."""
    import tomllib
    repo, _ = full_repo
    path, _ = release.build("v0.1.0", tmp_path / "out", repo)
    with tarfile.open(path, "r:gz") as tar:
        for lang in ("en", "pl"):
            data = tar.extractfile(f"herdr-kit-0.1.0/lib/herdr_kit/locales/{lang}.toml").read()
            assert tomllib.loads(data.decode("utf-8")), lang


def test_build_keeps_other_entries_of_sha256sums(tmp_path):
    stub_repo(tmp_path / "r")
    out = tmp_path / "out"
    out.mkdir()
    (out / "SHA256SUMS").write_text(f"{'a' * 64}  herdr-kit-0.9.0.tar.gz\n{'b' * 64}  herdr-kit-1.0.0.tar.gz\n")
    _, digest = release.build("v1.0.0", out, tmp_path / "r")
    assert (out / "SHA256SUMS").read_text() == f"{'a' * 64}  herdr-kit-0.9.0.tar.gz\n{digest}  herdr-kit-1.0.0.tar.gz\n"


def test_build_refuses_what_is_not_a_merged_matching_release(tmp_path):
    repo = tmp_path / "r"
    stub_repo(repo)
    with pytest.raises(release.ReleaseError, match="give a tag like"):
        release.build("main", tmp_path / "o", repo)
    with pytest.raises(release.ReleaseError, match="no tag v2.0.0"):
        release.build("v2.0.0", tmp_path / "o", repo)
    sh("git", "tag", "v1.0.1", cwd=repo)                     # VERSION at the tag still says 1.0.0
    with pytest.raises(release.ReleaseError, match="VERSION at the tag says '1.0.0'"):
        release.build("v1.0.1", tmp_path / "o", repo)
    (repo / "VERSION").write_text("1.1.0\n")
    commit_and_tag(repo, "v1.1.0", on_main=False)
    with pytest.raises(release.ReleaseError, match="not on origin/main"):
        release.build("v1.1.0", tmp_path / "o", repo)
    assert not (tmp_path / "o").exists()


def test_cli_release_build(tmp_path, capsys):
    stub_repo(tmp_path / "r")
    cli.main(["release", "build", "v1.0.0", "--out", str(tmp_path / "dist"), "--repo", str(tmp_path / "r")])
    out = capsys.readouterr().out
    assert "herdr-kit-1.0.0.tar.gz" in out and "added to" in out
    with pytest.raises(SystemExit, match="hk release build: no tag v9.0.0"):
        cli.main(["release", "build", "v9.0.0", "--out", str(tmp_path / "dist"), "--repo", str(tmp_path / "r")])


# --- verify and unpack ----------------------------------------------------------------------------

@pytest.fixture
def archive(tmp_path):
    stub_repo(tmp_path / "r")
    path, digest = release.build("v1.0.0", tmp_path / "dist", tmp_path / "r")
    return path, digest


def test_verify_against_sha256sums_or_the_given_hash(archive, tmp_path):
    path, digest = archive
    assert release.verify(path) == (path.read_bytes(), digest)
    assert release.verify(path, digest.upper())[1] == digest
    with pytest.raises(release.ReleaseError, match="does not match"):
        release.verify(path, "0" * 64)
    with pytest.raises(release.ReleaseError, match="64 hex digits"):
        release.verify(path, "abc")
    (path.parent / "SHA256SUMS").write_text(f"{'0' * 64}  {path.name}\n")
    with pytest.raises(release.ReleaseError, match="does not match"):
        release.verify(path)
    (path.parent / "SHA256SUMS").unlink()
    with pytest.raises(release.ReleaseError, match="no checksum"):
        release.verify(path)
    other = tmp_path / "herdr-kit.tgz"
    other.write_bytes(path.read_bytes())
    with pytest.raises(release.ReleaseError, match="herdr-kit-X.Y.Z.tar.gz"):
        release.verify(other, digest)


def test_unpack_creates_reuses_and_never_overwrites(archive, tmp_path):
    path, _ = archive
    releases = tmp_path / "releases"
    data = path.read_bytes()
    target, reused = release.unpack(data, path.name, releases, "1.0.0")
    assert target == releases / "v1.0.0" and not reused
    assert os.access(target / "bin" / "herdr-kit", os.X_OK) and not (target / "tests").exists()
    assert release.info(target)["tag"] == "v1.0.0"
    (target / "lib" / "__pycache__").mkdir()
    (target / "lib" / "__pycache__" / "x.pyc").write_bytes(b"")
    assert release.unpack(data, path.name, releases, "1.0.0") == (target, True)
    (target / "lib" / "x.py").write_text("X = 2\n")
    with pytest.raises(release.ReleaseError, match="exists and differs.*rm -rf"):
        release.unpack(data, path.name, releases, "1.0.0")
    assert (target / "lib" / "x.py").read_text() == "X = 2\n"
    (target / "lib" / "x.py").write_text("X = 1\n")
    (target / "lib" / "extra.py").write_text("")
    with pytest.raises(release.ReleaseError, match="exists and differs"):
        release.unpack(data, path.name, releases, "1.0.0")
    assert not list(releases.glob(".unpack-*"))


def test_unpacked_release_matches_a_git_worktree_of_the_same_tag(archive, tmp_path):
    path, _ = archive
    wt = tmp_path / "releases" / "v1.0.0"
    sh("git", "worktree", "add", "-q", "--detach", str(wt), "v1.0.0", cwd=tmp_path / "r")
    assert release.unpack(path.read_bytes(), path.name, tmp_path / "releases", "1.0.0") == (wt, True)       # tests/ is extra, fine


def evil(tmp_path, entries, version="1.0.0"):
    path = tmp_path / f"herdr-kit-{version}.tar.gz"
    with tarfile.open(path, "w:gz") as tar:
        for name, kind, data in entries:
            ti = tarfile.TarInfo(name)
            ti.type = kind
            if kind == tarfile.SYMTYPE or kind == tarfile.LNKTYPE:
                ti.linkname = data
                tar.addfile(ti)
            else:
                ti.size = len(data)
                tar.addfile(ti, io.BytesIO(data))
    return path


OK_FILES = [("herdr-kit-1.0.0/VERSION", tarfile.REGTYPE, b"1.0.0\n"),
            ("herdr-kit-1.0.0/bin/herdr-kit", tarfile.REGTYPE, b"#!/bin/sh\n")]


@pytest.mark.parametrize("entry, why", [
    (("herdr-kit-1.0.0/../escape", tarfile.REGTYPE, b"x"), "outside"),
    (("/etc/escape", tarfile.REGTYPE, b"x"), "outside"),
    (("other/x", tarfile.REGTYPE, b"x"), "outside"),
    (("herdr-kit-1.0.0/link", tarfile.SYMTYPE, "/etc/passwd"), "points outside"),
    (("herdr-kit-1.0.0/link", tarfile.SYMTYPE, "../../x"), "points outside"),
    (("herdr-kit-1.0.0/hard", tarfile.LNKTYPE, "herdr-kit-1.0.0/VERSION"), "not a regular file"),
    (("herdr-kit-1.0.0/fifo", tarfile.FIFOTYPE, b""), "not a regular file"),
])
def test_unpack_refuses_unsafe_archives(tmp_path, entry, why):
    path = evil(tmp_path, OK_FILES + [entry])
    with pytest.raises(release.ReleaseError, match=why):
        release.unpack(path.read_bytes(), path.name, tmp_path / "releases", "1.0.0")
    assert not (tmp_path / "releases").exists() and not (tmp_path / "escape").exists()


def test_unpack_refuses_an_archive_that_is_not_the_named_release(tmp_path):
    with pytest.raises(release.ReleaseError, match="does not say 1.0.0"):
        unpack_file(evil(tmp_path, [OK_FILES[1], ("herdr-kit-1.0.0/VERSION", tarfile.REGTYPE, b"2.0.0\n")]), tmp_path)
    with pytest.raises(release.ReleaseError, match="no bin/herdr-kit"):
        unpack_file(evil(tmp_path, OK_FILES[:1]), tmp_path)
    bad = tmp_path / "herdr-kit-1.0.0.tar.gz"
    bad.write_bytes(b"not gzip")
    with pytest.raises(release.ReleaseError, match="not a readable"):
        unpack_file(bad, tmp_path)


def unpack_file(path, tmp_path):
    return release.unpack(path.read_bytes(), path.name, tmp_path / "releases", "1.0.0")


# --- retention ------------------------------------------------------------------------------------

def test_prunable_keeps_the_last_two_and_the_releases_in_use(tmp_path):
    for v in ("v0.8.3", "v0.8.10", "v0.8.9", "v0.7.0", "v0.8.4"):
        (tmp_path / v).mkdir()
    (tmp_path / "current").symlink_to("v0.7.0")
    (tmp_path / ".unpack-v9.9.9-1").mkdir()
    got = release.prunable(tmp_path, protect=(tmp_path / "current", None))
    assert [p.name for p in got] == ["v0.8.4", "v0.8.3"]      # newest two (0.8.10, 0.8.9) and current (0.7.0) stay
    assert release.removal(tmp_path / "v0.8.4") == f"rm -rf {tmp_path / 'v0.8.4'}"
    (tmp_path / "v0.8.4" / ".git").write_text("gitdir: x\n")
    assert release.removal(tmp_path / "v0.8.4", "/src") == f"git -C /src worktree remove {tmp_path / 'v0.8.4'}"


# --- hk compact install --release-file ------------------------------------------------------------

@pytest.fixture
def env_install(home, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(home / ".local" / "share"))
    monkeypatch.setenv("XDG_STATE_HOME", str(home / ".local" / "state"))
    return home


def compact_log(home):
    path = compact.log_path()
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def test_install_release_file_checks_unpacks_and_switches(env_install, tmp_path, capsys):
    home = env_install
    sha = stub_repo(tmp_path / "r")
    path, digest = release.build("v1.0.0", tmp_path / "dist", tmp_path / "r")
    compact.install_release_file(str(path))
    target = compact.releases_dir() / "v1.0.0"
    assert (home / "release-calls").read_text().splitlines() == ["compact status", "compact install"]
    assert (compact.releases_dir() / "current").resolve() == target.resolve()
    entry = compact_log(home)[-1]
    assert entry["action"] == "service_installed"
    assert f"release v1.0.0 {sha} sha256:{digest} from herdr-kit-1.0.0.tar.gz -> {target}" == entry["reason"]
    assert "unpacked to" in capsys.readouterr().out
    compact.install_release_file(str(path), digest)                 # again: same folder reused
    assert "already at" in capsys.readouterr().out


def test_install_release_file_unpacks_the_bytes_it_checked(env_install, tmp_path, monkeypatch):
    """The archive is read once; replacing the file after the checksum passed cannot change what is unpacked."""
    stub_repo(tmp_path / "good")
    path, digest = release.build("v1.0.0", tmp_path / "dist", tmp_path / "good")
    stub_repo(tmp_path / "evil", extra={"lib/x.py": "X = 'swapped'\n"})
    swapped, _ = release.build("v1.0.0", tmp_path / "dist-evil", tmp_path / "evil")
    reads, real_read, real_verify = [], release.read_archive, release.verify

    def read_archive(p):
        reads.append(Path(p))
        return real_read(p)

    def verify_then_swap(p, expected=None, **kw):
        result = real_verify(p, expected, **kw)
        shutil.copy(swapped, path)                                  # an attacker replaces the file right after
        return result
    monkeypatch.setattr(release, "read_archive", read_archive)
    monkeypatch.setattr(release, "verify", verify_then_swap)
    compact.install_release_file(str(path), digest)
    assert reads == [path]                                          # one read of the archive, no second open
    assert (compact.releases_dir() / "v1.0.0" / "lib" / "x.py").read_text() == "X = 1\n"
    assert hashlib.sha256(path.read_bytes()).hexdigest() != digest   # the file on disk did change


def test_install_release_file_says_checksum_is_not_a_signature(env_install, tmp_path, capsys):
    stub_repo(tmp_path / "r")
    path, _ = release.build("v1.0.0", tmp_path / "dist", tmp_path / "r")
    compact.install_release_file(str(path))
    assert "checksum OK, not signed" in capsys.readouterr().out


def test_install_release_file_refuses_before_touching_anything(env_install, tmp_path):
    home = env_install
    stub_repo(tmp_path / "r")
    path, _ = release.build("v1.0.0", tmp_path / "dist", tmp_path / "r")
    with pytest.raises(SystemExit, match="does not match"):
        compact.install_release_file(str(path), "0" * 64)
    (path.parent / "SHA256SUMS").unlink()
    with pytest.raises(SystemExit, match="no checksum"):
        compact.install_release_file(str(path))
    assert not compact.releases_dir().exists() and not (home / "release-calls").exists()


def test_install_release_file_refuses_a_different_release_under_the_same_version(env_install, tmp_path):
    home = env_install
    stub_repo(tmp_path / "a")
    first, _ = release.build("v1.0.0", tmp_path / "dist-a", tmp_path / "a")
    stub_repo(tmp_path / "b", extra={"lib/y.py": "Y = 1\n"})
    second, _ = release.build("v1.0.0", tmp_path / "dist-b", tmp_path / "b")
    compact.install_release_file(str(first))
    (home / "release-calls").unlink()
    with pytest.raises(SystemExit, match="exists and differs"):
        compact.install_release_file(str(second))
    assert not (home / "release-calls").exists()
    assert not (compact.releases_dir() / "v1.0.0" / "lib" / "y.py").exists()


def test_install_release_file_gate_refuses_a_release_that_rejects_the_config(env_install, tmp_path):
    home = env_install
    stub_repo(tmp_path / "r", status='[ "$*" = "compact status" ] && { echo "config error: x" >&2; exit 1; }; exit 0')
    path, _ = release.build("v1.0.0", tmp_path / "dist", tmp_path / "r")
    with pytest.raises(SystemExit, match="does not accept the config"):
        compact.install_release_file(str(path))
    assert (home / "release-calls").read_text().split() == ["compact", "status"]
    assert not (compact.releases_dir() / "current").exists()


def test_switch_names_old_releases_but_removes_none(env_install, tmp_path, capsys):
    for v in ("0.9.0", "0.9.1"):
        stub_repo(tmp_path / v, version=v)
        p, _ = release.build(f"v{v}", tmp_path / "dist", tmp_path / v)
        compact.install_release_file(str(p))
    stub_repo(tmp_path / "1.0.0")
    p, _ = release.build("v1.0.0", tmp_path / "dist", tmp_path / "1.0.0")
    capsys.readouterr()
    compact.install_release_file(str(p))
    out = capsys.readouterr().out
    old = compact.releases_dir() / "v0.9.0"
    assert f"rm -rf {old}" in out and "v0.9.1" not in out.split("rollback")[1]
    assert old.exists()


def test_cli_install_flags_are_exclusive(env_install):
    with pytest.raises(SystemExit, match="not both"):
        cli.main(["compact", "install", "--release", "v1.0.0", "--release-file", "x.tar.gz"])
    with pytest.raises(SystemExit, match="--sha256 goes with --release-file"):
        cli.main(["compact", "install", "--sha256", "0" * 64])


def test_git_release_path_points_to_release_file_without_git(env_install, monkeypatch):
    monkeypatch.setattr(compact.shutil, "which", lambda name: None)
    with pytest.raises(SystemExit, match="git not found; use --release-file"):
        compact.install_release("v1.0.0")


# --- install.sh -----------------------------------------------------------------------------------

def test_install_sh_in_place_needs_no_git(tmp_path):
    """An unpacked release installs in place with no git on PATH; the launcher it links is the release's."""
    src = tmp_path / "herdr-kit-1.0.0"
    (src / "bin").mkdir(parents=True)
    shutil.copy(ROOT / "install.sh", src / "install.sh")
    (src / "VERSION").write_text("1.0.0\n")
    (src / "bin" / "herdr-kit").write_text('#!/bin/sh\necho "init $*" >> "$HOME/calls"\n')
    (src / "bin" / "herdr-kit").chmod(0o755)
    tools = tmp_path / "tools"
    tools.mkdir()
    for t in ("sh", "uname", "dirname", "cat", "ln", "mkdir", "rm", "head", "sed"):
        (tools / t).symlink_to(shutil.which(t))
    (tools / "python3").symlink_to(sys.executable)
    (tools / "herdr").write_text("#!/bin/sh\necho herdr 0.9.3\n")
    (tools / "herdr").chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    r = subprocess.run([str(tools / "sh"), str(src / "install.sh"), "--in-place", "--yes"], capture_output=True,
                       text=True, timeout=60, env={"PATH": str(tools), "HOME": str(home), **library_env()})
    assert r.returncode == 0, r.stdout + r.stderr
    assert "git" not in r.stdout.split("herdr-kit installer")[1].split("python")[0]
    assert f"using herdr-kit 1.0.0 in {src}" in r.stdout
    assert (home / ".local" / "bin" / "herdr-kit").resolve() == (src / "bin" / "herdr-kit").resolve()
    assert (home / "calls").read_text() == "init init --yes\n"


def test_install_sh_documents_its_source_parameters():
    r = subprocess.run(["sh", str(ROOT / "install.sh"), "--help"], capture_output=True, text=True, timeout=30)
    assert "HERDR_KIT_SOURCE" in r.stdout and "--in-place" in r.stdout and "set -eu" not in r.stdout


def test_install_sh_clones_from_herdr_kit_source_and_names_it(tmp_path):
    """HERDR_KIT_SOURCE replaces the default repository, and the success line says where the code came from."""
    src = tmp_path / "mirror"
    stub_repo(src, extra={"install.sh": (ROOT / "install.sh").read_text()})
    tools = tmp_path / "tools"
    tools.mkdir()
    for t in ("sh", "uname", "dirname", "cat", "ln", "mkdir", "rm", "head", "sed", "git", "grep", "touch", "printf"):
        if shutil.which(t):
            (tools / t).symlink_to(shutil.which(t))
    (tools / "python3").symlink_to(sys.executable)
    (tools / "herdr").write_text("#!/bin/sh\necho herdr 0.9.3\n")
    (tools / "herdr").chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    inst = tmp_path / "inst"
    r = subprocess.run([str(tools / "sh"), str(src / "install.sh"), "--yes"], capture_output=True, text=True, timeout=60,
                       env={"PATH": str(tools), "HOME": str(home), "HERDR_KIT_SOURCE": str(src),
                            "HERDR_KIT_DIR": str(inst), "GIT_CONFIG_NOSYSTEM": "1", **library_env()})
    assert r.returncode == 0, r.stdout + r.stderr
    assert f"herdr-kit 1.0.0 in {inst} (source: {src})" in r.stdout
    assert (inst / ".managed").exists() and (home / "release-calls").read_text() == "init --yes\n"


# --- signatures -----------------------------------------------------------------------------------

FAKE_COSIGN = """#!{python}
import json, os, sys
from pathlib import Path
home = Path(os.environ["HOME"])
(home / "cosign-call.json").write_text(json.dumps({{"argv": sys.argv[1:], "blob": Path(sys.argv[-1]).read_text(),
                                                    "cwd": os.getcwd()}}))
code = int(os.environ.get("FAKE_COSIGN_EXIT", "0"))
if code:
    print(os.environ.get("FAKE_COSIGN_ERROR",
                         "Error: none of the expected identities matched what was in the certificate"), file=sys.stderr)
sys.exit(code)
"""
# What a mise shim prints when the directory it runs in has a config that is not trusted (cosign itself never starts).
MISE_ERROR = """mise ERROR error parsing config file: ~/work/.mise.toml
mise ERROR Config files in ~/work/.mise.toml are not trusted.
Trust them with `mise trust`. See https://mise.jdx.dev/cli/trust.html for more information."""
# cosign 2.x verify-blob on a bundle whose signature does not match the blob (3.x wording: see the verdict test).
COSIGN_BAD_BUNDLE = """Error: error verifying bundle: verifying signature: invalid signature when validating ASN.1 encoded signature
main.go:74: error during command execution: error verifying bundle: verifying signature: invalid signature when \
validating ASN.1 encoded signature"""
REPO = "example/herdr-kit"
IDENTITY = "https://github.com/example/herdr-kit/.github/workflows/release.yml@refs/tags/v1.0.0"


@pytest.fixture
def signed(env_install, tmp_path, monkeypatch, write_config):
    """A built v1.0.0 with a bundle next to it, a fake cosign first on PATH and [release] repository set."""
    stub_repo(tmp_path / "r")
    path, digest = release.build("v1.0.0", tmp_path / "dist", tmp_path / "r")
    (path.parent / release.BUNDLE).write_text('{"mediaType": "application/vnd.dev.sigstore.bundle.v0.3+json"}\n')
    fake = tmp_path / "fakebin"
    fake.mkdir()
    (fake / "cosign").write_text(FAKE_COSIGN.format(python=sys.executable))
    (fake / "cosign").chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.delenv("FAKE_COSIGN_EXIT", raising=False)
    monkeypatch.delenv("FAKE_COSIGN_ERROR", raising=False)

    def policy(require=False, repository=REPO):
        write_config(f'[release]\nrepository = "{repository}"\nrequire_signature = {"true" if require else "false"}\n')
    policy()
    return path, digest, policy


def cosign_call(home):
    p = home / "cosign-call.json"
    return json.loads(p.read_text()) if p.exists() else None


def no_cosign(monkeypatch, tmp_path):
    """PATH with neither cosign nor git (the install path needs neither)."""
    empty = tmp_path / "empty-bin"
    empty.mkdir(exist_ok=True)
    monkeypatch.setenv("PATH", str(empty))


def test_identity_regexp_is_anchored_on_the_workflow_of_the_repository_at_the_tag():
    import re
    rx = re.compile(release.identity_regexp(REPO, "v1.0.0"))
    assert rx.fullmatch(IDENTITY)
    for other in (IDENTITY.replace("example/", "evil/"), IDENTITY.replace("release.yml", "ci.yml"),
                  IDENTITY.replace("v1.0.0", "v1.0.1"), IDENTITY.replace("refs/tags", "refs/heads"),
                  IDENTITY + "x", "x" + IDENTITY, IDENTITY.replace("release.yml", "releaseXyml"),
                  IDENTITY.replace("github.com", "githubXcom")):
        assert not rx.search(other), other
    argv = release.cosign_argv("cosign", "b.json", "SUMS", REPO, "v1.0.0")
    assert argv[:2] == ["cosign", "verify-blob"] and argv[-1] == "SUMS"
    pairs = dict(zip(argv[2:-1:2], argv[3:-1:2], strict=True))
    assert pairs == {"--bundle": "b.json", "--certificate-oidc-issuer": "https://token.actions.githubusercontent.com",
                     "--certificate-identity-regexp": rx.pattern,
                     "--certificate-github-workflow-repository": REPO,
                     "--certificate-github-workflow-ref": "refs/tags/v1.0.0",
                     "--certificate-github-workflow-trigger": "push"}


def test_signed_release_installs_and_cosign_checks_the_identity_from_config(signed, capsys):
    path, digest, _ = signed
    compact.install_release_file(str(path))
    call = cosign_call(compact.config_mod.home())
    assert call["argv"] == release.cosign_argv("cosign", path.parent / release.BUNDLE, call["argv"][-1], REPO,
                                               "v1.0.0")[1:]
    assert call["argv"][-1] != str(path.parent / "SHA256SUMS")          # a private copy is checked ...
    assert call["blob"] == (path.parent / "SHA256SUMS").read_text()    # ... holding the same bytes
    out = capsys.readouterr().out
    assert f"checksum OK, signature OK (release workflow of {REPO} at v1.0.0)" in out
    assert (compact.releases_dir() / "v1.0.0" / "bin" / "herdr-kit").exists()


def test_identity_follows_the_configured_repository(signed):
    path, _, policy = signed
    policy(repository="someone-else/fork.kit")
    compact.install_release_file(str(path))
    argv = cosign_call(compact.config_mod.home())["argv"]
    assert argv[argv.index("--certificate-identity-regexp") + 1] == (
        r"^https://github\.com/someone\-else/fork\.kit/\.github/workflows/release\.yml@refs/tags/v1\.0\.0$")
    assert argv[argv.index("--certificate-github-workflow-repository") + 1] == "someone-else/fork.kit"


@pytest.mark.parametrize("require", [False, True])
def test_a_bad_signature_always_refuses(signed, monkeypatch, require):
    path, _, policy = signed
    policy(require=require)
    monkeypatch.setenv("FAKE_COSIGN_EXIT", "1")
    with pytest.raises(SystemExit, match="does not verify for the release workflow of example/herdr-kit at v1.0.0: "
                                         "Error: none of the expected identities"):
        compact.install_release_file(str(path))
    assert not compact.releases_dir().exists()


def test_cosign_runs_in_the_private_directory_not_the_callers(signed, monkeypatch, tmp_path):
    """A tool-manager shim reads the config of the directory it runs in; cosign never runs in the caller's. Relative
    paths given by the caller still reach cosign as absolute ones."""
    path, _, _ = signed
    monkeypatch.chdir(path.parent)
    compact.install_release_file(path.name)
    call = cosign_call(compact.config_mod.home())
    assert Path(call["cwd"]).resolve() != path.parent.resolve()
    assert Path(call["cwd"]).resolve() == Path(call["argv"][-1]).parent.resolve()
    bundle = call["argv"][call["argv"].index("--bundle") + 1]
    assert Path(bundle).is_absolute() and Path(bundle).resolve() == (path.parent / release.BUNDLE).resolve()


@pytest.mark.parametrize("require", [False, True])
def test_a_cosign_that_does_not_run_refuses_and_says_so(signed, monkeypatch, require):
    """A cosign on PATH that fails before verifying (here a mise shim refusing an untrusted config) is not a bad
    signature, but with a bundle present it stops the install whatever require_signature says."""
    path, _, policy = signed
    policy(require=require)
    monkeypatch.setenv("FAKE_COSIGN_EXIT", "1")
    monkeypatch.setenv("FAKE_COSIGN_ERROR", MISE_ERROR)
    with pytest.raises(SystemExit) as e:
        compact.install_release_file(str(path))
    msg = str(e.value)
    assert "cosign did not run (mise ERROR error parsing config file: ~/work/.mise.toml); not installing" in msg
    assert "does not verify" not in msg
    assert not compact.releases_dir().exists()


def test_a_cosign_that_cannot_start_refuses(signed, monkeypatch, tmp_path):
    path, _, _ = signed
    broken = tmp_path / "broken-bin"
    broken.mkdir()
    (broken / "cosign").write_text("#!/nonexistent/interpreter\n")
    (broken / "cosign").chmod(0o755)
    monkeypatch.setenv("PATH", str(broken))
    with pytest.raises(SystemExit, match="cosign did not run \\(.*\\); not installing"):
        compact.install_release_file(str(path))
    assert not compact.releases_dir().exists()


def test_cosign_verification_wording_is_a_bad_signature(signed, monkeypatch):
    path, _, _ = signed
    monkeypatch.setenv("FAKE_COSIGN_EXIT", "1")
    monkeypatch.setenv("FAKE_COSIGN_ERROR", COSIGN_BAD_BUNDLE)
    with pytest.raises(SystemExit, match="the signature of SHA256SUMS does not verify .*: Error: error verifying bundle"):
        compact.install_release_file(str(path))
    assert not compact.releases_dir().exists()


@pytest.mark.parametrize("text, verdict", [
    ("Error: none of the expected identities matched what was in the certificate, got subjects [x]", True),
    (COSIGN_BAD_BUNDLE, True),
    ("Error: expected oidc issuer not met in certificate, expected a, got b", True),
    # cosign v3.1.3, verbatim: an identity that does not match, and a signature that does not match the blob.
    ('Error: failed to verify certificate identity: no matching CertificateIdentity found, last error: expected SAN '
     'value to match regex "^https://example.com/x$", got '
     '"https://github.com/example-org/herdr-kit/.github/workflows/release.yml@refs/tags/v0.9.8"', True),
    ("Error: failed to verify signature: could not verify message: invalid signature when validating ASN.1 encoded "
     "signature", True),
    (MISE_ERROR, False),
    ("Error: getting TUF root: network is unreachable", False),
    ("", False),
])
def test_verification_failed_tells_a_bad_signature_from_a_broken_cosign(text, verdict):
    assert release.verification_failed(text) is verdict


def test_the_archive_is_compared_with_the_signed_checksums(signed, monkeypatch):
    """What cosign verified is what the archive is compared with: a signed SHA256SUMS that does not list the archive,
    or lists another hash, refuses it even when --sha256 matches."""
    path, digest, _ = signed
    (path.parent / "SHA256SUMS").write_text(f"{'0' * 64}  {path.name}\n")
    with pytest.raises(SystemExit, match="does not match 0{64} from the signed SHA256SUMS"):
        compact.install_release_file(str(path), digest)
    (path.parent / "SHA256SUMS").write_text(f"{digest}  herdr-kit-9.9.9.tar.gz\n")
    with pytest.raises(SystemExit, match="not listed in the signed SHA256SUMS"):
        compact.install_release_file(str(path))
    assert not compact.releases_dir().exists()


def test_missing_bundle_follows_require_signature(signed, capsys):
    path, _, policy = signed
    (path.parent / release.BUNDLE).unlink()
    compact.install_release_file(str(path))
    assert "checksum OK, not signed (no bundle)" in capsys.readouterr().out
    assert cosign_call(compact.config_mod.home()) is None
    shutil.rmtree(compact.releases_dir())
    policy(require=True)
    with pytest.raises(SystemExit, match="not signed: no SHA256SUMS.sigstore.json next to herdr-kit-1.0.0.tar.gz"):
        compact.install_release_file(str(path))
    assert not compact.releases_dir().exists()


def test_missing_cosign_follows_require_signature(signed, monkeypatch, tmp_path, capsys):
    path, _, policy = signed
    no_cosign(monkeypatch, tmp_path)
    compact.install_release_file(str(path))
    assert "checksum OK, signature not checked (cosign not installed)" in capsys.readouterr().out
    shutil.rmtree(compact.releases_dir())
    policy(require=True)
    with pytest.raises(SystemExit, match="cosign not found, and \\[release\\] require_signature = true"):
        compact.install_release_file(str(path))
    assert not compact.releases_dir().exists()


def test_bundle_option_names_the_bundle(signed, tmp_path):
    path, _, _ = signed
    elsewhere = tmp_path / "sig dir; $(touch pwned)"                  # passed as one argv item, never to a shell
    elsewhere.mkdir()
    moved = elsewhere / "b.sigstore.json"
    (path.parent / release.BUNDLE).rename(moved)
    compact.install_release_file(str(path), bundle=str(moved))
    argv = cosign_call(compact.config_mod.home())["argv"]
    assert argv[argv.index("--bundle") + 1] == str(moved)
    assert not list(tmp_path.rglob("pwned"))
    with pytest.raises(SystemExit, match="--bundle .*nope.json: no such file"):
        compact.install_release_file(str(path), bundle=str(tmp_path / "nope.json"))


def test_no_repository_means_unchecked_or_refused(signed, monkeypatch, capsys):
    path, _, policy = signed
    policy(repository="")
    monkeypatch.setattr(release, "default_repository", lambda root: "")
    compact.install_release_file(str(path))
    assert "signature not checked (no repository" in capsys.readouterr().out
    shutil.rmtree(compact.releases_dir())
    policy(require=True, repository="")
    with pytest.raises(SystemExit, match='set \\[release\\] repository = "owner/name"'):
        compact.install_release_file(str(path))


def test_default_repository_comes_from_the_running_release_then_its_remote(tmp_path):
    unpacked = tmp_path / "v1.0.0"
    unpacked.mkdir()
    (unpacked / "RELEASE").write_text('tag = "v1.0.0"\ncommit = "abc"\nrepository = "example/herdr-kit"\n')
    assert release.default_repository(unpacked) == REPO
    clone = tmp_path / "clone"
    clone.mkdir()
    init(clone)
    assert release.default_repository(clone) == ""
    for url, want in (("git@github.com:example/herdr-kit.git", REPO), ("https://github.com/example/herdr-kit", REPO),
                      ("https://github.com/example/herdr-kit.git/", REPO), ("https://gitlab.com/example/x.git", ""),
                      ("https://notgithub.com/example/herdr-kit", "")):
        sh("git", "remote", "remove", "origin", cwd=clone) if sh("git", "remote", cwd=clone) else None
        sh("git", "remote", "add", "origin", url, cwd=clone)
        assert release.default_repository(clone) == want, url
    assert release.default_repository(tmp_path / "missing") == ""


def test_build_records_the_repository_of_its_origin(tmp_path):
    stub_repo(tmp_path / "r")
    sh("git", "remote", "add", "origin", "https://github.com/example/herdr-kit.git", cwd=tmp_path / "r")
    path, _ = release.build("v1.0.0", tmp_path / "dist", tmp_path / "r")
    with tarfile.open(path, "r:gz") as tar:
        marker = tar.extractfile("herdr-kit-1.0.0/RELEASE").read().decode()
    assert marker.endswith('repository = "example/herdr-kit"\n')


@pytest.mark.parametrize("text, error", [
    ('[release]\nrepository = "not a repo"\n', "release.repository = 'not a repo': use a GitHub owner/name"),
    ('[release]\nrequire_signature = "yes"\n', "release.require_signature = 'yes': use true or false"),
    ('[release]\nkey = "x"\n', "[release]: unknown key(s) key"),
    ('release = 1\n', "[release]"),
])
def test_release_config_is_validated(home, write_config, text, error):
    from herdr_kit import config
    write_config(text)
    with pytest.raises(config.ConfigError) as e:
        config.load(check_paths=False)
    assert error in str(e.value)


def test_release_config_defaults(home):
    from herdr_kit import config
    assert config.load(check_paths=False).release == {"repository": "", "require_signature": False}


def test_cli_bundle_goes_with_release_file(env_install):
    with pytest.raises(SystemExit, match="--bundle goes with --release-file"):
        cli.main(["compact", "install", "--bundle", "x.json"])


# --- release workflow (lint level; stdlib has no YAML parser) -------------------------------------

WORKFLOW = ROOT / ".github" / "workflows" / "release.yml"


def test_release_workflow_runs_on_version_tags_only():
    text = WORKFLOW.read_text()
    on = text.split("\non:\n", 1)[1].split("\n\n", 1)[0]
    assert on.split() == ["push:", "tags:", '["v*.*.*"]']
    assert "pull_request" not in text and "workflow_dispatch" not in text and "branches" not in on


def workflow_jobs():
    """{job name: its text} from the jobs: section (jobs are the two-space-indented keys under it)."""
    import re
    body = WORKFLOW.read_text().split("\njobs:\n", 1)[1]
    parts = re.split(r"^  ([\w-]+):\n", body, flags=re.M)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def without_comments(text):
    """Workflow text without its comment lines, so a word in a comment is not taken for a command. A `#` later in
    a line stays: in a string it is no comment, and cutting there would hide what follows."""
    return "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))


def job_permissions(job):
    block = job.split("\n    permissions:\n", 1)[1]
    lines = []
    for line in block.splitlines():
        if not line.startswith("      "):
            break
        lines.append(line.split("#")[0].strip())
    return sorted(x for x in lines if x)


def test_release_workflow_permissions_are_minimal():
    text = WORKFLOW.read_text()
    assert "\npermissions: {}\n" in text                                 # nothing by default
    jobs = workflow_jobs()
    assert set(jobs) == {"test", "release"}
    assert job_permissions(jobs["test"]) == ["contents: read"]
    assert job_permissions(jobs["release"]) == ["attestations: write", "contents: write", "id-token: write"]
    assert text.count("permissions:") == 3 and "write-all" not in text and "pull-requests" not in text


HASHED_INSTALL = "pip install --require-hashes -r .github/ci-requirements.txt"


def installs_from_the_hashed_file(job):
    """The job text installs its test tools from the hashed requirements file and runs no bare `pip install pytest`."""
    return HASHED_INSTALL in job and not re.search(r"pip install (?!--require-hashes)", job)


def test_release_workflow_runs_third_party_test_code_apart_from_signing():
    """pytest and its plugins come from a package index; they run in a read-only job, never in the job that holds
    the signing and write permissions, so they cannot change dist/ before it is signed."""
    jobs = {name: without_comments(text) for name, text in workflow_jobs().items()}
    assert installs_from_the_hashed_file(jobs["test"]) and "python -m pytest" in jobs["test"]
    # control: the bare install it replaced is refused
    assert not installs_from_the_hashed_file(jobs["test"].replace(HASHED_INSTALL, "pip install pytest"))
    assert "needs: test" in jobs["release"]
    for word in ("pip ", "pytest", "uv ", "pipx", "npm ", "requirements"):
        assert word not in jobs["release"], word
    assert 'bin/herdr-kit release build "$TAG" --out dist' in jobs["release"]
    for job in jobs.values():
        assert job.count("persist-credentials: false") == job.count("actions/checkout@")


def test_without_comments_drops_comments_and_keeps_every_command():
    text = ("      # no pip here\n"
            "      - uses: owner/tool@abc # v1.0.0\n"
            "        env:\n"
            "          PIP_INDEX_URL: x  # mirror\n"
            "        run: pip install x # pinned\n"
            "          echo a#b")
    out = without_comments(text + '\n        run: echo "build #1"; pip install evil')
    assert "no pip here" not in out
    assert "uses: owner/tool@abc" in out and "PIP_INDEX_URL: x" in out and "run: pip install x" in out
    assert "echo a#b" in out and 'echo "build #1"; pip install evil' in out


def test_release_workflow_never_replaces_published_files():
    release_job = workflow_jobs()["release"]
    assert "--clobber" not in release_job
    check = release_job.index("An existing release of this tag must hold the same bytes")
    assert check < release_job.index("cosign sign-blob")
    assert "cmp " in release_job and "gh release download" in release_job


def test_release_workflow_pins_every_action_to_a_commit():
    import re
    uses = re.findall(r"^\s*-?\s*uses:\s*(\S+)(.*)$", WORKFLOW.read_text(), re.M)
    assert {u.split("@")[0] for u, _ in uses} == {"actions/checkout", "actions/setup-python",
                                                  "sigstore/cosign-installer", "actions/attest-build-provenance"}
    for ref, comment in uses:
        assert re.fullmatch(r"[\w.-]+/[\w.-]+@[0-9a-f]{40}", ref), ref
        assert re.fullmatch(r"\s+# v\d+\.\d+\.\d+", comment), (ref, comment)


def test_release_workflow_signs_keyless_checks_main_and_publishes_the_bundle():
    text = WORKFLOW.read_text()
    assert "cosign sign-blob --yes --bundle dist/SHA256SUMS.sigstore.json dist/SHA256SUMS" in text
    assert "--key" not in text and "COSIGN_PRIVATE_KEY" not in text and "secrets." not in text
    assert "merge-base --is-ancestor" in text and "origin/main" in text
    assert 'release build "$TAG" --out dist' in text
    assert "subject-path: dist/herdr-kit-*.tar.gz" in text
    assert "dist/SHA256SUMS dist/SHA256SUMS.sigstore.json" in text and "gh release create" in text
    for job in workflow_jobs().values():                                # the tag reaches scripts through env only
        assert "${{ github" not in job.split("steps:", 1)[1].replace("GH_TOKEN: ${{ github.token }}", "")
    assert release.ISSUER in text and release.WORKFLOW == ".github/workflows/release.yml"


@pytest.mark.parametrize("action", ["install", "uninstall", "halt", "resume", "run", "release"])
def test_dry_run_is_refused_for_every_compact_action_but_once(home, monkeypatch, action):
    """`--dry-run` belongs to `once`; the other actions used to ignore it and act for real."""
    from herdr_kit import compact
    for name in ("install", "install_release", "install_release_file", "uninstall", "halt", "run_loop", "hold"):
        monkeypatch.setattr(compact, name, lambda *a, **k: pytest.fail("acted despite --dry-run"))
    argv = ["compact", action, "--dry-run"] + (["--release", "v1.0.0"] if action == "install" else [])
    with pytest.raises(SystemExit) as e:
        cli.main(argv)
    assert "--dry-run" in str(e.value) and "once" in str(e.value)
