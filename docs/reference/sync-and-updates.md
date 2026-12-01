<!--
SPDX-FileCopyrightText: 2026 Bogumił Wrona
SPDX-License-Identifier: MIT
-->

# Reference: Sync across machines and updates

Part of the herdr-kit reference ([index](README.md)).

<!-- manual:begin -->
## Sync across machines

herdr-kit has no sync of its own; use the tool you already use for dotfiles (chezmoi, a git repo,
Syncthing with an allow-list). Directories follow XDG:

| Directory | Holds | Sync? |
|---|---|---|
| `~/.config/herdr-kit/config.toml` | your declarations: sessions, projects, features, compact rules | **yes** |
| include files you chose (under `~/.config/herdr-kit/`, see Layers) | shared display settings | yes, if you want them everywhere |
| `~/.config/herdr-kit/machine.toml` | this machine's paths, `CLAUDE_CONFIG_DIR` per session, sessions on this host | **never** |
| `~/.local/state/herdr-kit/` | daemon log, holds, compact state files, `backups/`, the HQ workspace `hq/` (default `[hq] path`) | **never** |
| `~/.local/share/herdr-kit/` | the herdr-kit checkout, `releases/<tag>`, `exercises/` | no (machine-local) |
| `~/.cache/herdr-kit/` | logs of session servers, update log, throwaway files | no |

Sync `config.toml` and the include files you chose; never `machine.toml`, the state dir, the HQ
workspace or backups. Values that differ per machine (paths, `CLAUDE_CONFIG_DIR` profiles, which
sessions run here) go in `machine.toml` once your config is version 2 (see Layers); with a version 1
file they live in `config.toml`, so use your sync tool's templating for them.

Backups that herdr-kit writes (for example when `hk init` replaces a config) go to
`~/.local/state/herdr-kit/backups/<file>.bak-<YYYYmmdd-HHMMSS>`. Older versions, and edits made by hand,
may have left `config.toml.bak-*` files and an `exercises/` folder in `~/.config/herdr-kit`. herdr-kit
never moves or deletes them; `hk doctor` lists them under "config dir", and you can move them by hand.
Exercise cases are read from `~/.local/share/herdr-kit/exercises/` first and then from the old folder.

The HQ workspace is `~/.local/state/herdr-kit/hq` unless you set `[hq] path`. Before 0.10.6 it was
made in `~/.config/herdr-kit/hq`; a workspace already there stays in use, and `hk doctor` notes it. To
move it, stop the HQ agent, move the folder by hand, set `[hq] path` to the new place (for example
`~/.local/state/herdr-kit/hq`) and start HQ again; its conversation is tied to the folder, so it starts
a new one there. Keep it out of the herdr-kit folder (`~/.local/share/herdr-kit` in an install): an
agent there reads herdr-kit's own `CLAUDE.md`.

Example `.chezmoiignore` (chezmoi installs everything it manages, so list what to leave out):

```text
.config/herdr-kit/machine.toml
.config/herdr-kit/hq
.config/herdr-kit/hq/**
.config/herdr-kit/exercises
.config/herdr-kit/exercises/**
.config/herdr-kit/*.bak*
.local/state/herdr-kit
.local/share/herdr-kit
.cache/herdr-kit
```

Or, with a git repository rooted at `~/.config/herdr-kit`, a `.gitignore` that allows only the config:

```gitignore
*
!.gitignore
!config.toml
# add each include file you chose, e.g. !display.toml; machine.toml stays ignored
```

## Updates

herdr-kit checks for a new release at most once a day, in the background, when a shell starts or a
Herdr session starts. It updates only if you have not modified its files. After an update it
refreshes the shortcuts, installs or upgrades catalog plugins, and reloads running sessions. The next shell prints one line
about it. Changes are listed in [CHANGELOG.md](../../CHANGELOG.md). Opt out with
`[features] auto_update = false`. Update Herdr itself with `herdr update`. Automatic updates need a git
install; an install from a release archive is updated by installing a newer archive. A git install leaves
out the files for working on herdr-kit (its mise config, which mise would ask you to trust); the
installer sets that up, and the next update does it for installs made before.

