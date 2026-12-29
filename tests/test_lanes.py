# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""[lanes]: heavy lanes go to Darwin background while the heavy-lane lock is held (the lane governor)."""
import json

from herdr_kit import lanes

ME = 501


def ps(*rows, etime="01:00"):
    """rows: (pid, ppid, pgid, uid, pri, command[, etime]) -> `ps -axo pid=,ppid=,pgid=,uid=,pri=,etime=,command=`."""
    out = []
    for row in rows:
        pid, ppid, pgid, uid, pri, cmd = row[:6]
        out.append(f"{pid:>6} {ppid:>6} {pgid:>6} {uid:>4} {pri:>3} {row[6] if len(row) > 6 else etime:>11} {cmd}\n")
    return "".join(out)


def test_parse_ps_skips_bad_lines():
    procs = lanes.parse_ps("  10 1 10 501 31 01:00 /bin/zsh -l\nxx\n 11 10 10 501 4 1-02:03:04 node vitest run a b\n", now=100000)
    assert set(procs) == {10, 11}
    assert procs[11].command == "node vitest run a b"
    assert procs[11].pri == 4
    assert procs[11].start == 100000 - (86400 + 2 * 3600 + 3 * 60 + 4) and procs[10].start == 100000 - 60


def test_lane_tree_includes_descendants_and_only_uid():
    procs = lanes.parse_ps(ps((20, 1, 20, ME, 31, "pnpm vitest run"), (21, 20, 20, ME, 31, "node worker"),
                              (22, 21, 20, ME, 31, "node child"), (30, 1, 30, 0, 31, "vitest run")))
    assert lanes.lane_pids(procs, lanes.DEFAULT_PATTERNS, ME) == {20: "vitest", 21: "vitest", 22: "vitest"}


def test_no_owner_releases_our_bg_lanes_only():
    procs = lanes.parse_ps(ps((20, 1, 20, ME, 4, "node vitest"), (21, 1, 21, ME, 31, "pytest -q"),
                              (40, 1, 40, ME, 4, "/usr/libexec/mds_stores")), now=1000)
    assert lanes.plan(procs, lanes.DEFAULT_PATTERNS, [], ME, ours={20: 940, 40: 940}) == \
        [("release", 20, "vitest"), ("release", 40, "left its lane")]
    assert lanes.plan(procs, lanes.DEFAULT_PATTERNS, [], ME) == []


def test_owner_backgrounds_others_and_releases_protected():
    procs = lanes.parse_ps(ps((50, 1, 50, ME, 4, "node heavy-lane-lock.mjs -- mise run ci:local"),
                              (51, 50, 51, ME, 31, "mise run ci:local"),
                              (52, 1, 51, ME, 4, "node orphan"),
                              (20, 1, 20, ME, 31, "node vitest"),
                              (23, 1, 23, ME, 4, "pytest -q")), now=1000)
    owner = {"pid": 50, "childPid": 51, "pgid": 51}
    got = lanes.plan(procs, lanes.DEFAULT_PATTERNS, [owner], ME, ours={50: 940, 52: 940})
    assert {(a, pid) for a, pid, _ in got} == {("background", 20), ("release", 50), ("release", 52)}
    assert dict((pid, pat) for _, pid, pat in got)[52] == "protected"


def test_owner_dead_or_unreadable_protects_nothing(tmp_path):
    assert lanes.read_owner(str(tmp_path / "missing.json")) is None
    bad = tmp_path / "bad.json"
    bad.write_text("{bad")
    assert lanes.read_owner(str(bad)) is None
    good = tmp_path / "owner.json"
    good.write_text(json.dumps({"pid": 50, "childPid": None, "pgid": None}))
    assert lanes.read_owner(str(good)) == {"pid": 50, "childPid": None, "pgid": None}
    procs = lanes.parse_ps(ps((50, 1, 50, ME, 31, "node heavy-lane-lock.mjs"), (60, 50, 50, ME, 31, "sh"),
                              (70, 1, 50, ME, 31, "other in pgid 50")))
    assert lanes.protected_pids(procs, [{"pid": 99, "childPid": 98, "pgid": 50}]) == set()
    assert lanes.protected_pids(procs, [{"pid": 50, "childPid": None, "pgid": None}]) == {50, 60}


def test_lanes_config_defaults_values_and_errors():
    import os

    from herdr_kit import config
    lock_dir = str(config.state_dir() / "lanes")
    assert config.load_lanes({}, []) == config.lanes_defaults() == {
        "enabled": False, "dry_run": True, "patterns": list(lanes.DEFAULT_PATTERNS),
        "protect": [f"{lock_dir}/heavy-lane.lock/owner.json"], "lock_dir": lock_dir, "held_env": [], "owner_env": [],
        "priority_prefixes": ["promote:"], "priority_yield_max_min": 45, "light_slots": 2, "light_held_env": [],
        "heavy_patterns": [], "gates": [],
        "headroom": {"swap_pct": 90, "free_pct": 20, "override_env": [], "reason_env": [], "on_block": "refuse"},
        "pressure": {"free_pct": 10, "disk_pct": 3, "disk_min_gib": 16, "volume": "", "override_env": [],
                     "reason_env": [], "on_block": "refuse"}}
    errors = []
    got = config.load_lanes({"lanes": {"enabled": True, "dry_run": False, "patterns": ["x"], "protect": ["~/a"]}},
                            errors)
    assert not errors
    assert got == {"enabled": True, "dry_run": False, "patterns": ["x"], "protect": [os.path.expanduser("~/a")],
                   "lock_dir": lock_dir, "held_env": [], "owner_env": [], "priority_prefixes": ["promote:"],
                   "priority_yield_max_min": 45, "light_slots": 2, "light_held_env": [],
                   **{k: config.lanes_defaults()[k] for k in ("heavy_patterns", "gates", "headroom", "pressure")}}
    for raw, want in (({"patterns": "x"}, "lanes.patterns: use a list of regular expressions"),
                      ({"patterns": ["("]}, "lanes.patterns: not a regular expression: ("),
                      ({"protect": "x"}, "lanes.protect: use a list of paths to owner.json files"),
                      ({"enabled": "yes"}, "lanes.enabled: use true or false"),
                      ({"dry_run": 1}, "lanes.dry_run: use true or false"),
                      ({"foo": 1}, "[lanes]: unknown key(s) foo")):
        errors = []
        config.load_lanes({"lanes": raw}, errors)
        assert errors == [want], raw


class Prio:
    """A stand-in for os.setpriority: records calls; pids in `gone` / `foreign` raise like the real call."""

    def __init__(self, gone=(), foreign=()):
        self.calls, self.gone, self.foreign = [], set(gone), set(foreign)

    def __call__(self, which, pid, prio):
        if pid in self.gone:
            raise ProcessLookupError(pid)
        if pid in self.foreign:
            raise PermissionError(pid)
        self.calls.append((which, pid, prio))


def lanes_cfg(tmp_path, **kw):
    owner = tmp_path / "owner.json"
    owner.write_text(json.dumps({"pid": 50, "childPid": 51, "pgid": 51}))
    st = {"enabled": True, "dry_run": False, "patterns": list(lanes.DEFAULT_PATTERNS), "protect": [str(owner)],
          "lock_dir": str(tmp_path / "lanes"), "light_slots": 2}
    st.update(kw)
    return type("Cfg", (), {"lanes": st})()


def light_slot(tmp_path, slot, **owner):
    held = tmp_path / "lanes" / "heavy-lane.light" / f"slot-{slot}"
    held.mkdir(parents=True)
    (held / "owner.json").write_text(json.dumps(owner))


LIGHT = ((60, 1, 60, ME, 31, "python3 herdr-kit lanes run --lane light -- pytest -q"), (61, 60, 61, ME, 4, "pytest -q"),
         (20, 1, 20, ME, 31, "node vitest"))
HEAVY = ((50, 1, 50, ME, 31, "node heavy-lane-lock.mjs"), (51, 50, 51, ME, 31, "mise run ci:local"))


def test_a_light_slot_holder_keeps_normal_priority_while_the_heavy_lock_is_held(tmp_path):
    light_slot(tmp_path, 1, pid=60, childPid=61, pgid=61)
    state = tmp_path / "lanes.json"
    state.write_text(json.dumps({"was_enabled": True, "ours": [[61, 940]]}))     # backgrounded before it took the slot
    prio = Prio()
    lanes.tick(lanes_cfg(tmp_path), run_ps=lambda: ps(*HEAVY, *LIGHT), setprio=prio, log=lambda e: None,
               state_path=state, uid=ME, now=1000, clock=lambda: 1000)
    assert prio.calls == [(4, 20, 0x1000), (4, 61, 0)]
    out = lanes.status(lanes_cfg(tmp_path), run_ps=lambda: ps(*HEAVY, *LIGHT), uid=ME, state_path=state,
                       clock=lambda: 1000)
    assert any(line.split()[:3] == ["60", "31", "protected"] for line in out.splitlines())


def test_a_light_slot_holder_alone_backgrounds_nobody(tmp_path):
    light_slot(tmp_path, 0, pid=60, childPid=61, pgid=61)
    prio = Prio()
    cfg = lanes_cfg(tmp_path, protect=[str(tmp_path / "no-heavy-holder.json")])
    lanes.tick(cfg, run_ps=lambda: ps(*LIGHT), setprio=prio, log=lambda e: None, state_path=tmp_path / "lanes.json",
               uid=ME)
    assert prio.calls == []
    out = lanes.status(cfg, run_ps=lambda: ps(*LIGHT), uid=ME, state_path=tmp_path / "lanes.json")
    assert "protected" not in out


HELD = ps((50, 1, 50, ME, 4, "node heavy-lane-lock.mjs -- mise run ci:local"), (51, 50, 51, ME, 31, "mise run ci:local"),
          (20, 1, 20, ME, 31, "node vitest"))


def test_apply_skips_vanished_and_foreign():
    prio = Prio(gone={1}, foreign={2})
    done = lanes.apply([("background", 1, "a"), ("background", 2, "b"), ("release", 3, "c")], setprio=prio)
    assert done == [("release", 3, "c")]
    assert prio.calls == [(4, 3, 0)]


def test_tick_dry_run_changes_nothing(tmp_path):
    prio, logged = Prio(), []
    lanes.tick(lanes_cfg(tmp_path, dry_run=True), run_ps=lambda: HELD, setprio=prio, log=logged.append,
               state_path=tmp_path / "lanes.json", uid=ME)
    assert prio.calls == []
    assert [(e["action"], e["pid"], e["dry_run"]) for e in logged] == [("lane_background", 20, True)]


def test_tick_enabled_applies(tmp_path):
    prio, logged = Prio(), []
    lanes.tick(lanes_cfg(tmp_path), run_ps=lambda: HELD, setprio=prio, log=logged.append,
               state_path=tmp_path / "lanes.json", uid=ME)
    assert prio.calls == [(4, 20, 0x1000)]
    assert [e["action"] for e in logged] == ["lane_background"]


def test_tick_disable_releases_once(tmp_path):
    state = tmp_path / "lanes.json"
    state.write_text(json.dumps({"was_enabled": True, "ours": [[20, 940]]}))
    calls, prio = [], Prio()

    def run_ps():
        calls.append(1)
        return ps((50, 1, 50, ME, 31, "node heavy-lane-lock.mjs"), (20, 1, 20, ME, 4, "node vitest"))
    cfg = lanes_cfg(tmp_path, enabled=False)
    lanes.tick(cfg, run_ps=run_ps, setprio=prio, log=lambda e: None, state_path=state, uid=ME, now=1000, clock=lambda: 1000)
    assert prio.calls == [(4, 20, 0)]
    lanes.tick(cfg, run_ps=run_ps, setprio=prio, log=lambda e: None, state_path=state, uid=ME, now=1000, clock=lambda: 1000)
    assert len(calls) == 1


def test_tick_never_raises(tmp_path):
    logged = []

    def boom():
        raise OSError("ps failed")
    assert lanes.tick(lanes_cfg(tmp_path), run_ps=boom, setprio=Prio(), log=logged.append,
                      state_path=tmp_path / "lanes.json", uid=ME) == []
    assert logged[0]["action"] == "lane_error" and "ps failed" in logged[0]["error"]


def test_status_lists_lanes_and_the_next_tick(tmp_path):
    out = lanes.status(lanes_cfg(tmp_path), run_ps=lambda: HELD, uid=ME, state_path=tmp_path / "lanes.json")
    lines = out.splitlines()
    assert any(line.split()[:3] == ["50", "4", "protected"] for line in lines)
    assert any(line.split()[:3] == ["20", "31", "normal"] for line in lines)
    assert lines[-1] == "next tick: 1 background, 0 release"
    assert lanes.status(lanes_cfg(tmp_path, enabled=False), run_ps=lambda: HELD, uid=ME).splitlines()[-1] == \
        "next tick: off"


def test_release_all_clears_every_lane_in_background(tmp_path):
    prio = Prio()
    text = ps((20, 1, 20, ME, 4, "node vitest"), (21, 20, 20, ME, 4, "node worker"), (40, 1, 40, ME, 4, "mds"))
    assert lanes.release_all(lanes_cfg(tmp_path), run_ps=lambda: text, setprio=prio, uid=ME) == 2
    assert prio.calls == [(4, 20, 0), (4, 21, 0)]


def test_cli_lanes_status_and_release(write_config, monkeypatch, capsys):
    from herdr_kit import cli
    write_config("[lanes]\nenabled = true\n")
    monkeypatch.setattr(lanes, "run_ps", lambda: ps((20, 1, 20, lanes.os.getuid(), 4, "node vitest")))
    prio = Prio()
    monkeypatch.setattr(lanes.os, "setpriority", prio)
    cli.main(["lanes", "status"])
    lines = capsys.readouterr().out.splitlines()
    assert "next tick: 0 background, 0 release (dry run)" in lines
    assert lines[-1] == "exclusive: free; light: 0/2"          # then the lock's own part (lane_lock.status_lines)
    cli.main(["lanes", "release"])
    assert capsys.readouterr().out.strip() == "released 1 lane process(es) from background"
    assert prio.calls == [(4, 20, 0)]



def test_agent_command_lines_are_never_lane_roots():
    """A shell, claude, git, gh or an editor mentioning a pattern is not a heavy lane; the command it runs can be."""
    procs = lanes.parse_ps(ps((10, 1, 10, ME, 31, 'claude -p "fix the pytest failure"'),
                              (11, 1, 11, ME, 31, "/bin/zsh -c source snap.sh && eval 'git commit -m \"fix pytest\"'"),
                              (12, 11, 11, ME, 31, 'git commit -m "fix pytest"'),
                              (13, 1, 13, ME, 31, "gh pr create --body vitest"),
                              (14, 1, 14, ME, 31, "nvim pytest.ini"),
                              (15, 1, 15, ME, 31, "-zsh vitest"),
                              (20, 1, 20, ME, 31, "/bin/zsh -c pnpm vitest run"),
                              (21, 20, 20, ME, 31, "node /opt/pnpm/bin/pnpm vitest run"),
                              (22, 21, 20, ME, 31, "node worker.js"),
                              (23, 21, 20, ME, 31, "/usr/local/bin/claude --print x")))
    assert lanes.lane_pids(procs, lanes.DEFAULT_PATTERNS, ME) == {21: "vitest", 22: "vitest"}


def test_owner_values_are_validated():
    procs = lanes.parse_ps(ps((1, 0, 1, ME, 31, "launchd"), (50, 1, 50, ME, 31, "node lock"), (51, 50, 51, ME, 31, "sh")))
    for owner in ({"pid": True}, {"pid": 1}, {"pid": "50"}, {"pid": 50.0}):
        assert lanes.protected_pids(procs, [owner]) == set(), owner
    assert lanes.protected_pids(procs, [{"pid": 50, "childPid": [1], "pgid": {}}]) == {50, 51}
    assert lanes.protected_pids(procs, [{"pid": 50, "childPid": 1, "pgid": 1}]) == {50, 51}


def test_a_reused_pid_is_not_the_holder():
    """owner.json `since` before the process with that pid started: the holder is gone and the pid was reused."""
    procs = lanes.parse_ps(ps((50, 1, 50, ME, 31, "node unrelated", "00:30")), now=lanes._parse_since("2026-10-29T08:00:00Z") + 3600)
    assert lanes.protected_pids(procs, [{"pid": 50, "since": "2026-10-29T08:00:00.000Z"}]) == set()
    old = lanes.parse_ps(ps((50, 1, 50, ME, 31, "node lock", "02:00:00")), now=lanes._parse_since("2026-10-29T08:00:00Z") + 3600)
    assert lanes.protected_pids(old, [{"pid": 50, "since": "2026-10-29T08:00:00.000Z"}]) == {50}


def test_held_lock_releases_holder_descendants_and_leaves_non_lanes_alone():
    procs = lanes.parse_ps(ps((50, 1, 50, ME, 31, "node lock"), (51, 50, 51, ME, 31, "mise run ci:local"),
                              (55, 51, 51, ME, 4, "node vitest worker"), (40, 1, 40, ME, 4, "mds_stores")), now=1000)
    assert lanes.plan(procs, lanes.DEFAULT_PATTERNS, [{"pid": 50, "childPid": 51, "pgid": 51}], ME, ours={55: 940}) == \
        [("release", 55, "mise run (ci|test)")]


def test_disable_release_survives_a_failed_ps(tmp_path):
    state = tmp_path / "lanes.json"
    state.write_text(json.dumps({"was_enabled": True, "ours": [[20, 940]]}))
    prio, n = Prio(), []

    def run_ps():
        n.append(1)
        if len(n) == 1:
            raise OSError("ps timed out")
        return ps((20, 1, 20, ME, 4, "node vitest"))
    cfg = lanes_cfg(tmp_path, enabled=False)
    lanes.tick(cfg, run_ps=run_ps, setprio=prio, log=lambda e: None, state_path=state, uid=ME, now=1000, clock=lambda: 1000)
    lanes.tick(cfg, run_ps=run_ps, setprio=prio, log=lambda e: None, state_path=state, uid=ME, now=1000, clock=lambda: 1000)
    assert prio.calls == [(4, 20, 0)]


def test_the_log_says_each_change_once(tmp_path):
    logged = []
    for _ in range(3):
        lanes.tick(lanes_cfg(tmp_path, dry_run=True), run_ps=lambda: HELD, setprio=Prio(), log=logged.append,
                   state_path=tmp_path / "lanes.json", uid=ME)
    assert len(logged) == 1


def test_a_backgrounded_process_that_left_its_lane_is_released(tmp_path):
    state, prio = tmp_path / "lanes.json", Prio()
    lanes.tick(lanes_cfg(tmp_path), run_ps=lambda: HELD, setprio=prio, log=lambda e: None, state_path=state, uid=ME,
               clock=lambda: 1000)
    assert (4, 20, 0x1000) in prio.calls
    gone = ps((20, 1, 20, ME, 4, "esbuild --service"))      # its vitest parent exited; no pattern matches any more
    (tmp_path / "owner.json").unlink()
    lanes.tick(lanes_cfg(tmp_path), run_ps=lambda: gone, setprio=prio, log=lambda e: None, state_path=state, uid=ME,
               clock=lambda: 1000)
    assert prio.calls[-1] == (4, 20, 0)
    lanes.tick(lanes_cfg(tmp_path), run_ps=lambda: HELD, setprio=prio, log=lambda e: None, state_path=state, uid=ME,
               clock=lambda: 1000)
    prio2 = Prio()
    assert lanes.release_all(lanes_cfg(tmp_path), run_ps=lambda: gone, setprio=prio2, uid=ME, state_path=state,
                             clock=lambda: 1000) == 1


def test_a_vanished_lane_at_tick_time_is_skipped(tmp_path):
    logged = []
    state = tmp_path / "lanes.json"
    done = lanes.tick(lanes_cfg(tmp_path), run_ps=lambda: HELD, setprio=Prio(gone={20}), log=logged.append,
                      state_path=state, uid=ME)
    assert done == [] and logged == [] and json.loads(state.read_text())["ours"] == []


def test_run_ps_reads_bin_ps_and_survives_bad_bytes(monkeypatch):
    seen = {}

    def fake(argv, **kw):
        seen.update(kw, argv=argv)
        return type("R", (), {"stdout": ""})()
    monkeypatch.setattr(lanes.subprocess, "run", fake)
    lanes.run_ps()
    assert seen["argv"][0] == "/bin/ps" and seen["errors"] == "replace"


def test_without_a_lock_only_our_own_background_is_released():
    """A lane started in background on purpose (taskpolicy -b, launchd Background) keeps it; what the governor
    backgrounded, and the children that inherited it, are released."""
    procs = lanes.parse_ps(ps((20, 1, 20, ME, 4, "node vitest"), (21, 20, 20, ME, 4, "node worker"),
                              (22, 1, 22, ME, 4, "taskpolicy -b pytest -q")), now=1000)
    assert lanes.plan(procs, lanes.DEFAULT_PATTERNS, [], ME, ours={20: 940}) == \
        [("release", 20, "vitest"), ("release", 21, "vitest")]


def test_a_reused_pid_in_ours_is_not_released():
    procs = lanes.parse_ps(ps((20, 1, 20, ME, 4, "node vitest", "00:10")), now=1000)
    assert lanes.plan(procs, lanes.DEFAULT_PATTERNS, [], ME, ours={20: 500}) == []


def test_held_lock_releases_only_our_background_in_the_holder_tree():
    procs = lanes.parse_ps(ps((50, 1, 50, ME, 4, "node lock"), (51, 50, 51, ME, 31, "mise run ci:local"),
                              (55, 51, 51, ME, 4, "node vitest worker")), now=1000)
    assert lanes.plan(procs, lanes.DEFAULT_PATTERNS, [{"pid": 50, "childPid": 51, "pgid": 51}], ME,
                      ours={55: 940}) == [("release", 55, "mise run (ci|test)")]


def test_state_keeps_the_start_of_each_pid(tmp_path):
    state = tmp_path / "lanes.json"
    lanes.tick(lanes_cfg(tmp_path), run_ps=lambda: HELD, setprio=Prio(), log=lambda e: None, state_path=state, uid=ME,
               now=1000, clock=lambda: 1000)
    assert json.loads(state.read_text())["ours"] == [[20, 940]]
    state.write_text(json.dumps({"was_enabled": True, "ours": [20, [21, 5.5], [True, 1], ["x", 2]]}))
    assert lanes.load_state(state)["ours"] == {21: 5.5}


def test_start_is_read_after_ps_not_from_the_tick_clock(tmp_path):
    """The daemon's `now` is read before other work; a slow `ps` must not move a start out of the slack."""
    state, clock = tmp_path / "lanes.json", [1000]

    def slow_ps():
        clock[0] += 30
        return HELD
    lanes.tick(lanes_cfg(tmp_path), run_ps=slow_ps, setprio=Prio(), log=lambda e: None, state_path=state, uid=ME,
               now=1000, clock=lambda: clock[0])
    assert json.loads(state.read_text())["ours"] == [[20, 970]]


def test_start_slack_is_ten_seconds():
    procs = lanes.parse_ps(ps((20, 1, 20, ME, 4, "node vitest")), now=1000)
    assert lanes.plan(procs, lanes.DEFAULT_PATTERNS, [], ME, ours={20: 950}) == [("release", 20, "vitest")]
    assert lanes.plan(procs, lanes.DEFAULT_PATTERNS, [], ME, ours={20: 929}) == []


def test_a_start_mismatch_keeps_the_entry_but_never_releases_it(tmp_path):
    state, prio = tmp_path / "lanes.json", Prio()
    state.write_text(json.dumps({"was_enabled": True, "ours": [[20, 100]]}))
    text = ps((20, 1, 20, ME, 4, "node vitest"))
    lanes.tick(lanes_cfg(tmp_path), run_ps=lambda: text, setprio=prio, log=lambda e: None, state_path=state, uid=ME,
               now=1000, clock=lambda: 1000)
    assert prio.calls == [] and json.loads(state.read_text())["ours"] == [[20, 100]]
    lanes.tick(lanes_cfg(tmp_path), run_ps=lambda: "", setprio=prio, log=lambda e: None, state_path=state, uid=ME,
               now=1000, clock=lambda: 1000)
    assert json.loads(state.read_text())["ours"] == []


def test_an_inherited_child_is_recorded_and_released_after_its_parent_exits(tmp_path):
    state, prio = tmp_path / "lanes.json", Prio()
    state.write_text(json.dumps({"was_enabled": True, "ours": [[20, 940]]}))
    both = ps((50, 1, 50, ME, 31, "node heavy-lane-lock.mjs"), (51, 50, 51, ME, 31, "mise run ci:local"),
              (20, 1, 20, ME, 4, "node vitest"), (21, 20, 20, ME, 4, "node worker", "00:30"))
    lanes.tick(lanes_cfg(tmp_path), run_ps=lambda: both, setprio=prio, log=lambda e: None, state_path=state, uid=ME,
               now=1000, clock=lambda: 1000)
    assert json.loads(state.read_text())["ours"] == [[20, 940], [21, 970]]
    orphan = ps((21, 1, 20, ME, 4, "node worker", "00:30"))
    (tmp_path / "owner.json").unlink()
    lanes.tick(lanes_cfg(tmp_path), run_ps=lambda: orphan, setprio=prio, log=lambda e: None, state_path=state,
               uid=ME, now=1000, clock=lambda: 1000)
    assert prio.calls == [(4, 21, 0)] and json.loads(state.read_text())["ours"] == []


def test_dry_run_records_nothing_as_ours(tmp_path):
    state = tmp_path / "lanes.json"
    lanes.tick(lanes_cfg(tmp_path, dry_run=True), run_ps=lambda: HELD, setprio=Prio(), log=lambda e: None,
               state_path=state, uid=ME, now=1000, clock=lambda: 1000)
    assert json.loads(state.read_text())["ours"] == []


def test_a_v0_41_0_state_is_rewritten_and_its_pids_left_alone(tmp_path):
    state, prio = tmp_path / "lanes.json", Prio()
    state.write_text(json.dumps({"was_enabled": True, "ours": [20], "said": []}))
    lanes.tick(lanes_cfg(tmp_path, enabled=False), run_ps=lambda: ps((20, 1, 20, ME, 4, "node vitest")), setprio=prio,
               log=lambda e: None, state_path=state, uid=ME, now=1000, clock=lambda: 1000)
    assert prio.calls == [] and json.loads(state.read_text()) == {"was_enabled": False, "ours": [], "said": []}


def test_a_foreign_uid_is_never_ours():
    procs = lanes.parse_ps(ps((20, 1, 20, ME + 1, 4, "node vitest")), now=1000)
    assert lanes.owned(procs, {20: 940}, ME) == set()
    assert lanes.plan(procs, lanes.DEFAULT_PATTERNS, [], ME, ours={20: 940}) == []
