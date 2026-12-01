# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

import subprocess

import pytest

from herdr_kit import herdr

PS = """\
    1   37 /sbin/launchd
37744   31 /home/user/.local/bin/herdr --session sess-a server
37800   31 /home/user/.local/bin/herdr --session sess-a
37900    4 /home/user/.local/bin/herdr --session sess-ab server
   12   31 herdr server
   13   31 /bin/notherdr --session sess-c server
"""


def ps_run(*outputs, rc=0, calls=None):
    """A fake subprocess.run that hands out the `ps` outputs in order."""
    seq = list(outputs)

    def run(cmd, **kw):
        if calls is not None:
            calls.append(cmd)
        return subprocess.CompletedProcess(cmd, rc, seq.pop(0) if len(seq) > 1 else seq[0], "")
    return run


def darwin():
    return "Darwin"


def test_finds_named_session():
    assert herdr.server_process("sess-a", PS) == (37744, 31)


def test_default_session_has_no_flag():
    assert herdr.server_process("default", PS) == (12, 31)


def test_prefix_session_not_matched():
    assert herdr.server_process("sess-a", "37900 4 /x/herdr --session sess-ab server\n") is None


def test_client_not_matched():
    assert herdr.server_process("sess-a", "37800 31 /x/herdr --session sess-a\n") is None


def test_other_binary_not_matched():
    assert herdr.server_process("sess-c", PS) is None


def test_not_darwin_is_none():
    calls = []
    assert herdr.server_priority("sess-a", run=ps_run(PS, calls=calls), system=lambda: "Linux") is None
    assert calls == []


@pytest.mark.parametrize("run", [
    lambda cmd, **kw: (_ for _ in ()).throw(OSError("no ps")),
    lambda cmd, **kw: (_ for _ in ()).throw(subprocess.TimeoutExpired(cmd, 5)),
    ps_run(PS, rc=1),
])
def test_ps_failure_is_none(run):
    assert herdr.server_priority("sess-a", run=run, system=darwin, sleep=lambda s: None) is None


def test_low_rechecked_and_recovered():
    slept = []
    low, ok = "5 4 /x/herdr --session s server\n", "5 31 /x/herdr --session s server\n"
    assert herdr.server_priority("s", run=ps_run(low, ok), system=darwin, sleep=slept.append) == (5, 31)
    assert slept == [1]


def test_low_confirmed():
    low = "5 4 /x/herdr --session s server\n"
    assert herdr.server_priority("s", run=ps_run(low, low), system=darwin, sleep=lambda s: None) == (5, 4)


def test_healthy_read_once():
    calls, slept = [], []
    assert herdr.server_priority("sess-a", run=ps_run(PS, calls=calls), system=darwin, sleep=slept.append) == (37744, 31)
    assert len(calls) == 1 and slept == []


def test_own_priority():
    assert herdr.own_priority(run=ps_run(" 31\n"), system=darwin) == 31
    assert herdr.own_priority(run=ps_run(" 31\n"), system=lambda: "Linux") is None
    assert herdr.own_priority(run=lambda cmd, **kw: (_ for _ in ()).throw(OSError()), system=darwin) is None


def test_low_then_failed_reread_keeps_the_low_reading():
    low = "5 4 /x/herdr --session s server\n"
    seq = [subprocess.CompletedProcess([], 0, low, ""), subprocess.CompletedProcess([], 1, "", "")]
    assert herdr.server_priority("s", run=lambda cmd, **kw: seq.pop(0), system=darwin, sleep=lambda s: None) == (5, 4)


def test_ps_is_actually_asked():
    calls = []
    herdr.server_priority("sess-a", run=ps_run(PS, rc=1, calls=calls), system=darwin, sleep=lambda s: None)
    assert calls and calls[0][:2] == ["ps", "-axo"]


def test_a_server_started_by_its_client_is_found_by_its_socket():
    """2026-10-30: `herdr --session sess-d` started its own server as a bare `herdr server` (the session in its
    environment), and doctor warned 'PRI not read' for a server at PRI 31. The pid holding the socket names it."""
    ps = "42070 31 /x/herdr server\n42053 31 /x/herdr --session sess-d\n"
    assert herdr.server_process("sess-d", ps, holders={42070}) == (42070, 31)
    assert herdr.server_process("sess-d", ps, holders={42053}) is None
    assert herdr.server_process("sess-d", ps) is None


def test_a_bare_server_of_another_session_is_not_the_default_one():
    assert herdr.server_process("default", "42070 31 /x/herdr server\n", holders=set()) is None
    assert herdr.server_process("default", "12 31 /x/herdr server\n", holders={12}) == (12, 31)


def test_server_priority_asks_lsof_who_holds_the_socket():
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        out = "42070\n" if cmd[0] == "lsof" else "42070 31 /x/herdr server\n"
        return subprocess.CompletedProcess(cmd, 0, out, "")
    assert herdr.server_priority("sess-d", run=run, system=darwin, sleep=lambda s: None,
                                 socket="/h/sessions/sess-d/herdr.sock") == (42070, 31)
    assert ["lsof", "-t", "--", "/h/sessions/sess-d/herdr.sock"] in calls


def test_server_priority_without_lsof_keeps_the_argv_match():
    def run(cmd, **kw):
        if cmd[0] == "lsof":
            raise OSError("no lsof")
        return subprocess.CompletedProcess(cmd, 0, PS, "")
    assert herdr.server_priority("sess-a", run=run, system=darwin, sleep=lambda s: None, socket="/s") == (37744, 31)


def lsof_run(lsof, ps="42070 31 /x/herdr server\n", calls=None):
    """A fake subprocess.run: `lsof` answers `lsof` (a CompletedProcess or an exception), `ps` answers `ps`."""
    def run(cmd, **kw):
        if calls is not None:
            calls.append(cmd[0])
        if cmd[0] == "lsof":
            if isinstance(lsof, Exception):
                raise lsof
            return lsof
        return subprocess.CompletedProcess(cmd, 0, ps, "")
    return run


@pytest.mark.parametrize("lsof", [
    subprocess.CompletedProcess([], 1, "", ""),             # nobody holds it, or a stale path
    subprocess.CompletedProcess([], 0, "", ""),
    subprocess.CompletedProcess([], 2, "junk", ""),
    subprocess.TimeoutExpired("lsof", 5),
])
def test_without_a_socket_holder_the_command_line_decides(lsof):
    """No answer from lsof is no answer: the default session's bare server is still found by its command line."""
    assert herdr.server_priority("default", run=lsof_run(lsof), system=darwin, sleep=lambda s: None,
                                 socket="/h/herdr.sock") == (42070, 31)


def test_one_of_several_socket_holders_is_the_server():
    run = lsof_run(subprocess.CompletedProcess([], 0, "42053\n42070\n", ""),
                   ps="42053 31 /x/herdr --session sess-d\n42070 31 /x/herdr server\n")
    assert herdr.server_priority("sess-d", run=run, system=darwin, sleep=lambda s: None, socket="/s") == (42070, 31)


def test_no_socket_no_lsof():
    calls = []
    herdr.server_priority("sess-a", run=lsof_run(None, ps=PS, calls=calls), system=darwin, sleep=lambda s: None)
    assert calls == ["ps"]


def test_a_named_server_is_found_with_holders_too():
    assert herdr.server_process("sess-a", PS, holders={1}) == (37744, 31)


def test_session_socket(monkeypatch):
    monkeypatch.setattr(herdr, "sessions", lambda: {"s": {"socket_path": "/h/s.sock"}, "t": {}})
    assert (herdr.session_socket("s"), herdr.session_socket("t"), herdr.session_socket("u")) == ("/h/s.sock", None, None)
    monkeypatch.setattr(herdr, "sessions", lambda: (_ for _ in ()).throw(herdr.HerdrError("no herdr")))
    assert herdr.session_socket("s") is None


def test_lsof_output_that_is_no_pid_is_ignored():
    run = lsof_run(subprocess.CompletedProcess([], 0, "²\n42070\n", ""))
    assert herdr.server_priority("sess-d", run=run, system=darwin, sleep=lambda s: None, socket="/s") == (42070, 31)
