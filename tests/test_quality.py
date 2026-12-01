# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

import json
import os
import stat
import subprocess
from types import SimpleNamespace

import pytest

from herdr_kit import quality


def test_note_appends_one_line(home):
    e = quality.note("alpha", "veto", text="logic", pr="12", known=["alpha"], now=1_700_000_000)
    assert e["kind"] == "veto" and e["pr"] == "12"
    assert e["at"] == "2023-11-14T22:13:20Z"
    assert [n["project"] for n in quality.read_notes(0, 2e9)] == ["alpha"]
    assert stat.S_IMODE(os.stat(quality.notes_path()).st_mode) == 0o600


def test_note_refuses_unknown_kind_and_project(home):
    with pytest.raises(quality.QualityError, match="kind"):
        quality.note("alpha", "oops", known=["alpha"])
    with pytest.raises(quality.QualityError, match="alpha, beta"):
        quality.note("gamma", "veto", known=["alpha", "beta"])


def test_read_notes_skips_bad_lines(home):
    quality.notes_path().parent.mkdir(parents=True)
    quality.notes_path().write_text('not json\n{"at": "2026-10-20T00:00:00Z", "project": "a", "kind": "veto"}\n')
    assert len(quality.read_notes(0, 2e9)) == 1


def test_read_notes_filters_by_window(home):
    quality.note("a", "finding", known=["a"], now=1_000)
    quality.note("a", "finding", known=["a"], now=2_000)
    assert len(quality.read_notes(1_500, 2_500)) == 1
    assert quality.read_notes(5_000, 6_000) == []


def test_cli_note(home, write_config, capsys):
    from herdr_kit import cli
    write_config('[[project]]\nname = "alpha"\npath = "%s"\n' % home)
    assert cli.main(["quality", "note", "alpha", "veto", "--pr", "3", "--text", "x"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["project"] == "alpha" and out["pr"] == "3"
    with pytest.raises(SystemExit) as e:
        cli.main(["quality", "note", "nope", "veto"])
    assert e.value.code == 2
    assert "alpha" in capsys.readouterr().err


def _writer(args):
    state, n = args
    os.environ["XDG_STATE_HOME"] = state
    from herdr_kit import quality as q
    for i in range(n):
        q.note("a", "finding", text="x" * 200 + str(i), known=["a"])


def test_concurrent_processes_append_whole_lines(home):
    import multiprocessing
    state = str(home / ".local" / "state")
    with multiprocessing.get_context("spawn").Pool(4) as pool:
        pool.map(_writer, [(state, 50)] * 4)
    lines = quality.notes_path().read_text().splitlines()
    assert len(lines) == 200
    assert all(json.loads(line)["project"] == "a" for line in lines)
    assert stat.S_IMODE(os.stat(quality.notes_path().parent).st_mode) == 0o700


def test_cli_unknown_kind_exit_2_lists_kinds(home, write_config, capsys):
    from herdr_kit import cli
    write_config('[[project]]\nname = "alpha"\npath = "%s"\n' % home)
    with pytest.raises(SystemExit) as e:
        cli.main(["quality", "note", "alpha", "oops"])
    assert e.value.code == 2
    err = capsys.readouterr().err
    assert all(k in err for k in quality.KINDS)


def test_note_without_projects_says_so(home):
    with pytest.raises(quality.QualityError, match="no projects configured"):
        quality.note("a", "veto", known=[])


def _t(h, d=20):
    return f"2026-10-{d:02d}T{h:02d}:00:00Z"


def _run(sha, h, conclusion, event="pull_request", branch="b1"):
    return {"headBranch": branch, "headSha": sha, "createdAt": _t(h), "conclusion": conclusion, "event": event}


def _pr(n, created, merged, title="feat: x", files=("a.py",), branch="b1"):
    return {"number": n, "createdAt": created, "mergedAt": merged, "title": title, "headRefName": branch,
            "files": [{"path": f} for f in files]}


def test_first_push_red_takes_earliest_sha_in_the_prs_lifetime():
    pr = _pr(1, _t(8), _t(12))
    runs = [_run("old", 1, "failure"), _run("s1", 8, "success"), _run("s2", 9, "failure")]
    assert quality.first_push_red(pr, runs) is False
    assert quality.first_push_red(pr, [_run("s1", 8, "failure"), _run("s1", 8, "success")]) is True
    assert quality.first_push_red(pr, [_run("s1", 8, "skipped"), _run("s1", 8, "neutral")]) is False


def test_first_push_without_runs_is_none():
    pr = _pr(1, _t(8), _t(12))
    assert quality.first_push_red(pr, []) is None
    assert quality.first_push_red(pr, [_run("s", 9, "failure", branch="other")]) is None


def test_first_push_ignores_other_events():
    pr = _pr(1, _t(8), _t(12))
    runs = [_run("s1", 8, "failure", event="workflow_dispatch"), _run("s1", 8, "failure", event="schedule"),
            _run("s1", 8, "success", event="push")]
    assert quality.first_push_red(pr, runs) is False
    assert quality.first_push_red(pr, runs[:2]) is None


def test_follow_up_needs_fix_title_shared_path_and_72h():
    base = _pr(1, _t(1), _t(2))
    late = _pr(2, _t(1), _t(3, 23), title="fix: y")
    assert quality.follow_ups([base, late], [base]) == 0
    soon = _pr(3, _t(3), _t(4), title="fix: y", files=("a.py", "z.py"))
    assert quality.follow_ups([base, soon], [base]) == 1
    feat = _pr(4, _t(3), _t(4), title="feat: y")
    other = _pr(5, _t(3), _t(4), title="Revert x", files=("q.py",))
    assert quality.follow_ups([base, feat, other], [base]) == 0
    assert quality.follow_ups([base, _pr(6, _t(1), None, title="fix: y")], [base]) == 0


def test_follow_up_counts_a_fix_once_and_never_for_itself():
    a = _pr(1, _t(1), _t(2))
    b = _pr(2, _t(1), _t(3))
    fix = _pr(3, _t(3), _t(4), title="fix: y")
    assert quality.follow_ups([a, b, fix], [a, b]) == 1
    assert quality.follow_ups([fix], [fix]) == 0


def test_follow_up_ignores_paths_most_prs_touch():
    prs = [_pr(i, _t(0), _t(i), files=("CHANGELOG.md", f"f{i}.py")) for i in range(1, 10)]
    fix = _pr(20, _t(0), _t(23), title="fix: y", files=("CHANGELOG.md", "other.py"))
    assert quality.follow_ups(prs + [fix], prs) == 0              # 10 PRs, the changelog is common
    few = prs[:5] + [fix]
    assert quality.follow_ups(few, few[:5]) == 1                  # under 10 PRs nothing is common


def _sig(prs=3, **kw):
    s = {"prs": prs, "red_first_push": 0.0, "no_ci": 0, "follow_ups": 0, "veto": 0, "finding": 0,
         "logic-error": 0, "correction": 0, "few": prs < 3}
    s.update(kw)
    return s


def test_logic_error_flags_act_with_zero_prs():
    assert quality.flags(_sig(0, **{"logic-error": 1, "red_first_push": None}), []) == ["ACT"]
    assert quality.flags(_sig(correction=2), [])[0] == "ACT"


def test_worse_than_max_of_previous_windows():
    prev = [_sig(follow_ups=v) for v in (0, 1, 1)]
    assert quality.flags(_sig(follow_ups=2), prev) == ["worse:follow_ups"]
    assert quality.flags(_sig(follow_ups=1), prev) == []
    assert quality.flags(_sig(follow_ups=2), []) == []


def test_rate_needs_three_prs():
    prev = [_sig(red_first_push=0.0)]
    assert quality.flags(_sig(2, red_first_push=1.0), prev) == []
    assert quality.flags(_sig(3, red_first_push=1.0), [_sig(2, red_first_push=0.0)]) == []
    assert quality.flags(_sig(3, red_first_push=1.0), prev) == ["worse:red_first_push"]
    assert quality.flags(_sig(3, red_first_push=None), prev) == []


def test_signals_counts_window_and_follow_ups_after_end():
    a = _pr(1, _t(1), _t(2), branch="b1")
    b = _pr(2, _t(1), _t(3), branch="b2")
    c = _pr(3, _t(1), _t(4), branch="b3")
    fix = _pr(4, _t(5), _t(6, 21), title="fix: z", branch="b4")     # merged after the window end
    old = _pr(5, _t(1, 10), _t(2, 10), branch="b5")
    runs = [_run("s", 1, "failure", branch="b1"), _run("t", 1, "success", branch="b2")]
    notes = [{"at": _t(5), "kind": "veto"}, {"at": _t(5, 21), "kind": "veto"}, {"at": _t(5), "kind": "finding"},
             {"at": _t(5, 19), "kind": "correction"}]
    w = (quality._epoch(_t(0, 20)), quality._epoch(_t(0, 21)))
    s = quality.signals([a, b, c, fix, old], runs, notes, w)
    assert (s["prs"], s["no_ci"], s["follow_ups"], s["few"]) == (3, 1, 1, False)
    assert s["red_first_push"] == 0.5
    assert (s["veto"], s["finding"], s["correction"], s["logic-error"]) == (1, 1, 0, 0)
    assert quality.signals([], [], [], w)["red_first_push"] is None


def test_windows_roll_back_in_weeks():
    ws = quality.windows(1_000_000, 2)
    assert ws == [(1_000_000 - 7 * 86400, 1_000_000), (1_000_000 - 14 * 86400, 1_000_000 - 7 * 86400),
                  (1_000_000 - 21 * 86400, 1_000_000 - 14 * 86400)]


def test_first_push_picks_earliest_run_not_smallest_sha():
    pr = _pr(1, _t(7), _t(12))
    runs = [_run("z", 8, "failure"), _run("a", 9, "success")]
    assert quality.first_push_red(pr, runs) is True


def test_first_push_run_window_edges():
    pr = _pr(1, "2026-10-20T08:00:00Z", "2026-10-20T12:00:00Z")
    early = {"headBranch": "b1", "headSha": "s", "createdAt": "2026-10-20T07:50:00Z", "conclusion": "failure",
             "event": "push"}
    assert quality.first_push_red(pr, [early]) is True            # exactly createdAt - 600
    early["createdAt"] = "2026-10-20T07:49:59Z"
    assert quality.first_push_red(pr, [early]) is None
    late = dict(early, createdAt="2026-10-20T12:00:01Z")
    assert quality.first_push_red(pr, [late]) is None             # after mergedAt


def test_windows_accept_a_length():
    assert quality.windows(1_000_000, 1, days=2) == [(1_000_000 - 2 * 86400, 1_000_000),
                                                     (1_000_000 - 4 * 86400, 1_000_000 - 2 * 86400)]


@pytest.mark.parametrize("url,repo", [
    ("https://github.com/acme/widget.git", "acme/widget"),
    ("https://github.com/acme/widget", "acme/widget"),
    ("https://github.com/acme/widget/", "acme/widget"),
    ("git@github.com:acme/widget.git", "acme/widget"),
    ("git@github.com:acme/widget", "acme/widget"),
    ("ssh://git@github.com/acme/widget.git", "acme/widget"),
    ("ssh://git@github.com/acme/widget", "acme/widget"),
    ("ssh://git@example.com/acme/widget", None),
    ("https://gitlab.com/acme/widget.git", None),
    ("git@example.com:acme/widget.git", None),
    ("", None),
])
def test_repo_of_parses_https_and_ssh(url, repo):
    assert quality.parse_remote(url) == repo
    ok = subprocess.CompletedProcess([], 0, url + "\n", "")
    assert quality.repo_of("/x", run=lambda *a, **k: ok) == repo


def test_repo_of_failure_is_none():
    def boom(*a, **k):
        raise subprocess.TimeoutExpired("git", 10)
    assert quality.repo_of("/x", run=boom) is None
    assert quality.repo_of("/x", run=lambda *a, **k: subprocess.CompletedProcess([], 128, "", "no")) is None


NOW = quality._epoch("2026-10-25T00:00:00Z")


def _proj(name, path, agents=("a",), agent="claude"):
    return SimpleNamespace(name=name, path=path, agents=list(agents), agent=agent)


class Gh:
    """A fake `run`: git origin by path, gh output by repo."""

    def __init__(self, origins, prs=None, runs=None, fail=(), prs_raw=None, runs_raw=None):
        self.origins, self.prs, self.runs, self.fail = origins, prs or {}, runs or {}, set(fail)
        self.prs_raw, self.runs_raw, self.calls = prs_raw or {}, runs_raw or {}, []

    def __call__(self, argv, **kw):
        self.calls.append((argv, kw))
        if argv[0] == "git":
            url = self.origins.get(argv[2])
            return subprocess.CompletedProcess(argv, 0 if url else 128, (url or "") + "\n", "")
        repo = argv[argv.index("--repo") + 1]
        if repo in self.fail:
            return subprocess.CompletedProcess(argv, 1, "", "gh: HTTP 404\nsecond line")
        if argv[1] == "pr":
            out = self.prs_raw.get(repo) or json.dumps(self.prs.get(repo, []))
        else:
            event = argv[argv.index("--event") + 1]
            out = self.runs_raw.get(repo) or json.dumps([r for r in self.runs.get(repo, [])
                                                         if r.get("event") == event])
        return subprocess.CompletedProcess(argv, 0, out, "")


def _merged(n, day, hour=12):
    return {"number": n, "createdAt": _t(1, day), "mergedAt": _t(hour, day), "title": "feat: x",
            "headRefName": f"b{n}", "files": [{"path": f"f{n}.py"}]}


def _runs_for(n, day, conclusion):
    return {"headBranch": f"b{n}", "headSha": f"s{n}", "createdAt": _t(2, day), "conclusion": conclusion,
            "event": "pull_request"}


def _five_prs():
    prs = [_merged(i, 20 + (i % 3)) for i in range(1, 6)]
    runs = [_runs_for(1, 20 + 1, "failure")] + [_runs_for(i, 20 + (i % 3), "success") for i in range(2, 6)]
    return prs, runs


def test_report_one_repo_failing_keeps_the_others(home, capsys):
    prs, runs = _five_prs()
    gh = Gh({"/a": "git@github.com:acme/one.git", "/b": "https://github.com/acme/two"},
            prs={"acme/one": prs}, runs={"acme/one": runs}, fail=["acme/two"])
    cfg = SimpleNamespace(projects=[_proj("alpha", "/a"), _proj("beta", "/b")])
    assert quality.report(cfg, run=gh, now=NOW) == 0
    out = capsys.readouterr().out.splitlines()
    alpha = next(x for x in out if x.startswith("alpha"))
    beta = next(x for x in out if x.startswith("beta"))
    assert "PRs 5" in alpha and "red first push 20%" in alpha and "flags: -" in alpha
    assert beta.split(None, 1)[1].startswith("no data: gh: HTTP 404  vetoes 0")
    pr_call = next(c for c in gh.calls if c[0][:3] == ["gh", "pr", "list"])
    assert pr_call[1]["timeout"] == 60 and "merged:>=2026-09-27" in pr_call[0]
    run_call = next(c for c in gh.calls if c[0][:3] == ["gh", "run", "list"])
    assert run_call[0][-1] == "headBranch,headSha,createdAt,conclusion,event"
    assert ">=2026-09-26" in run_call[0]
    events = [c[0][c[0].index("--event") + 1] for c in gh.calls if c[0][:3] == ["gh", "run", "list"]]
    assert sorted(events) == ["pull_request", "push"]


def test_projects_sharing_a_repo_report_once(home, capsys):
    prs, runs = _five_prs()
    gh = Gh({"/a": "https://github.com/acme/one", "/b": "https://github.com/acme/one", "/c": ""},
            prs={"acme/one": prs}, runs={"acme/one": runs})
    cfg = SimpleNamespace(projects=[_proj("zeta", "/b"), _proj("alpha", "/a"), _proj("idle", "/a", agents=[]),
                                    _proj("off", "/a", agent="none"), _proj("local", "/c")])
    quality.note("zeta", "veto", known=["zeta"], now=NOW - 86400)
    quality.note("alpha", "finding", known=["alpha"], now=NOW - 86400)
    assert quality.report(cfg, run=gh, now=NOW) == 0
    out = capsys.readouterr().out.splitlines()
    rows = [x for x in out if x.startswith("alpha+zeta")]
    assert len(rows) == 1 and "vetoes 1" in rows[0] and "findings 1" in rows[0]
    assert sum(1 for c in gh.calls if c[0][:3] == ["gh", "pr", "list"]) == 1
    assert out[-1].startswith("local  no GitHub repository  vetoes 0")
    assert not any(x.startswith(("idle", "off")) for x in out)


def test_report_json_shape(home, capsys):
    prs, runs = _five_prs()
    gh = Gh({"/a": "https://github.com/acme/one", "/b": "https://github.com/acme/two", "/c": ""},
            prs={"acme/one": prs}, runs={"acme/one": runs}, fail=["acme/two"])
    cfg = SimpleNamespace(projects=[_proj("alpha", "/a"), _proj("beta", "/b"), _proj("local", "/c")])
    assert quality.report(cfg, weeks=3, as_json=True, run=gh, now=NOW) == 0
    d = json.loads(capsys.readouterr().out)
    assert d["window"] == ["2026-10-18T00:00:00Z", "2026-10-25T00:00:00Z"]
    a = d["projects"]["alpha"]
    assert a["repo"] == "acme/one" and a["partial"] is False and a["flags"] == []
    assert a["current"]["prs"] == 5 and len(a["previous"]) == 3
    assert d["projects"]["beta"]["error"] == "gh: HTTP 404" and d["projects"]["beta"]["flags"] == []
    assert d["no_repo"]["local"] == {"notes": {"veto": 0, "finding": 0, "logic-error": 0, "correction": 0},
                                     "flags": []}


def test_report_partial_when_gh_limit_reached(home, capsys):
    prs, runs = _five_prs()
    full = [dict(prs[0], number=1000 + i) for i in range(500)]
    gh = Gh({"/a": "https://github.com/acme/one"}, prs={"acme/one": full}, runs={"acme/one": runs})
    cfg = SimpleNamespace(projects=[_proj("alpha", "/a")])
    quality.note("alpha", "logic-error", known=["alpha"], now=NOW - 86400)
    quality.report(cfg, as_json=True, run=gh, now=NOW)
    a = json.loads(capsys.readouterr().out)["projects"]["alpha"]
    assert a["partial"] is True and a["flags"] == ["ACT"]
    quality.report(cfg, run=gh, now=NOW)
    row = capsys.readouterr().out
    assert "partial (gh limit reached)" in row and "flags: ACT" in row
    many_runs = Gh({"/a": "https://github.com/acme/one"}, prs={"acme/one": prs},
                   runs={"acme/one": [runs[0]] * 1000})
    quality.report(cfg, as_json=True, run=many_runs, now=NOW)
    assert json.loads(capsys.readouterr().out)["projects"]["alpha"]["partial"] is True


def test_collect_errors_are_one_line(home):
    assert quality.collect("acme/one", 0, run=lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError("gh"))
                           ).startswith("gh unavailable")
    bad = Gh({}, prs_raw={"acme/one": "not json"})
    assert "\n" not in quality.collect("acme/one", 0, run=bad)
    assert isinstance(quality.collect("acme/one", 0, run=bad), str)


def test_collect_timeout_gives_error_text():
    def slow(*a, **k):
        raise subprocess.TimeoutExpired("gh", 60)
    assert quality.collect("acme/one", 0, run=slow) == "gh timed out"


def test_odd_data_in_one_repo_does_not_hide_the_other(home, capsys):
    prs, runs = _five_prs()
    odd = dict(prs[0], files=5)
    gh = Gh({"/a": "https://github.com/acme/one", "/b": "https://github.com/acme/two"},
            prs={"acme/one": [odd] + prs[1:], "acme/two": prs}, runs={"acme/one": runs, "acme/two": runs})
    cfg = SimpleNamespace(projects=[_proj("alpha", "/a"), _proj("beta", "/b")])
    quality.report(cfg, as_json=True, run=gh, now=NOW)
    d = json.loads(capsys.readouterr().out)["projects"]
    assert "error" in d["alpha"] and "\n" not in d["alpha"]["error"] and d["beta"]["current"]["prs"] == 5
    quality.report(cfg, run=gh, now=NOW)
    out = capsys.readouterr().out
    assert "alpha  no data:" in out


def test_previous_rates_each_have_a_percent_sign(home, capsys):
    prev = [_sig(4, red_first_push=0.11), _sig(1, red_first_push=None, few=True), _sig(3, red_first_push=0.0)]
    row = quality._row("alpha", _sig(4, red_first_push=0.2), prev, [], False)
    assert "red first push 20% (prev 11%/few/0%)" in row


def test_cli_rejects_bad_days_and_weeks(home, write_config, capsys):
    from herdr_kit import cli
    write_config('[[project]]\nname = "alpha"\npath = "%s"\n' % home)
    for argv in (["--days", "0"], ["--weeks", "-1"], ["--days", "x"]):
        with pytest.raises(SystemExit) as e:
            cli.main(["quality", "report"] + argv)
        assert e.value.code == 2
    assert cli.main(["quality", "report", "--json", "--weeks", "0"]) == 0


def test_cli_report(home, write_config, capsys):
    from herdr_kit import cli
    write_config('[[project]]\nname = "alpha"\npath = "%s"\n' % home)
    assert cli.main(["quality", "report", "--json", "--days", "3", "--weeks", "1"]) == 0
    assert "window" in json.loads(capsys.readouterr().out)


def test_gh_error_keeps_notes_and_act(home, capsys):
    gh = Gh({"/a": "https://github.com/acme/one"}, fail=["acme/one"])
    cfg = SimpleNamespace(projects=[_proj("alpha", "/a")])
    quality.note("alpha", "logic-error", known=["alpha"], now=NOW - 86400)
    quality.note("alpha", "veto", known=["alpha"], now=NOW - 20 * 86400)       # an earlier window: not counted
    quality.report(cfg, run=gh, now=NOW)
    assert capsys.readouterr().out.splitlines()[-1] == (
        "alpha  no data: gh: HTTP 404  vetoes 0  findings 0  logic errors 1  corrections 0  flags: ACT")
    quality.report(cfg, as_json=True, run=gh, now=NOW)
    a = json.loads(capsys.readouterr().out)["projects"]["alpha"]
    assert a["error"] == "gh: HTTP 404" and a["flags"] == ["ACT"] and a["notes"]["logic-error"] == 1


def test_exception_row_keeps_notes_and_act(home, capsys):
    prs, runs = _five_prs()
    gh = Gh({"/a": "https://github.com/acme/one"}, prs={"acme/one": [dict(prs[0], files=5)] + prs[1:]})
    cfg = SimpleNamespace(projects=[_proj("alpha", "/a")])
    quality.note("alpha", "correction", known=["alpha"], now=NOW - 86400)
    quality.report(cfg, as_json=True, run=gh, now=NOW)
    a = json.loads(capsys.readouterr().out)["projects"]["alpha"]
    assert "error" in a and a["flags"] == ["ACT"] and a["notes"]["correction"] == 1


def test_repoless_and_agentless_projects_show_their_notes(home, capsys):
    gh = Gh({"/c": ""})
    cfg = SimpleNamespace(projects=[_proj("local", "/c"), _proj("idle", "/c", agents=[]),
                                    _proj("quiet", "/c", agent="none"), _proj("calm", "/c", agents=[])])
    quality.note("local", "logic-error", known=["local"], now=NOW - 86400)
    quality.note("idle", "finding", known=["idle"], now=NOW - 10 * 86400)
    quality.report(cfg, run=gh, now=NOW)
    out = capsys.readouterr().out.splitlines()
    assert "local  no GitHub repository  vetoes 0  findings 0  logic errors 1  corrections 0  flags: ACT" in out
    assert "idle  no agents  vetoes 0  findings 0  logic errors 0  corrections 0  flags: -" in out
    assert not any(x.startswith(("quiet", "calm")) for x in out)
    quality.report(cfg, as_json=True, run=gh, now=NOW)
    d = json.loads(capsys.readouterr().out)
    assert d["no_repo"]["local"]["flags"] == ["ACT"] and list(d["no_agents"]) == ["idle"]


def test_runs_start_a_day_before_the_earliest_pr(home, capsys):
    old = dict(_merged(1, 20), createdAt="2026-09-01T10:00:00Z")
    gh = Gh({"/a": "https://github.com/acme/one"}, prs={"acme/one": [old]})
    quality.report(SimpleNamespace(projects=[_proj("alpha", "/a")]), run=gh, now=NOW)
    runs = [c[0] for c in gh.calls if c[0][:3] == ["gh", "run", "list"]]
    assert runs and all(">=2026-08-31" in r for r in runs)
    assert all("merged:>=2026-09-27" in c[0] for c in gh.calls if c[0][:3] == ["gh", "pr", "list"])


def test_cli_note_and_report_argument_errors(home, write_config, capsys):
    from herdr_kit import cli
    write_config('[[project]]\nname = "alpha"\npath = "%s"\n' % home)
    with pytest.raises(SystemExit):
        cli.main(["quality", "note"])
    assert "note needs <project> <kind>" in capsys.readouterr().err
    for argv in (["note"], ["note", "alpha"], ["report", "alpha"], ["note", "alpha", "veto", "--pr", "x"]):
        with pytest.raises(SystemExit) as e:
            cli.main(["quality"] + argv)
        assert e.value.code == 2
    assert cli.main(["quality", "note", "alpha", "veto", "--pr", "7"]) == 0
    assert json.loads(capsys.readouterr().out)["pr"] == "7"
