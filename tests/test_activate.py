# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

import json
import os
import time
import types
from pathlib import Path
from datetime import datetime, timezone

import pytest
from test_inputbox import DRAFT

from herdr_kit import activate, compact, config


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


NOW = time.time()


@pytest.fixture
def env(home, write_config, fake_herdr, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    cdir = home / ".claude_x"
    (cdir / "plugins").mkdir(parents=True)
    (home / "rk").mkdir()
    write_config(f'''
[[session]]
name = "s1"
env = {{ CLAUDE_CONFIG_DIR = "{cdir}" }}
[[project]]
name = "rk"
path = "~/rk"
agents = ["reviewer", "main"]
''')
    started = {"w1:p1": NOW - 7200, "w1:p2": NOW - 7200}
    monkeypatch.setattr(activate, "process_start", lambda sname, pane: started.get(pane))
    panes = {"reviewer": "", "main": ""}
    monkeypatch.setattr(activate, "pane_text", lambda sname, agent, lines=80: panes[agent])
    # only activate's clock: subprocess sleeps through time.sleep too (tests/test_personas.py, clock)
    monkeypatch.setattr(activate, "time", types.SimpleNamespace(
        time=time.time, monotonic=time.monotonic,
        sleep=lambda s: panes.update({a: panes[a] + "\nReloaded: 3 plugins" for a in replies})))
    replies = set()
    monkeypatch.setattr(activate, "VERIFY_SECONDS", 0.3)
    import herdr_kit.hooks
    monkeypatch.setattr(herdr_kit.hooks, "attached", lambda session: False)

    class Env:
        cfg = config.load()

        def plugins(self, updated):
            (cdir / "plugins" / "installed_plugins.json").write_text(json.dumps({"version": 2, "plugins": {
                "agentic-roles-plugin@acme": [{"scope": "user", "version": "1.9.0", "lastUpdated": iso(updated)}],
                "old-plugin@acme": [{"scope": "project", "version": "1.0.0", "lastUpdated": iso(updated)}]}}))

        def agents(self, reviewer="idle", main="idle", focused=False):
            fake_herdr.set({"sessions": {"s1": {"running": True, "workspaces": [], "agents": [
                {"name": "reviewer", "agent": "claude", "pane_id": "w1:p1", "agent_status": reviewer, "focused": focused,
                 "agent_session": {"value": "sid-reviewer"}},
                {"name": "main", "agent": "claude", "pane_id": "w1:p2", "agent_status": main,
                 "agent_session": {"value": "sid-main"}}]}}})

        def answers(self, *agents):
            replies.update(agents)

        def prompts(self):
            return [(c["args"][2], c["args"][3]) for c in fake_herdr.calls() if c["args"][:2] == ["agent", "prompt"]]

        def transcript(self, sid, entry):
            d = cdir / "projects" / "-rk"
            d.mkdir(parents=True, exist_ok=True)
            with open(d / f"{sid}.jsonl", "a") as fh:
                fh.write(json.dumps(entry) + "\n")
    return Env()


def test_drift_lists_user_plugins_updated_after_the_process_started(env):
    env.plugins(NOW - 600)
    env.agents()
    rows = {r["agent"]: r for r in activate.rows(env.cfg)}
    assert rows["reviewer"]["stale"] == ["agentic-roles-plugin@acme 1.9.0"]      # project scope is not ours
    env.plugins(NOW - 9000)
    assert all(not r["stale"] for r in activate.rows(env.cfg))


def records(env_home, *entries):
    """installed_plugins.json with agentic-roles-plugin@acme records in this order: (scope, version, updated,
    projectPath); each version's installPath exists unless the version ends in "-gone"."""
    cache = env_home / ".claude_x" / "plugins" / "cache" / "acme" / "agentic-roles-plugin"
    out = []
    for sc, v, at, pp in entries:
        (cache / v).mkdir(parents=True, exist_ok=True) if not v.endswith("-gone") else None
        out.append({"scope": sc, "version": v, "lastUpdated": iso(at), "installPath": str(cache / v),
                    **({"projectPath": str(pp)} if pp else {})})
    f = env_home / ".claude_x" / "plugins" / "installed_plugins.json"
    f.write_text(json.dumps({"version": 2, "plugins": {"agentic-roles-plugin@acme": out}}))


def agents_in(fake_herdr, **cwds):
    fake_herdr.set({"sessions": {"s1": {"running": True, "workspaces": [], "agents": [
        {"name": name, "agent": "claude", "pane_id": f"w1:p{n}", "agent_status": "idle", "cwd": str(cwd),
         "agent_session": {"value": f"sid-{name}"}} for n, (name, cwd) in enumerate(cwds.items(), 1)]}}})


def git(*args):
    import subprocess
    subprocess.run(["git", "-c", "user.email=t@example.org", "-c", "user.name=t", *args], check=True,
                   capture_output=True)


LOADER = json.loads((Path(__file__).parent / "fixtures" / "loader-cases.json").read_text())


LOADER_SHA256 = "de27fd754747a338167779c91db0794f04cfcc78006345c6089db10a19073bc2"


def test_the_loader_cases_change_only_on_purpose():
    """The cases mirror an internal fixture of the same loader rule: a change here must be made there too (and the
    other way round), so this pin fails until the hash is updated with it."""
    import hashlib
    path = Path(__file__).parent / "fixtures" / "loader-cases.json"
    assert hashlib.sha256(path.read_bytes()).hexdigest() == LOADER_SHA256


@pytest.mark.parametrize("case", LOADER["cases"], ids=[c["name"][:60] for c in LOADER["cases"]])
def test_the_loader_rule_matches_the_shared_cases(case):
    """The same cases as agentic-roles' pin-drift (fixtures/loader-cases.json): drift and pin-drift agree."""
    raw = [{k: v for k, v in e.items() if not (k == "installPath" and i in case["noInstallPath"])}
           for i, e in enumerate(LOADER["records"])]
    recs = [activate.record(e) for e in raw]
    got = activate.choose(recs, case["cwd"], root_of=lambda p: case["roots"].get(p),
                          exists=lambda p: p not in case["missing"])
    assert (recs.index(got), got["version"]) == (case["expect"]["index"], case["expect"]["version"])




def test_the_first_applicable_record_in_file_order_loads_not_the_project_one(env, home, fake_herdr):
    """Claude Code 2.1.296 has no scope precedence: of the records that apply in a folder it loads the first in
    the file's order. A real layout: the user record first, so the folder runs the user version."""
    rk = home / "rk"
    records(home, ("user", "1.11.1", NOW - 600, None), ("project", "1.10.0", NOW - 90000, rk))
    agents_in(fake_herdr, reviewer=rk)
    row = activate.rows(env.cfg)[0]
    assert row["stale"] == ["agentic-roles-plugin@acme 1.11.1"] and row["behind"] == []


def test_a_project_record_first_in_the_file_keeps_its_folder_behind(env, home, fake_herdr, capsys):
    rk = home / "rk"
    records(home, ("project", "1.10.0", NOW - 90000, rk), ("user", "1.11.1", NOW - 600, None))
    agents_in(fake_herdr, reviewer=rk, main=home)
    rows = {r["agent"]: r for r in activate.rows(env.cfg)}
    assert rows["reviewer"]["stale"] == [] and rows["main"]["stale"] == ["agentic-roles-plugin@acme 1.11.1"]
    assert rows["reviewer"]["behind"] == [{"plugin": "agentic-roles-plugin@acme", "version": "1.10.0",
                                           "scope": "project", "user_version": "1.11.1"}]
    assert rows["main"]["behind"] == []
    activate.drift(env.cfg)
    assert "[project record behind: agentic-roles-plugin@acme 1.10.0 < 1.11.1]" in capsys.readouterr().out


def test_a_record_whose_install_is_gone_is_passed_over(env, home, fake_herdr):
    rk = home / "rk"
    records(home, ("project", "1.10.0-gone", NOW - 90000, rk), ("user", "1.11.1", NOW - 600, None))
    agents_in(fake_herdr, reviewer=rk)
    row = activate.rows(env.cfg)[0]
    assert row["stale"] == ["agentic-roles-plugin@acme 1.11.1"] and row["behind"] == []


def test_a_project_record_applies_in_the_whole_checkout_and_its_worktrees(env, home, fake_herdr):
    rk = home / "rk"
    git("init", "-q", str(rk))
    git("-C", str(rk), "commit", "-q", "--allow-empty", "-m", "x")
    git("-C", str(rk), "worktree", "add", "-q", str(home / "rk-wt"))
    (rk / "sub").mkdir()
    (home / "plain" / "sub").mkdir(parents=True)
    records(home, ("project", "1.10.0", NOW - 90000, rk), ("project", "1.9.0", NOW - 90000, home / "plain"),
            ("user", "1.11.1", NOW - 600, None))
    agents_in(fake_herdr, sub=rk / "sub", wt=home / "rk-wt", plain=home / "plain" / "sub")
    rows = {r["agent"]: r for r in activate.rows(env.cfg)}
    assert [b["version"] for b in rows["sub"]["behind"]] == ["1.10.0"]
    assert [b["version"] for b in rows["wt"]["behind"]] == ["1.10.0"]
    assert rows["plain"]["behind"] == []           # not a git checkout: only the exact folder counts


def test_a_submodule_and_a_separate_git_dir_repository_are_their_own_root(home):
    rk = home / "rk"
    git("init", "-q", str(rk))
    git("-C", str(rk), "commit", "-q", "--allow-empty", "-m", "x")
    lib = home / "lib"
    git("init", "-q", str(lib))
    git("-C", str(lib), "commit", "-q", "--allow-empty", "-m", "x")
    git("-C", str(rk), "-c", "protocol.file.allow=always", "submodule", "add", "-q", str(lib), "vendor/lib")
    sep = home / "sep"
    git("init", "-q", "--separate-git-dir", str(home / "sep-git"), str(sep))
    real = os.path.realpath
    assert real(activate.checkout_root(str(rk / "vendor" / "lib"))) == real(rk / "vendor" / "lib")
    assert real(activate.checkout_root(str(sep))) == real(sep)
    assert real(activate.checkout_root(str(rk))) == real(rk)


def test_a_record_without_a_folder_matches_no_folder(env, home, fake_herdr, monkeypatch):
    rk = home / "rk"
    monkeypatch.chdir(rk)                             # realpath("") is the process's folder: must not match it
    records(home, ("project", "1.10.0", NOW - 90000, None), ("user", "1.11.1", NOW - 90000, None))
    agents_in(fake_herdr, reviewer=rk)
    row = activate.rows(env.cfg)[0]
    assert row["behind"] == [] and activate.installed(home / ".claude_x", rk)[0][1] == "1.11.1"


def test_drift_names_the_scope_of_the_record_behind(env, home, fake_herdr, capsys):
    rk = home / "rk"
    records(home, ("local", "1.10.0", NOW - 90000, rk), ("user", "1.11.1", NOW - 90000, None))
    agents_in(fake_herdr, reviewer=rk)
    activate.drift(env.cfg)
    assert "[local record behind: agentic-roles-plugin@acme 1.10.0 < 1.11.1]" in capsys.readouterr().out


def test_only_a_typed_reload_counts(env):
    env.plugins(NOW - 600)
    env.agents()
    env.transcript("sid-reviewer", {"type": "assistant", "timestamp": iso(NOW - 60), "message": {"content": [
        {"type": "text", "text": "<command-name>/reload-plugins</command-name>"}]}})
    assert {r["agent"]: r["stale"] for r in activate.rows(env.cfg)}["reviewer"]
    env.transcript("sid-reviewer", {"type": "user", "timestamp": iso(NOW - 60),
                              "message": {"content": "<command-name>/reload-plugins</command-name>\n"}})
    assert not {r["agent"]: r["stale"] for r in activate.rows(env.cfg)}["reviewer"]


def test_a_reload_before_a_clear_counts(env):
    env.plugins(NOW - 600)
    env.agents()
    env.transcript("sid-before-clear", {"type": "user", "timestamp": iso(NOW - 60),
                                        "message": {"content": "<command-name>/reload-plugins</command-name>\n"}})
    assert {r["agent"]: r["stale"] for r in activate.rows(env.cfg)}["reviewer"]
    with compact.state() as data:                # the daemon saw the pane's earlier conversation
        data["s1/w1:p1"] = {"sid": "sid-reviewer", "past_sids": ["sid-before-clear"]}
    assert not {r["agent"]: r["stale"] for r in activate.rows(env.cfg)}["reviewer"]


def test_pane_sids_lists_each_conversation_once(env):
    state = {"s1/w1:p1": {"sid": "sid-a", "past_sids": ["sid-a", "sid-b", "sid-b"]}}
    ag = {"pane_id": "w1:p1", "agent_session": {"value": "sid-a"}}
    assert activate.pane_sids("s1", ag, state) == ["sid-a", "sid-b"]


def test_reload_idle_agents_skips_working_and_held(env, capsys):
    env.plugins(NOW - 600)
    env.agents(main="working")
    env.answers("reviewer")
    done = {r["agent"]: r for r in activate.reload(env.cfg)}
    assert env.prompts() == [("reviewer", "/reload-plugins")]
    assert done["reviewer"]["action"] == "reloaded" and done["reviewer"]["reason"].startswith("Reloaded:")
    assert done["main"]["action"] == "skip" and "working" in done["main"]["reason"]
    assert [r["agent"] for r in activate.rows(env.cfg) if r["stale"]] == ["main"]   # remembered
    assert [e["action"] for e in map(json.loads, compact.log_path().read_text().splitlines())] == ["plugins_reloaded"]
    compact.holds_path().write_text(json.dumps({"s1/w1:p2": {"until": time.time() + 600, "reason": "deploy"}}))
    env.agents()
    assert {r["agent"]: r["reason"] for r in activate.reload(env.cfg)}["main"] == "hold (deploy)"


def test_reload_without_confirmation_fails_and_dry_run_sends_nothing(env):
    env.plugins(NOW - 600)
    env.agents()
    assert {r["action"] for r in activate.reload(env.cfg, dry_run=True)} == {"would reload"}
    assert env.prompts() == []
    done = activate.reload(env.cfg, agents=["reviewer"])
    assert [(r["agent"], r["action"]) for r in done] == [("reviewer", "failed")]


def test_reload_runs_the_restart_precheck_of_the_agents_rule(env, home, write_config):
    write_config(f'''
[[session]]
name = "s1"
env = {{ CLAUDE_CONFIG_DIR = "{home / '.claude_x'}" }}
[[project]]
name = "rk"
path = "~/rk"
agents = ["reviewer", "main"]
[compact]
restart_precheck_required = ["ma*"]
[[compact.rule]]
agents = ["main"]
restart_precheck = "test -f {home}/clear"
''')
    from herdr_kit import config as config_mod
    cfg = config_mod.load()
    env.plugins(NOW - 600)
    env.agents()
    env.answers("reviewer", "main")
    dry = {r["agent"]: r for r in activate.reload(cfg, dry_run=True)}
    assert dry["main"]["action"] == "skip" and "restart_precheck exit 1" in dry["main"]["reason"]
    assert dry["reviewer"]["action"] == "would reload"          # no rule, not required: no check
    done = {r["agent"]: r for r in activate.reload(cfg)}
    assert done["main"]["action"] == "skip" and env.prompts() == [("reviewer", "/reload-plugins")]
    (home / "clear").write_text("")
    env.agents()
    done = {r["agent"]: r for r in activate.reload(cfg, agents=["main"])}
    assert done["main"]["action"] == "reloaded"


def test_reload_skips_focused_pane_of_attached_session_and_ended_turn_counts_as_idle(env):
    env.plugins(NOW - 600)
    env.agents(main="working", focused=True)
    env.transcript("sid-main", {"type": "system", "subtype": "turn_duration", "timestamp": iso(NOW - 30)})
    env.answers("main")
    done = {r["agent"]: r for r in activate.reload(env.cfg, attached=lambda s: True)}
    assert done["reviewer"]["action"] == "skip" and "focused" in done["reviewer"]["reason"]
    assert done["main"]["action"] == "reloaded"          # turn ended, only background work
    assert env.prompts() == [("main", "/reload-plugins")]


def test_reload_over_a_draft_is_skipped_not_failed(env, fake_herdr):
    env.plugins(NOW - 600)
    env.agents()
    world = fake_herdr.state()
    world["sessions"]["s1"]["agents"][0]["screen"] = DRAFT         # the reviewer's input box holds unsent text
    fake_herdr.set(world)
    env.answers("reviewer")
    done = {r["agent"]: r for r in activate.reload(env.cfg, agents=["reviewer"])}
    assert done["reviewer"]["action"] == "skip" and done["reviewer"]["reason"] == "unsent text in the input box"
    assert env.prompts() == []
    assert not compact.log_path().exists() or "plugins_reload" not in compact.log_path().read_text()
    assert [r["agent"] for r in activate.rows(env.cfg) if r["stale"]] == ["reviewer", "main"]     # still owed


def test_fresh_state_is_checked_just_before_typing(env, monkeypatch):
    env.plugins(NOW - 600)
    env.agents()
    monkeypatch.setattr(activate, "changed", lambda r: "changed (working)" if r["agent"] == "reviewer" else "")
    env.answers("main")
    done = {r["agent"]: r for r in activate.reload(env.cfg)}
    assert done["reviewer"]["reason"] == "changed (working)" and done["main"]["action"] == "reloaded"


def test_drift_ages_count_from_when_the_loaded_version_was_superseded(env, home):
    cache = home / ".claude_x" / "plugins" / "cache" / "acme" / "agentic-roles-plugin"
    for version, orphaned in (("1.7.0", NOW - 9 * 86400), ("1.8.0", NOW - 8 * 86400)):
        (cache / version).mkdir(parents=True)
        (cache / version / ".orphaned_at").write_text(str(int(orphaned * 1000)))
    env.plugins(NOW - 600)
    env.agents()
    started = NOW - 8.5 * 86400                       # loaded 1.8.0 (1.7.0 was already superseded)
    activate.process_start = lambda sname, pane: started
    row = {r["agent"]: r for r in activate.rows(env.cfg)}["reviewer"]
    assert row["age"][0]["loaded"] == "1.8.0"
    assert row["age_days"] == 8.0 and row["purge_in"] == 6.0
    assert row["restart_step"] == "restart"   # idle, no hold, day 7..
    assert "due" not in row                   # deprecated in 0.9.10, removed in 0.10.4


def test_drift_without_a_marker_counts_from_the_current_install_and_flags_busy_agents(env):
    env.plugins(NOW - 11 * 86400)
    env.agents(reviewer="working")
    activate.process_start = lambda sname, pane: NOW - 12 * 86400
    row = {r["agent"]: r for r in activate.rows(env.cfg)}["reviewer"]
    assert row["age"][0]["loaded"] is None and row["purge_in"] is None
    assert row["age_days"] == 11.0 and row["restart_step"] == "owner"
    step = activate.restart_step
    assert step(8, "working", None) == "wait" and step(6.9, "idle", None) is None
    assert step(8, "idle", "deploy") == "wait"
    assert step(8, "idle (background)", None) == "wait"
    assert step(10, "idle (background)", None) == "owner"
    assert not hasattr(activate, "due") and not hasattr(activate, "DEPRECATED_DUE")


def test_drift_text_flags_the_owner_step(env, capsys):
    env.plugins(NOW - 11 * 86400)
    env.agents(reviewer="working")
    activate.process_start = lambda sname, pane: NOW - 12 * 86400
    activate.drift(env.cfg)
    assert "[to the owner]" in capsys.readouterr().out
    activate.drift(env.cfg, as_json=True)
    row = {r["agent"]: r for r in json.loads(capsys.readouterr().out)}["reviewer"]
    assert row["restart_step"] == "owner" and "due" not in row


def test_reload_names_a_session_or_agent_that_matches_nothing(env, capsys):
    env.plugins(NOW - 600)
    env.agents()
    assert activate.reload(env.cfg, sessions=["claude-x"], dry_run=True) == []
    out = capsys.readouterr().out
    assert "no agent in session claude-x" in out and "installed plugin versions" not in out
    assert activate.reload(env.cfg, agents=["ghost", "reviewer"], dry_run=True)[0]["agent"] == "reviewer"
    assert "no agent named ghost" in capsys.readouterr().out
    assert activate.reload(env.cfg, sessions=["s1"], agents=["ghost"], dry_run=True) == []
    out = capsys.readouterr().out
    assert "no agent named ghost in session s1" in out and "installed plugin versions" not in out


def test_rows_leave_a_session_without_claude_alone(env, home, write_config, fake_herdr):
    """A session whose profile takes no Claude has no Claude config dir: it is not read from ~/.claude (final review
    F6). The positive control is the Claude session beside it, counted in the same call."""
    cdir = home / ".claude_x"
    base = (home / ".config" / "herdr-kit" / "config.toml").read_text()
    write_config(base + f'[[profile]]\nname = "cxonly"\nproviders = ["codex"]\nenv = {{ CODEX_HOME = "{home}/.codex_x" }}\n'
                        '[[session]]\nname = "sc"\nprofile = "cxonly"\n')
    env.plugins(NOW - 3600)
    (home / ".claude" / "plugins").mkdir(parents=True)
    (home / ".claude" / "plugins" / "installed_plugins.json").write_text((cdir / "plugins" / "installed_plugins.json").read_text())
    agent = {"agent": "claude", "agent_status": "idle", "workspace_id": "w1"}
    fake_herdr.set({"sessions": {
        "s1": {"running": True, "workspaces": [], "agents": [
            {**agent, "name": "reviewer", "pane_id": "w1:p1", "agent_session": {"value": "sid-reviewer"}}]},
        "sc": {"running": True, "workspaces": [], "agents": [
            {**agent, "name": "ghost", "pane_id": "w1:p9", "agent_session": {"value": "sid-ghost"}}]}}})
    got = activate.rows(config.load(), now=NOW)
    assert [r["session"] for r in got] == ["s1"]


def reload_entry(at):
    return {"type": "user", "timestamp": iso(at), "message": {"content": "<command-name>/reload-plugins</command-name>\n"}}


def filler(env, sid, n=40):
    for _ in range(n):
        env.transcript(sid, {"type": "assistant", "timestamp": iso(NOW - 30),
                             "message": {"content": [{"type": "text", "text": "x" * 100}]}})


def test_a_reload_further_back_than_the_tail_window_counts(env, monkeypatch):
    monkeypatch.setattr(compact, "TAIL_BYTES", 512)    # 2026-12-03: a reload 10.5 MB back went unseen (8 MiB)
    env.plugins(NOW - 600)
    env.agents()
    env.transcript("sid-reviewer", reload_entry(NOW - 60))
    filler(env, "sid-reviewer")
    assert not {r["agent"]: r["stale"] for r in activate.rows(env.cfg)}["reviewer"]


def test_the_newest_of_several_far_reloads_counts(env, monkeypatch, home):
    monkeypatch.setattr(compact, "TAIL_BYTES", 512)
    env.transcript("sid-reviewer", reload_entry(NOW - 6000))
    filler(env, "sid-reviewer")
    env.transcript("sid-reviewer", reload_entry(NOW - 60))
    filler(env, "sid-reviewer")
    assert abs(activate.transcript_reload(home / ".claude_x", "sid-reviewer") - (NOW - 60)) < 1
