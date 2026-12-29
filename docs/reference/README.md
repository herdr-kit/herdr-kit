<!--
SPDX-FileCopyrightText: 2026 Bogumił Wrona
SPDX-License-Identifier: MIT
-->

# herdr-kit reference

These pages hold the manual that used to be the README: every command, setting and behaviour of herdr-kit, one page per topic, in reading order. A "see X" in a page names a heading, and every heading of level 2 to 4 is listed below under its page, so look a name up here and follow the link. One more page, [What each claim rests on](proofs.md), backs the README's six benefits.

## [Install](install.md)

- [Install](install.md#install)
  - [Install from a release archive (no git)](install.md#install-from-a-release-archive-no-git)
  - [Verifying a release](install.md#verifying-a-release)
  - [Links in these pages](install.md#links-in-these-pages)

## [Quick start and levels](quick-start-and-levels.md)

- [Quick start](quick-start-and-levels.md#quick-start)
- [Levels](quick-start-and-levels.md#levels)

## [Commands](commands.md)

- [Commands](commands.md#commands)

## [Configuration, layers and project files](configuration.md)

- [Configuration](configuration.md#configuration)
  - [Layers: a shared file, your file and a machine file](configuration.md#layers-a-shared-file-your-file-and-a-machine-file)
  - [Projects that bring their own config](configuration.md#projects-that-bring-their-own-config)

## [Trust levels](trust-levels.md)

  - [What other files may set (trust levels)](trust-levels.md#what-other-files-may-set-trust-levels)

## [Agent names, profiles and pools](profiles-and-pools.md)

  - [Agent names](profiles-and-pools.md#agent-names)
  - [Start prompts](profiles-and-pools.md#start-prompts)
  - [Several Claude Code accounts side by side](profiles-and-pools.md#several-claude-code-accounts-side-by-side)
  - [Profiles and pools](profiles-and-pools.md#profiles-and-pools)

## [Placement](placement.md)

  - [Placement](placement.md#placement)

## [Moving agents between sessions](migrate.md)

  - [Moving agents between sessions (`hk migrate`)](migrate.md#moving-agents-between-sessions-hk-migrate)

## [Providers](providers.md)

  - [Providers](providers.md#providers)

## [HQ, fleet rules and rules in force](hq.md)

  - [HQ coordinator](hq.md#hq-coordinator)
    - [What HQ knows about the setup (`hk map`)](hq.md#what-hq-knows-about-the-setup-hk-map)
    - [Written processes (`hk process`)](hq.md#written-processes-hk-process)
    - [Improvements HQ carries out (`hk improve`)](hq.md#improvements-hq-carries-out-hk-improve)
  - [Fleet rules for main sessions](hq.md#fleet-rules-for-main-sessions)
  - [Rules in force (`[[rules.repo]]`)](hq.md#rules-in-force-rulesrepo)

## [Automatic compact](compact.md)

  - [Automatic compact](compact.md#automatic-compact)

## [Plugin updates, dialogs and restarts](agent-operations.md)

  - [Plugin updates in running agents](agent-operations.md#plugin-updates-in-running-agents)
  - [Permission dialogs that stop agents (`[dialogs]`)](agent-operations.md#permission-dialogs-that-stop-agents-dialogs)
  - [Restarting an agent (`hk restart`)](agent-operations.md#restarting-an-agent-hk-restart)

## [CI view and weekly usage](ci-and-usage.md)

  - [CI at a glance (`hk ci view`)](ci-and-usage.md#ci-at-a-glance-hk-ci-view)
  - [Weekly usage per Claude profile (`hk usage`)](ci-and-usage.md#weekly-usage-per-claude-profile-hk-usage)

## [Messages, profile switch and handoff](messaging-and-handoff.md)

  - [Messages between agents (`hk inbox`)](messaging-and-handoff.md#messages-between-agents-hk-inbox)
  - [Switching profiles at the weekly limit (`hk switch`)](messaging-and-handoff.md#switching-profiles-at-the-weekly-limit-hk-switch)
  - [Moving agents to another session (`hk handoff`)](messaging-and-handoff.md#moving-agents-to-another-session-hk-handoff)
    - [Session crons across a new process](messaging-and-handoff.md#session-crons-across-a-new-process)

## [Priorities card and approver interface](priorities-and-approver.md)

  - [Priorities card (`hk priorities`)](priorities-and-approver.md#priorities-card-hk-priorities)
  - [Approver interface (signed orders)](priorities-and-approver.md#approver-interface-signed-orders)

## [Watches, idle watchdog, session crons, lane governor and heavy-lane lock](watches-and-watchdogs.md)

- [Watches](watches-and-watchdogs.md#watches)
- [Idle watchdog](watches-and-watchdogs.md#idle-watchdog)
- [Repo hygiene](watches-and-watchdogs.md#repo-hygiene)
- [Alarm bridge](watches-and-watchdogs.md#alarm-bridge)
  - [Alarm sources](watches-and-watchdogs.md#alarm-sources)
  - [Probes](watches-and-watchdogs.md#probes)
  - [Scheduled workflows](watches-and-watchdogs.md#scheduled-workflows)
  - [One incident, one wake](watches-and-watchdogs.md#one-incident-one-wake)
  - [When an alarm ends](watches-and-watchdogs.md#when-an-alarm-ends)
  - [Reaction to an alarm](watches-and-watchdogs.md#reaction-to-an-alarm)
  - [Delivery, rewake and escalation](watches-and-watchdogs.md#delivery-rewake-and-escalation)
  - [Baseline and backlog](watches-and-watchdogs.md#baseline-and-backlog)
  - [When GitHub or the disk fails](watches-and-watchdogs.md#when-github-or-the-disk-fails)
  - [Alarm log and commands (`hk alarms`)](watches-and-watchdogs.md#alarm-log-and-commands-hk-alarms)
- [Hook timeouts](watches-and-watchdogs.md#hook-timeouts)
- [Session crons after a compact](watches-and-watchdogs.md#session-crons-after-a-compact)
- [Lane governor](watches-and-watchdogs.md#lane-governor)
- [Heavy-lane lock](watches-and-watchdogs.md#heavy-lane-lock)
  - [Lane gates](watches-and-watchdogs.md#lane-gates)

## [Subagent model policy and message policy](subagent-and-message-policy.md)

- [Subagent model policy](subagent-and-message-policy.md#subagent-model-policy)
- [Message policy](subagent-and-message-policy.md#message-policy)

## [Agent definition catalog](agent-catalog.md)

- [Agent definition catalog](agent-catalog.md#agent-definition-catalog)

## [Review scope, judge, startup audit and quality signals](review-and-judge.md)

- [Review scope](review-and-judge.md#review-scope)
- [Judge](review-and-judge.md#judge)
- [Startup audit](review-and-judge.md#startup-audit)
- [Quality signals](review-and-judge.md#quality-signals)

## [Languages and plugins](languages-and-plugins.md)

- [Languages](languages-and-plugins.md#languages)
- [Plugins and add-ons](languages-and-plugins.md#plugins-and-add-ons)

## [Sync across machines and updates](sync-and-updates.md)

- [Sync across machines](sync-and-updates.md#sync-across-machines)
- [Updates](sync-and-updates.md#updates)

## [Troubleshooting and privacy](privacy-and-troubleshooting.md)

- [Troubleshooting](privacy-and-troubleshooting.md#troubleshooting)
- [Privacy](privacy-and-troubleshooting.md#privacy)

## [Development](development.md)

- [Development](development.md#development)
  - [Release archives](development.md#release-archives)

## [What each claim rests on](proofs.md)

- [What each claim rests on](proofs.md#what-each-claim-rests-on)
