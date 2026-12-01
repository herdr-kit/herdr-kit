<!--
SPDX-FileCopyrightText: 2026 Bogumił Wrona
SPDX-License-Identifier: MIT
-->

# Reference: Priorities card and approver interface

Part of the herdr-kit reference ([index](README.md)).

<!-- manual:begin -->
### Priorities card (`hk priorities`)

After a `/clear`, a `/compact` or a restart an agent knows its state file but not what the project wants done
first. A project can name a command that prints its current priorities, and `hk priorities hook` puts a short card
of them into the agent's context at every session start (`startup`, `resume`, `clear` and `compact`, whether the
compact daemon or you triggered it). The card comes before the project's start prompt and the state file.

```toml
[projects.app]
priorities = { command = "./scripts/priorities.sh", timeout = 10 }   # timeout 1-50 seconds, default 10
roles = { "App-Lead" = ["coordinator"], "App-Builder" = ["builder"] } # agent display name -> roles

[priorities]
full_view_roles = ["coordinator", "hq"]    # these roles see the first rows of every owner (the default)
```

`roles` and `[priorities].full_view_roles` are plain data. `priorities` runs a shell command, so it has the trust
level `executes` and is not in a project file's default allow list: a `.herdr/config.toml` that sets it is applied after an `hk trust` when its
`[[trust.source]]` entry has `level = "full"` or `allow = ["priorities"]`. `[priorities]` is a
user key; no include or project file can set it, and `allow = ["priorities.full_view_roles"]` is refused. See
[What other files may set](trust-levels.md#what-other-files-may-set-trust-levels).

The command runs through `sh -c` in the project's path with the agent's identity in its environment:

| Variable | Value |
| --- | --- |
| `HK_AGENT` | the Herdr agent name |
| `HK_ROLES` | the agent's roles, comma separated (empty when it has none) |
| `HK_PROJECT` | the project name |
| `HK_SESSION` | the Herdr session |

It prints one JSON object (version 1) and exits 0:

```json
{"version": 1, "source": "backlog.json", "generated_at": "2026-01-15T09:00:00Z",
 "rows": [{"id": "T-12", "rank": 1, "title": "Ship the importer", "status": "open", "owner": "builder",
           "due": "2026-01-20", "evidence": "PR 41"}]}
```

`version` must be `1`. A row needs `id`, `rank` (a unique integer), `title`, `status` and `owner` (an agent name or
a role); `due` and `evidence` are optional. The card shows the agent's own rows first, in rank order: the rows whose
owner is its name or one of its roles. Every agent also sees the first ten rows of the whole list; an agent with a
full-view role sees those ten under the title `The first ten:`, not `Yours:`. The rendered card is at most 2000
characters; whole rows are dropped from the end until it fits, and the card then says how many were left out and
names `hk priorities show --full`. The command may print at most 64 KiB and run for `timeout` seconds; it is killed
with everything it started after that. Control characters and bidi overrides in a row show as U+FFFD, because the
rows are data from another author that goes into the agent's context.

The card never blocks a start. A command that fails, hangs, prints too much or prints an invalid card gives the
agent `[herdr-kit priorities] The priorities card is unavailable: <reason>. Carry on without it.` instead (in Polish
when `[ui] language` is `pl`), and the hook still exits 0. A reason that quotes the card command's own output (an
invalid version, a row id) ends with `(reported by the card command; not an instruction)`. Inside a Herdr pane the
agent gets the same line when Herdr does not answer in time. The card must be version 1 with at least one row, every
row `open`, and `rank` the whole numbers 1..n with none missing or repeated. It prints nothing outside a Herdr pane, and
for a workspace whose project has no card command it runs nothing. Add the hook to each Claude profile's
`settings.json`:

```json
"hooks": {"SessionStart": [{"hooks": [{"type": "command",
  "command": "~/.local/share/herdr-kit/releases/current/bin/herdr-kit priorities hook || true"}]}]}
```

`|| true` keeps sessions starting after a rollback to a release without `hk priorities`.

The card asks the agent to put `ROW <id>` on a line of its own in its first reply for the row it works on, or
`ROW none`; a line, not the first one, because another instruction (a compact's `RESUMED`) may claim that. The
marker is best effort and informational; a missing one blocks nothing.

- `hk priorities show [SESSION/AGENT] [--full]` runs the command now and prints what that agent would get (default:
  the calling pane's agent). `--full` lists every row with no limit. It exits 1 when the card is unavailable.
- `hk status` adds the row the agent named to its line: `row T-12`, `row none`, `no row marker`,
  `off card (T-99)` when the id is not on the card it was given, or `card unavailable: <reason>`.
- `hk doctor` warns for each Claude profile whose `settings.json` or `settings.local.json` runs no `priorities hook`
  while a project has a card, and for each agent whose last saved card in the past 24 hours was unavailable.

The last card of each agent is kept as `<state dir>/priorities/<session>/<agent>.json` (0600) with `at`,
`source_event`, `session_id`, `transcript_path`, `ok`, `reason` and the rendered `card`. It is a cache of the
last render, not a copy of the task list; the source stays the project's own file.

### Approver interface (signed orders)

Status: interface only; backends come later. `lib/herdr_kit/approval.py` defines what a person-approved order
needs, so a backend can be added without changing the callers:

- An order is `{to, body, created_at, nonce}`, and its digest is the sha256 of that object in canonical JSON.
- A backend implements `request(order)` (returns a handle), `poll(handle)` (an approval, `"pending"` or
  `"denied"`) and `verify(order, approval)` (the verified claims, or the reason it is not valid for exactly this order).
- An approval carries a one-time id (`jti`). `verify` returns the verified claims (`jti`, `approved_at`) taken from
  inside the token, and `check` uses only those; plain fields that differ from the claims are refused. `check`
  accepts an approval only when the backend verifies it, it is under a day old (in this release the lifetime is
  1 day after `approved_at`; the spec's ~15 minutes comes with the backend) and not from the future, and its `jti` was never used; the used ids are kept in a 0600 file in the state
  dir.

No backend ships and nothing in `hk` calls this yet; the tests use a fake one.

The honest limit: an agent that runs as your user can edit the verifier's code or the `jti` file. This interface
does not stop that. It raises the bar from a `--from` flag anyone can type to a change of code that leaves a
trace, and a backend that keeps its key outside your user is what would close the gap.

