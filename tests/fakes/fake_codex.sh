#!/bin/sh
# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

# A stand-in for the `codex` CLI in the end-to-end scenarios: appends its arguments to $HOME/ran/args, answers --version, and
# otherwise sleeps like an idle agent. It reads no login, calls no network and writes nothing else.
case "${1:-}" in
    --version|-V) echo "codex-cli 0.0.0-stub"; exit 0 ;;
esac
mkdir -p "$HOME/ran"
echo "codex $*" >> "$HOME/ran/args"
exec sleep 3600
