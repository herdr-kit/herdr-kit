<!--
SPDX-FileCopyrightText: 2026 Bogumił Wrona
SPDX-License-Identifier: MIT
-->

# Reference: Agent definition catalog

Part of the herdr-kit reference ([index](README.md)).

<!-- manual:begin -->
## Agent definition catalog

`<config_dir>/agents.toml` (default `~/.config/herdr-kit/agents.toml`) lists Claude Code subagent definitions as
`[[agent]]` blocks (`name`, `description`, `prompt`, optional `tools`, `model`, `effort`, `skills`, `memory`,
`omit_claude_md`, rendered as `omitClaudeMd`, and `read_only`, `spawn_only`, `disallowed_tools`, `run_commands`, `git_roots`, `git_repos`, `review_scope`, below) and where they go as `[[target]]` blocks (`name`, `dir`, `agents`, optional `direct`). `prompt = "template:<name>"`
takes the body from `templates/agents/<name>.md` shipped with herdr-kit (a `reviewer` coordinator, the scoped
`review-lint`, `review-tests`, `review-logic`, `review-security` and `review-risk` kinds, and a `judge`); any other value is a file
under `<config_dir>/agents/`. `templates/agents.toml.example` is a starting point.

`hk agents generate` writes `.claude/agents/<name>.md` for each target. By default it stages them in
`<state_dir>/agents/<target>/.claude/agents`, so nothing lands in a project checkout; copy them from there (a symlink into `~/.local/state` would break in every other clone).
`dir` must be absolute or start with `~`. A target with `direct = true` is written in place (its `dir` must exist; refused inside a git work tree, a `.git` dir or a bare repository, or when git cannot say; the check runs on the real destination with symlinks followed, so a `.claude` symlinked into a checkout is refused, and without the caller's `GIT_*` variables), through a temp file and rename, and a file it would change is
first copied to `<file>.bak-<YYYYmmddTHHMMSS>` (`-1`, `-2` if that name exists, a symlink too: neither the temp file nor the backup is ever written through a link). A file there that `hk agents` did not generate (no generated marker on its second line) is refused unless you pass `hk agents generate --force`, which backs it up and replaces it. Names of Claude Code's built-in subagent types (`general-purpose`, `Explore`, `Plan`, `statusline-setup`, `claude-code-guide`) are refused. Any validation error writes nothing and exits 1.
`hk agents status [--json]` compares the files with the catalog (`in sync`, `not generated`, `missing in project`,
`differs`) and exits 1 when a `direct` target's file is not `in sync`; a staging target's rows are reported but do
not change the exit code, since you copy those files yourself. `hk doctor` warns about direct drift and prints one
info line for staging drift. With no `agents.toml`, both print `no agent catalog (<path>)` and exit 0. The spawn policy adds the
names of catalog agents that set a `model` to its `catalog` list, and of those that set an `effort` to the effort
check: a caller's `model` for such a type is logged as `strip`, an `effort` alone as `strip-effort`.

Claude Code picks a subagent's model from the `model` passed in the `Agent` call, then the definition's `model`,
then `CLAUDE_CODE_SUBAGENT_MODEL`; effort from the call, then the definition. So the catalog's `model` and
`effort` hold only when the caller passes neither. The spawn policy is the mechanism meant to make them hold (log
mode now, enforce later); today it only logs what it would strip, so nothing is enforced yet.

**Read-only and spawn limits.** A prompt that says "read-only" is not a limit, and in a fleet that runs in
`bypassPermissions` a subagent's `permissionMode` is ignored. So the catalog writes the limits into the definition:

- `read_only = true` adds `disallowedTools: "Edit, Write, NotebookEdit"` and a `PreToolUse` hook on `Bash` that
  runs `hk agents guard --read-only`. A `read_only` agent must set `tools`, and only from `Read`, `Grep`, `Glob`,
  `Bash` and `Agent`: without `tools` it would inherit every tool (Monitor, PowerShell, WebFetch, SendMessage, MCP
  tools), so a missing `tools` or any other entry is a load error naming the key. Listing `Agent` without
  `spawn_only` is a load error too: an unrestricted Agent tool escapes read-only.
- `spawn_only = ["a", "b"]` (catalog agent names; the agent must list `Agent` in `tools`) adds a `PreToolUse` hook
  on `Agent|Task` that runs `hk agents guard --spawn-only a,b`. Claude Code ignores an `Agent(a, b)` type list in a
  subagent's `tools`, so the hook is what limits it. A call without `subagent_type` (general-purpose) is refused.
  When the agent is `read_only`, every agent it names must be `read_only` too (a load error otherwise).
- `disallowed_tools = [...]` is written into `disallowedTools` as given (merged with the `read_only` ones). A
  specifier such as `Bash(git push *)` there removes the whole tool, so command-level limits belong to the guard.
- `run_commands = ["python3 -m pytest -q", "ruff check", ...]` (only with `read_only = true`) adds
  `--run-command <prefix>` to the Bash hook; see below.
- `git_roots = ["/private/tmp/claude-501/..."]` and `git_repos = ["~/projects/app"]` (together, only with
  `read_only = true`) add `--git-root` and `--git-repo` to the Bash hook: the agent may run `git -C <dir>` on one
  of the repositories or on a linked work tree of one under one of the roots; see below. Name real paths: a path
  through a symlink is refused. With `run_commands` too, the hook also gets `--run-wrapper <herdr-kit>`: the agent
  may run `<herdr-kit> agents run <dir> <project command>`, which runs one of the `run_commands` in such a
  directory (a subagent starts in its caller's directory, and `cd` is refused). The definition's `## Tooling here`
  section says so. That runs the scripts, tests and hooks of the work tree, so `git_repos` and `git_roots` are the
  trust boundary, not the guard: list only repositories under your own control, and keep repositories with
  submodules out of `git_repos` (a submodule reads its own config). A release path with characters the
  guard does not accept (a space) gets no wrapper, and `hk agents generate` says so.
- `fetch_urls = ["https://api.example.com/healthz"]` (only with `read_only = true`) adds `--fetch-url <url>` to the
  Bash hook: `curl` may make one request (GET, or HEAD with `-I`) to exactly one of those URLs, with the options
  `-s -S -f -I -i`, `-m` and `-q` as the first argument (it skips ~/.curlrc) only. The definition's
  `## Tooling here` section lists them.
- `gh_wrapper = true` (only with `read_only = true`, and the catalog needs a `[gh_tokens]` table) adds
  `--gh-wrapper <herdr-kit>` to the Bash hook: the agent may run `<herdr-kit> agents gh <gh arguments>`, which
  passes the same `gh` rules as a plain `gh` call (4 below) and then runs gh with the read-only token that
  `[gh_tokens]` names for the repository's owner. See "gh with herdr-kit's token" below.
- `review_scope = true` (only with `read_only = true`) adds `--review-scope <herdr-kit>` to the Bash hook: the agent
  may run exactly `<herdr-kit> review scope <absolute project path> [--pr N] <files>`, alone, with that one
  executable path (the release's `bin/herdr-kit`, the same the hook runs). A template body writes the path as
  `{{herdr_kit_bin}}`; `hk agents generate` fills it in. See "Review scope" below.

`hk agents guard` reads one hook event on stdin and exits 0 (allow) or 2 (refuse, one stderr line naming the rule
and asking the agent to report the command as "not run (guard)"). `--read-only` is an **allowlist**; a command
passes only when all of this holds:

1. It has none of: backslash, backtick, `$`, `{`, `}`, `;`, `&`, `<`, `>`, newline, `!`, `#`, `*`, `?`, `[`.
   The exceptions are the tokens `2>&1`, `>/dev/null` and `2>/dev/null`, and `*`, `?`, `[` inside single quotes
   (a literal pattern such as `find lib -name '*.py'` or `jq '.[0]'`). It is at most 4096 bytes and 256 words.
2. It is one pipeline, `read | filter | ...`: no `&&`, `||`, subshells or leading `X=y` assignments, and every
   command word is a bare name (no `/`).
3. The first command is one of `git status|diff|log|show|rev-parse|merge-base|ls-files|blame|shortlog|describe|
   cat-file|ls-tree|diff-tree|name-rev|rev-list` (no option before the subcommand, so no `git -C`), `gh pr
   view|diff|checks|list`, `gh run view|list`, `gh issue view|list`, `gh repo view`, or `ls`, `cat`, `head`,
   `tail`, `wc`, `grep`, `rg`, `find`, `stat`, `file`, `pwd`, `diff`, `tree`, `du`, `jq`, `sort`, `uniq`, `cut`,
   `tr`, `shasum`, `sha256sum` (and `curl` to a `fetch_urls` URL). Each later command is one of the filters `head`,
   `tail`, `grep`, `rg`, `wc`, `sort`, `uniq`, `cut`, `tr`, `jq`, `cat`, `shasum`, `sha256sum`. Every option must be on that command's exact list (no abbreviations), and a git long option takes
   its value only attached (`--pretty=oneline`, `--since=2.weeks`; `--pretty` alone is a flag) and `-L <range>`
   is allowed only for `git log`, `show` and `blame`: no `git --output`, `-O`,
   `--ext-diff`, `--textconv`, `-c`; no `find -exec`/`-delete`; no `sort -o`; no `rg --pre`; `gh api` and
   `gh auth` are refused outright; a jq program (jq's own, gh's `-q`/`--jq`) with the word `env` is refused, as it
   prints the whole environment. `--` is allowed only for git (paths after it); every other command is refused
   it, because `find` still evaluates an expression after `--`.
4. gh reaches only github.com: `-R`/`--repo` is `OWNER/REPO` (no `HOST/` form), and a positional argument is a
   number, a branch-like word (letters, digits, `_ . / -`, no `:`, not starting with `-` or `/`, no dot in a first
   segment that could be a host) or a URL starting with `https://github.com/`; `gh repo view` takes `OWNER/REPO`
   or that URL. Any other host would get a TLS connection whose name and path carry data out.

**gh with herdr-kit's token.** A subagent keeps the environment its session started with. A project that mints a
short-lived GitHub token per command refreshes it in its own shell, so the subagent's `gh` answers
`HTTP 401: Bad credentials` after about an hour. `hk agents gh` does not use that token. The catalog maps each
GitHub owner to a keychain item that holds a read-only token (fine-grained, Contents, Pull requests, Actions and
Issues read):

```toml
[gh_tokens]
example-org = "keychain:herdr-kit-gh-example-org"
```

`hk agents gh <gh arguments>` (macOS only) checks the arguments against the read-only `gh` rules, takes the owner
from `-R`/`--repo OWNER/REPO` or a positional `https://github.com/OWNER/...` argument (one owner per call, compared
without case; a call without one is refused, and values of other options never name an owner), reads the item with
`security find-generic-password -s <service> -w`, and runs `gh` from the first of `/opt/homebrew/bin`,
`/usr/local/bin`, `/usr/bin`, `/bin` (never the caller's PATH). gh's environment is built, not inherited: `GH_TOKEN`
set to that token, `GH_HOST=github.com`, `PATH` as above, `HOME`, the system's per-user `TMPDIR`, `LANG`,
`LC_ALL`, `LC_CTYPE`, `TERM`, `USER` and `LOGNAME`; no proxy, CA, git, XDG or other `GH_*` variable of the caller
reaches it. Each call gets a fresh 0700 `GH_CONFIG_DIR` as its working directory (a later call removes those older
than an hour), with `GIT_CEILING_DIRECTORIES` so gh finds no git repository above it, so no planted gh config
applies. `hk agents gh` reads only the `[gh_tokens]` table, from `~/.config/herdr-kit/agents.toml` under the
account's home directory (the user database), not from `HOME` or `XDG_*`; a catalog elsewhere with a `gh_wrapper`
agent is a load error. The token is never printed.

Two things stay with the operator. The token's scopes are what make the call read-only on GitHub's side: create it
fine-grained with read permissions only and check that a write answers 403. And `/opt/homebrew/bin` belongs to the
user, so code running as the user could replace `gh` there; such code can read the keychain item directly anyway.
The launcher `bin/herdr-kit` still takes `HERDR_KIT_PYTHON`, `PYTHONPATH` and its interpreter cache from the
caller's environment, as it does for the guard hook itself.

With `--git-root <dir>` and `--git-repo <dir>` (from `git_roots` and `git_repos`) the first command may be
`git -C <d> <subcommand> ...` when `<d>` is an absolute path of `[A-Za-z0-9_./-]` with no symlink on the way, and
either is one of the repositories itself (its `.git` a directory, not a symlink) or lies under a root and is a
linked work tree of one of the repositories: its `.git` is a plain file (not a symlink) `gitdir:
<repo>/.git/worktrees/<name>`, and that entry's own `gitdir` names `<d>/.git` back (a copied `.git` file is
refused; the file is read whole, as git reads it, and a second line or whitespace at its edges is refused). A
submodule reads its own config: keep repositories with submodules out of `git_repos`. After deleting a work tree
folder by hand run `git worktree prune`, or a folder made at the same path claims its entry, and a gitlink in that
entry's index then runs the config of a submodule planted in the folder; register
work trees by a path no one else can repoint (no symlink another user controls). A subagent runs in its session's directory and `cd` is refused, so this is how a
review kind reads a detached work tree at the change's head. Git then reads only the trusted repository's config;
any other `-C` (another repository, one planted on disk with `core.fsmonitor`, a symlinked `.git`) is refused. Git
runs hooks on reads too (`post-index-change` when `git status` refreshes the index), so `git -C` is also refused
when `core.hooksPath` (as `git config` reads it there, every scope) lies outside the repository's `.git`: a
`.githooks` folder in the work tree holds whatever the checked-out branch holds. The subcommands that never touch the
index (`log`, `show`, `rev-parse`, `rev-list`, `cat-file`, `ls-tree`, `merge-base`, `describe`, `name-rev`,
`diff-tree`) still pass there. The rest of the command follows
rule 3.

`command gh ...` and `command git ...` take the same checks as `gh` and `git` (`gh` can be a shell function, such
as a 1Password plugin, that a subagent cannot answer); `command` before anything else, or with an option
(`-v`, `-p`, `--`), is refused, and so are `builtin`, `exec` and `env`.

With `--run-command <prefix>` (from `run_commands`) a pipeline whose first command starts with the prefix word for
word also passes when every word after the prefix is a path or a test selector: no word starting with `-`, none
with `=`, each made of letters, digits and `_ . / : [ ] -` (`tests/test_x.py::test_y[a]`), besides the redirections
of rule 1. An option you want goes into the prefix (`"python3 -m pytest -q"`, `"uv run pytest -q"`), so
`ruff check --fix`, `pytest -p mod`, `go test -exec ...`, `npm test -- --updateSnapshot` and `make test SHELL=...`
stay refused. For `make` only the exact listed target runs: no word may follow a prefix that starts with `make`. The
filters after it follow rule 3. `--spawn-only` also refuses an `isolation` key and any tool_input key other than
`subagent_type`, `prompt`, `description`, `model`, `effort` and `run_in_background` (so no `name` or `team_name`),
and treats a `Task` call like an `Agent` call.

The hook runs `~/.local/share/herdr-kit/releases/current/bin/herdr-kit` when a release is installed (also when `hk`
itself runs from a checkout, so both render the same hooks), else the checkout's `bin/herdr-kit`, which starts Python with `-P` (its version probes with `-I`), so nothing is imported
from the current directory: a `shlex.py` or `herdr_kit/` in the reviewed checkout cannot replace the guard. It ends
in `|| exit 2`: a launcher that cannot run (no Python 3.11, a removed release)
exits 1 or 127, which Claude Code would not treat as a block, so any non-zero exit becomes 2. `hk doctor` fails when
a definition names a guard that is missing or not executable, when a definition's hook command differs byte for byte
from what the catalog renders (doctor never runs text read from a file, which anyone who can write the project could
change; regenerate with `hk agents generate`), and when the catalog's own guard, run as an argv without a shell, does
not exit 2 on a known-bad call (`git push`, a spawn of a type no catalog agent has). A guarded definition's
frontmatter must be byte for byte what generate writes (the body below it may change): the same command with
`async`, a `timeout`, another `type`, an `if` filter or a second spelling of the `hooks` key counts as differing. With
none of this it prints one ok line.

Limits. Hooks of a project's `.claude/agents/` run only after the folder's workspace trust is accepted, and not in
`-p` sessions. An allowed project command (`run_commands`) executes project code (tests, build scripts) and the
guard cannot see what that code does: `run_commands` is trust in the project's own tests, not a sandbox; leave it
out to keep an agent on the strict allowlist. The guard covers Bash only, which is why a `read_only` agent's `tools`
is a fixed allowlist. git reads the config of the repository in the agent's working directory: the operator trusts
it (it is the checkout under review, whose `.git/config` a PR cannot write), and a reviewed checkout must not be
opened from inside a nested repository. The only known local writes of the strict tier are gh's cache
(`gh run view --log`) and the index that `git status` may refresh.


