<!--
SPDX-FileCopyrightText: 2026 Bogumił Wrona
SPDX-License-Identifier: MIT
-->

# Changelog

## 0.66.5

Small fixes to the installer, the setup wizard, the demo script, the reference pages, the tests and the workflows. In
`lib/` only the handling of the shell hook differs from 0.66.4 (`setup.py`, `wizard.py`): in the setup wizard, and in
what `hk doctor` and `hk uninstall` take for the hook; `bin/`, `templates/` and `catalog.toml` are those of 0.66.4,
`plugin/` differs only in its version number, and the compact daemon does not change.

- Installer: when the HTTPS clone and then the SSH try both fail, it also prints the reason of the HTTPS try. Where nobody
  can be asked (`--yes`, or no terminal), the SSH try runs with `BatchMode=yes`, added to the ssh command git would use
  (`GIT_SSH_COMMAND`, else `core.sshCommand`, else `ssh`), so it fails instead of prompting; an SSH program named only by
  `GIT_SSH` is run as it is. If that try fails there too, the message also says to load a key that has a passphrase into
  `ssh-agent`. Without a terminal the final wizard step now takes the defaults; before, it failed after a successful
  install.
- Setup wizard: the shell hook names the folder of the herdr-kit that wrote it, and a later `init` left it there, so after
  an install from another folder `hk` stayed on the old one. Now any `init` run from another folder
  (`install.sh --in-place`, `--dev` or `--yes` included) asks whether to point the hook at that folder. The default is
  yes, and `--yes` or a run without a terminal takes it. A backup of the rc file is kept; the whole block is replaced, so
  lines you added by hand inside it remain only in the backup. A new terminal then uses the new folder. A block that runs
  no `shell-init` is left alone. If the rc file cannot be written, `init` prints a warning that names it and goes on. The
  install page of the reference says what this means for an unpacked archive.
- Shell hook block: its markers now count only as whole lines (blanks around them allowed), and a block never reaches
  over a second begin line, so a comment that mentions a marker, or a stray begin line above the block, is not taken for
  its start and the lines there stay when the block is rewritten or `hk uninstall` removes it. A begin line without an
  end line is no longer taken for a hook: `hk doctor` warns, and `init` or `hk doctor --fix` adds a block. A folder path
  with a backslash is written into the block as it is.
- Demo: `docs/demo/demo.sh` replaces the throwaway home as literal text, whatever the name of the temporary folder holds,
  and a failing `awk` now fails the demo.
- Reference pages: the `hk activate exercise` example and the sample output of `hk audit startup` show placeholder names
  in place of three plugin names, and the list of what stays out of a release archive drops a folder that the public
  repository does not have.
- Tests: one shared helper for the environment of subprocesses; a new test checks that an agent of one pool does not see
  the `hk doctor` row about memory shared between coordinators; the tests' throwaway home no longer inherits `ZDOTDIR`.
- Workflows: `actions/checkout` and `actions/setup-python` move to releases that run on Node 24; CI and the contributor
  pages use `ruff check lib tests docs`.
- End-to-end scenarios: without `HERDR_KIT_E2E` (set by `scripts/e2e.sh` in its container) they are skipped, also when
  named on the command line, and their teardown stops Herdr processes only in the container.
- Class: standard.
- Rollback: the release writes no new state and no new data; a shell rc file that its wizard rewrote has a backup beside
  it. The daemon, if you run it: `hk compact install --release v0.66.4` (an install from archives:
  `hk compact install --release-file` with the 0.66.4 archive, and its `SHA256SUMS` and `SHA256SUMS.sigstore.json` next
  to it). Both are refused while `hk migrate` records written by 0.66.5 remain; see Rollback in
  `docs/reference/migrate.md`. The command of an installer clone: set `auto_update = false` under `[features]` in the
  config, then `git -C ~/.local/share/herdr-kit checkout --detach v0.66.4` (with `HERDR_KIT_DIR`, that folder); automatic
  update then leaves it there, while `hk update` run by hand or the installer run again moves it forward. The command of
  an unpacked archive: first delete the lines from `# >>> herdr-kit >>>` to `# <<< herdr-kit <<<` in your shell rc file,
  then run `sh <0.66.4 folder>/install.sh --in-place` from a terminal, and open a new terminal.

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
