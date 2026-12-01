# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`hk watch run`: run a project script outside the model; wake the agent only when it has something to say.

The agent gets one inbox message (with a wake) when the output changed, the watch went blind or can see again, or
a heartbeat is due. An unchanged run costs nothing.
"""
import fcntl
import hashlib
import json
import os
import re
import subprocess
import tempfile
import time
from datetime import datetime
from pathlib import Path

from . import config as config_mod, inbox, pools as pools_mod, priorities, runner

MAX_OUTPUT = 65536          # bytes of stdout a script may print
MAX_MESSAGE = 2000          # characters of stdout in the message
SENDER = "herdr-kit watch"
HEAD = {"changed": "watch {name}: changed", "blind": "watch {name}: blind: {why}",
        "recovered": "watch {name}: sees again", "heartbeat": "watch {name}: heartbeat"}
CUT = "[cut: {n} more characters]"


def state_path(name):
    return config_mod.state_dir() / "watch" / f"{name}.json"


def load_state(name):
    """The saved state of a watch; empty when there is none or it cannot be read; a field of the wrong type is None."""
    try:
        st = json.loads(state_path(name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(st, dict):
        return {}
    for key in ("last_run", "last_wake", "last_attempt"):
        if key in st and (isinstance(st[key], bool) or not isinstance(st[key], (int, float))):
            st[key] = None
    for key in ("last_hash", "blind", "wake_error"):
        if key in st and not isinstance(st[key], str):
            st[key] = None
    return st


def save_state(name, state):
    """Write atomically (temp file, then rename), directory 0700, file 0600."""
    path = state_path(name)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(path.parent, 0o700)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(state, f)
        os.chmod(tmp, 0o600)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def script_env(name):
    """Nothing but what a script needs to run: no token passes through herdr-kit."""
    env = {"PATH": os.environ.get("PATH", "/usr/bin:/bin:/usr/sbin:/sbin")}
    for key in ("HOME", "LANG", "LC_ALL"):
        if key in os.environ:
            env[key] = os.environ[key]
    env["HK_WATCH"] = name
    return env


def read_output(w, execute):
    """(text, None) or (None, why the watch is blind)."""
    argv = [os.path.expanduser(w.command[0]), *w.command[1:]]
    cwd = os.path.expanduser(w.cwd) if w.cwd else None
    try:
        raw = execute(argv, cwd, script_env(w.name), w.timeout, MAX_OUTPUT)
    except runner.RunError as err:
        return None, str(err)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None, "output is not UTF-8"
    return (text, None) if text.strip() else (None, "empty output")


def walled(w, now):
    """Refusal text when the watch's wake would cross a pool wall, else None; one line `watch_wall` is logged. The
    sender is the subject: the agent the watch speaks for, so its own session is compared with the recipient's (a
    target in a session no profile owns is refused when the config has more than one pool)."""
    session = w.agent.partition("/")[0]
    try:
        cfg = inbox.pool_config()
        why = pools_mod.crossing(cfg, session, session, "hk watch wake") if cfg is not None else None
    except inbox.Refused as e:          # a config with pools that does not load: the wall cannot be checked
        why = f"hk watch wake: {e}"
    if why:
        from . import compact
        compact.log({"at": compact.iso(now), "session": session, "agent": w.agent, "watch": w.name,
                     "action": "watch_wall", "reason": why})
    return why


def digest(text, ignore):
    kept = [ln for ln in text.splitlines() if not any(re.search(rx, ln) for rx in ignore)]
    return hashlib.sha256("\n".join(kept).encode("utf-8")).hexdigest()


def message(w, action, text, why):
    head = HEAD[action].format(name=w.name, why=why)
    if text is None:
        return head
    text = "\n".join(priorities.clean(ln) for ln in text.split("\n"))   # shown, not compared: the hash is of the raw text
    if len(text) > MAX_MESSAGE:
        return f"{head}\n{text[:MAX_MESSAGE]}\n{CUT.format(n=len(text) - MAX_MESSAGE)}"
    return f"{head}\n{text}"


def run(w, now=None, send=inbox.send, execute=runner.run_bounded):
    """Run the watch once; {"action": same|changed|blind|still-blind|recovered|heartbeat|busy}."""
    now = time.time() if now is None else now
    lock_path = state_path(w.name).with_suffix(".lock")
    lock_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(lock_path, "a") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return {"action": "busy"}
        try:
            return _run_locked(w, now, send, execute)
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def _run_locked(w, now, send, execute):
    st = load_state(w.name)
    text, why = read_output(w, execute)
    was_blind = st.get("blind") is not None
    new = {"last_run": now, "last_hash": st.get("last_hash"), "last_wake": st.get("last_wake"),
           "last_attempt": st.get("last_attempt"), "blind": why, "wake_error": st.get("wake_error")}
    if text is None:
        action = "still-blind" if was_blind else "blind"
    else:
        new["last_hash"] = digest(text, w.ignore)
        if was_blind:
            action = "recovered"
        elif new["last_hash"] != st.get("last_hash"):
            action = "changed"
        elif w.heartbeat and now - max(st.get("last_wake") or 0, st.get("last_attempt") or 0) >= w.heartbeat:
            action = "heartbeat"
        else:
            action = "same"
    if action in ("blind", "changed", "recovered", "heartbeat"):
        new["last_attempt"] = now
        try:
            if why_not := walled(w, now):
                raise inbox.InboxError(why_not)
            _, err = send(w.agent, message(w, action, text, why), sender=SENDER, wake=True, system=True,
                            lang=inbox.language())
            new["last_wake"], new["wake_error"] = now, err
        except inbox.InboxError as e:
            # nothing was written to the mailbox: keep the old hash and blind state, so the next run decides again
            new["wake_error"] = str(e)
            new["last_hash"], new["blind"] = st.get("last_hash"), st.get("blind")
    new["last_action"] = action
    save_state(w.name, new)
    return {"action": action}


def due(w, state, now):
    """True when the watch never ran or ran `every` seconds ago or more."""
    last = state.get("last_run")
    return last is None or now - last >= w.every


def lock_held(name):
    """True while a run of the watch holds its lock (a run that has not saved its state yet)."""
    path = state_path(name).with_suffix(".lock")
    try:
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with open(path, "a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError:
                return True
            fcntl.flock(lock, fcntl.LOCK_UN)
    except OSError:
        pass
    return False


def tick(cfg, now, popen=subprocess.Popen, failed=None):
    """Start `hk watch run <name>` for every due watch, detached; never wait. Returns the names started; a watch
    that cannot start is skipped and appended to `failed` as (name, error)."""
    if not cfg.watch_enabled:
        return []
    started = []
    for w in cfg.watches:
        if not due(w, load_state(w.name), now) or lock_held(w.name):
            continue
        try:
            logs = config_mod.cache_dir() / "logs"
            logs.mkdir(parents=True, exist_ok=True)
            with open(logs / f"watch-{w.name}.log", "ab") as log:
                popen([config_mod.hk_binary(), "watch", "run", w.name], start_new_session=True,
                      stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT,
                      env=config_mod.daemon_child_env())
        except OSError as err:
            if failed is not None:
                failed.append((w.name, str(err)))
            continue        # one watch that cannot start must not stop the others
        started.append(w.name)
    return started


def clock(ts):
    return datetime.fromtimestamp(ts).strftime("%H:%M")


def status_rows(cfg, now):
    rows = []
    off = not cfg.watch_enabled
    for w in cfg.watches:
        st = load_state(w.name)
        last = st.get("last_run")
        rows.append({"name": w.name, "agent": w.agent, "last_run": last, "last_action": st.get("last_action"),
                     "blind": st.get("blind"), "wake_error": st.get("wake_error"),
                     "next_due": "off" if off else None if due(w, st, now) else last + w.every})
    return rows


def pool_of_watch(cfg, w):
    """The pool a watch belongs to: the pool of the session in its agent address (`<session>/<agent>`), the session
    its wake goes to; None when that session is not a configured one."""
    return pools_mod.pool_of(cfg, w.agent.partition("/")[0])


def status(cfg, as_json=False, who=None):
    """One line per watch (or a JSON list). `who` (a pools.Caller; default: the caller) sets what the pool wall shows:
    an agent sees the watches of its pool (and the pools it sees), a last line counts the rest (`hidden` in JSON, only
    when above 0); a person sees every pool, under a heading per pool on a config with more than one."""
    now = time.time()
    who = who or pools_mod.caller(cfg)
    rows = status_rows(cfg, now)
    pool = {w.name: pool_of_watch(cfg, w) for w in cfg.watches}
    shown, hidden = pools_mod.visible(cfg, who, rows, lambda r: pool[r["name"]])
    if as_json:
        print(json.dumps({"enabled": cfg.watch_enabled, "watches": shown, **({"hidden": hidden} if hidden else {})},
                         indent=2))
        return 0
    if not rows:
        print("no watches configured")
        return 0
    if not cfg.watch_enabled:
        print("watches off ([watches] enabled = false)")
    for heading, group in pools_mod.groups(cfg, who, shown, lambda r: pool[r["name"]]):
        if heading:
            print(heading)
        for r in group:
            parts = [r["name"], r["agent"], f"last run {clock(r['last_run']) if r['last_run'] else 'never'}",
                     r["last_action"] or "-", f"blind: {r['blind']}" if r["blind"] else "ok"]
            if r["wake_error"]:
                parts.append(f"wake failed: {r['wake_error']}")
            nxt = r["next_due"]
            parts.append(f"next {nxt if nxt == 'off' else clock(nxt) if nxt else 'now'}")
            print("  ".join(parts))
    if hidden:
        print(pools_mod.hidden_line(hidden, "watch", "watches"))
    return 0


def doctor_check(cfg, check):
    """A WARN for a watch that is not running (no run for 3 x every) or is blind. Never raises."""
    from .doctor import WARN
    try:
        if not cfg.watch_enabled:
            return
        now = time.time()
        for w in cfg.watches:
            st = load_state(w.name)
            last = st.get("last_run")
            if last is None or now - last > 3 * w.every:
                check(WARN, f"watch {w.name} not running", f"hk watch run {w.name}; hk compact status", id=f"watch:{w.name}",
                      pools=[pool_of_watch(cfg, w)])
            elif st.get("blind"):
                check(WARN, f"watch {w.name} blind: {st['blind']}", f"hk watch run {w.name}", id=f"watch:{w.name}",
                      pools=[pool_of_watch(cfg, w)])
    except Exception as err:    # noqa: BLE001 - doctor must go on with its other checks
        check(WARN, f"watch: check failed ({err or type(err).__name__})", "hk watch status", id="watch_check")
