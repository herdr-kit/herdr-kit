# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

# ruff: noqa: E501  (the goldens are the output as printed; some of its lines are long)

"""Literal goldens: what hk v0.61.0 printed on a single-pool install, pinned as strings.

The 0.62.0 pool wall promises that an install with one pool (every old config) prints byte for byte what 0.61.0 did,
to a human, to an agent and to a caller the config does not know. A test that compares the command with itself cannot
break that promise; these tests compare it with what the old release actually printed.

How the goldens were captured (2026-11-29): the installed release v0.61.0, read-only, once per caller:

    HOME=$T XDG_CONFIG_HOME=$T/.config XDG_STATE_HOME=$T/.local/state XDG_DATA_HOME=$T/.local/share \\
    XDG_CACHE_HOME=$T/.cache TZ=UTC HERDR_BIN_PATH=<tests/fake_herdr.py> FAKE_HERDR_STATE=$T/herdr-state.json \\
    FAKE_HERDR_LOG=$T/herdr-calls.log PYTHONPATH=<release v0.61.0>/lib python3 -m herdr_kit <argv>

in a fresh tmp `$T` (cwd `/`) holding exactly the fixture below (the config CONFIG, the Herdr state in `site`, one unread
inbox message, the compact, spawn-policy and msg-policy log lines), with every other `HERDR_*` variable unset for the
human and `HERDR_ENV=1 HERDR_SESSION=sa` / `HERDR_SESSION=ghost` for the agent and the unknown caller. argv was each of
COMMANDS. Stdout, stderr (empty for all of them) and the exit code were kept; the tmp dir became `<HOME>`, and the
normalisers below (times, an age in minutes, the padding of one table, the host-dependent parts of `doctor`) were
applied identically to the capture and to the test.

The one command whose output depends on who asks is `context`: an agent is shown its own session, so its table has no
SESSION column; that is how 0.61.0 behaved and is pinned in AGENT_ONLY."""
import json
import re
import time
from datetime import UTC, datetime, timedelta

import pytest

from herdr_kit import cli

CONFIG = '''
[[session]]
name = "sa"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_a" }}
projects = ["app"]
[[session]]
name = "sb"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude_b" }}
projects = ["app"]
[[project]]
name = "app"
path = "{home}/app"
agents = ["Dev"]
'''

COMMANDS = ["map", "map --json", "status", "models", "context", "usage", "usage --json", "inbox list",
            "audit startup", "projects", "projects --names", "quality report", "rules status", "profile list",
            "pool list", "switch status", "switch report", "compact", "compact log -n 5", "compact report",
            "msg-policy report", "spawn-policy report", "spawn-policy outcomes", "watch status", "activate drift",
            "doctor", "process list", "improve list"]

STAMP = re.compile(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:Z|[+-]\d\d:\d\d)?")


def doctor_core(text):
    """`doctor` also reports python, git, mise and the shell of the machine it runs on: only the config check, the
    one line a single-pool install owns, is pinned."""
    lines = text.splitlines(keepends=True)
    i = next(i for i, ln in enumerate(lines) if "config <HOME>/.config/herdr-kit/config.toml" in ln)
    return "".join(lines[i:i + 2])


NORMALISE = {
    "inbox list": lambda t: STAMP.sub("<T>", t),
    "quality report": lambda t: STAMP.sub("<T>", t),
    "msg-policy report": lambda t: re.sub(r"oldest \d+ min", "oldest <N> min", t),
    "profile list": lambda t: re.sub(r"  +", "  ", t),           # the column widths follow the length of the tmp dir
    "doctor": doctor_core,
}


def normalise(cmd, text, home=None):
    for h in sorted({str(home), str(home.resolve())} if home else (), key=len, reverse=True):
        text = text.replace(h, "<HOME>")
    return NORMALISE.get(cmd, lambda t: t)(text)


# The deliberate changes of a pinned output since the capture: `map` lists `hk placement` (v0.63.0) and `hk alarms`
# (v0.71.0; the list of commands is derived from the parser). The two `map` goldens below were regenerated from a real
# run for them, nothing else.
# GOLDEN-BEGIN
GOLDEN = {
    "map": (0, """\
## projects
- app (<HOME>/app); agents Dev; sessions sa, sb

## profiles
- profile <HOME>/.claude_a
- profile <HOME>/.claude_b

## catalog
- none (no agents.toml)

## commands
- hk init: interactive setup (safe to re-run)
- hk add: add a project (default: current folder)
- hk profile: Claude accounts (profiles): list, show, add
- hk pool: pools: groups of profiles that are walled off from each other
- hk remove: remove a project from the config
- hk up: create missing workspaces/tabs, start autostart agents (no attach)
- hk open: sync and attach to a session
- hk start: start agents in the named projects only, without attaching
- hk down: stop a session (frees memory; layout and conversations come back on open)
- hk models: model and effort of every running claude agent against the config
- hk status: agent states in all sessions
- hk context: context size, cache warm/cold and cost of asking each agent now
- hk ci: CI at a glance: a read-only terminal view of the dispatcher's board ([ci_view])
- hk compact: automatic /compact of Claude agents at a convenient moment
- hk activate: activate plugin updates in running Claude agents (/reload-plugins)
- hk restart: new claude process for an agent, resuming its conversation
- hk handoff: move every agent of a session to another session (another Claude profile)
- hk migrate: move chosen agents of a running session into another running session of the same pool (a partial ha…
- hk usage: weekly usage of every Claude profile (recorded by bin/hk-statusline)
- hk inbox: file mailbox for messages between agents, read at the recipient's next turn (send, read, list, hook)
- hk priorities: the project's priorities card: `hook` is a SessionStart hook that puts it into the agent's context;…
- hk crons: `hook` is a SessionStart hook that tells an agent which session crons its state file lists, to re-c…
- hk watch: project scripts run outside the model: `run` runs one watch now and wakes its agent only on a chang…
- hk repo-hygiene: stale PRs and branches of your organisations ([repo_hygiene]): `run` makes one pass now (`--dry-run…
- hk alarms: alarm issues and failed deploy runs that wake their owner ([alarm_bridge]): `list` the open ones, `…
- hk lanes: the heavy lane ([lanes]): `run -- COMMAND` holds the machine's exclusive lane while it runs, `abort…
- hk improve: HQ's ledger of improvements: `add` one with its evidence, `close` it as done or dropped, `list` the…
- hk rules: the rules tree of each [[rules.repo]]: `status`, `refresh [repo]`; `record` a reviewer's verdict on…
- hk spawn-policy: subagent model policy: `hook` is a PreToolUse hook that logs what the policy would do with each Age…
- hk msg-policy: message policy: `hook` is a PreToolUse hook on SendMessage that logs which cross-session messages w…
- hk map: what this setup offers (projects, agents, skills, plugins, hk commands, specialists, knowledge sour…
- hk process: written processes HQ finds before solving a kind of problem again: add, find, show, list
- hk quality: quality signals: `note` records a veto, a finding, a logic error or a correction for a project; `re…
- hk audit: audit what a project loads at Claude Code startup: `startup` reports, per project, the first-call c…
- hk agents: subagent catalog (agents.toml): `generate` writes the definitions to the state dir, `status` compar…
- hk review: `scope`: which changed files the project's PR gate reviews; the reviewer runs the expensive review …
- hk switch: move a session to another Claude profile at the weekly limit (status, on, off, target, now, report)
- hk placement: where a new project's agent starts: show the decision now, log the last ones (show, log)
- hk restart-precheck: a check for a rule's restart_precheck (exit 0 only when clear)
- hk projects: list projects and their agent names
- hk config: edit the config in $EDITOR (validated on save); show; migrate
- hk trust: apply a project's .herdr/ files fully (tab commands, start prompts, agents)
- hk untrust: stop applying a project's active .herdr/ keys
- hk doctor: check the setup and show your level (exit 1 only when the core is broken)
- hk update: update herdr-kit
- hk release: maintainers: build a reproducible release archive and SHA256SUMS from a tag
- hk plugins: recommended Herdr plugins and shortcuts: list, add, remove, sync
- hk version: print the version
- hk uninstall: remove the shell hook, shortcuts and plugin link (keeps your config)
- hk shell-init: shell code for your rc file
- hk focus: focus a project's workspace (and tab) and bring up its terminal window

## specialists
- none ([hq] specialists in the config)

## knowledge
- none ([hq] knowledge in the config)

## platform
operator: none — run platform actions yourself with hk
Herdr sessions running: default, sa; stopped: none (address agents in a running one)
"""),
    "map --json": (0, """\
{
  "projects": [
    {
      "name": "app",
      "path": "<HOME>/app",
      "agents": [
        "Dev"
      ],
      "sessions": [
        "sa",
        "sb"
      ],
      "plugins": [],
      "skills": [],
      "agent_types": []
    }
  ],
  "profiles": [
    {
      "dir": "<HOME>/.claude_a",
      "plugins": [],
      "skills": [],
      "agents": []
    },
    {
      "dir": "<HOME>/.claude_b",
      "plugins": [],
      "skills": [],
      "agents": []
    }
  ],
  "catalog": [],
  "commands": [
    {
      "name": "init",
      "help": "interactive setup (safe to re-run)"
    },
    {
      "name": "add",
      "help": "add a project (default: current folder)"
    },
    {
      "name": "profile",
      "help": "Claude accounts (profiles): list, show, add"
    },
    {
      "name": "pool",
      "help": "pools: groups of profiles that are walled off from each other"
    },
    {
      "name": "remove",
      "help": "remove a project from the config"
    },
    {
      "name": "up",
      "help": "create missing workspaces/tabs, start autostart agents (no attach)"
    },
    {
      "name": "open",
      "help": "sync and attach to a session"
    },
    {
      "name": "start",
      "help": "start agents in the named projects only, without attaching"
    },
    {
      "name": "down",
      "help": "stop a session (frees memory; layout and conversations come back on open)"
    },
    {
      "name": "models",
      "help": "model and effort of every running claude agent against the config"
    },
    {
      "name": "status",
      "help": "agent states in all sessions"
    },
    {
      "name": "context",
      "help": "context size, cache warm/cold and cost of asking each agent now"
    },
    {
      "name": "ci",
      "help": "CI at a glance: a read-only terminal view of the dispatcher's board ([ci_view])"
    },
    {
      "name": "compact",
      "help": "automatic /compact of Claude agents at a convenient moment"
    },
    {
      "name": "activate",
      "help": "activate plugin updates in running Claude agents (/reload-plugins)"
    },
    {
      "name": "restart",
      "help": "new claude process for an agent, resuming its conversation"
    },
    {
      "name": "handoff",
      "help": "move every agent of a session to another session (another Claude profile)"
    },
    {
      "name": "migrate",
      "help": "move chosen agents of a running session into another running session of the same pool (a partial handoff)"
    },
    {
      "name": "usage",
      "help": "weekly usage of every Claude profile (recorded by bin/hk-statusline)"
    },
    {
      "name": "inbox",
      "help": "file mailbox for messages between agents, read at the recipient's next turn (send, read, list, hook)"
    },
    {
      "name": "priorities",
      "help": "the project's priorities card: `hook` is a SessionStart hook that puts it into the agent's context; `show` prints it"
    },
    {
      "name": "crons",
      "help": "`hook` is a SessionStart hook that tells an agent which session crons its state file lists, to re-create after a compact, a restart or a profile change"
    },
    {
      "name": "watch",
      "help": "project scripts run outside the model: `run` runs one watch now and wakes its agent only on a change, blindness or a heartbeat; `status` lists them"
    },
    {
      "name": "repo-hygiene",
      "help": "stale PRs and branches of your organisations ([repo_hygiene]): `run` makes one pass now (`--dry-run` sends nothing and writes no state), `status` shows the last run"
    },
    {
      "name": "alarms",
      "help": "alarm issues and failed deploy runs that wake their owner ([alarm_bridge]): `list` the open ones, `report` reaction and fix times, `ack KEY` takes one up, `tick --dry-run` prints what a pass would send"
    },
    {
      "name": "lanes",
      "help": "the heavy lane ([lanes]): `run -- COMMAND` holds the machine's exclusive lane while it runs, `abort` stops your own holder, `status` shows the holder and what the governor does, `release` takes every lane out of background now"
    },
    {
      "name": "improve",
      "help": "HQ's ledger of improvements: `add` one with its evidence, `close` it as done or dropped, `list` the open ones and this week's"
    },
    {
      "name": "rules",
      "help": "the rules tree of each [[rules.repo]]: `status`, `refresh [repo]`; `record` a reviewer's verdict on a PR's sha (run by the reviewer in its own session), `verdict` says whether a sha is accepted (exit 0)"
    },
    {
      "name": "spawn-policy",
      "help": "subagent model policy: `hook` is a PreToolUse hook that logs what the policy would do with each Agent call and, in enforce mode, refuses the listed agents' spawns that break it; `report` counts the log"
    },
    {
      "name": "msg-policy",
      "help": "message policy: `hook` is a PreToolUse hook on SendMessage that logs which cross-session messages would wake their recipient; `report` reads the log; `snippet` prints the rule for an AGENTS.md or CLAUDE.md"
    },
    {
      "name": "map",
      "help": "what this setup offers (projects, agents, skills, plugins, hk commands, specialists, knowledge sources), read on demand"
    },
    {
      "name": "process",
      "help": "written processes HQ finds before solving a kind of problem again: add, find, show, list"
    },
    {
      "name": "quality",
      "help": "quality signals: `note` records a veto, a finding, a logic error or a correction for a project; `report` compares each GitHub repository's week with the previous ones"
    },
    {
      "name": "audit",
      "help": "audit what a project loads at Claude Code startup: `startup` reports, per project, the first-call context and the size of CLAUDE.md, rules, MEMORY and MCP servers (read-only)"
    },
    {
      "name": "agents",
      "help": "subagent catalog (agents.toml): `generate` writes the definitions to the state dir, `status` compares them with the projects, `guard` is the PreToolUse hook of read_only / spawn_only agents; `hk agents gh <gh arguments>` runs a read-only gh call with the [gh_tokens] token; `hk agents run <dir> <command>` runs a catalog agent's project command in <dir>"
    },
    {
      "name": "review",
      "help": "`scope`: which changed files the project's PR gate reviews; the reviewer runs the expensive review kinds only on the rest"
    },
    {
      "name": "switch",
      "help": "move a session to another Claude profile at the weekly limit (status, on, off, target, now, report)"
    },
    {
      "name": "placement",
      "help": "where a new project's agent starts: show the decision now, log the last ones (show, log)"
    },
    {
      "name": "restart-precheck",
      "help": "a check for a rule's restart_precheck (exit 0 only when clear)"
    },
    {
      "name": "projects",
      "help": "list projects and their agent names"
    },
    {
      "name": "config",
      "help": "edit the config in $EDITOR (validated on save); show; migrate"
    },
    {
      "name": "trust",
      "help": "apply a project's .herdr/ files fully (tab commands, start prompts, agents)"
    },
    {
      "name": "untrust",
      "help": "stop applying a project's active .herdr/ keys"
    },
    {
      "name": "doctor",
      "help": "check the setup and show your level (exit 1 only when the core is broken)"
    },
    {
      "name": "update",
      "help": "update herdr-kit"
    },
    {
      "name": "release",
      "help": "maintainers: build a reproducible release archive and SHA256SUMS from a tag"
    },
    {
      "name": "plugins",
      "help": "recommended Herdr plugins and shortcuts: list, add, remove, sync"
    },
    {
      "name": "version",
      "help": "print the version"
    },
    {
      "name": "uninstall",
      "help": "remove the shell hook, shortcuts and plugin link (keeps your config)"
    },
    {
      "name": "shell-init",
      "help": "shell code for your rc file"
    },
    {
      "name": "focus",
      "help": "focus a project's workspace (and tab) and bring up its terminal window"
    }
  ],
  "specialists": {},
  "knowledge": [],
  "platform": {
    "operator": null,
    "rule": "self",
    "herdr_sessions": {
      "running": [
        "default",
        "sa"
      ],
      "stopped": []
    }
  }
}
"""),
    "status": (0, """\
sa            1 agent(s)   · idle 1
sb           (stopped — start: hk open sb)
"""),
    "models": (0, "\n"),
    "context": (0, """\
SESSION  AGENT  PROJECT  STATE  CONTEXT  CACHE  EXPIRES  ASK NOW
sa       dev    app      idle         —  —            —        —  no record

1 agent(s); asking all now ≈ $0.00
<HOME>/.local/state/herdr-kit/context does not exist: no context records yet; have a records writer (docs/context-records.md in the herdr-kit folder; for example context-steward-plugin in Claude Code) write into [context] state_dir, then restart the agents
"""),
    "usage": (0, """\
profile       week  resets in    5h  measured  state  sessions
claude_a         -          -     -         -  none   sa
claude_b         -          -     -         -  none   sb
"""),
    "usage --json": (0, """\
[
  {
    "profile": "claude_a",
    "sessions": [
      "sa"
    ],
    "state": "none",
    "seven_day_pct": null,
    "seven_day_resets_at": null,
    "five_hour_pct": null,
    "at": null
  },
  {
    "profile": "claude_b",
    "sessions": [
      "sb"
    ],
    "state": "none",
    "seven_day_pct": null,
    "seven_day_resets_at": null,
    "five_hour_pct": null,
    "at": null
  }
]
"""),
    "inbox list": (0, "sa/dev                              1 unread  oldest <T>   0 read\n"),
    "audit startup": (0, "app  missing (<HOME>/app)\n"),
    "projects": (0, "app                      claude   agents: dev                            ~/app\n"),
    "projects --names": (0, "app\n"),
    "quality report": (0, """\
quality signals, <T> to <T>, against the 3 earlier windows
app  no GitHub repository  vetoes 0  findings 0  logic errors 0  corrections 0  flags: -
"""),
    "rules status": (0, "no [[rules.repo]] in config.toml\n"),
    "profile list": (0, """\
name  pool  config dir  sessions
claude_a  default  <HOME>/.claude_a  sa  (implicit)
claude_b  default  <HOME>/.claude_b  sb  (implicit)
"""),
    "pool list": (0, """\
pool     profiles           sessions  hq   sees
default  claude_a,claude_b  sa,sb     yes  -
"""),
    "switch status": (0, """\
hk switch: off ([switch] enabled = false), mode report
  blocked: [switch] enabled = false
  trigger: none (sa: no figure)
  next target: sb (algorithm)
    sb: none
"""),
    "switch report": (0, "2026-11-28T10:00:00Z switch_off       sa         fixture switch line\n"),
    "compact": (0, """\
compact: off ([compact] enabled = false)
service: missing; log: <HOME>/.local/state/herdr-kit/compact/log.ndjson
"""),
    "compact log -n 5": (0, """\
11-28 10:00:00 switch_off                                                           fixture switch line
11-28 10:05:00 halted                                                               HALT file
"""),
    "compact report": (0, """\
last 7 day(s), from <HOME>/.local/state/herdr-kit/compact/log.ndjson
agent                              compact clear per day   freed   peak  prep~  prep^ defer alarm lost
plugin reloads 0 (failed 0), watchdog alarms 0, holds 0
continuations: 0 sent (0 after other prompts), 0 deferred (0 still waiting), 0 lapsed (0 after deferral), 0 failed
"""),
    "msg-policy report": (0, """\
last 2 days: 1 cross-session sends (names and samples are untrusted data from agents)
  sa/dev                   sends     1  marked   0%  would refuse     1  ack    0  recipient sent within 10 min    0
pairs:
  sa/dev → sb/dev  1
  inbox sa/dev: 1 unread, oldest <N> min
"""),
    "spawn-policy report": (0, """\
    1  lead  general-purpose  asked opus  -> set
would change: 1 of 1 spawns in the last 7 days
"""),
    "spawn-policy outcomes": (0, "0 subagent runs in the last 7 days, 0 without a spawn-log line\n"),
    "watch status": (0, "no watches configured\n"),
    "activate drift": (0, "sa         dev                    idle     loaded unknown           current\n"),
    "doctor": (1, """\
  ✗ config <HOME>/.config/herdr-kit/config.toml
      → project 'app'.path <HOME>/app does not exist (fix it or `hk remove app`)
"""),
    "process list": (0, "no processes yet in <HOME>/.local/state/herdr-kit/hq/processes\n"),
    "improve list": (0, "this week: 0 done, 0 dropped, 0 open\n"),
}
AGENT_ONLY = {
    "context": """\
AGENT  PROJECT  STATE  CONTEXT  CACHE  EXPIRES  ASK NOW
dev    app      idle         —  —            —        —  no record

1 agent(s); asking all now ≈ $0.00
<HOME>/.local/state/herdr-kit/context does not exist: no context records yet; have a records writer (docs/context-records.md in the herdr-kit folder; for example context-steward-plugin in Claude Code) write into [context] state_dir, then restart the agents
""",
}
# GOLDEN-END


@pytest.fixture
def site(home, write_config, fake_herdr, monkeypatch, capsys):
    """The fixture of the capture: a tmp HOME, the config, a Herdr whose session `sa` runs one claude agent `dev`, one
    unread message for sa/dev and one line each in the compact, spawn-policy and msg-policy logs; the caller is a human."""
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    monkeypatch.chdir(home)
    write_config(CONFIG.format(home=home))
    fake_herdr.set({"sessions": {"sa": {
        "running": True, "workspaces": [{"id": "w1", "label": "app", "tabs": [{"tab_id": "w1:t1", "label": "1"}],
                                          "panes": [{"pane_id": "w1:p1", "tab_id": "w1:t1", "agent": "claude"}]}],
        "agents": [{"agent": "claude", "name": "dev", "pane_id": "w1:p1", "agent_status": "idle",
                    "workspace_id": "w1"}]}}})
    assert cli.main(["inbox", "send", "sa/dev", "hello", "--as", "sb/dev"]) == 0
    capsys.readouterr()
    state = home / ".local" / "state" / "herdr-kit"
    (state / "compact").mkdir(parents=True)
    (state / "compact" / "log.ndjson").write_text(
        json.dumps({"at": "2026-11-28T10:00:00Z", "session": "sa", "pane": "", "agent": "", "action": "switch_off",
                    "kind": "switch", "reason": "fixture switch line"}) + "\n"
        + json.dumps({"at": "2026-11-28T10:05:00Z", "action": "halted", "reason": "HALT file"}) + "\n")
    ts = datetime.now(UTC) - timedelta(hours=1)
    for name, row in (("spawn-policy", {"agent": "lead", "subagent_type": "general-purpose", "asked": "opus",
                                        "action": "set", "mode": "log"}),
                      ("msg-policy", {"sender": "sa/dev", "to": "sb/dev", "cross": True, "length": 10, "marker": None,
                                      "guess": "other", "ack": False, "would": "refuse-unmarked", "mode": "log"})):
        (state / name).mkdir(parents=True)
        (state / name / f"log-{ts:%Y-%m}.jsonl").write_text(
            json.dumps({"ts": ts.isoformat(timespec="seconds"), **row}) + "\n")
    yield home
    monkeypatch.undo()
    time.tzset()


def run(argv, capsys):
    try:
        code = cli.main(argv)
    except SystemExit as e:
        code = e.code
    cap = capsys.readouterr()
    return code or 0, cap.out, cap.err


CALLERS = {"human": None, "agent": "sa", "unknown": "ghost"}


@pytest.mark.parametrize("caller", list(CALLERS))
@pytest.mark.parametrize("cmd", COMMANDS)
def test_a_single_pool_prints_what_0_61_0_printed(site, monkeypatch, capsys, cmd, caller):
    if CALLERS[caller]:
        monkeypatch.setenv("HERDR_ENV", "1")
        monkeypatch.setenv("HERDR_SESSION", CALLERS[caller])
    code, out, err = run(cmd.split(), capsys)
    want_code, want = GOLDEN[cmd]
    if caller == "agent" and cmd in AGENT_ONLY:
        want = AGENT_ONLY[cmd]
    assert err == ""
    assert normalise(cmd, out, site) == want
    assert code == want_code
