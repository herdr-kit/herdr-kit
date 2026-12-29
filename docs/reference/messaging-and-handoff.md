<!--
SPDX-FileCopyrightText: 2026 Bogumił Wrona
SPDX-License-Identifier: MIT
-->

# Reference: Messages, profile switch and handoff

Part of the herdr-kit reference ([index](README.md)).

<!-- manual:begin -->
### Messages between agents (`hk inbox`)

Every message from another session wakes its recipient, and a woken agent reads its whole context again. A status,
a "merged at …" line or an acknowledgement does not need a turn of its own, so `hk inbox` keeps it in a file until
the recipient's next turn:

```bash
hk inbox send api "PR 12 merged at 14:05"              # from an agent's pane: an agent of the same session
hk inbox send work/api - < note.md                     # <session>/<agent>; - reads the text from stdin
hk inbox send api --wake "review PR 12, please"        # also prompt it now (queued while it works)
hk inbox send work/api --from me "deploy window moved" # outside a Herdr pane, say who sends
hk inbox send api --from nightly "the build failed"    # outside a pane: the running session that holds api
hk inbox send night/api --queue "read after the restart" # leave it for a Herdr session that is not running
hk inbox read [--peek] [--json]                        # the calling pane's unread messages (--as <session>/<agent>)
hk inbox list [--json]                                 # every mailbox: unread, oldest unread, read
```

Use `--wake` only for what the recipient must act on now: a review request, a verdict, an order from a person.

A script outside Herdr (a timer, a launchd job) need not know the session, which a handoff changes: name the agent
alone. It is looked for in the running sessions (those the config declares, when it declares any) and the command
prints the address it chose. When no running session lists it, or several do, the send is refused, also with
`--queue`: a mailbox belongs to a session and none is guessed. With more than one pool only the sessions the sender
may write to are looked at, so say who sends with `--as`.

No prompt of herdr-kit is typed into text you have not sent. Before typing, it reads the pane: unsent text in the input
box, the `!` shell mode or an open dialog means nothing is typed (a screen it does not recognise takes the prompt).
`--wake` then reports "not woken" and succeeds; the message goes with the next prompt typed in that pane, and the daemon
sends it as soon as the box is empty. Compaction waits the same way and raises one alarm after 30 minutes. A raw
`herdr agent prompt` is outside herdr-kit and is not checked. `[features] input_guard = false` turns the check off (the
default is `true`): prompts are then typed without reading the pane, as before 0.70.2. An older release rejects an
unknown `[features]` key, so install this release on every machine that reads the config before writing the key.
While the daemon's `/clear` of an agent is in flight its pane has no name for a few seconds. A `--wake` in that
window reports "not woken: its pane is being cleared" and succeeds, and the daemon types it after the resume.
`hk doctor` shows the check in its `input_guard` row, and warns when Herdr cannot read a pane with its colours
(`herdr agent read --format ansi`): then prompts are typed without looking at the input box, and `herdr update` fixes it.
Messages live in `$HERDR_KIT_INBOX_DIR` or `~/.local/state/herdr-kit/inbox/<session>/<agent>/` (for a session of a pool
other than `default`: `~/.local/state/herdr-kit/pools/<pool>/inbox/<session>/<agent>/`), one JSON file each
(`id`, `at`, `from`, `pane`, `to`, `wake`, `body`). `send` takes a message only when it fits in one prompt on its
own: about 8 800 UTF-16 units with its frame and the `> ` before every line; a longer text goes in a file the
message names. A send to a Herdr session whose server is not running is refused, since nobody reads its mailboxes
(`hk inbox list` shows where the agent's mailbox is); `--queue` leaves the message for when that session starts. A send
to a session that neither Herdr nor the config has is a mistyped address and is refused too: the refusal lists Herdr's
sessions and, for an address with `hq` in it, names the mailbox of the coordinator the config declares
(`<session>/hq`, or its `[hq] agent_name` in lower case). `hk doctor` reports messages already waiting in such a mailbox
and how to read them: `hk inbox read --as <session>/<agent>`, or the folder where that no longer leads to it. Reading moves a message to `read/`
next to it, so two readers never get the same message; nothing is deleted. Inside a pane the sender is the pane's
agent.

With more than one pool (see Profiles and pools) `send` is walled: a message to a session of another pool is refused
and logged. `hk inbox list` shows an agent the names and counts of the mailboxes of its own pool and of the pools its
`[[pool]] sees` lists (a person sees every pool, grouped), while `hk inbox read --as` refuses another pool's mailbox to
an agent, whatever `[[pool]] sees` says: `sees` widens the names an agent can see, never the messages it can read or
the mailboxes it can write.

To have messages delivered with the agent's next prompt, add the hook to the profile's `settings.json`:

```json
"hooks": {"UserPromptSubmit": [{"hooks": [{"type": "command",
  "command": "~/.local/share/herdr-kit/releases/current/bin/herdr-kit inbox hook || true"}]}]}
```

It adds up to about 9 000 characters of unread messages to the prompt's context, the frames and notes included,
counted in UTF-16 units like Claude Code (an emoji is two; Claude Code moves a hook's context over 10 000 to a
file the agent is not asked to read), framed as information from other sessions, not the user's instruction, and
names how many still wait. Every line end in a body becomes a newline and every body line starts with `> `, so
only the frames, the header and the notes start at the first column; control characters other than a tab and the
bidi overrides and isolates (U+202A–U+202E, U+2066–U+2069) show as U+FFFD, in the body, in a frame's fields
and in `hk inbox list`, and `hk inbox read --json` shows the body as sent. `hk inbox list` counts files it cannot
deliver as `unreadable`. A message sent from outside a pane is marked so in its frame, even when `--from` names a pane's
agent. A message too long for a prompt on its own (written by hand, or by a release before 0.19.5) stays unread,
and the agent is told to run `hk inbox read`. It prints nothing outside a Herdr pane or with an empty mailbox,
never fails the prompt, and leaves the messages alone in a non-interactive `claude -p` run inside the pane (its
hooks run with `CLAUDE_CODE_ENTRYPOINT=sdk-cli`; only `cli` or no entrypoint gets messages). `|| true` after the
command keeps prompts working after a rollback to a release without `hk inbox`. A turn that starts without a
prompt (a task notification) does not run the hook; the agent runs `hk inbox read` when it wants its messages
then.

### Switching profiles at the weekly limit (`hk switch`)

With several Claude profiles (each `[[session]]` with its own `CLAUDE_CONFIG_DIR`), the compact daemon can move a
session to another profile when its weekly usage reaches a threshold. It runs `hk handoff`, so the conversations
move with the agents. The feature is off by default:

```toml
[switch]
enabled = true
mode = "report"      # log and notify what it would do; "act" moves
at = 99              # weekly % of the profile in use that triggers a move
target_max = 95      # a profile at or above this is not a target
```

- **Trigger:** a running session whose profile has a fresh figure (from `bin/hk-statusline`, at most
  `trigger_max_age_minutes` = 20 old) at `at` % or more. A figure that stopped never triggers late.
- **Target:** an override set by `hk switch target <session>` (used once, or for every switch with `--keep`)
  comes first. Otherwise every other session is a candidate (or those in `candidates`, whose order breaks ties).
  Dropped: a session on the same profile, one running with agents, and one at `target_max` or more. Ranked:
  profiles with a known figure first, then the earliest weekly reset among those with `min_headroom` (20) % left,
  so headroom that expires soonest is used first; otherwise the most headroom wins. A profile without a fresh
  figure is probed first: one minimal `claude -p` in that profile, outside Herdr, with no session kept
  (`hk usage --probe` does the same by hand).
- **Limits:** one switch at a time, `cooldown_minutes` (60) per source, and at most `max_switches_per_day` (2) in
  24 hours. Past that, the daemon raises an alarm instead of moving. A refused handoff is retried after
  10 minutes, up to `retries` (2) times, then the source is left alone for an hour with an alarm.
  A handoff that the switch started and that then stopped before anything was moved (for instance `<to>` turned out to be
  at its limit) is not a switch: it counts for neither the cooldown nor the daily cap. It counts as a refusal instead: the next try waits
  10 minutes, and after `retries` + 1 such stops the source is left alone for an hour, with an alarm. A handoff that passes
  its checks and goes on to move the agents ends the count.
- **Notification:** each decision and each move notifies you with the source, the target, the reason and every
  candidate's line; the same text goes to the compact log (`hk switch report`).
- **Stop:** `[switch] enabled = false`; `hk switch off [--for 2h] [--reason …]` (`hk switch on` undoes it);
  `hk compact halt`; and `hk handoff abort` for a move already under way.
- `hk switch status [--json]` shows what is in force, the trigger, the next target and every candidate with why
  it was dropped. `hk switch now [<target>]` moves now, by hand, even with `[switch] enabled = false`; it skips
  the cooldown and the daily cap, but not `hk switch off`, `hk compact halt` or a running handoff.

### Moving agents to another session (`hk handoff`)

```bash
hk handoff work personal --dry-run              # the plan, notes and refusals; nothing sent, nothing stopped
hk handoff work personal                        # validate, then run detached; prints the log path
hk handoff work personal --agents api,web       # only these; the other agents of `work` stop with it
hk handoff abort                                # a running handoff stops before it stops `work`
hk handoff work personal --no-start             # stop `work`, copy the conversations, start nothing (a restart next)
hk handoff resume personal                      # later: start them in `personal`
```

Moves every live agent of session `<from>` to session `<to>`, usually another Claude profile or account
(`[[session]] env.CLAUDE_CONFIG_DIR`). Since 0.11.0 **the move is not optional and the conversation moves with the
agent**: its transcript is copied to `<to>`'s profile and a new `claude --resume <conversation>` continues it there
with its full history. The state file is a backup, used only when a conversation cannot be copied.
To move only some agents and leave `<from>` running, use `hk migrate` (next section). Between two sessions of one
Claude profile nothing is copied and nothing is renamed to `.bak` any more (before, the copy onto itself failed and the
agent started from scratch). With `conversation = "resume"`, or when no READY confirmed a state file, since 0.64.0 the
conversation is resumed in place; by default (`conversation = "fresh"`) the agent still starts a new conversation from
its state file.

In the foreground it only checks and prints the plan. It refuses only what makes the move impossible: `<from>`
not running, `<to>` running with agents (or with panes whose conversation Herdr resumes), an agent that is not a
Claude agent of a project `<to>` also has, `--agents` naming an agent that is not live. A working agent, a hold
from anyone (an HQ lease included) and background work are printed as `note` lines and do not stop the move.

The rest runs detached (its own process group, no Herdr pane context, a log in
`~/.local/state/herdr-kit/handoff/`), so a caller inside `<from>` can end its turn:

1. A hold on every agent for the whole run. With `conversation = "resume"` only: an idle agent with context at or
   above its compact rule's soft threshold and a warm cache gets `/compact` first, cheap now, while `<to>` resumes
   every conversation on a cold cache.
2. The notice to every agent (queued for a working one): the move is decided and cannot be deferred or declined;
   finish only the current step (a step with an irreversible or external effect, such as an infrastructure apply,
   a migration, a merge or a deploy, is finished, never cut), overwrite the state file, end with
   `READY-FOR-HANDOFF id=<id> work=<yes|no>` (`work=no`: nothing in progress, the agent may sleep in `<to>`; see 4). By default (`prepare_fresh_template`) the state file is what a new conversation
   starts from, so it is written for an agent that knows nothing of this one, with the sections "Background tasks"
   and "First step after the move" (a missing first step is a warning in the log). With `conversation = "resume"`
   (`prepare_template`) the agent also lists every session cron and background task to re-create. The run waits up to `--wait-minutes`
   (default 10). A `DEFER-HANDOFF` line, a missing READY or a bad state file is a warning in the log, never a stop.
   An agent still working at the deadline is interrupted (Esc); its last tool use goes to the log, the report and
   its continue prompt.
3. Before anything is stopped, only three things call it off: `hk handoff abort` (from a plain terminal, or from an agent when the config has a single pool, after the run
   started), `<to>` started meanwhile with agents, or `<to>`'s weekly usage at 95% or more. The weekly usage is read
   from `<profile>.json` (`seven_day_pct`, `at` in epoch seconds; the profile is the config dir's name without its
   leading dot) in `$HERDR_KIT_USAGE_DIR` or `~/.local/state/herdr-kit/usage`, written by `bin/hk-statusline`
   (see `hk usage`); a snapshot whose `seven_day_resets_at` has passed counts as 0%, as in `hk usage`; without a snapshot,
   or with one older than 6 hours, the move goes on with a warning. Only then are the agents told it is called off (`cancel_template`).
4. A saved layout of a stopped `<to>` is moved aside to `bak-<time>/` in its session dir, nothing deleted, unless
   `--keep-layout`; `hk down <from>`; a wait until no `claude` process of `<from>` is alive; each conversation
   copied to `<to>`'s profile (the transcript, its `<sid>/` folder, its file-history and tasks entries; a file
   already there is renamed `.bak-<time>` first). The conversation is the one of the pane's interactive `claude`
   process (`<profile>/sessions/<pid>.json`) when Herdr names another, for example after a `claude -p` run inside
   the pane. Each agent's folder that `<from>`'s profile trusts is trusted in `<to>`'s (`.claude.json`, kept as
   `.bak-<time>` first), so a profile that never opened the project does not stop the agent at the folder-trust
   dialog. Folders trusted there are copied, the pane's working folder included even when it is not a project
   path of the config. An agent that was working, idle or done in `<from>` got past the dialog there, which Claude
   Code does not always record in the profile: its project path from the config is trusted too, and its working
   folder when that resolves inside the project path (not a scratchpad, a clone or a symlink out of it). The file is rewritten whole: a change a `claude` process outside Herdr made to
   it in `<to>`'s profile at that moment can be lost (it is in the `.bak-<time>` copy). An unreadable file is a
   warning in the log, and the agent may then stop at the dialog. Then `hk up <to>` without `autostart`, and exactly the agents that ran in `<from>`,
   each with a new conversation, all at once. A pane whose shell has not shown its prompt yet (`agent_pane_busy`,
   or `agent_start_input_failed` for a line typed before it) is tried again after 5, 10, 20 and then 30 s, for
   about 3 minutes in all. A first prompt that would make the typed start line longer than 960 bytes goes into
   `<compact state>/prompts/<session>-<agent>.txt` (0600), and the agent gets a one-line pointer to it. An
   agent starts with `--resume <conversation>` instead with `conversation = "resume"`, and also when no READY
   named a state file written after the notice (a new conversation would start from nothing; logged as
   `handoff_fallback`). The weekly usage of `<to>` is logged before the start and after it (`handoff_usage`).
   Since 0.39.0 every agent starts at once, each in its own thread and its own `try` (one agent's failure never
   stops another's start), and the continue prompt (6) goes with the process start as its first prompt, so no
   agent waits for a TUI to be ready. Only an agent with work in progress is prompted: its READY said `work=yes`
   (or said nothing), it was working, or it has session crons, a hold, an HQ lease or a background task listed in
   its state file; the facts override a `work=no`. Every other agent starts with no prompt and sleeps: its continue
   text waits in its `hk inbox` (from `herdr-kit`), read on its first turn, so an idle agent costs nothing until
   someone talks to it. That needs `herdr-kit inbox hook` on UserPromptSubmit in `<to>`'s `settings.json`; without
   it every agent is prompted (a warning in the log). A start that times out while the agent comes up counts as
   started: its prompt went with it. `[handoff] start_batch` is ignored since 0.39.0: the load a start storm made (a 16-core
   machine at 45 for half an hour on 2026-10-26) came mostly from 22 agents each loading a whole conversation at
   once, which sleepers no longer do. Then each `[[watch]]` whose `agent` names a moved agent
   in `<from>` is pointed at `<to>` in the config file (`config.toml.bak-<time>` first, logged as
   `handoff_watch`; a watch set in another layer is a warning to fix by hand), so its wake reaches the agent.
5. An agent Herdr reports blocked during startup (a login or another dialog in the new profile) is
   reported as waiting for the owner; the others go on. herdr-kit never answers such a dialog, but waits up to 30
   minutes for the owner to close it and then sends that agent its continue prompt too.
   As soon as every agent runs, the move is reported done (`all N run; X prompted, Y asleep`); `RESUMED` is
   collected after that.
6. Each started agent gets its start prompt (`start_prompts`) first, then the continue prompt: its compact rule's
   own `resume_template` if it has one, else `[handoff] fresh_template` for a new conversation (read the state
   file, its "Background tasks" and "First step after the move", and start with that step; the old conversation,
   copied to `<to>`, is named as `{transcript}` to search for a detail, never to read whole) or `[handoff]
   resume_template` for a resumed one (the same conversation goes on). Both: run CronList first, since `--resume`
   can bring session crons back, and re-create only the missing ones, and the background tasks; refresh the
   addresses of other sessions with ListAgents; an interrupted agent is told which step was cut. Then the tail asking for `RESUMED id=<id>`, looked for in `<to>`'s profile.
   An agent with a start prompt (`start_prompts`) is asked in words to run that skill first („Run the skill
   <name>.”), since a slash command does not expand inside a longer prompt or an inbox entry. Without `RESUMED`
   after 15 minutes the prompt is typed once more; after 30 the agent is reported with the one command that sends
   it again (`HERDR_SESSION=<to> herdr agent prompt <agent> "$(cat <file>)"`, the text in a 0600 file next to the
   log). A sleeper whose inbox entry was read is logged as woken (`handoff_woken`).
7. After `RESUMED`, the session crons are checked (see
   [Session crons across a new process](messaging-and-handoff.md#session-crons-across-a-new-process)); a cron still missing is a problem
   in the summary.
8. A table per agent (READY, started, RESUMED, crons, note), compact log entries with herdr-kit's version and
   sha, and a notification. Since 0.39.0 the notification ends with what the move cost in `<to>`
   (`handoff_cost` in the log): the calls of each agent's project transcripts from its start to its `RESUMED` (a
   woken sleeper: its first turn, estimated as 2 minutes after its inbox entry was read; a sleeper never woken
   counts nothing), each call once, in list-price dollars. It is a proxy, not the weekly limit's own weighting;
   the status line's change in percentage points is added and may lag.

From the stop of `<from>` to the end, each agent's progress (`planned`, `starting`, `started`, `prompted`,
`asleep`, `woken`, `resumed`, `failed`) is kept in `~/.local/state/herdr-kit/handoff/active-<to>.json`. While that file names a live
run, `hk open`, `hk up`, `hk start` and the daemon's reconcile start no agent of the move themselves (reconcile's
`--force` does, logged), and a project's start prompt is left to the move; a dead run is named with the command
below. If the run dies (a crash, a machine restart), `hk handoff resume <to>` (`--dry-run` shows the
plan) finishes it: an agent with no process in `<to>` is started, prompted or asleep as above; one that runs but was
never prompted gets its prompt or its inbox entry; an agent already prompted, asleep or resumed, or `starting`,
that still runs (its start carried its prompt) is left alone, and one with no process (after a reboot) is started.
Two resumes at once: only the first takes the marker. A run that ends with an agent not started (its start failed)
keeps the marker, so `hk open <to>` starts no bare session in that agent's pane; the notification names
`hk handoff resume <to>`, which starts it; `hk handoff abandon <to>` instead sets the marker aside (archived as
`handoff/abandoned-<to>-<time>.json`) once its run is gone, and `hk open <to>` then starts the agents like any
session's. A run that fails after the conversations were copied names the same
command, never `hk open <from>` (the conversations would run in both). A run that died before the conversations
were copied is not finished in `<to>`: resume says so, clears the marker and names `hk open <from>`, where the
conversations still are. While a move out of `<from>` has its marker (and it is not one that died before the copy),
`hk open <from>` opens `<to>` instead of reconciling `<from>`. A marker more than 10 minutes older than the computer's
boot (a clock step moves the boot as read) counts as a dead run. Unread inbox entries of a moved agent in `<from>` move to its box in `<to>`, and such an agent is
prompted, not left asleep; so is one whose session crons are unknown (no CronList before READY). A parked move
(`--no-start`) keeps no marker; its plan in `pending-<to>.json` holds `<to>`.

`hk open <from>` runs the Herdr client as a child. When the client exits because `<from>` stopped for a move, the
terminal follows to `<to>` (`handoff <from> → <to>: following to <to>`, at most 3 hops) instead of closing, and
does not start agents of `<to>` itself.

#### Session crons across a new process

Claude Code keeps session crons (CronCreate) in the process only, so herdr-kit cannot re-create them: the agent
does, and herdr-kit checks. The notice (and the `hk restart` prepare prompt) asks the agent to run CronList before
its READY line. herdr-kit reads that CronList from the transcript, where its result carries every job in full
(cron, the whole prompt, recurring), and logs it (`handoff_crons`, `restart_crons`). The continue prompt names
those crons with their exact cron, recurring and prompt (a list over 4000 characters goes to a JSON file next to
the log, and the prompt names the file). After `RESUMED` herdr-kit reads the agent's next CronList in the new
conversation and compares by cron, prompt and recurring (job ids change with the process). One that is still
missing when the agent's turn ends, or after 5 minutes, is named again in one more prompt, with another 5-minute
wait; still missing, it is logged (`handoff_crons_missing`) with its cron and the start of its prompt. A cron
there twice is a warning. An agent that ran no CronList before READY is not checked (`?` in the table, a
warning in the log). Monitors, shells and subagents are not checked: they are named in the state file, and
re-running one (a build, a deploy) is the agent's call.

With `--no-start` the run ends after the copy and the folder trust: `<to>` is not started, and the plan waits in
`~/.local/state/herdr-kit/handoff/pending-<to>.json`. That suits a machine restart between the two halves: the
agents get one notice, not two. `hk handoff resume <to>` (`--dry-run` shows it) then does steps 4 (from `hk up
<to>`) to 7, detached, unless `<to>` runs with agents by then. While the plan waits, `hk up`/`hk open <to>` start no
agent (they would open fresh conversations beside the copied ones) and a new handoff into `<to>` is refused. An
`hk handoff abort` names the agents that already got `/compact`, which cannot be taken back.

A failure after `<from>` stopped, foreseen or not, raises an alarm and leaves the rest to you; `<to>` is never
stopped. While no agent runs in `<to>` yet, the alarm names `hk open <from>`. Once some agents run in `<to>`, it
does not, because the agents would run twice: the log holds the continue prompt of every agent not resumed, to send
by hand once the agent is ready. To go back: `hk handoff <to> <from>` (the same way; the older copies of the
conversations in `<from>` are kept as `.bak-<time>`), or by hand `hk down <to>` and `hk up <from>`.

The texts are keys of a top-level `[handoff]` section (since 0.10.0), from the catalog of `[ui] language` unless
you set them: `prepare_fresh_template` and `prepare_template` (the notice for a new or a resumed conversation),
`fresh_template`, `resume_template`, `resume_tail_template`, `cancel_template`, with `{from_session}`,
`{to_session}`, `{state_file}`, `{state_section}`, `{id}`, `{agent}` and the other compact placeholders. `{why}` is
only in `cancel_template`, which has no `{state_file}`, `{state_file_latest}` or `{id}`; `{transcript}` only in
`fresh_template`. `conversation` (since 0.16.0) is `"fresh"` (the default) or `"resume"`: a conversation resumed
on another profile is read again on a cold cache, and on 2026-10-16 seven resumes cost about 6% of the weekly
limit. The
heading the state file needs is `[restart] state_section`. The `READY-FOR-HANDOFF` and `RESUMED` lines are
the protocol and are not configurable. Rollout as for `[restart]`: the release first, then
the keys; an older release ignores the section.

