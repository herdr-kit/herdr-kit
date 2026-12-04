<!--
SPDX-FileCopyrightText: 2026 Bogumił Wrona
SPDX-License-Identifier: MIT
-->

# Reference: HQ, fleet rules and rules in force

Part of the herdr-kit reference ([index](README.md)).

<!-- manual:begin -->
### HQ coordinator

With `features.hq = true` every session gets an `hq` workspace whose agent takes a task from you,
splits it across the project agents, waits for their `RESULT:` lines and reports back. Its
instructions live in `~/.local/state/herdr-kit/hq/AGENTS.md` (`CLAUDE.md` includes it). They are created
from a template once and never overwritten, so they are yours to tailor (language, conventions).
The folder is HQ's working directory (its agent keeps notes such as `STATE.md` there), not
configuration: leave it out of any sync (see [Sync across machines](sync-and-updates.md#sync-across-machines)).
Starting or restarting agents, compact/clear, plugin reloads and plugin config writes are platform actions.
When `[hq] specialists` names a `platform` agent (an operator agent, or herdr-kit's automation run by a person),
HQ asks that agent for them instead of doing them. When no operator is named, HQ runs them itself with `hk`:
`hk map --section platform` tells it which case it is in. Who holds the operator role, and what it may do on its
own, is your local rule; write it in HQ's `AGENTS.md` and the operator's instructions.

#### What HQ knows about the setup (`hk map`)

`hk map` prints the setup HQ works in, read on demand instead of kept in its instructions:

- `projects`: each project with its path, agents and the agent types it defines;
- `profiles`: the Claude profiles (config folders) with their enabled plugins;
- `catalog`: the subagent types of the agent catalog, with their descriptions;
- `commands`: the `hk` subcommands with their one-line help;
- `specialists` and `knowledge`: the `[hq]` keys below;
- `platform`: `operator: none — run platform actions yourself with hk`, or `operator: <agent> — ask them for
  platform actions`, and which Herdr sessions are running (an agent is addressed in a running one).

`hk map --section <name>` prints one section, and `--json` prints it as data. The HQ template tells HQ to read the
section it needs before it routes a task.

```toml
[hq]
specialists = { platform = "herdr", legal = "grc" }   # topic → agent HQ routes it to
knowledge = [{ name = "lore", how = "lore search <words>" }]   # where past work is, and the command that reads it
```

Both keys are optional. Without `specialists.platform` HQ is its own platform operator.

#### Written processes (`hk process`)

When HQ solves a kind of problem for the second time, it writes the way it did it down as a process: one Markdown
file in `<hq folder>/processes/`, with when it applies, where it routes (an agent or a subagent type) and the model,
then the brief as the body.

| Command | What it does |
|---|---|
| `hk process add <name> --when "<when it applies>" --route <agent or type> [--model M] [--file brief.md] [--replace]` | writes a process; the brief comes from `--file` or stdin; `--replace` keeps a backup of the old file |
| `hk process find <words…> [--json]` | the five best matches (words in the name count 3, in "when" 2, in the brief 1) |
| `hk process show <name>` | prints a process and counts the use (`used`, `last_used`) |
| `hk process list [--json]` | every process with its use count |

The HQ template tells HQ to run `hk process find` before it solves a problem and to write a process after it
solved a new one. Names are lowercase letters, digits and `-`, at most 64 characters.

#### Improvements HQ carries out (`hk improve`)

| Command | What it does |
|---|---|
| `hk improve add "<title>" --why "<evidence>" [--signal "<what will show it worked>"]` | opens an item and prints its id (`YYYYMMDD-N`) |
| `hk improve close <id> --result "<what changed>" [--dropped]` | closes it as done, or as dropped with the reason |
| `hk improve list [--open] [--days N] [--json]` | open items first, then those closed in the last N days (default 7), and `this week: n done, m dropped, k open` |

The ledger is one append-only file, `<hq folder>/improvements.jsonl`. The HQ template tells HQ to record what cost
too much, failed or repeated, to carry out what is within its delegation, and to report `hk improve list` weekly. It
also tells HQ never to make something cheaper by weakening a guard, a gate or a review.

With `features.context = true` (the default) the hq workspace also gets a **Context** tab, started
the first time you open it in each session: `hk context --watch`, one row per agent of the session
with its context size, whether its prompt cache is warm or cold, minutes until it expires, and the
estimated cost of a prompt right now. A cold cache re-sends the whole context at the cache-write
price, so asking a large, cold agent costs many times a warm one. The numbers come from **context
records** in `[context] state_dir` (default
`~/.local/state/herdr-kit/context`), one `<session id>.json` per conversation, joined to Herdr agents by their
Claude session id. The format is a public interface, [docs/context-records.md](../context-records.md): any
program that writes it works. One writer is context-steward-plugin, a Claude Code plugin (install it from the
marketplace that publishes it, set `state_dir` to the folder it writes to, and restart the agents); each agent
gets a record after its next turn. Until then agents show `no record`, the tab says why, and `hk doctor` names it
(a warning when compact is on, otherwise an optional component). Without records herdr-kit still works: the
compact daemon sizes agents from their transcripts. The HQ template tells HQ to
run `hk context --json` before asking many agents, to answer from the state and handoff files of
cold agents with a large context, and to prompt them only after you confirm.

### Fleet rules for main sessions

A main session's context is re-read on every turn, so whatever it reads or writes itself brings its next compact
closer. [templates/fleet-rules.md](../../templates/fleet-rules.md) is a short set of rules that keeps main sessions on
deciding and delegating: subagents write code and tests and run large searches, code review is done by a fresh
subagent through a review skill (never by the author of the change, main session or subagent), and a model is
picked only when the skill or agent definition names none. Messages wake another agent only for what it must
act on now; status, progress, copies and acknowledgements go through `hk inbox send` (the same contract is in the
HQ template). Copy it to `~/.config/herdr-kit/fleet-rules.md`,
tailor it, and import it in the `CLAUDE.md` of each Claude profile (`$CLAUDE_CONFIG_DIR/CLAUDE.md`, by default
`~/.claude/CLAUDE.md`) with a line `@~/.config/herdr-kit/fleet-rules.md`. herdr-kit does not install or change it.

### Rules in force (`[[rules.repo]]`)

A Claude session reads `CLAUDE.md` and `.claude/` from the directory it starts in. A main checkout left on an old
branch, or days behind `origin/main`, gives every session started there old rules and old guards, and nothing
says so. For each repository named in `[[rules.repo]]`, herdr-kit keeps a **rules tree**: a read-only copy of the
repository's agent files and guards as they are on `origin/<default>`, and starts the repository's agents from it.

```toml
[rules]
refresh_minutes = 15            # how often the daemon fetches each repository (at least 5)

[[rules.repo]]
path = "~/src/app"              # the main checkout; its linked worktrees count as the same repository
# name = "app"                  # default: the directory name; skills show as app:<skill>
# text_from = "accepted"        # agent files from a PR once a reviewer accepts its exact sha (default "merged")
# accepted = "command:/absolute/path/to/herdr-kit rules verdict"   # the daemon's PATH may not have herdr-kit
# reviewers = ["hq"]            # herdr agent names whose verdicts count
# guard_restarts = false        # the daemon neither restarts nor tells this repository's sessions; you move them
                                # one by one with `hk restart` (default true; hk doctor still lists them)
# agent_paths = ["CLAUDE.md", "AGENTS.md", "**/CLAUDE.md", ".claude/rules/**"]
# guard_paths = ["scripts/guards/**"]  # added to the defaults: .claude/settings*.json, hooks, agents, skills,
#                                      # commands, .claude/*.json, .mcp.json
```

- **The tree.** Built from git objects only (`ls-tree`, `cat-file`): no checkout, no filters, no git hooks;
  symlinks and submodules are left out. Each build is a generation under
  `~/.local/state/herdr-kit/rules/<name>/`, `current` points at the one in force, files are read-only and their
  digests are kept outside the tree. A generation older than 24 hours that no session uses is archived.
- **Refresh.** The daemon fetches `origin/<default>` (only the remote-tracking branch moves; the checkout is never
  touched) and builds a new generation when the base, the accepted PRs or the tree's digests changed; it also
  refreshes before `hk start` and before it compacts or clears an agent of that repository. A failure keeps the
  current generation and shows in `hk rules status` and `hk doctor`.
- **Start.** Agents of the repository start in their checkout as before, with `--setting-sources user,local`,
  `--settings` (the tree's `settings.json` with hooks on and `$CLAUDE_PROJECT_DIR` hooks pointing at the tree),
  `--add-dir` on the tree (its `CLAUDE.md` follows `current` at `/compact` and `/clear`) and `--plugin-dir` with
  copies of the tree's skills, agents, commands and `.mcp.json`. Before the start, the Claude profile the session
  starts in records the two answers Claude Code would otherwise stop at: that the checkout may import files outside
  itself, and that the rules folder is trusted (Claude Code asks about an added directory at every start into a
  profile that does not trust it, and its default answer exits). The `--settings` file leaves out every
  marketplace the profile already declares or has registered, because it would win over the profile's entry and a
  tree that declares one without a `ref` would move a pinned marketplace to its default branch; one the profile does
  not have stays, and once the profile has it, a later change of the tree's declaration no longer reaches that profile.
  Profiles for which different marketplaces are left out get launch files of their own. A skill is still called by its name; the UI lists
  it as `<name>:<skill>`. `hk restart` and `hk handoff` take the current generation. Each generation's launch files
  are read-only and checked against the generation at every start; a changed file is written again. A hook that
  names a file the tree does not hold (a script outside `guard_paths`) would not run: `hk doctor` warns.
- **Guards** (settings, hooks, agents, skills, commands, plugin configs) come only from merged code and are read
  once, at start. When a generation with different guards is in force (a merge that changes no rules file keeps
  the generation in force), the daemon restarts an idle session of that repository
  (`hk restart`, with its own refusals: holds, recent activity, background work; one per tick, not again within
  30 minutes) and tells a busy one once through `hk inbox`. If a restart ran and its session is not on the new
  guards after it, no further session is restarted for that generation, and HQ and the desktop are told. A restart
  that `hk restart` refuses (a hold, too little idle time, a precheck such as a deploy in progress) or the agent
  declines (DEFER) stops nothing; that session is tried again after 30 minutes. Nothing
  of this runs while compact is halted (`hk compact halt`, `enabled = false`) or in `hk compact once --dry-run`.
  With `guard_restarts = false` on a repository, none of this restarts or tells its sessions. Use it to bring a
  repository onto the tree one agent at a time. A new start still takes the flags, including `hk handoff`.
- **Accepted text.** With `text_from = "accepted"`, the agent files of an open PR enter the tree as soon as the
  acceptance command exits 0 for its head sha. `herdr-kit rules record <checkout> <pr> <sha> no-veto|veto`, run
  by a reviewer in its own session, writes a verdict; `herdr-kit rules verdict` is the acceptance command that
  reads them; it counts only the no-vetoes of agents in `reviewers`. `record` writes a verdict only for an agent
  in `reviewers`, identified by its pane's process being
  an ancestor of the call, and never for an author of the PR (its `Agent-Session` trailers; a PR without any is never
  accepted). A veto stays until a later no-veto on a sha that descends from the vetoed one; the vetoed sha and its
  ancestors never come back. A PR enters whole or
  not at all: it is skipped when it also changes a guard, when a file it changes has moved on `origin/<default>`
  since its merge base, or when an earlier accepted PR already changes that file; `hk rules status` names the
  reason.

Hooks, added to a Claude profile's `settings.json` (herdr-kit does not install them):

| Event | Command | What it does |
| --- | --- | --- |
| `SessionStart` | `herdr-kit rules check` | tells the session which of the checkout's agent files differ from the rules in force (with the path of the current copy and a short diff), a `settings.local.json` that turns hooks or permissions off, and, in a repository not listed, a main checkout behind `origin/<default>` or on another branch |
| `InstructionsLoaded` | `herdr-kit rules log` | logs which instruction files each session loaded (`hk rules status` counts sessions on old rules) |
| `PreToolUse` on `Edit\|Write\|NotebookEdit` | `herdr-kit rules guard` | refuses an edit inside a rules tree |

`hk rules status [--json]` shows each repository's base, accepted and skipped PRs, the last refresh error and the
sessions on an older generation;
`hk rules refresh [name]` refreshes now (an agent sees the repositories of its own pool and of the pools
`[[pool]] sees` lists, and refreshes those of its own pool only).

**Security.** The rules tree narrows what a stale checkout can do; it is not a sandbox.

- Guards never come from an unmerged PR: a verdict is a file any process of the user can write, so it may admit
  text, never permissions or code. `guards_from = "accepted"` is refused until an acceptance signal exists that no
  agent session can give (a check run or a commit status).
- Every new accepted PR is reported to HQ and on the desktop before it takes effect. That is a notification, not
  an approval step: the flip does not wait for an answer.
- The `PreToolUse` guard stops the edit tools only. Bash can still write into the tree; the digests are checked
  on every refresh (every `refresh_minutes`, and before a start, compact or clear) and a changed tree is rebuilt,
  so a write is undone and logged, not prevented.
- The ledger's identity check (the reviewer's pane process) runs as the user, like everything else on the
  machine: it keeps honest agents apart, it does not stop a process that fakes `herdr`'s answers. That is why it
  admits text only.
- Guard paths match in any letter case (a case-insensitive disk folds `.claude/Agents` onto `.claude/agents`),
  win over a text pattern, and `guard_paths` only adds to the defaults. A base with two tree paths that differ only
  in case is not built.
- Only Markdown (`.md`) enters from an accepted PR, and never a file whose name appears anywhere in the merged
  `.claude/settings*.json` (a hook may read it or run it, however its command is written); an unreadable settings
  file lets no PR file in. A script next to a hook script, a `.py` a hook imports, or a file a hook reads therefore
  comes only from merged code.
- `record` runs `ps` and `git` from the system's directories and `herdr` and `gh` from the user's install
  directories (found from the password database's home, not `$HOME`), never from `PATH`; a second copy of `herdr`
  or `gh` there is refused. They run with a fixed environment (`HOME`, `PATH=/usr/bin:/bin`, locale, user name,
  `HERDR_SESSION`), not the caller's: a changed `HOME` or `XDG_*` cannot point them at another herdr server.
- The tree's `.mcp.json` reaches sessions as part of a plugin, so its servers start without Claude Code's
  per-project approval prompt: an MCP server is a guard path and comes only from merged code.

Rollback: remove the `[[rules.repo]]` entry and `hk restart` the repository's agents; they start from their
checkout again. Before going back to a release without `hk rules`, remove the three hooks first: an older
`herdr-kit rules guard` exits 2, which blocks every edit.

