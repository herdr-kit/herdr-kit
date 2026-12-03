<!--
SPDX-FileCopyrightText: 2026 Bogumił Wrona
SPDX-License-Identifier: MIT
-->

# Reference: Install

Part of the herdr-kit reference ([index](README.md)).

<!-- manual:begin -->
## Install

Requirements: macOS or Linux, git, Python 3.11+ (the installer tells you how to get it). Herdr is installed for you if missing.

```sh
curl -fsSL https://raw.githubusercontent.com/herdr-kit/herdr-kit/main/install.sh | sh
```

The command needs neither `gh` nor an SSH key (the installer clones over HTTPS first). Where nobody can be asked
(`--yes`, or no terminal), the SSH try runs with `BatchMode=yes` and fails instead of prompting (an SSH program named
only by `GIT_SSH` is run as it is); if both tries fail, the installer also prints the reason of the HTTPS try.

If Herdr is not installed yet, the installer asks on your terminal before it installs it; where there is no terminal to
ask on (CI, a script, an ssh command without a tty) it stops with "re-run with --yes". Replace the final `sh` of the
command above by `sh -s -- --yes` then: it installs Herdr and takes every default of the wizard. With Herdr already
there, an install without a terminal goes on and runs `init --yes`, which on a new machine writes a config of the
defaults (no projects; the recommended add-ons; with Claude Code, a session per profile when it finds several, and the
compact service in dry run) and sets the machine up without asking: it links the Herdr plugin, installs the add-ons,
writes the shortcuts and the shell hook in your rc file and, where they apply, installs Herdr's agent integration and
that service.

For a private repository, or a machine where `gh` is signed in, use the GitHub CLI instead:

```sh
gh api repos/herdr-kit/herdr-kit/contents/install.sh -H "Accept: application/vnd.github.raw" | sh
```

No GitHub CLI? Clone with SSH and run the installer from the clone:

```sh
git clone git@github.com:herdr-kit/herdr-kit.git ~/.local/share/herdr-kit && sh ~/.local/share/herdr-kit/install.sh
```

The installer checks the requirements, puts herdr-kit in `~/.local/share/herdr-kit`, and starts the
setup wizard. Every question has a sensible default, so pressing Enter all the way is fine. Open a
new terminal afterwards. Re-running the installer is safe.

### Install from a release archive (no git)

A release archive `herdr-kit-X.Y.Z.tar.gz` holds only what herdr-kit needs to run (no tests or project
documents; the reference in `docs/reference/` is included) and comes with a `SHA256SUMS` file. Building one is reproducible: the same tag gives the same
bytes, so anyone can rebuild it and compare the checksum. Neither git nor access to the source repository
is needed to install it.

```sh
# 1. Verify the signature and the checksum (see Verifying a release below; Linux: sha256sum -c SHA256SUMS)
shasum -a 256 -c SHA256SUMS --ignore-missing      # must print "herdr-kit-X.Y.Z.tar.gz: OK"

# 2. Unpack and install the command from the unpacked folder (no auto-update, no git needed)
mkdir -p ~/.local/share/herdr-kit-releases && tar -xzf herdr-kit-X.Y.Z.tar.gz -C ~/.local/share/herdr-kit-releases
sh ~/.local/share/herdr-kit-releases/herdr-kit-X.Y.Z/install.sh --in-place

# 3. Optional: run the compact daemon from the same archive (checked again before it is unpacked)
hk compact install --release-file ./herdr-kit-X.Y.Z.tar.gz            # SHA256SUMS (+ its bundle) next to it
hk compact install --release-file ./herdr-kit-X.Y.Z.tar.gz --sha256 <hex>
hk compact install --release-file ./herdr-kit-X.Y.Z.tar.gz --bundle ./SHA256SUMS.sigstore.json
```

`--release-file` refuses an archive whose checksum does not match or is missing, a signature that does
not verify, an archive with entries outside its `herdr-kit-X.Y.Z/` folder, and an existing
`releases/vX.Y.Z` folder with different files (it never overwrites one). `releases/current` points at the
active release, and the compact log records the version, commit and archive checksum.

### Verifying a release

Each release on GitHub has three files: `herdr-kit-X.Y.Z.tar.gz`, `SHA256SUMS` and
`SHA256SUMS.sigstore.json`. The release workflow (`.github/workflows/release.yml`) builds them from a
version tag on `main` and signs `SHA256SUMS` with [Sigstore cosign](https://docs.sigstore.dev/) in
keyless mode: the signing certificate is issued for the workflow's GitHub OIDC identity and lives for
minutes, so there is no private key to keep or leak. The bundle holds the signature, the certificate and
the transparency-log proof. The workflow also records a build provenance attestation for the archive.

Check by hand (cosign 2.4 or newer; `OWNER/REPO` is the repository you install from):

```sh
TAG=vX.Y.Z REPO=OWNER/REPO
cosign verify-blob --bundle SHA256SUMS.sigstore.json \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com \
  --certificate-identity-regexp "^https://github\.com/$REPO/\.github/workflows/release\.yml@refs/tags/$TAG\$" \
  --certificate-github-workflow-repository "$REPO" \
  --certificate-github-workflow-ref "refs/tags/$TAG" \
  --certificate-github-workflow-trigger push \
  SHA256SUMS                                        # must print "Verified OK"
shasum -a 256 -c SHA256SUMS --ignore-missing        # then the archive against the verified checksums
gh attestation verify herdr-kit-X.Y.Z.tar.gz --repo "$REPO"   # optional: the build provenance
```

(Write the dots of `OWNER/REPO` as `\.` in the regexp if it has any.) The identity pins the release
workflow of that repository, run for exactly that tag: a signature made by another workflow, another
repository or for another tag does not verify.

`hk compact install --release-file` does the same on its own. When `SHA256SUMS.sigstore.json` is next to
the archive (or `--bundle <path>` names it) and `cosign` is on `PATH`, it checks the signature first, on a
private copy of `SHA256SUMS`, and then compares the archive with those verified checksums (and with
`--sha256` when given). A bundle that is present and does not verify always stops the install. What
happens without a bundle or without cosign is a policy in your config:

```toml
[release]
# repository = "owner/name"   # whose release workflow must have signed; default: the repository the running
                              # release was built from (its RELEASE file), else this checkout's origin remote
require_signature = false     # true: a missing bundle or a missing cosign is an error
```

With `require_signature = false` (the default today) the install goes on and says so: `not signed (no
bundle)` or `signature not checked (cosign not installed)`. That default is a downgrade risk: whoever can
swap the archive and its `SHA256SUMS` can also leave the bundle out, and the install then succeeds on the
checksum alone. So, as the rollout step: once the first signed release is installed and `cosign` is on
`PATH`, set `require_signature = true` on every machine that installs releases. The default is meant
to become `true` in a later release, as a change of default announced in the changelog, with an explicit key
for anyone who needs the old behaviour; no release has changed that default yet. The repository is never
taken from the archive being installed, since an archive could then name its own signer. `[release]` exists since the release that
adds signatures; older releases ignore the section, so the key can be written before or after the
upgrade. A project file or an include cannot set it.

cosign runs in a private temporary directory, not in the directory you call `hk` from, so a tool
manager's shim (mise, asdf) does not pick up that directory's configuration. When a bundle is present
and `cosign` is on `PATH` but does not run (it exits with an error that is not a verification failure,
or cannot be started), the install stops with `cosign did not run (...)`, whatever `require_signature`
says: a broken `PATH` must not turn a bundle into an unchecked install. `the signature ... does not
verify` is reserved for cosign having run and rejected the signature. cosign must be on `PATH` outside a
tool manager, or have its version set globally there: a mise or asdf shim without a global version ends
with `cosign did not run` and the install stops.

- **Update**: an unpacked release does not update itself (`hk update` says what to do). Unpack the
  newer archive and run its `install.sh --in-place`; for the daemon, `hk compact install --release-file`
  with the newer archive. The shell hook names the folder of the herdr-kit that wrote it: from 0.66.5,
  `install.sh --in-place` asks to point it at the new folder (the default is yes, also with `--yes` or
  without a terminal), and a new terminal then uses that folder. From 0.66.6 only the command of its
  `shell-init` line changes and the other lines of the block stay; `hk doctor` warns about a hook that
  runs another folder.
- **Rollback**: `hk compact install --release-file` with the older archive (its folder is reused if it
  is still there), and `install.sh --in-place` from the older unpacked folder for the command. An
  `install.sh --in-place` of 0.66.4 or older does not rewrite the shell hook: first delete the lines from
  `# >>> herdr-kit >>>` to `# <<< herdr-kit <<<` in your shell rc file, then run it from a terminal, and
  open a new terminal.

The installer's source is a parameter: `HERDR_KIT_REPO=<owner>/<name>` for another GitHub repository,
or `HERDR_KIT_SOURCE=<git URL or path>` for any git remote, for example a mirror.

### Links in these pages

The README's list of documents and some links in these pages point at files of the repository. These links are for a checkout of the
repository. Of `docs/`, a release archive carries only `docs/reference/`, so the links to `docs/context-records.md`,
`docs/change-classes.md`, `docs/releases.md`, `docs/i18n.md` and `CONTRIBUTING.md` do not resolve there.
The picture at the top of the README (`docs/demo/demo.svg`) is not in an archive either; the same output is in the text under it.
