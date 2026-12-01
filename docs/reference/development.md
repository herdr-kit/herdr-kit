<!--
SPDX-FileCopyrightText: 2026 Bogumił Wrona
SPDX-License-Identifier: MIT
-->

# Reference: Development

Part of the herdr-kit reference ([index](README.md)).

<!-- manual:begin -->
## Development

```sh
git clone git@github.com:herdr-kit/herdr-kit.git && cd herdr-kit
sh install.sh --dev           # use this checkout (no auto-update; update it with git)
python3 -m pytest             # tests use a fake herdr, never your real sessions
ruff check lib tests && shellcheck install.sh bin/herdr-kit plugin/hook.sh
```

Stdlib-only Python 3.11+, no dependencies. Layout: `bin/herdr-kit` (launcher), `lib/herdr_kit/`
(CLI, config, reconcile, plugin hooks, wizard, updater), `plugin/` (Herdr plugin manifest),
`templates/` (HQ instructions).

Release: bump `VERSION` and `version` in `plugin/herdr-plugin.toml`, add a `CHANGELOG.md` entry,
merge to main, then `git tag vX.Y.Z && git push --tags`. Installs on the stable channel pick it up
within a day.

### Release archives

`hk release build vX.Y.Z` writes `dist/herdr-kit-X.Y.Z.tar.gz` and adds its line to `dist/SHA256SUMS`.
It refuses a tag that is not on `origin/main` or whose `VERSION` does not match. The archive holds the
files tracked at the tag under `bin/`, `lib/`, `plugin/`, `templates/`, `docs/reference/`, plus `VERSION`, `README.md`,
`CHANGELOG.md`, `LICENSE`, `catalog.toml`, `install.sh` and a `RELEASE` file with the tag and commit. Tests, the rest of `docs/`,
`internal/`, `CLAUDE.md` and tooling files stay out. Entries are sorted, every file has the tag's commit time,
owner 0:0 and mode 644 or 755, and the gzip header has no name or time, so a rebuild gives the same bytes.

Pushing a tag `vX.Y.Z` that is on `main` runs `.github/workflows/release.yml`: tests, `hk release build`,
the keyless signature of `SHA256SUMS`, the provenance attestation and the upload to the GitHub Release of
the tag. `RELEASE` in the archive also records the GitHub `owner/name` of the `origin` remote it was built
from, so a rebuild for comparison needs a clone of the same repository.

The releases of the public repository are published as GitHub Releases, with no package registry: each has the archive,
`SHA256SUMS`, its cosign bundle and the build provenance attestation. Signing is keyless: Sigstore cosign from the release
workflow, plus a build provenance attestation (see [Verifying a release](install.md#verifying-a-release) and
[docs/releases.md](../releases.md)).

Follow-up: a `pyproject.toml` with a console script, so that `uv tool install` or `pipx install` works.
It is left out for now because herdr-kit finds its `VERSION`, `plugin/`, `templates/` and launcher next
to `lib/`, which an installed package would not have without changing how those files are located.

---

herdr-kit is a personal project of its author.

herdr-kit is an independent project. It is not affiliated with, endorsed by, or sponsored by Herdr, Inc. or
Anthropic PBC. Herdr, Claude and Claude Code are names of their respective owners and are used here only to
describe compatibility.
