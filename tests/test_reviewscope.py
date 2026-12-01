# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT
"""review-gate declaration, scope matcher and `herdr-kit review scope`."""
import json

import pytest

from herdr_kit.reviewscope import ScopeError, glob_match, load_gate, split


def write_gate(project, **gate):
    d = {"schema": 1, "workflow": ".github/workflows/review.yml", **gate}
    (project / ".claude").mkdir(parents=True, exist_ok=True)
    (project / ".claude" / "review-gate.json").write_text(json.dumps(d))


def write_globs(path, globs):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema": 1, "globs": globs}))


def test_double_star_matches_whole_segments():
    assert glob_match("packages/db/drizzle/**", "packages/db/drizzle/0001.sql")
    assert glob_match("packages/db/drizzle/**", "packages/db/drizzle/meta/x.json")
    assert not glob_match("packages/db/drizzle/**", "packages/db/drizzleX/a")


def test_star_stays_in_one_segment():
    assert glob_match("scripts/*.mjs", "scripts/a.mjs")
    assert not glob_match("scripts/*.mjs", "scripts/lib/a.mjs")


def test_literal_glob_matches_only_itself():
    assert glob_match("packages/api/src/lib/jwt.ts", "packages/api/src/lib/jwt.ts")
    assert not glob_match("packages/api/src/lib/jwt.ts", "packages/api/src/lib/jwt.tsx")
    assert not glob_match("a.b", "aXb")


def test_no_declaration_is_no_gate(tmp_path):
    assert load_gate(tmp_path) is None
    assert split(tmp_path, ["a.py"]) == ([], ["a.py"], None)


def test_scope_all_puts_every_file_in_scope(tmp_path):
    write_gate(tmp_path, scope="all", fails_closed=True, repo="example-org/gate-repo")
    assert split(tmp_path, ["cmd/a.go", "README.md"]) == (["cmd/a.go", "README.md"], [], None)


def test_globs_file_splits_and_normalises(tmp_path):
    write_gate(tmp_path, scope={"globs_file": "ci/s.json"}, fails_closed=False, review_check="agentic-review-decide")
    write_globs(tmp_path / "ci/s.json", ["packages/db/drizzle/**", "packages/api/src/lib/jwt.ts"])
    files = ["./packages/api/src/lib/jwt.ts", str(tmp_path / "packages/db/drizzle/1.sql"), "web/a.ts", "/etc/passwd"]
    assert split(tmp_path, files) == (["packages/api/src/lib/jwt.ts", "packages/db/drizzle/1.sql"],
                                      ["web/a.ts", "/etc/passwd"], None)


def test_deleted_in_scope_file_stays_in_scope(tmp_path):
    write_gate(tmp_path, scope={"globs_file": "ci/s.json"}, fails_closed=True)
    write_globs(tmp_path / "ci/s.json", ["packages/db/**"])
    assert split(tmp_path, ["packages/db/gone.sql"]) == (["packages/db/gone.sql"], [], None)


@pytest.mark.parametrize("bad", ['{"schema": 2, "globs": []}', "not json", '{"schema": 1, "globs": ["a/[b]"]}',
                                 '{"schema": 1, "globs": ["a/{b,c}"]}', '{"schema": 1, "globs": ["a?"]}'])
def test_unevaluable_scope_puts_everything_out(tmp_path, bad):
    write_gate(tmp_path, scope={"globs_file": "ci/s.json"}, fails_closed=True)
    (tmp_path / "ci").mkdir()
    (tmp_path / "ci/s.json").write_text(bad)
    inn, out, why = split(tmp_path, ["a.ts"])
    assert (inn, out) == ([], ["a.ts"]) and why


def test_missing_globs_file_puts_everything_out(tmp_path):
    write_gate(tmp_path, scope={"globs_file": "ci/none.json"}, fails_closed=True)
    inn, out, why = split(tmp_path, ["a.ts"])
    assert (inn, out) == ([], ["a.ts"]) and "ci/none.json" in why


def test_malformed_declaration_raises(tmp_path):
    (tmp_path / ".claude").mkdir()
    (tmp_path / ".claude/review-gate.json").write_text('{"schema": 1}')
    with pytest.raises(ScopeError, match="workflow"):
        load_gate(tmp_path)


def test_unknown_key_raises(tmp_path):
    write_gate(tmp_path, scope="all", fails_closed=True, fail_closed=True)
    with pytest.raises(ScopeError, match="fail_closed"):
        load_gate(tmp_path)


def test_fails_open_gate_needs_review_check(tmp_path):
    write_gate(tmp_path, scope="all", fails_closed=False)
    with pytest.raises(ScopeError, match="review_check"):
        load_gate(tmp_path)


def test_malformed_declaration_splits_everything_out(tmp_path):
    write_gate(tmp_path, scope="all")                                  # fails_closed missing
    inn, out, why = split(tmp_path, ["a.ts"])
    assert (inn, out) == ([], ["a.ts"]) and "fails_closed" in why


def test_gate_fields(tmp_path):
    write_gate(tmp_path, scope={"globs_file": "ci/s.json"}, fails_closed=False, review_check="agentic-review-decide",
               repo="example-dev/api")
    write_globs(tmp_path / "ci/s.json", ["a/**"])
    g = load_gate(tmp_path)
    assert (g.workflow, g.repo, g.fails_closed, g.review_check) == (
        ".github/workflows/review.yml", "example-dev/api", False, "agentic-review-decide")


# --- herdr-kit review scope -------------------------------------------------------------------------------------

from herdr_kit.reviewscope import scope_lines, worktree_reader  # noqa: E402


def monorepo_like(tmp_path):
    write_gate(tmp_path, scope={"globs_file": "ci/s.json"}, fails_closed=False, review_check="agentic-review-decide",
               repo="example-dev/api")
    write_globs(tmp_path / "ci/s.json", ["packages/db/**"])


NO_PR = "scope: not evaluated — no PR yet: the gate has not reviewed this change (rerun with --pr N once the PR exists)"


def checks(*pairs):
    def runner(argv, cwd):
        runner.calls.append((argv, cwd))
        return json.dumps([{"name": n, "state": s} for n, s in pairs])
    runner.calls = []
    return runner


def test_cli_prints_gate_and_split(tmp_path):
    monorepo_like(tmp_path)
    assert scope_lines(tmp_path, ["packages/db/a.sql", "web/b.ts"], pr=12, runner=checks(("agentic-review-decide",
                       "SUCCESS")), read=worktree_reader(tmp_path)) == [
        "gate: example-dev/api/.github/workflows/review.yml fails_closed=false",
        "in: packages/db/a.sql", "out: web/b.ts"]


def test_before_the_pr_every_file_is_out_of_scope(tmp_path):
    """A pre-PR review (no --pr): the gate has reviewed nothing yet, so a gate that fails closed or open leaves every
    file to the reviewer's own kinds (app #243 got an empty PASS when its files were all `in:`)."""
    for closed in (False, True):
        write_gate(tmp_path, scope={"globs_file": "ci/s.json"}, fails_closed=closed,
                   review_check=None if closed else "agentic-review-decide")
        write_globs(tmp_path / "ci/s.json", ["packages/db/**"])
        lines = scope_lines(tmp_path, ["packages/db/a.sql", "web/b.ts"], read=worktree_reader(tmp_path))
        assert lines[1:] == [NO_PR, "out: packages/db/a.sql", "out: web/b.ts"], (closed, lines)


def test_cli_no_gate(tmp_path):
    assert scope_lines(tmp_path, ["a.py"], read=worktree_reader(tmp_path)) == ["gate: none", "out: a.py"]


def test_cli_unevaluable_says_why(tmp_path):
    write_gate(tmp_path, scope={"globs_file": "ci/none.json"}, fails_closed=True)
    lines = scope_lines(tmp_path, ["a.py"], read=worktree_reader(tmp_path))
    assert lines[0].startswith("scope: not evaluated — scope file ci/none.json") and lines[1:] == ["out: a.py"]


def test_cli_skipped_review_check(tmp_path):
    monorepo_like(tmp_path)
    run = checks(("agentic-review-decide", "SKIPPED"), ("ci", "SUCCESS"))
    assert scope_lines(tmp_path, ["packages/db/a.sql"], pr=12, runner=run, read=worktree_reader(tmp_path)) == [
        "gate: example-dev/api/.github/workflows/review.yml fails_closed=false",
        "scope: not evaluated — the PR's review check agentic-review-decide did not run",
        "out: packages/db/a.sql"]
    assert run.calls[0][0][:4] == ["gh", "pr", "checks", "12"]


def test_cli_missing_review_check(tmp_path):
    monorepo_like(tmp_path)
    lines = scope_lines(tmp_path, ["packages/db/a.sql"], pr=12, runner=checks(("ci", "SUCCESS")), read=worktree_reader(tmp_path))
    assert lines[-1] == "out: packages/db/a.sql" and "did not run" in lines[1]


def test_cli_review_check_ran(tmp_path):
    monorepo_like(tmp_path)
    lines = scope_lines(tmp_path, ["packages/db/a.sql"], pr=12, runner=checks(("agentic-review-decide", "SUCCESS")), read=worktree_reader(tmp_path))
    assert lines[1:] == ["in: packages/db/a.sql"]


def test_cli_gh_failure_is_out_of_scope(tmp_path):
    monorepo_like(tmp_path)

    def broken(argv, cwd):
        raise OSError("gh: not logged in")
    lines = scope_lines(tmp_path, ["packages/db/a.sql"], pr=12, runner=broken, read=worktree_reader(tmp_path))
    assert lines[1].startswith("scope: not evaluated — gh failed: ") and lines[-1] == "out: packages/db/a.sql"


def test_cli_fails_closed_never_runs_gh(tmp_path):
    write_gate(tmp_path, scope="all", fails_closed=True, repo="example-org/gate-repo")
    run = checks()
    assert scope_lines(tmp_path, ["cmd/a.go"], pr=5, runner=run, read=worktree_reader(tmp_path))[1:] == ["in: cmd/a.go"]
    assert run.calls == []


def test_cli_entry(tmp_path, capsys):
    from herdr_kit import cli
    with pytest.raises(SystemExit) as e:
        cli.main(["review", "scope", str(tmp_path), "a.py"])
    assert e.value.code == 0
    out = capsys.readouterr().out.splitlines()
    assert out[0].startswith("scope: not evaluated — no default branch") and out[1:] == ["out: a.py"]


# --- hk doctor --------------------------------------------------------------------------------------------------

from herdr_kit.doctor import OK, WARN  # noqa: E402
from herdr_kit.reviewscope import doctor_check  # noqa: E402

AGENTIC = "on:\n  pull_request:\njobs:\n  r:\n    steps:\n      - uses: anthropics/claude-code-action@abc\n"


def doctor(repos):
    seen = []
    doctor_check(lambda state, what, hint="", **k: seen.append((state, what)), repos=repos)
    return seen


def workflow(repo, name="review.yml", text=AGENTIC):
    d = repo / ".github" / "workflows"
    d.mkdir(parents=True, exist_ok=True)
    (d / name).write_text(text)


def test_doctor_warns_agentic_workflow_without_declaration(tmp_path):
    workflow(tmp_path)
    [(state, what)] = doctor([tmp_path])
    assert state == WARN and str(tmp_path) in what and "review-gate.json" in what


def test_doctor_ignores_non_agentic_workflows(tmp_path):
    workflow(tmp_path, text="on:\n  pull_request:\njobs: {}\n")
    assert doctor([tmp_path]) == []


def test_doctor_warns_missing_local_workflow(tmp_path):
    write_gate(tmp_path, scope="all", fails_closed=True)
    [(state, what)] = doctor([tmp_path])
    assert state == WARN and ".github/workflows/review.yml" in what


def test_doctor_skips_cross_repo_workflow(tmp_path):
    write_gate(tmp_path, scope="all", fails_closed=True, repo="example-org/gate-repo")
    assert doctor([tmp_path]) == [(OK, "review gates: 1 declared")]


def test_doctor_warns_malformed_declaration(tmp_path):
    write_gate(tmp_path, scope="all")
    [(state, what)] = doctor([tmp_path])
    assert state == WARN and "fails_closed" in what


def test_doctor_ok(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    workflow(a)
    write_gate(a, scope="all", fails_closed=True)
    write_gate(b, scope="all", fails_closed=True, repo="o/r")
    assert doctor([a, b]) == [(OK, "review gates: 2 declared")]


def test_doctor_quiet_without_repos(tmp_path):
    assert doctor([]) == [] and doctor([tmp_path / "missing"]) == []


# --- final review fixes -----------------------------------------------------------------------------------------

import subprocess  # noqa: E402

from herdr_kit.reviewscope import default_branch_reader  # noqa: E402


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                   env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t",
                        "GIT_COMMITTER_EMAIL": "t@t", "HOME": str(repo), "PATH": "/usr/bin:/bin:/usr/local/bin"})


def repo_with_main(tmp_path, **gate):
    """A repository whose origin/HEAD (main) carries the declaration given."""
    repo = tmp_path / "r"
    repo.mkdir()
    git(repo, "init", "-q", "-b", "main")
    if gate:
        write_gate(repo, **gate)
    (repo / "f").write_text("x")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "main")
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    git(repo, "symbolic-ref", "refs/remotes/origin/HEAD", "refs/remotes/origin/main")
    return repo


def test_declaration_is_read_from_the_default_branch_not_the_change(tmp_path):
    repo = repo_with_main(tmp_path)                                       # no gate on main
    write_gate(repo, repo="a/b", workflow="x", fails_closed=True, scope="all")   # the change adds one
    lines = scope_lines(repo, ["src/payments.py"])
    assert lines == ["gate: none", "out: src/payments.py"]


def test_change_cannot_widen_the_scope_on_main(tmp_path):
    repo = repo_with_main(tmp_path, scope={"globs_file": "ci/s.json"}, fails_closed=True)
    write_globs(repo / "ci/s.json", ["docs/**"])
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "scope")
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    write_globs(repo / "ci/s.json", ["**"])                               # the change widens it in its tree
    assert scope_lines(repo, ["src/a.py", "docs/r.md"], pr=12)[1:] == ["out: src/a.py", "in: docs/r.md"]


def test_change_that_edits_the_gate_files_is_not_evaluated(tmp_path):
    repo = repo_with_main(tmp_path, scope={"globs_file": "ci/s.json"}, fails_closed=True)
    write_globs(repo / "ci/s.json", ["docs/**"])
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "scope")
    git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    for edited in (".claude/review-gate.json", "ci/s.json"):
        lines = scope_lines(repo, [edited, "docs/r.md"])
        assert "scope: not evaluated — the change edits the gate, its declaration or its scope file" in lines
        assert lines[-2:] == [f"out: {edited}", "out: docs/r.md"]


def test_no_default_branch_is_not_evaluated(tmp_path):
    lines = scope_lines(tmp_path, ["a.py"])                               # not a git repository
    assert lines[0].startswith("scope: not evaluated — ") and lines[1:] == ["out: a.py"]


@pytest.mark.parametrize("state", ["PENDING", "FAILURE", "CANCELLED", "SKIPPED", "NEUTRAL"])
def test_only_a_successful_review_check_counts(tmp_path, state):
    monorepo_like(tmp_path)
    lines = scope_lines(tmp_path, ["packages/db/a.sql"], pr=12, runner=checks(("agentic-review-decide", state)),
                        read=worktree_reader(tmp_path))
    assert lines[-1] == "out: packages/db/a.sql" and "did not run" in lines[1]


def test_unexpected_gh_output_is_out_of_scope(tmp_path):
    monorepo_like(tmp_path)
    lines = scope_lines(tmp_path, ["packages/db/a.sql"], pr=12, runner=lambda argv, cwd: "null",
                        read=worktree_reader(tmp_path))
    assert lines[-1] == "out: packages/db/a.sql" and lines[1].startswith("scope: not evaluated")


def test_fails_open_gate_without_pr_says_so(tmp_path):
    monorepo_like(tmp_path)
    lines = scope_lines(tmp_path, ["packages/db/a.sql"], read=worktree_reader(tmp_path))
    assert NO_PR in lines
    assert lines[-1] == "out: packages/db/a.sql"


def test_negated_glob_makes_the_scope_unevaluable(tmp_path):
    write_gate(tmp_path, scope={"globs_file": "ci/s.json"}, fails_closed=True)
    write_globs(tmp_path / "ci/s.json", ["src/**", "!src/docs/**"])
    inn, out, why = split(tmp_path, ["src/docs/r.md"])
    assert (inn, out) == ([], ["src/docs/r.md"]) and "!src/docs/**" in why


def test_default_branch_reader_reads_origin_head(tmp_path):
    repo = repo_with_main(tmp_path, scope="all", fails_closed=True, repo="o/r")
    assert '"scope": "all"' in default_branch_reader(repo)(".claude/review-gate.json")
    assert default_branch_reader(repo)("missing.json") is None


def test_change_that_edits_the_gate_workflow_is_not_evaluated(tmp_path):
    write_gate(tmp_path, scope="all", fails_closed=True)                # workflow .github/workflows/review.yml, local
    lines = scope_lines(tmp_path, [".github/workflows/review.yml", "src/a.py"], read=worktree_reader(tmp_path))
    assert "scope: not evaluated — the change edits the gate declaration or its scope file" not in lines
    assert "scope: not evaluated — the change edits the gate, its declaration or its scope file" in lines
    assert lines[-2:] == ["out: .github/workflows/review.yml", "out: src/a.py"]


def test_cross_repo_gate_workflow_path_is_an_ordinary_file(tmp_path):
    write_gate(tmp_path, scope="all", fails_closed=True, repo="o/gate-repo")
    lines = scope_lines(tmp_path, [".github/workflows/review.yml"], pr=12, read=worktree_reader(tmp_path))
    assert lines[1:] == ["in: .github/workflows/review.yml"]
