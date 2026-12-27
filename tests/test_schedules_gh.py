# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The scheduled-workflow source's GitHub reads: each call is on the read-only list, an answer of another shape is
GhError, and nothing of the answer is trusted as a path (no real gh)."""
import base64

import pytest

from herdr_kit import alarmbridge as ab, repohygiene as rh, schedules as sch

SHA = "a" * 40
FILES = "api repos/acme/widgets/contents/.github/workflows"


def fake(answer):
    calls = []

    def run(args):
        ab.check_read_only(args)
        calls.append(" ".join(args))
        if isinstance(answer, Exception):
            raise answer
        return answer

    return run, calls


def entry(name, sha=SHA, kind="file"):
    return {"name": name, "sha": sha, "type": kind, "path": f".github/workflows/{name}"}


def test_workflow_files_lists_yaml_files_by_blob_sha():
    run, calls = fake([entry("nightly.yml"), entry("b.yaml", "b" * 40), entry("README.md"), entry("sub", kind="dir"),
                       entry("x y.yml")])
    assert sch.workflow_files(run, "acme/widgets") == {"nightly.yml": SHA, "b.yaml": "b" * 40}
    assert calls == [FILES]


def test_workflow_files_of_a_repository_without_any_is_empty():
    run, _ = fake(rh.GhError("gh api: exit 1: Not Found (HTTP 404)"))
    assert sch.workflow_files(run, "acme/widgets") == {}


def test_blob_text_refuses_a_file_larger_than_any_workflow():
    content = base64.encodebytes(b"#" * (sch.MAX_FILE + 1)).decode()
    run, _ = fake({"encoding": "base64", "content": content})
    with pytest.raises(rh.GhError, match="too large"):
        sch.blob_text(run, "acme/widgets", SHA)


def test_blob_text_decodes_base64():
    run, calls = fake({"encoding": "base64", "content": base64.encodebytes("on:\n  schedule: ż\n".encode()).decode()})
    assert sch.blob_text(run, "acme/widgets", SHA) == "on:\n  schedule: ż\n"
    assert calls == [f"api repos/acme/widgets/git/blobs/{SHA}"]


def test_workflow_gives_id_and_state():
    run, calls = fake({"id": 11, "state": "active", "name": "x"})
    assert sch.workflow(run, "acme/widgets", "nightly.yml") == {"id": 11, "state": "active"}
    assert calls == ["api repos/acme/widgets/actions/workflows/nightly.yml"]


def test_scheduled_runs_have_the_shape_of_recent_runs():
    run, calls = fake({"total_count": 1, "workflow_runs": [
        {"id": 5, "run_attempt": 2, "event": "schedule", "status": "completed", "conclusion": "failure",
         "actor": {"login": "Alice"}, "triggering_actor": None, "run_started_at": "2027-01-15T08:00:00Z",
         "created_at": "2027-01-15T07:00:00Z", "updated_at": "2027-01-15T08:10:00Z"}]})
    assert sch.scheduled_runs(run, "acme/widgets", 11) == [
        {"id": 5, "attempt": 2, "event": "schedule", "status": "completed", "conclusion": "failure", "actor": "alice",
         "started": 1_800_000_000.0, "updated": 1_800_000_600.0, "created": 1_800_000_000.0 - 3600}]
    assert calls == ["api repos/acme/widgets/actions/workflows/11/runs?event=schedule&per_page=20"]


def test_run_jobs_give_name_and_conclusion():
    run, calls = fake({"total_count": 2, "jobs": [{"name": "Nightly (x)", "conclusion": "skipped"},
                                                  {"name": "b", "conclusion": None}]})
    assert sch.run_jobs(run, "acme/widgets", 5) == [{"name": "Nightly (x)", "conclusion": "skipped"},
                                                   {"name": "b", "conclusion": None}]
    assert calls == ["api repos/acme/widgets/actions/runs/5/jobs?per_page=100"]


@pytest.mark.parametrize("call, answer", [
    (lambda run: sch.workflow_files(run, "acme/widgets"), {"message": "x"}),
    (lambda run: sch.workflow_files(run, "acme/widgets"), [entry("a.yml", sha="HEAD")]),
    (lambda run: sch.workflow_files(run, "acme/widgets"), [{"name": "a.yml"}]),
    (lambda run: sch.blob_text(run, "acme/widgets", SHA), {"encoding": "utf-8", "content": "x"}),
    (lambda run: sch.blob_text(run, "acme/widgets", SHA), {"encoding": "base64", "content": 5}),
    (lambda run: sch.blob_text(run, "acme/widgets", SHA), []),
    (lambda run: sch.workflow(run, "acme/widgets", "a.yml"), {"id": "11", "state": "active"}),
    (lambda run: sch.workflow(run, "acme/widgets", "a.yml"), {"id": 11}),
    (lambda run: sch.scheduled_runs(run, "acme/widgets", 11), {"runs": []}),
    (lambda run: sch.run_jobs(run, "acme/widgets", 5), {"jobs": [{"conclusion": "success"}]}),
    (lambda run: sch.run_jobs(run, "acme/widgets", 5), None),
])
def test_an_answer_of_another_shape_is_an_error(call, answer):
    run, _ = fake(answer)
    with pytest.raises(rh.GhError):
        call(run)


def test_a_failed_read_that_is_not_404_is_an_error():
    run, _ = fake(rh.GhError("gh api: exit 1: HTTP 502"))
    with pytest.raises(rh.GhError, match="502"):
        sch.workflow_files(run, "acme/widgets")


@pytest.mark.parametrize("call", [
    lambda run: sch.blob_text(run, "acme/widgets", "HEAD"),
    lambda run: sch.workflow(run, "acme/widgets", ".."),
])
def test_a_name_that_is_no_name_never_reaches_gh(call):
    run, calls = fake({})
    with pytest.raises(rh.GhError, match="not read-only"):
        call(run)
    assert calls == []


def test_hostile_file_names_reach_no_call():
    bad = ["../x.yml", "a;b.yml", "a b.yml", "a\nb.yml", "a$(x).yml", "zażółć.yml", "a" * 200 + ".yml", "a.yml/../b.yml",
           "a?b.yml", "a&b.yml", ".yml"]
    run, calls = fake([entry(name) for name in bad] + [entry("ok.yml")])
    assert list(sch.workflow_files(run, "acme/widgets")) == ["ok.yml"]
    for name in bad:
        with pytest.raises(rh.GhError, match="not read-only"):
            ab.check_read_only(["api", f"repos/acme/widgets/actions/workflows/{name}"])


def test_the_jobs_of_a_run_with_more_than_one_page_are_not_judged():
    run, _ = fake({"total_count": 101, "jobs": [{"name": "nightly", "conclusion": "skipped"}] * 100})
    assert sch.run_jobs(run, "acme/widgets", 5) == []
