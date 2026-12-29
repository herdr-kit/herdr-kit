<!--
SPDX-FileCopyrightText: 2026 Bogumił Wrona
SPDX-License-Identifier: MIT
-->

# Reference: Agent names, profiles and pools

Part of the herdr-kit reference ([index](README.md)).

<!-- manual:begin -->
### Agent names

Claude Code agents start as `claude -n <name>`, so the name shows up in Claude and in `/resume`.
In Herdr the agent is called by the same name in lowercase (`API` → `api`), which is what you and
the HQ agent use with `herdr agent prompt/read/wait`. Extra panes get a suffix (`api-2`).

### Start prompts

`start_prompts` maps an agent's name (as written in `agents`) to a prompt that herdr-kit types into
that agent each time a new agent process comes up: its first start and every `claude --resume` after
a server restart. Use it for a start skill that restores what a restart loses, such as session-only
scheduled jobs. The prompt is sent once per agent process, and only while the agent is idle or done,
never while it is working; it should be safe to run twice.

### Several Claude Code accounts side by side

Give each Claude config folder its own session. The wizard offers this when it finds more than one
`~/.claude*` folder:

```toml
[[session]]
name = "claude-personal"
alias = "hp"
env = { CLAUDE_CONFIG_DIR = "~/.claude-personal" }

[[session]]
name = "claude-work"
alias = "hw"
env = { CLAUDE_CONFIG_DIR = "~/.claude-work" }
```

Herdr resumes agents after a restart with a plain `claude --resume`, so the session's `env` is what
keeps each one on the right account. herdr-kit starts each session's server with that env, and
panes inherit it. To move every agent of one session to another, use `hk handoff` (below).

With two or more sessions the wizard (since 0.62.0) also offers to name the accounts as profiles and group them into
pools (see Profiles and pools): it asks for a profile name and a pool per account and writes `[[profile]]` tables (and an
empty `[[pool]]` table for each pool other than `default`), with `profile =` in each session. A `~/.codex*` folder with the same suffix as a chosen Claude folder is offered as that profile's
`CODEX_HOME`; other Codex folders are left alone. The default answer is no (and `--yes` takes it), so nothing about profiles
is written unless you ask. With one Claude folder the wizard writes no profile and no pool.

### Profiles and pools

Since 0.61.0. A **profile** is one account's environment (its `CLAUDE_CONFIG_DIR`). A **pool** is a group of profiles that
may work together. **A pool is a hard wall**: `hk switch`, `hk handoff`, `hk migrate` and `hk inbox send` never carry anything from one
pool to another, and there is no flag or environment variable that lowers the wall. Moving a profile to another pool is a
change of the config file, nothing else. The read-only views follow the wall too: `hk map`, `hk status`,
`hk models`, `hk context`, `hk usage` (its rows, breakdown, messages and baseline), `hk inbox list` and `hk inbox read --as`,
`hk audit startup`, `hk projects`, `hk quality report`, `hk rules status|refresh`, `hk profile list|show`, `hk pool list`, `hk process` and `hk improve`
(an agent's records live in its pool's own HQ folder), `hk priorities show` (refused across pools), the summary line of a bare `hk compact`, `hk compact log` and `hk compact report` (an agent sees the lines of its own pool and the daemon's own; the daemon's own are the lines of the actions `halted`, `resumed`, `watchdog_*`, `proc_*`, `service_*`, `lane_error` and `model_guard_error` and the errors of a whole tick step that name no watch, repository or agent; the lines the daemon logs for a failing watch, rules repository or idle watch carry their pool, a new watchdog line about a project folder that is gone carries the pool of that project, an old `watchdog_*` line (no pool) that names a project folder that is gone or quotes the daemon's error counts as `default`'s, and any other line with no pool and no session, from an older release, counts as `default`; a last line counts what it left out; the restart lines of `hk compact log` included), `hk spawn-policy report` (its log lines carry the pool of the calling agent; a line without one counts as `default`; a last line counts what was left out) and the outcomes in `hk spawn-policy`, `hk msg-policy report` (the same: the hook logs the sender's pool, an older line counts as `default`, the unread and read ages list the mailboxes of the agent's own pool only, a last line counts the sends left out; a person on several pools gets one block per pool under `[pool <name>]` headings, each with the mailboxes of that pool's sessions, and `--json` stays one aggregate), the `hk switch` report, `hk watch status` and `hk watch run <name>` (a watch belongs to the pool of the session in its agent address; an agent sees and runs the watches of its own pool only, and another pool's watch, or one of a session that is not configured, answers like a name that does not exist; the daemon and a person in a plain terminal run any), `hk activate drift` and `hk activate soak` (the agents of the agent's pool and, for drift, the cache lines of their config folders), `hk activate classify` and `hk activate exercise` (the plugin caches of the sessions of the agent's pool only: a plugin installed only in another pool is not listed and `exercise` answers for it as for a plugin that is installed nowhere, running none of its hook cases; a last line, `"hidden"` in `--json`, counts the sessions left out; the `exercise_passed` and `exercise_failed` log lines carry the pool of the agent that ran it, and a person's carry none, so `hk compact log` shows them to that pool, or to a person, only), and `hk doctor` (a row that names a session, an agent, a project, a profile or a config folder carries the pools it names, and an agent is shown it only when it sees every one of them, so a row about both pools, such as two profiles sharing a settings file, is hidden from both; rows about the host stay; the hidden rows still count in the exit code and the level, and a last line, `"hidden"` in `--json`, says how many were left out). `hk config show` is refused to an agent when there is more than one pool (it prints every pool's profiles, sessions and projects, not keyed by pool, so it cannot be filtered by pool; on a config that does not load an agent is refused the same way unless the config files provably hold no pool but `default`; a person and one pool are unchanged), `hk trust --list` shows an agent the trusted folders of the projects its pools run (a folder that is no configured project is a person's only; a last line counts the folders left out, a person sees every folder grouped by pool; `hk trust` and `hk untrust` stay writing tools), `hk doctor --fix` is refused to an agent when there is more than one pool (it writes into every profile's config folder; a person runs it, and an agent may run it on a single pool), and `hk doctor` itself, on a config that does not load, gives an agent one line (the number of errors) when the config files mention a pool or an include, and the full error otherwise. `hk compact reset` of an agent touches the entries of its own pool only, `hk compact once` (the whole daemon pass over every pool) and `hk compact halt|resume` (the one halt file stops or lifts the compact daemon, the switch, the rules daemon, the watchdog and the status line for every pool) are refused to an agent when there is more than one pool (a person runs them from a plain terminal; a per-pool halt is not built; on a config that does not load an agent is refused the same way, with exit 3, unless the config files provably hold no pool but `default`), and `hk compact hold|release` act on the caller's own Herdr session only. `hk restart` and `hk activate reload` reach the agents of the caller's own pool only (a session of another pool, or one that is not configured, is one refusal with exit 3, and nothing is sent), and `hk start`, `hk up` and `hk down` reach the sessions of the caller's own pool only (no session means the agent's own, `all` its pool's sessions, also for `hk down`; a session of another pool or one that is not configured is the same one refusal, and the "unknown project(s)" error lists only the projects the agent sees; a person is unchanged, `hk down` without a session still stops the first configured one); `hk handoff` (and `resume`, `abandon`) by an agent on a config with more than one pool needs both sessions in the agent's own pool (one refusal, exit 3, that names the caller's pool only, also for a session that is not configured; `hk handoff abort` and the detached `--run` of a plan name no session and are refused to an agent on a config with more than one pool, with exit 3 and one line that names the caller's pool only, before anything is written, because the abort flag is one switch for every pool and `--run` is a side door past the session checks: a person sets the flag, or an agent of a single-pool config; on a config that does not load, an agent is refused the same way unless the config files provably hold no pool but `default`; the daemon's own handoffs of `hk switch` are unaffected); `hk pool adopt` gives an agent the same refusal for a profile of another pool and for one that does not exist, and never prints the profile list to it. An agent of no configured session (`HERDR_ENV` set, but its session is not in the config or its Herdr socket is missing or is not a Unix socket) on a config with more than one pool is refused with exit 3 and one line on stderr by the acting commands and by the views that read logs or stores, before anything is read or written; the other walled views show it an empty view and exit 0 (all rows hidden, the last line counts them). A person in a plain terminal sees every pool,
grouped by pool; an agent sees its own pool, and a last line says what it left out ("3 projects of another pool hidden").
`[[pool]] sees = ["other"]` widens an agent's view of names to that pool, never its mailboxes: `hk inbox read --as` stays
within the agent's own pool. `HERDR_ENV`, `HERDR_SESSION` and the Herdr socket path are checked against each other (the socket path must be a Unix socket that exists; a regular file, a directory or a dangling link there does not count), but an
agent that rewrites all of them can still pass as another pane, and an agent that unsets `HERDR_ENV` is treated as a person at a plain terminal; the wall is herdr-kit's own, not an OS sandbox.
A diagnosis command prints what it can on a config that does not load and fails closed only where the wall needs the
config: a person at a plain terminal gets every line (and one stderr line says the config did not load), an agent only
when the config files prove that no pool but `default` can exist (`config.toml` and `machine.toml`, each absent or a regular file
without the word `pool` or `include` outside comments, without a backslash and without a line separator TOML does not
know; a file that cannot be read counts as not proven), otherwise it is refused
with exit 3 (run it in a plain terminal, or fix the config, `hk doctor`); today the three log reports: `hk compact log|report`, `hk msg-policy report` and `hk spawn-policy report` (`hk spawn-policy outcomes` and `hk msg-policy snippet` read the config itself and still stop on it).

Known limits (a command leaves this list in the release that walls it):

Operator tools whose data is not kept per pool (every profile's agent files, host
processes, the CI board), so an agent can still read them:

- `hk agents status`: the agent catalog (`agents.toml`) is installation-wide by design; its targets are profile folders and project folders with no session behind them, so there is no pool to filter by
- `hk lanes status`: lists host processes by program (arguments are not printed), which any process of the same user can see with `ps`
- `hk ci`: shows a host CI board feed whose model has no herdr-kit pool field (its `pool` is a CI runner pool)

Writing tools that act on a project of any pool, as do the other operator tools above:

- `hk trust` and `hk untrust <project>` (a name that is neither a project nor a folder is answered with the list of every pool's projects)
- `hk quality note`
- `hk lanes release`
- `hk rules verdict|record`
- the config editing commands: `hk config` (edit) and `hk config migrate` (the config-file migration; it is not `hk migrate`, which moves agents between sessions and is walled by pool)
- `hk add` and `hk remove` edit the one project list that every pool shares
- `hk init` and `hk uninstall` act on the whole installation (the config, the shell hook, the Herdr config and the daemon units); an agent can reach them like the config editing commands above, and no refusal is built in this release
- `hk plugins add`, `hk plugins remove` and `hk plugins sync` write the plugin links of the installation
- `hk release build` builds a release archive of the installation
- `hk agents generate` writes the subagent definitions of the installation, not per pool

Host acts (not per pool; they write no pool data):

- `hk open`: refuses inside any pane; syncs the session's workspaces and agents (it starts the session's server if needed), then attaches the caller's own terminal; a person runs it from a plain terminal
- `hk focus`: focuses a workspace in the Herdr UI and reads no pool data
- `hk compact install` and `hk compact uninstall`: install or remove the host daemon that every pool shares (the platform operator deploys it from a pane: `hk compact install --release <tag>`)
- `hk compact run`: the daemon loop; the doctor and the setup wizard tell a host without a service manager to run it in a terminal that stays open, which may be a pane, so it is not refused (`hk compact once` is, to an agent on several pools)
- `hk compact watchdog`: the liveness check of that daemon (it alarms once per problem and logs the recovery); a service timer runs it; it reads the project list of every pool and prints the names and paths of project folders that are gone, to whoever runs it
- `hk update`: updates the code of the installation that every pool shares, and also syncs plugins and keybindings and sends `server reload-config` to every running session (host and Herdr config, not pool data)

With one account you do nothing. Every session already has a profile (an implicit one, named after its config folder),
all of them in the pool `default`, and a config without `[[profile]]` or `[[pool]]` behaves as it always did.
`hk profile list` and `hk pool list` show what herdr-kit sees.

Rollout order: install the release first (`hk compact install --release v0.61.0`), then write `[[profile]]` and
`[[pool]]` into the config. Rollback warning: installing the previous tag alone is unsafe once profiles are in use. An
older release ignores them in `config.toml`, so a session whose config folder comes only from its profile would start
under the default Claude account (possibly the other pool's), and 0.60.x refuses a `machine.toml` that has `[[profile]]`
(every `hk` command fails). Go back in this order: 1. give each such session its own
`env = { CLAUDE_CONFIG_DIR = "..." }`; 2. in the same edit remove `profile =` from the sessions and `[[profile]]` /
`[[pool]]` from `config.toml` and `machine.toml`; 3. install the previous tag. A config that uses `{pool}` in `state_file` does not load on 0.62.0 or 0.61.0 (every `hk` command fails with a config error): remove `{pool}` from `state_file` before installing an older tag. A release before 0.62.0 shows every pool in
every view, keeps all state in one place and only stores `pool.sees` and `pool.hq`; per-pool state, once adopted, is not read
by it. After `hk pool adopt --apply`, rolling back to 0.61.0 is: stop the daemon (`hk pool adopt --undo` refuses while it runs; `hk compact uninstall`, and `hk compact install --release <tag>` afterwards), run `hk pool adopt PROFILE --undo
<journal>` for each journal in `state/adopt/` (newest first; the journal lists every move with its old
path, new path, backup and sha256; a journal that is already `undone` is refused, a `planned` one has moved nothing and is only marked `undone`, and a `moving` one whose moved file changed after the move is closed with `--undo <journal> --force-journal`, which leaves that file where it is and lists it under `kept`), install `v0.61.0`, and remove the `[[profile]]` / `[[pool]]` tables as above.

For accounts that must stay apart (work and private, two employers), name them and give each its own pool:

```toml
[[pool]]
name = "work"

[[profile]]
name = "acme"
pool = "work"
env = { CLAUDE_CONFIG_DIR = "~/.claude-work" }

[[session]]
name = "work"
profile = "acme"
```

`docs/examples/work-and-private.toml` is a complete file with two pools. `hk profile add NAME --pool P --env
CLAUDE_CONFIG_DIR=~/.claude-x` writes the `[[profile]]` table for you, after a backup of the config. A pool that does not
exist yet is created by the profile that names it; add a `[[pool]]` table for it so `hk doctor` stays quiet. Give each
profile its own `settings.json`, `CLAUDE.md` and `projects` folder (copy them, do not symlink): a file shared across the
wall is a hole herdr-kit cannot close, and `hk doctor` warns about it.

State follows the pool. For a pool other than `default`, the mailboxes, the handoff files, the compact state file of each
agent (`<agent>.md`) and the `hk switch` state live under `~/.local/state/herdr-kit/pools/<pool>/`; `default` keeps
today's paths, so an install with one pool changes nothing. A profile that already has state and moves into another pool
leaves it in the old place: `hk doctor` says so (`pool_state_unadopted`), the daemon reads nothing there, and
`hk pool adopt PROFILE` moves it (plan first; `--apply` copies every file to the backup folder, writes a journal in
`state/adopt/` (under `~/.local/state/herdr-kit/`) that lists every move with its backup, then moves; `--resume <journal>` finishes an
interrupted run and `--undo <journal>` puts the files back, also a move that died between the link and the removal of its source (`--apply`, `--resume` and `--undo` refuse while the compact daemon runs, because it writes the files adopt moves and a move across file systems would lose what it appends meanwhile: run `hk compact uninstall` first and `hk compact install --release <tag>` after (the check is the daemon's own `daemon.lock`, so a `daemon.pid` left by a killed daemon does not refuse); they also take a lock on `state/adopt/.lock`, so a second run is refused; the plan without `--apply` needs neither; the backups adopt makes are never pruned by it, remove the ones you no longer need by hand once the new place works) (`--force-journal`, valid only with `--undo`, closes a journal in which a moved file changed after the move: everything that can be put back is, that file stays where it is and is listed as left where it is, and the journal is marked `undone`, so a new `--apply` is not blocked; an old place taken by another file is never overridden: move or remove that file, then repeat the command); a journal is read only from `state/adopt/`, and every path in it must be an absolute path without `..` and without a link on the way, from the old place of its kind of state to the new place of that very file in the pool's tree (and a backup inside the backup folder), and a journal of another profile or pool is refused to an agent like any profile of another pool, otherwise the command refuses before touching anything; nothing is deleted; an agent file that another pool's agent of the same name also uses is left in place and listed, and the pool starts
without it, as it does without the old switch state). The inbox is merged file by file (a target that already holds the
same bytes is listed and left; the abandoned-marker names are exact). It refuses only for a real conflict: a target with
other content, a folder where a file is wanted (or the reverse), or a link in the way (also in a folder above it); a file
that appears at a target after the plan is never overwritten (the run rolls back). The compact daemon's own files, the log and the `hk handoff abort` flag are not per pool. `hk switch` acts
on one pool at a time (`--pool P`; an agent acts on its own). This holds for a config whose only pool is `default`
unchanged; a config with one pool of another name (all sessions in `work`) reads its state from `pools/work/` too, so old
unread messages and handoff and switch files stay unseen until `hk pool adopt`. An agent may not adopt or add a profile of
another pool.

A pool that runs an HQ (`[[pool]] hq = true`, with `features.hq = true`) has a coordinator of its own: the project `hq` for
`default` (folder `[hq] path`, as before) and `hq-<pool>` for any other pool, in `~/.local/share/herdr-kit/pools/<pool>/hq`,
run only by the sessions of its pool and seen only by them (`hk start hq-<pool>` works like `hk start hq`). `[hq]` settings
(`agent_args`, `model`, `effort`) apply to all of them. With sessions in one pool only there is the single `hq`, exactly as
before. With sessions in several pools only `default` has an HQ by default: a coordinator for any other pool needs `hq = true`
on its `[[pool]]` table and `features.hq = true`. `hk doctor` warns when a pool asks for one and the feature is off
(`pool_hq_off`), and when a pool runs sessions but has no coordinator (`pool_hq_missing`; a `default` pool nobody is in never
counts). Several pools are counted over every `[[session]]` of the config, also those `machine.toml` leaves off this host: a
host that runs one session of a multi-pool config is still a multi-pool install. `hk doctor` warns when one shared-memory entry joins the folders of two pools' HQs (`pool_hq_memory`).

