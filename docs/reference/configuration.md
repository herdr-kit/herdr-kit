<!--
SPDX-FileCopyrightText: 2026 Bogumił Wrona
SPDX-License-Identifier: MIT
-->

# Reference: Configuration, layers and project files

Part of the herdr-kit reference ([index](README.md)).

<!-- manual:begin -->
## Configuration

`~/.config/herdr-kit/config.toml` (override with `HERDR_KIT_CONFIG`). Every field is optional.

```toml
version = 1

[defaults]
agent = "claude"          # claude, codex, gemini, opencode, cursor, copilot, amp, … or "none" (plain terminals)
agent_args = []           # extra arguments for the agent, e.g. ["--dangerously-skip-permissions"]
                          # `hk restart` sets the `--x=V` ones anew (e.g. "--disallowedTools=Workflow")
# model = "sonnet"        # claude: opus, sonnet, haiku, fable or a full id (claude-…); passed as --model on start and restart
#                         # (a codex or gemini project's own `model` is the provider's name, passed as -m; see Providers)
# effort = "medium"       # claude only: low, medium, high, xhigh or max; passed as --effort
# models = { "Display name" = { model = "opus", effort = "high" } }   # per agent display name (also under [hq] and [projects.<name>])
#   a project's own model/effort covers all its panes (clones too). Removing the keys takes effect at the next fresh
#   start, not on `hk restart`: a resumed command keeps its old flags.
autostart = []            # projects whose agent starts when the session starts; ["*"] = all
tab_label = "Agents"      # name of the first tab in each workspace

[features]
hq = false                # coordinator workspace ("hq") whose agent delegates to project agents
notifications = true      # desktop notification when an agent in a session you are NOT attached to is blocked/done
ci_status = "auto"        # $ci sidebar token with the GitHub Actions result of the current branch (needs `gh`)
window_title = true       # terminal title "<session> (<claude account>): <workspace>"
keybindings = true        # managed shortcut block in ~/.config/herdr/config.toml
auto_update = true
context = true            # "Context" tab in the hq workspace (needs hq = true)
input_guard = true        # prompts wait while the input box holds unsent text or a dialog

[context]
# state_dir = "~/.local/state/herdr-kit/context"  # per-conversation records: <claude session id>.json
# large_tokens = 100000                            # cold cache + context at least this big = "cold+large"
# refresh_seconds = 15                             # refresh of the Context tab

[notifications]
on = ["blocked", "done"]
terminal = "auto"         # "ghostty": clicking a notification raises/opens the Ghostty window of that session

[update]
channel = "stable"        # "stable" = latest release tag, "main" = latest commit on main

[ui]
language = "en"           # language of the prompts sent to agents: "en" (default) or "pl"; see Languages

[hq]                      # only with features.hq = true
# path = "~/.local/state/herdr-kit/hq"   # HQ agent's working folder (default shown); edit its AGENTS.md / CLAUDE.md freely
# agent_name = "HQ"

# No [[session]] blocks = herdr-kit manages your default Herdr session.
[[session]]
name = "work"
alias = "hw"              # shell command that opens this session
env = { CLAUDE_CONFIG_DIR = "~/.claude-work" }   # environment of every pane in the session
projects = ["*"]          # which projects get a workspace here (default: all)
autostart = ["api"]       # overrides [defaults] autostart

[[project]]
name = "api"              # workspace name: lowercase letters, digits, - and _
path = "~/code/api"
agents = ["API"]          # agent name per pane of the Agents tab (default: the project name)
# agent = "codex"         # per-project agent override
# layout = "split-right"  # two agent panes side by side
# start_prompts = { "API" = "/api-start" }   # sent to that agent on its first start and after every resume
# sessions = ["work"]     # only these sessions get this workspace (default: every session that takes "*")
[[project.tabs]]          # extra tab; its command starts the first time you open the tab
label = "Dev"
lazy_command = "npm run dev"
ports = [3000]            # optional: TCP ports the command listens on (see below)
# exclusive = false       # also start it when the same tab runs in another session (default: true)
```

`[[defaults.tabs]]` adds the same extra tabs to every project.

A tab's command does not start when the same project's tab already runs a command in another
session. With `ports`, it also does not start while any of those ports is taken: the tab says which
process holds it (and its project, when it runs inside one). Free the port and open the tab again.
`hk doctor` warns when two projects declare the same port.

### Layers: a shared file, your file and a machine file

One file is enough. When you use herdr-kit on more than one machine, or want to share a few display
settings, the config can come from several files. Lowest to highest:

1. **built-in defaults** (in the code);
2. **include files** listed in your file: `include = ["team.toml", "shared/display.toml"]`. An include
   must be a file under your config folder (the folder of `config.toml`). Copy shared files there: a link
   that leads outside the folder (the file or a folder on the way) is refused, so a checkout that changes
   under you cannot feed the config. `~` works; `..` and environment variables do not. A missing file, a file listed twice and the
   user or machine file itself are errors that name the path. Included files are read from disk only;
3. **your file**, `~/.config/herdr-kit/config.toml`;
4. **the machine file**, `machine.toml` next to your file (override with `HERDR_KIT_MACHINE_CONFIG`).
   Optional and never synced;
5. **command-line flags** (`--dry-run`, `--session` and so on), for that one command.

`include` and the machine file need `version = 2` at the top of your file. In a version 1 file they are
ignored exactly as before, and `hk config show` and `hk doctor` warn about it. New files still start at
version 1 (`hk init`); move to version 2 when you need layers. herdr-kit never rewrites your file on
its own: `hk config migrate --dry-run` shows the change (only the `version` line) and whether the
effective config would change; `hk config migrate` makes it after a timestamped backup in
`~/.local/state/herdr-kit/backups/`, writing the file atomically. When the effective config
would change (because a machine file or include starts to apply), migrate lists the differences and
stops; `--accept-changes` goes ahead. Older herdr-kit refuses version 2 instead of silently ignoring
the layers.

**Merge rules**

- Tables merge key by key. A scalar or a list from a higher layer replaces the lower value
  (lists are not concatenated: `autostart`, `agents`, `notifications.on`, …).
- `[[session]]` and `[[project]]` merge by `name`: an item whose name already exists is merged key by
  key (its own lists, such as `agents` and `tabs`, are replaced as a whole); a new name is added. The
  order is the order of first appearance. A name repeated inside one file is still an error.
- Other arrays of tables (`[[defaults.tabs]]`, `[[compact.rule]]`, `[[plugin]]`) are replaced as a whole.
- In a version 2 file a key of the wrong shape (a list that mixes tables and values, a value where a
  table belongs) is a config error.

**What an include may set.** By default only keys that change what herdr-kit shows, never what runs:
`features.window_title`, `context.large_tokens`, `context.refresh_seconds` (and `version`). Everything
else, including sessions, projects, `[compact]`, `[restart]`, `[ui]`, agents and their arguments, autostart,
tab commands, start prompts, paths, update channel and add-ons, is a config error that names the key
and the file. A key added to herdr-kit later is refused in includes until it is classified. You can let a
particular include set more with `[[trust.source]]` in your own file (see
[What other files may set](trust-levels.md#what-other-files-may-set-trust-levels)).

**What the machine file may set** (anything else is an error): `version`, `machine.sessions` (the
sessions that live on this host; the others are left out here), `session.name` + `session.env`,
`project.name` + `project.path`, `hq.path`, `context.state_dir`. Sessions and projects in the machine
file must already exist in your file; the machine file only adjusts them. It has the same trust as your
file: it sits next to it and is never synced.

`hk config show --origin` prints every effective value with the layer and file it came from
(`default`, `include`, `user`, `machine`), like `git config --show-origin`.

**Two machines, one setup.** Keep `config.toml` (and copies of any include files) in your dotfiles, synced with
chezmoi or git; keep `machine.toml` out of the sync.

```toml
# ~/.config/herdr-kit/config.toml (synced)
version = 2
include = ["display.toml"]                 # optional: shared display settings, next to this file

[compact]
enabled = true

[[session]]
name = "work"
[[session]]
name = "personal"

[[project]]
name = "api"
path = "~/code/api"                        # machine.toml can move it per host
```

```toml
# ~/.config/herdr-kit/machine.toml on the laptop (not synced)
[machine]
sessions = ["work", "personal"]
[[session]]
name = "work"
env = { CLAUDE_CONFIG_DIR = "~/.claude-work" }
[[project]]
name = "api"
path = "~/code/api"
```

```toml
# ~/.config/herdr-kit/machine.toml on the desktop (not synced)
[machine]
sessions = ["work"]
[[project]]
name = "api"
path = "/srv/src/api"
```

**Rollout order.** Install a herdr-kit release with layers on every machine first (`hk update`; the
compact daemon too: `hk compact install --release <tag>`), then `hk config migrate`, then add `include`
or `machine.toml`. To roll back, restore the backup that `migrate` printed, then install the older
release; the older release refuses a version 2 file, so the daemon stops rather than acting on half
a config.

### Projects that bring their own config

A project can carry its own herdr-kit settings in its repository: `.herdr/config.toml` (committed, shared
with everyone who works on it) and `.herdr/config.local.toml` (yours; add it to `.gitignore`). herdr-kit
reads them for projects that are already in your config (by their `path`), and only with `version = 2` in
your file (see Layers). A repository is untrusted input, so these files get three kinds of keys. The
lists below are the defaults; `[[trust.source]]` in your own file can widen or narrow them per folder (see
[What other files may set](trust-levels.md#what-other-files-may-set-trust-levels)).

**Inert keys** are applied as soon as the file is there. They run nothing and send nothing to agents:

| Key | Notes |
| --- | --- |
| `[[tabs]]` with `label`, `ports`, `exclusive` | the project's extra tabs, as long as no tab has a `lazy_command` key (even an empty one). Untrusted, they only add new labels after yours; a tab with the label of one of yours, of a `[[defaults.tabs]]` tab or of the agents tab (`tab_label`) is left out and yours stays unchanged |
| `[requires]` | `claude_plugins = ["name@marketplace"]`, `herdr_kit = ">=0.9"`: reported by `hk doctor`, never installed |

**Active keys** are applied only after you run `hk trust <project>`, and only for the exact content you
trusted:

| Key | Why it needs trust |
| --- | --- |
| `[[tabs]]` with a `lazy_command` | a command run on this machine. Trusted tabs merge with yours by label: a tab with the label of one of yours updates it, a new label is added after yours |
| `start_prompts` | text sent to agents on every start |
| `agents`, `layout` | which agents run, under which names (rules and holds match names) |

**Everything else is ignored** by default, trusted or not, with a warning in `hk doctor`: `agent` and `agent_args`
(which agent binary runs and with which arguments stay yours, so a repository cannot swap the agent or add
a permissions flag such as `--dangerously-skip-permissions`), `[compact]` and
`[[compact.rule]]` (thresholds, rules, prompts, prechecks), `[restart]`, `[ui]`, `[[plugin]]` and `[plugins]`, the
project's own `name`, `path` and `sessions`, `env`, other `[[project]]` and `[[session]]` items,
`[defaults]`, `[features]`, `[hq]` and any key herdr-kit does not know.

**A repository cannot stop herdr-kit.** The project's files are ignored as a whole, with a warning that
names the file, when anything goes wrong reading them: the folder or a file cannot be read, a file is not
valid TOML or UTF-8, is not a regular file (a FIFO or device is never opened for reading), has an unknown `version`, is larger than 32 KiB, nests brackets deeper than 8 levels,
holds a number the parser refuses, or resolves outside the project folder (the file or the `.herdr` folder
is a link that leads out, or a link loop). A trusted file that conflicts with your own config (agents that
no longer include the target of one of your `start_prompts`, or an agent name another project or HQ
already uses) is skipped as a whole and your values stay; `hk trust --dry-run` shows the conflict. If the
project files ever made the config fail anyway, herdr-kit loads it without any of them and says so. None
of this is a config error for you or the compact daemon.

```toml
# ~/code/api/.herdr/config.toml (committed)
agents = ["API", "API-Review"]          # active
layout = "split-right"                  # active
start_prompts = { "API" = "/start" }    # active
[[tabs]]
label = "Dev"
lazy_command = "npm run dev"            # active: the whole tab list waits for trust
ports = [3000]
[requires]                              # report only
claude_plugins = ["lint-helper@tools"]
herdr_kit = ">=0.9"
```

**Trust.** `hk trust api` (or `hk trust <path>`, or `hk trust` inside the folder) prints every key it will
apply, with the full commands and prompts, then stores a sha256 of the bytes of both files in
`~/.local/state/herdr-kit/trust.json`. That is state, not config: it is never synced and never written into
the project. Any change of either file, a comment included, puts the project back to inert keys until you
review and trust it again. The store is written with mode 0600 and never through a link; a store that is a
link, not yours, or writable by group or others is ignored (nothing is trusted) with a warning.

Trust covers the two files, not what they point to: a `lazy_command` such as `./scripts/dev.sh` runs
whatever that script contains when the tab starts, and a `git pull` can change the script without
touching `.herdr/`. Trust a command that calls a script in the repository only as far as you trust the
repository's history. `hk trust --dry-run api` shows what
trust would apply without storing it, `hk trust --list` shows trusted folders and whether they changed,
`hk untrust api` withdraws it. A git worktree of a trusted checkout is trusted as long as its files hash
the same as the trusted ones; a worktree whose files differ needs its own `hk trust`. herdr-kit recognises a
worktree only when its `.git` file and git's back-pointer in the main checkout name each other and its git
folder is `<main>/.git/worktrees/<name>`.

**Precedence.** For that project's keys only, the project files sit between your file and the machine
file: built-in defaults < include files < your file < `.herdr/config.toml` < `.herdr/config.local.toml` <
`machine.toml` < flags. `hk config show --origin` names the file of every value, with the layers
`project` and `project-local` (because tabs merge by label, the whole tab list of such a project shows the
project file as its origin).

**`hk doctor`** lists each project with a `.herdr/` folder: trusted, trusted through its main checkout,
untrusted (with the keys waiting and the `hk trust` command), changed since trust, or ignored (with the
reason); each ignored key; and the extensions the project declares under `[requires]`. herdr-kit only
reports them. Installing a Claude Code plugin, or enabling it in a repository's `.claude/settings.json`,
stays your decision and is never done by herdr-kit.

