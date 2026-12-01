<!--
SPDX-FileCopyrightText: 2026 Bogumił Wrona
SPDX-License-Identifier: MIT
-->

# Reference: Review scope, judge, startup audit and quality signals

Part of the herdr-kit reference ([index](README.md)).

<!-- manual:begin -->
## Review scope

A project with an agentic review in its pull-request gate does not need the same files reviewed again by the
expensive review kinds before the push. The project declares its gate in `.claude/review-gate.json`:

```json
{"schema": 1, "workflow": ".github/workflows/pr-agentic-review.yml", "repo": "owner/name",
 "fails_closed": false, "review_check": "agentic-review", "scope": {"globs_file": "ci/agent-review-scope.json"}}
```

- `workflow` (a path in `repo`; `repo` defaults to the project's own and may name another repository that runs the
  gate), `fails_closed` and `scope` are required. `scope` is `"all"` or `{"globs_file": <path>}`, a file
  `{"schema": 1, "globs": [...]}` where `*` matches within one path segment and `**` any number of whole
  segments. A glob with any other syntax makes the file unreadable for this purpose.
- `fails_closed: true` says the pull request cannot merge without the gate's review. With `false` (the review can
  be skipped: a size guard, a switch, a draft), `review_check` names the check that shows the review ran.
- Unknown keys are an error, so a typo cannot turn a gate off. A glob starting with `!` is refused too.
- `review scope` reads the declaration and the scope file from the default branch (`origin/HEAD`), never from the
  checkout under review, so a pull request cannot decide its own review scope; a change that edits either file is
  `not evaluated` (every file `out:`), and so does a change to the gate's own workflow when it lives in the project.
  Without `origin/HEAD` nothing is evaluated. `origin/HEAD` is a local ref: it is as fresh as the last
  `git fetch`.
- Before the PR exists (no `--pr`) every file is `out:` (`scope: not evaluated — no PR yet`): the gate has
  reviewed nothing yet, so a pre-PR review runs its kinds on every file.

`herdr-kit review scope <project> [--pr N] <files>` prints `gate: <repo>/<workflow> fails_closed=<bool>` (or
`gate: none`), then `scope: not evaluated — <why>` when it could not decide, then one `in: <path>` or
`out: <path>` per file. No declaration, a bad declaration or a bad scope file puts every file `out:`: a mistake
costs a review, never skips one. With `--pr N` and a gate that can skip its review, it runs
`gh pr checks N --json name,state` in the project; unless `review_check` is `SUCCESS` (missing, skipped, pending,
failed, or `gh` failing), every file is `out:`. Without `--pr` every file is `out:` for any gate.

The `reviewer` template runs it before choosing kinds: `in:` files get only `review-lint` (the project's scripts),
the kinds are chosen for the `out:` files. Every shipped review agent sets `omit_claude_md = true`: it starts
without the CLAUDE.md files and works from the brief its caller writes, like an outside auditor. `hk doctor` warns
about a project in the catalog's `git_repos` with a bad declaration, a declared local workflow that does not exist,
or a workflow running `anthropics/claude-code-action` on pull requests without a declaration.

## Judge

`judge` (`templates/agents/judge.md`, Opus at high effort in the example catalog, `read_only`, `omit_claude_md`) is
the subagent a coordinator calls before a production act, so the coordinator itself can run on a cheaper model and
keep only the routing. The default cases are a CONCUR or PV before a production act, a production slot grant and a
veto; a project adds its own in the coordinator's instructions, so the coordinator never decides on its own what
is important enough. The caller passes the case, the sha or PR and pointers to the sources (CI runs, the queue or
train state, the ledger, the project rule files). The judge reads every source itself and does not rely on the
caller's summary. It answers with a first line `VERDICT: GO`, `NO-GO` or `NEED-MORE`, then reasons that each quote
their evidence, conditions, and the sources it could not read. A source it could not read, a head that is not the
named sha, or a missing rule file caps the verdict at NEED-MORE.

The catalog sets its model (Opus), but a `model` the caller passes still overrides it in Claude Code. For an
agent in `enforce_agents` the spawn policy refuses such a spawn and asks for it again without the parameter; in
`log` mode it only logs it, so the coordinator's instructions must say to pass no `model` and no `effort` when
they spawn the judge. Its Bash runs under the read-only guard: `gh pr view`, `gh run view`, `gh pr checks`, `git`
reads and `cat` pass; add a project's read-only state command (a queue status, for example) to its `run_commands`.

## Startup audit

`hk audit startup [--days N] [--json]` shows, for each configured project, what a Claude Code session loads before
the first prompt, heaviest first call at the top (read-only, nothing is written):

```
alpha  first call median 64k (n=31)  CLAUDE.md 512 lines / 48.0 KB (3 files, 1 outside)
       rules unscoped 4  MEMORY 25.1 KB truncated  MCP 2
    sources ~tokens: CLAUDE.md 12k  rules 1k  MEMORY 6k  skills 18k (150)  agents 3k (20)  commands 1k (9)  rest 23k
    largest plugins: superpowers 4k, delivery-agents-plugin 3k, shared-memory-plugin 2k
    missed: CLAUDE.md 512 lines, target under 200
```

- `first call`: median (and count) of input + cache read + cache write tokens of the first model call of each main
  transcript modified in the window (default 7 days). Subagent transcripts are not counted. A transcript folder
  belongs to a project when it is named after the project path (every character other than a letter or digit as
  `-`); other folders are ignored.
- `CLAUDE.md`: `CLAUDE.md`, `CLAUDE.local.md` and `.claude/CLAUDE.md` of the project, `CLAUDE.md` and
  `CLAUDE.local.md` of every ancestor directory, and their `@path` imports (up to depth 5, each file once);
  `outside` counts files outside the project. The user-level `CLAUDE.md` of a profile is not counted: it is per
  profile, not per project.
- `rules unscoped`: files under `.claude/rules/` without a `paths:` key, which load every session.
- `MEMORY`: the project's `MEMORY.md` (the largest across profiles, as a session loads one); only the first 200
  lines / 25 KB load, so more is `truncated`. `MCP`: servers in the project's `.mcp.json` (`unreadable` on bad JSON).

- `sources ~tokens`: an estimate of how the first call splits, in tokens as bytes / 4 (not exact counts): CLAUDE.md,
  unscoped rules, MEMORY (capped at 25 KB), and the `name` + `description` frontmatter of skills, agents and
  commands (the count in brackets), from the enabled plugins, the profile's own folders and the project's `.claude`.
  `rest` is the median first call minus those estimates (never below 0): system prompt, tool definitions and the
  rest. `largest plugins` lists the top three by description bytes; `user` and `project` there are the user's and
  the project's own skills, agents and commands folders. MEMORY counts what loads (the first 200 lines, at most
  25 KB). Skills with `disable-model-invocation: true` are not counted. A command without a `description`, which
  Claude Code describes by its first body line, is counted as 0 (an estimate). `skills unknown` means the
  profile's install list is missing or unreadable; `(N not installed)` counts enabled plugins that are not installed.
- Enabled plugins are the profile's `settings.json` `enabledPlugins`, overridden key by key by the project's
  `.claude/settings.json` and `.claude/settings.local.json`; each is located through the profile's
  `plugins/installed_plugins.json` (user scope, or project scope for this project or an ancestor; the newest
  entry), and one that is not installed counts 0. Only the `enabledPlugins` key of a settings file is read, and the
  user-level settings is not changed by the audit.

A project whose path does not exist shows `missing` and the others still report; in `--json` such a row has
only `project`, `path` and `missing` (no measurements).

## Quality signals

`hk quality report [--days N] [--weeks N] [--json]` compares the latest window (default 7 days) of each GitHub
repository with the earlier windows (default 3). It is per repository: projects sharing a repository report
together, in one row named after them (`a+b`). It reads merged pull requests and workflow runs with `gh`; a
repository whose `gh` call fails shows `no data: <reason>` and the others still report. Notes and `ACT` are shown
in every row, including a failed repository, a project with no GitHub repository (its own row) and a project
without agents (a row only when it has notes).

- `red first push`: the share of merged PRs whose first pushed commit had a failing run (`few` under 3 PRs).
- `no CI`: merged PRs with no `pull_request` or `push` run during the PR's lifetime.
- `follow-ups`: distinct later `fix` or `revert` PRs merged within 72 hours that touch a file of a PR of the
  window. Each fix counts once, however many PRs it follows (a fix after PRs in two windows counts once in each
  window). Paths touched by at least 30% of the PRs (when there are 10 or more), such as the changelog and the
  version file, do not link a fix to a PR.
- `vetoes`, `findings`, `logic errors`, `corrections`: counts of notes recorded with
  `hk quality note <project> <kind> [--pr N] [--text TEXT]`. Kinds: `veto` (a review stopped the PR), `finding`
  (a review found something that was fixed before merge), `logic-error` (a logic error reached main),
  `correction` (a change made after a merge to correct it). The note text is stored as given and never filtered:
  do not put secrets in it.

Flags: `ACT` for any logic error or correction; `worse:<signal>` when a signal is above the highest of the earlier
windows. The fix-forward rule: there are no reverts; the next iteration fixes forward. When `gh` returns as many
items as its limit (500 PRs, 1000 runs) the row is marked `partial (gh limit reached)` and only `ACT` is raised,
because the counts may be cut off.

A run is red only with the conclusion `failure`, `timed_out` or `startup_failure`; any other result, `cancelled`
included, counts as not red. Origins are read with `git remote get-url origin` and must be `https://github.com/...`,
`git@github.com:...` or `ssh://git@github.com/...`; SSH host aliases are not supported (the project is listed as
having no GitHub repository). A repository takes up to three `gh` calls of 60 seconds each in the worst case
(a hung `gh`); repositories run in parallel, six at a time.

