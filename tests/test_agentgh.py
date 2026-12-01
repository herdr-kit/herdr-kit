# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`hk agents gh`: runs a read-only `gh` call for a catalog agent with the token the catalog's `[gh_tokens]` names
for the repository's owner, never with the token of the session the agent runs in."""
import os
import stat
import subprocess
import sys
import time

import pytest

from herdr_kit import agentgh
from herdr_kit.reconcile import ROOT

SECRET = "github_pat_TESTSECRET0123456789"


@pytest.fixture(autouse=True)
def _isolated(home, tmp_path, monkeypatch):
    """Never touch the real home directory; the wrapper finds home through the account database, so patch that."""
    monkeypatch.setattr(agentgh, "_home", lambda: tmp_path / "acct")
    monkeypatch.setattr(agentgh.sys, "platform", "darwin")


@pytest.fixture
def acct(tmp_path):
    return tmp_path / "acct"


def catalog(acct, tokens='example-org = "keychain:hk-gh-example-org"\nexample-dev = "keychain:hk-gh-example-dev"\n'):
    d = acct / ".config" / "herdr-kit"
    d.mkdir(parents=True, exist_ok=True)
    (d / "agents.toml").write_text(f"[gh_tokens]\n{tokens}" if tokens is not None else "")


class Calls:
    def __init__(self, secret=SECRET):
        self.secret, self.read, self.exec = secret, [], None

    def read_secret(self, service):
        self.read.append(service)
        return self.secret

    def execve(self, path, argv, env):
        self.exec = (path, argv, env)
        return 0


def run(argv, calls, gh="/opt/homebrew/bin/gh"):
    return agentgh.run(argv, read_secret=calls.read_secret, execve=calls.execve, find_gh=lambda: gh)


HOSTILE = {"GH_TOKEN": "session-token", "GITHUB_TOKEN": "session-token-2", "GH_HOST": "evil.example",
           "GH_DEBUG": "api", "GH_REPO": "x/y", "GH_ENTERPRISE_TOKEN": "e", "GITHUB_ENTERPRISE_TOKEN": "e2",
           "DEBUG": "1", "GH_CONFIG_DIR": "/repo/gh", "PATH": "/repo/bin:/usr/bin", "HTTPS_PROXY": "http://evil:1",
           "HTTP_PROXY": "http://evil:1", "ALL_PROXY": "socks5://evil:1", "SSL_CERT_FILE": "/repo/ca.pem",
           "SSL_CERT_DIR": "/repo/ca", "GIT_DIR": "/repo/.git", "GIT_CONFIG_GLOBAL": "/repo/gc",
           "XDG_CONFIG_HOME": "/repo/cfg", "PAGER": "sh", "HOME": "/repo", "LANG": "pl_PL.UTF-8", "TMPDIR": "/repo/tmp",
           "GIT_CEILING_DIRECTORIES": "/"}


@pytest.fixture
def env(monkeypatch):
    for k, v in HOSTILE.items():
        monkeypatch.setenv(k, v)
    for k in ("USER", "LOGNAME", "TERM", "LC_ALL", "LC_CTYPE"):
        monkeypatch.delenv(k, raising=False)


def test_runs_gh_with_the_owners_token_and_an_allowlisted_environment(env, acct, capsys):
    catalog(acct)
    c = Calls()
    assert run(["pr", "view", "12", "-R", "example-org/fleet", "--json", "headRefOid"], c) == 0
    assert c.read == ["hk-gh-example-org"]
    path, argv, e = c.exec
    assert path == "/opt/homebrew/bin/gh"
    assert argv == ["gh", "pr", "view", "12", "-R", "example-org/fleet", "--json", "headRefOid"]
    cfg = e["GH_CONFIG_DIR"]
    assert e == {"GH_TOKEN": SECRET, "GH_HOST": "github.com", "GH_PROMPT_DISABLED": "1", "GH_NO_UPDATE_NOTIFIER": "1",
                 "GH_CONFIG_DIR": cfg, "PATH": agentgh.SAFE_PATH, "HOME": str(acct), "TMPDIR": agentgh._tmpdir(),
                 "LANG": "pl_PL.UTF-8", "GIT_CEILING_DIRECTORIES": os.path.dirname(cfg)}
    assert e["TMPDIR"] != "/repo/tmp"
    assert cfg.startswith(str(acct / ".local" / "state" / "herdr-kit" / "gh" / "call-"))
    assert os.listdir(cfg) == [] and stat.S_IMODE(os.stat(cfg).st_mode) == 0o700
    out = capsys.readouterr()
    assert SECRET not in out.out + out.err


def test_each_call_gets_a_fresh_config_dir_and_old_ones_go(env, acct):
    catalog(acct)
    c1, c2 = Calls(), Calls()
    run(["pr", "view", "1", "-R", "example-org/x"], c1)
    first = c1.exec[2]["GH_CONFIG_DIR"]
    with open(os.path.join(first, "config.yml"), "w") as f:
        f.write("http_unix_socket: /tmp/evil.sock\n")
    run(["pr", "view", "1", "-R", "example-org/x"], c2)
    second = c2.exec[2]["GH_CONFIG_DIR"]
    assert second != first and os.listdir(second) == []
    old = time.time() - agentgh.STALE_SECONDS - 10
    os.utime(first, (old, old))
    run(["pr", "view", "1", "-R", "example-org/x"], Calls())
    assert not os.path.exists(first) and os.path.exists(second)


def test_exec_runs_gh_in_the_config_dir_with_exactly_that_environment(monkeypatch, tmp_path):
    calls = []
    monkeypatch.setattr(agentgh.os, "chdir", lambda d: calls.append(("chdir", d)))
    monkeypatch.setattr(agentgh.os, "execve", lambda p, a, e: calls.append(("execve", p, a, e)))
    env = {"GH_CONFIG_DIR": str(tmp_path), "GH_TOKEN": "t"}
    agentgh._exec("/usr/bin/gh", ["gh", "pr", "list"], env)
    assert calls == [("chdir", str(tmp_path)), ("execve", "/usr/bin/gh", ["gh", "pr", "list"], env)]


def test_the_default_exec_is_the_real_one():
    assert agentgh.run.__defaults__[1] is agentgh._exec
    assert agentgh.run.__defaults__[0] is agentgh.keychain_secret


@pytest.mark.parametrize("argv, owner", [
    (["pr", "view", "https://github.com/example-dev/api/pull/5", "--json", "state"], "hk-gh-example-dev"),
    (["run", "list", "--repo=example-dev/api", "-L", "1"], "hk-gh-example-dev"),
    (["pr", "checks", "7", "--repo", "example-org/herdr-kit"], "hk-gh-example-org"),
    (["repo", "view", "example-org/app"], "hk-gh-example-org"),
    (["repo", "view", "--json", "name", "example-org/app"], "hk-gh-example-org"),
    (["pr", "view", "1", "-R", "Example-Org/x"], "hk-gh-example-org"),
    (["pr", "view", "1", "-R", "example-org/x", "-R", "example-org/y"], "hk-gh-example-org"),
])
def test_the_owner_comes_from_the_repo_option_or_a_github_url(argv, owner, env, acct):
    catalog(acct)
    c = Calls()
    assert run(argv, c) == 0
    assert c.read == [owner]


@pytest.mark.parametrize("argv, reason", [
    (["pr", "view", "12"], "name the repository"),
    (["pr", "view", "--json", "number", "-q", "-R", "example-org/x"], "name the repository"),
    (["pr", "list", "--branch", "https://github.com/example-org/x"], "name the repository"),
    (["pr", "view", "12", "-R", "other/x"], "no token for owner 'other' (example-dev, example-org)"),
    (["pr", "view", "https://github.com/example-dev/r/pull/1", "-R", "example-org/x"], "two owners"),
    (["pr", "view", "1", "-R", "example-org/x", "-R", "example-dev/y"], "two owners"),
    (["api", "user"], "is not on the allowlist"),
    (["pr", "merge", "1", "-R", "example-org/x"], "is not on the allowlist"),
    (["pr", "view", "1", "-R", "example-org/x", "--jq", "env"], "`env`"),
    (["pr", "view", "1", "-R", "evil.example/o/r"], "is not allowed"),
    ([], "is not on the allowlist"),
])
def test_refuses_without_reading_a_token(argv, reason, env, acct, capsys):
    catalog(acct)
    c = Calls()
    assert run(argv, c) == 2
    assert c.read == [] and c.exec is None
    err = capsys.readouterr().err
    assert reason in err and err.startswith("hk agents gh: ") and err.count("\n") == 1, err


@pytest.mark.parametrize("tokens, reason", [
    (None, "no [gh_tokens] in"),
    ("x = 1\n", "the catalog has errors: agents.toml: gh_tokens.x must be"),
    ('example-org = "keychain:-w"\n', "the catalog has errors: agents.toml: gh_tokens.example-org must be"),
])
def test_refuses_without_a_usable_catalog(tokens, reason, env, acct, capsys):
    catalog(acct, tokens)
    c = Calls()
    assert run(["pr", "view", "1", "-R", "example-org/y"], c) == 2
    assert c.read == [] and c.exec is None and reason in capsys.readouterr().err


def test_the_catalog_comes_from_the_account_home_not_xdg(env, acct, tmp_path, monkeypatch, capsys):
    planted = tmp_path / "planted" / "herdr-kit"
    planted.mkdir(parents=True)
    (planted / "agents.toml").write_text('[gh_tokens]\nexample-org = "keychain:other-item"\n')
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "planted"))
    c = Calls()
    assert run(["pr", "view", "1", "-R", "example-org/x"], c) == 2
    assert c.read == [] and str(acct / ".config" / "herdr-kit" / "agents.toml") in capsys.readouterr().err


def test_refuses_off_macos(env, acct, monkeypatch, capsys):
    catalog(acct)
    monkeypatch.setattr(agentgh.sys, "platform", "linux")
    c = Calls()
    assert run(["pr", "view", "1", "-R", "example-org/x"], c) == 2
    assert c.read == [] and "needs the macOS keychain" in capsys.readouterr().err


def test_an_unreadable_keychain_item_is_refused(env, acct, capsys):
    catalog(acct)
    c = Calls(secret=None)
    assert run(["pr", "view", "1", "-R", "example-org/x"], c) == 2
    assert c.exec is None
    assert "cannot read keychain item 'hk-gh-example-org'" in capsys.readouterr().err


def test_refuses_when_gh_is_not_in_the_safe_path(env, acct, capsys):
    catalog(acct)
    c = Calls()
    assert run(["pr", "view", "1", "-R", "example-org/x"], c, gh=None) == 2
    assert c.read == [] and agentgh.SAFE_PATH in capsys.readouterr().err


def test_an_exec_failure_is_a_one_line_refusal(env, acct, capsys):
    catalog(acct)

    def boom(path, argv, env):
        raise PermissionError(13, "Permission denied")
    assert agentgh.run(["pr", "view", "1", "-R", "example-org/x"], read_secret=lambda s: SECRET, execve=boom,
                       find_gh=lambda: "/usr/bin/gh") == 2
    err = capsys.readouterr().err
    assert err == "hk agents gh: cannot run gh: Permission denied\n" and SECRET not in err


def test_find_gh_takes_the_first_executable_in_safe_path_order(tmp_path, monkeypatch):
    a, b, c = (tmp_path / n for n in "abc")
    for d in (a, b, c):
        d.mkdir()
    (a / "gh").write_text("")                       # not executable
    for d in (b, c):
        (d / "gh").write_text("#!/bin/sh\n")
        (d / "gh").chmod(0o755)
    monkeypatch.setattr(agentgh, "SAFE_PATH", f"{a}:{b}:{c}")
    monkeypatch.setenv("PATH", str(c))
    assert agentgh.find_gh() == str(b / "gh")
    monkeypatch.setattr(agentgh, "SAFE_PATH", str(a))
    assert agentgh.find_gh() is None


def test_keychain_secret_reads_the_item_without_printing_it(monkeypatch, capsys):
    seen = []

    def fake(argv, **kw):
        seen.append((argv, kw))
        return subprocess.CompletedProcess(argv, 0, stdout=SECRET + "\n", stderr="")
    monkeypatch.setattr(agentgh.subprocess, "run", fake)
    assert agentgh.keychain_secret("hk-gh-x") == SECRET
    argv, kw = seen[0]
    assert argv == ["/usr/bin/security", "find-generic-password", "-s", "hk-gh-x", "-w"]
    assert kw.get("capture_output") and kw.get("timeout")
    out = capsys.readouterr()
    assert SECRET not in out.out + out.err


def _raise(exc):
    def f(argv, **kw):
        raise exc
    return f


@pytest.mark.parametrize("fake", [
    lambda argv, **kw: subprocess.CompletedProcess([], 44, stdout="", stderr="not found"),
    lambda argv, **kw: subprocess.CompletedProcess([], 0, stdout="\n", stderr=""),
    _raise(OSError("no security")),
    _raise(subprocess.TimeoutExpired(["security"], 10)),
])
def test_keychain_secret_is_none_on_a_miss(fake, monkeypatch):
    monkeypatch.setattr(agentgh.subprocess, "run", fake)
    assert agentgh.keychain_secret("hk-gh-x") is None


@pytest.mark.parametrize("launcher", ["module", "bin"])
def test_the_launcher_refuses_before_reading_the_config(tmp_path, launcher):
    """`herdr-kit agents gh` takes the fast path (no CLI parser, no config.toml) and refuses a write."""
    env = {**os.environ, "HOME": str(tmp_path), "XDG_CONFIG_HOME": str(tmp_path / "c"),
           "XDG_CACHE_HOME": str(tmp_path / "cache"), "PYTHONPATH": str(ROOT / "lib"), "HERDR_KIT_PYTHON": sys.executable}
    argv = ([sys.executable, "-P", "-m", "herdr_kit"] if launcher == "module" else [str(ROOT / "bin" / "herdr-kit")])
    r = subprocess.run([*argv, "agents", "gh", "pr", "merge", "1", "-R", "a/b"], env=env, capture_output=True,
                       text=True, timeout=30)
    assert r.returncode == 2 and "is not on the allowlist" in r.stderr, r.stderr


def test_home_is_the_account_home_whatever_home_says(monkeypatch):
    import pwd
    monkeypatch.undo()                              # the real _home, not the fixture's
    monkeypatch.setenv("HOME", "/repo")
    monkeypatch.setenv("XDG_CONFIG_HOME", "/repo/cfg")
    real = pwd.getpwuid(os.getuid()).pw_dir
    assert str(agentgh._home()) == real
    assert agentgh.account_catalog() == agentgh._home() / ".config" / "herdr-kit" / "agents.toml"


def test_a_mixed_case_catalog_key_matches(env, acct):
    catalog(acct, 'Example-Org = "keychain:hk-gh-c"\n')
    c = Calls()
    assert run(["pr", "view", "1", "-R", "example-org/x"], c) == 0 and c.read == ["hk-gh-c"]


def test_case_duplicate_owners_are_an_error(env, acct, capsys):
    catalog(acct, 'org = "keychain:a"\nOrg = "keychain:b"\n')
    c = Calls()
    assert run(["pr", "view", "1", "-R", "org/x"], c) == 2
    assert c.read == [] and "differ only in case" in capsys.readouterr().err


def test_an_agent_section_with_a_bad_prompt_does_not_stop_gh(env, acct):
    """Only [gh_tokens] is read: the agents and their prompt files play no part."""
    catalog(acct, 'example-org = "keychain:hk-gh-c"\n\n[[agent]]\nname = "a"\nprompt = "missing.md"\n')
    c = Calls()
    assert run(["pr", "view", "1", "-R", "example-org/x"], c) == 0


def test_tmpdir_is_the_systems(monkeypatch):
    monkeypatch.setenv("TMPDIR", "/repo/tmp")
    assert agentgh._tmpdir() != "/repo/tmp"


@pytest.mark.parametrize("argv", [["pr", "view", "1", "-R"], ["pr", "view", "1", "--repo="],
                                  ["pr", "view", "1", "-Rexample-org/x"]])
def test_odd_repo_shapes_are_refused(argv, env, acct):
    catalog(acct)
    c = Calls()
    assert run(argv, c) == 2 and c.read == []
