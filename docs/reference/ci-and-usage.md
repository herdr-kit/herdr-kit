<!--
SPDX-FileCopyrightText: 2026 Bogumił Wrona
SPDX-License-Identifier: MIT
-->

# Reference: CI view and weekly usage

Part of the herdr-kit reference ([index](README.md)).

<!-- manual:begin -->
### CI at a glance (`hk ci view`)

A full-screen, read-only view of a CI board, for a pane or a tab: pools and runners, the verdict of main, alarms,
and one row per pull request with its stage (light, grant, tests, verdict, deploy) as a bar, the dispatcher's class
and queue position, how long it waits and on what, the runner and the red jobs. Rows are ordered by urgency (red
main, alarms, longest waits, running, green). `enter` opens a row's detail (its jobs, matrix groups collapsed, red
jobs always open; the detail scrolls with `j`/`k`, PgUp/PgDn and Home/End, `space` opens the group under the cursor, `a` all of them), `p` shows which rows hold the heavy slots of each pool, `g` shows ghost runs (GitHub runs queued for over a day with nothing to act on; left off the list, never a heavy-slot wait, a pending status, a red job or the red main's row), `o` opens the row's (or the job's) link in the browser (links are also OSC 8 hyperlinks where the terminal
passes them on), `f` filters (all, red = rows with a red job, problems = red or alarmed, waiting), `r` re-reads the board, `m` asks GitHub once for the verdict of
main, `q` quits. `--once` prints one frame and `--json` the board, for scripts.

The view knows no CI system. It reads **board JSON** (schema 1, [docs/examples/board-v1.json](../examples/board-v1.json))
from a file or from the output of a command you configure; a small script of yours converts whatever your CI
dispatcher keeps into it. Top level: `version` (1), `generated_at`, `repo` (for the check of main when no row has one), `pools` (`name`, `heavy_used`, `heavy_limit`, `holders`),
`runners` (`name`, `pool`, `state`), `main` (`sha`, `verdict`, `verdict_at`, `url`) and `rows`; a row has `key`, `workflow`, `title`,
`url`, `sha`, `stage` (`light`, `grant`, `tests`, `verdict`, `deploy`), `class`, `queue_pos`, `waiting_since`,
`waiting_on`, `runner`, `red_jobs`, `stale_statuses` (`context`, `state`, `since`), `jobs` (`name`, `group`, `state`,
`seconds`, `url`) and, for the on-demand job list, `repo` and `run_id`. Every field but `key` and `stage` is optional.
It is off by default; [docs/examples/ci-view.toml](../examples/ci-view.toml):

```toml
[ci_view]
enabled = true
dispatcher_state = { command = ["~/bin/ci-board.sh"] }   # or { path = "~/.local/state/ci/board.json" }
```

With `[features] hq = true` and `enabled`, reconcile adds a `CI` tab to the HQ workspace (`tab = false` turns that
off). Alarms: a pending status older than `stale_status_minutes` (60) with no run behind it, a slot wait over
`slot_wait_alarm_minutes` (20), a red main. `refresh_seconds` (30) is how often the board is re-read; the age of the
data turns red from `data_stale_seconds` (300, never less than three refresh intervals).

**GitHub is called rarely.** Reading the board never does, and neither do `--once` and `--json`. GitHub is asked for the job list of a row the board carries
none for (on opening its detail, and `r` inside it) and for the verdict of main (at the start, every
`gh_main_refresh_seconds` (300; 0 = only on `m`, otherwise at least 60), and on `m`; in the terminal this call runs in a
thread, so a slow GitHub never freezes the screen, and a failed one is asked again after a minute). Main is red when the latest
run of any active workflow on it is red (read from the 100 newest runs on main and, for an active workflow they do not
show, from its own latest runs); a failed call is not repeated by any viewer within `gh_detail_ttl_seconds`. All viewers share one cache (`~/.local/state/herdr-kit/ci-view/`):
an answer younger than `gh_detail_ttl_seconds` (60, never lower) is served with no call, an older one is revalidated
with `If-None-Match` (a 304 costs no rate limit), below `gh_min_remaining` (1000) remaining requests nothing is
called and the view warns (it asks again once GitHub's reset time has passed), an unknown limit counts as no
requests left, a 403 or 429 pauses every viewer for the `Retry-After` or reset time (at least a minute), every
attempt counts, a failed one too, and `gh_max_calls_per_hour` (120) caps all viewers together. Off switch:
`enabled = false`.

### Weekly usage per Claude profile (`hk usage`)

Claude Code passes its plan limits (`rate_limits`) to the status line command only, so herdr-kit records them there.
`bin/hk-statusline` wraps your status line command: it writes the weekly and 5-hour usage of the profile it runs in
to `<profile>.json` (the config dir's name without its leading dot) in `$HERDR_KIT_USAGE_DIR` or
`~/.local/state/herdr-kit/usage`, then runs the wrapped command with the same input and shows its line. Recording
never breaks the line. The wrapped command runs with mise shim directories removed from `PATH`: the status line
runs on every refresh in each pane's directory, and a tool reached through a shim would load that project's mise
environment each time. Tools the script calls (`jq`, `git`) must be installed outside mise shims (a system or
Homebrew path), or called by absolute path. In `settings.json`:

```json
"statusLine": {"type": "command", "command": "~/.local/share/herdr-kit/releases/current/bin/hk-statusline ~/.claude/statusline.sh"}
```

Use the wrapper rather than adding the recording to a status line script a plugin owns: a plugin update can
overwrite that script. `hk usage` (or `--json`) lists every profile of the config with its sessions, weekly usage,
time to the weekly reset, 5-hour usage, the age of the snapshot, and its state: `fresh`, `stale` (older than 6 hours,
so the profile is idle), `reset` (the measured week is over, so 0% since) or `none`. `hk handoff` reads the same
snapshots.

`hk usage --breakdown [--days 7] [--json]` shows where the usage went: it reads the Claude Code transcripts of every
profile and weighs each model call by list price (a proxy: the limit's own weighting is not published; an unknown model is
priced as Sonnet), then splits the share by model, profile, project, agent (main or the subagent's type), spawn
(`<type> ← <model asked for or default>`, `subagent ← ?` when the subagent's metadata is missing, `main`), what woke the turn (a prompt, a message
from another session, a task notification, a subagent) and context size. `--save-baseline` keeps that report (tagged with the price table);
later reports show the change of the weighted cost per day against it. After the prices change, a baseline made with
the old ones is not compared (the report says so); `hk usage --rebaseline` re-prices its own window at the current
prices (the old file is kept as `baseline.json.bak-<time>`). To compare against a fresh reference, use `--save-baseline`. A message from another session that arrives while an
agent works counts under the turn it joins, so the report gives both counts and the share of turns woken by a
message is a lower bound; it also prints the dates the calls actually cover (a new profile covers fewer days).

`hk usage --messages [--days 7] [--json]` shows what those messages cost: every main-session turn woken by a
message from another session, grouped by sender (the message's `from-name`, `?` when it has none) and receiving
project, with turns, list-price cost, cost and calls per turn and the share, plus the turns of at most two calls (a
read and a one-line reply, the ones a non-waking delivery saves). Calls of subagents the turn spawned are not
included, so it is a lower bound. It does not take `--breakdown`, `--save-baseline` or `--rebaseline`.

