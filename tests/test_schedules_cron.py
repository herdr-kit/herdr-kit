# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

import time
from datetime import datetime, timezone

import pytest

from herdr_kit.schedules import last_fire, parse_crons

# 1_800_000_000 is Fri 2027-01-15 08:00:00 UTC
AT = 1_800_000_000.0


def test_parse_crons_reads_quoted_and_bare_lines_and_sees_timezone():
    text = ('on:\n  schedule:\n    - cron: "23 1,7,13,19 * * *"\n    - cron: \'47 * * * *\'  # hourly\n'
            "    - cron: 0 3 * * 1\n")
    assert parse_crons(text) == (["23 1,7,13,19 * * *", "47 * * * *", "0 3 * * 1"], False)
    assert parse_crons("    - cron: '0 3 * * 1'\n      timezone: Europe/Warsaw\n")[1] is True
    assert parse_crons("steps:\n  - run: echo cron\n") == ([], False)


def test_parse_crons_reads_only_the_schedule_block_that_holds_cron_lines():
    text = ("on:\n  workflow_dispatch:\n    inputs:\n      schedule:\n        type: string\n"
            "  schedule:\n  - cron: '0 3 * * *'\n\n  # a comment\n  push:\n    branches: [main]\n"
            "jobs:\n  x:\n    runs-on: ubuntu-latest\n")
    assert parse_crons(text) == (["0 3 * * *"], False)


@pytest.mark.parametrize("expr, fire", [
    ("47 * * * *", AT - 13 * 60),
    ("*/15 * * * *", AT),
    ("0 3 * * *", AT - 5 * 3600),
    ("0 3 * * 1", AT - 4 * 86400 - 5 * 3600),        # Monday 11 Jan
    ("0 3 * * MON-FRI", AT - 5 * 3600),
    ("0 0 1 * *", AT - 14 * 86400 - 8 * 3600),       # 1 Jan
    ("0 0 13 * 5", AT - 8 * 3600),                   # day of month OR weekday: Fri 15 Jan
    ("0 3 * * 7", AT - 5 * 86400 - 5 * 3600),        # 7 is Sunday: 10 Jan
    ("0 0 30 2 *", None),
])
def test_last_fire(expr, fire):
    assert last_fire(expr, AT) == fire


@pytest.mark.parametrize("expr", ["0 3 * *", "61 * * * *", "0 3 L * *", "@daily", "*/0 * * * *", "5-1 * * * *"])
def test_last_fire_refuses(expr):
    with pytest.raises(ValueError):
        last_fire(expr, AT)


@pytest.mark.parametrize("text", [
    "    - cron: a" + " " * 40_000 + "x",             # a lazy value before optional spaces
    "- schedule:\n" * 20_000,                        # every header scanning to the end of the file
], ids=["long-line", "many-headers"])
def test_a_hostile_file_costs_linear_time(text):
    start = time.perf_counter()
    parse_crons(text)
    assert time.perf_counter() - start < 5           # quadratic takes over 15 s here, linear under 0.1 s


def test_a_line_longer_than_any_cron_line_is_ignored():
    text = "on:\n  schedule:\n    - cron: '0 1 * * *'  # " + "x" * 2000 + "\n    - cron: '0 2 * * *'\n"
    assert parse_crons(text) == (["0 2 * * *"], False)


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp()


@pytest.mark.parametrize("expr, now, fire", [
    ("0 0 29 2 *", "2028-03-01T00:00:00", "2028-02-29T00:00:00"),
    ("0 0 29 2 *", "2027-06-01T00:00:00", None),                  # the last one is more than 370 days back
    ("10-50/20 * * * *", "2027-01-15T08:45:00", "2027-01-15T08:30:00"),
    ("0 1-23/6 * * *", "2027-01-15T12:59:00", "2027-01-15T07:00:00"),
    ("0 0 * * 1-5/2", "2027-01-17T12:00:00", "2027-01-15T00:00:00"),        # Mon, Wed, Fri
])
def test_last_fire_of_leap_days_and_stepped_ranges(expr, now, fire):
    assert last_fire(expr, at(now)) == (None if fire is None else at(fire))


def test_last_fire_is_utc_whatever_the_zone_of_the_machine(monkeypatch):
    monkeypatch.setenv("TZ", "Pacific/Auckland")
    time.tzset()
    try:
        assert last_fire("30 12 * * *", at("2027-01-15T08:00:00")) == at("2027-01-14T12:30:00")      # 21:00 there
    finally:
        monkeypatch.undo()
        time.tzset()


@pytest.mark.parametrize("text, crons, other", [
    ('on: {schedule: [{cron: "0 5 * * *"}]}\n', ["0 5 * * *"], False),
    ("on:\n  schedule: [{cron: '0 5 * * *'}, {cron: '0 6 * * *'}]\n", ["0 5 * * *", "0 6 * * *"], False),
    ("on:\n  schedule: [{cron: '0 5 * * *', timezone: 'Europe/Warsaw'}]\n", ["0 5 * * *"], True),
    ("on:\n  # schedule: [{cron: '0 5 * * *'}]\n  push:\n", [], False),
    ("on: push  # schedule: [{cron: '0 5 * * *'}]\n", [], False),
    ("on: {schedule: [{cron: '0 5 * * *'}]}  # was: {cron: '0 6 * * *'}\n", ["0 5 * * *"], False),
    ("on: {push: {branches: ['a #b']}, schedule: [{cron: '0 5 * * *'}]}\n", ["0 5 * * *"], False),
])
def test_parse_crons_reads_the_flow_style(text, crons, other):
    assert parse_crons(text) == (crons, other)
