<!--
SPDX-FileCopyrightText: 2026 Bogumił Wrona
SPDX-License-Identifier: MIT
-->

# Reference: Plugin updates, dialogs and restarts

Part of the herdr-kit reference ([index](README.md)).

<!-- manual:begin -->
### Plugin updates in running agents

A Claude Code plugin update (`claude plugin update`, or a marketplace with `autoUpdate`) changes only
the shared plugin cache on disk; every running agent keeps the version it loaded until
`/reload-plugins` or a restart. `hk activate` closes that gap:

```bash
hk activate                   # drift: per agent, when it loaded its plugins and which ones changed since
hk activate reload --dry-run  # which agents would get /reload-plugins
hk activate reload            # type /reload-plugins into idle agents, check for "Reloaded:"
hk activate reload --session sandbox   # one session first, then the rest
```

An agent "loaded" its plugins at the later of its process start (`herdr pane process-info`; `/clear`
and `/compact` keep the process) and its last `/reload-plugins`. `reload` only touches agents that are
idle (or done) and not on `hk compact hold`; working agents are skipped and show up again in the next
run (an agent whose turn has ended while background subagents run counts as idle). It skips the
focused pane of a session you are attached to and re-reads each agent's state and hold just before
typing. It also runs the precheck `hk restart` runs (the compact rule's `restart_precheck`; an agent in
`restart_precheck_required` without one is skipped), also with `--dry-run`. Prechecks run one agent after
another and may take up to 60 s each, so a bulk reload of several such agents can take minutes. It never passes `--force`: a reload that would add or remove an MCP or LSP server is refused by
Claude Code and reported. Plugins with monitors still need a restart. `drift` also warns when Claude
Code is about to delete an old version folder (14 days after the update), which ends any agent still
running that version. Reloads are logged to the compact log (`hk compact log`).

Each stale agent also shows its age: days since the version it loaded was superseded (that version's
`.orphaned_at`, or the install of the current version when no marker is left) and, when the loaded
version is known, days until Claude Code deletes it. A restart ladder is flagged per agent: `restart due`
(idle, no hold, day 7 or later; `hk restart` can restart it in the night window), `restart once idle` (busy
or held, day 7–9) and `to the owner` (busy or held, day 10 or later: a person decides).
`--json` carries the per-plugin detail (`age`) and the step as `restart_step`: `"restart"`, `"wait"`, `"owner"`
or `null` (the deprecated field `due` was removed in 0.10.4).

Before and during a rollout of a plugin release:

```bash
hk activate classify                    # impact class A/B/C/normal per recently updated plugin, soak, quiet window
hk activate exercise --plugin guard-plugin           # synthetic deny/allow cases against the installed hooks
hk activate soak --since 00:46 --session work --agent operator   # tool calls and hook errors/blocks since then
hk activate soak --since 00:46 --agent operator --class C --ring 01   # verdict: PASS/WAIT/INCONCLUSIVE/ALARM (exit 0/3/4/1; 2: unknown --plugin; a pool-wall refusal is also exit 3: it prints nothing on stdout and one line on stderr)
hk activate soak --since 00:46 --plugin guard-plugin --class C      # only this plugin's new version is under soak
hk activate soak --since 16:21 --session work --class C --ring 2b   # the last ring, closing the rollout (2a's minimums)
```

`classify` diffs the installed version against the previous version folder still on disk: docs, skills,
agents and commands only is A; hook code is B, or C when a changed hook (or a library next to a blocking
hook) can deny or block; an MCP/LSP server, monitor or major version is a normal change for the owner;
no previous version on disk counts as C, and so does a change of hook wiring (`hooks/hooks.json` or the
`hooks` key of `plugin.json`) in a plugin that has a blocking hook. It is a heuristic that errs towards C; Herdr confirms the class
by reading the diff. Exercise cases live in `~/.local/share/herdr-kit/exercises/<plugin>.json` (older
installs kept them in `~/.config/herdr-kit/exercises/`, which is still read when the new one has no file; a list of
`{name, hook, input, expect: "deny"|"allow", files?, requires?, env?}`). Each case runs with HOME, XDG_*
and its working directory in a scratch directory, so a hook writes no real log or state; only the user's
`<plugin_config_dir>/<plugin>.json` is copied in, `files` go to the work dir, and `requires` lists what must be
there (`~/…` in the scratch home). A missing requirement, an exit other than 0/2, or a hook that lets the
command through while complaining (stderr, `systemMessage`: it failed open) is `cannot-evaluate`; a missing
script or an exit other than 0/2 is an `error`. An exercise needs at least one must-block and one must-pass
case. `soak` counts each agent's events from the later of `--since` and the time it loaded its plugins
(process start, `hk activate reload`, or `/reload-plugins` in its transcript, as `drift` shows): events from
before the load say nothing about the version under soak, and hook errors or blocks from before it are not
alarms for it. The version under soak is the plugins named with `--plugin` (repeatable), or every installed
user-scope plugin (an agent then counts only when `drift` calls it current; a release is usually installed
before `--since`, so "installed after `--since`" would miss it). An agent that loaded its plugins before such an
install still runs the old version: it counts no events, shows `old version` with the note "not on the version under soak", and is left
out of the ring's minutes; when no selected agent is on the version, the verdict is WAIT, never PASS. The same
holds, failing closed, for an agent whose load time is unknown (note "load time unknown: not counted", as
`drift` calls it stale) and for every agent of a session whose installed plugins cannot be read (note "version
under soak unknown"). A `--plugin` that matches nothing installed in a selected session is an error (exit 2,
"--plugin X: not installed in <session>"), never a soak of everyone. Without `--session` every configured
session is checked, including ones not running and ones with another `CLAUDE_CONFIG_DIR`: use `--session`
when the plugin is installed only in some sessions. A stuck or blocked status raises an ALARM
even for an agent not on the version: conservative, by design.
The ring's minutes run from the latest start among agents on the version that made tool calls (among all of
them when none did), so every counted agent has soaked at least that long. The table shows each agent's start
(`from 20:43`); JSON gives per agent `from` (null for an agent not on the version), `loaded_at`, `on_version` and `note`, and the ring's `minutes`.
The `/reload-plugins` lookup reads only the last 8 MiB of a transcript: a reload further back is not seen,
and the load time falls back to an earlier one (the process start or `hk activate reload`).
With `--class`, `soak` sums the tool calls of the selected agents and gives the soak verdict: ALARM
on any hook error or block, a stuck agent or a watchdog alarm; INCONCLUSIVE when 24 h pass without the
minimum events.

`classify` and `exercise` read the marketplace and the per-plugin config folder from `[activate]` (a
top-level section; herdr-kit before it existed ignores it). Both are empty by default:

```toml
[activate]
marketplace = ""         # default: every marketplace; a name limits classify to it and completes a bare --plugin name
plugin_config_dir = ""   # default: none; a folder such as "~/.config/acme" has <dir>/<plugin>.json copied
                         # into an exercise's scratch home
```

With no marketplace, `classify` looks at every user-scope plugin and a bare `--plugin` name must match exactly one
installed plugin (otherwise name it as `name@marketplace`). An organisation that publishes its plugins in its
own marketplace sets its values (e.g. `marketplace = "acme"`, `plugin_config_dir = "~/.config/acme"`);
`--marketplace <name>` overrides the key for one run of `classify` or `exercise`. `plugin_config_dir` must start
with `~/`, since it is mirrored to the same place under the scratch home. Releases up to 0.9.9 had one
organisation's marketplace and folder as defaults; to keep that behaviour, write those values in the config
before installing a newer release. Do not write `marketplace = ""` or `plugin_config_dir = ""` while you may still
roll back to 0.9.9 or older: those releases reject an empty value, and the whole config with it, so the
daemon stops acting. Leave the keys out instead; they then take the new defaults.

### Permission dialogs that stop agents (`[dialogs]`)

Claude Code shows some permission dialogs even under `--dangerously-skip-permissions` (for example "This shell -c
script runs rm and could not be checked"), and an agent nobody watches then waits. Guards that refuse such commands
first (a `PreToolUse` hook) are lists of shapes, so some dialogs still get through. Since 0.10.3 the compact daemon
can make each one visible:

```toml
[dialogs]
watch = true                 # default false: the daemon reads no pane
report_to = "hq"             # agent of the same session that gets one line per dialog; "" = only the file
corpus = "~/.local/state/herdr-kit/dialogs.jsonl"
retention_days = 30
```

When the daemon sees a Claude agent `blocked`, it reads the pane once per dialog and writes one JSON line: time,
session, agent, pane, the dialog's `kind`, header, reason and question, and the command. A permission dialog ("Do you
want to …?") is `permission`; its reason may span lines in the `│` gutter, and an auto-deny countdown is left out. A
question dialog (AskUserQuestion) is `question`: its tab row is the header, the question is the question, its options
joined with ` | ` are the reason, and it has no command. A screen neither shape matches is `unknown` and keeps its last
six non-blank lines as `screen`. Secrets are redacted before the
write: values of assignments whose name holds TOKEN, SECRET, PASSWORD, API_KEY, PRIVATE_KEY or CREDENTIAL, known
token shapes (GitHub, OpenAI-style `sk-`, Slack, AWS access keys, 1Password service accounts, JWTs, age and PEM
private keys), `Bearer` tokens, the values of `--token`/`--password`/`--secret`/`--api-key` and of `-p` in
MySQL commands, `key: value` and JSON pairs with such a key, URL credentials, secrets carried in a URL path (a random
`/private_<token>` path, Slack, Discord and Telegram webhook or bot URLs), `Basic` auth, and long opaque strings
become `[REDACTED:sha256:<8 hex>]`. The file has mode 0600; records older than
`retention_days` are dropped on the next write. The `report_to` agent gets one line, marked as information, with the
first 80 characters of the redacted command (a question: its options; `unknown`: the end of the screen) in
backticks, as data; not when the blocked agent is that agent, not when the daemon is halted.
The same dialog is recorded again only after it closed; a countdown on screen does not make it a new one. The daemon never answers a dialog.

The keys are `user` class: only your own config file may set them.

### Restarting an agent (`hk restart`)

```bash
hk restart release-bot --dry-run                # conditions and the launch line, nothing sent
hk restart release-bot                          # in 03:00-05:30, plugin day 7+, idle 15 min, no hold or background work
hk restart web --reason "reload refused" --outside-window "reload refused"
hk restart web --fresh --reason "model change" --outside-window "model change"   # a new conversation, no --resume
hk restart-precheck deploys --dir ~/src/app     # a precheck from the config on its own (exit 0 = clear)
```

A new `claude` process in the agent's pane that resumes the same conversation. `hk restart`
checks each condition itself: idle or done (an agent with background subagents, shells or Monitors, running
or stale, is not), idle for 15 minutes (the compact rule's `restart_min_idle_minutes`; an agent its own session
cron wakes every 10 minutes is never idle that long, so give its rule a lower value), no hold from anyone (an HQ lease blocks it), the 03:00–05:30 window
unless `--outside-window` names why, plugin day 7 or later unless `--reason` names why, a process started as
`claude`, and the compact rule's `restart_precheck`: a shell command it runs (60 s) that must exit 0. Agents
matching `[compact] restart_precheck_required` (globs) are refused when their rule has no precheck. The
command can be anything; `hk restart-precheck <name>` (below) runs checks defined in the config.

It holds the agent for the whole restart and asks it to write its state file with its session crons; the
answer is read from the agent's own text in the transcript: `READY-FOR-RESTART` must name an existing state
file with the background-tasks section (`state_section`, below), `DEFER-RESTART` stops. Right before `/exit` it checks status,
background work, holds, window and precheck again; any change stops. After `/exit` it puts the shell back in
the same working directory, starts `claude` with the same flags and `--resume <conversation>`, checks the
new process's directory and flags, sends the resume prompt (the rule's, or a restart one instead of the
default that speaks of /clear) plus "re-create your session crons, run CronList", and waits for `RESUMED` in
a transcript of the same Claude profile. Every failure after `/exit` raises an alarm. Each step is logged
with herdr-kit's version and sha. When `/exit` asks "Background work is running", it picks "Exit and stop tasks" only when that work
is session crons alone (no running or stale subagent, shell or Monitor in the transcript, only scheduled
tasks listed): the agent has written them down and answered READY. Otherwise it picks "Stay", raises an
alarm (`restart_aborted_background`) and stops. Measured on a sandbox session, `--resume`
brought a session cron back with its id, so the resume prompt says: CronList first, re-create only the
missing ones, no duplicates. The session crons are checked as in `hk handoff` (see
[Session crons across a new process](messaging-and-handoff.md#session-crons-across-a-new-process)): a cron still missing after the
second prompt raises an alarm (`restart_crons_missing`) and the restart ends as failed.

`--fresh` starts a new conversation instead of `--resume`, for a change that takes effect only in a new process,
such as the configured `model` or `effort`: a resumed conversation would be read again on the new model with a cold
cache. The checks are the same. The prepare prompt asks for a state file written for an agent that knows nothing
of the conversation, with the background-tasks section and a "First step after the restart" section (asked for,
not checked). The new process starts with the same flags and no resume flag, and a new process that still resumes
fails the restart. Its first prompt names the state file `READY` named and the old transcript, to search only for a
detail the state file lacks (or says it was not found). The project start prompt comes from the Herdr plugin hook, as on every start.

The texts it sends are keys of a top-level `[restart]` section. Their defaults come from the message catalog
of `[ui] language` (English by default; `"pl"` gives the Polish texts herdr-kit sent before the catalogs, word
for word; see [Languages](languages-and-plugins.md#languages)). A key you set wins over the catalog:

| key | placeholders | what it is |
|---|---|---|
| `prepare_template` | `{why}` `{id}` `{state_file}` `{agent}` `{session}` `{state_section}` … | asks for the state file; must ask for `READY-FOR-RESTART id={id} state=<path>` or `DEFER-RESTART id={id}` |
| `resume_template` | as above | after `--resume`; a compact rule's own `resume_template` still wins |
| `resume_tail_template` | as above | always appended; must ask for `RESUMED id={id}` as the first line |
| `state_section` | — | the heading `READY` is accepted with; keep it in line with the prompts |
| `age_reason_template` | `{age_days}` | `{why}` when neither `--reason` nor `--outside-window` is given |
| `prepare_fresh_template` | as `prepare_template` | `--fresh`: asks for a state file for a new conversation; same answer lines |
| `fresh_template` | as above, plus `{transcript}` | `--fresh`: the first prompt of the new conversation, also when a compact rule has its own `resume_template` (that one speaks of a resumed conversation) |
| `fresh_tail_template` | as `prepare_template` | `--fresh`: always appended; must ask for `RESUMED id={id}` as the first line |

The `READY-FOR-RESTART`, `DEFER-RESTART` and `RESUMED` lines are the protocol and are not configurable. A
template with an unknown placeholder is a config error (`{{ }}` for a literal brace).

Restart prechecks are data. `hk restart-precheck <name> [--dir D] [--timeout S]` runs the check `<name>`
in `D` and exits 0 only when it read a clear state; anything it cannot read fails closed. herdr-kit ships no
checks: each is a `[restart.prechecks.<name>]` table in your config. A table is the full spec of its check, so a
table with only `timeout` is a config error ("set either command or all"). Releases up to 0.9.9 had three
checks built in; they are now an example to copy,
[docs/examples/restart-prechecks.toml](../examples/restart-prechecks.toml) (a release train status and an
incident mode read from a project's `mise` tasks, and a group of both). A config that uses them by name must
define them before it moves to a release without them, or `hk restart-precheck` says "unknown check".

```toml
[restart.prechecks.deploys]
command = ["./scripts/deploy-status", "--json"]   # argv, run in --dir; "{dir}" is replaced by it
label = "deploy-status"        # the name in messages (default: the check's name)
timeout = 60                   # seconds; --timeout overrides
dir_files = ["mise.toml"]      # optional: --dir must exist and hold one of these (--dir becomes required)
dir_message = "not a deploy checkout"
json_null = "freeze"           # stdout is a JSON object; this field must be present and null
json_list = "deploys"          # and this a list whose items each have a string item_field...
item_field = "env"
item_deny = ["prod"]           # ...that is not one of these (case-insensitive)
item_noun = "deploy"           # "deploy d1 in prod"
ok_message = "clear: {count} deploy(s)"

[restart.prechecks.oncall]
command = ["oncall-status"]
expect_lines = ["quiet"]       # the non-empty stdout lines, stripped, must be exactly these

[restart.prechecks.all-clear]
all = ["deploys", "oncall"]    # run in order, stop at the first that is not clear

[restart.prechecks.deploys-during-freeze]
command = ["gh", "run", "list", "--workflow", "redeploy.yml", "--json", "databaseId,status", "--jq", "{runs: .}"]
json_list = "runs"
item_field = "status"
item_deny = ["in_progress", "queued", "waiting", "pending", "requested", "action_required"]
until = "2026-10-30"           # a local date (or date and time): from then on this check runs...
fallback = "all-clear"         # ...this one instead and says so, so a temporary check cannot outlive its date
                               # (no time zone in until; a fallback that leads back here is a config error)
```

With neither `expect_lines` nor `json_*`, exit 0 is enough. Then point a rule at it:
`restart_precheck = "~/.local/share/herdr-kit/releases/current/bin/herdr-kit restart-precheck all-clear --dir ~/src/app"`.

Rollout order for every key in `[activate]` and `[restart]`: install the release that knows the key first
(`hk compact install --release vX.Y.Z`), then write the key into the config; to roll back, remove the key
first, then go back to the previous release. An older release ignores both sections (unlike a new key in
`[compact]`, which it rejects), but the order keeps every key validated by the code that uses it.

In the config, point a precheck at the active release's launcher,
`~/.local/share/herdr-kit/releases/current/bin/herdr-kit` (`install --release` keeps that link), never the
dev checkout. With the example config, `hk restart-precheck conductor --dir <checkout>` runs
`mise run conductor:status -- --json` there and fails closed: a missing repo, a non-zero exit, a timeout, output
that is not JSON, a missing `trains`/`prodGate`, a train without a readable stage, a train in staging/prod, or a
set `prodGate`.

