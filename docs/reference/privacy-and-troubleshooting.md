<!--
SPDX-FileCopyrightText: 2026 Bogumił Wrona
SPDX-License-Identifier: MIT
-->

# Reference: Troubleshooting and privacy

Part of the herdr-kit reference ([index](README.md)).

<!-- manual:begin -->
## Troubleshooting

- `hk doctor` lists every problem with the command that fixes it (`--json` for scripts).
- Logs: `~/.cache/herdr-kit/update.log`, session servers started by herdr-kit
  `~/.cache/herdr-kit/logs/<session>.log`, plugin hooks `herdr plugin log list`.
- herdr-kit only adds things: it never closes workspaces or panes. The one exception is the `CI` tab of the HQ
  workspace, which reconcile closes when `[ci_view]` is off (only a tab whose panes are all labelled `CI`, never the
  last tab of the workspace). To drop a project's workspace, close it in Herdr after `hk remove`.
- `pane_history` and other Herdr settings stay in `~/.config/herdr/config.toml`. herdr-kit only
  owns the block between its `>>> herdr-kit` markers, so keep your own settings above that block.

## Privacy

herdr-kit sends no data to its authors and has no telemetry. Your config, state files, logs and the
agents' transcripts (read locally, for example to size a session for compact) stay on your machine.
It uses the network only in the cases below, always through your own tools and with your own
credentials.

- **Installer** (`install.sh`):
  - Clones herdr-kit from the configured source (`HERDR_KIT_SOURCE`, or `HERDR_KIT_REPO` on GitHub).
    It uses `gh repo clone` when `gh auth status` succeeds, otherwise `git clone` over SSH.
  - For an HTTPS clone it sets git's credential helper for github.com in that checkout to
    `gh auth git-credential`. From then on every fetch of the checkout, including the automatic daily
    one, sends your `gh` token to GitHub.
  - It installs Herdr with `curl -fsSL https://herdr.dev/install.sh | sh` only after a yes on the
    terminal or with `--yes`. Without a terminal and without `--yes` it stops and asks you to install
    Herdr yourself.
- **Updates**: `git fetch` against the remote of your herdr-kit checkout (managed installs only). It runs
  from:
  - `hk update`;
  - `hk doctor`, which checks for a newer release;
  - `hk compact install --release`;
  - the automatic check, at most once a day, started when a shell starts (`shell-init`) and when a Herdr
    server starts. `[features] auto_update = false` turns it off.
- **Herdr plugins**: `herdr plugin install <source> --yes --ref <ref>` downloads plugins from their
  GitHub repositories, for the items in `[plugins] install` (`"recommended"` stands for every
  recommended entry of the shipped `catalog.toml`). It runs on `hk plugins sync`, `hk doctor --fix`,
  and after every update (manual or automatic), which also upgrades a plugin when the catalog moves
  its pinned ref.
- **CI status** (`[features] ci_status`, on whenever `gh` is installed unless set to `false`):
  `gh run list` for the current branch of each project's workspace, to GitHub with your `gh` login.
  It runs for every workspace when a Herdr server starts and when you run the "Refresh CI status"
  action, and for one workspace when you switch to it (at most every two minutes).
- **Commands you configure run as you**: tab commands, start prompts, `restart_precheck` and the
  restart prechecks of `hk restart` (the example ones run a project's `mise run …:status` task) may use
  the network as those commands do.

Notifications, the terminal title and the connection to Herdr are local. The coding agents that
herdr-kit starts (Claude Code and others) talk to their own providers under their own terms;
herdr-kit does not change what they send.

