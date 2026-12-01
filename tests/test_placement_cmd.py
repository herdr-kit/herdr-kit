# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`hk placement show|log` (v0.63.0): the decision now, the last rows, the pool wall.

One pool: profiles `work-a` (session `sa`), `work-b` (sessions `sb`, `sc`), `work-c` (session `sd`), project `app` that
every session may run and `solo`, which only `sa` may run. Two pools: `work` (sa, sb, sc) and `ruby-pool` (profile
`ruby`, sessions `sess-r1`, `sess-r2`, project `crimson`); pool names, sessions, profiles and the project of the second
pool are spelt so that a leak is a plain substring."""
import hashlib
import json
import os
import sys
import time
from pathlib import Path

import pytest

from herdr_kit import cli, compact, herdr, usage

DAY = 86400
MUTATING = {"create", "start", "rename", "split", "close", "stop", "send", "run"}

ONE = """\
[features]
window_title = false
{placement}
[[profile]]
name = "work-a"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_a" }}
[[profile]]
name = "work-b"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_b" }}
[[profile]]
name = "work-c"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_c" }}
[[session]]
name = "sa"
profile = "work-a"
[[session]]
name = "sb"
profile = "work-b"
[[session]]
name = "sc"
profile = "work-b"
[[session]]
name = "sd"
profile = "work-c"
[[project]]
name = "app"
path = "{home}/app"
agents = ["App"]
[[project]]
name = "solo"
path = "{home}/solo"
agents = ["Solo"]
sessions = ["sa"]
"""

TWO = """\
[features]
window_title = false
[[pool]]
name = "work"
[[pool]]
name = "ruby-pool"
[[profile]]
name = "work-a"
pool = "work"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_a" }}
[[profile]]
name = "work-b"
pool = "work"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_b" }}
[[profile]]
name = "ruby"
pool = "ruby-pool"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_r" }}
[[session]]
name = "sa"
profile = "work-a"
[[session]]
name = "sb"
profile = "work-b"
[[session]]
name = "sess-r1"
profile = "ruby"
[[session]]
name = "sess-r2"
profile = "ruby"
[[project]]
name = "app"
path = "{home}/app"
agents = ["App"]
sessions = ["sa", "sb"]
[[project]]
name = "crimson"
path = "{home}/crimson"
agents = ["Crimson"]
sessions = ["sess-r1", "sess-r2"]
"""
LEAKS = ["crimson", "ruby", "sess-r"]


@pytest.fixture
def w(home, write_config, fake_herdr, monkeypatch):
    for n in ("app", "solo", "crimson"):
        (home / n).mkdir()

    class World:
        pass
    o = World()
    o.home, o.fake, o.mp = home, fake_herdr, monkeypatch

    def setup(two=False, mode="report", running=("sa", "sb", "sc", "sd", "sess-r1", "sess-r2")):
        placement = f'[placement]\nmode = "{mode}"' if mode else ""
        write_config((TWO if two else ONE).format(home=home, placement=placement))
        names = ["sa", "sb", "sess-r1", "sess-r2"] if two else ["sa", "sb", "sc", "sd"]
        fake_herdr.set({"sessions": {n: {"running": n in running, "workspaces": [], "agents": []} for n in names}})
        (home / "herdr-calls.log").write_text("")
    o.setup = setup

    def snap(profile, pct, age=60):
        now = time.time()
        usage.write({"profile": profile, "at": now - age, "seven_day_pct": pct,
                     "seven_day_resets_at": str(now + 3 * DAY)})
    o.snap = snap

    def caller(session):
        monkeypatch.setenv("HERDR_ENV", "1")
        monkeypatch.setenv("HERDR_SESSION", session)
    o.caller = caller

    def calls():
        return [json.loads(x) for x in (home / "herdr-calls.log").read_text().splitlines()]
    o.calls = calls

    def log_path():
        p = home / ".local" / "state" / "herdr-kit" / "compact" / "log.ndjson"
        p.parent.mkdir(parents=True, exist_ok=True)
        return p
    o.log_path = log_path

    def row(**kw):
        base = {"at": "2026-11-29T10:00:00Z", "session": "sb", "pane": "", "agent": "", "action": "placement_decision",
                "kind": "placement", "reason": "would start app in sb (profile work-b, ranking)", "pool": None,
                "project": "app", "rule": "ranking"}
        return {**base, **kw}
    o.row = row

    def write_log(*lines):
        o.log_path().write_text("".join((x if isinstance(x, str) else json.dumps(x)) + "\n" for x in lines))
    o.write_log = write_log

    def tree():
        """{path: sha256 or "dir"} of every file and folder under HOME, the fake Herdr's own call log left out."""
        out = {}
        for base, dirs, names in os.walk(home):
            for d in dirs:
                out[str(Path(base, d))] = "dir"                                # an empty new folder is a change too
            for n in names:
                if n != "herdr-calls.log":
                    out[str(Path(base, n))] = hashlib.sha256(Path(base, n).read_bytes()).hexdigest()
        return out
    o.tree = tree
    return o


def run(capsys, *argv):
    capsys.readouterr()
    try:
        code = cli.main(["placement", *argv])
        code = 0 if code is None else code
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
        if isinstance(e.code, str):
            print(e.code, file=sys.stderr)
    cap = capsys.readouterr()
    return code, cap.out, cap.err


# --- show --------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("mode", ["off", "report", "act"])
def test_show_prints_the_decision_for_each_placeable_project_in_any_mode(w, capsys, mode):
    w.setup(mode=mode)
    w.snap("claude_a", 90)
    w.snap("claude_b", 10)
    code, out, err = run(capsys, "show")
    lines = out.splitlines()
    assert code == 0 and err == ""
    assert lines[0] == "app: sb (profile work-b, ranking)"
    assert lines[1].startswith("  work-a: 90% fresh, resets in ") and lines[1].endswith(" h")
    assert lines[2].startswith("  work-b: 10% fresh, resets in ")
    assert lines[3] == "  work-c: none" and len(lines) == 4                  # `solo` has one candidate: not listed
    assert run(capsys, "show") == (0, out, "")                                # the same twice: nothing was changed


def test_show_prints_the_same_in_every_mode(w, capsys):
    outs = []
    for mode in ("off", "report", "act"):
        w.setup(mode=mode)
        w.snap("claude_a", 90)
        w.snap("claude_b", 10)
        outs.append(run(capsys, "show"))
    assert outs[0] == outs[1] == outs[2] and outs[0][0] == 0
    assert outs[0][1].startswith("app: sb")


def test_show_prints_a_refusal_the_default_and_an_already_running_project(w, capsys):
    w.setup()
    for name in ("claude_a", "claude_b", "claude_c"):
        w.snap(name, 99)
    out = run(capsys, "show")[1]
    assert out.startswith("app: refused: every profile of pool default") and "  work-a: 99% fresh" in out
    for f in usage.directory().glob("*.json"):
        f.unlink()
    out = run(capsys, "show")[1]
    assert out.startswith("app: sa (profile work-a, default: no figure") and "  work-c: none" in out
    w.fake.set({"sessions": {"sb": {"running": True, "workspaces": [], "agents": [
        {"name": "app", "pane_id": "w1:p9", "agent_status": "idle", "workspace_id": "w1"}]}}})
    assert run(capsys, "show")[1] == "app already runs in sb\n"


def test_show_names_projects_and_all_includes_projects_with_one_candidate(w, capsys):
    w.setup()
    assert run(capsys, "show")[1].startswith("app: ") and "solo" not in run(capsys, "show")[1]
    out = run(capsys, "show", "solo")[1]
    assert out == "solo: nothing to decide (fewer than two sessions may run it)\n"
    out = run(capsys, "show", "--all")[1]
    assert out.splitlines()[0].startswith("app: ") and "solo: nothing to decide" in out
    both = run(capsys, "show", "solo", "app")[1]
    assert both.index("app: ") < both.index("solo: ")                         # config order, not the order typed
    code, out, err = run(capsys, "show", "nosuch")
    assert code == 1 and out == "" and "unknown project(s): nosuch" in err and "app, solo" in err


def test_show_json_is_a_list_of_rows(w, capsys):
    w.setup()
    w.snap("claude_a", 90)
    w.snap("claude_b", 10)
    code, out, err = run(capsys, "show", "--all", "--json")
    rows = json.loads(out)
    assert code == 0 and err == "" and [r["project"] for r in rows] == ["app", "solo"]
    app, solo = rows
    assert {"project", "pool", "rule", "session", "profile", "refusal", "already", "quiet", "candidates"} <= set(app)
    assert (app["pool"], app["rule"], app["session"], app["profile"]) == ("default", "ranking", "sb", "work-b")
    assert app["refusal"] is None and app["already"] is None and app["quiet"] is False
    assert [(c["profile"], c["estimate"]) for c in app["candidates"]] == [("work-a", 90), ("work-b", 10),
                                                                         ("work-c", None)]
    assert solo["quiet"] is True and solo["rule"] is None and solo["candidates"] == []


def test_show_is_read_only(w, capsys):
    w.setup(mode="act")
    w.snap("claude_a", 90)
    before = w.tree()
    for argv in (["show"], ["show", "--all"], ["show", "--json"]):
        assert run(capsys, *argv)[0] == 0
    assert w.tree() == before                                                  # no state file, no log row, no snapshot
    seen = w.calls()
    assert seen and [c["args"][:2] for c in seen if c["args"][1] in MUTATING] == []
    assert {tuple(c["args"][:2]) for c in seen} <= {("session", "list"), ("agent", "list")}
    assert not (w.home / ".local" / "state" / "herdr-kit" / "compact" / "log.ndjson").exists()


def test_show_probe_probes_every_none_or_stale_candidate_for_a_person_and_is_refused_for_an_agent(w, capsys, monkeypatch):
    w.setup()
    w.snap("claude_b", 99, age=7 * 3600)                                       # stale, and over target_max
    w.snap("claude_c", 20)                                                     # fresh: never probed
    probed = []
    figures = {".claude_a": (50, 2), ".claude_b": (1, 1)}                      # percent, days to the reset

    def fake(cdir, timeout=180, **kw):
        probed.append((Path(cdir).name, timeout))
        pct, days = figures[Path(cdir).name]
        snap = {"profile": usage.profile(cdir), "at": time.time(), "seven_day_pct": pct,
                "seven_day_resets_at": str(time.time() + days * DAY)}
        usage.write(snap)
        return snap
    monkeypatch.setattr(usage, "probe", fake)
    assert run(capsys, "show")[1].splitlines()[0] == "app: sd (profile work-c, ranking)"      # on what is known
    assert probed == []                                                        # no probe without the flag
    code, out, err = run(capsys, "show", "--probe")
    assert code == 0 and sorted(probed) == [(".claude_a", 60), (".claude_b", 60)]
    assert out.splitlines()[0] == "app: sb (profile work-b, ranking)"         # decided again on the new figures
    assert "  work-a: 50% fresh" in out and "  work-b: 1% fresh" in out and "  work-c: 20% fresh" in out
    assert "measuring claude_a" in err and "measuring claude_b" in err and "measuring" not in out
    probed.clear()
    w.snap("claude_a", 50)
    w.snap("claude_b", 99, age=7 * 3600)
    code, out, err = run(capsys, "show", "--probe", "--json")
    assert code == 0 and json.loads(out)[0]["session"] == "sb" and [p[0] for p in probed] == [".claude_b"]
    probed.clear()
    w.setup()
    w.caller("sa")
    code, out, err = run(capsys, "show", "--probe")
    assert (code, out) == (1, "") and err == "hk placement: --probe is for a person at a terminal\n"
    assert probed == [] and w.calls() == []                                    # refused before any read


def test_a_failed_probe_keeps_what_was_known(w, capsys, monkeypatch):
    w.setup()
    w.snap("claude_a", 70, age=7 * 3600)
    monkeypatch.setattr(usage, "probe", lambda cdir, timeout=180, **kw: None)
    code, out, err = run(capsys, "show", "--probe")
    assert code == 0 and "  work-a: 70% stale" in out and "  work-b: none" in out        # the old figure stays


# --- log ---------------------------------------------------------------------------------------------------

def test_log_prints_the_last_n_placement_rows_and_json_is_valid(w, capsys):
    w.setup()
    w.write_log(*[w.row(at=f"2026-11-29T10:0{i}:00Z", reason=f"reason {i}", pool="default") for i in range(5)])
    code, out, err = run(capsys, "log", "-n", "2")
    lines = out.splitlines()
    assert code == 0 and err == "" and len(lines) == 2
    assert lines[0].startswith("2026-11-29T10:03:00Z placement_decision") and lines[0].endswith("reason 3")
    assert lines[1].endswith("reason 4")
    code, out, err = run(capsys, "log", "--json")
    rows = json.loads(out)
    assert code == 0 and [r["reason"] for r in rows] == [f"reason {i}" for i in range(5)] and err == ""
    assert [r["reason"] for r in json.loads(run(capsys, "log", "-n", "1", "--json")[1])] == ["reason 4"]
    assert len(run(capsys, "log")[1].splitlines()) == 5                        # the default is 20
    w.log_path().unlink()
    assert run(capsys, "log") == (0, "no placement rows in the log\n", "")


def test_log_skips_a_damaged_row_and_rows_of_other_kinds(w, capsys):
    w.setup()
    w.write_log(w.row(reason="first", pool="default"),
                "this is not json {",
                '["a", "list"]',
                '"a string"',
                "null",
                {"kind": "switch", "action": "switch_off", "at": "2026-11-29T10:01:00Z", "session": "sb",
                 "reason": "a switch row"},
                {"action": "halted", "reason": "no kind at all"},
                w.row(reason="pool is a number", pool=5),
                w.row(reason="pool is a list", pool=["default"], session=["x"]),
                {"kind": "placement"},                                         # only a kind: printable, never a crash
                w.row(reason="last", pool="default"))
    code, out, err = run(capsys, "log")
    assert code == 0 and err == ""
    assert "this is not json" not in out and "a switch row" not in out and "no kind at all" not in out
    assert "first" in out and "last" in out and "pool is a number" in out        # one pool: nothing is hidden
    code, out, err = run(capsys, "log", "--json")
    rows = json.loads(out)
    assert all(isinstance(r, dict) and r["kind"] == "placement" for r in rows) and len(rows) == 5


# --- the wall ----------------------------------------------------------------------------------------------

def test_show_and_log_for_an_agent_cover_its_pool_only_and_count_the_rest(w, capsys):
    w.setup(two=True)
    w.snap("claude_a", 50)
    w.snap("claude_r", 30)
    w.write_log(w.row(pool="work", reason="would start app in sb (profile work-b, ranking)"),
                w.row(pool="ruby-pool", session="sess-r1", project="crimson",
                      reason="would start crimson in sess-r1 (profile ruby, ranking)"),
                w.row(pool=None, session="", action="placement_error", reason="OSError: boom of crimson"),
                w.row(pool=7, reason="a damaged pool"),
                w.row(pool="work", reason="second work row"))
    w.caller("sa")
    code, out, err = run(capsys, "show")
    assert code == 0 and err == "" and out.startswith("app: ")
    assert out.splitlines()[-1] == "1 project of another pool hidden"
    assert not [x for x in LEAKS if x in out + err]
    code, out, err = run(capsys, "show", "--json")
    assert code == 0 and [r["project"] for r in json.loads(out)] == ["app"]    # stdout stays valid JSON
    assert err == "1 project of another pool hidden\n"
    code, out, err = run(capsys, "log")
    assert code == 0 and [x for x in LEAKS if x in out + err] == []
    assert out.count("\n") == 3 and out.splitlines()[-1] == "3 rows of another pool hidden"
    code, out, err = run(capsys, "log", "--json")
    assert [r["reason"] for r in json.loads(out)] == ["would start app in sb (profile work-b, ranking)",
                                                      "second work row"]
    assert err == "3 rows of another pool hidden\n" and not [x for x in LEAKS if x in out + err]
    assert run(capsys, "log", "-n", "1", "--json")[2] == "3 rows of another pool hidden\n"   # counted before -n


def test_show_and_log_group_a_person_by_pool(w, capsys):
    w.setup(two=True)
    w.write_log(w.row(pool="ruby-pool", session="sess-r1", reason="ruby row"),
                w.row(pool="work", reason="work row"),
                w.row(pool=7, reason="a damaged pool"))
    code, out, err = run(capsys, "show")
    assert code == 0 and "hidden" not in out + err
    assert out.index("[pool work]") < out.index("app: ") < out.index("[pool ruby-pool]") < out.index("crimson: ")
    code, out, err = run(capsys, "log")
    assert code == 0 and "hidden" not in out + err
    assert out.index("[pool work]") < out.index("work row") < out.index("[pool ruby-pool]") < out.index("ruby row")
    assert out.index("ruby row") < out.index("[no pool]") < out.index("a damaged pool")   # unknown pool: shown to a person
    rows = json.loads(run(capsys, "log", "--json")[1])
    assert len(rows) == 3 and run(capsys, "log", "--json")[2] == ""


@pytest.mark.parametrize("argv", [["show"], ["show", "--all"], ["show", "app"], ["log"], ["log", "--json"]])
def test_show_and_log_refuse_an_unknown_caller_with_exit_3_before_any_read(w, capsys, monkeypatch, argv):
    w.setup(two=True)
    w.write_log(w.row(pool="ruby-pool", reason="ruby row"))
    w.caller("ghost")

    def boom(*a, **k):
        raise AssertionError("read before the wall")
    monkeypatch.setattr(compact, "log_path", boom)
    monkeypatch.setattr(herdr, "session_states", boom)
    code, out, err = run(capsys, *argv)
    assert code == 3 and out == "" and len(err.strip().splitlines()) == 1
    assert not [x for x in LEAKS if x in err] and w.calls() == []


def test_show_naming_a_project_of_another_pool_answers_like_an_unknown_project_for_an_agent(w, capsys):
    w.setup(two=True)
    w.caller("sa")
    other = run(capsys, "show", "crimson")
    ghost = run(capsys, "show", "nosuchproject")
    assert other[0] == ghost[0] == 1 and other[1] == ghost[1] == ""
    assert other[2].replace("crimson", "X") == ghost[2].replace("nosuchproject", "X")
    assert "known: app" in other[2] and not [x for x in LEAKS if x in other[2].replace("crimson", "")]
    assert w.calls() == []                                                     # answered before any read
    w.mp.delenv("HERDR_ENV")
    w.mp.delenv("HERDR_SESSION")
    code, out, err = run(capsys, "show", "crimson")                            # a person may
    assert code == 0 and "crimson: sess-r1" in out and "hidden" not in out


def test_an_agent_sees_a_pool_its_pool_sees_but_acts_on_nothing(w, capsys, home):
    w.setup(two=True)
    cfg = (home / ".config" / "herdr-kit" / "config.toml")
    cfg.write_text(cfg.read_text().replace('[[pool]]\nname = "work"\n', '[[pool]]\nname = "work"\nsees = ["ruby-pool"]\n'))
    w.caller("sa")
    code, out, err = run(capsys, "show")
    assert code == 0 and "app: " in out and "crimson: " in out and "hidden" not in out
    code, out, err = run(capsys, "show", "crimson")                            # by name too: shown, not "unknown"
    assert code == 0 and out.startswith("crimson: ") and err == ""


# --- a default install ---------------------------------------------------------------------------------------

def test_a_default_install_sees_no_new_output_from_start_and_up(w, capsys, monkeypatch):
    """`hk placement` is the report: the modes `off` and `report` print nothing new for `hk start` and `hk up`, and a
    `hk placement show` in between changes nothing for them (the pinned scenarios of test_placement_golden agree)."""
    from herdr_kit import reconcile
    monkeypatch.setattr(reconcile, "ensure_server", lambda s, dry=False: True)
    seen = {}
    for mode in (None, "off", "report"):
        w.setup(mode=mode, running=("sa", "sb"))
        for argv in (["start", "app"], ["up", "sa", "--dry-run"]):
            capsys.readouterr()
            try:
                cli.main(argv)
            except SystemExit:
                pass
            cap = capsys.readouterr()
            seen.setdefault(tuple(argv), []).append((cap.out, cap.err))
            run(capsys, "show")
    for outs in seen.values():
        assert outs[0] == outs[1] == outs[2]
        assert "placement" not in outs[0][0] + outs[0][1] and "would start" not in outs[0][0]


# --- review round 1: a project of no pool, rows of no pool, agent against person --------------------------------

STRADDLE = """\
[[project]]
name = "straddle"
path = "{home}/straddle"
agents = ["Straddle"]
sessions = ["sa", "sess-r1"]
"""


def with_straddle(w):
    """The two-pool config plus a project whose sessions are in both pools and that has no `project.pool`."""
    w.setup(two=True)
    (w.home / "straddle").mkdir(exist_ok=True)
    path = w.home / ".config" / "herdr-kit" / "config.toml"
    path.write_text(path.read_text() + STRADDLE.format(home=w.home))


def test_a_project_of_no_pool_is_hidden_from_an_agent_and_shown_to_a_person_under_no_pool(w, capsys):
    with_straddle(w)
    w.caller("sa")
    code, out, err = run(capsys, "show", "--all")
    assert code == 0 and "straddle" not in out + err and out.startswith("app: ")
    assert out.splitlines()[-1] == "2 projects of another pool hidden"             # crimson and straddle
    code, out, err = run(capsys, "show", "--all", "--json")
    assert [r["project"] for r in json.loads(out)] == ["app"] and err == "2 projects of another pool hidden\n"
    other, ghost = run(capsys, "show", "straddle"), run(capsys, "show", "nosuchproject")
    assert other[0] == ghost[0] == 1 and other[1] == ghost[1] == ""
    assert other[2].replace("straddle", "X") == ghost[2].replace("nosuchproject", "X")
    assert "known: app" in other[2] and "crimson" not in other[2]
    w.mp.delenv("HERDR_ENV")
    w.mp.delenv("HERDR_SESSION")
    code, out, err = run(capsys, "show")
    assert code == 0 and "hidden" not in out + err
    assert out.index("[pool ruby-pool]") < out.index("[no pool]") < out.index("straddle: refused:")
    code, out, err = run(capsys, "show", "straddle")
    assert code == 0 and out.startswith("[no pool]\nstraddle: refused: straddle may run in sessions of several pools")


def test_log_rows_without_a_pool_key_are_hidden_from_an_agent_and_shown_to_a_person_under_no_pool(w, capsys):
    w.setup(two=True)
    base = {"kind": "placement", "action": "placement_decision"}
    w.write_log(w.row(pool="work", reason="a work row"),
                {**base, "at": "2026-11-29T10:01:00Z", "session": "ghostsess", "reason": "ghost session row"},
                {**base, "at": "2026-11-29T10:02:00Z", "reason": "neither pool nor session row"},
                {**base, "at": "2026-11-29T10:03:00Z", "session": "sb", "reason": "session of work, no pool key"})
    w.caller("sa")
    code, out, err = run(capsys, "log")
    assert code == 0 and "a work row" in out and "session of work, no pool key" in out    # the session names the pool
    assert "ghost session row" not in out and "neither pool nor session row" not in out
    assert out.splitlines()[-1] == "2 rows of another pool hidden"
    w.mp.delenv("HERDR_ENV")
    w.mp.delenv("HERDR_SESSION")
    code, out, err = run(capsys, "log")
    assert code == 0 and "hidden" not in out + err
    assert out.index("session of work, no pool key") < out.index("[no pool]")
    assert out.index("[no pool]") < out.index("ghost session row") < out.index("neither pool nor session row")


def test_show_decides_for_an_agent_as_an_agent_and_for_a_person_as_a_person(w, capsys):
    w.setup(running=("sa",))                              # only sa runs: work-b and work-c have no running session
    w.caller("sa")
    agent = run(capsys, "show")[1]
    assert agent.startswith("app: sa (profile work-a, default")
    assert "  work-b: none (dropped: no session runs)" in agent and "  work-c: none (dropped: no session runs)" in agent
    w.mp.delenv("HERDR_ENV")
    w.mp.delenv("HERDR_SESSION")
    person = run(capsys, "show")[1]
    assert person.startswith("app: sa (profile work-a, default")
    assert "dropped" not in person and "  work-b: none\n" in person         # a person's start may open a stopped session
