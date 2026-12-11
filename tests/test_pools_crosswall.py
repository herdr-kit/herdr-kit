# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""One table of every read-only `hk` command and where it stands against the pool wall.

An agent of pool A must never read a name of pool B. Each command is `walled` (the test below holds it to that),
`open` (an operator tool whose data is not kept per pool; documented under Known limits; it must only not crash) or
`pending` (leaks today; a later task walls it, and the strict xfail then forces the table entry and the Known limits
text to change in the same commit). The README and CHANGELOG Known limits are tested against this table, so a
command leaves the limits exactly when its entry flips to `walled`."""
import json
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import pytest

from docs_text import manual
from herdr_kit import cli, herdr
from private_docs import changelog_entry

ROOT = Path(__file__).resolve().parent.parent

CONFIG = '''
[defaults]
model = "opus"
effort = "medium"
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
agents = ["Agentaa"]
[[project]]
name = "projbb"
path = "{home}/projbb"
agents = ["Agentbb"]
[[watch]]
name = "watchbb"
agent = "sess-b/agentbb"
command = ["true"]
every = "10m"
'''

# Every spelling of pool B an agent of pool A must not meet (compared in lower case: Herdr lower-cases agent names).
BLEAK = ["sess-b", "prof-b", ".claude_b", "projbb", "Agentbb", "poolb", "watchbb"]
AGENT_A = "sess-a"


@dataclass
class Cmd:
    argv: list
    status: str                       # walled | open | pending
    limit: str | None = None          # text the README and CHANGELOG limits hold while the command is open or pending
    seed: Callable | None = None      # seed(home, monkeypatch): data for this command only (the fixture seeds every store)
    act: bool = False                 # an operator act held open: listed under Known limits, never run by the table

    @property
    def id(self):
        return " ".join(self.argv)


def C(line, status, limit=None, seed=None, act=False):
    return Cmd(line.split(), status, limit, seed, act)


def share_settings_across_pools(home, monkeypatch):
    """One settings.json for the profiles of two pools: `hk doctor` warns that herdr-kit cannot wall it off, and the
    warning names both profiles (the row Task 9 hides from an agent)."""
    (home / ".claude_a").mkdir(exist_ok=True)
    (home / ".claude_b").mkdir(exist_ok=True)
    (home / ".claude_a" / "settings.json").write_text("{}")
    link = home / ".claude_b" / "settings.json"
    if not link.is_symlink():
        link.symlink_to(home / ".claude_a" / "settings.json")


def seed_placement(home, monkeypatch):
    """What `hk placement show|log` print about pool B: a second session of prof-b, so that projbb has two sessions to
    choose between, the usage figure of prof-b, and a placement row of the compact log that names pool B. Herdr says
    sess-a and sess-b run (the stub of `site` answers `agent list` for those only)."""
    from herdr_kit import compact, usage
    path = home / ".config" / "herdr-kit" / "config.toml"
    path.write_text(path.read_text() + '[[session]]\nname = "sess-b2"\nprofile = "prof-b"\nprojects = ["projbb"]\n')
    monkeypatch.setattr(herdr, "session_states", lambda timeout=2: {"sess-a": True, "sess-b": True, "sess-b2": False})
    usage.write({"profile": "claude_b", "at": time.time() - 60, "seven_day_pct": 40,
                 "seven_day_resets_at": str(time.time() + 86400)})
    compact.log({"at": now_iso(), "session": "sess-b", "pane": "", "agent": "", "action": "placement_decision",
                 "kind": "placement", "reason": "would start projbb in sess-b (profile prof-b, ranking)",
                 "pool": "poolb", "project": "projbb", "rule": "ranking"})


def seed_migrate_ledger(home, monkeypatch):
    """The moved-out ledger of sess-b names pool B (a moved agent and where it went); sess-a has none of its own."""
    from herdr_kit import migrate_ledger
    migrate_ledger.add("sess-b", "agentbb", "sess-b2", "sid-bb", "moved", "0.64.0")


COMMANDS = [
    C("map", "walled"),
    C("map --json", "walled"),
    C("status", "walled"),
    C("models", "walled"),
    C("context", "walled"),
    C("usage", "walled"),
    C("usage --breakdown", "walled"),
    C("usage --messages", "walled"),
    C("inbox list", "walled"),
    C("audit startup", "walled"),
    C("projects", "walled"),
    C("projects --names", "walled"),
    C("quality report", "walled"),
    C("rules status", "walled", seed=lambda home, mp: seed_rules_repos(home, mp)),
    C("profile list", "walled"),
    C("pool list", "walled"),
    C("switch status", "walled"),
    C("switch report", "walled"),
    C("placement show", "walled", seed=seed_placement),
    C("placement log", "walled", seed=seed_placement),
    C("migrate status", "walled", seed=seed_migrate_ledger),
    C("compact", "walled"),
    C("compact log", "walled"),
    C("compact report", "walled"),
    C("compact once --dry-run", "walled"),
    C("msg-policy report", "walled"),
    C("spawn-policy report", "walled"),
    C("spawn-policy outcomes", "walled"),
    C("watch status", "walled"),
    C("activate drift", "walled"),
    C("activate classify", "walled"),
    C("activate soak --since 00:00", "walled"),
    C("doctor", "walled", seed=share_settings_across_pools),
    C("process list", "walled"),
    C("improve list", "walled"),
    C("config show", "walled"),
    C("trust --list", "walled"),
    C("agents status", "open", "hk agents status"),
    C("lanes status", "open", "hk lanes status"),
    C("ci", "open", "hk ci"),
    C("activate reload --session sess-b --agent nosuch --dry-run", "walled"),
    C("restart Agentbb --session sess-b --dry-run", "walled"),
    # Operator acts that reach a session, a watch or the daemon of any pool: open, listed under Known limits, not run here.
    C("start projbb", "walled", act=True),
    C("up", "walled", act=True),
    C("down", "walled", act=True),
    C("watch run watchbb", "walled", act=True),
    C("doctor --fix", "walled", act=True),
    C("compact halt", "walled", act=True),
    C("compact resume", "walled", act=True),
    # Host acts: no pool, no pool data read or written; open, listed under Known limits with their reasons, not run here.
    C("open", "open", "hk open", act=True),
    C("focus", "open", "hk focus", act=True),
    C("compact install", "open", "hk compact install", act=True),
    C("compact uninstall", "open", "hk compact uninstall", act=True),
    C("update", "open", "hk update", act=True),
    # `hk compact run` (the daemon loop) and `hk compact watchdog` (its liveness check) are what `hk doctor` and the wizard tell a
    # host without a service manager to run in a terminal, which may be a pane: not refused. `compact once` is.
    C("compact run", "open", "hk compact run", act=True),
    C("compact watchdog", "open", "hk compact watchdog", act=True),
    # Writing tools on the installation, not per pool; open (no refusal in this release), listed under Known limits.
    C("init", "open", "hk init", act=True),
    C("uninstall", "open", "hk uninstall", act=True),
    C("plugins add", "open", "hk plugins add", act=True),
    C("plugins remove", "open", "hk plugins remove", act=True),
    C("plugins sync", "open", "hk plugins sync", act=True),
    C("release build", "open", "hk release build", act=True),
    C("agents generate", "open", "hk agents generate", act=True),
]

BY_STATUS = {s: [c for c in COMMANDS if c.status == s and not c.act] for s in ("walled", "open", "pending")}

# Walled commands that answer an unknown caller with an empty list (exit 0), not with exit 3: a 0.62.0 behaviour that
# the follow-up keeps (the single pool `default` prints as 0.61.0 did, and a multi-pool listing shows an unknown
# caller nothing). The output holds no name of pool B either way.
UNKNOWN_EMPTY = {
    "map": "the view hides every row from an unknown caller and prints the hidden-rows line",
    "map --json": "same, as JSON",
    "status": "the view hides every row from an unknown caller",
    "models": "same",
    "context": "same",
    "usage": "same",
    "usage --breakdown": "same",
    "usage --messages": "same",
    "inbox list": "same",
    "audit startup": "same",
    "projects": "same",
    "projects --names": "same",
    "quality report": "same",
    "rules status": "same",
    "profile list": "same",
    "pool list": "same",
    "switch report": "same",
    "compact": "same",
    "spawn-policy outcomes": "same",
}

# Walled commands that must answer an unknown caller with exit 3 and do not yet: the strict xfail forces the task that
# fixes it to drop the entry. Value: the task of the plan that does it.
UNKNOWN_PENDING = {}

# Walled commands that must refuse an unknown caller with exit 3 on a multi-pool config (they act or read stores).
UNKNOWN_STRICT = ["process list", "improve list", "spawn-policy report", "msg-policy report", "watch status",
                  "activate drift", "activate classify", "activate soak --since 00:00", "doctor", "config show", "trust --list",
                  "activate reload --session sess-b --agent nosuch --dry-run", "restart Agentbb --session sess-b --dry-run",
                  "placement show", "placement log", "migrate status"]

# `hk` commands that are not in COMMANDS, each with the reason they are not a read-only view to wall.
NOT_READ_ONLY = {
    "add": "writes the project list",
    "remove": "writes the project list",
    "profile": "profile/pool sub-commands are listed in COMMANDS; add writes the config",
    "pool": "pool list is in COMMANDS; adopt moves state",
    "handoff": "moves agents between sessions",
    "migrate": "moves agents between sessions; hk migrate status is held in COMMANDS, --settle and --undo are in ACTING",
    "inbox": "inbox list is in COMMANDS; send, read and hook act on mailboxes",
    "priorities": "show is walled in 0.62.0 and needs an argument; hook reads stdin",
    "crons": "hook reads stdin",
    "review": "scope reads a git diff of a repository",
    "restart-precheck": "a check script for a rule, exit code only",
    "config": "config show is in COMMANDS; edit and migrate write the config",
    "trust": "trust --list is in COMMANDS; apply writes",
    "untrust": "writes",
    "repo-hygiene": "status reads the state file and run --dry-run sends nothing; a real run is walled on its send path "
                    "(tests/test_repohygiene_wall.py); see ACTION_NOT_READ_ONLY",
    "alarms": "list and report show only the alarms of the pools the caller sees (pools.visible by the alarm's pools), "
              "ack refuses a hidden key as unknown, tick needs --dry-run and sends nothing (tests/test_alarms_cli.py); "
              "see ACTION_NOT_READ_ONLY",
    "version": "prints the version only",
    "shell-init": "prints shell code",
    "_hook": "reads stdin",
    "_click": "reads stdin",
    "_post-update": "internal post-update step",
}
# Commands that are in COMMANDS under their first word (the table lists a form of each).
IN_TABLE_AS_FIRST_WORD = {c.argv[0] for c in COMMANDS}

# Every `<command> <action>` of the parser that no COMMANDS row stands for, with the reason it is not a read-only view
# the table holds. A new action cannot slip in: the test below fails until it is a row or has a reason here.
ACTION_NOT_READ_ONLY = {
    "activate exercise": "runs the hook cases of the caches of the caller's pool only (tests/test_pools_0622.py)",
    "agents guard": "a PreToolUse hook, reads stdin",
    "compact reset": "an act; an agent resets the entries of its own pool only (tests/test_pools_followup.py)",
    "compact hold": "an act; an agent holds agents of its own session only (tests/test_pools_followup.py)",
    "compact release": "an act; the same wall as hold",
    "config edit": "writes the config",
    "config migrate": "writes the config",
    "config keys": "prints the classification of the config keys, no per-pool data",
    "crons hook": "a SessionStart hook, reads stdin",
    "improve add": "writes a record into the caller's pool folder (store_cfg)",
    "improve close": "writes a record in the caller's pool folder (store_cfg)",
    "lanes run": "an act on this machine's one heavy lane, no per-pool data: it runs the caller's own command (lane_lock.py)",
    "lanes abort": "an act on the caller's own lane only: refused unless the holder's label is the caller's (lane_lock.abort)",
    "inbox send": "an act; refused across pools (pools.crossing)",
    "inbox read": "an act on one mailbox; refused across pools (pools.crossing)",
    "inbox hook": "a hook, reads stdin",
    "lanes release": "a writing tool, listed under Known limits",
    "repo-hygiene run": "an act whose send path is walled: a real run by an agent delivers (owner message, copy to notify, blind "
                        "line) only to sessions its own pool allows, and skips and logs the rest; --dry-run sends nothing; the "
                        "GitHub data read is not per-pool (tests/test_repohygiene_wall.py)",
    "repo-hygiene status": "sends nothing: prints the state file of the watch (counts and repository names of the configured "
                           "organisations), outside the wall",
    "alarms list": "walled by pools.visible on the alarm's pools, with the hidden count (tests/test_alarms_cli.py)",
    "alarms report": "counts only the log lines of the pools the caller sees (pools.visible on the line's pool)",
    "alarms ack": "an act on the state file; an alarm of a pool the caller does not see is answered as unknown "
                  "(tests/test_alarms_cli.py)",
    "alarms tick": "--dry-run only: sends and writes nothing, and prints only the messages and blocked alarms of the pools "
                   "the caller sees; the GitHub data read is not per-pool",
    "msg-policy hook": "a PreToolUse hook, reads stdin",
    "msg-policy snippet": "prints the policy text of the config, no names",
    "plugins list": "the plugin catalogue, not per pool",
    "pool adopt": "an act; an agent gets one refusal for another pool's profile and for an unknown one (cmd_pool_adopt)",
    "priorities hook": "a SessionStart hook, reads stdin",
    "priorities show": "walled in 0.62.0 and needs an argument",
    "process add": "writes a record into the caller's pool folder (store_cfg)",
    "process find": "reads the caller's pool folder only (store_cfg)",
    "process show": "reads the caller's pool folder only (store_cfg)",
    "profile show": "walled by pools.visible; echoes the name the caller typed, which a leak test cannot tell from a leak",
    "profile add": "an act; refused for another pool (pools.pool_wall)",
    "quality note": "writes a note",
    "review scope": "reads a git diff of a repository",
    "rules refresh": "an act; refused for another pool's repository",
    "rules record": "a writing tool, listed under Known limits",
    "rules verdict": "a writing tool, listed under Known limits",
    "rules check": "a SessionStart hook, reads stdin",
    "rules log": "an InstructionsLoaded hook, reads stdin",
    "rules guard": "a PreToolUse hook, reads stdin",
    "spawn-policy hook": "a PreToolUse hook, reads stdin",
    "switch on": "an act on the caller's pool (tests/test_pools_stores.py)",
    "switch off": "an act on the caller's pool (tests/test_pools_stores.py)",
    "switch target": "an act on the caller's pool (tests/test_pools_stores.py)",
    "switch now": "an act on the caller's pool (tests/test_pools_stores.py)",
}


def action_pairs():
    """[(command, action, the action a bare `hk <command>` runs)] for every sub-command whose parser has an `action`."""
    import argparse
    ap = cli.build_parser()
    out = []
    for top in ap._actions:
        if isinstance(top, argparse._SubParsersAction):
            for name, sp in sorted(top.choices.items()):
                for act in sp._actions:
                    if act.dest == "action" and act.choices:
                        out += [(name, c, act.default) for c in act.choices]
    return out


def row_action(argv, default):
    """The action a COMMANDS row runs: its second word when that is not a flag, else the command's default action."""
    return argv[1] if len(argv) > 1 and not argv[1].startswith("-") else default


def now_iso(delta=timedelta(0)):
    return (datetime.now(UTC) - delta).isoformat(timespec="seconds").replace("+00:00", "Z")


def seed_stores(home):
    """Data that names pool B in every store the commands read. The spawn-policy and msg-policy files hold a line of
    the pre-0.62.1 shape (no `pool` field, which counts as `default`) and one that carries `"pool": "poolb"`. The
    msg-policy lines are cross-session sends from sess-b (`cross: true`, sender and recipient different), the only
    kind `hk msg-policy report` prints."""
    state = home / ".local" / "state" / "herdr-kit"
    (state / "compact").mkdir(parents=True, exist_ok=True)
    (state / "compact" / "log.ndjson").write_text(
        json.dumps({"at": now_iso(), "session": "sess-b", "pane": "p1", "agent": "Agentbb", "action": "verified",
                    "kind": "compact", "reason": "fixture compact line of sess-b/Agentbb"}) + "\n"
        + json.dumps({"at": now_iso(), "session": "sess-b", "pane": "", "agent": "", "action": "switch_off",
                      "kind": "switch", "reason": "fixture switch line of sess-b"}) + "\n")
    ts = datetime.now(UTC) - timedelta(hours=1)
    msg = {"sender": "agentbb", "to": "sess-b/agentbb", "to_agent": "agentbb", "cross": True, "length": 10,
           "marker": None, "guess": "other", "ack": False, "would": "refuse-unmarked", "mode": "log"}
    for name, rows in (("spawn-policy", [{"agent": "Agentbb", "subagent_type": "general-purpose", "asked": "opus",
                                          "action": "set", "mode": "log"},
                                         {"agent": "Agentbb", "pool": "poolb", "subagent_type": "general-purpose",
                                          "asked": "opus", "action": "set", "mode": "log"}]),
                       ("msg-policy", [msg, {**msg, "pool": "poolb"}])):
        (state / name).mkdir(parents=True, exist_ok=True)
        (state / name / f"log-{ts:%Y-%m}.jsonl").write_text(
            "".join(json.dumps({"ts": ts.isoformat(timespec="seconds"), **row}) + "\n" for row in rows))
    for p in ("projaa", "projbb"):
        (home / p).mkdir(exist_ok=True)
    seed_trust(home)
    seed_compact_state(state)
    seed_plugin_caches(home)
    seed_transcripts(home)
    seed_hq_records(home)


def seed_trust(home):
    """The trust store holds the folder of each project (what `hk trust --list` prints; the one of pool B is `projbb`)."""
    from herdr_kit import projectfiles, trust
    store = projectfiles.load_store()
    for p in ("projaa", "projbb"):
        trust.record(store, home / p, "ab" * 32, [], None, {"policy": {"level": "display"}})
    projectfiles.save_store(store)


def seed_plugin_caches(home):
    """A plugin installed a few minutes ago in the Claude folder of each pool (what `hk activate classify` reads); the one
    of pool B is named after its project."""
    for cdir, name in ((".claude_a", "plugin-projaa"), (".claude_b", "plugin-projbb")):
        root = home / cdir / "plugins" / "cache" / "market" / name / "1.0.0"
        (root / ".claude-plugin").mkdir(parents=True, exist_ok=True)
        (root / ".claude-plugin" / "plugin.json").write_text(json.dumps({"version": "1.0.0"}))
        (home / cdir / "plugins" / "installed_plugins.json").write_text(json.dumps({"version": 2, "plugins": {
            f"{name}@market": [{"scope": "user", "version": "1.0.0", "lastUpdated": now_iso(timedelta(minutes=10))}]}}))


def seed_compact_state(state):
    """The compact daemon's state of an agent in each pool (what the bare `hk compact` line summarises)."""
    last = {"at": time.time() - 600, "action": "verified", "ctx_before": 300000, "ctx_after": 40000}
    (state / "compact" / "state.json").write_text(json.dumps({
        "sess-a/p1": {"agent": "Agentaa", "last": last}, "sess-b/p1": {"agent": "Agentbb", "last": {**last, "at": last["at"] + 60}}}))


def seed_transcripts(home):
    """Claude Code transcripts under each profile's config dir: a turn woken by a message from Agentbb in project projbb
    (what `hk usage --breakdown|--messages` read), and a subagent run of type `projbb-reviewer` (`spawn-policy outcomes`)."""
    at = datetime.now(UTC) - timedelta(hours=1)
    stamp = lambda secs: (at + timedelta(seconds=secs)).strftime("%Y-%m-%dT%H:%M:%S.000Z")      # noqa: E731
    usage_block = {"input_tokens": 1000, "cache_creation_input_tokens": 2000, "cache_read_input_tokens": 30000,
                   "output_tokens": 500}
    for cdir, proj, who in ((".claude_a", "projaa", "Agentaa"), (".claude_b", "projbb", "Agentbb")):
        folder = home / cdir / "projects" / f"-Users-x-projects-{proj}"
        folder.mkdir(parents=True, exist_ok=True)
        woken = ('Another Claude session sent a message:\n<cross-session-message from="uds:/tmp/s.sock" '
                 f'from-name="{who}" from-mode="bypass">\nhi\n</cross-session-message>')
        rows = [{"type": "user", "timestamp": stamp(0), "message": {"role": "user", "content": woken}},
                {"type": "assistant", "timestamp": stamp(5),
                 "message": {"id": f"m-{proj}", "model": "claude-opus-5-5", "usage": usage_block}}]
        (folder / "s1.jsonl").write_text("".join(json.dumps(r) + "\n" for r in rows))
        sub = folder / "s1" / "subagents"
        sub.mkdir(parents=True, exist_ok=True)
        sub_rows = [{"type": "user", "timestamp": stamp(10), "isSidechain": True,
                     "message": {"role": "user", "content": "brief"}},
                    {"type": "assistant", "timestamp": stamp(20),
                     "message": {"id": f"sub-{proj}", "model": "claude-sonnet-5-5", "usage": usage_block,
                                 "content": [{"type": "text", "text": "done"}]}}]
        (sub / "agent-1.jsonl").write_text("".join(json.dumps(r) + "\n" for r in sub_rows))
        (sub / "agent-1.meta.json").write_text(json.dumps({"agentType": f"{proj}-reviewer", "description": "look"}))


def seed_hq_records(home):
    """The records of HQ (`hk process`, `hk improve`): a person reads the folder of the install; each pool of an agent
    has its own folder, and the one of pool B holds a record that names pool B."""
    from herdr_kit import config, improve, processes
    cfg = config.load(check_paths=False)
    for folder, tag in ((Path(cfg.hq_dir), "projbb"), (config.pool_hq_dir("poolb"), "poolb")):
        there = SimpleNamespace(hq_dir=folder)
        processes.add(there, f"{tag}-review", f"a review of {tag} by Agentbb", f"hq-{tag}", "the brief\n")
        improve.add(there, f"tidy {tag}", f"Agentbb keeps asking about {tag}")


def seed_rules_repos(home, monkeypatch):
    """Two rules repositories, `repo-poola` (run by projaa) and `repo-poolb` (run by projbb); every git question is stubbed."""
    from herdr_kit.rules import config as rules_config
    from herdr_kit.rules import refresh
    path = home / ".config" / "herdr-kit" / "config.toml"
    path.write_text(path.read_text() + "".join(f'[[rules.repo]]\nname = "repo-{p}"\npath = "{home}/repo-{p}"\n'
                                               for p in ("poola", "poolb")))
    where = {str(home / "projaa"): "repo-poola", str(home / "projbb"): "repo-poolb"}
    monkeypatch.setattr(rules_config, "repo_for",
                        lambda c, p: SimpleNamespace(name=where[str(p)]) if str(p) in where else None)
    monkeypatch.setattr(refresh, "status", lambda c: [
        {"repo": n, "path": f"/{n}", "current": None, "base": None, "built_at": None, "overlays": [], "skipped": [],
         "notes": [], "error": None, "text_from": "merged", "guards_from": "merged", "sessions_on_old": []}
        for n in ("repo-poola", "repo-poolb")])


def fleet(monkeypatch, names):
    """Every named session runs one claude agent (Agentaa in sess-a, Agentbb in sess-b) in a workspace named after
    its project. Copied from tests/test_pools_views.py (no import across test modules), with the distinctive names."""
    who = {"sess-a": ("Agentaa", "projaa"), "sess-b": ("Agentbb", "projbb")}

    def agents(s):
        return [{"agent": "claude", "name": who[s][0], "pane_id": f"{s}:p1", "agent_status": "working",
                 "workspace_id": f"{s}:w", "agent_session": {"value": f"sid-{s}"}}]

    def result(s, *a, **k):
        if a[:2] == ("agent", "list"):
            return {"agents": agents(s)}
        if a[:2] == ("workspace", "list"):
            return {"workspaces": [{"workspace_id": f"{s}:w", "label": who[s][1]}]}
        return {}
    monkeypatch.setattr(herdr, "sessions", lambda: {n: {"running": True} for n in names})
    monkeypatch.setattr(herdr, "result", result)
    monkeypatch.setattr("herdr_kit.restart.claude_process",
                        lambda s, pane: {"argv": ["claude", "--model", "opus", "--effort", "medium"], "pid": 7})


@pytest.fixture
def site(home, write_config, monkeypatch, capsys):
    """Two pools with distinctive names, both sessions running, every store naming pool B; the caller is a human."""
    monkeypatch.setenv("TZ", "UTC")
    time.tzset()
    monkeypatch.chdir(home)
    write_config(CONFIG.format(home=home))
    seed_stores(home)
    fleet(monkeypatch, ["sess-a", "sess-b"])
    # An inbox message in sess-b/Agentbb, written as a human on behalf of that agent.
    assert cli.main(["inbox", "send", "sess-b/agentbb", "hello of sess-b", "--as", "sess-b/agentbb"]) == 0
    capsys.readouterr()
    # Commands the test cannot run for real (a network, a repository): their module call returns an empty result.
    for target in ("herdr_kit.ciview.tui.run", "herdr_kit.lanes.status"):
        monkeypatch.setattr(target, lambda *a, **k: 0)         # raising: a target that moved must fail, not skip
    yield home
    monkeypatch.undo()
    time.tzset()


def run(argv, capsys):
    try:
        code = cli.main(argv)
    except SystemExit as e:
        code = e.code
    cap = capsys.readouterr()
    return (code if isinstance(code, int) else (1 if code else 0)), cap.out, cap.err


def as_agent(monkeypatch, session):
    monkeypatch.setenv("HERDR_ENV", "1")
    monkeypatch.setenv("HERDR_SESSION", session)


def leaks(text):
    low = text.lower()
    return [w for w in BLEAK if w.lower() in low]


def go(cmd, site, capsys, monkeypatch):
    if cmd.seed:
        cmd.seed(site, monkeypatch)
    return run(cmd.argv, capsys)


def ids(cmds):
    return [pytest.param(c, id=c.id) for c in cmds]


# --- the wall -----------------------------------------------------------------------------------------------------

@pytest.mark.parametrize("cmd", ids(BY_STATUS["walled"]))
def test_walled_commands_show_no_name_of_the_other_pool(site, monkeypatch, capsys, cmd):
    as_agent(monkeypatch, AGENT_A)
    code, out, err = go(cmd, site, capsys, monkeypatch)
    assert leaks(out + err) == [], f"hk {cmd.id} (exit {code}) printed:\n{out}{err}"


PENDING = [pytest.param(c, id=c.id, marks=pytest.mark.xfail(strict=True, reason=f"not walled yet: hk {c.id}"))
           for c in BY_STATUS["pending"]]


@pytest.mark.parametrize("cmd", PENDING)
def test_pending_commands_still_leak(site, monkeypatch, capsys, cmd):
    """The same assertion as for a walled command. It fails today (xfail); the task that walls the command makes it
    pass, the strict xfail turns red, and that task flips the entry to `walled` and drops it from the limits."""
    as_agent(monkeypatch, AGENT_A)
    code, out, err = go(cmd, site, capsys, monkeypatch)
    assert leaks(out + err) == [], f"hk {cmd.id} (exit {code}) printed:\n{out}{err}"


@pytest.mark.parametrize("cmd", ids(BY_STATUS["open"]))
def test_open_commands_do_not_crash(site, monkeypatch, capsys, cmd):
    """An operator tool whose data is not per pool may leak (the documented limit); it must run for an agent."""
    as_agent(monkeypatch, AGENT_A)
    code, out, err = go(cmd, site, capsys, monkeypatch)
    assert code in (0, 1), f"hk {cmd.id} exit {code}:\n{out}{err}"
    assert "Traceback" not in err


@pytest.mark.parametrize("cmd", ids(BY_STATUS["walled"]))
def test_every_walled_command_is_complete_for_a_human(site, capsys, monkeypatch, cmd):
    """The wall hides from agents only: a person in a plain terminal still sees pool B. Every walled command is seeded
    for it (an unseeded command would pass the agent test by printing nothing at all), so there is no exception list."""
    code, out, err = go(cmd, site, capsys, monkeypatch)
    assert leaks(out + err), f"hk {cmd.id} (exit {code}) shows a human nothing of pool B:\n{out}{err}"


def test_the_exception_tables_name_walled_commands_and_a_reason():
    walled = {c.id for c in BY_STATUS["walled"]}
    assert set(UNKNOWN_EMPTY) <= walled and all(UNKNOWN_EMPTY.values())
    assert set(UNKNOWN_STRICT) <= walled and set(UNKNOWN_PENDING) <= walled
    assert not set(UNKNOWN_PENDING) & (set(UNKNOWN_EMPTY) | set(UNKNOWN_STRICT))
    assert not set(UNKNOWN_STRICT) & set(UNKNOWN_EMPTY)


def unknown_params():
    out = []
    for c in BY_STATUS["walled"]:
        marks = [pytest.mark.xfail(strict=True, reason=UNKNOWN_PENDING[c.id])] if c.id in UNKNOWN_PENDING else []
        out.append(pytest.param(c, id=c.id, marks=marks))
    return out


@pytest.mark.parametrize("cmd", unknown_params())
def test_unknown_caller_is_refused_with_exit_3(site, monkeypatch, capsys, cmd):
    as_agent(monkeypatch, "ghost")
    code, out, err = go(cmd, site, capsys, monkeypatch)
    assert leaks(out + err) == [], f"hk {cmd.id} (exit {code}) printed:\n{out}{err}"
    if cmd.id in UNKNOWN_STRICT:
        assert code == 3, f"hk {cmd.id} answered an unknown caller with exit {code}"
        assert err.strip() and out == ""
    elif cmd.id not in UNKNOWN_EMPTY:
        assert code == 3, f"hk {cmd.id} neither refuses (exit 3) nor is listed in UNKNOWN_EMPTY (exit {code})"


ACTING = [
    pytest.param(["rules", "refresh"], id="rules refresh"),
    pytest.param(["profile", "add", "x"], id="profile add"),
    pytest.param(["pool", "adopt", "prof-b"], id="pool adopt"),
    pytest.param(["pool", "adopt", "prof-b", "--apply"], id="pool adopt --apply"),
    pytest.param(["pool", "adopt", "prof-b", "--resume", "{home}/nojournal"], id="pool adopt --resume"),
    pytest.param(["pool", "adopt", "prof-b", "--undo", "{home}/nojournal"], id="pool adopt --undo"),
    # `--as` says who sends (without it a caller outside a pane is turned away before the wall is asked, which would not test it);
    # the sender is of the recipient's own pool, so only the unknown-caller refusal can turn this row away, never a cross-pool one
    pytest.param(["inbox", "send", "sess-b/agentbb", "hi", "--as", "sess-b/agentbb"], id="inbox send"),
    pytest.param(["handoff", "sess-a", "sess-b", "--dry-run"], id="handoff"),
    pytest.param(["migrate", "sess-a", "sess-b", "--all", "--dry-run"], id="migrate"),
    pytest.param(["migrate", "--settle", "sess-a"], id="migrate --settle"),
    pytest.param(["migrate", "--undo", "sess-a"], id="migrate --undo"),
    pytest.param(["compact", "once"], id="compact once"),
    pytest.param(["compact", "halt"], id="compact halt"),
    pytest.param(["compact", "resume"], id="compact resume"),
    pytest.param(["watch", "run", "watchbb"], id="watch run"),
    pytest.param(["up"], id="up"),
    pytest.param(["start", "projbb"], id="start"),
    pytest.param(["start", "projbb", "--profile", "prof-b"], id="start --profile"),
    pytest.param(["down"], id="down"),
    pytest.param(["doctor", "--fix"], id="doctor --fix"),
    pytest.param(["config", "show"], id="config show"),
]


def snapshot(root):
    """{path: sha256 of the bytes (or the link target)} of every file under `root`; the fake Herdr's call log is left out."""
    import hashlib
    import os
    out = {}
    for base, _, names in os.walk(root):
        for n in names:
            f = Path(base, n)
            if n == "herdr-calls.log":
                continue
            out[str(f)] = "link:" + os.readlink(f) if f.is_symlink() else hashlib.sha256(f.read_bytes()).hexdigest()
    return out


@pytest.mark.parametrize("argv", ACTING)
def test_acting_commands_refuse_an_unknown_caller_with_exit_3(touched, site, monkeypatch, capsys, argv):
    """Refused with exit 3, one stderr line, nothing on stdout, and nothing written: the whole HOME tree is byte for byte
    what it was, and no Herdr act (start, stop, send, hold, reload) was made."""
    from herdr_kit import reconcile
    sentinel = lambda *a, **k: touched.acts.append(a) or True                                # noqa: E731
    monkeypatch.setattr(herdr, "stop", sentinel)
    monkeypatch.setattr(reconcile, "reconcile", sentinel)
    argv = [x.format(home=site) for x in argv]
    as_agent(monkeypatch, "ghost")
    before = snapshot(site)
    code, out, err = run(argv, capsys)
    assert code == 3 and out == "" and err.strip(), f"hk {' '.join(argv)}: exit {code}\n{out}{err}"
    assert leaks(out + err) == []
    assert snapshot(site) == before and touched.acts == []


def test_start_profile_of_the_other_pool_is_refused_without_naming_it(touched, site, monkeypatch, capsys):
    """An agent of pool A that starts its own project in a profile of pool B is turned away with the one text for a
    profile of another pool and for one that does not exist; nothing of pool B is named and nothing is started."""
    from herdr_kit import reconcile
    sentinel = lambda *a, **k: touched.acts.append(a) or True                                # noqa: E731
    monkeypatch.setattr(reconcile, "reconcile", sentinel)
    as_agent(monkeypatch, AGENT_A)
    for profile in ("prof-b", "nosuch"):
        code, out, err = run(["start", "projaa", "--profile", profile], capsys)
        assert code == 3 and out == "" and err.strip() and leaks(out + err) == [], (profile, out, err)
        assert "poola" in err and touched.acts == []


SOAK = ["activate", "soak", "--since", "00:00"]


def test_a_soak_refusal_and_a_soak_wait_are_both_exit_3_and_told_apart_by_stdout(site, monkeypatch, capsys):
    """Exit 3 is the one wall code and also the WAIT verdict: a wall refusal prints nothing on stdout and one line on
    stderr; WAIT prints its verdict on stdout (text and JSON), so a script tells them apart by stdout."""
    as_agent(monkeypatch, "ghost")
    code, out, err = run(SOAK, capsys)
    assert code == 3 and out == "" and len(err.strip().splitlines()) == 1 and leaks(err) == []
    monkeypatch.delenv("HERDR_ENV")
    monkeypatch.delenv("HERDR_SESSION")
    code, out, err = run([*SOAK, "--class", "C"], capsys)
    assert code == 3 and "no selected agent is on the version under soak" in out
    assert out.splitlines()[-1].startswith("class C, ring 01: WAIT (") and err == ""
    code, out, err = run([*SOAK, "--class", "C", "--json"], capsys)
    data = json.loads(out)
    assert code == 3 and data["verdict"] == "WAIT" and err == ""


def test_soak_shows_an_agent_its_own_pool_and_counts_the_rest(site, monkeypatch, capsys):
    as_agent(monkeypatch, AGENT_A)
    code, out, err = run(SOAK, capsys)
    assert code == 0 and "sess-a" in out and "Agentaa" in out
    assert leaks(out + err) == []
    assert out.rstrip().endswith("1 session of another pool hidden")
    code, out, err = run([*SOAK, "--json"], capsys)
    assert [r["session"] for r in json.loads(out)["agents"]] == ["sess-a"]       # stdout stays valid JSON
    assert err.strip() == "1 session of another pool hidden"


def test_soak_naming_the_other_pools_session_or_agent_shows_nothing_of_it(site, monkeypatch, capsys):
    as_agent(monkeypatch, AGENT_A)
    for extra in (["--session", "sess-b"], ["--agent", "Agentbb"]):
        code, out, err = run([*SOAK, *extra], capsys)
        assert "Agentbb" not in out and "Agentbb" not in err, extra
        assert "sess-b" not in out.replace("\n1 session of another pool hidden", "") + err, extra


def test_soak_plugin_error_names_a_session_of_the_callers_pool_only(site, monkeypatch, capsys):
    as_agent(monkeypatch, "sess-b")
    code, out, err = run([*SOAK, "--plugin", "nosuch"], capsys)
    assert code == 2 and "not installed in sess-b" in err
    assert "sess-a" not in out + err


def test_soak_shows_a_human_every_pool_with_no_hidden_line(site, capsys):
    code, out, err = run(SOAK, capsys)
    assert "sess-a" in out and "sess-b" in out and "hidden" not in out + err


def test_adopt_answers_an_agent_the_same_for_an_unknown_and_for_another_pools_profile(site, monkeypatch, capsys):
    """Exit code and text may not tell an agent which profile names exist; neither names a profile or pool of pool B."""
    as_agent(monkeypatch, AGENT_A)
    answers = [run(["pool", "adopt", name], capsys) for name in ("prof-b", "no-such-profile")]
    assert answers[0][0] == answers[1][0] == 3
    assert answers[0][1] == answers[1][1] == ""
    for _, out, err in answers:
        assert leaks(out + err) == [] and "profiles:" not in err
        assert "poola" in err and "profile.pool" in err and len(err.strip().splitlines()) == 1
    assert answers[0][2] == answers[1][2]


def test_adopt_refuses_an_unknown_caller_before_looking_the_profile_up(site, monkeypatch, capsys):
    as_agent(monkeypatch, "ghost")
    codes = [run(["pool", "adopt", name], capsys)[0] for name in ("prof-b", "no-such-profile")]
    assert codes == [3, 3]


def test_adopt_keeps_the_helpful_list_for_a_person(site, capsys):
    with pytest.raises(SystemExit) as e:                # the message is the exit status (`run` reduces it to 1)
        cli.main(["pool", "adopt", "no-such-profile"])
    assert "prof-a" in str(e.value) and "prof-b" in str(e.value)


# --- acts on an agent of another pool: restart and activate reload -------------------------------------------------

@pytest.fixture
def touched(site, monkeypatch):
    """The sessions Herdr was asked about (the fleet stub of `site` answers; this records), and every call that would act."""
    seen, acts = [], []
    answer = herdr.result
    monkeypatch.setattr(herdr, "result", lambda s, *a, **k: (seen.append(s), answer(s, *a, **k))[1])
    sentinel = lambda *a, **k: acts.append(a) or {}                                          # noqa: E731
    monkeypatch.setattr(herdr, "call", sentinel)
    monkeypatch.setattr("herdr_kit.restart.set_hold", sentinel)
    monkeypatch.setattr("herdr_kit.activate.reload_one", lambda *a: acts.append(a) or (True, "ok"))
    return SimpleNamespace(seen=seen, acts=acts)


RESTART_B = ["restart", "Agentbb", "--session", "sess-b"]
RELOAD_B = ["activate", "reload", "--session", "sess-b"]


@pytest.mark.parametrize("argv", [RESTART_B, RELOAD_B, [*RESTART_B[:2], "--session", "no-such-session"]],
                         ids=["restart", "reload", "restart-unknown-session"])
def test_an_agent_cannot_restart_or_reload_an_agent_of_another_pool(touched, monkeypatch, capsys, argv):
    as_agent(monkeypatch, AGENT_A)
    code, out, err = run(argv, capsys)
    assert code == 3 and out == "", f"exit {code}\n{out}{err}"
    assert len(err.strip().splitlines()) == 1 and "poola" in err and "profile.pool" in err
    assert leaks(err) == [] and "no-such-session" not in err                  # one answer, nothing echoed
    assert touched.acts == [] and "sess-b" not in touched.seen              # nothing sent, Herdr never asked about pool B


def test_an_agent_that_names_no_session_reaches_its_own_pool_only(touched, monkeypatch, capsys):
    as_agent(monkeypatch, AGENT_A)
    code, out, err = run(["restart", "Agentbb"], capsys)               # a name of the other pool: not found, not restarted
    assert code == 1 and "sess-b" not in out + err and touched.acts == []
    assert run(["activate", "reload", "--dry-run"], capsys)[0] == 0
    assert "sess-b" not in touched.seen and set(touched.seen) == {"sess-a"}


def test_an_agent_restarts_and_reloads_its_own_pool(touched, monkeypatch, capsys):
    as_agent(monkeypatch, AGENT_A)
    code, out, err = run(["restart", "Agentaa", "--session", "sess-a", "--dry-run"], capsys)
    assert code == 1 and "sess-a/Agentaa: not restarting" in out        # the agent works: the readiness check, not the wall
    code, out, err = run(["activate", "reload", "--session", "sess-a", "--dry-run"], capsys)
    assert code == 0 and "sess-b" not in out + err and "sess-b" not in touched.seen


def test_a_person_restarts_and_reloads_any_pool(touched, capsys):
    code, out, err = run([*RESTART_B, "--dry-run"], capsys)
    assert code == 1 and "sess-b/Agentbb: not restarting" in out
    code, out, err = run([*RELOAD_B, "--agent", "nosuch", "--dry-run"], capsys)
    assert "no agent named nosuch in session sess-b" in out and "sess-b" in touched.seen


@pytest.mark.parametrize("argv", [RESTART_B, RELOAD_B, ["activate", "reload"]], ids=["restart", "reload", "reload-all"])
def test_an_unknown_caller_cannot_restart_or_reload(touched, monkeypatch, capsys, argv):
    as_agent(monkeypatch, "ghost")
    code, out, err = run(argv, capsys)
    assert code == 3 and out == "" and err.strip() and touched.acts == [] and touched.seen == []


def test_one_pool_restart_and_reload_are_unchanged(home, write_config, fake_herdr, monkeypatch):
    """One pool `default`: an agent is not walled (the kwarg that walls is None, as in 0.62.0)."""
    from herdr_kit import activate, restart
    write_config('''
[[session]]
name = "solo"
projects = ["x"]
[[session]]
name = "duo"
projects = ["y"]
[[project]]
name = "x"
path = "{home}/x"
agents = ["Ax"]
[[project]]
name = "y"
path = "{home}/y"
agents = ["Ay"]
'''.format(home=home))
    calls = []
    monkeypatch.setattr(restart, "restart", lambda *a, **k: calls.append(k) or True)
    monkeypatch.setattr(activate, "reload", lambda *a, **k: calls.append(k) or [])
    as_agent(monkeypatch, "solo")
    for argv in (["restart", "Ay", "--session", "duo"], ["activate", "reload", "--session", "duo"]):
        with pytest.raises(SystemExit) as e:
            cli.main(argv)
        assert e.value.code == 0
    assert [c.get("only") for c in calls] == [None, None]


# --- the table covers every command ---------------------------------------------------------------------------------

def top_level_commands():
    import argparse
    ap = cli.build_parser()
    for action in ap._actions:
        if isinstance(action, argparse._SubParsersAction):
            return sorted(action.choices)
    raise AssertionError("no sub-commands")


def test_every_top_level_command_is_in_the_table_or_not_read_only():
    """A new command cannot slip in without a decision: it goes into COMMANDS (with a status) or NOT_READ_ONLY."""
    missing = [c for c in top_level_commands() if c not in IN_TABLE_AS_FIRST_WORD and c not in NOT_READ_ONLY]
    assert missing == [], f"decide for {missing}: add a Cmd to COMMANDS, or a reason to NOT_READ_ONLY"
    assert all(NOT_READ_ONLY.values())
    stale = [c for c in NOT_READ_ONLY if c not in top_level_commands()]
    assert stale == [], f"NOT_READ_ONLY names commands that no longer exist: {stale}"


def test_every_action_of_every_command_is_in_the_table_or_not_read_only():
    """The check above matches the first word only, so `activate soak` hid behind `activate drift`. Every `action` choice
    of every sub-command needs its own row (a form of it, or the command's bare form for its default action) or a
    reason in ACTION_NOT_READ_ONLY; a stale reason fails too."""
    pairs = action_pairs()
    held = {(c.argv[0], row_action(c.argv, dict((n, d) for n, _, d in pairs).get(c.argv[0]))) for c in COMMANDS}
    missing = [f"{n} {a}" for n, a, _ in pairs if (n, a) not in held and f"{n} {a}" not in ACTION_NOT_READ_ONLY]
    assert missing == [], f"decide for {missing}: add a Cmd to COMMANDS, or a reason to ACTION_NOT_READ_ONLY"
    assert all(ACTION_NOT_READ_ONLY.values())
    names = {f"{n} {a}" for n, a, _ in pairs}
    assert [k for k in ACTION_NOT_READ_ONLY if k not in names] == []
    assert [k for k in ACTION_NOT_READ_ONLY if (k.split()[0], k.split()[1]) in held] == [], "a row stands for it already"


def test_the_table_names_real_commands_once():
    assert len({c.id for c in COMMANDS}) == len(COMMANDS)
    parser_cmds = set(top_level_commands())
    assert {c.argv[0] for c in COMMANDS} <= parser_cmds
    assert all(c.status in ("walled", "open", "pending") for c in COMMANDS)
    assert all((c.status == "walled") == (c.limit is None) for c in COMMANDS)


def test_every_walled_act_of_the_table_is_in_the_unknown_caller_test():
    """A new walled act cannot skip the exit-3 test of an unknown caller: its row needs an entry in ACTING."""
    acting = {" ".join(p.values[0]) for p in ACTING}
    walled_acts = {c.id for c in COMMANDS if c.act and c.status == "walled"}
    assert walled_acts <= acting, f"no ACTING entry for {sorted(walled_acts - acting)}"


def test_every_command_that_says_it_is_listed_under_known_limits_is_named_there():
    """A reason that sends the reader to Known limits is a promise: the README and the CHANGELOG name the command there
    (`hk lanes release`, `hk rules verdict|record` and the like say it in a reason; the rows of the table are held to the
    text by the tests below)."""
    said = {k for k, why in {**NOT_READ_ONLY, **ACTION_NOT_READ_ONLY}.items() if "listed under Known limits" in why}
    readme, changelog = limits_texts()
    for key in said:
        for where, text in (("README", readme), ("CHANGELOG", changelog)):
            command, action = key.split()                    # `hk rules verdict|record` names both actions in one spelling
            assert re.search(rf"hk {command} (\w+\|)*{action}(\|\w+)*(?![\w-])", text), \
                f"{where} Known limits does not name `hk {key}`"


# --- the Known limits text matches the table --------------------------------------------------------------------------

def limits_texts():
    """(the README Known limits block, the CHANGELOG 0.66.0 Known limits bullet: word for word the 0.64.0 one, since 0.65.0 and 0.66.0
    changed nothing in the table)."""
    readme = manual()
    a = readme.index("### Profiles and pools")
    known = readme[readme.index("Known limits", a):]
    known = known[:known.index("With one account you do nothing.")]
    block = changelog_entry((ROOT / "CHANGELOG.md").read_text(), "## 0.66.0")
    bullet = block[block.index("- Known limits"):]
    m = re.search(r"\n- ", bullet[2:])           # the bullet ends where the next one starts
    return known, bullet[:m.start() + 2] if m else bullet


def listed(text, limit):
    """Is the command named in the limits as a whole word (`hk compact log` is not `hk compact logs`)?"""
    return re.search(re.escape(limit) + r"(?![\w-])", text) is not None


def test_known_limits_text_matches_the_table():
    readme, changelog = limits_texts()
    limits = [c.limit for c in COMMANDS if c.limit]
    for c in COMMANDS:
        if c.status in ("open", "pending"):
            assert listed(readme, c.limit), f"README Known limits lacks `{c.limit}`"
            assert listed(changelog, c.limit), f"CHANGELOG 0.66.0 Known limits lacks `{c.limit}`"
        elif not any(lim.startswith(f"hk {c.id} ") for lim in limits):       # `hk compact` is a prefix of `hk compact log`
            for where, text in (("README", readme), ("CHANGELOG", changelog)):
                assert not listed(text, f"hk {c.id}"), f"{where} Known limits still lists walled `hk {c.id}`"


def named_commands(text):
    """The `hk ...` spellings the text puts in backticks, with a trailing `<arg>` placeholder dropped."""
    return {re.sub(r"\s*<[^>]*>$", "", m) for m in re.findall(r"`(hk [^`]+)`", text)}


def test_known_limits_text_names_no_read_only_command_the_table_does_not_hold_open():
    """The other direction of the check above: a read-only command named in the limits has to be one the table holds
    open (or pending), else the text claims a leak that no test holds. The read-only tools are the ones named before
    the writing tools; the writing tools are not in the table."""
    readme, changelog = limits_texts()
    held = {c.limit for c in COMMANDS if c.limit and not c.act}
    acts = {c.limit for c in COMMANDS if c.act and c.limit}
    read_only = {"README": readme.split("Writing tools")[0], "CHANGELOG": changelog.split("operator tools whose data")[0]}
    for where, text in read_only.items():
        assert named_commands(text) == held, f"{where} Known limits and the table differ by {named_commands(text) ^ held}"
        assert not named_commands(text) & acts, f"{where} lists an operator act among the read-only tools"
    for where, text in (("README", readme.split("Writing tools")[-1]), ("CHANGELOG", changelog.split("operator tools whose data")[-1])):
        assert acts <= named_commands(text), f"{where}: the operator acts {acts - named_commands(text)} are not named after the tools"
    walled = {f"hk {c.id}" for c in COMMANDS if c.status == "walled"}
    for where, text in (("README", readme), ("CHANGELOG", changelog)):
        assert not named_commands(text) & walled, f"{where} Known limits name walled commands"
