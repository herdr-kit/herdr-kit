<!--
SPDX-FileCopyrightText: 2026 Bogumił Wrona
SPDX-License-Identifier: MIT
-->

# Reference: Quick start and levels

Part of the herdr-kit reference ([index](README.md)).

<!-- manual:begin -->
## Quick start

```sh
hk add ~/code/my-app          # add a project (or `hk add` inside the folder)
hk open                       # create missing workspaces and attach (detach: ctrl+b q)
hk status                     # what every agent is doing
hk doctor                     # check the setup; `hk doctor --fix` repairs what it can
```

Inside Herdr (prefix = `ctrl+b`):

| Keys | Action |
| --- | --- |
| `prefix+shift+c` | start the project's agent in the current pane |
| `prefix+shift+a` | split the pane and start another agent |
| `prefix+shift+u` | create missing workspaces/tabs after editing the config |

## Levels

herdr-kit is useful at several levels; each adds components on top of the previous one.
`hk doctor` checks every component, says what a missing one would unlock and how to add it, and
names the level you are at.

| Level | For | Adds | Needs |
| --- | --- | --- | --- |
| P0 Preview | trying it out | `hk doctor` | Python 3.11+ |
| P1 Workspaces | one person, agents in Herdr | sessions, projects, the Herdr plugin, start prompts, CI status | Herdr 0.9.3+, a valid config (an empty one is fine), the herdr-kit Herdr plugin linked |
| P2 Solo with compact | the same person, long sessions | automatic `/compact` and `/clear` (see Automatic compact) | `[compact] enabled = true`, its service (launchd on macOS, systemd `--user` on Linux) |
| P3 Context records | sessions sized and priced per agent | `hk context`, cache warm/cold, the compact daemon sizes agents from records | a writer of [context records](../context-records.md) in `[context] state_dir` |
| P4 Team | several people, shared projects | shared team config | not available yet; doctor cannot detect it |
| P5 Operator / HQ | an organisation running many agents | HQ workspace, operator rules (restart prechecks) | doctor only reports the signals it sees |

Doctor marks each check as `✓` ok, `-` optional (not set up, nothing breaks), `!` warning (set up
or wanted but degraded) or `✗` problem. It exits with 1 only for a problem, that is when the core
(P1) cannot work: no Herdr or one older than 0.9.3, Python older than 3.11, a config with errors,
or the Herdr plugin not linked. Missing git is a warning: everything works except `hk update`,
auto-update and `hk compact install --release`. Optional extras: `gh` (CI status), `terminal-notifier`
on macOS or `notify-send` on Linux (notifications).

