# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The lane gates: measuring the machine, judging it, and the chain `hk lanes run` asks."""
import os
import sys
from collections import namedtuple

import pytest

from herdr_kit import config
from herdr_kit import lane_gates as lg

GIB = 1024 ** 3
MIB = 1024 ** 2
Usage = namedtuple("Usage", "total used free")

HEADROOM = {"swap_pct": 90, "free_pct": 20}
PRESSURE = {"free_pct": 10, "disk_pct": 3, "disk_min_gib": 16, "volume": ""}


def sample(**kw):
    values = {"free_pct": 60.0, "available": 40 * GIB, "swap_total": 8 * GIB, "swap_used": 1 * GIB,
              "disk_free": 200 * GIB, "disk_total": 1000 * GIB, "volume": "/srv/data", "problems": ()}
    values.update(kw)
    return lg.Sample(**values)


def mac_run(swap, free):
    def run(argv):
        return swap if argv[0] == "sysctl" else free
    return run


def disk(total=1000 * GIB, free=200 * GIB):
    return lambda path: Usage(total, total - free, free)


def test_mac_sample():
    got = lg.measure("/data", platform="darwin", total_mem=64 * GIB, disk_usage=disk(), run=mac_run(
        "vm.swapusage: total = 8192.00M  used = 6144.00M  free = 2048.00M  (encrypted)\n",
        "The system has 68719476736\nSystem-wide memory free percentage: 58%\n"))
    assert (got.free_pct, got.swap_total, got.swap_used) == (58.0, 8192 * MIB, 6144 * MIB)
    assert got.available == int(64 * GIB * 0.58)
    assert (got.disk_free, got.disk_total, got.volume, got.problems) == (200 * GIB, 1000 * GIB, "/data", ())


def test_linux_sample(tmp_path):
    meminfo = tmp_path / "meminfo"
    meminfo.write_text("MemTotal:  1000 kB\nMemFree: 10 kB\nMemAvailable:  250 kB\n"
                       "SwapTotal:  400 kB\nSwapFree:  100 kB\n")
    got = lg.measure(platform="linux", meminfo=str(meminfo), disk_usage=disk())
    assert (got.free_pct, got.available, got.swap_total, got.swap_used) == (25.0, 250 * 1024, 400 * 1024, 300 * 1024)
    assert got.problems == ()


def test_unreadable_memory_is_a_problem_not_an_error(tmp_path):
    def broken(path):
        raise OSError("no such volume")
    got = lg.measure(platform="darwin", total_mem=GIB, disk_usage=broken, run=lambda argv: None)
    assert (got.free_pct, got.swap_total, got.disk_free) == (None, None, None)
    assert len(got.problems) == 3
    assert lg.measure(platform="linux", meminfo=str(tmp_path / "none"), disk_usage=broken).free_pct is None


def test_headroom_blocks_only_on_both():
    full = lg.headroom(sample(free_pct=10.0, swap_used=int(7.6 * GIB)), HEADROOM)
    assert (full.gate, full.block, full.memory) == ("headroom", True, True)
    assert full.line == "headroom CRITICAL — swap 95%, free 10% (blocks when swap > 90% and free < 20%)"
    assert not lg.headroom(sample(free_pct=10.0), HEADROOM).block
    ok = lg.headroom(sample(free_pct=60.0, swap_used=int(7.6 * GIB)), HEADROOM)
    assert (ok.block, ok.line) == (False, "headroom OK — swap 95%, free 60%")


def test_headroom_without_swap_counts_as_zero_used():
    assert lg.headroom(sample(swap_total=0, swap_used=0, free_pct=1.0), HEADROOM).line == (
        "headroom OK — swap 0%, free 1%")


def test_headroom_unmeasured_proceeds():
    got = lg.headroom(sample(free_pct=None, problems=("no memory_pressure",)), HEADROOM)
    assert (got.block, got.line) == (False, "headroom UNMEASURED (no memory_pressure) — proceeding")


def test_pressure_memory_floor():
    got = lg.pressure(sample(free_pct=9.0), PRESSURE)
    assert (got.block, got.memory) == (True, True)
    assert got.line == "pressure FLOOR — free memory 9% is below the 10% floor"
    assert not lg.pressure(sample(free_pct=10.0), PRESSURE).block


def test_pressure_disk_floor_is_the_largest_of_three():
    # 2 × swap total is the largest
    got = lg.pressure(sample(swap_total=20 * GIB, disk_free=39 * GIB), PRESSURE)
    assert (got.block, got.memory) == (True, False)
    assert got.line == "pressure FLOOR — free disk 39.0 GiB on /srv/data is below the 40.0 GiB floor"
    # the share of the volume is the largest
    assert lg.pressure(sample(disk_total=1000 * GIB, swap_total=0, disk_free=29 * GIB), PRESSURE).block
    # the fixed minimum is the largest
    assert lg.pressure(sample(disk_total=100 * GIB, swap_total=0, disk_free=15 * GIB), PRESSURE).block
    ok = lg.pressure(sample(swap_total=20 * GIB, disk_free=40 * GIB), PRESSURE)
    assert (ok.block, ok.line) == (False, "pressure OK — free 60%, disk 40.0 GiB free")


def test_pressure_skips_an_unmeasured_axis():
    got = lg.pressure(sample(free_pct=None, available=None, swap_total=None, disk_free=1 * GIB), PRESSURE)
    assert (got.block, got.memory) == (True, False)
    got = lg.pressure(sample(disk_free=None, disk_total=None), PRESSURE)
    assert (got.block, got.line) == (False, "pressure OK — free 60%, disk ?")
    got = lg.pressure(sample(free_pct=None, disk_free=None, problems=("df", "mem")), PRESSURE)
    assert (got.block, got.line) == (False, "pressure UNMEASURED (df; mem) — proceeding")


def test_declared_need():
    got = lg.pressure(sample(available=3 * GIB), PRESSURE, min_free_mb=4096)
    assert (got.block, got.memory) == (True, True)
    assert got.line == "pressure FLOOR — available memory 3.0 GiB is below the declared need of 4.0 GiB"
    assert not lg.pressure(sample(available=5 * GIB), PRESSURE, min_free_mb=4096).block


def load(raw):
    errors = []
    return config.load_lanes({"lanes": raw}, errors), errors


def test_gate_defaults():
    lanes, errors = load({})
    assert errors == []
    assert lanes["gates"] == []
    assert lanes["headroom"] == {"swap_pct": 90, "free_pct": 20, "override_env": [], "reason_env": [],
                                 "on_block": "refuse"}
    assert lanes["pressure"] == {"free_pct": 10, "disk_pct": 3, "disk_min_gib": 16, "volume": "",
                                 "override_env": [], "reason_env": [], "on_block": "refuse"}


def test_gates_loaded():
    lanes, errors = load({"gates": ["headroom", "pressure", {"command": ["/bin/check", "--x"]}],
                          "headroom": {"on_block": "wait", "override_env": ["MY_OVERRIDE"]},
                          "pressure": {"disk_min_gib": 35, "volume": "~/data", "reason_env": ["MY_WHY"]}})
    assert errors == []
    assert lanes["gates"] == ["headroom", "pressure", {"command": ["/bin/check", "--x"]}]
    assert lanes["headroom"]["on_block"] == "wait" and lanes["headroom"]["free_pct"] == 20
    assert lanes["headroom"]["override_env"] == ["MY_OVERRIDE"]
    assert lanes["pressure"]["disk_min_gib"] == 35 and lanes["pressure"]["free_pct"] == 10
    assert lanes["pressure"]["volume"] == os.path.expanduser("~/data")
    assert lanes["pressure"]["reason_env"] == ["MY_WHY"]


@pytest.mark.parametrize("raw, expect", [
    ({"gates": "headroom"}, "lanes.gates"),
    ({"gates": ["disk"]}, "lanes.gates"),
    ({"gates": [{"command": []}]}, "lanes.gates"),
    ({"gates": [{"command": "x"}]}, "lanes.gates"),
    ({"gates": [{"command": ["x"], "also": 1}]}, "lanes.gates"),
    ({"headroom": 5}, "[lanes.headroom]"),
    ({"headroom": {"swap": 1}}, "unknown key"),
    ({"headroom": {"swap_pct": 101}}, "lanes.headroom.swap_pct"),
    ({"headroom": {"free_pct": True}}, "lanes.headroom.free_pct"),
    ({"pressure": {"disk_min_gib": -1}}, "lanes.pressure.disk_min_gib"),
    ({"pressure": {"volume": 3}}, "lanes.pressure.volume"),
    ({"pressure": {"on_block": "queue"}}, "lanes.pressure.on_block"),
    ({"pressure": {"override_env": ["NOT A NAME"]}}, "lanes.pressure.override_env"),
])
def test_gate_config_errors(raw, expect):
    lanes, errors = load(raw)
    assert len(errors) == 1 and expect in errors[0], errors


# --- the chain -------------------------------------------------------------------------------------------------------

LOW_MEMORY = sample(free_pct=5.0, available=3 * GIB, swap_used=int(7.9 * GIB))      # headroom and pressure both block
FINE = sample()


class Asked:
    """What a chain says and records."""

    def __init__(self, gates, reading=FINE, writable=True, **tables):
        lanes, errors = load({"gates": gates, **tables})
        assert errors == []
        self.said, self.audited, self.writable, self.reading, self.measured = [], [], writable, reading, []
        self.chain = lg.Gates(lanes, measure=self._measure)

    def _measure(self, volume):
        self.measured.append(volume)
        return self.reading

    def _audit(self, line):
        self.audited.append(line)
        return self.writable

    def _call(self, method, env, **kw):
        return method(env={**os.environ, **(env or {})}, label="me", argv=["make", "test"], audit=self._audit,
                      say=self.said.append, **kw)

    def before(self, env=None, **kw):
        return self._call(self.chain.before_queue, env, **kw)

    def front(self, env=None):
        return self._call(self.chain.front, env)


def py(code):
    return {"command": [sys.executable, "-c", code]}


def test_no_gates_measures_nothing():
    asked = Asked([])
    assert asked.before() is None
    assert asked.measured == [] and asked.said == []


@pytest.mark.parametrize("gates, status", [(["headroom", "pressure"], 4), (["pressure", "headroom"], 2)])
def test_the_first_refusal_in_list_order_wins(gates, status):
    asked = Asked(gates, LOW_MEMORY)
    assert asked.before() == status
    assert len(asked.measured) == 1


def test_passing_gates_say_their_verdicts():
    asked = Asked(["headroom", "pressure"])
    assert asked.before() is None
    assert [line.split()[0:2] for line in asked.said] == [["headroom", "OK"], ["pressure", "OK"]]


def test_command_gate_gets_the_run_and_refuses_with_its_status():
    code = "import os, sys; print(os.environ['HK_LANE_OWNER'], '|', os.environ['HK_LANE_CMD']); sys.exit(7)"
    asked = Asked([py(code)])
    assert asked.before() == 7
    assert asked.said[0] == "me | make test"
    assert Asked([py("pass")]).before() is None


def test_command_gate_that_cannot_start_proceeds():
    asked = Asked([{"command": ["/nonexistent/gate"]}, "pressure"])
    assert asked.before() is None
    assert "UNMEASURED" in asked.said[0] and asked.said[1].startswith("pressure OK")


def test_waiting_gates_are_judged_at_the_front_only():
    asked = Asked(["pressure"], LOW_MEMORY, pressure={"on_block": "wait"})
    assert asked.chain.waits
    assert asked.before() is None and asked.measured == []
    block = asked.front()
    assert (block.status, block.memory, block.fatal) == (2, True, False)
    assert block.line.startswith("pressure FLOOR")
    asked.reading = FINE
    assert asked.front() is None


def test_refusing_gates_are_not_judged_at_the_front():
    asked = Asked(["pressure"], LOW_MEMORY)
    assert not asked.chain.waits and asked.front() is None


def test_declared_need_refuses_even_when_the_gate_waits():
    asked = Asked(["pressure"], sample(available=3 * GIB), pressure={"on_block": "wait"})
    assert asked.before(min_free_mb=4096) == 2
    assert "declared need of 4.0 GiB" in asked.said[0]
    assert Asked(["pressure"], FINE, pressure={"on_block": "wait"}).before(min_free_mb=4096) is None


def test_declared_need_without_a_pressure_gate_is_said_not_checked():
    asked = Asked(["headroom"])
    assert asked.before(min_free_mb=4096) is None
    assert "not checked" in asked.said[0]


@pytest.mark.parametrize("env", [{"HK_LANE_OVERRIDE": "seed the database"}, {"MY_OVERRIDE": "1", "MY_WHY": "why"}])
def test_override_is_recorded_before_the_run_goes_on(env):
    asked = Asked(["pressure"], LOW_MEMORY, pressure={"override_env": ["MY_OVERRIDE"], "reason_env": ["MY_WHY"]})
    assert asked.before(env) is None
    assert len(asked.audited) == 1
    assert asked.audited[0].startswith('event=OVERRIDE gate=pressure owner="me" reason=')
    assert ('reason="why"' if "MY_WHY" in env else 'reason="seed the database"') in asked.audited[0]
    assert 'verdict="pressure FLOOR' in asked.audited[0] and asked.audited[0].endswith('cmd="make test"')
    assert asked.said[-1].endswith("— OVERRIDDEN")


@pytest.mark.parametrize("value", ["", "0", "false", "No"])
def test_a_switched_off_variable_does_not_override(value):
    asked = Asked(["headroom"], LOW_MEMORY)
    assert asked.before({"HK_LANE_OVERRIDE": value}) == 4
    assert asked.audited == []


def test_pressure_override_needs_a_reason_and_headroom_does_not():
    asked = Asked(["pressure"], LOW_MEMORY)
    assert asked.before({"HK_LANE_OVERRIDE": "1"}) == 2
    assert asked.audited == [] and "needs a reason" in asked.said[-1]
    assert Asked(["headroom"], LOW_MEMORY).before({"HK_LANE_OVERRIDE": "1"}) is None


def test_an_override_that_cannot_be_recorded_stops_the_run():
    asked = Asked(["headroom"], LOW_MEMORY, writable=False)
    assert asked.before({"HK_LANE_OVERRIDE": "1"}) == 2
    waiting = Asked(["headroom"], LOW_MEMORY, writable=False, headroom={"on_block": "wait"})
    block = waiting.front({"HK_LANE_OVERRIDE": "1"})
    assert (block.status, block.fatal) == (2, True)


def test_an_override_at_the_front_is_recorded_once():
    asked = Asked(["headroom"], LOW_MEMORY, headroom={"on_block": "wait"})
    for _ in range(3):
        assert asked.front({"HK_LANE_OVERRIDE": "1"}) is None
    assert len(asked.audited) == 1


def test_a_command_gate_has_no_override():
    asked = Asked([py("raise SystemExit(3)")])
    assert asked.before({"HK_LANE_OVERRIDE": "please"}) == 3
    assert asked.audited == []


def test_status_shows_every_built_in_and_names_commands_without_running_them(tmp_path):
    lock_dir = str(tmp_path / "lanes")
    asked = Asked(["pressure", {"command": ["/nonexistent/gate"]}], pressure={"on_block": "wait"})
    assert asked.chain.status_lines(lock_dir) == [
        "gate headroom OK — swap 12%, free 60% (off)",
        "gate pressure OK — free 60%, disk 200.0 GiB free (waits)",
        "gate command: /nonexistent/gate (run only by hk lanes run)"]
    assert len(asked.measured) == 1


def test_status_names_a_block_while_it_is_touched(tmp_path):
    lock_dir = str(tmp_path / "lanes")
    asked = Asked([])
    lg.write_block(lock_dir, pid=os.getpid(), owner="big", reason="pressure FLOOR — x", clock=lambda: 1000.0)
    os.utime(lg.block_path(lock_dir), (1000.0, 1000.0))
    assert asked.chain.status_lines(lock_dir, clock=lambda: 1100.0)[-1] == (
        "heavy lane blocked since 1970-01-01T00:16:40Z: 'big' — pressure FLOOR — x")
    assert not asked.chain.status_lines(lock_dir, clock=lambda: 1200.0)[-1].startswith("heavy lane blocked")
