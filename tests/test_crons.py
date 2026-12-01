# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Session crons across a new claude process: CronList read from the transcript (the result entry, which carries
every prompt in full), compared by (cron, prompt, recurring), and the wait for the agent to re-create them."""
import json
import os
import re
from pathlib import Path

import pytest

from herdr_kit import compact, crons

FIXTURE = Path(__file__).parent / "fixtures" / "crons_2.1.303.jsonl"
FIRST_LIST = 1792409419.773            # 2026-10-19T11:30:19.773Z, the CronList with two jobs
T = 1_800_000_000.0


def test_cronlist_of_claude_code_2_1_303_is_read_in_full(tmp_path):
    """Measured: the text shortens the one-shot's prompt to its first line; the result entry does not."""
    lines = FIXTURE.read_text().splitlines()
    path = tmp_path / "t.jsonl"
    path.write_text("\n".join(lines[:6]) + "\n")                # up to the first CronList
    jobs = crons.listed(str(path), FIRST_LIST - 1)
    assert jobs == [{"id": "a665df6f", "cron": "47 3 1 1 *", "prompt": "herdr-kit measurement cron, ignore  \nsecond line",
                     "recurring": False},
                    {"id": "6b34eea3", "cron": "13 */2 * * *", "prompt": "herdr-kit measurement recurring cron, ignore",
                     "recurring": True}]
    assert crons.listed(str(FIXTURE), 0) == []                  # the last CronList, after both CronDelete
    assert crons.listed(str(path), FIRST_LIST + 1) is None      # none after `since`


def test_a_subagents_cronlist_does_not_count(tmp_path, transcript_lines):
    path = tmp_path / "t.jsonl"
    path.write_text("\n".join(transcript_lines.cronlist(T, [{"cron": "1 * * * *", "prompt": "p"}], sidechain=True)))
    assert crons.listed(str(path), 0) is None


def test_comparison_ignores_ids_and_whitespace_and_counts_each_job():
    a = {"id": "1", "cron": "7 * * * *", "prompt": "check  the\ndeploy", "recurring": True}
    b = {"id": "2", "cron": "7 * * * *", "prompt": "check the deploy ", "recurring": True}
    one_shot = {**b, "recurring": False}
    assert crons.missing([a], [b]) == []
    assert crons.missing([a], [one_shot]) == [a]
    assert crons.missing([a, a], [b]) == [a]
    assert crons.doubled([a, b, one_shot]) == [b]
    assert crons.score([a, one_shot], [b]) == "1/2" and crons.score(None, [b]) == "?" and crons.score([a], None) == "?"


def test_a_long_list_goes_to_a_file(tmp_path, monkeypatch):
    jobs = [{"id": "1", "cron": "7 * * * *", "prompt": 'say "hi"\nthen {stop}', "recurring": True}]
    text = crons.render(jobs, tmp_path / "c.json")
    assert text == "- cron '7 * * * *' recurring=true prompt=" + json.dumps(jobs[0]["prompt"])
    monkeypatch.setattr(crons, "INLINE_CHARS", 10)
    text = crons.render(jobs, tmp_path / "c.json")
    assert str(tmp_path / "c.json") in text
    assert json.loads((tmp_path / "c.json").read_text()) == [{"cron": "7 * * * *", "prompt": jobs[0]["prompt"],
                                                                "recurring": True}]


def test_the_conversation_is_found_by_its_resumed_id(tmp_path, transcript_lines):
    old, new = (tmp_path / "projects" / "-p" / f"{n}.jsonl" for n in ("old", "new"))
    old.parent.mkdir(parents=True)
    old.write_text("\n".join(transcript_lines.said(T, "RESUMED id=aaaaaa")) + "\n")
    new.write_text("\n".join(transcript_lines.said(T + 5, "RESUMED id=bbbbbb")) + "\n")
    for f in (old, new):
        os.utime(f, (T + 10, T + 10))
    assert crons.found(str(tmp_path), re.compile(r"RESUMED\s+id=bbbbbb"), T) == str(new)
    assert crons.found(str(tmp_path), re.compile(r"RESUMED\s+id=bbbbbb"), T + 6) is None


@pytest.fixture
def clock(monkeypatch):
    now = [T]
    monkeypatch.setattr(crons.time, "time", lambda: now[0])
    monkeypatch.setattr(crons.time, "sleep", lambda s: now.__setitem__(0, now[0] + s))
    return now


HOURLY = {"cron": "7 * * * *", "prompt": "check the deploy", "recurring": True}
NIGHTLY = {"cron": "3 2 * * *", "prompt": "nightly report", "recurring": True}


def watch(tmp_path, lines):
    path = tmp_path / "projects" / "-p" / "sid.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines) + "\n")
    return path, {"a": {"cdir": str(tmp_path), "path": str(path), "expected": [crons.job(HOURLY), crons.job(NIGHTLY)],
                        "since": T}}


def test_every_cron_back_needs_no_second_prompt(tmp_path, transcript_lines, clock):
    _, w = watch(tmp_path, transcript_lines.cronlist(T + 1, [HOURLY, NIGHTLY]))
    sent = []
    got = crons.verify(w, lambda name, miss: sent.append(miss) or True)
    assert sent == [] and crons.score(w["a"]["expected"], got["a"]) == "2/2"


def test_the_missing_cron_is_named_once_and_then_found(tmp_path, transcript_lines, clock):
    path, w = watch(tmp_path, transcript_lines.cronlist(T + 1, [HOURLY]) + transcript_lines.said(T + 2, "RESUMED id=x"))
    sent = []

    def send(name, miss):
        sent.append(miss)
        with open(path, "a") as fh:
            fh.write("\n".join(transcript_lines.cronlist(clock[0] + 1, [HOURLY, NIGHTLY])) + "\n")
        return True
    got = crons.verify(w, send)
    assert [[j["prompt"] for j in m] for m in sent] == [["nightly report"]]
    assert crons.missing(w["a"]["expected"], got["a"]) == []
    assert clock[0] - T < 60                                    # the ended turn cut the first wait short


def test_a_cron_still_missing_after_the_second_wait_is_reported(tmp_path, transcript_lines, clock):
    _, w = watch(tmp_path, transcript_lines.cronlist(T + 1, [HOURLY]) + transcript_lines.said(T + 2, "done"))
    clock[0] = T + 10                                           # the turn has ended by now
    sent = []
    got = crons.verify(w, lambda name, miss: sent.append(miss) or True)
    assert len(sent) == 1 and [j["prompt"] for j in crons.missing(w["a"]["expected"], got["a"])] == ["nightly report"]
    assert clock[0] - (T + 10) >= crons.MINUTES * 60            # no CronList after the second prompt: waited out


def test_no_cronlist_at_all_waits_then_names_them_all(tmp_path, transcript_lines, clock):
    _, w = watch(tmp_path, transcript_lines.said(T + 2, "RESUMED id=x"))
    sent = []
    got = crons.verify(w, lambda name, miss: sent.append(miss) or False)
    assert got == {"a": None} and len(sent[0]) == 2


def test_turn_end_is_read_as_compact_reads_it(tmp_path, transcript_lines):
    path, _ = watch(tmp_path, transcript_lines.said(T + 2, "RESUMED id=x"))
    assert compact.turn_end(str(tmp_path), path.stem) == pytest.approx(T + 2, abs=0.01)


def test_an_unknown_profile_or_conversation_has_no_transcript(tmp_path):
    assert crons.transcript(None, "sid") is None and crons.transcript(str(tmp_path), None) is None
    assert crons.listed(None, 0) is None
