<!--
SPDX-FileCopyrightText: 2026 Bogumił Wrona
SPDX-License-Identifier: MIT
-->

# Security policy

## Reporting a vulnerability

Please report security problems privately, not in a public issue, pull request or discussion.

Use GitHub's private vulnerability reporting: open the repository's **Security** tab and choose
**Report a vulnerability** (GitHub Security Advisories). Only the maintainers see the report. This
is the only reporting channel; there is no security e-mail address.

Include what you found, how to reproduce it, the herdr-kit version (`hk version` or the `VERSION`
file) and the operating system. Remove secrets, tokens and personal data from logs before you attach
them.

We aim to acknowledge a report within 14 days, to assess it, and for a confirmed problem to publish a
fix in a new release, coordinated with you. These are aims, not a service-level agreement. Reporters
are credited in the advisory unless they prefer not to be named. There is no bug bounty.

## Supported versions

Only the latest release receives security fixes.

## Scope

herdr-kit runs on your machine with your permissions. It starts and controls terminal sessions and the
coding agents in them, writes config and state files, and can send prompts to running agents. Problems
that let another user, a project file or a remote party make herdr-kit do any of this without your
consent are in scope, as are problems in the installer, the updater and release verification.
