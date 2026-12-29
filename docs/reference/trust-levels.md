<!--
SPDX-FileCopyrightText: 2026 Bogumił Wrona
SPDX-License-Identifier: MIT
-->

# Reference: Trust levels

Part of the herdr-kit reference ([index](README.md)).

<!-- manual:begin -->
### What other files may set (trust levels)

**Why there are limits.** Your own `config.toml` can do everything: start agents, give them arguments, run
tab commands, set what the compact daemon does to running agents. An include file someone shares with you,
or a `.herdr/` folder in a repository you cloned, was written by someone else. If such a file could set the
same keys, it could start programs on your machine with your permissions, for example by adding a tab
command, a start prompt, or an agent argument that skips permission prompts. So by default a file you did
not write may only set keys that cannot do that:

- an **include file** may set only display keys (`features.window_title`, `context.large_tokens`,
  `context.refresh_seconds`, `version`);
- a **project's `.herdr/` files** may set tabs, `agents`, `layout`, `start_prompts` and `[requires]`; the
  ones that run something wait for `hk trust`.

These defaults stay; what changes is that you can choose more per file, without a code change for each new
key or team (trust is meant to be configurable, modular and extensible).

**How to widen it.** When you know a file and want it to do more, say so in your own `config.toml`, once
per file or folder:

```toml
version = 2
include = ["team.toml"]

[[trust.source]]
path = "team.toml"            # an include file, relative to this folder
level = "standard"            # also project tab names and ports, notifications (nothing that runs)

[[trust.source]]
path = "~/code/api"           # a project folder: its .herdr/ files
level = "full"                # like your own file; what runs still waits for `hk trust api`

[[trust.source]]
path = "shared/*.toml"        # * and ? match within one folder name
allow = ["compact.rule"]      # one more key (and everything below it), on top of the level
deny = ["notifications"]      # one key fewer; deny wins
```

The levels:

| Level | A source may set | Default for |
| --- | --- | --- |
| `display` | keys that only change what herdr-kit shows | include files |
| `standard` | display keys, plus keys that arrange things but start nothing and cannot change where (which folder) or under which account or environment anything starts: a project's tab names and ports, desktop notifications and which states trigger them | |
| `full` | everything your own file may set except `include`, `machine`, `trust` and `ui` | |

A project folder keeps its default keys (tabs, `agents`, `layout`, `start_prompts`, `[requires]`) at every
level; the level adds to them, `deny` takes keys away. For a project, `allow` and `deny` name the keys as they
are written in its `.herdr/config.toml` (`agent_args`, `tabs.lazy_command`); for an include, as in your
config (`defaults.tabs`, `compact.rule`). A pattern names a key and everything below it; `*` matches one
part of the name. The first `[[trust.source]]` whose `path` matches decides.

Some things no setting changes:

- **Only your own file decides.** `trust` is read from your `config.toml` alone. An include or the machine
  file that sets it is a config error, and a project file that sets it is ignored, so no file can widen
  itself. No level or `allow` lets another file set `include`, `machine`, `trust` or `[ui]` (the language
  of the prompts sent to running agents is yours to choose).
- **Project files still need `hk trust`.** At any level, keys that run something (tab commands, agents,
  layout, start prompts, an agent or its arguments) apply only after `hk trust`, for the exact content you
  reviewed. `hk trust` also records the level it was given: if you raise the level later, keys allowed only
  since then wait (`hk doctor` says which) until you run `hk trust` again. Lowering it takes effect at once.
- A project file never sets the project's own `name` or `path`, or anything that is not a key of that
  project (sessions, compact rules, add-ons, environment).
- Below `full`, an include's tab may not take the label of the agents tab or of a tab declared elsewhere
  (herdr-kit finds the agents tab, and a tab's command, by label). Keys that decide which tab holds the agents
  (`defaults.tab_label`), add tabs to every project (`defaults.tabs`), declare sessions or move projects
  between sessions (`session.name`, `session.projects`, `project.sessions`) are not standard: they can
  change where, or under which account, agents and commands start.
- An include at any level is still an include: it must live under your config folder, and a key it may not
  set is a config error that names the key, the file and how to allow it.

`hk config show --origin` and `hk doctor` show each include and project file with its level, the keys it set,
the keys held until `hk trust` and the keys refused; they also point out a `[[trust.source]]` that matches
nothing.

**Every key has a class.** herdr-kit keeps one table of its keys: display, standard, executes (starts a
process or names code, a command or a folder an agent runs in), daemon (changes what the compact daemon or
`hk restart` do to running agents), permissions (agent arguments and environment) and user (your file only).
A key is placed in the lowest class for which the answers to "can it start a process, change a path that
runs code, change daemon inputs, or change permissions?" are all no. A key herdr-kit does not know is refused
everywhere except at `full`, and a new key is refused until it is classified. `hk config keys` prints the
table:

<!-- keys:begin (generated by `hk config keys --markdown`; do not edit by hand) -->
| Key | Class | Allowed at level | Why |
| --- | --- | --- | --- |
| `context.large_tokens` | display | display, standard, full | the cold+large mark in the Context tab (the daemon does not read it) |
| `context.refresh_seconds` | display | display, standard, full | how often the Context tab redraws |
| `features.window_title` | display | display, standard, full | the terminal title text |
| `project.requires` | display | display, standard, full | reported by hk doctor, never installed or acted on (project files) |
| `project.requires.claude_plugins` | display | display, standard, full | Claude Code plugins the project expects; only reported (project files) |
| `project.requires.herdr_kit` | display | display, standard, full | the herdr-kit versions the project expects; only reported (project files) |
| `project.roles` | display | display, standard, full | which roles an agent holds, so the priorities card shows it its rows; names no command (project files) |
| `version` | display | display, standard, full | the file format version |
| `ci_view.data_stale_seconds` | standard | standard, full | from how old the board data the CI view shows its age in red (at least three refresh intervals) |
| `ci_view.gh_detail_ttl_seconds` | standard | standard, full | how long a job list fetched for the CI detail view is served without a GitHub call (at least 60) |
| `ci_view.gh_main_refresh_seconds` | standard | standard, full | how often the CI view re-checks main on GitHub (cached; 0 = only on m, else at least 60) |
| `ci_view.gh_max_calls_per_hour` | standard | standard, full | ceiling of GitHub calls per hour for all CI viewers together |
| `ci_view.gh_min_remaining` | standard | standard, full | below how many remaining GitHub requests the CI view makes no call |
| `ci_view.ghost_run_hours` | standard | standard, full | from how many hours a queued or running GitHub run with nothing to act on is a ghost (left off the list) |
| `ci_view.refresh_seconds` | standard | standard, full | how often `hk ci view` re-reads the dispatcher state (it never calls GitHub then) |
| `ci_view.slot_wait_alarm_minutes` | standard | standard, full | from how long a wait for a heavy slot the CI view raises an alarm |
| `ci_view.stale_status_minutes` | standard | standard, full | from how old a pending status the CI view raises an alarm |
| `features.notifications` | standard | standard, full | desktop notifications through the system notifier; names no program |
| `notifications.on` | standard | standard, full | which agent states notify you |
| `project.name` | standard | standard, full | names a workspace; a new project also needs a path, which is not standard |
| `project.tabs` | standard | standard, full | the project's extra tabs; each tab's keys are classified on their own |
| `project.tabs.exclusive` | standard | standard, full | whether a tab's own command may also run in a second session; names no command |
| `project.tabs.label` | standard | standard, full | a tab's name; a tab opens in the project's own folder and session (an include's label may not repeat one of yours or the agents tab) |
| `project.tabs.ports` | standard | standard, full | ports checked before a tab's command starts; can only hold it back |
| `ci_view.dispatcher_state` | executes | full | the file or the command (argv, no shell) the CI view reads the board from |
| `ci_view.enabled` | executes | full | starts `hk ci view` in a tab of the coordinator workspace |
| `ci_view.tab` | executes | full | whether the CI tab is added to the coordinator workspace |
| `compact.restart_precheck` | executes | full | a shell command hk restart runs |
| `compact.rule.restart_precheck` | executes | full | a shell command hk restart runs |
| `defaults.agent` | executes | full | which agent program runs |
| `defaults.autostart` | executes | full | starts agents when a session starts |
| `defaults.tab_label` | executes | full | which tab holds the agents: herdr-kit starts agents in its panes and does not start a tab command there |
| `defaults.tabs` | executes | full | tabs added to every project; their labels can match tabs whose commands start by label |
| `defaults.tabs.exclusive` | executes | full | whether a tab added to every project may run in a second session |
| `defaults.tabs.label` | executes | full | a tab added to every project; its label can match a tab whose command starts by label |
| `defaults.tabs.lazy_command` | executes | full | a tab's command runs on this machine |
| `defaults.tabs.ports` | executes | full | ports of a tab added to every project |
| `features.auto_update` | executes | full | installs new herdr-kit code on its own |
| `features.ci_status` | executes | full | runs gh with your GitHub login |
| `features.context` | executes | full | starts the Context tab's process in the coordinator workspace |
| `features.hq` | executes | full | starts the coordinator agent |
| `features.keybindings` | executes | full | writes shortcuts that run commands into Herdr's config |
| `features.migrate_same_profile` | executes | full | lets hk migrate move agents between two sessions of one Claude profile |
| `hq` | executes | full | the coordinator workspace starts an agent in a folder |
| `hq.knowledge` | executes | full | names a command HQ runs to search a knowledge source |
| `hq.knowledge.how` | executes | full | the command HQ runs to search a knowledge source |
| `notifications.terminal` | executes | full | a notification click can launch that terminal application |
| `plugin` | executes | full | custom add-ons install code from a source and bind commands |
| `plugins` | executes | full | add-ons install code |
| `plugins.install` | executes | full | add-ons install code |
| `project.agent` | executes | full | which agent program runs |
| `project.layout` | executes | full | split-right starts a second agent |
| `project.path` | executes | full | the folder an agent runs in (its instructions, settings and hooks) |
| `project.priorities` | executes | full | a command run at every agent session start; its output goes into the agent's context |
| `project.sessions` | executes | full | puts the project's agents into other sessions, with their account and env |
| `project.start_prompts` | executes | full | text typed into agents on every start; they act on it |
| `project.tabs.lazy_command` | executes | full | a tab's command runs on this machine |
| `restart.prechecks` | executes | full | commands hk restart runs before a restart |
| `session.alias` | executes | full | defines a shell function of that name, which can shadow a command |
| `session.autostart` | executes | full | starts agents when the session starts |
| `session.projects` | executes | full | puts projects into another session, with that session's account and env |
| `shell` | executes | full | defines shell functions in your shell |
| `update` | executes | full | update settings decide which herdr-kit code runs |
| `update.channel` | executes | full | the update channel decides which herdr-kit code runs |
| `activate` | daemon | full | which plugin updates are activated in running agents |
| `compact` | daemon | full | automatic compact acts on running agents (thresholds, rules, prompts) |
| `context.state_dir` | daemon | full | where the compact daemon reads agents' context records |
| `features.input_guard` | daemon | full | whether a prompt waits while the input box holds unsent text or a dialog |
| `handoff` | daemon | full | handoff prompts act on running agents |
| `handoff.conversation` | daemon | full | whether a handoff starts new conversations in the target or resumes them |
| `handoff.start_batch` | daemon | full | ignored since 0.39.0 (every agent starts at once); kept so an older config loads |
| `hq.agent_name` | daemon | full | agent names: compact rules, holds and restart checks match them |
| `hq.specialists` | daemon | full | names the agent HQ asks per topic; `platform` decides who runs platform actions |
| `inbox` | daemon | full | the daemon prompts an idle agent that has an old unread message (a turn it would not take on its own) |
| `inbox.idle_nudge_minutes` | daemon | full | the daemon prompts an idle agent that has an old unread message (a turn it would not take on its own) |
| `project.agents` | daemon | full | agent names: compact rules, holds and restart checks match them |
| `restart` | daemon | full | restart prompts act on running agents |
| `defaults.agent_args` | permissions | full | agent arguments can widen its permissions (e.g. a flag that skips permission prompts) |
| `defaults.effort` | permissions | full | the model and effort an agent runs with set what it costs |
| `defaults.model` | permissions | full | the model and effort an agent runs with set what it costs |
| `hq.agent_args` | permissions | full | agent arguments can widen its permissions (e.g. a flag that skips permission prompts) |
| `hq.effort` | permissions | full | the model and effort an agent runs with set what it costs |
| `hq.model` | permissions | full | the model and effort an agent runs with set what it costs |
| `hq.models` | permissions | full | the model and effort an agent runs with set what it costs |
| `msg_policy` | permissions | full | the message policy decides which messages wake an agent (what its turns cost) |
| `msg_policy.ack_max_chars` | permissions | full | the message policy decides which messages wake an agent (what its turns cost) |
| `msg_policy.ack_words` | permissions | full | the message policy decides which messages wake an agent (what its turns cost) |
| `msg_policy.enforce_senders` | permissions | full | the message policy decides which messages wake an agent (what its turns cost) |
| `msg_policy.kinds` | permissions | full | the message policy decides which messages wake an agent (what its turns cost) |
| `msg_policy.mode` | permissions | full | the message policy decides which messages wake an agent (what its turns cost) |
| `msg_policy.rule_replies` | permissions | full | the message policy decides which messages wake an agent (what its turns cost) |
| `msg_policy.sample_text` | permissions | full | the message policy decides which messages wake an agent (what its turns cost) |
| `msg_policy.unlimited` | permissions | full | the message policy decides which messages wake an agent (what its turns cost) |
| `pool` | permissions | full | declares a pool: the wall that switch, handoff and `inbox send` stop at |
| `pool.hq` | permissions | full | whether the pool runs a coordinator of its own (the project hq-<pool>; needs [features] hq) |
| `pool.name` | permissions | full | declares a pool |
| `pool.sees` | permissions | full | which other pools an agent of this pool may see in read-only views |
| `profile` | permissions | full | declares a profile: an account's environment and the pool it is in |
| `profile.env` | permissions | full | environment of every pane of the profile: which account (CLAUDE_CONFIG_DIR), PATH |
| `profile.name` | permissions | full | declares a profile that sessions can name |
| `profile.pool` | permissions | full | the pool a profile is in: the wall between pools is decided by it |
| `profile.providers` | permissions | full | which providers, so which accounts, the agents of the profile may run under |
| `project.agent_args` | permissions | full | agent arguments can widen its permissions (e.g. a flag that skips permission prompts) |
| `project.effort` | permissions | full | the model and effort an agent runs with set what it costs |
| `project.model` | permissions | full | the model and effort an agent runs with set what it costs |
| `project.models` | permissions | full | the model and effort an agent runs with set what it costs |
| `project.pool` | permissions | full | the pool a project may be placed in; a project file must not widen the wall |
| `project.profile` | permissions | full | pins the account (profile) an agent starts under |
| `session.env` | permissions | full | environment of every pane: which Claude account (CLAUDE_CONFIG_DIR), PATH |
| `session.name` | permissions | full | declares a session: with no env its panes run under the default account, with your projects and autostart |
| `session.profile` | permissions | full | which profile (account and pool) the session's panes run under |
| `spawn_policy` | permissions | full | the subagent model policy decides what subagents cost |
| `spawn_policy.agents` | permissions | full | the subagent model policy decides what subagents cost |
| `spawn_policy.catalog` | permissions | full | the subagent model policy decides what subagents cost |
| `spawn_policy.default_model` | permissions | full | the subagent model policy decides what subagents cost |
| `spawn_policy.enforce_agents` | permissions | full | the subagent model policy decides what subagents cost |
| `spawn_policy.mode` | permissions | full | the subagent model policy decides what subagents cost |
| `spawn_policy.risk_effort` | permissions | full | the subagent model policy decides what subagents cost |
| `spawn_policy.risk_model` | permissions | full | the subagent model policy decides what subagents cost |
| `spawn_policy.risk_zones` | permissions | full | the subagent model policy decides what subagents cost |
| `alarm_bridge` | user | never | the daemon wakes the owner of an open alarm issue or a failed deploy run |
| `alarm_bridge.authors` | user | never | the logins whose labelled issues count as alarms |
| `alarm_bridge.backlog_hours` | user | never | how old an alarm open at the first pass must be to count as backlog |
| `alarm_bridge.enabled` | user | never | turns the alarm bridge on |
| `alarm_bridge.escalate_minutes` | user | never | how long an alarm may stay without a reaction before notify is told |
| `alarm_bridge.every_minutes` | user | never | how often alarm issues and deploy runs are read |
| `alarm_bridge.ignore_actors` | user | never | the logins whose comments and actions are not a reaction |
| `alarm_bridge.label` | user | never | the label that marks an alarm issue |
| `alarm_bridge.max_age_days` | user | never | how old a run alarm may get before it ends as stale |
| `alarm_bridge.notify` | user | never | the agent that gets escalations and the alarms of an owner who is not running |
| `alarm_bridge.orgs` | user | never | the GitHub organisations or users whose alarms are read (empty: those of repo_hygiene) |
| `alarm_bridge.owner` | user | never | which agent is woken for the alarms of which repositories |
| `alarm_bridge.owner.agent` | user | never | the agent woken for the alarms of an owner entry |
| `alarm_bridge.owner.repo` | user | never | the repository pattern of an owner entry |
| `alarm_bridge.owner.workflow` | user | never | the workflow pattern of an owner entry (none: every workflow) |
| `alarm_bridge.probe` | user | never | health URLs whose bad answer wakes an agent |
| `alarm_bridge.probe.after` | user | never | how many bad reads in a row open a probe's alarm |
| `alarm_bridge.probe.agent` | user | never | the agent woken by a probe's alarm |
| `alarm_bridge.probe.equals` | user | never | fields of a probe's answer and the values they must have |
| `alarm_bridge.probe.name` | user | never | the name of a probe, in its alarm key |
| `alarm_bridge.probe.reference_url` | user | never | the https URL read to tell that the machine is offline |
| `alarm_bridge.probe.rising` | user | never | time fields of a probe's answer whose later value wakes again |
| `alarm_bridge.probe.same` | user | never | pairs of number fields of a probe's answer that must be equal |
| `alarm_bridge.probe.url` | user | never | the https URL a probe reads |
| `alarm_bridge.reescalate_hours` | user | never | how often notify hears of an alarm still open after its reaction |
| `alarm_bridge.rewake_minutes` | user | never | how often an alarm without a reaction is woken again |
| `alarm_bridge.schedule` | user | never | the alarm bridge also reads scheduled workflows that are red, missed or skipped |
| `alarm_bridge.schedule.enabled` | user | never | turns the scheduled-workflow source on |
| `alarm_bridge.schedule.every_hours` | user | never | how often the scheduled workflows are read |
| `alarm_bridge.schedule.grace_hours` | user | never | how late a scheduled run may be before it counts as missed |
| `alarm_bridge.schedule.job` | user | never | names the main job of a scheduled workflow |
| `alarm_bridge.schedule.job.job` | user | never | the job name pattern of a job entry (-: no skipped reason) |
| `alarm_bridge.schedule.job.repo` | user | never | the repository pattern of a job entry |
| `alarm_bridge.schedule.job.workflow` | user | never | the workflow file pattern of a job entry |
| `alarm_bridge.schedule.skip` | user | never | repositories and reasons the scheduled-workflow source leaves out |
| `alarm_bridge.schedule.skip.reasons` | user | never | the reasons a skip entry leaves out (none: all of them) |
| `alarm_bridge.schedule.skip.repo` | user | never | the repository pattern of a skip entry |
| `alarm_bridge.schedule.streak` | user | never | how many red scheduled runs in a row open an alarm |
| `alarm_bridge.skip_repos` | user | never | repositories whose alarms are not read |
| `alarm_bridge.workflows` | user | never | the workflows whose failed runs on the default branch are alarms |
| `dialogs` | user | never | the permission-dialog sensor: reads blocked agents' panes, writes a file, prompts an agent |
| `dialogs.corpus` | user | never | the file the dialogs are written to |
| `dialogs.report_to` | user | never | the agent of the same session that gets one line per dialog |
| `dialogs.retention_days` | user | never | how long a recorded dialog is kept |
| `dialogs.watch` | user | never | whether the daemon reads the pane of a blocked agent and records its dialog |
| `doctor` | user | never | what doctor warns about on this machine is your choice |
| `doctor.min_free_gib` | user | never | below how many GiB free on the home disk doctor warns |
| `hook_watch` | user | never | the daemon reports hooks cancelled on their timeout into agents' mailboxes |
| `hook_watch.cooldown_minutes` | user | never | the gap between two messages of the watch to one recipient |
| `hook_watch.enabled` | user | never | turns the hook timeout watch on |
| `hook_watch.events` | user | never | the hook events whose timeouts are reported |
| `hook_watch.notify` | user | never | the agent that gets the hook timeout alarm |
| `idle_watch` | user | never | the daemon wakes named agents that sit idle with no PR of their own |
| `idle_watch.agent` | user | never | which agents are watched, the wake message and which of the author's PRs count as theirs |
| `idle_watch.enabled` | user | never | turns the idle watchdog on |
| `idle_watch.idle_minutes` | user | never | how long an agent may be idle before it is woken |
| `idle_watch.message` | user | never | the text of the wake an idle agent gets |
| `idle_watch.notify` | user | never | the agent that gets a copy of every wake and the ALARM |
| `idle_watch.pr_authors` | user | never | further PR authors, a GitHub App too, whose fresh PRs count as the agent's |
| `idle_watch.pr_branch` | user | never | head branches of the author's PRs that count as this agent's own |
| `idle_watch.pr_branch_not` | user | never | head branches of the author's PRs that are another agent's |
| `idle_watch.wakes_before_alarm` | user | never | how many wakes in a row may change nothing before the ALARM |
| `include` | user | never | only your own file lists include files |
| `lanes` | user | never | which processes this machine's daemon moves to background is your choice |
| `lanes.dry_run` | user | never | log what the lane governor would do, change nothing |
| `lanes.enabled` | user | never | the daemon backgrounds heavy lanes while a heavy-lane lock is held |
| `lanes.gates` | user | never | gates a heavy run passes before it takes the lane: built-in names and a project's own commands |
| `lanes.headroom.free_pct` | user | never | the headroom gate blocks below this share of free memory, when swap is full too |
| `lanes.headroom.on_block` | user | never | a blocked run is refused, or waits at the front of the queue |
| `lanes.headroom.override_env` | user | never | environment variable names that override the headroom gate |
| `lanes.headroom.reason_env` | user | never | environment variable names that carry the reason of an override |
| `lanes.headroom.swap_pct` | user | never | the headroom gate blocks above this share of swap used, when free memory is low too |
| `lanes.heavy_patterns` | user | never | commands that take the heavy lane even when a light slot was asked for |
| `lanes.held_env` | user | never | environment variable names that mark a command as already running inside the heavy lane |
| `lanes.light_held_env` | user | never | environment variable names that mark a command as already running inside a light slot |
| `lanes.light_slots` | user | never | how many light-lane slots there are |
| `lanes.lock_dir` | user | never | the directory of the heavy-lane lock and its audit log |
| `lanes.owner_env` | user | never | environment variable names that carry the label of a lane's owner |
| `lanes.patterns` | user | never | regular expressions naming heavy-lane commands |
| `lanes.pressure.disk_min_gib` | user | never | the pressure gate blocks below this many GiB free |
| `lanes.pressure.disk_pct` | user | never | the pressure gate blocks below this share of the volume free |
| `lanes.pressure.free_pct` | user | never | the pressure gate blocks below this share of free memory |
| `lanes.pressure.on_block` | user | never | a blocked run is refused, or waits at the front of the queue |
| `lanes.pressure.override_env` | user | never | environment variable names that override the pressure gate |
| `lanes.pressure.reason_env` | user | never | environment variable names that carry the reason of an override |
| `lanes.pressure.volume` | user | never | a path on the volume whose free space counts (empty: the home directory) |
| `lanes.priority_prefixes` | user | never | label prefixes whose lane waiters go before the others |
| `lanes.priority_yield_max_min` | user | never | minutes a waiter stands aside for a priority waiter, 0 never |
| `lanes.protect` | user | never | owner.json files of the locks whose holder is protected |
| `machine` | user | never | machine-scoped: set it in machine.toml |
| `placement` | user | never | where a new agent starts decides which account it runs under and what is done to other sessions' fleet; only your own file |
| `placement.history_days` | user | never | how many days of transcript history placement looks back over |
| `placement.mode` | user | never | whether a new agent's start only reports where it would be placed, or goes there |
| `priorities` | user | never | which roles see the whole priorities card (every agent's context) is your choice |
| `priorities.full_view_roles` | user | never | which roles see the first rows of every owner, not only their own |
| `release` | user | never | the signature policy decides which release archives are installed and trusted |
| `release.repository` | user | never | whose release workflow must have signed an archive before it is installed |
| `release.require_signature` | user | never | whether an unsigned or unchecked archive may be installed |
| `repo_hygiene` | user | never | the daemon walks the repos of your organisations and reports stale PRs and branches |
| `repo_hygiene.bot_duplicates` | user | never | how many open PRs of one bot with the same title prefix count as duplicates |
| `repo_hygiene.dedup_hours` | user | never | how long the same alarm is held back |
| `repo_hygiene.enabled` | user | never | turns the repository hygiene watch on |
| `repo_hygiene.every_minutes` | user | never | how often the repositories are checked |
| `repo_hygiene.notify` | user | never | the agent that gets a copy of every alarm |
| `repo_hygiene.orgs` | user | never | the GitHub organisations or users whose repositories are walked |
| `repo_hygiene.owner` | user | never | which agent is told about which repositories |
| `repo_hygiene.owner.agent` | user | never | the agent that owns the repositories of an owner entry |
| `repo_hygiene.owner.repo` | user | never | the repository pattern of an owner entry |
| `repo_hygiene.pr_open_hours` | user | never | how long a PR may stay open before it is reported |
| `repo_hygiene.red_check_hours` | user | never | how long a required check may stay red before it is reported |
| `repo_hygiene.skip_repos` | user | never | repositories that are not checked |
| `switch` | user | never | hk switch: the daemon moves a session to another Claude profile at the weekly limit (an agent it cannot move stays, with an alarm) |
| `trust` | user | never | only your own file decides what other files may set |
| `ui` | user | never | the language of the prompts sent to running agents is your choice |
| `ui.language` | user | never | the language of the prompts sent to running agents is your choice |
| `watch` | user | never | a script the daemon runs every N seconds; only your own file may add a command the daemon runs |
| `watch.agent` | user | never | the agent woken when the script's output changes |
| `watch.command` | user | never | the script the daemon runs (argv, no shell) |
| `watch.cwd` | user | never | the directory the script runs in |
| `watch.every` | user | never | how often the daemon runs the script |
| `watch.heartbeat` | user | never | how long without a change before the agent is woken anyway |
| `watch.ignore` | user | never | output lines that do not count as a change |
| `watch.name` | user | never | names a watch |
| `watch.timeout` | user | never | how long one run may take before it is killed |
| `watches` | user | never | the switch for all [[watch]] entries |
| `watches.enabled` | user | never | turns every watch off without removing the entries |
<!-- keys:end -->

