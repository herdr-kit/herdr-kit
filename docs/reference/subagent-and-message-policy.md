<!--
SPDX-FileCopyrightText: 2026 Bogumił Wrona
SPDX-License-Identifier: MIT
-->

# Reference: Subagent model policy and message policy

Part of the herdr-kit reference ([index](README.md)).

<!-- manual:begin -->
## Subagent model policy

`hk spawn-policy hook` is a `PreToolUse` hook for the `Agent` tool (also under its older name `Task`). It never rewrites a spawn. It
appends one JSON line per subagent spawn to `~/.local/state/herdr-kit/spawn-policy/log-YYYY-MM.jsonl` (UTC month)
with the model the subagent asked for and what the policy would do (`keep`, `set`, `strip` or `strip-effort`), and the
effort asked for (`asked_effort`) with `effort_action` (`strip` when the agent type's catalog definition sets an
effort). `action` is `strip-effort` when only the effort would be stripped; `report` counts it as a change. Any error goes
to stderr and the hook still exits 0. `hk spawn-policy report [--days N] [--json]` counts the log by agent, type,
model asked and action, and says how many spawns the policy would change. It also lists the risk-zone declarations
(`risk`: agent, zone, reason, model asked and action, with a count), so a coordinator can audit them. A `fork` is always kept: it inherits the parent's model to share its cache.

`hk spawn-policy outcomes [--days N] [--agent A] [--json]` shows what each subagent run cost and how it ended. It
reads the subagent transcripts of every profile (`projects/<dir>/<session>/subagents/agent-*.jsonl` and their
`.meta.json`) and joins each run to its log line. The join uses the call's `tool_use_id`, which the log records since
0.35. For older lines it uses the same session, type and description within 5 minutes. Runs are grouped by spawning
agent, subagent type, the model that actually ran, the effort asked and the risk zone the brief declared (`risk_zone`,
null outside a zone). Each group shows its runs, cost (list price)
and cost per run, and how many runs ended `ok`, `verdict` (a line starting with NEED-MORE or NO-GO: a judge's or
reviewer's answer, which counts as held), `blocked` (a line starting with BLOCKED), `empty` (no answer: no text, killed
mid-tool, or an API error), or `redo` (the same type and description again in that session within 30 minutes). The HQ template tells
HQ to read it before it picks a model and effort for a kind of task it has run before.

With `mode = "enforce"` the hook also refuses a spawn of an agent listed in `enforce_agents` (names compared without
case) that breaks the policy: it prints a `PreToolUse` deny decision whose reason the agent reads, never an
`updatedInput`, and exits 0; every other agent is only logged, and the log line says
`"action": "refused"` with `"refused": true`. The refusal names the correct spawn and nothing else:

- a type whose catalog definition sets the model or effort, spawned with that parameter: spawn it again without it
  (and with the policy model, for a type whose definition sets only an effort);
- any other type with no `model`: spawn it again with the policy model (an unset model is not the parent's: a
  `general-purpose` spawn may become a plugin's agent with its own, larger model);
- a model more expensive than the policy's (`haiku` < `sonnet` < `opus` < `fable`; a full id ranks as its family):
  spawn it again with the policy model, and, when the spawn's description or prompt mentions a review (`review`,
  `recenz…`), spawn `reviewer` when it is in the catalog and its definition is in the session's
  `.claude/agents` (or a parent's, up to the project root) or the profile's `agents` folder.

**Risk zones.** With `risk_model` and `risk_zones` set, a brief may declare a zone where a mistake is expensive, with a
line of its own in the prompt or the description: `risk-zone: <zone> <reason>`. When `<zone>` is one of `risk_zones`
(compared without case), the spawn may ask for any model up to `risk_model`; the larger of `risk_model` and the
agent's policy model applies. The log line records `risk_zone` and `risk_reason` (cut to 120 characters), and
`policy` is the model the zone allows. A zone not in the list gives no exception, and the refusal names the zones it
accepts. A brief with no `risk-zone:` line that asks for a model up to `risk_model` is refused like any other, and
the refusal names the line and the zones: a zone said in prose ("RISK ZONE (security)") is not a declaration. A
model above `risk_model` and a spawn with no `model` stay refused. Types whose catalog definition sets the
model (a reviewer, a judge) are not affected. The hook does not judge whether the brief really is in the zone: the
line is a declaration, logged for the coordinator to audit. Either key alone is a config error. With `risk_effort`
set as well, a spawn that uses the exception (a model above the agent's policy model) must ask for an effort up to
`risk_effort`; with none it would run on its parent's effort, so it is refused, and so is a higher one.

Built-in types that already run on a small model when no `model` is given (`Explore`, `claude-code-guide`) are
refused like any other type without a `model`; list them in `catalog` to let them run on their own model.

A cheaper model, a `fork`, an unknown model id and a spawn outside a Herdr pane always pass. The hook's own failure
(an error, a config error, an unreadable catalog) never refuses: it logs what it can and exits 0. The hook command
ends in `|| true`, so any failure of the launcher (a usage error of an older release exits 2) becomes 0 and never
blocks a spawn. Do not mark the hook `async`: an async hook cannot deny. A refusal is printed even when its log
line cannot be written. `hk doctor` warns, in any mode, for a hook command that does not end in `|| true` (the
0.23.0 command passed exit 2 through), and, with enforce on, for each Claude profile whose `settings.json` and
`settings.local.json` run no blocking `spawn-policy hook` (a matcher is a regular expression over the tool name;
a plugin's `hooks.json` is not read). Agent names in `[spawn_policy.agents]` that differ only in case are a config
error.

Rolling back below 0.23.0 with enforce on: first set `mode = "log"` and remove `enforce_agents` (or restore the
config backup), then `hk compact install --release <older tag>`. An older release refuses this config, and the
install gate stops before switching. Going back to 0.23.0 with this command turns enforce off silently: its exit 2
refusal is swallowed by `|| true`, so spawns pass (fails open).

```toml
[spawn_policy]
mode = "log"               # or "enforce": refuse the spawns of enforce_agents that break the policy
enforce_agents = []        # Herdr agent names whose spawns are refused, not only logged
default_model = "sonnet"
catalog = []               # agent types whose own definition sets the model: a model asked for would be stripped
risk_model = "opus"        # optional, with risk_zones: a brief with `risk-zone: <zone> <reason>` may ask up to this
risk_zones = ["security", "auth", "payments", "data-migration"]
risk_effort = "medium"     # optional: the highest effort a spawn using the zone exception may ask for (it must ask)
[spawn_policy.agents]      # per-agent default, by Herdr agent name
```

```json
"hooks": {"PreToolUse": [{"matcher": "Agent|Task", "hooks": [{"type": "command",
  "command": "~/.local/share/herdr-kit/releases/current/bin/herdr-kit spawn-policy hook || true"}]}]}
```

A project file cannot set `[spawn_policy]`: it changes what subagents cost.

## Message policy

Every message one agent sends another session with `SendMessage` wakes the recipient for a whole turn over its
context, even when it is only a status. `hk msg-policy` measures which messages had to wake. A message that must
wake starts with `[wake:KIND]`; anything else can wait for the recipient's next prompt in its inbox
(`hk inbox send`). The kinds that wake: `REQUEST` (also `REVIEW`), `VERDICT`, `PV`, `SLOT`, `RESULT` (to whoever
ordered the work), `ANSWER`, `ALARM`, `UNBLOCK`.

`hk msg-policy hook` is a `PreToolUse` hook on `SendMessage`. In this release it only logs: one JSON line per
cross-session send in `~/.local/state/herdr-kit/msg-policy/log-YYYY-MM.jsonl` with the sender, recipient, length,
marker, a guess at its kind, and what an enforce mode would do (`exempt`, `wake`, `refuse-ack`,
`refuse-unmarked`). It never refuses a message and never logs its text (a redacted 100-character sample of would-be
refusals only with `sample_text = true`); any error lets the message through and the hook exits 0. A send whose
sender it cannot tell, or that stays in the sender's own session, counts as exempt. With a broken config it logs
nothing. Installing it
is the opt-in:

```json
{"hooks": {"PreToolUse": [{"matcher": "SendMessage", "hooks": [{"type": "command", "timeout": 5,
  "command": "~/.local/share/herdr-kit/releases/current/bin/herdr-kit msg-policy hook || true"}]}]}}
```

Keep the `|| true`: with it no failure of the launcher can block a message. Before you go back to a release older
than 0.44.0, take the hook out of `settings.json` (an older `herdr-kit` does not know `msg-policy`).

`hk msg-policy snippet` prints the rule for an `AGENTS.md` or `CLAUDE.md`, from your config's language and kinds;
herdr-kit writes it nowhere.

`hk msg-policy report [--days N] [--json]` shows, per sender, how many sends were marked, how many an enforce
mode would refuse, how many of those were followed by the recipient sending within 10 minutes (a sign it had to
wake), the busiest pairs, and how long inbox messages wait: unread ones older than 60 minutes are marked a risk, and
read ones show how long they waited. It also gives the hook's own time per send (p50, p95, max). With more than one pool, a person in a plain terminal gets one block per pool. A recipient
addressed as `uds:<dir>/<pid>.sock` is logged with its Herdr agent name too (`to_agent`), found through Claude Code's
session file for that pid in `$CLAUDE_CONFIG_DIR/sessions` (default `~/.claude/sessions`) and the agent list of the
sender's Herdr session; a recipient in another profile or another Herdr session keeps only its address.

Everything that depends on your setup goes in `[msg_policy]`:

```toml
[msg_policy]
mode = "log"                     # default; "off" stops logging
unlimited = ["operator"]         # senders never limited (a person's session)
ack_words = ["merci"]            # acknowledgement words in your language, added to the English ones
rule_replies = ['^accepted \S+']  # replies your own rules require: they wake like an ANSWER
kinds = { HANDOFF = "a shift change" }   # your own kinds, or new wording for these
ack_max_chars = 80               # longer is never only an acknowledgement
sample_text = false              # true: a redacted sample of would-be refusals in the log
```

