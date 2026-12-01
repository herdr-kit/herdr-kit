<!--
SPDX-FileCopyrightText: 2026 Bogumił Wrona
SPDX-License-Identifier: MIT
-->

# Reference: Placement

Part of the herdr-kit reference ([index](README.md)).

<!-- manual:begin -->
### Placement

Since 0.63.0. Placement chooses where the agent of a project that is **not running** starts: which session, and so which
profile (which account). It decides a start and nothing else: it moves no running agent (`hk handoff`, `hk switch` and `hk migrate`
do that), it never changes the profile of a session, and it chooses only inside the project's pool (the wall of
"Profiles and pools"). A project with fewer than two sessions to choose between, a coordinator (`hq`, `hq-<pool>`) and a
project with `agent = "none"` are never placed, and an install with one profile changes nothing.

```toml
[placement]
mode = "report"       # "off" | "report" | "act"; the default is "report"
history_days = 30     # a transcript of the project newer than this many days counts as its history

[[project]]
name = "billing"
profile = "work-b"    # optional pin (project.profile): a profile of the config
pool = "work"         # optional (project.pool): the pool the project may be placed in
```

`mode` says what placement does with its decision, `history_days` (30) is the window of the history rule below.

- `mode = "off"`: plain `hk start` and autostart run no placement: it reads nothing and writes no row (a `--profile` or
  `--session` flag still reads what it needs).
- `mode = "report"` (the default): at each `hk start` of a project that has two or more sessions to choose between,
  placement decides and writes one row to the compact log; the agent starts where it started before, and `hk start` and
  `hk up` print nothing new. Read the rows with `hk placement log`, or ask now with `hk placement show`.
- `mode = "act"`: the decision is applied.
- `hk start --session S` and `hk start --profile X` are your explicit choice and act in every mode. A pin
  (`project.profile`) is a standing instruction, but it waits for `act`: in `report` it is only shown as the decision.
- `project.pool` names the pool a project may be placed in. Without it the pool is that of the sessions that may run the
  project (`session.projects`, `project.sessions`); when those span several pools, the project is not placed
  automatically (`hk start` in `act` refuses and says so) until `project.pool` names one, and `hk doctor` warns
  (`placement_pool_ambiguous`). `project.profile` must name a profile of the config (an implicit one counts) and, with
  `project.pool`, a profile of that pool; anything else is a config error that names the key.
- `[placement]` is for your own file only. `project.profile` and `project.pool` are `permissions` keys, so a project's
  own `.herdr/config.toml` cannot set them (the same refusal as `agent_args`, lifted only by a `[[trust.source]]` of your
  own file that trusts the folder at level `full`), and a project file has no `[placement]` at all.

The first rule that applies decides:

1. `--session S`: S. Only the pool wall is checked: a session that does not list the project is not refused (the start
   then does what it did before, which starts nothing for that project there), and a project that already runs elsewhere
   is not looked for: this is the way to a second instance.
2. `--profile X`: a session of profile X, which must be a profile of the project's pool; when the project's pool is
   ambiguous (its sessions span pools and `project.pool` names none) any profile with a session that may run the project is
   accepted, and the pool of X is then the pool of the start.
3. `pin`: a session of `project.profile` (`act` only). When none of its sessions can take the start the row says so and
   the next rule decides; a pin to a profile with no session that may run the project is refused.
4. `history`: the profile of the pool whose config folder holds the newest transcript of the project not older than
   `history_days`: a non-empty `*.jsonl` in `projects/<project path with every character that is not an ASCII letter or digit
   replaced by "-">` of the profile's config folder (the path as written and with links resolved are both tried). Only
   transcripts count, not memory, and nothing is stored: the folders are read as they are, so a conversation Claude Code
   pruned is no history, and one continued in another profile (after `hk handoff`, say) makes that profile the project's
   own as soon as its transcript is the newest; equal times go to the profile that comes first in the config.
5. `ranking`: the rule of `hk switch`. A profile with a weekly figure comes before one without; among those with at least
   `min_headroom` percent left the earliest weekly reset wins, else the most headroom; ties go by config order. A
   profile at or above `target_max` is dropped. A fresh figure wins a tie against a stale one.
6. `default`: no profile has a figure. The start goes where `hk start` goes today, inside the pool: the caller's own
   session when it is a candidate, else the first candidate with a running session in config order. The row says
   "no figure" and names `hk usage --probe`.

Placement has no thresholds of its own: it reads `min_headroom` (20) and `target_max` (95) of `[switch]` with their
meaning there, whether or not `[switch] enabled` is true. A figure is the weekly percent of `hk usage`: fresh, stale (the
last measured week, still right for a profile nobody uses) and reset (0) are known, `none` is not. Placement never
measures in the background. In `act`, when the winner of the ranking has no figure or a stale one, a person's `hk start`
runs one probe of that profile (the one of `hk usage --probe`, up to 60 s) and decides again once; a failed probe keeps the old figure.
Autostart and agents never probe.

Which session of the chosen profile: the caller's own when it is one of them, else the one with the fewest live agents,
ties by config order. A session that a handoff is moving (parked, moving in or moving out) is never chosen. When no
session of the profile runs, `hk start` by a person starts the first of them, as `hk start --session` does; an agent and
autostart never start a Herdr server, so they skip the profile and, when no profile of the pool has a running session,
refuse ("no session of pool P runs: hk open S"). By rules 3 to 6, a project whose agent already runs in a session of the
pool is not started again: in `act` `hk start` says "P already runs in S".

In `act`, `hk start P` is refused, and says what to do, when every profile of the pool is at or above `target_max` (`--session`
or `--profile` starts it anyway) and when Herdr cannot say which sessions run; an agent's `hk start` is also refused when
no session of the pool runs (a person's `hk start` opens the first session). In
`report` the row says "would refuse" and the start goes ahead as before. The profile of a pin or of the history is used
even at or above `target_max` (the row says so): placement does not move a conversation, `hk switch` does when the
session reaches its limit.

**Autostart.** A session's `autostart` starts a project when the session is opened (`hk open`, `hk up`,
`hk start --with-autostart`, `hk add`, `hk config --sync` and the "Sync workspaces" pane action all run `reconcile`). In `act`, a
project listed in the `autostart` of exactly one session of its pool stays there. A project listed in two or more
(`autostart = ["*"]` with `sessions = ["*"]` is the usual case) is placed once: the candidates are the sessions of the pool
that list it and run or are the session being opened. If another session T is chosen, or the project already runs in T,
the opened session logs `placement_skipped: P not started in S, placed in T` and does not start it; if the pick would
not run, the opened session starts it. A refusal because every profile is full, or because Herdr cannot say which sessions
run, skips the project (the first also raises an alarm for the opened session); any other refusal, and an error of
placement (`placement_error`), start the project as before. In `off` autostart reads and writes nothing; in `report` it starts what it started before. For a project listed in two or more
sessions the gate also reads Herdr's session and agent lists, and writes a row for a project it decides something about
(`placement_decision`, `placement_default` when no figure decided it, or `placement_refused`; none when the project already runs,
is listed in one session only, or in a dry run, which takes no lock and writes no row); the gate runs under the session's lock.
It reads nothing for a project whose pool is ambiguous (a refusal, the project starts as before) or that placement does not
place (a coordinator, `agent = "none"`, fewer than two sessions to choose between).

**The spare.** The switch moves a session only into a session that has no agent. So with `[switch] enabled = true`,
`ranking` and `default` keep one empty session spare: when exactly one session of the pool has no live agent (a stopped one
counts as empty), they do not place there unless it is the only candidate left. `--session`, `--profile`, a pin and the
history are not limited by this.

**Commands.**

- `hk start --profile X P…` starts the projects in a session of profile X (herdr-kit picks the session as above). It cannot
  be combined with `--session`. For a project that has two or more sessions to choose between, a person may name any profile of the
  project's pool, an agent only one of its own pool, and a profile of another pool is refused with exit 3. For a project
  with fewer than two sessions to choose between the command starts its one session of profile X; when X has none that runs
  the project, a person gets exit 1 and "profile X has no session that runs P on this host". When the project's conversation is in another profile the command prints
  that this start is cold.
- `hk placement show [P…] [--all] [--probe] [--json]` prints the decision `hk start` would make now, whatever the mode:
  the session, the profile, the rule and every candidate with its figure. It writes nothing except the figure that `--probe`
  measures. `--probe` (a person at a
  terminal) first measures the candidates whose figure is none or stale.
- `hk placement log [-n N] [--json]` prints the last placement rows of the compact log: `placement_decision` ("would
  start P in S" in `report`, "starting P in S" in `act`), `placement_default` (no figure), `placement_refused`,
  `placement_skipped` (autostart) and `placement_error`. Both commands follow the pool wall like `hk switch report`.
- `hk doctor` warns with `placement_no_usage` when a pool has two profiles with a session and no weekly figure for any of
  them (put `hk-statusline` as the Claude status line, or run `hk usage --probe`), and with `placement_pool_ambiguous`
  (above). Neither is shown with `mode = "off"`.

The daemon, `hk handoff`, `hk restart`, `hk switch` and the pane actions "Start agent here" and "New agent pane" place
nothing: they have no one to answer a dialog, and they resume or start exactly what ran or what you pointed at. Placement
is a command someone ran (`hk start`) or a session someone opened (the autostart above).

**Known limits.** Placement never moves a running agent; `hk migrate` moves chosen agents on a command. The daemon, `hk handoff`, `hk restart`,
`hk switch`, `hk up --start P` and the pane actions "Start agent here" and "New agent pane" place nothing. A project listed in the `autostart` of exactly one session
stays there, and an ambiguous pool is not gated at autostart (name it with `project.pool`). History is the newest
transcript within `history_days`, derived and not a ledger: a profile used outside Herdr, with a stale figure, is
overestimated. With `[switch] enabled` one empty session is kept spare until `[switch] join` (a release after v0.64.0). Two
terminals starting one project at once can start it twice, in different sessions: the already-running check is not atomic.
`hk placement show` ignores `-n`. The autostart gate re-reads the session and agent lists and the history folders for every
autostart project listed in two or more sessions, on every `hk up`, `hk open` and session sync (a memo per reconcile is deferred). Deferred: thresholds of its own (it shares `min_headroom` and `target_max` with
`[switch]`), the history and figures of Codex and Gemini, and placement for `hk up --start`.

**Rollout and stop.** Rollout: install the release first (`hk compact install --release v0.63.0`); the default `report`
changes only the compact log. Read `hk placement log` for a few days, then `mode = "act"`. To stop acting, set `mode =
"report"` (or remove the table: it is the default); `mode = "off"` also stops the log rows and the reads.

**Rollback.** Rollback: to go back to an older tag the owner of the installation runs
`hk compact install --release <previous>`. An older tag ignores `[placement]`, `project.profile` and `project.pool`, so
projects start where `hk start` starts them today and the pins are lost; removing those keys from the config files first
is tidiness, not a requirement.

