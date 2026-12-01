# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""pools.py: the one place that answers pool questions (the wall, the caller, what an agent sees)."""
import os
import threading

import pytest

from herdr_kit import config, pools

MULTI = '''
[[profile]]
name = "w"
pool = "work"
env = { CLAUDE_CONFIG_DIR = "~/.cw" }
[[profile]]
name = "p"
pool = "private"
env = { CLAUDE_CONFIG_DIR = "~/.cp" }
[[profile]]
name = "w2"
pool = "work"
env = { CLAUDE_CONFIG_DIR = "~/.cw2" }
[[pool]]
name = "work"
sees = ["private"]
[[session]]
name = "sw"
profile = "w"
[[session]]
name = "sw2"
profile = "w2"
[[session]]
name = "sp"
profile = "p"
'''

SINGLE = '''
[[session]]
name = "a"
env = { CLAUDE_CONFIG_DIR = "~/.claude-a1" }
[[session]]
name = "b"
env = { CLAUDE_CONFIG_DIR = "~/.claude-b1" }
'''


@pytest.fixture
def multi(home, write_config):
    write_config(MULTI)
    return config.load(check_paths=False)


@pytest.fixture
def single(home, write_config):
    write_config(SINGLE)
    return config.load(check_paths=False)


def test_pool_of_and_multi(multi, single):
    assert pools.pool_of(multi, "sw") == "work" and pools.pool_of(multi, "sp") == "private"
    assert pools.pool_of(multi, "ghost") is None and pools.pool_of(multi, None) is None
    assert pools.multi(multi) is True and pools.multi(single) is False
    assert pools.pool_of(single, "a") == "default"


def test_pool_of_ignores_sessions_filtered_out_by_machine(home, write_config, monkeypatch):
    monkeypatch.delenv("HERDR_KIT_MACHINE_CONFIG", raising=False)
    mc = home / ".config" / "herdr-kit" / "machine.toml"
    mc.parent.mkdir(parents=True, exist_ok=True)
    mc.write_text('[machine]\nsessions = ["sw"]\n')
    write_config("version = 2\n" + MULTI)
    cfg = config.load(check_paths=False)
    assert [s.name for s in cfg.sessions] == ["sw"]
    assert pools.pool_of(cfg, "sw") == "work" and pools.pool_of(cfg, "sp") is None


def test_crossing_same_pool_is_allowed(multi):
    assert pools.crossing(multi, "sw", "sw2", "switch") is None


def test_crossing_different_pools_names_both_pools_and_the_key(multi):
    r = pools.crossing(multi, "sw", "sp", "handoff")
    assert r == ("handoff: sw is in pool work, sp is in pool private; "
                 "pools are walls, change profile.pool in the config to move a profile")


def test_crossing_unknown_party_is_refused_only_when_multi(multi, single):
    assert "unknown pool" in pools.crossing(multi, "sw", "ghost", "inbox")
    assert "unknown pool" in pools.crossing(multi, None, "sw", "inbox")
    assert pools.crossing(single, "a", "ghost", "inbox") is None
    assert pools.crossing(single, None, None, "inbox") is None
    assert pools.crossing(single, "a", "b", "inbox") is None


def test_caller_agent_human_unknown(multi, single):
    assert pools.caller(multi, {"HERDR_ENV": "1", "HERDR_SESSION": "sp"}) == ("agent", "sp", "private")
    assert pools.caller(multi, {}) == ("human", None, None)
    assert pools.caller(multi, {"HERDR_SESSION": "sp"}).kind == "human"      # no HERDR_ENV: not a pane
    # a pane of a session that is not in the config (or on another host)
    assert pools.caller(multi, {"HERDR_ENV": "1", "HERDR_SESSION": "ghost"}) == ("unknown", "ghost", None)
    assert pools.caller(multi, {"HERDR_ENV": "1"}) == ("unknown", None, None)
    assert pools.caller(single, {"HERDR_ENV": "1", "HERDR_SESSION": "ghost"}).kind == "unknown"


@pytest.fixture
def sock_env(make_socket):
    """`sock_env(tmp_path, session, ...)`: an environ of a pane, HERDR_SOCKET_PATH under
    `<tmp>/sessions/<session>/herdr.sock`, a real Unix socket when `exists`."""
    def make(tmp_path, session, claimed="__same__", exists=True, env="1"):
        sock = tmp_path / "sessions" / session / "herdr.sock"
        if exists:
            make_socket(sock)
        out = {"HERDR_ENV": env, "HERDR_SOCKET_PATH": str(sock)}
        if claimed is not None:
            out["HERDR_SESSION"] = session if claimed == "__same__" else claimed
        return out
    return make


def test_caller_is_unknown_when_the_socket_path_names_another_session(multi, tmp_path, sock_env):
    environ = {"HERDR_ENV": "1", "HERDR_SESSION": "sw", "HERDR_SOCKET_PATH": "/x/sessions/sp/herdr.sock"}
    assert pools.caller(multi, environ) == pools.Caller("unknown", "sw", None)
    # the same with a real socket file of the other session: the claimed session still disagrees with it
    environ = sock_env(tmp_path, "sp", claimed="sw")
    assert pools.caller(multi, environ) == pools.Caller("unknown", "sw", None)


@pytest.mark.parametrize("kind", ["file", "dir", "dangling"])
def test_caller_is_unknown_when_the_socket_path_is_not_a_socket(multi, tmp_path, sock_env, kind):
    """A regular file, a directory or a dangling link at the socket path is no Herdr socket (`exists` alone says yes to
    the first two)."""
    environ = sock_env(tmp_path / kind, "sw", exists=False)
    path = tmp_path / kind / "sessions" / "sw" / "herdr.sock"
    path.parent.mkdir(parents=True)
    if kind == "file":
        path.write_text("")
    elif kind == "dir":
        path.mkdir()
    else:
        path.symlink_to(tmp_path / "gone.sock")
    assert pools.caller(multi, environ) == pools.Caller("unknown", "sw", None)


@pytest.mark.parametrize("kind", ["link", "plain"])
def test_caller_is_an_agent_when_the_socket_path_is_a_socket_or_links_to_one(multi, tmp_path, sock_env, make_socket,
                                                                              kind):
    """A real Unix socket counts, and so does a link to one (`os.stat` follows links)."""
    environ = sock_env(tmp_path / kind, "sw", exists=kind == "plain")
    if kind == "link":
        link = tmp_path / kind / "sessions" / "sw" / "herdr.sock"
        link.parent.mkdir(parents=True)
        link.symlink_to(make_socket(tmp_path / "real" / "s.sock"))
    assert pools.caller(multi, environ) == pools.Caller("agent", "sw", "work")


def test_caller_is_unknown_when_the_socket_file_does_not_exist(multi, tmp_path, sock_env):
    environ = sock_env(tmp_path, "sw", exists=False)
    assert pools.caller(multi, environ) == pools.Caller("unknown", "sw", None)


def test_caller_uses_the_session_of_the_socket_when_env_session_is_missing(multi, tmp_path, sock_env):
    environ = sock_env(tmp_path, "sp", claimed=None)
    assert pools.caller(multi, environ) == pools.Caller("agent", "sp", "private")


def test_caller_without_any_session_source_is_unknown(multi):
    assert pools.caller(multi, {"HERDR_ENV": "1"}) == pools.Caller("unknown", None, None)
    assert pools.caller(multi, {"HERDR_ENV": "1", "HERDR_SESSION": ""}) == pools.Caller("unknown", None, None)


def test_caller_with_a_matching_socket_is_an_agent(multi, tmp_path, sock_env):
    environ = sock_env(tmp_path, "sw")
    assert pools.caller(multi, environ) == pools.Caller("agent", "sw", "work")
    # a human never has HERDR_ENV, whatever else is set
    assert pools.caller(multi, sock_env(tmp_path / "h", "sw", env="")).kind == "human"


def test_single_pool_caller_checks_do_not_change_results(single, tmp_path):
    ghost = {"HERDR_ENV": "1", "HERDR_SESSION": "ghost"}
    assert pools.caller(single, ghost).kind == "unknown"
    assert pools.sees(single, pools.caller(single, ghost), "default")       # `sees` ignores `unknown` on one pool
    liar = {"HERDR_ENV": "1", "HERDR_SESSION": "a", "HERDR_SOCKET_PATH": "/x/sessions/b/herdr.sock"}
    assert pools.caller(single, liar).kind == "unknown"
    assert pools.sees(single, pools.caller(single, liar), "default")
    assert pools.unknown_refusal(single, pools.caller(single, liar), "hk x") is None
    assert pools.caller(single, {}).kind == "human"


def test_caller_reads_os_environ_by_default(multi, monkeypatch):
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_SESSION", "sw")
    assert pools.caller(multi).pool == "work"


def test_sees_follows_the_pool_table_only(multi):
    human = pools.caller(multi, {})
    assert all(pools.sees(multi, human, p) for p in ("work", "private", "default"))
    work = pools.caller(multi, {"HERDR_ENV": "1", "HERDR_SESSION": "sw"})
    assert pools.sees(multi, work, "work")
    assert pools.sees(multi, work, "private")          # widened by [[pool]] sees
    assert not pools.sees(multi, work, "default")
    private = pools.caller(multi, {"HERDR_ENV": "1", "HERDR_SESSION": "sp"})
    assert pools.sees(multi, private, "private")
    assert not pools.sees(multi, private, "work")       # sees is not symmetric
    unknown = pools.caller(multi, {"HERDR_ENV": "1", "HERDR_SESSION": "ghost"})
    assert not any(pools.sees(multi, unknown, p) for p in ("work", "private", "default"))


def test_sees_unknown_is_allowed_on_a_single_pool_install(single):
    unknown = pools.caller(single, {"HERDR_ENV": "1", "HERDR_SESSION": "ghost"})
    assert pools.sees(single, unknown, "default")


def test_caller_without_a_config_is_a_human_or_unknown():
    assert pools.caller(None, {}) == pools.Caller("human", None, None)
    assert pools.caller(None, {"HERDR_ENV": "1", "HERDR_SESSION": "sw"}) == pools.Caller("unknown", "sw", None)
    assert pools.caller(None, {"HERDR_ENV": "1"}) == pools.Caller("unknown", None, None)
    assert pools.pool_of(None, "sw") is None


def lone(home, cfg_text=None, machine=None):
    d = home / ".config" / "herdr-kit"
    d.mkdir(parents=True, exist_ok=True)
    for name, text in (("config.toml", cfg_text), ("machine.toml", machine)):
        if text is not None:
            (d / name).write_text(text)
    return config.lone_default_pool()


def test_lone_default_pool_is_true_for_absent_files_and_a_plain_old_config(home):
    assert lone(home) is True
    assert lone(home, cfg_text=SINGLE) is True
    assert lone(home, cfg_text="this is = [not toml\nsessions = nope\n") is True      # a syntax error does not matter


@pytest.mark.parametrize("text", [
    '[[pool]]\nname = "work"\n',
    'profile = "x"\npool = "work"\n',
    'include = ["more.toml"]\n',
    '[[pool]\nname = "work"\nthis is not toml\n',
    'this is not toml but it mentions a pool\n',
])
def test_lone_default_pool_is_false_when_the_text_mentions_a_pool_or_an_include(home, text):
    assert lone(home, cfg_text=text) is False


def test_lone_default_pool_ignores_comments_and_reads_the_machine_layer(home):
    assert lone(home, cfg_text='# pool of the future\n[[session]]\nname = "a"  # include later\n') is True
    assert lone(home, cfg_text=SINGLE, machine='[[pool]]\nname = "x"\n') is False
    assert lone(home, cfg_text=SINGLE, machine="# nothing\n") is True


@pytest.mark.parametrize("text", [
    'note = """\n# pool\n"""\n',                                    # a multi-line string keeps its comments
    "note = '''\n# include\n'''\n",
    'label = "a # b"\npool = "work"\n',                             # the `#` is inside a quoted string: no comment
    'label = "#"\npool = "work"\n',
    '"pool" = "work"\n',                                            # a quoted key
    "'pool' = \"work\"\n",
    '[["pool"]]\nname = "work"\n',
    '"po\\u006fl" = "work"\n',                                      # an escape inside a quoted key hides the word
    '"\\U0000006Fpool" = "work"\n',
])
def test_lone_default_pool_fails_closed_on_what_the_text_probe_cannot_cut(home, text):
    assert lone(home, cfg_text=text) is False


@pytest.mark.parametrize("sep", ["\u2028", "\u2029", "\u0085", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\r"])
def test_lone_default_pool_fails_closed_on_a_line_separator_toml_does_not_know(home, sep):
    # str.splitlines() breaks at these, TOML does not: the quote state must not reset and cut the real `pool`
    text = f'profile = [{{name = "a", s = "x{sep}#", pool = "other"}}]\n[[session]]\nname = "w"\n'
    assert lone(home, cfg_text=text) is False


@pytest.mark.parametrize("text", [
    't = {a = "#", pool = "w"}\n',                                  # `pool` after a quoted `#` on the same line
    "t = {a = '#', pool = \"w\"}\n",
    'x = "a # b" ; pool = "w"\n',
    't = {a = "\\"#", pool = "w"}\n',                               # any backslash: not provably lone
    "name = 'C:\\dir'\n",
])
def test_lone_default_pool_keeps_the_quote_aware_cut_and_refuses_backslashes(home, text):
    assert lone(home, cfg_text=text) is False


def test_lone_default_pool_cuts_the_comment_but_not_a_quoted_hash_on_one_line(home):
    assert lone(home, cfg_text='t = {a = "#"}  # pool of the future\n') is True


def _lone_within(seconds=5):
    """`config.lone_default_pool()` run in a daemon thread: a missing guard blocks forever on a FIFO, and the test must
    fail instead of hanging the run (the daemon thread lets the process end)."""
    box = []
    t = threading.Thread(target=lambda: box.append(config.lone_default_pool()), daemon=True)
    t.start()
    t.join(seconds)
    assert not t.is_alive(), "lone_default_pool blocked (a FIFO or a device is read without a stat first)"
    return box[0]


def test_lone_default_pool_does_not_hang_on_a_fifo_or_read_a_device(home):
    d = home / ".config" / "herdr-kit"
    d.mkdir(parents=True)
    os.mkfifo(d / "config.toml")
    assert _lone_within() is False                                              # returns at once
    (d / "config.toml").unlink()
    (d / "config.toml").symlink_to("/dev/zero")
    assert _lone_within() is False
    (d / "config.toml").unlink()
    (d / "config.toml").symlink_to(d / "nowhere.toml")                          # dangling: absent, clean
    assert _lone_within() is True


def test_lone_default_pool_is_false_for_an_unreadable_machine_layer(home):
    (home / ".config" / "herdr-kit").mkdir(parents=True)
    (home / ".config" / "herdr-kit" / "machine.toml").mkdir()                   # a directory in its place
    assert lone(home, cfg_text=SINGLE) is False


def test_lone_default_pool_is_false_for_a_file_it_cannot_read(home):
    (home / ".config" / "herdr-kit" / "config.toml").mkdir(parents=True)        # a directory in its place
    assert config.lone_default_pool() is False
    assert config.lone_default_pool(home / "nowhere" / "config.toml") is True    # absent: clean
