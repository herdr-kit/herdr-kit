# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The moved-out ledger `migrate/out-<from>.json`: which agents `hk migrate` moved out of a session, so that `hk open`
and reconcile do not start them there a second time. A ledger that cannot be read is an error, never an empty one."""
import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from herdr_kit import config, migrate_ledger as ml


def test_add_read_mark_remove_round_trip_with_release(home):
    assert ml.read("sa") == {}                                      # no file: nothing moved out
    ml.add("sa", "x", "sb", "sid-x", release="0.64.0")
    ml.add("sa", "y", "sb", "sid-y")
    got = ml.read("sa")
    assert got["x"]["to"] == "sb" and got["x"]["sid"] == "sid-x" and got["x"]["release"] == "0.64.0"
    assert got["x"]["state"] == "moving" and got["x"]["at"] > 0
    assert got["y"]["release"] is None
    ml.mark("sa", "x", "moved")
    assert ml.read("sa")["x"]["state"] == "moved" and ml.read("sa")["y"]["state"] == "moving"
    assert ml.remove("sa", ["x"]) == ["x"]
    assert list(ml.read("sa")) == ["y"]
    assert ml.path("sa").exists()
    assert ml.remove("sa", ["y"]) == ["y"]
    assert not ml.path("sa").exists()                               # an emptied file is removed
    assert ml.remove("sa") == []                                    # nothing there: nothing removed


def test_remove_without_agents_empties_the_ledger(home):
    ml.add("sa", "x", "sb", "1")
    ml.add("sa", "y", "sb", "2")
    assert sorted(ml.remove("sa")) == ["x", "y"] and not ml.path("sa").exists()


def test_mark_refuses_an_unknown_state_and_an_unknown_agent(home):
    ml.add("sa", "x", "sb", "1")
    with pytest.raises(ValueError):
        ml.mark("sa", "x", "gone")
    with pytest.raises(KeyError):
        ml.mark("sa", "nobody", "moved")
    assert ml.read("sa")["x"]["state"] == "moving"


def test_two_threads_adding_different_agents_lose_nothing(home):
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda i: ml.add("sa", f"agent{i}", "sb", f"sid{i}"), range(40)))
    assert sorted(ml.read("sa")) == sorted(f"agent{i}" for i in range(40))


@pytest.mark.parametrize("text", [
    "not json",
    "[]",
    json.dumps({"x": "a string"}),
    json.dumps({"x": {"to": "sb", "sid": "1", "at": 1.0, "release": None, "state": "x"}}),
    json.dumps({"x": {"to": "sb", "sid": "1", "at": 1.0, "state": "moving"}}),      # no `release` key
    json.dumps({"x": {"to": "sb", "sid": "1", "release": None, "state": "moving"}}),   # no `at`
])
def test_a_damaged_ledger_is_an_error_not_an_empty_ledger(home, text):
    p = ml.path("sa")
    p.parent.mkdir(parents=True)
    p.write_text(text)
    with pytest.raises(ml.LedgerError) as err:
        ml.read("sa")
    assert str(p) in str(err.value)
    with pytest.raises(ml.LedgerError):
        ml.add("sa", "z", "sb", "1")                                # a write never replaces what it could not read
    assert p.read_text() == text
    p.unlink()
    assert ml.read("sa") == {}                                      # the control: a missing file is the empty ledger


def test_path_follows_the_pool_of_the_session(home, write_config):
    write_config('''
[[profile]]
name = "pa"
env = { CLAUDE_CONFIG_DIR = "~/.ca" }
[[profile]]
name = "pw"
pool = "work"
env = { CLAUDE_CONFIG_DIR = "~/.cw" }
[[session]]
name = "sa"
profile = "pa"
[[session]]
name = "sw"
profile = "pw"
''')
    assert ml.path("sa") == config.state_dir() / "migrate" / "out-sa.json"
    assert ml.path("sw") == config.state_dir() / "pools" / "work" / "migrate" / "out-sw.json"
    ml.add("sw", "x", "sx", "1")
    assert ml.path("sw").exists() and not (config.state_dir() / "migrate").exists()


def test_release_is_the_version_file(home):
    root = Path(ml.__file__).resolve().parents[2]
    assert ml.release() == (root / "VERSION").read_text().strip() and ml.release() != "?"


def test_release_is_a_question_mark_when_the_file_is_unreadable(home, monkeypatch):
    monkeypatch.setattr(ml, "ROOT", home / "no-such-tree")
    assert ml.release() == "?"


# --- fix wave: add never writes what read refuses; an unreadable file is an error; two cheap pins ------------------

@pytest.mark.parametrize("kw", [{"sid": None}, {"sid": ""}, {"sid": 5}, {"to": ""}, {"to": None}, {"to": 7}, {"release": 1}])
def test_add_refuses_an_entry_read_would_refuse_and_writes_nothing(home, kw):
    args = {"to": "sb", "sid": "1", **kw}
    with pytest.raises(ValueError):
        ml.add("sa", "x", args["to"], args["sid"], release=args.get("release"))
    assert not ml.path("sa").exists()
    ml.add("sa", "x", "sb", "1")                                    # the control: the ledger still takes a good entry
    with pytest.raises(ValueError):
        ml.add("sa", "y", args["to"], args["sid"], release=args.get("release"))
    assert list(ml.read("sa")) == ["x"]


def test_an_unreadable_ledger_file_is_an_error_and_add_does_not_overwrite_it(home):
    p = ml.path("sa")
    p.mkdir(parents=True)                                           # a directory where the file should be: OSError
    with pytest.raises(ml.LedgerError) as err:
        ml.read("sa")
    assert str(p) in str(err.value)
    with pytest.raises(ml.LedgerError):
        ml.add("sa", "x", "sb", "1")
    assert p.is_dir()


def test_an_empty_version_file_gives_a_question_mark(home, monkeypatch):
    (home / "tree").mkdir()
    (home / "tree" / "VERSION").write_text("\n")
    monkeypatch.setattr(ml, "ROOT", home / "tree")
    assert ml.release() == "?"
    (home / "tree" / "VERSION").write_text("1.2.3\n")               # the control
    assert ml.release() == "1.2.3"


def test_a_boolean_is_not_a_time(home):
    p = ml.path("sa")
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps({"x": {"to": "sb", "sid": "1", "at": True, "release": None, "state": "moving"}}))
    with pytest.raises(ml.LedgerError):
        ml.read("sa")
    p.write_text(json.dumps({"x": {"to": "sb", "sid": "1", "at": 1, "release": None, "state": "moving"}}))
    assert ml.read("sa")["x"]["at"] == 1                            # the control
