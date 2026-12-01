# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Auto-update against a local bare repo: v0.1.0 -> v0.1.1, skipped with local changes or for dev checkouts."""
import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]


def sh(*args, cwd):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True).stdout.strip()


@pytest.fixture
def repos(home, fake_herdr):
    src = home / "src"
    shutil.copytree(ROOT, src, ignore=shutil.ignore_patterns(".git", "__pycache__", ".pytest_cache", ".ruff_cache", ".managed"))
    git = ["git", "-c", "user.name=t", "-c", "user.email=t@t"]
    sh("git", "init", "-q", "-b", "main", cwd=src)
    (src / "VERSION").write_text("0.1.0\n")
    sh("git", "add", "-A", cwd=src)
    sh(*git, "commit", "-qm", "v0.1.0", cwd=src)
    sh("git", "tag", "v0.1.0", cwd=src)
    bare = home / "bare.git"
    sh("git", "clone", "-q", "--bare", str(src), str(bare), cwd=home)
    install = home / "install"
    sh("git", "clone", "-q", str(bare), str(install), cwd=home)
    sh("git", "checkout", "-q", "v0.1.0", cwd=install)
    (install / ".managed").touch()
    (src / "VERSION").write_text("0.1.1\n")
    sh(*git, "commit", "-qam", "v0.1.1", cwd=src)
    sh("git", "tag", "v0.1.1", cwd=src)
    sh("git", "push", "-q", str(bare), "main", "v0.1.1", cwd=src)
    return install


def hk(install, *args):
    env = {**os.environ}
    return subprocess.run([str(install / "bin" / "herdr-kit"), *args], env=env,
                          capture_output=True, text=True, timeout=60)


def test_check_then_update_and_notice(repos, home):
    assert "update available: 0.1.0 -> v0.1.1" in hk(repos, "update", "--check").stdout
    r = hk(repos, "update")
    assert "updated herdr-kit 0.1.0 -> 0.1.1" in r.stdout, r.stdout + r.stderr
    assert (repos / "VERSION").read_text().strip() == "0.1.1"
    assert "up to date" in hk(repos, "update").stdout
    shell = hk(repos, "shell-init", "zsh").stdout
    assert "herdr-kit updated 0.1.0 -> 0.1.1" in shell
    assert "herdr-kit updated" not in hk(repos, "shell-init", "zsh").stdout   # shown once


def test_auto_update_throttled_and_skips_dirty_tree(repos, home):
    (repos / "templates" / "hq" / "AGENTS.md").write_text("local edit\n")
    assert "local changes" in hk(repos, "update").stdout
    assert (repos / "VERSION").read_text().strip() == "0.1.0"
    sh("git", "checkout", "--", "templates/hq/AGENTS.md", cwd=repos)
    hk(repos, "update", "--auto")   # stamp was touched by the previous run -> throttled
    assert (repos / "VERSION").read_text().strip() == "0.1.0"
    (home / ".cache" / "herdr-kit" / "last-update-check").unlink()
    hk(repos, "update", "--auto")
    assert (repos / "VERSION").read_text().strip() == "0.1.1"


def test_dev_checkout_is_not_auto_updated(repos, home):
    (repos / ".managed").unlink()
    hk(repos, "update", "--auto")
    assert (repos / "VERSION").read_text().strip() == "0.1.0"
    assert "development checkout" in hk(repos, "update").stdout


def test_update_leaves_the_developer_mise_config_out_of_an_install(repos, home):
    # Installs made before the installer left it out carry the repository's developer mise config; with mise
    # active it warns in that folder and asks to be trusted. The next update leaves it out, without local changes.
    assert (repos / ".mise.toml").is_file()
    r = hk(repos, "update")
    assert "updated herdr-kit 0.1.0 -> 0.1.1" in r.stdout, r.stdout + r.stderr
    assert not (repos / ".mise.toml").exists()
    assert sh("git", "status", "--porcelain", "--untracked-files=no", cwd=repos) == ""
    assert "up to date" in hk(repos, "update").stdout


def test_dev_checkout_keeps_its_mise_config(repos, home):
    (repos / ".managed").unlink()
    hk(repos, "update")
    assert (repos / ".mise.toml").is_file()


def test_update_keeps_sparse_patterns_the_user_set(repos, home):
    sh("git", "sparse-checkout", "set", "--no-cone", "/*", "!/docs/", cwd=repos)
    r = hk(repos, "update")
    assert "updated herdr-kit 0.1.0 -> 0.1.1" in r.stdout, r.stdout + r.stderr
    assert sh("git", "sparse-checkout", "list", cwd=repos).split() == ["/*", "!/docs/"]
    assert (repos / ".mise.toml").is_file()
    log = (home / ".cache" / "herdr-kit" / "update.log").read_text()
    assert "own sparse-checkout patterns (/* !/docs/)" in log, log
