# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""[watches] and [[watch]]: a project script the daemon runs every N seconds (config schema)."""
import json
import os
import stat
import time

import pytest

from herdr_kit import config, inbox, runner, watch

PROJ = '''
[[project]]
name = "x"
path = "{home}"
agents = ["Lead"]
'''

WATCH = '''
[[watch]]
name = "ci"
agent = "sess-a/lead"
command = ["scripts/ci.sh", "--quiet"]
every = "5m"
'''


def load(write_config, home, extra=""):
    write_config(PROJ.format(home=home) + extra)
    return config.load()


def load_error(write_config, home, extra=""):
    with pytest.raises(config.ConfigError) as e:
        load(write_config, home, extra)
    return "\n".join(e.value.errors)


def test_no_watch_section_is_today(home, write_config):
    cfg = load(write_config, home)
    assert cfg.watches == [] and cfg.watch_enabled is True


def test_watch_parses_durations_and_defaults(home, write_config):
    cfg = load(write_config, home, WATCH)
    w, = cfg.watches
    assert (w.name, w.agent, w.command, w.every) == ("ci", "sess-a/lead", ["scripts/ci.sh", "--quiet"], 300)
    assert (w.timeout, w.heartbeat, w.cwd, tuple(w.ignore)) == (60, 0, "", ())
    cfg = load(write_config, home, WATCH.replace('"5m"', '"6h"') + 'timeout = "30s"\nheartbeat = "12h"\ncwd = "~/x"\n'
               'ignore = ["^ts ", "\\\\d+ms"]\n[watches]\nenabled = false\n')
    w, = cfg.watches
    assert (w.every, w.timeout, w.heartbeat, w.cwd, tuple(w.ignore)) == (21600, 30, 43200, "~/x", ("^ts ", "\\d+ms"))
    assert cfg.watch_enabled is False


def test_default_timeout_fits_the_minimum_every(home, write_config):
    w, = load(write_config, home, WATCH.replace('"5m"', '"1m"')).watches
    assert (w.every, w.timeout) == (60, 59)
    w, = load(write_config, home, WATCH.replace('"5m"', '"90s"')).watches
    assert w.timeout == 60


@pytest.mark.parametrize("extra, message", [
    (WATCH.replace('"5m"', '"30s"'), "every: at least 60 s"),
    (WATCH + 'timeout = "5m"\n', "timeout must be shorter than every"),
    (WATCH + 'heartbeat = "2m"\n', "watch.ci.heartbeat: 0 or at least every"),
    (WATCH + 'timeout = "soon"\n', 'watch.ci.timeout: use a string like "30s", "5m" or "6h"'),
    (WATCH + 'heartbeat = 5\n', 'watch.ci.heartbeat: use a string like "30s", "5m" or "6h"'),
    (WATCH + 'timeout = "0s"\n', "watch.ci.timeout: at least 1 s"),
    (WATCH.replace('"--quiet"', '5'), "watch.ci.command"),
    (WATCH + 'cwd = 5\n', "watch.ci.cwd: use a string"),
    (WATCH.replace('every = "5m"\n', ''), 'watch.ci.every: required'),
    (WATCH.replace('"5m"', '300'), "every"),
    (WATCH + WATCH, "duplicate"),
    (WATCH.replace("sess-a/lead", "lead"), "watch.ci.agent"),
    (WATCH + 'ignore = ["("]\n', "watch.ci.ignore"),
    (WATCH + 'bogus = 1\n', "unknown key(s) bogus"),
    (WATCH.replace('name = "ci"', 'name = "CI!"'), "watch[0].name"),
    (WATCH.replace('["scripts/ci.sh", "--quiet"]', '[]'), "watch.ci.command"),
    (WATCH + '[watches]\nx = 1\n', "[watches]: unknown key(s) x"),
    (WATCH + '[watches]\nenabled = "yes"\n', "watches.enabled"),
])
def test_watch_errors(home, write_config, extra, message):
    assert message in load_error(write_config, home, extra)


# --- hk watch run -----------------------------------------------------------------------------------------------

def make(**kw):
    kw.setdefault("name", "ci")
    kw.setdefault("agent", "sess-a/lead")
    kw.setdefault("command", ["scripts/ci.sh"])
    kw.setdefault("every", 60)
    return config.Watch(**kw)


class Box:
    """A fake send and a fake execute: a queue of outputs (bytes) or RunError."""

    def __init__(self, *outs):
        self.outs, self.sent, self.calls, self.send_result = list(outs), [], [], None

    def execute(self, argv, cwd, env, timeout, max_output):
        self.calls.append((argv, cwd, env, timeout, max_output))
        out = self.outs.pop(0)
        if isinstance(out, Exception):
            raise out
        return out

    def send(self, to, body, sender=None, wake=False, system=False, lang=None):
        self.sent.append((to, body, sender, wake))
        assert system
        if isinstance(self.send_result, Exception):
            raise self.send_result
        return {"id": "m"}, self.send_result


def go(w, box, now=1000.0):
    return watch.run(w, now=now, send=box.send, execute=box.execute)


def test_same_output_does_not_wake(home):
    box = Box(b"green\n", b"green\n")
    assert go(make(), box)["action"] == "changed"        # the first run wakes: the agent learns the watch is live
    assert go(make(), box, 1060.0)["action"] == "same"
    assert len(box.sent) == 1


def test_changed_output_wakes_once(home):
    box = Box(b"a\n", b"b\n", b"b\n")
    assert [go(make(), box, 1000.0 + i)["action"] for i in range(3)] == ["changed", "changed", "same"]
    to, body, sender, wake = box.sent[1]
    assert (to, sender, wake) == ("sess-a/lead", "herdr-kit watch", True)
    assert body.splitlines()[0] == "watch ci: changed" and body.endswith("b\n")


def test_ignore_lines_are_dropped_before_hashing(home):
    w = make(ignore=(r"^time:", r"\bsecs$"))
    box = Box(b"time: 1\nred\n", b"time: 2\nred\n", b"time: 3\nred 5 secs\nblue\n")
    assert [go(w, box, 1000.0 + i)["action"] for i in range(3)] == ["changed", "same", "changed"]
    assert "time: 3" in box.sent[1][1]                    # the message carries the full output


def test_blind_wakes_once_then_recovers(home):
    box = Box(runner.RunError("exit 1"), runner.RunError("exit 1"), b"ok\n")
    assert [go(make(), box, 1000.0 + i)["action"] for i in range(3)] == ["blind", "still-blind", "recovered"]
    assert len(box.sent) == 2
    assert box.sent[0][1] == "watch ci: blind: exit 1"
    assert box.sent[1][1].splitlines()[0] == "watch ci: sees again"
    assert watch.load_state("ci")["blind"] is None


def test_timeout_is_blind_and_releases_the_lock(home):
    box = Box()
    w = make(command=["sleep", "5"], timeout=1)
    res = watch.run(w, now=1000.0, send=box.send)
    assert res["action"] == "blind" and "timed out after 1s" in box.sent[0][1]
    assert watch.run(w, now=1001.0, send=box.send)["action"] == "still-blind"     # the lock was released


def test_output_over_64k_is_blind(home):
    box = Box(runner.RunError("output over 65536 bytes"))
    assert go(make(), box)["action"] == "blind"
    assert "output over 65536 bytes" in box.sent[0][1]
    assert box.calls[0][4] == 65536


def test_empty_and_non_utf8_output_is_blind(home):
    box = Box(b" \n\n")
    assert go(make(), box)["action"] == "blind" and "empty output" in box.sent[0][1]
    box2 = Box(b"\xff\xfe")
    assert go(make(name="b"), box2)["action"] == "blind" and "output is not UTF-8" in box2.sent[0][1]


def test_heartbeat_wakes_after_quiet_period(home):
    w = make(heartbeat=300)
    box = Box(b"x\n", b"x\n", b"x\n")
    assert go(w, box, 1000.0)["action"] == "changed"
    assert go(w, box, 1299.0)["action"] == "same"
    assert go(w, box, 1300.0)["action"] == "heartbeat"
    assert box.sent[1][1].splitlines()[0] == "watch ci: heartbeat"


def test_lock_held_returns_busy(home):
    import fcntl
    box = Box(b"x\n")
    lock = watch.state_path("ci").with_suffix(".lock")
    lock.parent.mkdir(parents=True)
    with open(lock, "w") as f:
        fcntl.flock(f, fcntl.LOCK_EX)
        assert go(make(), box) == {"action": "busy"}
    assert box.calls == [] and not watch.state_path("ci").exists()


def test_wake_error_is_recorded_and_not_retried_for_same_output(home):
    box = Box(b"x\n", b"x\n", b"y\n")
    box.send_result = "herdr: no such agent"
    assert go(make(), box)["action"] == "changed"
    st = watch.load_state("ci")
    assert st["wake_error"] == "herdr: no such agent" and st["last_wake"] == 1000.0
    assert go(make(), box, 1060.0)["action"] == "same" and len(box.sent) == 1
    box.send_result = None
    assert go(make(), box, 1120.0)["action"] == "changed"
    assert watch.load_state("ci")["wake_error"] is None


def test_send_raising_records_error_and_keeps_last_wake(home):
    box = Box(b"x\n")
    box.send_result = inbox.InboxError("bad address")
    go(make(), box)
    st = watch.load_state("ci")
    # nothing reached the mailbox: the change is not recorded, so the next run retries
    assert st["wake_error"] == "bad address" and st["last_wake"] is None and st["last_hash"] is None
    assert st["last_attempt"] == 1000.0 and st["last_action"] == "changed"


def test_inbox_error_on_a_change_is_retried_with_the_same_output(home):
    box = Box(b"x\n", b"x\n", b"x\n")
    box.send_result = inbox.InboxError("bad address")
    assert go(make(), box, 1000.0)["action"] == "changed"
    assert go(make(), box, 1300.0)["action"] == "changed" and len(box.sent) == 2
    box.send_result = None
    assert go(make(), box, 1600.0)["action"] == "changed" and len(box.sent) == 3
    assert go(make(), Box(b"x\n"), 1900.0)["action"] == "same"


def test_inbox_error_on_a_blind_episode_is_a_new_blind_episode_next_run(home):
    box = Box(runner.RunError("exit 1"), runner.RunError("exit 1"))
    box.send_result = inbox.InboxError("bad address")
    assert go(make(), box, 1000.0)["action"] == "blind"
    assert watch.load_state("ci")["blind"] is None
    assert go(make(), box, 1300.0)["action"] == "blind" and len(box.sent) == 2


def test_inbox_error_on_recovery_is_retried(home):
    box = Box(runner.RunError("exit 1"), b"ok\n", b"ok\n")
    assert go(make(), box, 1000.0)["action"] == "blind"
    box.send_result = inbox.InboxError("bad address")
    assert go(make(), box, 1300.0)["action"] == "recovered"
    assert watch.load_state("ci")["blind"] == "exit 1"
    box.send_result = None
    assert go(make(), box, 1600.0)["action"] == "recovered"
    assert go(make(), Box(b"ok\n"), 1900.0)["action"] == "same"


def test_message_cuts_output_at_2000_chars(home):
    box = Box(("a" * 2500 + "\n").encode())
    go(make(), box)
    body = box.sent[0][1]
    assert body.split("\n")[1] == "a" * 2000 and body.endswith("\n[cut: 501 more characters]")


def test_script_env_is_minimal_and_paths_are_expanded(home, monkeypatch):
    monkeypatch.setenv("LANG", "C.UTF-8")
    monkeypatch.delenv("LC_ALL", raising=False)
    monkeypatch.setenv("GITHUB_TOKEN", "secret")
    box = Box(b"x\n")
    go(make(command=["~/bin/ci.sh"], cwd="~/proj"), box)
    argv, cwd, env, timeout, _ = box.calls[0]
    assert set(env) == {"PATH", "HOME", "LANG", "HK_WATCH"} and env["HK_WATCH"] == "ci"
    assert argv == [os.path.expanduser("~/bin/ci.sh")] and cwd == os.path.expanduser("~/proj")
    box2 = Box(b"x\n")
    go(make(name="d"), box2)
    assert box2.calls[0][1] is None


def test_state_file_is_private_and_keeps_the_action(home):
    go(make(), Box(b"x\n"))
    p = watch.state_path("ci")
    assert stat.S_IMODE(p.stat().st_mode) == 0o600 and stat.S_IMODE(p.parent.stat().st_mode) == 0o700
    assert json.loads(p.read_text())["last_action"] == "changed"


def test_cli_watch_run_prints_the_action_and_refuses_an_unknown_name(home, write_config, capsys, monkeypatch):
    from herdr_kit import cli
    write_config(PROJ.format(home=home) + WATCH)
    box = Box(b"x\n")
    real = watch.run
    monkeypatch.setattr(watch, "run", lambda w: real(w, send=box.send, execute=box.execute))
    cli.main(["watch", "run", "ci"])
    assert capsys.readouterr().out.strip() == "changed"
    with pytest.raises(SystemExit) as e:
        cli.main(["watch", "run", "nope"])
    assert "nope" in str(e.value.code)


def test_a_raising_send_is_not_retried_every_tick_for_a_heartbeat(home):
    w = make(heartbeat=300)
    box = Box(b"x\n", b"x\n", b"x\n", b"x\n")
    assert go(w, box, 1000.0)["action"] == "changed"
    box.send_result = inbox.InboxError("bad address")
    assert go(w, box, 1100.0)["action"] == "same" and len(box.sent) == 1
    assert go(w, box, 1300.0)["action"] == "heartbeat" and len(box.sent) == 2
    assert go(w, box, 1400.0)["action"] == "same" and len(box.sent) == 2      # the attempt gates the next heartbeat


def test_a_state_of_the_wrong_types_is_treated_as_absent(home):
    p = watch.state_path("ci")
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps({"last_run": "x", "last_wake": "x", "last_attempt": [], "last_hash": 5,
                             "blind": 3, "wake_error": {}}))
    assert set(watch.load_state("ci").values()) == {None}
    box = Box(b"x\n")
    assert go(make(heartbeat=60), box)["action"] == "changed"


def test_a_system_message_from_a_watch_inside_a_pane_is_delivered(home, fake_herdr, monkeypatch):
    fake_herdr.set({"sessions": {"sess-a": {"running": True, "workspaces": [], "agents": []}}})
    monkeypatch.setattr(inbox, "whoami", lambda timeout=30: ("sess-a", "alice"))
    res = watch.run(make(), now=1000.0, execute=Box(b"x\n").execute)
    assert res["action"] == "changed" and watch.load_state("ci")["wake_error"] is None
    (f,) = (inbox.box("sess-a", "lead") / "read").glob("*.json")      # woken: filed as read
    msg = json.loads(f.read_text())
    assert msg["from"] == "herdr-kit watch" and msg["body"].startswith("watch ci: changed") and not msg["pane"]


def test_cli_prints_a_failed_wake(home, write_config, capsys, monkeypatch):
    from herdr_kit import cli
    write_config(PROJ.format(home=home) + WATCH)
    box = Box(b"x\n")
    box.send_result = "herdr: no such agent"
    real = watch.run
    monkeypatch.setattr(watch, "run", lambda w: real(w, send=box.send, execute=box.execute))
    cli.main(["watch", "run", "ci"])
    assert capsys.readouterr().out.strip() == "changed (wake failed: herdr: no such agent)"


# --- daemon tick, status, doctor (0.26.0) ---

class FakePopen:
    calls = []

    def __init__(self, argv, **kw):
        FakePopen.calls.append((argv, kw))


TWO = WATCH + '\n[[watch]]\nname = "pr"\nagent = "sess-a/lead"\ncommand = ["x.sh"]\nevery = "10m"\n'


def isolate(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    FakePopen.calls = []


def test_tick_starts_only_due_watches(home, write_config, tmp_path, monkeypatch):
    isolate(tmp_path, monkeypatch)
    cfg = load(write_config, home, TWO)
    watch.save_state("ci", {"last_run": 1000.0})         # every 300: due at 1300
    watch.save_state("pr", {"last_run": 1000.0})         # every 600: due at 1600
    assert watch.tick(cfg, 1400.0, popen=FakePopen) == ["ci"]
    argv, kw = FakePopen.calls[0]
    assert argv == [config.hk_binary(), "watch", "run", "ci"]
    assert kw["start_new_session"] is True and kw["stdin"] == __import__("subprocess").DEVNULL
    assert (config.cache_dir() / "logs").is_dir()
    assert watch.tick(cfg, 5000.0, popen=FakePopen) == ["ci", "pr"]


def test_tick_spawns_without_the_caller_identity_of_its_own_environment(home, write_config, tmp_path, monkeypatch):
    """A daemon run from a Herdr pane must not hand its pane's identity to `hk watch run` (the wall would judge every
    watch child as an agent of that pane's pool); the Herdr binary path stays."""
    isolate(tmp_path, monkeypatch)
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_SESSION", "sw")
    monkeypatch.setenv("HERDR_SOCKET_PATH", str(tmp_path / "herdr.sock"))
    monkeypatch.setenv("HERDR_BIN_PATH", "/opt/herdr/bin/herdr")
    cfg = load(write_config, home, WATCH)
    assert watch.tick(cfg, 1.0, popen=FakePopen) == ["ci"]
    env = FakePopen.calls[0][1]["env"]
    assert not {"HERDR_ENV", "HERDR_SESSION", "HERDR_SOCKET_PATH"} & set(env)
    assert env["HERDR_BIN_PATH"] == "/opt/herdr/bin/herdr"
    assert env["PATH"] == os.environ["PATH"]


def test_tick_runs_a_never_run_watch_and_respects_the_switch(home, write_config, tmp_path, monkeypatch):
    isolate(tmp_path, monkeypatch)
    cfg = load(write_config, home, WATCH)
    assert watch.tick(cfg, 1.0, popen=FakePopen) == ["ci"]
    cfg = load(write_config, home, WATCH + "\n[watches]\nenabled = false\n")
    assert watch.tick(cfg, 1.0, popen=FakePopen) == []
    assert watch.tick(load(write_config, home), 1.0, popen=FakePopen) == []


def test_tick_returns_quickly_with_slow_script(home, write_config, tmp_path, monkeypatch):
    import signal
    import subprocess
    isolate(tmp_path, monkeypatch)
    cfg = load(write_config, home, WATCH)
    slow = tmp_path / "slow-hk"
    slow.write_text("#!/bin/sh\nsleep 30\n")
    slow.chmod(0o755)
    monkeypatch.setattr(config, "hk_binary", lambda: str(slow))
    procs = []

    def popen(argv, **kw):
        p = subprocess.Popen(argv, **kw)
        procs.append(p)
        return p

    try:
        t0 = time.monotonic()
        assert watch.tick(cfg, 1.0, popen=popen) == ["ci"]
        assert time.monotonic() - t0 < 1
        assert procs[0].poll() is None
    finally:
        for p in procs:
            os.killpg(p.pid, signal.SIGKILL)
            p.wait()


def test_tick_skips_a_watch_whose_run_holds_the_lock(home, write_config, tmp_path, monkeypatch):
    import fcntl
    isolate(tmp_path, monkeypatch)
    cfg = load(write_config, home, WATCH)
    lock_path = watch.state_path("ci").with_suffix(".lock")
    lock_path.parent.mkdir(parents=True)
    with open(lock_path, "a") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        assert watch.tick(cfg, 1.0, popen=FakePopen) == []
    assert watch.tick(cfg, 1.0, popen=FakePopen) == ["ci"]


def test_one_failed_start_does_not_stop_the_others(home, write_config, tmp_path, monkeypatch):
    isolate(tmp_path, monkeypatch)
    cfg = load(write_config, home, TWO)

    def popen(argv, **kw):
        if argv[-1] == "ci":
            raise OSError("no")
        FakePopen(argv, **kw)

    failed = []
    assert watch.tick(cfg, 1.0, popen=popen, failed=failed) == ["pr"]
    assert failed == [("ci", "no")]


def test_status_lines_and_json(home, write_config, tmp_path, monkeypatch, capsys):
    isolate(tmp_path, monkeypatch)
    cfg = load(write_config, home, TWO)
    watch.save_state("ci", {"last_run": time.time(), "last_action": "blind", "blind": "exit 1"})
    watch.save_state("pr", {"last_run": time.time(), "last_action": "same", "wake_error": "no pane"})
    assert watch.status(cfg) == 0
    out = capsys.readouterr().out.splitlines()
    assert len(out) == 2
    assert "ci" in out[0] and "blind: exit 1" in out[0] and "sess-a/lead" in out[0]
    assert "wake failed: no pane" in out[1] and "ok" in out[1]
    assert watch.status(cfg, as_json=True) == 0
    doc = json.loads(capsys.readouterr().out)
    rows = doc["watches"]
    assert doc["enabled"] is True and [r["name"] for r in rows] == ["ci", "pr"] and rows[0]["blind"] == "exit 1"


def test_status_never_run_off_and_empty(home, write_config, tmp_path, monkeypatch, capsys):
    isolate(tmp_path, monkeypatch)
    assert watch.status(load(write_config, home)) == 0
    assert "no watches configured" in capsys.readouterr().out
    cfg = load(write_config, home, WATCH + "\n[watches]\nenabled = false\n")
    watch.status(cfg)
    out = capsys.readouterr().out
    assert "watches off" in out and "never" in out and "next off" in out and "next now" not in out
    watch.status(cfg, as_json=True)
    doc = json.loads(capsys.readouterr().out)
    assert doc["enabled"] is False and doc["watches"][0]["next_due"] == "off"


def doctor_lines(cfg):
    seen = []
    watch.doctor_check(cfg, lambda level, msg, hint="", **kw: seen.append((level, msg)))
    return seen


def test_doctor_warns_for_a_stale_watch(home, write_config, tmp_path, monkeypatch):
    isolate(tmp_path, monkeypatch)
    cfg = load(write_config, home, TWO)
    now = time.time()
    watch.save_state("ci", {"last_run": now - 3 * 300 - 10})
    watch.save_state("pr", {"last_run": now - 5, "blind": "exit 2"})
    msgs = [m for _, m in doctor_lines(cfg)]
    assert "watch ci not running" in " ".join(msgs)
    assert any(m.startswith("watch pr blind: exit 2") for m in msgs)


def test_doctor_quiet_for_healthy_none_off_and_bad_state(home, write_config, tmp_path, monkeypatch):
    isolate(tmp_path, monkeypatch)
    assert doctor_lines(load(write_config, home)) == []
    cfg = load(write_config, home, WATCH)
    watch.save_state("ci", {"last_run": time.time()})
    assert doctor_lines(cfg) == []
    watch.state_path("ci").write_text("{broken")
    assert doctor_lines(cfg)                      # never run: a warning, no crash
    off = load(write_config, home, WATCH + "\n[watches]\nenabled = false\n")
    assert doctor_lines(off) == []


# --- final review fixes ---

def test_the_message_shows_hostile_characters_as_replacements_and_keeps_newlines(home):
    box = Box("a\u200bb\n\u202ec\ufeffd\x07e\n".encode())
    go(make(), box)
    body = box.sent[0][1]
    assert body == "watch ci: changed\na\ufffdb\n\ufffdc\ufffdd\ufffde\n"


def test_the_wake_carries_the_interface_language(home, monkeypatch):
    langs = []

    class Spy(Box):
        def send(self, to, body, sender=None, wake=False, system=False, lang=None):
            langs.append(lang)
            return super().send(to, body, sender=sender, wake=wake, system=system)
    monkeypatch.setattr(inbox, "language", lambda: "pl")
    spy = Spy(b"x\n")
    go(make(), spy)
    assert langs == ["pl"]


def test_a_system_sender_with_a_slash_is_refused(home):
    with pytest.raises(inbox.InboxError):
        inbox.send("s1/bob", "x", sender="s2/eve", system=True)


def test_cli_does_not_print_an_old_wake_failure_on_a_quiet_run(home, write_config, capsys, monkeypatch):
    from herdr_kit import cli
    write_config(PROJ.format(home=home) + WATCH)
    box = Box(b"x\n", b"x\n")
    box.send_result = "herdr: no such agent"
    real = watch.run
    monkeypatch.setattr(watch, "run", lambda w: real(w, send=box.send, execute=box.execute))
    cli.main(["watch", "run", "ci"])
    assert "wake failed" in capsys.readouterr().out
    cli.main(["watch", "run", "ci"])
    assert capsys.readouterr().out.strip() == "same"


def test_cli_watch_runs_with_a_missing_project_path(home, write_config, capsys, monkeypatch):
    from herdr_kit import cli
    write_config(PROJ.format(home=home / "nowhere") + WATCH)
    box = Box(b"x\n")
    real = watch.run
    monkeypatch.setattr(watch, "run", lambda w: real(w, send=box.send, execute=box.execute))
    cli.main(["watch", "run", "ci"])
    assert capsys.readouterr().out.strip() == "changed"


def test_watch_given_as_a_non_list_is_an_error(home, write_config):
    write_config("watch = 5\n" + PROJ.format(home=home))
    with pytest.raises(config.ConfigError) as e:
        config.load()
    assert "watch: use [[watch]] entries" in "\n".join(e.value.errors)
