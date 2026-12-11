# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The safety nets of `hk migrate` (v0.64.0): the rollback gate in `compact.switch`, the `hk doctor` rows of the
moved-out ledger, and the pins of how the rest of herdr-kit meets a migration.

The gate reads FILES (markers and ledgers of the default state folder and of every pool's), never the config. The doctor
rows live in the world of `tests/test_migrate_plan.py` (the in-memory Herdr: `s1` runs api, web and ops, `s2` runs and is
empty, `s3` is in the other pool). No test raises a notification, runs a real `ps`, a real `compact status` or an
install."""
import json
import os
import sys
import time

import pytest
from test_migrate_plan import W

from herdr_kit import cli, compact, config, doctor, handoff_progress, herdr, hooks, migrate, migrate_ledger, placement, switch

NEW = "0.64.0"
DAY = 86400


# --- files of a release newer than the one that would be installed ----------------------------------------------

def where(pool=None):
    base = config.state_dir()
    return base if pool is None else base / "pools" / pool


def put_marker(to, release_="0.64.0", kind="migrate", pool=None, name="active", **extra):
    m = {"from": "s1", "to": to, "move": [], **extra}
    if kind is not None:
        m["kind"] = kind
    if release_ is not None:
        m["release"] = release_
    path = where(pool) / "handoff" / f"{name}-{to}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(m))
    return path


def put_ledger(sname, entries=None, pool=None, raw=None, release_="0.64.0"):
    path = where(pool) / "migrate" / f"out-{sname}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    if raw is None:
        raw = json.dumps({a: {"to": "s2", "sid": f"sid-{a}", "at": time.time(), "release": release_, "state": "moved"}
                          for a in (entries or ["kb"])})
    path.write_text(raw)
    return path


@pytest.fixture
def gate(home, monkeypatch):
    """`compact.switch` with a launcher that records what it was asked, and the running release `0.64.0`."""
    monkeypatch.setattr(migrate_ledger, "release", lambda: NEW)
    target = home / "releases" / "v0.63.0"
    (target / "bin").mkdir(parents=True)
    calls = home / "release-calls"
    launcher = target / "bin" / "herdr-kit"
    launcher.write_text(f'#!/bin/sh\necho "$*" >> {calls}\nexit 0\n')
    launcher.chmod(0o755)
    for name in ("keep_only", "link_plugin", "prune_hint"):
        monkeypatch.setattr(compact, name, lambda *a, **k: None)

    class Gate:
        def __init__(self):
            self.target, self.calls = target, calls

        def switch(self, tag="v0.63.0"):
            """The refusal text, or None when `switch` went on to the launcher."""
            try:
                compact.switch(target, tag, "abc123")
            except SystemExit as e:
                return str(e.code)
            return None

        def reached(self):
            return calls.read_text().split("\n")[:-1] if calls.exists() else []
    return Gate()


def test_switch_refuses_an_older_release_while_a_migrate_marker_exists(gate):
    path = put_marker("s2")
    why = gate.switch()
    assert why is not None and str(path) in why and "v0.64.0" in why and "v0.63.0" in why
    assert "would read it as a handoff" in why
    assert "`hk migrate status`" in why and "--settle" in why and "--undo" in why and "hk handoff abandon s2" in why
    assert gate.reached() == []                         # nothing ran: not `compact status`, not the install
    path.unlink()
    assert gate.switch() is None and gate.reached() == ["compact status", "compact install"]      # the control


def test_switch_refuses_while_a_ledger_entry_exists_and_names_the_way_out(gate):
    path = put_ledger("s1")
    why = gate.switch()
    assert why is not None and str(path) in why and "v0.64.0" in why and "v0.63.0" in why
    assert "hk open s1" in why and "second time" in why                  # what the older release would do with it
    assert "`hk migrate status`" in why and "hk migrate --settle s1" in why and "hk migrate --undo s1" in why
    assert gate.reached() == []
    path.unlink()
    assert gate.switch() is None


@pytest.mark.parametrize("make", ["marker", "ledger"])
def test_switch_refuses_while_a_ledger_entry_exists_in_any_pool_folder(gate, make):
    path = put_marker("s2", pool="work") if make == "marker" else put_ledger("s1", pool="work")
    assert path.parent.parent.name == "work"
    why = gate.switch()
    assert why is not None and str(path) in why and gate.reached() == []
    path.unlink()
    assert gate.switch() is None                        # the control: the same folder, no file


class Reached(Exception):
    pass


def test_install_release_refuses_before_it_checks_out_anything(gate, monkeypatch):
    """The gate is the first thing `install_release` does: a worktree of the older tag is never added for a refusal."""
    monkeypatch.setattr(compact, "verify_release", lambda tag: (_ for _ in ()).throw(Reached(tag)))
    path = put_marker("s2")
    with pytest.raises(SystemExit) as e:
        compact.install_release("v0.63.0")
    assert str(path) in str(e.value.code) and "would read it as a handoff" in str(e.value.code)
    path.unlink()
    with pytest.raises(Reached):                                           # the control: with no file it goes on to the checkout
        compact.install_release("v0.63.0")


@pytest.mark.parametrize("tag", ["latest", "main", "v0.63", ""])
def test_install_release_of_a_tag_that_is_no_version_says_so_not_the_gates_text(gate, tag):
    put_marker("s2")                                                        # the gate would refuse anything older
    with pytest.raises(SystemExit) as e:
        compact.install_release(tag)
    assert "give a tag like v0.8.3" in str(e.value.code) and "was written by" not in str(e.value.code)


def test_install_release_file_refuses_before_it_reads_or_unpacks_the_archive(gate, monkeypatch, tmp_path):
    from herdr_kit import release
    monkeypatch.setattr(compact, "release_policy", lambda: ("owner/repo", False))
    monkeypatch.setattr(release, "signature", lambda *a, **k: (_ for _ in ()).throw(Reached("signature")))
    archive = tmp_path / "herdr-kit-0.63.0.tar.gz"
    path = put_ledger("s1")
    with pytest.raises(SystemExit) as e:
        compact.install_release_file(archive)
    assert str(path) in str(e.value.code) and "second time" in str(e.value.code)
    path.unlink()
    with pytest.raises(Reached):                                           # the control: the archive is looked at
        compact.install_release_file(archive)


def test_switch_names_one_file_and_counts_the_others(gate):
    a, b = put_marker("s2"), put_ledger("s1", pool="work")
    why = gate.switch()
    assert str(min(a, b)) in why and "1 more" in why


def test_switch_accepts_once_they_are_gone_and_ignores_an_abandoned_marker_and_an_empty_ledger_file(gate):
    """The positive controls of the tests above: what the scan must not count."""
    put_marker("s2", name="abandoned")                                   # abandoned-s2.json: a marker moved aside
    put_marker("s3", kind=None)                                          # a plain handoff marker
    put_marker("s4", pool="work", kind="handoff")                        # any other kind
    put_ledger("s1", raw="")                                             # an empty file
    put_ledger("s5", raw="{}", pool="work")                              # an empty ledger
    put_ledger("s6", raw="   \n")                                        # blanks
    (where() / "handoff" / "active-s2.lock").write_text("")              # the marker's lock
    assert gate.switch() is None
    assert gate.reached() == ["compact status", "compact install"]


def test_the_files_of_a_damaged_ledger_that_hk_migrate_sets_aside_do_not_count(gate):
    """`--force` of `--undo|--settle` leaves `out-<s>.json.bak-<time>` (any content) and the `.lock` next to it."""
    folder = where() / "migrate"
    folder.mkdir(parents=True)
    (folder / "out-s1.json.bak-20261129T101010").write_text("{ not json")
    (folder / "out-s1.json.bak-20261129T101010-2").write_text(json.dumps({"kb": {"release": "9.9.9"}}))
    (folder / "out-s1.lock").write_text("")
    (folder / ".out-s1.json.1234.tmp").write_text("{ half")
    assert migrate_ledger.blockers((0, 63, 0)) == []
    assert gate.switch() is None
    put_ledger("s1", raw="{ not json")                                   # the control: the file itself blocks
    assert gate.switch() is not None


def test_switch_accepts_a_release_that_is_not_older(gate):
    put_marker("s2")
    put_ledger("s1")
    assert gate.switch("v0.63.0") is not None               # the control: older than the writer
    assert gate.switch("v0.64.0") is None and gate.switch("v0.65.0") is None and gate.switch("v1.0.0") is None


@pytest.mark.parametrize("written, tag, refused", [
    ("0.100.0", "v0.99.0", True),               # integers, not strings: "0.100.0" < "0.99.0" as text
    ("0.10.0", "v0.9.0", True),
    ("0.9.0", "v0.10.0", False),
    ("0.64.0", "v0.64.0", False),
    ("1.0.0", "v0.99.99", True),
    ("0.64.1", "v0.64.0", True),
])
def test_versions_compare_as_integer_triples(gate, written, tag, refused):
    put_marker("s2", written)
    assert (gate.switch(tag) is not None) is refused


@pytest.mark.parametrize("make", [
    lambda: put_marker("s2", release_=None),                                # no release
    lambda: put_marker("s2", release_="banana"),
    lambda: put_marker("s2", release_="0.64"),
    lambda: put_marker("s2", release_=""),
    lambda: put_ledger("s1", release_=None),                                # an entry that has none
    lambda: put_ledger("s1", release_="not a version"),
    lambda: put_ledger("s1", raw="{ not json"),                             # a file that is not a ledger
    lambda: put_ledger("s1", raw="[1, 2]"),
    lambda: put_ledger("s1", raw=json.dumps({"kb": "text"})),
])
def test_a_marker_without_release_counts_as_written_by_the_running_release(gate, make):
    path = make()
    assert gate.switch("v0.63.0") is not None and "v0.64.0" in gate.switch("v0.63.0")      # the running release is 0.64.0
    assert gate.switch("v0.64.0") is None                                   # and a release that is that one is not older
    assert gate.switch("v0.65.0") is None
    path.unlink()
    assert gate.switch("v0.63.0") is None


@pytest.mark.parametrize("tag", ["main", "v0.63", "v0.63.0-rc1", ""])
def test_a_tag_that_is_no_version_is_older_than_everything(gate, tag):
    path = put_marker("s2")
    assert gate.switch(tag) is not None and gate.reached() == []
    path.unlink()
    assert gate.switch(tag) is None                      # the control: no file, no gate


def test_a_running_release_that_cannot_be_read_blocks_everything(gate, monkeypatch):
    monkeypatch.setattr(migrate_ledger, "release", lambda: "?")
    put_marker("s2", release_=None)
    assert gate.switch("v0.64.0") is not None and gate.switch("v99.0.0") is not None
    assert gate.reached() == []


def test_the_gate_reads_files_not_the_config(gate, home, write_config):
    write_config("this is [not toml")
    with pytest.raises(config.ConfigError):
        config.load()
    assert gate.switch() is None                        # no marker: the gate does not look at the config, the launcher decides
    put_ledger("s1", pool="a-pool-the-config-never-had")
    assert gate.switch() is not None and gate.reached() == ["compact status", "compact install"]       # only the first run


def test_an_unreadable_file_blocks_and_does_not_crash_the_scan(gate):
    path = where() / "migrate" / "out-s1.json"
    path.mkdir(parents=True)                            # a directory where the ledger should be: read_text raises OSError
    assert gate.switch() is not None
    path.rmdir()
    assert gate.switch() is None


def test_a_marker_that_cannot_be_parsed_blocks_when_its_text_says_migrate(gate):
    """An unreadable `active-*.json` cannot be told from a handoff's marker, unless it says "migrate" somewhere: then an
    older release would read a migration as a handoff, so it blocks like an unreadable ledger."""
    path = where() / "handoff" / "active-s2.json"
    path.parent.mkdir(parents=True)
    path.write_text('{"from": "s1", "to": "s2", "kind": "migrate", "move": [')           # cut off: not JSON
    why = gate.switch()
    assert why is not None and str(path) in why and gate.reached() == []
    path.write_text('{"from": "s1", "to": "s2", "kind": "hand')                           # the control: no "migrate" in it
    assert gate.switch() is None and gate.reached() == ["compact status", "compact install"]


def test_the_gate_is_the_first_statement_before_compact_status_and_any_install(gate, home):
    put_marker("s2")
    nowhere = home / "releases" / "v0.63.0-gone"        # no launcher at all: anything that ran first would raise OSError
    with pytest.raises(SystemExit) as e:
        compact.switch(nowhere, "v0.63.0", "abc123")
    assert "was written by v0.64.0" in str(e.value)


def test_blockers_lists_file_and_release_sorted(home, monkeypatch):
    monkeypatch.setattr(migrate_ledger, "release", lambda: NEW)
    m = put_marker("s2", "0.65.1")
    ledger = put_ledger("s1", ["a", "b"], release_="0.64.0")
    assert migrate_ledger.blockers((0, 63, 0)) == sorted([(m, "0.65.1"), (ledger, "0.64.0")])
    assert migrate_ledger.blockers((0, 64, 0)) == [(m, "0.65.1")]
    assert migrate_ledger.blockers((0, 65, 1)) == []
    assert migrate_ledger.blockers((0, 65, 0)) == [(m, "0.65.1")]


def test_the_newest_entry_of_a_ledger_names_the_release_of_the_file(home, monkeypatch):
    path = where() / "migrate" / "out-s1.json"
    path.parent.mkdir(parents=True)
    e = {"to": "s2", "sid": "x", "at": 1.0, "state": "moved"}
    path.write_text(json.dumps({"a": {**e, "release": "0.64.0"}, "b": {**e, "release": "0.66.0"}}))
    assert migrate_ledger.blockers((0, 65, 0)) == [(path, "0.66.0")]
    assert migrate_ledger.blockers((0, 66, 0)) == []


def test_install_release_and_install_release_file_both_reach_the_gate(gate, home, monkeypatch, tmp_path):
    from herdr_kit import release as release_mod
    put_marker("s2")
    monkeypatch.setattr(compact, "verify_release", lambda tag: (gate.target, "abc123"))
    with pytest.raises(SystemExit) as e:
        compact.install_release("v0.63.0")
    assert "was written by v0.64.0" in str(e.value) and gate.reached() == []
    monkeypatch.setattr(compact, "release_policy", lambda: ("repo", False))
    monkeypatch.setattr(release_mod, "signature", lambda *a: ("checksum only", None))
    monkeypatch.setattr(release_mod, "verify", lambda *a, **k: (b"", "d" * 64))
    monkeypatch.setattr(release_mod, "version_of", lambda path: "0.63.0")
    monkeypatch.setattr(release_mod, "unpack", lambda *a: (gate.target, True))
    monkeypatch.setattr(release_mod, "info", lambda target: {"commit": "abc"})
    with pytest.raises(SystemExit) as e:
        compact.install_release_file(str(tmp_path / "herdr-kit-0.63.0.tar.gz"))
    assert "was written by v0.64.0" in str(e.value) and gate.reached() == []
    # the control: the same two calls go through once nothing is left
    for path in (where() / "handoff").glob("active-*.json"):
        path.unlink()
    compact.install_release("v0.63.0")
    compact.install_release_file(str(tmp_path / "herdr-kit-0.63.0.tar.gz"))
    assert gate.reached() == ["compact status", "compact install"] * 2


# --- the doctor rows ---------------------------------------------------------------------------------------------

PENDING, OPEN = "migrate_ledger_pending", "migrate_ledger_open"
GHOST, DAMAGED, HELD = "migrate_ghost_pane", "migrate_ledger_damaged", "migrate_held_back"


@pytest.fixture
def w(home, write_config, fake_herdr, monkeypatch):
    """The migration world with a hermetic doctor (as `tests/test_placement_doctor.py`): a PATH holding python3 only."""
    bindir = home / "bin"
    bindir.mkdir()
    (bindir / "python3").symlink_to(sys.executable)
    monkeypatch.setenv("PATH", str(bindir))
    monkeypatch.setenv("SHELL", "/bin/zsh")
    monkeypatch.setattr(doctor.herdr, "version", lambda: (0, 9, 3))
    monkeypatch.setattr(doctor.setup, "plugin_status", lambda: "linked")
    monkeypatch.setattr(compact, "service_state", lambda: "missing")
    monkeypatch.setattr(compact, "watchdog_problem", lambda cfg: None)
    world = W(home, write_config, monkeypatch)
    for k in ("HERDR_ENV", "HERDR_SESSION", "HERDR_PANE_ID", "HERDR_SOCKET_PATH"):
        monkeypatch.delenv(k, raising=False)
    return world


def entry(agent, to="s2", state="moved", age=0, sname="s1", sid=None):
    migrate_ledger.add(sname, agent, to, sid or f"sid-{agent}", state, NEW)
    if age:
        path = migrate_ledger.path(sname)
        data = json.loads(path.read_text())
        data[agent]["at"] -= age
        path.write_text(json.dumps(data))


def vanish(w, session, agent):
    """The agent is gone from the session: no record, nothing in its pane."""
    s = w.fake.sessions[session]
    rec = w.fake.agent(session, agent)
    s["agents"].remove(rec)
    for ws in s["workspaces"]:
        for p in ws["panes"]:
            if p["pane_id"] == rec["pane_id"]:
                p.pop("agent", None)


def report(capsys, *flags):
    try:
        code = cli.main(["doctor", "--json", *flags])
    except SystemExit as e:
        code = e.code
    out = json.loads(capsys.readouterr().out)
    assert out["exit_code"] == code
    return out


def rows(out, prefix):
    return [c for c in out["checks"] if c["id"] and c["id"].startswith(prefix)]


def as_agent(w, session):
    w.monkeypatch.setenv("HERDR_ENV", "1")
    w.monkeypatch.setenv("HERDR_SESSION", session)


def test_no_row_without_a_ledger(w, capsys, monkeypatch):
    with monkeypatch.context() as m:
        m.setattr(migrate, "running_sessions", lambda: pytest.fail("a ledger-less install reads Herdr for migrate"))
        out = report(capsys)
    assert [c["id"] for c in out["checks"] if "migrate" in (c["id"] or "")] == []
    entry("api")                                        # the control: the same call sees a ledger
    vanish(w, "s1", "api")
    out = report(capsys)
    assert rows(out, PENDING)


def test_a_moved_agent_that_runs_nowhere_is_a_warning_naming_the_two_ways_on(w, capsys):
    entry("api", age=2 * 3600)
    vanish(w, "s1", "api")
    out = report(capsys)
    [row] = rows(out, PENDING)
    assert row["state"] == "warn" and row["id"] == f"{PENDING}:s1/api"
    assert row["what"] == "api moved s1 -> s2 2h ago and runs nowhere"
    assert row["fix"] == ("hk open s2 (its autostart or `hk start` starts it there), or "
                          "hk migrate --undo s1 --agents api")
    runs_in = rows(out, OPEN)
    assert runs_in == []


def test_an_agent_that_runs_in_the_target_has_no_pending_row_and_an_old_entry_gets_the_optional_one(w, capsys):
    w.fake.add("s2", agents=[("api", "idle"), ("ops", "idle")])
    entry("api", age=3 * DAY)
    entry("ops", age=3600)
    vanish(w, "s1", "api")
    vanish(w, "s1", "ops")
    out = report(capsys)
    assert rows(out, PENDING) == []                                     # the positive control is the test above
    [row] = rows(out, OPEN)
    assert row["state"] == "optional" and row["id"] == f"{OPEN}:s1/api"
    assert row["what"] == "api moved s1 -> s2 3d ago and runs in s2" and row["fix"] == "hk migrate --settle s1 --agents api"
    assert "ops" not in " ".join(c["what"] for c in rows(out, "migrate"))     # an hour old: nothing to settle yet


def test_the_open_row_waits_for_a_day(w, capsys):
    w.fake.add("s2", agents=[("api", "idle")])
    entry("api", age=DAY - 60)
    vanish(w, "s1", "api")
    assert rows(report(capsys), OPEN) == []
    entry("api", age=DAY + 60)
    assert len(rows(report(capsys), OPEN)) == 1


def test_an_entry_that_never_left_and_a_herdr_that_does_not_answer_are_not_pending(w, capsys, monkeypatch):
    entry("api", state="moving")                        # still runs in s1: `hk migrate status` says "not moved"
    with monkeypatch.context() as m:
        m.setattr(migrate, "ghost", lambda *a: pytest.fail("a pane that runs its agent is looked at for a ghost"))
        out = report(capsys)
    assert rows(out, "migrate") == []
    vanish(w, "s1", "api")
    [row] = rows(report(capsys), PENDING)               # the control: the same entry, the agent gone
    assert row["what"].startswith("api was being moved s1 -> s2 ")
    monkeypatch.setattr(migrate, "running_sessions", lambda: None)
    assert rows(report(capsys), "migrate") == []        # nothing is guessed from a Herdr that is silent


def silent_agent_list(monkeypatch, session):
    """`agent list` of `session` fails with an exit code: `herdr.call(check=False)` then returns the text, not an error."""
    real = herdr.call

    def broken(sname, *args, check=True, **kw):
        if sname == session and args[:2] == ("agent", "list"):
            if check:
                raise herdr.HerdrError("herdr agent list failed: exit 1")
            return ""
        return real(sname, *args, check=check, **kw)
    monkeypatch.setattr(herdr, "call", broken)
    return real


def test_an_agent_list_that_exits_non_zero_is_not_a_missing_agent_in_the_doctor_or_in_status(w, capsys, monkeypatch):
    entry("api", age=2 * 3600)
    vanish(w, "s1", "api")
    real = silent_agent_list(monkeypatch, "s2")
    assert rows(report(capsys), "migrate") == []                     # nothing is guessed from a Herdr that fails
    [r] = migrate.ledger_rows(config.load(check_paths=False), time.time())
    assert r["where"] == "unknown"
    monkeypatch.setattr(herdr, "call", real)                         # the control: it answers with an empty list
    [row] = rows(report(capsys), PENDING)
    assert row["what"].endswith("and runs nowhere")


def test_a_moving_entry_whose_from_agent_list_fails_is_unknown_not_pending(w, capsys, monkeypatch):
    entry("api", state="moving")
    silent_agent_list(monkeypatch, "s1")
    [r] = migrate.ledger_rows(config.load(check_paths=False), time.time())
    assert r["where"] == "unknown" and rows(report(capsys), "migrate") == []


def test_one_entry_that_goes_while_the_doctor_reads_leaves_the_other_rows(w, capsys, monkeypatch):
    """A second `--undo` takes an entry out between the ledger read and the row: that entry has no row, and the rest keep theirs
    (one catch for the whole check lost every row and showed one `migrate_ledger_check` row with no pool)."""
    entry("api", age=2 * 3600)
    entry("web", age=2 * 3600)
    vanish(w, "s1", "api")
    vanish(w, "s1", "web")
    real = doctor.migrate_ledger_entry

    def gone(src, agent):
        if agent == "api":
            raise KeyError(agent)
        return real(src, agent)
    monkeypatch.setattr(doctor, "migrate_ledger_entry", gone)
    out = report(capsys)
    assert [c["id"] for c in rows(out, "migrate")] == [f"{PENDING}:s1/web"]
    monkeypatch.setattr(doctor, "migrate_ledger_entry", real)         # the control: without the vanishing both rows show
    assert len(rows(report(capsys), PENDING)) == 2


@pytest.mark.parametrize("exc", [RuntimeError("boom"), KeyError("boom")])
def test_an_entry_whose_check_fails_gets_one_check_row_and_the_other_rows_stay(w, capsys, monkeypatch, exc):
    """Only the ledger read going stale is silent (the test above): any other failure of one entry's check, a KeyError
    from elsewhere included, is a `migrate_ledger_check:<tag>` row (WARN) and the other entries keep theirs."""
    entry("api", age=2 * 3600)
    entry("web", age=2 * 3600)
    vanish(w, "s1", "api")
    vanish(w, "s1", "web")
    real = migrate.age_text
    calls = []

    def failing(age):
        calls.append(age)
        if len(calls) == 1:                      # the first entry's row only
            raise exc
        return real(age)
    monkeypatch.setattr(migrate, "age_text", failing)
    out = report(capsys)
    [bad] = rows(out, "migrate_ledger_check")
    assert bad["state"] == "warn" and bad["id"].startswith("migrate_ledger_check:s1/") and "boom" in bad["what"]
    assert bad["fix"] == "hk migrate status"
    assert len(rows(out, PENDING)) == 1                     # the other entry keeps its row
    monkeypatch.setattr(migrate, "age_text", real)          # the control: no failure, no check row, both pending rows
    out = report(capsys)
    assert rows(out, "migrate_ledger_check") == [] and len(rows(out, PENDING)) == 2


def test_the_rows_of_a_run_that_is_still_going_wait_for_its_end(w, capsys):
    entry("api", state="moving")
    vanish(w, "s1", "api")                              # between the exit and the start: runs nowhere for a moment
    put_marker("s2", pool="poola", pid=os.getpid(), began=time.time(), move=[{"agent": "api"}])
    assert rows(report(capsys), "migrate") == []
    handoff_progress.active_path("s2").unlink()
    assert len(rows(report(capsys), PENDING)) == 1      # the control: no run, the same entry
    put_marker("s2", pool="poola", pid=os.getpid(), began=time.time(), move=[{"agent": "api"}]).write_text(
        json.dumps({"from": "s4", "to": "s2", "kind": "migrate", "pid": os.getpid(), "began": time.time(), "move": []}))
    assert len(rows(report(capsys), PENDING)) == 1      # a run of another session into s2 says nothing of this entry


def test_a_pane_that_still_shows_the_conversation_of_a_moved_agent_is_a_ghost_pane(w, capsys):
    entry("api", age=60)
    w.fake.end(w.fake.sessions["s1"], w.fake.agent("s1", "api"))   # its claude is gone; the pane keeps `agent_session`
    out = report(capsys)
    [row] = rows(out, GHOST)
    assert row["state"] == "warn" and row["id"] == f"{GHOST}:s1/api"
    assert row["what"] == "api moved s1 -> s2 but a pane of s1 still shows its conversation (agent_session)"
    assert row["fix"] == ("restarting s1 would start api a second time: move it back first (hk migrate s2 s1 --agents api), "
                          "or hk migrate --undo s1 --agents api if it runs nowhere")


def test_no_ghost_row_for_a_pane_that_runs_an_agent_or_shows_another_conversation_or_a_session_that_is_down(w, capsys):
    entry("api", state="moving")                        # the agent still runs in its pane: it has an `agent`
    assert rows(report(capsys), GHOST) == []
    w.fake.end(w.fake.sessions["s1"], w.fake.agent("s1", "ops"))        # another agent's pane: another conversation
    assert rows(report(capsys), GHOST) == []
    entry("api")
    w.fake.end(w.fake.sessions["s1"], w.fake.agent("s1", "api"))
    assert len(rows(report(capsys), GHOST)) == 1        # the control
    w.fake.sessions["s1"]["running"] = False            # <from> is not running: nothing in it can be resumed now
    assert rows(report(capsys), GHOST) == []


def test_the_ghost_row_is_a_read_it_writes_nothing_in_herdr(w, capsys):
    entry("api")
    w.fake.end(w.fake.sessions["s1"], w.fake.agent("s1", "api"))
    before = len(w.fake.calls)
    out = report(capsys)
    assert rows(out, GHOST)
    assert [c for c in w.fake.calls[before:] if c[1][:2] not in {("session", "list"), ("agent", "list"), ("pane", "list"),
                                                                  ("workspace", "list"), ("tab", "list"),
                                                                  ("pane", "process-info"), ("agent", "read")}] == []


def test_a_ledger_that_cannot_be_read_is_a_warning_naming_the_file_and_the_way_out(w, capsys):
    path = migrate_ledger.path("s1")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{ not json")
    out = report(capsys)
    [row] = rows(out, DAMAGED)
    assert row["state"] == "warn" and row["id"] == f"{DAMAGED}:s1"
    assert row["what"].startswith(f"{path}: not JSON") and "moved-out ledger of s1" in row["what"]
    assert row["fix"] == (f"hk migrate --undo s1 --force (or --settle) sets the file aside as {path.name}.bak-<time>; "
                          "then check hk status for an agent that runs twice")
    migrate_ledger.set_aside("s1")
    assert rows(report(capsys), DAMAGED) == []          # the control: gone once set aside (the `.bak` file is no ledger)


def test_an_agent_held_back_by_a_kept_migration_has_its_own_row_and_no_pending_one(w, capsys):
    entry("api")
    entry("ops")
    vanish(w, "s1", "api")
    vanish(w, "s1", "ops")
    put_marker("s2", pool="poola", pid=0, began=time.time() - 60, move=[{"agent": "api"}, {"agent": "ops"}],
               progress={"api": "planned", "ops": "started"}, blocked={"api": "api: its process is still ending"})
    out = report(capsys)
    [row] = rows(out, HELD)
    assert row["state"] == "warn" and row["id"] == f"{HELD}:s1/api"
    assert row["what"] == "api is held back in the migration s1 -> s2: api: its process is still ending"
    assert row["fix"] == "hk handoff resume s2 once its process is gone, or hk migrate --undo s1 --agents api"
    assert [c["id"] for c in rows(out, PENDING)] == [f"{PENDING}:s1/ops"]       # api has the held-back row only


def test_the_rows_are_hidden_from_an_agent_of_another_pool_and_counted(w, capsys):
    as_agent(w, "s3")                                                   # poolb: s1 and s2 are poola
    base = report(capsys).get("hidden", 0)                              # the rows of poola that it never sees
    w.monkeypatch.delenv("HERDR_ENV")
    w.fake.add("s2", agents=[("api", "idle")])
    entry("ops", age=3 * DAY)                                           # pending (not running in s2)
    vanish(w, "s1", "ops")
    entry("api", age=3 * DAY)                                           # open
    vanish(w, "s1", "api")
    plain = report(capsys)
    assert len(rows(plain, PENDING)) == 1 and len(rows(plain, OPEN)) == 1
    as_agent(w, "s3")
    seen = report(capsys)
    assert rows(seen, "migrate") == []
    assert seen["hidden"] == base + 2                                   # the two rows, counted
    assert "s1" not in json.dumps([c for c in seen["checks"] if "migrate" in (c["id"] or "")])
    as_agent(w, "s1")                                                   # the control: an agent of the pool sees them
    mine = report(capsys)
    assert len(rows(mine, PENDING)) == 1 and len(rows(mine, OPEN)) == 1


def test_a_damaged_ledger_row_is_hidden_from_another_pool_too(w, capsys):
    path = migrate_ledger.path("s1")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("[")
    as_agent(w, "s3")
    assert rows(report(capsys), "migrate") == []
    as_agent(w, "s2")
    assert len(rows(report(capsys), DAMAGED)) == 1


def test_doctor_exit_code_is_unchanged_by_the_new_rows(w, capsys):
    before = report(capsys)
    entry("api")
    entry("ops", age=3 * DAY)
    vanish(w, "s1", "api")
    vanish(w, "s1", "ops")
    path = migrate_ledger.path("s3")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{")
    after = report(capsys)
    new = rows(after, "migrate")
    assert {c["state"] for c in new} == {"warn"} and len(new) == 3
    assert (after["exit_code"], after["level"], after["problems"]) == (before["exit_code"], before["level"], before["problems"])
    assert after["warnings"] == before["warnings"] + 3


def test_the_text_output_prints_the_rows_with_their_fix(w, capsys):
    entry("api")
    vanish(w, "s1", "api")
    try:
        cli.main(["doctor"])
    except SystemExit:
        pass
    out = capsys.readouterr().out
    assert "api moved s1 -> s2" in out and "runs nowhere" in out and "hk migrate --undo s1 --agents api" in out


def test_agent_twice_hint_names_hk_migrate(w, capsys):
    w.fake.add("s2", agents=[("api", "idle")])                          # api runs in s1 and in s2
    row = next(c for c in report(capsys)["checks"] if (c["id"] or "").startswith("agent_twice:api"))
    assert "(hk handoff moves every agent of a session; hk migrate moves chosen agents)" in row["fix"]


# --- how the rest of herdr-kit meets a migration -----------------------------------------------------------------

def test_placements_already_running_check_sees_a_migrated_agent_where_it_runs_now(w):
    """`web` is a project of `s1`, `s2` and `s4` (one pool): after its agent moved s1 -> s2, `read_world` lists it in s2
    and no longer in s1, which is what placement's "already running" check reads."""
    cfg = config.load(check_paths=False)
    project = next(p for p in cfg.projects if p.name == "web")
    entry("web")
    vanish(w, "s1", "web")
    w.fake.add("s2", agents=[("web", "idle")])
    ctx = placement.read_world(cfg, project, caller="human", caller_session=None)
    assert "web" in ctx.agents["s2"] and "web" not in ctx.agents["s1"]
    # the control: before the move the agent is where it was
    w.fake.sessions["s2"]["agents"].clear()
    w.fake.add("s1", agents=[("web", "idle")])
    ctx = placement.read_world(cfg, project, caller="human", caller_session=None)
    assert "web" in ctx.agents["s1"] and "web" not in ctx.agents["s2"]


def test_the_switch_never_migrates_and_drops_a_running_target():
    now = 1_800_000_000
    sessions = [("a", "pa"), ("b", "pb")]
    snaps = {"pa": {"at": now - 60, "seven_day_pct": 99, "seven_day_resets_at": str(now + 3 * DAY)},
             "pb": {"at": now - 60, "seven_day_pct": 10, "seven_day_resets_at": str(now + 3 * DAY)}}
    conf = {**config.SWITCH_DEFAULTS, "enabled": True}
    free = switch.decide(conf, sessions, snaps, {"a": True}, {}, now)
    assert free["target"] == "b"                                        # the control: an empty target is taken
    busy = switch.decide(conf, sessions, snaps, {"a": True, "b": True}, {}, now)
    assert busy["target"] is None
    assert next(c for c in busy["candidates"] if c["session"] == "b")["dropped"] == "running with agents"
    # a migration into b makes b a session with agents: the switch does not move a profile's agents into it either
    assert busy["blocked_code"] == "no_candidate"


def test_placement_busy_covers_the_target_of_a_migrate_marker(w):
    assert not placement._handoff_busy("s2") and not placement._handoff_busy("s1")         # the control
    put_marker("s2", pool="poola", pid=os.getpid(), began=time.time())
    assert placement._handoff_busy("s2") is True
    assert placement._handoff_busy("s1") is False        # <from> goes on: a migrate marker is no move out of it


def test_no_daemon_switch_placement_or_hook_path_calls_migrate(w, capsys, monkeypatch):
    monkeypatch.setenv("PATH", os.environ["PATH"] + os.pathsep + "/bin" + os.pathsep + "/usr/bin")
    names = ("plan", "migrate", "run")
    real_migrate = migrate.migrate
    seen = []
    for n in names:
        monkeypatch.setattr(migrate, n, lambda *a, _n=n, **k: pytest.fail(f"migrate.{_n} reached"))
    monkeypatch.setattr(migrate_ledger, "add", lambda *a, **k: pytest.fail("a ledger entry was written"))
    cfg = config.load(check_paths=False)
    monkeypatch.setattr(compact, "alarm", lambda *a: None)
    monkeypatch.setattr(hooks, "ci", lambda *a, **k: None)
    now = time.time()
    compact.tick(cfg, now, send=False)
    switch.tick(cfg, now)
    for argv in (["start", "api"], ["up", "s1"], ["open", "s1"]):
        try:
            cli.main(argv)
        except SystemExit:
            pass
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_SESSION", "s1")
    hooks.startup()
    capsys.readouterr()

    # the positive control: the same patch, counting instead of failing, sees the one command that reaches `migrate.plan`
    monkeypatch.setattr(migrate, "plan", lambda *a, **k: seen.append("plan") or (_ for _ in ()).throw(SystemExit(0)))
    monkeypatch.delenv("HERDR_ENV")
    monkeypatch.delenv("HERDR_SESSION")
    monkeypatch.setattr(migrate, "migrate", real_migrate)
    with pytest.raises(SystemExit):
        cli.main(["migrate", "s1", "s2", "--all", "--dry-run"])
    assert seen == ["plan"]


# --- the ghost pane by observation ------------------------------------------------------------------------------

def ghost_with(monkeypatch, panes, agents=(), running=True):
    reads = {("pane", "list"): {"panes": panes}, ("agent", "list"): {"agents": list(agents)}}
    monkeypatch.setattr(migrate.herdr, "result", lambda s, *a, **k: reads[a[:2]])
    return migrate.ghost({"s1": {"running": running}}, "s1", "kb", {"sid": "sid-kb", "to": "s2"})


@pytest.mark.parametrize("panes, agents, expect", [
    ([{"pane_id": "p1", "agent_session": {"value": "sid-kb"}}], [], True),                       # by the conversation id
    ([{"pane_id": "p1", "agent_session": {"value": "sid-x"}}], [{"name": "kb", "pane_id": "p1"}], True),   # by the record
    ([{"pane_id": "p1", "agent_session": {"value": "sid-x"}}], [{"name": "other", "pane_id": "p1"}], False),
    ([{"pane_id": "p1", "agent_session": {"value": "sid-x"}}], [], False),                       # another conversation
    ([{"pane_id": "p1", "agent": "claude", "agent_session": {"value": "sid-kb"}}], [], False),   # an agent runs in it
    ([{"pane_id": "p1"}], [{"name": "kb", "pane_id": "p1"}], False),                             # nothing to resume
    ([{"pane_id": "p1", "agent_session": "sid-kb"}], [], False),                                 # not a shape we can read
])
def test_the_ghost_pane_is_what_the_pane_list_and_the_record_show(monkeypatch, panes, agents, expect):
    assert ghost_with(monkeypatch, panes, agents) is expect
    assert ghost_with(monkeypatch, panes, agents, running=False) is False        # <from> down: nothing is resumed in it


# --- state written by v0.63.1 -------------------------------------------------------------------------------------

def v0631_marker(now):
    """The marker of a plain handoff s1 -> s2 as v0.63.1 wrote it: no `kind`, no `release`."""
    return {"from": "s1", "to": "s2", "layout": None, "refusals": [], "notes": [], "refused": {}, "conditions": {},
            "move": [{"agent": "api", "pane": "w1:p1", "sid": "sid-api", "cdir": "/home/user/.claude-a1", "status": "idle",
                      "cwd": "/home/user/api", "project": "api", "caller": False}],
            "pid": os.getpid(), "began": now - 30,
            "progress": {"api": {"state": "started", "why": "", "at": now - 5}},
            "wound": {"api": {"ready": "yes", "state": "/home/user/state/api.md", "resume": False}},
            "moved": {"api": ["projects/-api/sid-api.jsonl"]}}


def test_a_handoff_marker_and_last_file_of_v0_63_1_are_read_as_they_were(w, capsys):
    """0.64.0 reads what 0.63.1 left: the marker (no `kind`) is a handoff's, `hk open s1` follows it, the gate does not
    refuse, `hk handoff` sees no migration, nothing of the migration shows in the doctor."""
    from herdr_kit import reconcile
    now = time.time()
    literal = v0631_marker(now)
    path = handoff_progress.active_path("s2")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(literal, indent=1))
    assert handoff_progress.load("s2") == literal
    m = handoff_progress.load("s2")
    assert not handoff_progress.is_migrate(m) and not handoff_progress.stale(m)
    assert handoff_progress.moving_out("s1") == "s2" and handoff_progress.followed_to("s1", now) == "s2"
    assert handoff_progress.plan_agents(m) == {"api"}
    assert handoff_progress.summary(m) == "handoff s1 → s2 in progress, 1/1 started"
    assert handoff_progress.migrations_touching(["s1", "s2"]) == []
    assert migrate_ledger.blockers((0, 63, 0)) == [] and migrate_ledger.rollback_refusal("v0.63.0") is None
    assert reconcile.moved_out("s1") == {} and not migrate_ledger.path("s1").exists()
    assert rows(report(capsys), "migrate") == []
    handoff_progress.finish(m, "done")                                   # its end writes `last-from` as before
    last = json.loads(handoff_progress.last_path("s1").read_text())
    assert last["to"] == "s2" and last["outcome"] == "done" and not path.exists()
    assert handoff_progress.moving_out("s1") is None and handoff_progress.followed_to("s1", time.time()) == "s2"
    assert rows(report(capsys), "migrate") == []


def test_the_same_files_with_a_kind_migrate_are_no_move_out_of_from(w):
    """The positive control of the test above: the one key `kind: migrate` changes how the same marker is read."""
    now = time.time()
    path = handoff_progress.active_path("s2")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({**v0631_marker(now), "kind": "migrate", "release": NEW}))
    assert handoff_progress.moving_out("s1") is None and handoff_progress.followed_to("s1", now) is None
    assert handoff_progress.migrations_touching(["s1"]) and migrate_ledger.rollback_refusal("v0.63.0") is not None
