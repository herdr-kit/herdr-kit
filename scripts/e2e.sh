#!/bin/sh
# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

# End-to-end scenarios in a throwaway container (tests/e2e): the working tree as it is (tracked files and new ones
# not ignored), real Herdr and mise, a new HOME per scenario, zsh and bash. Arguments go to pytest, e.g.
#   scripts/e2e.sh -k mise
set -eu
root=$(cd "$(dirname "$0")/.." && pwd)
image=${HERDR_KIT_E2E_IMAGE:-herdr-kit-e2e}
command -v docker >/dev/null 2>&1 || { echo "e2e: docker is required" >&2; exit 2; }
docker build --quiet --tag "$image" "$root/tests/e2e" >/dev/null
# The archive goes to the container on stdin, not as a bind mount: on some CI runners the docker daemon does not see
# the runner's temporary files (a runner in a container, or a service with a private /tmp).
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
tar=$work/src.tar
python3 - "$root" "$tar" <<'PY'
import subprocess, sys, tarfile
root, out = sys.argv[1], sys.argv[2]
files = subprocess.run(["git", "-C", root, "ls-files", "-co", "--exclude-standard", "-z"],
                       capture_output=True, check=True).stdout.decode().split("\0")
with tarfile.open(out, "w") as t:
    for f in filter(None, files):
        if not f.startswith("~"):            # a folder named "~" is a stray, never part of the tree
            try:
                t.add(f"{root}/{f}", arcname=f, recursive=False)
            except FileNotFoundError:        # deleted in the working tree
                pass
PY
docker run --rm --interactive "$image" sh -c \
    'mkdir -p /tmp/src && tar -xf - -C /tmp/src && cd /tmp/src &&
     HERDR_KIT_E2E=1 exec python3 -m pytest -q -p no:cacheprovider tests/e2e "$@" </dev/null' sh "$@" < "$tar"
