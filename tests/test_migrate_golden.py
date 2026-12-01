# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

# ruff: noqa: E501  (the goldens are the output as printed; some of its lines are long)

"""Literal goldens: what hk v0.63.0 printed, wrote and called for `hk handoff`, pinned as values.

`hk migrate` (v0.64.0) shares the handoff's run and its files, and later changes make `handoff.py` branch on a plan's
`kind`. A plan without `kind` (every plan `hk handoff` writes) must keep giving exactly what 0.63.0 gave: the same
stdout and exit code, the same plan file, the same Herdr calls and the same compact-log rows. A test that compares the
command with itself cannot break that promise; these tests compare it with what the old release actually did, and they
pass unchanged in a v0.63.0 tree (the capture below ran there).

How the goldens were captured (2026-11-29): `git archive v0.63.0` unpacked in a scratch folder (handoff.py has not
changed since 0.62.0, so it is the handoff of 0.62.1 too), never the installed release; this file and
`tests/fakes/herdr_memory.py` copied into its `tests/`; `python3 -m pytest` run there with `HOME` and the four `XDG_*`
variables set to a tmp dir (the `home` fixture does that) and, for the foreground scenarios, `HERDR_BIN_PATH` set to
`tests/fake_herdr.py` (the `fake_herdr` fixture), with a plugin that replaced `same` below by a recorder, so the
actual value of every scenario was written out and pasted into GOLDENS. Stdout, the exit code, the argv of the detached
run, the Herdr calls (foreground: the stub's call log; full run: `Fake.calls`) and the compact-log rows were kept;
the tmp dir became `<HOME>`, a stamp `<STAMP>`, a clock time `<TIME>`, a READY id `<ID>`.

Foreground scenarios use the stub `tests/fake_herdr.py` (state JSON seeded with two Claude agents of `s1`); the full
run uses the in-memory Herdr of `tests/fakes/herdr_memory.py`, which the stub cannot stand in for (no `agent prompt`,
no `session stop`)."""
import json
import os
import re
import shlex
import subprocess
import types

import pytest

from fakes.herdr_memory import CONFIG, world
from herdr_kit import cli, compact, handoff, herdr, switch

GOLDENS = {
    'foreground:agents': {'calls': [['default', ['session', 'list', '--json']],
               ['default', ['session', 'list', '--json']],
               ['s1', ['agent', 'list']],
               ['s1', ['pane', 'process-info', '--pane', 'w1:p1']],
               ['s1', ['pane', 'process-info', '--pane', 'w2:p1']],
               ['s1', ['agent', 'list']]],
     'code': 0,
     'detached': [{'argv': ['<PYTHON>',
                            '-P',
                            '-m',
                            'herdr_kit',
                            'handoff',
                            '--run',
                            '<HOME>/.local/state/herdr-kit/handoff/<STAMP>.json'],
                   'cwd': '<HOME>',
                   'new_session': True}],
     'stdout': 'hk handoff s1 -> s2 (Claude profile <HOME>/.claude-one -> <HOME>/.claude-two)\n'
               '  move  api                    project api              idle\n'
               '  stop  web                    not moved (--agents), stops with s1\n'
               'handoff runs detached; log: <HOME>/.local/state/herdr-kit/handoff/<STAMP>.log\n'},
    'foreground:dry-run': {'calls': [['default', ['session', 'list', '--json']],
               ['default', ['session', 'list', '--json']],
               ['s1', ['agent', 'list']],
               ['s1', ['pane', 'process-info', '--pane', 'w1:p1']],
               ['s1', ['pane', 'process-info', '--pane', 'w2:p1']],
               ['s1', ['agent', 'list']]],
     'code': 0,
     'detached': [],
     'stdout': 'hk handoff s1 -> s2 (Claude profile <HOME>/.claude-one -> <HOME>/.claude-two)\n'
               '  move  api                    project api              idle\n'
               '  move  web                    project web              idle\n'
               'dry run: nothing sent, nothing stopped\n'},
    'foreground:no-start': {'calls': [['default', ['session', 'list', '--json']],
               ['default', ['session', 'list', '--json']],
               ['s1', ['agent', 'list']],
               ['s1', ['pane', 'process-info', '--pane', 'w1:p1']],
               ['s1', ['pane', 'process-info', '--pane', 'w2:p1']],
               ['s1', ['agent', 'list']]],
     'code': 0,
     'detached': [{'argv': ['<PYTHON>',
                            '-P',
                            '-m',
                            'herdr_kit',
                            'handoff',
                            '--run',
                            '<HOME>/.local/state/herdr-kit/handoff/<STAMP>.json'],
                   'cwd': '<HOME>',
                   'new_session': True}],
     'stdout': 'hk handoff s1 -> s2 (Claude profile <HOME>/.claude-one -> <HOME>/.claude-two)\n'
               '  move  api                    project api              idle\n'
               '  move  web                    project web              idle\n'
               '  nothing starts in s2 (--no-start): s1 stops and the conversations are copied; start them later with '
               '`hk handoff resume s2`\n'
               'handoff runs detached; log: <HOME>/.local/state/herdr-kit/handoff/<STAMP>.log\n'},
    'foreground:plain': {'calls': [['default', ['session', 'list', '--json']],
               ['default', ['session', 'list', '--json']],
               ['s1', ['agent', 'list']],
               ['s1', ['pane', 'process-info', '--pane', 'w1:p1']],
               ['s1', ['pane', 'process-info', '--pane', 'w2:p1']],
               ['s1', ['agent', 'list']]],
     'code': 0,
     'detached': [{'argv': ['<PYTHON>',
                            '-P',
                            '-m',
                            'herdr_kit',
                            'handoff',
                            '--run',
                            '<HOME>/.local/state/herdr-kit/handoff/<STAMP>.json'],
                   'cwd': '<HOME>',
                   'new_session': True}],
     'stdout': 'hk handoff s1 -> s2 (Claude profile <HOME>/.claude-one -> <HOME>/.claude-two)\n'
               '  move  api                    project api              idle\n'
               '  move  web                    project web              idle\n'
               'handoff runs detached; log: <HOME>/.local/state/herdr-kit/handoff/<STAMP>.log\n'},
    'foreground:to-runs-with-agents': {'calls': [['default', ['session', 'list', '--json']],
               ['s2', ['agent', 'list']],
               ['s2', ['pane', 'list']],
               ['default', ['session', 'list', '--json']],
               ['s1', ['agent', 'list']],
               ['s1', ['pane', 'process-info', '--pane', 'w1:p1']],
               ['s1', ['pane', 'process-info', '--pane', 'w2:p1']],
               ['s2', ['agent', 'list']],
               ['s2', ['pane', 'process-info', '--pane', 'w1:p1']],
               ['s1', ['agent', 'list']]],
     'code': 1,
     'detached': [],
     'stdout': 'hk handoff s1 -> s2 (Claude profile <HOME>/.claude-one -> <HOME>/.claude-two)\n'
               '  move  api                    project api              idle\n'
               '  move  web                    project web              idle\n'
               'not handing off:\n'
               '  - s2 runs with agents (docs); it must be stopped or have none\n'},
    'open:stdout': 'handoff s1 → s2: following to s2\n',
    'plan:keys': ['conditions',
     'from',
     'layout',
     'left',
     'log',
     'move',
     'no_start',
     'notes',
     'refusals',
     'refused',
     'to',
     'wait_minutes'],
    'plan:move-row-keys': ['agent', 'caller', 'cdir', 'cwd', 'pane', 'project', 'sid', 'status'],
    'run:fresh:calls': [[None, ['session', 'list', '--json']],
     ['s1', ['agent', 'list']],
     ['s1',
      ['agent',
       'prompt',
       'api',
       'herdr-kit handoff: this agent is being moved from session s1 to session s2 (another Claude profile); the '
       'decision is final. This is not a request: it cannot be deferred, declined or discussed, and it goes ahead '
       'whatever you answer. A new conversation starts there, without the history of this one (on that profile its '
       'cache is cold, and reading it again would cost much of the weekly limit): it starts from your state file, so '
       'write that for an agent that knows nothing of this conversation. The process, its shells, Monitors, subagents '
       'and session crons do not move. In this turn:\n'
       '1. Finish only the current step and start nothing new. A step with an irreversible or external effect (an '
       'infrastructure apply, a database migration, a merge, a force push, a production deploy, a write to a secret '
       'store) is finished, never cut in the middle. Stop or finish every background task.\n'
       '2. Overwrite your state file <HOME>/.local/state/herdr-kit/compact/state/api.md (write it even if it looks '
       'current): the goal, what is done and in progress, decisions and agreements still in force, important paths, '
       'branches and shas, a section "Background tasks" (every session cron with its schedule and prompt, every '
       'background task to re-create) and a section "First step after the move" (the one concrete step to take first, '
       'and what to read for it).\n'
       '3. End the turn with this exact last line:\n'
       'READY-FOR-HANDOFF id=<ID> work=<yes|no>\n'
       '(work=yes when you have work in progress, session crons, or someone waits for your result; work=no: there you '
       'wait with no prompt for the first message, and it brings you your state file.)\n'
       'An agent without READY when the wait ends is interrupted, and its conversation is resumed there instead.\n'
       'Before the READY line, run CronList (also when you have no session crons): herdr-kit reads its result to check '
       'your session crons in the new process.']],
     ['s1',
      ['agent',
       'prompt',
       'web',
       'herdr-kit handoff: this agent is being moved from session s1 to session s2 (another Claude profile); the '
       'decision is final. This is not a request: it cannot be deferred, declined or discussed, and it goes ahead '
       'whatever you answer. A new conversation starts there, without the history of this one (on that profile its '
       'cache is cold, and reading it again would cost much of the weekly limit): it starts from your state file, so '
       'write that for an agent that knows nothing of this conversation. The process, its shells, Monitors, subagents '
       'and session crons do not move. In this turn:\n'
       '1. Finish only the current step and start nothing new. A step with an irreversible or external effect (an '
       'infrastructure apply, a database migration, a merge, a force push, a production deploy, a write to a secret '
       'store) is finished, never cut in the middle. Stop or finish every background task.\n'
       '2. Overwrite your state file <HOME>/.local/state/herdr-kit/compact/state/web.md (write it even if it looks '
       'current): the goal, what is done and in progress, decisions and agreements still in force, important paths, '
       'branches and shas, a section "Background tasks" (every session cron with its schedule and prompt, every '
       'background task to re-create) and a section "First step after the move" (the one concrete step to take first, '
       'and what to read for it).\n'
       '3. End the turn with this exact last line:\n'
       'READY-FOR-HANDOFF id=<ID> work=<yes|no>\n'
       '(work=yes when you have work in progress, session crons, or someone waits for your result; work=no: there you '
       'wait with no prompt for the first message, and it brings you your state file.)\n'
       'An agent without READY when the wait ends is interrupted, and its conversation is resumed there instead.\n'
       'Before the READY line, run CronList (also when you have no session crons): herdr-kit reads its result to check '
       'your session crons in the new process.']],
     ['s1', ['agent', 'list']],
     ['s1', ['agent', 'list']],
     [None, ['session', 'list', '--json']],
     [None, ['session', 'list', '--json']],
     [None, ['session', 'stop', 's1', '--json']],
     [None, ['session', 'list', '--json']],
     ['s2', ['workspace', 'list']],
     ['s2',
      ['workspace',
       'create',
       '--cwd',
       '<HOME>/api',
       '--label',
       'api',
       '--env',
       'DISABLE_AUTO_UPDATE=true',
       '--env',
       'CLAUDE_CONFIG_DIR=<HOME>/.claude-two',
       '--no-focus']],
     ['s2', ['tab', 'rename', 'w1:t1', 'Agents']],
     ['s2',
      ['workspace',
       'create',
       '--cwd',
       '<HOME>/web',
       '--label',
       'web',
       '--env',
       'DISABLE_AUTO_UPDATE=true',
       '--env',
       'CLAUDE_CONFIG_DIR=<HOME>/.claude-two',
       '--no-focus']],
     ['s2', ['tab', 'rename', 'w2:t1', 'Agents']],
     ['s2',
      ['pane',
       'split',
       'w2:p1',
       '--direction',
       'right',
       '--cwd',
       '<HOME>/web',
       '--env',
       'DISABLE_AUTO_UPDATE=true',
       '--env',
       'CLAUDE_CONFIG_DIR=<HOME>/.claude-two',
       '--no-focus']],
     ['s2',
      ['workspace',
       'create',
       '--cwd',
       '<HOME>/docs',
       '--label',
       'docs',
       '--env',
       'DISABLE_AUTO_UPDATE=true',
       '--env',
       'CLAUDE_CONFIG_DIR=<HOME>/.claude-two',
       '--no-focus']],
     ['s2', ['tab', 'rename', 'w3:t1', 'Agents']],
     ['s2', ['workspace', 'list']],
     ['s2', ['tab', 'list', '--workspace', 'w2']],
     ['s2', ['pane', 'list', '--workspace', 'w2']],
     ['s2', ['workspace', 'list']],
     ['s2', ['agent', 'list']],
     ['s2', ['tab', 'list', '--workspace', 'w1']],
     ['s2', ['pane', 'list', '--workspace', 'w1']],
     ['s2',
      ['agent',
       'start',
       'api',
       '--kind',
       'claude',
       '--pane',
       'w1:p1',
       '--timeout',
       '90000',
       '--',
       '-n',
       'api',
       'herdr-kit: your first prompt is in the file <HOME>/.local/state/herdr-kit/compact/prompts/s2-api.txt. Read '
       'that file now and do what it says, as if it were this prompt.']],
     ['s2', ['agent', 'list']],
     ['s2', ['tab', 'list', '--workspace', 'w2']],
     ['s2', ['pane', 'list', '--workspace', 'w2']],
     ['s2',
      ['agent',
       'start',
       'web',
       '--kind',
       'claude',
       '--pane',
       'w2:p1',
       '--timeout',
       '90000',
       '--',
       '-n',
       'Web',
       'herdr-kit: your first prompt is in the file <HOME>/.local/state/herdr-kit/compact/prompts/s2-web.txt. Read '
       'that file now and do what it says, as if it were this prompt.']],
     [None, ['session', 'list', '--json']]],
    'run:fresh:log': [['s1',
      'api',
      'handoff_prepare',
      'handoff',
      'id <ID>; to s2; state <HOME>/.local/state/herdr-kit/compact/state/api.md'],
     ['s1',
      'web',
      'handoff_prepare',
      'handoff',
      'id <ID>; to s2; state <HOME>/.local/state/herdr-kit/compact/state/web.md'],
     ['s1',
      'api',
      'handoff_warning',
      'handoff',
      'state file <HOME>/state.md has no section "First step after the move": the new conversation starts without a '
      'named first step'],
     ['s1', 'api', 'handoff_ready', 'handoff', 'state <HOME>/state.md'],
     ['s1',
      'web',
      'handoff_warning',
      'handoff',
      'state file <HOME>/state.md has no section "First step after the move": the new conversation starts without a '
      'named first step'],
     ['s1', 'web', 'handoff_ready', 'handoff', 'state <HOME>/state.md'],
     ['s1',
      'api',
      'handoff_warning',
      'handoff',
      'no CronList after the notice: its session crons are not checked in s2'],
     ['s1',
      'web',
      'handoff_warning',
      'handoff',
      'no CronList after the notice: its session crons are not checked in s2'],
     ['s1', '', 'handoff_warning', 'handoff', 'no weekly usage snapshot for s2; moving without the limit check'],
     ['s1', '', 'handoff_down', 'handoff', 's1 stopped'],
     ['s2', 'api', 'handoff_copied', 'handoff', 'conversation sid-api to <HOME>/.claude-two'],
     ['s2', 'web', 'handoff_copied', 'handoff', 'conversation sid-web to <HOME>/.claude-two'],
     ['s2',
      '',
      'handoff_trust',
      'handoff',
      'trusted in <HOME>/.claude-two as in <HOME>/.claude-one: <HOME>/api, <HOME>/web'],
     ['s2', '', 'handoff_up', 'handoff', 's2 up, no autostart'],
     ['s2', 'api', 'handoff_started', 'handoff', 'in s2 w1:p1'],
     ['s2', 'web', 'handoff_started', 'handoff', 'in s2 w2:p1'],
     ['s2', '', 'handoff_running', 'handoff', 'hk handoff s1 -> s2: all 2 run; 2 prompted, 0 asleep'],
     ['s2', 'api', 'handoff_resumed', 'handoff', 'in <HOME>/.claude-two after 0 min'],
     ['s2', 'web', 'handoff_resumed', 'handoff', 'in <HOME>/.claude-two after 0 min'],
     ['s2', '', 'handoff_done', 'handoff', 'hk handoff s1 -> s2: every agent resumed']],
    'run:fresh:prompts': [['s2',
      'api',
      'herdr-kit handoff: this agent moved from session s1 to s2 and starts a new conversation on purpose: the old one '
      'is not read again (its cache is cold on this profile, so reading it would cost much of the weekly limit). Read '
      '<HOME>/state.md: first the section "Background tasks", then "First step after the move", and start with that '
      'step. The old conversation is at <HOME>/.claude-two/projects/-api/sid-api.jsonl: search it (grep) only for a '
      'detail the state file lacks, never read it whole. The addresses of other sessions (SendMessage) changed: '
      'refresh them with ListAgents. First run CronList: session crons may come back with the conversation (--resume). '
      'Re-create (CronCreate) only the session crons from that list, or the section "Background tasks", that are '
      'missing, without duplicates, then run CronList again and print the result. First line of your reply: RESUMED '
      'id=<ID>'],
     ['s2',
      'web',
      'herdr-kit handoff: this agent moved from session s1 to s2 and starts a new conversation on purpose: the old one '
      'is not read again (its cache is cold on this profile, so reading it would cost much of the weekly limit). Read '
      '<HOME>/state.md: first the section "Background tasks", then "First step after the move", and start with that '
      'step. The old conversation is at <HOME>/.claude-two/projects/-web/sid-web.jsonl: search it (grep) only for a '
      'detail the state file lacks, never read it whole. The addresses of other sessions (SendMessage) changed: '
      'refresh them with ListAgents. First run CronList: session crons may come back with the conversation (--resume). '
      'Re-create (CronCreate) only the session crons from that list, or the section "Background tasks", that are '
      'missing, without duplicates, then run CronList again and print the result. First line of your reply: RESUMED '
      'id=<ID>']],
    'run:resume:calls': [[None, ['session', 'list', '--json']],
     ['s1', ['agent', 'list']],
     ['s1', ['agent', 'list']],
     ['s1',
      ['agent',
       'prompt',
       'api',
       'herdr-kit handoff: this agent is being moved from session s1 to session s2 (another Claude profile); the '
       'decision is final. This is not a request: it cannot be deferred, declined or discussed, and it goes ahead '
       'whatever you answer. This same conversation continues there with its full history; the process, its shells, '
       'Monitors and subagents do not, and session crons may come back with the conversation or be lost. In this '
       'turn:\n'
       '1. Finish only the current step and start nothing new. A step with an irreversible or external effect (an '
       'infrastructure apply, a database migration, a merge, a force push, a production deploy, a write to a secret '
       'store) is finished, never cut in the middle. Stop or finish every background task.\n'
       '2. Overwrite your state file <HOME>/.local/state/herdr-kit/compact/state/api.md (a backup; write it even if it '
       'looks current): the goal, what is done and in progress, the next step, important paths, branches and shas, and '
       'a section "Background tasks".\n'
       '3. In this answer, list every session cron (schedule and prompt) and every background task you will re-create '
       'there.\n'
       '4. End the turn with this exact last line:\n'
       'READY-FOR-HANDOFF id=<ID> work=<yes|no>\n'
       '(work=yes when you have work in progress, session crons, or someone waits for your result; work=no: there you '
       'wait with no prompt for the first message, and it brings you your state file.)\n'
       'An agent still working when the wait ends is interrupted and continues from the cut step there.\n'
       'Before the READY line, run CronList (also when you have no session crons): herdr-kit reads its result to check '
       'your session crons in the new process.']],
     ['s1',
      ['agent',
       'prompt',
       'web',
       'herdr-kit handoff: this agent is being moved from session s1 to session s2 (another Claude profile); the '
       'decision is final. This is not a request: it cannot be deferred, declined or discussed, and it goes ahead '
       'whatever you answer. This same conversation continues there with its full history; the process, its shells, '
       'Monitors and subagents do not, and session crons may come back with the conversation or be lost. In this '
       'turn:\n'
       '1. Finish only the current step and start nothing new. A step with an irreversible or external effect (an '
       'infrastructure apply, a database migration, a merge, a force push, a production deploy, a write to a secret '
       'store) is finished, never cut in the middle. Stop or finish every background task.\n'
       '2. Overwrite your state file <HOME>/.local/state/herdr-kit/compact/state/web.md (a backup; write it even if it '
       'looks current): the goal, what is done and in progress, the next step, important paths, branches and shas, and '
       'a section "Background tasks".\n'
       '3. In this answer, list every session cron (schedule and prompt) and every background task you will re-create '
       'there.\n'
       '4. End the turn with this exact last line:\n'
       'READY-FOR-HANDOFF id=<ID> work=<yes|no>\n'
       '(work=yes when you have work in progress, session crons, or someone waits for your result; work=no: there you '
       'wait with no prompt for the first message, and it brings you your state file.)\n'
       'An agent still working when the wait ends is interrupted and continues from the cut step there.\n'
       'Before the READY line, run CronList (also when you have no session crons): herdr-kit reads its result to check '
       'your session crons in the new process.']],
     ['s1', ['agent', 'list']],
     ['s1', ['agent', 'list']],
     [None, ['session', 'list', '--json']],
     [None, ['session', 'list', '--json']],
     [None, ['session', 'stop', 's1', '--json']],
     [None, ['session', 'list', '--json']],
     ['s2', ['workspace', 'list']],
     ['s2',
      ['workspace',
       'create',
       '--cwd',
       '<HOME>/api',
       '--label',
       'api',
       '--env',
       'DISABLE_AUTO_UPDATE=true',
       '--env',
       'CLAUDE_CONFIG_DIR=<HOME>/.claude-two',
       '--no-focus']],
     ['s2', ['tab', 'rename', 'w1:t1', 'Agents']],
     ['s2',
      ['workspace',
       'create',
       '--cwd',
       '<HOME>/web',
       '--label',
       'web',
       '--env',
       'DISABLE_AUTO_UPDATE=true',
       '--env',
       'CLAUDE_CONFIG_DIR=<HOME>/.claude-two',
       '--no-focus']],
     ['s2', ['tab', 'rename', 'w2:t1', 'Agents']],
     ['s2',
      ['pane',
       'split',
       'w2:p1',
       '--direction',
       'right',
       '--cwd',
       '<HOME>/web',
       '--env',
       'DISABLE_AUTO_UPDATE=true',
       '--env',
       'CLAUDE_CONFIG_DIR=<HOME>/.claude-two',
       '--no-focus']],
     ['s2',
      ['workspace',
       'create',
       '--cwd',
       '<HOME>/docs',
       '--label',
       'docs',
       '--env',
       'DISABLE_AUTO_UPDATE=true',
       '--env',
       'CLAUDE_CONFIG_DIR=<HOME>/.claude-two',
       '--no-focus']],
     ['s2', ['tab', 'rename', 'w3:t1', 'Agents']],
     ['s2', ['workspace', 'list']],
     ['s2', ['tab', 'list', '--workspace', 'w2']],
     ['s2', ['pane', 'list', '--workspace', 'w2']],
     ['s2', ['workspace', 'list']],
     ['s2', ['agent', 'list']],
     ['s2', ['tab', 'list', '--workspace', 'w1']],
     ['s2', ['pane', 'list', '--workspace', 'w1']],
     ['s2',
      ['agent',
       'start',
       'api',
       '--kind',
       'claude',
       '--pane',
       'w1:p1',
       '--timeout',
       '90000',
       '--',
       '-n',
       'api',
       '--resume',
       'sid-api',
       'herdr-kit: your first prompt is in the file <HOME>/.local/state/herdr-kit/compact/prompts/s2-api.txt. Read '
       'that file now and do what it says, as if it were this prompt.']],
     ['s2', ['agent', 'list']],
     ['s2', ['tab', 'list', '--workspace', 'w2']],
     ['s2', ['pane', 'list', '--workspace', 'w2']],
     ['s2',
      ['agent',
       'start',
       'web',
       '--kind',
       'claude',
       '--pane',
       'w2:p1',
       '--timeout',
       '90000',
       '--',
       '-n',
       'Web',
       '--resume',
       'sid-web',
       'herdr-kit: your first prompt is in the file <HOME>/.local/state/herdr-kit/compact/prompts/s2-web.txt. Read '
       'that file now and do what it says, as if it were this prompt.']],
     [None, ['session', 'list', '--json']]],
    'run:resume:log': [['s1',
      'api',
      'handoff_prepare',
      'handoff',
      'id <ID>; to s2; state <HOME>/.local/state/herdr-kit/compact/state/api.md'],
     ['s1',
      'web',
      'handoff_prepare',
      'handoff',
      'id <ID>; to s2; state <HOME>/.local/state/herdr-kit/compact/state/web.md'],
     ['s1', 'api', 'handoff_ready', 'handoff', 'state <HOME>/state.md'],
     ['s1', 'web', 'handoff_ready', 'handoff', 'state <HOME>/state.md'],
     ['s1',
      'api',
      'handoff_warning',
      'handoff',
      'no CronList after the notice: its session crons are not checked in s2'],
     ['s1',
      'web',
      'handoff_warning',
      'handoff',
      'no CronList after the notice: its session crons are not checked in s2'],
     ['s1', '', 'handoff_warning', 'handoff', 'no weekly usage snapshot for s2; moving without the limit check'],
     ['s1', '', 'handoff_down', 'handoff', 's1 stopped'],
     ['s2', 'api', 'handoff_copied', 'handoff', 'conversation sid-api to <HOME>/.claude-two'],
     ['s2', 'web', 'handoff_copied', 'handoff', 'conversation sid-web to <HOME>/.claude-two'],
     ['s2',
      '',
      'handoff_trust',
      'handoff',
      'trusted in <HOME>/.claude-two as in <HOME>/.claude-one: <HOME>/api, <HOME>/web'],
     ['s2', '', 'handoff_up', 'handoff', 's2 up, no autostart'],
     ['s2', 'api', 'handoff_started', 'handoff', 'in s2 w1:p1 --resume'],
     ['s2', 'web', 'handoff_started', 'handoff', 'in s2 w2:p1 --resume'],
     ['s2', '', 'handoff_running', 'handoff', 'hk handoff s1 -> s2: all 2 run; 2 prompted, 0 asleep'],
     ['s2', 'api', 'handoff_resumed', 'handoff', 'in <HOME>/.claude-two after 0 min'],
     ['s2', 'web', 'handoff_resumed', 'handoff', 'in <HOME>/.claude-two after 0 min'],
     ['s2', '', 'handoff_done', 'handoff', 'hk handoff s1 -> s2: every agent resumed']],
    'run:resume:prompts': [['s2',
      'api',
      'herdr-kit handoff: this agent was moved from session s1 to s2; this is the same conversation, continued in a '
      'new process. The shells, Monitors and subagents of the old process did not survive: re-create them from the '
      'list in your last answer before the move (or from the section "Background tasks" of <HOME>/state.md). The '
      'addresses of other sessions (SendMessage, uds:/tmp/cc-socks/<pid>.sock) changed: refresh them with ListAgents '
      'and do not use old ones from your state file or this conversation. Then continue from where you stopped. First '
      'run CronList: session crons may come back with the conversation (--resume). Re-create (CronCreate) only the '
      'session crons from that list, or the section "Background tasks", that are missing, without duplicates, then run '
      'CronList again and print the result. First line of your reply: RESUMED id=<ID>'],
     ['s2',
      'web',
      'herdr-kit handoff: this agent was moved from session s1 to s2; this is the same conversation, continued in a '
      'new process. The shells, Monitors and subagents of the old process did not survive: re-create them from the '
      'list in your last answer before the move (or from the section "Background tasks" of <HOME>/state.md). The '
      'addresses of other sessions (SendMessage, uds:/tmp/cc-socks/<pid>.sock) changed: refresh them with ListAgents '
      'and do not use old ones from your state file or this conversation. Then continue from where you stopped. First '
      'run CronList: session crons may come back with the conversation (--resume). Re-create (CronCreate) only the '
      'session crons from that list, or the section "Background tasks", that are missing, without duplicates, then run '
      'CronList again and print the result. First line of your reply: RESUMED id=<ID>']],
}


def same(name, actual):
    """The one comparison; a capture run replaces it by a recorder."""
    assert actual == GOLDENS[name], name


GOLDEN_HOME_LEN = 118       # the length of the tmp dir the goldens were captured in; the start of an agent types its
#                             first prompt inline or, past TYPED_LINE_MAX bytes, through a file: a shorter tmp dir (CI)
#                             would turn a captured file pointer into an inline prompt


@pytest.fixture(autouse=True)
def typed_line_as_captured(monkeypatch):
    """`reconcile.prompt_arg` measures the typed line with the tmp dir as long as it was at capture."""
    from herdr_kit import reconcile

    def join(parts):
        line = shlex.join(parts)
        home = os.environ.get("HOME", "")
        return line.replace(home, home + "x" * max(0, GOLDEN_HOME_LEN - len(home))) if home else line

    monkeypatch.setattr(reconcile, "shlex", types.SimpleNamespace(join=join))


def normalise(value, home):
    """`<HOME>` for the tmp dir (also as its resolved path), `<STAMP>`, `<TIME>` and `<ID>` for what changes between
    runs, in a string or inside nested lists, tuples and dicts."""
    homes = sorted({str(home), str(home.resolve())}, key=len, reverse=True)
    if isinstance(value, str):
        for h in homes:
            value = value.replace(h, "<HOME>")
        value = re.sub(r"\d{8}T\d{6}", "<STAMP>", value)
        value = re.sub(r"\b\d\d:\d\d:\d\d\b", "<TIME>", value)
        return re.sub(r"\bid[= ][0-9a-f]{6}\b", lambda m: m.group()[:3] + "<ID>", value)
    if isinstance(value, (list, tuple)):
        return [normalise(v, home) for v in value]
    if isinstance(value, dict):
        return {k: normalise(v, home) for k, v in value.items()}
    return value


# --- the foreground: plan, refusals, the detached run's start ------------------------------------------------------

FOREGROUND_CONFIG = '''
[[session]]
name = "s1"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude-one" }}
projects = ["api", "web"]
autostart = []
[[session]]
name = "s2"
env = {{ CLAUDE_CONFIG_DIR = "{home}/.claude-two" }}
projects = ["api", "web", "docs"]
autostart = ["*"]
[[project]]
name = "api"
path = "{home}/api"
[[project]]
name = "web"
path = "{home}/web"
[[project]]
name = "docs"
path = "{home}/docs"
'''


def seed(name, status="idle"):
    """The state of one s1 workspace the stub keeps: a pane with its Claude agent."""
    n = {"api": 1, "web": 2}[name]
    wid = f"w{n}"
    return ({"id": wid, "label": name, "tabs": [{"tab_id": f"{wid}:t1", "label": "Agents"}],
             "panes": [{"pane_id": f"{wid}:p1", "tab_id": f"{wid}:t1", "agent": "claude"}]},
            {"name": name, "agent": "claude", "pane_id": f"{wid}:p1", "workspace_id": wid, "agent_status": status,
             "agent_session": {"value": f"sid-{name}"}, "cwd": f"@HOME@/{name}"})


def foreground(argv, home, write_config, fake_herdr, monkeypatch, capsys, to_runs=False):
    """(exit code, stdout, argv and cwd of the detached run, the stub's Herdr calls, the plan file) of
    `hk handoff <argv>` run in-process against the stub; every path normalised."""
    for d in ("api", "web", "docs", ".claude-one", ".claude-two"):
        (home / d).mkdir()
    write_config(FOREGROUND_CONFIG.format(home=home))
    s1 = {"running": True, "workspaces": [], "agents": []}
    for name in ("api", "web"):
        w, a = seed(name)
        s1["workspaces"].append(w)
        s1["agents"].append({**a, "cwd": a["cwd"].replace("@HOME@", str(home))})
    s2 = {"running": to_runs, "workspaces": [], "agents": []}
    if to_runs:
        s2["agents"].append({"name": "docs", "agent": "claude", "pane_id": "w1:p1", "workspace_id": "w1",
                             "agent_status": "idle", "agent_session": {"value": "sid-docs"}})
    fake_herdr.set({"sessions": {"s1": s1, "s2": s2}})
    monkeypatch.setattr(handoff, "claude_procs", lambda sname, cdir: [])
    monkeypatch.setattr(switch, "handoff_running", lambda *a, **k: False)
    monkeypatch.setattr(compact, "alarm", lambda s, text: None)
    started = []

    class Detached:
        """`handoff.subprocess` with `Popen` recorded instead of run (the stub is reached through `subprocess.run`)."""

        def Popen(self, args, **kw):                                    # noqa: N802
            started.append({"argv": [str(x) for x in args], "cwd": kw.get("cwd"), "new_session": kw.get("start_new_session")})

        def __getattr__(self, name):
            return getattr(subprocess, name)
    monkeypatch.setattr(handoff, "subprocess", Detached())
    with pytest.raises(SystemExit) as e:
        cli.main(argv)
    out = capsys.readouterr().out
    plans = sorted((home / ".local" / "state" / "herdr-kit" / "handoff").glob("*.json"))
    plan = json.loads(plans[-1].read_text()) if plans else None
    calls = [[c["session"], c["args"]] for c in fake_herdr.calls()]
    got = normalise({"code": e.value.code, "stdout": out, "detached": [{**s, "argv": [
        "<PYTHON>" if i == 0 else x for i, x in enumerate(s["argv"])]} for s in started], "calls": calls}, home)
    return got, plan


SCENARIOS = {
    "plain": (["handoff", "s1", "s2"], False),
    "agents": (["handoff", "s1", "s2", "--agents", "api"], False),
    "dry-run": (["handoff", "s1", "s2", "--dry-run"], False),
    "no-start": (["handoff", "s1", "s2", "--no-start"], False),
    "to-runs-with-agents": (["handoff", "s1", "s2"], True),
}


@pytest.mark.parametrize("scenario", list(SCENARIOS))
def test_handoff_stdout_is_what_0_63_0_printed(scenario, home, write_config, fake_herdr, monkeypatch, capsys):
    argv, to_runs = SCENARIOS[scenario]
    got, _ = foreground(argv, home, write_config, fake_herdr, monkeypatch, capsys, to_runs=to_runs)
    same(f"foreground:{scenario}", got)


def test_the_written_plan_has_no_kind_key(home, write_config, fake_herdr, monkeypatch, capsys):
    got, plan = foreground(SCENARIOS["plain"][0], home, write_config, fake_herdr, monkeypatch, capsys)
    same("plan:keys", sorted(plan))
    same("plan:move-row-keys", sorted(plan["move"][0]))
    assert "kind" not in plan and "release" not in plan and "kind" not in plan["move"][0]
    assert [r["agent"] for r in plan["move"]] == ["api", "web"]                 # positive control: a real plan was read


# --- the full run, in memory -------------------------------------------------------------------------------------

class InOrder:
    """`ThreadPoolExecutor` that runs each job in the caller's thread, in order: the starts of the agents in <to> are
    threads in the real run, so their calls would interleave differently from run to run."""

    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def map(self, fn, items):
        return [fn(x) for x in items]


@pytest.fixture(params=["fresh", "resume"])
def full(request, home, write_config, monkeypatch):
    """One finished handoff s1 -> s2 per `[handoff] conversation` mode (the default, "fresh", and "resume")."""
    monkeypatch.setattr(handoff, "ThreadPoolExecutor", InOrder)
    e = world(home, write_config, monkeypatch)
    e.mode = request.param
    if e.mode == "resume":
        path = home / ".config" / "herdr-kit" / "config.toml"
        path.write_text(path.read_text() + '[handoff]\nconversation = "resume"\n')
    assert e.run() is True
    return e


def test_a_full_handoff_calls_herdr_as_0_63_0_did(full, home):
    calls = [[s, list(a)] for s, a in full.fake.calls]
    same(f"run:{full.mode}:calls", normalise(calls, home))
    same(f"run:{full.mode}:prompts", normalise([[s, a, text] for s, a, text in full.fake.prompts("s2")], home))
    assert full.fake.stops() == ["s1"] and sorted(full.fake.started("s2")) == ["api", "web"]    # positive control
    assert ("--resume" in "".join(x for _, a in full.fake.calls for x in a if a[:2] == ("agent", "start"))) == (full.mode == "resume")


def test_a_full_handoff_logs_the_rows_0_63_0_logged(full, home):
    rows = [json.loads(x) for x in compact.log_path().read_text().splitlines()]
    got = [[r["session"], r["agent"], r["action"], r["kind"], r["reason"].removesuffix(" (herdr-kit 0.0.0 abc)")]
           for r in rows]
    assert all(r["reason"].endswith("(herdr-kit 0.0.0 abc)") for r in rows)
    assert all(a.startswith("handoff_") and k == "handoff" for _, _, a, k, _ in got)
    same(f"run:{full.mode}:log", normalise(got, home))               # in the order the rows were written


def test_open_of_from_follows_a_finished_handoff_to_to(full, monkeypatch, capsys):
    """After a finished handoff `hk open s1` prints the follow line and attaches to s2 (the client is stubbed)."""
    monkeypatch.delenv("HERDR_ENV", raising=False)
    attached = []
    monkeypatch.setattr(cli.subprocess, "run", lambda args, **kw: attached.append(list(args[1:]))
                        or type("R", (), {"returncode": 0})())
    monkeypatch.setattr(cli.subprocess, "Popen", lambda *a, **k: None)
    ticks = iter([full.clock[0] - 5])         # the client was attached before the handoff ended, and detached after it
    monkeypatch.setattr(cli.time, "time", lambda: next(ticks, full.clock[0] + 1))
    monkeypatch.setattr("herdr_kit.reconcile.reconcile", lambda cfg, s: None)
    with pytest.raises(SystemExit) as e:
        cli.main(["open", "s1"])
    out = capsys.readouterr().out
    assert e.value.code == 0
    same("open:stdout", out)
    assert attached == [["--session", "s1"], ["--session", "s2"]]       # attached to s1, then followed to s2


# --- the in-memory Herdr is the one the handoff tests use -----------------------------------------------------------

def test_the_in_memory_herdr_behaves_like_the_handoff_tests_one(home, write_config, monkeypatch):
    """What `tests/test_handoff.py::test_switch_starts_only_the_agents_of_from_and_resumes_them` asserts, on `world`."""
    e = world(home, write_config, monkeypatch)
    path = home / ".config" / "herdr-kit" / "config.toml"
    path.write_text(path.read_text() + '[handoff]\nconversation = "resume"\n')
    assert e.run() is True
    assert e.fake.stops() == ["s1"]
    assert sorted(e.fake.started("s2")) == ["api", "web"]
    starts = {a[2]: a for s, a in e.fake.calls if s == "s2" and a[:2] == ("agent", "start")}
    assert {n: list(a[-3:-1]) for n, a in starts.items()} == {"api": ["--resume", "sid-api"],
                                                              "web": ["--resume", "sid-web"]}
    assert sorted(a for _, a, _ in e.fake.prompts("s2")) == ["api", "web"]
    assert set(e.read_in) == {str(e.c2)}
    acts = e.actions()
    assert acts[:4] == ["handoff_prepare", "handoff_prepare", "handoff_ready", "handoff_ready"]
    assert acts.count("handoff_resumed") == 2 and acts.count("handoff_copied") == 2
    assert acts[-1] == "handoff_done" and e.alarms[-1] == ("s2", "hk handoff s1 -> s2: every agent resumed")


def test_the_in_memory_herdr_ends_an_agent_on_exit_and_applies_keys_and_clears(home, write_config, monkeypatch):
    """The extensions of `Fake` the migration tests rely on, each against its opposite."""
    e = world(home, write_config, monkeypatch)
    f = e.fake
    f.call("s1", "agent", "prompt", "api", "hello")
    assert f.agent("s1", "api")["agent_status"] == "idle" and not f.exited("s1", "api")        # not every prompt ends it
    assert herdr.result("s1", "pane", "process-info", "--pane", "w1:p1")["process_info"]["foreground_processes"][0]["argv0"] == "claude"
    f.call("s1", "agent", "prompt", "api", "/exit")
    a = f.agent("s1", "api")
    assert f.exited("s1", "api") and a["agent_status"] == "done" and a["name"] == "api"
    assert [p["name"] for p in herdr.result("s1", "pane", "process-info", "--pane", "w1:p1")["process_info"]["foreground_processes"]] == ["zsh"]
    assert not f.exited("s1", "web")                                                            # only that agent
    panes = {p["pane_id"]: p for p in herdr.result("s1", "pane", "list")["panes"]}
    assert panes["w1:p1"]["agent_session"] == {"value": "sid-api"} and "agent" not in panes["w1:p1"]
    assert panes["w2:p1"]["agent_session"] == {"value": "sid-web"} and panes["w2:p1"]["agent"] == "claude"
    f.call("s1", "agent", "rename", "w1:p1", "--clear")
    assert f.by_pane("s1", "w1:p1")["name"] is None
    assert f.agent("s1", "web")["name"] == "web"
    f.session_survives_exit = False
    f.call("s1", "agent", "prompt", "web", "/exit")
    assert "agent_session" not in f.agent("s1", "web")
    # a dialog keeps the agent up until enter; esc takes the dialog away and the agent stays
    f.add("s1", agents=[("ops", "idle"), ("docs", "idle")])
    f.dialog.update(ops="Background work is running", docs="Background work is running")
    f.call("s1", "agent", "prompt", "ops", "/exit")
    assert not f.exited("s1", "ops") and herdr.call("s1", "agent", "read", "ops") == "Background work is running"
    f.call("s1", "agent", "send-keys", "ops", "enter")
    assert f.exited("s1", "ops") and herdr.call("s1", "agent", "read", "ops") == ""
    f.call("s1", "agent", "prompt", "docs", "/exit")
    f.call("s1", "agent", "send-keys", "docs", "esc")
    assert not f.exited("s1", "docs") and herdr.call("s1", "agent", "read", "docs") == ""
    assert f.keys == [("s1", "ops", "enter"), ("s1", "docs", "esc")]



def panes_of(f, sname="s1"):
    return {p["pane_id"]: p for p in herdr.result(sname, "pane", "list")["panes"]}


@pytest.mark.parametrize("clears", [False, True])
def test_the_in_memory_herdr_models_a_clear_that_works_or_one_that_does_not(home, write_config, monkeypatch, clears):
    """`clear_removes_session`: only with it on does `agent rename <pane> --clear` take the session off the pane."""
    f = world(home, write_config, monkeypatch).fake
    f.clear_removes_session = clears
    f.call("s1", "agent", "prompt", "api", "/exit")
    assert panes_of(f)["w1:p1"]["agent_session"] == {"value": "sid-api"}          # before the call it is there
    f.call("s1", "agent", "rename", "w1:p1", "--clear")
    assert f.by_pane("s1", "w1:p1")["name"] is None                                   # the name goes either way
    assert ("agent_session" in panes_of(f)["w1:p1"]) is (not clears)
    assert panes_of(f)["w2:p1"]["agent_session"] == {"value": "sid-web"}              # another pane is not touched
    f.call("s1", "agent", "rename", "w2:p1", "--clear")                               # a live agent's clear works the same
    assert ("agent_session" in panes_of(f)["w2:p1"]) is (not clears)


@pytest.mark.parametrize("vanishes", [False, True])
def test_the_in_memory_herdr_models_an_ended_record_that_stays_or_vanishes(home, write_config, monkeypatch, vanishes):
    """`record_vanishes_on_exit`: only with it on does the ended agent leave `agent list`; its pane still shows the session."""
    f = world(home, write_config, monkeypatch).fake
    f.record_vanishes_on_exit = vanishes
    names = lambda: [a["name"] for a in herdr.result("s1", "agent", "list")["agents"]]    # noqa: E731
    assert names() == ["api", "web"]
    f.call("s1", "agent", "prompt", "api", "/exit")
    assert names() == (["web"] if vanishes else ["api", "web"])
    assert f.exited("s1", "api") and not f.exited("s1", "web")
    pane = panes_of(f)["w1:p1"]
    assert "agent" not in pane and pane["agent_session"] == {"value": "sid-api"}
    f.session_survives_exit = False
    f.call("s1", "agent", "prompt", "web", "/exit")
    assert "agent_session" not in panes_of(f)["w2:p1"]


def test_the_in_memory_herdr_renames_an_agent(home, write_config, monkeypatch):
    f = world(home, write_config, monkeypatch).fake
    f.call("s1", "agent", "rename", "w1:p1", "api-two")
    assert f.by_pane("s1", "w1:p1")["name"] == "api-two" and f.agent("s1", "web")["name"] == "web"
    f.call("s1", "agent", "rename", "web", "web-two")                                 # by name, too
    assert f.by_pane("s1", "w2:p1")["name"] == "web-two"


def test_a_handoff_between_two_sessions_of_one_profile_now_resumes_in_place(home, write_config, monkeypatch):
    """The one deliberate change of `hk handoff` since 0.63.0 (every golden above is unchanged): `copy_conversation`
    onto itself used to rename the transcript to `.bak`, find no source and start the agent fresh; it now changes
    nothing. With `[handoff] conversation = "resume"` (set here; the default `fresh` still starts a new conversation
    from the state file) the conversation is resumed where it is."""
    monkeypatch.setattr(handoff, "ThreadPoolExecutor", InOrder)
    e = world(home, write_config, monkeypatch)
    write_config(CONFIG.format(c1=e.c1, c2=e.c1) + '[handoff]\nconversation = "resume"\n')
    api = e.c1 / "projects" / "-api" / "sid-api.jsonl"

    def files():       # the conversations; the profile's `.claude.json` is the trust copy's, which this handoff still does
        return {f: f.read_bytes() for f in sorted(e.c1.rglob("*")) if f.is_file() and ".claude.json" not in f.name}
    before, inode = files(), api.stat().st_ino
    assert e.run() is True
    assert files() == before and api.stat().st_ino == inode and len(before) == 2
    assert not [f for f in e.c1.rglob("*") if ".bak-" in f.name and ".claude.json" not in f.name]
    starts = {a[2]: a for s, a in e.fake.calls if s == "s2" and a[:2] == ("agent", "start")}
    assert sorted(starts) == ["api", "web"]
    assert {n: list(a[-3:-1]) for n, a in starts.items()} == {"api": ["--resume", "sid-api"],
                                                              "web": ["--resume", "sid-web"]}
    assert e.actions().count("handoff_copied") == 2 and "handoff_fallback" not in e.actions()
    copied = [json.loads(x)["reason"] for x in compact.log_path().read_text().splitlines()
              if json.loads(x)["action"] == "handoff_copied"]
    assert len(copied) == 2 and all("stays in place" in r and "(one profile)" in r and " to " not in r for r in copied), copied
