<!--
SPDX-FileCopyrightText: 2026 Bogumił Wrona
SPDX-License-Identifier: MIT
-->

# Reference: Languages and plugins

Part of the herdr-kit reference ([index](README.md)).

<!-- manual:begin -->
## Languages

English is the base language. Polish is the first additional one. `[ui] language` in your own config
picks the catalog:

```toml
[ui]
language = "pl"           # default "en"
```

What it covers today: the prompts herdr-kit sends to agents (the compact prepare and resume requests, the
restart prepare, resume and resume-tail requests, the name of the background-tasks section the state file
must have, and the default restart reason). CLI output, `hk doctor` and error messages are English in every
language for now.

The documents (this README and the pages in `docs/`) are English only. Translated documents are planned for
GitHub Pages; the catalogs are what exists in other languages today.

- The catalogs are `lib/herdr_kit/locales/<language>.toml`, keyed by stable message ids. `en.toml` has every
  message; a catalog that lacks one shows it in English, and `hk doctor` warns (`language`).
- Release archives ship the catalogs (`lib/` is in every archive). If a release has broken locales, roll back
  to the previous one: `install.sh --in-place` from the previous unpacked release (or the installer at the
  previous tag) for the command, and `hk compact install --release-file` with the previous archive for the daemon.
  If the previous release is 0.66.4 or older, follow the [Rollback bullet in Install](install.md#verifying-a-release),
  since its `install.sh --in-place` does not rewrite the shell hook.
- An unknown language is a config error that lists the available ones.
- Template keys you set yourself (`[compact] prepare_template`, `resume_template`, `[[compact.rule]]` ones,
  `[restart] *_template`, `state_section`) win over the catalog in every language.
- Protocol lines are the same in every language: `READY-FOR-COMPACT`, `DEFER-COMPACT`, `READY-FOR-RESTART`,
  `DEFER-RESTART`, `RESUMED`, their `key=` names, and the commands the prompts quote. herdr-kit reads them
  back from the agent's answer; only the human text around them is translated.
- `[ui]` is a key of your own file. An include file or the machine file cannot set it, and a project's
  `.herdr/` files cannot either: the language decides the text sent to running agents.

**Rollout order for `[ui] language`** (unlike `[activate]` and `[restart]` above): a release before the
catalogs ignores the `[ui]` section, and the first release with catalogs sends English prompts when the
section is missing. To keep a non-English language without an English gap, write `[ui] language` into the
config first (back it up; `hk doctor`), then install the release. To roll back: install the previous release
first (it ignores the key), then remove the key if you want.

**Adding a language** (pull requests welcome, also AI-assisted translations reviewed by a native speaker):
copy `en.toml` to `<code>.toml` (an ISO 639-1 code such as `de`, or `pt-BR`), translate the human text,
keep every `{placeholder}` and protocol line, run `python3 -m pytest -q tests/test_i18n.py`, and open a pull
request. Details: [docs/i18n.md](../i18n.md).

## Plugins and add-ons

herdr-kit ships a catalog of tested Herdr add-ons ([catalog.toml](../../catalog.toml)), each pinned to a
version and bound to shortcuts. The wizard offers the recommended ones; manage them later with:

```sh
hk plugins                         # catalog with status: ✓ ok, ✗ missing, ↑ upgrade available, ! needs a tool
hk plugins add herdr-file-viewer   # install + shortcuts ("recommended" adds all recommended)
hk plugins remove lazygit          # uninstall + drop its shortcuts
hk plugins sync                    # install what is missing, upgrade what is behind the catalog
```

| Add-on | Shortcuts | What it is |
| --- | --- | --- |
| `herdr-sidebar` | `prefix+shift+e` / `s` / `o` | VS Code-like sidebar: explorer, search, source control |
| `herdr-file-viewer` | `prefix+f`, `prefix+shift+f` | git-aware file viewer in a split or a tab |
| `lazygit` | `prefix+shift+l` | lazygit popup in the active pane's folder (needs `lazygit`) |

The choice lives in your config, so another computer gets the same set from the same file:

```toml
[plugins]
install = ["herdr-sidebar", "herdr-file-viewer", "lazygit"]   # or ["recommended"]

# Your own plugin, same fields as the catalog (id must be the plugin's Herdr id):
[[plugin]]
id = "my-plugin"
source = "owner/repo/subdir"
ref = "v1.2.0"
keys = [{ key = "prefix+m", action = "open", description = "my plugin" }]
```

A shortcut whose key you already bound yourself in Herdr's config is left alone (the managed block
says so in a comment). To share a plugin with everyone, add it to `catalog.toml` in a pull request.
Bumping its `ref` there upgrades every install on the next update.

