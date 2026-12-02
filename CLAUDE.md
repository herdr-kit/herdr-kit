# herdr-kit: notes for coding agents

This file is for AI coding agents (Claude Code and others) working on herdr-kit. People start with
`CONTRIBUTING.md`; everything here also holds for them.

## The project

- herdr-kit sets up [Herdr](https://herdr.dev) sessions and workspaces from one small config file.
  The command is `hk` (`bin/herdr-kit`).
- Python 3.11+, standard library only. Do not add a runtime dependency; if one seems unavoidable,
  stop and say so in the pull request (licence, maintenance).
- Layout: `bin/` (launcher), `lib/herdr_kit/` (all code), `plugin/` (Herdr plugin), `templates/`
  (files copied to users), `tests/` (pytest, with a fake `herdr`), `docs/` (English
  only; see `docs/i18n.md`).

## Before you send a change

```sh
python3 -m pytest -q          # never talks to a real Herdr; tests use tests/fake_herdr.py
ruff check lib tests docs
shellcheck install.sh bin/herdr-kit plugin/hook.sh
```

- Every commit carries a `Signed-off-by:` line from the person who submits it (`git commit -s`, see
  `CONTRIBUTING.md`). An agent never signs off on a person's behalf: leave the sign-off to them.
- Say in the pull request that the change was made with an AI assistant and what you checked by hand.

## Rules that keep the tree neutral

The public-ready guard (`tests/test_public_ready.py`, rules in `CONTRIBUTING.md`) fails on
organisation, agent, session or people names, personal paths, secret-store references, personal
e-mail addresses and non-English literals in code. In short:

- Defaults are neutral and in English. Anything specific to one team or machine is a config key, a
  hook or an example, never a literal or an `if` on a name.
- Text shown to users or sent to agents has an English default. Other languages come from message
  catalogues or config templates, never from a literal in code.
- Examples use neutral names: `api`, `web`, `work`, `personal`, `example.com`, `~/.claude-work`.
- Commit messages and pull requests say what changed and why, in plain English.

## Behaviour towards running sessions

herdr-kit can act on other people's running agents (compact, restart, plugin reloads). Treat any
change to what it does to a running session, or when, as a behaviour change: describe it in the pull
request, keep the old behaviour as the default unless the change says otherwise, and add a test that
shows both.
