# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT
"""The scheduled-workflow source inside the alarm bridge: records, baseline, wakes, ends and what a failed read leaves
(no real gh, no real inbox)."""
import base64
import hashlib
import re

import pytest

from herdr_kit import alarmbridge as ab, config, repohygiene as rh, schedules
from test_alarmbridge_tick import H, NOW, World, issue, make_cfg, ts

REPO = "acme/widgets"
KEY = f"schedule:{REPO}:nightly.yml"
DAY = 24 * H
BEFORE = NOW - DAY - 60                # the first read; NOW is one `every_hours` later
DAILY = "on:\n  schedule:\n    - cron: '0 1 * * *'\n"
SCHEDULE_CALL = re.compile(r"contents/|git/blobs/|actions/workflows/[\w.-]+\.ya?ml|event=schedule|/jobs\?")


def srun(run_id, conclusion="success", at=NOW - H, event="schedule", attempt=1, status="completed", login="alice"):
    return {"id": run_id, "run_attempt": attempt, "event": event, "status": status,
            "conclusion": conclusion if status == "completed" else None, "actor": {"login": login},
            "triggering_actor": {"login": login}, "run_started_at": ts(at), "created_at": ts(at),
            "updated_at": ts(at + 600)}


def green_history():
    return [srun(2, at=BEFORE - H), srun(1, at=BEFORE - DAY)]


def two_reds():
    return [srun(4, "failure", NOW - H), srun(3, "failure", BEFORE - H)]


class SWorld(World):
    """World with workflow files: `files` {repo: {file: text}}, `runs_of` {(repo, file): [scheduled run]}, `states`,
    `jobs` {run id: [(name, conclusion)]}; `broken` holds substrings of calls that fail with `error`."""

    def __init__(self, tmp_path, monkeypatch, files=None, issues=(), **kw):
        kw.setdefault("repos", ("widgets",))
        super().__init__(tmp_path, monkeypatch, issues, **kw)
        ab.save_state(self.path, {"last_run": BEFORE - H, "alarms": {},      # the bridge's own baseline is taken
                                  "baseline": {"acme": {"done": BEFORE - H, "count": 0, "backlog": 0}}})
        self.files = {REPO: {"nightly.yml": DAILY}} if files is None else files
        self.runs_of, self.states, self.jobs, self.broken, self.ids = {}, {}, {}, set(), {}
        self.actions_off = set()                 # repositories whose Actions are turned off
        self.error = "gh api: exit 1: HTTP 502"

    def wf_id(self, repo, file):
        return self.ids.setdefault((repo, file), 100 + len(self.ids))

    def of(self, repo, wf_id):
        return next(file for (r, file), i in self.ids.items() if r == repo and i == wf_id)

    def run(self, args):
        ab.check_read_only(args)
        line = " ".join(args)
        if any(part in line for part in self.broken):
            self.calls.append(line)
            raise rh.GhError(self.error)
        answer = self.answer_schedule(line)
        if answer is None:
            return super().run(args)
        self.calls.append(line)
        return answer

    def answer_schedule(self, line):
        repo = r"api repos/([\w.-]+/[\w.-]+)"
        if m := re.fullmatch(rf"{repo}/actions/permissions", line):
            return {"enabled": m[1] not in self.actions_off}
        if re.fullmatch(rf"{repo}/contents", line):
            return [{"name": "README.md", "type": "file", "sha": "0" * 40}]
        if m := re.fullmatch(rf"{repo}/contents/\.github/workflows", line):
            return [{"name": f, "type": "file", "sha": hashlib.sha1(t.encode()).hexdigest()}
                    for f, t in self.files.get(m[1], {}).items()]
        if m := re.fullmatch(rf"{repo}/git/blobs/([0-9a-f]{{40}})", line):
            text = next(t for t in self.files[m[1]].values() if hashlib.sha1(t.encode()).hexdigest() == m[2])
            return {"encoding": "base64", "content": base64.encodebytes(text.encode()).decode()}
        if m := re.fullmatch(rf"{repo}/actions/workflows/([\w.-]+\.ya?ml)", line):
            return {"id": self.wf_id(m[1], m[2]), "state": self.states.get((m[1], m[2]), "active")}
        if m := re.fullmatch(rf"{repo}/actions/workflows/(\d+)/runs\?event=schedule&per_page=20", line):
            return {"total_count": 0, "workflow_runs": self.runs_of.get((m[1], self.of(m[1], int(m[2]))), [])}
        if m := re.fullmatch(rf"{repo}/actions/runs/(\d+)/jobs\?per_page=100", line):
            return {"jobs": [{"name": n, "conclusion": c} for n, c in self.jobs.get(int(m[2]), [("nightly", "success")])]}
        return None

    def set_runs(self, runs, file="nightly.yml", repo=REPO):
        self.runs_of[(repo, file)] = list(runs)

    def schedule_calls(self):
        calls, self.calls = self.calls, []
        return [c for c in calls if SCHEDULE_CALL.search(c)]


def cfg(schedule=None, **kw):
    own = {**config.alarm_bridge_schedule_defaults(), "enabled": True, **(schedule or {})}
    return make_cfg(schedule=own, **kw)


def seeded(tmp_path, monkeypatch, files=None, **kw):
    """A world whose first (baseline) read, a day before NOW, found green workflows."""
    w = SWorld(tmp_path, monkeypatch, files, **kw)
    for repo, mine in w.files.items():
        for file in mine:
            w.set_runs(green_history(), file, repo)
    w.tick(cfg(), BEFORE)
    assert w.sent == [] and w.state()["alarms"] == {}
    w.schedule_calls()
    return w


def schedule_alarms(w):
    return {k: r for k, r in w.state()["alarms"].items() if r["kind"] == "schedule"}


def test_two_red_runs_wake_the_owner_once(tmp_path, monkeypatch):
    w = seeded(tmp_path, monkeypatch)
    w.set_runs(two_reds())
    w.tick(cfg())
    (to, body, _), = w.sent
    assert to == "sess/agent-a" and f"acme/widgets nightly.yml red: https://github.com/{REPO}/actions/runs/4" in body
    assert f"key {KEY}" in body
    rec = w.rec(KEY)
    assert (rec["kind"], rec["reason"], rec["backlog"], rec["run_ids"]) == ("schedule", "red", False, [4, 3])
    w.schedule_calls()
    w.tick(cfg(), NOW + H / 2)
    assert w.schedule_calls() == [] and len(w.sent) == 1          # within `every_hours` the source is not read


def test_what_the_first_read_finds_is_backlog(tmp_path, monkeypatch):
    w = SWorld(tmp_path, monkeypatch, {REPO: {"nightly.yml": DAILY, "other.yml": DAILY}})
    w.set_runs([srun(4, "failure", BEFORE - H), srun(3, "failure", BEFORE - DAY)])
    w.set_runs(green_history(), "other.yml")
    w.tick(cfg(), BEFORE)
    assert w.rec(KEY)["backlog"] is True
    w.set_runs([srun(9, "failure", NOW - H), srun(8, "failure", NOW - 2 * H)], "other.yml")
    w.set_runs([srun(4, "failure", NOW - H), srun(3, "failure", BEFORE - DAY)])
    w.tick(cfg())
    assert w.rec(f"schedule:{REPO}:other.yml")["backlog"] is False


def test_a_later_success_ends_the_alarm(tmp_path, monkeypatch):
    w = seeded(tmp_path, monkeypatch)
    w.set_runs(two_reds())
    w.tick(cfg())
    w.set_runs([srun(5, "success", NOW + DAY - H), *two_reds()])
    w.tick(cfg(), NOW + DAY)
    assert w.rec(KEY)["fixed"] == NOW + DAY - H + 600
    assert [e["key"] for e in w.actions("alarm_fixed")] == [KEY]


def test_a_dispatch_success_ends_it_and_the_same_reds_do_not_reopen_it(tmp_path, monkeypatch):
    w = seeded(tmp_path, monkeypatch)
    w.set_runs(two_reds())
    w.tick(cfg())
    wf = w.wf_id(REPO, "nightly.yml")
    w.runs[(REPO, wf)] = [srun(5, "success", NOW + H, event="workflow_dispatch")]
    for day in (1, 2, 3):            # the schedule runs each day, but its runs are cancelled: nothing new is red
        w.set_runs([srun(5 + day, "cancelled", NOW + day * DAY - H), *two_reds()])
        w.tick(cfg(), NOW + day * DAY)
        assert w.rec(KEY)["fixed"] == NOW + H + 600
    assert len(w.sent) == 1


def test_another_reason_of_an_open_alarm_is_a_recurrence_without_a_new_wake(tmp_path, monkeypatch):
    w = seeded(tmp_path, monkeypatch)
    w.set_runs(green_history())                        # nothing ran since: missed
    w.tick(cfg())
    assert w.rec(KEY)["reason"] == "missed"
    assert w.rec(KEY)["url"] == f"https://github.com/{REPO}/actions/workflows/nightly.yml"
    w.set_runs([srun(8, "failure", NOW + DAY - H), srun(7, "failure", NOW + DAY - 2 * H), *green_history()])
    w.tick(cfg(rewake_minutes=10 ** 6, escalate_minutes=10 ** 7), NOW + DAY)
    rec = w.rec(KEY)
    assert (rec["fixed"], rec["reason"], rec["recurrences"]) == (None, "red", 1)
    assert len(w.sent) == 1


def test_a_workflow_skipped_by_every_reason_is_not_read(tmp_path, monkeypatch):
    w = SWorld(tmp_path, monkeypatch)
    w.set_runs(two_reds())
    w.tick(cfg({"skip": [{"repo": "acme/*"}]}))
    assert w.schedule_calls() == [] and schedule_alarms(w) == {}


def test_a_new_blob_with_the_same_cron_lines_keeps_since(tmp_path, monkeypatch):
    w = seeded(tmp_path, monkeypatch)
    since = lambda: w.state()["schedule"]["files"][REPO]["nightly.yml"]["since"]   # noqa: E731
    assert since() == 0
    w.files[REPO]["nightly.yml"] = DAILY + "jobs: {}\n"
    w.set_runs([srun(5, at=NOW - H)])
    w.tick(cfg())
    assert since() == 0
    w.files[REPO]["nightly.yml"] = DAILY.replace("0 1", "0 2")
    w.tick(cfg(), NOW + DAY)
    assert since() == NOW + DAY
    assert schedule_alarms(w) == {}                    # fires before the new lines were seen are not expected


def test_a_green_workflow_without_a_main_job_is_listed(tmp_path, monkeypatch):
    w = seeded(tmp_path, monkeypatch, {REPO: {"nightly.yml": DAILY, "one-job.yml": DAILY}})
    w.set_runs([srun(5, at=NOW - H)])
    w.set_runs([srun(6, at=NOW - H)], "one-job.yml")
    w.jobs[5] = [("lint", "success"), ("build", "success")]
    w.jobs[6] = [("lint", "success")]          # skipping the only job skips the whole run: the other rule sees it
    assert w.tick(cfg())["no_main_job"] == [f"{REPO}:nightly.yml"]


def test_a_run_source_gets_no_red_but_still_missed(tmp_path, monkeypatch):
    key = f"schedule:{REPO}:deploy-prod.yml"
    w = SWorld(tmp_path, monkeypatch, {REPO: {"deploy-prod.yml": DAILY}})
    w.workflows = {REPO: [{"id": 100, "name": "Deploy", "path": ".github/workflows/deploy-prod.yml"}]}
    w.ids[(REPO, "deploy-prod.yml")] = 100
    w.set_runs(two_reds(), "deploy-prod.yml")
    w.tick(cfg())
    assert key not in w.state()["alarms"]
    w.set_runs([srun(3, "failure", BEFORE - H)], "deploy-prod.yml")
    w.tick(cfg(), NOW + DAY)
    assert w.rec(key)["reason"] == "missed"


def test_an_issue_that_names_the_run_joins_it(tmp_path, monkeypatch):
    w = seeded(tmp_path, monkeypatch)
    w.set_runs(two_reds())
    w.issues = [issue(7, body=f"https://github.com/{REPO}/actions/runs/4")]
    w.tick(cfg())
    assert len(w.sent) == 1
    assert {w.rec(KEY)["linked"], w.rec(f"issue:{REPO}#7")["linked"]} & {KEY, f"issue:{REPO}#7"}


def test_a_backlog_record_does_not_join_a_live_issue(tmp_path, monkeypatch):
    w = SWorld(tmp_path, monkeypatch, issues=[issue(7, body=f"https://github.com/{REPO}/actions/runs/4")])
    w.set_runs([srun(4, "failure", NOW - H), srun(3, "failure", NOW - DAY)])
    w.tick(cfg())
    assert w.rec(KEY)["backlog"] is True and w.rec(f"issue:{REPO}#7")["backlog"] is False
    assert w.rec(KEY)["linked"] is None and w.rec(f"issue:{REPO}#7")["linked"] is None


def test_a_failed_read_changes_nothing(tmp_path, monkeypatch):
    w = seeded(tmp_path, monkeypatch)
    w.set_runs(two_reds())
    w.tick(cfg())
    before = w.rec(KEY)
    w.broken = {"event=schedule"}
    res = w.tick(cfg(), NOW + DAY)
    assert any("502" in f for f in res["failed"])
    assert {k: w.rec(KEY)[k] for k in ("reason", "run_ids", "fixed", "recurrences")} == \
        {k: before[k] for k in ("reason", "run_ids", "fixed", "recurrences")}
    w.broken = {"contents/"}
    w.tick(cfg(), NOW + 2 * DAY)
    assert KEY in w.state()["alarms"] and w.actions("alarm_dropped") == []


def test_a_rate_limit_leaves_the_source_to_be_read_again(tmp_path, monkeypatch):
    w = seeded(tmp_path, monkeypatch)
    w.set_runs(two_reds())
    w.broken, w.error = {"contents/"}, "gh api: exit 1: HTTP 403: API rate limit exceeded"
    w.tick(cfg())
    assert w.state()["schedule"]["at"] == BEFORE
    w.broken = set()
    w.tick(cfg(), NOW + H)
    assert w.rec(KEY)["reason"] == "red"


def test_a_removed_file_and_a_disabled_workflow_end_their_alarm(tmp_path, monkeypatch):
    w = seeded(tmp_path, monkeypatch, {REPO: {"nightly.yml": DAILY, "other.yml": DAILY}})
    w.set_runs(two_reds())
    w.set_runs(two_reds(), "other.yml")
    w.tick(cfg())
    assert len(schedule_alarms(w)) == 2
    del w.files[REPO]["nightly.yml"]
    w.states[(REPO, "other.yml")] = "disabled_manually"
    w.tick(cfg(), NOW + DAY)
    assert schedule_alarms(w) == {}
    assert sorted(e["reason"] for e in w.actions("alarm_dropped")) == ["disabled", "workflow gone"]


def test_a_renamed_file_expects_no_fire_before_it_was_seen(tmp_path, monkeypatch):
    w = seeded(tmp_path, monkeypatch)
    w.set_runs(green_history())
    w.tick(cfg())
    assert w.rec(KEY)["reason"] == "missed"
    w.files[REPO] = {"renamed.yml": DAILY}
    w.tick(cfg(), NOW + DAY)
    assert schedule_alarms(w) == {}


def test_a_stale_alarm_is_not_reopened_until_it_was_fixed(tmp_path, monkeypatch):
    w = seeded(tmp_path, monkeypatch)
    w.set_runs(two_reds())
    c = cfg(max_age_days=1)
    w.tick(c)
    w.set_runs([srun(6, "failure", NOW + DAY), *two_reds()])
    w.tick(c, NOW + DAY + H)
    assert w.rec(KEY)["closed"] == "stale"
    w.tick(c, NOW + 3 * DAY)
    assert w.rec(KEY)["closed"] == "stale" and len(w.sent) == 1
    w.set_runs([srun(7, "success", NOW + 4 * DAY), *two_reds()])
    w.tick(c, NOW + 4 * DAY + H)
    assert KEY not in w.state()["alarms"]
    w.set_runs([srun(9, "failure", NOW + 5 * DAY), srun(8, "failure", NOW + 5 * DAY - H)])
    w.tick(c, NOW + 5 * DAY + H)
    assert w.rec(KEY)["run_ids"] == [9, 8]


def test_turning_the_source_off_ends_its_alarms_and_forgets_its_state(tmp_path, monkeypatch):
    w = seeded(tmp_path, monkeypatch)
    w.set_runs(two_reds())
    w.tick(cfg())
    w.tick(cfg({"enabled": False}), NOW + H)
    assert schedule_alarms(w) == {} and "schedule" not in w.state()
    assert [e["reason"] for e in w.actions("alarm_dropped")] == ["source off"]


def test_a_source_that_is_off_reads_no_workflow_file_and_keeps_no_state(tmp_path, monkeypatch):
    w = SWorld(tmp_path, monkeypatch)
    w.set_runs(two_reds())
    w.tick(cfg({"enabled": False}))
    assert w.schedule_calls() == [] and "schedule" not in w.state()


def test_a_dry_run_leaves_a_source_that_is_off_unread(tmp_path, monkeypatch):
    w = SWorld(tmp_path, monkeypatch)
    w.set_runs(two_reds())
    res = w.tick(cfg({"enabled": False}), dry_run=True)
    assert w.schedule_calls() == [] and res["sent"] == []


def test_a_dry_run_with_schedule_reads_the_source_while_it_is_off_and_writes_nothing(tmp_path, monkeypatch):
    w = SWorld(tmp_path, monkeypatch)
    w.set_runs(two_reds())
    before = w.path.read_text()
    res = w.tick(cfg({"enabled": False}, enabled=False), dry_run=True, with_schedule=True)
    assert [m["keys"] for m in res["sent"]] == [[KEY]] and w.path.read_text() == before and w.sent == []


def test_without_a_repository_list_the_source_is_not_stamped_as_read(tmp_path, monkeypatch):
    w = seeded(tmp_path, monkeypatch)
    w.fail_list = True
    w.tick(cfg())
    assert w.state()["schedule"]["at"] == BEFORE


def red_and_woken(tmp_path, monkeypatch, c=None):
    """A red alarm woken at NOW."""
    w = seeded(tmp_path, monkeypatch)
    w.set_runs(two_reds())
    w.tick(c or cfg())
    assert len(w.sent) == 1
    w.schedule_calls()
    return w, w.wf_id(REPO, "nightly.yml")


def test_a_dispatch_by_a_person_stops_the_rewake(tmp_path, monkeypatch):
    w, wf = red_and_woken(tmp_path, monkeypatch)
    w.runs[(REPO, wf)] = [srun(5, at=NOW + H / 2, event="workflow_dispatch", status="in_progress")]
    w.tick(cfg(), NOW + H)
    assert w.rec(KEY)["reacted"]["how"] == "dispatch" and len(w.sent) == 1
    assert [e["key"] for e in w.actions("alarm_reacted")] == [KEY]


def test_a_successful_dispatch_fixes_it_before_the_escalation(tmp_path, monkeypatch):
    w, wf = red_and_woken(tmp_path, monkeypatch)
    w.runs[(REPO, wf)] = [srun(5, at=NOW + H, event="workflow_dispatch", login="github-actions[bot]")]
    w.tick(cfg(), NOW + 2 * H)
    assert w.rec(KEY)["fixed"] == NOW + H + 600 and len(w.sent) == 1


def test_runs_that_cannot_be_read_hold_the_rewake_until_they_can(tmp_path, monkeypatch):
    w, _ = red_and_woken(tmp_path, monkeypatch)
    w.broken = {"runs?branch="}
    res = w.tick(cfg(), NOW + H)
    assert len(w.sent) == 1 and any("502" in f for f in res["failed"])
    w.broken = set()
    w.tick(cfg(), NOW + H + 600)
    assert len(w.sent) == 2 and w.sent[1][1].startswith("[wake:ALARM] again:")


def test_nothing_is_read_again_while_no_rewake_is_due(tmp_path, monkeypatch):
    w, _ = red_and_woken(tmp_path, monkeypatch)
    w.tick(cfg(), NOW + H / 2)
    assert w.schedule_calls() == []


def test_a_schedule_alarm_can_be_acked(tmp_path, monkeypatch):
    w, _ = red_and_woken(tmp_path, monkeypatch)
    assert ab.ack(cfg(), KEY, "agent-a", now=NOW + 60, path=w.path) == "acked"
    w.tick(cfg(), NOW + H)
    assert len(w.sent) == 1


QUIET = {"rewake_minutes": 10 ** 6, "escalate_minutes": 10 ** 7}
LIMIT = "gh api: exit 1: HTTP 403: API rate limit exceeded"


def test_an_old_green_run_does_not_fix_the_red_that_followed_a_skipped_alarm(tmp_path, monkeypatch):
    w = seeded(tmp_path, monkeypatch)
    greens = [srun(6, at=NOW - H), srun(5, at=NOW - 2 * H)]
    w.jobs[6] = w.jobs[5] = [("nightly", "skipped"), ("setup", "success")]
    w.set_runs(greens)
    w.tick(cfg())
    assert w.rec(KEY)["reason"] == "skipped"
    wf = w.wf_id(REPO, "nightly.yml")
    reds = [srun(8, "failure", NOW + DAY - H), srun(7, "failure", NOW + DAY - 2 * H)]
    w.set_runs([*reds, *greens])
    w.runs[(REPO, wf)] = [*reds, *greens]           # the read before the escalation sees every run of the branch
    w.tick(cfg(), NOW + DAY)
    assert (w.rec(KEY)["reason"], w.rec(KEY)["fixed"]) == ("red", None)
    rerun = srun(8, "success", NOW + DAY + H, attempt=2)
    w.set_runs([srun(9, at=NOW + 2 * DAY - H), rerun, reds[1], *greens])
    w.tick(cfg(), NOW + 2 * DAY)
    assert w.rec(KEY)["fixed"] == NOW + DAY + H + 600


def test_a_rate_limit_in_the_source_holds_back_no_other_alarm(tmp_path, monkeypatch):
    w = seeded(tmp_path, monkeypatch)
    w.issues = [issue(7)]
    w.broken, w.error = {"contents/"}, LIMIT
    res = w.tick(cfg())
    assert [m["keys"] for m in res["sent"]] == [[f"issue:{REPO}#7"]] and len(w.sent) == 1
    assert w.state()["schedule"]["backoff_until"] == NOW + 15 * 60 and w.state()["schedule"]["at"] == BEFORE
    assert [(e["source"], e["minutes"]) for e in w.actions("alarm_bridge_backoff")] == [("schedule", 15)]


def test_a_rate_limit_of_the_source_stops_only_the_source_and_doubles(tmp_path, monkeypatch):
    w = seeded(tmp_path, monkeypatch)
    w.broken, w.error = {"contents/"}, LIMIT
    w.tick(cfg())
    assert "backoff_until" not in w.state()
    w.calls = []
    w.tick(cfg(), NOW + 300)
    assert any("search/issues" in c for c in w.calls) and w.schedule_calls() == []
    w.tick(cfg(), NOW + 15 * 60)
    assert [e["minutes"] for e in w.actions("alarm_bridge_backoff")] == [15, 30]
    w.broken = set()
    w.tick(cfg(), NOW + 46 * 60)
    assert "backoff_until" not in w.state()["schedule"] and w.state()["schedule"]["at"] == NOW + 46 * 60


def test_a_rate_limit_before_a_rewake_holds_the_schedule_alarm_only(tmp_path, monkeypatch):
    w, _ = red_and_woken(tmp_path, monkeypatch)
    w.issues = [issue(7, age_h=-0.5)]
    w.broken, w.error = {"runs?branch="}, LIMIT
    w.tick(cfg(), NOW + H)
    assert len(w.sent) == 2 and f"issue:{REPO}#7" in w.sent[1][1] and KEY not in w.sent[1][1]
    assert "backoff_until" not in w.state() and w.state()["schedule"]["backoff_until"] > NOW + H
    w.tick(cfg(), NOW + H + 300)                       # still backed off: the schedule alarm is not rewoken unread
    assert all(KEY not in body for _, body, _ in w.sent[1:])


def test_ordinary_alarms_are_sent_and_saved_before_the_scheduled_read(tmp_path, monkeypatch):
    w = seeded(tmp_path, monkeypatch)
    w.issues = [issue(7)]
    at_first_read, real = [], w.answer_schedule

    def answer(line):
        if not at_first_read and "contents/" in line:
            at_first_read.append((len(w.sent), bool(w.rec(f"issue:{REPO}#7")["woken"])))
        return real(line)

    w.answer_schedule = answer
    w.tick(cfg())
    assert at_first_read == [(1, True)]


def test_an_issue_of_a_run_the_source_finds_in_the_same_pass_wakes_once(tmp_path, monkeypatch):
    w = seeded(tmp_path, monkeypatch)
    w.set_runs(two_reds())
    w.issues = [issue(7, body=f"https://github.com/{REPO}/actions/runs/4")]
    w.tick(cfg())
    assert len(w.sent) == 1 and len(ab.group(w.state()["alarms"], KEY)) == 2 and w.rec(KEY)["woken"]


TWO = {"acme/gadgets": {"nightly.yml": DAILY, "other.yml": DAILY}, REPO: {"nightly.yml": DAILY, "other.yml": DAILY}}


def read_files(w):
    """The workflows the last passes asked GitHub about, and forgets the calls."""
    hits = [re.search(r"repos/(\S+)/actions/workflows/([a-z]+\.yml)", c) for c in w.schedule_calls()]
    return [(m[1], m[2]) for m in hits if m]


def test_a_read_out_of_time_goes_on_in_the_next_pass(tmp_path, monkeypatch):
    w = seeded(tmp_path, monkeypatch, TWO, repos=("widgets", "gadgets"))
    monkeypatch.setattr(schedules, "READ_BUDGET", 0)
    seen = []
    for n in range(4):
        w.tick(cfg(), NOW + 300 * n)
        assert w.state()["schedule"]["at"] == (BEFORE if n < 3 else NOW + 900)
        assert len(w.state()["schedule"]["files"]["acme/gadgets"]) == 2       # the entries not reached stay
        seen += read_files(w)
    assert seen == [(r, f) for r in ("acme/gadgets", REPO) for f in ("nightly.yml", "other.yml")]
    assert "cycle" not in w.state()["schedule"]
    w.tick(cfg(), NOW + 1200)
    assert w.schedule_calls() == []


def test_a_first_read_done_in_parts_is_backlog_throughout(tmp_path, monkeypatch):
    w = SWorld(tmp_path, monkeypatch, TWO, repos=("widgets", "gadgets"))
    for repo, mine in TWO.items():
        for file in mine:
            w.set_runs(two_reds(), file, repo)
    monkeypatch.setattr(schedules, "READ_BUDGET", 0)
    for n in range(4):
        w.tick(cfg(), NOW + 300 * n)
    assert [r["backlog"] for r in schedule_alarms(w).values()] == [True] * 4


def test_a_dry_run_reads_everything_whatever_the_budget(tmp_path, monkeypatch):
    w = SWorld(tmp_path, monkeypatch, TWO, repos=("widgets", "gadgets"))
    monkeypatch.setattr(schedules, "READ_BUDGET", 0)
    w.tick(cfg(), dry_run=True)
    assert len(read_files(w)) == 4


def test_a_failed_main_job_diagnosis_holds_back_no_red(tmp_path, monkeypatch):
    w = seeded(tmp_path, monkeypatch)
    w.set_runs([*two_reds(), srun(6, at=BEFORE - 2 * H)])          # a green run whose jobs are not cached
    w.broken = {"/jobs?"}
    res = w.tick(cfg())
    assert w.rec(KEY)["reason"] == "red" and any("HTTP 502" in f for f in res["failed"])


def test_a_404_on_the_workflows_of_an_unreadable_repository_ends_nothing(tmp_path, monkeypatch):
    w, rec = red_and_woken(tmp_path, monkeypatch)
    w.broken, w.error = {"/contents"}, "gh api: exit 1: Not Found (HTTP 404)"
    res = w.tick(cfg(), NOW + DAY)
    assert w.rec(KEY)["fixed"] is None and w.state()["schedule"]["files"][REPO]["nightly.yml"]["crons"]
    assert w.actions("alarm_dropped") == [] and any("404" in f for f in res["failed"])


def test_a_removed_workflows_directory_of_a_readable_repository_ends_its_alarms(tmp_path, monkeypatch):
    w, rec = red_and_woken(tmp_path, monkeypatch)
    w.broken, w.error = {"contents/"}, "gh api: exit 1: Not Found (HTTP 404)"
    w.tick(cfg(), NOW + DAY)
    assert KEY not in w.state()["alarms"] and [e["reason"] for e in w.actions("alarm_dropped")] == ["workflow gone"]


def test_one_unreadable_file_does_not_leave_the_organisation_on_baseline(tmp_path, monkeypatch):
    other = f"schedule:{REPO}:other.yml"
    w = SWorld(tmp_path, monkeypatch, {REPO: {"nightly.yml": DAILY, "other.yml": DAILY}})
    w.set_runs(green_history())
    w.broken = {"actions/workflows/other.yml"}
    w.tick(cfg(), BEFORE)
    w.broken = set()
    w.set_runs(two_reds())
    w.set_runs([srun(14, "failure", NOW - H), srun(13, "failure", BEFORE - H)], "other.yml")
    w.tick(cfg())
    assert (w.rec(KEY)["backlog"], w.rec(other)["backlog"]) == (False, True)


def test_a_workflow_disabled_after_the_wake_is_not_woken_again(tmp_path, monkeypatch):
    w, _ = red_and_woken(tmp_path, monkeypatch)
    w.states[(REPO, "nightly.yml")] = "disabled_manually"
    w.tick(cfg(), NOW + H)
    w.tick(cfg(), NOW + 3 * H)
    assert len(w.sent) == 1 and schedule_alarms(w) == {}
    assert [e["reason"] for e in w.actions("alarm_dropped")] == ["disabled"]


def test_a_workflow_enabled_again_expects_no_fire_from_the_time_it_was_off(tmp_path, monkeypatch):
    w = seeded(tmp_path, monkeypatch)
    w.states[(REPO, "nightly.yml")] = "disabled_manually"
    w.tick(cfg())
    del w.states[(REPO, "nightly.yml")]
    w.files[REPO]["nightly.yml"] = DAILY + "jobs: {}\n"
    w.tick(cfg(), NOW + DAY)
    assert schedule_alarms(w) == {}
    w.tick(cfg(), NOW + 3 * DAY)
    assert w.rec(KEY)["reason"] == "missed"


@pytest.mark.parametrize("text", [DAILY + "      timezone: Europe/Warsaw\n", DAILY.replace("0 1", "61 1")])
def test_a_schedule_that_cannot_be_judged_is_said(tmp_path, monkeypatch, text):
    w = SWorld(tmp_path, monkeypatch, {REPO: {"nightly.yml": text}})
    res = w.tick(cfg())
    assert any("missed is not judged" in f for f in res["failed"]) and schedule_alarms(w) == {}
    line, = w.actions("alarm_bridge_failed")
    assert (line["step"], line["repo"], line["workflow"]) == ("schedule cron", REPO, "nightly.yml")


def test_reds_already_followed_by_a_successful_dispatch_raise_nothing(tmp_path, monkeypatch):
    w = seeded(tmp_path, monkeypatch)
    w.set_runs(two_reds())
    w.runs[(REPO, w.wf_id(REPO, "nightly.yml"))] = [srun(5, at=NOW - H / 2, event="workflow_dispatch")]
    w.tick(cfg())
    assert w.sent == [] and schedule_alarms(w) == {}


def test_a_dead_schedule_is_still_missed_after_a_dispatch_fixed_its_reds(tmp_path, monkeypatch):
    w = seeded(tmp_path, monkeypatch)
    w.set_runs([srun(4, "failure", BEFORE - H), srun(3, "failure", BEFORE - DAY)])
    w.runs[(REPO, w.wf_id(REPO, "nightly.yml"))] = [srun(5, at=NOW - H, event="workflow_dispatch")]
    w.tick(cfg())
    assert w.rec(KEY)["reason"] == "missed"


def test_a_cron_line_too_long_to_read_leaves_the_file_unknown_and_says_so(tmp_path, monkeypatch):
    w = seeded(tmp_path, monkeypatch)
    w.files[REPO]["nightly.yml"] = DAILY.rstrip("\n") + "  # " + "x" * 2000 + "\n"
    res = w.tick(cfg())
    assert any("cron line too long" in f for f in res["failed"]) and schedule_alarms(w) == {}
    assert w.state()["schedule"]["files"][REPO]["nightly.yml"]["crons"] == ["0 1 * * *"]      # as last read


FORBIDDEN = "gh api: exit 1: HTTP 403: Resource not accessible by integration"


@pytest.mark.parametrize("call", ["contents/", "git/blobs/", "actions/workflows/nightly.yml", "event=schedule", "/jobs?"])
def test_a_refused_read_that_is_no_rate_limit_ends_and_backs_off_nothing(tmp_path, monkeypatch, call):
    w, _ = red_and_woken(tmp_path, monkeypatch)
    w.files[REPO]["nightly.yml"] = DAILY + "# changed\n"                        # so the blob is read again
    w.set_runs([srun(24, at=NOW + H), srun(23, at=NOW + H), *two_reds()])      # green, jobs not cached
    w.broken, w.error = {call}, FORBIDDEN
    before = w.rec(KEY)
    res = w.tick(cfg(), NOW + DAY)
    if call != "/jobs?":            # the greens are read and fix it: only the diagnosis needs the jobs
        assert w.rec(KEY)["fixed"] is None and w.rec(KEY)["run_ids"] == before["run_ids"]
    assert any("403" in f for f in res["failed"]) and w.actions("alarm_dropped") == []
    assert "backoff_until" not in w.state() and "backoff_until" not in w.state()["schedule"]


def test_a_changed_cron_of_an_owed_file_expects_no_fire_from_before_the_change(tmp_path, monkeypatch):
    w = SWorld(tmp_path, monkeypatch)
    w.set_runs(green_history())
    w.broken = {"actions/workflows/nightly.yml"}
    w.tick(cfg(), BEFORE)
    w.broken = set()
    w.files[REPO]["nightly.yml"] = DAILY.replace("0 1", "0 2")
    w.tick(cfg())
    assert w.state()["schedule"]["files"][REPO]["nightly.yml"]["since"] == NOW


# --- a repository with Actions turned off: no run can come, so its schedules owe none ---------------------------------

def test_a_repository_with_actions_off_raises_nothing(tmp_path, monkeypatch):
    w = SWorld(tmp_path, monkeypatch)
    w.set_runs(two_reds())
    w.actions_off = {REPO}
    w.tick(cfg(), BEFORE)
    w.tick(cfg())
    assert w.sent == [] and schedule_alarms(w) == {}
    assert not [c for c in w.schedule_calls() if "runs" in c]


def test_turning_actions_off_ends_the_alarm_at_the_next_read(tmp_path, monkeypatch):
    w, _ = red_and_woken(tmp_path, monkeypatch)
    w.actions_off = {REPO}
    w.tick(cfg(**QUIET), NOW + DAY)
    assert len(w.sent) == 1 and schedule_alarms(w) == {}
    assert [e["reason"] for e in w.actions("alarm_dropped")] == ["actions off"]


def test_actions_turned_off_after_the_wake_stop_the_rewake(tmp_path, monkeypatch):
    w, _ = red_and_woken(tmp_path, monkeypatch)
    w.actions_off = {REPO}
    w.tick(cfg(), NOW + H)                       # before the next daily read
    assert len(w.sent) == 1 and schedule_alarms(w) == {}
    assert [e["reason"] for e in w.actions("alarm_dropped")] == ["actions off"]


def test_actions_turned_on_again_expect_no_fire_from_the_time_they_were_off(tmp_path, monkeypatch):
    w = seeded(tmp_path, monkeypatch)
    w.actions_off = {REPO}
    w.tick(cfg())
    w.actions_off = set()
    w.tick(cfg(), NOW + DAY)
    assert schedule_alarms(w) == {}
    w.tick(cfg(), NOW + 3 * DAY)
    assert w.rec(KEY)["reason"] == "missed"


def test_permissions_the_account_may_not_read_count_as_actions_on(tmp_path, monkeypatch):
    w = seeded(tmp_path, monkeypatch)
    w.broken, w.error = {"actions/permissions"}, "gh api: exit 1: HTTP 403: Resource not accessible"
    w.set_runs(two_reds())
    w.tick(cfg())
    assert w.rec(KEY)["reason"] == "red" and len(w.sent) == 1


def test_permissions_that_cannot_be_read_change_nothing(tmp_path, monkeypatch):
    w = seeded(tmp_path, monkeypatch)
    w.broken = {"actions/permissions"}
    w.set_runs(two_reds())
    res = w.tick(cfg())
    assert w.sent == [] and schedule_alarms(w) == {}
    assert any("502" in f for f in res["failed"])
