# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The repo-hygiene collector: `gh` facts into a Repo, with an injected runner (no test calls the real gh)."""
import json
import subprocess
from datetime import datetime, timezone

import pytest

from herdr_kit import config, repohygiene as rh

H = 3600.0
NOW = datetime(2026, 12, 6, 12, 0, 0, tzinfo=timezone.utc).timestamp()


def stamp(hours_ago):
    return datetime.fromtimestamp(NOW - hours_ago * H, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def check(name, conclusion, hours_ago, required=True):
    node = {"__typename": "CheckRun", "name": name, "conclusion": conclusion, "completedAt": stamp(hours_ago)}
    if required is not None:
        node["isRequired"] = required
    return node


def status(context, state, hours_ago, required=True):
    node = {"__typename": "StatusContext", "context": context, "state": state, "createdAt": stamp(hours_ago)}
    if required is not None:
        node["isRequired"] = required
    return node


def rollup(*nodes):
    return {"commits": {"nodes": [{"commit": {"statusCheckRollup": {"contexts": {"nodes": list(nodes)}}}}]}}


class Gh:
    """A fake gh keyed on the arguments after `gh`; records every call."""

    def __init__(self, checks=None, fail=None):
        self.calls, self.fail = [], fail
        self.checks = checks if checks is not None else {}

    def __call__(self, args):
        self.calls.append(list(args))
        if self.fail and self.fail(args):
            raise rh.GhError("boom")
        if args[:2] == ["repo", "list"]:
            return [{"name": "widgets", "isArchived": False, "deleteBranchOnMerge": True, "defaultBranchRef": {"name": "main"}},
                    {"name": "old", "isArchived": True, "deleteBranchOnMerge": False, "defaultBranchRef": {"name": "main"}},
                    {"name": "archive-2019", "isArchived": False, "deleteBranchOnMerge": False, "defaultBranchRef": {"name": "main"}}]
        if args[:2] == ["pr", "list"]:
            state = args[args.index("--state") + 1]
            if state == "open":
                return [{"number": 5, "title": "Add widget", "author": {"login": "alice", "is_bot": False},
                         "createdAt": stamp(60), "headRefName": "add-widget", "isDraft": False},
                        {"number": 6, "title": "sync (27de397)", "author": {"login": "sync-bot", "is_bot": True},
                         "createdAt": stamp(5), "headRefName": "sync-1", "isDraft": True}]
            if state == "closed":
                return [{"headRefName": "gone", "closedAt": stamp(30)}]
            return [{"headRefName": "merged-one", "closedAt": stamp(50)}]
        if args[0] == "api" and args[1] == "graphql":
            query = next(a for a in args if a.startswith("query="))
            if "refs(" in query:
                return {"data": {"repository": {"refs": {"pageInfo": {"hasNextPage": False, "endCursor": None}, "nodes": [
                    {"name": "main", "target": {"committedDate": stamp(1)}},
                    {"name": "gone", "target": {"committedDate": stamp(100)}},
                    {"name": "add-widget", "target": {"committedDate": stamp(60)}}]}}}}
            return {"data": {"repository": {f"p{n}": {"number": n, **rollup(*nodes)} for n, nodes in self.checks.items()}}}
        if args[0] == "api":
            return [{"name": "main", "protected": True}, {"name": "gone", "protected": False},
                    {"name": "add-widget", "protected": False}]
        raise AssertionError(args)


def test_list_repos_drops_archived_and_skipped_repos():
    repos = rh.list_repos(Gh(), "acme", ["acme/archive-*"])
    assert [r["name"] for r in repos] == ["widgets"]
    assert repos[0]["defaultBranchRef"]["name"] == "main" and repos[0]["deleteBranchOnMerge"] is True


def test_list_repos_asks_only_for_active_repos_of_the_org():
    gh = Gh()
    rh.list_repos(gh, "acme", [])
    (call,) = gh.calls
    assert call[:3] == ["repo", "list", "acme"] and "--no-archived" in call


def test_collect_builds_a_repo_from_the_gh_answers():
    r = rh.collect(Gh(), "acme/widgets", "main", True, NOW)
    assert (r.full, r.default_branch, r.delete_on_merge) == ("acme/widgets", "main", True)
    assert [(p.number, p.title, p.author, p.is_bot, p.is_draft, p.head) for p in r.open_prs] == [
        (5, "Add widget", "alice", False, False, "add-widget"), (6, "sync (27de397)", "sync-bot", True, True, "sync-1")]
    assert r.open_prs[0].created_at == pytest.approx(NOW - 60 * H)
    heads = {c.head: c.closed_at for c in r.closed}
    assert heads == {"gone": pytest.approx(NOW - 30 * H), "merged-one": pytest.approx(NOW - 50 * H)}
    by = {b.name: b for b in r.branches}
    assert by["main"].protected is True and by["gone"].protected is False
    assert by["gone"].committed_at == pytest.approx(NOW - 100 * H)


def test_a_closed_pr_from_a_fork_says_nothing_about_a_branch_of_this_repository():
    class ForkGh(Gh):
        def __call__(self, args):
            if args[:2] == ["pr", "list"] and args[args.index("--state") + 1] == "closed":
                self.calls.append(list(args))
                return [{"headRefName": "gone", "closedAt": stamp(30), "isCrossRepository": True},
                        {"headRefName": "own", "closedAt": stamp(30), "isCrossRepository": False}]
            return super().__call__(args)

    gh = ForkGh()
    r = rh.collect(gh, "acme/widgets", "main", True, NOW)
    assert {c.head for c in r.closed} == {"own", "merged-one"}            # the fork's "gone" is ignored
    for call in gh.calls:
        if call[:2] == ["pr", "list"] and "open" not in call:
            assert "isCrossRepository" in call[call.index("--json") + 1].split(",")
    dead = rh.evaluate(rh.Repo("acme/widgets", "main", True, closed=r.closed,
                               branches=[rh.Branch("gone", False, NOW - 100 * H)]), NOW, config.repo_hygiene_defaults())
    assert not any(i.kind == "dead-branch" for i in dead)


def test_collect_only_uses_read_only_gh_calls():
    gh = Gh()
    rh.collect(gh, "acme/widgets", "main", True, NOW)
    for args in gh.calls:
        assert args[0] in ("pr", "api", "repo")
        if args[0] == "pr":
            assert args[1] == "list"
        if args[0] == "api":
            assert "-X" not in args and "--method" not in args
            if args[1] == "graphql":
                assert any(a.startswith("query=query") for a in args)


def test_a_failing_required_check_gives_red_since():
    gh = Gh({5: [check("ci", "FAILURE", 30), check("lint", "FAILURE", 40, required=False), check("test", "SUCCESS", 50)]})
    r = rh.collect(gh, "acme/widgets", "main", True, NOW)
    red = {p.number: p for p in r.open_prs}
    assert red[5].red_since == pytest.approx(NOW - 30 * H) and red[5].red_unverified is False
    assert red[6].red_since is None


def test_the_oldest_failing_required_check_decides():
    gh = Gh({5: [check("a", "FAILURE", 10), status("b", "ERROR", 70), check("c", "TIMED_OUT", 20)]})
    p = rh.collect(gh, "acme/widgets", "main", True, NOW).open_prs[0]
    assert p.red_since == pytest.approx(NOW - 70 * H)


def test_a_failing_check_that_is_not_required_does_not_count():
    gh = Gh({5: [check("lint", "FAILURE", 40, required=False), status("s", "FAILURE", 40, required=False)]})
    assert rh.collect(gh, "acme/widgets", "main", True, NOW).open_prs[0].red_since is None


def test_without_required_information_every_failing_check_counts_and_is_marked():
    gh = Gh({5: [check("ci", "FAILURE", 30, required=None)]})
    p = rh.collect(gh, "acme/widgets", "main", True, NOW).open_prs[0]
    assert p.red_since == pytest.approx(NOW - 30 * H) and p.red_unverified is True


def test_passing_and_pending_checks_are_not_red():
    gh = Gh({5: [check("ci", "SUCCESS", 30), check("slow", None, 30), status("s", "PENDING", 30)]})
    assert rh.collect(gh, "acme/widgets", "main", True, NOW).open_prs[0].red_since is None


def test_a_gh_error_makes_collect_raise():
    gh = Gh(fail=lambda a: a[:2] == ["pr", "list"] and "closed" in a)
    with pytest.raises(rh.GhError):
        rh.collect(gh, "acme/widgets", "main", True, NOW)


def test_a_graphql_error_makes_collect_raise():
    gh = Gh(fail=lambda a: a[:2] == ["api", "graphql"])
    with pytest.raises(rh.GhError):
        rh.collect(gh, "acme/widgets", "main", True, NOW)


class Proc:
    def __init__(self, code=0, out="[]"):
        self.returncode, self.stdout, self.stderr = code, out, "err"


def fake_subprocess(monkeypatch, proc, seen):
    def run(args, **kw):
        seen.append((args, kw))
        if isinstance(proc, Exception):
            raise proc
        return proc
    monkeypatch.setattr(rh.subprocess, "run", run)
    monkeypatch.setattr(rh.shutil, "which", lambda name: "/usr/bin/gh" if name == "gh" else None)


def test_the_default_runner_parses_json_with_a_fixed_path_and_a_timeout(monkeypatch):
    seen = []
    fake_subprocess(monkeypatch, Proc(0, '[{"a": 1}]'), seen)
    assert rh.default_runner()(["pr", "list"]) == [{"a": 1}]
    (args, kw), = seen
    assert args == ["/usr/bin/gh", "pr", "list"] and kw["timeout"] == 30 and kw["check"] is False


def test_the_default_runner_joins_paginated_arrays(monkeypatch):
    fake_subprocess(monkeypatch, Proc(0, '[{"a": 1}][{"a": 2}]'), [])
    assert rh.default_runner()(["api", "x", "--paginate"]) == [{"a": 1}, {"a": 2}]


@pytest.mark.parametrize("proc", [Proc(1, ""), Proc(0, "not json"), subprocess.TimeoutExpired("gh", 30), OSError("nope")])
def test_the_default_runner_raises_gh_error(monkeypatch, proc):
    fake_subprocess(monkeypatch, proc, [])
    with pytest.raises(rh.GhError):
        rh.default_runner()(["pr", "list"])


def test_the_default_runner_without_gh_raises_gh_error(monkeypatch):
    monkeypatch.setattr(rh.shutil, "which", lambda name: None)
    with pytest.raises(rh.GhError):
        rh.default_runner()(["pr", "list"])


def test_the_default_runner_never_leaks_stdout_of_a_failure_into_the_error(monkeypatch):
    fake_subprocess(monkeypatch, Proc(1, json.dumps({"secret": "x"})), [])
    with pytest.raises(rh.GhError) as e:
        rh.default_runner()(["pr", "list"])
    assert "secret" not in str(e.value)


# --- the text of the checks query (a fake gh never reads it, so the query itself is asserted) ----------------------

def test_the_checks_query_names_each_pull_request_number_and_keeps_the_field_names():
    query = rh._checks_query([5, 12])
    assert "pullRequestNumber:5)" in query and "pullRequestNumber:12)" in query
    assert "p5: pullRequest(number:5)" in query and "p12: pullRequest(number:12)" in query
    assert query.count("isRequired(pullRequestNumber:5)") == 2         # the check run and the status context
    for field in ("pullRequestNumber", "isRequired", "statusCheckRollup", "contexts"):
        assert field in query, field


def test_the_checks_query_is_balanced_and_has_no_stray_digit_inside_a_field_name():
    import re
    query = rh._checks_query([5, 7, 1234])
    assert query.count("{") == query.count("}") and query.count("(") == query.count(")")
    assert not re.search(r"[A-Za-z]\d+[A-Za-z]", query.replace("p5:", "").replace("p7:", "").replace("p1234:", ""))
