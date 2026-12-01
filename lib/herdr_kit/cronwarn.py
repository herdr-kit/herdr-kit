# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""`hk crons hook`: a SessionStart hook that tells an agent which session crons it has to re-create.

Claude Code keeps session crons in the process (CronCreate has no durable mode), so a compact, a restart or a profile
change leaves an agent without any of them and nothing says so: a coordinator can run for hours with its ticks gone.
An agent lists its crons in its state file, in the section "Zadania w tle" (or "Background tasks"), one line per cron:
`- Cron <id> - <name and purpose>`. The id changes with every re-creation, so only the text after it is shown. The state
file is the one `[compact]` already names for the agent (`state_paths`), found by agent name, so no profile is in any
path. The hook adds the list to the agent's context at startup, resume, clear and compact; nothing for an agent whose
file lists no cron. It never fails the start."""
import glob
import json
import os
import re
import sys
from datetime import datetime
from pathlib import Path

from . import compact, config as config_mod, i18n, inbox

HEADING = re.compile(r"^#{1,6}\s+(zadania w tle|background tasks)\s*$", re.IGNORECASE)
CRON_ROW = re.compile(r"^\s*[-*]\s*cron\s+\S+\s+[—–-]\s+(.+?)\s*$", re.IGNORECASE)
MAX_BYTES = 200_000
MAX_ROWS = 20


def rows(text):
    """The crons of the background-tasks section of a state file: the text of each row after `Cron <id> -`."""
    out, inside = [], False
    for line in text.splitlines():
        if line.startswith("#"):
            inside = bool(HEADING.match(line))
            continue
        m = inside and CRON_ROW.match(line)
        if m:
            out.append(m.group(1))
    return out


def message(crons, path, lang):
    shown = crons[:MAX_ROWS] + ([f"... +{len(crons) - MAX_ROWS}"] if len(crons) > MAX_ROWS else [])
    return i18n.message("crons_state.warn", lang).format(path=path, crons="\n".join(f"- {c}" for c in shown))


def state_text(cfg, session, agent):
    rule = compact.rule_for(cfg.compact, session, agent)
    values = {"agent": agent, "session": session, "project": "", "ctx": "", "now": datetime.now(), "id": ""}
    _, latest = compact.state_paths(rule, values, compact.pool_for(cfg, session))
    if not latest:
        return None, ""
    with open(latest, "rb") as fh:
        return fh.read(MAX_BYTES).decode("utf-8", "replace"), latest


def hook(stdin=None, cfg=None, whoami=None):
    """The SessionStart hook; always rc 0."""
    try:
        (stdin or sys.stdin).read()      # the event is not needed: every source loses the crons
        here = (whoami or inbox.whoami)()
        if here is None:
            return 0
        cfg = cfg or config_mod.load(check_paths=False)
        text, path = state_text(cfg, *here)
        crons = rows(text) if text else []
        if not crons:
            return 0
        body = message(crons, path, cfg.ui["language"])
        print(json.dumps({"hookSpecificOutput": {"hookEventName": "SessionStart", "additionalContext": body}},
                         ensure_ascii=False).encode("utf-8", "replace").decode("utf-8"), flush=True)
    except Exception as err:     # noqa: BLE001 - never an error to the session
        print(f"hk crons hook: {err}".replace("\n", " "), file=sys.stderr)
    return 0


HOOK_COMMAND = "~/.local/share/herdr-kit/releases/current/bin/herdr-kit crons hook || true"   # as in docs/reference/watches-and-watchdogs.md


def hook_runs(settings):
    """Whether one settings file has a SessionStart hook that runs `crons hook`; only the `hooks` key is read."""
    try:
        hooks = json.loads(Path(settings).read_text(encoding="utf-8")).get("hooks") or {}
        return any("crons hook" in str(h.get("command", ""))
                   for m in hooks.get("SessionStart", []) for h in m.get("hooks", []))
    except (OSError, ValueError, AttributeError, TypeError):
        return False


def crons_by_pool():
    """[(agent name, pool)] for the agents whose default state file lists session crons, the pool being the tree the file
    is in (`default` for the old place)."""
    out = []
    pattern = config_mod.expand(compact.DEFAULT_STATE.format(agent="*"))
    pools_pattern = str(config_mod.state_dir() / "pools" / "*" / "compact" / "state" / "*.md")   # every other pool's
    found = [(p, config_mod.DEFAULT_POOL) for p in sorted(glob.glob(pattern))]
    found += [(p, Path(p).parents[2].name) for p in sorted(glob.glob(pools_pattern))]     # pools/<pool>/compact/state/x.md
    for path, pool in found:
        try:
            with open(path, "rb") as fh:
                if rows(fh.read(MAX_BYTES).decode("utf-8", "replace")):
                    out.append((Path(path).stem, pool))
        except OSError:
            continue
    return out


def agents_with_crons():
    """Names of the agents whose default state file lists session crons."""
    return list(dict.fromkeys(name for name, _ in crons_by_pool()))


def doctor_check(cfg, check):
    """A WARN for each Claude profile with no SessionStart hook running `crons hook`, when some agent's state file lists
    session crons. Never raises."""
    from . import spawnpolicy, usage
    from .doctor import WARN, in_view, pools_of
    try:
        names = list(dict.fromkeys(n for n, pool in crons_by_pool() if in_view(check, [pool])))   # the pool wall
        if not names:
            return
        for d in sorted({os.path.expanduser(d) for d in usage.profiles(cfg).values()}):
            if not any(hook_runs(Path(d) / name) for name in spawnpolicy.SETTINGS):
                check(WARN, f"crons: the Claude profile {d} runs no SessionStart hook with `crons hook`, so after a compact "
                            f"or a restart {', '.join(names)} would not be told to re-create session crons",
                      f"add a SessionStart hook with the command: {HOOK_COMMAND}", id="crons_hook",
                      pools=pools_of(cfg, dirs=[d]))
    except Exception as err:    # noqa: BLE001 - doctor must go on with its other checks
        check(WARN, f"crons: check failed ({err or type(err).__name__})", "hk doctor", id="crons_check")
