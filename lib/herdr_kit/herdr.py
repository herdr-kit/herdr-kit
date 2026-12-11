# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""Thin wrapper over the `herdr` CLI."""
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import time
from pathlib import Path

from . import inputbox
from .config import DEFAULT_SESSION


def binary():
    # Fallbacks for callers with a minimal PATH (e.g. a notification click run by terminal-notifier).
    return os.environ.get("HERDR_BIN_PATH") or shutil.which("herdr") or next(
        (p for p in (os.path.expanduser("~/.local/bin/herdr"), "/opt/homebrew/bin/herdr", "/usr/local/bin/herdr")
         if os.access(p, os.X_OK)), "herdr")


def base_env():
    # Strip inherited Herdr caller context so commands target the requested session,
    # not the session of the pane this script happens to run in.
    return {k: v for k, v in os.environ.items() if not k.startswith("HERDR_") or k == "HERDR_CONFIG_PATH"}


class HerdrError(RuntimeError):
    pass


def _hide(item):
    """`KEY=value` as `KEY=<hidden>`; an item without a key as `<hidden>`."""
    key, sep, _ = item.partition("=")
    return f"{key}=<hidden>" if sep else "<hidden>"


def _env_items(args):
    """The values given with `--env`: the argument after `--env`, or the rest of `--env=ITEM`."""
    items, after_env = [], False
    for a in args:
        if after_env:
            items.append(a)
        elif a.startswith("--env="):
            items.append(a[len("--env="):])
        after_env = a == "--env"
    return items


def _launch_args(args):
    """The arguments after the program word that follows the first literal `--` (not an `--env` item): the agent's
    own arguments. Empty when there is no such `--`."""
    after_env = False
    for n, a in enumerate(args):
        if a == "--" and not after_env:
            return list(args[n + 2:])
        after_env = a == "--env"
    return []


def shown(args):
    """`args` as one line for an error text. Every `--env` item (`--env ITEM` or `--env=ITEM`) is `KEY=<hidden>` (the
    key stays, the value never; an item without a key is `<hidden>`), because a value may be a credential. After the
    first literal `--` argument the program word is kept and every later argument (the agent's own arguments, which
    may carry `--api-key=...`) is one token `<N hidden>`; nothing is added when none follow."""
    out, after_env = [], False
    for n, a in enumerate(args):
        if a == "--" and not after_env:
            out.append(a)
            rest = _launch_args(args)
            out.extend(args[n + 1:n + 2])
            if rest:
                out.append(f"<{len(rest)} hidden>")
            break
        if after_env:
            a = _hide(a)
        elif a.startswith("--env="):
            a = "--env=" + _hide(a[len("--env="):])
        after_env = a == "--env"
        out.append(a)
    return " ".join(out)


BARE_MIN = 4        # a bare `--env` token (no `=`) shorter than this is not searched for in the output: it would corrupt words
VALUE_MIN = 8       # the value of `KEY=value` is searched for alone only from this length


def _forms(text):
    """`text` as the CLI may echo it: verbatim, JSON-escaped (without the quotes), shell-quoted."""
    return {text, json.dumps(text)[1:-1], shlex.quote(text)}


def _redacted(text, args):
    """`text` (the output of a failed call) with every `--env` item that the CLI may have echoed hidden: a full
    `KEY=value` becomes `KEY=<hidden>`, a bare token (no `=`) becomes `<hidden>` (as `shown` does). Searched forms of
    an item: verbatim, JSON-escaped (without quotes), shell-quoted (a quoted form is replaced with its quotes); for
    `KEY=value` with a value of VALUE_MIN or more characters also the value alone in the same three forms (becomes
    `<hidden>`). Longest form first, so a form that contains another is replaced whole. A shorter value is not
    searched alone (it would corrupt other words); an item with an empty value is skipped, and so is a bare token
    shorter than BARE_MIN characters. Not covered: any other re-encoding (URL, base64, split across lines) and a
    value shorter than VALUE_MIN echoed without its key. Each launch argument (see `_launch_args`; the program word
    stays visible) is hidden whole as `<hidden>` in the same three forms, except one shorter than BARE_MIN characters
    (`-m`, `m1`), which stays: a CLI echo of such an argument is not covered, nor is a part of a longer argument
    echoed alone. Unchanged when `args` has neither `--env` nor a launch `--`."""
    forms = {}
    for a in _launch_args(args):
        if len(a) >= BARE_MIN:
            for f in _forms(a):
                forms.setdefault(f, "<hidden>")
    for item in {i for i in _env_items(args) if (i.partition("=")[2] if "=" in i else len(i) >= BARE_MIN)}:
        value = item.partition("=")[2]
        if len(value) >= VALUE_MIN:
            for f in _forms(value):
                forms.setdefault(f, "<hidden>")
        for f in _forms(item):
            forms[f] = _hide(item)
    for form in sorted(forms, key=len, reverse=True):
        text = text.replace(form, forms[form])
    return text


def call(session, *args, check=True, timeout=30):
    """Run `herdr <args>` against a session; returns parsed JSON (or raw text)."""
    env = base_env()
    if session is not None:
        env["HERDR_SESSION"] = session
    try:
        p = subprocess.run([binary(), *args], env=env, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise HerdrError(f"herdr {shown(args)} timed out") from None
    if check and p.returncode != 0:
        raise HerdrError(f"herdr {shown(args)} failed: {_redacted(p.stderr.strip() or p.stdout.strip(), args)}")
    out = p.stdout.strip()
    try:
        return json.loads(out) if out.startswith("{") else out
    except json.JSONDecodeError:
        return out


class InputHeld(HerdrError):
    """The pane's input box holds the operator's unsent text (or a dialog): nothing was typed."""


SCREEN_LINES = 200      # enough for the bottom of the pane with a tall draft; the operator's scroll position is no matter
DEEP_LINES = 2000       # read again when the box is taller than SCREEN_LINES (inputbox.cut)


def guard_on():
    """`[features] input_guard` of the config on disk. On when there is no config or it does not load."""
    from . import config as config_mod
    try:
        cfg = config_mod.pool_config_cached()
        return cfg is None or cfg.feature("input_guard") is not False
    except Exception:       # noqa: BLE001 - a broken config must not lift the guard
        return True


def guard_input(session, target, timeout=15):
    """Raise InputHeld when the input box of `target` is not empty (unsent text, the `!` mode or a dialog). A screen
    that cannot be read or recognised does not hold the prompt back: a change in how the agent draws itself must not
    stop compaction and handoff without a word. Nothing is read with `[features] input_guard = false`."""
    if not guard_on():
        return
    screen = _screen(session, target, SCREEN_LINES, timeout)
    found = inputbox.state(screen)
    if found == "unknown" and inputbox.cut(screen):
        found = inputbox.state(_screen(session, target, DEEP_LINES, timeout))
    if found in inputbox.HELD:
        raise InputHeld(f"the input box of {target} holds unsent text or a dialog; nothing was typed")


def _screen(session, target, lines, timeout):
    """The last `lines` lines of the pane with their colours; "" when they cannot be read (a timeout, no Herdr)."""
    try:
        screen = call(session, "agent", "read", target, "--source", "recent", "--lines", str(lines),
                      "--format", "ansi", check=False, timeout=timeout)
    except (OSError, HerdrError):
        return ""
    return screen if isinstance(screen, str) else ""


def reads_ansi(timeout=10):
    """Whether this Herdr can read a pane with its colours (`agent read --format ansi`), which the input-box check
    needs. Asked of `agent read --help`: the Herdr version that added it is not documented."""
    try:
        out = call(None, "agent", "read", "--help", check=False, timeout=timeout)
    except (OSError, HerdrError):
        return False
    return isinstance(out, str) and re.search(r"\bansi\b", out) is not None


def prompt(session, target, text, check=True, timeout=15, guarded=False):
    """The one way herdr-kit types a prompt into an agent's pane: `herdr agent prompt`, unless the input box is not
    empty (InputHeld, see guard_input). `guarded`: the caller already called guard_input, the screen is not read
    again."""
    if not guarded:
        guard_input(session, target, timeout=timeout)
    return call(session, "agent", "prompt", target, text, check=check, timeout=timeout)


def result(session, *args, **kw):
    r = call(session, *args, **kw)
    return r.get("result", {}) if isinstance(r, dict) else {}


def sessions():
    """{name: {"running": bool, "socket_path": ..., ...}} for every Herdr session."""
    r = call(None, "session", "list", "--json")
    return {s["name"]: s for s in r.get("sessions", [])} if isinstance(r, dict) else {}


def session_states(timeout=2):
    """{name: running} of Herdr's sessions, or None when Herdr cannot say (no binary, an error, a timeout, output of
    another shape). An entry without a boolean `running` counts as running, so nothing is refused on a guess."""
    try:
        r = call(None, "session", "list", "--json", timeout=timeout)
        rows = r.get("sessions") if isinstance(r, dict) else None
        if not isinstance(rows, list):
            return None
        return {s["name"]: s.get("running") is not False for s in rows
                if isinstance(s, dict) and isinstance(s.get("name"), str)}
    except Exception:       # noqa: BLE001 - a question asked on the way: never the caller's failure
        return None


def stop(name, wait=60):
    """Stop a session's server and wait for it to exit; True once it is not running."""
    if not sessions().get(name, {}).get("running"):
        return True
    call(None, "session", "stop", name, "--json", check=False, timeout=30)
    # Stopping many panes can outlast the CLI's own wait; keep waiting for the server to exit.
    for _ in range(wait):
        if not sessions().get(name, {}).get("running"):
            return True
        time.sleep(1)
    return False


def version():
    try:
        out = subprocess.run([binary(), "--version"], capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return None
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", out)
    return tuple(map(int, m.groups())) if m else None


# A server in the launchd background role shows PRI 4 (ProcessType Background) or 20 (Standard); a terminal gives 31.
# Ordinary timeshare decay on a busy server stays above 20, so only the role values count as low.
SERVER_LOW_PRI = 20


def server_process(name, ps_out, holders=None):
    """(pid, pri) of session `name`'s server in `ps -axo pid=,pri=,args=` output, or None. The client
    (`herdr --session <name>`) and other sessions whose name starts the same never match. A client starts its server
    as a bare `herdr server` (the session in its environment): with `holders`, the pids holding the session's socket,
    a bare server counts only when it holds it."""
    want = ["server"] if name == DEFAULT_SESSION else ["--session", name, "server"]
    for line in ps_out.splitlines():
        parts = line.split()
        if len(parts) < 3 or not parts[0].isdigit() or not parts[1].lstrip("-").isdigit():
            continue
        if Path(parts[2]).name != "herdr":
            continue
        if parts[3:] == ["server"] and holders is not None:
            mine = int(parts[0]) in holders
        else:
            mine = parts[3:] == want
        if mine:
            return int(parts[0]), int(parts[1])
    return None


def session_socket(name):
    """The socket path of session `name` from `herdr session list`, or None."""
    try:
        path = sessions().get(name, {}).get("socket_path")
    except Exception:                   # noqa: BLE001 - a question asked on the way: never the caller's failure
        return None
    return path if isinstance(path, str) and path else None


def server_priority(name, run=subprocess.run, system=platform.system, sleep=time.sleep, socket=None):
    """(pid, pri) of session `name`'s server on Darwin, or None (another platform, no server, `ps` failed). With
    `socket`, the session's socket path, a bare `herdr server` holding it counts too. A low reading is read again a
    second later, and the second reading is the answer."""
    if system() != "Darwin":
        return None

    def socket_holders():
        try:
            r = run(["lsof", "-t", "--", socket], capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            return None
        pids = {int(p) for p in r.stdout.split() if p.isascii() and p.isdigit()} if r.returncode == 0 else set()
        return pids or None             # nobody holds it (or a stale path): the command line decides, as before

    def read():
        holders = socket_holders() if socket else None
        try:
            r = run(["ps", "-axo", "pid=,pri=,args="], capture_output=True, text=True, timeout=5)
        except (OSError, subprocess.SubprocessError):
            return None
        return server_process(name, r.stdout, holders) if r.returncode == 0 else None
    found = read()
    if found and found[1] <= SERVER_LOW_PRI:
        sleep(1)
        found = read() or found         # a failed second look does not hide the first
    return found


def own_priority(run=subprocess.run, system=platform.system):
    """This process's PRI on Darwin, or None."""
    if system() != "Darwin":
        return None
    try:
        r = run(["ps", "-o", "pri=", "-p", str(os.getpid())], capture_output=True, text=True, timeout=5)
        return int(r.stdout.strip()) if r.returncode == 0 else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def session_args(name):
    """CLI args selecting a session for commands that launch a client or server."""
    return [] if name == DEFAULT_SESSION else ["--session", name]


def session_of_socket(sock):
    """The session a Herdr socket path belongs to (`.../sessions/<name>/herdr.sock`; the default session for any other)."""
    m = re.search(r"/sessions/([^/]+)/herdr\.sock$", sock)
    return m.group(1) if m else DEFAULT_SESSION


def current_session():
    """Session of the calling pane/plugin hook, from HERDR_SOCKET_PATH (None outside Herdr)."""
    sock = os.environ.get("HERDR_SOCKET_PATH", "")
    if not sock:
        return os.environ.get("HERDR_SESSION") or None
    return session_of_socket(sock)


def saved_workspaces():
    """{session: [(workspace name, folder)]} from each session's saved layout (works while it is stopped)."""
    out = {}
    for name, s in sessions().items():
        try:
            data = json.loads((Path(s.get("session_dir", "")) / "session.json").read_text())
        except (OSError, ValueError, TypeError):
            continue
        out[name] = [(w.get("custom_name") or w.get("label") or "", w.get("identity_cwd") or "")
                     for w in data.get("workspaces", []) if isinstance(w, dict)]
    return out
