# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The verdict ledger behind `text_from = "accepted"`: who may record a verdict, and when a PR's sha counts as
accepted. A local file is not proof against the user's own processes; these rules make a forgery deliberate."""
import json
import os
import multiprocessing
import subprocess

import pytest

from herdr_kit.rules import verdicts

A, B, C = "a" * 40, "b" * 40, "c" * 40
LINE = {A: 0, B: 1, C: 2}                     # A <- B <- C: each descends from the one before


def newer(a, b):
    return LINE[a] > LINE[b]


def rec(sha, verdict, by="hq:s-hq", authors=frozenset({"s-author"}), pr=7):
    verdicts.record("own/app", pr, sha, verdict, by, authors)


def test_no_veto_on_exact_sha_only(home):
    rec(A, "no-veto")
    assert verdicts.no_veto("own/app", 7, A, newer)
    assert not verdicts.no_veto("own/app", 7, B, newer)
    assert not verdicts.no_veto("own/app", 8, A, newer)
    assert not verdicts.no_veto("own/other", 7, A, newer)


def test_veto_is_sticky_for_the_pr(home):
    rec(A, "no-veto")
    rec(A, "veto", by="reviewer:s-reviewer")
    rec(A, "no-veto")                          # a later line on the same sha never erases the veto
    assert not verdicts.no_veto("own/app", 7, A, newer)


def test_veto_lifted_only_on_a_newer_sha(home):
    rec(A, "veto")
    rec(B, "no-veto", by="reviewer:s-reviewer")
    assert verdicts.no_veto("own/app", 7, B, newer)
    assert not verdicts.no_veto("own/app", 7, A, newer)


def test_vetoer_lifts_its_own_veto_on_a_newer_sha(home):
    rec(A, "veto")
    rec(B, "no-veto")
    assert verdicts.no_veto("own/app", 7, B, newer)


def test_no_veto_before_a_veto_does_not_lift_it(home):
    rec(B, "no-veto")
    rec(A, "veto")                             # B descends from A, but its no-veto came before the veto
    assert not verdicts.no_veto("own/app", 7, B, newer)


def test_author_cannot_accept_own_pr(home):
    with pytest.raises(ValueError, match="author"):
        rec(A, "no-veto", by="dev:s-author")


def test_pr_without_trailer_cannot_be_accepted(home):
    with pytest.raises(ValueError, match="Agent-Session"):
        rec(A, "no-veto", authors=frozenset())


def test_bad_sha_and_verdict_refused(home):
    with pytest.raises(ValueError, match="40 hex"):
        rec("abc", "no-veto")
    with pytest.raises(ValueError, match="no-veto"):
        rec(A, "lgtm")


def test_repo_is_owner_slash_name(home):
    with pytest.raises(ValueError, match="owner/name"):
        verdicts.record("app", 7, A, "no-veto", "hq:s", frozenset({"x"}))


def _many(home_dir, tag):
    import os
    os.environ["XDG_STATE_HOME"] = home_dir
    for i in range(50):
        verdicts.record("own/app", i, A, "no-veto", f"{tag}:s-{tag}", frozenset({"s-author"}))


def test_parallel_records_keep_every_line(home, tmp_path):
    state = str(tmp_path / ".local" / "state")
    ps = [multiprocessing.get_context("spawn").Process(target=_many, args=(state, t)) for t in ("x", "y")]
    for p in ps:
        p.start()
    for p in ps:
        p.join()
    lines = verdicts.ledger_path().read_text().splitlines()
    assert len(lines) == 100 and all(json.loads(x)["verdict"] == "no-veto" for x in lines)


def test_authors_are_every_trailer_of_body_and_commits():
    pr = {"body": "text\n\nAgent-Session: sess-a/s-1\n",
          "commits": [{"messageBody": "fix\n\nAgent-Session: sess-b/s-2"}, {"messageBody": "no trailer"},
                      {"messageBody": "Agent-Session: s-3\nSigned-off-by: x"}]}
    assert verdicts.authors_of(pr) == frozenset({"s-1", "s-2", "s-3"})


# The caller's identity: the reviewer whose agent process (its pane's foreground process group) is an ancestor.

AGENTS = [{"name": "hq", "pane_id": "w1:p1", "agent_session": {"value": "s-hq"}},
          {"name": "dev", "pane_id": "w3:p2", "agent_session": {"value": "s-dev"}}]
PGID = {"w1:p1": 12, "w3:p2": 22}


def identity(chain, reviewers=("hq",)):
    return verdicts.caller_identity(reviewers, ancestors=lambda: chain, agents=lambda: AGENTS,
                                    pane_pgid=PGID.get)


def test_caller_under_a_reviewer_agent_is_identified():
    assert identity([(30, "python3"), (20, "zsh"), (12, "claude"), (11, "zsh"), (10, "herdr")]) == "hq:s-hq"


def test_non_reviewer_pane_is_refused():
    with pytest.raises(ValueError, match="reviewer"):
        identity([(30, "python3"), (22, "claude"), (21, "zsh"), (10, "herdr")])


def test_caller_outside_herdr_pane_is_refused():
    with pytest.raises(ValueError, match="reviewer"):
        identity([(30, "python3"), (20, "zsh"), (1, "launchd")])


def test_no_reviewers_configured_refuses_everyone():
    with pytest.raises(ValueError, match="none configured"):
        identity([(12, "claude")], reviewers=())


def test_ancestors_of_this_process_reach_pid_1():
    chain = verdicts.process_ancestors()
    assert chain and chain[-1][0] == 1 and all(isinstance(c, str) for _, c in chain)


def test_newer_than_uses_git_ancestry(tmp_path):
    r = tmp_path / "r"
    subprocess.run(["git", "init", "-q", str(r)], check=True)
    shas = []
    for i in range(2):
        subprocess.run(["git", "-C", str(r), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q",
                        "--allow-empty", "-m", str(i)], check=True)
        shas.append(subprocess.run(["git", "-C", str(r), "rev-parse", "HEAD"], capture_output=True, text=True,
                                   check=True).stdout.strip())
    newer_than = verdicts.git_newer_than(r)
    assert newer_than(shas[1], shas[0]) and not newer_than(shas[0], shas[1]) and not newer_than(shas[0], shas[0])
    assert not newer_than("d" * 40, shas[0])


def _checkout(tmp_path, write_config):
    r = tmp_path / "app"
    subprocess.run(["git", "init", "-q", str(r)], check=True)
    subprocess.run(["git", "-C", str(r), "remote", "add", "origin", "git@github.com:own/app.git"], check=True)
    for i in range(2):
        subprocess.run(["git", "-C", str(r), "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q",
                        "--allow-empty", "-m", str(i)], check=True)
    shas = subprocess.run(["git", "-C", str(r), "rev-list", "--reverse", "HEAD"], capture_output=True, text=True,
                          check=True).stdout.split()
    write_config('[[session]]\nname = "one"\nprojects = []\n[[rules.repo]]\n'
                 f'path = "{r}"\ntext_from = "accepted"\naccepted = "command:x"\nreviewers = ["hq"]\n')
    return r, shas


def run(args):
    from herdr_kit import cli
    try:
        cli.main(args)
    except SystemExit as e:
        return e.code
    return 0


def test_cli_record_then_verdict(home, write_config, tmp_path, monkeypatch, capsys):
    r, (old, new) = _checkout(tmp_path, write_config)
    monkeypatch.setattr(verdicts, "caller_identity", lambda reviewers: "hq:s-hq" if reviewers == ("hq",) else 1 / 0)
    monkeypatch.setattr(verdicts, "_gh_pr", lambda name, pr: {"body": "Agent-Session: sess-a/s-dev", "commits": []})
    assert run(["rules", "record", str(r), "7", old, "veto"]) == 0
    assert "recorded veto on own/app#7" in capsys.readouterr().out
    assert run(["rules", "verdict", str(r), "7", old]) == 1
    assert run(["rules", "record", str(r), "7", new, "no-veto"]) == 0
    assert run(["rules", "verdict", str(r), "7", new]) == 0
    assert run(["rules", "verdict", str(r), "7", "zz"]) == 1


def test_cli_record_refusal_is_one_line_exit_2(home, write_config, tmp_path, monkeypatch, capsys):
    r, (old, _new) = _checkout(tmp_path, write_config)

    def refuse(reviewers):
        raise ValueError("not run from the session of a reviewer")
    monkeypatch.setattr(verdicts, "caller_identity", refuse)
    assert run(["rules", "record", str(r), "7", old, "no-veto"]) == 2
    assert capsys.readouterr().err.strip() == "hk rules record: not run from the session of a reviewer"


def test_vetoed_sha_never_returns(home):
    rec(A, "no-veto")
    rec(A, "veto", by="reviewer:s-reviewer")
    rec(B, "no-veto")
    assert verdicts.no_veto("own/app", 7, B, newer)
    assert not verdicts.no_veto("own/app", 7, A, newer)      # force-pushed back to the vetoed sha


def test_only_reviewers_lines_accept(home):
    rec(A, "no-veto", by="intruder:s-x")
    assert not verdicts.no_veto("own/app", 7, A, newer, reviewers=("hq",))
    rec(A, "no-veto", by="hq:s-hq")
    assert verdicts.no_veto("own/app", 7, A, newer, reviewers=("hq",))


def test_identity_tools_never_come_from_path(home, monkeypatch, tmp_path):
    fake = tmp_path / "bin"
    fake.mkdir()
    for n in ("herdr", "ps", "gh", "git"):
        (fake / n).write_text("#!/bin/sh\nexit 0\n")
        (fake / n).chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake}:/usr/bin:/bin")
    monkeypatch.setenv("HERDR_BIN_PATH", str(fake / "herdr"))
    for n in ("herdr", "ps", "gh", "git"):
        p = verdicts.tool(n)
        assert p is None or not p.startswith(str(fake)), (n, p)


def test_system_tools_only_from_root_dirs():
    assert verdicts.tool("ps") in ("/bin/ps", "/usr/bin/ps")
    assert verdicts.tool("git") in ("/usr/bin/git", "/bin/git")


def test_a_second_herdr_refuses(monkeypatch, tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    for d in (a, b):
        d.mkdir()
        (d / "herdr").write_text("#!/bin/sh\n")
        (d / "herdr").chmod(0o755)
    monkeypatch.setattr(verdicts, "USER_DIRS", (str(a), str(b)))
    with pytest.raises(ValueError, match="more than one"):
        verdicts._tool("herdr")


def test_identity_calls_drop_the_callers_herdr_and_git_env(monkeypatch):
    monkeypatch.setenv("HERDR_SOCKET_PATH", "/tmp/fake.sock")
    monkeypatch.setenv("GIT_DIR", "/tmp/x")
    monkeypatch.setenv("GH_HOST", "evil.example")
    env = verdicts.clean_env(session="one")
    assert env["HERDR_SESSION"] == "one"
    assert not {"HERDR_SOCKET_PATH", "GIT_DIR", "GH_HOST"} & set(env)


def test_identity_env_is_an_allowlist(monkeypatch, tmp_path):
    import pwd
    for k in ("HOME", "XDG_CONFIG_HOME", "DEVELOPER_DIR", "HERDR_CONFIG_PATH", "GH_CONFIG_DIR"):
        monkeypatch.setenv(k, str(tmp_path))
    env = verdicts.clean_env(session="one")
    home = pwd.getpwuid(os.getuid()).pw_dir
    assert env["HOME"] == home and env["PATH"] == "/usr/bin:/bin" and env["HERDR_SESSION"] == "one"
    assert not {"XDG_CONFIG_HOME", "DEVELOPER_DIR", "HERDR_CONFIG_PATH", "GH_CONFIG_DIR"} & set(env)


def test_user_dirs_from_the_password_database(monkeypatch, tmp_path):
    fake = tmp_path / ".local" / "bin"
    fake.mkdir(parents=True)
    (fake / "herdr").write_text("#!/bin/sh\n")
    (fake / "herdr").chmod(0o755)
    monkeypatch.setenv("HOME", str(tmp_path))
    assert all(not p.startswith(str(tmp_path)) for p in verdicts._candidates("herdr"))
