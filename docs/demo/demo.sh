#!/bin/sh
# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

# The demo: a transcript of real hk commands, run in a throwaway home.
#
#   sh docs/demo/demo.sh
#
# Every command below runs for real, through bin/herdr-kit (set HK to name another launcher), with `env -i` and
# only PATH, a HOME inside a folder this script creates and removes, PYTHONDONTWRITEBYTECODE=1 (so that the run
# leaves no .pyc files in the folder it runs from) and, when it is set, LD_LIBRARY_PATH (a shared Python needs it): your
# own configuration, state, sessions and Herdr are never read or written. No Herdr server, no network, no gh. Only the output is rewritten:
# awk shows the throwaway home, taken as a literal string, as ~; sed shows a message id as <id> and a time as <time>.
set -eu

HERE=$(cd "$(dirname "$0")" && pwd)
HK=${HK:-$HERE/../../bin/herdr-kit}

WORK=$(mktemp -d)
trap 'rm -rf "${WORK:?}"' EXIT
trap 'exit 1' HUP INT TERM
# The folder as hk sees it (a temporary folder may sit behind a symbolic link).
WORK=$(cd "$WORK" && pwd -P)
mkdir -p "$WORK/demo-home/code/api"
: >"$WORK/transcript"

# Prints "$ hk <typed>" as a reader would type it, then runs the real arguments that follow.
run() {
  typed=$1
  shift
  printf '$ hk %s\n' "$typed" >>"$WORK/transcript"
  if ! (cd "$WORK/demo-home" && env -i PATH="$PATH" HOME="$WORK/demo-home" PYTHONDONTWRITEBYTECODE=1 ${LD_LIBRARY_PATH:+LD_LIBRARY_PATH="$LD_LIBRARY_PATH"} "$HK" "$@") >>"$WORK/transcript" 2>&1; then
    cat "$WORK/transcript" >&2
    echo "demo: hk $typed failed" >&2
    exit 1
  fi
}

env -i PATH="$PATH" HOME="$WORK/demo-home" git init -q "$WORK/demo-home/code/api"

run 'add ~/code/api --name api' add "$WORK/demo-home/code/api" --name api
run 'projects' projects
run 'inbox send default/api --from me --queue "PR 12 merged at 14:05"' \
  inbox send default/api --from me --queue "PR 12 merged at 14:05"
run 'inbox list' inbox list
run 'inbox read --as default/api' inbox read --as default/api

# The home goes to awk through the environment (-v would read backslashes as escapes) and is found with index(), not with
# a pattern: whatever the name of the temporary folder holds, it is only text. A file between awk and sed, not a pipe:
# a pipe would hide a failing awk from `set -e`.
DEMO_HOME="$WORK/demo-home" awk '
{
  rest = $0
  shown = ""
  while (at = index(rest, ENVIRON["DEMO_HOME"])) {
    shown = shown substr(rest, 1, at - 1) "~"
    rest = substr(rest, at + length(ENVIRON["DEMO_HOME"]))
  }
  print shown rest
}' "$WORK/transcript" >"$WORK/shown"
sed \
  -e 's/[0-9]\{10,\}-[0-9a-f]\{6\}/<id>/g' \
  -e 's/[0-9]\{4\}-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]\(\.[0-9]*\)\{0,1\}Z/<time>/g' \
  -e 's/[0-9]\{4\}-[0-9][0-9]-[0-9][0-9]T[0-9][0-9]:[0-9][0-9]:[0-9][0-9]\(\.[0-9]*\)\{0,1\}[+-][0-9][0-9]:[0-9][0-9]/<time>/g' \
  "$WORK/shown"
