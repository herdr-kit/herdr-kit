# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Other processes' arguments are not printed or logged: only the program and fixed words (procargs.brief)."""
import io
import json
import os
import stat
import sys

import pytest

from herdr_kit import compact, lane_lock as ll, lanes, procargs

SECRET = "zq9-marker-secret"
ME = os.getuid()
pytestmark = pytest.mark.usefixtures("home")     # never the real state folder: these tests write logs


@pytest.mark.parametrize("command, shown", [
    ("go test ./...", "go test ..."),
    ("mise run ci", "mise run ci"),
    ("/usr/local/bin/python3 -m pytest -q", "python3 -m pytest ..."),
    ("python3 -I /opt/tool/bin/herdr-kit lanes status", "python3 herdr-kit ..."),
    ("bash deploy/test/run.sh", "bash run.sh"),
    (f"bash -c curl -H {SECRET}", "bash ..."),
    (f"curl -H Authorization:{SECRET} https://example.test/{SECRET}", "curl ..."),
    (f"node https://example.test/{SECRET}.js", "node ..."),
    (f"env TOKEN={SECRET} make test", "env ..."),
    (f"docker compose build --build-arg K={SECRET}", "docker compose build ..."),
    ("-zsh", "zsh"),
    (f"KEY={SECRET}", "?"),
    (f"KEY={SECRET} make test", "? ..."),
    (f"https://example.test/{SECRET}", "?"),
    ("", "?"),
])
def test_brief_of_a_ps_command(command, shown):
    assert procargs.brief(command) == shown


def test_brief_of_an_argv_keeps_an_argument_with_spaces_whole():
    assert procargs.brief(["mise", "run", "ci  test"]) == "mise run ..."
    assert procargs.brief(["bash", f"x {SECRET}.sh"]) == "bash ..."
    assert procargs.brief([]) == "?"


def row(pid, cmd, pri=31):
    return f"{pid:>6} 1 {pid:>6} {ME:>4} {pri:>3} 01:00 {cmd}\n"


def lanes_cfg(tmp_path, **kw):
    st = {"enabled": True, "dry_run": True, "patterns": list(lanes.DEFAULT_PATTERNS), "protect": [],
          "lock_dir": str(tmp_path), "light_slots": 2}
    st.update(kw)
    return type("Cfg", (), {"lanes": st})()


def test_lanes_status_and_the_daemon_log_hide_arguments(tmp_path):
    ps = row(20, f"pytest -q --token={SECRET}", pri=4)
    out = lanes.status(lanes_cfg(tmp_path), run_ps=lambda: ps, uid=ME, state_path=tmp_path / "s.json")
    assert SECRET not in out and "pytest ..." in out
    logged = []
    holder = tmp_path / "owner.json"
    holder.write_text(json.dumps({"pid": 50}))
    held_ps = row(50, "node heavy-lane-lock.mjs", pri=4) + row(20, f"pytest -q --token={SECRET}")
    lanes.tick(lanes_cfg(tmp_path, protect=[str(holder)]), run_ps=lambda: held_ps, log=logged.append,
               state_path=tmp_path / "t.json", uid=ME)
    assert [e["command"] for e in logged] == ["pytest ..."]


def held(lock_dir, lane, label, pid):
    os.makedirs(lane.lock)
    ll.write_json_atomic(os.path.join(lane.lock, ll.OWNER_FILE),
                         {"pid": pid, "cwd": "/", "argv": ["deploy", f"--key={SECRET}"], "owner": label,
                          "childPid": None, "pgid": None, "since": ll.iso_now()})


def test_status_lines_of_the_holders_hide_arguments(tmp_path):
    lock_dir = str(tmp_path / "lanes")
    held(lock_dir, ll.heavy_lane(lock_dir), "a", os.getpid())
    held(lock_dir, ll.light_lane(lock_dir, 0), "b", os.getpid())
    text = "\n".join(ll.status_lines(lock_dir))
    assert SECRET not in text
    assert "  cmd: deploy ..." in text and "(deploy ...)" in text


def test_a_waiter_that_times_out_does_not_print_the_holders_arguments(tmp_path):
    lock_dir = str(tmp_path / "lanes")
    held(lock_dir, ll.heavy_lane(lock_dir), "a", os.getpid())
    err = io.StringIO()
    rc = ll.run([sys.executable, "-c", "pass"], lock_dir=lock_dir, label="late", timeout_min=0.002, env={}, err=err,
                poll_s=0.02)
    assert rc == 2 and SECRET not in err.getvalue()


def child_env():
    """The environment a spawned Python needs to load (LD_LIBRARY_PATH on some runners), without a held lane."""
    return {k: v for k, v in os.environ.items() if not k.startswith("HK_LANE")}


def test_a_run_does_not_print_or_record_its_arguments(tmp_path):
    lock_dir = str(tmp_path / "lanes")
    err = io.StringIO()
    rc = ll.run([sys.executable, "-c", "pass", f"--token={SECRET}"], lock_dir=lock_dir, label="me", env=child_env(), err=err)
    assert rc == 0 and "ACQUIRED" in err.getvalue() and SECRET not in err.getvalue()


def test_audit_records_hide_arguments():
    stall = ll.format_stall_record(at="2026-12-06T10:00:00Z", owner="o", stall_ms=1, run_ms=2, rc=0,
                                   cmd=["mise", "run", "ci", f"--token={SECRET}"])
    assert SECRET not in stall and " cmd=mise run ci ... lane=heavy" in stall
    kill = ll.format_kill_record(
        at="2026-12-06T10:00:00Z", event="ABORTED", signal_name="SIGKILL", reason="r",
        caller={"pid": 1, "ppid": 2, "ppid_cmd": f"bash -c x {SECRET}", "cwd": "/", "argv": ["hk", SECRET]},
        target={"pid": 3, "owner": "o", "argv": ["deploy", SECRET]})
    assert SECRET not in kill
    assert 'caller_ppid_cmd="bash ..."' in kill and 'caller_argv="hk ..."' in kill and 'target_cmd="deploy ..."' in kill


def mode(path):
    return stat.S_IMODE(os.stat(path).st_mode)


def test_the_daemon_log_is_its_owners_alone():
    compact.log({"at": "2026-12-06T10:00:00Z", "action": "x"})
    assert mode(compact.log_path()) == 0o600
    os.chmod(compact.log_path(), 0o644)         # written by an earlier release
    compact.log({"at": "2026-12-06T10:00:01Z", "action": "y"})
    assert mode(compact.log_path()) == 0o600
    assert [json.loads(ln)["action"] for ln in compact.log_path().read_text().splitlines()] == ["x", "y"]


def test_the_lane_audit_log_is_its_owners_alone(tmp_path):
    lock_dir = str(tmp_path / "lanes")
    assert ll.append_audit(lock_dir, "one")
    assert mode(ll.audit_path(lock_dir)) == 0o600
    os.chmod(ll.audit_path(lock_dir), 0o644)
    assert ll.append_audit(lock_dir, "two")
    assert mode(ll.audit_path(lock_dir)) == 0o600
    with open(ll.audit_path(lock_dir), encoding="utf-8") as f:
        assert f.read().splitlines() == ["one", "two"]


def test_a_launch_line_keeps_flags_and_plain_values_and_hides_inline_content():
    args = ["--model", "opus", "--mcp-config", "{\"a\":1}", "--agents=[1]", "--add-dir", "/p/dir", "-n", "Two Words",
            "--resume", "sid-1", f"say {SECRET}"]
    assert procargs.launch_line(args) == (
        "--model opus --mcp-config ... --agents=... --add-dir /p/dir -n 'Two Words' --resume sid-1 ...")


def test_the_doctor_hint_does_not_ask_for_arguments():
    from pathlib import Path
    from herdr_kit import doctor
    assert "pid,pri,args" not in Path(doctor.__file__).read_text(encoding="utf-8")
