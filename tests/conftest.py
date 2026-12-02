# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "lib"))

# End-to-end scenarios need the container of scripts/e2e.sh.
collect_ignore = [] if os.environ.get("HERDR_KIT_E2E") else ["e2e"]


class _SubprocessGuard:
    """Stands in for the `subprocess` attribute of a herdr_kit module: everything goes to the real module except an
    `osascript` run (a desktop notification or a window script), which is recorded in `blocked` and answered as done."""

    def __init__(self, blocked):
        self.blocked = blocked

    def run(self, args, *a, **kw):
        if isinstance(args, (list, tuple)) and args and args[0] == "osascript":
            self.blocked.append(list(args))
            return subprocess.CompletedProcess(args, 0, "", "")
        return subprocess.run(args, *a, **kw)

    def __getattr__(self, name):
        return getattr(subprocess, name)


@pytest.fixture(autouse=True)
def blocked_osascript(monkeypatch):
    """No test raises a real desktop notification: `osascript` through herdr_kit.compact or herdr_kit.hooks never
    runs. The fixture is the list of the argv lists that were blocked, for a test to assert on."""
    from herdr_kit import compact, hooks
    blocked = []
    for mod in (compact, hooks):
        monkeypatch.setattr(mod, "subprocess", _SubprocessGuard(blocked))
    return blocked


@pytest.fixture
def home(tmp_path, monkeypatch):
    """Isolated HOME/XDG dirs so tests never touch the real config."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / ".config"))
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / ".cache"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / ".local" / "state"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / ".local" / "share"))
    monkeypatch.delenv("HERDR_KIT_CONFIG", raising=False)
    monkeypatch.delenv("ZDOTDIR", raising=False)              # or the shell rc file would be the user's own
    for k in list(os.environ):
        if k.startswith("HERDR_") and k != "HERDR_KIT_CONFIG":
            monkeypatch.delenv(k, raising=False)
    monkeypatch.delenv("CLAUDE_CODE_ENTRYPOINT", raising=False)   # tests run inside a Claude Code session or a -p run
    # Never the real `herdr` on PATH: a test without the fake sees no Herdr, as on CI (fake_herdr overrides this).
    monkeypatch.setenv("HERDR_BIN_PATH", str(tmp_path / "no-herdr"))
    # Nor the real `ps`: on a Mac a test session named like a live one would read (and alarm on) the live server.
    from herdr_kit import herdr
    monkeypatch.setattr(herdr, "server_priority", lambda name, **kw: None)
    return tmp_path


@pytest.fixture
def write_config(home):
    def write(text):
        p = home / ".config" / "herdr-kit" / "config.toml"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return p
    return write


@pytest.fixture
def fake_herdr(home, monkeypatch):
    """`herdr` stub; returns a helper with .state(), .calls()."""
    state = home / "herdr-state.json"
    log = home / "herdr-calls.log"
    state.write_text(json.dumps({"sessions": {}}))
    log.write_text("")
    monkeypatch.setenv("HERDR_BIN_PATH", str(ROOT / "tests" / "fake_herdr.py"))
    monkeypatch.setenv("FAKE_HERDR_STATE", str(state))
    monkeypatch.setenv("FAKE_HERDR_LOG", str(log))

    class Fake:
        def set(self, data):
            state.write_text(json.dumps(data))

        def state(self):
            return json.loads(state.read_text())

        def calls(self):
            return [json.loads(line) for line in log.read_text().splitlines()]
    return Fake()


@pytest.fixture
def make_socket():
    """`make_socket(path)`: a real Unix socket file at `path` (parents made). It binds a relative name after a chdir to
    the parent, since macOS limits `sun_path` to 104 bytes and pytest tmp paths are longer; the working directory is
    restored and every socket is closed at teardown."""
    import socket as socket_mod

    made = []

    def make(path):
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        s = socket_mod.socket(socket_mod.AF_UNIX, socket_mod.SOCK_STREAM)
        made.append(s)
        cwd = os.getcwd()
        os.chdir(path.parent)
        try:
            s.bind(path.name)
        finally:
            os.chdir(cwd)
        return path

    yield make
    for s in made:
        s.close()


@pytest.fixture
def transcript_lines():
    """Transcript entries shaped as Claude Code 2.1.303 writes them (tests/fixtures/crons_2.1.303.jsonl), at epoch
    `at`: a CronList with its result (`jobs`: dicts with cron, prompt and optionally recurring and id), the agent's
    own text (ending its turn unless end=False)."""
    from datetime import datetime, timezone

    def ts(at):
        return datetime.fromtimestamp(at, timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")

    class Lines:
        n = 0

        def cronlist(self, at, jobs, sidechain=False):
            Lines.n += 1
            use = f"toolu_cl{Lines.n}"
            full = [{"id": j.get("id", f"j{Lines.n}{i}"), "cron": j["cron"], "humanSchedule": j["cron"],
                     "prompt": j["prompt"], **({"recurring": True} if j.get("recurring") else {}), "durable": False}
                    for i, j in enumerate(jobs)]
            return [json.dumps({"isSidechain": sidechain, "type": "assistant", "timestamp": ts(at),
                                "message": {"role": "assistant", "stop_reason": "tool_use",
                                            "content": [{"type": "tool_use", "id": use, "name": "CronList", "input": {}}]}}),
                    json.dumps({"isSidechain": sidechain, "type": "user", "timestamp": ts(at),
                                "message": {"role": "user", "content": [{"tool_use_id": use, "type": "tool_result",
                                                                         "content": "(jobs)"}]},
                                "toolUseResult": {"jobs": full}})]

        def said(self, at, text, end=True):
            return [json.dumps({"isSidechain": False, "type": "assistant", "timestamp": ts(at),
                                "message": {"role": "assistant", "stop_reason": "end_turn" if end else "tool_use",
                                            "content": [{"type": "text", "text": text}]}})]
    return Lines()
