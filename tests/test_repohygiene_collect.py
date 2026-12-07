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


def capture_log(monkeypatch):
    rows = []
    monkeypatch.setattr(rh, "log", lambda row: rows.append(row))
    return rows


def truncated(rows):
    return [{k: r[k] for k in ("repo", "what", "limit")} for r in rows if r["action"] == "repo_hygiene_truncated"]


class Many(Gh):
    """A Gh whose lists are as long as asked: `opened` open PRs, `closed` PRs per closed state, `repos` repositories."""

    def __init__(self, opened=2, closed=1, repos=1, **kw):
        super().__init__(**kw)
        self.n_open, self.n_closed, self.n_repos = opened, closed, repos

    def __call__(self, args):
        if args[:2] == ["repo", "list"]:
            self.calls.append(list(args))
            return [{"name": f"r{i}", "isArchived": False, "deleteBranchOnMerge": True,
                     "defaultBranchRef": {"name": "main"}} for i in range(self.n_repos)]
        if args[:2] == ["pr", "list"]:
            self.calls.append(list(args))
            if args[args.index("--state") + 1] == "open":
                return [{"number": n, "title": "t", "author": {"login": "a", "is_bot": False}, "createdAt": stamp(1),
                         "headRefName": f"b{n}", "isDraft": False} for n in range(1, self.n_open + 1)]
            return [{"headRefName": f"c{i}", "closedAt": stamp(30)} for i in range(self.n_closed)]
        return super().__call__(args)


def test_a_full_page_of_open_prs_is_logged_as_truncated(monkeypatch):
    rows = capture_log(monkeypatch)
    rh.collect(Many(opened=rh.OPEN_LIMIT), "acme/widgets", "main", True, NOW)
    assert truncated(rows) == [{"repo": "acme/widgets", "what": "open prs", "limit": 200}]
    rows.clear()
    rh.collect(Many(opened=rh.OPEN_LIMIT - 1), "acme/widgets", "main", True, NOW)
    assert truncated(rows) == []


def test_a_full_page_of_closed_prs_is_logged_as_truncated(monkeypatch):
    rows = capture_log(monkeypatch)
    rh.collect(Many(closed=rh.CLOSED_LIMIT), "acme/widgets", "main", True, NOW)
    assert truncated(rows) == [{"repo": "acme/widgets", "what": "closed prs", "limit": rh.CLOSED_LIMIT}]
    rows.clear()
    rh.collect(Many(closed=rh.CLOSED_LIMIT - 1), "acme/widgets", "main", True, NOW)
    assert truncated(rows) == []


def test_a_full_list_of_repos_is_logged_as_truncated(monkeypatch):
    rows = capture_log(monkeypatch)
    assert len(rh.list_repos(Many(repos=rh.REPO_LIMIT), "acme", [])) == rh.REPO_LIMIT
    assert truncated(rows) == [{"repo": "acme", "what": "repos", "limit": 1000}]
    rows.clear()
    rh.list_repos(Many(repos=rh.REPO_LIMIT - 1), "acme", [])
    assert truncated(rows) == []


def test_the_limits_are_the_ones_asked_of_gh():
    gh = Many()
    rh.list_repos(gh, "acme", [])
    rh.collect(gh, "acme/widgets", "main", True, NOW)
    asked = {(c[0], c[c.index("--state") + 1] if "--state" in c else None): c[c.index("--limit") + 1]
             for c in gh.calls if "--limit" in c}
    assert asked[("repo", None)] == str(rh.REPO_LIMIT) and asked[("pr", "open")] == str(rh.OPEN_LIMIT)
    assert asked[("pr", "closed")] == str(rh.CLOSED_LIMIT)


def test_a_next_page_of_check_contexts_makes_the_result_unverified():
    gh = Gh({5: [check("ci", "FAILURE", 30)]})
    inner = gh.__call__

    def with_next_page(args):
        answer = inner(args)
        if args[:2] == ["api", "graphql"] and "contexts(" in next(a for a in args if a.startswith("query=")):
            answer["data"]["repository"]["p5"]["commits"]["nodes"][0]["commit"]["statusCheckRollup"]["contexts"][
                "pageInfo"] = {"hasNextPage": True}
        return answer

    p = rh.collect(with_next_page, "acme/widgets", "main", True, NOW).open_prs[0]
    assert p.red_since == pytest.approx(NOW - 30 * H) and p.red_unverified is True
    items = rh.evaluate(rh.Repo("acme/widgets", "main", True, open_prs=[p]), NOW, config.repo_hygiene_defaults())
    assert "(required unknown)" in next(i for i in items if i.kind == "red-check").text


def test_a_last_page_of_check_contexts_stays_verified():
    gh = Gh({5: [check("ci", "FAILURE", 30)]})
    inner = gh.__call__

    def last_page(args):
        answer = inner(args)
        if args[:2] == ["api", "graphql"] and "contexts(" in next(a for a in args if a.startswith("query=")):
            answer["data"]["repository"]["p5"]["commits"]["nodes"][0]["commit"]["statusCheckRollup"]["contexts"][
                "pageInfo"] = {"hasNextPage": False}
        return answer

    assert rh.collect(last_page, "acme/widgets", "main", True, NOW).open_prs[0].red_unverified is False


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


OPEN_PRS = ["pr", "list", "--repo", "acme/x", "--state", "open", "--limit", "200", "--json", "number"]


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
    pr = ["pr", "list", "--repo", "acme/x", "--state", "open", "--limit", "200", "--json", "number"]
    assert rh.default_runner()(pr) == [{"a": 1}]
    (args, kw), = seen
    assert args == ["/usr/bin/gh", *pr] and kw["timeout"] == 30 and kw["check"] is False


def test_the_default_runner_joins_paginated_arrays(monkeypatch):
    fake_subprocess(monkeypatch, Proc(0, '[{"a": 1}][{"a": 2}]'), [])
    assert rh.default_runner()(["api", "repos/acme/x/branches?per_page=100", "--paginate"]) == [{"a": 1}, {"a": 2}]


@pytest.mark.parametrize("proc", [Proc(1, ""), Proc(0, "not json"), subprocess.TimeoutExpired("gh", 30), OSError("nope")])
def test_the_default_runner_raises_gh_error(monkeypatch, proc):
    fake_subprocess(monkeypatch, proc, [])
    with pytest.raises(rh.GhError):
        rh.default_runner()(OPEN_PRS)


@pytest.mark.parametrize("args", [
    ["repo", "delete", "acme/x"], ["repo", "create", "x"], ["repo"], ["pr", "merge", "5"], ["pr", "close", "5"], ["pr"],
    ["issue", "list"], ["auth", "token"], ["secret", "set", "X"], ["workflow", "run", "x"], [],
    ["api", "repos/acme/x", "-X", "DELETE"], ["api", "repos/acme/x", "--method", "post"], ["api", "repos/acme/x", "-X", "PATCH"],
    ["api", "repos/acme/x", "--method=PUT"], ["api", "repos/acme/x", "-XPOST"], ["api", "-X"],
    ["api", "repos/acme/x", "--input", "body.json"], ["api", "repos/acme/x", "--input=body.json"],
    ["api", "graphql", "-f", "query=mutation { addStar(input:{starrableId:\"x\"}){clientMutationId} }"],
    ["api", "graphql", "-f", "query=query{x} Mutation{y}"], ["api", "graphql", "-F", "query=MUTATION{y}"],
    ["api", "graphql", "-fquery=mutation{y}"], ["api", "graphql", "--raw-field", "query=mutation{y}"],
    ["api", "graphql", "-F", "query=@q.graphql"], ["api", "graphql", "--field=query=mutation{y}"],
    ["api", "graphql", "--raw-field=query=mutation{y}"], ["api", "graphql", "-Fquery=@q.graphql"],
    # a field makes gh send a POST, so outside graphql (whose queries are checked above) a field is a write
    ["api", "repos/acme/x/branches", "-f", "a=b"], ["api", "repos/acme/x", "-F", "a=b"], ["api", "repos/acme/x", "-fa=b"],
    # only the exact shapes the module builds are allowed: clusters of short flags, headers, hosts, file fields, extra flags
    ["api", "repos/acme/x/branches?per_page=100", "--paginate", "-iXDELETE"], ["api", "graphql", "-ifquery=mutation{y}"],
    ["api", "repos/acme/x/branches?per_page=100", "--paginate", "-H", "X-Http-Method-Override: DELETE"],
    ["api", "repos/acme/x/branches?per_page=100", "--paginate", "--hostname", "evil.example"],
    ["api", "graphql", "-f", "query=query{x}", "-F", "owner=@secret.txt"], ["api", "graphql", "-f", "query=query{x}", "-f", "extra=1"],
    ["api", "graphql", "-f", "owner=acme", "-f", "query=query{x}"], ["api", "graphql", "-f", "query=query{x}", "-f", "owner=acme", "-f", "owner=b"],
    ["api", "repos/acme/x/branches", "-X", "GET"], ["api", "repos/acme/x/branches", "--method", "get"],
    ["api", "repos/acme/x/branches", "--method=GET"], ["api", "repos/acme/x/branches?per_page=100"], ["api", "/user"],
    ["api", "repos/acme/x/branches?per_page=100", "--paginate", "--jq", ".[]"],
    ["pr", "list", "--repo", "acme/x", "--state", "open", "--limit", "200", "--json", "number", "--web"],
    ["pr", "list", "--repo", "acme/x", "--state", "all", "--limit", "200", "--json", "number"],
    ["pr", "list", "--repo", "-acme/x", "--state", "open", "--limit", "200", "--json", "number"],
    ["repo", "list", "acme", "--no-archived", "--limit", "1000", "--json", "name", "--source"],
    ["repo", "list", "--no-archived", "--limit", "1000", "--json", "name"],
    ["api", "repos/acme/x", "--field", "a=b"], ["api", "repos/acme/x", "--raw-field=a=b"], ["api", "user/starred/acme/x", "-f", "a=b"],
])
def test_the_default_runner_refuses_anything_that_is_not_read_only(monkeypatch, args):
    seen = []
    fake_subprocess(monkeypatch, Proc(0, "[]"), seen)
    with pytest.raises(rh.GhError, match="not read-only"):
        rh.default_runner()(args)
    assert seen == []                                    # refused before gh was started


@pytest.mark.parametrize("args", [
    ["repo", "list", "acme", "--no-archived", "--limit", "1000", "--json", "name,isArchived"],
    ["pr", "list", "--repo", "acme/x", "--state", "open", "--limit", "200", "--json", "number"],
    ["api", "repos/acme/x/branches?per_page=100", "--paginate"],
    ["api", "repos/acme/.github/branches?per_page=100", "--paginate"], ["api", "repos/acme/.github-private/branches?per_page=100", "--paginate"],
    ["api", "repos/acme/foo-/branches?per_page=100", "--paginate"], ["api", "repos/acme/a.b/branches?per_page=100", "--paginate"],
    ["api", "repos/acme/foo./branches?per_page=100", "--paginate"], ["api", "repos/acme/_x_/branches?per_page=100", "--paginate"],
    ["pr", "list", "--repo", "acme/.github", "--state", "open", "--limit", "200", "--json", "number"],
    ["pr", "list", "--repo", "acme/foo-", "--state", "merged", "--limit", "200", "--json", "number"],
    ["api", "graphql", "-f", "query=query($owner:String!){repository(owner:$owner){mutationsCount}}", "-f", "owner=acme"],
])
def test_the_default_runner_allows_the_read_only_calls_the_module_makes(monkeypatch, args):
    seen = []
    fake_subprocess(monkeypatch, Proc(0, "[]"), seen)
    assert rh.default_runner()(args) == []
    assert seen[0][0] == ["/usr/bin/gh", *args]


def test_every_call_collect_and_list_repos_make_passes_the_allowlist():
    gh = Many()
    rh.list_repos(gh, "acme", [])
    rh.collect(gh, "acme/widgets", "main", True, NOW)
    assert gh.calls
    for args in gh.calls:
        rh.check_read_only(args)


def test_the_default_runner_without_gh_raises_gh_error(monkeypatch):
    monkeypatch.setattr(rh.shutil, "which", lambda name: None)
    with pytest.raises(rh.GhError):
        rh.default_runner()(OPEN_PRS)


def test_the_default_runner_never_leaks_stdout_of_a_failure_into_the_error(monkeypatch):
    fake_subprocess(monkeypatch, Proc(1, json.dumps({"secret": "x"})), [])
    with pytest.raises(rh.GhError) as e:
        rh.default_runner()(OPEN_PRS)
    assert "secret" not in str(e.value)


# --- the text of the checks query (a fake gh never reads it, so the query itself is asserted) ----------------------

def test_the_checks_query_names_each_pull_request_number_and_keeps_the_field_names():
    query = rh._checks_query([5, 12])
    assert "pullRequestNumber:5)" in query and "pullRequestNumber:12)" in query
    assert "p5: pullRequest(number:5)" in query and "p12: pullRequest(number:12)" in query
    assert query.count("isRequired(pullRequestNumber:5)") == 2         # the check run and the status context
    for field in ("pullRequestNumber", "isRequired", "statusCheckRollup", "contexts", "pageInfo{hasNextPage}"):
        assert field in query, field


def test_the_checks_query_is_balanced_and_has_no_stray_digit_inside_a_field_name():
    import re
    query = rh._checks_query([5, 7, 1234])
    assert query.count("{") == query.count("}") and query.count("(") == query.count(")")
    assert not re.search(r"[A-Za-z]\d+[A-Za-z]", query.replace("p5:", "").replace("p7:", "").replace("p1234:", ""))


def test_the_checks_query_is_exactly_this_string():
    # the whole string, not pieces of it: a miscount of braces or a changed field name must show here (this shape, for one
    # number, was accepted by the real GraphQL API: no errors, one context per check of the pull request)
    assert rh._checks_query([12]) == (
        "query($owner:String!,$name:String!){repository(owner:$owner,name:$name){p12: pullRequest(number:12){number "
        "commits(last:1){nodes{commit{statusCheckRollup{contexts(first:100){pageInfo{hasNextPage} nodes{__typename "
        "... on CheckRun{name conclusion completedAt isRequired(pullRequestNumber:12)} "
        "... on StatusContext{context state createdAt isRequired(pullRequestNumber:12)}}}}}}}}}}")
    assert rh._checks_query([12, 7]).count("pullRequest(number:") == 2


def test_collect_reads_a_repository_whose_name_starts_with_a_dot():
    gh = Many()
    rh.collect(gh, "acme/.github", "main", True, NOW)
    assert gh.calls
    for args in gh.calls:
        rh.check_read_only(args)
