<!--
SPDX-FileCopyrightText: 2026 Bogumił Wrona
SPDX-License-Identifier: MIT
-->

# Contributing to herdr-kit

Thank you for helping. Bug reports, fixes, documentation, translations of the message catalogues and new features are all
welcome. This page covers how to set up, what a pull request needs, the Developer Certificate of
Origin, adding a language, and contributions made with AI assistants.

By taking part you agree to follow the [Code of Conduct](CODE_OF_CONDUCT.md). Security problems go
through private reporting, not public issues: see [SECURITY.md](SECURITY.md).

## Set up

herdr-kit is Python 3.11+ with the standard library only, plus shell for the installer and the
Herdr plugin hook.

```sh
git clone <repository URL> herdr-kit && cd herdr-kit
sh install.sh --dev           # use this checkout (no auto-update)
python3 -m pytest -q          # tests use a fake herdr and never touch your real sessions
scripts/e2e.sh                # end-to-end scenarios in a container (Docker): a new computer each, real Herdr
                              # (it copies tracked files and untracked ones that are not ignored)
ruff check lib tests docs
shellcheck install.sh bin/herdr-kit plugin/hook.sh docs/demo/demo.sh
```

CI installs pytest and ruff with `pip install --require-hashes -r .github/ci-requirements.txt`: every package, with its
dependencies, is pinned by version and sha256 hash. To change a version, regenerate that file with the `uv pip compile
--generate-hashes` command in its header and commit the result; do not edit a hash by hand.

Layout: `bin/herdr-kit` (launcher), `lib/herdr_kit/` (all code), `plugin/` (Herdr plugin),
`templates/` (files copied to users), `tests/`, `docs/`.

## Pull requests

- One topic per pull request. Fill in the template (`.github/pull_request_template.md`); write "n/a"
  where an item does not apply.
- Add or update tests. Every CI check must be green. CI runs on Linux only: run `python3 -m pytest -q` on a
  Mac before opening a pull request that touches macOS-specific code (launchd, `sysctl`, BSD tools), and put
  the result line in the pull request.
- No new runtime dependency outside the Python standard library unless the pull request says why
  (licence, maintenance) and a maintainer agrees.
- Keep defaults neutral: follow [Rules for every pull request](#rules-for-every-pull-request) below.
- Commit messages and pull request descriptions say what changed and why, in plain English.
- Changes to what herdr-kit does to running sessions (compact, restart, plugin reloads) need a clear
  description of the new behaviour and a test that shows the old behaviour stays the default unless the
  change says otherwise. [docs/change-classes.md](docs/change-classes.md) explains how such changes
  are reviewed.

## Rules for every pull request

1. **No organisation, project, agent, session or people names** in default code, templates, the
   plugin or the installer. Checked by the guard.
2. **No personal or machine-specific paths** (`/Users/<name>`, `/home/<name>/`, `~/.claude_<x>`,
   private checkout paths). Checked by the guard.
3. **No internal decision ids** (`D-<n>`, `D-<n>.<m>`) in code, CLI output or templates. Describe
   the behaviour and its reason in your own words. Checked by the guard.
4. **English user-facing defaults.** Text sent to users or agents has an English default. Other
   languages come from a config key (for example `prepare_template`, `resume_template`) or a
   translation catalog (`lib/herdr_kit/locales/<language>.toml`, `docs/i18n.md`), never from a literal
   in code. The guard rejects Polish diacritics in `lib/`, `bin/` and `plugin/`, except in the
   non-English catalogs (the token's `exempt` pattern); `en.toml` stays English.
5. **Integration with a specific system is a parameter.** Marketplace, prechecks, launchd label,
   state dir and repository owner take a neutral default; the organisation's value goes in config.
   Add an extension point (config key, hook, command), not an `if org == ...` branch.
6. **Neutral examples** in docs and tests: `api`, `web`, `work`, `personal`, `example.com`,
   `~/.claude-work`.
7. **No secrets and no secret-store references** (password-manager URIs, vault or item names, tokens).
   Checked by the guard for the `op` URI scheme (token `secret-ref`).
8. **No personal e-mail addresses.** `example.com` and GitHub noreply addresses are fine. Checked by
   the guard.
9. **No new runtime dependency outside the Python standard library** without saying so in the PR
   (licence, maintenance).
10. **Commit messages and PR descriptions read as public**: what changed and why, without agent
    names or decision ids.
11. **The installer and the updater do not assume a private remote.** The source is a parameter.
12. **Working files stay out of git.** `research_notes/` and `reports/` are in `.gitignore`
    (checked by the guard).

**The guard.** `tests/test_public_ready.py` scans the files tracked by git in `lib/`, `bin/`, `plugin/`,
`templates/` and `install.sh` for the patterns of `tests/public_ready_tokens.toml` and fails on any match. The
allow-list `tests/public_ready_allow.toml` records old debt only: it is empty in a published tree, and new code never
gets an entry. CI also scans the tree for secrets with `gitleaks dir . --no-banner --redact`, using the rules of
`.gitleaks.toml`. Run that command before `pytest`, or after removing the `__pycache__` directories: `gitleaks dir` ignores
.gitignore, and the compiled test files carry the synthetic secrets of the test fixtures. The versions of `shellcheck`
and `gitleaks` are pinned in `.mise.toml`, and `mise.lock` holds the sha256 of each download. CI runs with
`MISE_LOCKED=1`, so a tool without a lock entry fails the install. After changing a pin, run `mise lock` over the `[tools]`
table and commit the new `mise.lock`. The checksums come from mise's own metadata, not from a file signed by the tool's
author. Anything specific to one team or machine belongs in a config key, a hook or an example.

## Licence of contributions and the Developer Certificate of Origin (DCO)

Contributions are accepted under the MIT licence of this repository (inbound = outbound). See
[LICENSE](LICENSE).

herdr-kit uses the [Developer Certificate of Origin 1.1](https://developercertificate.org/) instead of
a contributor licence agreement. By adding a `Signed-off-by` line to a commit you certify the
following, quoted verbatim from developercertificate.org:

```text
Developer Certificate of Origin
Version 1.1

Copyright (C) 2004, 2006 The Linux Foundation and its contributors.

Everyone is permitted to copy and distribute verbatim copies of this
license document, but changing it is not allowed.


Developer's Certificate of Origin 1.1

By making a contribution to this project, I certify that:

(a) The contribution was created in whole or in part by me and I
    have the right to submit it under the open source license
    indicated in the file; or

(b) The contribution is based upon previous work that, to the best
    of my knowledge, is covered under an appropriate open source
    license and I have the right under that license to submit that
    work with modifications, whether created in whole or in part
    by me, under the same open source license (unless I am
    permitted to submit under a different license), as indicated
    in the file; or

(c) The contribution was provided directly to me by some other
    person who certified (a), (b) or (c) and I have not modified
    it.

(d) I understand and agree that this project and the contribution
    are public and that a record of the contribution (including all
    personal information I submit with it, including my sign-off) is
    maintained indefinitely and may be redistributed consistent with
    this project or the open source license(s) involved.
```

Sign off every commit with `-s`:

```sh
git commit -s -m "Explain the change"
```

This adds a trailer with the name and e-mail address from your git configuration:

```
Signed-off-by: Jane Doe <jane@example.com>
```

Your name and e-mail in Signed-off-by become part of the public git history and cannot be removed
later, so use your GitHub noreply address (`git config user.email <id>+<login>@users.noreply.github.com`; the
number and login are on github.com/settings/emails). The `identity` check of CI rejects a pull request whose commits
carry any other address (author, committer, `Signed-off-by` or `Co-authored-by`). To enable the same check before
every push in your clone: `git config core.hooksPath scripts/githooks`.

To add a missing sign-off: `git commit --amend -s` for the last commit, or
`git rebase --signoff <base>` for several, then force-push your branch.

A workflow (`.github/workflows/dco.yml`) reports commits without a sign-off on each pull request. The
workflow itself is informational: it only warns and never fails, so it is not a required check. Whether
a separate DCO check (for example the DCO GitHub App) is required on `main` is the maintainers' setting
of the repository. Either way, a maintainer asks you to add a missing sign-off before merge.

## Adding a language

English is the source language for both the documentation and the texts herdr-kit sends to users and
agents. Other languages are translations of the message catalogues, and every one is welcome.

- **Documentation** is English only in this repository. Translated documents are planned for a
  documentation site (GitHub Pages), so a translated page is not a pull request today; open an issue if you
  want to help. Details: [docs/i18n.md](docs/i18n.md).
- **Messages** (prompts sent to agents and other user-facing texts): these come from message catalogs
  with English as the base and fallback, one file per language. Copy the English catalog, translate the
  human text, keep placeholders, protocol lines and commands exactly as they are, and run the tests.
  [docs/i18n.md](docs/i18n.md) describes the catalogs and their rules.
- Use an ISO 639-1 language code (`de`, `pl`), with a region only when it matters (`pt-BR`).
- A native speaker reviews a translation before merge, because agents act on these texts.

## AI-assisted contributions

Contributions written with an AI coding assistant are welcome on the same terms as any other:

- **You are the contributor.** You submit the change, you sign off with your own name, and the DCO
  applies to you: you certify you have the right to submit what the assistant produced. An assistant
  never adds a `Signed-off-by` line on a person's behalf.
- **Review it like your own code.** Do not submit text or code the assistant copied from a source
  whose licence does not allow it.
- Instructions for coding agents working in this repository are in `CLAUDE.md`.

## Reporting bugs and asking for features

Open an issue with what you ran, what you expected and what happened, plus the output of `hk doctor`
(remove anything private first). For a feature, describe the problem before the solution.
