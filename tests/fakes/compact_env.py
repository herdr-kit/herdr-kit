# SPDX-FileCopyrightText: 2026 Bogumił Wrona
# SPDX-License-Identifier: MIT

"""The `env` fixture of `tests/test_compact.py` (its lines 21-123 at v0.64.1) with its helper class, so the compact walk
can be driven by a test module that is not `test_compact.py`. `tests/test_compact.py` keeps its own copy and is not
changed; the two must be kept in step. Import it as `from fakes.compact_env import env  # noqa: F401`."""
import json
import os
from datetime import datetime, timezone
from pathlib import Path

import pytest

from herdr_kit import compact, config

T0 = 1_800_000_000.0


def iso(ts):
    return datetime.fromtimestamp(ts, timezone.utc).isoformat().replace("+00:00", "Z")


@pytest.fixture
def env(home, write_config, fake_herdr, monkeypatch):
    monkeypatch.setenv("XDG_STATE_HOME", str(home / "state"))
    records = home / "records"
    records.mkdir()
    (home / "rk").mkdir()
    cdir = home / ".claude_x"
    alarms = []
    monkeypatch.setattr(compact, "alarm", lambda session, text: alarms.append(text))

    class Env:
        def config(self, extra="", project_extra="", **compact_keys):
            keys = {"enabled": True, "dry_run": False, "soft_threshold": 300_000, "hard_threshold": 500_000,
                    "min_idle_seconds": 60, "cooldown_minutes": 30, **compact_keys}
            body = "\n".join(f"{k} = {json.dumps(v)}" for k, v in keys.items())
            write_config(f'''
[context]
state_dir = "{records}"
[compact]
{body}
{extra}
[[session]]
name = "s1"
env = {{ CLAUDE_CONFIG_DIR = "{cdir}" }}
[[project]]
name = "rk"
path = "~/rk"
agents = ["reviewer"]
{project_extra}
''')
            return config.load()

        def agent(self, status="idle", ctx=350_000, seq=1, focused=False, warm=True, left=None, updated=T0 - 600,
                  sid="sid-1", record=True, name="reviewer", **rec):
            left = left if left is not None else (3000 if warm else -3000)
            if record:
                (records / f"{sid}.json").write_text(json.dumps({
                    "schema": 1, "context_tokens": ctx, "updated_at": iso(updated),
                    "cache": {"expires_at": iso(T0 + left)}, **rec}))
            else:
                (records / f"{sid}.json").unlink(missing_ok=True)
            fake_herdr.set({"sessions": {"s1": {"running": True,
                            "workspaces": [{"id": "w1", "label": "rk", "tabs": [], "panes": []}],
                            "agents": [{"name": name, "agent": "claude", "pane_id": "w1:p1", "workspace_id": "w1",
                                        "agent_status": status, "state_change_seq": seq, "focused": focused,
                                        "agent_session": {"value": sid}}]}}})

        alarms_sent = alarms
        fake = fake_herdr

        def prompts(self):
            return [c["args"][3] for c in fake_herdr.calls() if c["args"][:2] == ["agent", "prompt"]]

        def log(self):
            p = compact.log_path()
            return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []

        def transcript(self, entry, sid="sid-1"):
            d = cdir / "projects" / "-rk"
            d.mkdir(parents=True, exist_ok=True)
            with open(d / f"{sid}.jsonl", "a") as fh:
                fh.write(json.dumps(entry) + "\n")
            at = compact.ts_of(entry.get("timestamp"))
            os.utime(d / f"{sid}.jsonl", (at, at))        # the steward skips transcripts older than the clear

        def turn(self, at, ctx=350_000, ttl="1h", sid="sid-1"):
            """A main-thread assistant turn with its usage; ttl "1h", "5m" or None (no cache_creation split)."""
            usage = {"input_tokens": 10, "cache_read_input_tokens": ctx - 1010, "cache_creation_input_tokens": 1000}
            if ttl:
                usage["cache_creation"] = {"ephemeral_1h_input_tokens": 1000 if ttl == "1h" else 0,
                                           "ephemeral_5m_input_tokens": 1000 if ttl == "5m" else 0}
            self.transcript({"type": "assistant", "timestamp": iso(at),
                             "message": {"stop_reason": "end_turn", "usage": usage,
                                         "content": [{"type": "text", "text": "ok"}]}}, sid)

        def boundary(self, at, pre=350_000, post=15_000):
            self.transcript({"type": "system", "subtype": "compact_boundary", "timestamp": iso(at),
                             "compactMetadata": {"preTokens": pre, "postTokens": post}})

        def say(self, at, text, sid="sid-1"):
            self.transcript({"type": "assistant", "timestamp": iso(at),
                             "message": {"content": [{"type": "text", "text": text}]}}, sid)

        def ready(self, at, mode="compact", state=None):
            ident = self.log()[-1]["text"].split("READY-FOR-COMPACT id=")[1].split()[0]
            self.say(at, f"Zapisane.\nREADY-FOR-COMPACT id={ident} mode={mode} state={state or self.default_state()}")
            return ident

        def default_state(self):
            return str(home / ".local" / "state" / "herdr-kit" / "compact" / "state" / "reviewer.md")

        def write_default_state(self, at):
            p = Path(self.default_state())
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text("state")
            os.utime(p, (at, at))

        def state_file(self, age):
            p = home / "state-reviewer.md"
            p.write_text("state")
            os.utime(p, (T0 - age, T0 - age))
            return p
    return Env()
