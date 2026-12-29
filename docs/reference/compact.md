<!--
SPDX-FileCopyrightText: 2026 Bogumił Wrona
SPDX-License-Identifier: MIT
-->

# Reference: Automatic compact

Part of the herdr-kit reference ([index](README.md)).

<!-- manual:begin -->
### Automatic compact

`[compact]` makes herdr-kit clear or compact Claude agents before their context gets close to full,
at a moment that suits the agent, in any project and without anything in its repo. The sizes and
cache state come from the context records (see Context above), or from the transcript of an
agent that has no record (`size_source`, below). A daemon (`hk compact
install`: a launchd agent on macOS, a systemd user unit on Linux) checks every `interval` seconds;
`hk compact once [--dry-run]` runs one pass and prints the decision for each agent; every other `hk compact` action
refuses `--dry-run` (since 0.75.1; before, `install`, `halt` and the others ignored it and acted). With Claude Code,
the setup wizard (`hk init`, which the installer starts) offers it: yes turns `[compact]` on and
installs the daemon, in dry run (it only logs what it would do) unless you let it act; a daemon that is
already installed is left as it is.

Every tick the daemon also counts this user's processes and alarms once when they pass 80% of the per-user limit
(`ulimit -u`; on macOS `kern.maxprocperuid`), with `proc_alarm` and later `proc_ok` in `hk compact log`. At the
limit fork fails in every pane and no agent can run a command, so a runaway loop needs to be stopped before then.
The alarm is all it does: it stops no process.

On macOS the daemon's launchd label is `io.github.herdr-kit.compact` and the watchdog's
`io.github.herdr-kit.compact.watchdog` (plists in `~/Library/LaunchAgents`). Releases up to 0.9.9 used another
prefix with the same `.herdr-kit.compact` ending. `hk compact install` and `install --release` move such an
agent: they boot it out, keep a copy of its plist in `~/.local/state/herdr-kit/backups/` (name plus a timestamp),
remove it and install today's labels, so there is never more than one daemon; if today's agent then fails to
start, the earlier one is put back. Until then `hk compact status` and `hk doctor` read the daemon under its
earlier label. Two daemons installed at once (only one can run; the other is refused by the daemon lock) are a
watchdog alarm and a `hk doctor` warning. Going back to an earlier release with `hk compact install --release
<tag>` from this release's `hk` leaves only that release's agents (today's are backed up and removed); an earlier
release's own `hk` does not know today's labels, so after using it run `hk compact install --release <tag>` once
more from this release, or `launchctl bootout gui/$(id -u)/io.github.herdr-kit.compact` (and `.watchdog`) and
remove their plists.

`hk compact install --release <tag>` and `--release-file` also link the Herdr plugin to the installed release's
`plugin/` folder (when Herdr is installed), so Herdr's hooks run the same code as the daemon and removing an older
release leaves no dangling link. A link that fails is a warning with the `herdr plugin link` command to run; the
daemon is installed either way. While the daemon runs a release (its launchd plist or systemd unit starts
`releases/<tag>/bin/herdr-kit`), every other copy keeps that link: `hk doctor` from a development checkout expects
the release's `plugin/` and says why, and `hk doctor --fix`, the post-update step and `hk init` link it there.
Without a daemon, or with a daemon run from a checkout, the plugin is linked to the copy that runs.

**When**: the agent is idle (or done) for `min_idle_seconds` (at hard for at most 120 seconds: the long soft wait
only delays a compact the agent needs, and every wake in the meantime re-reads its whole context) — never working, never **blocked** (a
permission prompt: typed text would answer it), not the focused pane of a session you are attached
to, and with no background work of its own still running (a shell or subagent started in the
background, a Monitor; read from its transcript, until the task's notification arrives or after
`busy_max_minutes`). At hard the agent does not wait for its background work. Background shells
survive `/compact` and `/clear`, but `/clear` kills running background subagents (measured: exit 137),
so with one running the agent gets `/compact` even when it answered `mode=clear`. Herdr reports an agent as working while its background subagents run; when the
transcript shows its turn has ended (the prompt is empty), herdr-kit counts it as idle from that moment.

**Hard while working**: an agent past `hard_threshold` that keeps working (waiting loops, a stream of
messages from other sessions) may never be idle for `min_idle_seconds`. It gets the prepare request
while it works (Claude Code queues it for the agent's next turn); the compact or clear then waits for
its answer (or the timeout) and acts at the first idle moment of 10 seconds. While its pane is focused in a
session you are attached to (`skip_focused`) the request is not sent, since the compact or clear could not follow.
A focused pane that holds an agent back past soft is logged once per focus (`skipped_focused`), again when it grows
past hard, and once more when the agent has answered READY and waits for its compact or clear (`READY id=… waiting`);
past hard it also raises a notification, as only moving the focus lets the compact or clear go.

**Focus left behind** (`focus_idle_minutes`, default 0): a pane left focused when you step away or go to sleep
would hold its agent back all that time. With `focus_idle_minutes = 15` a focused pane holds back only while the
computer is in use: after 15 minutes without keyboard or mouse input the agent is treated like any other (logged
once as `focus_away`). The input time is read just before the prompt would be typed, so only typing that starts in
the same second can mix with it; someone reading the pane for that long without touching keyboard or mouse sees the
prompt arrive. A prepare request, compact or clear that is still to follow when input resumes waits again for the
focus. macOS only (`HIDIdleTime`); elsewhere a focused pane holds back as before, and `hk doctor` says so.

**How** (context ≥ `soft_threshold`):

1. **Prepare request** while the prompt cache is warm, or at once when it has less than
   `prewarm_minutes` left. The request is self-contained: write the state to the state file
   (`state_file`, default `~/.local/state/herdr-kit/compact/state/<agent>.md`; since 0.10.0, so an agent moved to
   another session finds it; the earlier `<session>-<agent>.md` is still read as `{state_file_latest}`), choose a mode
   and end the turn with `READY-FOR-COMPACT id=<id> mode=clear|compact state=<path>` — or answer
   `DEFER-COMPACT id=<id> for=<min> reason=<word>` (at most 45 min, twice in a row).
2. `mode=clear` (only the state file is needed; `allow_clear`): **`/clear`**, then the resume prompt
   (`resume_template`); confirmed by the agent's `RESUMED id=<id> state=<path>` line.
   `mode=compact`: **`/compact <focus>`**; confirmed by the transcript's `compact_boundary`, then the
   **continue prompt** (`continue_template`) once, at the agent's first idle moment (idle for 5 seconds): context
   was compacted, not cleared; read the state file it named in READY (`{state_file_latest}`), first the "Background
   tasks" section; run CronList and re-create only the missing session crons; go on from the next step. An agent
   with a start prompt (`start_prompts` of its project) is asked to run that first, since a compact keeps the
   process and the Herdr hook sends the start prompt only once per process. Not sent while halted; `dry_run`
   logs `would_continue` once; a failed send is logged as `continue_failed` and not retried; an agent not idle
   within `verify_minutes` of the proof does not get it (`continue_skipped`). This also follows a compact without
   READY (hard), with the newest state file. New since the release after 0.10.0 and **on by default** (the
   owner's decision): it is a new prompt to running agents; `continue_after_compact = false` (global or per rule)
   turns it off.
3. Above `hard_threshold` the agent is compacted anyway when the cache is cold, when it went cold
   while waiting, or when no READY came within `prepare_timeout_minutes`. Soft waits and asks again
   after the cooldown.

Without a confirmation within `verify_minutes` you get a notification and the agent is left alone
until its context changes or `hk compact reset AGENT`. At most one action per agent per
`cooldown_minutes`, one in flight at a time, and none until the context has grown again after the
last one. That growth counts from the size the compact reports, which is the summary alone; with
`first_turn_base = true` (global or per rule, off by default, 0.74.0) a soft compact counts it from the
first turn after the compact, system prompt and tools included, and waits for a quarter of
`soft_threshold` on top of it. Set it for an agent whose base is near its soft threshold, which would
otherwise be compacted again and again with no work in between; a hard compact does not wait for it, so
where the base plus that quarter is above `hard_threshold`, only the hard compact acts.
Releases before 0.74.0 reject the key. An agent can hold compaction before a critical step: `hk compact hold --for 30m --reason
deploy` in its own pane (at most 60 min), `hk compact release`. HQ holds an agent of its session while
that agent works on a task it gave: `hk compact hold <agent> --for 30m --reason hq`, then
`hk compact release <agent>`; a hold also stops `hk activate reload`. Each holder has its own hold, so
HQ's release never lifts the agent's own. Past `hard_threshold` only the agent's own hold counts, and
only for 60 minutes from its first hold in a row: a hold from another pane, or one renewed again and
again, does not keep a hard compact away for ever. `hk compact halt` (a HALT file) or
`enabled = false` stops every action; `dry_run = true` only logs. An owed wake or start prompt is not a compact action:
only the HALT file stops it (see Prompts held by a draft below). `hk compact install` also installs
a watchdog (launchd agent `….compact.watchdog` / systemd timer, every 10 minutes): `hk compact watchdog`
reads the heartbeat the daemon writes after every pass and raises one alarm when the daemon is silent
for 5 minutes or has not acted for 5 minutes (a config error keeps it alive but idle, which launchd's
KeepAlive cannot see); `hk doctor` shows the same check. It also alarms when a project folder from the config is gone (the daemon loads the config without
checking paths); `hk handoff` refuses to move that project's agent.

**Agent names.** Herdr can drop a pane's agent name at a `/clear`, and a server restart drops every name set with
`herdr agent rename` (a name given by `herdr agent start` stays). The daemon gives that same name back (log
`name_restored`) after a `/clear` it sent itself, or after a restart: the pane id and the conversation are the ones
it had under that name, and the terminal is new. A name you remove yourself stays removed, a pane the daemon never saw
with a name gets none, and after a restart nothing is renamed under `dry_run`, `exclude`, `enabled = false` or a HALT
file. A refused rename is logged once (`name_restore_failed`) and tried again.

**Prompts held by a draft.** Every prompt the daemon types first reads the pane: unsent text in the input box, the `!`
shell mode or an open dialog holds it, and the next tick tries again. A held prompt is logged once per draft
(`input_held`, its reason naming the prompt: `wake`, `start`, `prepare`, `compact`, `clear`, `resume` or
`continue`); a draft
deleted and typed again within 10 minutes is the same draft, and one left for 30 minutes raises one alarm. Two prompts
are owed rather than compact actions: a `hk inbox send --wake` that found a draft (log `inbox_nudge`, reason `held
wake`) and a project's start prompt the Herdr hook could not type (log `start_prompt`, reason `held start prompt`).
They go as soon as the box is empty whatever `enabled = false`, `dry_run` or `exclude` say, since they are the sender's
wake and the hook's prompt; only a HALT file stops them. They wait a tick after a compact prompt to the same pane
(`prepare`, `compact`, `clear`, `resume` or `continue`) and while a /clear or compact is in flight; an owed start prompt
can go in the same tick as an owed wake. An owed start prompt also waits until the agent is idle or done and goes once
per agent process. It is dropped (log `start_prompt_dropped`, with the reason) when the agent is gone from the session,
is in another pane, another process is in the pane or the project no longer gives the agent a start prompt; a pane
Herdr lists for a moment without the agent's name keeps it. `[features] input_guard = false` turns the check off.

**Agents without a record** (`size_source`, global or per rule): by default (`"record_or_transcript"`)
an agent without a context record is sized from its own transcript: the input, cache read
and cache write tokens of its last main-thread turn, or the size after a compact that followed it. The
cache state comes from the same transcript: the cache expires 1 hour after the last turn when the newest
turn that wrote to it used the 1-hour TTL (`usage.cache_creation.ephemeral_1h_input_tokens`), 5 minutes
after it when it used the 5-minute one. The thresholds and the steps above stay the same. When the cache
state cannot be told (no turn carries that split), it never counts as cold: hard still sends the prepare
request and waits for READY or the timeout, soft waits. A record always wins when there is one, a record
that cannot be read (or has a newer schema) still stops every action, and an ended record is not
replaced by the transcript. `hk compact once` and the log show such agents with `ctx_source:
transcript-only`. With `size_source = "record"` an agent without a record is left alone (`no record`).

The default changed in 0.9.5 (from 0.8.14, which added the key, it was `"record"`); set `size_source =
"record"` to keep the old behaviour. To keep it across the upgrade, add the key first, then install 0.9.5
(`hk compact install --release <tag>`): releases from 0.8.14 on read it the same way. To roll back,
install the previous tag; it reads an explicit key the same way, and without the key it goes back to
`"record"`. Releases before 0.8.14 reject the key, since the `[compact]` section rejects unknown keys.

`hk compact report [--days 7] [--json]` sums up the log: per agent compacts and clears (and per day),
context freed, the peak it was compacted at, deferrals, alarms and failed resumes after /clear (`lost`); plugin reloads, watchdog alarms and
holds in total. Use it to check the thresholds after a few days.

By default the daemon runs from this herdr-kit folder and restarts itself when its `VERSION` changes,
so in a development checkout every merge reaches production at once. `hk compact install --release
v0.8.3` runs it from a released tag instead (a detached git worktree under
`~/.local/share/herdr-kit/releases/<tag>`); upgrading is the same command with a newer tag, and
`hk compact install` goes back to this folder. `hk compact` shows which folder the service runs from.
The tag must be on `origin/main`, its folder a clean checkout of it, and its code must accept your
config (checked before the switch: a release that would start and not act is refused); the compact log
records the tag and commit. Rolling back is the same command with an older tag; its folder is created
if it is not there yet. Without git (or without a git checkout), `hk compact install --release-file
herdr-kit-X.Y.Z.tar.gz` does the same from a release archive (see [Install from a release
archive](install.md#install-from-a-release-archive-no-git)). After a switch, the command prints the releases older than the
last two, never the one the daemon now runs; remove them yourself (`git worktree remove …` for a git worktree,
`rm -rf …` for an unpacked archive) once you no longer need them for a rollback. Log:
`~/.local/state/herdr-kit/compact/log.ndjson` (`hk compact log -f`); `hk status` shows a `compact:`
line, the Context tab a COMPACT column with each agent's next step and last result.

```toml
[compact]
enabled = true
dry_run = true                 # log what it would do; set false to act
soft_threshold = "60%"         # tokens (300000) or a share of window_tokens (default 1000000)
hard_threshold = "80%"
min_idle_seconds = 120
cooldown_minutes = 30
# interval = 15, verify_minutes = 10, skip_focused = true, prewarm_minutes = 10,
# prepare_timeout_minutes = 15, busy_max_minutes = 180, allow_clear = true
# focus_idle_minutes = 0       # > 0: a focused pane holds back only with keyboard or mouse input in that many minutes
# restart_min_idle_minutes = 15  # hk restart's idle bar; lower it for an agent its own cron wakes more often
# size_source = "record_or_transcript"  # default since 0.9.5; "record" leaves agents without a record alone
# prepare_template = "…"       # default: the self-contained request described above
# resume_template = "…"        # sent after /clear
# continue_after_compact = true # the continue prompt after a verified /compact; false turns it off
# first_turn_base = false       # a soft compact waits for growth past the first turn after the last compact
# continue_template = "…"      # its text (must not be empty; turn the step off with the key above)
# focus_template = ""          # text after /compact
# providers = ["claude"]       # the kinds of agent hk may act on (claude is always on); add "codex" for `hk restart --dry-run`
                               # of a Codex agent and the doctor rows, see Providers

[[compact.rule]]               # matching rules apply in order; later ones win
agents = ["api*"]              # Herdr agent names (globs); also `sessions = [...]`
# providers = ["claude"]       # kinds this rule applies to; without it the rule is for Claude only
dry_run = false
state_file = "~/notes/api-state.md"
resume_template = "Read {state_file} and continue. First line: RESUMED id={id} state={state_file}"
# exclude = true               # never touch these agents
```

Session crons (CronCreate) and background tasks survive both `/clear` and `/compact`: their results
and firings arrive in the new conversation, which is why the default request asks for a "Background
tasks" section in the state file (in the Polish catalog "Zadania w tle"; see [Languages](languages-and-plugins.md#languages)) and
the resume prompt reads it first. Measured on
2026-10-09 (Claude Code 2.1.29x): a recurring cron fires at a fixed per-task offset from its
schedule, larger than CronCreate describes — `7 * * * *` fired at :36 every hour, `13,43 * * * *` at
:24 and :54, `*/5` about every 4 min 45 s. A cron that did not fire at its nominal minute after a
clear or compact is most likely waiting for its offset, not lost.

Placeholders in the templates and in `state_file`: `{agent} {session} {project} {ctx} {state_file}
{state_file_latest} {id}` and `{now}` (local time, with a format: `{now:%H:%M}`); write `{{`/`}}` for a
literal brace. `state_file` alone also takes `{pool}`, the pool of the agent's session (`default` on a config without
pools): `state_file = "~/notes/{pool}/{agent}.md"`. A `state_file` without `{pool}` is one file for every pool that
fills it to the same path, and `hk doctor` warns about it (`pool_state_shared`). A custom `prepare_template` must keep the READY line with `{id}`, a custom
`resume_template` the RESUMED line. `continue_template` needs no protocol line (nothing waits for an answer).

If you edit a project's `path`, its existing workspace keeps the old folder (workspaces are matched
by name and never closed). `hk doctor` lists such workspaces; close them in Herdr and run `hk up`.

