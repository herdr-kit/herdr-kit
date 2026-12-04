#!/bin/sh
# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

# herdr-kit installer. Safe to re-run (it updates an existing install).
#
#   curl -fsSL https://raw.githubusercontent.com/herdr-kit/herdr-kit/main/install.sh | sh
#   gh api repos/herdr-kit/herdr-kit/contents/install.sh -H "Accept: application/vnd.github.raw" | sh
#   sh install.sh --dev        # use this checkout in place (for working on herdr-kit; no auto-update)
#   sh install.sh --in-place   # use this folder in place: a checkout or an unpacked release archive (no git needed)
#   sh install.sh --yes        # accept all defaults, no questions
#
# Environment: HERDR_KIT_DIR (install folder, default ~/.local/share/herdr-kit),
#              HERDR_KIT_REPO (GitHub owner/name, default herdr-kit/herdr-kit),
#              HERDR_KIT_SOURCE (any git URL or path to clone instead, e.g. a mirror; overrides HERDR_KIT_REPO).
set -eu

REPO=${HERDR_KIT_REPO:-herdr-kit/herdr-kit}
SOURCE=${HERDR_KIT_SOURCE:-}
DIR=${HERDR_KIT_DIR:-$HOME/.local/share/herdr-kit}
BIN=$HOME/.local/bin
DEV=0
YES=0
for arg in "$@"; do
  case $arg in
    --dev|--in-place) DEV=1 ;;
    --yes|-y) YES=1 ;;
    -h|--help) sed -n '5,15p' "$0"; exit 0 ;;
    *) echo "unknown option: $arg" >&2; exit 2 ;;
  esac
done

if [ -t 1 ]; then B=$(printf '\033[1m'); G=$(printf '\033[32m'); Y=$(printf '\033[33m'); R=$(printf '\033[31m'); N=$(printf '\033[0m'); else B='' G='' Y='' R='' N=''; fi
say() { printf '%s\n' "$*"; }
ok() { say "  ${G}✓${N} $*"; }
warn() { say "  ${Y}!${N} $*"; }
die() { say "  ${R}✗${N} $*" >&2; exit 1; }
# Questions read from the terminal even when this script is piped into sh. --yes takes the default;
# with no terminal to ask on, the answer is the third argument (default: the default).
ask() {  # ask "question" default(y/n) [answer-without-terminal(y/n)]
  if [ "$YES" = 1 ]; then [ "$2" = y ]; return; fi
  if ! (: </dev/tty) 2>/dev/null; then [ "${3:-$2}" = y ]; return; fi
  if [ "$2" = y ]; then hint="Y/n"; else hint="y/N"; fi
  printf '%s?%s %s (%s) ' "$B" "$N" "$1" "$hint" >/dev/tty
  read -r ans </dev/tty || ans=
  case ${ans:-$2} in [Yy]*) return 0 ;; *) return 1 ;; esac
}

say "${B}herdr-kit installer${N}"
case $(uname -s) in Darwin|Linux) ;; *) die "herdr-kit supports macOS and Linux" ;; esac
export PATH="$BIN:$PATH"

# 1. Requirements -----------------------------------------------------------------------------------
if [ "$DEV" = 0 ]; then
  command -v git >/dev/null 2>&1 || die "git is required (macOS: xcode-select --install; Linux: install git)"
  ok "git"
fi

PY=
for p in python3 python3.14 python3.13 python3.12 python3.11; do
  if command -v "$p" >/dev/null 2>&1 && "$p" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then PY=$p; break; fi
done
if [ -z "$PY" ]; then
  if [ "$(uname -s)" = Darwin ]; then hint="brew install python@3.12"; else hint="sudo apt install python3.12  (or: mise use -g python@3.12)"; fi
  die "Python 3.11+ is required: $hint"
fi
ok "python ($($PY -c 'import platform; print(platform.python_version())'))"

if ! command -v herdr >/dev/null 2>&1; then
  # Running a script from the network needs a yes: asked on the terminal, or --yes; never without either.
  if ask "Herdr is not installed. Install it now (curl -fsSL https://herdr.dev/install.sh | sh)" y n; then
    curl -fsSL https://herdr.dev/install.sh | sh
    command -v herdr >/dev/null 2>&1 || die "herdr still not on PATH; open a new terminal and re-run this installer"
  else
    die "Herdr is required: install it (https://herdr.dev/docs/install/) and re-run, or re-run with --yes to install it"
  fi
fi
ok "herdr ($(herdr --version 2>/dev/null | head -1))"

# 2. Code -------------------------------------------------------------------------------------------
if [ "$DEV" = 1 ]; then
  DIR=$(cd "$(dirname "$0")" && pwd)
  [ -f "$DIR/bin/herdr-kit" ] || die "--dev/--in-place must be run from a herdr-kit checkout or unpacked release"
  rm -f "$DIR/.managed"
  if [ -e "$DIR/.git" ]; then
    ok "using development checkout $DIR (update it with git)"
  else
    ok "using herdr-kit $(cat "$DIR/VERSION") in $DIR (no auto-update; to update, unpack a newer release archive)"
  fi
else
  if [ -d "$DIR/.git" ]; then
    git -C "$DIR" fetch --quiet --tags --force origin || warn "could not fetch updates"
  else
    mkdir -p "$(dirname "$DIR")"
    if [ -n "$SOURCE" ]; then
      git clone --quiet "$SOURCE" "$DIR" || die "could not clone $SOURCE"
    elif command -v gh >/dev/null 2>&1 && gh auth status >/dev/null 2>&1; then
      gh repo clone "$REPO" "$DIR" -- --quiet || die "could not clone $REPO (do you have access to it on GitHub?)"
    else
      # A public repository clones over HTTPS with no credentials (and never prompts for any); SSH is the second try.
      if ! err=$(GIT_TERMINAL_PROMPT=0 git clone --quiet "https://github.com/$REPO.git" "$DIR" 2>&1 >/dev/null); then
        # Where nobody can be asked, ssh must fail instead of prompting: BatchMode, added to the ssh command git would
        # use (GIT_SSH_COMMAND, then core.sshCommand, then GIT_SSH, then ssh). A GIT_SSH program takes no options this
        # script can count on, so it is left alone.
        batch=
        hint=
        if [ "$YES" = 1 ] || ! (: </dev/tty) 2>/dev/null; then
          hint=" Where the installer asks nothing, load an SSH key that has a passphrase into ssh-agent first (ssh-add)."
          if [ -n "${GIT_SSH_COMMAND:-}" ]; then
            batch=$GIT_SSH_COMMAND
          else
            # Asked from /: the clone ignores the config of a repository we happen to stand in, so this does too.
            batch=$(cd / && git config --get core.sshCommand) || batch=
            if [ -z "$batch" ] && [ -z "${GIT_SSH:-}" ]; then batch=ssh; fi
          fi
          [ -z "$batch" ] || batch="$batch -o BatchMode=yes"
        fi
        # The subshell keeps the changed ssh command to this one clone.
        (
          [ -z "$batch" ] || export GIT_SSH_COMMAND="$batch"
          git clone --quiet "git@github.com:$REPO.git" "$DIR"
        ) || {
          reason=$(printf '%s\n' "$err" | sed '/^[[:space:]]*$/d' | sed -n '$p')
          [ -z "$reason" ] || say "  HTTPS: $reason" >&2
          die "could not clone $REPO. Check the network; for a private repository, install the GitHub CLI and run 'gh auth login', or set up an SSH key for GitHub.$hint"
        }
      fi
    fi
  fi
  # Updates fetch with the same credentials as the clone: for an HTTPS clone let git ask gh for them
  # (works even if `gh auth setup-git` was never run).
  if git -C "$DIR" remote get-url origin | grep -q '^https://' && command -v gh >/dev/null 2>&1; then
    git -C "$DIR" config --local --replace-all credential.https://github.com.helper ''
    git -C "$DIR" config --local --add credential.https://github.com.helper '!gh auth git-credential'
  fi
  # Leave out the files for working on herdr-kit (SPARSE in lib/herdr_kit/update.py): the repository's mise
  # config loads developer tooling, and mise would ask the user to trust it in this folder.
  git -C "$DIR" sparse-checkout set --no-cone '/*' '!/.mise.toml' 2>/dev/null || warn "could not leave out developer files"
  tag=$(git -C "$DIR" tag -l 'v*' --sort=-v:refname | head -1)
  if [ -n "$tag" ]; then
    git -C "$DIR" checkout --quiet --detach "$tag"
  else
    # No release tag: the clone source's default branch (a mirror's need not be called main).
    git -C "$DIR" checkout --quiet --detach origin/HEAD 2>/dev/null || git -C "$DIR" checkout --quiet --detach origin/main
  fi
  touch "$DIR/.managed"
  src=$(git -C "$DIR" remote get-url origin 2>/dev/null || printf '%s' "${SOURCE:-$REPO}")
  ok "herdr-kit $(cat "$DIR/VERSION") in $DIR (source: $src)"
fi

mkdir -p "$BIN"
ln -sf "$DIR/bin/herdr-kit" "$BIN/herdr-kit"
ok "command: $BIN/herdr-kit"
# `hk` as a command too (a shell that never read the rc file has no shell function), never over another `hk`; a link
# an earlier install wrote (to any copy's bin/herdr-kit, even one that is gone) follows herdr-kit here.
hk_was=
[ -L "$BIN/hk" ] && hk_was=$(readlink "$BIN/hk")
if case $hk_was in */bin/herdr-kit) true ;; *) false ;; esac; then
  ln -sf "$DIR/bin/herdr-kit" "$BIN/hk"
  ok "command: $BIN/hk"
elif [ -e "$BIN/hk" ] || [ -L "$BIN/hk" ] || command -v hk >/dev/null 2>&1; then
  warn "another hk exists ($(command -v hk 2>/dev/null || printf '%s' "$BIN/hk")): hk stays a shell function"
else
  ln -s "$DIR/bin/herdr-kit" "$BIN/hk"
  ok "command: $BIN/hk"
fi

# 3. Configure --------------------------------------------------------------------------------------
say ""
if [ "$YES" = 1 ] || ! (: </dev/tty) 2>/dev/null; then
  HERDR_KIT_PYTHON=$PY "$DIR/bin/herdr-kit" init --yes
else
  HERDR_KIT_PYTHON=$PY "$DIR/bin/herdr-kit" init </dev/tty
fi
