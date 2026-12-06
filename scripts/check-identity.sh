#!/bin/sh
# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

# Every e-mail address that goes into the public history must be a GitHub noreply address: the author and the
# committer of a commit, the address in a Signed-off-by or Co-authored-by trailer, and the tagger of an annotated
# tag. A commit made with a private address cannot be removed from a public repository afterwards without
# rewriting its history, so the check runs before the push (a pre-push hook) and again in CI.
#
#   scripts/check-identity.sh range <rev-list arguments>   commits in a range, e.g. origin/main..HEAD
#   scripts/check-identity.sh tags                         the tagger of every annotated tag
#   scripts/check-identity.sh pre-push <remote> <url>      git's pre-push protocol on stdin (scripts/githooks/pre-push)
#
# Allowed: <id>+<login>@users.noreply.github.com, <login>@users.noreply.github.com (a bot login ends in [bot]) and
# noreply@github.com. Exit 0: all clean; 1: an address is not allowed (each one is named on stderr); 2: usage.
set -eu

allowed='^([0-9A-Za-z+._-]+(\[bot\])?@users\.noreply\.github\.com|noreply@github\.com)$'
zero=0000000000000000000000000000000000000000
bad=0
list=$(mktemp)
trap 'rm -f "$list" "$list.t"' EXIT

usage() {
  echo "usage: check-identity.sh range <rev-list arguments> | tags | pre-push <remote> <url>" >&2
  exit 2
}

# check_email <what> <where> <address>
check_email() {
  if ! printf '%s\n' "$3" | grep -Eq "$allowed"; then
    echo "identity: $1 $3 in $2 is not a GitHub noreply address" >&2
    bad=1
  fi
}

# check_commits <rev-list arguments>: author, committer and trailers of every commit they name.
check_commits() {
  git rev-list "$@" > "$list"
  while read -r c; do
    short=$(printf '%s' "$c" | cut -c1-12)
    check_email author "commit $short" "$(git log -1 --format=%ae "$c")"
    check_email committer "commit $short" "$(git log -1 --format=%ce "$c")"
    git log -1 --format=%B "$c" | git interpret-trailers --only-trailers --parse \
      | grep -Ei '^(signed-off-by|co-authored-by):.*<[^>]*>' \
      | sed -n 's/^\([^:]*\):.*<\([^>]*\)>.*/\1 \2/p' > "$list.t" || true
    while read -r key addr; do
      check_email "$key trailer" "commit $short" "$addr"
    done < "$list.t"
    rm -f "$list.t"
  done < "$list"
}

# check_tag_object <name> <object>: the tagger of an annotated tag object (a lightweight tag has none).
check_tag_object() {
  [ "$(git cat-file -t "$2" 2>/dev/null || true)" = tag ] || return 0
  addr=$(git cat-file -p "$2" | sed -n 's/^tagger .*<\(.*\)>.*/\1/p' | head -n 1)
  [ -n "$addr" ] || return 0
  check_email tagger "tag $1" "$addr"
}

mode=${1:-}
[ -n "$mode" ] || usage
shift
case "$mode" in
  range)
    [ "$#" -gt 0 ] || usage
    check_commits "$@"
    ;;
  tags)
    git for-each-ref --format='%(refname:strip=2) %(objectname)' refs/tags > "$list"
    while read -r name obj; do
      check_tag_object "$name" "$obj"
    done < "$list"
    ;;
  pre-push)
    [ "$#" -ge 1 ] || usage
    remote=$1
    while read -r lref lsha _rref _rsha; do
      [ "$lsha" != "$zero" ] || continue
      case "$lref" in
        refs/tags/*) check_tag_object "${lref#refs/tags/}" "$lsha" ;;
      esac
      # Commits no ref of the remote has yet: all that this push would publish.
      check_commits "$lsha" --not --remotes="$remote"
    done
    ;;
  *) usage ;;
esac

if [ "$bad" -ne 0 ]; then
  echo "identity: use your GitHub noreply address (git config user.email <id>+<login>@users.noreply.github.com) and amend or rebase the commits above." >&2
  exit 1
fi
