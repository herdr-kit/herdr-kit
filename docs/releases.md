<!--
SPDX-FileCopyrightText: 2026 Bogumił Wrona
SPDX-License-Identifier: MIT
-->

# Releases

How a herdr-kit release becomes downloadable files, and what an installer checks. User-facing steps are in the
docs/reference/install.md ("Install from a release archive", "Verifying a release").

## Pipeline

1. A pull request bumps `VERSION`, `plugin/herdr-plugin.toml` and `CHANGELOG.md`, and is merged to `main` after
   green CI and review.
2. The maintainer tags that commit `vX.Y.Z` and pushes the tag.
3. `.github/workflows/release.yml` runs for the tag (and only for tags `v*.*.*`, so it adds no pull-request
   check). It:
   - runs the test suite in a job of its own with read-only permissions (it installs pytest from the package
     index, so it never runs in the job that signs);
   - then, in the `release` job: refuses a tag that is not `vX.Y.Z` or whose commit is not on `main`;
   - installs nothing from a package index and runs only this repository's stdlib code and pinned actions;
   - runs `hk release build vX.Y.Z --out dist` (reproducible archive and `SHA256SUMS`; it checks again that
     the tag is on `origin/main` and that `VERSION` matches);
   - signs `dist/SHA256SUMS` with `cosign sign-blob --yes --bundle dist/SHA256SUMS.sigstore.json` in keyless
     mode and verifies the result with the same identity an installer uses;
   - records a build provenance attestation for the archive (`actions/attest-build-provenance`);
   - uploads the archive, `SHA256SUMS` and `SHA256SUMS.sigstore.json` to the GitHub Release of the tag. A
     published file is never replaced: if the release already has an archive or `SHA256SUMS`, the rebuilt
     bytes must be identical (checked before signing) or the run fails; a re-run only adds missing files.
     So when an earlier run left `SHA256SUMS` without a bundle (for example it failed after the upload began) and
     the rebuilt bytes are identical, a re-run adds the bundle.

## Signing model

- **Keyless.** Fulcio issues a certificate for the workflow's GitHub OIDC token (issuer
  `https://token.actions.githubusercontent.com`) that lives for minutes; the signature and its certificate go into
  the Rekor transparency log. No private key exists, so there is none to store, rotate or leak, and there is no
  GPG or minisign key either.
- **Identity.** A release signature is valid only for the certificate identity
  `https://github.com/<owner>/<name>/.github/workflows/release.yml@refs/tags/vX.Y.Z`, with workflow repository
  `<owner>/<name>`, ref `refs/tags/vX.Y.Z` and trigger `push`. Changing the workflow's file name or moving the
  repository changes the identity: installers then need `[release] repository` (and a release of herdr-kit
  that knows the new path) before they accept new signatures.
- **What is signed.** `SHA256SUMS`, not the archive itself: the archive is trusted through its line in the
  verified `SHA256SUMS`. The provenance attestation covers the archive directly; check it with
  `gh attestation verify herdr-kit-X.Y.Z.tar.gz --repo <owner>/<name>`.
- **Workflow hardening.** Permissions are `{}` at the top, `contents: read` for the `test` job and only
  `contents: write`, `id-token: write` and `attestations: write` for the `release` job, which needs `test` and
  checks out without persisted credentials; every action is pinned to a full commit sha with its version in a comment;
  the tag reaches scripts through an environment variable, never through `${{ }}` inside a script.

## Installer policy

`hk compact install --release-file` checks the bundle with `cosign verify-blob` when both are there, then the
archive against the verified checksums. cosign runs in a private temporary directory, never the caller's; a
cosign that is on `PATH` but does not run stops the install (`cosign did not run (...)`) whatever the policy says. `[release] require_signature` decides what a missing bundle or a
missing cosign means. It is `false` (the default today): an archive with no bundle, or an install without cosign, goes
through and says so (`not signed (no bundle)`, `signature not checked (cosign not installed)`), which is a downgrade to an
unsigned archive for anyone who can swap the archive and its `SHA256SUMS`. So set `require_signature = true` on every machine
that installs releases, once the first signed release is installed and cosign is on `PATH`. The default is meant to become
`true` in a later release, as a change of default announced in the changelog; no release has changed that default yet.
`[release] repository` names whose release workflow must have signed; by
default it is the repository the running release was built from. It is a config value and not a constant in
the code, so the repository can move without a code change.
