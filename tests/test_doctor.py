# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`hk doctor`: component states (ok / optional / warn / fail), levels, exit code and --json."""
import json
import os
import re
import subprocess
import sys

import pytest

import public_tokens
from herdr_kit import cli, compact, doctor, inbox


@pytest.fixture
def env(home, write_config, fake_herdr, monkeypatch):
    """Hermetic doctor: a PATH holding only python3 (plus the fake tools a test adds), Herdr 0.9.3 linked."""
    bindir = home / "bin"
    bindir.mkdir()
    (bindir / "python3").symlink_to(sys.executable)
    monkeypatch.setenv("PATH", str(bindir))
    monkeypatch.setenv("SHELL", "/bin/zsh")
    monkeypatch.setattr(doctor.herdr, "version", lambda: (0, 9, 3))
    monkeypatch.setattr(doctor.setup, "plugin_status", lambda: "linked")
    monkeypatch.setattr(compact, "service_state", lambda: "missing")
    monkeypatch.setattr(compact, "watchdog_problem", lambda cfg: None)
    records = home / "records"

    class Env:
        def config(self, body=""):
            write_config(f'[defaults]\nagent = "none"\n[context]\nstate_dir = "{records}"\n{body}')

        def tool(self, name):
            p = bindir / name
            p.write_text("#!/bin/sh\nexit 0\n")
            p.chmod(0o755)

        def records(self, **by_session):
            records.mkdir(exist_ok=True)
            for s, n in by_session.items():
                for i in range(n):
                    (records / f"{s}-{i}.json").write_text(json.dumps({"schema": 1, "herdr": {"session": s, "pane": f"p{i}"}}))

        def run(self, capsys, **kw):
            code = doctor.run(**kw)
            return code, capsys.readouterr().out

        def json(self, capsys):
            code = doctor.run(as_json=True)
            out = capsys.readouterr().out
            report = json.loads(out)
            assert report["exit_code"] == code
            return report, {c["id"]: c for c in report["checks"]}
    e = Env()
    e.config()
    return e


def test_missing_git_is_a_warning_not_a_failure(env, capsys):
    code, out = env.run(capsys)
    assert "  ! git not found" in out and "unlocks: hk update, auto-update and hk compact install --release" in out
    assert "✗" not in out and code == 0
    report, by = env.json(capsys)
    assert by["git"]["state"] == "warn" and report["level"]["id"] == "P1"


def test_git_present(env, capsys):
    env.tool("git")
    _, by = env.json(capsys)
    assert by["git"]["state"] == "ok" and by["git"]["fix"] == ""


def test_not_a_git_checkout_is_a_warning(env, capsys, monkeypatch, tmp_path):
    monkeypatch.setattr(doctor, "ROOT", tmp_path / "unpacked")
    code, out = env.run(capsys)
    assert "is not a git checkout" in out and "reinstall with install.sh" in out and code == 0


def test_missing_herdr_fails_the_core(env, capsys, monkeypatch):
    monkeypatch.setattr(doctor.herdr, "version", lambda: None)
    code, out = env.run(capsys)
    assert "  ✗ herdr not found" in out and code == 1
    assert "Level: P0 preview" in out and "next: P1 workspaces needs: herdr not found" in out


def test_old_herdr_fails(env, capsys, monkeypatch):
    monkeypatch.setattr(doctor.herdr, "version", lambda: (0, 9, 2))
    report, by = env.json(capsys)
    assert by["herdr"]["state"] == "fail" and report["exit_code"] == 1


def test_unlinked_plugin_keeps_level_p0(env, capsys, monkeypatch):
    monkeypatch.setattr(doctor.setup, "plugin_status", lambda: "missing")
    report, by = env.json(capsys)
    assert by["herdr_plugin"]["state"] == "fail"
    assert report["level"]["id"] == "P0" and report["level"]["next"]["needs"] == ["herdr_plugin"]


def test_doctor_agent_catalog_drift(env, capsys, home, write_config):
    from herdr_kit import agentcatalog
    _, by = env.json(capsys)
    assert not any(k.startswith("agent_catalog") for k in by)
    bodies = agentcatalog.config.config_dir() / "agents"
    bodies.mkdir(parents=True)
    (bodies / "r.md").write_text("Body\n")
    cat = agentcatalog.path()
    cat.write_text('[[agent]]\nname = "reviewer"\ndescription = "d"\nprompt = "r.md"\n'
                   f'[[target]]\nname = "demo-project"\ndir = "{home / "proj"}"\nagents = ["reviewer"]\n')
    code, out = env.run(capsys)
    assert "  - agent catalog: 1 staged definition(s) not copied into the projects" in out   # info, not a warning
    assert "  ! agent catalog" not in out
    assert "→ hk agents status" in out
    (home / "proj").mkdir()
    cat.write_text(cat.read_text() + "direct = true\n")
    code, out = env.run(capsys)
    assert "  ! agent catalog: 1 definition(s) differ from the projects" in out
    cat.write_text("[[agent]]\nname = 'Bad Name'\n")
    code, out = env.run(capsys)
    assert out.count("agent catalog") == 1 and "Bad Name" in out
    write_config("[defaults\n")   # a broken config.toml does not hide the catalog line
    code, out = env.run(capsys)
    assert "agent catalog" in out


def test_config_error_fails(env, capsys, write_config):
    write_config("[defaults\n")
    code, out = env.run(capsys)
    assert "✗ config" in out and code == 1


def test_level_p1_names_what_p2_needs(env, capsys):
    code, out = env.run(capsys)
    assert "Level: P1 workspaces" in out
    assert "next: P2 solo with compact needs: compact: off ([compact] enabled = false)" in out
    assert "  - compact: off" in out and "P4 team: not detectable yet" in out and "P5 signals: none" in out
    assert "optional component(s) not set up" in out and code == 0


def test_compact_on_but_service_missing_is_a_warning(env, capsys, monkeypatch):
    monkeypatch.setattr(doctor.platform, "system", lambda: "Darwin")
    env.config("[compact]\nenabled = true\n")
    code, out = env.run(capsys)
    assert "  ! compact service (launchd): missing" in out and "herdr-kit compact install" in out
    assert "Level: P1" in out and code == 0


def test_focus_idle_minutes_needs_an_input_reading(env, capsys, monkeypatch):
    monkeypatch.setattr(compact, "service_state", lambda: "running")
    env.config("[compact]\nenabled = true\nfocus_idle_minutes = 15\n")
    for idle, state in ((None, "warn"), (3.5, "ok")):
        monkeypatch.setattr(compact, "input_idle_seconds", lambda idle=idle: idle)
        report, by = env.json(capsys)
        assert by["compact_focus_idle"]["state"] == state
    env.config("[compact]\nenabled = true\n")
    report, by = env.json(capsys)
    assert "compact_focus_idle" not in by


def test_level_p2_and_records_missing_warn_when_compact_is_on(env, capsys, monkeypatch):
    monkeypatch.setattr(doctor.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(compact, "service_state", lambda: "running")
    env.config("[compact]\nenabled = true\n")
    report, by = env.json(capsys)
    assert report["level"]["id"] == "P2" and by["compact"]["state"] == "ok"
    assert by["context_records"]["state"] == "warn" and "context-steward-plugin" in by["context_records"]["fix"]
    assert not public_tokens.pattern("org-name").search(by["context_records"]["fix"]) and "docs/context-records.md" in by["context_records"]["fix"]


def test_records_missing_are_optional_without_compact(env, capsys):
    _, by = env.json(capsys)
    assert by["context_records"]["state"] == "optional"


def test_level_p3_with_records_from_every_session(env, capsys, monkeypatch):
    monkeypatch.setattr(doctor.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(compact, "service_state", lambda: "running")
    env.config('[compact]\nenabled = true\n[[session]]\nname = "a"\n[[session]]\nname = "b"\n')
    env.records(a=2, b=1)
    report, by = env.json(capsys)
    assert report["level"] == {"id": "P3", "name": "context records", "next": None, "also_present": [],
                               "p5_signals": []}
    assert "context_records:a" not in by and "context_records:b" not in by


def test_session_without_records_is_named_with_its_profile(env, capsys, home):
    env.config(f'[[session]]\nname = "a"\n[[session]]\nname = "b"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_b" }}\n')
    env.records(a=1)
    code, out = env.run(capsys)
    assert "  - context records: none from session b" in out
    assert f"CLAUDE_CONFIG_DIR={home}/.claude_b" in out and "none from session a" not in out


def test_records_present_without_compact_are_reported_as_also_present(env, capsys):
    env.records(default=1)
    report, _ = env.json(capsys)
    assert report["level"]["id"] == "P1" and report["level"]["also_present"] == ["context_records"]


def test_context_feature_off(env, capsys):
    env.config("[features]\ncontext = false\n")
    _, by = env.json(capsys)
    assert by["context_records"]["state"] == "optional" and "off" in by["context_records"]["what"]


def test_linux_without_systemd_says_not_supported_yet(env, capsys, monkeypatch):
    monkeypatch.setattr(doctor.platform, "system", lambda: "Linux")
    env.config("[compact]\nenabled = true\n")
    code, out = env.run(capsys)
    assert "! compact service: not supported yet on Linux without systemd --user" in out and code == 0


def test_linux_with_systemd_reports_the_unit(env, capsys, monkeypatch):
    monkeypatch.setattr(doctor.platform, "system", lambda: "Linux")
    monkeypatch.setattr(compact, "service_state", lambda: "running")
    env.tool("systemctl")
    env.config("[compact]\nenabled = true\n")
    _, by = env.json(capsys)
    assert by["compact"]["what"] == "compact service (systemd --user): running" and by["compact"]["state"] == "ok"


def test_hq_on_is_a_p5_signal(env, capsys):
    _, by = env.json(capsys)
    assert by["hq"]["state"] == "optional"
    env.config("[features]\nhq = true\n")
    report, by = env.json(capsys)
    assert by["hq"]["state"] == "ok" and report["level"]["p5_signals"] == ["HQ workspace configured"]


def test_restart_prechecks_are_a_p5_signal(env, capsys):
    env.config('[compact]\nrestart_precheck_required = ["x-*"]\n')
    report, _ = env.json(capsys)
    assert report["level"]["p5_signals"] == ["operator rules (restart prechecks) configured"]


@pytest.mark.parametrize("ci, present, state", [
    ("auto", True, "ok"), ("auto", False, "optional"), ("true", False, "warn"), ("false", False, "optional")])
def test_gh_states(env, capsys, ci, present, state):
    env.config(f"[features]\nci_status = {ci if ci != 'auto' else json.dumps(ci)}\n")
    if present:
        env.tool("gh")
    _, by = env.json(capsys)
    assert by["gh"]["state"] == state


@pytest.mark.parametrize("system, tool", [("Darwin", "terminal-notifier"), ("Linux", "notify-send")])
@pytest.mark.parametrize("notifications, present, state", [
    ("true", True, "ok"), ("true", False, "warn"), ("false", False, "optional")])
def test_notifier_states(env, capsys, monkeypatch, system, tool, notifications, present, state):
    monkeypatch.setattr(doctor.platform, "system", lambda: system)
    env.config(f"[features]\nnotifications = {notifications}\n")
    if present:
        env.tool(tool)
    _, by = env.json(capsys)
    assert by["notifier"]["state"] == state and tool in by["notifier"]["what"]


def test_json_is_the_only_stdout_and_exit_code_follows_failures(env, capsys, monkeypatch):
    monkeypatch.setattr(doctor.herdr, "version", lambda: None)
    code = cli.main(["doctor", "--json"])
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert code == 1 and report["problems"] >= 1 and report["level"]["id"] == "P0"
    assert {"id", "state", "what", "unlocks", "fix"} <= set(report["checks"][0])
    assert {c["state"] for c in report["checks"]} <= {"ok", "optional", "warn", "fail"}


def test_new_messages_name_no_organisation(env, capsys, monkeypatch):
    monkeypatch.setattr(doctor.platform, "system", lambda: "Darwin")
    env.config("[compact]\nenabled = true\n")
    _, out = env.run(capsys)
    # the organisation-name pattern of the public-readiness guard: no doctor message may match it
    assert not public_tokens.pattern("org-name").search(out.replace(str(doctor.ROOT), ""))


def test_session_records_skip_records_older_than_a_week(tmp_path):
    import json
    import os
    import time

    from herdr_kit import doctor
    for name, age_days in (("new", 1), ("old", 30)):
        p = tmp_path / f"{name}.json"
        p.write_text(json.dumps({"herdr": {"session": name}}))
        t = time.time() - age_days * 86400
        os.utime(p, (t, t))
    assert doctor.session_records(tmp_path, ["new", "old"]) == {"new": 1, "old": 0}


def test_level_compares_steps_by_position_not_by_name():
    from herdr_kit import doctor
    ok = {"state": "ok"}
    by_id = {i: ok for i in ("python", "herdr", "config", "herdr_plugin", "context_records")}
    reached, missing, ahead, _ = doctor.level(by_id, None)
    assert reached == "P1" and missing == [("P2", "compact")] and ahead == ["context_records"]


def test_language_row(env, capsys, monkeypatch, tmp_path):
    from herdr_kit import i18n
    env.config('[ui]\nlanguage = "pl"\n')
    _, by = env.json(capsys)
    assert by["language"]["state"] == "ok" and "language pl" in by["language"]["what"]
    locales = tmp_path / "locales"
    locales.mkdir()
    (locales / "en.toml").write_text((i18n.LOCALES / "en.toml").read_text())
    (locales / "xx.toml").write_text('[restart]\nstate_section = "Taches"\n')
    monkeypatch.setattr(i18n, "LOCALES", locales)
    i18n.catalog.cache_clear()
    try:
        env.config('[ui]\nlanguage = "xx"\n')
        _, by = env.json(capsys)
    finally:
        i18n.catalog.cache_clear()
    assert by["language"]["state"] == "warn" and "no translation for " in by["language"]["what"] \
        and "compact.prepare," in by["language"]["what"]
    assert "config_layers" not in by


def fake_mise(env, home, state):
    """A `mise` on PATH whose `trust --show` reports the folder it runs in as `state`; logs every call."""
    calls = home / "mise-calls.log"
    p = home / "bin" / "mise"
    p.write_text(f'#!/bin/sh\necho "$@" >> "{calls}"\necho "$(pwd): {state}"\n')
    p.chmod(0o755)
    return calls


def test_untrusted_mise_config_is_a_warning(env, capsys, monkeypatch, home):
    root = home / "checkout"
    root.mkdir()
    (root / ".mise.toml").write_text("[env]\n")
    monkeypatch.setattr(doctor, "ROOT", root)
    calls = fake_mise(env, home, "untrusted")
    code, out = env.run(capsys)
    assert f"! mise config in {root.resolve()} not trusted" in out and "runs `mise trust`" in out and code == 0
    assert calls.read_text().splitlines() == ["trust --show"]           # only asks; never trusts
    _, by = env.json(capsys)
    assert by["mise_trust"]["state"] == "warn"


def test_trusted_or_absent_mise_says_nothing(env, capsys, monkeypatch, home):
    root = home / "checkout"
    root.mkdir()
    (root / ".mise.toml").write_text("[env]\n")
    monkeypatch.setattr(doctor, "ROOT", root)
    _, by = env.json(capsys)                                            # no mise on PATH
    assert "mise_trust" not in by
    fake_mise(env, home, "trusted")
    _, by = env.json(capsys)
    assert "mise_trust" not in by


def test_unread_mail_for_an_agent_nobody_runs_warns(env, capsys, fake_herdr):
    env.config('[[session]]\nname = "s1"\n')
    alice = {"name": "alice", "pane_id": "w1:p1", "agent_status": "idle"}
    fake_herdr.set({"sessions": {"s1": {"running": True, "workspaces": [], "agents": [alice]}}})
    _, by = env.json(capsys)
    assert not [i for i in by if i.startswith("inbox_orphan")]
    inbox.send("s1/carol", "[wake:REVIEW] review", sender="operator", queue=True)
    inbox.send("s1/alice", "to a live agent", sender="operator")
    _, by = env.json(capsys)
    got = by["inbox_orphan:s1/carol"]
    assert got["state"] == "warn" and "1 unread" in got["what"] and "hk inbox read --as s1/carol" in got["fix"]
    assert "inbox_orphan:s1/alice" not in by


def test_one_agent_live_in_two_sessions_warns(env, capsys, fake_herdr):
    """Both would write one state file (the default is named after the agent only)."""
    env.config('[[session]]\nname = "s1"\n[[session]]\nname = "s2"\n[[session]]\nname = "s3"\n')
    agent = {"name": "api", "pane_id": "w1:p1", "agent_status": "idle"}
    fake_herdr.set({"sessions": {"s1": {"running": True, "workspaces": [], "agents": [agent]},
                                 "s2": {"running": True, "workspaces": [], "agents": [agent, {**agent, "name": "web"}]},
                                 "s3": {"running": False, "workspaces": [], "agents": [{**agent, "name": "web"}]}}})
    _, by = env.json(capsys)
    assert by["agent_twice:api"]["state"] == "warn" and "s1, s2" in by["agent_twice:api"]["what"]
    assert "state file" in by["agent_twice:api"]["fix"] and "agent_twice:web" not in by    # s3 is not running
    fake_herdr.set({"sessions": {"s1": {"running": True, "workspaces": [], "agents": [agent]}}})
    _, by = env.json(capsys)
    assert not [i for i in by if i.startswith("agent_twice")]


def test_agent_twice_covers_a_session_with_its_own_projects(env, capsys, fake_herdr, home):
    """A test session with its own `projects` list is checked like a session that has every project."""
    (home / "api").mkdir()
    env.config('[[session]]\nname = "main"\n[[session]]\nname = "test"\nprojects = ["api"]\n'
               '[[project]]\nname = "api"\npath = "~/api"\n')
    hq = {"name": "hq", "pane_id": "w1:p1", "agent_status": "idle"}
    fake_herdr.set({"sessions": {"main": {"running": True, "workspaces": [], "agents": [hq]},
                                 "test": {"running": True, "workspaces": [], "agents": [{**hq, "pane_id": "w2:p1"}]}}})
    _, by = env.json(capsys)
    assert by["agent_twice:hq"]["state"] == "warn" and "main, test" in by["agent_twice:hq"]["what"]


@pytest.mark.parametrize("sessions, state_file, warns", [('["test"]', '"~/state/{session}-{agent}.md"', False),
                                                         ('["test"]', '"~/state/{agent}.md"', False),
                                                         ('["*"]', '"~/state/{agent}.md"', True)])
def test_agent_twice_is_quiet_when_a_rule_gives_each_session_its_own_state_file(env, capsys, fake_herdr, sessions,
                                                                                state_file, warns):
    """An agent run in two sessions with `state_file = "...{session}-{agent}.md"`: the two
    instances write different files, so there is nothing to stop; a rule naming one file for both still warns."""
    env.config('[[session]]\nname = "main"\n[[session]]\nname = "test"\n'
               f'[[compact.rule]]\nsessions = {sessions}\nstate_file = {state_file}\n')
    hq = {"name": "hq", "pane_id": "w1:p1", "agent_status": "idle"}
    fake_herdr.set({"sessions": {"main": {"running": True, "workspaces": [], "agents": [hq]},
                                 "test": {"running": True, "workspaces": [], "agents": [{**hq, "pane_id": "w2:p1"}]}}})
    _, by = env.json(capsys)
    assert ("agent_twice:hq" in by) is warns


def state_files(home, **mtimes):
    d = home / ".local" / "state" / "herdr-kit" / "compact" / "state"
    d.mkdir(parents=True, exist_ok=True)
    for name, t in mtimes.items():
        p = d / f"{name}.md"
        p.write_text("# state\n")
        os.utime(p, (t, t))
    return d


def test_a_newer_legacy_state_file_warns(env, capsys, home):
    """`{state_file_latest}` is the newest of `{agent}.md` and the earlier `{session}-{agent}.md`: a newer legacy
    file wins, so the agent resumes from it."""
    env.config('[[session]]\nname = "s1"\n[[session]]\nname = "s2"\n'
               '[compact]\n[[compact.rule]]\nagents = ["own"]\nstate_file = "~/own-{agent}.md"\n')
    d = state_files(home, **{"api": 1000, "s1-api": 2000,          # legacy newer: warn
                             "web": 2000, "s2-web": 1000,          # legacy older: fine
                             "solo": 1000,                         # no legacy file: fine
                             "own": 1000, "s1-own": 2000})         # the rule has its own state_file: not read
    _, by = env.json(capsys)
    w = by["state_legacy:s1/api"]
    assert w["state"] == "warn" and str(d / "s1-api.md") in w["what"] and str(d / "api.md") in w["what"]
    assert "{state_file_latest}" in w["fix"] and "rename" in w["fix"]
    assert [k for k in by if k.startswith("state_legacy")] == ["state_legacy:s1/api"]


def test_doctor_spawn_policy_enforce_without_a_hook_warns(env, capsys, monkeypatch, tmp_path):
    from herdr_kit import usage
    monkeypatch.setattr(usage, "profiles", lambda cfg: {"p": str(tmp_path / "profile")})
    env.config('[spawn_policy]\nmode = "enforce"\nenforce_agents = ["kb"]\n')
    code, out = env.run(capsys)
    assert (f"  ! spawn policy: enforce is on but the Claude profile {tmp_path / 'profile'} runs no "
            "`spawn-policy hook`") in out
    env.config('[spawn_policy]\nmode = "log"\n')
    code, out = env.run(capsys)
    assert "spawn policy" not in out


PRIORITIES_PROJECT = '[[session]]\nname = "s1"\n[[project]]\nname = "app"\npath = "{p}"\nagents = ["App-Lead"]\n' \
                     'priorities = {{ command = "true" }}\n'


def test_doctor_warns_on_unavailable_card(env, capsys, monkeypatch, tmp_path):
    from datetime import datetime, timedelta, timezone
    from herdr_kit import priorities, usage
    monkeypatch.setattr(usage, "profiles", lambda cfg: {})
    env.config(PRIORITIES_PROJECT.format(p=tmp_path))
    now = datetime.now(timezone.utc)
    rec = {"source_event": "", "session_id": "", "transcript_path": "", "card": ""}
    priorities.save("s1", "App-Lead", dict(rec, at=now.isoformat(), ok=False, reason="exit 3"))
    priorities.save("s1", "Old-Lead", dict(rec, at=(now - timedelta(hours=30)).isoformat(), ok=False, reason="stale"))
    priorities.save("s1", "Good-Lead", dict(rec, at=now.isoformat(), ok=True, reason=""))
    code, out = env.run(capsys)
    assert "priorities card: s1/App-Lead has no card (exit 3)" in out
    assert "Old-Lead" not in out and "Good-Lead" not in out


def test_doctor_warns_without_sessionstart_hook(env, capsys, monkeypatch, tmp_path):
    import json
    from herdr_kit import usage
    profile = tmp_path / "profile"
    profile.mkdir()
    monkeypatch.setattr(usage, "profiles", lambda cfg: {"p": str(profile)})
    env.config(PRIORITIES_PROJECT.format(p=tmp_path))
    code, out = env.run(capsys)
    assert f"priorities: the Claude profile {profile} runs no SessionStart hook" in out
    (profile / "settings.json").write_text(json.dumps({"hooks": {"SessionStart": [
        {"hooks": [{"type": "command", "command": "hk priorities hook || true"}]}]}}))
    code, out = env.run(capsys)
    assert "runs no SessionStart hook" not in out
    env.config("")
    (profile / "settings.json").unlink()
    code, out = env.run(capsys)
    assert "priorities" not in out


def test_doctor_hook_warning_is_per_profile(env, capsys, monkeypatch, tmp_path):
    import json
    from herdr_kit import usage
    a, b = tmp_path / "pa", tmp_path / "pb"
    a.mkdir()
    b.mkdir()
    (a / "settings.json").write_text(json.dumps({"hooks": {"SessionStart": [
        {"hooks": [{"type": "command", "command": "hk priorities hook || true"}]}]}}))
    monkeypatch.setattr(usage, "profiles", lambda cfg: {"a": str(a), "b": str(b)})
    env.config(PRIORITIES_PROJECT.format(p=tmp_path))
    code, out = env.run(capsys)
    assert str(b) in out and str(a) not in out


def test_doctor_priorities_check_never_raises(env, capsys, monkeypatch, tmp_path):
    from herdr_kit import priorities, usage
    monkeypatch.setattr(usage, "profiles", lambda cfg: {"p": str(tmp_path)})
    env.config(PRIORITIES_PROJECT.format(p=tmp_path))

    def boom(*a, **k):
        raise RuntimeError("boom")
    monkeypatch.setattr(priorities, "_hook_runs", boom)
    code, out = env.run(capsys)
    assert "priorities: check failed (boom)" in out


def _free(monkeypatch, gib):
    import shutil as sh
    from collections import namedtuple
    usage = namedtuple("usage", "total used free")
    monkeypatch.setattr(sh, "disk_usage", lambda p: usage(1000 * 2**30, 0, int(gib * 2**30)))


def test_doctor_warns_when_the_home_disk_has_less_free_space_than_the_limit(env, capsys, monkeypatch):
    """Below `[doctor] min_free_gib` (default 20) doctor warns and says how much is free; at or above it, OK."""
    env.config("")
    _free(monkeypatch, 12.4)
    code, out = env.run(capsys)
    assert "  ! disk: 12.4 GiB free, below 20 GiB" in out
    _free(monkeypatch, 20)
    code, out = env.run(capsys)
    assert "  ✓ disk: 20.0 GiB free" in out
    env.config("[doctor]\nmin_free_gib = 50\n")
    _free(monkeypatch, 49.9)
    code, out = env.run(capsys)
    assert "  ! disk: 49.9 GiB free, below 50 GiB" in out


def test_doctor_min_free_gib_is_checked(write_config):
    from herdr_kit import config
    assert config.load_doctor({}, []) == {"min_free_gib": 20}
    for bad in (-1, "50", True, 1.5):
        errors = []
        config.load_doctor({"doctor": {"min_free_gib": bad}}, errors)
        assert errors == ["doctor.min_free_gib: use a whole number of GiB, 0 or more (0: no check)"], bad
    errors = []
    config.load_doctor({"doctor": {"other": 1}}, errors)
    assert errors == ["[doctor]: unknown key(s) other"]
    errors = []
    assert config.load_doctor({"doctor": {"min_free_gib": 0}}, errors) == {"min_free_gib": 0} and not errors


def test_doctor_names_the_lane_governor_and_a_lock_it_cannot_see(env, capsys, tmp_path):
    """[lanes] off: no line. On with the lock's directory missing or no protect file: a warning (nothing would be
    protected). On with the directory present: OK, with dry run named."""
    env.config("")
    code, out = env.run(capsys)
    assert "lanes:" not in out
    env.config(f'[lanes]\nenabled = true\nprotect = ["{tmp_path}/nodir/x.lock/owner.json"]\n')
    code, out = env.run(capsys)
    assert f"  ! lanes: lock directory {tmp_path}/nodir does not exist, nothing is protected" in out
    env.config("[lanes]\nenabled = true\nprotect = []\n")
    code, out = env.run(capsys)
    assert "  ! lanes: no [lanes] protect file, nothing is protected" in out
    env.config("[lanes]\nenabled = true\n")
    code, out = env.run(capsys)
    assert "  ✓ lanes: governor on (dry run), 1 lock watched" in out
    env.config(f'[lanes]\nenabled = true\nprotect = ["{tmp_path}/x.lock/owner.json"]\n')
    code, out = env.run(capsys)
    assert "  ✓ lanes: governor on (dry run), 1 lock watched" in out


def test_doctor_names_the_heavy_lane_lock_only_once_it_exists(env, capsys, tmp_path):
    """No lock directory: no line. A writable one: OK. A holder that is gone: a warning naming it. Not writable: a
    warning that `hk lanes run` would refuse."""
    from herdr_kit import lane_lock
    lock_dir = tmp_path / "lanes"
    env.config(f'[lanes]\nlock_dir = "{lock_dir}"\n')
    code, out = env.run(capsys)
    assert "lane_lock:" not in out
    lock_dir.mkdir()
    code, out = env.run(capsys)
    assert f"  ✓ lane_lock: {lock_dir} writable, lane free" in out
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    (lock_dir / "heavy-lane.lock").mkdir()
    lane_lock.write_owner(str(lock_dir), {"pid": dead.pid, "cwd": str(tmp_path), "argv": ["x"], "owner": "ghost",
                                          "childPid": None, "pgid": None, "since": lane_lock.iso_now()})
    code, out = env.run(capsys)
    assert "  ! lane_lock: the holder of the heavy lane, 'ghost'" in out and "the next waiter reaps it" in out
    if os.getuid() != 0:
        lock_dir.chmod(0o500)
        try:
            code, out = env.run(capsys)
            assert f"  ! lane_lock: lock directory {lock_dir} is not writable" in out
        finally:
            lock_dir.chmod(0o700)


def server_env(env, monkeypatch, reading):
    monkeypatch.setattr(compact, "service_state", lambda: "running")
    monkeypatch.setattr(doctor.platform, "system", lambda: "Darwin")
    monkeypatch.setattr(doctor.herdr, "session_states", lambda **kw: {"sess-a": True, "off": False})
    monkeypatch.setattr(doctor.herdr, "server_priority", lambda name, **kw: reading if name == "sess-a" else (1, 4))
    alarms = []
    monkeypatch.setattr(compact, "alarm", lambda s, text: alarms.append(s))
    env.config("[compact]\nenabled = true\n")
    return alarms


def test_doctor_warns_low_server(env, capsys, monkeypatch):
    alarms = server_env(env, monkeypatch, (10, 4))
    report, by = env.json(capsys)
    assert by["server_priority"]["state"] == "warn"
    assert by["server_priority"]["fix"] == compact.LOW_SERVER_TEXT.format(s="sess-a", n=4)
    assert alarms == []


def test_doctor_ok_healthy_server(env, capsys, monkeypatch):
    server_env(env, monkeypatch, (10, 31))
    report, by = env.json(capsys)
    assert by["server_priority"]["state"] == "ok"
    assert by["server_priority"]["what"] == "Herdr server sess-a: PRI 31"


def test_doctor_warns_when_running_server_priority_unread(env, capsys, monkeypatch):
    server_env(env, monkeypatch, None)
    report, by = env.json(capsys)
    assert by["server_priority"]["state"] == "warn"
    assert by["server_priority"]["what"] == "Herdr server sess-a: PRI not read"
    assert "herdr --session sess-a server" in by["server_priority"]["fix"]


def test_doctor_reads_the_server_by_its_socket(env, capsys, monkeypatch):
    server_env(env, monkeypatch, None)
    asked = []
    monkeypatch.setattr(doctor.herdr, "sessions", lambda: {"sess-a": {"socket_path": "/h/sess-a/herdr.sock"}})
    monkeypatch.setattr(doctor.herdr, "server_priority", lambda name, **kw: asked.append((name, kw)) or (7, 31))
    report, by = env.json(capsys)
    assert asked == [("sess-a", {"socket": "/h/sess-a/herdr.sock"})]
    assert by["server_priority"]["what"] == "Herdr server sess-a: PRI 31"


def test_doctor_unread_hint_names_the_default_server_process(env, capsys, monkeypatch):
    server_env(env, monkeypatch, None)
    monkeypatch.setattr(doctor.herdr, "session_states", lambda **kw: {doctor.herdr.DEFAULT_SESSION: True})
    monkeypatch.setattr(doctor.herdr, "server_priority", lambda name, **kw: None)
    report, by = env.json(capsys)
    assert "'herdr server'" in by["server_priority"]["fix"]
    assert "--session" not in by["server_priority"]["fix"]


def test_doctor_no_priority_row_for_a_stopped_session(env, capsys, monkeypatch):
    server_env(env, monkeypatch, (10, 31))
    report, _ = env.json(capsys)
    rows = [c["what"] for c in report["checks"] if c["id"] == "server_priority"]
    assert rows == ["Herdr server sess-a: PRI 31"]
    assert not any("Herdr server off" in r for r in rows)


@pytest.mark.parametrize("kind, state", [("Background", "warn"), ("Interactive", "ok")])
def test_doctor_checks_daemon_plist_process_type(env, capsys, monkeypatch, kind, state):
    server_env(env, monkeypatch, None)
    p = compact.plist_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(compact.render_plist().replace("Interactive", kind))
    report, by = env.json(capsys)
    assert by["compact_plist"]["state"] == state
    if state == "warn":
        assert by["compact_plist"]["fix"] == "hk compact install --release <tag>"


def test_doctor_no_plist_row_without_plist(env, capsys, monkeypatch):
    server_env(env, monkeypatch, None)
    report, by = env.json(capsys)
    assert "compact_plist" not in by


@pytest.mark.parametrize("body", [b"<?xml version='1.0'?><plist><dict><key>Process", b"<plist><array/></plist>"])
def test_doctor_survives_a_damaged_plist(env, capsys, monkeypatch, body):
    server_env(env, monkeypatch, None)
    p = compact.plist_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(body)
    report, by = env.json(capsys)
    assert "compact_plist" not in by


# --- pools (the pool design, "hk doctor") ------------------------------

POOL_IDS = ("pool_shared_files", "pool_candidates", "pool_project_sessions", "pool_undeclared")


def pool_rows(by):
    return {i: by[i] for i in POOL_IDS if i in by}


def test_doctor_warns_when_two_pools_share_a_settings_file(env, capsys, home):
    real = home / "real"
    real.mkdir()
    (real / "settings.json").write_text("{}")
    for d in ("c1", "c2"):
        (home / d).mkdir()
    (home / "c1" / "settings.json").symlink_to(real / "settings.json")
    (home / "c2" / "settings.json").symlink_to(real / "settings.json")
    (home / "c1" / "CLAUDE.md").write_text("own")           # not shared: different real files
    (home / "c2" / "CLAUDE.md").write_text("own")
    env.config(f'[[profile]]\nname = "one"\npool = "work"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/c1" }}\n'
               f'[[profile]]\nname = "two"\npool = "private"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/c2" }}\n'
               '[[pool]]\nname = "work"\n[[pool]]\nname = "private"\n'
               '[[session]]\nname = "s1"\nprofile = "one"\n[[session]]\nname = "s2"\nprofile = "two"\n')
    _, by = env.json(capsys)
    got = by["pool_shared_files"]
    assert got["state"] == "warn" and "one" in got["what"] and "two" in got["what"]
    assert str((real / "settings.json").resolve()) in got["what"] and "CLAUDE.md" not in got["what"]
    assert "its own" in got["fix"]


def test_doctor_is_quiet_about_a_shared_file_inside_one_pool(env, capsys, home):
    real = home / "real"
    real.mkdir()
    for d in ("c1", "c2"):
        (home / d).mkdir()
        (home / d / "projects").symlink_to(real)
    env.config(f'[[profile]]\nname = "one"\npool = "work"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/c1" }}\n'
               f'[[profile]]\nname = "two"\npool = "work"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/c2" }}\n'
               '[[pool]]\nname = "work"\n[[pool]]\nname = "private"\n'
               '[[session]]\nname = "s1"\nprofile = "one"\n[[session]]\nname = "s2"\nprofile = "two"\n')
    _, by = env.json(capsys)
    assert "pool_shared_files" not in by


def _switch_config(env, home, extra_projects="", on="true"):
    env.config(f'[switch]\nenabled = {on}\n'
               f'[[profile]]\nname = "a"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/ca" }}\n'
               f'[[profile]]\nname = "b"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/cb" }}\n'
               f'[[session]]\nname = "sess-a"\nprofile = "a"\n[[session]]\nname = "sess-c"\nprofile = "b"\n'
               f'[[project]]\nname = "api"\npath = "{home}"\nagent = "claude"\n{extra_projects}')


def test_doctor_warns_when_a_switch_candidate_cannot_take_the_agents(env, capsys, home):
    """A project that only one session is allowed in: the other switch candidate cannot take its agent."""
    _switch_config(env, home, f'[[project]]\nname = "lonely-project"\npath = "{home}"\nagent = "claude"\nsessions = ["sess-a"]\n')
    _, by = env.json(capsys)
    got = by["pool_candidates"]
    assert got["state"] == "warn"
    assert "sess-a" in got["what"] and "sess-c" in got["what"] and "lonely-project" in got["what"]
    assert "sessions" in got["fix"]


def test_doctor_warns_when_a_switch_candidate_cannot_take_a_non_claude_agent(env, capsys, home):
    _switch_config(env, home, f'[[project]]\nname = "cx"\npath = "{home}"\nagent = "codex"\n')
    _, by = env.json(capsys)
    got = by["pool_candidates"]
    assert got["state"] == "warn" and "cx" in got["what"] and "codex" in got["what"]


def test_doctor_is_quiet_about_candidates_when_every_session_has_every_project(env, capsys, home):
    _switch_config(env, home)
    _, by = env.json(capsys)
    assert "pool_candidates" not in by


def test_doctor_does_not_check_candidates_with_switch_off(env, capsys, home):
    _switch_config(env, home, f'[[project]]\nname = "lonely-project"\npath = "{home}"\nagent = "claude"\nsessions = ["sess-a"]\n',
                   on="false")
    _, by = env.json(capsys)
    assert "pool_candidates" not in by


def test_doctor_does_not_name_a_candidate_of_another_pool(env, capsys, home):
    """Pools are walls: a candidate in another pool is not a candidate at all (switch drops it)."""
    env.config(f'[switch]\nenabled = true\n'
               f'[[profile]]\nname = "a"\npool = "work"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/ca" }}\n'
               f'[[profile]]\nname = "b"\npool = "private"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/cb" }}\n'
               '[[pool]]\nname = "work"\n[[pool]]\nname = "private"\n'
               f'[[session]]\nname = "sess-a"\nprofile = "a"\n[[session]]\nname = "sess-c"\nprofile = "b"\n'
               f'[[project]]\nname = "x"\npath = "{home}"\nsessions = ["sess-a"]\n')
    _, by = env.json(capsys)
    assert "pool_candidates" not in by


def test_doctor_warns_when_a_projects_sessions_span_pools(env, capsys, home):
    env.config(f'[[profile]]\nname = "a"\npool = "work"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/ca" }}\n'
               f'[[profile]]\nname = "b"\npool = "private"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/cb" }}\n'
               '[[pool]]\nname = "work"\n[[pool]]\nname = "private"\n'
               f'[[session]]\nname = "s1"\nprofile = "a"\n[[session]]\nname = "s2"\nprofile = "b"\n'
               f'[[project]]\nname = "shared"\npath = "{home}"\nsessions = ["s1", "s2"]\n'
               f'[[project]]\nname = "mine"\npath = "{home}"\nsessions = ["s1"]\n')
    _, by = env.json(capsys)
    got = by["pool_project_sessions"]
    assert got["state"] == "warn" and "shared" in got["what"] and "mine" not in got["what"]
    assert "private" in got["what"] and "work" in got["what"] and "sessions" in got["fix"]


def test_doctor_lists_pools_without_a_pool_table(env, capsys, home):
    env.config(f'[[profile]]\nname = "a"\npool = "work"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/ca" }}\n'
               f'[[profile]]\nname = "b"\npool = "wrok"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/cb" }}\n'
               '[[pool]]\nname = "work"\n'
               f'[[session]]\nname = "s1"\nprofile = "a"\n[[session]]\nname = "s2"\nprofile = "b"\n')
    _, by = env.json(capsys)
    got = by["pool_undeclared"]
    assert got["state"] == "warn" and "wrok" in got["what"] and "work," not in got["what"]
    assert "[[pool]]" in got["fix"] and "typo" in got["fix"]


def test_doctor_is_quiet_about_declared_pools(env, capsys, home):
    env.config(f'[[profile]]\nname = "a"\npool = "work"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/ca" }}\n'
               '[[pool]]\nname = "work"\n'
               f'[[session]]\nname = "s1"\nprofile = "a"\n')
    _, by = env.json(capsys)
    assert "pool_undeclared" not in by


def steady(text):
    """The free-disk line changes between two runs; everything else must not."""
    return re.sub(r"disk: [\d.]+ GiB free", "disk: N GiB free", text)


def test_doctor_is_silent_for_an_old_config(env, capsys, home, monkeypatch):
    """Shaped like today's live config: sessions with their own CLAUDE_CONFIG_DIR, a [switch], projects limited by
    `sessions` to sessions that can take each other. (A project one switch candidate is left out of warns as
    pool_candidates even without pools: that is the candidates check, see the test above.)"""
    env.config(f'[switch]\nenabled = true\n'
               f'[[session]]\nname = "sess-a"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/ca" }}\n'
               f'[[session]]\nname = "sess-c"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/cc" }}\n'
               f'[[project]]\nname = "api"\npath = "{home}"\nsessions = ["sess-a", "sess-c"]\n'
               f'[[project]]\nname = "web"\npath = "{home}"\nagent = "claude"\nsessions = ["sess-a", "sess-c"]\n')
    code, out = env.run(capsys)
    _, by = env.json(capsys)
    assert not pool_rows(by)
    monkeypatch.setattr(doctor, "pools_checks", lambda cfg, check: None)
    code_before, before = env.run(capsys)
    assert (code, steady(out)) == (code_before, steady(before))


def test_doctor_caps_the_candidate_gaps_into_a_short_line(env, capsys, home):
    """A real config can have ~90 gaps: grouped by target and project, at most 5 entries, then "and N more"."""
    projects = "".join(f'[[project]]\nname = "only-a{i}"\npath = "{home}"\nagent = "claude"\nsessions = ["sess-a"]\n'
                       for i in range(8))
    _switch_config(env, home, projects)
    _, by = env.json(capsys)
    got = by["pool_candidates"]
    assert got["state"] == "warn" and got["what"].count("cannot take project") == 5
    assert got["what"].endswith("; and 3 more") and len(got["what"]) < 700
    assert "sessions" in got["fix"]


def test_doctor_names_every_source_of_one_gap_once(env, capsys, home):
    env.config(f'[switch]\nenabled = true\n'
               f'[[session]]\nname = "s1"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/c1" }}\n'
               f'[[session]]\nname = "s2"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/c2" }}\n'
               f'[[session]]\nname = "s3"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/c3" }}\n'
               f'[[project]]\nname = "pr"\npath = "{home}"\nagent = "claude"\nsessions = ["s1", "s2"]\n')
    _, by = env.json(capsys)
    got = by["pool_candidates"]["what"]
    assert got.count("s3 cannot take project pr") == 1 and "if s1, s2 reach its limit" in got and "more" not in got


def test_doctor_pool_projects_without_a_sessions_key_do_not_span_pools(env, capsys, home):
    """True negative: each session lists only its own projects; no project has a `sessions` key."""
    env.config(f'[[profile]]\nname = "a"\npool = "work"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/ca" }}\n'
               f'[[profile]]\nname = "b"\npool = "private"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/cb" }}\n'
               '[[pool]]\nname = "work"\n[[pool]]\nname = "private"\n'
               f'[[session]]\nname = "w"\nprofile = "a"\nprojects = ["api"]\n'
               f'[[session]]\nname = "p"\nprofile = "b"\nprojects = ["blog"]\n'
               f'[[project]]\nname = "api"\npath = "{home}"\n[[project]]\nname = "blog"\npath = "{home}"\n')
    _, by = env.json(capsys)
    assert "pool_project_sessions" not in by


def test_doctor_pool_project_a_session_lists_itself_spans_pools(env, capsys, home):
    """True positive: a limited project that a session of another pool lists in its own `projects`."""
    env.config(f'[[profile]]\nname = "a"\npool = "work"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/ca" }}\n'
               f'[[profile]]\nname = "b"\npool = "private"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/cb" }}\n'
               '[[pool]]\nname = "work"\n[[pool]]\nname = "private"\n'
               f'[[session]]\nname = "w"\nprofile = "a"\n'
               f'[[session]]\nname = "p"\nprofile = "b"\nprojects = ["api"]\n'
               f'[[project]]\nname = "api"\npath = "{home}"\nsessions = ["w"]\n')
    _, by = env.json(capsys)
    got = by["pool_project_sessions"]
    assert got["state"] == "warn" and "api" in got["what"] and "private" in got["what"] and "work" in got["what"]


def test_doctor_survives_a_symlink_loop_in_a_profile_dir(env, capsys, home):
    for d in ("c1", "c2"):
        (home / d).mkdir()
    (home / "c1" / "settings.json").symlink_to(home / "c1" / "settings.json")      # a loop
    (home / "c1" / "CLAUDE.md").symlink_to(home / "c1" / "loop2")
    (home / "c1" / "loop2").symlink_to(home / "c1" / "CLAUDE.md")
    env.config(f'[[profile]]\nname = "one"\npool = "work"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/c1" }}\n'
               f'[[profile]]\nname = "two"\npool = "private"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/c2" }}\n'
               '[[pool]]\nname = "work"\n[[pool]]\nname = "private"\n'
               '[[session]]\nname = "s1"\nprofile = "one"\n[[session]]\nname = "s2"\nprofile = "two"\n')
    _, by = env.json(capsys)
    assert "pool_shared_files" not in by


def test_doctor_pool_files_does_not_look_at_disk_with_one_pool(env, capsys, home, monkeypatch):
    for d in ("c1", "c2"):
        (home / d).mkdir()
    env.config(f'[[profile]]\nname = "one"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/c1" }}\n'
               f'[[profile]]\nname = "two"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/c2" }}\n'
               '[[session]]\nname = "s1"\nprofile = "one"\n[[session]]\nname = "s2"\nprofile = "two"\n')
    cfg = doctor.config_mod.load(check_paths=False)
    monkeypatch.setattr(doctor.Path, "resolve", lambda *a, **k: pytest.fail("resolved a path with one pool"))
    assert doctor.pool_files(cfg) == []


# --- the pool wall: profiles of different pools ------------------------------------

TWO_POOLS = '''
[[profile]]
name = "prof-a"
pool = "poola"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_a" }}
[[profile]]
name = "prof-b"
pool = "poolb"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_b" }}
[[pool]]
name = "poola"
[[pool]]
name = "poolb"
[[session]]
name = "sess-a"
profile = "prof-a"
projects = ["projaa"]
[[session]]
name = "sess-b"
profile = "prof-b"
projects = ["projbb"]
[[project]]
name = "projaa"
path = "{home}/projaa"
agent = "claude"
agents = ["Agentaa"]
[[project]]
name = "projbb"
path = "{home}/projbb"
agent = "claude"
agents = ["Agentbb"]
[[watch]]
name = "watcha"
agent = "sess-a/agentaa"
command = ["true"]
every = "10m"
[[watch]]
name = "watchbb"
agent = "sess-b/agentbb"
command = ["true"]
every = "10m"
[spawn_policy]
mode = "enforce"
'''
# Every spelling of pool B an agent of pool A must not meet in the report (lower case).
OF_B = ["sess-b", "prof-b", ".claude_b", "projbb", "agentbb", "poolb", "watchbb"]
OF_A = ["sess-a", "prof-a", ".claude_a", "projaa", "agentaa", "poola", "watcha"]


@pytest.fixture
def walled(env, home, monkeypatch):
    """Two pools; both profiles share one settings.json, B has state left in the old place, an integration that is not
    installed, a hook-less spawn policy and a watch that never ran. Nothing here depends on the host: the PATH holds
    python3 and the tools this fixture adds, and the Herdr version and integration state are faked."""
    for d in ("projaa", "projbb", ".claude_a", ".claude_b"):
        (home / d).mkdir()
    (home / ".claude_a" / "settings.json").write_text("{}")
    (home / ".claude_b" / "settings.json").symlink_to(home / ".claude_a" / "settings.json")
    mailbox = home / ".local" / "state" / "herdr-kit" / "inbox" / "sess-b" / "agentbb"
    mailbox.mkdir(parents=True)
    (mailbox / "m.json").write_text('{"body": "x"}')
    env.tool("claude")
    monkeypatch.setattr(doctor.setup, "integration_state", lambda kind, e=None: "not installed")
    env.config(TWO_POOLS.format(home=home))
    return env


def as_caller(monkeypatch, session):
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_SESSION", session)


def the_leaks(text, words):
    return [w for w in words if w.lower() in text.lower()]


def cli_doctor(capsys, *flags):
    try:
        code = cli.main(["doctor", *flags])
    except SystemExit as e:
        code = e.code
    cap = capsys.readouterr()
    return code, cap.out, cap.err


# The shared-files row: "pools: profiles A and B share <path> ..." (doctor.py, id pool_shared_files). The test looks at lines of that
# shape, not for the word "share" anywhere: a checkout whose path contains "share" (a `.local/share` folder) prints it in other rows.
SHARED_FILES_ROW = re.compile(r"pools: profiles \S+ and \S+ share ")


def shared_files_rows(out: str) -> list[str]:
    return [line for line in out.splitlines() if SHARED_FILES_ROW.search(line)]


def test_the_shared_files_row_matcher_sees_the_row_and_not_a_path_with_share_in_it():
    row = "WARN  pools: profiles prof-a and prof-b share /x/settings.json (a different pool must not see it)"
    assert shared_files_rows(row) == [row]
    assert shared_files_rows("ok  checkout /srv/local-share/kit/lib") == []              # "share" in a path is not the row
    assert shared_files_rows("WARN  profiles a and b (different pools) share one codex home: /h") == []     # another row, other words


def test_the_walled_fixture_has_rows_about_both_pools_for_a_person(walled, capsys):
    """The positive control: without it the tests below could pass on a report that never mentions pool B."""
    _, out = walled.run(capsys)
    for word in (".claude_b", "prof-b", "poolb", "watchbb", "profile prof-b (pool poolb) is still in the old place"):
        assert word in out, word
    assert "of another pool hidden" not in out
    assert len(shared_files_rows(out)) == 1, out                       # the row that names both pools is there for a person


def test_doctor_for_an_agent_hides_rows_about_another_pool(walled, capsys, monkeypatch):
    """The rule: a row carries the pools it names (those of the sessions, profiles and config folders it speaks of) and
    an agent sees it only when it sees every one of them, because naming the other pool is the leak. So the shared-files
    row, which names profiles of both pools, is hidden from both agents; a row of the agent's own pool stays; a row
    about the host stays; one last line counts what was left out."""
    as_caller(monkeypatch, "sess-a")
    code, out, err = cli_doctor(capsys)
    assert the_leaks(out + err, OF_B) == [], out
    assert "watch watcha not running" in out and ".claude_a" in out          # its own pool's rows stay
    assert re.search(r"python \d", out) and "Level:" in out                  # host rows and the level stay
    assert shared_files_rows(out + err) == []                                # the shared-files row names both pools
    last = out.strip().splitlines()[-1]
    assert re.fullmatch(r"\d+ doctor rows of another pool hidden", last), last
    assert int(last.split()[0]) >= 5     # shared files, state left, integration, spawn policy, watch of pool B


def test_the_json_names_how_many_rows_were_hidden(walled, capsys, monkeypatch):
    everything, _ = walled.json(capsys)
    assert "hidden" not in everything
    as_caller(monkeypatch, "sess-a")
    code, out, _ = cli_doctor(capsys, "--json")
    seen = json.loads(out)
    assert seen["hidden"] == len(everything["checks"]) - len(seen["checks"]) > 0
    assert the_leaks(out, OF_B) == []
    assert (seen["problems"], seen["warnings"], seen["exit_code"]) == (
        everything["problems"], everything["warnings"], everything["exit_code"]) and code == seen["exit_code"]


def test_a_person_in_a_plain_terminal_sees_what_the_daemon_call_sees(walled, capsys):
    """`who=None` (tests, the daemon) and a human print every row, with no hidden line, byte for byte alike."""
    plain = walled.run(capsys)[1]
    code, out, _ = cli_doctor(capsys)
    assert steady(out) == steady(plain) and "of another pool hidden" not in out     # the free-disk line moves between runs


def test_hiding_is_a_view_not_a_fix(walled, capsys, monkeypatch):
    """A failing row of the other pool is not shown, and it still fails the command and counts in the problems."""
    from herdr_kit import watch

    def broken(cfg, check):
        check(doctor.FAIL, "watch watchbb is broken", "hk watch run watchbb", id="watch:watchbb", pools=["poolb"])
    monkeypatch.setattr(watch, "doctor_check", broken)
    plain, _ = walled.json(capsys)
    as_caller(monkeypatch, "sess-a")
    code, out, _ = cli_doctor(capsys)
    assert plain["exit_code"] == 1 and code == 1 and "watchbb" not in out
    assert "1 problem(s)" in out
    assert json.loads(cli_doctor(capsys, "--json")[1])["problems"] == plain["problems"] == 1


def test_doctor_refuses_an_unknown_caller_with_exit_3(walled, capsys, monkeypatch):
    as_caller(monkeypatch, "ghost")
    code, out, err = cli_doctor(capsys)
    assert code == 3 and out == "" and "unknown pool for ghost" in err
    assert the_leaks(err, OF_B) == []


def test_a_single_pool_and_an_unreadable_config_still_run_for_an_agent(env, capsys, monkeypatch, home):
    env.config(f'[[profile]]\nname = "p"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_p" }}\n'
               '[[session]]\nname = "s"\nprofile = "p"\n')
    as_caller(monkeypatch, "s")
    code, out, _ = cli_doctor(capsys)
    assert "of another pool hidden" not in out and "Level:" in out
    (home / ".config" / "herdr-kit" / "config.toml").write_text("[[[ not toml")
    as_caller(monkeypatch, "anyone")
    code, out, _ = cli_doctor(capsys)
    assert code == 1 and "✗ config " in out


# --- fix round 1: config errors, project files, rules rows, and the filters inside one line ---------------------------

@pytest.fixture
def fuller(walled, home, monkeypatch):
    """`walled` plus what the first round did not have: a rules repository for each pool, compact on (so the model row
    runs), a coordinator for pool B, and a `.herdr/` folder in both projects."""
    from types import SimpleNamespace

    from herdr_kit.rules import config as rules_config, refresh
    text = TWO_POOLS.format(home=home).replace('name = "poolb"\n[[session]]', 'name = "poolb"\nhq = true\n[[session]]')
    walled.config(text + f'''
[compact]
enabled = true
[features]
hq = true
[[rules.repo]]
name = "repoaa"
path = "{home}/projaa"
[[rules.repo]]
name = "repobb"
path = "{home}/projbb"
''')
    row = {"path": "/x", "current": None, "base": None, "built_at": None, "overlays": [], "skipped": [], "notes": [],
           "error": None, "text_from": "merged", "guards_from": "merged", "sessions_on_old": []}
    monkeypatch.setattr(refresh, "status", lambda c: [{**row, "repo": "repoaa"}, {**row, "repo": "repobb"}])
    monkeypatch.setattr(rules_config, "repo_for", lambda c, path: SimpleNamespace(
        name="repoaa" if str(path).endswith("projaa") else "repobb" if str(path).endswith("projbb") else "x"))
    for d in ("projaa", "projbb"):
        (home / d / ".herdr").mkdir()
    # The model row sits behind the compact service check, which stops early on a host without a service manager (a
    # Linux runner without systemd --user): pretend there is one, so these rows exist on every host.
    from herdr_kit import compact
    monkeypatch.setattr(compact, "service_supported", lambda: "launchd")
    monkeypatch.setattr(compact, "service_state", lambda: "running")
    return walled


def test_the_fuller_fixture_has_these_rows_for_a_person(fuller, capsys):
    _, out = fuller.run(capsys)
    for word in ("rules: repobb: no rules tree yet", "project files: projaa, projbb bring", "hq-poolb",
                 "projbb/Agentbb"):
        assert word in out, word


def test_a_missing_folder_of_another_pool_is_not_named_in_the_config_error(walled, capsys, monkeypatch, home):
    import shutil
    shutil.rmtree(home / "projbb")
    as_caller(monkeypatch, "sess-a")
    code, out, _ = cli_doctor(capsys)
    assert code == 1 and "✗ config" in out
    assert the_leaks(out, OF_B) == [], out                 # not in the row, and not in `next: P1 workspaces needs:`
    assert "1 config error of another pool hidden" in out
    assert "projbb" in cli_doctor_plain(capsys, monkeypatch)       # a person still reads it


def test_a_missing_folder_of_its_own_pool_is_still_named_to_an_agent(walled, capsys, monkeypatch, home):
    import shutil
    shutil.rmtree(home / "projaa")
    as_caller(monkeypatch, "sess-a")
    out = cli_doctor(capsys)[1]
    assert "project 'projaa'.path" in out and "of another pool hidden" not in out.split("Level:")[0]


def cli_doctor_plain(capsys, monkeypatch):
    monkeypatch.delenv("HERDR_ENV")
    return cli_doctor(capsys)[1]


def test_the_project_files_row_lists_the_projects_of_the_callers_pools_only(fuller, capsys, monkeypatch):
    as_caller(monkeypatch, "sess-a")
    out = cli_doctor(capsys)[1]
    assert "project files: projaa bring .herdr/ files" in out and "projbb" not in out


def test_the_rules_rows_of_another_pools_repository_are_hidden(fuller, capsys, monkeypatch):
    as_caller(monkeypatch, "sess-a")
    out = cli_doctor(capsys)[1]
    assert "rules: repoaa: no rules tree yet" in out and "repobb" not in out


def test_the_model_row_names_the_agents_of_the_callers_pools_only(fuller, capsys, monkeypatch):
    as_caller(monkeypatch, "sess-a")
    out = cli_doctor(capsys)[1]
    assert "model: 1 claude agent(s) without a configured model (projaa/Agentaa)" in out and "Agentbb" not in out


def test_the_hq_row_names_the_coordinators_of_the_callers_pools_only(fuller, capsys, monkeypatch):
    as_caller(monkeypatch, "sess-a")
    out = cli_doctor(capsys)[1]
    assert "HQ workspace" in out and "hq-poolb" not in out


def test_cron_warnings_name_the_agents_of_the_callers_pools_only(walled, capsys, monkeypatch, home):
    state = home / ".local" / "state" / "herdr-kit" / "pools"
    for pool, agent in (("poola", "agentaa"), ("poolb", "agentbb")):
        d = state / pool / "compact" / "state"
        d.mkdir(parents=True)
        (d / f"{agent}.md").write_text("## Background tasks\n- Cron abc123 - every hour (x).\n")
    as_caller(monkeypatch, "sess-a")
    out = cli_doctor(capsys)[1]
    assert "agentaa would not be told" in out and "agentbb" not in out
    assert "agentaa, agentbb would not be told" in cli_doctor_plain(capsys, monkeypatch)


def test_in_view_follows_the_check_it_is_given():
    def seeing(pool):
        return pool == "mine"
    seeing_check = type("C", (), {"sees": staticmethod(seeing)})()
    assert doctor.in_view(seeing_check, ["mine"]) and not doctor.in_view(seeing_check, ["mine", "theirs"])
    assert not doctor.in_view(seeing_check, [None])
    assert doctor.in_view(lambda *a, **k: None, ["theirs"])         # a check that hides nothing


def test_a_hidden_row_still_decides_the_level(walled, capsys, monkeypatch):
    """The level is computed from every row: a failing core row of pool B (here faked) holds an agent's level down too."""
    from herdr_kit import watch

    def broken(cfg, check):
        check(doctor.FAIL, "plugin of poolb broke", "x", id="herdr_plugin", pools=["poolb"])
    monkeypatch.setattr(watch, "doctor_check", broken)
    person = walled.json(capsys)[0]["level"]["id"]
    as_caller(monkeypatch, "sess-a")
    seen = json.loads(cli_doctor(capsys, "--json")[1])
    assert person == "P0" and seen["level"]["id"] == "P0"
    assert "plugin of poolb" not in json.dumps(seen)


def test_an_unreadable_config_says_so_to_an_agent_and_names_no_pool(walled, monkeypatch):
    """When the config fails even the load that skips the path checks and its files mention a pool, an agent in a pool
    cannot be told whose an error is (one with no pool word in its files can only be the pool `default`'s: it gets the
    full text, tests/test_pools_0622.py): it is told the config cannot be read (not that an error of another pool is hidden), with no name in it."""
    from herdr_kit import config as config_mod
    from herdr_kit import pools
    config_mod.config_path().write_text("[[pool\nname = 'poolb'\n[[session\nname = 'sess-b'\n")
    report = doctor.collect(False, None, who=pools.Caller("agent", "sess-a", "poola"))
    row = next(c for c in report["checks"] if c["id"] == "config")
    assert row["state"] == "fail"
    assert "cannot be read" in row["fix"] and "pane inside a pool" in row["fix"]
    assert "of another pool" not in row["fix"] and the_leaks(row["fix"], OF_B) == []
    plain = doctor.collect(False, None, who=pools.Caller("human", None, None))
    assert "cannot be read" not in next(c for c in plain["checks"] if c["id"] == "config")["fix"]


def test_doctor_fix_installs_the_codex_integration_per_codex_home(env, home, monkeypatch):
    """Two sessions with two Codex homes: --fix installs Herdr's integration into each home, and the two rows can be
    told apart (their ids differ: one id per home, not two rows named alike)."""
    a, b = str(home / ".codex_a"), str(home / ".codex_b")
    env.config(f'[[project]]\nname = "px"\npath = "{home}"\nagent = "codex"\n'
               f'[[profile]]\nname = "a"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_a", CODEX_HOME = "{a}" }}\n'
               f'[[profile]]\nname = "b"\nenv = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_b", CODEX_HOME = "{b}" }}\n'
               '[[session]]\nname = "sa"\nprofile = "a"\n[[session]]\nname = "sb"\nprofile = "b"\n')
    installed = []
    monkeypatch.setattr(doctor.shutil, "which", lambda name: f"/bin/{name}")
    monkeypatch.setattr(doctor.setup, "integration_state", lambda kind, e=None: "missing")
    monkeypatch.setattr(doctor.setup, "install_integration", lambda kind, e=None: installed.append((kind, dict(e))))
    report = doctor.collect(fix=True, out=None)
    assert installed == [("codex", {"CODEX_HOME": a}), ("codex", {"CODEX_HOME": b})]
    rows = [c for c in report["checks"] if c["id"].startswith("integration:")]
    assert [a in c["what"] for c in rows] == [True, False] and [b in c["what"] for c in rows] == [False, True]
    assert len({c["id"] for c in rows}) == 2


EXTRA_B = '''
[[profile]]
name = "prof-b2"
pool = "poolb"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_b2" }}
[[session]]
name = "sess-b2"
profile = "prof-b2"
projects = ["projbb"]
'''


def twin(name):
    return {"name": name, "pane_id": "w1:p1", "agent_status": "idle"}


def test_agent_twice_rows_are_hidden_from_an_agent_of_another_pool(walled, home, capsys, monkeypatch, fake_herdr):
    """twinbb runs in two sessions of pool B: a row of pool B. A person sees it; an agent of pool A does not, and the
    hidden line counts it. An agent in a session of each pool writes two state files (one tree per pool): no row, and
    that is intended (each pool has its own state tree, so the two instances do not clash)."""
    (home / ".claude_b2").mkdir()
    walled.config(TWO_POOLS.format(home=home) + EXTRA_B.format(home=home))
    run_of = lambda *agents: {"running": True, "workspaces": [], "agents": list(agents)}      # noqa: E731
    fake_herdr.set({"sessions": {"sess-a": run_of(twin("crossbb")),
                                 "sess-b": run_of(twin("twinbb"), twin("crossbb")),
                                 "sess-b2": run_of(twin("twinbb"))}})
    everything, by = walled.json(capsys)
    assert by["agent_twice:twinbb"]["state"] == "warn" and "sess-b, sess-b2" in by["agent_twice:twinbb"]["what"]
    assert "agent_twice:crossbb" not in by
    as_caller(monkeypatch, "sess-a")
    code, out, err = cli_doctor(capsys)
    assert "twinbb" not in out + err and "sess-b2" not in out + err
    code, out, _ = cli_doctor(capsys, "--json")
    seen = json.loads(out)
    assert not [c for c in seen["checks"] if c["id"].startswith("agent_twice")]
    assert seen["hidden"] == len(everything["checks"]) - len(seen["checks"])
    assert seen["warnings"] == everything["warnings"]                       # hiding is a view: the count stays


DEFAULT_SESSION = '''
[[profile]]
name = "prof-d"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_d" }}
[[session]]
name = "sess-d"
profile = "prof-d"
'''


def test_state_legacy_rows_are_the_default_pools_and_hidden_from_an_agent_of_another_pool(walled, home, capsys, monkeypatch):
    """Only the default pool ever had the pre-0.10.0 state names, so that row names `default`: a person and an agent of
    the default pool see it, an agent of pool A does not."""
    (home / ".claude_d").mkdir()
    walled.config(TWO_POOLS.format(home=home) + DEFAULT_SESSION.format(home=home))
    state_files(home, **{"agentdd": 1000, "sess-d-agentdd": 2000})
    _, by = walled.json(capsys)
    assert by["state_legacy:sess-d/agentdd"]["state"] == "warn"
    as_caller(monkeypatch, "sess-a")
    code, out, err = cli_doctor(capsys)
    assert "agentdd" not in out + err and "sess-d" not in out + err
    as_caller(monkeypatch, "sess-d")
    code, out, err = cli_doctor(capsys)
    assert "sess-d-agentdd" in out


def test_doctor_warns_about_a_slot_beyond_light_slots(env, capsys, tmp_path):
    """Another implementation of the lock may use more light slots than [lanes] light_slots counts."""
    lock_dir = tmp_path / "lanes"
    (lock_dir / "heavy-lane.light" / "slot-2").mkdir(parents=True)
    env.config(f'[lanes]\nlock_dir = "{lock_dir}"\nlight_slots = 2\n')
    code, out = env.run(capsys)
    assert "  ! lane_lock:" in out and "slot-2" in out and "light_slots = 2" in out
    env.config(f'[lanes]\nlock_dir = "{lock_dir}"\nlight_slots = 3\n')
    code, out = env.run(capsys)
    assert f"  ✓ lane_lock: {lock_dir} writable, lane free" in out


def test_doctor_warns_about_a_dead_light_slot_holder(env, capsys, tmp_path):
    from herdr_kit import lane_lock
    lock_dir = tmp_path / "lanes"
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    lane_lock.try_acquire_light(str(lock_dir), 2, pid=dead.pid, cwd=str(tmp_path), argv=["x"], owner="ghost")
    env.config(f'[lanes]\nlock_dir = "{lock_dir}"\n')
    code, out = env.run(capsys)
    assert "  ! lane_lock: the holder of light slot 0, 'ghost'" in out and "abort --lane light" in out


READ_HELP_ANSI = "Options:\n      --format <FORMAT>\n          [possible values: text, ansi]\n"
READ_HELP_OLD = "Options:\n      --source <SOURCE>\n      --lines <N>\n"


def test_doctor_warns_when_herdr_cannot_read_ansi(env, capsys, fake_herdr):
    fake_herdr.set({"sessions": {}, "read_help": READ_HELP_OLD})
    _, by = env.json(capsys)
    row = by["input_guard"]
    assert row["state"] == "warn" and row["fix"] == "herdr update"
    assert row["what"] == "herdr cannot read a pane with its colours: prompts are typed without looking at the input box"
    fake_herdr.set({"sessions": {}, "read_help": READ_HELP_ANSI})
    _, by = env.json(capsys)
    assert by["input_guard"]["state"] == "ok" and by["input_guard"]["what"] == "input box checked before every prompt"
    env.config("[features]\ninput_guard = false\n")
    _, by = env.json(capsys)
    assert by["input_guard"]["state"] == "optional"
    assert by["input_guard"]["what"] == "input box not checked ([features] input_guard = false)"
    asked = [c["args"] for c in fake_herdr.calls() if c["args"][:2] == ["agent", "read"]]
    assert asked and set(map(tuple, asked)) == {("agent", "read", "--help")}
