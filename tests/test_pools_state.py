# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""State per pool (the pool design, "State is namespaced by pool"): compact
state files, inbox, handoff and switch state live under `pools/<pool>/` for every pool but `default`, which keeps
today's paths; `hk pool adopt` moves a profile's old state there (a plan first, a backup, nothing deleted); until then
doctor says so and the daemon reads nothing in the old place."""
import errno
import hashlib
import json
import os
import shutil
from datetime import datetime
from pathlib import Path

import pytest

from herdr_kit import cli, compact, config, doctor, handoff, handoff_progress, inbox, pooladopt, pools, switch

CFG = '''
[[profile]]
name = "pd"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude-d1" }}
[[profile]]
name = "pw"
pool = "work"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude-w" }}
[[session]]
name = "sd"
profile = "pd"
projects = ["dapp"]
[[session]]
name = "sw"
profile = "pw"
projects = ["wapp"]
[[session]]
name = "sw2"
profile = "pw"
projects = ["wapp"]
[[project]]
name = "dapp"
path = "{home}/dapp"
agents = ["Dee", "Shared"]
[[project]]
name = "wapp"
path = "{home}/wapp"
agents = ["Wanda", "Shared"]
'''

SINGLE = '''
[[session]]
name = "sd"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude-d1" }}
projects = ["dapp"]
[[project]]
name = "dapp"
path = "{home}/dapp"
agents = ["Dee"]
'''

ONLY_WORK = '''
[[profile]]
name = "pw"
pool = "work"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude-w" }}
[[session]]
name = "sw"
profile = "pw"
projects = ["wapp"]
[[project]]
name = "wapp"
path = "{home}/wapp"
agents = ["Wanda"]
'''


@pytest.fixture
def cfg(home, write_config):
    write_config(CFG.format(home=home))
    return config.load(check_paths=False)


def state(*parts):
    return config.state_dir().joinpath(*parts)


def put(path, text="x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def message(body="hello"):
    return json.dumps({"id": "1-aa", "at": "2026-11-28T10:00:00+01:00", "from": "x/y", "pane": True, "to": "a/b",
                       "wake": False, "body": body})


def rule_of(cfg, session, agent):
    return compact.rule_for(cfg.compact, session, agent)


# --- the paths -------------------------------------------------------------------------------------------------

def test_default_pool_keeps_todays_paths(home, cfg):
    assert config.pool_state("default") == state()
    assert config.pool_state("default", "inbox") == state("inbox")
    # compact: the per-agent state file
    values = {"agent": "dee", "session": "sd"}
    pattern, latest = compact.state_paths(rule_of(cfg, "sd", "dee"), values, "default")
    assert pattern == config.expand(compact.DEFAULT_STATE.format(agent="dee")) and latest == ""
    assert compact.state_paths(rule_of(cfg, "sd", "dee"), values)[0] == pattern      # the pool is optional: default
    assert compact.DEFAULT_STATE == "~/.local/state/herdr-kit/compact/state/{agent}.md"
    # inbox
    assert inbox.root("default") == state("inbox") and inbox.root() == state("inbox")
    assert inbox.box("sd", "dee") == state("inbox", "sd", "dee")
    # handoff: the parked plan and the active marker
    assert handoff.pending_path("sd") == state("handoff", "pending-sd.json")
    assert handoff_progress.directory() == state("handoff")
    assert handoff_progress.active_path("sd") == state("handoff", "active-sd.json")
    assert handoff_progress.last_path("sd") == state("handoff", "last-from-sd.json")
    # switch
    assert switch.state_path() == state("switch", "state.json")
    assert switch.state_path("default") == state("switch", "state.json")


def test_a_single_pool_install_keeps_every_path(home, write_config):
    write_config(SINGLE.format(home=home))
    assert inbox.box("sd", "dee") == state("inbox", "sd", "dee")
    assert handoff.pending_path("sd") == state("handoff", "pending-sd.json")
    assert handoff_progress.active_path("sd") == state("handoff", "active-sd.json")
    assert not state("pools").exists()


def test_other_pool_uses_pools_prefix(home, cfg):
    assert config.pool_state("work", "a", "b") == state("pools", "work", "a", "b")
    assert config.pool_state("work") == state("pools", "work")
    values = {"agent": "wanda", "session": "sw"}
    pattern, _ = compact.state_paths(rule_of(cfg, "sw", "wanda"), values, "work")
    assert pattern == str(state("pools", "work", "compact", "state", "wanda.md"))
    assert inbox.root("work") == state("pools", "work", "inbox")
    assert inbox.box("sw", "wanda") == state("pools", "work", "inbox", "sw", "wanda")      # through the session's pool
    assert inbox.box("sw", "wanda", "work") == inbox.box("sw", "wanda")
    assert handoff.pending_path("sw") == state("pools", "work", "handoff", "pending-sw.json")
    assert handoff_progress.directory("work") == state("pools", "work", "handoff")
    assert handoff_progress.active_path("sw") == state("pools", "work", "handoff", "active-sw.json")
    assert handoff_progress.last_path("sw") == state("pools", "work", "handoff", "last-from-sw.json")
    assert switch.state_path("work") == state("pools", "work", "switch", "state.json")


def test_every_session_of_the_default_pool_stays_where_it_was_next_to_a_named_pool(home, cfg):
    assert inbox.box("sd", "dee") == state("inbox", "sd", "dee")
    assert handoff.pending_path("sd") == state("handoff", "pending-sd.json")


@pytest.mark.parametrize("bad", ["../x", "a/b", "..", ".", "", "work\n", "Work", "a b", "/etc", "w\0"])
def test_a_pool_name_that_is_not_a_safe_path_component_is_refused(home, bad):
    with pytest.raises(ValueError):
        config.pool_state(bad, "inbox")


def test_the_handoff_abort_flag_has_no_session_and_stays_global(home, cfg):
    assert handoff.abort_path() == state("handoff", "ABORT")


# --- multi counts pools that have sessions -----------------------------------------------------------------------

def test_one_named_pool_with_an_empty_default_is_not_multi_pool(home, write_config):
    write_config(ONLY_WORK.format(home=home))
    only = config.load(check_paths=False)
    assert {p.name for p in only.pools} == {"default", "work"} and not pools.multi(only)


def test_two_pools_with_sessions_are_multi_pool(home, cfg):
    assert pools.multi(cfg)


def test_a_single_default_pool_is_not_multi_pool(home, write_config):
    write_config(SINGLE.format(home=home))
    assert not pools.multi(config.load(check_paths=False))


def test_a_named_pool_without_sessions_does_not_make_multi_pool(home, write_config):
    write_config(SINGLE.format(home=home) + '[[profile]]\nname = "idle"\npool = "spare"\n'
                 'env = { CLAUDE_CONFIG_DIR = "~/.claude-idle" }\n')
    assert not pools.multi(config.load(check_paths=False))


# --- the mailboxes of every pool are listed ----------------------------------------------------------------------

def test_mailboxes_lists_every_pool_root_and_the_old_place(home, cfg):
    put(inbox.box("sd", "dee") / "1.json", message())
    put(inbox.box("sw", "wanda") / "1.json", message())
    put(state("inbox", "sw2", "lost") / "1.json", message())              # a session of work, left in the old place
    found = sorted(str(d.relative_to(state())) for d in inbox.mailboxes(cfg))
    assert found == ["inbox/sd/dee", "inbox/sw2/lost", "pools/work/inbox/sw/wanda"]


def test_the_inbox_override_keeps_the_pools_next_to_it(home, cfg, monkeypatch):
    monkeypatch.setenv("HERDR_KIT_INBOX_DIR", str(home / "x" / "in"))
    assert inbox.root("default") == home / "x" / "in"
    assert inbox.root("work") == home / "x" / "pools" / "work" / "in"


# --- hk pool adopt ---------------------------------------------------------------------------------------------

def old_state(home):
    """State of both pools in the old (global) place; returns the paths of the work profile's."""
    work = {
        "inbox": put(state("inbox", "sw", "wanda", "1.json"), message("for wanda")),
        "read": put(state("inbox", "sw", "wanda", "read", "0.json"), message("old")),
        "inbox2": put(state("inbox", "sw2", "lead", "1.json"), message("for lead")),
        "pending": put(state("handoff", "pending-sw.json"), '{"to": "sw"}'),
        "active": put(state("handoff", "active-sw.json"), '{"to": "sw"}'),
        "last": put(state("handoff", "last-from-sw2.json"), '{"to": "sw"}'),
        "wanda": put(state("compact", "state", "wanda.md"), "wanda state"),
    }
    other = {
        "dee_inbox": put(state("inbox", "sd", "dee", "1.json"), message("for dee")),
        "dee_pending": put(state("handoff", "pending-sd.json"), "{}"),
        "dee": put(state("compact", "state", "dee.md"), "dee state"),
        "shared": put(state("compact", "state", "shared.md"), "shared by both pools"),
        "log": put(state("compact", "log.ndjson"), "{}"),
        "switch": put(state("switch", "state.json"), "{}"),
    }
    return work, other


def test_adopt_prints_a_plan_and_moves_nothing_by_default(home, cfg):
    work, other = old_state(home)
    moves = pooladopt.adopt(cfg, "pw")
    assert moves and all(m.src.exists() and not m.dst.exists() for m in moves)
    assert not state("pools").exists()


def test_adopt_moves_a_profiles_state_and_keeps_a_backup(home, cfg):
    work, other = old_state(home)
    moves = pooladopt.adopt(cfg, "pw", apply=True)
    for key in ("inbox", "read", "inbox2", "pending", "active", "last", "wanda"):
        assert not work[key].exists(), key
    assert (state("pools", "work", "inbox", "sw", "wanda", "1.json").read_text() == message("for wanda"))
    assert (state("pools", "work", "inbox", "sw", "wanda", "read", "0.json").exists())
    assert (state("pools", "work", "inbox", "sw2", "lead", "1.json").exists())
    assert state("pools", "work", "handoff", "pending-sw.json").read_text() == '{"to": "sw"}'
    assert state("pools", "work", "handoff", "active-sw.json").exists()
    assert state("pools", "work", "handoff", "last-from-sw2.json").exists()
    assert state("pools", "work", "compact", "state", "wanda.md").read_text() == "wanda state"
    # what belongs to the default pool, or to the whole daemon, is not touched
    for p in other.values():
        assert p.exists(), p
    # an agent both pools declare: its file is not copied (content never crosses a pool): the pool starts without it
    assert not state("pools", "work", "compact", "state", "shared.md").exists()
    assert not any(m.src == other["shared"] for m in moves)
    # nothing was deleted: every file that moved has a backup with its content
    backups = sorted(p.read_text() for p in config.backup_dir().glob("*.bak-*"))
    assert message("for wanda") in backups and "wanda state" in backups and '{"to": "sw"}' in backups
    # and the daemon now reads the new place
    assert [m["body"] for _, m in inbox.pending("sw", "wanda")] == ["for wanda"]


SHARED = "not adopted: shared by another pool's agent; the pool starts without it"
SWITCH = "not adopted: switch state is rebuilt per pool"


def test_adopt_leaves_a_file_another_pools_agent_uses_and_says_so(home, cfg, capsys):
    work, other = old_state(home)
    left = pooladopt.left_behind(cfg, "pw")
    assert [(n.src, n.why) for n in left if n.src == other["shared"]] == [(other["shared"], SHARED)]
    assert [n.why for n in left if n.src != other["shared"]] == [SWITCH]      # the switch state: a line, no file named
    cli.main(["pool", "adopt", "pw"])
    out = capsys.readouterr().out
    assert SHARED in out and str(other["shared"]) in out and SWITCH in out
    cli.main(["pool", "adopt", "pw", "--apply"])
    out = capsys.readouterr().out
    assert SHARED in out and SWITCH in out
    assert other["shared"].read_text() == "shared by both pools"                # left in place, not deleted
    assert not state("pools", "work", "compact", "state", "shared.md").exists()
    assert other["switch"].exists() and not state("pools", "work", "switch").exists()


def test_adopt_says_nothing_about_a_shared_file_that_is_not_there(home, cfg):
    old_state(home)
    state("compact", "state", "shared.md").unlink()
    assert [n.why for n in pooladopt.left_behind(cfg, "pw")] == [SWITCH]


def test_adopt_is_idempotent_once_everything_moved(home, cfg):
    old_state(home)
    pooladopt.adopt(cfg, "pw", apply=True)
    assert pooladopt.adopt(cfg, "pw", apply=True) == []


def test_adopt_refuses_when_the_target_exists(home, cfg):
    work, _ = old_state(home)
    put(state("pools", "work", "inbox", "sw", "wanda", "1.json"), message("a different message"))
    before = {k: p.read_text() for k, p in work.items()}
    with pytest.raises(pooladopt.AdoptError) as e:
        pooladopt.adopt(cfg, "pw", apply=True)
    assert "already exists" in str(e.value) and str(state("pools", "work", "inbox", "sw", "wanda", "1.json")) in str(e.value)
    assert {k: p.read_text() for k, p in work.items()} == before                # nothing moved, not even the rest
    assert not list(config.backup_dir().glob("*")) if config.backup_dir().exists() else True


def test_adopt_merges_an_inbox_session_folder_file_by_file(home, cfg):
    old = put(state("inbox", "sw", "Wanda", "m1.json"), message("one"))
    read = put(state("inbox", "sw", "Wanda", "read", "m0.json"), message("zero"))
    new = put(state("pools", "work", "inbox", "sw", "Wanda", "m2.json"), message("arrived later"))
    moves = pooladopt.adopt(cfg, "pw", apply=True)
    assert {m.src for m in moves} >= {old, read} and new not in {m.dst for m in moves}
    assert not old.exists() and not read.exists()
    assert state("pools", "work", "inbox", "sw", "Wanda", "m1.json").read_text() == message("one")
    assert state("pools", "work", "inbox", "sw", "Wanda", "read", "m0.json").read_text() == message("zero")
    assert new.read_text() == message("arrived later")
    assert state("inbox", "sw", "Wanda").is_dir()                               # nothing is deleted, not even folders


def test_adopt_refuses_only_a_conflicting_target(home, cfg):
    old = put(state("inbox", "sw", "Wanda", "m1.json"), message("one"))
    other = put(state("inbox", "sw", "Wanda", "m3.json"), message("three"))
    target = put(state("pools", "work", "inbox", "sw", "Wanda", "m1.json"), message("different"))
    with pytest.raises(pooladopt.AdoptError) as e:
        pooladopt.adopt(cfg, "pw", apply=True)
    assert str(target) in str(e.value)
    assert old.exists() and other.exists() and not state("pools", "work", "inbox", "sw", "Wanda", "m3.json").exists()
    target.write_text(message("one"))                                           # identical bytes: no conflict
    got = pooladopt.adopt(cfg, "pw", apply=True)
    assert [(i.src, i.dst) for i in got.identical] == [(old, target)]
    assert [m.src for m in got if m.src in (old, other)] == [other]
    assert old.read_text() == message("one")                                    # the source is kept
    again = pooladopt.adopt(cfg, "pw", apply=True)
    assert list(again) == [] and [i.src for i in again.identical] == [old]
    assert "pool_state_unadopted" not in pool_rows(cfg)


def test_adopt_refuses_a_directory_where_a_file_is_wanted_and_the_reverse(home, cfg):
    old = put(state("inbox", "sw", "Wanda", "m1.json"), message("one"))
    put(state("pools", "work", "inbox", "sw", "Wanda", "m1.json", "x"), "dir in the way")
    with pytest.raises(pooladopt.AdoptError):
        pooladopt.adopt(cfg, "pw")
    assert old.exists()


def test_adopt_refuses_when_a_target_is_a_link(home, cfg):
    old = put(state("inbox", "sw", "Wanda", "m1.json"), message("one"))
    outside = put(home / "outside.json", message("one"))                        # even with the same bytes
    target = state("pools", "work", "inbox", "sw", "Wanda", "m1.json")
    target.parent.mkdir(parents=True)
    target.symlink_to(outside)
    with pytest.raises(pooladopt.AdoptError) as e:
        pooladopt.adopt(cfg, "pw", apply=True)
    assert str(target) in str(e.value) and old.exists()


def test_adopt_session_a_does_not_take_the_abandoned_marker_of_session_a_dash_b(home, write_config):
    write_config(CFG.format(home=home).replace('name = "sw2"', 'name = "a-b"').replace(
        'name = "sw"\nprofile', 'name = "a"\nprofile'))
    cfg = config.load(check_paths=False)
    marker = put(state("handoff", "abandoned-a-b-20261128T101010.json"), "{}")
    own = put(state("handoff", "abandoned-a-20261128T101010.json"), "{}")
    names = {s.name for s in cfg.sessions}
    assert {"a", "a-b"} <= names
    moves = pooladopt.plan(cfg, "pw")
    src = {m.src for m in moves}
    assert marker in src and own in src
    for session in ("a", "a-b"):
        pat = handoff_progress.abandoned_glob(session)
        assert bool(pat.match(marker.name)) is (session == "a-b")
        assert bool(pat.match(own.name)) is (session == "a")
    assert handoff_progress.abandoned_name("a", "20261128T101010") == own.name


def test_adopt_refuses_a_profile_of_the_default_pool_and_an_unknown_one(home, cfg):
    old_state(home)
    with pytest.raises(pooladopt.AdoptError) as e:
        pooladopt.adopt(cfg, "pd")
    assert "default" in str(e.value) and "keeps" in str(e.value)
    with pytest.raises(pooladopt.AdoptError) as e:
        pooladopt.adopt(cfg, "nope")
    assert "pw" in str(e.value)


def test_adopt_never_follows_a_link_out_of_the_state_dir(home, cfg):
    outside = home / "outside"
    put(outside / "1.json", message("secret"))
    (state("inbox") / "sw").parent.mkdir(parents=True, exist_ok=True)
    (state("inbox") / "sw").symlink_to(outside, target_is_directory=True)
    assert [m for m in pooladopt.adopt(cfg, "pw") if m.src == state("inbox", "sw")] == []
    assert (outside / "1.json").exists()


def test_the_cli_prints_the_plan_and_applies_with_a_flag(home, cfg, capsys):
    work, _ = old_state(home)
    assert cli.main(["pool", "adopt", "pw"]) == 0
    out = capsys.readouterr().out
    assert "plan" in out.lower() and str(work["wanda"]) in out and "--apply" in out and work["wanda"].exists()
    assert cli.main(["pool", "adopt", "pw", "--apply"]) == 0
    assert not work["wanda"].exists()
    assert state("pools", "work", "compact", "state", "wanda.md").exists()
    with pytest.raises(SystemExit):
        cli.main(["pool", "adopt", "pd"])
    with pytest.raises(SystemExit):
        cli.main(["pool", "adopt"])



# --- hk pool adopt: journal, rollback, resume, verified move, undo ---------------------------------------------

def read_journal(path):
    return json.loads(path.read_text())


def write_journal(profile, moves, state_name="moving", done=()):
    """A journal as adopt writes it, for the tests that start from an interrupted run."""
    path = pooladopt.journal_path(profile, "20261129T120000")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"profile": profile, "pool": "work", "started": "2026-11-29T12:00:00+0000",
                                "moves": [{"src": str(m.src), "dst": str(m.dst), "backup": None,
                                           "done": m in done} for m in moves], "state": state_name}))
    return path


def test_journal_path_is_under_the_state_dir_outside_every_pool(home):
    got = pooladopt.journal_path("pw", "20261129T101500")
    assert got == state("adopt", "pw-20261129T101500.json")
    assert "pools" not in got.relative_to(state()).parts


def test_adopt_writes_its_journal_before_it_moves_anything(home, cfg, monkeypatch):
    work, _ = old_state(home)
    planned = pooladopt.plan(cfg, "pw")
    seen = []

    def boom(src, dst):
        seen.append(sorted(state("adopt").glob("pw-*.json")))
        raise OSError("disk gone")
    monkeypatch.setattr(pooladopt, "move_file", boom)
    with pytest.raises(pooladopt.AdoptError):
        pooladopt.adopt(cfg, "pw", apply=True)
    assert len(seen) == 1 and len(seen[0]) == 1                    # the journal existed when the first move was tried
    journal = read_journal(seen[0][0])
    assert journal["profile"] == "pw" and journal["pool"] == "work" and journal["started"]
    assert [(m["src"], m["dst"]) for m in journal["moves"]] == [(str(m.src), str(m.dst)) for m in planned]
    assert all(m["done"] is False and m["backup"] for m in journal["moves"])
    assert (seen[0][0].stat().st_mode & 0o777) == 0o600


def test_adopt_rolls_back_after_a_partial_failure(home, cfg, monkeypatch):
    work, _ = old_state(home)
    planned = pooladopt.plan(cfg, "pw")
    first, second = planned[0], planned[1]
    real, calls = pooladopt.move_file, []

    def flaky(src, dst):
        calls.append(src)
        if len(calls) == 2:
            raise OSError("no space left")
        return real(src, dst)
    monkeypatch.setattr(pooladopt, "move_file", flaky)
    with pytest.raises(pooladopt.AdoptError) as e:
        pooladopt.adopt(cfg, "pw", apply=True)
    msg = str(e.value)
    assert str(second.src) in msg and "rolled back" in msg and "no space left" in msg
    assert first.src.read_bytes() and not first.dst.exists()          # the first file is back where it was
    assert all(m.src.exists() and not m.dst.exists() for m in planned)
    (journal,) = state("adopt").glob("pw-*.json")
    assert str(journal) in msg and read_journal(journal)["state"] == "undone"
    assert not any(p.is_file() for p in state("pools").rglob("*"))    # no file left in the new place
    assert len(list(config.backup_dir().glob("*.bak-*"))) >= len(planned)       # backups kept


def test_adopt_resume_finishes_an_interrupted_run(home, cfg):
    work, _ = old_state(home)
    planned = pooladopt.plan(cfg, "pw")
    first = planned[0]
    first.dst.parent.mkdir(parents=True, exist_ok=True)
    first.src.rename(first.dst)                                       # the run died after the first file
    journal = write_journal("pw", planned, done=[first])
    pooladopt.resume(journal)
    assert all(m.dst.exists() and not m.src.exists() for m in planned)
    data = read_journal(journal)
    assert data["state"] == "done" and all(m["done"] for m in data["moves"])


def test_adopt_refuses_a_second_run_while_a_moving_journal_exists(home, cfg, capsys):
    work, _ = old_state(home)
    planned = pooladopt.plan(cfg, "pw")
    journal = write_journal("pw", planned)
    with pytest.raises(SystemExit) as e:
        cli.main(["pool", "adopt", "pw", "--apply"])
    msg = str(e.value)
    assert str(journal) in msg and f"--resume {journal}" in msg and f"--undo {journal}" in msg
    assert all(m.src.exists() and not m.dst.exists() for m in planned)         # nothing started
    assert cli.main(["pool", "adopt", "pw"]) == 0                              # the plan alone is still fine


def test_the_cli_resumes_and_undoes_by_journal_path(home, cfg, capsys):
    work, _ = old_state(home)
    planned = pooladopt.plan(cfg, "pw")
    journal = write_journal("pw", planned)
    assert cli.main(["pool", "adopt", "pw", "--resume", str(journal)]) == 0
    assert read_journal(journal)["state"] == "done" and all(m.dst.exists() for m in planned)
    capsys.readouterr()
    assert cli.main(["pool", "adopt", "pw", "--undo", str(journal)]) == 0
    assert read_journal(journal)["state"] == "undone" and all(m.src.exists() for m in planned)
    with pytest.raises(SystemExit):                                   # a journal of another profile is not taken
        cli.main(["pool", "adopt", "pd", "--undo", str(journal)])


def test_apply_prints_the_journal_first(home, cfg, capsys):
    old_state(home)
    assert cli.main(["pool", "adopt", "pw", "--apply"]) == 0
    (journal,) = state("adopt").glob("pw-*.json")
    assert capsys.readouterr().out.splitlines()[0] == f"journal: {journal}"
    assert read_journal(journal)["state"] == "done"


class TestVerifiedCrossFilesystemMove:
    @pytest.fixture
    def exdev(self, monkeypatch):
        def cross(src, dst, *a, **k):
            raise OSError(errno.EXDEV, "Invalid cross-device link")
        monkeypatch.setattr(os, "rename", cross)
        monkeypatch.setattr(os, "link", cross)

    def files(self, home):
        src = put(home / "from" / "a.json", "payload\n" * 1000)
        return src, home / "to" / "a.json"

    def test_a_good_copy_replaces_the_target_then_removes_the_source(self, home, exdev):
        src, dst = self.files(home)
        pooladopt.move_file(src, dst)
        assert dst.read_text() == "payload\n" * 1000 and not src.exists()
        assert not dst.with_name("a.json.tmp").exists()

    def test_a_copy_that_raises_midway_leaves_the_source_and_no_target(self, home, exdev, monkeypatch):
        src, dst = self.files(home)

        def torn(fd, data):
            raise OSError(errno.ENOSPC, "No space left on device")
        monkeypatch.setattr(os, "write", torn)
        with pytest.raises(OSError):
            pooladopt.move_file(src, dst)
        assert src.read_text() == "payload\n" * 1000
        assert not dst.exists() and not dst.with_name("a.json.tmp").exists()

    def test_a_copy_that_differs_is_refused_and_the_source_stays(self, home, exdev, monkeypatch):
        src, dst = self.files(home)
        real = pooladopt.sha256
        monkeypatch.setattr(pooladopt, "sha256", lambda p: "bad" if str(p).endswith(".tmp") else real(p))
        with pytest.raises(pooladopt.AdoptError) as e:
            pooladopt.move_file(src, dst)
        assert "verif" in str(e.value) and str(src) in str(e.value)
        assert src.exists() and not dst.exists() and not dst.with_name("a.json.tmp").exists()

    def test_a_source_that_cannot_be_removed_is_reported_not_fatal(self, home, cfg, exdev, monkeypatch, capsys):
        work, _ = old_state(home)
        planned = pooladopt.plan(cfg, "pw")
        stuck = planned[0].src
        real = os.unlink

        def unlink(path, *a, **k):
            if str(path) == str(stuck):
                raise PermissionError(errno.EACCES, "Permission denied")
            return real(path, *a, **k)
        monkeypatch.setattr(os, "unlink", unlink)
        got = pooladopt.adopt(cfg, "pw", apply=True)
        assert got.left == [stuck] and stuck.exists() and planned[0].dst.exists()
        assert planned[0].dst.read_bytes() == stuck.read_bytes()
        data = read_journal(got.journal)
        assert data["state"] == "done" and all(m["done"] for m in data["moves"])
        assert [m["src"] for m in data["moves"] if m.get("source_left")] == [str(stuck)]


def test_the_cli_lists_a_source_that_was_left(home, cfg, capsys, monkeypatch):
    work, _ = old_state(home)
    stuck = pooladopt.plan(cfg, "pw")[0].src
    real = pooladopt.move_file

    def leave(src, dst):
        real(src, dst)
        if src == stuck:                       # as if the unlink had failed
            dst_bytes = dst.read_bytes()
            src.write_bytes(dst_bytes)
            return True
        return False
    monkeypatch.setattr(pooladopt, "move_file", leave)
    assert cli.main(["pool", "adopt", "pw", "--apply"]) == 0
    out = capsys.readouterr().out
    assert "left in place" in out and str(stuck) in out


def test_undo_puts_every_moved_file_back(home, cfg):
    work, _ = old_state(home)
    got = pooladopt.adopt(cfg, "pw", apply=True)
    before = {m.src: m.dst.read_bytes() for m in got}
    back = pooladopt.undo(got.journal)
    assert sorted(back) == sorted(pooladopt.Move(m.dst, m.src) for m in got)
    assert all(m.src.read_bytes() == before[m.src] and not m.dst.exists() for m in got)
    assert read_journal(got.journal)["state"] == "undone"
    assert pooladopt.plan(cfg, "pw") == got                           # the state is as it was: adopt could run again


def test_undo_refuses_before_moving_anything_when_an_old_path_is_taken_by_another_file(home, cfg):
    work, _ = old_state(home)
    got = pooladopt.adopt(cfg, "pw", apply=True)
    put(got[-1].src, "somebody else wrote here")
    with pytest.raises(pooladopt.AdoptError) as e:
        pooladopt.undo(got.journal)
    assert str(got[-1].src) in str(e.value)
    assert all(m.dst.exists() for m in got[:-1]) and read_journal(got.journal)["state"] == "done"



# --- fix round 1: undo covers an unwritten done flag, errors name the journal, placement never overwrites ---------

def write_sha_journal(profile, moves, done=(), source_left=()):
    """Like write_journal, with the sha256 of each source's bytes (as adopt records them); call before anything moves."""
    path = write_journal(profile, moves, done=done)
    data = json.loads(path.read_text())
    for rec, m in zip(data["moves"], moves, strict=True):
        rec["sha256"] = hashlib.sha256((m.dst if m.dst.exists() else m.src).read_bytes()).hexdigest()
        if m in source_left:
            rec["source_left"] = True
    path.write_text(json.dumps(data))
    return path


def test_undo_covers_a_move_whose_done_flag_was_never_written(home, cfg):
    old_state(home)
    planned = pooladopt.plan(cfg, "pw")
    first = planned[0]
    want = first.src.read_bytes()
    journal = write_sha_journal("pw", planned)                         # nothing marked done
    first.dst.parent.mkdir(parents=True, exist_ok=True)
    first.src.rename(first.dst)                                        # the run died after the move, before the flag
    back = pooladopt.undo(journal)
    assert first.src.read_bytes() == want and not first.dst.exists() and pooladopt.Move(first.dst, first.src) in back
    assert read_journal(journal)["state"] == "undone"


def test_undo_does_not_take_a_file_it_did_not_move(home, cfg):
    old_state(home)
    planned = pooladopt.plan(cfg, "pw")
    journal = write_sha_journal("pw", planned)
    put(planned[0].dst, "somebody else's file with other bytes")    # a stranger at dst, the source still in place
    pooladopt.undo(journal)
    assert planned[0].dst.read_text() == "somebody else's file with other bytes" and planned[0].src.exists()


def test_a_failing_rollback_names_the_journal_and_keeps_both_errors(home, cfg, monkeypatch):
    old_state(home)
    planned = pooladopt.plan(cfg, "pw")
    real, calls = pooladopt.move_file, []

    def flaky(src, dst):
        calls.append(src)
        if len(calls) == 2:
            raise OSError(errno.ENOSPC, "no space left")
        if len(calls) == 3:                                            # the rollback of the first file
            raise OSError(errno.EIO, "input/output error")
        return real(src, dst)
    monkeypatch.setattr(pooladopt, "move_file", flaky)
    with pytest.raises(pooladopt.AdoptError) as e:
        pooladopt.adopt(cfg, "pw", apply=True)
    msg = str(e.value)
    (journal,) = state("adopt").glob("pw-*.json")
    assert str(journal) in msg and f"--undo {journal}" in msg and f"--resume {journal}" in msg
    assert "no space left" in msg and "input/output error" in msg and str(planned[1].src) in msg
    assert read_journal(journal)["state"] == "moving"


@pytest.mark.parametrize("flag", ["--undo", "--resume"])
def test_the_cli_reports_a_failing_move_without_a_traceback(home, cfg, monkeypatch, flag):
    old_state(home)
    planned = pooladopt.plan(cfg, "pw")
    first = planned[0]
    first.dst.parent.mkdir(parents=True, exist_ok=True)
    first.src.rename(first.dst)
    journal = write_sha_journal("pw", planned, done=[first])

    def broken(src, dst):
        raise OSError(errno.EIO, "input/output error")
    monkeypatch.setattr(pooladopt, "move_file", broken)
    with pytest.raises(SystemExit) as e:
        cli.main(["pool", "adopt", "pw", flag, str(journal)])
    assert isinstance(e.value.code, str) and "input/output error" in e.value.code and str(journal) in e.value.code
    assert read_journal(journal)["state"] == "moving"


def test_adopt_never_overwrites_a_file_that_appeared_after_planning(home, cfg, monkeypatch):
    old_state(home)
    planned = pooladopt.plan(cfg, "pw")
    victim = planned[1].dst
    real, hit = config.backup, []

    def backup(path):                                                  # between the plan and the move
        if not hit:
            hit.append(1)
            put(victim, "a message that arrived in the meantime")
        return real(path)
    monkeypatch.setattr(config, "backup", backup)
    with pytest.raises(pooladopt.AdoptError) as e:
        pooladopt.adopt(cfg, "pw", apply=True)
    assert str(victim) in str(e.value) and "rolled back" in str(e.value)
    assert victim.read_text() == "a message that arrived in the meantime"
    assert all(m.src.exists() for m in planned) and not planned[0].dst.exists()
    (journal,) = state("adopt").glob("pw-*.json")
    assert read_journal(journal)["state"] == "undone"


@pytest.mark.parametrize("how", ["link", "no-link", "exdev", "exdev-no-link"])
def test_move_file_never_overwrites_a_target(home, monkeypatch, how):
    src = put(home / "from" / "a.json", "new")
    dst = put(home / "to" / "a.json", "arrived first")
    if how in ("no-link", "exdev-no-link"):
        monkeypatch.setattr(os, "link", lambda *a, **k: (_ for _ in ()).throw(OSError(errno.EPERM, "no links")))
    if how.startswith("exdev"):
        monkeypatch.setattr(os, "rename", lambda *a, **k: (_ for _ in ()).throw(OSError(errno.EXDEV, "xdev")))
        if how == "exdev":
            monkeypatch.setattr(os, "link", lambda *a, **k: (_ for _ in ()).throw(OSError(errno.EXDEV, "xdev")))
    with pytest.raises(pooladopt.AdoptError):
        pooladopt.move_file(src, dst)
    assert dst.read_text() == "arrived first" and src.read_text() == "new"
    assert not dst.with_name("a.json.tmp").exists()


def test_a_target_that_appears_during_the_verified_copy_is_not_overwritten(home, monkeypatch):
    src = put(home / "from" / "a.json", "new")
    dst = home / "to" / "a.json"
    real_link = os.link

    def link(a, b, *rest, **k):                        # a link from the source crosses devices, one from the copy does not
        if not str(a).endswith(".tmp"):
            raise OSError(errno.EXDEV, "xdev")
        return real_link(a, b, *rest, **k)
    monkeypatch.setattr(os, "link", link)
    monkeypatch.setattr(os, "rename", lambda *a, **k: (_ for _ in ()).throw(OSError(errno.EXDEV, "xdev")))
    real = pooladopt.sha256

    def sha(path):
        if str(path).endswith(".tmp") and not dst.exists():
            put(dst, "arrived during the copy")
        return real(path)
    monkeypatch.setattr(pooladopt, "sha256", sha)
    with pytest.raises(pooladopt.AdoptError):
        pooladopt.move_file(src, dst)
    assert dst.read_text() == "arrived during the copy" and src.read_text() == "new"
    assert not dst.with_name("a.json.tmp").exists()


def test_a_linked_ancestor_of_a_target_is_a_conflict(home, cfg):
    old_state(home)
    other = home / "elsewhere"
    other.mkdir()
    box = state("pools", "work", "inbox")
    box.mkdir(parents=True)
    (box / "sw").symlink_to(other, target_is_directory=True)             # the grandparent of .../sw/wanda/1.json
    with pytest.raises(pooladopt.AdoptError):
        pooladopt.plan(cfg, "pw")
    assert not list(other.rglob("*"))



def test_the_verified_copy_keeps_the_modification_time(home, monkeypatch):
    src = put(home / "from" / "a.json", "payload")
    os.utime(src, ns=(1_600_000_000_000_000_000, 1_600_000_001_000_000_000))
    monkeypatch.setattr(os, "rename", lambda *a, **k: (_ for _ in ()).throw(OSError(errno.EXDEV, "xdev")))
    monkeypatch.setattr(os, "link", lambda *a, **k: (_ for _ in ()).throw(OSError(errno.EXDEV, "xdev")))
    dst = home / "to" / "a.json"
    pooladopt.move_file(src, dst)
    assert dst.stat().st_mtime_ns == 1_600_000_001_000_000_000


def test_resume_with_an_identical_target_keeps_the_source_and_marks_it_left(home, cfg):
    old_state(home)
    planned = pooladopt.plan(cfg, "pw")
    first = planned[0]
    first.dst.parent.mkdir(parents=True, exist_ok=True)
    first.dst.write_bytes(first.src.read_bytes())                      # the copy is there, the source too
    journal = write_sha_journal("pw", planned)
    pooladopt.resume(journal)
    data = read_journal(journal)
    assert first.src.exists() and data["state"] == "done" and data["moves"][0]["source_left"] is True
    assert all(m.dst.exists() for m in planned)


def test_resume_refuses_a_target_with_other_content(home, cfg):
    old_state(home)
    planned = pooladopt.plan(cfg, "pw")
    journal = write_sha_journal("pw", planned)
    put(planned[0].dst, "other bytes")
    with pytest.raises(pooladopt.AdoptError) as e:
        pooladopt.resume(journal)
    assert str(planned[0].dst) in str(e.value) and planned[0].dst.read_text() == "other bytes"
    assert planned[0].src.exists() and read_journal(journal)["state"] == "moving"


def test_undo_of_a_move_whose_source_was_left_drops_only_the_copy(home, cfg):
    old_state(home)
    planned = pooladopt.plan(cfg, "pw")
    first = planned[0]
    first.dst.parent.mkdir(parents=True, exist_ok=True)
    first.dst.write_bytes(first.src.read_bytes())
    journal = write_sha_journal("pw", planned, done=[first], source_left=[first])
    back = pooladopt.undo(journal)
    assert first.src.exists() and not first.dst.exists() and back == []
    assert read_journal(journal)["state"] == "undone"


# --- final wave: what undo and resume must not take for granted ------------------------------------------------

def test_undo_reports_a_moved_file_whose_bytes_changed_and_does_not_call_the_run_undone(home, cfg):
    """The move was done but never flagged, and the file in the new place is no longer what the journal recorded (the
    source is gone): it cannot be vouched for, so it stays and the journal is not `undone`, with a message that names it."""
    old_state(home)
    planned = pooladopt.plan(cfg, "pw")
    first, second = planned[0], planned[1]
    journal = write_sha_journal("pw", planned)
    for m in (first, second):
        m.dst.parent.mkdir(parents=True, exist_ok=True)
        m.src.rename(m.dst)
    first.dst.write_text("changed after the move")
    with pytest.raises(pooladopt.AdoptError) as e:
        pooladopt.undo(journal)
    assert str(first.dst) in str(e.value) and str(journal) in str(e.value)
    assert first.dst.read_text() == "changed after the move" and not first.src.exists()      # left where it is
    assert second.src.exists() and not second.dst.exists()                                   # the rest went back
    assert read_journal(journal)["state"] != "undone"


def test_resume_finishes_a_move_that_died_between_the_link_and_the_unlink(home, cfg):
    """Two names for one file (the link was made, the source name not yet removed): the move is finished, not left."""
    old_state(home)
    planned = pooladopt.plan(cfg, "pw")
    first = planned[0]
    first.dst.parent.mkdir(parents=True, exist_ok=True)
    os.link(first.src, first.dst)
    journal = write_sha_journal("pw", planned)
    made = pooladopt.resume(journal)
    data = read_journal(journal)
    assert not first.src.exists() and first.dst.exists() and first in made
    assert "source_left" not in data["moves"][0] and data["state"] == "done"


def test_resume_does_not_take_a_moved_file_with_other_bytes_for_its_own(home, cfg):
    """Source gone, something at the target that is not what the journal recorded: that is not this run's move."""
    old_state(home)
    planned = pooladopt.plan(cfg, "pw")
    first = planned[0]
    journal = write_sha_journal("pw", planned)
    first.dst.parent.mkdir(parents=True, exist_ok=True)
    first.src.unlink()
    put(first.dst, "a stranger's file")
    with pytest.raises(pooladopt.AdoptError) as e:
        pooladopt.resume(journal)
    assert str(first.dst) in str(e.value) and first.dst.read_text() == "a stranger's file"
    assert read_journal(journal)["state"] == "moving"


# --- doctor ----------------------------------------------------------------------------------------------------

def pool_rows(cfg):
    rows = {}

    def check(level, what, hint="", id=None, unlocks=None, **k):
        rows[id] = (level, what, hint)
    doctor.pools_checks(cfg, check)
    return rows


def test_doctor_reports_state_left_in_the_old_place(home, cfg):
    old_state(home)
    level, what, hint = pool_rows(cfg)["pool_state_unadopted"]
    assert level == doctor.WARN and "pw" in what and "work" in what and "sd" not in what.split("pw")[0]
    assert "hk pool adopt pw" in hint
    pooladopt.adopt(cfg, "pw", apply=True)
    assert "pool_state_unadopted" not in pool_rows(cfg)


def test_doctor_is_quiet_when_the_old_place_holds_nothing_of_the_pool(home, cfg):
    put(state("inbox", "sd", "dee", "1.json"), message())                  # the default pool's: where it belongs
    assert "pool_state_unadopted" not in pool_rows(cfg)


def test_doctor_is_quiet_on_a_single_pool_install(home, write_config):
    write_config(SINGLE.format(home=home))
    put(state("inbox", "sd", "dee", "1.json"), message())
    assert "pool_state_unadopted" not in pool_rows(config.load(check_paths=False))


# --- the daemon does not guess ---------------------------------------------------------------------------------

def test_daemon_does_not_guess(home, cfg, monkeypatch):
    work, _ = old_state(home)
    # compact: the state file of an agent of pool work is looked for in the pool's place only
    values = {"agent": "wanda", "session": "sw"}
    pattern, latest = compact.state_paths(rule_of(cfg, "sw", "wanda"), values, "work")
    assert latest == "" and pattern != str(work["wanda"])
    assert compact.state_paths(rule_of(cfg, "sd", "wanda"), values, "default")[1] == str(work["wanda"])   # default: as before
    # inbox: the messages in the old place are not read, not claimed
    assert inbox.pending("sw", "wanda") == [] and inbox.take("sw", "wanda") == ([], 0, 0)
    assert work["inbox"].exists()
    # handoff: a marker or a parked plan in the old place does not hold the session
    assert handoff_progress.load("sw") is None and not handoff.pending_path("sw").exists()
    # switch: its state starts empty in the pool
    assert switch.load_state("work") == {}


def test_a_session_outside_every_pool_reads_the_default_place(home, write_config):
    write_config(SINGLE.format(home=home))
    put(inbox.box("elsewhere", "x") / "1.json", message())
    assert state("inbox", "elsewhere", "x") == inbox.box("elsewhere", "x")


# --- state of other pools is not shared, even with one agent name --------------------------------------------

def test_two_pools_with_one_agent_name_have_two_state_files(home, cfg):
    values = {"agent": "shared", "session": "x"}
    a = compact.state_paths(rule_of(cfg, "sd", "shared"), values, "default")[0]
    b = compact.state_paths(rule_of(cfg, "sw", "shared"), values, "work")[0]
    assert a != b and b.startswith(str(state("pools", "work")))


def test_the_nudge_reads_the_mailbox_of_the_sessions_pool(home, cfg):
    put(inbox.box("sw", "wanda") / "1.json", message())
    put(state("inbox", "sw", "wanda", "2.json"), message("in the old place"))
    items = inbox.pending("sw", "wanda", pool="work")
    assert [p.parent for p, _ in items] == [state("pools", "work", "inbox", "sw", "wanda")]
    assert inbox.due("sw", "wanda", 0, datetime.now().astimezone(), cfg.msg_policy, pool="work") == []


# --- hk switch is per pool ---------------------------------------------------------------------------------------

def switch_args(action, **kw):
    import argparse
    return argparse.Namespace(**{"action": action, "pool": None, "for_": None, "reason": "", "session": None,
                                 "keep": False, "clear": False, "n": 20, "json": False, **kw})


def test_switch_off_acts_on_one_pool_and_a_human_with_two_names_it(home, cfg):
    with pytest.raises(SystemExit) as e:
        switch.cmd(cfg, switch_args("off"))
    assert "--pool" in str(e.value) and "default, work" in str(e.value)
    assert switch.cmd(cfg, switch_args("off", pool="work", reason="night")) == 0
    assert switch.load_state("work")["off"]["reason"] == "night"
    assert switch.load_state() == {} and state("pools", "work", "switch", "state.json").exists()
    assert not state("switch", "state.json").exists()
    with pytest.raises(SystemExit):
        switch.cmd(cfg, switch_args("off", pool="nope"))


def test_an_agent_switches_its_own_pool_only(home, cfg, monkeypatch, capsys):
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_SESSION", "sw")
    assert switch.pick_pool(cfg) == "work"
    with pytest.raises(SystemExit) as e:
        switch.pick_pool(cfg, "default")
    assert e.value.code == 3 and "walls" in capsys.readouterr().err


def test_one_pool_install_switch_state_stays_where_it_was(home, write_config):
    write_config(SINGLE.format(home=home))
    single = config.load(check_paths=False)
    assert switch.pick_pool(single) == "default"
    switch.cmd(single, switch_args("off", reason="x"))
    assert state("switch", "state.json").exists() and not state("pools").exists()


def test_the_daemon_steps_each_pool_on_its_own(home, cfg, monkeypatch):
    seen = []
    monkeypatch.setattr(switch, "tick_pool", lambda c, pool, now: seen.append(pool))
    cfg.switch["enabled"] = True
    switch.tick(cfg, 1000.0)
    assert seen == ["default", "work"]


# --- hk switch report follows the wall ---------------------------------------------------------------------------

def log_rows(*sessions):
    for i, sess in enumerate(sessions):
        compact.log({"at": f"2026-11-28T10:0{i}:00Z", "session": sess, "pane": "", "agent": "", "action": "switch_off",
                     "kind": "switch", "reason": f"row {i} of {sess}"})


def report(capsys, cfg, **kw):
    assert switch.cmd(cfg, switch_args("report", **kw)) == 0
    return capsys.readouterr().out


def test_switch_report_shows_an_agent_only_rows_of_its_pool(home, cfg, monkeypatch, capsys):
    log_rows("sd", "sw", "", "sw2")
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_SESSION", "sw")
    out = report(capsys, cfg)
    assert "row 1 of sw" in out and "row 3 of sw2" in out and "row 0 of sd" not in out and "row 2 of" not in out
    assert out.splitlines()[-1] == "2 rows of another pool hidden"
    rows = json.loads(report(capsys, cfg, json=True))
    assert [r["session"] for r in rows] == ["sw", "sw2"]


def test_switch_report_shows_a_human_every_pool_grouped(home, cfg, capsys):
    log_rows("sd", "sw", "", "sw2")
    out = report(capsys, cfg)
    lines = out.splitlines()
    assert lines[0] == "[pool default]" and lines[2] == "[pool work]" and lines[-2] == "[no pool]"
    assert "hidden" not in out and "row 0 of sd" in out and "row 3 of sw2" in out
    assert len(json.loads(report(capsys, cfg, json=True))) == 4


def test_switch_report_on_a_single_pool_install_prints_what_it_printed(home, write_config, capsys):
    write_config(SINGLE.format(home=home))
    single = config.load(check_paths=False)
    log_rows("sd", "")
    out = report(capsys, single)
    assert out == ("2026-11-28T10:00:00Z switch_off       sd         row 0 of sd\n"
                   "2026-11-28T10:01:00Z switch_off                  row 1 of \n")


# --- the nudge and the tick of a non-default pool -----------------------------------------------------------------

def test_the_nudge_reads_the_mailbox_of_the_sessions_pool_from_the_daemons_config(home, write_config, monkeypatch):
    write_config('[compact]\nenabled = true\ndry_run = false\n[inbox]\nidle_nudge_minutes = 15\n' + CFG.format(home=home))
    live = config.load(check_paths=False)
    seen = []
    real = inbox.due

    def due(sname, agent, minutes, now, policy, pool=None):
        seen.append((sname, pool))
        return real(sname, agent, minutes, now, policy, pool=pool)
    monkeypatch.setattr(inbox, "due", due)

    def no_disk_config():
        raise AssertionError("the daemon's nudge resolved the pool through the config on disk")
    monkeypatch.setattr(inbox, "pool_config", no_disk_config)
    ag = {"name": "wanda", "pane_id": "w1:p1", "agent_status": "idle", "state_change_seq": 1, "focused": False}
    compact.inbox_nudge(live, live.session("sw"), ag, {"action": "none", "reason": ""}, {}, lambda: False,
                        lambda: None, 1_800_000_000)
    compact.inbox_nudge(live, live.session("sd"), {**ag, "name": "dee"}, {"action": "none", "reason": ""}, {},
                        lambda: False, lambda: None, 1_800_000_000)
    assert seen == [("sw", "work"), ("sd", "default")]


def test_tick_pool_of_a_named_pool_keeps_its_state_under_the_pool(home, write_config, monkeypatch):
    write_config(CFG.format(home=home).replace('name = "pd"', 'name = "pd"').replace(
        '[[profile]]\nname = "pw"', '[[profile]]\nname = "pw2"\npool = "work"\n'
        'env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude-w2" }}\n[[profile]]\nname = "pw"'.format(home=home)
    ).replace('name = "sw2"\nprofile = "pw"', 'name = "sw2"\nprofile = "pw2"')
        + "[switch]\nenabled = true\nmode = \"report\"\n")
    live = config.load(check_paths=False)
    assert live.session("sw2").profile == "pw2" and live.session("sw").profile == "pw"
    snaps = {"claude-w": {"at": 1_799_999_900, "seven_day_pct": 99, "seven_day_resets_at": str(1_800_000_000 + 86400)},
             "claude-w2": {"at": 1_799_999_900, "seven_day_pct": 10, "seven_day_resets_at": str(1_800_000_000 + 86400)}}
    monkeypatch.setattr(switch.usage, "read", lambda prof: snaps.get(prof))
    monkeypatch.setattr(switch, "running_sessions", lambda c: {"sw": True})
    monkeypatch.setattr(switch, "handoff_running", lambda: False)
    notes = []
    monkeypatch.setattr(switch, "notify", lambda c, session, text: notes.append(text))
    d = switch.tick_pool(live, "work", 1_800_000_000)
    assert d["trigger"]["session"] == "sw" and d["target"] == "sw2"
    data = json.loads(state("pools", "work", "switch", "state.json").read_text())
    assert data["checked_at"] == 1_800_000_000 and data["last_key"].startswith("report|sw>sw2")
    assert switch.load_state() == {} and not state("switch").exists()          # nothing in the global place
    assert notes and "would move sw -> sw2" in notes[0]


def test_the_cli_lists_identical_targets_and_counts_them_as_nothing_to_move(home, cfg, capsys):
    put(state("inbox", "sw", "Wanda", "m1.json"), message("one"))
    target = put(state("pools", "work", "inbox", "sw", "Wanda", "m1.json"), message("one"))
    assert cli.main(["pool", "adopt", "pw", "--apply"]) == 0
    out = capsys.readouterr().out
    assert "nothing to move" in out and f"already there (same content): {target}" in out


# --- the journal names every backup's source -------------------------------------------------------------------

def tree(*roots):
    """{path: bytes} of every regular file under the roots."""
    return {p: p.read_bytes() for root in roots if root.is_dir() for p in sorted(root.rglob("*")) if p.is_file()}


def test_every_backup_is_listed_with_its_source_in_the_journal(home, cfg):
    old_state(home)
    got = pooladopt.adopt(cfg, "pw", apply=True)
    data = read_journal(got.journal)
    assert [Path(r["src"]) for r in data["moves"]] == [m.src for m in got]
    for rec, m in zip(data["moves"], got, strict=True):
        backup = Path(rec["backup"])
        assert backup.is_file() and backup != m.src and backup != m.dst
        digest = hashlib.sha256(m.dst.read_bytes()).hexdigest()           # the moved file is what the backup holds
        assert rec["sha256"] == digest == hashlib.sha256(backup.read_bytes()).hexdigest()


def test_restoring_from_the_journal_recreates_the_0_61_0_layout(home, cfg):
    """The documented rollback by hand, run as code: copy each journal `backup` to its `src`."""
    old_state(home)
    old = [state("inbox"), state("handoff"), state("compact", "state")]
    before = tree(*old)
    got = pooladopt.adopt(cfg, "pw", apply=True)
    assert tree(*old) != before                                          # adopt did move something
    for rec in read_journal(got.journal)["moves"]:
        src = Path(rec["src"])
        src.parent.mkdir(parents=True, exist_ok=True)
        src.write_bytes(Path(rec["backup"]).read_bytes())
    assert tree(*old) == before


# --- the link-then-unlink path, and an OSError before the first move -------------------------------------------------

def test_a_source_that_cannot_be_unlinked_after_the_hard_link_is_reported_not_fatal(home, cfg, monkeypatch):
    """The first path of move_file (os.link, then unlink the source) with an unlink that fails: the target is in place,
    the source is left, move_file says so (True), and adopt lists it as left and records `source_left`."""
    work, _ = old_state(home)
    planned = pooladopt.plan(cfg, "pw")
    stuck = planned[0].src
    real = os.unlink

    def unlink(path, *a, **k):
        if str(path) == str(stuck):
            raise PermissionError(errno.EACCES, "Permission denied")
        return real(path, *a, **k)
    monkeypatch.setattr(os, "unlink", unlink)
    assert pooladopt.move_file(stuck, home / "elsewhere" / "x.json") is True      # target made, source left: True
    assert stuck.exists() and (home / "elsewhere" / "x.json").read_bytes() == stuck.read_bytes()
    (home / "elsewhere" / "x.json").unlink()
    got = pooladopt.adopt(cfg, "pw", apply=True)               # no exdev fixture: the hard link works
    assert os.path.samefile(stuck, planned[0].dst) and got.left == [stuck]
    data = read_journal(got.journal)
    assert data["state"] == "done" and [m["src"] for m in data["moves"] if m.get("source_left")] == [str(stuck)]
    lone = put(home / "from" / "b.json", "bytes")
    assert pooladopt.move_file(lone, home / "to" / "b.json") is False and not lone.exists()     # the control: it moves


@pytest.mark.parametrize("flag", ["--undo", "--resume"])
def test_an_oserror_before_the_first_move_of_undo_or_resume_names_the_journal(home, cfg, monkeypatch, flag):
    """The hash of a target cannot be read (EIO) before anything is moved: the CLI answers with the errno text and the
    journal, so the person knows what to run again, not with a bare errno."""
    old_state(home)
    planned = pooladopt.plan(cfg, "pw")
    first = planned[0]
    first.dst.parent.mkdir(parents=True, exist_ok=True)
    if flag == "--undo":
        first.src.rename(first.dst)                                    # moved, the flag never written: undo hashes the target
    else:
        shutil.copy2(first.src, first.dst)                             # a copy already there: resume compares the hashes
    journal = write_sha_journal("pw", planned)                         # nothing marked done

    def unreadable(path):
        raise OSError(errno.EIO, "input/output error")
    monkeypatch.setattr(pooladopt, "sha256", unreadable)
    with pytest.raises(SystemExit) as e:
        cli.main(["pool", "adopt", "pw", flag, str(journal)])
    assert isinstance(e.value.code, str) and "input/output error" in e.value.code and str(journal) in e.value.code
    assert read_journal(journal)["state"] == "moving"
