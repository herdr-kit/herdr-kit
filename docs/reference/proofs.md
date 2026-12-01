<!--
SPDX-FileCopyrightText: 2026 Bogumił Wrona
SPDX-License-Identifier: MIT
-->

# Reference: What each claim rests on

Part of the herdr-kit reference ([index](README.md)).

<!-- manual:begin -->
## What each claim rests on

The README names six things herdr-kit does for you. Each one is described here in full, with where to check it: the files of
this repository, the tests that cover them and the `hk` command that runs it. The titles are the README's.

- **Agents that tell each other what happened.** `hk inbox send` leaves a message in a file that the recipient
  reads with its next prompt (once its `UserPromptSubmit` hook is registered in the profile); `--wake` prompts it at
  once and is meant for what needs action now. A status line such as "PR 12 merged at 14:05" does not need a turn of
  its own.
  Proof: `lib/herdr_kit/inbox.py`, `tests/test_inbox.py`, `hk inbox`.
- **A coordinator that splits the work.** With `[features] hq = true` herdr-kit starts an HQ agent whose written
  instructions tell it to split a task across the project agents and not to edit their code. `hk map` lists what
  the setup offers, `hk process` keeps written processes to look up before a problem is solved again, `hk improve`
  keeps a ledger of improvements. HQ does not answer permission dialogs for other agents; it shows them to you.
  Proof: `templates/hq/AGENTS.md`, `lib/herdr_kit/map.py`, `tests/test_map.py`, `hk map`.
- **Subagents on the model you chose.** `hk spawn-policy hook` runs before each subagent spawn of Claude Code and
  logs what the policy would do with it; in `enforce` mode it refuses the listed agents' spawns that break it.
  `hk spawn-policy report` counts the log and `hk spawn-policy outcomes` adds what each run cost. The hook never
  rewrites a spawn, and its own failure never blocks one.
  Proof: `lib/herdr_kit/spawnpolicy.py`, `tests/test_spawnpolicy.py`, `hk spawn-policy`.
- **Long sessions that keep going.** The compact daemon runs `/compact` or `/clear` at a convenient moment,
  and `hk compact watchdog` raises an alarm when the daemon goes silent. After a compact or a restart,
  `hk crons hook` (a `SessionStart` hook that has to be registered in the profile) reminds the agent of the session
  crons its state file lists; it does not re-create them, the agent does. The daemon starts in dry-run mode: after `[compact] enabled = true` it only logs what it would do
  until you set `dry_run = false`.
  Proof: `lib/herdr_kit/compact.py`, `lib/herdr_kit/crons.py`, `tests/test_compact.py`, `tests/test_crons.py`,
  `hk compact`, `hk crons`.
- **Reviews that skip what CI already covers.** `hk review scope` tells which changed files a project's
  pull-request gate already reviews, so the expensive review kinds run only on the rest. The `judge` agent
  template answers GO, NO-GO or NEED-MORE from sources it reads itself, with quoted evidence.
  Proof: `lib/herdr_kit/reviewscope.py`, `templates/agents/judge.md`, `tests/test_reviewscope.py`,
  `hk review scope`.
- **Plugins pinned to a version.** The catalog pins every recommended Herdr plugin to a `ref`; the plugins are
  installed at that ref and synced after each herdr-kit update. `[features] auto_update` is on by default for an
  install made by the installer: herdr-kit installs new code on its own, about once a day, until you set
  `auto_update = false` under `[features]`. `hk update --check` only checks.
  Proof: `catalog.toml`, `lib/herdr_kit/update.py`, `tests/test_update.py`, `hk update`.
