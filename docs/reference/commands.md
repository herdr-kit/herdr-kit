<!--
SPDX-FileCopyrightText: 2026 Bogumił Wrona
SPDX-License-Identifier: MIT
-->

# Reference: Commands

Part of the herdr-kit reference ([index](README.md)).

<!-- manual:begin -->
## Commands

| Command | What it does |
| --- | --- |
| `hk init` | setup wizard (safe to re-run; keeps an existing config unless you say otherwise) |
| `hk add [path] [--name N] [--command "npm run dev"] [--start]` | add a project; `--command` adds a lazily started "Dev" tab |
| `hk remove NAME` | remove a project from the config |
| `hk open [session]` | sync the session and attach to it |
| `hk up [session\|all] [--dry-run] [--start P…] [--no-start]` | sync without attaching |
| `hk start [-s session \| --profile profile] [--with-autostart] PROJECT…` | start agents in the named projects only, without attaching (`hup` in your shell); `--profile` starts in a session of that profile (herdr-kit picks the session; a profile of another pool is refused); `--with-autostart` also starts the session's `autostart` projects |
| `hk down [session\|all]` | stop a session to free memory; layout and conversations come back on `hk open` |
| `hk handoff FROM TO [--agents a,b] [--dry-run] [--wait-minutes N] [--keep-layout] [--no-start]` · `hk handoff resume TO` · `hk handoff abandon TO` · `hk handoff abort` | move every agent of a session to another session (another Claude profile), each with a new conversation from its state file (or its old one with `conversation = "resume"`); see below |
| `hk migrate FROM TO (--agents a,b \| --project p,q \| --all) [--dry-run] [--wait-minutes N]` | move chosen agents of a running session into another running session of the same pool; `FROM` keeps running, the agents not chosen are untouched, and nothing runs by itself (see Moving agents between sessions) |
| `hk migrate status [--json]` · `hk migrate --settle FROM [--agents a,b] [--force]` · `hk migrate --undo FROM [--agents a,b] [--force]` | the moved-out ledger and the migrations in progress; confirm a move (the entries go) or give the agents back to `FROM` (the entries go and `FROM` starts them again) |
| `hk status [-v]` | agent states in all sessions (blocked and working first) |
| `hk context [session\|--all] [--watch] [--json]` | context size, prompt cache warm/cold and the cost of asking each agent now (see HQ) |
| `hk ci view [--once] [--json]` | a read-only terminal view of a CI board: what waits, on what, what is red or stuck (see below; off until `[ci_view]` is set) |
| `hk compact [status\|once\|log [-f]\|hold\|release\|halt\|resume\|reset AGENT\|install\|uninstall]` | automatic clear or compact of Claude agents at a convenient moment (see below) |
| `hk inbox [send\|read\|list\|hook]` | file mailbox for messages between agents, read at the recipient's next turn instead of waking it (see below) |
| `hk watch run NAME` / `hk watch status [--json]` | project scripts the daemon runs; the agent is woken only on change, blindness or heartbeat (see Watches) |
| `hk rules [status\|refresh [name]\|record\|verdict]` | the rules tree each `[[rules.repo]]` starts its agents from: what is in force, refresh now, a reviewer's verdict on a PR's sha (see Rules in force) |
| `hk priorities [hook\|show] [SESSION/AGENT] [--full]` | the project's priorities card: `hook` puts it into an agent's context at session start, `show` prints what an agent gets (see below) |
| `hk focus <project> [--tab LABEL]` | focus a project's workspace (and tab) and bring up its terminal window, e.g. from a notification's click action |
| `hk projects` | projects and their Herdr agent names |
| `hk profile list [--json]` · `hk profile show NAME [--json]` · `hk profile add NAME [--pool P] [--env KEY=VALUE …]` | the accounts (profiles) herdr-kit knows, with their pool, config folder and sessions; `show` also prints one `provider` line per Codex or Gemini provider of a profile (home, CLI version, tier, capabilities and why one is off; see Providers) and `[[profile]] providers` says which providers a profile runs; `add` writes a `[[profile]]` table (backup first); no command moves an existing profile to another pool (see Profiles and pools) |
| `hk pool list [--json]` | the pools: their profiles, sessions, whether they run an HQ, and which other pools they may see |
| `hk pool adopt PROFILE [--apply]` | move the state of the profile's sessions (inbox, handoff files, agents' compact state files) from the old place into the pool's own tree; prints the plan, `--apply` backs up first, writes a journal and deletes nothing; `--resume JOURNAL` finishes an interrupted run and `--undo JOURNAL` puts the files back; `--undo JOURNAL --force-journal` closes a journal that cannot be undone because a moved file changed (see Profiles and pools); `--apply`, `--resume` and `--undo` refuse while the compact daemon runs and take a lock (`state/adopt/.lock`), and `--apply` ends by naming the backup folder, which adopt never prunes |
| `hk placement [show [PROJECT…] [--all] [--probe] [--json] \| log [-n N] [--json]]` | where a new project's agent starts: `show` prints the decision `hk start` would make now for each project that has two or more sessions to choose between (the profile and session, the rule that decided and every candidate profile with its weekly figure), whatever `[placement] mode` is; it reads Herdr's session and agent lists and writes nothing; `--all` adds the projects with nothing to choose between, naming projects shows those; `--probe` first measures each candidate profile whose figure is none or stale, as `hk usage --probe` does (a person at a terminal only; an agent is refused); `log` prints the last placement rows of the compact log. An agent sees its own pool (and the pools its pool sees) and a last line counts the projects or rows of other pools it does not see, a project of another pool named to `show` answers like a project that does not exist, a person sees every pool grouped under `[pool <name>]` headings; a row whose pool cannot be told is hidden from an agent and shown to a person under `[no pool]` |
| `hk plugins [add\|remove\|sync] [id…]` | recommended Herdr plugins and shortcuts (list with no arguments) |
| `hk config [show [--origin] [--json] \| migrate [--dry-run] [--accept-changes]]` | edit the config in `$EDITOR` (validated when you save); `show` prints effective values, `--origin` the layer and file of each; `migrate` moves a version 1 file to version 2 (see Layers) |
| `hk trust [<project>\|<path>] [--dry-run] [--list]`, `hk untrust` | apply a project's own `.herdr/` files (tab commands, start prompts, agents), after you have read them (see Projects that bring their own config) |
| `hk doctor [--fix] [--json]` | check (and repair) the installation, show each component and your level (see Levels) |
| `hk update [--check]` | update now (normally automatic) |
| `hk release build vX.Y.Z [--out dist]` | maintainers: build the release archive and `SHA256SUMS` from a tag on `origin/main` |
| `hk uninstall` | remove the shell hook, shortcuts, plugin link and the `herdr-kit` and `hk` links in `~/.local/bin` (keeps your config) |

A session argument can be its name, its alias, or the part after the last dash (`work` for `claude-work`).
`hk` is a shell function for `herdr-kit`, and also a command next to it (`~/.local/bin/hk`, written by the
installer and by `hk doctor --fix`), so it works in a shell that did not read your rc file, such as an agent's.
`hk doctor` shows it in the `hk_command` row, moves a link that still runs another copy of herdr-kit with `--fix`,
and never replaces another program named `hk`. If `hk` clashes with
another tool, set `[shell] short_alias = false` and use `herdr-kit`.

