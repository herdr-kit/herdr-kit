# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""scripts/check-identity.sh: every address that goes into the public history (author, committer, Signed-off-by and
Co-authored-by trailers, the tagger of a tag) is a GitHub noreply address."""

import os
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check-identity.sh"
HOOK = ROOT / "scripts" / "githooks" / "pre-push"

OK = "627097+someone@users.noreply.github.com"
OK_OLD = "someone@users.noreply.github.com"
OK_BOT = "49699333+dependabot[bot]@users.noreply.github.com"
OK_WEB = "noreply@github.com"
BAD = "someone@example.org"
ZERO = "0" * 40


def run(cmd, cwd, env=None, stdin=None, check=True):
    full = {**os.environ, "GIT_CONFIG_GLOBAL": "/dev/null", "GIT_CONFIG_NOSYSTEM": "1", "GIT_TERMINAL_PROMPT": "0"}
    full.update(env or {})
    p = subprocess.run(cmd, cwd=cwd, env=full, input=stdin, capture_output=True, text=True)
    if check and p.returncode:
        raise AssertionError(f"{cmd}: {p.stderr}")
    return p


class Repo:
    def __init__(self, path):
        self.path = path
        run(["git", "init", "-q", "-b", "main"], path)
        run(["git", "config", "commit.gpgsign", "false"], path)
        run(["git", "config", "tag.gpgsign", "false"], path)

    def commit(self, message="work", author=OK, committer=None):
        committer = committer or author
        env = {"GIT_AUTHOR_NAME": "A", "GIT_AUTHOR_EMAIL": author, "GIT_COMMITTER_NAME": "C", "GIT_COMMITTER_EMAIL": committer}
        run(["git", "commit", "-q", "--allow-empty", "-m", message], self.path, env)
        return run(["git", "rev-parse", "HEAD"], self.path).stdout.strip()

    def tag(self, name, tagger=OK, annotated=True):
        env = {"GIT_COMMITTER_NAME": "T", "GIT_COMMITTER_EMAIL": tagger}
        cmd = ["git", "tag", "-a", "-m", "release", name] if annotated else ["git", "tag", name]
        run(cmd, self.path, env)

    def check(self, *args, stdin=None):
        return run(["sh", str(SCRIPT), *args], self.path, stdin=stdin, check=False)


@pytest.fixture
def repo(tmp_path):
    return Repo(tmp_path)


@pytest.mark.parametrize("email", [OK, OK_OLD, OK_BOT, OK_WEB])
def test_noreply_addresses_pass(repo, email):
    repo.commit(author=email, committer=email)
    p = repo.check("range", "HEAD")
    assert p.returncode == 0, p.stderr


def test_foreign_author_fails_and_names_commit_and_address(repo):
    sha = repo.commit(author=BAD, committer=OK)
    p = repo.check("range", "HEAD")
    assert p.returncode == 1
    assert sha[:12] in p.stderr and BAD in p.stderr and "author" in p.stderr


def test_foreign_committer_fails(repo):
    repo.commit(author=OK, committer=BAD)
    p = repo.check("range", "HEAD")
    assert p.returncode == 1
    assert "committer" in p.stderr and BAD in p.stderr


@pytest.mark.parametrize("trailer", ["Signed-off-by", "Co-authored-by", "signed-off-by"])
def test_foreign_trailer_fails(repo, trailer):
    repo.commit(message=f"work\n\n{trailer}: Someone <{BAD}>")
    p = repo.check("range", "HEAD")
    assert p.returncode == 1
    assert BAD in p.stderr and trailer.lower() in p.stderr.lower()


def test_noreply_trailers_pass(repo):
    repo.commit(message=f"work\n\nSigned-off-by: Someone <{OK}>\nCo-authored-by: Bot <{OK_BOT}>")
    assert repo.check("range", "HEAD").returncode == 0


def test_address_in_the_message_body_is_not_a_trailer(repo):
    repo.commit(message=f"work\n\nthe old address was {BAD} and that is all")
    assert repo.check("range", "HEAD").returncode == 0


def test_a_trailer_without_an_address_is_not_checked(repo):
    repo.commit(message="work\n\nSigned-off-by: Someone")
    assert repo.check("range", "HEAD").returncode == 0


def test_a_lookalike_domain_fails(repo):
    repo.commit(author="x@users.noreply.github.com.example.org", committer=OK)
    assert repo.check("range", "HEAD").returncode == 1


def test_range_checks_only_the_commits_in_it(repo):
    repo.commit(author=BAD)
    base = repo.commit(author=OK)
    repo.commit(author=OK)
    assert repo.check("range", f"{base}..HEAD").returncode == 0
    assert repo.check("range", "HEAD").returncode == 1


def test_every_bad_commit_is_reported(repo):
    a = repo.commit(author=BAD)
    b = repo.commit(committer=BAD)
    p = repo.check("range", "HEAD")
    assert p.returncode == 1
    assert a[:12] in p.stderr and b[:12] in p.stderr


def test_empty_range_passes(repo):
    repo.commit()
    assert repo.check("range", "HEAD..HEAD").returncode == 0


def test_annotated_tag_with_foreign_tagger_fails(repo):
    repo.commit()
    repo.tag("v1", tagger=BAD)
    p = repo.check("tags")
    assert p.returncode == 1
    assert "v1" in p.stderr and BAD in p.stderr and "tagger" in p.stderr


def test_tags_with_noreply_tagger_and_lightweight_tags_pass(repo):
    repo.commit()
    repo.tag("v1", tagger=OK)
    repo.tag("v2", annotated=False)
    assert repo.check("tags").returncode == 0


def test_no_arguments_is_a_usage_error(repo):
    p = repo.check()
    assert p.returncode == 2 and "usage" in p.stderr.lower()


def test_range_without_a_revision_is_a_usage_error(repo):
    assert repo.check("range").returncode == 2


# pre-push: the hook reads "<local ref> <local sha> <remote ref> <remote sha>" lines on stdin.

@pytest.fixture
def remote_repo(repo, tmp_path):
    bare = tmp_path.parent / (tmp_path.name + "-remote.git")
    run(["git", "init", "-q", "--bare", str(bare)], tmp_path)
    run(["git", "remote", "add", "origin", str(bare)], repo.path)
    return repo


def push_line(repo, ref="refs/heads/main", remote_ref=None, remote_sha=ZERO, local=None):
    sha = local or run(["git", "rev-parse", ref], repo.path).stdout.strip()
    return f"{ref} {sha} {remote_ref or ref} {remote_sha}\n"


def test_pre_push_new_branch_with_foreign_author_fails(remote_repo):
    remote_repo.commit(author=BAD)
    p = remote_repo.check("pre-push", "origin", "url", stdin=push_line(remote_repo))
    assert p.returncode == 1 and BAD in p.stderr


def test_pre_push_clean_branch_passes(remote_repo):
    remote_repo.commit()
    assert remote_repo.check("pre-push", "origin", "url", stdin=push_line(remote_repo)).returncode == 0


def test_pre_push_ignores_commits_already_on_the_remote(remote_repo):
    remote_repo.commit(author=BAD)
    run(["git", "push", "-q", "--no-verify", "origin", "main"], remote_repo.path)
    run(["git", "fetch", "-q", "origin"], remote_repo.path)
    remote_repo.commit()
    old = run(["git", "rev-parse", "origin/main"], remote_repo.path).stdout.strip()
    p = remote_repo.check("pre-push", "origin", "url", stdin=push_line(remote_repo, remote_sha=old))
    assert p.returncode == 0, p.stderr


def test_pre_push_delete_passes(remote_repo):
    remote_repo.commit(author=BAD)
    line = f"(delete) {ZERO} refs/heads/old {'1' * 40}\n"
    assert remote_repo.check("pre-push", "origin", "url", stdin=line).returncode == 0


def test_pre_push_tag_with_foreign_tagger_fails(remote_repo):
    remote_repo.commit()
    remote_repo.tag("v1", tagger=BAD)
    p = remote_repo.check("pre-push", "origin", "url", stdin=push_line(remote_repo, ref="refs/tags/v1"))
    assert p.returncode == 1 and "tagger" in p.stderr


def test_pre_push_tag_with_noreply_tagger_passes(remote_repo):
    remote_repo.commit()
    remote_repo.tag("v1", tagger=OK)
    assert remote_repo.check("pre-push", "origin", "url", stdin=push_line(remote_repo, ref="refs/tags/v1")).returncode == 0


def test_the_hook_file_runs_the_check(remote_repo):
    """scripts/githooks/pre-push is what core.hooksPath points at; it finds the script next to itself."""
    remote_repo.commit(author=BAD)
    p = run(["sh", str(HOOK), "origin", "url"], remote_repo.path, stdin=push_line(remote_repo), check=False)
    assert p.returncode == 1 and BAD in p.stderr
