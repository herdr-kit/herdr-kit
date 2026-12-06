<!--
SPDX-FileCopyrightText: 2026 Bogumił Wrona
SPDX-License-Identifier: MIT
-->

# Reference: Providers

Part of the herdr-kit reference ([index](README.md)).

<!-- manual:begin -->
### Providers

Since 0.65.0. herdr-kit manages Claude Code agents deeply (context, cache, compact, resume, usage, model guard) and every
other kind of agent as a Herdr pane (status, prompts, start). 0.65.0 puts each provider's home, start arguments and model flags
behind an **adapter** (`lib/herdr_kit/providers/`), so the commands ask the adapter and no longer assume Claude. Claude's
adapter delegates to the code it always used; Codex and Gemini are new. **0.65.0 changes what herdr-kit shows and ranks by, and
what it passes on start; nothing acts on a provider's agents by itself** (no compact, no clear, no resume, no move: for Codex
each of them needs a measurement on a logged-in Codex (not available); 0.66.0 adds the `[compact] providers` key below). A Claude-only install prints and does what 0.64.0 did. A provider is **configured** when a profile's
resolved providers hold `codex` or `gemini` (a written `providers` list, or `CODEX_HOME` or `GEMINI_CLI_HOME` in its env or its
session's); the views, the marks and the ranking of placement below change only then. Three things reach **every** Codex or
Gemini agent, configured or not (a project with `agent = "codex"` on the default `~/.codex` is one):

1. `hk handoff`, and the plan `hk switch` reads, treat the agent as pinned: a `left` row that stops with its session, where
   0.64.0 refused the whole command. A manual `hk handoff` still refuses while a pinned agent works or is held, as `hk switch` does (background work
   is read for Claude agents only: a pinned agent has no transcript to read it from). An agent Herdr names no kind for (`?`) is still a refusal, as in 0.64.0.
2. The project's `model` (or a `models` entry) that is not a Claude model name is passed as `-m <model>` at start (the restart
   of a Codex agent is a dry run only, see `[compact] providers` below), where 0.64.0 made it a config error. A Claude name (`sonnet`, `opus`, `claude-...`) stays valid
   on every kind, as in 0.64.0, and is **not passed** (`hk doctor` warns `model_unmapped` once a provider is configured); any
   other kind has no model flag, and a name that is not a Claude one stays the 0.64.0 error there. `model` together with `-m` or
   `--model` in `agent_args` is a config error for a name that is passed.
3. One `hk doctor` text: the reason in the `[switch]` candidate-gap line reads `runs codex: pinned (stops with its session)`
   (0.64.0: `runs codex, and hk handoff moves Claude agents`). The `model_unmapped` warning (an `effort` that is not passed, a
   Claude model name on a Codex project) appears only once a provider is configured, so the default doctor output is 0.64.1's.

Nothing else changes for an install without a configured provider.

**Which providers a profile runs.** A profile's `env` may name the home of each provider it uses: `CLAUDE_CONFIG_DIR`,
`CODEX_HOME` and `GEMINI_CLI_HOME` (the folder that holds `.gemini`, not the `.gemini` folder itself). A session's `env` wins
over its profile's, and a provider with no variable uses its default (`~/.claude`, `~/.codex`, `~/.gemini`). `[[profile]]`
gets one optional key:

```toml
[[profile]]
name = "work"
env = { CLAUDE_CONFIG_DIR = "~/.claude-work", CODEX_HOME = "~/.codex-work" }
providers = ["claude", "codex"]    # optional: claude, codex, gemini
```

Without `providers` a profile is `claude` plus every provider whose home variable its env (or its session's) names, so a
Claude-only config written for 0.64.0 reads the same. A `CODEX_HOME` or `GEMINI_CLI_HOME` in an env makes the provider
configured without any `providers` key, by design. A config that already has Codex or Gemini agents changes in three places even
unconfigured: the handoff plan pins them, a `model` that is not a Claude name is passed as `-m`, and the doctor texts below. With it, the profile is exactly those providers: `providers = ["codex"]` is a Codex-only
account, and the implicit `~/.claude` is not counted for it in `hk usage`, placement, `hk switch` or `hk doctor`. **Without a
`providers` list every kind may run, as before; only a written list refuses**: `hk start` refuses an agent of a kind the list
leaves out and names the config line to add, `hk up` starts nothing for it (a log line says why), placement drops the profile, and
`hk doctor` warns `provider_missing_home`. A project's
provider is its `agent`. `docs/examples/codex-profile.toml` is a complete file with a Claude-and-Codex profile, a Codex-only one
and a Codex project with a `model`.

**Credentials never go in env.** A profile's or session's `env` reaches every pane as `--env KEY=VALUE` arguments of
`herdr agent start`, so a value is visible in the process list. Log in inside the provider's own home with its own login command
(a person runs it) or use a secret manager. `hk doctor` warns `profile_env_credential` for an env key whose name looks like a
credential (it contains `TOKEN`, `SECRET`, `PASSWORD`, `PASSWD`, `CREDENTIAL` or `APIKEY`, or ends in `_KEY`; the three home
variables are exempt) and names the key, never the value. No adapter reads, copies, moves or prints an auth file of a provider:
each opens only conversation folders under its home, through one guard that refuses any other path and any name that looks like
a credential, and `hk profile show`, the doctor and the views print paths and key names only.

**Capabilities and tiers.** An adapter declares what herdr-kit can do for its kind: `run` (Herdr starts it and reports status,
prompts, read, wait: every kind), `statefile` (a handoff can move it by a state file), `context`, `usage`, `model` (reads of the
conversation), `compact` and `resume`. A tier is computed from them, never stored: **tier 1** is `run`; **tier 2** adds
`statefile`; **tier 3** adds `context` and `resume`. A read without the move is still tier 1.

| Provider | Tier | What it gets |
|---|---|---|
| claude | 3 | everything it had; the model guard, compact, resume, usage and the move by `hk handoff` are Claude's |
| codex | 1 | `run`; `-m <model>` from the project's `model`; rows in the views; pinned; `hk restart --dry-run` once listed in `[compact] providers` |
| gemini | 1 | `run`; `-m <model>` from the project's `model`; rows in the views; pinned (tier 2, `-i` and the move, in 0.67.0) |

Any other kind (`opencode`, `cursor`, ...) is tier 1 with no adapter of its own. **Detection is by data, not by version**: a
capability is on when its adapter declares it, the CLI is found, and, for a read, the newest conversation file of the home parses
with the keys the adapter needs. A changed file format therefore degrades a provider to tier 1 with a `provider_format` row,
never to a crash or a wrong number; the CLI version is shown, not gated on. Codex and Gemini declare `run` only, so
there is nothing to detect yet. **Codex reads are not in this release: the format was not measured.** Its context, usage, live
model and history need a measured conversation format first, so `hk context` shows `n/a (codex)`, `hk usage` a row with no figure
and `hk models` a dash; `provider_format` arrives with the Codex reads, which each need a measurement on a logged-in Codex (not available).

**Model and effort per provider.** A Claude project's `model` and `effort` are checked as Claude names and become `--model` and
`--effort`, as always. A `model` on a Codex or Gemini project is now valid when it is not a Claude name (before, it was a config error): any non-empty name
without whitespace, and herdr-kit passes it as `-m <model>` at start (the restart of a Codex agent is a dry run only); `models`
entries per agent display name work the same. A Claude name (`sonnet`, `claude-...`) on any non-Claude project stays valid, as in 0.64.0, and is not passed. A kind with no
adapter (`opencode`, ...) has no model flag: a `model` on it that is not a Claude name stays the 0.64.0 error. Writing both `model` and `-m` (or `--model`) in a project's `agent_args` is a config error, as for Claude. **`[defaults]`
model and effort are Claude's**: their values are Claude names, so they are never passed to Codex or Gemini, and a project of
those kinds with no `model` of its own runs the provider's default model. An `effort` on a Codex or Gemini project is not passed
(Gemini has no such flag, and Codex's key is not confirmed in this release) and `hk doctor` warns `model_unmapped`. There is
still no model guard for them: a `/model` change inside the pane is not seen or undone.

**Pinned agents.** An agent whose adapter has no state-file move (every known non-Claude kind) is **pinned**; an agent whose
kind Herdr does not report (`?`) is not, and refuses the handoff as in 0.64.0. This is the one deliberate change of `hk handoff`: such an agent used to refuse the whole command; now it is a `left`
row (`pinned: codex has no state-file move`) that **stops with its session** while the Claude agents move, and `hk switch` reads
the same plan. A manual `hk handoff` refuses while a pinned agent works or is held (background work is read for Claude agents only), and
checks it again right before the source stops. `hk migrate` is unchanged: a pinned agent stays running there (a `pin` line). With a Codex or Gemini provider
configured, `hk status` and `hk map` mark such an agent `[pinned: tier 1]`, and `hk doctor` lists for each `[switch]` candidate
the agents it cannot take and why. They are warnings, never errors.

**Views, only with a non-Claude provider configured** (a profile whose resolved providers hold `codex` or `gemini`):
`hk usage` gains a `provider` column (and a `provider` key in `--json`) with one row per profile and provider, Claude rows
keeping their names and snapshot files; `hk context` and `hk models` list Codex and Gemini agents (the guard is Claude's, so
`hk models` never exits 1 for them); `hk status` and `hk map` carry the `[pinned: tier 1]` mark; and `hk profile show NAME` prints
one `provider` line per non-Claude provider of the profile: its home, the CLI's version (or `not found`), the tier, the
capabilities that are on and, for each one that is off, the reason. Without such a provider every one of these prints what it did
before, byte for byte. Everything goes through the pool wall like the rest of the views.

**Placement.** A project of agent kind P ranks only profiles that accept P (a profile with an explicit list that leaves P out is
no candidate, and a profile with no Claude is no candidate for a Claude project), by P's own figure where the provider reads
one; with none, as for Gemini and Codex in this release, the project starts where it did in 0.64.0. Once a provider reads a figure
the row says which provider's figure decided (`ranking (codex figure)`). The provider filter runs after the pool filter, so the wall
is unchanged, and pools may mix providers.

**What `hk doctor` adds** (warnings): `provider_missing_home` (an agent whose provider the session's profile leaves out of a
written list), `provider_cli_missing` (a provider a profile lists whose CLI is not on `PATH` and that no project runs; a project's own kind has its `agent:` row), `provider_shared_home` (two
profiles of different pools whose home of one provider, or its `config.toml`, `skills` or `memories`, are one real path; paths
only, no file is read), `provider_inert` (a provider `[compact] providers` lists, other than Claude, whose `compact`, `statefile` or `resume` is off, with the
reason its adapter gives, and first a row when its CLI is not on `PATH`; none when the key is absent or lists only Claude),
`profile_env_credential` and `model_unmapped` (above); `provider_format` arrives with the Codex reads.
The rows `profile_env_credential`, `provider_cli_missing` and `provider_shared_home` appear only with a non-Claude provider
configured.

**`[compact] providers` (since 0.66.0).** The one switch for every action on a non-Claude agent. `[compact]` gets one optional
key, and a `[[compact.rule]]` an optional filter of the same name:

```toml
[compact]
providers = ["claude", "codex"]    # default ["claude"]; claude, codex, gemini

[[compact.rule]]
agents = ["kb*"]
providers = ["codex"]              # the rule applies to agents of these kinds
```

Claude is always on, listed or not (`providers = []` does not switch it off). **A `[[compact.rule]]` without `providers` is for
Claude only**: rules never reached other kinds, and an absolute 1M-window threshold must not reach another window. A
capability is open for a kind only when the kind is **listed in `[compact] providers` and declared by its adapter**
(`providers.acts`). Codex and Gemini declare `run` only, so in this release the key has no effect on a Claude-only install and,
for a Codex or Gemini agent, nothing beyond three things:

1. `hk restart <name> --dry-run` prints the plan and the launch line, from the installed CLI's own help (`codex resume <sid>
   [-m <model>] [agent_args]`, or the start arguments with `--fresh`), and its last line says the run
   needs a measurement on a logged-in Codex (not available). A real `hk restart` of that agent refuses with the same reason and types nothing: no prompt, no
   key, no start, no hold. An agent whose kind is not listed is refused with the line to add. **With `codex` listed, a name shared
   by a Claude and a Codex agent in two sessions needs `--session`** (`N agents named 'x'; add --session`; 0.65.0 restarted the
   Claude one). With a non-Claude kind listed, every `hk restart` makes one `session list` call plus one `agent list` call per running
   session to find the agent, besides Claude's own lookup (a name that matches nothing asks once more, to say whether its kind is not listed); without the key it does so only when the name is not among the Claude agents (to say that
   its kind is not listed).
2. `hk doctor` warns `provider_inert:<kind>:<capability>` for each of `compact`, `statefile` and `resume` that a listed kind's
   adapter does not declare, with the adapter's reason (Codex: three rows; Gemini: one, `provider_inert:gemini:statefile`,
   planned for 0.67.0), and `provider_inert:<kind>:path` first when its CLI is not on `PATH`. Never an error.
3. `hk switch` decides per provider: the candidates of a kind are the sessions whose profile accepts it, in the same pool
   first, then the same provider; a kind that cannot be probed is never probed, and a candidate with no figure is dropped
   (`no figure from codex`) rather than ranked on a guess. These are decision functions: the daemon runs no switch pass per
   provider, so a provider's limit triggers nothing yet.

Groundwork for the next provider, with no consumer yet: generic handoff and restart texts for a provider without Claude's skills
(`handoff.notice_generic`, `handoff.resume_generic`, `restart.prepare_generic`, `restart.resume_generic`, English and Polish;
`providers.notice` maps `handoff.prepare` to the first one), the `Adapter.answers` seam, and a strict READY reader that takes
`READY-FOR-<KIND> id=...` only with the fields of its kind in order (`work=yes|no`, `state=/abs/path`, `mode=clear|compact`)
and never from an echoed notice. **Codex stays pinned**, and each of these waits:
compaction: needs a measurement on a logged-in Codex (not available);
the state-file move: needs a measurement on a logged-in Codex (not available);
rollout reads: needs a measurement on a logged-in Codex (not available);
the restart run: needs a measurement on a logged-in Codex (not available);
an effort key: needs a measurement on a logged-in Codex (not available).

**Rollout, in this order:** 1. install the release (a config with no non-Claude provider changes in nothing except the three changes of 0.65.0 (the list at the head of this section) for its Codex or
Gemini agents); 2. add
`providers`, or `CODEX_HOME`, to a profile; 3. read `hk profile show <name>` and `hk usage`. Nothing runs by itself and this
release writes no new file, so a profile without `providers` and without a home variable for a non-Claude kind has no provider views, marks or ranking; its
Codex or Gemini agents still get the three changes of 0.65.0.

**Rollback, in this order:** 1. edit the config by hand: remove `providers` from every `[[profile]]`, every profile that has no
Claude config dir of its own (a Codex-only one) together with its sessions, and the `model`/`models` of a non-Claude project
that are not Claude names; 2. `hk compact install --release v0.64.1`. Checked against the real v0.64.0 code (v0.64.1 reads the
config the same): v0.64.0 ignores the `providers` key itself (no error, no warning) and rejects the `model` of a Codex or
Gemini project that is not a Claude name, in a project or in `models`, with its Claude-name error (`use opus, sonnet, haiku,
fable or a full id starting with claude-`). A Codex-only profile is read again as a Claude profile on the default `~/.claude`
once the key is ignored, and when another profile already has `~/.claude` that is a config error in v0.64.x (`... is also the
config dir of profile 'main'`, then `unknown profile 'codex-only'` for its sessions): remove such a profile, with its sessions,
before the downgrade, not after. The order of step 1 comes from the install gate:
`hk compact install --release` runs the target's `compact status` first and refuses a release that does not accept the live
config, before it changes anything, so a `model` that is not a Claude name, left on a non-Claude project, stops the downgrade with v0.64.0's error; a
`providers` key left in does not stop it (it is ignored), but it is no longer read, so the profile changes meaning, or fails to load as above. There is no state to undo.

**Rollout of 0.66.0, in this order:** 1. install the release first (`hk compact install --release v0.66.0`); 2. then add
`providers` to `[compact]` (and to a `[[compact.rule]]` that should reach another kind). The order matters because v0.65.0
does not know the key and rejects it (`[compact]: unknown key(s) providers`), so a config that has the key before the release
is installed does not load under the release that is still running. To roll back, remove the key first, then install the
previous release (next paragraph).

**Rollback of 0.66.0, in this order:** 1. edit the config by hand: remove `[compact] providers` and any `providers` of a
`[[compact.rule]]` (v0.65.0 rejects both: `[compact]: unknown key(s) providers` and `compact.rule[i]: unknown or global-only
key(s) providers`, so the install gate refuses the downgrade until they are gone); 2. if `hk migrate` has run under 0.66.0,
`hk migrate status`, then `hk migrate --settle <from>` or `hk migrate --undo <from>` for each moved-out ledger entry it left
(and for an active migration marker, `hk handoff abandon <to>` or the same two flags): `hk compact install --release v0.65.0`
refuses while such an entry or marker written by 0.66.0 exists; 3. `hk compact install --release v0.65.0`. The release itself
writes no new file and no state key, so there is no data to undo apart from what step 2 settles. On v0.65.0, `hk migrate`
between two sessions of one Claude profile is refused again ("sessions of one profile need the Herdr probe result (not
measured yet)"); a migration already made stays made.

**Known limits.**
- Codex agents are pinned: no move, so they stop with their session in `hk handoff` and `hk switch` and stay running in
  `hk migrate`. The state-file move for Codex needs a measurement on a logged-in Codex (not available); the provider-generic move comes in 0.67.0 with Gemini.
- Codex reads (context, usage, live model, history) are not in this release (the format was not measured); they need a
  measurement on a logged-in Codex (not available). When they exist, a changed format degrades to tier 1 with a `provider_format` row (the file format is Codex's to
  change), and Codex usage will be the last figure in the newest conversation, so an idle account shows stale, then reset (no
  probe: a probe is a paid request).
- The effort of a Codex project is not passed (no effort key: the key needs a measurement on a logged-in Codex (not available)); Gemini has no effort flag. `model_unmapped` warns.
- A Codex or Gemini agent has no model guard: `hk models` shows the live pair (a dash while there is no read) and never alarms.
- Without a `providers` list every kind may start in a profile, as before; only a written list refuses, so an existing config
  keeps starting.
- A Gemini agent has `run` and `-m` only; its views show `-` and `n/a (gemini)` (its chat files are unverified; 0.67.0).

Deferred: Codex compact, the run of `hk restart`, the state-file move, rollout reads, the effort key, the threshold clamp and
the daemon pass of `hk switch` per provider (each needs a measurement on a logged-in Codex (not available)); Gemini tier 2 (`-i`, the generic state-file move, the
wizard) (0.67.0); `[[pool]] cross_provider` and `--to-provider` (a later release than 0.68.0, which went to the lane lock); `hk profile add --providers` (the key is written in
the file; the flag is additive later).

