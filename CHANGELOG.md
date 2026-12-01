<!--
SPDX-FileCopyrightText: 2026 Bogumił Wrona
SPDX-License-Identifier: MIT
-->

# Changelog

## 0.66.4

First public release. The project's history before this release is not published.

herdr-kit sets up [Herdr](https://herdr.dev) sessions and workspaces from one small config file, and starts a coding agent
in each workspace. The command is `hk`.

- One workspace per project, with an agent (Claude Code, Codex, Gemini, OpenCode, Cursor or none) started in it and named
  so that agents can talk to each other.
- Sessions: one Herdr session by default, more when needed, for example one per Claude Code account or profile, each
  opened with its own shell command.
- Optional extras: a coordinator agent that delegates work to the project agents, lazily started dev-server tabs, desktop
  notifications from background sessions, the CI status of each workspace in the sidebar, the session and account in the
  terminal title, and keyboard shortcuts.
- A setup wizard, one config file per person and machine, and automatic updates; releases are also published as signed
  archives that install without git.
- Recommended Herdr plugins in one step, pinned to tested versions and upgraded together with herdr-kit.
- Nothing is forced: no projects, profiles or agents are built in, and an empty config is valid.
- The README is a landing page; the manual is in `docs/reference/`.
