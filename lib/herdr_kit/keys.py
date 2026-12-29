# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The key registry: one table that says what each config key can do.

Every key herdr-kit reads is classified here once. Include checks (layers.py), project-file checks
(projectfiles.py), `hk config keys` (and the key table in docs/reference/trust-levels.md, generated from it) and the tests all use this
table, so a key added to herdr-kit later is classified in one place, and a test fails until it is.

Classes, from harmless to powerful. A key is in the lowest class for which the answer to all four questions
is "no": can it start a process, change a path that runs code, change what the compact daemon acts on, or
change permissions?

    display      changes only what herdr-kit shows (titles, marks, refresh)
    standard     declares or arranges things (tab names, which sessions get a workspace, notifications); it
                 starts nothing the user did not configure and names no command, folder or agent argument
    executes     starts a process or an agent, names code, a command or the folder an agent runs in
    daemon       changes what the compact daemon or `hk restart`/`hk activate` do to running agents
    permissions  changes what an agent may do (its arguments, its environment and account)
    user         only the user's own file may set it (include, machine, trust, ui, release, dialogs), whatever the trust

Patterns are dotted key paths without array indices (`project.tabs.label`). A pattern names a key and
everything below it, except a `node` entry, which names only that table (each key inside it is classified on
its own, so a tab key added later is unknown until it is classified). `*` matches one segment. The most
specific pattern decides (more segments, then fewer wildcards), so `compact` = daemon while
`compact.restart_precheck` = executes. Whole sections are classified at once only for powerful classes;
display and standard keys are listed one by one, so a new key in such a section is unknown, not harmless.

A path no pattern names gets the most powerful class of the patterns below it (a container such as
`session` is as strong as its strongest key) or, when there are none, "unknown": refused everywhere except
at trust level "full".
"""
from dataclasses import dataclass
from fnmatch import fnmatchcase

CLASSES = ("display", "standard", "executes", "daemon", "permissions", "user")
RANK = {c: n for n, c in enumerate(CLASSES)}
UNKNOWN = "unknown"

# Which classes each trust level lets a source set. "full" also lets it set keys this registry does not know
# (the user's own file can, too); the "user" class never comes from another file.
LEVELS = {
    "display": ("display",),
    "standard": ("display", "standard"),
    "full": ("display", "standard", "executes", "daemon", "permissions"),
}


@dataclass(frozen=True)
class Key:
    pattern: str
    cls: str
    why: str
    project_only: bool = False      # a key of project files only (.herdr/), never of config.toml
    node: bool = False              # names only this table; each key inside is classified on its own


TAB = "a tab's command runs on this machine"
ARGS = "agent arguments can widen its permissions (e.g. a flag that skips permission prompts)"
SPAWN = "the subagent model policy decides what subagents cost"
INBOX = "the daemon prompts an idle agent that has an old unread message (a turn it would not take on its own)"
MSG = "the message policy decides which messages wake an agent (what its turns cost)"
COST = "the model and effort an agent runs with set what it costs"
NAMES = "agent names: compact rules, holds and restart checks match them"

REGISTRY = (
    # --- display ---------------------------------------------------------------------------------------
    Key("version", "display", "the file format version"),
    Key("features.window_title", "display", "the terminal title text"),
    Key("context.large_tokens", "display", "the cold+large mark in the Context tab (the daemon does not read it)"),
    Key("context.refresh_seconds", "display", "how often the Context tab redraws"),
    Key("ci_view.refresh_seconds", "standard", "how often `hk ci view` re-reads the dispatcher state (it never calls GitHub then)"),
    Key("ci_view.stale_status_minutes", "standard", "from how old a pending status the CI view raises an alarm"),
    Key("ci_view.slot_wait_alarm_minutes", "standard", "from how long a wait for a heavy slot the CI view raises an alarm"),
    Key("ci_view.data_stale_seconds", "standard", "from how old the board data the CI view shows its age in red (at least three refresh intervals)"),
    Key("ci_view.gh_detail_ttl_seconds", "standard", "how long a job list fetched for the CI detail view is served without a GitHub call (at least 60)"),
    Key("ci_view.gh_min_remaining", "standard", "below how many remaining GitHub requests the CI view makes no call"),
    Key("ci_view.gh_max_calls_per_hour", "standard", "ceiling of GitHub calls per hour for all CI viewers together"),
    Key("ci_view.ghost_run_hours", "standard", "from how many hours a queued or running GitHub run with nothing to act on is a ghost (left off the list)"),
    Key("ci_view.gh_main_refresh_seconds", "standard", "how often the CI view re-checks main on GitHub (cached; 0 = only on m, else at least 60)"),
    Key("ci_view.enabled", "executes", "starts `hk ci view` in a tab of the coordinator workspace"),
    Key("ci_view.tab", "executes", "whether the CI tab is added to the coordinator workspace"),
    Key("ci_view.dispatcher_state", "executes", "the file or the command (argv, no shell) the CI view reads the board from"),
    Key("project.requires", "display", "reported by hk doctor, never installed or acted on", project_only=True),
    Key("project.requires.claude_plugins", "display", "Claude Code plugins the project expects; only reported",
        project_only=True),
    Key("project.requires.herdr_kit", "display", "the herdr-kit versions the project expects; only reported",
        project_only=True),
    Key("project.roles", "display", "which roles an agent holds, so the priorities card shows it its rows; "
                                    "names no command", project_only=True),
    # --- standard --------------------------------------------------------------------------------------
    # The test for this class, beyond the four questions: can the key change WHERE (which folder) or UNDER
    # WHICH ACCOUNT or environment a process starts, or which panes herdr-kit treats as agent panes? If so, it
    # is not standard.
    Key("project.tabs", "standard", "the project's extra tabs; each tab's keys are classified on their own",
        node=True),
    Key("project.tabs.label", "standard", "a tab's name; a tab opens in the project's own folder and session "
                                          "(an include's label may not repeat one of yours or the agents tab)"),
    Key("project.tabs.ports", "standard", "ports checked before a tab's command starts; can only hold it back"),
    Key("project.tabs.exclusive", "standard", "whether a tab's own command may also run in a second session; "
                                               "names no command"),
    Key("project.name", "standard", "names a workspace; a new project also needs a path, which is not standard"),
    Key("features.notifications", "standard", "desktop notifications through the system notifier; names no program"),
    Key("notifications.on", "standard", "which agent states notify you"),
    # --- executes --------------------------------------------------------------------------------------
    Key("defaults.agent", "executes", "which agent program runs"),
    Key("defaults.autostart", "executes", "starts agents when a session starts"),
    Key("defaults.tabs.lazy_command", "executes", TAB),
    Key("project.tabs.lazy_command", "executes", TAB),
    Key("project.path", "executes", "the folder an agent runs in (its instructions, settings and hooks)"),
    Key("project.agent", "executes", "which agent program runs"),
    Key("project.layout", "executes", "split-right starts a second agent"),
    Key("project.start_prompts", "executes", "text typed into agents on every start; they act on it"),
    Key("project.priorities", "executes", "a command run at every agent session start; its output goes into the agent's context"),
    Key("defaults.tab_label", "executes", "which tab holds the agents: herdr-kit starts agents in its panes "
                                          "and does not start a tab command there"),
    Key("defaults.tabs", "executes", "tabs added to every project; their labels can match tabs whose commands "
                                     "start by label", node=True),
    Key("defaults.tabs.label", "executes", "a tab added to every project; its label can match a tab whose command "
                                           "starts by label"),
    Key("defaults.tabs.ports", "executes", "ports of a tab added to every project"),
    Key("defaults.tabs.exclusive", "executes", "whether a tab added to every project may run in a second session"),
    Key("notifications.terminal", "executes", "a notification click can launch that terminal application"),
    Key("session.name", "permissions", "declares a session: with no env its panes run under the default account, "
                                       "with your projects and autostart"),
    Key("session.projects", "executes", "puts projects into another session, with that session's account and env"),
    Key("project.sessions", "executes", "puts the project's agents into other sessions, with their account and env"),
    Key("session.alias", "executes", "defines a shell function of that name, which can shadow a command"),
    Key("session.autostart", "executes", "starts agents when the session starts"),
    Key("features.hq", "executes", "starts the coordinator agent"),
    Key("features.context", "executes", "starts the Context tab's process in the coordinator workspace"),
    Key("features.ci_status", "executes", "runs gh with your GitHub login"),
    Key("features.migrate_same_profile", "executes", "lets hk migrate move agents between two sessions of one Claude profile"),
    Key("features.keybindings", "executes", "writes shortcuts that run commands into Herdr's config"),
    Key("features.auto_update", "executes", "installs new herdr-kit code on its own"),
    Key("update.channel", "executes", "the update channel decides which herdr-kit code runs"),
    Key("update", "executes", "update settings decide which herdr-kit code runs"),
    Key("shell", "executes", "defines shell functions in your shell"),
    Key("hq", "executes", "the coordinator workspace starts an agent in a folder"),
    Key("plugin", "executes", "custom add-ons install code from a source and bind commands"),
    Key("plugins.install", "executes", "add-ons install code"),
    Key("plugins", "executes", "add-ons install code"),
    Key("compact.restart_precheck", "executes", "a shell command hk restart runs"),
    Key("compact.rule.restart_precheck", "executes", "a shell command hk restart runs"),
    Key("restart.prechecks", "executes", "commands hk restart runs before a restart"),
    Key("hq.knowledge", "executes", "names a command HQ runs to search a knowledge source"),
    Key("hq.knowledge.how", "executes", "the command HQ runs to search a knowledge source"),
    # --- daemon ----------------------------------------------------------------------------------------
    Key("compact", "daemon", "automatic compact acts on running agents (thresholds, rules, prompts)"),
    Key("restart", "daemon", "restart prompts act on running agents"),
    Key("handoff", "daemon", "handoff prompts act on running agents"),
    Key("handoff.conversation", "daemon", "whether a handoff starts new conversations in the target or resumes them"),
    Key("handoff.start_batch", "daemon", "ignored since 0.39.0 (every agent starts at once); kept so an older config loads"),
    Key("activate", "daemon", "which plugin updates are activated in running agents"),
    Key("features.input_guard", "daemon", "whether a prompt waits while the input box holds unsent text or a dialog"),
    Key("context.state_dir", "daemon", "where the compact daemon reads agents' context records"),
    Key("project.agents", "daemon", NAMES),
    Key("hq.agent_name", "daemon", NAMES),
    Key("hq.specialists", "daemon", "names the agent HQ asks per topic; `platform` decides who runs platform actions"),
    # --- permissions -----------------------------------------------------------------------------------
    Key("defaults.agent_args", "permissions", ARGS),
    Key("project.profile", "permissions", "pins the account (profile) an agent starts under"),
    Key("project.pool", "permissions", "the pool a project may be placed in; a project file must not widen the wall"),
    Key("project.agent_args", "permissions", ARGS),
    Key("hq.agent_args", "permissions", ARGS),
    Key("defaults.model", "permissions", COST),
    Key("defaults.effort", "permissions", COST),
    Key("project.model", "permissions", COST),
    Key("project.effort", "permissions", COST),
    Key("project.models", "permissions", COST),
    Key("hq.model", "permissions", COST),
    Key("hq.effort", "permissions", COST),
    Key("hq.models", "permissions", COST),
    Key("spawn_policy", "permissions", SPAWN, node=True),
    Key("spawn_policy.mode", "permissions", SPAWN),
    Key("spawn_policy.default_model", "permissions", SPAWN),
    Key("spawn_policy.catalog", "permissions", SPAWN),
    Key("spawn_policy.agents", "permissions", SPAWN),
    Key("spawn_policy.enforce_agents", "permissions", SPAWN),
    Key("spawn_policy.risk_model", "permissions", SPAWN),
    Key("spawn_policy.risk_zones", "permissions", SPAWN),
    Key("spawn_policy.risk_effort", "permissions", SPAWN),
    Key("inbox", "daemon", INBOX, node=True),
    Key("inbox.idle_nudge_minutes", "daemon", INBOX),
    Key("msg_policy", "permissions", MSG, node=True),
    Key("msg_policy.mode", "permissions", MSG),
    Key("msg_policy.enforce_senders", "permissions", MSG),
    Key("msg_policy.kinds", "permissions", MSG),
    Key("msg_policy.unlimited", "permissions", MSG),
    Key("msg_policy.ack_words", "permissions", MSG),
    Key("msg_policy.rule_replies", "permissions", MSG),
    Key("msg_policy.ack_max_chars", "permissions", MSG),
    Key("msg_policy.sample_text", "permissions", MSG),
    Key("session.env", "permissions", "environment of every pane: which Claude account (CLAUDE_CONFIG_DIR), PATH"),
    Key("session.profile", "permissions", "which profile (account and pool) the session's panes run under"),
    Key("profile", "permissions", "declares a profile: an account's environment and the pool it is in", node=True),
    Key("profile.name", "permissions", "declares a profile that sessions can name"),
    Key("profile.pool", "permissions", "the pool a profile is in: the wall between pools is decided by it"),
    Key("profile.env", "permissions", "environment of every pane of the profile: which account (CLAUDE_CONFIG_DIR), PATH"),
    Key("profile.providers", "permissions", "which providers, so which accounts, the agents of the profile may run under"),
    Key("pool", "permissions", "declares a pool: the wall that switch, handoff and `inbox send` stop at", node=True),
    Key("pool.name", "permissions", "declares a pool"),
    Key("pool.hq", "permissions", "whether the pool runs a coordinator of its own (the project hq-<pool>; needs [features] hq)"),
    Key("pool.sees", "permissions", "which other pools an agent of this pool may see in read-only views"),
    # --- user ------------------------------------------------------------------------------------------
    Key("include", "user", "only your own file lists include files"),
    Key("idle_watch", "user", "the daemon wakes named agents that sit idle with no PR of their own", node=True),
    Key("idle_watch.enabled", "user", "turns the idle watchdog on"),
    Key("idle_watch.idle_minutes", "user", "how long an agent may be idle before it is woken"),
    Key("idle_watch.wakes_before_alarm", "user", "how many wakes in a row may change nothing before the ALARM"),
    Key("idle_watch.notify", "user", "the agent that gets a copy of every wake and the ALARM"),
    Key("idle_watch.agent", "user", "which agents are watched, the wake message and which of the author's PRs count as theirs"),
    Key("idle_watch.message", "user", "the text of the wake an idle agent gets"),
    Key("idle_watch.pr_branch", "user", "head branches of the author's PRs that count as this agent's own"),
    Key("idle_watch.pr_branch_not", "user", "head branches of the author's PRs that are another agent's"),
    Key("idle_watch.pr_authors", "user", "further PR authors, a GitHub App too, whose fresh PRs count as the agent's"),
    Key("repo_hygiene", "user", "the daemon walks the repos of your organisations and reports stale PRs and branches", node=True),
    Key("repo_hygiene.enabled", "user", "turns the repository hygiene watch on"),
    Key("repo_hygiene.every_minutes", "user", "how often the repositories are checked"),
    Key("repo_hygiene.orgs", "user", "the GitHub organisations or users whose repositories are walked"),
    Key("repo_hygiene.notify", "user", "the agent that gets a copy of every alarm"),
    Key("repo_hygiene.pr_open_hours", "user", "how long a PR may stay open before it is reported"),
    Key("repo_hygiene.red_check_hours", "user", "how long a required check may stay red before it is reported"),
    Key("repo_hygiene.bot_duplicates", "user", "how many open PRs of one bot with the same title prefix count as duplicates"),
    Key("repo_hygiene.dedup_hours", "user", "how long the same alarm is held back"),
    Key("repo_hygiene.skip_repos", "user", "repositories that are not checked"),
    Key("repo_hygiene.owner", "user", "which agent is told about which repositories"),
    Key("repo_hygiene.owner.repo", "user", "the repository pattern of an owner entry"),
    Key("repo_hygiene.owner.agent", "user", "the agent that owns the repositories of an owner entry"),
    Key("hook_watch", "user", "the daemon reports hooks cancelled on their timeout into agents' mailboxes", node=True),
    Key("hook_watch.enabled", "user", "turns the hook timeout watch on"),
    Key("hook_watch.events", "user", "the hook events whose timeouts are reported"),
    Key("hook_watch.cooldown_minutes", "user", "the gap between two messages of the watch to one recipient"),
    Key("hook_watch.notify", "user", "the agent that gets the hook timeout alarm"),
    Key("alarm_bridge", "user", "the daemon wakes the owner of an open alarm issue or a failed deploy run", node=True),
    Key("alarm_bridge.enabled", "user", "turns the alarm bridge on"),
    Key("alarm_bridge.every_minutes", "user", "how often alarm issues and deploy runs are read"),
    Key("alarm_bridge.orgs", "user", "the GitHub organisations or users whose alarms are read (empty: those of repo_hygiene)"),
    Key("alarm_bridge.label", "user", "the label that marks an alarm issue"),
    Key("alarm_bridge.authors", "user", "the logins whose labelled issues count as alarms"),
    Key("alarm_bridge.ignore_actors", "user", "the logins whose comments and actions are not a reaction"),
    Key("alarm_bridge.workflows", "user", "the workflows whose failed runs on the default branch are alarms"),
    Key("alarm_bridge.rewake_minutes", "user", "how often an alarm without a reaction is woken again"),
    Key("alarm_bridge.escalate_minutes", "user", "how long an alarm may stay without a reaction before notify is told"),
    Key("alarm_bridge.reescalate_hours", "user", "how often notify hears of an alarm still open after its reaction"),
    Key("alarm_bridge.max_age_days", "user", "how old a run alarm may get before it ends as stale"),
    Key("alarm_bridge.backlog_hours", "user", "how old an alarm open at the first pass must be to count as backlog"),
    Key("alarm_bridge.notify", "user", "the agent that gets escalations and the alarms of an owner who is not running"),
    Key("alarm_bridge.skip_repos", "user", "repositories whose alarms are not read"),
    Key("alarm_bridge.owner", "user", "which agent is woken for the alarms of which repositories"),
    Key("alarm_bridge.owner.repo", "user", "the repository pattern of an owner entry"),
    Key("alarm_bridge.owner.workflow", "user", "the workflow pattern of an owner entry (none: every workflow)"),
    Key("alarm_bridge.owner.agent", "user", "the agent woken for the alarms of an owner entry"),
    Key("alarm_bridge.probe", "user", "health URLs whose bad answer wakes an agent"),
    Key("alarm_bridge.probe.name", "user", "the name of a probe, in its alarm key"),
    Key("alarm_bridge.probe.url", "user", "the https URL a probe reads"),
    Key("alarm_bridge.probe.reference_url", "user", "the https URL read to tell that the machine is offline"),
    Key("alarm_bridge.probe.agent", "user", "the agent woken by a probe's alarm"),
    Key("alarm_bridge.probe.equals", "user", "fields of a probe's answer and the values they must have"),
    Key("alarm_bridge.probe.same", "user", "pairs of number fields of a probe's answer that must be equal"),
    Key("alarm_bridge.probe.rising", "user", "time fields of a probe's answer whose later value wakes again"),
    Key("alarm_bridge.probe.after", "user", "how many bad reads in a row open a probe's alarm"),
    Key("alarm_bridge.schedule", "user", "the alarm bridge also reads scheduled workflows that are red, missed or skipped", node=True),
    Key("alarm_bridge.schedule.enabled", "user", "turns the scheduled-workflow source on"),
    Key("alarm_bridge.schedule.every_hours", "user", "how often the scheduled workflows are read"),
    Key("alarm_bridge.schedule.grace_hours", "user", "how late a scheduled run may be before it counts as missed"),
    Key("alarm_bridge.schedule.streak", "user", "how many red scheduled runs in a row open an alarm"),
    Key("alarm_bridge.schedule.skip", "user", "repositories and reasons the scheduled-workflow source leaves out"),
    Key("alarm_bridge.schedule.skip.repo", "user", "the repository pattern of a skip entry"),
    Key("alarm_bridge.schedule.skip.reasons", "user", "the reasons a skip entry leaves out (none: all of them)"),
    Key("alarm_bridge.schedule.job", "user", "names the main job of a scheduled workflow"),
    Key("alarm_bridge.schedule.job.repo", "user", "the repository pattern of a job entry"),
    Key("alarm_bridge.schedule.job.workflow", "user", "the workflow file pattern of a job entry"),
    Key("alarm_bridge.schedule.job.job", "user", "the job name pattern of a job entry (-: no skipped reason)"),
    Key("machine", "user", "machine-scoped: set it in machine.toml"),
    Key("trust", "user", "only your own file decides what other files may set"),
    Key("ui", "user", "the language of the prompts sent to running agents is your choice"),
    Key("ui.language", "user", "the language of the prompts sent to running agents is your choice"),
    Key("release", "user", "the signature policy decides which release archives are installed and trusted"),
    Key("release.repository", "user", "whose release workflow must have signed an archive before it is installed"),
    Key("release.require_signature", "user", "whether an unsigned or unchecked archive may be installed"),
    Key("priorities", "user", "which roles see the whole priorities card (every agent's context) is your choice"),
    Key("priorities.full_view_roles", "user", "which roles see the first rows of every owner, not only their own"),
    Key("doctor", "user", "what doctor warns about on this machine is your choice"),
    Key("doctor.min_free_gib", "user", "below how many GiB free on the home disk doctor warns"),
    Key("lanes", "user", "which processes this machine's daemon moves to background is your choice"),
    Key("lanes.enabled", "user", "the daemon backgrounds heavy lanes while a heavy-lane lock is held"),
    Key("lanes.dry_run", "user", "log what the lane governor would do, change nothing"),
    Key("lanes.patterns", "user", "regular expressions naming heavy-lane commands"),
    Key("lanes.heavy_patterns", "user", "commands that take the heavy lane even when a light slot was asked for"),
    Key("lanes.gates", "user",
        "gates a heavy run passes before it takes the lane: built-in names and a project's own commands"),
    Key("lanes.headroom.swap_pct", "user",
        "the headroom gate blocks above this share of swap used, when free memory is low too"),
    Key("lanes.headroom.free_pct", "user",
        "the headroom gate blocks below this share of free memory, when swap is full too"),
    Key("lanes.headroom.override_env", "user", "environment variable names that override the headroom gate"),
    Key("lanes.headroom.reason_env", "user", "environment variable names that carry the reason of an override"),
    Key("lanes.headroom.on_block", "user", "a blocked run is refused, or waits at the front of the queue"),
    Key("lanes.pressure.free_pct", "user", "the pressure gate blocks below this share of free memory"),
    Key("lanes.pressure.disk_pct", "user", "the pressure gate blocks below this share of the volume free"),
    Key("lanes.pressure.disk_min_gib", "user", "the pressure gate blocks below this many GiB free"),
    Key("lanes.pressure.volume", "user", "a path on the volume whose free space counts (empty: the home directory)"),
    Key("lanes.pressure.override_env", "user", "environment variable names that override the pressure gate"),
    Key("lanes.pressure.reason_env", "user", "environment variable names that carry the reason of an override"),
    Key("lanes.pressure.on_block", "user", "a blocked run is refused, or waits at the front of the queue"),
    Key("lanes.protect", "user", "owner.json files of the locks whose holder is protected"),
    Key("lanes.lock_dir", "user", "the directory of the heavy-lane lock and its audit log"),
    Key("lanes.held_env", "user", "environment variable names that mark a command as already running inside the heavy lane"),
    Key("lanes.owner_env", "user", "environment variable names that carry the label of a lane's owner"),
    Key("lanes.priority_prefixes", "user", "label prefixes whose lane waiters go before the others"),
    Key("lanes.priority_yield_max_min", "user", "minutes a waiter stands aside for a priority waiter, 0 never"),
    Key("lanes.light_slots", "user", "how many light-lane slots there are"),
    Key("lanes.light_held_env", "user",
        "environment variable names that mark a command as already running inside a light slot"),
    Key("watch", "user", "a script the daemon runs every N seconds; only your own file may add a command the daemon runs"),
    Key("watch.name", "user", "names a watch"),
    Key("watch.agent", "user", "the agent woken when the script's output changes"),
    Key("watch.command", "user", "the script the daemon runs (argv, no shell)"),
    Key("watch.every", "user", "how often the daemon runs the script"),
    Key("watch.timeout", "user", "how long one run may take before it is killed"),
    Key("watch.heartbeat", "user", "how long without a change before the agent is woken anyway"),
    Key("watch.cwd", "user", "the directory the script runs in"),
    Key("watch.ignore", "user", "output lines that do not count as a change"),
    Key("watches", "user", "the switch for all [[watch]] entries"),
    Key("watches.enabled", "user", "turns every watch off without removing the entries"),
    Key("switch", "user", "hk switch: the daemon moves a session to another Claude profile at the weekly limit (an agent it cannot move stays, with an alarm)"),
    Key("placement", "user", "where a new agent starts decides which account it runs under and what is done to other "
                             "sessions' fleet; only your own file"),
    Key("placement.mode", "user", "whether a new agent's start only reports where it would be placed, or goes there"),
    Key("placement.history_days", "user", "how many days of transcript history placement looks back over"),
    Key("dialogs", "user", "the permission-dialog sensor: reads blocked agents' panes, writes a file, prompts an agent"),
    Key("dialogs.watch", "user", "whether the daemon reads the pane of a blocked agent and records its dialog"),
    Key("dialogs.report_to", "user", "the agent of the same session that gets one line per dialog"),
    Key("dialogs.corpus", "user", "the file the dialogs are written to"),
    Key("dialogs.retention_days", "user", "how long a recorded dialog is kept"),
)


def split(pattern):
    return tuple(pattern.split(".")) if isinstance(pattern, str) else tuple(pattern)


def matches(pattern, path, node=False):
    """True when the pattern names `path` or one of its parents (a pattern covers everything below it);
    with `node`, only when it names `path` itself."""
    ps = split(pattern)
    return (len(ps) == len(path) if node else len(ps) <= len(path)) and \
        all(fnmatchcase(str(k), s) for s, k in zip(ps, path, strict=False))


def below(pattern, path):
    """True when the pattern can name something strictly below `path`."""
    ps = split(pattern)
    return len(ps) > len(path) and all(fnmatchcase(str(k), s) for s, k in zip(ps, path, strict=False))


def specificity(pattern):
    ps = split(pattern)
    return len(ps), -sum(any(c in s for c in "*?[") for s in ps)


def entries(kind="include"):
    """The registry as one kind of source sees it: project-file-only keys are unknown to config files."""
    return [k for k in REGISTRY if kind == "project" or not k.project_only]


def lookup(path, kind="include"):
    """The Key that decides `path` (a tuple), or None. The most specific matching pattern wins."""
    found = [k for k in entries(kind) if matches(k.pattern, path, k.node)]
    return max(found, key=lambda k: specificity(k.pattern)) if found else None


def classify(path, kind="include"):
    """(class, why) of a key path. A container no pattern names takes the strongest class below it."""
    path = split(path)
    hit = lookup(path, kind)
    if hit is not None:
        return hit.cls, hit.why
    under = [k for k in entries(kind) if below(k.pattern, path)]
    if under:
        top = max(under, key=lambda k: RANK[k.cls])
        return top.cls, top.why
    return UNKNOWN, "a key herdr-kit does not know"


def stronger(a, b):
    """The more powerful of two classes ("unknown" counts as the most powerful but "user")."""
    rank = {**RANK, UNKNOWN: RANK["permissions"] + 0.5}
    return a if rank[a] >= rank[b] else b


def inert(cls):
    """Keys of these classes run nothing: a project file applies them without `hk trust`."""
    return cls in ("display", "standard")


def display_keys(kind="include"):
    """Exact key paths of the display class (what an include may set by default)."""
    return tuple(split(k.pattern) for k in entries(kind) if k.cls == "display" and not k.project_only)


def table(markdown=False):
    """The registry as rows (pattern, class, levels that allow it, why), for `hk config keys` and the key table in docs/reference/trust-levels.md."""
    rows = []
    for k in sorted(REGISTRY, key=lambda k: (RANK[k.cls], k.pattern)):
        levels = [lv for lv, classes in LEVELS.items() if k.cls in classes]
        where = "project files" if k.project_only else ""
        rows.append((k.pattern, k.cls, ", ".join(levels) or "never", k.why + (f" ({where})" if where else "")))
    if not markdown:
        width = max(len(r[0]) for r in rows)
        return "\n".join(f"{p:{width}}  {c:11}  {lv:24}  {why}" for p, c, lv, why in rows)
    out = ["| Key | Class | Allowed at level | Why |", "| --- | --- | --- | --- |"]
    out += [f"| `{p}` | {c} | {lv} | {why} |" for p, c, lv, why in rows]
    return "\n".join(out)
