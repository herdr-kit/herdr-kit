# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Focused tests of the 0.62.2 tasks: the remaining open acts and views walled, diagnosis on a config that does not
load, `hk pool adopt` safety."""
import json
import os
import re
import shutil
import time
from datetime import UTC, datetime
from pathlib import Path

import pytest

from herdr_kit import cli, compact, config, inbox, pooladopt

TWO_POOLS = '''
[[profile]]
name = "pw"
pool = "work"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_w" }}
[[profile]]
name = "pp"
pool = "private"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_p" }}
[[pool]]
name = "work"
[[pool]]
name = "private"
[[session]]
name = "sw"
profile = "pw"
projects = ["projw"]
[[session]]
name = "sp"
profile = "pp"
projects = ["projp"]
[[project]]
name = "projw"
path = "{home}/projw"
agents = ["Wanda"]
[[project]]
name = "projp"
path = "{home}/projp"
agents = ["Pia"]
'''

ONE_POOL = '''
[[session]]
name = "sw"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_w" }}
projects = ["projw"]
[[project]]
name = "projw"
path = "{home}/projw"
agents = ["Wanda"]
'''

BROKEN = "this is = [not toml\n"
# Not TOML either, but it mentions a pool: the config files may hold more than the pool `default`.
BROKEN_POOLS = '[[pool]\nname = "work"\nprofile = [\npool = "work" this is not toml\n'


def run(argv, capsys):
    try:
        code = cli.main(argv)
    except SystemExit as e:
        code = e.code
    cap = capsys.readouterr()
    return (code if isinstance(code, int) else (1 if code else 0)), cap.out, cap.err


def as_agent(monkeypatch, session):
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_SESSION", session)


def now():
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def entry(session, agent, action, **extra):
    return {"at": now(), "session": session, "pane": "p1", "agent": agent, "action": action,
            "reason": f"fixture {action} of {agent or 'the daemon'}", **extra}


@pytest.fixture
def two(home, write_config, monkeypatch):
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    write_config(TWO_POOLS.format(home=home))
    yield home
    monkeypatch.undo()
    time.tzset()


@pytest.fixture
def logged(two):
    """Compact log: sw/Wanda verified, sp/Pia cleared, a daemon line naming nobody, a restart line of sp/Pia."""
    compact.log(entry("sw", "Wanda", "verified", ctx_before=300000, ctx_after=40000, kind="compact"))
    compact.log(entry("sp", "Pia", "cleared", ctx_before=400000, ctx_after=0, kind="compact"))
    compact.log({"at": now(), "action": "halted", "reason": "HALT file"})
    compact.log(entry("sp", "Pia", "restarted", kind="restart"))
    return two


@pytest.fixture
def broken(home, write_config):
    """A config that does not load and mentions no pool: provably only the pool `default`."""
    write_config(BROKEN)
    return home


@pytest.fixture
def broken_pools(home, write_config):
    """A config that does not load and mentions pools: the wall cannot be checked for an agent."""
    write_config(BROKEN_POOLS)
    return home


# --- Task 1: the shared test file -----------------------------------------------------------------------------------

def test_pool_list_lists_both_pools_for_a_human_and_fails_on_a_broken_config(two, write_config, capsys):
    code, out, _ = run(["pool", "list"], capsys)
    assert code == 0 and "work" in out and "private" in out
    write_config(BROKEN)
    code, out, _ = run(["pool", "list"], capsys)
    assert code != 0 and out == ""


# --- Task 2: hk compact log and report on a config that does not load -----------------------------------------------

def seed_log():
    compact.log(entry("sw", "Wanda", "verified", ctx_before=300000, ctx_after=40000, kind="compact"))
    compact.log({"at": now(), "action": "halted", "reason": "HALT file"})


def seeded_lines():
    return [compact.format_entry(line) for line in compact.log_path().read_text().splitlines()]


def test_compact_log_runs_for_a_human_on_a_config_that_does_not_load(broken, capsys):
    seed_log()
    code, out, err = run(["compact", "log", "-n", "5"], capsys)
    lines = seeded_lines()
    assert code == 0
    assert out.splitlines() == lines and len(lines) == 2
    assert "verified" in lines[0] and "Wanda" in lines[0] and "HALT file" in lines[1]
    assert err.startswith("hk compact: the config does not load")
    assert err.count("\n") == 1 and err.endswith("; showing every line\n")


def test_compact_log_prints_a_full_literal_line_on_a_config_that_does_not_load(broken, monkeypatch, capsys):
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    try:
        compact.log({"at": "2026-11-29T10:00:00Z", "session": "sw", "agent": "Wanda", "action": "verified",
                     "ctx_before": 300000, "ctx_after": 40000, "reason": "compact verified"})
        code, out, _ = run(["compact", "log", "-n", "5"], capsys)
    finally:
        monkeypatch.undo()
        time.tzset()
    assert code == 0
    assert out == "11-29 10:00:00 verified             sw/Wanda                               300k→40k compact verified\n"


def test_compact_report_on_a_config_that_does_not_load_equals_the_good_config_report(home, write_config, capsys):
    write_config(ONE_POOL.format(home=home))
    seed_log()
    code, good, err = run(["compact", "report", "--json"], capsys)
    assert code == 0 and err == "" and isinstance(json.loads(good), dict)
    write_config(BROKEN)
    code, out, err = run(["compact", "report", "--json"], capsys)
    assert code == 0 and out == good
    assert err.startswith("hk compact: the config does not load")


def test_compact_log_and_report_run_for_an_agent_when_the_config_mentions_no_pool(broken, monkeypatch, capsys):
    seed_log()
    as_agent(monkeypatch, "sw")
    code, out, err = run(["compact", "log", "-n", "5"], capsys)
    assert code == 0 and out.splitlines() == seeded_lines()
    assert err.startswith("hk compact: the config does not load")
    code, out, _ = run(["compact", "report", "--json"], capsys)
    assert code == 0 and out.lstrip().startswith("{")


def test_compact_log_and_report_on_a_broken_config_that_mentions_pools(broken_pools, monkeypatch, capsys):
    seed_log()
    code, out, err = run(["compact", "log", "-n", "5"], capsys)              # a person gets the lines
    assert code == 0 and out.splitlines() == seeded_lines()
    assert err.startswith("hk compact: the config does not load")
    as_agent(monkeypatch, "sw")                                             # an agent is refused before any read
    refusal = ("hk compact: the config does not load, so the pool wall cannot be checked for an agent; "
               "run it in a plain terminal, or fix the config (hk doctor)\n")
    for argv in (["compact", "log", "-n", "5"], ["compact", "report", "--json"]):
        code, out, err = run(argv, capsys)
        assert (code, out, err) == (3, "", refusal)
        assert "HALT file" not in err and "Wanda" not in err


def test_compact_log_on_a_good_multi_pool_config_is_unchanged_by_the_broken_config_path(logged, monkeypatch, capsys):
    as_agent(monkeypatch, "sw")
    code, out, err = run(["compact", "log", "-n", "10"], capsys)
    assert code == 0 and "Wanda" in out and "Pia" not in out and "does not load" not in err


# --- Task 3: hk msg-policy report and hk spawn-policy report on a config that does not load --------------------------

def seed_msg_log():
    from herdr_kit import msgpolicy
    msgpolicy.log({"sender": "Wanda", "to": "Pia", "cross": True, "length": 10, "marker": "REQUEST", "guess": "other",
                   "ack": False, "would": "wake", "mode": "log"})


def seed_spawn_log():
    from herdr_kit import spawnpolicy
    spawnpolicy.log({"agent": "Wanda", "subagent_type": "judge", "asked": "opus", "action": "keep", "model": "opus"})


REPORTS = [
    pytest.param(["msg-policy", "report"], seed_msg_log, "last 2 days: 1 cross-session sends", id="msg-policy"),
    pytest.param(["spawn-policy", "report"], seed_spawn_log, "would change: 0 of 1 spawns in the last 7 days",
                 id="spawn-policy"),
]


def good_report(argv, seed, home, write_config, capsys):
    """The report on a good single-pool config: what the broken-config run must equal."""
    write_config(ONE_POOL.format(home=home))
    seed()
    code, out, err = run(argv, capsys)
    assert code == 0 and err == ""
    return out


@pytest.mark.parametrize("argv,seed,line", REPORTS)
def test_a_report_on_a_config_that_does_not_load_equals_the_single_pool_report(argv, seed, line, home, write_config,
                                                                              monkeypatch, capsys):
    good = good_report(argv, seed, home, write_config, capsys)
    assert any(x.startswith(line) for x in good.splitlines())      # a literal: the comparison is not circular
    write_config(BROKEN)
    for who in ("human", "agent"):                                    # an agent is the lone default pool here
        if who == "agent":
            as_agent(monkeypatch, "sw")
        code, out, err = run(argv, capsys)
        assert code == 0 and out == good
        assert err.startswith(f"hk {argv[0]} report: the config does not load")
        assert err.count("\n") == 1 and err.endswith("; showing every line\n")


@pytest.mark.parametrize("argv,seed,line", REPORTS)
def test_a_report_on_a_broken_config_that_mentions_pools(argv, seed, line, home, write_config, monkeypatch, capsys):
    good = good_report(argv, seed, home, write_config, capsys)
    write_config(BROKEN_POOLS)
    code, out, err = run(argv, capsys)                                # a person gets the report
    assert code == 0 and out == good and err.startswith(f"hk {argv[0]} report: the config does not load")
    as_agent(monkeypatch, "sw")                                       # an agent is refused before any read
    code, out, err = run(argv, capsys)
    assert (code, out) == (3, "")
    assert err == (f"hk {argv[0]} report: the config does not load, so the pool wall cannot be checked for an agent; "
                   "run it in a plain terminal, or fix the config (hk doctor)\n")


@pytest.mark.parametrize("argv", [["spawn-policy", "outcomes"], ["msg-policy", "snippet"]])
def test_outcomes_and_snippet_still_need_the_config(argv, broken, capsys):
    code, out, _ = run(argv, capsys)
    assert code != 0 and out == ""


@pytest.mark.parametrize("argv,seed,line", REPORTS)
def test_the_json_report_on_a_config_that_does_not_load_equals_the_single_pool_json(argv, seed, line, home,
                                                                                   write_config, capsys):
    good = good_report([*argv, "--json"], seed, home, write_config, capsys)
    assert isinstance(json.loads(good), dict)
    write_config(BROKEN)
    code, out, err = run([*argv, "--json"], capsys)
    assert code == 0 and out == good and err.startswith(f"hk {argv[0]} report: the config does not load")


# --- Task 4: hk doctor on a config that does not load; --fix across pools ---------------------------------------------

REDUCED = ("the config cannot be read (N errors); the details are not shown to a pane inside a pool, "
           "run hk doctor in a plain terminal")


def load_errors(home):
    from herdr_kit import config
    try:
        config.load()
    except config.ConfigError as e:
        return e.path, e.errors
    raise AssertionError("the config loads")


def first_error(home):
    path, errors = load_errors(home)
    return path, errors[0]


def test_a_person_gets_the_full_load_error_from_doctor(broken_pools, capsys):
    path, err = first_error(broken_pools)
    code, out, _ = run(["doctor"], capsys)
    assert code == 1 and str(path) in out and err.splitlines()[0] in out
    assert "the details are not shown" not in out


def test_an_agent_gets_the_reduced_line_on_a_config_that_mentions_pools(broken_pools, monkeypatch, capsys):
    path, err = first_error(broken_pools)
    as_agent(monkeypatch, "sw")
    code, out, errout = run(["doctor"], capsys)
    n = len(load_errors(broken_pools)[1])
    assert code == 1 and errout == ""
    assert REDUCED.replace("N errors", f"{n} error{'s' if n != 1 else ''}") in out
    # the pool name as a word, not a directory of the checkout path (a hosted runner checks out under a directory named work)
    assert err.splitlines()[0] not in out and not re.search(r"(?<![/\w])work(?![/\w])", out)
    assert str(path) not in out                               # the path of an included file could name a profile
    code, out, _ = run(["doctor", "--json"], capsys)
    ids = {row["id"]: row for row in json.loads(out)["checks"]}
    assert {"python", "herdr", "config"} <= set(ids)          # the rows about the host stay, and the config row
    assert ids["config"]["what"] == "config"


def test_a_person_and_a_lone_agent_keep_the_config_path_in_the_config_row(broken_pools, write_config, monkeypatch,
                                                                         capsys):
    path, _ = first_error(broken_pools)
    code, out, _ = run(["doctor", "--json"], capsys)                       # a person
    assert {r["id"]: r["what"] for r in json.loads(out)["checks"]}["config"] == f"config {path}"
    write_config(BROKEN)                                                  # an agent of a config with no pool word
    as_agent(monkeypatch, "sw")
    code, out, _ = run(["doctor", "--json"], capsys)
    assert {r["id"]: r["what"] for r in json.loads(out)["checks"]}["config"] == f"config {path}"


def test_an_agent_gets_the_full_error_on_a_config_with_no_pool_word(broken, monkeypatch, capsys):
    path, err = first_error(broken)
    as_agent(monkeypatch, "sw")
    code, out, _ = run(["doctor"], capsys)
    assert code == 1 and str(path) in out and err.splitlines()[0] in out
    assert "the details are not shown" not in out


class Collected:
    """Replaces doctor.collect: records the calls, so a test sees whether doctor ran at all."""

    def __init__(self):
        self.calls = []

    def __call__(self, fix, out, who=None):
        self.calls.append((fix, who))
        return {"exit_code": 0}


def tree(root):
    import hashlib
    return {str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(root.rglob("*")) if p.is_file() and not p.is_symlink()}


@pytest.fixture
def collected(monkeypatch):
    from herdr_kit import doctor
    rec = Collected()
    monkeypatch.setattr(doctor, "collect", rec)
    return rec


def test_doctor_fix_is_refused_to_an_agent_across_pools(two, monkeypatch, collected, capsys):
    before = tree(two)
    as_agent(monkeypatch, "sw")
    code, out, err = run(["doctor", "--fix"], capsys)
    assert code == 3 and out == "" and collected.calls == []
    assert err.startswith("hk doctor --fix: it writes into every profile's config folder, so a person runs it "
                          "from a plain terminal") and err.count("\n") == 1
    assert "private" not in err and "pp" not in err.split() and "sp" not in err.split()
    assert tree(two) == before


def test_doctor_fix_refusal_names_the_callers_pool_and_the_config_key(two, monkeypatch, collected, capsys):
    as_agent(monkeypatch, "sw")
    code, out, err = run(["doctor", "--fix"], capsys)
    assert (code, out, collected.calls) == (3, "", [])
    assert err == ("hk doctor --fix: it writes into every profile's config folder, so a person runs it from a plain "
                   "terminal; an agent may run it only when there is a single pool; "
                   "caller: an agent of pool work (profile.pool in the config)\n")


def test_doctor_fix_refusal_on_a_broken_config_names_the_config_key_and_no_pool(
        broken_pools, monkeypatch, collected, capsys):
    as_agent(monkeypatch, "sw")
    code, out, err = run(["doctor", "--fix"], capsys)
    assert (code, out, collected.calls) == (3, "", [])
    assert err == ("hk doctor --fix: it writes into every profile's config folder, so a person runs it from a plain "
                   "terminal; an agent may run it only when there is a single pool; "
                   "caller: an agent (profile.pool in the config)\n")


def test_doctor_fix_is_refused_to_an_agent_on_a_config_that_may_hold_pools(broken_pools, monkeypatch, collected, capsys):
    before = tree(broken_pools)
    as_agent(monkeypatch, "sw")
    code, out, err = run(["doctor", "--fix"], capsys)
    assert code == 3 and out == "" and collected.calls == [] and err.count("\n") == 1
    assert "work" not in err
    assert tree(broken_pools) == before


def test_doctor_fix_reaches_collect_for_a_person(two, collected, capsys):
    code, _, _ = run(["doctor", "--fix"], capsys)
    assert code == 0 and [(fix, who.kind) for fix, who in collected.calls] == [(True, "human")]


def test_doctor_fix_reaches_collect_for_an_agent_on_a_single_pool(home, write_config, monkeypatch, collected, capsys):
    write_config(ONE_POOL.format(home=home))
    as_agent(monkeypatch, "sw")
    code, _, _ = run(["doctor", "--fix"], capsys)
    assert code == 0 and [(fix, who.kind) for fix, who in collected.calls] == [(True, "agent")]


def test_doctor_fix_reaches_collect_for_an_agent_on_a_config_with_no_pool_word(broken, monkeypatch, collected, capsys):
    as_agent(monkeypatch, "sw")
    code, _, _ = run(["doctor", "--fix"], capsys)
    assert code == 0 and [fix for fix, _ in collected.calls] == [True]


def test_doctor_without_fix_still_runs_for_an_agent_across_pools(two, monkeypatch, collected, capsys):
    as_agent(monkeypatch, "sw")
    code, _, _ = run(["doctor"], capsys)
    assert code == 0 and [(fix, who.kind) for fix, who in collected.calls] == [(False, "agent")]


def test_an_unknown_caller_is_still_refused_first_by_doctor_fix(two, monkeypatch, collected, capsys):
    as_agent(monkeypatch, "ghost")
    code, out, err = run(["doctor", "--fix"], capsys)
    assert code == 3 and out == "" and collected.calls == [] and "unknown pool" in err


# --- Task 5: the compact log wall: daemon lines by action, error lines carry their pool ---------------------------

WATCHES = '''
[[watch]]
name = "wp"
agent = "sp/pia"
command = ["true"]
every = "10m"
'''


def log_lines():
    import json
    return [json.loads(ln) for ln in compact.log_path().read_text().splitlines()]


def old_watch_error():
    compact.log({"at": now(), "action": "watch_error", "watch": "w", "error": "x"})


def test_daemon_wide_is_exactly_the_listed_actions():
    assert compact.DAEMON_WIDE == frozenset({"halted", "resumed", "watchdog_alarm", "watchdog_ok", "proc_alarm",
                                             "proc_ok", "service_installed", "service_label_retired", "lane_error",
                                             "model_guard_error"})


@pytest.mark.parametrize("line,expected", [
    ({"action": "halted"}, True),
    ({"action": "lane_error", "error": "x"}, True),
    ({"action": "watch_error", "error": "x"}, True),                    # the whole tick failed: no subject
    ({"action": "rules_error", "error": "x"}, True),
    ({"action": "idle_watch_error", "error": "x"}, True),
    ({"action": "watch_error", "watch": "w", "error": "x"}, False),     # names a watch: an old line, it is `default`'s
    ({"action": "rules_error", "repo": "r", "error": "x"}, False),
    ({"action": "idle_watch_error", "agent": "a", "error": "x"}, False),
    ({"action": "halted", "pool": "work"}, False),
    ({"action": "halted", "session": "sw"}, False),
    ({"action": "verified"}, False),
])
def test_daemon_line(line, expected):
    assert compact.daemon_line(line) is expected


def test_an_old_watch_error_line_is_hidden_from_an_agent_of_another_pool_and_shown_to_a_human_under_no_pool(
        two, monkeypatch, capsys):
    old_watch_error()
    as_agent(monkeypatch, "sw")
    code, out, _ = run(["compact", "log", "-n", "5"], capsys)
    assert code == 0 and "watch_error" not in out and out.splitlines()[-1] == "1 log line of another pool hidden"
    monkeypatch.delenv("HERDR_ENV")
    monkeypatch.delenv("HERDR_SESSION")
    code, out, _ = run(["compact", "log", "-n", "5"], capsys)
    lines = out.splitlines()
    # the config has an implicit empty pool `default` (the old lines' pool), so the person finds them under it
    assert code == 0 and lines[0] == "[pool default]" and "watch_error" in lines[1]


def test_an_old_watch_error_line_is_seen_on_a_config_whose_only_pool_is_default(home, write_config, monkeypatch, capsys):
    write_config(ONE_POOL.format(home=home))
    old_watch_error()
    as_agent(monkeypatch, "sw")
    code, out, _ = run(["compact", "log", "-n", "5"], capsys)
    assert code == 0 and out.splitlines() == [compact.format_entry(compact.log_path().read_text().strip())]


def test_daemon_wide_lines_are_shown_to_every_agent_and_sit_first_and_ungrouped_for_a_human(two, monkeypatch, capsys):
    compact.log(entry("sp", "Pia", "cleared", ctx_before=400000, ctx_after=0, kind="compact"))
    compact.log({"at": now(), "action": "halted", "reason": "HALT file"})
    compact.log({"at": now(), "action": "watch_error", "error": "tick broke"})
    for session in ("sw", "sp"):
        as_agent(monkeypatch, session)
        code, out, _ = run(["compact", "log", "-n", "5"], capsys)
        assert code == 0 and "HALT file" in out and "watch_error" in out
    monkeypatch.delenv("HERDR_ENV")
    monkeypatch.delenv("HERDR_SESSION")
    code, out, _ = run(["compact", "log", "-n", "5"], capsys)
    lines = out.splitlines()
    assert code == 0 and "HALT file" in lines[0] and "watch_error" in lines[1] and lines[2] == "[pool private]"


def failing_watch_tick(monkeypatch):
    from herdr_kit import herdr, watch
    monkeypatch.setattr(watch, "tick", lambda cfg, now, popen=None, failed=None: failed.append(("wp", "boom")) or [])
    monkeypatch.setattr(herdr, "sessions", lambda: {})


def test_a_failing_watch_is_logged_with_the_pool_of_its_agent(home, write_config, monkeypatch, capsys):
    from herdr_kit import config
    write_config(TWO_POOLS.format(home=home) + WATCHES)
    failing_watch_tick(monkeypatch)
    compact.tick(config.load(check_paths=False), 1000.0, send=False)
    (e,) = [e for e in log_lines() if e["action"] == "watch_error"]
    assert e["watch"] == "wp" and e["error"] == "boom" and e["pool"] == "private"
    as_agent(monkeypatch, "sw")
    code, out, _ = run(["compact", "log", "-n", "5"], capsys)
    assert code == 0 and "watch_error" not in out
    as_agent(monkeypatch, "sp")
    code, out, _ = run(["compact", "log", "-n", "5"], capsys)
    assert code == 0 and "watch_error" in out
    monkeypatch.delenv("HERDR_ENV")
    monkeypatch.delenv("HERDR_SESSION")
    code, out, _ = run(["compact", "log", "-n", "5"], capsys)
    lines = out.splitlines()         # the tick also logged `halted` (compact is not enabled): the daemon's, first
    assert code == 0 and "halted" in lines[0] and lines[1] == "[pool private]" and "watch_error" in lines[2]


def test_a_failing_watch_of_a_session_that_is_not_configured_is_logged_with_no_pool(home, write_config, monkeypatch):
    from herdr_kit import config
    write_config(TWO_POOLS.format(home=home) + WATCHES.replace("sp/pia", "gone/pia"))
    failing_watch_tick(monkeypatch)
    compact.tick(config.load(check_paths=False), 1000.0, send=False)
    (e,) = [e for e in log_lines() if e["action"] == "watch_error"]
    assert "pool" in e and e["pool"] is None


def rules_repos(home, write_config, monkeypatch, both=False):
    """TWO_POOLS plus the rules repositories `wrepo` (run by projw; also by projp when `both`) and `prepo` (projp)."""
    from types import SimpleNamespace

    from herdr_kit.rules import config as rules_config
    text = TWO_POOLS.format(home=home)
    if both:
        text = text.replace('projects = ["projp"]', 'projects = ["projp", "projw"]')
    repos = "[compact]\nenabled = true\n" + "".join(f'[[rules.repo]]\nname = "{n}"\npath = "{home}/{n}"\n' for n in ("wrepo", "prepo"))
    write_config(text + repos)
    where = {str(home / "projw"): "wrepo", str(home / "projp"): "prepo"}
    monkeypatch.setattr(rules_config, "repo_for",
                        lambda c, path: SimpleNamespace(name=where[str(path)]) if str(path) in where else None)


def test_rules_repo_pool_is_the_pool_when_exactly_one_pool_runs_the_repository(home, write_config, monkeypatch):
    from herdr_kit import config
    rules_repos(home, write_config, monkeypatch)
    cfg = config.load(check_paths=False)
    assert compact.rules_repo_pool(cfg, "wrepo") == "work"
    assert compact.rules_repo_pool(cfg, "prepo") == "private"
    assert compact.rules_repo_pool(cfg, "nobody") is None


def test_rules_repo_pool_is_none_when_two_pools_run_the_repository(home, write_config, monkeypatch):
    from herdr_kit import config
    rules_repos(home, write_config, monkeypatch, both=True)
    cfg = config.load(check_paths=False)
    assert compact.rules_repo_pool(cfg, "wrepo") is None
    assert compact.rules_repo_pool(cfg, "prepo") == "private"


def test_a_rules_error_with_a_repo_carries_the_pool_and_a_shared_repo_is_for_a_person_only(
        home, write_config, monkeypatch, capsys):
    from herdr_kit import config, herdr, modelguard
    from herdr_kit.rules import daemon
    rules_repos(home, write_config, monkeypatch)
    monkeypatch.setattr(herdr, "sessions", lambda: {})
    monkeypatch.setattr(modelguard, "tick", lambda cfg, now: None)
    monkeypatch.setattr(daemon, "tick", lambda cfg: {"repo": "wrepo", "error": "refresh broke"})
    cfg = config.load(check_paths=False)
    compact.tick(cfg, 1000.0, watches=True)
    (e,) = [e for e in log_lines() if e["action"] == "rules_error"]
    assert e["repo"] == "wrepo" and e["pool"] == "work"
    as_agent(monkeypatch, "sp")
    code, out, _ = run(["compact", "log", "-n", "5"], capsys)
    assert code == 0 and "rules_error" not in out
    as_agent(monkeypatch, "sw")
    code, out, _ = run(["compact", "log", "-n", "5"], capsys)
    assert code == 0 and "rules_error" in out
    # a repository both pools run: no pool, a person only
    rules_repos(home, write_config, monkeypatch, both=True)
    compact.log_path().write_text("")
    compact.tick(config.load(check_paths=False), 2000.0, watches=True)
    (e,) = [e for e in log_lines() if e["action"] == "rules_error"]
    assert e["repo"] == "wrepo" and "pool" in e and e["pool"] is None
    for session in ("sw", "sp"):
        as_agent(monkeypatch, session)
        code, out, _ = run(["compact", "log", "-n", "5"], capsys)
        assert code == 0 and "rules_error" not in out
    monkeypatch.delenv("HERDR_ENV")
    monkeypatch.delenv("HERDR_SESSION")
    code, out, _ = run(["compact", "log", "-n", "5"], capsys)
    assert code == 0 and out.splitlines()[0] == "[no pool]" and "rules_error" in out


def test_a_rules_error_line_survives_a_pool_lookup_that_raises(home, write_config, monkeypatch):
    from herdr_kit import config, herdr, modelguard
    from herdr_kit.rules import daemon

    def boom(c, path):
        raise OSError("git broke")
    rules_repos(home, write_config, monkeypatch)
    from herdr_kit.rules import config as rules_config
    monkeypatch.setattr(rules_config, "repo_for", boom)
    monkeypatch.setattr(herdr, "sessions", lambda: {})
    monkeypatch.setattr(modelguard, "tick", lambda cfg, now: None)
    monkeypatch.setattr(daemon, "tick", lambda cfg: {"repo": "wrepo", "error": "refresh broke"})
    compact.tick(config.load(check_paths=False), 1000.0, watches=True)
    (e,) = [e for e in log_lines() if e["action"] == "rules_error"]
    assert e["repo"] == "wrepo" and e["error"] == "refresh broke" and e["pool"] is None


def test_a_whole_tick_rules_error_names_no_pool(home, write_config, monkeypatch):
    from herdr_kit import config, herdr, modelguard
    from herdr_kit.rules import daemon

    def boom(cfg):
        raise RuntimeError("tree broke")
    rules_repos(home, write_config, monkeypatch)
    monkeypatch.setattr(herdr, "sessions", lambda: {})
    monkeypatch.setattr(modelguard, "tick", lambda cfg, now: None)
    monkeypatch.setattr(daemon, "tick", boom)
    compact.tick(config.load(check_paths=False), 1000.0, watches=True)
    (e,) = [e for e in log_lines() if e["action"] == "rules_error"]
    assert "pool" not in e and "repo" not in e and compact.daemon_line(e)


def test_an_idle_watch_error_with_an_agent_carries_the_session(home, write_config, monkeypatch, tmp_path):
    from herdr_kit import config, idlewatch
    write_config(TWO_POOLS.format(home=home) + '[idle_watch]\nenabled = true\n[[idle_watch.agent]]\nname = "pia"\n')
    cfg = config.load(check_paths=False)
    ag = {"name": "pia", "agent_status": "idle", "state_change_seq": 1, "cwd": "/repo", "pane_id": "p"}

    def prs(cwd):
        raise RuntimeError("gh broke")
    t = 1000.0
    for at in (t, t + 3600):
        idlewatch.tick(cfg, at, agents=lambda: {"pia": ("sp", ag)}, prs=prs, send=lambda *a: None,
                       alarm=lambda *a: None, path=tmp_path / "idle.json")
    (e, *_) = [e for e in log_lines() if e["action"] == "idle_watch_error"]
    assert e["agent"] == "pia" and e["session"] == "sp" and "pool" not in e
    assert compact.pools_mod.logged_pool(cfg, e) == "private" and not compact.daemon_line(e)


def test_compact_report_leaves_out_the_error_lines_of_another_pool_and_counts_them_hidden(two, monkeypatch, capsys):
    import json
    for _ in range(3):
        compact.log({"at": now(), "action": "watch_error", "watch": "wp", "error": "boom", "pool": "private"})
    compact.log({"at": now(), "action": "watch_error", "watch": "w", "error": "old line"})       # no pool: default's
    compact.log({"at": now(), "action": "watch_error", "watch": "ww", "error": "mine", "pool": "work"})
    as_agent(monkeypatch, "sw")
    code, out, _ = run(["compact", "report"], capsys)
    assert code == 0 and "watch_error" not in out
    assert out.splitlines()[-1] == "4 log lines of another pool hidden"
    code, out, _ = run(["compact", "report", "--json"], capsys)
    assert code == 0 and json.loads(out)["hidden"] == 4


def test_a_watchdog_line_about_a_project_carries_the_pool_and_the_others_stay_daemon_wide(
        two, monkeypatch, capsys):
    from herdr_kit import config
    cfg = config.load(check_paths=False)
    monkeypatch.setattr(compact, "alarm", lambda *a, **k: None)
    monkeypatch.setattr(compact, "watchdog_check",
                        lambda cfg, now=None: ("project_gone:projp", "project folder gone: projp (/x/projp)"))
    compact.watchdog(cfg)
    monkeypatch.setattr(compact, "watchdog_check", lambda cfg, now=None: ("", ""))
    compact.watchdog(cfg)
    monkeypatch.setattr(compact, "watchdog_check", lambda cfg, now=None: ("silent", "compact daemon silent since 01:02"))
    compact.watchdog(cfg)
    capsys.readouterr()
    gone, ok, silent = [e for e in log_lines() if e["action"].startswith("watchdog")]
    assert (gone["action"], gone["pool"]) == ("watchdog_alarm", "private")
    assert (ok["action"], ok["pool"]) == ("watchdog_ok", "private")
    assert silent["action"] == "watchdog_alarm" and "pool" not in silent and compact.daemon_line(silent)
    as_agent(monkeypatch, "sw")
    code, out, _ = run(["compact", "log", "-n", "5"], capsys)
    assert code == 0 and "projp" not in out and "silent since 01:02" in out


OLD_WATCHDOG_LINES = [
    {"action": "watchdog_alarm", "reason": "project folder gone: projp (/x/projp); its agent cannot start or move"},
    {"action": "watchdog_ok", "reason": "recovered from: project folder gone: projp (/x/projp); its agent cannot start"},
    {"action": "watchdog_alarm", "reason": "compact daemon not acting since 01:02: config error naming projp"},
    {"action": "watchdog_ok", "reason": "recovered from: compact daemon not acting since 01:02: config error naming projp"},
]


@pytest.mark.parametrize("line", OLD_WATCHDOG_LINES)
def test_an_old_watchdog_line_about_a_project_or_an_error_is_not_daemon_wide(line):
    assert compact.daemon_line(line) is False


@pytest.mark.parametrize("reason", ["compact daemon silent since 01:02", "no heartbeat: the compact daemon has not run",
                                    "two compact daemons installed (a, b); only one can run",
                                    "recovered from: compact daemon silent since 01:02"])
@pytest.mark.parametrize("action", ["watchdog_alarm", "watchdog_ok"])
def test_an_old_watchdog_line_of_another_reason_stays_daemon_wide(action, reason):
    assert compact.daemon_line({"action": action, "reason": reason}) is True


def test_old_watchdog_lines_are_hidden_from_an_agent_counted_by_report_and_found_by_a_person_under_default(
        two, monkeypatch, capsys):
    import json
    for line in OLD_WATCHDOG_LINES:
        compact.log({"at": now(), **line})
    compact.log({"at": now(), "action": "watchdog_alarm", "reason": "compact daemon silent since 01:02"})
    as_agent(monkeypatch, "sw")
    code, out, _ = run(["compact", "log", "-n", "10"], capsys)
    assert code == 0 and "projp" not in out and "not acting" not in out and "project folder gone" not in out
    assert "silent since 01:02" in out and out.splitlines()[-1] == "4 log lines of another pool hidden"
    code, out, _ = run(["compact", "report", "--json"], capsys)
    assert code == 0 and json.loads(out)["hidden"] == 4
    monkeypatch.delenv("HERDR_ENV")
    monkeypatch.delenv("HERDR_SESSION")
    code, out, _ = run(["compact", "log", "-n", "10"], capsys)
    lines = out.splitlines()
    assert code == 0 and "silent since 01:02" in lines[0] and lines[1] == "[pool default]"
    assert sum("project folder gone" in ln for ln in lines) == 2 and sum("not acting" in ln for ln in lines) == 2


def test_old_watchdog_lines_are_all_seen_on_a_single_pool_config(home, write_config, monkeypatch, capsys):
    write_config(ONE_POOL.format(home=home))
    for line in OLD_WATCHDOG_LINES:
        compact.log({"at": now(), **line})
    as_agent(monkeypatch, "sw")
    code, out, _ = run(["compact", "log", "-n", "10"], capsys)
    assert code == 0 and len(out.splitlines()) == 4 and "hidden" not in out


# --- Task 6: hk compact halt|resume are refused to an agent across pools -----------------------------------------------

def halt_path(home):
    from herdr_kit import config
    return config.load(check_paths=False).compact["halt_file"]


@pytest.fixture
def no_halt_call(monkeypatch):
    def boom(on):
        raise AssertionError("compact.halt must not run for a refused caller")
    monkeypatch.setattr(compact, "halt", boom)


def test_halt_is_refused_to_an_agent_across_pools(two, monkeypatch, no_halt_call, capsys):
    from pathlib import Path
    as_agent(monkeypatch, "sw")
    code, out, err = run(["compact", "halt"], capsys)
    assert code == 3 and out == "" and err.count("\n") == 1
    assert err.startswith("hk compact halt: ") and "a person" in err and "every pool" in err and "work" in err
    assert "private" not in err and "sp" not in err.split()
    assert not Path(halt_path(two)).exists()


def test_resume_is_refused_to_an_agent_across_pools(two, monkeypatch, capsys):
    from pathlib import Path
    halt = Path(halt_path(two))
    halt.parent.mkdir(parents=True, exist_ok=True)
    halt.write_text("halted by a person\n")
    as_agent(monkeypatch, "sw")
    code, out, err = run(["compact", "resume"], capsys)
    assert code == 3 and out == "" and err.startswith("hk compact resume: ") and "work" in err and "private" not in err
    assert halt.read_text() == "halted by a person\n"


@pytest.mark.parametrize("action", ["halt", "resume"])
def test_halt_and_resume_refuse_an_unknown_caller(two, monkeypatch, no_halt_call, capsys, action):
    as_agent(monkeypatch, "ghost")
    code, out, err = run(["compact", action], capsys)
    assert code == 3 and out == "" and err.startswith(f"hk compact {action}: unknown pool for ghost")


def test_a_person_halts_and_resumes(two, capsys):
    from pathlib import Path
    halt = Path(halt_path(two))
    code, out, _ = run(["compact", "halt"], capsys)
    assert code == 0 and out.startswith("compact halted (") and halt.exists()
    code, out, _ = run(["compact", "resume"], capsys)
    assert code == 0 and out == "compact resumed\n" and not halt.exists()


def test_an_agent_on_a_single_pool_halts_and_resumes_as_before(home, write_config, monkeypatch, capsys):
    from pathlib import Path
    write_config(ONE_POOL.format(home=home))
    halt = Path(halt_path(home))
    as_agent(monkeypatch, "sw")
    code, out, _ = run(["compact", "halt"], capsys)
    assert code == 0 and out.startswith("compact halted (") and halt.exists()
    code, out, _ = run(["compact", "resume"], capsys)
    assert code == 0 and out == "compact resumed\n" and not halt.exists()


def test_halt_on_a_config_that_does_not_load_gives_the_config_error(broken, capsys):
    code, out, err = run(["compact", "halt"], capsys)
    assert code not in (0, None) and out == "" and "Traceback" not in err


@pytest.mark.parametrize("action", ["halt", "resume"])
def test_halt_and_resume_are_refused_to_an_agent_on_a_broken_config_that_may_hold_pools(
        broken_pools, monkeypatch, no_halt_call, capsys, action):
    halt = broken_pools / ".local" / "state" / "herdr-kit" / "compact" / "HALT"      # the default halt file
    halt.parent.mkdir(parents=True, exist_ok=True)
    if action == "resume":
        halt.write_text("halted by a person\n")
    as_agent(monkeypatch, "sw")
    code, out, err = run(["compact", action], capsys)
    assert code == 3 and out == "" and err.count("\n") == 1
    assert err == (f"hk compact {action}: the config does not load, so the pool wall cannot be checked for an agent; "
                   "run it in a plain terminal, or fix the config (hk doctor)\n")
    assert halt.exists() is (action == "resume")
    assert halt.read_text() == "halted by a person\n" if action == "resume" else True


@pytest.mark.parametrize("action", ["halt", "resume"])
def test_halt_and_resume_on_a_broken_config_give_the_config_error_to_a_person_and_to_a_lone_default_agent(
        home, write_config, monkeypatch, capsys, action):
    def config_error():
        with pytest.raises(SystemExit) as e:
            cli.main(["compact", action])
        assert str(e.value).startswith("herdr-kit: config error in ")      # the full error, exit 1 (a message)
    write_config(BROKEN_POOLS)
    config_error()                                                          # a person
    write_config(BROKEN)
    as_agent(monkeypatch, "sw")
    config_error()                                                          # an agent, config with no pool word


# --- Task 7: hk watch run reaches the watches of the caller's pool only -------------------------------------------------

WATCHES = '''
[[watch]]
name = "ww"
agent = "sw/wanda"
command = ["true"]
every = "10m"
[[watch]]
name = "wp"
agent = "sp/pia"
command = ["true"]
every = "10m"
[[watch]]
name = "wghost"
agent = "nosession/zed"
command = ["true"]
every = "10m"
'''


def run_msg(argv, capsys):
    """Like `run`, but a `sys.exit("text")` message counts as stderr (it is what the shell prints)."""
    try:
        code = cli.main(argv)
        msg = ""
    except SystemExit as e:
        code, msg = e.code, (f"{e.code}\n" if isinstance(e.code, str) else "")
    cap = capsys.readouterr()
    return (code if isinstance(code, int) else (1 if code else 0)), cap.out, cap.err + msg


@pytest.fixture
def watched(home, write_config, monkeypatch):
    """Two pools, a watch per pool and one whose session is not configured; `watch.run` records and does nothing."""
    from herdr_kit import watch
    write_config(TWO_POOLS.format(home=home) + WATCHES)
    ran = []
    monkeypatch.setattr(watch, "run", lambda w, *a, **k: ran.append(w.name) or {"action": "same"})
    return ran


def test_an_agent_runs_the_watch_of_its_own_pool(watched, monkeypatch, capsys):
    as_agent(monkeypatch, "sw")
    code, out, _ = run(["watch", "run", "ww"], capsys)
    assert code == 0 and out == "same\n" and watched == ["ww"]


def test_an_agent_cannot_run_the_watch_of_another_pool_and_it_looks_like_no_watch(watched, monkeypatch, capsys):
    as_agent(monkeypatch, "sw")
    code, out, err = run_msg(["watch", "run", "wp"], capsys)
    assert code == 1 and out == "" and err == "hk watch: no [[watch]] named 'wp' in pool work\n" and watched == []
    code2, out2, err2 = run_msg(["watch", "run", "nosuch"], capsys)
    assert (code2, out2) == (1, "") and err2 == "hk watch: no [[watch]] named 'nosuch' in pool work\n"
    assert watched == []


def test_an_unknown_caller_is_refused_with_exit_3(watched, monkeypatch, capsys):
    as_agent(monkeypatch, "ghost")
    code, out, err = run(["watch", "run", "ww"], capsys)
    assert code == 3 and out == "" and err.startswith("hk watch run: unknown pool for ghost") and watched == []


def test_a_person_runs_the_watches_of_every_pool(watched, capsys):
    for name in ("ww", "wp"):
        code, out, _ = run(["watch", "run", name], capsys)
        assert code == 0 and out == "same\n"
    assert watched == ["ww", "wp"]


def test_a_watch_of_an_unconfigured_session_is_a_persons_only(watched, monkeypatch, capsys):
    as_agent(monkeypatch, "sw")
    code, _, err = run_msg(["watch", "run", "wghost"], capsys)
    assert code == 1 and err == "hk watch: no [[watch]] named 'wghost' in pool work\n" and watched == []
    monkeypatch.delenv("HERDR_ENV")
    code, out, _ = run_msg(["watch", "run", "wghost"], capsys)
    assert code == 0 and watched == ["wghost"]


def test_an_agent_of_a_single_pool_runs_its_watch_and_the_absent_name_message_is_unchanged(home, write_config,
                                                                                         monkeypatch, capsys):
    from herdr_kit import watch
    write_config(ONE_POOL.format(home=home) + WATCHES.split("[[watch]]\nname = \"wp\"")[0])
    ran = []
    monkeypatch.setattr(watch, "run", lambda w, *a, **k: ran.append(w.name) or {"action": "same"})
    as_agent(monkeypatch, "sw")
    code, out, _ = run(["watch", "run", "ww"], capsys)
    assert code == 0 and out == "same\n" and ran == ["ww"]
    code, out, err = run_msg(["watch", "run", "x"], capsys)
    assert code == 1 and out == "" and err == "hk watch: no [[watch]] named 'x'\n"


# --- Task 8: hk activate classify and exercise read the caller's pool's plugin caches only -------------------------------

PLUGIN_HOOK = "grep -q 'rm -rf' && exit 2; exit 0\n"


def seed_plugin(home, cdir, name, version="1.0.0"):
    """`<name>@market` `version` in the Claude config folder `cdir`: a blocking hook, installed a few minutes ago."""
    import json
    root = home / cdir / "plugins" / "cache" / "market" / name / version
    (root / "hooks").mkdir(parents=True, exist_ok=True)
    (root / "hooks" / "g.sh").write_text(PLUGIN_HOOK)
    (root / ".claude-plugin").mkdir(exist_ok=True)
    (root / ".claude-plugin" / "plugin.json").write_text(json.dumps({"version": version}))
    (home / cdir / "plugins" / "installed_plugins.json").write_text(json.dumps({"version": 2, "plugins": {
        f"{name}@market": [{"scope": "user", "version": version, "lastUpdated": compact.iso(time.time() - 600)}]}}))


def seed_exercise(name):
    import json

    from herdr_kit import config
    path = config.data_dir() / "exercises" / f"{name}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps([
        {"name": "blocks rm", "hook": "hooks/g.sh", "input": {"tool_input": {"command": "rm -rf /"}}, "expect": "deny"},
        {"name": "lets ls through", "hook": "hooks/g.sh", "input": {"tool_input": {"command": "ls"}}, "expect": "allow"}]))


@pytest.fixture
def plugged(two):
    seed_plugin(two, ".claude_w", "plugw")
    seed_plugin(two, ".claude_p", "plugp")
    seed_exercise("plugw")
    seed_exercise("plugp")
    return two


@pytest.fixture
def no_case(monkeypatch):
    """Running a hook case is the effect the wall must stop: any call fails the test."""
    from herdr_kit import rollout

    def boom(*a, **k):
        raise AssertionError("a hook case ran")
    monkeypatch.setattr(rollout, "run_case", boom)


def test_classify_shows_an_agent_its_own_pools_plugins_and_counts_the_rest(plugged, monkeypatch, capsys):
    as_agent(monkeypatch, "sw")
    code, out, err = run(["activate", "classify"], capsys)
    assert code == 0 and "plugw@market" in out and "plugp" not in out + err
    assert out.rstrip().endswith("1 session of another pool hidden")


def test_classify_json_keeps_valid_json_and_counts_the_hidden_sessions_aside(plugged, monkeypatch, capsys):
    import json
    as_agent(monkeypatch, "sw")
    code, out, err = run(["activate", "classify", "--json"], capsys)
    data = json.loads(out)
    assert [p["plugin"] for p in data["plugins"]] == ["plugw@market"] and data["hidden"] == 1
    assert err.strip() == "1 session of another pool hidden" and "plugp" not in out + err


def test_classify_shows_a_person_every_pool_with_no_hidden_line(plugged, capsys):
    import json
    code, out, err = run(["activate", "classify"], capsys)
    assert code == 0 and "plugw@market" in out and "plugp@market" in out and "hidden" not in out + err
    code, out, err = run(["activate", "classify", "--json"], capsys)
    assert sorted(p["plugin"] for p in json.loads(out)["plugins"]) == ["plugp@market", "plugw@market"]
    assert "hidden" not in json.loads(out) and err == ""


def test_classify_on_a_single_pool_prints_as_before(home, write_config, monkeypatch, capsys):
    write_config(ONE_POOL.format(home=home))
    seed_plugin(home, ".claude_w", "plugw")
    as_agent(monkeypatch, "sw")
    code, out, err = run(["activate", "classify"], capsys)
    assert code == 0 and err == ""
    first = out.splitlines()[0]
    assert first == "plugw@market" + " " * 22 + "     None → 1.0.0    class C      no previous version on disk to compare"
    assert "hidden" not in out


@pytest.mark.parametrize("argv", [["activate", "classify"], ["activate", "classify", "--json"],
                                  ["activate", "exercise", "--plugin", "plugw"]])
def test_an_unknown_caller_is_refused_by_classify_and_exercise(plugged, no_case, monkeypatch, capsys, argv):
    as_agent(monkeypatch, "ghost")
    code, out, err = run(argv, capsys)
    assert code == 3 and out == "" and err.startswith("hk activate ") and "unknown pool for ghost" in err
    assert "plugw" not in err and "plugp" not in err


def test_exercise_of_another_pools_plugin_runs_nothing_and_answers_like_a_plugin_that_does_not_exist(
        plugged, no_case, monkeypatch, capsys):
    as_agent(monkeypatch, "sw")
    code, out, err = run(["activate", "exercise", "--plugin", "plugp"], capsys)
    code2, out2, err2 = run(["activate", "exercise", "--plugin", "nosuch"], capsys)
    assert code == code2 == 1
    assert out.replace("plugp", "X") == out2.replace("nosuch", "X") and err.replace("plugp", "X") == err2.replace("nosuch", "X")
    assert "not installed in any session's plugin cache" in out
    assert "private" not in out + err and "sp" not in out.split() and ".claude_p" not in out + err


def test_exercise_of_a_full_plugin_id_of_another_pool_answers_the_same(plugged, no_case, monkeypatch, capsys):
    as_agent(monkeypatch, "sw")
    answers = [run(["activate", "exercise", "--plugin", p], capsys) for p in ("plugp@market", "nosuch@market")]
    assert [a[0] for a in answers] == [1, 1]
    assert answers[0][1].replace("plugp", "X") == answers[1][1].replace("nosuch", "X")
    assert "not installed in any session's plugin cache" in answers[0][1] and "no exercise" not in answers[0][1]


def test_exercise_runs_the_cases_of_the_callers_own_pool_and_logs_the_pool(plugged, monkeypatch, capsys):
    import json
    as_agent(monkeypatch, "sp")
    code, out, err = run(["activate", "exercise", "--plugin", "plugp"], capsys)
    assert code == 0 and "plugp@market 1.0.0: passed (2/2)" in out
    lines = [json.loads(ln) for ln in compact.log_path().read_text().splitlines()]
    assert [(e["action"], e["pool"]) for e in lines] == [("exercise_passed", "private")]


def test_the_exercise_log_line_is_seen_by_its_pool_and_hidden_from_the_other(plugged, monkeypatch, capsys):
    as_agent(monkeypatch, "sp")
    run(["activate", "exercise", "--plugin", "plugp"], capsys)
    code, out, _ = run(["compact", "log"], capsys)
    assert "exercise_passed" in out
    code, out, err = run(["compact", "report"], capsys)
    assert "hidden" not in out + err                 # the report counts the line for its own pool: nothing left out
    as_agent(monkeypatch, "sw")
    code, out, err = run(["compact", "log"], capsys)
    assert "exercise_passed" not in out + err and "plugp" not in out + err
    assert out.strip() == "1 log line of another pool hidden"
    code, out, err = run(["compact", "report"], capsys)
    assert "exercise_passed" not in out + err and "plugp" not in out + err and out.rstrip().endswith("1 log line of another pool hidden")


def test_a_person_runs_every_plugin_and_the_log_line_names_no_pool(plugged, monkeypatch, capsys):
    import json
    code, out, _ = run(["activate", "exercise", "--plugin", "plugp"], capsys)
    assert code == 0 and "plugp@market 1.0.0: passed (2/2)" in out and "hidden" not in out
    lines = [json.loads(ln) for ln in compact.log_path().read_text().splitlines()]
    assert lines[0]["action"] == "exercise_passed" and lines[0]["pool"] is None
    as_agent(monkeypatch, "sp")
    assert "exercise_passed" not in run(["compact", "log"], capsys)[1]       # a person's line: for people only


def test_exercise_on_a_single_pool_logs_no_pool_key_and_prints_as_before(home, write_config, monkeypatch, capsys):
    import json
    write_config(ONE_POOL.format(home=home))
    seed_plugin(home, ".claude_w", "plugw")
    seed_exercise("plugw")
    as_agent(monkeypatch, "sw")
    code, out, err = run(["activate", "exercise", "--plugin", "plugw"], capsys)
    assert code == 0 and err == "" and out.splitlines()[-1] == "plugw@market 1.0.0: passed (2/2)" and "hidden" not in out
    assert "pool" not in json.loads(compact.log_path().read_text().splitlines()[0])


@pytest.fixture
def shared_plugin(two):
    """The same plugin id installed in both pools, as 1.0.0 in work's config folder and 2.0.0 in private's."""
    seed_plugin(two, ".claude_w", "shared", "1.0.0")
    seed_plugin(two, ".claude_p", "shared", "2.0.0")
    seed_exercise("shared")
    return two


def test_a_plugin_installed_in_both_pools_is_read_from_the_callers_own_root_only(shared_plugin, monkeypatch, capsys):
    for session, own, other in (("sw", "1.0.0", "2.0.0"), ("sp", "2.0.0", "1.0.0")):
        as_agent(monkeypatch, session)
        code, out, err = run(["activate", "classify"], capsys)
        assert code == 0 and "shared@market" in out and f"→ {own}" in out and other not in out + err
        code, out, err = run(["activate", "exercise", "--plugin", "shared"], capsys)
        assert code == 0 and f"shared@market {own}: passed (2/2)" in out and other not in out + err


def test_exercise_json_counts_the_hidden_sessions_aside(plugged, monkeypatch, capsys):
    import json
    as_agent(monkeypatch, "sw")
    code, out, err = run(["activate", "exercise", "--plugin", "plugw", "--json"], capsys)
    data = json.loads(out)
    assert code == 0 and data["ok"] and data["hidden"] == 1 and err.strip() == "1 session of another pool hidden"


# --- Task 9: hk start, up and down reach the sessions of the caller's pool only ---------------------------------------

REFUSED_9 = "that session is not in pool {pool} ({session}); pools are walls, change profile.pool in the config to move a profile"


@pytest.fixture
def reached(home, monkeypatch):
    """What `hk up|start` reconcile and `hk down` stop; both Herdr effects are stubbed. Every session runs."""
    from herdr_kit import herdr, reconcile
    for name in ("projw", "projp"):
        (home / name).mkdir(exist_ok=True)
    seen = {"up": [], "stopped": []}
    monkeypatch.setattr(reconcile, "reconcile", lambda cfg, s, *a, **k: seen["up"].append(s.name))
    monkeypatch.setattr(herdr, "sessions", lambda: {n: {"running": True} for n in ("sw", "sp")})
    monkeypatch.setattr(herdr, "stop", lambda name, *a, **k: seen["stopped"].append(name) or True)
    monkeypatch.setattr(herdr, "session_states", lambda timeout=2: {"sw": True, "sp": True})
    monkeypatch.setattr(herdr, "current_session", lambda: None)
    return seen


@pytest.mark.parametrize("argv", [["up", "sp"], ["start", "projp", "--session", "sp"], ["down", "sp"],
                                  ["up", "claude-sp"], ["down", "nosuch"], ["up", "nosuch"]])
def test_an_agent_cannot_start_or_stop_a_session_of_another_pool(two, reached, monkeypatch, capsys, argv):
    as_agent(monkeypatch, "sw")
    code, out, err = run(argv, capsys)
    assert code == 3 and out == ""
    assert err.strip() == f"hk {argv[0]}: " + REFUSED_9.format(pool="work", session="sw")
    assert reached == {"up": [], "stopped": []}
    assert "sp" not in err.replace("sw", "") and "private" not in err and "projp" not in err


def test_an_agents_up_and_all_reach_its_own_pool_only(two, reached, monkeypatch, capsys):
    as_agent(monkeypatch, "sw")
    assert run(["up", "all"], capsys)[0] == 0
    assert reached["up"] == ["sw"]
    reached["up"].clear()
    assert run(["up"], capsys)[0] == 0
    assert reached["up"] == ["sw"]
    reached["up"].clear()
    assert run(["up", "sw"], capsys)[0] == 0
    assert reached["up"] == ["sw"]


def test_an_agents_start_of_its_own_projects_works(two, reached, monkeypatch, capsys):
    as_agent(monkeypatch, "sw")
    code, out, err = run(["start", "projw"], capsys)
    assert code == 0 and reached["up"] == ["sw"]
    assert run(["start", "projw", "--session", "sw"], capsys)[0] == 0
    assert reached["up"] == ["sw", "sw"]


def test_an_agents_down_without_a_session_stops_its_own_session_not_the_first_one(two, reached, monkeypatch, capsys):
    from herdr_kit import config
    as_agent(monkeypatch, "sp")
    assert config.load(check_paths=False).sessions[0].name == "sw"
    code, out, err = run(["down"], capsys)
    assert code == 0 and reached["stopped"] == ["sp"] and out.startswith("sp stopped")
    reached["stopped"].clear()
    assert run(["down", "all"], capsys)[0] == 0
    assert reached["stopped"] == ["sp"]


def test_an_agents_unknown_project_error_lists_its_own_pools_projects_only(two, reached, monkeypatch):
    as_agent(monkeypatch, "sw")
    for asked in ("nosuch", "projp"):               # another pool's project is as unknown as one that does not exist
        with pytest.raises(SystemExit) as e:
            cli.main(["up", "--start", asked])
        assert e.value.code == f"unknown project(s): {asked}; known: projw"
    assert reached["up"] == []


@pytest.mark.parametrize("argv", [["up"], ["up", "all"], ["start", "projw"], ["down"], ["down", "sw"]])
def test_an_unknown_caller_is_refused_before_anything_starts_or_stops(two, reached, monkeypatch, capsys, argv):
    as_agent(monkeypatch, "ghost")
    code, out, err = run(argv, capsys)
    assert code == 3 and out == "" and f"hk {argv[0]}: unknown pool for ghost" in err
    assert reached == {"up": [], "stopped": []}


def test_a_person_reaches_any_session_and_down_keeps_its_first_session_default(two, reached, capsys):
    assert run(["up", "all"], capsys)[0] == 0 and reached["up"] == ["sw", "sp"]
    reached["up"].clear()
    assert run(["up", "sp"], capsys)[0] == 0 and reached["up"] == ["sp"]
    assert run(["start", "projp", "--session", "sp"], capsys)[0] == 0 and reached["up"] == ["sp", "sp"]
    assert run(["down", "sp"], capsys)[0] == 0 and reached["stopped"] == ["sp"]
    reached["stopped"].clear()
    assert run(["down"], capsys)[0] == 0 and reached["stopped"] == ["sw"]
    reached["stopped"].clear()
    assert run(["down", "all"], capsys)[0] == 0 and reached["stopped"] == ["sw", "sp"]


def test_one_pool_is_unchanged_for_an_agent_and_keeps_the_literal_unknown_project_text(home, write_config, reached,
                                                                                         monkeypatch, capsys):
    write_config(ONE_POOL.format(home=home))
    as_agent(monkeypatch, "sw")
    assert run(["up", "all"], capsys)[0] == 0 and reached["up"] == ["sw"]
    assert run(["down"], capsys)[0] == 0 and reached["stopped"] == ["sw"]
    with pytest.raises(SystemExit) as e:
        cli.main(["up", "--start", "nosuch"])
    assert e.value.code == "unknown project(s): nosuch; known: projw"


# --- Task 10: `hk config show` is refused to an agent across pools -----------------------------------------------------

@pytest.mark.parametrize("flags", [[], ["--origin"], ["--json"]])
def test_config_show_is_refused_to_an_agent_across_pools(two, monkeypatch, capsys, flags):
    as_agent(monkeypatch, "sw")
    code, out, err = run(["config", "show", *flags], capsys)
    assert code == 3 and out == ""
    assert "pool work (sw" in err and "profile.pool" in err and len(err.strip().splitlines()) == 1
    for alternative in ("hk map", "hk profile show", "hk pool list"):
        assert alternative in err


def test_config_show_refusal_names_nothing_of_the_other_pool(two, monkeypatch, capsys):
    as_agent(monkeypatch, "sw")
    _, out, err = run(["config", "show"], capsys)
    for name in ("private", "projp", "Pia", "pp", ".claude_p"):
        assert name not in out + err
    assert "session[sp]" not in out + err


@pytest.mark.parametrize("flags", [[], ["--origin"], ["--json"]])
def test_config_show_refuses_an_unknown_caller(two, monkeypatch, capsys, flags):
    as_agent(monkeypatch, "ghost")
    code, out, err = run(["config", "show", *flags], capsys)
    assert code == 3 and out == "" and err.strip()
    assert "private" not in err and "projp" not in err


def test_config_show_prints_the_whole_config_to_a_person(two, capsys):
    code, out, err = run(["config", "show"], capsys)
    assert code == 0
    assert 'session[sw].name = "sw"' in out and 'session[sp].name = "sp"' in out and 'pool[private].name = "private"' in out


def test_config_show_prints_to_an_agent_on_a_single_pool(home, write_config, monkeypatch, capsys):
    write_config(ONE_POOL.format(home=home))
    as_agent(monkeypatch, "sw")
    code, out, err = run(["config", "show"], capsys)
    assert code == 0 and 'session[sw].name = "sw"' in out


def test_config_show_on_a_broken_config_is_refused_to_an_agent_that_may_hold_pools(broken_pools, monkeypatch, capsys):
    as_agent(monkeypatch, "sw")
    code, out, err = run(["config", "show"], capsys)
    assert code == 3 and out == "" and err.count("\n") == 1
    assert "profile.pool" in err and "does not load" in err
    for text in ("config error", "not toml", "work", str(broken_pools)):      # no text of the config, no path
        assert text not in err


@pytest.mark.parametrize("flags", [[], ["--origin"], ["--json"]])
def test_config_show_on_a_broken_config_gives_the_config_error_to_a_lone_default_agent_and_to_a_person(
        home, write_config, monkeypatch, flags):
    def config_error():
        with pytest.raises(SystemExit) as e:
            cli.main(["config", "show", *flags])
        assert str(e.value).startswith("herdr-kit: config error in ")      # the full error, exit 1 (a message)
    write_config(BROKEN_POOLS)
    config_error()                                                          # a person
    write_config(BROKEN)
    as_agent(monkeypatch, "sw")
    config_error()                                                          # an agent, config with no pool word


def test_config_show_on_a_broken_config_gives_the_config_error_to_a_person(broken_pools, capsys):
    code, out, err = run(["config", "show"], capsys)
    assert code == 1 and out == ""


# --- Task 11: `hk trust --list` shows the trusted folders of the caller's pool -------------------------------------------

AT = "2026-11-01T10:00:00+01:00"


def trust_folders(home, *names):
    """Trust records (the shape `hk trust` writes) for folders `<home>/<name>`; none has a `.herdr/` folder."""
    from herdr_kit import projectfiles, trust
    store = projectfiles.load_store()
    for n in names:
        (home / n).mkdir(exist_ok=True)
        trust.record(store, home / n, "ab" * 32, [], datetime.fromisoformat(AT), {"policy": {"level": "display"}})
    projectfiles.save_store(store)


@pytest.fixture
def trusted(two):
    trust_folders(two, "projw", "projp", "elsewhere")
    return two


def trust_lines(out):
    return [ln for ln in out.splitlines() if ln.startswith("~/")]


def test_trust_list_shows_an_agent_the_folders_of_its_own_pool_and_counts_the_rest(trusted, monkeypatch, capsys):
    as_agent(monkeypatch, "sw")
    code, out, err = run(["trust", "--list"], capsys)
    assert code == 0
    assert [ln.split()[0] for ln in trust_lines(out)] == ["~/projw"]
    assert "projp" not in out + err and "elsewhere" not in out + err
    assert out.rstrip().endswith("2 trusted folders of another pool hidden")
    assert "(stored in ~/.local/state/herdr-kit/trust.json)" in out


def test_trust_list_counts_one_hidden_folder_in_the_singular(two, monkeypatch, capsys):
    trust_folders(two, "projw", "projp")
    as_agent(monkeypatch, "sw")
    _, out, _ = run(["trust", "--list"], capsys)
    assert out.rstrip().endswith("1 trusted folder of another pool hidden")


def test_trust_list_groups_a_person_by_pool_and_hides_nothing(trusted, capsys):
    code, out, err = run(["trust", "--list"], capsys)
    assert code == 0 and "hidden" not in out + err
    lines = [ln.split()[0] if ln.startswith("~/") else ln for ln in out.splitlines() if ln.startswith(("~/", "["))]
    assert lines == ["[pool work]", "~/projw", "[pool private]", "~/projp", "[no pool]", "~/elsewhere"]


def test_trust_list_refuses_an_unknown_caller(trusted, monkeypatch, capsys):
    as_agent(monkeypatch, "ghost")
    code, out, err = run(["trust", "--list"], capsys)
    assert code == 3 and out == "" and err.strip() and len(err.strip().splitlines()) == 1
    assert "projp" not in err and "private" not in err


def test_trust_list_on_one_pool_prints_every_folder_as_before(home, write_config, monkeypatch, capsys):
    write_config(ONE_POOL.format(home=home))
    trust_folders(home, "projw", "elsewhere")
    as_agent(monkeypatch, "sw")
    code, out, _ = run(["trust", "--list"], capsys)
    assert code == 0
    assert out == ("~/elsewhere" + " " * 39 + " missing              " + AT + "  level display\n"
                   "~/projw" + " " * 43 + " missing              " + AT + "  level display\n"
                   "\n(stored in ~/.local/state/herdr-kit/trust.json)\n")


def test_trust_list_on_a_config_that_does_not_load(broken, monkeypatch, capsys):
    trust_folders(broken, "projw", "elsewhere")
    code, out, err = run(["trust", "--list"], capsys)                       # a person gets the whole list
    assert code == 0 and len(trust_lines(out)) == 2
    as_agent(monkeypatch, "sw")                                             # no pool but `default` can exist
    code, out, err = run(["trust", "--list"], capsys)
    assert code == 0 and len(trust_lines(out)) == 2


def test_trust_list_refuses_an_agent_when_the_config_does_not_load_and_may_hold_pools(broken_pools, monkeypatch, capsys):
    trust_folders(broken_pools, "projw")
    code, out, _ = run(["trust", "--list"], capsys)
    assert code == 0 and len(trust_lines(out)) == 1                         # a person is not refused
    as_agent(monkeypatch, "sw")
    code, out, err = run(["trust", "--list"], capsys)
    assert code == 3 and out == "" and err.strip()


# --- Task 12: hk pool adopt: journal state, a way out of a stuck journal, validated journal paths ------------------

def state(*parts):
    return config.state_dir().joinpath(*parts)


def put(path, text="x"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def seed_adopt(home):
    """Old (global) place of the work pool's session `sw`: an inbox file, a handoff marker and a compact state file."""
    return {
        "inbox": put(state("inbox", "sw", "wanda", "1.json"), '{"body": "for wanda"}'),
        "pending": put(state("handoff", "pending-sw.json"), '{"to": "sw"}'),
        "wanda": put(state("compact", "state", "wanda.md"), "wanda state"),
    }


@pytest.fixture
def adopted(two):
    """(cfg, old paths, the finished plan of `pooladopt.adopt(cfg, "pw", apply=True)`)."""
    old = seed_adopt(two)
    cfg = config.load(check_paths=False)
    return cfg, old, pooladopt.adopt(cfg, "pw", apply=True)


def edit_journal(journal, **changes):
    data = json.loads(Path(journal).read_text())
    data.update(changes)
    Path(journal).write_text(json.dumps(data))
    return data


def snapshot(root):
    """Every file and link below `root` with its bytes (or link target): to prove that a refusal touched nothing."""
    seen = {}
    for dirpath, dirnames, filenames in os.walk(root):
        for name in dirnames + filenames:
            p = Path(dirpath) / name
            seen[str(p)] = os.readlink(p) if p.is_symlink() else (None if p.is_dir() else p.read_bytes())
    return seen


def refused(argv):
    """The text of the `sys.exit(<text>)` a command ends with (`run` keeps only the code for it)."""
    with pytest.raises(SystemExit) as e:
        cli.main(argv)
    assert isinstance(e.value.code, str)
    return e.value.code


def test_undo_of_an_undone_journal_says_so(adopted):
    cfg, old, got = adopted
    pooladopt.undo(got.journal)
    with pytest.raises(pooladopt.AdoptError) as e:
        pooladopt.undo(got.journal)
    assert f"the journal {got.journal} is already undone; nothing to put back" in str(e.value)


def test_undo_of_a_planned_journal_moves_nothing_and_marks_it_undone(adopted):
    cfg, old, got = adopted
    pooladopt.undo(got.journal)                                    # everything is back where it was
    data = json.loads(got.journal.read_text())
    for rec in data["moves"]:
        rec["done"] = False
    edit_journal(got.journal, state="planned", moves=data["moves"])
    before = snapshot(config.state_dir())
    assert pooladopt.undo(got.journal) == []
    after = snapshot(config.state_dir())
    assert {k: v for k, v in after.items() if k != str(got.journal)} == \
           {k: v for k, v in before.items() if k != str(got.journal)}
    assert json.loads(got.journal.read_text())["state"] == "undone"


def stuck(adopted):
    """A `moving` journal in which the compact state file was edited after the move and its done flag was never written:
    the case `undo` cannot vouch for. Returns (journal, the edited file, the other moved files' old paths)."""
    cfg, old, got = adopted
    data = json.loads(got.journal.read_text())
    edited = next(m for m in got if m.src == old["wanda"]).dst
    for rec in data["moves"]:
        if rec["dst"] == str(edited):
            rec["done"] = False
    edit_journal(got.journal, state="moving", moves=data["moves"])
    edited.write_text("wanda state, edited after the move")
    return got.journal, edited, [old["inbox"], old["pending"]]


def test_a_stuck_journal_names_the_way_out_and_blocks_a_new_apply(adopted):
    cfg, old, got = adopted
    journal, edited, others = stuck(adopted)
    with pytest.raises(pooladopt.AdoptError) as e:
        pooladopt.undo(journal)
    msg = str(e.value)
    assert f"`hk pool adopt pw --undo {journal} --force-journal` closes the journal and leaves those files where they " \
           f"are" in msg and str(edited) in msg
    assert json.loads(journal.read_text())["state"] == "moving"
    assert all(p.exists() for p in others) and edited.exists() and not old["wanda"].exists()
    with pytest.raises(pooladopt.AdoptError) as e:                 # the open journal refuses a new run, with the profile
        pooladopt.adopt(cfg, "pw", apply=True)
    assert f"hk pool adopt pw --resume {journal}" in str(e.value) and f"hk pool adopt pw --undo {journal}" in str(e.value)


def test_force_closes_a_stuck_journal_and_leaves_the_changed_file(adopted):
    cfg, old, got = adopted
    journal, edited, others = stuck(adopted)
    back = pooladopt.undo(journal, force=True)
    assert sorted(m.src for m in back) == sorted(m.dst for m in got if m.src in others)
    assert all(p.exists() for p in others)
    data = json.loads(journal.read_text())
    assert data["state"] == "undone" and data["kept"] == [str(edited)]
    assert edited.read_text() == "wanda state, edited after the move" and not old["wanda"].exists()
    moves = pooladopt.adopt(cfg, "pw", apply=True)                 # the journal is closed: a new run is not refused
    assert sorted(m.src for m in moves) == sorted(others)


def test_the_cli_force_journal_prints_the_files_it_left(adopted, capsys):
    cfg, old, got = adopted
    journal, edited, others = stuck(adopted)
    err = refused(["pool", "adopt", "pw", "--undo", str(journal)])
    assert "--force-journal" in err and "hk pool adopt pw --undo" in err
    code, out, err = run(["pool", "adopt", "pw", "--undo", str(journal), "--force-journal"], capsys)
    assert code == 0 and "left where they are" in out and str(edited) in out
    assert json.loads(journal.read_text())["state"] == "undone"


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root reads any file")
def test_an_undo_whose_journal_cannot_be_read_afterwards_says_it_was_done_and_names_no_retry(adopted, monkeypatch):
    cfg, old, got = adopted
    real = pooladopt.undo

    def undo_then_lose_the_journal(journal, **kw):
        done = real(journal, **kw)
        Path(journal).chmod(0)
        return done
    monkeypatch.setattr(pooladopt, "undo", undo_then_lose_the_journal)
    try:
        err = refused(["pool", "adopt", "pw", "--undo", str(got.journal)])
    finally:
        Path(got.journal).chmod(0o600)
    assert all(p.exists() for p in old.values())                    # the files are back
    assert "undone" in err and "could not be read again" in err and str(got.journal) in err
    assert "again" not in err.replace("read again", "") and "run the same command" not in err


def test_force_journal_without_undo_is_a_usage_error(adopted):
    cfg, old, got = adopted
    before = snapshot(config.state_dir())
    for extra in ([], ["--apply"], ["--resume", str(got.journal)]):
        err = refused(["pool", "adopt", "pw", "--force-journal", *extra])
        assert err.startswith("usage:") and "--undo" in err
    assert snapshot(config.state_dir()) == before


def test_busy_names_the_profile_and_the_manual_step_and_force_does_not_override_it(adopted):
    cfg, old, got = adopted
    put(old["inbox"], "another file took the old place")           # the old path is taken, with other bytes
    before = snapshot(config.state_dir())
    for force in (False, True):
        with pytest.raises(pooladopt.AdoptError) as e:
            pooladopt.undo(got.journal, force=force)
        msg = str(e.value)
        assert f"hk pool adopt pw --undo {got.journal}" in msg and str(old["inbox"]) in msg
        assert "move or remove the file at the old path by hand" in msg and "repeat the command" in msg
        assert snapshot(config.state_dir()) == before              # nothing moved
    assert json.loads(got.journal.read_text())["state"] == "done"


def test_a_journal_that_cannot_be_read_names_the_command_with_the_profile(two):
    bad = put(state("adopt", "pw-20261129T120000.json"), "{ not json")
    for flag in ("--undo", "--resume"):
        err = refused(["pool", "adopt", "pw", flag, str(bad)])
        assert "cannot read the journal" in err
        assert f"`hk pool adopt pw --resume {bad}`" in err and f"`hk pool adopt pw --undo {bad}`" in err


# the journal path is a path-traversal surface: every entry is checked against the roots before any file is touched

def reopen(adopted):
    """A hand-edited copy of a finished run: everything put back, the journal `moving` with nothing marked done, so a
    resume would move the files again. Returns (journal, data)."""
    cfg, old, got = adopted
    pooladopt.undo(got.journal)
    data = json.loads(got.journal.read_text())
    for rec in data["moves"]:
        rec["done"] = False
    data["state"] = "moving"
    got.journal.write_text(json.dumps(data))
    return got.journal, data


def mutate_move(**fields):
    def change(data, home):
        data["moves"][0].update({k: v(data, home) if callable(v) else v for k, v in fields.items()})
    return change


def mutate_pool(value):
    def change(data, home):
        data["pool"] = value
    return change


def mutate_state(value):
    def change(data, home):
        data["state"] = value
    return change


def drop(key):
    def change(data, home):
        del data["moves"][0][key]
    return change


def drop_pool(data, home):
    del data["pool"]


VIOLATIONS = {
    "src outside every old root": mutate_move(src=lambda d, h: str(h / "elsewhere" / "x")),
    "src is an old root itself": mutate_move(src=lambda d, h: str(state("inbox"))),
    "src with ..": mutate_move(src=lambda d, h: str(state("inbox", "sw", "..", "..", "handoff", "pending-sw.json"))),
    "src relative": mutate_move(src="inbox/sw/wanda/1.json"),
    "src empty": mutate_move(src=""),
    "src not a string": mutate_move(src=7),
    "dst outside the pool root": mutate_move(dst=lambda d, h: str(h / "elsewhere" / "x")),
    "dst in the default pool": mutate_move(dst=lambda d, h: str(state("inbox", "sw", "wanda", "copy.json"))),
    "dst in another pool": mutate_move(dst=lambda d, h: str(state("pools", "private", "inbox", "sw", "wanda", "1.json"))),
    "dst under the wrong new root": mutate_move(dst=lambda d, h: str(state("pools", "work", "handoff", "1.json"))),
    "dst with ..": mutate_move(dst=lambda d, h: str(state("pools", "work", "inbox", "..", "..", "..", "x"))),
    "dst relative": mutate_move(dst="pools/work/inbox/sw/wanda/1.json"),
    "dst renamed inside the pool tree": mutate_move(dst=lambda d, h: str(state("pools", "work", "inbox", "sw", "wanda", "renamed.json"))),
    "dst of another kind's file under the wrong root": mutate_move(
        dst=lambda d, h: str(state("pools", "work", "handoff", "pending-sw.json"))),
    "dst missing": drop("dst"),
    "done missing": drop("done"),
    "backup outside the backup dir": mutate_move(backup=lambda d, h: str(h / "elsewhere" / "b.bak")),
    "backup with ..": mutate_move(backup=lambda d, h: str(state("backups", "..", "x"))),
    "sha256 too short": mutate_move(sha256="abc123"),
    "sha256 not hex": mutate_move(sha256="z" * 64),
    "pool missing": drop_pool,
    "pool is default": mutate_pool("default"),
    "pool with a separator": mutate_pool("../x"),
    "pool not a string": mutate_pool(5),
    "state unknown": mutate_state("finished"),
    "moves not a list": lambda data, home: data.update(moves="nope"),
}


@pytest.mark.parametrize("name", list(VIOLATIONS))
def test_a_journal_with_a_path_outside_the_roots_is_refused_before_anything_is_touched(adopted, name):
    home = Path(os.environ["HOME"])
    journal, data = reopen(adopted)
    put(home / "elsewhere" / "x", "stranger")
    VIOLATIONS[name](data, home)
    journal.write_text(json.dumps(data))
    before = snapshot(home)
    for call in (pooladopt.undo, pooladopt.resume):
        with pytest.raises(pooladopt.AdoptError) as e:
            call(journal)
        assert f"the journal {journal} is not used" in str(e.value) and "hk pool adopt pw --undo" in str(e.value)
    assert snapshot(home) == before


def test_a_journal_outside_the_adopt_folder_is_refused(adopted):
    home = Path(os.environ["HOME"])
    journal, data = reopen(adopted)
    for where in (home / "elsewhere" / journal.name, state("adopt", "sub", journal.name),
                  state("pools", "work", journal.name)):
        where.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(journal, where)
        before = snapshot(home)
        for call in (pooladopt.undo, pooladopt.resume):
            with pytest.raises(pooladopt.AdoptError) as e:
                call(where)
            assert "is not used" in str(e.value) and "directly in" in str(e.value)
        assert snapshot(home) == before


def test_a_journal_that_walks_out_of_the_adopt_folder_with_dotdot_is_refused(adopted):
    journal, data = reopen(adopted)
    sneaky = state("adopt") / ".." / "x" / journal.name
    put(state("x", journal.name), journal.read_text())
    with pytest.raises(pooladopt.AdoptError) as e:
        pooladopt.undo(sneaky)
    assert "is not used" in str(e.value)


def test_a_symbolic_link_in_a_journal_entry_is_refused(adopted):
    home = Path(os.environ["HOME"])
    journal, data = reopen(adopted)
    src = Path(data["moves"][0]["src"])
    elsewhere = put(home / "elsewhere" / "secret", "stranger")
    src.unlink()
    src.symlink_to(elsewhere)
    before = snapshot(home)
    for call in (pooladopt.undo, pooladopt.resume):
        with pytest.raises(pooladopt.AdoptError) as e:
            call(journal)
        assert "is a link" in str(e.value)
    assert snapshot(home) == before and elsewhere.read_text() == "stranger"


def inbox_move(data):
    """The record of the journal whose source is an inbox file (src state/inbox/sw/wanda/1.json), as (index, src, dst)."""
    for n, rec in enumerate(data["moves"]):
        if Path(rec["src"]).is_relative_to(state("inbox")):
            return n, Path(rec["src"]), Path(rec["dst"])
    raise AssertionError("no inbox move in the journal")


@pytest.mark.parametrize("which", ["src", "dst"])
@pytest.mark.parametrize("call", [pooladopt.undo, pooladopt.resume])
def test_a_linked_directory_in_the_middle_of_a_journal_path_is_refused(adopted, which, call):
    home = Path(os.environ["HOME"])
    journal, data = reopen(adopted)
    _, src, dst = inbox_move(data)
    if which == "src":                      # the real folder is elsewhere; its old name is a link to it
        mid = src.parent.parent             # state/inbox/sw
        shutil.move(mid, home / "elsewhere" / "sw")
        mid.symlink_to(home / "elsewhere" / "sw")
        assert src.is_file()                # through the link the file is "there", and is not under the roots
    else:                                   # the new folder is a link out of the pool's tree
        mid = dst.parent.parent             # state/pools/work/inbox/sw
        (home / "elsewhere" / "sw").mkdir(parents=True)
        shutil.rmtree(mid, ignore_errors=True)                         # the empty folders the undo left
        mid.parent.mkdir(parents=True, exist_ok=True)
        mid.symlink_to(home / "elsewhere" / "sw")
    before = snapshot(home)
    with pytest.raises(pooladopt.AdoptError) as e:
        call(journal)
    assert "is a link" in str(e.value) and str(mid) in str(e.value)
    assert snapshot(home) == before         # nothing moved, nothing written, the journal as it was


def test_a_link_as_a_root_of_the_state_is_not_refused(adopted):
    home = Path(os.environ["HOME"])
    journal, data = reopen(adopted)
    shutil.move(state("inbox"), home / "realinbox")
    state("inbox").symlink_to(home / "realinbox")
    assert pooladopt.read_journal(journal)["state"] == "moving"        # the roots themselves may be links


def test_resume_refuses_a_source_that_holds_other_bytes_than_the_journal_recorded(adopted):
    home = Path(os.environ["HOME"])
    journal, data = reopen(adopted)
    _, src, dst = inbox_move(data)
    src.write_text("a stranger took the old place")                    # same path, not the file this run planned to move
    state_of_journal = journal.read_text()
    before = snapshot(home)
    with pytest.raises(pooladopt.AdoptError) as e:
        pooladopt.resume(journal)
    assert str(src) in str(e.value) and "other bytes than the journal recorded" in str(e.value)
    assert not dst.exists() and src.read_text() == "a stranger took the old place"
    assert journal.read_text() == state_of_journal
    assert snapshot(home) == before                                    # nothing moved, whichever move came first


def test_a_journal_of_another_pool_than_the_profiles_is_refused(adopted):
    journal, data = reopen(adopted)
    with pytest.raises(pooladopt.AdoptError) as e:
        pooladopt.read_journal(journal, "pw", pool="private")
    assert "is not used" in str(e.value) and "'work'" in str(e.value) and "'private'" in str(e.value)
    assert pooladopt.read_journal(journal, "pw", pool="work")["pool"] == "work"


def test_the_cli_refuses_a_journal_whose_pool_is_not_the_profiles(adopted):
    journal, data = reopen(adopted)
    before = snapshot(config.state_dir())
    edit_journal(journal, pool="private")
    changed = snapshot(config.state_dir())
    for flag in ("--undo", "--resume"):
        err = refused(["pool", "adopt", "pw", flag, str(journal)])
        assert "is not used" in err and "'work'" in err
    assert snapshot(config.state_dir()) == changed != before


def test_undo_that_leaves_an_unreadable_journal_does_not_end_in_a_traceback(adopted, monkeypatch):
    cfg, old, got = adopted
    real = pooladopt.read_journal
    calls = []

    def flaky(path, profile=None, pool=None):
        calls.append(path)
        if len(calls) > 2:                  # the read after the undo
            raise pooladopt.AdoptError("hk pool adopt: the journal is not used, simulated")
        return real(path, profile, pool)
    monkeypatch.setattr(pooladopt, "read_journal", flaky)
    err = refused(["pool", "adopt", "pw", "--undo", str(got.journal)])
    assert "simulated" in err


def test_a_journal_adopt_wrote_itself_passes_the_validation(adopted):
    cfg, old, got = adopted
    data = pooladopt.read_journal(got.journal)
    assert data["pool"] == "work" and len(data["moves"]) == len(got)
    assert len(pooladopt.undo(got.journal)) == len(got)


def test_the_validation_follows_the_inbox_override(two, monkeypatch):
    monkeypatch.setenv("HERDR_KIT_INBOX_DIR", str(two / "mail"))
    put(two / "mail" / "sw" / "wanda" / "1.json", "{}")
    cfg = config.load(check_paths=False)
    got = pooladopt.adopt(cfg, "pw", apply=True)
    assert any(m.dst.is_relative_to(two / "pools" / "work" / "mail") for m in got)
    assert len(pooladopt.undo(got.journal)) == len(got)


# --- Task 13: --apply, --resume and --undo take a lock and refuse while the daemon runs --------------------------

DAEMON_REFUSAL = ("the compact daemon (pid 4242) is running and writes the files adopt moves; stop it first "
                  "(hk compact uninstall), run this, then install it again (hk compact install --release <tag>)")


def hold_daemon():
    """A daemon runs: `daemon.lock` is held on another open file description, as `compact.run_loop` holds it, and
    `daemon.pid` names 4242 (nothing real is signalled or stopped). Returns the descriptor to close."""
    import fcntl
    fd = os.open(compact.root() / "daemon.lock", os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    (compact.root() / "daemon.pid").write_text("4242")
    return fd


@pytest.fixture
def live_daemon():
    fd = hold_daemon()
    yield fd
    os.close(fd)


def calls_on(adopted):
    cfg, old, got = adopted
    return {"adopt": lambda: pooladopt.adopt(cfg, "pw", apply=True),
            "resume": lambda: pooladopt.resume(got.journal),
            "undo": lambda: pooladopt.undo(got.journal)}


@pytest.mark.parametrize("which", ["resume", "undo"])
def test_resume_and_undo_refuse_while_the_daemon_runs(adopted, live_daemon, which):
    cfg, old, got = adopted
    if which == "resume":                                          # an interrupted run: the journal is `moving`
        edit_journal(got.journal, state="moving")
    call = calls_on(adopted)[which]
    before = snapshot(config.state_dir()) | snapshot(config.state_dir().parent)
    with pytest.raises(pooladopt.AdoptError) as e:
        call()
    assert DAEMON_REFUSAL in str(e.value)
    assert snapshot(config.state_dir()) | snapshot(config.state_dir().parent) == before


def test_apply_refuses_while_the_daemon_runs_and_writes_nothing(two, live_daemon):
    old = seed_adopt(two)
    cfg = config.load(check_paths=False)
    before = snapshot(two)
    with pytest.raises(pooladopt.AdoptError) as e:
        pooladopt.adopt(cfg, "pw", apply=True)
    assert DAEMON_REFUSAL in str(e.value)
    assert snapshot(two) == before and all(p.exists() for p in old.values())     # no move, no journal, no backup, no lock
    assert not state("adopt").exists() and not state("backups").exists()


@pytest.mark.parametrize("which", ["adopt", "resume", "undo"])
def test_a_stale_daemon_pid_file_does_not_refuse_while_no_lock_is_held(adopted, which):
    """A killed daemon leaves `daemon.pid`; its pid may be reused by an unrelated live process (this one). Only the
    daemon's lock says it runs."""
    cfg, old, got = adopted
    (compact.root() / "daemon.pid").write_text(str(os.getpid()))
    assert compact.pid_alive() == os.getpid()                       # the pid check alone would refuse
    if which == "adopt":
        pooladopt.undo(got.journal)
    elif which == "resume":
        edit_journal(got.journal, state="moving")
    calls_on(adopted)[which]()                                      # no AdoptError


def test_the_daemon_check_creates_and_keeps_no_lock(two):
    """With no `daemon.lock` at all, nothing is created by the check; with one that is free, nothing is kept."""
    import fcntl
    assert pooladopt.daemon_running() is None
    assert not (compact.root() / "daemon.lock").exists()
    path = compact.root() / "daemon.lock"
    path.write_text("")
    assert pooladopt.daemon_running() is None
    fd = os.open(path, os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)              # it was not left locked by the check
    finally:
        os.close(fd)


@pytest.mark.skipif(hasattr(os, "geteuid") and os.geteuid() == 0, reason="root opens any file")
def test_a_lock_file_that_cannot_be_opened_counts_as_a_running_daemon(two):
    """Only an absent lock file means no daemon; any other open error (here EACCES) fails closed."""
    path = compact.root() / "daemon.lock"
    path.write_text("")
    path.chmod(0)
    try:
        assert pooladopt.daemon_running() == "?"
    finally:
        path.chmod(0o600)


def test_the_plan_without_apply_works_while_the_daemon_runs(two, live_daemon):
    seed_adopt(two)
    cfg = config.load(check_paths=False)
    before = snapshot(two)
    moves = pooladopt.adopt(cfg, "pw")
    assert len(moves) == 3 and moves.journal is None
    assert snapshot(two) == before


def hold_lock():
    """Another open file description of the lock file, locked: what a second `hk pool adopt` would meet."""
    import fcntl
    path = state("adopt", ".lock")
    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return fd, path


@pytest.mark.parametrize("which", ["adopt", "resume", "undo"])
def test_a_second_run_is_refused_while_the_lock_is_held(adopted, which):
    cfg, old, got = adopted
    if which == "adopt":
        pooladopt.undo(got.journal)                                # back to the old place: an apply has work to do
    elif which == "resume":
        edit_journal(got.journal, state="moving")
    call = calls_on(adopted)[which]
    fd, path = hold_lock()
    try:
        before = snapshot(config.state_dir())
        with pytest.raises(pooladopt.AdoptError) as e:
            call()
        assert f"another hk pool adopt is running (lock {path})" in str(e.value)
        assert snapshot(config.state_dir()) == before
    finally:
        os.close(fd)
    call()                                                         # the lock is released with the fd: the run goes through


def test_the_lock_is_a_0600_file_and_is_released_after_every_run(two):
    seed_adopt(two)
    cfg = config.load(check_paths=False)
    got = pooladopt.adopt(cfg, "pw", apply=True)
    lock = state("adopt", ".lock")
    assert lock.is_file() and (lock.stat().st_mode & 0o777) == 0o600
    pooladopt.undo(got.journal)                                    # a second run right after: the lock was let go
    pooladopt.adopt(cfg, "pw", apply=True)


def test_the_lock_is_released_when_a_run_fails(two, monkeypatch):
    seed_adopt(two)
    cfg = config.load(check_paths=False)
    with monkeypatch.context() as patched:                         # not monkeypatch.undo(): that would undo the HOME fixture
        patched.setattr(pooladopt, "move_file", lambda s, d: (_ for _ in ()).throw(OSError("no space left")))
        with pytest.raises(pooladopt.AdoptError):
            pooladopt.adopt(cfg, "pw", apply=True)
    assert len(pooladopt.adopt(cfg, "pw", apply=True)) == 3


def test_a_failing_move_rolls_back_without_taking_the_lock_twice(two, monkeypatch):
    old = seed_adopt(two)
    cfg = config.load(check_paths=False)
    real, calls = pooladopt.move_file, []

    def flaky(src, dst):
        calls.append(src)
        if len(calls) == 2:
            raise OSError("no space left")
        return real(src, dst)
    monkeypatch.setattr(pooladopt, "move_file", flaky)
    with pytest.raises(pooladopt.AdoptError) as e:
        pooladopt.adopt(cfg, "pw", apply=True)
    assert "rolled back" in str(e.value) and "another hk pool adopt" not in str(e.value)
    assert all(p.exists() for p in old.values())


@pytest.mark.parametrize("argv_of", [lambda j: ["--apply"], lambda j: ["--resume", j], lambda j: ["--undo", j]])
def test_the_cli_exits_1_with_the_daemon_message(adopted, argv_of):
    cfg, old, got = adopted
    if argv_of(str(got.journal))[0] == "--apply":
        pooladopt.undo(got.journal)
    elif argv_of(str(got.journal))[0] == "--resume":
        edit_journal(got.journal, state="moving")
    fd = hold_daemon()
    try:
        err = refused(["pool", "adopt", "pw", *argv_of(str(got.journal))])
    finally:
        os.close(fd)
    assert err.startswith("hk pool adopt: ") and DAEMON_REFUSAL in err


def test_the_cli_exits_1_with_the_lock_message(adopted):
    cfg, old, got = adopted
    pooladopt.undo(got.journal)
    fd, path = hold_lock()
    try:
        err = refused(["pool", "adopt", "pw", "--apply"])
    finally:
        os.close(fd)
    assert err.startswith("hk pool adopt: ") and f"another hk pool adopt is running (lock {path})" in err


def test_the_apply_names_the_backups_and_says_adopt_never_prunes_them(two, capsys):
    seed_adopt(two)
    code, out, err = run(["pool", "adopt", "pw", "--apply"], capsys)
    note = (f"backups: {config.backup_dir()}; adopt never prunes them, remove the ones you no longer need by hand "
            f"once the new place works")
    assert code == 0 and note in out.splitlines()[-1]
    (journal,) = state("adopt").glob("pw-*.json")
    assert json.loads(journal.read_text())["note"] == note
    run(["pool", "adopt", "pw", "--undo", str(journal)], capsys)
    code, out, err = run(["pool", "adopt", "pw"], capsys)          # the plan prints no such line
    assert "backups:" not in out


# --- Task 14: hk handoff checks the caller ---------------------------------------------------------------------------

FOUR_SESSIONS = TWO_POOLS + '''
[[session]]
name = "sw2"
profile = "pw"
projects = ["projw"]
[[session]]
name = "sp2"
profile = "pp"
projects = ["projp"]
'''

WALL_14 = "hk handoff: that session is not in pool {pool} ({session}); pools are walls, change profile.pool in the config to move a profile"


@pytest.fixture
def moved(home, write_config, monkeypatch):
    """Two sessions in each pool; `hk handoff` is stubbed to record what it was asked to do (the wall is in the CLI)."""
    from herdr_kit import handoff
    write_config(FOUR_SESSIONS.format(home=home))
    calls = []
    monkeypatch.setattr(handoff, "handoff", lambda cfg, src, dst, *a, **k: calls.append(("move", src.name, dst.name)) or True)
    monkeypatch.setattr(handoff, "resume_parked", lambda cfg, name, dry=False: calls.append(("resume", name)) or True)
    monkeypatch.setattr(handoff, "abandon", lambda cfg, name: calls.append(("abandon", name)) or True)
    monkeypatch.setattr(handoff, "abort", lambda: calls.append(("abort",)) or True)
    return calls


def test_an_agent_moves_agents_between_two_sessions_of_its_own_pool(moved, monkeypatch, capsys):
    as_agent(monkeypatch, "sw")
    code, out, err = run(["handoff", "sw", "sw2", "--dry-run"], capsys)
    assert code == 0 and moved == [("move", "sw", "sw2")]
    assert run(["handoff", "sw2", "sw", "--dry-run"], capsys)[0] == 0 and moved[-1] == ("move", "sw2", "sw")


@pytest.mark.parametrize("argv", [["handoff", "sp", "sp2", "--dry-run"], ["handoff", "sw", "sp"], ["handoff", "sp", "sw2"],
                                  ["handoff", "sw", "nosuch"], ["handoff", "nosuch", "sw2"], ["handoff", "all", "sw2"],
                                  ["handoff", "resume", "sp2"], ["handoff", "abandon", "sp2"],
                                  ["handoff", "resume", "nosuch"], ["handoff", "abandon", "nosuch"]])
def test_an_agent_cannot_handoff_in_or_into_another_pool_and_one_text_covers_every_case(moved, monkeypatch, capsys, argv):
    as_agent(monkeypatch, "sw")
    code, out, err = run(argv, capsys)
    assert code == 3 and out == "" and moved == []
    assert err.strip() == WALL_14.format(pool="work", session="sw")            # the caller's pool only, one line
    assert not re.search(r"private|\bpp\b|\bsp2?\b|nosuch|configured", err)


@pytest.mark.parametrize("argv", [["handoff", "sw", "sw2", "--dry-run"], ["handoff", "sp", "sp2"], ["handoff", "resume", "sw2"],
                                  ["handoff", "abandon", "sw2"], ["handoff", "abort"]])
def test_an_unknown_caller_is_refused_by_every_handoff_form_before_anything(moved, monkeypatch, capsys, argv):
    as_agent(monkeypatch, "ghost")
    code, out, err = run(argv, capsys)
    assert code == 3 and out == "" and moved == [] and len(err.strip().splitlines()) == 1
    assert "ghost" in err and "profile.pool" in err


def test_an_unknown_caller_is_refused_on_a_session_pair_of_one_pool_before_anything_is_written(home, write_config,
                                                                                               monkeypatch, capsys):
    """Not the stub: `handoff.plan` only compares <from> and <to>, so two sessions of one pool pass it. Nothing is
    written, nothing is asked of Herdr."""
    from herdr_kit import herdr
    write_config(FOUR_SESSIONS.format(home=home))
    asked = []
    monkeypatch.setattr(herdr, "sessions", lambda: asked.append("sessions") or {})
    as_agent(monkeypatch, "ghost")
    before = sorted(p for p in home.rglob("*") if p.is_file())
    code, out, err = run(["handoff", "sw", "sw2", "--dry-run"], capsys)
    assert code == 3 and out == "" and err.strip() and asked == []
    assert sorted(p for p in home.rglob("*") if p.is_file()) == before


def test_an_agent_resumes_and_abandons_into_a_session_of_its_own_pool(moved, monkeypatch, capsys):
    as_agent(monkeypatch, "sw")
    assert run(["handoff", "resume", "sw2", "--dry-run"], capsys)[0] == 0
    assert run(["handoff", "abandon", "sw2"], capsys)[0] == 0
    assert moved == [("resume", "sw2"), ("abandon", "sw2")]


def test_a_person_moves_resumes_and_abandons_in_any_pool(moved, capsys):
    assert run(["handoff", "sp", "sp2", "--dry-run"], capsys)[0] == 0
    assert run(["handoff", "sw", "sw2"], capsys)[0] == 0
    assert run(["handoff", "resume", "sp2"], capsys)[0] == 0 and run(["handoff", "abandon", "sp2"], capsys)[0] == 0
    assert moved == [("move", "sp", "sp2"), ("move", "sw", "sw2"), ("resume", "sp2"), ("abandon", "sp2")]


def test_a_person_still_gets_the_list_of_sessions_for_a_name_that_is_not_one(moved, capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["handoff", "sw", "nosuch"])
    assert "unknown session 'nosuch'" in str(e.value) and "sp2" in str(e.value) and moved == []


def test_a_person_aborts_without_a_config(home, monkeypatch, capsys):
    """`abort` needs no config for a person: it must work when the config does not load (as before)."""
    from herdr_kit import handoff
    monkeypatch.setattr(handoff, "abort", lambda: print("abort requested") or True)
    (home / ".config" / "herdr-kit").mkdir(parents=True)
    (home / ".config" / "herdr-kit" / "config.toml").write_text(BROKEN)
    assert run(["handoff", "abort"], capsys)[0] == 0


# --- Fix round 1: abort and --run are one switch / a side door for every pool ----------------------------------------

def test_abort_is_refused_to_an_agent_on_several_pools_with_one_line_and_no_flag_written(home, write_config, monkeypatch,
                                                                                         capsys):
    """Not the stub: the ABORT file is one flag that stops a move of any pool, so nothing may be written for an agent."""
    from herdr_kit import handoff
    write_config(FOUR_SESSIONS.format(home=home))
    as_agent(monkeypatch, "sw")
    code, out, err = run(["handoff", "abort"], capsys)
    assert code == 3 and out == "" and len(err.strip().splitlines()) == 1
    assert "one switch for every pool" in err and "pool work" in err and "profile.pool" in err
    assert not re.search(r"private|\bpp\b|\bsp2?\b", err)
    assert not handoff.abort_path().exists() and not list(home.rglob("ABORT"))


def test_a_person_aborts_on_several_pools_and_an_agent_of_a_single_pool_too(moved, home, write_config, monkeypatch, capsys):
    assert run(["handoff", "abort"], capsys)[0] == 0 and moved == [("abort",)]          # a person, two pools
    from herdr_kit import handoff
    calls = []
    monkeypatch.setattr(handoff, "abort", lambda: calls.append("abort") or True)
    write_config(ONE_POOL.format(home=home))
    as_agent(monkeypatch, "sw")
    assert run(["handoff", "abort"], capsys)[0] == 0 and calls == ["abort"]            # an agent, one pool
    as_agent(monkeypatch, "ghost")                                                     # an unknown pane, one pool
    assert run(["handoff", "abort"], capsys)[0] == 0 and calls == ["abort", "abort"]


@pytest.fixture
def detached(home, write_config, monkeypatch):
    """`handoff.run_file` is stubbed (the detached run of a plan file); two pools."""
    from herdr_kit import handoff
    write_config(FOUR_SESSIONS.format(home=home))
    calls = []
    monkeypatch.setattr(handoff, "run_file", lambda cfg, path: calls.append(path) or True)
    return calls


def test_the_detached_run_is_refused_to_an_agent_on_several_pools(detached, monkeypatch, capsys):
    as_agent(monkeypatch, "sw")
    code, out, err = run(["handoff", "--run", "plan.json"], capsys)
    assert code == 3 and out == "" and len(err.strip().splitlines()) == 1 and detached == []
    assert "pool work" in err and "profile.pool" in err and not re.search(r"private|\bpp\b|\bsp2?\b", err)
    as_agent(monkeypatch, "ghost")
    code, out, err = run(["handoff", "--run", "plan.json"], capsys)
    assert code == 3 and out == "" and "ghost" in err and detached == []


def test_the_detached_run_stays_open_to_a_person_and_to_an_agent_of_one_pool(detached, home, write_config, monkeypatch,
                                                                              capsys):
    assert run(["handoff", "--run", "plan.json"], capsys)[0] == 0 and detached == ["plan.json"]
    write_config(ONE_POOL.format(home=home))
    as_agent(monkeypatch, "sw")
    assert run(["handoff", "--run", "plan2.json"], capsys)[0] == 0 and detached == ["plan.json", "plan2.json"]


HANDOFF_FORMS = [["handoff", "sw", "sx"], ["handoff", "resume", "sw"], ["handoff", "abandon", "sw"], ["handoff", "abort"],
                 ["handoff", "sw", "sx", "--dry-run"], ["handoff", "--run", "plan.json"]]


@pytest.mark.parametrize("argv", HANDOFF_FORMS)
def test_handoff_on_a_config_that_does_not_load_is_refused_to_an_agent_that_may_be_on_several_pools(
        home, write_config, monkeypatch, capsys, argv):
    from herdr_kit import handoff
    for name in ("handoff", "resume_parked", "abandon", "abort", "run_file"):
        monkeypatch.setattr(handoff, name, lambda *a, **k: pytest.fail("reached the handoff"))
    write_config(BROKEN_POOLS)
    as_agent(monkeypatch, "sw")
    code, out, err = run(argv, capsys)
    assert code == 3 and out == "" and len(err.strip().splitlines()) == 1
    assert "config does not load" in err and "config error" not in err and "this is not toml" not in err


@pytest.mark.parametrize("argv", [f for f in HANDOFF_FORMS if f[1] != "abort"])
def test_handoff_on_a_config_that_does_not_load_gives_a_person_and_a_lone_default_agent_the_old_error(
        home, write_config, monkeypatch, capsys, argv):
    from herdr_kit import handoff
    for name in ("handoff", "resume_parked", "abandon", "abort", "run_file"):
        monkeypatch.setattr(handoff, name, lambda *a, **k: pytest.fail("reached the handoff"))
    write_config(BROKEN)

    def config_error():
        with pytest.raises(SystemExit) as e:
            cli.main(argv)
        assert str(e.value).startswith("herdr-kit: config error in ")
    config_error()                                          # a person
    as_agent(monkeypatch, "sw")
    config_error()                                          # an agent of a config that mentions no pool


def test_one_pool_handoff_is_unchanged_for_an_agent(home, write_config, monkeypatch, capsys):
    from herdr_kit import handoff
    write_config(ONE_POOL.format(home=home) + '[[session]]\nname = "sx"\nenv = { CLAUDE_CONFIG_DIR = "' + str(home) +
                 '/.claude_x" }\nprojects = ["projw"]\n')
    calls = []
    monkeypatch.setattr(handoff, "handoff", lambda cfg, src, dst, *a, **k: calls.append((src.name, dst.name)) or True)
    as_agent(monkeypatch, "sw")
    assert run(["handoff", "sw", "sx", "--dry-run"], capsys)[0] == 0 and calls == [("sw", "sx")]
    as_agent(monkeypatch, "ghost")                      # one pool: an unknown pane is not walled
    assert run(["handoff", "sx", "sw", "--dry-run"], capsys)[0] == 0 and calls[-1] == ("sx", "sw")
    with pytest.raises(SystemExit) as e:                # and the old message, with the list, stays
        cli.main(["handoff", "sw", "nosuch"])
    assert "unknown session 'nosuch'; configured: sw, sx" in str(e.value)


# --- Task 15: restart.fresh asks one session; msg-policy report grouped by pool for a person --------------------------

def test_restart_fresh_asks_only_the_agents_own_session(two, monkeypatch):
    from herdr_kit import herdr, restart
    asked = []

    def result(session, *args, **kw):
        asked.append(session)
        agent = {"agent": "claude", "pane_id": "p1", "agent_status": "idle", "name": f"A-{session}"}
        return {"agents": [agent]} if args[:2] == ("agent", "list") else {}
    monkeypatch.setattr(herdr, "sessions", lambda: {"sw": {"running": True}, "sp": {"running": True}})
    monkeypatch.setattr(herdr, "result", result)
    row = restart.fresh(config.load(check_paths=False), {"session": "sw", "pane": "p1"})
    assert row and row["session"] == "sw" and row["pane"] == "p1" and row["status"] == "idle"
    assert asked and set(asked) == {"sw"}


def test_restart_fresh_is_none_when_the_agent_is_gone(two, monkeypatch):
    from herdr_kit import herdr, restart
    monkeypatch.setattr(herdr, "sessions", lambda: {"sw": {"running": True}, "sp": {"running": True}})
    monkeypatch.setattr(herdr, "result", lambda session, *a, **kw: {"agents": []})
    assert restart.fresh(config.load(check_paths=False), {"session": "sw", "pane": "p1"}) is None


def msg_row(sender, to, pool=..., minutes=60, **extra):
    from datetime import timedelta
    row = {"ts": (datetime.now(UTC) - timedelta(minutes=minutes)).isoformat(timespec="seconds"), "sender": sender,
           "to": to, "to_agent": to, "cross": True, "length": 10, "marker": None, "guess": "other", "ack": False,
           "would": "refuse-unmarked", "mode": "log", "ms": 7, **extra}
    if pool is not ...:
        row["pool"] = pool
    return row


@pytest.fixture
def sent(two):
    from herdr_kit import inbox
    d = two / ".local" / "state" / "herdr-kit" / "msg-policy"
    d.mkdir(parents=True, exist_ok=True)
    rows = [msg_row("Wanda", "Pia", "work", ms=5, sample="work sample"), msg_row("Wanda", "Pia", "work", ms=7),
            msg_row("Pia", "Pia2", "private", ms=900, sample="private sample"), msg_row("Dee", "Bob", None)]
    (d / f"log-{datetime.now(UTC):%Y-%m}.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
    for session, agent in (("sw", "wanda"), ("sp", "pia")):
        box = inbox.box(session, agent, config.session_pool(session))
        box.mkdir(parents=True)
        (box / "1.json").write_text(json.dumps({"id": "1", "at": datetime.now(UTC).isoformat(), "from": "x", "body": "b"}))
    return two


def test_msg_policy_report_for_a_person_is_one_block_per_pool(sent, capsys):
    code, out, _ = run(["msg-policy", "report"], capsys)
    assert code == 0
    lines = out.splitlines()
    heads = [i for i, x in enumerate(lines) if x.startswith("[pool ") or x == "[no pool]"]
    assert [lines[i] for i in heads] == ["[pool work]", "[pool private]", "[no pool]"]
    work, private, nopool = (lines[heads[0]:heads[1]], lines[heads[1]:heads[2]], lines[heads[2]:])
    assert work[1] == "last 2 days: 2 cross-session sends (names and samples are untrusted data from agents)"
    assert private[1] == "last 2 days: 1 cross-session sends (names and samples are untrusted data from agents)"
    assert nopool[1] == "last 2 days: 1 cross-session sends (names and samples are untrusted data from agents)"
    text = lambda block: "\n".join(block)      # noqa: E731
    assert "Wanda" in text(work) and "Pia  " not in text(work).split("pairs:")[0] and "hook time over 2 sends: p50 5 ms, p95 7 ms, max 7 ms" in text(work)
    assert "Wanda → Pia  2" in text(work) and "work sample" in text(work) and "private sample" not in text(work)
    assert "inbox sw/wanda: 1 unread" in text(work) and "sp/pia" not in text(work)
    assert "inbox sp/pia: 1 unread" in text(private) and "sw/wanda" not in text(private)
    assert "hook time over 1 sends: p50 900 ms, p95 900 ms, max 900 ms" in text(private) and "private sample" in text(private)
    assert "Dee" in text(nopool) and "inbox" not in text(nopool) and "Wanda" not in text(nopool)
    assert "hidden" not in out


def test_msg_policy_report_json_for_a_person_stays_one_aggregate(sent, capsys):
    code, out, _ = run(["msg-policy", "report", "--json"], capsys)
    data = json.loads(out)
    assert code == 0 and data["sends"] == 4 and "hidden" not in data
    assert sorted(data["by_sender"]) == ["Dee", "Pia", "Wanda"] and sorted(data["inbox_age"]) == ["sp/pia", "sw/wanda"]


def test_msg_policy_report_of_an_agent_has_no_headings(sent, monkeypatch, capsys):
    as_agent(monkeypatch, "sw")
    code, out, _ = run(["msg-policy", "report"], capsys)
    assert code == 0 and "[pool" not in out and "[no pool]" not in out
    assert out.splitlines()[0] == "last 2 days: 2 cross-session sends (names and samples are untrusted data from agents)"
    assert out.splitlines()[-1] == "2 send lines of another pool hidden"


def test_msg_policy_report_of_a_person_on_one_pool_has_no_headings(home, write_config, capsys):
    write_config(ONE_POOL.format(home=home))
    d = home / ".local" / "state" / "herdr-kit" / "msg-policy"
    d.mkdir(parents=True)
    (d / f"log-{datetime.now(UTC):%Y-%m}.jsonl").write_text(json.dumps(msg_row("lead", "bob")) + "\n")
    code, out, _ = run(["msg-policy", "report"], capsys)
    assert code == 0 and out.startswith("last 2 days: 1 cross-session sends")
    assert "[pool" not in out


# --- Fix A (whole-branch review): the wall before the path check of hk up|start ----------------------------------------

@pytest.mark.parametrize("argv", [["up"], ["up", "all"], ["start", "projw"]])
def test_up_and_start_of_an_agent_ignore_a_missing_folder_of_another_pools_project(two, reached, monkeypatch, capsys, argv):
    shutil.rmtree(two / "projp")
    as_agent(monkeypatch, "sw")
    code, out, err = run(argv, capsys)
    assert code == 0 and reached["up"] == ["sw"]
    assert "config error" not in err and "projp" not in out + err


@pytest.mark.parametrize("argv", [["up"], ["up", "all"], ["start", "projw"], ["down"]])
def test_an_unknown_caller_is_refused_with_exit_3_before_a_missing_folder_is_reported(two, reached, monkeypatch, capsys, argv):
    shutil.rmtree(two / "projp")
    as_agent(monkeypatch, "ghost")
    code, out, err = run(argv, capsys)
    assert code == 3 and out == "" and len(err.strip().splitlines()) == 1
    assert "projp" not in err and "config error" not in err and reached["up"] == []


def exit_text(argv):
    with pytest.raises(SystemExit) as e:
        cli.main(argv)
    return e.value.code


def test_an_agent_still_gets_the_config_error_for_a_missing_folder_of_its_own_pools_project(two, reached, monkeypatch):
    shutil.rmtree(two / "projw")
    as_agent(monkeypatch, "sw")
    text = exit_text(["up"])
    assert text == (f"herdr-kit: config error in {two}/.config/herdr-kit/config.toml:\n"
                    f"  - project 'projw'.path {two}/projw does not exist (fix it or `hk remove projw`)\n"
                    "Fix it with: herdr-kit config")
    assert reached["up"] == []


@pytest.mark.parametrize("argv", [["up", "all"], ["start", "projw"]])
def test_a_person_keeps_the_config_error_for_any_missing_project_folder(two, reached, argv):
    shutil.rmtree(two / "projp")
    assert exit_text(argv) == (f"herdr-kit: config error in {two}/.config/herdr-kit/config.toml:\n"
                               f"  - project 'projp'.path {two}/projp does not exist (fix it or `hk remove projp`)\n"
                               "Fix it with: herdr-kit config")
    assert reached["up"] == []


@pytest.mark.parametrize("argv", [["up"], ["start", "projw"]])
def test_a_person_gets_the_missing_folder_together_with_another_config_error(two, write_config, reached, argv):
    shutil.rmtree(two / "projp")
    write_config(TWO_POOLS.format(home=two).replace('projects = ["projw"]', 'projects = ["projw", "nosuch"]'))
    text = exit_text(argv)
    assert "nosuch" in text and f"project 'projp'.path {two}/projp does not exist" in text
    assert reached["up"] == []


def test_one_pool_keeps_the_config_error_for_an_agent_too(home, write_config, reached, monkeypatch):
    write_config(ONE_POOL.format(home=home))
    shutil.rmtree(home / "projw")
    as_agent(monkeypatch, "sw")
    assert exit_text(["up"]) == (f"herdr-kit: config error in {home}/.config/herdr-kit/config.toml:\n"
                                 f"  - project 'projw'.path {home}/projw does not exist (fix it or `hk remove projw`)\n"
                                 "Fix it with: herdr-kit config")


# --- Fix A: the inbox probe for a config that does not load, and its refusals -----------------------------------------

@pytest.fixture
def mailboxes(home, fake_herdr, monkeypatch):
    """Herdr sessions sw and sp with one agent each (pane w1:p1); `agent(session)` makes the next call that pane."""
    agents = [{"name": "alice", "pane_id": "w1:p1", "agent_status": "idle", "workspace_id": "w1"}]
    fake_herdr.set({"sessions": {n: {"running": True, "workspaces": [], "agents": agents} for n in ("sw", "sp", "ghost")}})
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p1")

    def agent(session):
        as_agent(monkeypatch, session)
    return agent


def mail_files(home):
    root = home / ".local" / "state" / "herdr-kit"
    return sorted(p for p in root.rglob("*.json") if "inbox" in p.parts) if root.exists() else []


def broken_through_machine_toml(home, write_config):
    """config.toml is not TOML and holds no pool word; the pool is in machine.toml (a layer the old probe never read)."""
    write_config("this is = [not toml\n")
    (home / ".config" / "herdr-kit" / "machine.toml").write_text('[[pool]]\nname = "work"\n')


def broken_through_include(home, write_config):
    write_config('version = 2\ninclude = ["more.toml"]\nthis is = [not toml\n')
    (home / ".config" / "herdr-kit" / "more.toml").write_text('[[pool]]\nname = "work"\n')


@pytest.mark.parametrize("make", [broken_through_machine_toml, broken_through_include])
@pytest.mark.parametrize("session", ["sw", "ghost"])
def test_inbox_send_is_refused_for_an_agent_when_a_pool_hides_in_another_layer_of_a_broken_config(
        home, write_config, mailboxes, make, session):
    make(home, write_config)
    mailboxes(session)
    with pytest.raises(inbox.Refused, match=r"^config unreadable, pool wall cannot be checked \(hk doctor\)$"):
        inbox.send("sp/alice", "x", queue=True)
    assert mail_files(home) == []


@pytest.mark.parametrize("make", [broken_through_machine_toml, broken_through_include])
def test_inbox_read_as_is_refused_for_an_agent_when_a_pool_hides_in_another_layer_of_a_broken_config(
        home, write_config, mailboxes, make, capsys):
    make(home, write_config)
    mailboxes("sw")
    with pytest.raises(inbox.Refused, match="config unreadable"):
        inbox.read("sp/alice")
    assert run(["inbox", "read", "--as", "sp/alice"], capsys)[0] == 3


def test_inbox_send_on_a_broken_config_without_any_pool_is_unchanged_for_an_agent(home, write_config, mailboxes):
    write_config("this is = [not toml\n")
    mailboxes("sw")
    msg, err = inbox.send("sp/alice", "x", queue=True)
    assert err is None and msg["to"] == "sp/alice"


@pytest.fixture
def two_mail(two, mailboxes):
    return mailboxes


@pytest.mark.parametrize("other", ["sp/pia", "nosuch/pia"])
def test_an_agents_inbox_refusal_names_only_its_own_pool_for_another_pool_and_for_no_session(two_mail, home, other):
    two_mail("sw")
    with pytest.raises(inbox.Refused) as e:
        inbox.send(other, "x", queue=True)
    assert str(e.value) == ("hk inbox send: that session is not in pool work (sw); pools are walls, change profile.pool "
                            "in the config to move a profile")
    with pytest.raises(inbox.Refused) as e:
        inbox.read(other)
    assert str(e.value) == ("hk inbox read: that session is not in pool work (sw); pools are walls, change profile.pool "
                            "in the config to move a profile")
    assert mail_files(home) == []


def test_an_unknown_callers_inbox_refusal_is_the_same_for_a_real_and_a_missing_recipient(two_mail):
    two_mail("ghost")
    texts = []
    for other in ("sp/pia", "sw/wanda", "nosuch/pia"):
        with pytest.raises(inbox.Refused) as e:
            inbox.send(other, "x", queue=True)
        texts.append(str(e.value))
    assert len(set(texts)) == 1 and "unknown pool for ghost" in texts[0]
    assert "sp" not in texts[0].replace("session", "") and "nosuch" not in texts[0] and "sw" not in texts[0]


def test_a_person_keeps_the_detailed_inbox_refusal(two, mailboxes):
    with pytest.raises(inbox.Refused) as e:
        inbox.send("sp/alice", "x", as_="sw/alice", queue=True)
    assert "sw is in pool work, sp is in pool private" in str(e.value)


# --- Fix A: hk watch run|status on a config that does not load ---------------------------------------------------------

@pytest.mark.parametrize("argv", [["watch", "status"], ["watch", "run", "w1"]])
def test_watch_on_a_config_that_does_not_load_is_a_config_error_for_a_person_not_a_traceback(broken, argv):
    text = exit_text(argv)
    assert isinstance(text, str) and text.startswith("herdr-kit: config error in ") and "Fix it with: herdr-kit config" in text


@pytest.mark.parametrize("argv", [["watch", "status"], ["watch", "run", "w1"]])
@pytest.mark.parametrize("session", ["sw", "ghost"])
def test_watch_on_a_config_that_does_not_load_is_refused_to_an_agent_with_one_line(broken_pools, monkeypatch, capsys,
                                                                                    argv, session):
    as_agent(monkeypatch, session)
    code, out, err = run(argv, capsys)
    assert code == 3 and out == "" and len(err.strip().splitlines()) == 1
    assert err.startswith(f"hk watch {argv[1]}: the config does not load") and "work" not in err and "toml" not in err


@pytest.mark.parametrize("argv", [["watch", "status"], ["watch", "run", "w1"]])
def test_watch_on_a_lone_default_config_that_does_not_load_gives_an_agent_the_config_error_too(broken, monkeypatch, argv):
    as_agent(monkeypatch, "sw")
    text = exit_text(argv)
    assert isinstance(text, str) and text.startswith("herdr-kit: config error in ")


# --- Fix A: the journal refusals of an agent name its own pool only ---------------------------------------------------

WALL_ADOPT = ("hk pool adopt: no such profile in pool {pool} ({session}); pools are walls, change profile.pool in the config "
              "to move a profile")


@pytest.mark.parametrize("flag", ["--undo", "--resume"])
def test_an_agent_giving_its_own_profile_a_journal_of_another_pools_profile_gets_the_wall_refusal(adopted, monkeypatch,
                                                                                                    capsys, flag):
    journal, data = reopen(adopted)                       # the journal of profile pw, pool work
    before = snapshot(config.state_dir())
    as_agent(monkeypatch, "sp")                           # an agent of pool private, its own profile pp
    code, out, err = run(["pool", "adopt", "pp", flag, str(journal)], capsys)
    assert code == 3 and out == "" and err == WALL_ADOPT.format(pool="private", session="sp") + "\n"
    for foreign in ("pw", "work", str(journal), "journal", "resume", "undo"):
        assert foreign not in err, foreign
    assert snapshot(config.state_dir()) == before


@pytest.mark.parametrize("flag", ["--undo", "--resume"])
def test_an_agent_giving_its_own_profile_a_journal_that_names_another_pool_gets_the_same_refusal(adopted, monkeypatch,
                                                                                                  capsys, flag):
    journal, data = reopen(adopted)
    edit_journal(journal, pool="private")                 # profile pw, but another pool than the agent's
    before = snapshot(config.state_dir())
    as_agent(monkeypatch, "sw")
    code, out, err = run(["pool", "adopt", "pw", flag, str(journal)], capsys)
    assert code == 3 and out == "" and err == WALL_ADOPT.format(pool="work", session="sw") + "\n"
    assert "private" not in err and "'" not in err
    assert snapshot(config.state_dir()) == before


def test_an_agents_own_journal_still_passes_the_wall_and_a_person_keeps_the_detailed_text(adopted, monkeypatch, capsys):
    journal, data = reopen(adopted)
    as_agent(monkeypatch, "sw")
    code, out, err = run(["pool", "adopt", "pw", "--undo", str(journal)], capsys)
    assert code == 0 and "undone" in out
    monkeypatch.delenv("HERDR_ENV")
    monkeypatch.delenv("HERDR_SESSION")
    edit_journal(journal, pool="private")
    err = refused(["pool", "adopt", "pw", "--undo", str(journal)])
    assert "is not used" in err and "'private'" in err and "'work'" in err


# --- Fix A: the config path in the doctor row is hidden only behind a real wall ---------------------------------------

SINGLE_DEFAULT_POOL_GONE = '''
[[pool]]
name = "default"
[[session]]
name = "sw"
projects = ["projw"]
[[project]]
name = "projw"
path = "{home}/nowhere"
'''


def test_doctor_keeps_the_config_path_for_an_agent_of_a_single_default_pool_config_that_mentions_pool(
        home, write_config, monkeypatch, capsys):
    write_config(SINGLE_DEFAULT_POOL_GONE.format(home=home))
    path, err = first_error(home)
    as_agent(monkeypatch, "sw")
    code, out, _ = run(["doctor", "--json"], capsys)
    assert {r["id"]: r["what"] for r in json.loads(out)["checks"]}["config"] == f"config {path}"
    code, out, _ = run(["doctor"], capsys)
    assert code == 1 and f"config {path}" in out and err.splitlines()[0] in out
    assert "the details are not shown" not in out


def test_doctor_still_hides_the_config_path_when_the_pools_are_walled(home, write_config, monkeypatch, capsys):
    write_config(TWO_POOLS.format(home=home) + '[[project]]\nname = "projx"\npath = "{home}/nowhere"\n'.format(home=home))
    path, err = first_error(home)
    as_agent(monkeypatch, "sw")
    code, out, _ = run(["doctor", "--json"], capsys)
    assert {r["id"]: r["what"] for r in json.loads(out)["checks"]}["config"] == "config"
    assert str(path) not in out and "projx" not in out


# --- Fix A: malformed compact log lines do not crash the readers ------------------------------------------------------

MALFORMED = [
    {"at": "SOON", "action": ["verified"], "reason": "action is a list"},
    {"at": "SOON", "action": {"x": 1}, "reason": "action is an object"},
    {"at": "SOON", "action": "verified", "session": "sw", "agent": "Wanda", "pool": 5, "reason": "pool is a number"},
    {"at": "SOON", "action": "alarm", "session": ["sw"], "agent": "Wanda", "reason": "session is a list"},
    {"at": "SOON", "action": "halted", "pool": {"a": 1}, "reason": "pool is an object"},
]


def log_malformed(*extra):
    for e in MALFORMED:
        compact.log({**e, "at": now()})
    for raw in ("[1, 2]", '"text"', "7"):                                  # JSON, but not an object
        with open(compact.log_path(), "a") as fh:
            fh.write(raw + "\n")


@pytest.mark.parametrize("session", [None, "sw", "ghost"])
def test_the_compact_log_survives_lines_with_the_wrong_types(logged, monkeypatch, capsys, session):
    log_malformed()
    if session:
        as_agent(monkeypatch, session)
    code, out, err = run(["compact", "log", "-n", "50"], capsys)
    assert "Traceback" not in out + err
    if session == "ghost":
        assert code == 3
        return
    assert code == 0
    if session == "sw":
        assert "pool is a number" not in out and "action is a list" not in out         # no pool known: not an agent's
        assert "Wanda" in out and "Pia" not in out
    else:
        assert "pool is a number" in out and "action is a list" in out and out.index("[no pool]") < out.index("pool is a number")


@pytest.mark.parametrize("session", [None, "sw"])
def test_the_compact_report_survives_lines_with_the_wrong_types(logged, monkeypatch, capsys, session):
    log_malformed()
    if session:
        as_agent(monkeypatch, session)
    for argv in (["compact", "report"], ["compact", "report", "--json"]):
        code, out, err = run(argv, capsys)
        assert code == 0 and "Traceback" not in out + err


def test_a_logged_pool_that_is_not_a_name_counts_as_no_pool(two):
    from herdr_kit import pools
    cfg = config.load(check_paths=False)
    for bad in (5, ["work"], {"a": 1}, True, 1.5):
        assert pools.logged_pool(cfg, {"pool": bad, "session": "sw"}) is None
    assert pools.logged_pool(cfg, {"session": ["sw"]}) is None
    assert pools.logged_pool(cfg, {"pool": "work"}) == "work" and pools.logged_pool(cfg, {"session": "sp"}) == "private"
    assert compact.daemon_line({"action": ["halted"]}) is False and compact.daemon_line({"action": "halted"}) is True


# --- Fix B: adopt safety (undo of a half-done move, links above the root, normalised roots, the daemon probe) -----------

def crash_on_unlink_of(monkeypatch, name):
    """The first `os.unlink` of a file called `name` raises as a crash would (not an OSError, which move_file survives):
    the file is then one inode with two names."""
    real, hit = os.unlink, []

    def unlink(path, *a, **kw):
        if Path(path).name == name and not hit:
            hit.append(path)
            raise RuntimeError("simulated crash between link and unlink")
        return real(path, *a, **kw)
    monkeypatch.setattr(os, "unlink", unlink)
    return hit


def test_undo_of_a_move_that_died_between_link_and_unlink_removes_the_second_name(two, monkeypatch):
    old = seed_adopt(two)
    cfg = config.load(check_paths=False)
    with monkeypatch.context() as crash:
        hit = crash_on_unlink_of(crash, "pending-sw.json")
        with pytest.raises(RuntimeError):
            pooladopt.adopt(cfg, "pw", apply=True)
    assert hit
    (journal,) = state("adopt").glob("pw-*.json")
    dst = state("pools", "work", "handoff", "pending-sw.json")
    assert os.path.samestat(os.lstat(old["pending"]), os.lstat(dst))               # one inode, two names
    assert json.loads(journal.read_text())["state"] == "moving"
    pooladopt.undo(journal)
    assert not dst.exists() and old["pending"].read_text() == '{"to": "sw"}'
    assert old["pending"].stat().st_nlink == 1
    assert all(p.exists() for p in old.values()) and json.loads(journal.read_text())["state"] == "undone"
    assert [m.src for m in pooladopt.plan(cfg, "pw")].count(old["pending"]) == 1   # not Identical: it moves again


def test_resume_of_a_move_that_died_between_link_and_unlink_still_finishes(two, monkeypatch):
    old = seed_adopt(two)
    cfg = config.load(check_paths=False)
    with monkeypatch.context() as crash:
        crash_on_unlink_of(crash, "pending-sw.json")
        with pytest.raises(RuntimeError):
            pooladopt.adopt(cfg, "pw", apply=True)
    (journal,) = state("adopt").glob("pw-*.json")
    pooladopt.resume(journal)
    assert not old["pending"].exists() and state("pools", "work", "handoff", "pending-sw.json").exists()
    assert json.loads(journal.read_text())["state"] == "done"


def stranger_at_dst(src, dst):
    src.unlink()
    put(dst, "other bytes")


def stranger_beside_src(src, dst):
    put(dst, "other bytes")


def nothing_at_all(src, dst):
    src.unlink()


def stranger_as_src(src, dst):
    src.write_text("other bytes")


@pytest.mark.parametrize("break_it, said", [(stranger_at_dst, "holds other bytes than the journal recorded"),
                                            (stranger_beside_src, "exists with other content"),
                                            (nothing_at_all, "neither"),
                                            (stranger_as_src, "holds other bytes than the journal recorded")])
def test_every_cannot_resume_refusal_names_the_exact_commands(adopted, break_it, said):
    journal, data = reopen(adopted)
    first = Path(data["moves"][0]["src"]), Path(data["moves"][0]["dst"])
    break_it(*first)
    with pytest.raises(pooladopt.AdoptError) as e:
        pooladopt.resume(journal)
    msg = str(e.value)
    assert "cannot resume" in msg and said in msg
    assert f"`hk pool adopt pw --resume {journal}` or `hk pool adopt pw --undo {journal}`" in msg


def test_a_link_above_the_root_of_the_pool_tree_is_refused_for_the_target(adopted):
    """`state/pools/work` itself is a link out of the state dir: the walk from the matching root down misses it."""
    home = Path(os.environ["HOME"])
    journal, data = reopen(adopted)
    shutil.rmtree(state("pools", "work"))
    (home / "elsewhere" / "work").mkdir(parents=True)
    state("pools", "work").symlink_to(home / "elsewhere" / "work")
    before = snapshot(home)
    for call in (pooladopt.undo, pooladopt.resume):
        with pytest.raises(pooladopt.AdoptError) as e:
            call(journal)
        assert "is a link" in str(e.value) and str(state("pools", "work")) in str(e.value)
    assert snapshot(home) == before and not any((home / "elsewhere" / "work").iterdir())


def test_the_inbox_override_outside_the_state_dir_is_still_validated_from_its_root(two, monkeypatch):
    """The documented exception: above an override root the folders are the host's own (they may be links)."""
    real = two / "realdisk"
    real.mkdir()
    (two / "disk").symlink_to(real)
    monkeypatch.setenv("HERDR_KIT_INBOX_DIR", str(two / "disk" / "mail"))
    put(real / "mail" / "sw" / "wanda" / "1.json", "{}")
    cfg = config.load(check_paths=False)
    got = pooladopt.adopt(cfg, "pw", apply=True)
    assert len(pooladopt.undo(got.journal)) == len(got) == 1


OVERRIDES = ["{home}/x/../inbox2", "rel/mail", "./rel//mail/../mail"]


@pytest.mark.parametrize("override", OVERRIDES)
def test_a_non_normalised_or_relative_inbox_override_adopts_and_undoes(two, monkeypatch, override):
    (two / "x").mkdir()
    monkeypatch.chdir(two)
    monkeypatch.setenv("HERDR_KIT_INBOX_DIR", override.format(home=two))
    base = Path(os.path.abspath(override.format(home=two)))
    put(base / "sw" / "wanda" / "1.json", '{"body": "x"}')
    cfg = config.load(check_paths=False)
    got = pooladopt.adopt(cfg, "pw", apply=True)
    (move,) = got
    assert os.path.isabs(move.src) and os.path.isabs(move.dst) and ".." not in str(move.src) + str(move.dst)
    data = json.loads(got.journal.read_text())
    assert all(rec["src"] == os.path.normpath(rec["src"]) and rec["dst"] == os.path.normpath(rec["dst"])
               for rec in data["moves"])
    assert not move.src.exists() and move.dst.read_text() == '{"body": "x"}'
    assert pooladopt.undo(got.journal) == [pooladopt.Move(move.dst, move.src)]
    assert move.src.read_text() == '{"body": "x"}' and json.loads(got.journal.read_text())["state"] == "undone"


@pytest.mark.parametrize("override", OVERRIDES[:2])
def test_resume_works_with_a_non_normalised_or_relative_inbox_override(two, monkeypatch, override):
    (two / "x").mkdir()
    monkeypatch.chdir(two)
    monkeypatch.setenv("HERDR_KIT_INBOX_DIR", override.format(home=two))
    put(Path(os.path.abspath(override.format(home=two))) / "sw" / "wanda" / "1.json", "{}")
    cfg = config.load(check_paths=False)
    got = pooladopt.adopt(cfg, "pw", apply=True)
    pooladopt.undo(got.journal)
    data = json.loads(got.journal.read_text())
    for rec in data["moves"]:
        rec["done"] = False
    edit_journal(got.journal, state="moving", moves=data["moves"])
    assert [m.src for m in pooladopt.resume(got.journal)] == [m.src for m in got]
    assert json.loads(got.journal.read_text())["state"] == "done"


def daemon_lock_is_taken():
    """True when a second `LOCK_EX | LOCK_NB` on daemon.lock (what a starting daemon does) is refused."""
    import fcntl
    fd = os.open(compact.root() / "daemon.lock", os.O_RDWR)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        return True
    finally:
        os.close(fd)
    return False


def test_a_daemon_that_starts_during_the_moves_cannot_take_its_lock(two):
    (compact.root() / "daemon.lock").write_text("")                # a daemon ran here once and is stopped now
    assert not daemon_lock_is_taken()
    with pooladopt.exclusive():
        assert daemon_lock_is_taken()                              # launchd restarts the daemon: it fails and is retried
    assert not daemon_lock_is_taken()                              # let go on the way out


def test_the_daemon_share_is_let_go_when_the_block_fails_or_a_second_run_is_refused(two):
    (compact.root() / "daemon.lock").write_text("")
    with pytest.raises(RuntimeError):
        with pooladopt.exclusive():
            raise RuntimeError("boom")
    assert not daemon_lock_is_taken()
    fd, _ = hold_lock()                                            # a second adopt: refused after the probe took its share
    try:
        with pytest.raises(pooladopt.AdoptError):
            with pooladopt.exclusive():
                pass
    finally:
        os.close(fd)
    assert not daemon_lock_is_taken()
