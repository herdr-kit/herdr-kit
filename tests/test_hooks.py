# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

import json

from herdr_kit import cli, hooks

CONFIG = """
[[session]]
name = "s1"

[[project]]
name = "app"
path = "{path}"
agents = ["App-Lead", "App-Main"]
layout = "split-right"
start_prompts = {{ "App-Lead" = "/lead-start" }}
[[project.tabs]]
label = "Station"
"""


def setup(home, write_config, fake_herdr, monkeypatch, status="idle", pgid=100):
    write_config(CONFIG.format(path=home))
    fake_herdr.set({"sessions": {"s1": {"running": True, "workspaces": [
        {"id": "w1", "label": "app", "tabs": [{"tab_id": "w1:t1", "label": "Agents"},
                                               {"tab_id": "w1:t2", "label": "Station"}],
         "panes": [{"pane_id": "w1:p1", "tab_id": "w1:t1"}, {"pane_id": "w1:p2", "tab_id": "w1:t1"}]}],
        "agents": [{"name": "app-lead", "pane_id": "w1:p1", "agent_status": status, "pgid": pgid},
                   {"name": "app-main", "pane_id": "w1:p2", "agent_status": "idle", "pgid": 200}]}}})
    monkeypatch.setenv("HERDR_SESSION", "s1")
    monkeypatch.setenv("HERDR_PLUGIN_STATE_DIR", str(home / "plugin-state"))


def fire(monkeypatch, pane):
    monkeypatch.setenv("HERDR_PLUGIN_EVENT_JSON", json.dumps({"data": {"pane_id": pane}}))
    hooks.start_prompt()


def prompts(fake_herdr):
    return [c["args"][2:] for c in fake_herdr.calls() if c["args"][:2] == ["agent", "prompt"]]


def set_agent(fake_herdr, **kw):
    st = fake_herdr.state()
    st["sessions"]["s1"]["agents"][0].update(kw)
    fake_herdr.set(st)


def test_start_prompt_once_per_process(home, write_config, fake_herdr, monkeypatch):
    setup(home, write_config, fake_herdr, monkeypatch)
    fire(monkeypatch, "w1:p1")
    fire(monkeypatch, "w1:p1")                    # same process: not again
    assert prompts(fake_herdr) == [["app-lead", "/lead-start"]]
    set_agent(fake_herdr, pgid=101)               # resumed after a server restart: new process
    fire(monkeypatch, "w1:p1")
    assert prompts(fake_herdr) == [["app-lead", "/lead-start"]] * 2


def test_start_prompt_waits_while_working_and_skips_agents_without_one(home, write_config, fake_herdr, monkeypatch):
    setup(home, write_config, fake_herdr, monkeypatch, status="working")
    fire(monkeypatch, "w1:p1")
    fire(monkeypatch, "w1:p2")                    # app-main has no start prompt
    assert prompts(fake_herdr) == []
    set_agent(fake_herdr, agent_status="done")
    fire(monkeypatch, "w1:p1")
    assert prompts(fake_herdr) == [["app-lead", "/lead-start"]]


DRAFT = "\n".join(["─" * 40, "❯\xa0half a sente", "─" * 40])


def test_a_start_prompt_held_by_a_draft_is_owed(home, write_config, fake_herdr, monkeypatch, capsys):
    setup(home, write_config, fake_herdr, monkeypatch)
    set_agent(fake_herdr, screen=DRAFT)
    fire(monkeypatch, "w1:p1")
    assert prompts(fake_herdr) == []
    assert "start prompt not sent to app-lead" in capsys.readouterr().out
    sent = home / "plugin-state" / "start-prompts.json"
    assert not sent.exists() or "s1/app-lead" not in json.loads(sent.read_text())
    owed = hooks.owed_starts("s1")
    assert list(owed) == ["app-lead"] and owed["app-lead"]["pane"] == "w1:p1" and owed["app-lead"]["process"] == "100"
    set_agent(fake_herdr, screen="")              # the next idle event sends it and settles the debt
    fire(monkeypatch, "w1:p1")
    assert prompts(fake_herdr) == [["app-lead", "/lead-start"]]
    assert hooks.owed_starts("s1") == {}


def test_start_prompts_must_name_an_agent(home, write_config):
    from herdr_kit import config
    write_config(CONFIG.format(path=home).replace('"App-Lead" = "/lead-start"', '"Nobody" = "/x"'))
    try:
        config.load()
    except config.ConfigError as e:
        assert "'Nobody' is not one of agents" in str(e)
    else:
        raise AssertionError("expected ConfigError")


def test_focus_workspace_and_tab(home, write_config, fake_herdr, monkeypatch):
    setup(home, write_config, fake_herdr, monkeypatch)
    monkeypatch.setattr(hooks, "use_ghostty", lambda cfg: False)
    assert cli.main(["focus", "app", "--tab", "Station"]) == 0
    calls = [c["args"] for c in fake_herdr.calls() if c["args"][1:2] == ["focus"]]
    assert calls == [["workspace", "focus", "w1"], ["tab", "focus", "w1:t2"]]


def test_tab_ports_validated_and_clashes_reported(home, write_config):
    from herdr_kit import config
    base = CONFIG.format(path=home)
    write_config(base + 'ports = [3000]\n[[project]]\nname = "other"\npath = "{0}"\n[[project.tabs]]\nlabel = "Dev"\nports = [3000, 5173]\n'.format(home))
    assert config.port_clashes(config.load()) == {3000: ["app/Station", "other/Dev"]}
    write_config(base + 'ports = ["3000"]\n')
    try:
        config.load()
    except config.ConfigError as e:
        assert "use TCP port numbers" in str(e)
    else:
        raise AssertionError("expected ConfigError")


def test_port_holders_finds_listener_and_its_project(home, write_config, monkeypatch):
    import shutil
    import socket

    import pytest
    from herdr_kit import config
    if not shutil.which("lsof"):
        pytest.skip("lsof not installed")
    monkeypatch.chdir(home)
    write_config(CONFIG.format(path=home))
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        s.listen()
        port = s.getsockname()[1]
        held = hooks.port_holders(config.load(), [port, 1])
    assert len(held) == 1 and held[0][0] == port and "project app" in held[0][1]


def test_lazy_tab_does_not_start_when_a_port_is_taken(home, write_config, fake_herdr, monkeypatch):
    setup(home, write_config, fake_herdr, monkeypatch)
    write_config(CONFIG.format(path=home) + 'lazy_command = "npm run dev"\nports = [3000]\n')
    st = fake_herdr.state()
    st["sessions"]["s1"]["workspaces"][0]["panes"].append({"pane_id": "w1:p3", "tab_id": "w1:t2", "label": "Station"})
    fake_herdr.set(st)
    monkeypatch.setenv("HERDR_PLUGIN_EVENT_JSON", json.dumps({"data": {"tab_id": "w1:t2"}}))
    monkeypatch.setattr(hooks, "running_elsewhere", lambda *a: None)
    monkeypatch.setattr(hooks, "port_holders", lambda cfg, ports: [(3000, "node (pid 1, project other)")])
    hooks.lazy_tab()
    runs = [c["args"][3] for c in fake_herdr.calls() if c["args"][:2] == ["pane", "run"]]
    assert len(runs) == 1 and "port 3000 is taken by node" in runs[0] and runs[0].startswith("echo ")
    monkeypatch.setattr(hooks, "port_holders", lambda cfg, ports: [])
    (home / "plugin-state" / "lazy-locks" / "s1-w1_p3").rmdir()
    hooks.lazy_tab()
    runs = [c["args"][3] for c in fake_herdr.calls() if c["args"][:2] == ["pane", "run"]]
    assert runs[-1] == "npm run dev"


def test_an_agent_the_handoff_started_gets_no_start_prompt(home, write_config, fake_herdr, monkeypatch):
    setup(home, write_config, fake_herdr, monkeypatch)
    hooks.remember_start_prompt("s1", "app-lead", "w1:p1")
    fire(monkeypatch, "w1:p1")
    assert prompts(fake_herdr) == []
    set_agent(fake_herdr, pgid=101)               # its next process (a restart later) gets it as before
    fire(monkeypatch, "w1:p1")
    assert prompts(fake_herdr) == [["app-lead", "/lead-start"]]


def test_no_start_prompt_while_a_handoff_into_the_session_starts_the_agent(home, write_config, fake_herdr, monkeypatch):
    from herdr_kit import handoff_progress
    setup(home, write_config, fake_herdr, monkeypatch)
    handoff_progress.begin({"from": "s0", "to": "s1", "move": [{"agent": "app-lead"}]})
    fire(monkeypatch, "w1:p1")
    assert prompts(fake_herdr) == []


# --- plugin/hook.sh fast path: a status event with nothing to do never starts Python (R6) ----------

NO_PROMPTS = CONFIG.replace('start_prompts = {{ "App-Lead" = "/lead-start" }}\n', "")


def run_sh(home, hook, status="working", pane="w1:p1", raw=None, state=None):
    """Run `sh plugin/hook.sh <hook>` against a stub bin/herdr-kit; True when the stub (= Python) was started."""
    import os
    import shutil
    import subprocess
    plugin = home / "plugin-copy"
    (plugin / "bin").mkdir(parents=True, exist_ok=True)
    (plugin / "plugin").mkdir(exist_ok=True)
    shutil.copy(hooks.ROOT / "plugin" / "hook.sh", plugin / "plugin" / "hook.sh")
    stub = plugin / "bin" / "herdr-kit"
    stub.write_text(f"#!/bin/sh\necho called >> {home}/stub-calls\n")
    stub.chmod(0o755)
    data = {"pane_id": pane, "workspace_id": pane.split(":")[0], **({"agent_status": status} if status else {})}
    env = {**os.environ, "HERDR_SESSION": "s1", "HERDR_PLUGIN_STATE_DIR": str(state or home / "plugin-state"),
           "HERDR_PLUGIN_EVENT_JSON": raw if raw is not None else json.dumps({"event": "x", "data": data})}
    (home / "stub-calls").unlink(missing_ok=True)
    subprocess.run(["sh", str(plugin / "plugin" / "hook.sh"), hook], env=env, check=True, capture_output=True)
    return (home / "stub-calls").exists()


def test_status_change_to_working_never_starts_python_for_start_prompt(home, write_config):
    write_config(CONFIG.format(path=home))
    assert not run_sh(home, "start-prompt", "working")
    assert run_sh(home, "start-prompt", "idle")        # an idle agent still goes to Python (no cache yet)


def test_a_pane_without_a_start_prompt_never_starts_python_again(home, write_config, fake_herdr, monkeypatch):
    setup(home, write_config, fake_herdr, monkeypatch)
    write_config(NO_PROMPTS.format(path=home))
    assert run_sh(home, "start-prompt", "idle")        # the first event asks Python, which records "none"
    monkeypatch.setenv("HERDR_PLUGIN_EVENT_JSON", json.dumps({"data": {"pane_id": "w1:p1", "agent_status": "idle"}}))
    hooks.start_prompt()
    assert not run_sh(home, "start-prompt", "idle")
    assert not run_sh(home, "start-prompt", "done")
    assert run_sh(home, "start-prompt", "idle", pane="w1:p2")      # another pane has not been asked yet


def test_notify_skips_a_status_it_does_not_notify(home, write_config, fake_herdr, monkeypatch):
    setup(home, write_config, fake_herdr, monkeypatch)
    monkeypatch.setenv("HERDR_PLUGIN_EVENT_JSON", json.dumps({"data": {"pane_id": "w1:p1", "agent_status": "working"}}))
    hooks.notify()                                     # records the statuses that notify (default: blocked, done)
    assert (home / "plugin-state" / "hook-cache" / "notify-on").read_text().split() == ["blocked", "done"]
    assert not run_sh(home, "notify", "working")
    assert not run_sh(home, "notify", "idle")
    assert run_sh(home, "notify", "done")
    assert run_sh(home, "notify", "blocked")


def test_a_newer_config_drops_the_cache(home, write_config, fake_herdr, monkeypatch):
    import os
    import time
    setup(home, write_config, fake_herdr, monkeypatch)
    monkeypatch.setenv("HERDR_PLUGIN_EVENT_JSON", json.dumps({"data": {"pane_id": "w1:p1", "agent_status": "working"}}))
    hooks.notify()
    assert not run_sh(home, "notify", "idle")
    cfg = home / ".config" / "herdr-kit" / "config.toml"
    later = time.time() + 5
    os.utime(cfg, (later, later))                      # the config changed after the cache was written
    assert run_sh(home, "notify", "idle")


def test_an_event_without_status_falls_through_to_python(home, write_config):
    write_config(CONFIG.format(path=home))
    for hook in ("start-prompt", "notify"):             # pane.agent_detected carries no agent_status
        assert run_sh(home, hook, status=None)


def test_malformed_event_json_falls_through(home, write_config):
    write_config(CONFIG.format(path=home))
    for raw in ("", "not json", '{"data": {"agent_status": "working"', '{"data": {"agent_status": 5}}'):
        assert run_sh(home, "start-prompt", raw=raw), raw


def test_start_prompt_makes_one_herdr_call(home, write_config, fake_herdr, monkeypatch):
    setup(home, write_config, fake_herdr, monkeypatch)
    monkeypatch.setenv("HERDR_PLUGIN_EVENT_JSON", json.dumps(
        {"data": {"pane_id": "w1:p2", "workspace_id": "w1", "agent_status": "idle"}}))
    hooks.start_prompt()                                # app-main has no start prompt in any project
    assert [c["args"][:2] for c in fake_herdr.calls()] == [["agent", "get"]]


def test_an_unreadable_workspace_never_caches_none(home, write_config, fake_herdr, monkeypatch):
    """A transient `workspace get` failure says nothing about the project: no cache, the next event asks again."""
    setup(home, write_config, fake_herdr, monkeypatch)
    monkeypatch.setattr(hooks, "workspace_label", lambda *a, **k: "")
    monkeypatch.setenv("HERDR_PLUGIN_EVENT_JSON", json.dumps({"data": {"pane_id": "w1:p1", "agent_status": "idle"}}))
    hooks.start_prompt()
    assert not list((home / "plugin-state" / "hook-cache").glob("start-prompt-none-*")) \
        if (home / "plugin-state" / "hook-cache").exists() else True


def test_a_newer_include_or_machine_file_drops_the_cache(home, write_config, fake_herdr, monkeypatch):
    import os
    import time
    setup(home, write_config, fake_herdr, monkeypatch)
    monkeypatch.setenv("HERDR_PLUGIN_EVENT_JSON", json.dumps({"data": {"pane_id": "w1:p1", "agent_status": "working"}}))
    hooks.notify()
    assert not run_sh(home, "notify", "idle")
    team = home / ".config" / "herdr-kit" / "team.toml"
    team.write_text("")
    later = time.time() + 5
    os.utime(team, (later, later))                      # an include file in the config folder changed
    assert run_sh(home, "notify", "idle")
    team.unlink()
    hooks.notify()
    machine = home / "elsewhere.toml"
    machine.write_text("")
    os.utime(machine, (later + 5, later + 5))
    monkeypatch.setenv("HERDR_KIT_MACHINE_CONFIG", str(machine))
    assert run_sh(home, "notify", "idle")
