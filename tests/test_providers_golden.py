# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

# ruff: noqa: E501  (the goldens are the output as printed; some of its lines are long)

"""Literal goldens: what hk v0.64.0 did at every site where a kind of agent other than Claude is told apart from Claude.

The providers work (v0.65.0) puts an adapter behind these sites: the start command of an agent, the model checks of
the config, what a restart pins, the handoff plan's refusal, the compact walk, the doctor's candidate gaps, the window
title, placement, the views and the usage rows. For an install with no configured non-Claude provider every one of
them must keep giving exactly what 0.64.0 gave. A test that compares the code with itself cannot break that promise;
these tests compare it with what the old release actually did, as literals, and they pass unchanged in a v0.64.0 tree
(the capture below ran there). Two of them pin a text the work changes on purpose (the model error of a Codex project
and the handoff refusal of a non-Claude agent, with the doctor's gap text): they pass in the old tree, and the task
that changes the text changes its golden.

The existing goldens (`tests/test_pools_golden.py`, `tests/test_migrate_golden.py`, `tests/test_placement_golden.py`)
cover the Claude path of these commands; this file adds the non-Claude and model paths.

How the goldens were captured (2026-11-29): `git archive v0.64.0` unpacked in a scratch folder (the release the work is
rolled back to; never the installed one); this file, `tests/fakes/golden_tools.py` and `tests/fakes/compact_env.py`
copied into its `tests/`; `python3 -m pytest tests/test_providers_golden.py` run there with `HOME` and the four `XDG_*`
variables set to a tmp dir (the `home` fixture does that), `HERDR_BIN_PATH` set to `tests/fake_herdr.py` (the stub), and
a pytest plugin that replaced `golden_tools.same` by a recorder, so the actual value of every scenario was written out
and pasted into GOLDENS. The tmp dir became `<HOME>`, a stamp `<STAMP>`, a clock time `<TIME>`, an id `<ID>`.

The goldens do not depend on the length of a path: an agent's first prompt is typed inline in the capture and in the
test (the `inline_prompts` fixture sets `reconcile.TYPED_LINE_MAX` out of reach), every path in an output goes through
`normalise`, and no golden holds a width computed from a path; the first test runs one scenario in two tmp dirs of very
different lengths to show it."""
import contextlib
import json
import os
import re
import socket
import time
from pathlib import Path

import pytest

from fakes import golden_tools
from fakes.compact_env import T0, env  # noqa: F401  (the fixture)
from fakes.golden_tools import inline_prompts, normalise, same  # noqa: F401  (the fixture)
from herdr_kit import activate, cli, compact, config, doctor, handoff, herdr, hooks, placement, reconcile, restart, switch, usage

ROOT = Path(__file__).resolve().parents[1]
NOW = 1_800_000_000

pytestmark = pytest.mark.usefixtures("inline_prompts")

# GOLDEN-BEGIN
GOLDENS = {'compact:rule:1000000': {'hard': 800000,
                          'row': {'action': 'none',
                                  'agent': 'reviewer',
                                  'ctx': 130000,
                                  'ctx_source': None,
                                  'dry_run': False,
                                  'pane': 'w1:p1',
                                  'phase': '-',
                                  'reason': '',
                                  'session': 's1',
                                  'status': 'idle'},
                          'soft': 600000,
                          'window': 1000000},
 'compact:rule:200000': {'hard': 160000,
                         'row': {'action': 'none',
                                 'agent': 'reviewer',
                                 'ctx': 130000,
                                 'ctx_source': None,
                                 'dry_run': False,
                                 'pane': 'w1:p1',
                                 'phase': 'soft',
                                 'reason': 'idle 0 s < 60 s',
                                 'session': 's1',
                                 'status': 'idle'},
                         'soft': 120000,
                         'window': 200000},
 'compact:walk': [{'action': 'none',
                   'agent': 'reviewer',
                   'ctx': 100000,
                   'ctx_source': None,
                   'dry_run': False,
                   'pane': 'w1:p1',
                   'phase': '-',
                   'reason': '',
                   'session': 's1',
                   'status': 'idle'}],
 # changes in Task 6 (0.64.0: 'runs codex, and hk handoff moves Claude agents')
 'doctor:gaps': {'gaps': [['s1', 's2', 'web', 'not allowed in s2 (its sessions list)'],
                          ['s1', 's2', 'cx', 'runs codex: pinned (stops with its session)'],
                          ['s2', 's1', 'cx', 'runs codex: pinned (stops with its session)']],
                 'text': 's2 cannot take project web (not allowed in s2 (its sessions list)) if s1 reaches its '
                         'limit; s2 cannot take project cx (runs codex: pinned (stops with its session)) if s1 '
                         'reaches its limit; s1 cannot take project cx (runs codex: pinned (stops with its '
                         'session)) if s2 reaches its limit'},
 'handoff:plan:claude': {'conditions': {},
                         'from': 's1',
                         'layout': None,
                         'left': [],
                         'move': [{'agent': 'dev',
                                   'caller': False,
                                   'cdir': '<HOME>/.claude-one',
                                   'cwd': '<HOME>/api',
                                   'pane': 'w1:p1',
                                   'project': 'api',
                                   'sid': 'sid-dev',
                                   'status': 'idle'}],
                         'notes': [],
                         'refusals': [],
                         'refused': {},
                         'to': 's2'},
 # changes in Task 6. 0.64.0: the Codex agent `cx` was a `move` row too, with refusals
 # ['s1/cx: a codex agent: hk handoff moves Claude agents'] and refused {'cx': ['a codex agent: hk handoff moves Claude agents']}
 'handoff:plan:codex': {'conditions': {},
                        'from': 's1',
                        'layout': None,
                        'left': [{'agent': 'cx',
                                  'pane': 'w2:p1',
                                  'pinned': 'pinned: codex has no state-file move',
                                  'status': 'idle'}],
                        'move': [{'agent': 'dev',
                                  'caller': False,
                                  'cdir': '<HOME>/.claude-one',
                                  'cwd': '<HOME>/api',
                                  'pane': 'w1:p1',
                                  'project': 'api',
                                  'sid': 'sid-dev',
                                  'status': 'idle'}],
                        'notes': [],
                        'pinned': {'cx': ['pinned: codex has no state-file move']},
                        'refusals': [],
                        'refused': {},
                        'to': 's2'},
 'handoff:plan:codex-left-behind': {'conditions': {},
                                    'from': 's1',
                                    'layout': None,
                                    'left': [{'agent': 'cx', 'pane': 'w2:p1', 'status': 'idle'}],
                                    'move': [{'agent': 'dev',
                                              'caller': False,
                                              'cdir': '<HOME>/.claude-one',
                                              'cwd': '<HOME>/api',
                                              'pane': 'w1:p1',
                                              'project': 'api',
                                              'sid': 'sid-dev',
                                              'status': 'idle'}],
                                    'notes': [],
                                    'refusals': [],
                                    'refused': {},
                                    'to': 's2'},
 'model-error:conflict': {'effort': ["project 'api': effort is set and agent_args has --effort; use one of them"],
                          'model': ["project 'api': model is set and agent_args has --model; use one of them"]},
 'placement:codex': {'api': {'estimates': {'one': 33, 'two': 70},
                             'history': {'one': None, 'two': 1799999991.0},
                             'note': '',
                             'pool': 'default',
                             'profile': 'two',
                             'rule': 'history',
                             'session': 's2',
                             'snaps': ['one', 'two']},
                     'cx': {'estimates': {'one': None, 'two': None},
                            'history': {},
                            'note': '',
                            'pool': 'default',
                            'profile': 'one',
                            'rule': 'default',
                            'session': 's1',
                            'snaps': []}},
 'profile:show': {'json': '{\n'
                          '  "name": "work-a",\n'
                          '  "pool": "default",\n'
                          '  "config_dir": "<HOME>/.claude-one",\n'
                          '  "sessions": [\n'
                          '    "s1"\n'
                          '  ],\n'
                          '  "implicit": false,\n'
                          '  "env_keys": [\n'
                          '    "ANTHROPIC_NOTE",\n'
                          '    "CLAUDE_CONFIG_DIR"\n'
                          '  ]\n'
                          '}\n',
                  'text': 'profile    work-a\n'
                          'pool       default\n'
                          'config dir <HOME>/.claude-one\n'
                          'sessions   s1\n'
                          'env keys   ANTHROPIC_NOTE, CLAUDE_CONFIG_DIR\n'},
 'restart:configured_args': {'claude': ['--permission-mode=plan', '--model', 'opus', '--effort', 'high'],
                             'claude-model-only': ['--model', 'opus', '--effort', 'high'],
                             'codex': [],
                             'unknown': []},
 'restart:start': [['s1',
                    ['agent',
                     'start',
                     'dev',
                     '--kind',
                     'claude',
                     '--pane',
                     'w1:p1',
                     '--timeout',
                     '90000',
                     '--',
                     '--model',
                     'opus',
                     '-n',
                     'Dev']]],
 'start:claude:agent-args': [['s1',
                              ['agent',
                               'start',
                               'dev',
                               '--kind',
                               'claude',
                               '--pane',
                               'w1:p1',
                               '--timeout',
                               '90000',
                               '--',
                               '--permission-mode=plan',
                               '--add-dir',
                               '../shared',
                               '-n',
                               'Dev']],
                             ['s1',
                              ['agent',
                               'start',
                               'rev',
                               '--kind',
                               'claude',
                               '--pane',
                               'w1:p2',
                               '--timeout',
                               '90000',
                               '--',
                               '--permission-mode=plan',
                               '--add-dir',
                               '../shared',
                               '-n',
                               'Rev']]],
 'start:claude:model-effort': [['s1',
                                ['agent',
                                 'start',
                                 'dev',
                                 '--kind',
                                 'claude',
                                 '--pane',
                                 'w1:p1',
                                 '--timeout',
                                 '90000',
                                 '--',
                                 '--model',
                                 'opus',
                                 '--effort',
                                 'high',
                                 '-n',
                                 'Dev']],
                               ['s1',
                                ['agent',
                                 'start',
                                 'rev',
                                 '--kind',
                                 'claude',
                                 '--pane',
                                 'w1:p2',
                                 '--timeout',
                                 '90000',
                                 '--',
                                 '--model',
                                 'opus',
                                 '--effort',
                                 'high',
                                 '-n',
                                 'Rev']]],
 'start:claude:per-agent-models': [['s1',
                                    ['agent',
                                     'start',
                                     'dev',
                                     '--kind',
                                     'claude',
                                     '--pane',
                                     'w1:p1',
                                     '--timeout',
                                     '90000',
                                     '--',
                                     '--model',
                                     'sonnet',
                                     '-n',
                                     'Dev']],
                                   ['s1',
                                    ['agent',
                                     'start',
                                     'rev',
                                     '--kind',
                                     'claude',
                                     '--pane',
                                     'w1:p2',
                                     '--timeout',
                                     '90000',
                                     '--',
                                     '--model',
                                     'opus',
                                     '--effort',
                                     'low',
                                     '-n',
                                     'Rev']]],
 'start:claude:plain': [['s1',
                         ['agent',
                          'start',
                          'dev',
                          '--kind',
                          'claude',
                          '--pane',
                          'w1:p1',
                          '--timeout',
                          '90000',
                          '--',
                          '-n',
                          'Dev']],
                        ['s1',
                         ['agent',
                          'start',
                          'rev',
                          '--kind',
                          'claude',
                          '--pane',
                          'w1:p2',
                          '--timeout',
                          '90000',
                          '--',
                          '-n',
                          'Rev']]],
 'start:claude:start-prompt': [['s1',
                                ['agent',
                                 'start',
                                 'dev',
                                 '--kind',
                                 'claude',
                                 '--pane',
                                 'w1:p1',
                                 '--timeout',
                                 '90000',
                                 '--',
                                 '--model',
                                 'opus',
                                 '-n',
                                 'Dev',
                                 '<PROMPT>']],
                               ['s1',
                                ['agent',
                                 'start',
                                 'rev',
                                 '--kind',
                                 'claude',
                                 '--pane',
                                 'w1:p2',
                                 '--timeout',
                                 '90000',
                                 '--',
                                 '--model',
                                 'opus',
                                 '-n',
                                 'Rev',
                                 '<PROMPT>']]],
 'start:codex:defaults-model-is-dropped': [['s1',
                                            ['agent',
                                             'start',
                                             'cx',
                                             '--kind',
                                             'codex',
                                             '--pane',
                                             'w1:p1',
                                             '--timeout',
                                             '90000',
                                             '--',
                                             '--sandbox',
                                             'read-only']]],
 'start:codex:plain': [['s1',
                        ['agent',
                         'start',
                         'cx',
                         '--kind',
                         'codex',
                         '--pane',
                         'w1:p1',
                         '--timeout',
                         '90000',
                         '--',
                         '--sandbox',
                         'read-only']]],
 'title:claude': {'stdout': 's1 (dev@example.test): api -> {"ok":true}\n',
                  'wire': [['connect', '<HOME>/sessions/s1/herdr.sock'],
                           ['send',
                            {'id': 'herdr-kit-title',
                             'method': 'client.window_title.set',
                             'params': {'title': 's1 (dev@example.test): api'}}]]},
 'title:codex': {'stdout': 's1: api -> {"ok":true}\n',
                 'wire': [['connect', '<HOME>/sessions/s1/herdr.sock'],
                          ['send',
                           {'id': 'herdr-kit-title',
                            'method': 'client.window_title.set',
                            'params': {'title': 's1: api'}}]]},
 'usage:rows': [{'at': 1799999995,
                 'five_hour_pct': 12,
                 'profile': 'claude-one',
                 'sessions': ['s1'],
                 'seven_day_pct': 33,
                 'seven_day_resets_at': '1800086400',
                 'state': 'fresh'},
                {'at': None,
                 'five_hour_pct': None,
                 'profile': 'claude-two',
                 'sessions': ['s2'],
                 'seven_day_pct': None,
                 'seven_day_resets_at': None,
                 'state': 'none'}],
 'views:codex': {'context': {'code': 0,
                             'err': '',
                             'out': 'SESSION  AGENT  PROJECT  STATE  CONTEXT  CACHE  EXPIRES  ASK NOW\n'
                                    's1       dev    api      idle         —  —            —        —  no record\n'
                                    's1       cx     cx       idle         —  —            —        —  no record\n'
                                    '\n'
                                    '2 agent(s); asking all now ≈ $0.00\n'
                                    '<HOME>/.local/state/herdr-kit/context does not exist: no context records yet; '
                                    'have a records writer (docs/context-records.md in the herdr-kit folder; for '
                                    'example context-steward-plugin in Claude Code) write into [context] state_dir, '
                                    'then restart the agents\n'},
                 'models': {'code': 0, 'err': '', 'out': 's1/dev                    want opus -  has opus -\n'},
                 'status': {'code': 0,
                            'err': '',
                            'out': 's1            2 agent(s)   · idle 2\n'
                                   's2           (stopped — start: hk open s2)\n'}}}
# GOLDEN-END
golden_tools.GOLDENS = GOLDENS


# --- the site: one tmp dir that holds HOME, the config and the stub's Herdr ----------------------------------------

class Site:
    """HOME, the four XDG dirs and the stub of Herdr pointed at one dir, which may be any. The `home` fixture does the
    rest (no real `herdr`, no real `ps`, no HERDR_* variable)."""

    def __init__(self, home, monkeypatch):
        self.home = home
        home.mkdir(parents=True, exist_ok=True)
        for k, v in {"HOME": home, "XDG_CONFIG_HOME": home / ".config", "XDG_CACHE_HOME": home / ".cache",
                     "XDG_STATE_HOME": home / ".local" / "state", "XDG_DATA_HOME": home / ".local" / "share",
                     "HERDR_BIN_PATH": ROOT / "tests" / "fake_herdr.py", "FAKE_HERDR_STATE": home / "herdr-state.json",
                     "FAKE_HERDR_LOG": home / "herdr-calls.log"}.items():
            monkeypatch.setenv(k, str(v))
        (home / "herdr-state.json").write_text(json.dumps({"sessions": {}}))
        (home / "herdr-calls.log").write_text("")

    def write_config(self, text):
        p = self.home / ".config" / "herdr-kit" / "config.toml"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def folders(self, *names):
        for n in names:
            (self.home / n).mkdir(exist_ok=True)

    def herdr(self, data):
        (self.home / "herdr-state.json").write_text(json.dumps(data))

    def calls(self):
        return [[c["session"], c["args"]] for c in map(json.loads, (self.home / "herdr-calls.log").read_text().splitlines())]

    def n(self, value):
        return normalise(value, self.home)


@pytest.fixture
def site(home, monkeypatch):
    return Site(home, monkeypatch)


# Two sessions of two profiles, a Claude project `api` (agents Dev and Rev), another `web` that only s1 may run, and a
# Codex project `cx`; every table is open to additions.
CONFIG = '''
{top}
[[session]]
name = "s1"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude-one" }}
projects = ["*"]
[[session]]
name = "s2"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude-two" }}
projects = ["*"]
[[project]]
name = "api"
path = "{home}/api"
agents = ["Dev", "Rev"]
{api}
[[project]]
name = "web"
path = "{home}/web"
sessions = ["s1"]
{web}
[[project]]
name = "cx"
path = "{home}/cx"
agent = "codex"
{cx}
'''


def load(site, top="", api="", web="", cx=""):
    site.folders("api", "web", "cx", ".claude-one", ".claude-two")
    site.write_config(CONFIG.format(home=site.home, top=top, api=api, web=web, cx=cx))
    return config.load()


def start_calls(site, cfg, project, prompt=None):
    """The stub's call log of starting every agent of `project` in s1, each in its own pane."""
    site.herdr({"sessions": {"s1": {"running": True, "workspaces": [], "agents": []}}})
    proj = cfg.project(project)
    for i, (name, display) in enumerate(config.pane_agents(proj, len(proj.agents)), 1):
        reconcile.start_agent("s1", proj, f"w1:p{i}", name, display, cfg=cfg, prompt=prompt)
    return site.n(site.calls())


PROMPT = ("w" * 99 + " ") * 12            # 1200 bytes, one line once the trailing blank goes

CLAUDE_START = {
    "plain": {},
    "model-effort": {"top": '[defaults]\nmodel = "opus"\neffort = "high"'},
    "agent-args": {"api": 'agent_args = ["--permission-mode=plan", "--add-dir", "../shared"]'},
    "per-agent-models": {"top": '[defaults]\nmodel = "opus"',
                         "api": 'models = { Dev = { model = "sonnet" }, Rev = { effort = "low" } }'},
    "start-prompt": {"top": '[defaults]\nmodel = "opus"'},
}


def claude_start(site, variant, short=True):
    """The scenario of `test_start_argv_of_a_claude_agent_is_what_0_64_0_gave`, also run in two tmp dirs of different
    length. With `short`, the 1199-byte prompt (when it came inline, whole) is shown as `<PROMPT>` in the golden."""
    cfg = load(site, **CLAUDE_START[variant])
    calls = start_calls(site, cfg, "api", PROMPT if variant == "start-prompt" else None)
    inline = " ".join(PROMPT.split())
    return [[s, ["<PROMPT>" if short and a == inline else a for a in args]] for s, args in calls]


# --- Step 1: the goldens do not depend on the length of the tmp dir -------------------------------------------------

def test_the_goldens_do_not_depend_on_the_length_of_the_tmp_dir(tmp_path, home, monkeypatch):
    short = claude_start(Site(tmp_path / "a", monkeypatch), "start-prompt", short=False)
    long = claude_start(Site(tmp_path / ("b" * 70), monkeypatch), "start-prompt", short=False)
    assert len(str(tmp_path / ("b" * 70))) - len(str(tmp_path / "a")) == 69        # the two dirs do differ in length
    assert short == long
    for got in (short, long):
        last = [args[-1] for session, args in got if args[:2] == ["agent", "start"]]
        assert last and all(a == " ".join(PROMPT.split()) for a in last)       # inline, never a file pointer
        assert len(PROMPT.encode()) == 1200


# --- reconcile.agent_command, start_agent ---------------------------------------------------------------------------

@pytest.mark.parametrize("variant", list(CLAUDE_START))
def test_start_argv_of_a_claude_agent_is_what_0_64_0_gave(site, variant):
    same(f"start:claude:{variant}", claude_start(site, variant))


CODEX_START = {
    "plain": {"cx": 'agent_args = ["--sandbox", "read-only"]'},
    "defaults-model-is-dropped": {"top": '[defaults]\nmodel = "opus"\neffort = "high"',
                                  "cx": 'agent_args = ["--sandbox", "read-only"]'},
}


@pytest.mark.parametrize("variant", list(CODEX_START))
def test_start_argv_of_a_codex_agent_is_what_0_64_0_gave(site, variant):
    cfg = load(site, **CODEX_START[variant])
    same(f"start:codex:{variant}", start_calls(site, cfg, "cx"))


# --- config._model_problem, _resolve_models -------------------------------------------------------------------------

def errors_of(site, **kw):
    with pytest.raises(config.ConfigError) as e:
        load(site, **kw)
    return site.n(e.value.errors)


def test_a_model_on_a_codex_project_is_valid_since_0_65_0(site):
    """In 0.64.0 a Codex project's `model` was checked as a Claude name (captured 2026-11-29 in v0.64.0):
    project 'cx'.model = 'gpt-5': use opus, sonnet, haiku, fable or a full id starting with claude-
    (and the same text for `models = { cx = { model = "gpt-5" } }`; `effort = "turbo"` gave "use low, medium, high,
    xhigh, max"). Since 0.65.0 the model is the provider's own name (tests/test_providers_models.py pins the rules)."""
    cfg = load(site, cx='model = "gpt-5"')
    assert cfg.project("cx").model_default == ("gpt-5", None)
    load(site, cx='model = "opus"')                       # a Claude name is only a string here


def test_model_and_agent_args_flag_conflict_for_claude_is_the_0_64_0_error(site):
    got = {"model": errors_of(site, top='[defaults]\nmodel = "opus"', api='agent_args = ["--model", "sonnet"]'),
           "effort": errors_of(site, api='effort = "low"\nagent_args = ["--effort=high"]')}
    # 0.64.0 also pinned `codex-has-no-conflict: loads` (a model with `--model` in agent_args on a Codex project);
    # since 0.65.0 that pair is a conflict for Codex too (tests/test_providers_models.py).
    same("model-error:conflict", got)


# --- restart.configured_args, restart.start -------------------------------------------------------------------------

def test_restart_pins_only_claude_flags_in_0_64_0(site):
    cfg = load(site, top='[defaults]\nmodel = "opus"', api='agent_args = ["--permission-mode=plan", "--add-dir", "../shared"]\neffort = "high"',
               cx='agent_args = ["--sandbox=read-only"]')
    got = {"claude": restart.configured_args(cfg, "s1", "dev"), "claude-model-only": restart.configured_args(cfg, "s1", "dev", model_only=True),
           "codex": restart.configured_args(cfg, "s1", "cx"), "unknown": restart.configured_args(cfg, "s1", "nobody")}
    same("restart:configured_args", got)


def test_restart_start_command_says_kind_claude(site):
    site.herdr({"sessions": {"s1": {"running": True, "workspaces": [], "agents": []}}})
    restart.start({"agent": "dev", "pane": "w1:p1", "session": "s1"}, ["--model", "opus", "-n", "Dev"])
    same("restart:start", site.n(site.calls()))


# --- handoff.plan -----------------------------------------------------------------------------------------------------

def handoff_world(site, monkeypatch, with_codex):
    cfg = load(site)
    agents = [{"name": "dev", "agent": "claude", "pane_id": "w1:p1", "workspace_id": "w1", "agent_status": "idle",
               "agent_session": {"value": "sid-dev"}, "cwd": f"{site.home}/api"}]
    if with_codex:
        agents.append({"name": "cx", "agent": "codex", "pane_id": "w2:p1", "workspace_id": "w2", "agent_status": "idle",
                       "cwd": f"{site.home}/cx"})
    site.herdr({"sessions": {"s1": {"running": True, "workspaces": [], "agents": agents},
                             "s2": {"running": False, "workspaces": [], "agents": []}}})
    monkeypatch.setattr(handoff, "claude_procs", lambda sname, cdir: [])
    monkeypatch.setattr(switch, "handoff_running", lambda *a, **k: False)
    monkeypatch.setattr(compact, "alarm", lambda s, text: None)
    return cfg


def plan_of(site, monkeypatch, with_codex, agents=None):
    cfg = handoff_world(site, monkeypatch, with_codex)
    p = handoff.plan(cfg, cfg.session("s1"), cfg.session("s2"), agents, now=NOW, here=(None, None))
    return site.n({k: p[k] for k in sorted(p)})


def test_handoff_plan_of_a_claude_session_is_what_0_64_0_gave(site, monkeypatch):
    same("handoff:plan:claude", plan_of(site, monkeypatch, False))


def test_a_non_claude_agent_is_pinned_since_0_65_0(site, monkeypatch):
    """0.64.0: the Codex agent refused the whole handoff (`a codex agent: hk handoff moves Claude agents`); since
    0.65.0 it is a `left` row and the Claude agent moves."""
    got = plan_of(site, monkeypatch, True)
    same("handoff:plan:codex", got)
    assert [m["agent"] for m in got["move"]] == ["dev"] and got["refusals"] == []    # the Claude agent moves, nothing refuses
    only = plan_of(site, monkeypatch, True, agents=["dev"])
    same("handoff:plan:codex-left-behind", only)


def test_a_non_claude_agent_with_a_profile_dir_is_pinned_by_its_kind_since_0_65_0(site, monkeypatch):
    """A row of a Codex pane that does carry a `cdir` (no adapter gives one today): the kind alone decides. 0.64.0
    refused it (`s1/cx: a codex agent: hk handoff moves Claude agents`); since 0.65.0 it is pinned, never refused."""
    cfg = handoff_world(site, monkeypatch, True)
    monkeypatch.setattr(activate, "rows", lambda cfg_, now=None, only=None: [
        {"session": "s1", "agent": "cx", "pane": "w2:p1", "sid": "sid-cx", "cdir": f"{site.home}/.claude-one", "status": "idle"}])
    p = handoff.plan(cfg, cfg.session("s1"), cfg.session("s2"), ["cx"], now=NOW, here=(None, None))
    assert p["refusals"] == ["no agent to move from s1"] and p["refused"] == {}      # the only agent asked for stays
    assert p["pinned"] == {"cx": ["pinned: codex has no state-file move"]} and p["move"] == []


# --- compact.tick, compact.rule_for -----------------------------------------------------------------------------------

def test_the_compact_walk_lists_only_claude_agents(env):                           # noqa: F811
    cfg = env.config()
    env.agent(status="idle", ctx=100_000)
    state = env.fake.state()
    state["sessions"]["s1"]["agents"].append({"name": "coder", "agent": "codex", "pane_id": "w1:p2", "workspace_id": "w1",
                                              "agent_status": "idle", "state_change_seq": 1, "focused": False,
                                              "agent_session": {"value": "sid-2"}})
    env.fake.set(state)
    rows = compact.tick(cfg, now=T0, attached=lambda s: False, send=False)
    same("compact:walk", rows)
    assert [r["agent"] for r in rows] == ["reviewer"]                              # the Claude agent is walked, the Codex one is not


@pytest.mark.parametrize("window", [200_000, 1_000_000])
def test_rule_thresholds_of_a_claude_agent_do_not_depend_on_a_reported_window(env, window):  # noqa: F811
    cfg = env.config(window_tokens=window, soft_threshold="60%", hard_threshold="80%")
    env.agent(status="idle", ctx=130_000, window_tokens=window // 2, context_window=window // 2)    # a record that reports a window
    r = compact.rule_for(cfg.compact, "s1", "reviewer")
    row = compact.tick(cfg, now=T0, attached=lambda s: False, send=False)[0]
    same(f"compact:rule:{window}", {"window": r["window_tokens"], "soft": r["soft"], "hard": r["hard"], "row": row})


# --- doctor.pool_candidate_gaps ---------------------------------------------------------------------------------------

def test_candidate_gaps_name_a_non_claude_project_since_0_65_0(site):
    """Only the reason of a non-Claude project's gap is reworded in 0.65.0 ("runs codex: pinned (stops with its session)",
    0.64.0: "runs codex, and hk handoff moves Claude agents"), which is why this golden differs in an unpacked v0.64.0 tree."""
    cfg = load(site, top='[[profile]]\nname = "one"\nenv = { CLAUDE_CONFIG_DIR = "~/.claude-one" }\n'
                         '[[profile]]\nname = "two"\nenv = { CLAUDE_CONFIG_DIR = "~/.claude-two" }\n')
    gaps = doctor.pool_candidate_gaps(cfg)
    same("doctor:gaps", {"gaps": [list(g) for g in gaps], "text": doctor.pool_candidate_text(gaps)})
    assert any("not allowed in" in g[3] for g in gaps) and any("runs codex" in g[3] for g in gaps)     # both kinds are there


# --- hooks.window_title -----------------------------------------------------------------------------------------------

class Wire:
    """`socket.socket` of the window-title hook: records the path and what is sent, answers one line."""
    sent = []

    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def settimeout(self, t):
        pass

    def connect(self, path):
        Wire.sent.append(("connect", path))

    def sendall(self, data):
        Wire.sent.append(("send", json.loads(data.decode())))

    def makefile(self):
        return self

    def readline(self):
        return '{"ok":true}\n'


@pytest.mark.parametrize("kind", ["claude", "codex"])
def test_window_title_has_the_account_only_for_a_claude_default_agent(site, monkeypatch, capsys, kind):
    cfg = load(site, top=f'[defaults]\nagent = "{kind}"')
    assert cfg.agent == kind
    (site.home / ".claude-one" / ".claude.json").write_text(json.dumps({"oauthAccount": {"emailAddress": "dev@example.test"}}))
    site.herdr({"sessions": {"s1": {"running": True, "workspaces": [{"id": "w1", "label": "api", "tabs": [], "panes": []}],
                                    "agents": []}}})
    Wire.sent = []
    monkeypatch.setattr(socket, "socket", Wire)
    monkeypatch.setenv("HERDR_SOCKET_PATH", f"{site.home}/sessions/s1/herdr.sock")
    monkeypatch.setenv("HERDR_PLUGIN_EVENT_JSON", json.dumps({"data": {"workspace_id": "w1"}}))
    hooks.window_title()
    out = capsys.readouterr().out
    same(f"title:{kind}", site.n({"stdout": out, "wire": Wire.sent}))


# --- placement.decide -------------------------------------------------------------------------------------------------

def test_a_codex_project_is_placed_by_the_default_rule_in_0_64_0(site, monkeypatch):
    cfg = load(site, top='[[profile]]\nname = "one"\nenv = { CLAUDE_CONFIG_DIR = "~/.claude-one" }\n'
                         '[[profile]]\nname = "two"\nenv = { CLAUDE_CONFIG_DIR = "~/.claude-two" }\n')
    monkeypatch.setattr(herdr, "session_states", lambda: {"s1": True, "s2": True})
    monkeypatch.setattr(herdr, "result", lambda *a, **kw: {"agents": []})
    usage.write({"profile": "claude-one", "at": NOW - 5, "seven_day_pct": 33, "seven_day_resets_at": str(NOW + 86400)})
    usage.write({"profile": "claude-two", "at": NOW - 5, "seven_day_pct": 70, "seven_day_resets_at": str(NOW + 86400)})
    for name in ("api", "cx"):                                     # a conversation of each project in profile two
        d = site.home / ".claude-two" / "projects" / re.sub(r"[^A-Za-z0-9]", "-", str(site.home / name))
        d.mkdir(parents=True)
        (d / "c.jsonl").write_text("{}\n")
        os.utime(d / "c.jsonl", (NOW - 9, NOW - 9))
    got = {}
    for name in ("api", "cx"):
        proj = cfg.project(name)
        ctx = placement.read_world(cfg, proj, caller="human", caller_session=None, mode="act", now=NOW)
        d = placement.decide(cfg, proj, ctx)
        got[name] = site.n({"rule": d.rule, "profile": d.profile, "session": d.session, "pool": d.pool, "note": d.note,
                            "snaps": sorted(ctx.snaps), "history": {k: v for k, v in sorted(ctx.history.items())},
                            "estimates": {c["profile"]: c["estimate"] for c in d.candidates}})
    same("placement:codex", got)
    assert got["api"]["rule"] in ("history", "ranking") and got["cx"]["rule"] == "default"   # the Claude project has what the Codex one lacks


@contextlib.contextmanager
def utc_time():
    """TZ=UTC for the body; afterwards the variable is back and `time.tzset()` has run again: the C library keeps its
    zone until then, so a test after this one would see UTC in `time.tzname`."""
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv("TZ", "UTC")
        time.tzset()
        yield
    time.tzset()


@pytest.fixture
def utc():
    with utc_time():
        yield


def test_utc_time_gives_the_time_zone_back(monkeypatch):
    """The leak this guards: `tzset()` before the variable is restored left `time.tzname` at UTC for the next test of
    the process (it depends on the order and on the worker, so it showed on a CI run, not here)."""
    monkeypatch.setenv("TZ", "Europe/Warsaw")
    time.tzset()
    try:
        before = time.tzname
        assert before != ("UTC", "UTC")                        # the positive control: the zone is told apart
        with utc_time():
            assert time.tzname == ("UTC", "UTC")
        assert time.tzname == before
    finally:
        monkeypatch.undo()
        time.tzset()


# --- the views with a Codex agent present -----------------------------------------------------------------------------

def test_status_models_and_context_with_a_codex_agent_in_0_64_0(site, monkeypatch, capsys, utc):
    monkeypatch.chdir(site.home)
    load(site, top='[defaults]\nmodel = "opus"')
    # every pane shows a claude process (the stub shows none): the Claude agent has a row in `hk models`, the Codex one has none
    monkeypatch.setattr(restart, "claude_process", lambda sname, pane, check=False: {"argv": ["claude", "--model", "opus"], "pid": 11})
    site.herdr({"sessions": {"s1": {
        "running": True,
        "workspaces": [{"id": "w1", "label": "api", "tabs": [{"tab_id": "w1:t1", "label": "1"}],
                        "panes": [{"pane_id": "w1:p1", "tab_id": "w1:t1", "agent": "claude"}]},
                       {"id": "w2", "label": "cx", "tabs": [{"tab_id": "w2:t1", "label": "1"}],
                        "panes": [{"pane_id": "w2:p1", "tab_id": "w2:t1", "agent": "codex"}]}],
        "agents": [{"agent": "claude", "name": "dev", "pane_id": "w1:p1", "agent_status": "idle", "workspace_id": "w1"},
                   {"agent": "codex", "name": "cx", "pane_id": "w2:p1", "agent_status": "idle", "workspace_id": "w2"}]},
        "s2": {"running": False, "workspaces": [], "agents": []}}})
    got = {}
    for cmd in ("status", "models", "context"):
        try:
            code = cli.main([cmd])
        except SystemExit as e:
            code = e.code
        cap = capsys.readouterr()
        got[cmd] = site.n({"code": code or 0, "out": cap.out, "err": cap.err})
    same("views:codex", got)
    assert "2 agent(s)" in got["status"]["out"] and "dev" in got["models"]["out"] and "cx" not in got["models"]["out"]


# --- usage.rows -------------------------------------------------------------------------------------------------------

def test_usage_rows_have_exactly_the_0_64_0_keys(site):
    cfg = load(site)
    usage.write({"profile": "claude-one", "at": NOW - 5, "seven_day_pct": 33, "seven_day_resets_at": str(NOW + 86400),
                 "five_hour_pct": 12, "five_hour_resets_at": str(NOW + 3600)})
    rows = usage.rows(cfg, NOW)
    same("usage:rows", site.n(rows))
    assert all("provider" not in r for r in rows) and {r["state"] for r in rows} == {"fresh", "none"}


# --- cli.cmd_profile ---------------------------------------------------------------------------------------------------

def test_profile_show_of_a_claude_profile_is_what_0_64_0_printed(site, capsys):
    site.folders(".claude-one", ".claude-two")
    site.write_config(f'''
[[profile]]
name = "work-a"
env = {{ CLAUDE_CONFIG_DIR = "{site.home}/.claude-one", ANTHROPIC_NOTE = "sentinel-value-not-printed" }}
[[session]]
name = "s1"
profile = "work-a"
''')
    got = {}
    for key, argv in (("text", ["profile", "show", "work-a"]), ("json", ["profile", "show", "work-a", "--json"])):
        assert cli.main(argv) in (None, 0)
        got[key] = site.n(capsys.readouterr().out)
    same("profile:show", got)
    assert "sentinel-value-not-printed" not in json.dumps(got) and "ANTHROPIC_NOTE" in got["text"]
