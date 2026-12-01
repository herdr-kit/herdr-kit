<!--
SPDX-FileCopyrightText: 2026 Bogumił Wrona
SPDX-License-Identifier: MIT
-->

# Reference: Moving agents between sessions

Part of the herdr-kit reference ([index](README.md)).

<!-- manual:begin -->
### Moving agents between sessions (`hk migrate`)

Since 0.64.0. `hk handoff` moves every agent of a session into an empty one and stops the first. `hk migrate` moves
**chosen** agents of a running session into another running session of the same pool, which may already run agents, and
touches nothing else: the session they leave keeps running, and an agent that is not chosen is never stopped, prompted or
held. It is a partial handoff and a join in one command. Nothing runs by itself: the daemon, `hk switch`, placement and the
hooks never call it; only a command someone typed starts it. No config key is specific to it except one (below), and it has no config table of its own: `[handoff] conversation` and the `[handoff]`
resume and cancel texts apply to it as they are; the notice texts (`migrate.prepare`, `migrate.prepare_fresh`) are catalog
texts with no config key. The one key is `[features] migrate_same_profile` (default `true`): between two
sessions of **one** Claude profile the move is on by default, and `migrate_same_profile = false` turns it off (the plan
refuses it, naming the key, and a run already started stops before it stops anything). Moves between two profiles are not
affected by the key.

**Rollout, in this order:** 1. install the first public release or newer on every machine that reads the config (an
older release rejects an unknown `[features]` key, and `hk` then stops on that config); 2. then write `migrate_same_profile = false` where the
move should be off. The default is on, so a config without the key needs no rollout. Rollback runs the other way: remove
the key first, then install the older release.

```bash
hk migrate work personal --agents api --dry-run   # the plan and the refusals; nothing sent, nothing stopped
hk migrate work personal --agents api,web         # print the plan, then run detached; prints the log path
hk migrate work personal --project billing        # every live agent of the project that can move
hk migrate work personal --all                    # every agent that can move; the others stay, with their reasons
hk migrate status                                 # what moved out of which session, where it runs now
hk migrate --settle work --agents api             # api belongs to `personal` now: its ledger entry goes
hk migrate --undo work --agents api               # give api back to `work`: its entry goes, `work` starts it again
hk handoff abort                                  # a running migration stops before it stops anything
```

**Choosing.** Exactly one of `--agents a,b` (names as Herdr lists them), `--project p,q` (every live agent of those
projects; a name that is no project of the config refuses the command, `--project: no such project`, while a known project
with no live agent is an empty selection) and `--all`; none or two is a usage error (exit 1). `--wait-minutes` (default 10, a positive number) is how long
the run waits for the agents to answer. There is no confirmation prompt and no dry-run default: `hk migrate` prints its
plan, then acts, and `--dry-run` is the report-first mode (`move`, `pin`, `stay` and `note` lines per agent, then
`dry run: nothing sent, nothing stopped`). Session arguments resolve as for `hk handoff` (name, alias, suffix). The exit
code is 0 when the run went ahead (or would), 1 after a refusal.

**What refuses.** The whole command, with nothing started: the same session twice; the pool wall (an agent reaches its own
pool only, an unknown caller on a configuration with several pools is refused with exit 3 before anything is read, as for
`hk handoff`); `<from>` not running; `<to>` not running (**the target must already run**: `hk open <to>` first, a migration
never starts a Herdr server); a parked handoff, an active marker or a running handoff or migration that touches either
session, in either direction; `--agents` naming an agent that is not live in `<from>`; nothing selected, or nothing that can
move. Per agent: a `--agents` name that cannot move
refuses the whole command (a typo costs a refusal); an agent chosen by `--project` or `--all` that cannot move is **pinned**:
it stays running, with its reason on a `pin` line. The reasons: not a Claude agent (it has no state-file move yet, see
Providers); `<to>` has no such project, its profile takes no Claude (a `providers` list without `claude`), or the project
folder is gone; the same name already runs in another session of the
pool (only when that pane still has a claude process: an ended record does not count; no suffix and no merge, the refusal
names the other instance and the ways out: end it, leave the agent out, or move that one the other way); its slot in `<to>`
holds another agent or a conversation pending resume; background work (it would die with the process); a hold of another
holder, an HQ lease included (the caller's own hold on its own pane is ignored). A working agent is not a reason, only a
`note`: the notice is queued and the run waits. The caller's own agent counts as idle. A built-in coordinator (`hq`,
`hq-<pool>`) is pinned by `--project` and `--all` and moves only when named with `--agents`.

**The run** is detached and is the handoff's own runner with its own marker (`active-<to>.json` with `kind: "migrate"`), so
`hk handoff resume|abandon <to>` and `hk handoff abort` work for it, with texts that are the migration's.
1. A hold on every chosen agent (the compact daemon does not touch them), released at the end.
2. The notice to each chosen agent (queued for a working one; English and Polish catalog texts, no config key): this agent
   is being moved from `<from>` to `<to>`, `<from>` keeps running, only this agent moves, nothing is stopped until it
   answers, and the answer ends with `READY-FOR-HANDOFF id=<id> work=<yes|no>` or `DEFER-HANDOFF id=<id>`. A working agent is
   **never interrupted**: no Esc, except answering "Stay" to the exit dialog of an idle agent that already answered READY. The run waits up to `--wait-minutes`.
3. Who goes: an agent that answered READY, with a usable state file, idle, with no background work, no new foreign hold and
   no new same-named agent in the pool. Every other agent stays: DEFER, no READY, still working, a changed conversation. It
   is told the move is called off for it (`[handoff] cancel_template`), keeps running where it is, loses its hold, and the
   report says why. A busy agent may need a second run.
4. Called off for everyone, with nothing stopped: `hk handoff abort`; `<to>` no longer runs; a handoff or migration now
   touches `<from>` or `<to>`; `<to>`'s weekly usage is at the limit of `hk handoff` (95%).
5. Each going agent gets its ledger entry (below) first, then, after one more look at its status and at its slot in `<to>` (an agent that
   began work, or whose slot another agent took, since the verdict stays; a slot taken after that is a start that fails, never a prompt to the other agent), `/exit`. One whose `/exit` is refused (work other than session
   crons) stays. One whose claude outlived the exit stays when its claude is in the pane's foreground and is **held back**
   when only a shell is in front of a claude that is still ending: nothing is started for it in `<to>`, so no second
   process writes its conversation, and `hk handoff resume <to>` starts it once the process is gone.
6. Conversations (below), then the agents start in `<to>` at once, each in its own slot, with the resume prompt, the
   `RESUMED` check, the session-cron check and the unread inbox mail of each carried to its box in `<to>`; each `[[watch]]`
   of a moved agent is pointed at `<to>` (the config is backed up first; `hk handoff resume <to>` does it for the agents it
   starts, so a run that died before this step loses no watch).
7. The report: `moved N of M; stayed: kb (no READY in 10 min), bok (DEFER)`, a notification, and compact-log rows with
   `kind=handoff` and `action=migrate_*`.

Where each agent goes: **its own slot**, the pane of its name in its project's workspace in `<to>`. A missing workspace or
second pane is created as `hk up` creates it (never an agent); no agent pane is ever closed or renumbered. Agents of the
same project that did not move are not in the way. The pane an agent left in `<from>` stays a plain shell, so a project that
moved completely leaves an empty shell pane there.

**Conversations.** Between two Claude profiles the files of each moved agent's own conversation are copied to the same
places in `<to>`'s profile (an existing file is renamed `.bak-<time>` first, the source stays in place) and each folder it
works in is trusted there (`.claude.json`, backed up first); `[handoff] conversation` decides whether the agent resumes the
copy or starts a new conversation from its state file. With `conversation = "resume"` between two profiles, an idle chosen
agent whose context is past its soft threshold with a warm cache is sent `/compact` before the notice, while the cache is
cheap; an agent that then stays (no READY, DEFER, a refused `/exit`) stays compacted: that cannot be taken back. The project's `memory/`, other agents' transcripts and settings,
hooks and plugins are not carried. Two sessions of one profile copy nothing: the conversation is resumed in place, with its
id. Two sessions of one profile share one conversation folder, so a pane in `<from>` that still showed the ended agent
could run a second writer on the same conversation if Herdr resumed it there (Herdr resumes a saved conversation on a
pane, probably when a client attaches; that trigger is not measured). What was measured (Claude Code 2.1.326 with a real
Herdr, one pane, a throwaway agent): after `/exit`, after a `kill -9` of the claude process and after a server restart
(`hk down`, `hk up`), within 5 s the pane shows no `agent_session` (and, after `/exit`, the agent is gone from `agent list`), and it stays so at 60 s. So
two sessions of one profile can migrate: the probe is measured, and there is nothing to clear (`clear` is none, the run takes
the ended name off the record and no more). What was not measured: a client attaching to a record that outlived the
server (a pane whose agent was alive when the server stopped keeps its `agent_session`, and nothing resumed it by the
server start alone; an attach needs an interactive client). The read-back guards that case: before the start in `<to>` the run reads `pane list` of `<from>` again,
and an agent whose pane still shows its conversation is not started in `<to>` (the marker is kept and the report says why).
The read-back runs once the process is gone, while the probe sampled at 3-5 s, so a legitimate migration can be held back
once if Herdr still shows the conversation for a moment; `hk handoff resume <to>` starts it (the safe direction: nothing is
started twice). Watch the first migration of two sessions of one profile.
Sessions of different profiles migrate as before.

**The moved-out ledger.** `~/.local/state/herdr-kit/migrate/out-<from>.json` (for a pool other than `default` under
`pools/<pool>/migrate/`) holds one entry per moved agent: `to`, the conversation id, when, the release that wrote it and the
state, `moving` (written before the `/exit`) or `moved`. It is kept until a person ends it, whether `<to>` is alive or not,
so a reboot cannot start an agent twice: while an entry exists `hk up`, `hk open` and the hook that reconciles a session when Herdr starts start nothing
for that agent in `<from>` and name the way on, `hk start <project> --session <from>` is refused (`--force` starts it anyway
and logs `migrate_override`; it never starts anything past a ledger that cannot be read), and `hk inbox send <from>/<agent>`
fails with the address where the agent runs now (a message is never forwarded). A ledger that cannot be read is an error,
never an empty ledger: nothing starts in its session until `hk migrate --undo|--settle <from> --force` sets the file aside
as `.bak-<time>` and ends every entry in it (refused with `--agents`).
- `hk migrate status [--json]` lists every entry (state, age, and where the agent runs now: in `<to>`, not moved and still in
  `<from>`, nowhere, or unknown when Herdr does not answer) and the migrations in progress, through the pool wall: an agent
  sees its pool and a last line counts what it does not see, a person sees every pool.
- `hk migrate --settle <from> [--agents a,b]` confirms the move; it is refused while the agent is not live in `<to>`.
- `hk migrate --undo <from> [--agents a,b]` gives the agent back: the entry goes, `[[watch]]`es move back to `<from>`, and
  the next start of the agent in `<from>` (`hk up`, `hk open`, `hk start`) resumes its conversation (`--resume <sid>` of the
  entry, noted in `migrate/back-<from>.json` and used up by that start; in one profile it is the conversation `<to>` went on
  writing, between two profiles the original, which the migration only copied); when the transcript is no longer in
  `<from>`'s Claude profile the start says so and opens a new conversation. It is refused while the agent runs in `<to>` (use the
  reverse migration) and while `<to>` runs but does not answer. Without `--agents` both take every entry of `<from>`; every
  named agent is checked first and one refusal leaves the whole ledger as it was. Neither reads or touches `<from>`'s Herdr.
- The reverse migration `hk migrate <to> <from> --agents a` also removes the entry of an agent that started in `<from>`, and so
  does a plain `hk handoff <to> <from>` and a way round (`a -> b -> c -> a` clears the entries in `a` and `b`): an agent that
  runs where its entry says it left is no longer "moved".

`hk doctor` shows the ledger, read only and only when a ledger exists: `migrate_ledger_pending` (warning: an agent moved and
runs nowhere; `hk open <to>` or `--undo`), `migrate_held_back` (warning: an agent a kept migration holds back),
`migrate_ghost_pane` (warning: a pane of `<from>` still shows the conversation of an agent that moved, so restarting `<from>`
would run it twice; move it back first), `migrate_ledger_damaged` (warning: a ledger that cannot be read) and
`migrate_ledger_open` (optional: an entry older than a day whose agent runs in `<to>`; settle it). The `agent_twice` hint
names `hk migrate`.

**Stop and undo.** `hk handoff abort` stops a migration before the first `/exit`; afterwards the way back is the reverse
migration `hk migrate <to> <from> --agents a,b` or `--undo`. `hk handoff resume <to>` finishes a run that died;
`hk handoff abandon <to>` sets its marker aside and keeps the ledger entries. `hk handoff` itself refuses while a migration
names either of its sessions.

**Rollout.** Install the release (`hk compact install --release v0.64.0`), run `hk migrate FROM TO --agents X --dry-run`, then
one idle agent for real.

**Rollback.** The order is not optional: v0.63.0 reads a migrate marker as a handoff (`hk open <from>` would follow it) and
does not read the ledger (`hk open <from>` could start a moved agent a second time). Rollback, in this order: 1. no run in
progress (`hk migrate status`; let it end, or `hk handoff abandon <to>`); 2. every ledger entry settled or undone
(`hk migrate --settle|--undo <from>`, or the reverse migration); 3. `hk compact install --release v0.63.0`. The release that
is being left enforces it: `hk compact install --release` and `--release-file` refuse before anything is checked out, read or unpacked
while a migrate marker or a ledger entry written by a newer release exists in any pool's state
folder, and name the file: `<file> was written by v0.64.0; v0.63.0 would read it as a handoff` (a marker; then `hk migrate
status`, `hk migrate --settle|--undo <from>` or `hk handoff abandon <to>`), or `<file> was written by v0.64.0; v0.63.0 does
not read it, so `hk open <from>` could start an agent that moved out a second time` (a ledger; then `hk migrate status`,
`hk migrate --settle <from>` or `hk migrate --undo <from>`). The rule compares releases only, so a patch downgrade
(`v0.64.1` to `v0.64.0`) is refused too while a file written by v0.64.1 exists: the gate cannot tell that the patch left the
format alone, and there is no flag. Those ways out are for a marker or a ledger that reads. A marker that
cannot be read but says `migrate` blocks the gate too, and none of `--settle`, `--undo` and `hk handoff abandon` reads it:
`hk migrate status` shows it as an `error` row naming the file, and the way out is to check it and delete that file (an
unreadable ledger is set aside with `hk migrate --undo|--settle <from> --force`). No flag lifts it. It reads files, not the config, and ignores an
`abandoned-*.json` marker, a `.bak-<time>` copy and an empty ledger. Only the release that is left enforces it: an older
release running `install --release` does not see the gate. It is a guard, not a lock: only `install --release` and
`--release-file` ask it, so a plain `hk compact install` and a `git checkout` of an older tag do not ask it either (known
limit: do the rollback steps above first). 0.64.0 adds no config key, so a 0.63.0 config loads unchanged
either way.

**Known limits.** A client attaching to a record that outlived the Herdr server was not measured; the read-back before the start in `<to>` is the guard. A non-Claude agent is pinned
(it has no state-file move yet, see Providers). The target must already run. One run into a session at a time; two started
together both stand down. A busy agent stays and may need a second run. The project's `memory/` and other agents' transcripts are not
carried. A name that runs anywhere in the pool refuses. Mail to a moved agent is not forwarded (a hint names where it
runs). The ledger is never pruned: `--settle` or `--undo` ends it. `hk handoff abort` stops a migration before the first
`/exit` only. A fully moved project leaves an empty shell pane in `<from>`. The rollback gate is enforced by the release
that is left only, by `install --release` and `--release-file` only, and it sees an unreadable `active-*.json` marker only when its text says `migrate` (any other kind cannot be told). `hk migrate status` scans only the
sessions of the config, as does `hk doctor`, so the ledger of a session that has left the config is reached by
neither, nor by `--undo|--settle`: put the session back, or move the file away by hand. `--undo` does not clear an ended record's name in `<from>`; none is left to clear on a measured Herdr (after `/exit` the
agent is gone from `agent list` within 5 s), so `hk up <from>` after `--undo` says the agent is already present only when the name was seen again.
`hk migrate --undo <from>` run in the few seconds between the ledger entry and the run's marker (the last look at the
agents and their slots) is not refused: the agent still runs in `<from>`, so nothing shows it as moving. The run goes on and
moves the agent, its entry is gone, and `<from>` would start it again from the note `--undo` left; check `hk migrate status`
before an `--undo` while a migration of `<from>` runs.
Deferred: `hk switch` does not join a running session (`[switch] join`, a release after v0.64.0), and config keys of its own
and movers for other providers wait for later releases.

