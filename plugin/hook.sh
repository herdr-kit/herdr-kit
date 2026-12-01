#!/bin/sh
# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

# Herdr plugin entry: `herdr-kit _hook <name>` (the launcher finds a Python 3.11+ interpreter).
here="$(cd "$(dirname "$0")/.." && pwd)"

# Fast path for the two hooks every agent status change triggers: when the cache the Python hook wrote says there is
# nothing to do, exit here without starting Python. Anything unclear (no status, odd JSON, no cache, a config newer
# than the cache) falls through to Python as before.
fast() {
    ev="$HERDR_PLUGIN_EVENT_JSON"
    case "$ev" in "{"*"}") ;; *) return ;; esac
    status=$(printf '%s\n' "$ev" | sed -n 's/.*"agent_status" *: *"\([a-z_]*\)".*/\1/p' | head -n 1)
    [ -n "$status" ] || return
    cache="${HERDR_PLUGIN_STATE_DIR:-${XDG_CACHE_HOME:-$HOME/.cache}/herdr-kit/state}/hook-cache"
    cfg="${HERDR_KIT_CONFIG:-${XDG_CONFIG_HOME:-$HOME/.config}/herdr-kit/config.toml}"
    case "$1" in
    start-prompt)
        case "$status" in idle | done) ;; *) exit 0 ;; esac    # it acts only on an idle or finished agent
        pane=$(printf '%s\n' "$ev" | sed -n 's/.*"pane_id" *: *"\([^"]*\)".*/\1/p' | head -n 1)
        case "$pane" in "" | *[!A-Za-z0-9_:.-]*) return ;; esac
        sock="$HERDR_SOCKET_PATH"
        if [ -n "$sock" ]; then
            session=$(printf '%s\n' "$sock" | sed -n 's|.*/sessions/\([^/]*\)/herdr\.sock$|\1|p')
            session="${session:-default}"
        else
            session="$HERDR_SESSION"
        fi
        case "$session" in "" | *[!A-Za-z0-9_.-]*) return ;; esac
        f="$cache/start-prompt-none-$session-$(printf '%s' "$pane" | tr ':' '_')"
        ;;
    notify) f="$cache/notify-on" ;;
    *) return ;;
    esac
    [ -f "$f" ] || return
    dir=$(dirname "$cfg")       # include files live under the config's folder; the machine file may be elsewhere
    [ ! "$cfg" -nt "$f" ] && [ ! "${HERDR_KIT_MACHINE_CONFIG:-$dir/machine.toml}" -nt "$f" ] || return
    [ -z "$(find "$dir" -name '*.toml' -newer "$f" 2>/dev/null | head -n 1)" ] || return
    if [ "$1" = notify ]; then
        case " $(cat "$f") " in *" $status "*) return ;; esac
    fi
    exit 0
}
fast "$@"

exec "$here/bin/herdr-kit" _hook "$@"
