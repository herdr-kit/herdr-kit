# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT
"""The three rules of the scheduled-workflow source (red, missed, skipped) and what fixes each (no gh)."""
from types import SimpleNamespace

import pytest

from herdr_kit import config, schedules as sch

REPO, FILE = "acme/widgets", "nightly.yml"
NOW = 1_800_000_000.0              # Fri 2027-01-15 08:00 UTC
HOUR, DAY = 3600.0, 86400.0
CRON = "0 1 * * *"                 # last due before NOW - 6 h grace: today 01:00, NOW - 7 h


def cfg(skip=(), jobs=(), **over):
    schedule = {**config.alarm_bridge_schedule_defaults(), "skip": list(skip), "jobs": list(jobs), **over}
    return SimpleNamespace(alarm_bridge={"schedule": schedule})


def entry(crons=(CRON,), other_keys=False, since=0.0):
    return {"crons": list(crons), "other_keys": other_keys, "since": since}


def run(i, conclusion="success", age=0.0, event="schedule", status="completed", attempt=1, created=None):
    """A run started `age` seconds before NOW and finished 10 minutes later; created `created` seconds before NOW (a
    rerun keeps the first), else when it started."""
    return {"id": i, "attempt": attempt, "event": event, "status": status, "conclusion": conclusion, "actor": "x",
            "started": NOW - age, "updated": NOW - age + 600, "created": NOW - (age if created is None else created)}


def jobs(*pairs):
    return [{"name": n, "conclusion": c} for n, c in pairs]


def judge(runs, c=None, e=None, state="active", jobs_of=lambda r: [], now=NOW, off=()):
    return sch.judge(c or cfg(), REPO, FILE, e or entry(), state, runs, jobs_of, now, off=off)


# --- red ---------------------------------------------------------------------------------------------------------

def test_two_red_runs_are_red_with_both_ids():
    got = judge([run(3, "failure", HOUR), run(2, "timed_out", DAY), run(1, "success", 2 * DAY)])
    assert (got["reason"], got["run_ids"], got["run"]["id"], got["raised"]) == ("red", [3, 2], 3, NOW - HOUR + 600)


def test_one_red_run_is_nothing():
    assert judge([run(3, "failure", HOUR), run(2, "success", DAY)]) is None


def test_runs_that_decide_nothing_do_not_break_a_red_streak():
    runs = [run(4, None, 60, status="in_progress"), run(3, "failure", HOUR), run(2, "cancelled", DAY),
            run(1, "failure", 2 * DAY)]
    assert judge(runs)["run_ids"] == [3, 1]


def test_the_streak_is_configurable():
    runs = [run(2, "failure", HOUR), run(1, "failure", DAY)]
    assert judge(runs, cfg(streak=3)) is None
    assert judge(runs[:1], cfg(streak=1))["reason"] == "red"


def test_a_run_source_gets_no_red():
    assert judge([run(2, "failure", HOUR), run(1, "failure", DAY)], off={"red"}) is None


# --- missed ------------------------------------------------------------------------------------------------------

def test_no_run_since_the_last_due_fire_is_missed():
    got = judge([run(1, age=DAY)])
    due = NOW - 7 * HOUR
    assert (got["reason"], got["due"], got["raised"], got["run"], got["run_ids"]) == \
        ("missed", due, due + 6 * HOUR, None, [])


def test_a_workflow_without_any_scheduled_run_is_missed():
    assert judge([])["reason"] == "missed"


def test_a_run_started_after_the_fire_or_just_before_it_is_enough():
    assert judge([run(1, "failure", 7 * HOUR + 200)]) is None      # GitHub's clock: within 5 minutes before
    assert judge([run(1, age=7 * HOUR + 400)])["reason"] == "missed"


def test_a_fire_inside_the_grace_is_not_due_yet():
    # 0 3: today's fire is 5 h old (inside the 6 h grace), so yesterday's is judged, and a run followed it
    assert judge([run(1, age=29 * HOUR)], e=entry(crons=["0 3 * * *"])) is None


def test_a_fire_before_the_cron_was_seen_is_not_expected():
    assert judge([], e=entry(since=NOW - 6 * HOUR)) is None


def test_the_latest_due_fire_of_several_crons_counts():
    assert judge([run(1, age=DAY)], e=entry(crons=["0 1 * * *", "0 0 * * 0"]))["due"] == NOW - 7 * HOUR


@pytest.mark.parametrize("e", [entry(other_keys=True), entry(crons=["0 1 * * *", "nonsense"]), entry(crons=[])])
def test_a_schedule_that_cannot_be_read_is_never_missed(e):
    assert judge([], e=e) is None
    assert judge([run(2, "failure", DAY), run(1, "failure", 2 * DAY)], e=e)["reason"] == "red"


def test_a_workflow_github_disabled_for_inactivity_is_missed():
    got = judge([run(1, age=HOUR)], state="disabled_inactivity")
    assert (got["reason"], got["due"]) == ("missed", NOW)    # the run before it was disabled does not end it


def test_a_workflow_disabled_by_a_person_gives_no_reason():
    runs = [run(2, "failure", DAY), run(1, "failure", 2 * DAY)]
    assert judge(runs, state="disabled_manually") is None


# --- skipped -----------------------------------------------------------------------------------------------------

def green(n=2):
    return [run(10 - i, "success", HOUR + i * DAY) for i in range(n)]


def test_a_main_job_skipped_in_two_green_runs():
    got = judge(green(), jobs_of=lambda r: jobs(("Nightly (molecule)", "skipped"), ("lint", "success")))
    assert (got["reason"], got["run_ids"], got["run"]["id"], got["raised"]) == ("skipped", [10, 9], 10, NOW - HOUR + 600)


def test_a_main_job_skipped_once_is_nothing():
    by_run = {10: jobs(("nightly", "skipped")), 9: jobs(("nightly", "success"))}
    assert judge(green(), jobs_of=lambda r: by_run[r["id"]]) is None
    assert judge(green(1), jobs_of=lambda r: jobs(("nightly", "skipped"))) is None


def test_no_matching_job_gives_no_reason():
    assert judge(green(), jobs_of=lambda r: jobs(("lint", "skipped"))) is None


def test_a_job_entry_names_the_main_job():
    c = cfg(jobs=[{"repo": "acme/*", "workflow": "night*", "job": "molecule*"}])
    lint_skipped = jobs(("nightly", "success"), ("molecule (rocky)", "skipped"))
    assert judge(green(), c, jobs_of=lambda r: lint_skipped)["reason"] == "skipped"
    assert sch.main_jobs(c, "acme/widgets", FILE, lint_skipped) == [lint_skipped[1]]
    assert sch.main_jobs(c, "other/repo", FILE, lint_skipped) == [lint_skipped[0]]    # by the file's name


def test_a_dash_turns_the_skipped_reason_off():
    c = cfg(jobs=[{"repo": "acme/*", "workflow": "nightly.yml", "job": "-"}])
    assert judge(green(), c, jobs_of=lambda r: jobs(("nightly", "skipped"))) is None
    assert judge([run(3, "skipped", HOUR), run(2, "skipped", DAY)], c) is None
    assert sch.skipped_off(c, REPO, FILE) and not sch.skipped_off(cfg(), REPO, FILE)


def test_two_wholly_skipped_runs_are_skipped():
    got = judge([run(3, "skipped", HOUR), run(2, "skipped", DAY), run(1, "success", 2 * DAY)],
                jobs_of=lambda r: jobs(("nightly", "success")))
    assert (got["reason"], got["run_ids"]) == ("skipped", [3, 2])
    assert judge([run(3, "skipped", HOUR), run(2, "success", DAY)]) is None


# --- skip entries ------------------------------------------------------------------------------------------------

def test_a_skip_entry_leaves_its_reasons_out():
    c = cfg(skip=[{"repo": "acme/*", "reasons": ["red", "missed"]}])
    skipped_job = lambda r: jobs(("nightly", "skipped"))     # noqa: E731
    assert judge([run(2, "failure", HOUR), run(1, "failure", DAY)], c) is None
    assert judge([], c) is None
    assert judge(green(), c, jobs_of=skipped_job)["reason"] == "skipped"
    assert sch.skipped_reasons(c, REPO) == {"red", "missed"}
    assert sch.skipped_reasons(c, "other/repo") == set()
    assert sch.skipped_reasons(cfg(skip=[{"repo": "acme/widgets"}]), REPO) == {"red", "missed", "skipped"}


# --- fixes -------------------------------------------------------------------------------------------------------

def alarm(reason="red", run_ids=(5,), started=NOW - DAY, due=None):
    return {"repo": REPO, "workflow": FILE, "reason": reason, "run_ids": list(run_ids), "run_started": started,
            "due": due, "raised": started + 600}


def fixes(a, runs, jobs_of=lambda r: [], c=None):
    return sch.fixes(c or cfg(), a["reason"], a, runs, jobs_of)


@pytest.mark.parametrize("event", ["schedule", "workflow_dispatch"])
def test_a_later_success_fixes_red(event):
    assert fixes(alarm(), [run(6, "success", HOUR, event=event)]) == NOW - HOUR + 600


def test_what_does_not_fix_red():
    runs = [run(6, "success", HOUR, event="push"), run(7, "failure", HOUR), run(4, "success", 2 * DAY),
            run(8, None, 60, status="in_progress")]
    assert fixes(alarm(), runs) is None


def test_a_green_rerun_of_the_alarm_run_fixes_red():
    assert fixes(alarm(), [run(5, "success", DAY, attempt=2)]) == NOW - DAY + 600


def test_the_earliest_fix_counts():
    assert fixes(alarm(), [run(7, "success", HOUR), run(6, "success", 2 * HOUR)]) == NOW - 2 * HOUR + 600


def test_only_a_scheduled_run_fixes_missed():
    a = alarm("missed", run_ids=(), due=NOW - 7 * HOUR)
    assert fixes(a, [run(6, "success", HOUR, event="workflow_dispatch")]) is None
    assert fixes(a, [run(6, "failure", HOUR)]) == NOW - HOUR         # the run appeared: that ends the miss
    assert fixes(a, [run(6, None, HOUR, status="in_progress")]) == NOW - HOUR
    assert fixes(a, [run(6, "success", DAY)]) is None


def test_skipped_is_fixed_only_by_a_success_whose_main_job_ran():
    a = alarm("skipped")
    later = [run(6, "success", HOUR, event="workflow_dispatch")]
    assert fixes(a, later, lambda r: jobs(("nightly", "skipped"), ("lint", "success"))) is None
    assert fixes(a, later, lambda r: jobs(("nightly", "success"))) == NOW - HOUR + 600
    assert fixes(a, later, lambda r: jobs(("lint", "success"))) == NOW - HOUR + 600   # no main job to look at
    assert fixes(a, [run(6, "skipped", HOUR)], lambda r: []) is None


def test_a_rerun_of_an_old_run_does_not_hide_a_missed_fire():
    rerun = run(1, age=HOUR, attempt=2, created=3 * DAY)
    assert judge([rerun])["reason"] == "missed"
    alarm = {"due": NOW - 8 * HOUR, "run_ids": [], "run_started": NOW - 8 * HOUR}
    assert sch.fixes(cfg(), "missed", alarm, [rerun], lambda r: []) is None
