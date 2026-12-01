# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The active handoff marker: <to>'s plan with each agent's progress, written after every step, so nothing else
starts the plan's agents meanwhile and `hk handoff resume` can finish a run that died (2026-10-28)."""
import json
import os
import stat
import subprocess
import threading
import time

import pytest

from herdr_kit import handoff_progress as hp


def plan(n=2):
    return {"from": "s1", "to": "s2", "move": [{"agent": f"a{i}", "pane": f"w{i}:p1"} for i in range(n)]}


def test_begin_writes_planned_progress_for_every_agent(home):
    p = plan()
    hp.begin(p)
    m = hp.load("s2")
    assert m["pid"] == os.getpid() and m["from"] == "s1"
    assert {k: v["state"] for k, v in m["progress"].items()} == {"a0": "planned", "a1": "planned"}
    assert hp.plan_agents(m) == {"a0", "a1"}
    assert hp.load("s1") is None


def test_marker_file_is_private(home):
    hp.begin(plan())
    assert stat.S_IMODE(os.stat(hp.active_path("s2")).st_mode) == 0o600


def test_mark_is_atomic_across_threads(home):
    p = plan(20)
    hp.begin(p)
    threads = [threading.Thread(target=hp.mark, args=(p, f"a{i}", "started")) for i in range(20)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    m = json.loads(hp.active_path("s2").read_text())
    assert {v["state"] for v in m["progress"].values()} == {"started"}


def test_mark_keeps_why(home):
    p = plan()
    hp.begin(p)
    hp.mark(p, "a1", "failed", "RuntimeError: boom")
    assert hp.load("s2")["progress"]["a1"]["why"] == "RuntimeError: boom"


def test_stale_when_the_pid_is_gone(home):
    p = plan()
    hp.begin(p)
    m = hp.load("s2")
    assert not hp.stale(m)
    child = subprocess.Popen(["true"])      # kept: an unreferenced Popen can be reaped by subprocess first
    m["pid"] = child.pid
    child.wait()
    assert hp.stale(m)


def test_summary_counts_started(home):
    p = plan(3)
    hp.begin(p)
    hp.mark(p, "a0", "prompted")
    hp.mark(p, "a1", "failed", "x")
    assert hp.summary(hp.load("s2")) == "handoff s1 → s2 in progress, 1/3 started"


def test_finish_removes_the_marker_and_records_where_from_went(home):
    p = plan()
    hp.begin(p)
    hp.finish(p, "done")
    assert hp.load("s2") is None
    last = json.loads((hp.active_path("s2").parent / "last-from-s1.json").read_text())
    assert last["to"] == "s2" and last["outcome"] == "done"


def test_followed_to_names_the_target_while_a_move_runs_and_shortly_after(home):
    p = plan()
    hp.begin(p)
    assert hp.followed_to("s1", 0) == "s2"
    assert hp.followed_to("s2", 0) is None
    hp.finish(p, "done")
    at = json.loads((hp.active_path("s2").parent / "last-from-s1.json").read_text())["at"]
    assert hp.followed_to("s1", at + 60) == "s2"
    assert hp.followed_to("s1", at + hp.FOLLOW_SECONDS + 1) is None


def test_a_dead_move_from_before_the_attach_is_not_followed(home):
    """A marker whose run died before `hk open` attached would otherwise redirect every later detach."""
    p = plan()
    hp.begin(p)
    m = hp.load("s2")
    m["pid"], m["began"] = 2 ** 22 + 12345, 100.0
    hp.write(hp.active_path("s2"), m)
    assert hp.followed_to("s1", 1000.0, since=500.0) is None
    assert hp.followed_to("s1", 1000.0, since=50.0) == "s2"         # it died after the attach: follow


def test_a_marker_from_before_the_boot_is_stale_even_when_its_pid_lives(home, monkeypatch):
    """After a reboot the pid may belong to another process (another user's: PermissionError)."""
    p = plan()
    hp.begin(p)
    hp.note("s2", pid=os.getppid(), began=1000.0)
    monkeypatch.setattr(hp, "boot_time", lambda: 2000.0)
    assert hp.stale(hp.load("s2")) is True
    monkeypatch.setattr(hp, "boot_time", lambda: 500.0)
    assert hp.stale(hp.load("s2")) is False


def test_take_claims_only_a_stale_marker(home):
    p = plan()
    hp.begin(p)
    hp.note("s2", pid=os.getppid())
    assert hp.take("s2") is False and hp.load("s2")["pid"] == os.getppid()
    proc = subprocess.Popen(["true"])
    proc.wait()
    hp.note("s2", pid=proc.pid)
    assert hp.take("s2") is True and hp.load("s2")["pid"] == os.getpid()


def test_moving_out_names_the_target_of_a_move_out_of_a_session(home):
    hp.begin({**plan(), "moved": {}})
    assert hp.moving_out("s1") == "s2" and hp.moving_out("s2") is None
    proc = subprocess.Popen(["true"])
    proc.wait()
    m = hp.load("s2")
    del m["moved"]
    hp.write(hp.active_path("s2"), {**m, "pid": proc.pid})
    assert hp.moving_out("s1") is None          # died before the copy: <from> is the way back


def test_a_kept_marker_names_no_live_run(home):
    """HQ N1: a marker kept at the end of a run kept its pid; once reused (or another user's: PermissionError) the
    dead run looked alive and resume refused."""
    p = plan()
    hp.begin(p)
    hp.keep(p)
    m = hp.load("s2")
    assert "pid" not in m and m["ended"] > 0 and hp.stale(m)
    assert hp.take("s2") is True


def test_a_clock_step_does_not_make_a_live_run_stale(home, monkeypatch):
    """HQ N3: the boot is read as the wall clock less the boot clock, so an NTP step moves it; a marker written a
    moment after the boot is not stale for that."""
    hp.begin(plan())
    hp.note("s2", pid=os.getppid(), began=1000.0)
    monkeypatch.setattr(hp, "boot_time", lambda: 1000.0 + hp.BOOT_SLACK - 1)
    assert hp.stale(hp.load("s2")) is False
    monkeypatch.setattr(hp, "boot_time", lambda: 1000.0 + hp.BOOT_SLACK + 1)
    assert hp.stale(hp.load("s2")) is True


def test_abandon_archives_a_dead_marker_and_refuses_a_live_one(home):
    """HQ N2: a kept marker could only go with --force or by deleting the file."""
    p = plan()
    hp.begin(p)
    hp.note("s2", pid=os.getppid())
    assert hp.abandon("s2") is None and hp.load("s2") is not None
    hp.keep(p)
    kept = hp.load("s2")
    archived = hp.abandon("s2")
    assert hp.load("s2") is None and json.loads(archived.read_text()) == kept
    assert archived.parent == hp.directory() and archived.name.startswith("abandoned-s2-")
    assert json.loads(hp.last_path("s1").read_text())["outcome"] == "abandoned"
    assert hp.abandon("s2") is None


# --- migrate markers (v0.64.0): a marker of `kind: migrate` is not a handoff ------------------------------------------

def migrate_marker(**extra):
    return {"from": "a", "to": "b", "kind": "migrate", "pid": os.getpid(), "began": time.time(), **extra}


def test_moving_out_and_followed_to_ignore_a_migrate_marker(home):
    """`hk open <from>` follows a handoff to <to>; a migration moves some agents only, so it must not redirect it."""
    hp.write(hp.active_path("b"), migrate_marker())
    assert hp.moving_out("a") is None
    assert hp.followed_to("a", time.time()) is None
    hp.write(hp.active_path("b"), {k: v for k, v in migrate_marker().items() if k != "kind"})     # positive control
    assert hp.moving_out("a") == "b"
    assert hp.followed_to("a", time.time()) == "b"


def test_is_migrate_reads_the_kind(home):
    assert hp.is_migrate({"kind": "migrate"}) and not hp.is_migrate({}) and not hp.is_migrate({"kind": "handoff"})


@pytest.mark.parametrize("kind", ["migrate", None])
@pytest.mark.parametrize("end", ["finish", "keep", "abandon"])
def test_finish_keep_and_abandon_of_a_migrate_marker_write_no_last_from(home, kind, end):
    """A handoff leaves `last-from-<from>.json` for `hk open <from>` to follow; a migration must leave none (the
    positive control is the same call on a marker without `kind`)."""
    p = {**plan(), "from": "a", "to": "b", **({"kind": kind} if kind else {})}
    hp.begin(p)
    if end == "abandon":
        hp.note("b", pid=2 ** 22 + 12345)          # a run that is gone
        assert hp.abandon("b") is not None
    elif end == "keep":
        hp.keep(p)
    else:
        hp.finish(p, "done")
    assert hp.last_path("a").exists() is (kind is None)


def test_summary_names_a_migration(home):
    p = {**plan(3), "from": "a", "to": "b", "kind": "migrate"}
    hp.begin(p)
    hp.mark(p, "a0", "prompted")
    hp.mark(p, "a1", "failed", "x")
    assert hp.summary(hp.load("b")) == "migrate a → b in progress, 1/3 started"
    assert hp.summary({**hp.load("b"), "kind": "handoff"}).startswith("handoff a → b")
