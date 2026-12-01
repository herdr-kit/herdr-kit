# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

# ruff: noqa: E501  (the goldens are the output as printed; some of its lines are long)

"""Literal goldens: what hk v0.62.2 printed and called for `start`, `up` and `open`, pinned as strings.

The placement work (v0.63.0) changes how `hk start` picks its session and what `reconcile` autostarts. For an install
whose sessions today give one answer, it must keep giving exactly that answer: the same stdout, the same stderr, the same
exit code and the same Herdr calls. A test that compares the command with itself cannot break that promise; these tests
compare it with what the old release actually did.

How the goldens were captured (2026-11-29): the installed release v0.62.2 (read only), once per scenario, in a fresh
tmp `$T` that holds exactly the fixture below (the config of the scenario, its project folders, the fake Herdr state):

    HOME=$T XDG_CONFIG_HOME=$T/.config XDG_STATE_HOME=$T/.local/state XDG_DATA_HOME=$T/.local/share \\
    XDG_CACHE_HOME=$T/.cache HERDR_BIN_PATH=<tests/fake_herdr.py> FAKE_HERDR_STATE=$T/herdr-state.json \\
    FAKE_HERDR_LOG=$T/herdr-calls.log PYTHONPATH=<release v0.62.2>/lib python3 -m herdr_kit <argv>

with every other `HERDR_*` variable unset (and `HERDR_ENV=1 HERDR_SESSION=sa` for the one agent scenario). Stdout,
stderr, the exit code and the fake's call log (`session` and `args` of each call) were kept; the tmp dir became `<HOME>`.
The capture script ran the scenario definitions between SCENARIOS-BEGIN and SCENARIOS-END below, so the test and the
capture build the same fixture. `[features] window_title = false` keeps `hk open` from spawning a detached helper; the
client `hk open` attaches is the fake, which answers with one JSON line (it is part of the stdout).

Later changes may add the read-only Herdr calls ruling C2 names (`session list`, `agent list` for a report-mode
placement); until they do, the calls below are exact."""
import json
import os
import sys

import pytest

from herdr_kit import cli, placement

# SCENARIOS-BEGIN
CONFIGS = {
    "one": '''
[features]
window_title = false
[[session]]
name = "sa"
env = { CLAUDE_CONFIG_DIR = "@HOME@/.claude_a" }
autostart = ["app"]
[[project]]
name = "app"
path = "@HOME@/app"
agents = ["Dev"]
''',
    "three": '''
[features]
window_title = false
[[session]]
name = "sa"
env = { CLAUDE_CONFIG_DIR = "@HOME@/.claude_a" }
autostart = ["*"]
projects = ["*"]
[[session]]
name = "sb"
env = { CLAUDE_CONFIG_DIR = "@HOME@/.claude_b" }
autostart = ["*"]
projects = ["*"]
[[session]]
name = "sc"
env = { CLAUDE_CONFIG_DIR = "@HOME@/.claude_c" }
autostart = ["*"]
projects = ["*"]
[[project]]
name = "app"
path = "@HOME@/app"
agents = ["Dev"]
[[project]]
name = "web"
path = "@HOME@/web"
agents = ["Web"]
''',
    "twopool": '''
[features]
window_title = false
[[profile]]
name = "pw"
pool = "work"
env = { CLAUDE_CONFIG_DIR = "@HOME@/.claude_w" }
[[profile]]
name = "pp"
pool = "private"
env = { CLAUDE_CONFIG_DIR = "@HOME@/.claude_p" }
[[session]]
name = "sa"
profile = "pw"
autostart = ["api"]
[[session]]
name = "sb"
profile = "pw"
autostart = ["api"]
[[session]]
name = "sc"
profile = "pp"
[[project]]
name = "api"
path = "@HOME@/api"
agents = ["Api"]
sessions = ["sa", "sb"]
[[project]]
name = "blog"
path = "@HOME@/blog"
agents = ["Blog"]
sessions = ["sc"]
''',
}

SESSIONS = {"one": ("sa",), "three": ("sa", "sb", "sc"), "twopool": ("sa", "sb", "sc")}
FOLDERS = {"one": ("app",), "three": ("app", "web"), "twopool": ("api", "blog")}

# id: (config, running sessions, caller session or None for a person, argv)
SCENARIOS = {
    "one-start": ("one", ("sa",), None, "start app"),
    "one-start-session": ("one", ("sa",), None, "start app --session sa"),
    "one-up": ("one", ("sa",), None, "up"),
    "one-open": ("one", ("sa",), None, "open sa"),
    "three-start-all-running": ("three", ("sa", "sb", "sc"), None, "start app"),
    "three-start-one-running": ("three", ("sb",), None, "start app"),
    "three-start-session": ("three", ("sa", "sb", "sc"), None, "start app --session sb"),
    "three-start-agent": ("three", ("sa", "sb", "sc"), "sa", "start app"),
    "three-up": ("three", ("sa", "sb", "sc"), None, "up all"),
    "three-up-one": ("three", ("sa", "sb", "sc"), None, "up sb"),
    "three-open": ("three", ("sa", "sb", "sc"), None, "open sa"),
    "twopool-start-session": ("twopool", ("sa", "sb", "sc"), None, "start api --session sb"),
    "twopool-up": ("twopool", ("sa", "sb", "sc"), None, "up all"),
    "twopool-open": ("twopool", ("sa", "sb", "sc"), None, "open sc"),
}


def config_text(scenario, home):
    return CONFIGS[SCENARIOS[scenario][0]].replace("@HOME@", str(home))


def fake_state(scenario):
    config, running, _, _ = SCENARIOS[scenario]
    return {"sessions": {s: {"running": s in running, "workspaces": [], "agents": []} for s in SESSIONS[config]}}


def project_folders(scenario, home):
    return [os.path.join(str(home), n) for n in FOLDERS[SCENARIOS[scenario][0]]]
# SCENARIOS-END


def has_choice(scenario):
    """True when `act` has something to choose in the scenario: a project it touches that two or more candidate
    sessions of one pool may run (`start P`: the sessions that allow P; `up` and `open`: the sessions whose autostart
    lists a project of a session being opened). `--session` names the session, so there is nothing to choose. Computed
    from the scenario's config."""
    import tomllib
    config, _, _, argv = SCENARIOS[scenario]
    args = argv.split()
    if "--session" in args:
        return False
    raw = tomllib.loads(CONFIGS[config].replace("@HOME@", "/h"))
    pool_of_profile = {p["name"]: p.get("pool", "default") for p in raw.get("profile", [])}
    sessions = raw["session"]
    projects = {p["name"]: p for p in raw["project"]}

    def pool(s):
        return pool_of_profile.get(s.get("profile"), "default")

    def allows(s, name):
        listed = projects[name].get("sessions")
        return ("*" in s.get("projects", ["*"]) or name in s.get("projects", [])) and (listed is None or s["name"] in listed)

    def autostarts(s, name):
        auto = s.get("autostart", [])
        return allows(s, name) and ("*" in auto or name in auto)

    def crowded(name, wants):
        by_pool = {}
        for s in sessions:
            if wants(s, name):
                by_pool[pool(s)] = by_pool.get(pool(s), 0) + 1
        return any(n >= 2 for n in by_pool.values())
    if args[0] == "start":
        return crowded(args[1], allows)
    if len(args) > 1 and args[1] == "all":
        opened = sessions
    elif len(args) > 1:
        opened = [s for s in sessions if s["name"] == args[1]]
    else:
        opened = sessions[:1]
    return any(crowded(n, autostarts) for s in opened for n in projects if autostarts(s, n))


def normalise(value, home):
    """`<HOME>` for the tmp dir (also as its resolved path), in a string or inside nested lists and dicts."""
    homes = sorted({str(home), str(home.resolve())}, key=len, reverse=True)
    if isinstance(value, str):
        for h in homes:
            value = value.replace(h, "<HOME>")
        return value
    if isinstance(value, list):
        return [normalise(v, home) for v in value]
    if isinstance(value, dict):
        return {k: normalise(v, home) for k, v in value.items()}
    return value


def run_scenario(scenario, home, capfd, monkeypatch, write_config, fake_herdr, mode=None):
    """(exit code, stdout, stderr, Herdr calls) of one scenario run in-process, normalised. `mode`: the `[placement]`
    mode written into the config (None: no table, which is `report`)."""
    _, _, caller, argv = SCENARIOS[scenario]
    for folder in project_folders(scenario, home):
        os.makedirs(folder, exist_ok=True)
    text = config_text(scenario, home)
    if mode:
        text = text.replace("window_title = false\n", f'window_title = false\n[placement]\nmode = "{mode}"\n', 1)
    write_config(text)
    fake_herdr.set(fake_state(scenario))
    if caller:
        monkeypatch.setenv("HERDR_ENV", "1")
        monkeypatch.setenv("HERDR_SESSION", caller)
    capfd.readouterr()
    try:
        code = cli.main(argv.split())
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else (0 if e.code is None else 1)
        if isinstance(e.code, str):
            print(e.code, file=sys.stderr)
    captured = capfd.readouterr()
    return (code, normalise(captured.out, home), normalise(captured.err, home), normalise(fake_herdr.calls(), home))


# GOLDEN-BEGIN
GOLDEN = {
    "one-start": (0, """\
[sa] + workspace app (single)
[sa] > claude Dev as dev in w1:p1
[sa] ok: 1 project(s), 1 workspace(s) created
""", "", [
        {"session": "default", "args": ["session", "list", "--json"]},
        {"session": "sa", "args": ["workspace", "list"]},
        {"session": "sa", "args": ["workspace", "create", "--cwd", "<HOME>/app", "--label", "app", "--env", "DISABLE_AUTO_UPDATE=true", "--env", "CLAUDE_CONFIG_DIR=<HOME>/.claude_a", "--no-focus"]},
        {"session": "sa", "args": ["tab", "rename", "w1:t1", "Agents"]},
        {"session": "sa", "args": ["workspace", "list"]},
        {"session": "sa", "args": ["agent", "list"]},
        {"session": "sa", "args": ["tab", "list", "--workspace", "w1"]},
        {"session": "sa", "args": ["pane", "list", "--workspace", "w1"]},
        {"session": "sa", "args": ["agent", "start", "dev", "--kind", "claude", "--pane", "w1:p1", "--timeout", "90000", "--", "-n", "Dev"]},
    ]),
    "one-start-session": (0, """\
[sa] + workspace app (single)
[sa] > claude Dev as dev in w1:p1
[sa] ok: 1 project(s), 1 workspace(s) created
""", "", [
        {"session": "default", "args": ["session", "list", "--json"]},
        {"session": "sa", "args": ["workspace", "list"]},
        {"session": "sa", "args": ["workspace", "create", "--cwd", "<HOME>/app", "--label", "app", "--env", "DISABLE_AUTO_UPDATE=true", "--env", "CLAUDE_CONFIG_DIR=<HOME>/.claude_a", "--no-focus"]},
        {"session": "sa", "args": ["tab", "rename", "w1:t1", "Agents"]},
        {"session": "sa", "args": ["workspace", "list"]},
        {"session": "sa", "args": ["agent", "list"]},
        {"session": "sa", "args": ["tab", "list", "--workspace", "w1"]},
        {"session": "sa", "args": ["pane", "list", "--workspace", "w1"]},
        {"session": "sa", "args": ["agent", "start", "dev", "--kind", "claude", "--pane", "w1:p1", "--timeout", "90000", "--", "-n", "Dev"]},
    ]),
    "one-up": (0, """\
[sa] + workspace app (single)
[sa] > claude Dev as dev in w1:p1
[sa] ok: 1 project(s), 1 workspace(s) created
""", "", [
        {"session": "default", "args": ["session", "list", "--json"]},
        {"session": "sa", "args": ["workspace", "list"]},
        {"session": "sa", "args": ["workspace", "create", "--cwd", "<HOME>/app", "--label", "app", "--env", "DISABLE_AUTO_UPDATE=true", "--env", "CLAUDE_CONFIG_DIR=<HOME>/.claude_a", "--no-focus"]},
        {"session": "sa", "args": ["tab", "rename", "w1:t1", "Agents"]},
        {"session": "sa", "args": ["workspace", "list"]},
        {"session": "sa", "args": ["agent", "list"]},
        {"session": "sa", "args": ["tab", "list", "--workspace", "w1"]},
        {"session": "sa", "args": ["pane", "list", "--workspace", "w1"]},
        {"session": "sa", "args": ["agent", "start", "dev", "--kind", "claude", "--pane", "w1:p1", "--timeout", "90000", "--", "-n", "Dev"]},
    ]),
    "one-open": (0, """\
[sa] + workspace app (single)
[sa] > claude Dev as dev in w1:p1
[sa] ok: 1 project(s), 1 workspace(s) created
{"id": "x", "result": {}}
""", "", [
        {"session": "default", "args": ["session", "list", "--json"]},
        {"session": "sa", "args": ["workspace", "list"]},
        {"session": "sa", "args": ["workspace", "create", "--cwd", "<HOME>/app", "--label", "app", "--env", "DISABLE_AUTO_UPDATE=true", "--env", "CLAUDE_CONFIG_DIR=<HOME>/.claude_a", "--no-focus"]},
        {"session": "sa", "args": ["tab", "rename", "w1:t1", "Agents"]},
        {"session": "sa", "args": ["workspace", "list"]},
        {"session": "sa", "args": ["agent", "list"]},
        {"session": "sa", "args": ["tab", "list", "--workspace", "w1"]},
        {"session": "sa", "args": ["pane", "list", "--workspace", "w1"]},
        {"session": "sa", "args": ["agent", "start", "dev", "--kind", "claude", "--pane", "w1:p1", "--timeout", "90000", "--", "-n", "Dev"]},
        {"session": "default", "args": ["--session", "sa"]},
    ]),
    "three-start-all-running": (1, "", """\
several sessions run (sa, sb, sc): name one with --session
""", [
        {"session": "default", "args": ["session", "list", "--json"]},
    ]),
    "three-start-one-running": (0, """\
[sb] + workspace app (single)
[sb] + workspace web (single)
[sb] > claude Dev as dev in w1:p1
[sb] ok: 2 project(s), 2 workspace(s) created
""", "", [
        {"session": "default", "args": ["session", "list", "--json"]},
        {"session": "default", "args": ["session", "list", "--json"]},
        {"session": "default", "args": ["session", "list", "--json"]},
        {"session": "sb", "args": ["workspace", "list"]},
        {"session": "sb", "args": ["workspace", "create", "--cwd", "<HOME>/app", "--label", "app", "--env", "DISABLE_AUTO_UPDATE=true", "--env", "CLAUDE_CONFIG_DIR=<HOME>/.claude_b", "--no-focus"]},
        {"session": "sb", "args": ["tab", "rename", "w1:t1", "Agents"]},
        {"session": "sb", "args": ["workspace", "create", "--cwd", "<HOME>/web", "--label", "web", "--env", "DISABLE_AUTO_UPDATE=true", "--env", "CLAUDE_CONFIG_DIR=<HOME>/.claude_b", "--no-focus"]},
        {"session": "sb", "args": ["tab", "rename", "w2:t1", "Agents"]},
        {"session": "sb", "args": ["workspace", "list"]},
        {"session": "sb", "args": ["agent", "list"]},
        {"session": "sb", "args": ["tab", "list", "--workspace", "w1"]},
        {"session": "sb", "args": ["pane", "list", "--workspace", "w1"]},
        {"session": "sb", "args": ["agent", "start", "dev", "--kind", "claude", "--pane", "w1:p1", "--timeout", "90000", "--", "-n", "Dev"]},
    ]),
    "three-start-session": (0, """\
[sb] + workspace app (single)
[sb] + workspace web (single)
[sb] > claude Dev as dev in w1:p1
[sb] ok: 2 project(s), 2 workspace(s) created
""", "", [
        {"session": "default", "args": ["session", "list", "--json"]},
        {"session": "sb", "args": ["workspace", "list"]},
        {"session": "sb", "args": ["workspace", "create", "--cwd", "<HOME>/app", "--label", "app", "--env", "DISABLE_AUTO_UPDATE=true", "--env", "CLAUDE_CONFIG_DIR=<HOME>/.claude_b", "--no-focus"]},
        {"session": "sb", "args": ["tab", "rename", "w1:t1", "Agents"]},
        {"session": "sb", "args": ["workspace", "create", "--cwd", "<HOME>/web", "--label", "web", "--env", "DISABLE_AUTO_UPDATE=true", "--env", "CLAUDE_CONFIG_DIR=<HOME>/.claude_b", "--no-focus"]},
        {"session": "sb", "args": ["tab", "rename", "w2:t1", "Agents"]},
        {"session": "sb", "args": ["workspace", "list"]},
        {"session": "sb", "args": ["agent", "list"]},
        {"session": "sb", "args": ["tab", "list", "--workspace", "w1"]},
        {"session": "sb", "args": ["pane", "list", "--workspace", "w1"]},
        {"session": "sb", "args": ["agent", "start", "dev", "--kind", "claude", "--pane", "w1:p1", "--timeout", "90000", "--", "-n", "Dev"]},
    ]),
    "three-start-agent": (0, """\
[sa] + workspace app (single)
[sa] + workspace web (single)
[sa] > claude Dev as dev in w1:p1
[sa] ok: 2 project(s), 2 workspace(s) created
""", "", [
        {"session": "default", "args": ["session", "list", "--json"]},
        {"session": "sa", "args": ["workspace", "list"]},
        {"session": "sa", "args": ["workspace", "create", "--cwd", "<HOME>/app", "--label", "app", "--env", "DISABLE_AUTO_UPDATE=true", "--env", "CLAUDE_CONFIG_DIR=<HOME>/.claude_a", "--no-focus"]},
        {"session": "sa", "args": ["tab", "rename", "w1:t1", "Agents"]},
        {"session": "sa", "args": ["workspace", "create", "--cwd", "<HOME>/web", "--label", "web", "--env", "DISABLE_AUTO_UPDATE=true", "--env", "CLAUDE_CONFIG_DIR=<HOME>/.claude_a", "--no-focus"]},
        {"session": "sa", "args": ["tab", "rename", "w2:t1", "Agents"]},
        {"session": "sa", "args": ["workspace", "list"]},
        {"session": "sa", "args": ["agent", "list"]},
        {"session": "sa", "args": ["tab", "list", "--workspace", "w1"]},
        {"session": "sa", "args": ["pane", "list", "--workspace", "w1"]},
        {"session": "sa", "args": ["agent", "start", "dev", "--kind", "claude", "--pane", "w1:p1", "--timeout", "90000", "--", "-n", "Dev"]},
    ]),
    "three-up": (0, """\
[sa] + workspace app (single)
[sa] + workspace web (single)
[sa] > claude Dev as dev in w1:p1
[sa] > claude Web as web in w2:p1
[sa] ok: 2 project(s), 2 workspace(s) created
[sb] + workspace app (single)
[sb] + workspace web (single)
[sb] > claude Dev as dev in w1:p1
[sb] > claude Web as web in w2:p1
[sb] ok: 2 project(s), 2 workspace(s) created
[sc] + workspace app (single)
[sc] + workspace web (single)
[sc] > claude Dev as dev in w1:p1
[sc] > claude Web as web in w2:p1
[sc] ok: 2 project(s), 2 workspace(s) created
""", "", [
        {"session": "default", "args": ["session", "list", "--json"]},
        {"session": "sa", "args": ["workspace", "list"]},
        {"session": "sa", "args": ["workspace", "create", "--cwd", "<HOME>/app", "--label", "app", "--env", "DISABLE_AUTO_UPDATE=true", "--env", "CLAUDE_CONFIG_DIR=<HOME>/.claude_a", "--no-focus"]},
        {"session": "sa", "args": ["tab", "rename", "w1:t1", "Agents"]},
        {"session": "sa", "args": ["workspace", "create", "--cwd", "<HOME>/web", "--label", "web", "--env", "DISABLE_AUTO_UPDATE=true", "--env", "CLAUDE_CONFIG_DIR=<HOME>/.claude_a", "--no-focus"]},
        {"session": "sa", "args": ["tab", "rename", "w2:t1", "Agents"]},
        {"session": "sa", "args": ["workspace", "list"]},
        {"session": "sa", "args": ["agent", "list"]},
        {"session": "sa", "args": ["tab", "list", "--workspace", "w1"]},
        {"session": "sa", "args": ["pane", "list", "--workspace", "w1"]},
        {"session": "sa", "args": ["agent", "start", "dev", "--kind", "claude", "--pane", "w1:p1", "--timeout", "90000", "--", "-n", "Dev"]},
        {"session": "sa", "args": ["agent", "list"]},
        {"session": "sa", "args": ["tab", "list", "--workspace", "w2"]},
        {"session": "sa", "args": ["pane", "list", "--workspace", "w2"]},
        {"session": "sa", "args": ["agent", "start", "web", "--kind", "claude", "--pane", "w2:p1", "--timeout", "90000", "--", "-n", "Web"]},
        {"session": "default", "args": ["session", "list", "--json"]},
        {"session": "sb", "args": ["workspace", "list"]},
        {"session": "sb", "args": ["workspace", "create", "--cwd", "<HOME>/app", "--label", "app", "--env", "DISABLE_AUTO_UPDATE=true", "--env", "CLAUDE_CONFIG_DIR=<HOME>/.claude_b", "--no-focus"]},
        {"session": "sb", "args": ["tab", "rename", "w1:t1", "Agents"]},
        {"session": "sb", "args": ["workspace", "create", "--cwd", "<HOME>/web", "--label", "web", "--env", "DISABLE_AUTO_UPDATE=true", "--env", "CLAUDE_CONFIG_DIR=<HOME>/.claude_b", "--no-focus"]},
        {"session": "sb", "args": ["tab", "rename", "w2:t1", "Agents"]},
        {"session": "sb", "args": ["workspace", "list"]},
        {"session": "sb", "args": ["agent", "list"]},
        {"session": "sb", "args": ["tab", "list", "--workspace", "w1"]},
        {"session": "sb", "args": ["pane", "list", "--workspace", "w1"]},
        {"session": "sb", "args": ["agent", "start", "dev", "--kind", "claude", "--pane", "w1:p1", "--timeout", "90000", "--", "-n", "Dev"]},
        {"session": "sb", "args": ["agent", "list"]},
        {"session": "sb", "args": ["tab", "list", "--workspace", "w2"]},
        {"session": "sb", "args": ["pane", "list", "--workspace", "w2"]},
        {"session": "sb", "args": ["agent", "start", "web", "--kind", "claude", "--pane", "w2:p1", "--timeout", "90000", "--", "-n", "Web"]},
        {"session": "default", "args": ["session", "list", "--json"]},
        {"session": "sc", "args": ["workspace", "list"]},
        {"session": "sc", "args": ["workspace", "create", "--cwd", "<HOME>/app", "--label", "app", "--env", "DISABLE_AUTO_UPDATE=true", "--env", "CLAUDE_CONFIG_DIR=<HOME>/.claude_c", "--no-focus"]},
        {"session": "sc", "args": ["tab", "rename", "w1:t1", "Agents"]},
        {"session": "sc", "args": ["workspace", "create", "--cwd", "<HOME>/web", "--label", "web", "--env", "DISABLE_AUTO_UPDATE=true", "--env", "CLAUDE_CONFIG_DIR=<HOME>/.claude_c", "--no-focus"]},
        {"session": "sc", "args": ["tab", "rename", "w2:t1", "Agents"]},
        {"session": "sc", "args": ["workspace", "list"]},
        {"session": "sc", "args": ["agent", "list"]},
        {"session": "sc", "args": ["tab", "list", "--workspace", "w1"]},
        {"session": "sc", "args": ["pane", "list", "--workspace", "w1"]},
        {"session": "sc", "args": ["agent", "start", "dev", "--kind", "claude", "--pane", "w1:p1", "--timeout", "90000", "--", "-n", "Dev"]},
        {"session": "sc", "args": ["agent", "list"]},
        {"session": "sc", "args": ["tab", "list", "--workspace", "w2"]},
        {"session": "sc", "args": ["pane", "list", "--workspace", "w2"]},
        {"session": "sc", "args": ["agent", "start", "web", "--kind", "claude", "--pane", "w2:p1", "--timeout", "90000", "--", "-n", "Web"]},
    ]),
    "three-up-one": (0, """\
[sb] + workspace app (single)
[sb] + workspace web (single)
[sb] > claude Dev as dev in w1:p1
[sb] > claude Web as web in w2:p1
[sb] ok: 2 project(s), 2 workspace(s) created
""", "", [
        {"session": "default", "args": ["session", "list", "--json"]},
        {"session": "sb", "args": ["workspace", "list"]},
        {"session": "sb", "args": ["workspace", "create", "--cwd", "<HOME>/app", "--label", "app", "--env", "DISABLE_AUTO_UPDATE=true", "--env", "CLAUDE_CONFIG_DIR=<HOME>/.claude_b", "--no-focus"]},
        {"session": "sb", "args": ["tab", "rename", "w1:t1", "Agents"]},
        {"session": "sb", "args": ["workspace", "create", "--cwd", "<HOME>/web", "--label", "web", "--env", "DISABLE_AUTO_UPDATE=true", "--env", "CLAUDE_CONFIG_DIR=<HOME>/.claude_b", "--no-focus"]},
        {"session": "sb", "args": ["tab", "rename", "w2:t1", "Agents"]},
        {"session": "sb", "args": ["workspace", "list"]},
        {"session": "sb", "args": ["agent", "list"]},
        {"session": "sb", "args": ["tab", "list", "--workspace", "w1"]},
        {"session": "sb", "args": ["pane", "list", "--workspace", "w1"]},
        {"session": "sb", "args": ["agent", "start", "dev", "--kind", "claude", "--pane", "w1:p1", "--timeout", "90000", "--", "-n", "Dev"]},
        {"session": "sb", "args": ["agent", "list"]},
        {"session": "sb", "args": ["tab", "list", "--workspace", "w2"]},
        {"session": "sb", "args": ["pane", "list", "--workspace", "w2"]},
        {"session": "sb", "args": ["agent", "start", "web", "--kind", "claude", "--pane", "w2:p1", "--timeout", "90000", "--", "-n", "Web"]},
    ]),
    "three-open": (0, """\
[sa] + workspace app (single)
[sa] + workspace web (single)
[sa] > claude Dev as dev in w1:p1
[sa] > claude Web as web in w2:p1
[sa] ok: 2 project(s), 2 workspace(s) created
{"id": "x", "result": {}}
""", "", [
        {"session": "default", "args": ["session", "list", "--json"]},
        {"session": "sa", "args": ["workspace", "list"]},
        {"session": "sa", "args": ["workspace", "create", "--cwd", "<HOME>/app", "--label", "app", "--env", "DISABLE_AUTO_UPDATE=true", "--env", "CLAUDE_CONFIG_DIR=<HOME>/.claude_a", "--no-focus"]},
        {"session": "sa", "args": ["tab", "rename", "w1:t1", "Agents"]},
        {"session": "sa", "args": ["workspace", "create", "--cwd", "<HOME>/web", "--label", "web", "--env", "DISABLE_AUTO_UPDATE=true", "--env", "CLAUDE_CONFIG_DIR=<HOME>/.claude_a", "--no-focus"]},
        {"session": "sa", "args": ["tab", "rename", "w2:t1", "Agents"]},
        {"session": "sa", "args": ["workspace", "list"]},
        {"session": "sa", "args": ["agent", "list"]},
        {"session": "sa", "args": ["tab", "list", "--workspace", "w1"]},
        {"session": "sa", "args": ["pane", "list", "--workspace", "w1"]},
        {"session": "sa", "args": ["agent", "start", "dev", "--kind", "claude", "--pane", "w1:p1", "--timeout", "90000", "--", "-n", "Dev"]},
        {"session": "sa", "args": ["agent", "list"]},
        {"session": "sa", "args": ["tab", "list", "--workspace", "w2"]},
        {"session": "sa", "args": ["pane", "list", "--workspace", "w2"]},
        {"session": "sa", "args": ["agent", "start", "web", "--kind", "claude", "--pane", "w2:p1", "--timeout", "90000", "--", "-n", "Web"]},
        {"session": "default", "args": ["--session", "sa"]},
    ]),
    "twopool-start-session": (0, """\
[sb] + workspace api (single)
[sb] > claude Api as api in w1:p1
[sb] ok: 1 project(s), 1 workspace(s) created
""", "", [
        {"session": "default", "args": ["session", "list", "--json"]},
        {"session": "sb", "args": ["workspace", "list"]},
        {"session": "sb", "args": ["workspace", "create", "--cwd", "<HOME>/api", "--label", "api", "--env", "DISABLE_AUTO_UPDATE=true", "--env", "CLAUDE_CONFIG_DIR=<HOME>/.claude_w", "--no-focus"]},
        {"session": "sb", "args": ["tab", "rename", "w1:t1", "Agents"]},
        {"session": "sb", "args": ["workspace", "list"]},
        {"session": "sb", "args": ["agent", "list"]},
        {"session": "sb", "args": ["tab", "list", "--workspace", "w1"]},
        {"session": "sb", "args": ["pane", "list", "--workspace", "w1"]},
        {"session": "sb", "args": ["agent", "start", "api", "--kind", "claude", "--pane", "w1:p1", "--timeout", "90000", "--", "-n", "Api"]},
    ]),
    "twopool-up": (0, """\
[sa] + workspace api (single)
[sa] > claude Api as api in w1:p1
[sa] ok: 1 project(s), 1 workspace(s) created
[sb] + workspace api (single)
[sb] > claude Api as api in w1:p1
[sb] ok: 1 project(s), 1 workspace(s) created
[sc] + workspace blog (single)
[sc] ok: 1 project(s), 1 workspace(s) created
""", "", [
        {"session": "default", "args": ["session", "list", "--json"]},
        {"session": "sa", "args": ["workspace", "list"]},
        {"session": "sa", "args": ["workspace", "create", "--cwd", "<HOME>/api", "--label", "api", "--env", "DISABLE_AUTO_UPDATE=true", "--env", "CLAUDE_CONFIG_DIR=<HOME>/.claude_w", "--no-focus"]},
        {"session": "sa", "args": ["tab", "rename", "w1:t1", "Agents"]},
        {"session": "sa", "args": ["workspace", "list"]},
        {"session": "sa", "args": ["agent", "list"]},
        {"session": "sa", "args": ["tab", "list", "--workspace", "w1"]},
        {"session": "sa", "args": ["pane", "list", "--workspace", "w1"]},
        {"session": "sa", "args": ["agent", "start", "api", "--kind", "claude", "--pane", "w1:p1", "--timeout", "90000", "--", "-n", "Api"]},
        {"session": "default", "args": ["session", "list", "--json"]},
        {"session": "sb", "args": ["workspace", "list"]},
        {"session": "sb", "args": ["workspace", "create", "--cwd", "<HOME>/api", "--label", "api", "--env", "DISABLE_AUTO_UPDATE=true", "--env", "CLAUDE_CONFIG_DIR=<HOME>/.claude_w", "--no-focus"]},
        {"session": "sb", "args": ["tab", "rename", "w1:t1", "Agents"]},
        {"session": "sb", "args": ["workspace", "list"]},
        {"session": "sb", "args": ["agent", "list"]},
        {"session": "sb", "args": ["tab", "list", "--workspace", "w1"]},
        {"session": "sb", "args": ["pane", "list", "--workspace", "w1"]},
        {"session": "sb", "args": ["agent", "start", "api", "--kind", "claude", "--pane", "w1:p1", "--timeout", "90000", "--", "-n", "Api"]},
        {"session": "default", "args": ["session", "list", "--json"]},
        {"session": "sc", "args": ["workspace", "list"]},
        {"session": "sc", "args": ["workspace", "create", "--cwd", "<HOME>/blog", "--label", "blog", "--env", "DISABLE_AUTO_UPDATE=true", "--env", "CLAUDE_CONFIG_DIR=<HOME>/.claude_p", "--no-focus"]},
        {"session": "sc", "args": ["tab", "rename", "w1:t1", "Agents"]},
        {"session": "sc", "args": ["workspace", "list"]},
    ]),
    "twopool-open": (0, """\
[sc] + workspace blog (single)
[sc] ok: 1 project(s), 1 workspace(s) created
{"id": "x", "result": {}}
""", "", [
        {"session": "default", "args": ["session", "list", "--json"]},
        {"session": "sc", "args": ["workspace", "list"]},
        {"session": "sc", "args": ["workspace", "create", "--cwd", "<HOME>/blog", "--label", "blog", "--env", "DISABLE_AUTO_UPDATE=true", "--env", "CLAUDE_CONFIG_DIR=<HOME>/.claude_p", "--no-focus"]},
        {"session": "sc", "args": ["tab", "rename", "w1:t1", "Agents"]},
        {"session": "sc", "args": ["workspace", "list"]},
        {"session": "default", "args": ["--session", "sc"]},
    ]),
}
# GOLDEN-END


MODES = (None, "off", "report", "act")
# Only these scenarios have a decision to make (`hk start P` without a session, over two or more candidate sessions): in
# `report` and `act` placement reads the world first (ruling C2), one `session list` and an `agent list` for each
# running candidate, before anything `hk start` did in 0.62.2. A mode that decides nothing here adds no call at all.
MULTI = {s for s, (config, _, _, argv) in SCENARIOS.items()
         if config == "three" and argv.startswith("start") and "--session" not in argv}


def without_placement_reads(calls):
    """`calls` without the leading read-only pair placement adds: one `session list`, then `agent list` calls."""
    assert calls and calls[0]["args"] == ["session", "list", "--json"], calls[:1]
    rest = calls[1:]
    while rest and rest[0]["args"] == ["agent", "list"]:
        rest = rest[1:]
    return rest


# The autostart gate (`reconcile._reconcile`) reads the world the same way for every project listed in the autostart of
# two or more sessions of a pool (ruling C2): these scenarios do, in `report` and the absent table (`off` reads nothing).
AUTOSTART = {"three-up", "three-up-one", "three-open", "twopool-up"}


def hide_placement_reads(monkeypatch, home):
    """Take the read-only calls `placement.read_world` makes (`session list`, `agent list`) out of the Herdr call log
    as they happen, so the rest of the log is compared with the golden call for call."""
    log = home / "herdr-calls.log"
    real = placement.read_world

    def wrapped(*a, **k):
        before = log.read_text()
        ctx = real(*a, **k)
        for line in log.read_text()[len(before):].splitlines():
            assert json.loads(line)["args"][:2] in (["session", "list"], ["agent", "list"]), line
        log.write_text(before)
        return ctx
    monkeypatch.setattr(placement, "read_world", wrapped)


def golden_params():
    out = []
    for scenario in SCENARIOS:
        for mode in MODES:
            if mode == "act" and has_choice(scenario):
                continue                    # act chooses where `hk start P` goes and what autostart starts: it has a say
            out.append(pytest.param(scenario, mode, id=f"{scenario}-{mode or 'absent'}"))
    return out


@pytest.mark.parametrize(("scenario", "mode"), golden_params())
def test_today_start_up_open_print_and_call_what_0_62_2_did(scenario, mode, home, capfd, monkeypatch, write_config, fake_herdr):
    if scenario in AUTOSTART and mode != "off":
        hide_placement_reads(monkeypatch, home)
    code, out, err, calls = run_scenario(scenario, home, capfd, monkeypatch, write_config, fake_herdr, mode)
    if scenario in MULTI and mode != "off":
        calls = without_placement_reads(calls)
    assert (code, out, err, calls) == GOLDEN[scenario]


def test_the_goldens_cover_start_up_and_open_on_one_and_several_sessions():
    assert set(SCENARIOS) == set(GOLDEN)
    for config in ("one", "three", "twopool"):
        verbs = {SCENARIOS[s][3].split()[0] for s in SCENARIOS if s.startswith(config + "-")}
        assert verbs >= {"start", "up", "open"}, config


# every scenario in which `act` has nothing to choose, so it must still print and call what 0.62.2 did
ACT_GOLDEN = {"one-start", "one-start-session", "one-up", "one-open", "three-start-session", "twopool-start-session",
              "twopool-open"}


def test_act_goldens_cover_every_scenario_with_nothing_to_choose():
    ran = {p.values[0] for p in golden_params() if p.values[1] == "act"}
    assert ran == ACT_GOLDEN == {s for s in SCENARIOS if not has_choice(s)}
    for s in set(SCENARIOS) - ACT_GOLDEN:               # positive control: the others do have a project to place
        assert has_choice(s), s


# The `placement` rows of the compact log that v0.63.0 wrote for the scenarios in which `report` (the absent table)
# decides something, `at` removed. Captured from `git archive v0.63.0` unpacked in a scratch folder (not the installed
# release), with the capture of the call goldens above: one tmp HOME per scenario, the same variables.
GOLDEN_ROWS = {
    "three-start-one-running": [
        {"session": "sb", "pane": "", "agent": "", "action": "placement_default", "kind": "placement",
         "reason": "would start app in sb (profile claude_b, default: no figure (measure with hk-statusline or `hk usage --probe`); candidates: claude_a: none; claude_b: none; claude_c: none)",
         "pool": "default", "project": "app", "rule": "default"},
    ],
    "three-start-agent": [
        {"session": "sa", "pane": "", "agent": "", "action": "placement_default", "kind": "placement",
         "reason": "would start app in sa (profile claude_a, default: no figure (measure with hk-statusline or `hk usage --probe`); candidates: claude_a: none; claude_b: none; claude_c: none)",
         "pool": "default", "project": "app", "rule": "default"},
    ],
    "three-up": [
        {"session": "sa", "pane": "", "agent": "", "action": "placement_default", "kind": "placement",
         "reason": "would start app in sa (profile claude_a, default: no figure (measure with hk-statusline or `hk usage --probe`); candidates: claude_a: none; claude_b: none; claude_c: none)",
         "pool": "default", "project": "app", "rule": "default"},
        {"session": "sa", "pane": "", "agent": "", "action": "placement_default", "kind": "placement",
         "reason": "would start web in sa (profile claude_a, default: no figure (measure with hk-statusline or `hk usage --probe`); candidates: claude_a: none; claude_b: none; claude_c: none)",
         "pool": "default", "project": "web", "rule": "default"},
    ],
}


@pytest.mark.parametrize("scenario", sorted(GOLDEN_ROWS))
def test_report_mode_logs_the_rows_0_63_0_logged(scenario, home, capfd, monkeypatch, write_config, fake_herdr):
    run_scenario(scenario, home, capfd, monkeypatch, write_config, fake_herdr)
    log = home / ".local" / "state" / "herdr-kit" / "compact" / "log.ndjson"
    rows = [json.loads(x) for x in log.read_text().splitlines()] if log.exists() else []
    got = [{k: v for k, v in normalise(r, home).items() if k != "at"} for r in rows if r.get("kind") == "placement"]
    assert got == GOLDEN_ROWS[scenario]
